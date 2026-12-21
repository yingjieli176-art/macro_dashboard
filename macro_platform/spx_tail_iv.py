"""SPX fixed-tenor tail IV. End-of-day source snapshots; never backfill missing 10Δ."""
from datetime import date, datetime
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://optionskew.com/options/SPX"
SOURCE = "Options Skew Analytics"
PATH = ROOT / "data_snapshots" / "spx_tail_iv_daily.json"
TENOR = 30

class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.words = [], []
        self.table = self.row = self.cell = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if self.skip:
            return
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.skip:
            return
        self.words.append(data)
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if self.skip:
            return
        if tag in ("th", "td") and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None

def _number(value):
    x = float(value.replace("%", "").replace("−", "-").strip())
    if not math.isfinite(x):
        raise ValueError("nonfinite observation")
    return x

def _vol(value):
    x = _number(value)
    if not 0 < x < 300:
        raise ValueError("invalid IV")
    return x

def interpolate_30d(tenors, vols):
    """Interpolate total variance in calendar days, never extrapolate."""
    pairs = sorted(zip(tenors, vols))
    if len(set(tenors)) != len(tenors) or any(t <= 0 or not 0 < v < 300 for t, v in pairs):
        raise ValueError("invalid curve")
    for t, v in pairs:
        if t == TENOR:
            return v
    for (t1, v1), (t2, v2) in zip(pairs, pairs[1:]):
        if t1 < TENOR < t2:
            w = (TENOR - t1) / (t2 - t1)
            return math.sqrt(((1-w)*t1*v1*v1 + w*t2*v2*v2) / TENOR)
    raise ValueError("no bracketing tenors")

def parse_page(html, today=None):
    parser = _Tables()
    parser.feed(html)
    words = " ".join(" ".join(parser.words).split())
    match = re.search(r"Data as of\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*\(end of day\)", words, re.I)
    if not match:
        raise ValueError("missing source end-of-day date")
    observed = datetime.strptime(match.group(1), "%d %B %Y").date()
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    if observed > today or observed.weekday() >= 5:
        raise ValueError("invalid observation date")
    history, curve = None, None
    for table in parser.tables:
        if not table:
            continue
        header = [c.lower() for c in table[0]]
        if header[:3] == ["session", "30-day atm iv", "25-delta rr"]:
            history = table[1:]
        if header[0] == "delta" and len(header) >= 3 and all(re.fullmatch(r"\d+\s*d", c) for c in header[1:]):
            curve = table
    if not history or not curve:
        raise ValueError("required source tables missing")
    records = {}
    for row in history:
        day = date.fromisoformat(row[0])
        if day > observed or day.weekday() >= 5 or len(row) < 3:
            raise ValueError("invalid history row")
        rr = _number(row[2])
        if abs(rr) >= 100:
            raise ValueError("invalid risk reversal")
        records[day.isoformat()] = {"observation_date": day.isoformat(), "atm_iv": _vol(row[1]), "rr25": rr}
    day = observed.isoformat()
    if not records or max(records) != day:
        raise ValueError("history and surface dates differ")
    tenors = [int(re.match(r"\d+", c).group()) for c in curve[0][1:]]
    rows = {r[0].replace(" ", "").lower(): r[1:] for r in curve[1:] if r}
    if "10δput" not in rows or "25δput" not in rows or "atm" not in rows:
        raise ValueError("required delta rows missing")
    try:
        vals = {key: [_vol(v) for v in rows[key]] for key in ("10δput", "25δput", "atm")}
        if any(len(v) != len(tenors) for v in vals.values()):
            raise ValueError("incomplete curve")
        p10 = interpolate_30d(tenors, vals["10δput"])
        p25 = interpolate_30d(tenors, vals["25δput"])
        atm = interpolate_30d(tenors, vals["atm"])
        if abs(atm - records[day]["atm_iv"]) > 0.5:
            raise ValueError("source tenor ATM does not match history")
    except ValueError:
        # Source can lack viable wing quotes; still retain verified reference history.
        return observed.isoformat(), list(records.values())
    records[day].update(put10_iv=round(p10, 4), put25_iv=round(p25, 4),
                        put10_atm=round(p10 - records[day]["atm_iv"], 4),
                        surface_tenors=tenors, surface_put10_iv=vals["10δput"])
    return day, list(records.values())

def merge_snapshot(previous, observed_day, rows):
    existing = {r["observation_date"]: dict(r) for r in previous.get("records", [])}
    if existing and observed_day < max(existing):
        raise ValueError("source is older than saved history")
    for row in rows:
        day = row["observation_date"]
        old = existing.setdefault(day, {})
        old.update(row)
        if "put10_iv" in old and "atm_iv" in old:
            old["put10_atm"] = round(old["put10_iv"] - old["atm_iv"], 4)
    records = [existing[d] for d in sorted(existing)]
    return {"symbol": "SPX_TAIL_IV_30D", "source": SOURCE, "source_url": SOURCE_URL,
            "method": "fixed delta, 30 calendar days; total variance interpolation, no extrapolation",
            "coverage_end": records[-1]["observation_date"], "records": records}

def load_snapshot(path=PATH):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["symbol"] != "SPX_TAIL_IV_30D" or payload["source_url"] != SOURCE_URL:
            return []
        return sorted(payload["records"], key=lambda r:r["observation_date"])
    except (OSError, ValueError, TypeError, KeyError):
        return []
