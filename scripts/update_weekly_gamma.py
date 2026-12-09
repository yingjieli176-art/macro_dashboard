"""Download Massive expiration-level analytics and preserve verified history."""
import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from macro_platform.tail_risk import completed_date
from macro_platform.weekly_gamma import API_URL, SERIES, SNAPSHOT, aggregate_weekly, finite_number

MAX_PAGES = 100


def fetch_rows(session, symbol, start, end, limit=50000):
    url = API_URL
    params = {
        "underlying_ticker": symbol,
        "date.gte": start.isoformat(),
        "date.lte": end.isoformat(),
        "limit": limit,
    }
    origin = urlsplit(API_URL)
    cursors = set()
    for page in range(MAX_PAGES):
        if page:
            target = urlsplit(url)
            if (target.scheme, target.netloc, target.path) != (origin.scheme, origin.netloc, origin.path):
                raise ValueError("Unexpected Massive pagination endpoint")
            query = parse_qsl(target.query, keep_blank_values=True)
            if target.fragment or len(query) != 1 or query[0][0] != "cursor" or not query[0][1]:
                raise ValueError("Malformed Massive pagination cursor")
            cursor = query[0][1]
            if cursor in cursors:
                raise ValueError("Repeated Massive pagination cursor")
            cursors.add(cursor)
        response = session.get(url, params=params, timeout=(5, 20), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f"Massive HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Massive response is not JSON") from None
        if not isinstance(payload, dict) or payload.get("status") != "OK":
            raise RuntimeError("Massive analytics response status is not OK")
        rows = payload.get("results")
        if not isinstance(rows, list) or (page and not rows):
            raise RuntimeError("Massive response has missing or empty continuation results")
        for row in rows:
            if (not isinstance(row, dict) or row.get("underlying_ticker") not in (symbol, f"I:{symbol}")
                    or not start <= date.fromisoformat(row["date"]) <= end):
                raise ValueError("Massive row does not match the requested symbol or date range")
            yield row
        url, params = payload.get("next_url"), None
        if url is None:
            return
        if not isinstance(url, str) or not url or not rows:
            raise ValueError("Invalid Massive continuation page")
    raise ValueError("Massive pagination exceeded the page limit")


def update(validation_date=None):
    key = os.environ.get("MASSIVE_API_KEY")
    if not key:
        raise SystemExit("MASSIVE_API_KEY with expiration analytics access is required")
    last_session = completed_date()
    if validation_date and (validation_date > last_session or validation_date.weekday() >= 5):
        raise SystemExit("Choose a completed U.S. trading session")
    prior = {}
    if validation_date is None and SNAPSHOT.exists():
        prior = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        if not isinstance(prior, dict):
            raise SystemExit("Invalid weekly GEX snapshot")
    updated = dict(prior)
    failures = []
    with requests.Session() as session:
        session.headers["Authorization"] = f"Bearer {key}"
        retry = Retry(total=2, status_forcelist=(429, 500, 502, 503, 504),
                      backoff_factor=0.5, respect_retry_after_header=False, raise_on_status=False)
        session.mount("https://", HTTPAdapter(max_retries=retry))
        for symbol in SERIES:
            history = prior.get(symbol, {})
            try:
                if not isinstance(history, dict) or any(
                    not finite_number(value) or date.fromisoformat(day) > last_session
                    for day, value in history.items()
                ):
                    raise RuntimeError("Invalid snapshot history")
                earliest = last_session - timedelta(days=365)
                latest = date.fromisoformat(max(history)) if history else earliest
                end = validation_date or last_session
                start = validation_date or max(earliest, latest - timedelta(days=7))
                rows = list(fetch_rows(session, symbol, start, end, limit=2 if validation_date else 50000))
                values = aggregate_weekly(rows, end)
                if not values:
                    raise RuntimeError("No usable same-week observations")
                if history and max(values) < max(history):
                    raise RuntimeError("Source observation date moved backwards")
                updated[symbol] = {**history, **values}
                print(f"{symbol}: {len(rows)} expiration rows, {len(values)} usable sessions, latest {max(values)}")
            except RuntimeError as error:
                print(f"{symbol}: refresh failed ({error})", file=sys.stderr)
                failures.append(symbol)
            except (ValueError, KeyError, TypeError, OverflowError, requests.RequestException) as error:
                print(f"{symbol}: refresh failed ({type(error).__name__})", file=sys.stderr)
                failures.append(symbol)
    if validation_date is None and updated != prior:
        content = json.dumps(updated, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=SNAPSHOT.parent,
                                suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
        try:
            temporary.write_text(content + "\n", encoding="utf-8")
            temporary.replace(SNAPSHOT)
        finally:
            temporary.unlink(missing_ok=True)
    if failures:
        raise SystemExit("Weekly GEX unavailable: " + ", ".join(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-date", type=date.fromisoformat,
                        help="Check a completed session with small pages and do not write a snapshot")
    update(parser.parse_args().validate_date)
