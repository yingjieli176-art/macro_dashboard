"""Publish the three official CSI daily histories together, or keep last-good."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macro_platform.china_equity import (
    SERIES, SNAPSHOT, SOURCE, PRICE_BASIS, completed_china_date, parse_csindex_history,
)
from macro_platform.equity_drawdown import calculate_drawdown


def save_snapshot(histories, path=SNAPSHOT, now=None):
    cutoff = completed_china_date(now)
    old = json.loads(path.read_text()) if path.exists() else {}
    output = {}
    for code, config in SERIES.items():
        frame = calculate_drawdown(histories[code]).dropna(subset=["close"])
        if len(frame) < 2000 or frame.observation_date.min() > pd.Timestamp(config["base_date"]) + pd.Timedelta(days=10):
            raise ValueError(f"{code}: incomplete history; historical highs may be missing")
        latest = frame.observation_date.max()
        if latest > cutoff or latest + pd.offsets.BDay(3) < cutoff:
            raise ValueError(f"{code}: future, incomplete or stale daily history")
        if frame.observation_date.dt.dayofweek.ge(5).any():
            raise ValueError(f"{code}: unexpected weekend observation")
        records = [{"date": row.observation_date.strftime("%Y-%m-%d"), "close": float(row.close)}
                   for row in frame.itertuples()]
        old_dates = {row["date"] for row in ((old.get("series") or {}).get(code) or {}).get("records", [])}
        if not old_dates.issubset({row["date"] for row in records}):
            raise ValueError(f"{code}: lost verified observations; retaining snapshot")
        output[code] = {"code": code, "name": config["name"], "frequency": "1d", "source": SOURCE,
                        "base_date": config["base_date"], "records": records}
    if output == old.get("series") and old.get("price_basis") == PRICE_BASIS:
        return False
    payload = {"price_basis": PRICE_BASIS, "source": SOURCE,
               "fetched_at": datetime.now(timezone.utc).isoformat(), "series": output}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(path)
    return True


def collect_history(code, previous=None):
    end = completed_china_date()
    start = "19900101"
    if previous:
        # Recheck recent corrections, and backfill every session after an outage.
        last = pd.Timestamp(previous[-1]["date"])
        start = (min(last, end) - pd.Timedelta(days=45)).strftime("%Y%m%d")
    params = {"indexCode": code, "startDate": start, "endDate": end.strftime("%Y%m%d")}
    for attempt in range(3):
        try:
            response = requests.get(SOURCE, params=params, timeout=(8, 20))
            response.raise_for_status()
            payload = response.json()
            # CSI can return a synthetic carry-in exactly at the left boundary.
            if previous:
                payload["data"] = [r for r in payload.get("data") or [] if str(r["tradeDate"]) > start]
            recent = parse_csindex_history(payload, code)
            if recent.empty:
                raise ValueError(f"{code}: no completed closes from CSI")
            break
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    if not previous:
        return recent
    saved = pd.DataFrame(previous).rename(columns={"date": "observation_date"})
    saved["observation_date"] = pd.to_datetime(saved.observation_date)
    if recent.observation_date.max() < saved.observation_date.max():
        raise ValueError(f"{code}: source response is older than saved history")
    return (pd.concat([saved, recent], ignore_index=True)
            .drop_duplicates("observation_date", keep="last").sort_values("observation_date"))


def main():
    from concurrent.futures import ThreadPoolExecutor
    old = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else {}
    def load(code):
        node = old.get("series", {}).get(code, {})
        previous = (node.get("records") if old.get("price_basis") == PRICE_BASIS
                    and node.get("code") == code and node.get("source") == SOURCE else None)
        return collect_history(code, previous)
    with ThreadPoolExecutor(max_workers=3) as pool:
        histories = dict(zip(SERIES, pool.map(load, SERIES)))
    print(f"Snapshot changed={save_snapshot(histories)}")
    for code, frame in histories.items():
        print(code, len(frame), str(frame.observation_date.min().date()), str(frame.observation_date.max().date()))


if __name__ == "__main__":
    main()
