"""Published EIA refinery utilization and matched-day diesel spot cracks."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html import unescape
import json
import math
from pathlib import Path
import re
from urllib.request import Request, urlopen

SNAPSHOT = Path(__file__).resolve().parents[1] / "data_snapshots/us_refining.json"
BASE = "https://www.eia.gov/dnav/pet/hist/"
SOURCES = {
    "utilization": BASE + "LeafHandler.ashx?f=W&n=PET&s=WPULEUS3",
    "diesel": BASE + "EER_EPD2DXL0_PF4_Y35NY_DPGD.htm",
    "wti": BASE + "rwtcd.htm",
}
TITLES = {
    "utilization": "U.S. Percent Utilization of Refinery Operable Capacity",
    "diesel": "New York Harbor Ultra-Low Sulfur No 2 Diesel Spot Price",
    "wti": "Cushing, OK WTI Spot Price FOB",
}
START = date(2021, 1, 1)
GALLONS_PER_BARREL = 42
SERIES = ("utilization", "diesel_crack")


def parse_history(page, source, today):
    title = re.search(r"<title>(.*?)</title>", page, re.I | re.S)
    if not title or TITLES[source] not in unescape(title[1]):
        raise ValueError(f"Unexpected EIA series: {source}")
    observations = {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)
        if not cells:
            continue
        heading, *values = [unescape(value).strip() for value in cells]
        if source == "utilization":
            month = re.fullmatch(r"(\d{4})-[A-Za-z]{3}", heading)
            if not month:
                continue
            entries = [(datetime.strptime(f"{month[1]}-{day}", "%Y-%m/%d").date(), value)
                       for day, value in zip(values[::2], values[1::2]) if re.fullmatch(r"\d{2}/\d{2}", day)]
        else:
            week = re.match(r"(\d{4} [A-Za-z]{3}-\s*\d{1,2}) to ", heading)
            if not week or len(values) != 5:
                continue
            monday = datetime.strptime(week[1], "%Y %b-%d").date()
            if monday.weekday() != 0:
                continue
            entries = [(monday + timedelta(days=i), value) for i, value in enumerate(values)]
        for day, value in entries:
            if START <= day <= today and re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                price = Decimal(value)
                if source != "utilization" or 0 <= price <= 110:
                    observations[day.isoformat()] = price
    return observations


def load_snapshot():
    try:
        payload = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        if payload["sources"] == SOURCES:
            return payload["series"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def refresh():
    today = datetime.now(timezone.utc).date()
    histories = {}
    for key, url in SOURCES.items():
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 MacroDashboard/1.0"})
        with urlopen(request, timeout=30) as response:
            histories[key] = parse_history(response.read().decode("utf-8", errors="replace"), key, today)
    diesel, wti = histories["diesel"], histories["wti"]
    updated = {
        "utilization": histories["utilization"],
        "diesel_crack": {day: diesel[day] * GALLONS_PER_BARREL - wti[day] for day in diesel.keys() & wti.keys()},
    }
    previous = load_snapshot()
    result = {}
    for key, observations in updated.items():
        stored = dict(previous.get(key, []))
        minimum = 200 if key == "utilization" else 1000
        if (len(observations) < minimum or max(observations) < max(stored, default="")
                or not all(math.isfinite(value) for value in observations.values())):
            raise ValueError(f"Incomplete or regressed EIA history: {key}")
        stored.update({day: float(value) for day, value in observations.items()})
        result[key] = [[day, stored[day]] for day in sorted(stored)]
        print(key, len(stored), result[key][-1])
    if result != previous:
        temporary = SNAPSHOT.with_suffix(".tmp")
        temporary.write_text(json.dumps({"sources": SOURCES, "series": result}, separators=(",", ":")) + "\n",
                             encoding="utf-8")
        temporary.replace(SNAPSHOT)


if __name__ == "__main__":
    refresh()
