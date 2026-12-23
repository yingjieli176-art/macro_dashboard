# US equity risk assessment (V1)

An unnumbered module immediately above Chart 1. Existing display IDs and chart
order are unchanged. A six-month retrospective line chart uses the existing
native ECharts viewport renderer with 1M (default), 3M and 6M buttons,
drag/slider zoom, dynamic Y scaling, legend series visibility and native chart
tools. The six component scores are selectable from the legend; the composite
is shown initially when available. A missing score is a gap, not an
interpolated value. The current score and one-month source statistics remain
beneath the chart, with detailed data available in expanders. It reads the existing snapshot series and independently
refreshes the two live FRED OAS series through the dashboard's cached,
nonblocking loader. The risk assessment follows the dashboard-wide two-hour
refresh clock (and calculates on page load or manual full rerun), without a
separate recurring timer. The existing GitHub source jobs continue to control
upstream observation publication.

## Calculation

The assessment uses the latest completed US equity trading session, one
calendar month of actual observations, and six fixed dimensions:
macro/rates (25%), credit (25%), second-order options (15%), dealer hedging
(15%), first-order sentiment (10%), and equity price/breadth (10%).

Each scored metric has six fixed risk-ordered knots for scores
1, 20, 40, 60, 80 and 100; interpolate linearly and clip at the endpoints.
The exact knots, metric directions, sources and within-dimension weights are
shown in the dashboard and declared in `macro_platform/risk_score.py`.
Blend 80% absolute score and 20% risk-direction empirical midrank within the
most recent calendar month. Fewer than five actual observations use the
absolute score only. This prevents a quiet month's maximum from automatically
becoming a crisis. Thresholds are heuristic and not statistically calibrated.

Stale and missing observations are visible but excluded; typical daily
observations have a four-calendar-day tolerance, sparse CDS/CFTC observations
ten days. Ratios join on the same actual observation date. Raw monthly
statistics never forward-fill. Reference-only metrics have zero scoring weight
(e.g., unavailable Vanna, GPU rental, and non-directional gross shorts).
Within a dimension, available metrics are normalized to their residual
weights; do not calculate a headline score if total nominal coverage is
under 80% or any dimension has less than 60% coverage. Display coverage and
actual dates alongside results; the score is conditional on available inputs.

The historical table is retrospective, recomputing each session from
observations dated on or before that session. It is **not** a point-in-time
backtest because earlier source publication timestamps are not uniformly
archived. Scores are rounded to integers for rating:
1–20 / 21–40 / 41–60 / 61–79 / 80–100 (levels 1–5).
The manual prior daily report is not a calibration target.

Run the isolated tests:
```sh
python -m unittest discover -s tests -p 'test_monthly_risk_score.py' -v
```
