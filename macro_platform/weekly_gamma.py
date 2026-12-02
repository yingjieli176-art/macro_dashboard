"""Net index-option GEX for expirations remaining in the observation week."""
from datetime import date, timedelta
import json
import math
from pathlib import Path

import pandas as pd

from macro_platform.tail_risk import completed_date

SNAPSHOT = Path(__file__).resolve().parents[1] / "data_snapshots/weekly_gex_daily.json"
API_URL = "https://api.massive.com/options/v1/analytics/expiration"
SOURCE_DOC = "https://massive.com/docs/rest/options/exposure/expiration"
SERIES = {"SPX": "周到期 SPX Net GEX（R5）", "NDX": "周到期 NDX Net GEX（R5）"}
COLORS = {"SPX": "#7c3aed", "NDX": "#b45309"}


def aggregate_weekly(rows, last_session):
    """Sum same-week expiries and convert USD per 1% to billions USD per point."""
    seen = set()
    totals = {}
    incomplete = set()
    for row in rows:
        session = date.fromisoformat(row["date"])
        expiry = date.fromisoformat(row["expiration_date"])
        friday = session + timedelta(days=4 - session.weekday())
        if not session <= expiry <= friday or session > last_session:
            continue
        key = (session, expiry)
        if key in seen:
            raise ValueError("Duplicate GEX expiry")
        seen.add(key)
        exposure = row.get("gamma_exposure")
        spot = row.get("underlying_price")
        if exposure is None or spot is None:
            incomplete.add(session)
            continue
        if not math.isfinite(exposure) or not math.isfinite(spot) or spot <= 0:
            raise ValueError("Invalid GEX exposure or index level")
        totals[session] = totals.get(session, 0.0) + exposure / (spot * 0.01) / 1e9
    return {day.isoformat(): value for day, value in sorted(totals.items())
            if day not in incomplete}


def load_weekly_snapshot():
    try:
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        return {
            symbol: pd.DataFrame(
                ((pd.Timestamp(day), value) for day, value in snapshot.get(symbol, {}).items()
                 if date.fromisoformat(day) <= completed_date() and math.isfinite(value)),
                columns=["observation_date", "GEX_BN"],
            ).sort_values("observation_date")
            for symbol in SERIES
        }
    except (OSError, TypeError, ValueError):
        return {}
