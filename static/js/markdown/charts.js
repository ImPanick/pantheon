// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/markdown/charts.js
//
// The owner, 2026-12-09: "Maybe some things like graphs as well." A ```chart
// fence holding a small JSON spec draws as a chart in the reply:
//
//   ```chart
//   {"type": "bar", "title": "Signups", "labels": ["Mon", "Tue", "Wed"],
//    "series": [{"name": "2025", "data": [3, 5, 4]}, {"name": "2026", "data": [6, 8, 7]}]}
//   ```
//
// Types: bar (grouped, or `"stacked": true`, or `"horizontal": true`), line,
// area, pie, donut and scatter (`data` as `[x, y]` pairs). Pie and donut take
// `labels` with one series, or `labels` and `values`.
//
// Mermaid's `xychart-beta` and `pie` also draw in chat, and are left alone; this
// is the one a model gets right from JSON, in the app's own palette, with a
// legend and a value on hover. The SVG is built here from numbers and escaped
// text, so nothing a model writes reaches the page as markup. No DOM: pure
// string work, testable under node.

const CHART_TYPES = new Set(['bar', 'line', 'area', 'pie', 'donut', 'scatter']);
const CHART_MAX_SERIES = 8;
const CHART_MAX_POINTS = 200;
const CHART_MAX_LABEL = 40;
const CHART_W = 640;
const CHART_H = 320;

function _chartEsc(text) {
  return String(text == null ? '' : text)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function _chartLabel(text) {
  const t = String(text == null ? '' : text).trim();
  return t.length > CHART_MAX_LABEL ? t.slice(0, CHART_MAX_LABEL - 1) + '…' : t;
}

function _chartNum(v) {
  const n = typeof v === 'string' && v.trim() !== '' ? Number(v) : v;
  return typeof n === 'number' && Number.isFinite(n) ? n : null;
}

/** `1200` → `1.2k`, for an axis. */
export function compactNumber(n) {
  const a = Math.abs(n);
  const fmt = (v, s) => `${parseFloat(v.toPrecision(3))}${s}`;
  if (a >= 1e9) return (n < 0 ? '-' : '') + fmt(a / 1e9, 'B');
  if (a >= 1e6) return (n < 0 ? '-' : '') + fmt(a / 1e6, 'M');
  if (a >= 1e4) return (n < 0 ? '-' : '') + fmt(a / 1e3, 'k');
  return String(parseFloat(n.toPrecision(6)));
}

function _chartFullNumber(n, unit) {
  const s = Number.isInteger(n) ? n.toLocaleString('en-US') : String(parseFloat(n.toPrecision(8)));
  if (!unit) return s;
  return /^[$€£¥₹]$/.test(unit) ? unit + s : `${s} ${unit}`;
}

/** Up to about `count` round ticks covering `[lo, hi]`. */
export function niceTicks(lo, hi, count = 5) {
  if (!(hi > lo)) { hi = lo + 1; }
  const raw = (hi - lo) / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || 10 * mag;
  const start = Math.floor(lo / step) * step;
  const ticks = [];
  for (let v = start; v <= hi + step * 1e-9; v += step) ticks.push(parseFloat(v.toPrecision(12)));
  if (ticks[ticks.length - 1] < hi) ticks.push(parseFloat((ticks[ticks.length - 1] + step).toPrecision(12)));
  return ticks;
}

/**
 * Read a chart spec. Answers `{ spec }` or `{ error }`, a short reason a person
 * can read under the block.
 */
export function parseChartSpec(text) {
  let raw;
  try {
    raw = JSON.parse(String(text || '').trim());
  } catch (_e) {
    return { error: 'the chart is not valid JSON' };
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return { error: 'the chart must be a JSON object' };
  const type = String(raw.type || 'bar').toLowerCase();
  if (!CHART_TYPES.has(type)) return { error: `"${_chartLabel(raw.type)}" is not a chart type (bar, line, area, pie, donut, scatter)` };

  let series = Array.isArray(raw.series) ? raw.series : null;
  if (!series && Array.isArray(raw.values)) series = [{ name: raw.name || '', data: raw.values }];
  if (!series && Array.isArray(raw.data)) series = [{ name: raw.name || '', data: raw.data }];
  if (!series || !series.length) return { error: 'the chart has no series' };
  if (series.length > CHART_MAX_SERIES) return { error: `a chart takes at most ${CHART_MAX_SERIES} series` };

  const labels = Array.isArray(raw.labels) ? raw.labels.slice(0, CHART_MAX_POINTS).map(_chartLabel) : [];
  const out = [];
  for (const s of series) {
    const data = Array.isArray(s) ? s : (s && Array.isArray(s.data) ? s.data : null);
    if (!data) return { error: 'each series needs a data list' };
    if (data.length > CHART_MAX_POINTS) return { error: `a series takes at most ${CHART_MAX_POINTS} points` };
    let points;
    if (type === 'scatter') {
      points = data.map((p) => (Array.isArray(p) ? [_chartNum(p[0]), _chartNum(p[1])]
        : (p && typeof p === 'object' ? [_chartNum(p.x), _chartNum(p.y)] : [null, null])));
      if (points.some(([x, y]) => x === null || y === null)) return { error: 'scatter points must be [x, y] numbers' };
    } else {
      points = data.map(_chartNum);
      if (points.some((v) => v === null)) return { error: 'chart values must be numbers' };
    }
    out.push({ name: _chartLabel(Array.isArray(s) ? '' : s.name), data: points });
  }
  if ((type === 'pie' || type === 'donut')) {
    const vals = out[0].data;
    if (vals.some((v) => v < 0)) return { error: 'pie values cannot be negative' };
    if (!vals.some((v) => v > 0)) return { error: 'pie values add up to nothing' };
  }
  const longest = Math.max(...out.map((s) => s.data.length));
  if (!longest) return { error: 'the chart has no values' };
  while (type !== 'scatter' && labels.length < longest) labels.push(String(labels.length + 1));

  return {
    spec: {
      type,
      title: _chartLabel(raw.title),
      labels,
      series: out,
      stacked: raw.stacked === true && type === 'bar',
      horizontal: raw.horizontal === true && type === 'bar',
      unit: _chartLabel(raw.unit).slice(0, 12),
      xLabel: _chartLabel(raw.xLabel || raw.xlabel),
      yLabel: _chartLabel(raw.yLabel || raw.ylabel),
    },
  };
}

function _chartSwatch(i) {
  return `md-chart-s${i % CHART_MAX_SERIES}`;
}

function _chartLegend(names) {
  const items = names.map((n, i) => (n ? `<span class="md-chart-key"><i class="${_chartSwatch(i)}"></i>${_chartEsc(n)}</span>` : '')).join('');
  return items.trim() ? `<div class="md-chart-legend">${items}</div>` : '';
}

function _chartPieSvg(spec) {
  const vals = spec.series[0].data;
  const total = vals.reduce((a, b) => a + b, 0);
  const cx = CHART_W / 2;
  const cy = CHART_H / 2;
  const r = CHART_H / 2 - 16;
  const inner = spec.type === 'donut' ? r * 0.58 : 0;
  let angle = -Math.PI / 2;
  let marks = '';
  vals.forEach((v, i) => {
    if (v <= 0) return;
    const frac = v / total;
    const tip = `${spec.labels[i]}: ${_chartFullNumber(v, spec.unit)} (${(frac * 100).toFixed(frac < 0.1 ? 1 : 0)}%)`;
    if (frac >= 0.9999) {
      marks += `<circle class="md-chart-mark ${_chartSwatch(i)}" cx="${cx}" cy="${cy}" r="${r}"><title>${_chartEsc(tip)}</title></circle>`;
    } else {
      const a2 = angle + frac * 2 * Math.PI;
      const big = frac > 0.5 ? 1 : 0;
      const p = (a, rad) => `${(cx + rad * Math.cos(a)).toFixed(2)} ${(cy + rad * Math.sin(a)).toFixed(2)}`;
      marks += `<path class="md-chart-mark ${_chartSwatch(i)}" d="M${p(angle, r)} A${r} ${r} 0 ${big} 1 ${p(a2, r)} L${cx} ${cy}Z"><title>${_chartEsc(tip)}</title></path>`;
      angle = a2;
    }
  });
  if (inner) marks += `<circle class="md-chart-hole" cx="${cx}" cy="${cy}" r="${inner.toFixed(2)}"/>`
    + `<text class="md-chart-total" x="${cx}" y="${cy}" text-anchor="middle" dominant-baseline="middle">${_chartEsc(_chartFullNumber(total, spec.unit))}</text>`;
  return { svg: marks, keys: spec.labels.slice(0, vals.length) };
}

function _chartCartesianSvg(spec) {
  const { type, series, labels, stacked, horizontal } = spec;
  const padL = 56;
  const padR = 16;
  const padT = 12;
  const padB = spec.xLabel ? 54 : 38;
  const plotW = CHART_W - padL - padR;
  const plotH = CHART_H - padT - padB;
  let marks = '';
  let axes = '';

  if (type === 'scatter') {
    const xs = series.flatMap((s) => s.data.map((p) => p[0]));
    const ys = series.flatMap((s) => s.data.map((p) => p[1]));
    const xt = niceTicks(Math.min(...xs), Math.max(...xs));
    const yt = niceTicks(Math.min(...ys), Math.max(...ys));
    const X = (v) => padL + ((v - xt[0]) / (xt[xt.length - 1] - xt[0])) * plotW;
    const Y = (v) => padT + plotH - ((v - yt[0]) / (yt[yt.length - 1] - yt[0])) * plotH;
    yt.forEach((t) => {
      axes += `<line class="md-chart-grid" x1="${padL}" x2="${CHART_W - padR}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}"/>`
        + `<text class="md-chart-tick" x="${padL - 6}" y="${Y(t).toFixed(1)}" text-anchor="end" dominant-baseline="middle">${_chartEsc(compactNumber(t))}</text>`;
    });
    xt.forEach((t) => {
      axes += `<text class="md-chart-tick" x="${X(t).toFixed(1)}" y="${padT + plotH + 16}" text-anchor="middle">${_chartEsc(compactNumber(t))}</text>`;
    });
    series.forEach((s, i) => s.data.forEach(([x, y]) => {
      const tip = `${s.name ? s.name + ': ' : ''}(${_chartFullNumber(x)}, ${_chartFullNumber(y, spec.unit)})`;
      marks += `<circle class="md-chart-mark ${_chartSwatch(i)}" cx="${X(x).toFixed(1)}" cy="${Y(y).toFixed(1)}" r="4"><title>${_chartEsc(tip)}</title></circle>`;
    }));
    return { svg: axes + marks, padL, padB, plotH, padT };
  }

  const n = labels.length;
  let lo = 0;
  let hi = 0;
  if (stacked) {
    for (let j = 0; j < n; j++) {
      let pos = 0;
      let neg = 0;
      series.forEach((s) => { const v = s.data[j] || 0; if (v >= 0) pos += v; else neg += v; });
      hi = Math.max(hi, pos);
      lo = Math.min(lo, neg);
    }
  } else {
    const all = series.flatMap((s) => s.data);
    hi = Math.max(...all);
    lo = Math.min(...all);
    // Bars stand on zero. A line starts at zero too, unless its values sit
    // far from it (98 to 102), where a zero axis would flatten it.
    if (type === 'bar' || (lo > 0 && lo <= hi / 2)) lo = Math.min(0, lo);
    if (type === 'bar' || (hi < 0 && hi >= lo / 2)) hi = Math.max(0, hi);
  }
  const ticks = niceTicks(lo, hi);
  const t0 = ticks[0];
  const t1 = ticks[ticks.length - 1];
  const span = t1 - t0 || 1;

  if (horizontal) {
    const band = plotH / n;
    const V = (v) => padL + ((v - t0) / span) * plotW;
    ticks.forEach((t) => {
      axes += `<line class="md-chart-grid${t === 0 ? ' md-chart-zero' : ''}" y1="${padT}" y2="${padT + plotH}" x1="${V(t).toFixed(1)}" x2="${V(t).toFixed(1)}"/>`
        + `<text class="md-chart-tick" y="${padT + plotH + 16}" x="${V(t).toFixed(1)}" text-anchor="middle">${_chartEsc(compactNumber(t))}</text>`;
    });
    labels.forEach((l, j) => {
      axes += `<text class="md-chart-tick" x="${padL - 6}" y="${(padT + band * (j + 0.5)).toFixed(1)}" text-anchor="end" dominant-baseline="middle">${_chartEsc(l.length > 9 ? l.slice(0, 8) + '…' : l)}</text>`;
    });
    const groups = series.length;
    const gap = band * 0.2;
    const bh = (band - gap) / groups;
    series.forEach((s, i) => s.data.forEach((v, j) => {
      const x0 = V(Math.min(0, v));
      const w = Math.abs(V(v) - V(0));
      const y = padT + band * j + gap / 2 + bh * i;
      const tip = `${s.name ? s.name + ' · ' : ''}${labels[j]}: ${_chartFullNumber(v, spec.unit)}`;
      marks += `<rect class="md-chart-mark ${_chartSwatch(i)}" x="${x0.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(w, 1).toFixed(1)}" height="${Math.max(bh - 1, 1).toFixed(1)}" rx="2"><title>${_chartEsc(tip)}</title></rect>`;
    }));
    return { svg: axes + marks, padL, padB, plotH, padT };
  }

  const Y = (v) => padT + plotH - ((v - t0) / span) * plotH;
  ticks.forEach((t) => {
    axes += `<line class="md-chart-grid${t === 0 ? ' md-chart-zero' : ''}" x1="${padL}" x2="${CHART_W - padR}" y1="${Y(t).toFixed(1)}" y2="${Y(t).toFixed(1)}"/>`
      + `<text class="md-chart-tick" x="${padL - 6}" y="${Y(t).toFixed(1)}" text-anchor="end" dominant-baseline="middle">${_chartEsc(compactNumber(t))}</text>`;
  });
  const band = plotW / n;
  const every = Math.max(1, Math.ceil(n / Math.floor(plotW / 54)));
  const cx = (j) => padL + band * (j + 0.5);
  labels.forEach((l, j) => {
    if (j % every) return;
    axes += `<text class="md-chart-tick" x="${cx(j).toFixed(1)}" y="${padT + plotH + 16}" text-anchor="middle">${_chartEsc(l.length > 10 ? l.slice(0, 9) + '…' : l)}</text>`;
  });

  if (type === 'bar') {
    const gap = band * 0.24;
    if (stacked) {
      const pos = new Array(n).fill(0);
      const neg = new Array(n).fill(0);
      series.forEach((s, i) => s.data.forEach((v, j) => {
        const base = v >= 0 ? pos[j] : neg[j];
        const top = base + v;
        if (v >= 0) pos[j] = top; else neg[j] = top;
        const y = Y(Math.max(base, top));
        const h = Math.abs(Y(base) - Y(top));
        const tip = `${s.name ? s.name + ' · ' : ''}${labels[j]}: ${_chartFullNumber(v, spec.unit)}`;
        marks += `<rect class="md-chart-mark ${_chartSwatch(i)}" x="${(padL + band * j + gap / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${(band - gap).toFixed(1)}" height="${Math.max(h, 0.5).toFixed(1)}"><title>${_chartEsc(tip)}</title></rect>`;
      }));
    } else {
      const bw = (band - gap) / series.length;
      series.forEach((s, i) => s.data.forEach((v, j) => {
        const y = Y(Math.max(0, v));
        const h = Math.abs(Y(v) - Y(0));
        const tip = `${s.name ? s.name + ' · ' : ''}${labels[j]}: ${_chartFullNumber(v, spec.unit)}`;
        marks += `<rect class="md-chart-mark ${_chartSwatch(i)}" x="${(padL + band * j + gap / 2 + bw * i).toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(bw - 1, 1).toFixed(1)}" height="${Math.max(h, 0.5).toFixed(1)}" rx="2"><title>${_chartEsc(tip)}</title></rect>`;
      }));
    }
  } else {
    series.forEach((s, i) => {
      const pts = s.data.map((v, j) => [cx(j), Y(v)]);
      const line = pts.map(([x, y], k) => `${k ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`).join('');
      if (type === 'area' && pts.length) {
        const base = Y(Math.max(t0, Math.min(0, t1)));
        marks += `<path class="md-chart-area ${_chartSwatch(i)}" d="${line}L${pts[pts.length - 1][0].toFixed(1)} ${base.toFixed(1)}L${pts[0][0].toFixed(1)} ${base.toFixed(1)}Z"/>`;
      }
      marks += `<path class="md-chart-line ${_chartSwatch(i)}" d="${line}"/>`;
      if (pts.length <= 60) {
        pts.forEach(([x, y], j) => {
          const tip = `${s.name ? s.name + ' · ' : ''}${labels[j]}: ${_chartFullNumber(s.data[j], spec.unit)}`;
          marks += `<circle class="md-chart-mark md-chart-dot ${_chartSwatch(i)}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2"><title>${_chartEsc(tip)}</title></circle>`;
        });
      }
    });
  }
  return { svg: axes + marks, padL, padB, plotH, padT };
}

/** The chart as a `<figure>`, for a spec `parseChartSpec` accepted. */
export function chartHtml(spec) {
  const round = spec.type === 'pie' || spec.type === 'donut';
  let body;
  let keys;
  let extra = '';
  if (round) {
    const r = _chartPieSvg(spec);
    body = r.svg;
    keys = r.keys;
  } else {
    const r = _chartCartesianSvg(spec);
    body = r.svg;
    keys = spec.series.map((s) => s.name);
    if (spec.xLabel) extra += `<text class="md-chart-axis" x="${(r.padL + (CHART_W - r.padL - 16) / 2).toFixed(1)}" y="${CHART_H - 8}" text-anchor="middle">${_chartEsc(spec.xLabel)}</text>`;
    if (spec.yLabel) extra += `<text class="md-chart-axis" transform="translate(12 ${(r.padT + r.plotH / 2).toFixed(1)}) rotate(-90)" text-anchor="middle">${_chartEsc(spec.yLabel)}</text>`;
  }
  const title = spec.title ? `<figcaption class="md-chart-title">${_chartEsc(spec.title)}</figcaption>` : '';
  const aria = _chartEsc(spec.title || `${spec.type} chart`);
  return `<figure class="md-chart md-chart-${spec.type}">${title}`
    + `<svg viewBox="0 0 ${CHART_W} ${CHART_H}" role="img" aria-label="${aria}" preserveAspectRatio="xMidYMid meet">${body}${extra}</svg>`
    + `${_chartLegend(keys)}</figure>`;
}
