"""Fetch completed daily MOVE observations; preserve last good data on failure."""
import json
from pathlib import Path
import sys
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from macro_platform.move_index import SNAPSHOT, prepare_snapshot
from macro_platform.tail_risk import completed_date


def main():
    previous = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else None
    last_error = None
    best = None
    # Extend verified history with a small request. Bootstrap new installations with five years.
    window = "1mo" if previous and previous.get("record_count", 0) >= 1000 else "5y"
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            response = requests.get(f"https://{host}/v8/finance/chart/%5EMOVE",
                params={"range": window, "interval": "1d", "includePrePost": "false"},
                headers={"User-Agent": "Mozilla/5.0 (compatible; MacroDashboard/1.0)"}, timeout=(5, 25))
            response.raise_for_status()
            payload = prepare_snapshot(response.json(), previous)
            if payload is None:
                if previous["coverage_end"] >= completed_date().isoformat():
                    return
                continue
            if payload["record_count"] < 1000:
                raise ValueError("Incomplete five-year MOVE response")
            if best is None or payload["coverage_end"] > best["coverage_end"]:
                best = payload
            if best["coverage_end"] >= completed_date().isoformat():
                break
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            last_error = error
    if best is not None:
        temporary = SNAPSHOT.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(best, ensure_ascii=False, separators=(",", ":"))+"\n")
        temporary.replace(SNAPSHOT)
        print(best["symbol"], best["record_count"], best["coverage_end"])
        return
    if previous and last_error is None:
        return
    raise RuntimeError("No valid MOVE response; retaining last good snapshot") from last_error


if __name__ == "__main__":
    main()
