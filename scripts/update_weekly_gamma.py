"""Download Massive expiration-level analytics and preserve verified history."""
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from macro_platform.tail_risk import completed_date
from macro_platform.weekly_gamma import API_URL, SERIES, SNAPSHOT, aggregate_weekly


def fetch_rows(session, symbol, start, end):
    url = API_URL
    params = {
        "underlying_ticker": symbol,
        "date.gte": start.isoformat(),
        "date.lte": end.isoformat(),
        "limit": 50000,
    }
    while url:
        if urlsplit(url).netloc != urlsplit(API_URL).netloc or urlsplit(url).scheme != "https":
            raise ValueError("Unexpected Massive pagination URL")
        response = session.get(url, params=params, timeout=45, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError(f"{symbol}: Massive HTTP {response.status_code}")
        payload = response.json()
        if payload.get("status") != "OK":
            raise ValueError(f"{symbol}: Massive analytics unavailable")
        yield from payload.get("results", [])
        url, params = payload.get("next_url"), None


def main():
    key = os.environ.get("MASSIVE_API_KEY")
    if not key:
        raise SystemExit("MASSIVE_API_KEY with expiration analytics access is required")
    last_session = completed_date()
    prior = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else {}
    updated = dict(prior)
    failures = []
    with requests.Session() as session:
        session.headers["Authorization"] = f"Bearer {key}"
        for symbol in SERIES:
            history = prior.get(symbol, {})
            latest = date.fromisoformat(max(history)) if history else last_session - timedelta(days=365)
            start = max(last_session - timedelta(days=365), latest - timedelta(days=7))
            try:
                values = aggregate_weekly(fetch_rows(session, symbol, start, last_session), last_session)
                if not values:
                    raise ValueError(f"{symbol}: no usable same-week observations")
                updated[symbol] = {**history, **values}
            except (ValueError, KeyError, TypeError, requests.RequestException) as error:
                print(f"{symbol}: refresh failed ({type(error).__name__})", file=sys.stderr)
                failures.append(symbol)
    if updated != prior:
        temporary = SNAPSHOT.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(updated, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
        temporary.replace(SNAPSHOT)
    if failures:
        raise SystemExit("Weekly GEX unavailable: " + ", ".join(failures))


if __name__ == "__main__":
    main()
