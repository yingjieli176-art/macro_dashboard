"""Original EIA daily spot benchmark history (daily observations, batch release)."""
from datetime import datetime
import re

import pandas as pd
from lxml import html

URLS = {
    "DCOILBRENTEU": "https://www.eia.gov/dnav/pet/hist/RBRTED.htm",
    "DCOILWTICO": "https://www.eia.gov/dnav/pet/hist/RWTCd.htm",
}
TITLES = {
    "DCOILBRENTEU": "Europe Brent Spot Price FOB",
    "DCOILWTICO": "Cushing, OK WTI Spot Price FOB",
}


def parse_history(document, series_id, now=None):
    tree = html.fromstring(document)
    if TITLES[series_id] not in " ".join(tree.xpath("//text()")):
        raise ValueError("Incorrect EIA spot price benchmark")
    rows = []
    today = pd.Timestamp.now(tz="UTC").date() if now is None else pd.Timestamp(now).date()
    for row in tree.xpath("//tr"):
        cells = [" ".join(cell.text_content().split()) for cell in row.xpath("./td|./th")]
        if len(cells) != 6:
            continue
        match = re.fullmatch(r"(\d{4})\s+([A-Za-z]{3})-\s*(\d{1,2})\s+to\s+[A-Za-z]{3}-\s*\d{1,2}", cells[0])
        if not match:
            continue
        first = pd.Timestamp(datetime.strptime(" ".join(match.groups()), "%Y %b %d"))
        if first.weekday() != 0:
            raise ValueError("EIA week does not start Monday")
        for offset, value in enumerate(cells[1:]):
            if value in ("", "-", "--", "NA", "W"):
                continue
            day = first + pd.Timedelta(days=offset)
            price = float(value.replace(",", ""))
            if day.date() > today or not pd.notna(price) or abs(price) == float("inf"):
                raise ValueError("Invalid EIA daily observation")
            rows.append((day, price))
    frame = pd.DataFrame(rows, columns=["date", "value"]).sort_values("date")
    frame = frame.loc[frame.date.ge(pd.Timestamp("2020-01-01"))]
    if len(frame) < 12 or frame.date.duplicated().any():
        raise ValueError("EIA spot history missing or duplicated")
    return frame.reset_index(drop=True)


def fetch_history(session, series_id, timeout=(8, 20)):
    response = session.get(URLS[series_id], timeout=timeout,
                           headers={"User-Agent": "MacroDashboard/1.0"})
    response.raise_for_status()
    frame = parse_history(response.text, series_id)
    frame.attrs["latest_source_url"] = URLS[series_id]
    return frame
