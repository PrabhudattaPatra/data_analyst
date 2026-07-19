
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


DEFAULT_NULL_TOKENS = {
    "",
    " ",
    "na",
    "n/a",
    "nan",
    "none",
    "null",
    "nil",
    "-",
    "--",
    "?",
    "unknown",
    "not available",
    "not_applicable",
    "missing",
}


EMAIL_RE = re.compile(r"^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$", re.I)
URL_RE = re.compile(r"^(https?://|www\.)\S+\.\S+$", re.I)
UUID_RE = re.compile(
    r"^[a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$",
    re.I,
)
PHONE_RE = re.compile(r"^\+?[\d\s().-]{7,}$")

# Bare-integer strings (e.g. "1", "1950", "3900") that pandas would happily
# parse as a year. Used to stop ID-like numeric columns from being
# misdetected as datetimes.
BARE_INT_RE = re.compile(r"^\d{1,4}$")


@dataclass
class ProfilerConfig:
    sample_bytes_for_detection: int = 64_000
    sample_values_per_column: int = 8
    top_k_values: int = 20
    max_pair_key_checks: int = 10
    high_missing_threshold: float = 0.40
    almost_all_missing_threshold: float = 0.95
    high_cardinality_threshold: float = 0.90
    low_cardinality_max_unique: int = 30
    numeric_success_threshold: float = 0.85
    datetime_success_threshold: float = 0.80
    boolean_success_threshold: float = 0.95
    outlier_iqr_multiplier: float = 1.5
    quantiles: Tuple[float, ...] = (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)
    null_tokens: set[str] = field(default_factory=lambda: set(DEFAULT_NULL_TOKENS))
    encoding_candidates: Tuple[str, ...] = (
        "utf-8-sig",
        "utf-8",
        "cp1252",
        "latin1",
    )

    # --- Caps added to keep profile JSON size bounded on real-world data ---
    max_years_listed: int = 20            # cap on datetime "years" sample
    max_parser_warnings: int = 50         # cap on raw CSV parser warnings
    max_column_name_issues: int = 200     # cap on column-name issue list
    bare_int_dominance_threshold: float = 0.5  # skip datetime parse if exceeded


def json_safe(value: Any) -> Any:
    """Convert numpy/pandas objects to JSON-safe values."""
    if value is None:
        return None

    if isinstance(value, (str, bool, int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return value

    if isinstance(value, (np.integer,)):
        return int(value)

    if isinstance(value, (np.floating,)):
        value = float(value)
        if math.isnan(value) or math.isinf(value):
            return None
        return value

    if isinstance(value, (np.bool_,)):
        return bool(value)

    if isinstance(value, (pd.Timestamp,)):
        if pd.isna(value):
            return None
        return value.isoformat()

    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]

    return str(value)


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def detect_encoding(path: Path, config: ProfilerConfig) -> Dict[str, Any]:
    raw = path.read_bytes()[: config.sample_bytes_for_detection]

    for enc in config.encoding_candidates:
        try:
            raw.decode(enc)
            return {
                "encoding": enc,
                "confidence": "heuristic",
                "errors": None,
            }
        except UnicodeDecodeError:
            continue

    return {
        "encoding": "latin1",
        "confidence": "fallback",
        "errors": "Could not confidently detect encoding. Falling back to latin1.",
    }


def detect_csv_dialect(path: Path, encoding: str, config: ProfilerConfig) -> Dict[str, Any]:
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        sample = f.read(config.sample_bytes_for_detection)

    try:
        dialect = csv.Sniffer().sniff(sample)
        has_header = csv.Sniffer().has_header(sample)
        return {
            "delimiter": dialect.delimiter,
            "quotechar": dialect.quotechar,
            "escapechar": dialect.escapechar,
            "doublequote": dialect.doublequote,
            "skipinitialspace": dialect.skipinitialspace,
            "lineterminator": repr(dialect.lineterminator),
            "has_header": bool(has_header),
            "detection_error": None,
        }
    except Exception as e:
        return {
            "delimiter": ",",
            "quotechar": '"',
            "escapechar": None,
            "doublequote": True,
            "skipinitialspace": False,
            "lineterminator": None,
            "has_header": True,
            "detection_error": str(e),
        }


def read_header(path: Path, encoding: str, dialect_info: Dict[str, Any]) -> List[str]:
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.reader(
            f,
            delimiter=dialect_info["delimiter"],
            quotechar=dialect_info["quotechar"] or '"',
            escapechar=dialect_info["escapechar"],
            doublequote=dialect_info["doublequote"],
            skipinitialspace=dialect_info["skipinitialspace"],
        )
        try:
            return next(reader)
        except StopIteration:
            return []


def read_csv_as_strings(
    path: Path,
    encoding: str,
    dialect_info: Dict[str, Any],
    config: ProfilerConfig,
) -> Tuple[pd.DataFrame, List[str], int]:
    """Returns (dataframe, capped parser warnings, total warning count)."""
    parser_warnings: List[str] = []
    total_warning_count = 0

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        df = pd.read_csv(
            path,
            sep=dialect_info["delimiter"],
            encoding=encoding,
            encoding_errors="replace",
            dtype="string",
            keep_default_na=False,
            na_filter=False,
            quotechar=dialect_info["quotechar"] or '"',
            escapechar=dialect_info["escapechar"],
            doublequote=dialect_info["doublequote"],
            skipinitialspace=dialect_info["skipinitialspace"],
            engine="python",
            on_bad_lines="warn",
        )

        total_warning_count = len(caught)
        for w in caught[: config.max_parser_warnings]:
            parser_warnings.append(str(w.message))

    return df, parser_warnings, total_warning_count


def normalize_name(name: str) -> str:
    name = str(name).strip().lower()
    name = re.sub(r"\s+", "_", name)
    name = re.sub(r"[^a-z0-9_]+", "_", name)
    name = re.sub(r"_+", "_", name)
    return name.strip("_")


def missing_mask(series: pd.Series, null_tokens: set[str]) -> pd.Series:
    s = series.astype("string")
    stripped = s.fillna("").str.strip().str.lower()
    return stripped.isin(null_tokens)


def safe_pct(num: int | float, den: int | float) -> float:
    if not den:
        return 0.0
    return round(float(num) / float(den), 6)


def describe_lengths(values: pd.Series) -> Dict[str, Any]:
    if values.empty:
        return {}

    lengths = values.astype(str).str.len()
    return {
        "min": int(lengths.min()),
        "max": int(lengths.max()),
        "mean": round(float(lengths.mean()), 4),
        "median": round(float(lengths.median()), 4),
        "p95": round(float(lengths.quantile(0.95)), 4),
    }


def parse_numeric(values: pd.Series) -> pd.Series:
    cleaned = (
        values.astype("string")
        .str.strip()
        .str.replace(",", "", regex=False)
        .str.replace("$", "", regex=False)
        .str.replace("€", "", regex=False)
        .str.replace("£", "", regex=False)
    )

    percent_mask = cleaned.str.endswith("%", na=False)
    cleaned = cleaned.str.replace("%", "", regex=False)

    numeric = pd.to_numeric(cleaned, errors="coerce")

    # Preserve actual percent information only as numeric value, not fraction.
    # Example: "12%" becomes 12.0, not 0.12.
    return numeric


def numeric_profile(values: pd.Series, config: ProfilerConfig) -> Dict[str, Any]:
    parsed = parse_numeric(values)
    valid = parsed.dropna()
    total = len(values)
    success_count = int(parsed.notna().sum())

    profile: Dict[str, Any] = {
        "parse_success_count": success_count,
        "parse_success_pct": safe_pct(success_count, total),
    }

    if valid.empty:
        return profile

    q = valid.quantile(list(config.quantiles))

    q1 = valid.quantile(0.25)
    q3 = valid.quantile(0.75)
    iqr = q3 - q1
    lower = q1 - config.outlier_iqr_multiplier * iqr
    upper = q3 + config.outlier_iqr_multiplier * iqr
    outlier_mask = (valid < lower) | (valid > upper)

    profile.update(
        {
            "min": float(valid.min()),
            "max": float(valid.max()),
            "mean": float(valid.mean()),
            "median": float(valid.median()),
            "std": float(valid.std(ddof=1)) if len(valid) > 1 else 0.0,
            "sum": float(valid.sum()),
            "zeros_count": int((valid == 0).sum()),
            "negative_count": int((valid < 0).sum()),
            "positive_count": int((valid > 0).sum()),
            "quantiles": {str(k): float(v) for k, v in q.items()},
            "iqr": float(iqr),
            "outlier_lower_bound": float(lower),
            "outlier_upper_bound": float(upper),
            "outlier_count": int(outlier_mask.sum()),
            "outlier_pct_of_valid": safe_pct(int(outlier_mask.sum()), len(valid)),
        }
    )

    return profile


def datetime_profile(
    values: pd.Series,
    config: ProfilerConfig,
    numeric_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Profiles a column for datetime-likeness.

    Safety/efficiency measures vs. the original implementation:
      1. Bare-integer guard: columns dominated by short bare-integer strings
         (e.g. IDs like "1", "1950", "3900") are NOT run through
         pd.to_datetime at all, since pandas will happily (and wrongly)
         interpret them as years. This avoids false-positive datetime
         detection on ID/numeric columns.
      2. Numeric short-circuit: if the column already parses as numeric
         above the configured success threshold, datetime parsing is
         skipped entirely. A column that's overwhelmingly numeric has no
         real chance of being the dataset's datetime column, and running
         pd.to_datetime anyway wastes time (slow per-element dateutil
         fallback) and produces noisy "Could not infer format" warnings.
      3. Bounded output: the "years" list is capped (years_sample) instead
         of emitting every unique year unbounded, which is what caused a
         pure ID column to dump ~2,900 entries into the profile JSON.
      4. The dateutil fallback UserWarning is suppressed locally, since
         coercion via errors="coerce" already handles unparseable values
         and the warning adds console noise without actionable signal.
    """
    s = values.astype("string").str.strip()
    total = len(s)

    if total == 0:
        return {"parse_success_count": 0, "parse_success_pct": 0.0}

    bare_int_frac = float(s.str.match(BARE_INT_RE, na=False).mean())
    if bare_int_frac > config.bare_int_dominance_threshold:
        return {
            "parse_success_count": 0,
            "parse_success_pct": 0.0,
            "skipped_reason": "bare_integer_dominant",
        }

    if numeric_info is not None and numeric_info.get("parse_success_pct", 0) >= config.numeric_success_threshold:
        return {
            "parse_success_count": 0,
            "parse_success_pct": 0.0,
            "skipped_reason": "numeric_dominant",
        }

    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Could not infer format",
            category=UserWarning,
        )
        parsed = pd.to_datetime(s, errors="coerce", utc=False)
    valid = parsed.dropna()
    success_count = int(parsed.notna().sum())

    profile: Dict[str, Any] = {
        "parse_success_count": success_count,
        "parse_success_pct": safe_pct(success_count, total),
    }

    if valid.empty:
        return profile

    years_full = sorted(int(x) for x in valid.dt.year.dropna().unique().tolist())

    profile.update(
        {
            "min": valid.min(),
            "max": valid.max(),
            "range_days": int((valid.max() - valid.min()).days),
            "unique_dates_count": int(valid.dt.date.nunique()),
            "years_count": len(years_full),
            "years_sample": years_full[: config.max_years_listed],
            "years_truncated": len(years_full) > config.max_years_listed,
        }
    )

    return profile


def boolean_profile(values: pd.Series) -> Dict[str, Any]:
    mapping = {
        "true": True,
        "false": False,
        "yes": True,
        "no": False,
        "y": True,
        "n": False,
        "1": True,
        "0": False,
        "t": True,
        "f": False,
    }

    normalized = values.astype("string").str.strip().str.lower()
    parsed = normalized.map(mapping)
    success_count = int(parsed.notna().sum())

    counts = parsed.value_counts(dropna=True).to_dict()

    return {
        "parse_success_count": success_count,
        "parse_success_pct": safe_pct(success_count, len(values)),
        "true_count": int(counts.get(True, 0)),
        "false_count": int(counts.get(False, 0)),
    }


def pattern_profile(values: pd.Series) -> Dict[str, Any]:
    s = values.astype("string").str.strip()
    total = len(s)

    if total == 0:
        return {}

    email_count = int(s.str.match(EMAIL_RE).sum())
    url_count = int(s.str.match(URL_RE).sum())
    uuid_count = int(s.str.match(UUID_RE).sum())
    phone_count = int(s.str.match(PHONE_RE).sum())

    return {
        "email_match_count": email_count,
        "email_match_pct": safe_pct(email_count, total),
        "url_match_count": url_count,
        "url_match_pct": safe_pct(url_count, total),
        "uuid_match_count": uuid_count,
        "uuid_match_pct": safe_pct(uuid_count, total),
        "phone_like_count": phone_count,
        "phone_like_pct": safe_pct(phone_count, total),
    }


def value_counts_profile(values: pd.Series, top_k: int) -> List[Dict[str, Any]]:
    vc = values.value_counts(dropna=False).head(top_k)
    total = len(values)

    return [
        {
            "value": str(index),
            "count": int(count),
            "pct": safe_pct(int(count), total),
        }
        for index, count in vc.items()
    ]


def infer_semantic_type(
    non_missing: pd.Series,
    numeric_info: Dict[str, Any],
    datetime_info: Dict[str, Any],
    boolean_info: Dict[str, Any],
    pattern_info: Dict[str, Any],
    unique_count: int,
    config: ProfilerConfig,
) -> str:
    total = len(non_missing)

    if total == 0:
        return "all_missing"

    if boolean_info.get("parse_success_pct", 0) >= config.boolean_success_threshold:
        return "boolean"

    if numeric_info.get("parse_success_pct", 0) >= config.numeric_success_threshold:
        return "numeric"

    if datetime_info.get("parse_success_pct", 0) >= config.datetime_success_threshold:
        return "datetime"

    if pattern_info.get("email_match_pct", 0) >= 0.80:
        return "email"

    if pattern_info.get("url_match_pct", 0) >= 0.80:
        return "url"

    if pattern_info.get("uuid_match_pct", 0) >= 0.80:
        return "uuid"

    if unique_count <= config.low_cardinality_max_unique:
        return "categorical"

    return "text"


def column_recommendations(
    column: str,
    profile: Dict[str, Any],
    config: ProfilerConfig,
) -> List[str]:
    recs: List[str] = []

    missing_pct = profile["missing_pct"]
    semantic_type = profile["semantic_type"]
    unique_pct = profile["unique_pct_non_missing"]

    if missing_pct >= config.almost_all_missing_threshold:
        recs.append("Column is almost entirely missing; consider dropping or reviewing source extraction.")
    elif missing_pct >= config.high_missing_threshold:
        recs.append("Column has high missingness; avoid naive imputation and check business meaning.")

    if profile["leading_trailing_whitespace_count"] > 0:
        recs.append("Trim leading/trailing whitespace.")

    if profile["blank_string_count"] > 0:
        recs.append("Standardize blank strings as nulls.")

    if profile["constant_non_missing"]:
        recs.append("Column is constant for non-missing values; consider dropping if not required.")

    if semantic_type == "numeric":
        recs.append("Cast to numeric after validating invalid numeric-like values.")
        if profile.get("numeric", {}).get("outlier_count", 0) > 0:
            recs.append("Review numeric outliers using IQR bounds before removing or capping.")

    if semantic_type == "datetime":
        recs.append("Parse to datetime and standardize timezone/date format.")

    if semantic_type == "categorical":
        recs.append("Standardize category labels, casing, and whitespace.")

    if semantic_type in {"email", "url", "uuid"}:
        recs.append(f"Validate and normalize {semantic_type} values.")

    if unique_pct >= config.high_cardinality_threshold:
        recs.append("High-cardinality column; check whether it is an ID, free text, or leakage-prone feature.")

    if profile["possible_id_column"]:
        recs.append("Possible ID/key column; preserve uniqueness and avoid using directly as ML feature.")

    return recs


def profile_column(
    df: pd.DataFrame,
    column: str,
    config: ProfilerConfig,
) -> Dict[str, Any]:
    s = df[column].astype("string")
    row_count = len(s)

    miss = missing_mask(s, config.null_tokens)
    non_missing = s[~miss].astype("string")
    stripped = s.fillna("").astype("string").str.strip()

    missing_count = int(miss.sum())
    blank_string_count = int((s.fillna("") == "").sum())
    whitespace_only_count = int((s.fillna("").str.len() > 0).sum() - (stripped.str.len() > 0).sum())

    unique_count = int(non_missing.nunique(dropna=False)) if len(non_missing) else 0
    unique_pct = safe_pct(unique_count, len(non_missing))

    numeric_info = numeric_profile(non_missing, config)
    datetime_info = datetime_profile(non_missing, config, numeric_info=numeric_info)
    boolean_info = boolean_profile(non_missing)
    patterns = pattern_profile(non_missing)

    semantic_type = infer_semantic_type(
        non_missing=non_missing,
        numeric_info=numeric_info,
        datetime_info=datetime_info,
        boolean_info=boolean_info,
        pattern_info=patterns,
        unique_count=unique_count,
        config=config,
    )

    top_values = value_counts_profile(non_missing, config.top_k_values)

    leading_trailing_whitespace_count = int(
        ((s.fillna("") != s.fillna("").str.strip()) & ~miss).sum()
    )

    normalized_name = normalize_name(column)

    possible_id = (
        missing_count == 0
        and unique_count == row_count
        and (
            normalized_name.endswith("_id")
            or normalized_name == "id"
            or "uuid" in normalized_name
            or semantic_type == "uuid"
        )
    )

    profile: Dict[str, Any] = {
        "name": column,
        "normalized_name": normalized_name,
        "pandas_raw_dtype": str(s.dtype),
        "semantic_type": semantic_type,
        "row_count": row_count,
        "missing_count": missing_count,
        "missing_pct": safe_pct(missing_count, row_count),
        "non_missing_count": int(row_count - missing_count),
        "blank_string_count": blank_string_count,
        "whitespace_only_count": whitespace_only_count,
        "unique_count_non_missing": unique_count,
        "unique_pct_non_missing": unique_pct,
        "duplicate_value_count_non_missing": max(int(len(non_missing) - unique_count), 0),
        "constant_non_missing": bool(unique_count == 1 and len(non_missing) > 0),
        "all_missing": bool(missing_count == row_count),
        "possible_id_column": bool(possible_id),
        "leading_trailing_whitespace_count": leading_trailing_whitespace_count,
        "length": describe_lengths(non_missing),
        "top_values": top_values,
        "sample_values": [str(x) for x in non_missing.head(config.sample_values_per_column).tolist()],
        "numeric": numeric_info,
        "datetime": datetime_info,
        "boolean": boolean_info,
        "patterns": patterns,
    }

    profile["recommendations"] = column_recommendations(column, profile, config)

    return json_safe(profile)


def profile_column_names(columns: List[str], config: ProfilerConfig) -> Dict[str, Any]:
    normalized = [normalize_name(c) for c in columns]

    duplicate_raw = sorted(
        [c for c in set(columns) if columns.count(c) > 1]
    )

    duplicate_normalized = sorted(
        [c for c in set(normalized) if normalized.count(c) > 1]
    )

    issues = []

    for col in columns:
        col_issues = []
        if str(col).strip() != str(col):
            col_issues.append("leading_or_trailing_whitespace")
        if str(col).strip() == "":
            col_issues.append("blank_column_name")
        if normalize_name(col) != str(col):
            col_issues.append("not_normalized")
        if col_issues:
            issues.append({"column": col, "issues": col_issues})

    issues_total = len(issues)
    issues_capped = issues[: config.max_column_name_issues]

    return {
        "raw_columns": columns,
        "normalized_columns": normalized,
        "duplicate_raw_column_names": duplicate_raw,
        "duplicate_normalized_column_names": duplicate_normalized,
        "column_name_issues": issues_capped,
        "column_name_issues_total": issues_total,
        "column_name_issues_truncated": issues_total > len(issues_capped),
    }


def find_candidate_keys(df: pd.DataFrame, config: ProfilerConfig) -> Dict[str, Any]:
    row_count = len(df)
    single_keys = []

    if row_count == 0:
        return {"single_column_keys": [], "two_column_keys_limited_check": []}

    for col in df.columns:
        s = df[col].astype("string")
        miss = missing_mask(s, config.null_tokens)
        if int(miss.sum()) == 0 and int(s.nunique(dropna=False)) == row_count:
            single_keys.append(str(col))

    two_column_keys = []
    candidate_cols = [
        col
        for col in df.columns
        if col not in single_keys
        and df[col].astype("string").nunique(dropna=False) / max(row_count, 1) > 0.20
    ][: config.max_pair_key_checks]

    for i, col1 in enumerate(candidate_cols):
        for col2 in candidate_cols[i + 1 :]:
            combo_unique = df[[col1, col2]].astype("string").drop_duplicates().shape[0]
            if combo_unique == row_count:
                two_column_keys.append([str(col1), str(col2)])
                if len(two_column_keys) >= config.max_pair_key_checks:
                    break
        if len(two_column_keys) >= config.max_pair_key_checks:
            break

    return {
        "single_column_keys": single_keys,
        "two_column_keys_limited_check": two_column_keys,
    }


def dataset_missing_summary(df: pd.DataFrame, config: ProfilerConfig) -> Dict[str, Any]:
    if df.empty:
        return {
            "total_missing_cells": 0,
            "total_cells": 0,
            "missing_cell_pct": 0.0,
            "rows_with_any_missing": 0,
            "rows_with_all_missing": 0,
        }

    miss_df = df.apply(lambda col: missing_mask(col, config.null_tokens))
    row_missing_counts = miss_df.sum(axis=1)

    return {
        "total_missing_cells": int(miss_df.to_numpy().sum()),
        "total_cells": int(df.shape[0] * df.shape[1]),
        "missing_cell_pct": safe_pct(int(miss_df.to_numpy().sum()), df.shape[0] * df.shape[1]),
        "rows_with_any_missing": int((row_missing_counts > 0).sum()),
        "rows_with_all_missing": int((row_missing_counts == df.shape[1]).sum()),
        "row_missing_count_distribution": {
            str(int(k)): int(v)
            for k, v in row_missing_counts.value_counts().sort_index().to_dict().items()
        },
    }


def duplicate_summary(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {
            "full_duplicate_rows": 0,
            "full_duplicate_pct": 0.0,
            "duplicate_row_indices_sample": [],
        }

    duplicated = df.duplicated(keep=False)
    duplicate_count = int(duplicated.sum())

    return {
        "full_duplicate_rows": duplicate_count,
        "full_duplicate_pct": safe_pct(duplicate_count, len(df)),
        "duplicate_row_indices_sample": [
            int(i) for i in np.where(duplicated.to_numpy())[0][:20].tolist()
        ],
    }


def build_agent_summary(profile: Dict[str, Any]) -> Dict[str, Any]:
    columns = profile["columns"]

    return {
        "dataset_shape": profile["shape"],
        "total_missing_cells": profile["missing_summary"]["total_missing_cells"],
        "missing_cell_pct": profile["missing_summary"]["missing_cell_pct"],
        "duplicate_rows": profile["duplicates"]["full_duplicate_rows"],
        "possible_key_columns": profile["candidate_keys"]["single_column_keys"],
        "high_missing_columns": [
            c["name"] for c in columns if c["missing_pct"] >= 0.40
        ],
        "almost_all_missing_columns": [
            c["name"] for c in columns if c["missing_pct"] >= 0.95
        ],
        "constant_columns": [
            c["name"] for c in columns if c["constant_non_missing"]
        ],
        "possible_id_columns": [
            c["name"] for c in columns if c["possible_id_column"]
        ],
        "numeric_columns": [
            c["name"] for c in columns if c["semantic_type"] == "numeric"
        ],
        "datetime_columns": [
            c["name"] for c in columns if c["semantic_type"] == "datetime"
        ],
        "categorical_columns": [
            c["name"] for c in columns if c["semantic_type"] == "categorical"
        ],
        "text_columns": [
            c["name"] for c in columns if c["semantic_type"] == "text"
        ],
        "columns_requiring_attention": [
            {
                "column": c["name"],
                "semantic_type": c["semantic_type"],
                "recommendations": c["recommendations"],
            }
            for c in columns
            if c["recommendations"]
        ],
    }


def profile_csv(
    csv_path: str | Path,
    output_path: Optional[str | Path] = None,
    config: Optional[ProfilerConfig] = None,
) -> Dict[str, Any]:
    config = config or ProfilerConfig()
    path = Path(csv_path)

    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    if not path.is_file():
        raise ValueError(f"Path is not a file: {path}")

    stat = path.stat()

    encoding_info = detect_encoding(path, config)
    encoding = encoding_info["encoding"]

    dialect_info = detect_csv_dialect(path, encoding, config)
    raw_header = read_header(path, encoding, dialect_info)

    df, parser_warnings, total_warning_count = read_csv_as_strings(path, encoding, dialect_info, config)

    profile: Dict[str, Any] = {
        "profile_version": "1.1.0",
        "file": {
            "path": str(path.resolve()),
            "name": path.name,
            "extension": path.suffix.lower(),
            "size_bytes": int(stat.st_size),
            "modified_time_epoch": int(stat.st_mtime),
            "sha256": file_sha256(path),
        },
        "read_settings": {
            "encoding": encoding_info,
            "csv_dialect": dialect_info,
            "parser_warnings": parser_warnings,
            "parser_warnings_total": total_warning_count,
            "parser_warnings_truncated": total_warning_count > len(parser_warnings),
            "raw_header": raw_header,
        },
        "shape": {
            "rows": int(df.shape[0]),
            "columns": int(df.shape[1]),
        },
        "memory": {
            "dataframe_memory_bytes": int(df.memory_usage(deep=True).sum()),
        },
        "column_names": profile_column_names([str(c) for c in df.columns], config),
        "missing_summary": dataset_missing_summary(df, config),
        "duplicates": duplicate_summary(df),
        "candidate_keys": find_candidate_keys(df, config),
        "columns": [],
    }

    for col in df.columns:
        profile["columns"].append(profile_column(df, str(col), config))

    semantic_counts = {}
    for col_profile in profile["columns"]:
        semantic_type = col_profile["semantic_type"]
        semantic_counts[semantic_type] = semantic_counts.get(semantic_type, 0) + 1

    profile["semantic_type_counts"] = semantic_counts
    profile["agent_summary"] = build_agent_summary(profile)

    profile = json_safe(profile)

    if output_path:
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")

    return profile


def main() -> None:
    parser = argparse.ArgumentParser(description="Production-grade CSV dataset profiler.")
    parser.add_argument("csv_path", help="Path to CSV file.")
    parser.add_argument("--out", default="dataset_profile.json", help="Output JSON path.")
    parser.add_argument("--top-k", type=int, default=20, help="Top values per column.")
    parser.add_argument("--sample-values", type=int, default=8, help="Sample values per column.")
    parser.add_argument("--max-years-listed", type=int, default=20, help="Max distinct years listed per datetime column.")

    args = parser.parse_args()

    config = ProfilerConfig(
        top_k_values=args.top_k,
        sample_values_per_column=args.sample_values,
        max_years_listed=args.max_years_listed,
    )

    profile = profile_csv(args.csv_path, args.out, config=config)

    print(json.dumps(profile["agent_summary"], indent=2, ensure_ascii=False))
    print(f"\nFull profile saved to: {args.out}")


if __name__ == "__main__":
    main()

# -----------------------------------------------------------------------------
# LangChain tool wrapper
# Existing profiler code above is unchanged.
# Pass a CSV file path and receive the complete profile as a JSON string.
# -----------------------------------------------------------------------------
from langchain.tools import tool


@tool("profile_csv_dataset")
def profile_csv_dataset(csv_path: str) -> str:
    """Profile a CSV dataset and return the complete data-quality report as JSON.

    Args:
        csv_path: Path to the CSV dataset that should be profiled.

    Returns:
        A JSON string containing the complete dataset profile.
    """
    try:
        profile = profile_csv(csv_path=csv_path)
        return json.dumps(profile, ensure_ascii=False, allow_nan=False)
    except Exception as error:
        return json.dumps(
            {
                "status": "error",
                "error_type": type(error).__name__,
                "message": str(error),
            },
            ensure_ascii=False,
            allow_nan=False,
        )