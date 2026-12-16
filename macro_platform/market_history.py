"""Parse observed, completed daily bars without mixing adjusted prices."""
from functools import lru_cache
import json
import math
from pathlib import Path
import pandas as pd


def completed_daily_closes(node, now=None, *, include_saved=True):
    timestamps = node.get("timestamp") or []
    values = (((node.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    if len(timestamps) != len(values):
        raise ValueError("Daily history timestamps/close length mismatch")
    if not timestamps:
        return pd.DataFrame(columns=["observation_date", "close"])
    meta = node.get("meta") or {}
    instrument = str(meta.get("instrumentType", "")).upper()
    tz_name = "UTC" if instrument == "CRYPTOCURRENCY" else meta.get("exchangeTimezoneName") or "UTC"
    clock = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    clock = clock.tz_localize("UTC") if clock.tzinfo is None else clock.tz_convert("UTC")
    dates = pd.to_datetime(timestamps, unit="s", utc=True, errors="coerce")
    try:
        local_dates = dates.tz_convert(tz_name).tz_localize(None).normalize()
        today = clock.tz_convert(tz_name).tz_localize(None).normalize()
    except (KeyError, ValueError):
        local_dates = dates.tz_localize(None).normalize()
        today = clock.tz_localize(None).normalize()
    completed = local_dates < today
    # A same-day equity/futures bar is usable only after the source's
    # explicit session end. Crypto daily bars complete at UTC midnight.
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    if instrument != "CRYPTOCURRENCY":
        try:
            start = pd.Timestamp(float(regular["start"]), unit="s", tz="UTC")
            end = pd.Timestamp(float(regular["end"]), unit="s", tz="UTC")
            if start < end <= clock and start.tz_convert(tz_name).tz_localize(None).normalize() == today:
                completed = completed | (local_dates == today)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        # The provider can advance currentTradingPeriod to tomorrow during
        # today's post-market session. That must not discard today's close.
        # Prefer explicit historical windows, including shortened sessions.
        def sessions(value):
            if isinstance(value, dict):
                if "start" in value and "end" in value:
                    yield value
                elif "regular" in value:
                    yield from sessions(value["regular"])
            elif isinstance(value, list):
                for item in value:
                    yield from sessions(item)
        for period in sessions(node.get("tradingPeriods") or meta.get("tradingPeriods") or []):
            try:
                start = pd.Timestamp(float(period["start"]), unit="s", tz="UTC")
                end = pd.Timestamp(float(period["end"]), unit="s", tz="UTC")
                day = start.tz_convert(tz_name).tz_localize(None).normalize()
                if start < end <= clock:
                    completed = completed | (local_dates == day)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        # Conservative fallback only for a rolled-forward regular session on
        # known cash exchanges, after their full-day close plus 15 minutes.
        # Unknown venues and futures still require explicit session evidence.
        close_times = {"America/New_York": (16, 15), "Asia/Hong_Kong": (16, 15),
                       "Asia/Tokyo": (15, 45)}
        # DXY continues publishing after the US cash-equity close.
        if (instrument in {"EQUITY", "ETF", "INDEX"} and tz_name in close_times
                and meta.get("symbol") != "DX-Y.NYB"):
            try:
                next_start = pd.Timestamp(float(regular["start"]), unit="s", tz="UTC")
                local_clock = clock.tz_convert(tz_name)
                next_day = next_start.tz_convert(tz_name).tz_localize(None).normalize()
                if (next_day > today and local_clock.weekday() < 5
                        and (local_clock.hour, local_clock.minute) >= close_times[tz_name]):
                    completed = completed | (local_dates == today)
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
        # COMEX gold/silver/copper and NYMEX WTI finish their full daily
        # session at 16:00 Chicago time (CME product specifications).
        # Once the next overnight session starts, currentTradingPeriod no
        # longer describes the just-completed observation date.
        if instrument == "FUTURE" and meta.get("symbol") in {"GC=F", "SI=F", "HG=F", "CL=F"}:
            local_clock = clock.tz_convert("America/Chicago")
            if local_clock.weekday() < 5 and (local_clock.hour, local_clock.minute) >= (16, 15):
                closed_day = local_clock.tz_localize(None).normalize()
                completed = completed | (local_dates == closed_day)
    frame = pd.DataFrame({"observation_date": local_dates, "close": pd.to_numeric(values, errors="coerce")})
    valid = frame["close"].map(lambda value: pd.notna(value) and math.isfinite(float(value)) and value > 0)
    frame = frame.loc[completed & valid].dropna(subset=["observation_date"])
    if include_saved and instrument == "CRYPTOCURRENCY" and meta.get("symbol") in ("BTC-USD", "ETH-USD"):
        from macro_platform.crypto_closes import load_closes

        closes = load_closes().get(meta["symbol"], {})
        if closes:
            fallback = pd.DataFrame({"observation_date": pd.to_datetime(list(closes)),
                                     "close": list(closes.values())})
            fallback = fallback.loc[fallback.observation_date.lt(today)]
            frame = pd.concat([fallback, frame], ignore_index=True).drop_duplicates("observation_date", keep="last")
    if (meta.get("symbol") in {"^GSPC", "^NDX", "RSP"} and meta.get("currency") == "USD"
            and meta.get("dataGranularity") == "1d" and tz_name == "America/New_York"
            and instrument == ("ETF" if meta["symbol"] == "RSP" else "INDEX")):
        # During publication the chart can end yesterday while its regular-session
        # quote already carries today's closing print. Never use postMarketPrice.
        expected = latest_us_session(clock)
        if meta.get("regularMarketTime") is not None:
            observed = pd.to_datetime(meta["regularMarketTime"], unit="s", utc=True, errors="coerce")
            observed = observed.tz_convert(tz_name)
            close_time = expected.tz_localize(tz_name) + pd.Timedelta(hours=16)
            # Honor an explicitly dated early close from the same session.
            end = pd.to_datetime(regular.get("end"), unit="s", utc=True, errors="coerce")
            if pd.notna(end) and end.tz_convert(tz_name).date() == expected.date():
                close_time = end.tz_convert(tz_name)
            if pd.isna(observed) or observed > clock or observed < close_time:
                frame = frame.loc[frame.observation_date.lt(expected)]
            elif observed.date() == expected.date() and not frame.observation_date.eq(expected).any():
                price = pd.to_numeric(meta.get("regularMarketPrice"), errors="coerce")
                if pd.notna(price) and math.isfinite(price) and price > 0:
                    frame = pd.concat([frame, pd.DataFrame({"observation_date": [expected], "close": [price]})],
                                      ignore_index=True)
    return frame.sort_values("observation_date").drop_duplicates("observation_date", keep="last").reset_index(drop=True)


SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / "data_snapshots"
METAL_FILES = {"GC=F": "gold_daily.json", "SI=F": "silver_daily.json"}


def saved_daily_closes(symbol):
    """Provide independently stored observations even if both live requests time out."""
    frame = pd.DataFrame(columns=["observation_date", "close"])
    if symbol in ("BTC-USD", "ETH-USD"):
        from macro_platform.crypto_closes import load_closes
        records = load_closes().get(symbol, {})
        frame = pd.DataFrame(list(records.items()), columns=frame.columns)
    elif symbol in METAL_FILES:
        try:
            saved = json.loads((SNAPSHOT_DIR / METAL_FILES[symbol]).read_text())
            if saved["symbol"] == symbol:
                frame = pd.DataFrame(saved["records"], columns=frame.columns)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    elif symbol == "^NDX":
        from data import _read_fred_success
        saved = _read_fred_success("NASDAQ100")
        if saved is not None:
            frame = saved.rename(columns={"NASDAQ100": "close"})
    if frame.empty:
        return frame
    frame["observation_date"] = pd.to_datetime(frame.observation_date, errors="coerce")
    frame["close"] = pd.to_numeric(frame.close, errors="coerce")
    today = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    completed = frame.observation_date.lt(today) if symbol in ("BTC-USD", "ETH-USD") else frame.observation_date.le(today)
    return frame.loc[completed & frame.close.gt(0) & frame.close.lt(float("inf"))].sort_values("observation_date")


@lru_cache(maxsize=1)
def _us_business_day():
    from pandas.tseries.holiday import GoodFriday, Holiday, USFederalHolidayCalendar, sunday_to_monday

    calendar = USFederalHolidayCalendar()
    calendar.rules = [rule for rule in calendar.rules
                      if rule.name not in {"Columbus Day", "Veterans Day", "New Year's Day"}]
    calendar.rules.extend([GoodFriday, Holiday("New Year", month=1, day=1, observance=sunday_to_monday)])
    return pd.offsets.CustomBusinessDay(calendar=calendar)


def us_regular_closed(day):
    """Regular US equity/options calendar, for missing chart points only."""
    stamp = pd.Timestamp(day).normalize()
    return stamp == pd.Timestamp("2025-01-09") or not _us_business_day().is_on_offset(stamp)


def latest_us_session(now=None):
    """Last regular US equity trading date after the close publication buffer."""
    from macro_platform.tail_risk import completed_date
    return _us_business_day().rollback(pd.Timestamp(completed_date(now)))


def supplement_index_history(frame, symbol, get, now=None):
    """Append Cboe daily index closes only when the primary feed trails the session."""
    from datetime import datetime, timezone
    from macro_platform.cboe_history import supplement_closes

    now = now or datetime.now(timezone.utc)
    if frame.empty or frame.observation_date.max() >= latest_us_session(now):
        return frame
    last = frame.loc[frame.observation_date.idxmax()]
    anchor = {"observation_date": last.observation_date.date().isoformat(), "close": float(last.close)}
    records, url = supplement_closes([anchor], symbol, now, get)
    if not url:
        return frame
    extra = pd.DataFrame(records[1:])
    extra["observation_date"] = pd.to_datetime(extra.observation_date)
    result = pd.concat([frame, extra], ignore_index=True)
    result.attrs["latest_source_url"] = url
    return result
