"""Supplement the Treasury annual XML with its complete, dated homepage curve."""
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
from urllib.request import Request, urlopen

URL = "https://home.treasury.gov/api/rates/current.json"
FIELDS = {"DGS3MO": "3_mo", "DGS2": "2_yr", "DGS10": "10_yr", "DGS30": "30_yr"}
OUT = Path(__file__).resolve().parents[1] / "data_snapshots/fred_cache"


def parse_curve(data, now):
    if (data.get("schema_version") != 1 or data.get("render_mode") != "rates"
            or data.get("complete") is not True
            or data.get("title") != "Daily Treasury Par Yield Curve CMT Rates"):
        raise ValueError("Treasury has not provided a complete nominal curve")
    day = date.fromisoformat(data["effective_date"])
    published = datetime.fromisoformat(data["published_at"])
    if published.tzinfo is None or published > now or day > published.date() or day.weekday() >= 5:
        raise ValueError("Invalid Treasury observation or publication date")
    values = {series: float(data["rates"][field]) for series, field in FIELDS.items()}
    if any(not math.isfinite(value) or not -10 <= value <= 30 for value in values.values()):
        raise ValueError("Invalid Treasury yield")
    return day.isoformat(), values


def refresh(data, now):
    day, values = parse_curve(data, now)
    changes = []
    for series, value in values.items():
        path = OUT / (series + ".json")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["series_id"] != series:
            raise ValueError(f"Wrong cached series: {series}")
        rows = {row["date"]: row["value"] for row in payload["records"]}
        if max(rows) != payload["coverage_end"]:
            raise ValueError(f"Invalid cached coverage: {series}")
        if rows.get(day) == value:
            continue
        rows[day] = value
        payload["records"] = [{"date": key, "value": rows[key]} for key in sorted(rows)]
        if day >= payload["coverage_end"]:
            payload.update(coverage_end=day, source="U.S. Treasury official published CMT curve",
                           source_series=URL, latest_source_url=URL, fetched_at=int(now.timestamp()))
        changes.append((path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"))
    for path, content in changes:
        temp = path.with_suffix(".tmp")
        temp.write_text(content, encoding="utf-8")
        temp.replace(path)
    print(f"Treasury published {day}: {values}; refreshed {len(changes)} series")


def check_latest(now):
    import pandas as pd
    from pandas.tseries.holiday import GoodFriday, USFederalHolidayCalendar
    from zoneinfo import ZoneInfo

    local = now.astimezone(ZoneInfo("America/New_York"))
    day = pd.Timestamp(local.date())
    calendar = USFederalHolidayCalendar()
    calendar.rules = [*calendar.rules, GoodFriday]
    business_day = pd.offsets.CustomBusinessDay(calendar=calendar)
    expected = (business_day.rollback(day) if local.hour >= 18 else day - business_day).date().isoformat()
    observed = {}
    for series in FIELDS:
        payload = json.loads((OUT / (series + ".json")).read_text(encoding="utf-8"))
        observed[series] = {row["date"] for row in payload["records"]}
    common = set.intersection(*observed.values())
    latest = max(common, default="")
    print(f"Treasury shared observation: {latest or 'missing'}; expected: {expected}")
    if latest < expected:
        raise SystemExit(f"Treasury official curve pending for {expected}; latest complete curve {latest}")


if __name__ == "__main__":
    import sys

    now = datetime.now(timezone.utc)
    if "--check" in sys.argv:
        check_latest(now)
    else:
        request = Request(URL, headers={"User-Agent": "Mozilla/5.0 MacroDashboard/1.0"})
        with urlopen(request, timeout=25) as response:
            refresh(json.load(response), datetime.now(timezone.utc))
