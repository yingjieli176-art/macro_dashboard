"""Singapore 92 RON FOB minus same-day Dated Brent, USD per barrel."""
import json
import math
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.request import urlopen

SOURCE = "https://mas-epg-econtech.github.io/middle-east-monitor/global_shocks.html"
PATH = Path(__file__).resolve().parents[1] / "data_snapshots/singapore_gasoline.json"


def parse(html):
    def prices(label):
        pattern = r'"label"\s*:\s*"' + re.escape(label) + r'"\s*,\s*"data"\s*:\s*(\[)'
        match = re.search(pattern, html)
        if not match:
            raise ValueError(f"Missing {label}")
        rows, _ = json.JSONDecoder().raw_decode(html, match.start(1))
        result = {}
        for row in rows:
            day, value = row["x"], row["y"]
            if value is None or date.fromisoformat(day) > date.today():
                continue
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid {label} price on {day}")
            if day in result and result[day] != value:
                raise ValueError(f"Conflicting {label} prices on {day}")
            result[day] = value
        return result

    fuel, crude = prices("Singapore 92 RON"), prices("Dated Brent")
    pairs = {d: [fuel[d], crude[d]] for d in sorted(fuel.keys() & crude.keys())}
    if not pairs:
        raise ValueError("No paired Singapore gasoline and Dated Brent prices")
    return pairs


def load_snapshot(path=PATH):
    if not path.exists():
        return []
    pairs = json.loads(path.read_text(encoding="utf-8"))["prices"]
    return [[d, float(Decimal(str(g)) - Decimal(str(b)))] for d, (g, b) in sorted(pairs.items())]


def update(html, path=PATH):
    new = parse(html)
    old = json.loads(path.read_text(encoding="utf-8"))["prices"] if path.exists() else {}
    if old and max(new) < max(old):
        raise ValueError("Singapore source regressed")
    pairs = {**old, **new}
    if pairs != old:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(source=SOURCE, columns=["Singapore 92 RON FOB", "Dated Brent"],
                                       unit="USD/bbl", prices=pairs), sort_keys=True, allow_nan=False) + "\n",
                       encoding="utf-8")
        tmp.replace(path)
    return date.fromisoformat(max(pairs))


if __name__ == "__main__":
    with urlopen(SOURCE, timeout=25) as response:
        latest = update(response.read().decode("utf-8"))
    if latest < date.today() - timedelta(days=7):
        print(f"::warning::Singapore gasoline spread source last paired date {latest}")
    else:
        print(f"Singapore gasoline spread through {latest}")
