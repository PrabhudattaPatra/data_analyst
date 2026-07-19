---
name: data-cleaning-best-practices
description: Industry-standard best practices for cleaning and pre-processing tabular/CSV datasets before they are considered production-ready. Use this skill whenever a dataset profile (missing values, duplicates, ID columns, numeric/categorical/boolean/datetime classification, outliers, high-cardinality columns, column-name issues) needs to be turned into a cleaning plan or cleaning script. Trigger this any time the user mentions data cleaning, data quality, preprocessing a CSV/dataset, fixing a messy dataset, making a dataset "production-ready," handling missing values, outliers, duplicates, or standardizing categorical/boolean columns, even if they don't explicitly ask for "best practices."
---

# Data Cleaning Best Practices

Maps common data-quality problems (the kind surfaced by a CSV/dataset profiler) to the actual industry-standard remedy, including the tradeoffs that distinguish "quick fix" from "production-grade." Use this as a decision reference when turning a dataset profile into a cleaning plan or cleaning script, not as a one-size-fits-all checklist — several sections explicitly call out where judgment or a business-rule input is required instead of a mechanical fix.

## How to use this skill

1. Get a dataset profile (column types, missing %, cardinality, outlier bounds, etc.) — e.g. from a profiler script.
2. For each column/problem flagged, find the matching section below.
3. Apply the recommended remedy, but check the "do NOT just" callouts — these are the most common shortcuts that pass code review but fail in production.
4. Where a section says a business rule or downstream use case is required, do not guess — ask, or make the assumption explicit and documented.

---

## 1. Missing values

Do NOT just drop rows or fill with mean/mode without first classifying *why* the data is missing:

- **MCAR** (missing completely at random) — safe to impute simply.
- **MAR** (missing at random, correlated with another column, e.g. ratings missing more often for one category) — impute conditionally, or flag for review.
- **MNAR** (missing not at random, e.g. people with extreme values are likelier to skip the field) — naive imputation will bias the data; needs explicit handling or domain input.

Thresholds (industry convention, tune to context):
- **< ~5% missing**: simple imputation is broadly accepted — median for skewed numeric columns, mode for categorical.
- **5–40% missing**: prefer multiple imputation (e.g. MICE, `sklearn.impute.IterativeImputer`) over single-value fill, since single imputation understates variance and biases downstream models.
- **≥ 40% missing** (`high_missing_columns`): avoid naive imputation; flag for business review before deciding to impute or drop.
- **≥ 95% missing** (`almost_all_missing_columns`): drop the column. Imputing 95% of a column manufactures data, it doesn't recover it.

Always add a missingness indicator column (e.g. `review_rating_was_missing: bool`) alongside any imputed column. The fact that a value was missing is often itself predictive, and single imputation alone destroys that signal.

## 2. Duplicate rows

Exact-duplicate detection (full row match) is necessary but not sufficient. For unkeyed, merged, or scraped data, also run fuzzy/near-duplicate detection (e.g. `recordlinkage`, `dedupe`) to catch the same entity recorded with minor differences (typo'd name, reformatted address). If the dataset has a reliable primary key (e.g. a `customer_id` with 100% uniqueness and no missing values), exact dedup is generally sufficient since the key itself prevents most duplication.

## 3. ID / key columns

Do NOT feed raw ID columns into ML models as features — this risks leakage and overfitting (the model memorizes IDs instead of learning patterns).

- Preserve the ID for joins, traceability, and as a row index.
- Exclude it from the feature matrix entirely.
- If ID ordering plausibly encodes real information (e.g. sequential signup order correlating with a cohort effect), derive an explicit feature from it (`signup_cohort`) rather than using the raw ID.

## 4. Numeric columns / type casting

Do NOT silently coerce with `pd.to_numeric(errors='coerce')` and move on — this turns bad values into NaN with no record that anything went wrong.

Industry standard is a typed schema contract enforced at ingestion, using a validation library (`pandera`, `pydantic`, `Great Expectations`, `Deequ`). Define expected dtype, allowed range, and nullability per column; have the pipeline fail loudly (raise/alert) when real data violates the contract, rather than coercing quietly. This catches bad data at the door instead of letting it corrupt everything downstream.

## 5. Outliers

This is one of the more contested areas — flagging and removing are NOT the same decision.

- IQR-based flagging (1.5× IQR beyond Q1/Q3) is a reasonable detection heuristic, not an automatic deletion rule.
- Default to reviewing flagged outliers, not auto-dropping them, unless there's a known data-entry error (e.g. age = 999). A $5,000 purchase isn't necessarily wrong.
- For modeling, prefer winsorizing (capping at a percentile bound) over deleting rows outright — deletion can bias the sample if the "outliers" are legitimate extreme values.
- Prefer robust scalers (`RobustScaler`, median/IQR-based normalization) over z-score-based outlier handling for skewed real-world distributions (purchase amounts, income, etc.).
- In regulated or financial contexts, outlier-handling decisions should be logged and reviewable ("capped at p99 on 2024-03-01") rather than silent script behavior.

## 6. Categorical standardization (casing, whitespace, label variants)

Do NOT scatter ad hoc `.str.lower().str.strip()` calls through the codebase — this has to be re-derived every time and drifts between pipelines.

- Build a canonical mapping / lookup table (e.g. `{"ny": "New York", "New york": "New York"}`), version it, and apply it consistently everywhere the column is used.
- For closed, small category sets (e.g. `Season`, `Size`), enforce an explicit enum/categorical dtype with the allowed values defined upfront — any unexpected new value should trigger a validation failure, not silently become a new category.
- For open-ended or messy free text with many near-duplicate variants, use a discovery tool first (`OpenRefine`, fuzzy matching via `rapidfuzz`/`thefuzz`) to find the clusters before deciding the canonical mapping — don't hand-write the mapping blind.

## 7. Boolean-like columns (Yes/No, True/False, Y/N)

Map explicitly via a defined dictionary (`{"Yes": True, "No": False}`) rather than relying on automatic type inference, and validate that no unexpected third value exists (a stray "Maybe" or blank should fail validation, not get silently coerced). This is usually folded into the same schema contract from section 4, not handled as a separate ad hoc step.

## 8. High-cardinality / free-text columns

Treatment depends entirely on downstream use — do not pick an encoding without knowing the use case:

- For modeling, prefer target encoding, frequency encoding, or embeddings over one-hot encoding for high-cardinality categoricals (e.g. 50 US states) — one-hot blows up dimensionality.
- If the column is hierarchical (state → region → country), consider enriching it by joining a reference table to add a lower-cardinality derived column (`region`), which is often both more compact and more predictive.
- Genuinely free text (reviews, comments) is not a structured-cleaning problem — it goes through NLP preprocessing (tokenization, embeddings) as a separate pipeline stage, not the same cleaning logic as categorical columns.

## 9. Column name normalization

Low-controversy: snake_case, no spaces, no special characters, applied once at ingestion and version-controlled as part of the schema. (snake_case vs. camelCase is the only real debate, and it's typically dictated by the downstream system/ecosystem, not a data-quality concern.)

## 10. Continuous validation (the step a one-off cleaning script misses)

The single biggest gap between "I cleaned the dataset once" and production-ready: data validation must be continuous, not a one-time pass.

Encode the rules discovered during profiling (e.g. "Age must be 18–70," "Category must be one of {Clothing, Footwear, Accessories, Outerwear}," "Review Rating must be 2.5–5.0 or null") as persistent automated checks using `Great Expectations`, `pandera`, `dbt tests`, or `Deequ`. Run these checks every time new data lands, so that a future batch with corrupted data (negative ages, a fifth unexpected category, malformed ratings) is caught immediately rather than silently propagating into reports or models.

---

## Quick-reference table

| Problem | Quick/naive fix (avoid in production) | Industry-standard fix |
|---|---|---|
| Missing values | Drop rows, or fill blindly with mean/mode | Classify MCAR/MAR/MNAR; threshold-based imputation; add missingness indicator |
| Duplicate rows | Exact-match dedup only | Exact dedup + fuzzy/near-duplicate detection for unkeyed data |
| ID columns | Use as a model feature | Keep as key/index only; exclude from feature matrix |
| Numeric casting | Silent `errors='coerce'` | Schema contract (pandera/pydantic) that fails loudly on violation |
| Outliers | Auto-delete beyond IQR bounds | Flag, review, winsorize; use robust scalers |
| Categorical labels | Inline `.str.lower().strip()` everywhere | Versioned canonical mapping table; enum dtype for closed sets |
| Boolean-like columns | Let pandas infer type | Explicit Yes/No → True/False dictionary + validate no third value |
| High-cardinality categoricals | One-hot encode everything | Target/frequency encoding, embeddings, or hierarchy enrichment |
| Column names | Leave as-is or fix ad hoc | snake_case once at ingestion, version-controlled |
| Data quality over time | One-time cleaning script | Persistent automated validation (Great Expectations/pandera/dbt tests) on every new batch |