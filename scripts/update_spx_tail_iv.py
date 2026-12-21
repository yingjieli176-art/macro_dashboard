"""Append a verified 30D SPX delta-curve observation and reference history."""
from pathlib import Path
import json
import sys
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macro_platform.spx_tail_iv import PATH, SOURCE_URL, parse_page, merge_snapshot

def main():
    req = Request(SOURCE_URL, headers={"User-Agent": "MacroDashboard/1.0", "Accept": "text/html"})
    with urlopen(req, timeout=30) as response:
        html = response.read().decode("utf-8")
    observed, rows = parse_page(html)
    previous = json.loads(PATH.read_text()) if PATH.exists() else {}
    payload = merge_snapshot(previous, observed, rows)
    if payload == previous:
        print("No new observation; actual source date:", observed)
        return
    temp = PATH.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(PATH)
    latest = next(r["observation_date"] for r in reversed(payload["records"]) if "put10_iv" in r) if any("put10_iv" in r for r in payload["records"]) else "unavailable"
    print("Source date:", observed, "latest fixed-30D 10Δ Put:", latest)

if __name__ == "__main__":
    main()
