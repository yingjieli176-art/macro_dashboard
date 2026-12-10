"""Supplement a lagging Cboe CSV with Cboe's dated daily chart closes."""
from datetime import date, datetime, time, timedelta, timezone
from io import StringIO
from zoneinfo import ZoneInfo
import math

import pandas as pd
import requests

from macro_platform.fred_observations import validate_observations
from macro_platform.tail_risk import completed_date
from macro_platform.vix_market import confirmed_close, parse_cboe_quote

QUOTE = "https://cdn-api.cboe.com/api/global/delayed_quotes/quotes/_{}.json"
CHART_HISTORY = "https://cdn-api.cboe.com/api/global/delayed_quotes/charts/historical/_{}.json"
OVX_HISTORY_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/OVX_History.csv"


def parse_ovx_closes(text, now=None):
    """Parse Cboe's original OVX daily close file."""
    rows = pd.read_csv(StringIO(text))
    if not {"DATE", "OVX"}.issubset(rows.columns):
        raise ValueError("Cboe OVX daily close schema changed")
    days = pd.to_datetime(rows["DATE"], format="%m/%d/%Y")
    values = pd.to_numeric(rows["OVX"])
    frame = pd.DataFrame({"observation_date": days, "OVXCLS": values})
    frame = frame.loc[days.le(pd.Timestamp(completed_date(now))) & days.dt.dayofweek.lt(5)]
    frame = frame.sort_values("observation_date")
    if not frame.OVXCLS.gt(0).all():
        raise ValueError("Cboe OVX daily closes must be positive")
    return validate_observations(frame, "OVXCLS", now=now)


def supplement_closes(records, symbol, now, get, *, bounds=(0, math.inf)):
    """Only add newer, completed, original observations to a validated CSV."""
    last = date.fromisoformat(records[-1]["observation_date"])
    cutoff = completed_date(now)
    while cutoff.weekday() >= 5:
        cutoff -= timedelta(days=1)
    if last >= cutoff:
        return records, None

    url = CHART_HISTORY.format(symbol)
    additions = {}
    try:
        response = get(url, headers={"User-Agent": "MacroDashboard/1.0"}, timeout=(5, 15))
        response.raise_for_status()
        payload = response.json()
        if payload["symbol"] != f"_{symbol}" or not isinstance(payload["data"], list):
            raise ValueError("Unexpected Cboe chart history identity")
        published = datetime.fromisoformat(payload["timestamp"].replace("Z", "+00:00"))
        published = published.replace(tzinfo=timezone.utc) if published.tzinfo is None else published.astimezone(timezone.utc)
        if published > now + timedelta(minutes=1):
            raise ValueError("Cboe publication timestamp is in the future")
        # This endpoint also serves a running daily bar. Its own publication
        # timestamp must be after the US session close for the date admitted.
        cutoff = min(cutoff, completed_date(min(now, published)))
        for row in payload["data"]:
            day = date.fromisoformat(row["date"])
            if last < day <= cutoff and day.weekday() < 5:
                close = float(row["close"])
                if not math.isfinite(close) or not bounds[0] <= close <= bounds[1]:
                    raise ValueError(f"Invalid {symbol} chart close for {day}")
                if day in additions and additions[day] != close:
                    raise ValueError(f"Conflicting {symbol} chart closes for {day}")
                additions[day] = close
    except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(f"Cboe {symbol} chart history unavailable: {type(exc).__name__}")
        additions.clear()
    if symbol in ("VIX", "SKEW") and max(additions, default=last) < completed_date(now):
        quote_url = QUOTE.format(symbol)
        try:
            response = get(quote_url, headers={"User-Agent": "MacroDashboard/1.0"}, timeout=(5, 15))
            response.raise_for_status()
            payload = response.json()
            data = payload["data"]
            if payload["symbol"] != f"_{symbol}" or data["security_type"] != "index" or data["symbol"] != f"^{symbol}":
                raise ValueError("Unexpected Cboe closing quote identity")
            close = float(data["close"])
            if not math.isfinite(close) or close <= 0:
                raise ValueError("Invalid Cboe closing quote")
            if symbol == "VIX":
                row = confirmed_close(parse_cboe_quote(payload, now=now), now=now)
                if row and row["value"] == close:
                    day = date.fromisoformat(row["date"])
                    if last < day <= completed_date(now):
                        additions[day] = close
                        url = quote_url
            else:
                et = ZoneInfo("America/New_York")
                observed = datetime.fromisoformat(data["last_trade_time"]).replace(tzinfo=et)
                # The end-of-day SKEW publication is after the regular session.
                day = observed.date()
                if (last < day and day.weekday() < 5 and time(17) <= observed.time()
                        and observed <= now and close == float(data["current_price"])):
                    additions[day] = close
                    url = quote_url
        except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError) as exc:
            print(f"Cboe {symbol} closing quote unavailable: {type(exc).__name__}")
    if symbol in ("DSPX", "VIXEQ", "SKEW") and max(additions, default=last) < completed_date(now):
        from macro_platform.market_history import completed_daily_closes
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            mirror = f"https://{host}/v8/finance/chart/%5E{symbol}?range=1mo&interval=1d"
            try:
                response = get(mirror, headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 15))
                response.raise_for_status()
                nodes = response.json()["chart"]["result"]
                if len(nodes) != 1:
                    continue
                meta = nodes[0]["meta"]
                if (meta.get("symbol"), meta.get("instrumentType"), meta.get("dataGranularity")) != (
                        "^" + symbol, "INDEX", "1d"):
                    continue
                bars = completed_daily_closes(nodes[0], now=now, include_saved=False)
                closes = {r.observation_date.date(): round(float(r.close), 2) for r in bars.itertuples()}
                # Verify the overlapping official close before accepting the mirror's newer bars.
                if closes.get(last) != round(records[-1]["close"], 2):
                    continue
                newer = {day: value for day, value in closes.items()
                         if max(additions, default=last) < day <= completed_date(now)
                         and day.weekday() < 5 and bounds[0] <= value <= bounds[1]}
                if newer:
                    additions.update(newer)
                    url = mirror
                    break
            except (requests.RequestException, KeyError, TypeError, ValueError, OverflowError):
                continue
    if not additions:
        return records, None
    return records + [{"observation_date": day.isoformat(), "close": additions[day]}
                      for day in sorted(additions)], url
