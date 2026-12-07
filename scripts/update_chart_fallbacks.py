"""Capture independently validated daily metal closes and China government yields."""
import json
import sys
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from macro_platform import asia_rates
from macro_platform.market_history import METAL_FILES, SNAPSHOT_DIR
from scripts.update_dxy_snapshot import collect


def update_yields():
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=1,
                          status_forcelist=[429, 502, 503, 504])))
        frame = asia_rates.fetch_china_gov_yields(get=session.get, timeout=(12, 25))
    previous = asia_rates.saved_china_yields()
    for field in ("china_2y", "china_10y"):
        observed = frame.dropna(subset=[field])
        saved = previous.dropna(subset=[field])
        if len(observed) < 900 or (not saved.empty and
                observed.observation_date.max() < saved.observation_date.max()):
            raise ValueError(f"Incomplete or regressing {field} history")
    if not previous.empty:
        frame = (frame.set_index("observation_date").combine_first(previous.set_index("observation_date"))
                 .sort_index().reset_index())
    frame["observation_date"] = frame.observation_date.dt.strftime("%Y-%m-%d")
    path = asia_rates.CHINA_SNAPSHOT
    records = json.loads(frame.to_json(orient="records", double_precision=15))
    payload = {"source_url": asia_rates.CHINA_TREASURY_URL, "records": records}
    if path.exists() and json.loads(path.read_text()) == payload:
        return
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    temp.replace(path)


if __name__ == "__main__":
    failed = []
    for symbol, filename in METAL_FILES.items():
        try:
            collect(symbol, SNAPSHOT_DIR / filename)
        except Exception as exc:
            print(symbol, type(exc).__name__, str(exc), flush=True)
            failed.append(symbol)
    try:
        update_yields()
    except Exception as exc:
        print("China government yields", type(exc).__name__, str(exc), flush=True)
        failed.append("China yields")
    if failed:
        sys.exit("Could not update: " + ", ".join(failed))
