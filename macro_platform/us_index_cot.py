"""Observed CFTC leveraged-fund gross short positions in US index futures."""
from datetime import date, timedelta
import json
from pathlib import Path

import pandas as pd
import requests

from macro_platform.request_runtime import http_get, observed_cache, request_budget

API_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
REPORT_URL = "https://www.cftc.gov/dea/futures/financial_lf.htm"
RELEASE_URL = "https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm"
SNAPSHOT = Path(__file__).resolve().parents[1] / "data_snapshots/us_index_cot_weekly.json"
CONTRACTS = {
    "ES": "13874A",  # E-mini S&P 500
    "NQ": "209742",  # E-mini Nasdaq-100
}


def load_positions():
    try:
        return json.loads(SNAPSHOT.read_text(encoding="utf-8"))["series"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def fetch_positions(symbol, get=requests.get, since=None):
    code = CONTRACTS[symbol]
    today = date.today()
    start = since or f"{today.year - 6}-01-01"
    response = get(
        API_URL,
        params={
            "$where": f"cftc_contract_market_code='{code}' AND report_date_as_yyyy_mm_dd >= '{start}T00:00:00'",
            "$select": "cftc_contract_market_code,report_date_as_yyyy_mm_dd,lev_money_positions_short",
            "$order": "report_date_as_yyyy_mm_dd ASC",
            "$limit": 1000,
        },
        timeout=(10, 25),
    )
    response.raise_for_status()
    records = []
    for row in response.json():
        day = date.fromisoformat(row["report_date_as_yyyy_mm_dd"][:10])
        short = int(row["lev_money_positions_short"])
        if row["cftc_contract_market_code"] != code:
            raise ValueError(f"Unexpected CFTC contract for {symbol}")
        if day > today or short < 0 or (records and day.isoformat() <= records[-1]["observation_date"]):
            raise ValueError(f"Invalid or unordered CFTC observation for {symbol}")
        records.append({"observation_date": day.isoformat(), "short": short})
    if since is None and len(records) < 240:
        raise ValueError(f"Incomplete CFTC history for {symbol}")
    return records


@observed_cache(ttl=300)
def _fetch_live_positions(symbol, since=None):
    try:
        with request_budget(7):
            return pd.DataFrame(fetch_positions(symbol, get=http_get, since=since))
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return pd.DataFrame()


def load_current_positions():
    saved = load_positions()
    # Since December 2026 the CFTC can publish twice a week. A seven-day
    # last-good cache incorrectly suppresses the second report.
    # Only query a short incremental window; the shared five-minute cache
    # keeps chart rerenders from polling the official API continuously.
    for symbol in CONTRACTS:
        records = saved.get(symbol, [])
        since = (date.fromisoformat(records[-1]["observation_date"]) - timedelta(days=7)).isoformat() if records else None
        live = _fetch_live_positions(symbol, since)
        if not live.empty:
            by_day = {row["observation_date"]: row for row in records}
            by_day.update({row["observation_date"]: row for row in live.to_dict("records")})
            saved[symbol] = [by_day[day] for day in sorted(by_day)]
    return saved


def build_figure(positions=None):
    import plotly.graph_objects as go

    series = load_positions() if positions is None else positions
    figure = go.Figure()
    for symbol in CONTRACTS:
        rows = series.get(symbol, [])
        if rows:
            figure.add_scatter(
                x=[row["observation_date"] for row in rows],
                y=[row["short"] for row in rows],
                name=f"{symbol} 杠杆基金空仓",
                mode="lines",
                meta={"observation_cadence": "weekly", "publication_schedule": "cftc_twice_weekly"},
                hovertemplate="%{x|%Y-%m-%d}<br>%{y:,.0f} 张<extra>%{fullData.name}</extra>",
            )
    figure.update_yaxes(title_text="空头合约（张）", tickformat=",.0f")
    figure.update_layout(meta={"observation_cadence": "weekly", "publication_schedule": "cftc_twice_weekly"})
    return figure
