"""Refresh dated Cboe SPX/SPXW daily volume reports, retaining last-good rows."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macro_platform.spx_options import (PRODUCT, EXPANDED_PRODUCT, SOURCE_TEMPLATE,
    OCC_VOLUME_URL, occ_volume_params, parse_daily, parse_expanded_daily)

from macro_platform.option_sentiment import parse_categories, FIELDS

OUT = ROOT / "data_snapshots/spx_put_call_daily.json"


def fetch_daily(day, now=None):
    response = requests.get(SOURCE_TEMPLATE.format(day), headers={"User-Agent": "MacroDashboard/1.0"}, timeout=20)
    if response.status_code in (403, 404):
        return None  # No report on holidays or before publication; never write a zero.
    response.raise_for_status()
    payload = response.json()
    if PRODUCT in payload:
        row = parse_daily(payload, day, now=now)
    elif EXPANDED_PRODUCT in payload:
        occ = requests.get(OCC_VOLUME_URL, params=occ_volume_params(day),
                           headers={"User-Agent": "MacroDashboard/1.0"}, timeout=25)
        occ.raise_for_status()
        row = parse_expanded_daily(payload, day, occ.text, now=now)
    else:
        row = parse_daily(payload, day, now=now)
    try:
        row.update(parse_categories(payload))
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        print("Category P/C unavailable:", day, str(error), flush=True)
    return row


def refresh(previous, now, fetch=fetch_daily, backfill=False):
    start = (pd.Timestamp(now.date()) - pd.DateOffset(years=5)).strftime("%Y-%m-%d")
    existing = {r["observation_date"]: r for r in previous.get("records", []) if r["observation_date"] >= start}
    from macro_platform.spx_options import completed_report_date
    end = pd.Timestamp(completed_report_date(now))
    category_count = sum(all(field in row for field in FIELDS) for row in existing.values())
    last_attempt = pd.to_datetime(previous.get("category_backfill_attempt"), utc=True, errors="coerce")
    category_backfill = category_count < 700 and (pd.isna(last_attempt) or
                        pd.Timestamp(now) - last_attempt >= pd.Timedelta(days=7))
    begin = pd.Timestamp(start) if backfill or len(existing) < 700 or category_backfill else end - pd.Timedelta(days=14)
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(begin, end)]
    downloaded, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(fetch, day, now): day for day in days}
        for count, future in enumerate(as_completed(jobs), 1):
            try:
                row = future.result()
                if row is not None:
                    # Preserve independently validated old categories if a revised source omits them.
                    prior = existing.get(row["observation_date"], {})
                    if not all(field in row for field in FIELDS):
                        for field in FIELDS:
                            prefix = field.removesuffix("_PCR")
                            for suffix in ("_PCR", "_CALL", "_PUT", "_TOTAL"):
                                key = prefix + suffix
                                if key in prior:
                                    row[key] = prior[key]
                    existing[row["observation_date"]] = row
                    downloaded.append(row)
            except Exception as exc:
                errors.append({"date": jobs[future], "error": type(exc).__name__ + ": " + str(exc)[:180]})
            if count % 100 == 0:
                print("SPX reports", count, "/", len(days), "valid", len(downloaded), "errors", len(errors), flush=True)
    # Errors must remain visible even when older reports downloaded correctly
    # and the saved observations are unchanged. Do not change the product basket.
    for error in sorted(errors, key=lambda item: item["date"]):
        print("SPX report rejected:", error["date"], error["error"], flush=True)
    if not downloaded:
        raise RuntimeError("No verified SPX reports downloaded; saved snapshot retained")
    records = [existing[k] for k in sorted(existing)]
    if len(records) < 700:
        raise RuntimeError(f"SPX history too short: {len(records)}; saved snapshot retained")
    if records == previous.get("records") and not category_backfill:
        return None
    return dict(product=PRODUCT, ratio_basis="put_volume/call_volume", unit="ratio", source="Cboe Daily Market Statistics",
                source_url="https://www.cboe.com/markets/us/options/market-statistics/daily",
                source_template=SOURCE_TEMPLATE, updated_at=now.isoformat(), records=records,
                category_backfill_attempt=now.isoformat() if category_backfill else previous.get("category_backfill_attempt"),
                category_record_count=sum(all(field in row for field in FIELDS) for row in records),
                record_count=len(records), coverage_start=records[0]["observation_date"],
                coverage_end=records[-1]["observation_date"], fetch_errors=errors)


def main():
    previous = json.loads(OUT.read_text()) if OUT.exists() else {}
    payload = refresh(previous, datetime.now(timezone.utc), backfill="--backfill" in sys.argv)
    if payload is not None:
        tmp = OUT.with_suffix(".json.tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
        tmp.replace(OUT)
        print("SPX P/C", payload["record_count"], payload["coverage_end"], "errors", len(payload["fetch_errors"]))


if __name__ == "__main__":
    main()

