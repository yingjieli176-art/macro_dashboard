"""Recent completed Coinbase spot candles for gaps in the daily Yahoo feed."""
from datetime import datetime, time, timedelta, timezone
import json
import math
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SYMBOLS = ("BTC-USD", "ETH-USD")
API = "https://api.exchange.coinbase.com/products/{symbol}/candles"
SNAPSHOT = Path(__file__).resolve().parents[1] / "data_snapshots/crypto_daily_fallback.json"


def parse_candles(rows, start, end):
    closes = {}
    for epoch, low, high, opening, close, volume in rows:
        stamp = datetime.fromtimestamp(epoch, timezone.utc)
        day = stamp.date()
        if (start <= day < end and stamp.time() == time.min
                and math.isfinite(close) and 0 < low <= close <= high and volume > 0):
            closes[day.isoformat()] = close
    return closes


def fetch_closes(symbol, today):
    if symbol not in SYMBOLS:
        raise ValueError(f"Unsupported Coinbase product: {symbol}")
    start = today - timedelta(days=60)
    params = urlencode({"granularity": 86400, "start": f"{start}T00:00:00Z",
                        "end": f"{today}T00:00:00Z"})
    request = Request(f"{API.format(symbol=symbol)}?{params}",
                      headers={"User-Agent": "MacroDashboard/1.0"})
    with urlopen(request, timeout=20) as response:
        return parse_candles(json.load(response), start, today)


def load_closes():
    try:
        return json.loads(SNAPSHOT.read_text(encoding="utf-8"))["series"]
    except (OSError, ValueError, KeyError):
        return {}


def refresh_snapshot():
    today = datetime.now(timezone.utc).date()
    previous = load_closes()
    updated = dict(previous)
    failures = []
    for symbol in SYMBOLS:
        try:
            fetched = fetch_closes(symbol, today)
            expected = (today - timedelta(days=1)).isoformat()
            if expected not in fetched:
                raise ValueError(f"UTC close for {expected} has not arrived")
            cutoff = (today - timedelta(days=60)).isoformat()
            merged = {**previous.get(symbol, {}), **fetched}
            updated[symbol] = {day: merged[day] for day in sorted(merged) if day >= cutoff}
            print(symbol, expected, fetched[expected])
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            print(f"{symbol}: {exc}")
            failures.append(symbol)
    if updated != previous:
        temporary = SNAPSHOT.with_suffix(".tmp")
        payload = {"source": API, "timezone": "UTC", "series": updated}
        temporary.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
        temporary.replace(SNAPSHOT)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(refresh_snapshot())
