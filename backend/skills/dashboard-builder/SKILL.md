---
name: dashboard-builder
description: Use this skill whenever the agent needs to turn query results or a dataset into a premium, next-generation HTML dashboard — not a plain grid of cards and static charts. Covers a bento-style asymmetric layout, glassmorphic surfaces, animated count-up KPIs with inline sparklines, gradient-fill charts, radial gauges, calendar heatmaps, and staggered entrance motion, all built on a fixed design-token system so output stays consistent across runs. Always follow this skill for dashboard output instead of improvising layout or styling from scratch.
---

# Dashboard Builder — Advanced Tier

There are two failure modes for an LLM building dashboards: **bland** (uniform grid of flat cards, static bar charts, nothing moves) and **inconsistent** (a different palette and layout every time). This skill fixes both at once. It gives you a richer visual and interaction vocabulary — motion, depth, gradients, gauges, heatmaps — but the vocabulary itself is fixed. You're not designing from scratch each time; you're composing from a known set of premium primitives.

**The one discipline that makes this work: pick ONE signature moment per dashboard, not five.** A hero KPI with an ambient glow and sparkline, or a full-bleed gradient area chart, or a radial gauge — one bold thing the eye lands on first. Everything else stays quiet: glass surfaces, subtle motion, restrained color. Applying every effect to every widget is what makes AI-built dashboards look busy instead of premium. Effects are a scarce resource — spend them once.

Pipeline: **Pick a theme → Lay out the bento grid → Map data to the widget vocabulary → Choose one signature moment → Build from the template → Run the checklist.**

---

## Step 1: Pick one theme

Same three systems as before, extended with tokens for glass, glow, and gradients. Pick exactly one, use its variables everywhere, no hardcoded hex codes elsewhere.

```css
/* ─── Theme A: Slate Analytical (default) ─── */
:root {
  --bg: #10151f; --surface: #1a2233; --glass: rgba(26,34,51,0.55);
  --border: #2c3648; --text: #e8ecf4; --text-dim: #8b96ab;
  --accent: #5eead4; --accent-2: #a78bfa; --glow: rgba(94,234,212,0.35);
  --good: #4ade80; --bad: #f87171; --warn: #fbbf24;
  --font-ui: 'Inter', system-ui, sans-serif; --font-mono: 'IBM Plex Mono', monospace;
  --radius: 16px; --blur: 14px;
}

/* ─── Theme B: Paper Light ─── */
:root {
  --bg: #f5f6f8; --surface: #ffffff; --glass: rgba(255,255,255,0.65);
  --border: #e2e5eb; --text: #1a2233; --text-dim: #64708a;
  --accent: #2f6fed; --accent-2: #0d9488; --glow: rgba(47,111,237,0.18);
  --good: #16a34a; --bad: #dc2626; --warn: #d97706;
  --font-ui: 'Inter', system-ui, sans-serif; --font-mono: 'IBM Plex Mono', monospace;
  --radius: 16px; --blur: 10px;
}

/* ─── Theme C: Midnight Signal ─── */
:root {
  --bg: #0b0d12; --surface: #14171e; --glass: rgba(20,23,30,0.6);
  --border: #262b36; --text: #f4f1ea; --text-dim: #8d8a80;
  --accent: #f5b942; --accent-2: #7dd3fc; --glow: rgba(245,185,66,0.3);
  --good: #4ade80; --bad: #f87171; --warn: #f5b942;
  --font-ui: 'Inter', system-ui, sans-serif; --font-display: 'Fraunces', Georgia, serif;
  --font-mono: 'IBM Plex Mono', monospace; --radius: 16px; --blur: 14px;
}
```

State the choice out loud before building. Slate Analytical is the default for internal/product data, Paper Light for anything shared externally, Midnight Signal when a handful of numbers need to feel weighty (finance, revenue, exec KPIs).

## Step 2: Lay out the bento grid, not a uniform row

Uniform equal-width cards read as a template. A bento grid — mixed spans, one dominant cell — reads as designed. Fixed structure, so it stays consistent:

```
┌─────────────────────────────────────────────────────────┐
│  header · title/subtitle                    [filter pills]│
├─────────────────────────────────────────────────────────┤
│  [ HERO KPI, span-2, glow+sparkline ]  [KPI]  [KPI]      │  ← 4-col grid
├─────────────────────────────────────────────────────────┤
│  [   Primary chart, span-2/3, gradient fill   ]  [gauge] │
├─────────────────────────────────────────────────────────┤
│  [ chart, span-1 ]  [ chart, span-1 ]  [ heatmap, span-2]│
├─────────────────────────────────────────────────────────┤
│  [ sortable/searchable table, span-4, optional ]         │
└─────────────────────────────────────────────────────────┘
```

Budget stays the same: 6-9 widgets. What changes is that cells vary in size — one span-2 hero, the rest span-1 — instead of every card being identical.

## Step 3: The widget vocabulary

Keep the basics from the standard tier (line, bar, doughnut, table) and add these for the advanced tier:

| Widget | When | What makes it "advanced" |
|---|---|---|
| **Hero KPI** | The single most important number | Animated count-up on load, inline sparkline with gradient fill under the line, optional ambient glow behind it — reserve the glow for this one card only |
| **Gradient area chart** | Metric over time, especially the primary chart | Line chart with a canvas gradient fill fading to transparent, not a flat color |
| **Radial gauge** | A metric with a clear target/max (quota attainment, capacity, completion %) | Half- or full-circle doughnut trick — reads instantly, more distinctive than another bar |
| **Calendar heatmap** | Activity by day/hour (logins, orders, commits) | CSS grid of cells shaded by intensity — the GitHub-contributions pattern, very legible for time-of-day/day-of-week patterns |
| **Sortable/searchable table** | Row-level detail | Same as before — still the right tool for detail, don't reach for a chart here |

Keep the standard-tier rules too: cap category axes at 8-10, bucket long tails as "Other," never chart a single number when a KPI card says it better.

## Step 4: Motion and depth — apply once, apply deliberately

- **Staggered entrance** — cards fade + rise in on load, each delayed ~60ms after the last. Cheap, and it's the single biggest "this feels alive" signal.
- **Count-up numbers** — animate KPI values from 0 to their real value over ~900ms with ease-out. Never animate table cells or axis labels — only the 1-3 numbers meant to draw the eye.
- **Hover lift** — cards lift 2-3px with a soft shadow on hover. Apply to every card uniformly (this one's fine everywhere, it's subtle).
- **Glow** — exactly one ambient radial-gradient glow per dashboard, behind the hero KPI. Not behind every card — that flattens the hierarchy it's supposed to create.
- **Smooth filter transitions** — when a filter changes, update existing Chart.js instances via `chart.data = ...; chart.update()` rather than destroy-and-recreate, so bars/lines animate to their new values instead of popping.
- **Filter pills** — style single-select filters as a segmented pill group with a glowing active state instead of a plain `<select>`, when there are ≤5 options. Use a native `<select>` when there are more.

## Step 5: Build from this template

```html
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.4/chart.umd.min.js"></script>
<style>
:root {
  --bg: #10151f; --surface: #1a2233; --glass: rgba(26,34,51,0.55);
  --border: #2c3648; --text: #e8ecf4; --text-dim: #8b96ab;
  --accent: #5eead4; --accent-2: #a78bfa; --glow: rgba(94,234,212,0.35);
  --good: #4ade80; --bad: #f87171; --warn: #fbbf24;
  --font-ui: 'Inter', system-ui, sans-serif; --font-mono: 'IBM Plex Mono', monospace;
  --radius: 16px; --blur: 14px;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: var(--font-ui); background: var(--bg); color: var(--text); padding: 28px; }
header { position: relative; display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 12px; margin-bottom: 22px; }
h1 { font-size: 1.5rem; margin: 0 0 2px 0; }
.subtitle { color: var(--text-dim); font-size: 0.85rem; }

.filter-bar { display: flex; gap: 8px; flex-wrap: wrap; }
.pill { background: var(--glass); border: 1px solid var(--border); color: var(--text-dim); border-radius: 999px;
  padding: 6px 14px; font-size: 0.8rem; cursor: pointer; transition: all .2s ease; backdrop-filter: blur(var(--blur)); }
.pill.active { color: var(--accent); border-color: var(--accent); box-shadow: 0 0 12px var(--glow); }
.filter-bar select, .filter-bar input[type=date] {
  background: var(--glass); border: 1px solid var(--border); color: var(--text); border-radius: 999px;
  padding: 6px 12px; font-size: 0.8rem; backdrop-filter: blur(var(--blur)); }

.bento { display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 16px; }
.card {
  background: var(--glass); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 18px; min-width: 0; position: relative; overflow: hidden;
  backdrop-filter: blur(var(--blur));
  animation: riseIn .5s ease both;
  transition: transform .25s ease, box-shadow .25s ease;
}
.card:hover { transform: translateY(-3px); box-shadow: 0 10px 28px rgba(0,0,0,0.28); }
@keyframes riseIn { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
.span-2 { grid-column: span 2; } .span-4 { grid-column: span 4; }

.card h3 { margin: 0 0 10px 0; font-size: 0.9rem; font-weight: 600; color: var(--text-dim); text-transform: uppercase; letter-spacing: .03em; }
.kpi-value { font-family: var(--font-mono); font-variant-numeric: tabular-nums; font-size: 2rem; font-weight: 700; }
.kpi-hero .kpi-value { font-size: 2.6rem; }
.kpi-delta { font-size: 0.8rem; margin-top: 4px; }
.kpi-delta.up { color: var(--good); } .kpi-delta.down { color: var(--bad); }
.glow { position: absolute; inset: -40% -40% auto auto; width: 220px; height: 220px;
  background: radial-gradient(circle, var(--glow), transparent 70%); pointer-events: none; z-index: 0; }
.sparkline { position: absolute; bottom: 0; left: 0; width: 100%; height: 44px; opacity: .8; }

.empty-state { color: var(--text-dim); font-size: 0.85rem; padding: 30px 0; text-align: center; }

.gauge-wrap { position: relative; display: flex; align-items: center; justify-content: center; }
.gauge-label { position: absolute; text-align: center; }
.gauge-label .big { font-family: var(--font-mono); font-size: 1.4rem; font-weight: 700; }
.gauge-label .small { font-size: 0.7rem; color: var(--text-dim); }

.heatmap-grid { display: grid; gap: 3px; }
.heatmap-cell { border-radius: 3px; aspect-ratio: 1; }

table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
th { cursor: pointer; color: var(--text-dim); font-weight: 600; user-select: none; }
.table-search { margin-bottom: 10px; width: 100%; max-width: 260px; background: var(--glass); border: 1px solid var(--border);
  color: var(--text); border-radius: 999px; padding: 6px 14px; backdrop-filter: blur(var(--blur)); }

@media (max-width: 800px) { .span-2, .span-4 { grid-column: span 4; } }
</style>
</head>
<body>
  <header>
    <div><h1>__TITLE__</h1><div class="subtitle">__SUBTITLE__</div></div>
    <div class="filter-bar" id="filterBar"></div>
  </header>
  <div class="bento" id="bento"></div>
  <div class="card span-4" id="tableCard" style="display:none;">
    <h3 id="tableTitle"></h3>
    <input class="table-search" id="tableSearch" placeholder="Search…">
    <div style="overflow-x:auto;"><table id="dataTable"></table></div>
  </div>

<script>
/* ── DATA CONTRACT ──
kpis:    [{ label, raw, prefix, suffix, decimals, delta, direction, sparkline?: number[], hero?: true, span?: 1|2 }]
charts:  [{ id, type: 'line'|'bar'|'doughnut'|'gauge'|'heatmap', title, span?: 1|2|4, filterKey?,
            // line/bar/doughnut:
            labels?, datasets?: [{label, data}],
            // gauge:
            value?, max?, unitLabel?,
            // heatmap:
            rowLabels?, colLabels?, matrix?: number[][]  }]
table:   { title, columns: [{key,label}], rows: [{...}] } or null
filters: [{ key, label, type: 'pill'|'select'|'date', options?: [] }]
*/
const DATA = __DATA_JSON__;
const css = getComputedStyle(document.documentElement);
const cAccent = css.getPropertyValue('--accent').trim();
const cAccent2 = css.getPropertyValue('--accent-2').trim();
const cText = css.getPropertyValue('--text').trim();
const cTextDim = css.getPropertyValue('--text-dim').trim();
const cBorder = css.getPropertyValue('--border').trim();
const cGood = css.getPropertyValue('--good').trim();
const series = [cAccent, cAccent2, '#fbbf24', '#f87171', '#60a5fa'];

const state = { filters: {} };
let chartInstances = {};

const fmtNum = (n, decimals = 0) => Number(n).toLocaleString(undefined, { minimumFractionDigits: decimals, maximumFractionDigits: decimals });

function animateCount(el, k) {
  const start = performance.now(), dur = 900;
  const ease = t => 1 - Math.pow(1 - t, 3);
  function step(now) {
    const t = Math.min((now - start) / dur, 1);
    el.textContent = (k.prefix || '') + fmtNum(k.raw * ease(t), k.decimals || 0) + (k.suffix || '');
    if (t < 1) requestAnimationFrame(step);
  }
  requestAnimationFrame(step);
}

function drawSparkline(canvas, data, color) {
  if (!data || data.length < 2) return;
  const dpr = 2, w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext('2d'); ctx.scale(dpr, dpr);
  const min = Math.min(...data), max = Math.max(...data) || 1;
  const pts = data.map((v, i) => [i / (data.length - 1) * w, h - ((v - min) / (max - min || 1)) * (h - 4) - 2]);
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, color + '55'); grad.addColorStop(1, color + '00');
  ctx.beginPath(); ctx.moveTo(pts[0][0], h);
  pts.forEach(p => ctx.lineTo(p[0], p[1]));
  ctx.lineTo(pts[pts.length - 1][0], h); ctx.closePath();
  ctx.fillStyle = grad; ctx.fill();
  ctx.beginPath(); pts.forEach((p, i) => i ? ctx.lineTo(...p) : ctx.moveTo(...p));
  ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.stroke();
}

function buildFilterBar() {
  const bar = document.getElementById('filterBar');
  (DATA.filters || []).forEach(f => {
    if (f.type === 'date') {
      const el = document.createElement('input'); el.type = 'date'; el.className = 'pill-input';
      el.addEventListener('change', () => { state.filters[f.key] = el.value || null; renderAll(); });
      bar.appendChild(el);
    } else if (f.type === 'pill' && f.options.length <= 5) {
      const group = document.createElement('div'); group.style.display = 'flex'; group.style.gap = '6px';
      const all = document.createElement('button'); all.className = 'pill active'; all.textContent = f.label + ': All';
      all.onclick = () => setPill(f.key, null, group);
      group.appendChild(all);
      f.options.forEach(o => {
        const btn = document.createElement('button'); btn.className = 'pill'; btn.textContent = o;
        btn.onclick = () => setPill(f.key, o, group);
        group.appendChild(btn);
      });
      bar.appendChild(group);
    } else {
      const el = document.createElement('select');
      el.innerHTML = `<option value="">${f.label}: All</option>` + f.options.map(o => `<option>${o}</option>`).join('');
      el.addEventListener('change', () => { state.filters[f.key] = el.value || null; renderAll(); });
      bar.appendChild(el);
    }
  });
}
function setPill(key, val, group) {
  state.filters[key] = val;
  [...group.children].forEach(b => b.classList.toggle('active', b.textContent.includes(val || 'All')));
  renderAll();
}

function renderKPI(k, i) {
  const card = document.createElement('div');
  card.className = `card ${k.hero ? 'kpi-hero' : ''} span-${k.span || (k.hero ? 2 : 1)}`;
  card.style.animationDelay = (i * 60) + 'ms';
  card.innerHTML = `${k.hero ? '<div class="glow"></div>' : ''}
    <h3>${k.label}</h3>
    <div class="kpi-value">0</div>
    ${k.delta ? `<div class="kpi-delta ${k.direction}">${k.delta}</div>` : ''}
    ${k.sparkline ? '<canvas class="sparkline"></canvas>' : ''}`;
  document.getElementById('bento').appendChild(card);
  animateCount(card.querySelector('.kpi-value'), k);
  if (k.sparkline) drawSparkline(card.querySelector('.sparkline'), k.sparkline, k.direction === 'down' ? cAccent : cAccent);
}

function renderGauge(chart, i) {
  const card = document.createElement('div');
  card.className = `card span-${chart.span || 1}`;
  card.style.animationDelay = (i * 60) + 'ms';
  card.innerHTML = `<h3>${chart.title}</h3>
    <div class="gauge-wrap"><canvas id="${chart.id}" width="160" height="160"></canvas>
      <div class="gauge-label"><div class="big">${fmtNum(chart.value)}${chart.unitLabel || ''}</div>
        <div class="small">of ${fmtNum(chart.max)}${chart.unitLabel || ''}</div></div></div>`;
  document.getElementById('bento').appendChild(card);
  const pct = Math.min(chart.value / chart.max, 1);
  chartInstances[chart.id] = new Chart(document.getElementById(chart.id), {
    type: 'doughnut',
    data: { datasets: [{ data: [pct, 1 - pct], backgroundColor: [cAccent, cBorder], borderWidth: 0 }] },
    options: { cutout: '78%', rotation: -90, circumference: 360, plugins: { legend: { display: false }, tooltip: { enabled: false } } }
  });
}

function renderHeatmap(chart, i) {
  const card = document.createElement('div');
  card.className = `card span-${chart.span || 2}`;
  card.style.animationDelay = (i * 60) + 'ms';
  const max = Math.max(...chart.matrix.flat());
  card.innerHTML = `<h3>${chart.title}</h3>
    <div class="heatmap-grid" style="grid-template-columns: auto repeat(${chart.colLabels.length}, 1fr);">
      <div></div>${chart.colLabels.map(c => `<div style="font-size:.65rem;color:var(--text-dim);text-align:center;">${c}</div>`).join('')}
      ${chart.rowLabels.map((r, ri) => `<div style="font-size:.65rem;color:var(--text-dim);align-self:center;">${r}</div>` +
        chart.matrix[ri].map(v => `<div class="heatmap-cell" style="background:${cAccent}${Math.round((v / max) * 220 + 20).toString(16).padStart(2, '0')}"></div>`).join('')).join('')}
    </div>`;
  document.getElementById('bento').appendChild(card);
}

function renderStandardChart(chart, i) {
  const card = document.createElement('div');
  card.className = `card span-${chart.span || 1}`;
  card.style.animationDelay = (i * 60) + 'ms';
  const hasData = chart.labels && chart.labels.length > 0;
  card.innerHTML = `<h3>${chart.title}</h3>` + (hasData ? `<canvas id="${chart.id}"></canvas>` : `<div class="empty-state">No data for this selection</div>`);
  document.getElementById('bento').appendChild(card);
  if (!hasData) return;

  chartInstances[chart.id] = new Chart(document.getElementById(chart.id), {
    type: chart.type,
    data: {
      labels: chart.labels,
      datasets: chart.datasets.map((ds, j) => ({
        ...ds,
        backgroundColor: chart.type === 'line'
          ? (ctx) => { const {chartArea} = ctx.chart; if (!chartArea) return series[j % 5];
              const g = ctx.chart.ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
              g.addColorStop(0, series[j % 5] + '55'); g.addColorStop(1, series[j % 5] + '00'); return g; }
          : chart.type === 'doughnut' ? series.slice(0, chart.labels.length) : series[j % 5],
        borderColor: series[j % 5], borderWidth: 2, tension: 0.35, fill: chart.type === 'line'
      }))
    },
    options: {
      responsive: true,
      animation: { duration: 700, easing: 'easeOutQuart' },
      onClick: chart.filterKey ? (evt, els) => {
        if (!els.length) return;
        const label = chart.labels[els[0].index];
        state.filters[chart.filterKey] = state.filters[chart.filterKey] === label ? null : label;
        renderAll();
      } : undefined,
      plugins: { legend: { labels: { color: cText } } },
      scales: chart.type === 'doughnut' ? {} : {
        x: { ticks: { color: cTextDim }, grid: { color: cBorder } },
        y: { ticks: { color: cTextDim }, grid: { color: cBorder } }
      }
    }
  });
}

function renderTable() {
  const card = document.getElementById('tableCard');
  if (!DATA.table) { card.style.display = 'none'; return; }
  card.style.display = 'block';
  document.getElementById('tableTitle').textContent = DATA.table.title;
  let sortKey = null, sortDir = 1;
  function draw() {
    const q = document.getElementById('tableSearch').value.toLowerCase();
    const rows = DATA.table.rows.filter(r => Object.values(r).some(v => String(v).toLowerCase().includes(q)));
    const sorted = sortKey ? [...rows].sort((a, b) => (a[sortKey] > b[sortKey] ? 1 : -1) * sortDir) : rows;
    const table = document.getElementById('dataTable');
    table.innerHTML = `<thead><tr>${DATA.table.columns.map(c => `<th data-key="${c.key}">${c.label}</th>`).join('')}</tr></thead>
      <tbody>${sorted.map(r => `<tr>${DATA.table.columns.map(c => `<td>${r[c.key]}</td>`).join('')}</tr>`).join('')}</tbody>`;
    table.querySelectorAll('th').forEach(th => th.onclick = () => { const k = th.dataset.key; sortDir = sortKey === k ? -sortDir : 1; sortKey = k; draw(); });
  }
  document.getElementById('tableSearch').oninput = draw;
  draw();
}

function renderAll() {
  document.getElementById('bento').innerHTML = '';
  Object.values(chartInstances).forEach(c => c.destroy && c.destroy());
  chartInstances = {};
  DATA.kpis.forEach(renderKPI);
  DATA.charts.forEach((chart, i) => {
    if (chart.type === 'gauge') renderGauge(chart, i);
    else if (chart.type === 'heatmap') renderHeatmap(chart, i);
    else renderStandardChart(chart, i);
  });
  renderTable();
}

buildFilterBar();
renderAll();
</script>
</body>
</html>
```

Build `DATA` from pre-aggregated query results (one focused query per widget), replace `__DATA_JSON__`, write the file.

## Step 6: Pre-ship checklist

- [ ] One theme, its variables used everywhere, no stray hex codes
- [ ] Bento grid used — at least one span-2 hero cell, not all cards equal width
- [ ] Exactly ONE glow / hero moment, not one per card
- [ ] Hero KPI has count-up animation and (if trend data exists) a real sparkline — no fake/flat sparkline data
- [ ] Chart type matches the vocabulary table; gauge used only for metrics with a real max/target, heatmap only for real day×time or category×category data
- [ ] Cards fade/rise in staggered on load
- [ ] Filter change animates existing charts (`update()`), doesn't pop/flash
- [ ] Numbers formatted through one function everywhere — no raw floats
- [ ] 6-9 widgets total, one file, Chart.js from CDN only
- [ ] Mobile width collapses bento to a single column cleanly

## Common pitfalls

- **Glow/blur on every card.** One ambient glow reads as premium; a glow behind all six cards reads as a bug.
- **Fake sparklines.** A flat or randomly-generated sparkline is worse than no sparkline — only add one when you actually have a time series for that metric.
- **Gauges for things without a target.** A gauge implies "progress toward X" — don't use one just because it looks nice; use a KPI or bar instead if there's no real max.
- **Over-animating.** Count-up numbers on 8 KPIs, staggered entrance on every element, glow everywhere, plus bouncing hover — pick a few, not all, or it reads as noisy rather than polished.
- **Bento grid with no actual hierarchy.** If every cell is span-1, it's just a uniform grid with extra CSS — commit to at least one span-2 dominant cell.
- **Reusing this file's exact copy as a starting point every time and never revisiting the checklist** — the checklist is what keeps quality high across dashboards, not just this file's existence.
