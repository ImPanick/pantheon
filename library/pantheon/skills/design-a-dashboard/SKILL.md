---
name: design-a-dashboard
description: Design a dashboard, admin screen or data-heavy view that answers its reader's questions at a glance: the few numbers that matter first, honest charts, comparisons, and drill-down.
version: 1.0.0
category: frontend
tags: [frontend, design, dashboard, admin, analytics, metrics, kpi, charts, data, table, monitoring, ui, ux]
requires_toolsets: []
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Asked to design, redesign or review a dashboard, an admin panel, a monitoring or analytics view, a report screen or a data table.

## Procedure

1. Write down the three questions the reader comes to answer and what they do next with each answer. Anything that answers none of them goes to a detail page.
2. Order by decision: the one or two numbers that say "fine" or "act" at the top, each with its comparison (last period, target or normal range) and its trend; then the breakdowns that explain them; then the tables.
3. Pick each chart from the question: a line for change over time, bars for comparing categories (sorted, starting at zero), a single number with a sparkline for a headline, a table when exact values matter. No pies with more than three parts, no 3D, no dual axes.
4. Colour carries meaning only: one neutral for data, one accent for the series that matters, and reserved colours for good, warning and bad, always paired with a label or icon. Check every colour against colour blindness and both themes.
5. Make numbers readable: tabular figures, right-aligned, units and periods stated, rounded to what matters (12.4k, not 12,431.27), and the data's age shown ("updated 2 min ago").
6. Tables: sticky header, sortable columns, filters that show what is applied, row actions at the end, pagination or virtual scrolling for large sets, and a clear empty result.
7. Every state: no data yet, loading per card (not the whole page), a failed source in its own card, partial data marked, and a reader without permission for one panel.
8. Hand over the grid (12 columns, cards in whole columns), the chart specs (axis, scale, colour per series) and each state.

## Pitfalls

- Twenty equal cards with no order.
- A number with no comparison: nobody can tell whether 42 is good.
- Colour as the only signal of state.
- One slow query blanking the whole page.

## Verification

- A reader answers each of the three questions within ten seconds, and every chart's scale, units and period are visible.
