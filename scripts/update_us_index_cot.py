"""Publish CFTC futures-only gross shorts, retaining historical positions."""
import json
from pathlib import Path
import sys
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from macro_platform.us_index_cot import API_URL, CONTRACTS, SNAPSHOT, fetch_positions, load_positions


def main():
    old = load_positions()
    updated = dict(old)
    successes = 0
    for symbol in CONTRACTS:
        try:
            current = fetch_positions(symbol)
            previous = old.get(symbol, [])
            if previous and current[-1]["observation_date"] < previous[-1]["observation_date"]:
                raise ValueError(f"CFTC source regressed for {symbol}")
            by_day = {row["observation_date"]: row for row in previous + current}
            updated[symbol] = [by_day[day] for day in sorted(by_day)]
            print(symbol, updated[symbol][-1])
            successes += 1
        except (requests.RequestException, ValueError, KeyError, TypeError, OSError) as exc:
            print(f"::warning::{symbol} CFTC unavailable; last-good retained: {exc}", flush=True)
    if not successes:
        raise RuntimeError("Neither CFTC index contract could be verified")
    if updated != old:
        temporary = SNAPSHOT.with_suffix(".tmp")
        temporary.write_text(json.dumps({"source": API_URL, "series": updated}, separators=(",", ":")) + "\n")
        temporary.replace(SNAPSHOT)


if __name__ == "__main__":
    main()
