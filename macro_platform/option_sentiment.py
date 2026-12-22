"""Cboe category volume ratios; preserve original SPX/SPXW basket separately."""
import json
import math
from pathlib import Path

import pandas as pd

from macro_platform.spx_options import ROOT, load_spx_put_call_snapshot, completed_report_date

CATEGORIES = {
    "INDEX": ("INDEX PUT/CALL RATIO", "INDEX OPTIONS"),
    "EQUITY": ("EQUITY PUT/CALL RATIO", "EQUITY OPTIONS"),
    "ETP": ("EXCHANGE TRADED PRODUCTS PUT/CALL RATIO", "EXCHANGE TRADED PRODUCTS"),
    "TOTAL": ("TOTAL PUT/CALL RATIO", "SUM OF ALL PRODUCTS"),
}
FIELDS = tuple(key + "_PCR" for key in CATEGORIES)
SOURCE_URL = "https://www.cboe.com/markets/us/options/market-statistics/daily/"


def parse_categories(payload, *, fields=None):
    """Reject ambiguous or inconsistent published figures; OI is never volume."""
    out = {}
    for key, (ratio_name, volume_name) in CATEGORIES.items():
        if fields is not None and key + "_PCR" not in fields:
            continue
        ratio_rows = [row for row in payload.get("ratios", []) if row.get("name") == ratio_name]
        volumes = [row for row in payload.get(volume_name, []) if row.get("name") == "VOLUME"]
        if len(ratio_rows) != 1 or len(volumes) != 1:
            raise ValueError("Missing or duplicate category: " + key)
        calls, puts, total = (float(volumes[0][field]) for field in ("call", "put", "total"))
        ratio = float(ratio_rows[0]["value"])
        if (not all(math.isfinite(v) and v >= 0 and v.is_integer() for v in (calls, puts, total))
                or calls <= 0 or total != calls + puts or not math.isfinite(ratio)
                or ratio < 0 or abs(ratio - puts / calls) > 0.0051):
            raise ValueError("Invalid category: " + key)
        out.update({key + "_PCR": ratio, key + "_CALL": int(calls),
                    key + "_PUT": int(puts), key + "_TOTAL": int(total)})
    return out


def parse_available_categories(payload):
    """One unavailable category must not discard other validated report fields."""
    out = {}
    for field in FIELDS:
        try:
            out.update(parse_categories(payload, fields=(field,)))
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return out


def load_categories():
    columns = ["observation_date", *FIELDS]
    try:
        payload = json.loads((ROOT / "data_snapshots/spx_put_call_daily.json").read_text())
        rows = []
        for row in payload.get("records", []):
            synthetic = {"ratios": []}
            for key, (ratio_name, volume_name) in CATEGORIES.items():
                fields = [key + suffix for suffix in ("_PCR", "_CALL", "_PUT", "_TOTAL")]
                if not all(field in row for field in fields):
                    continue
                synthetic["ratios"].append({"name": ratio_name, "value": row[key + "_PCR"]})
                synthetic[volume_name] = [{"name": "VOLUME", "call": row[key + "_CALL"],
                                          "put": row[key + "_PUT"], "total": row[key + "_TOTAL"]}]
            try:
                values = parse_available_categories(synthetic)
                date = pd.Timestamp(row["observation_date"])
                if pd.isna(date) or date.weekday() >= 5 or date.date() > completed_report_date():
                    continue
                if values:
                    rows.append({"observation_date": date, **{field: values[field] for field in FIELDS if field in values}})
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
        return pd.DataFrame(rows, columns=columns).drop_duplicates("observation_date").sort_values("observation_date")
    except (OSError, ValueError, TypeError, KeyError):
        return pd.DataFrame(columns=columns)


def _series(frame, field):
    if frame is None or field not in frame or "observation_date" not in frame:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], name="observation_date"))
    dates = pd.to_datetime(frame["observation_date"], errors="coerce")
    values = pd.to_numeric(frame[field], errors="coerce")
    series = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(dates, name="observation_date"))
    series = series.loc[~series.index.isna()]
    series = series[~series.index.duplicated(keep="last")].sort_index()
    return series.where(series.ge(0) & series.lt(float("inf")))


def compute_sentiment(categories, spx, window=5):
    # Apply the same rolling daily-ratio mean convention as the original SPX chart.
    source = {field: _series(categories, field).dropna() for field in FIELDS}
    source["SPX_PCR"] = _series(spx, "SPX_PCR")
    # Calculate separately on actual reported dates, then align only identical dates.
    averaged = pd.concat({key: series.rolling(window, min_periods=window).mean()
                          for key, series in source.items()}, axis=1).sort_index()
    denominator = averaged["EQUITY_PCR"].where(averaged["EQUITY_PCR"].gt(0))
    for key in ("SPX", "INDEX", "ETP"):
        averaged[key + "_EQUITY"] = averaged[key + "_PCR"] / denominator
    # Z uses the prior 252 valid daily values of each category, no future data.
    def z(series):
        prior = series.shift(1).rolling(252, min_periods=252)
        return (series - prior.mean()) / prior.std().where(prior.std().gt(0))
    averaged["Z_SPREAD"] = z(source["INDEX_PCR"]) - z(source["EQUITY_PCR"])
    return averaged


def build_figure(categories=None, spx=None, window=5):
    import plotly.graph_objects as go
    from macro_platform.market_history import us_regular_closed
    categories = load_categories() if categories is None else categories
    spx = load_spx_put_call_snapshot() if spx is None else spx
    data = compute_sentiment(categories, spx, window)
    fig = go.Figure()
    specs = [
        ("SPX_PCR", "SPX P/C", "y", "#226849"),
        ("INDEX_PCR", "Index P/C", "y", "#1d4ed8"),
        ("EQUITY_PCR", "Equity P/C", "y", "#dc2626"),
        ("ETP_PCR", "ETP P/C", "y", "#7c3aed"),
        ("TOTAL_PCR", "Total P/C", "y", "#334155"),
        ("SPX_EQUITY", "SPX/Equity P/C (R1)", "y2", "#164696"),
        ("INDEX_EQUITY", "Index/Equity P/C (R1)", "y2", "#c2410c"),
        ("ETP_EQUITY", "ETP/Equity P/C (R1)", "y2", "#a21caf"),
        ("Z_SPREAD", "P/C Z-score Spread (R2)", "y3", "#9333ea"),
    ]
    missing = []
    for field, name, axis, color in specs:
        if field not in data or not data[field].notna().any():
            missing.append(name)
            continue
        # Distinct axes, shared time axis. Calendar holidays are not fabricated.
        values = data[field].sort_index()
        # Keep actual holiday prints and every missing regular session.
        closed = [day for day in values.index[values.isna()] if us_regular_closed(day)]
        values = values.drop(index=closed)
        fig.add_trace(go.Scatter(x=values.index, y=values, name=name, yaxis=axis, mode="lines",
                                 meta={"session_calendar": "us_regular"}, line={"color": color, "width": 2.4}, connectgaps=False,
                                 hovertemplate="%{y:.3f}<extra>%{fullData.name}</extra>"))
    fig.update_layout(yaxis={"title": "P/C · x"},
                      meta={"missing_series": missing, "axis_order": ["y", "y2", "y3"],
                            "preserve_axis_titles": ["y", "y2", "y3"]})
    for i, title in enumerate(("R1 · P/C divergence · x", "R2 · Z spread"), 2):
        fig.update_layout(**{"yaxis" + str(i): dict(title=title, overlaying="y", side="right",
                                                   anchor="free", position=0.87 + (i-2)*0.10,
                                                   showgrid=False, fixedrange=True)})
    fig.update_layout(xaxis_domain=[0, 0.83])
    return fig
