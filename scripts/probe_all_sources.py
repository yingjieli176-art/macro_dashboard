"""Compare repository observations against independently fetched source dates.

An outage remains unverified; a successful job is not proof of source freshness.
No observations are changed by this audit.
"""
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import wraps
import html
import io
import json
import re
from pathlib import Path
import sys
import threading
import time
from urllib.parse import quote

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macro_platform.market_history import completed_daily_closes
from macro_platform.tail_risk import completed_date
from macro_platform.yen_index import parse_yahoo_yen
from macro_platform.dashboard_layout import CHART_NUMBERING, MACRO_DISPLAY_NUMBER, legacy_chart_numbers


_PROBE_LOCK = threading.Lock()
_PROBE_CACHE = {}
_PROBE_STATS = {"shared_http_requests": 0, "shared_http_reuses": 0}


def shared_fetch(function):
    """Coalesce identical in-flight reads, including their failures, per run."""
    @wraps(function)
    def read(*args, **kwargs):
        key = (function.__name__, json.dumps([args, kwargs], sort_keys=True))
        with _PROBE_LOCK:
            future = _PROBE_CACHE.get(key)
            owner = future is None
            if owner:
                future = Future()
                _PROBE_CACHE[key] = future
            if function.__name__ == "get":
                _PROBE_STATS["shared_http_requests" if owner else "shared_http_reuses"] += 1
        if owner:
            try:
                future.set_result(function(*args, **kwargs))
            except Exception as error:
                future.set_exception(error)
        return future.result()
    return read


def reset_probe_cache():
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()
        _PROBE_STATS.update(shared_http_requests=0, shared_http_reuses=0)


@shared_fetch
def get(url, **kwargs):
    default_headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
    headers = {**default_headers, **kwargs.pop("headers", {})}
    response = requests.get(url, headers=headers, timeout=kwargs.pop("timeout", (12, 25)), **kwargs)
    response.raise_for_status()
    return response


def latest(frame, date, value):
    dates = pd.to_datetime(frame[date], errors="coerce")
    if date == "end_of_month":
        dates = dates + pd.offsets.MonthEnd(0)
    values = pd.to_numeric(frame[value], errors="coerce")
    valid = dates.notna() & values.notna() & values.abs().lt(float("inf"))
    return dates.loc[valid].max().strftime("%Y-%m-%d") if valid.any() else None


def snapshot(filename, date, value, symbol=None):
    try:
        data = json.loads((ROOT / "data_snapshots" / filename).read_text())
        if symbol:
            data = data["series"][symbol]
        frame = pd.DataFrame(data["records"])
        result = latest(frame, date, value)
        return result
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _vix_yahoo_latest(fetch):
    from types import SimpleNamespace

    def shared_get(url, **kwargs):
        return get(url, **{key: value for key, value in kwargs.items() if key == "params"})

    frame = fetch(SimpleNamespace(get=shared_get), "VIXCLS")
    return latest(frame, "date", "value"), frame.attrs["latest_source_url"]


def fred(symbol):
    from scripts.sync_fred_verified_cache import CBOE_FILES, TREASURY_FIELDS, _fetch_primary, _fetch_api
    if symbol == "VIXCLS":
        from macro_platform.vix_market import fetch_quote, confirmed_close, QUOTE_URL
        from scripts.sync_fred_verified_cache import _fetch_yahoo_index

        def official_closing_quote():
            close = confirmed_close(fetch_quote())
            return (close["date"] if close else None), QUOTE_URL

        checks = []
        for read in (
            lambda: cboe("VIX"),
            official_closing_quote,
            lambda: _vix_yahoo_latest(_fetch_yahoo_index),
        ):
            try:
                day, url = read()
                if day:
                    checks.append((day, url))
                if checks and max(item[0] for item in checks) >= completed_date().isoformat():
                    break
            except (requests.RequestException, ValueError, KeyError, TypeError, RuntimeError):
                continue
        if not checks:
            raise RuntimeError("Cboe and Yahoo did not return a completed VIX close")
        return max(checks, key=lambda item: item[0])
    if symbol == "OVXCLS":
        return cboe("OVX")
    if symbol in ("DCOILBRENTEU", "DCOILWTICO"):
        from macro_platform.eia_spot import URLS, fetch_history
        from types import SimpleNamespace
        checks = []
        try:
            data = fetch_history(SimpleNamespace(get=get), symbol)
            checks.append((latest(data, "date", "value"), URLS[symbol]))
        except (requests.RequestException, ValueError, KeyError, TypeError, OSError):
            pass
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv"
        try:
            data = pd.read_csv(io.StringIO(get(url, params={"id": symbol}).text))
            checks.append((latest(data, data.columns[0], symbol), url+"?id="+symbol))
        except (requests.RequestException, ValueError, KeyError, TypeError, OSError):
            pass
        if not any(day for day, _ in checks):
            raise ValueError("EIA and FRED spot price histories unavailable")
        return max((row for row in checks if row[0]), key=lambda row: row[0])
    if symbol in CBOE_FILES:
        name = CBOE_FILES[symbol].removesuffix("_History.csv")
        return cboe(name)
    if symbol in TREASURY_FIELDS:
        import xml.etree.ElementTree as ET
        from macro_platform.treasury_current import FIELDS, URL, parse_curve
        published = []
        if symbol in FIELDS:
            try:
                day, _ = parse_curve(get(URL).json(), datetime.now(timezone.utc))
                published.append((day, URL))
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pass
        kind = "daily_treasury_real_yield_curve" if symbol.startswith("DFII") else "daily_treasury_yield_curve"
        url = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
        try:
            raw = get(url,params={"data":kind,"field_tdr_date_value":datetime.now(timezone.utc).year}).text
            ns={"a":"http://www.w3.org/2005/Atom","m":"http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"}
            records=[]
            for entry in ET.fromstring(raw).findall("a:entry",ns):
                node=entry.find("a:content/m:properties",ns)
                if node is not None:
                    records.append({child.tag.rsplit("}",1)[-1]:child.text for child in node})
            day = latest(pd.DataFrame(records), "NEW_DATE", TREASURY_FIELDS[symbol])
            if day:
                published.append((day, url))
        except (requests.RequestException, ET.ParseError, ValueError, KeyError):
            # Verify the same Treasury observation through FRED when the
            # publisher XML endpoint is unavailable.
            pass
        if published:
            return max(published, key=lambda result: result[0])
    if symbol in ("WALCL", "WRESBAL"):
        from scripts.sync_fred_verified_cache import _h41_current_frame
        frame = _h41_current_frame(get("https://www.federalreserve.gov/releases/h41/current/h41.htm").text, symbol)
        return latest(frame, "date", "value"), "https://www.federalreserve.gov/releases/h41/current/h41.htm"
    if symbol in ("RRPONTSYAWARD", "RRPONTSYD"):
        from scripts.sync_fred_verified_cache import _reverse_repo_frame
        end = pd.Timestamp.now(tz="UTC").normalize()
        payload = get("https://markets.newyorkfed.org/api/rp/results/search.json", params={
            "startDate": (end-pd.Timedelta(days=45)).strftime("%Y-%m-%d"),
            "endDate": end.strftime("%Y-%m-%d")}).json()
        frame = _reverse_repo_frame(payload, symbol)
        return latest(frame, "date", "value"), "https://markets.newyorkfed.org/api/rp/results/search.json"
    if symbol in ("IORB", "EFFR", "SOFR"):
        try:
            session = requests.Session()
            session.headers.update({"User-Agent": "Mozilla/5.0 MacroDashboard/1.0"})
            frame = _fetch_primary(session, symbol)
            url = ("https://www.federalreserve.gov/datadownload/Choose.aspx?rel=PRATES" if symbol == "IORB"
                   else "https://www.newyorkfed.org/markets/reference-rates/" + symbol.lower())
            return latest(frame, "date", "value"), url
        except (requests.RequestException, ValueError, RuntimeError, KeyError):
            pass
    if symbol == "SP500":
        return us_equity("SPX")
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    try:
        frame = pd.read_csv(io.StringIO(get(url, params={"id": symbol}).text))
        return latest(frame, frame.columns[0], symbol), url + "?id=" + symbol
    except (requests.RequestException, ValueError, KeyError):
        try:
            frame = _fetch_api(requests.Session(), symbol)
            return latest(frame, "date", "value"), "https://fred.stlouisfed.org/series/" + symbol
        except Exception:
            # Never store a credential-bearing API request URL in the public
            # report or exception chain. The configured key stays in Actions.
            raise RuntimeError("FRED export and authenticated API could not be verified") from None


def yahoo_with_snapshot(symbol, filename, field):
    try:
        return yahoo(symbol)
    except Exception as live_error:
        date_key = "date" if filename in (
            "jpy_market_daily.json", "copper_market_daily.json", "nikkei225_daily.json"
        ) else "observation_date"
        stored_date = snapshot(
            filename, date_key, field,
            symbol if filename == "hk_market_daily.json" else None,
        )
        if stored_date is None:
            raise
        return (
            stored_date,
            f"https://finance.yahoo.com/quote/{symbol}/history/",
            "snapshot",
            str(live_error)[:220],
        )


def yahoo_index_date(collect):
    frame = collect()
    return latest(frame, "observation_date", "close"), frame.attrs["source_url"]


def nikkei_publisher_mirror():
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    frame = pd.read_csv(io.StringIO(get(url, params={"id": "NIKKEI225"}).text))
    return latest(frame, frame.columns[0], "NIKKEI225"), url + "?id=NIKKEI225"


def hang_seng_sina():
    import akshare

    frame = akshare.index_hk_daily_sina(symbol="HSI")
    return latest(frame, "date", "close"), "https://finance.sina.com.cn/stock/hkstock/HSI/klc2_kl.js"


def yahoo(symbol):
    # Use the exact live request window and validation of the update job.
    if symbol in ("BTC-USD", "ETH-USD"):
        from macro_platform.crypto_closes import API, fetch_closes
        today = datetime.now(timezone.utc).date()
        closes = fetch_closes(symbol, today)
        expected = (pd.Timestamp(today) - pd.Timedelta(days=1)).date().isoformat()
        if expected not in closes:
            raise ValueError(f"Coinbase has not confirmed the completed UTC candle for {expected}")
        return expected, API.format(symbol=symbol)
    if symbol in ("^N225", "^HSI"):
        if symbol == "^N225":
            from scripts.update_nikkei225_snapshot import collect_history
            alternate = nikkei_publisher_mirror
        else:
            from scripts.update_hk_market_daily import _fetch_yahoo
            collect_history = lambda: _fetch_yahoo(symbol)
            alternate = hang_seng_sina
        checks = []
        for read in (alternate, lambda: yahoo_index_date(collect_history)):
            try:
                observed, url = read()
                if observed is not None:
                    checks.append((observed, url))
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, ImportError):
                continue
        if not checks:
            raise RuntimeError(f"No independently verified {symbol} close")
        return max(checks, key=lambda row: row[0])
    if symbol == "HSTECH":
        from scripts.update_hk_market_daily import _fetch_hstech
        frame = _fetch_hstech()
        return latest(frame, "observation_date", "close"), "https://finance.sina.com.cn/stock/hkstock/HSTECH/klc2_kl.js"
    errors = []
    best = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = "https://" + host + "/v8/finance/chart/" + quote(symbol, safe="")
        try:
            try:
                from curl_cffi import requests as curl_requests
                response = curl_requests.get(
                    url,
                    params={"range": "1mo", "interval": "1d"},
                    impersonate="chrome",
                    timeout=(12, 25),
                )
                response.raise_for_status()
                payload = response.json() or {}
            except ImportError:
                payload = get(url, params={"range": "1mo", "interval": "1d"}).json() or {}
            if symbol == "JPY=X":
                frame = parse_yahoo_yen(payload)
                observed = latest(frame, "observation_date", "usd_jpy_close")
            else:
                nodes = ((payload.get("chart") or {}).get("result") or [])
                if len(nodes) != 1 or (nodes[0].get("meta") or {}).get("symbol") != symbol:
                    raise ValueError("Yahoo Finance returned no matching history")
                frame = completed_daily_closes(nodes[0], include_saved=False)
                observed = latest(frame, "observation_date", "close")
            if observed is None:
                raise ValueError("Yahoo Finance returned no completed daily close")
            if best is None or observed > best[0]:
                best = (observed, url)
        except Exception as error:
            errors.append(f"{host}: {type(error).__name__}: {error}")
            # Short-window/CDN transport may be throttled while the same
            # verified history endpoint used by the collector remains live.
            # This is a new source read, never a snapshot freshness assertion.
            try:
                response = requests.get(url, params={"range": "5y", "interval": "1d", "includePrePost": "false"},
                    headers={"User-Agent": "Mozilla/5.0 MacroDashboard/1.0"}, timeout=(5, 25))
                response.raise_for_status()
                payload = response.json() or {}
                nodes = ((payload.get("chart") or {}).get("result") or [])
                if len(nodes) != 1 or (nodes[0].get("meta") or {}).get("symbol") != symbol:
                    raise ValueError("Unexpected Yahoo history identity")
                frame = parse_yahoo_yen(payload) if symbol == "JPY=X" else completed_daily_closes(nodes[0], include_saved=False)
                observed = latest(frame, "observation_date", "usd_jpy_close" if symbol == "JPY=X" else "close")
                if observed is None:
                    raise ValueError("No completed alternate-window observation")
                if best is None or observed > best[0]:
                    best = (observed, url)
            except Exception as fallback_error:
                errors.append(f"{host} history: {type(fallback_error).__name__}: {fallback_error}")
            if "429" in str(error):
                time.sleep(1.0)
    if best is not None:
        return best
    raise RuntimeError("Yahoo Finance history unavailable: " + "; ".join(errors))

def cboe(symbol):
    from macro_platform.cboe_history import fetch_history_csv, supplement_closes
    now = datetime.now(timezone.utc)
    _, url, records = fetch_history_csv(symbol, get, now)
    bounds = (-100, 100) if symbol.startswith("COR") else (0, float("inf"))
    records, supplement = supplement_closes(records, symbol, now, get, bounds=bounds)
    return records[-1]["observation_date"], supplement or url


@shared_fetch
def hkma_table(endpoint, date, extra=None):
    url = "https://api.hkma.gov.hk/public/market-data-and-statistics/" + endpoint
    from scripts.update_hkma_snapshot import _fetch_proxy_records
    params = {"pagesize": 15, "sortby": date, "sortorder": "desc"}
    if extra:
        params.update(extra)
    rows = _fetch_proxy_records(url, params)
    return pd.DataFrame(rows), url


def hkma(endpoint, value, date):
    frame, url = hkma_table(endpoint, date)
    return latest(frame, date, value), url


@shared_fetch
def japan_frame():
    from macro_platform.asia_rates import JAPAN_CURRENT_URL, _read_japan_csv
    return _read_japan_csv(JAPAN_CURRENT_URL, offline=True)


def asia(country, value):
    from macro_platform.asia_rates import load_china_gov_yields, load_japan_gov_yields, JAPAN_CURRENT_URL, CHINA_TREASURY_URL, _read_japan_csv
    if country == "china":
        params={"type":"RPTA_WEB_TREASURYYIELD","sty":"ALL","st":"SOLAR_DATE","sr":"-1",
                "token":"894050c76af8597a853f5b408b759f5d","p":1,"ps":10,"pageNo":1,"pageNum":1}
        rows=get(CHINA_TREASURY_URL,params=params).json()["result"]["data"]
        return latest(pd.DataFrame(rows),"SOLAR_DATE",{"china_2y":"EMM00588704","china_10y":"EMM00166466"}[value]),CHINA_TREASURY_URL
    frame = japan_frame() if country == "japan" else load_china_gov_yields()
    return latest(frame, "observation_date", value), JAPAN_CURRENT_URL if country == "japan" else CHINA_TREASURY_URL


def parse_hkma_daily_page(page_html, field):
    """Extract a dated fixing from the HKMA's official daily statistics page."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", page_html))
    date_match = re.search(
        r"Date and Time.*?(\d{2})/(\d{2})/(\d{4})", text, re.I | re.S
    )
    if not date_match:
        date_match = re.search(
            r"Last revision date\s*:\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})",
            text, re.I,
        )
        if not date_match:
            raise ValueError("HKMA daily page has no publication date")
        from datetime import datetime
        observed = datetime.strptime(
            f"{date_match.group(1)} {date_match.group(2)} {date_match.group(3)}",
            "%d %B %Y",
        ).date().isoformat()
    else:
        observed = f"{date_match.group(3)}-{date_match.group(2)}-{date_match.group(1)}"

    if field == "disc_win_base_rate":
        match = re.search(
            r"Discount Window.*?Base Rate.*?([0-9]+(?:\.[0-9]+)?)\s*%",
            text, re.I | re.S,
        )
    elif field == "closing_balance":
        match = re.search(
            r"Closing Aggregate Balance.{0,180}?([0-9][0-9,]*)\s*mn",
            text, re.I | re.S,
        )
    else:
        raise KeyError(field)
    if not match:
        raise ValueError(f"HKMA daily page missing {field}")
    value = float(match.group(1).replace(",", ""))
    return observed, value

def hkma_daily_value(field, today=None):
    base = "https://www.hkma.gov.hk/eng/data-publications-and-research/data-and-statistics/daily-monetary-statistics"
    today = today or pd.Timestamp.now(tz="Asia/Hong_Kong").date()
    errors = []
    # HKMA publishes a dated static page after the close of each Hong Kong
    # business day. Walk back over weekends/holidays until the latest page exists.
    for offset in range(8):
        day = today - pd.Timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        url = f"{base}/{day:%Y}/{day:%m}/ms-{day:%Y%m%d}/"
        proxy_url = "https://r.jina.ai/http://" + url.removeprefix("https://")
        for candidate_url in (url, proxy_url):
            try:
                observed, _ = parse_hkma_daily_page(get(candidate_url).text, field)
                return observed, url
            except Exception as error:
                errors.append(f"{candidate_url}: {type(error).__name__}: {error}")
    raise ValueError("HKMA daily page publication unavailable: " + "; ".join(errors[-6:]))

def hibor(field):
    # HKAB publishes the last business-day fixing on its official rates page.
    # Use the text relay only as a transport fallback when direct HTML is incomplete.
    from scripts.update_hkma_daily_snapshot import parse_hkab_latest
    url = "https://www.hkab.org.hk/en/home"
    proxy_url = "https://r.jina.ai/http://www.hkab.org.hk/en/home"
    pages = []
    errors = []
    for candidate_url in (url, proxy_url):
        try:
            page = get(candidate_url).text
            pages.append(page)
            row = parse_hkab_latest(page)
            if row.get(field) is not None:
                return row["end_of_date"], url
            errors.append(f"{candidate_url}: {field} missing")
        except Exception as error:
            errors.append(f"{candidate_url}: {type(error).__name__}: {error}")
    if any(re.search(r"non-working day|not a working day", page, re.I) for page in pages):
        payload = json.loads((ROOT / "data_snapshots/hkma_banking_liquidity_daily.json").read_text())
        records = payload.get("records") or []
        latest_row = max(records, key=lambda item: str(item.get("end_of_date") or ""))
        if latest_row.get(field) is not None:
            return latest_row["end_of_date"], url
    raise ValueError("HKAB publication date missing: " + "; ".join(errors))

def tga():
    from scripts.sync_tga_daily_snapshot import fetch_latest_official, ENDPOINT
    _, frame = fetch_latest_official(requests.Session(), full_history=False)
    return latest(frame, "observation_date", "TGA_DAILY"), ENDPOINT


def cme():
    from scripts.update_copper_snapshot import _fetch_cme_stocks, CME_STOCKS_URL
    return _fetch_cme_stocks()["date"], CME_STOCKS_URL


@shared_fetch
def lme_frame():
    from scripts.update_copper_snapshot import _fetch_westmetall_year
    return _fetch_westmetall_year(datetime.now(timezone.utc).year)


def lme(value):
    from scripts.update_copper_snapshot import WESTMETALL_URL
    frame = lme_frame()
    return latest(frame, "date", value), WESTMETALL_URL.format(year=datetime.now().year)


@shared_fetch
def copper_tcrc_source():
    from scripts.update_copper_tcrc import collect
    rows = collect()
    if not rows:
        raise ValueError("No explicit public Mysteel spot index observations returned")
    latest_row = max(rows, key=lambda row: row["observation_date"])
    return latest_row["observation_date"], latest_row["source_url"]


def csindex(code):
    from macro_platform.china_equity import SOURCE, completed_china_date, parse_csindex_history
    end = completed_china_date()
    start = (end-pd.Timedelta(days=45)).strftime("%Y%m%d")
    payload = get(SOURCE, params={"indexCode": code,
        "startDate": start,
        "endDate": end.strftime("%Y%m%d")}).json()
    # CSI inserts a carry-in level stamped at the requested left boundary,
    # even on weekends. Exclude that synthetic boundary, never other dates.
    payload = dict(payload, data=[row for row in payload.get("data", [])
                                 if str(row.get("tradeDate", "")) > start])
    frame = parse_csindex_history(payload, code)
    return latest(frame, "observation_date", "close"), SOURCE


@shared_fetch
def us_equity(key):
    from scripts.update_us_equity_snapshot import collect_history
    from macro_platform.equity_drawdown import SERIES
    frame = collect_history(key)
    return latest(frame, "observation_date", "close"), frame.attrs.get("source_url", SERIES[key]["source"])



@shared_fetch
def srf_usage_source():
    from scripts.update_srf_usage import collect
    from macro_platform.srf_usage import parse_operations, SOURCE_URL
    data = parse_operations(collect())
    return data["records"][-1]["observation_date"], SOURCE_URL


@shared_fetch
def japan_corridor_sources():
    from scripts.update_japan_corridor import collect
    return collect({'schema': 'japan_corridor_v1', 'series': {}})


def japan_corridor_latest(key):
    output, errors = japan_corridor_sources()
    if key in errors or (key == 'deposit' and 'admin' in errors):
        raise RuntimeError('Japan corridor publisher unavailable: ' + key)
    node = output['series'][key]
    return node.get('verified_through') or node['records'][-1]['date'], node['source_url']


def credit_oas(symbol):
    from data import _get_credit_oas
    frame = _get_credit_oas(symbol)
    return latest(frame, "observation_date", "oas_pct"), "https://fred.stlouisfed.org/series/" + symbol


def jobs():
    output = []
    def add(key, charts, cadence, stored, fetch):
        output.append((key, legacy_chart_numbers(charts), cadence, stored, fetch))
    from macro_platform import us_index_cot
    cot_positions = us_index_cot.load_positions()
    for symbol in us_index_cot.CONTRACTS:
        records = cot_positions.get(symbol, [])
        output.append((f"CFTC_{symbol}_LEV_SHORT", [MACRO_DISPLAY_NUMBER["us_index_cot"]], "semiweekly",
                       records[-1]["observation_date"] if records else None,
                       lambda symbol=symbol: (us_index_cot.fetch_positions(symbol)[-1]["observation_date"],
                                              us_index_cot.API_URL)))
    for symbol, charts in {
        "IORB": [1], "RRPONTSYAWARD": [1], "EFFR": [1], "SOFR": [1], "SRFTSYD": [1],
        "DGS3MO": [3], "DGS2": [3], "DGS10": [2,3,18], "DGS30": [3], "DFII5": [13], "DFII10": [2], "T10YIE": [2],
        "WALCL": [], "WRESBAL": [], "RRPONTSYD": [], "VIXCLS": [9,10], "VXNCLS": [9], "VXVCLS": [10], "SP500": [4,9], "GVZCLS": [15],
    }.items():
        add(symbol, charts, "weekly" if symbol in ("WALCL", "WRESBAL") else "daily",
            snapshot(f"fred_cache/{symbol}.json", "date", "value"), lambda symbol=symbol: fred(symbol))
    for symbol, charts, filename, field in (
        ("HKD=X", [8], "usdhkd_daily.json", "value"), ("JPY=X", [14,18], "jpy_market_daily.json", "usd_jpy_close"),
        ("DX-Y.NYB", [18], "dxy_daily.json", "close"),
        ("0700.HK", [5,8], "hk_market_daily.json", "close"), ("0388.HK", [5,8], "hk_market_daily.json", "close"),
        ("^HSI", [5,8], "hk_market_daily.json", "close"), ("HSTECH", [5,8], "hk_market_daily.json", "close"),
        ("GC=F", [15], None, "close"), ("SI=F", [15], None, "close"),
        ("BTC-USD", [17], None, "close"), ("ETH-USD", [17], None, "close"),
        ("^N225", [4,14], "nikkei225_daily.json", "close"), ("HG=F", [16], "copper_market_daily.json", "comex_price_usd_lb"),
        ("CL=F", [16], "copper_market_daily.json", "wti_usd_bbl"),
    ):
        key = "date" if filename in ("jpy_market_daily.json", "copper_market_daily.json", "nikkei225_daily.json") else "observation_date"
        stored = snapshot(filename, key, field, symbol if filename == "hk_market_daily.json" else None) if filename else None
        if symbol in ("BTC-USD", "ETH-USD", "GC=F", "SI=F"):
            from macro_platform.market_history import saved_daily_closes
            stored = latest(saved_daily_closes(symbol), "observation_date", "close")
        add(symbol, charts, "daily", stored, lambda symbol=symbol, filename=filename, field=field: yahoo_with_snapshot(symbol, filename, field) if filename else yahoo(symbol))
    add("^NDX", [1, 3], "daily", snapshot("fred_cache/NASDAQ100.json", "date", "value"), lambda: yahoo("^NDX"))
    for symbol in ("VIXEQ", "COR3M"):
        add(symbol, [9], "daily", snapshot(f"{symbol.lower()}_daily.json", "observation_date", "close"), lambda symbol=symbol: cboe(symbol))
    add("SKEW", [10], "daily", snapshot("skew_daily.json", "observation_date", "close"), lambda: cboe("SKEW"))
    add("VVIX_TERM", [10], "daily", snapshot("vvix_daily.json", "observation_date", "close"), lambda: cboe("VVIX"))
    add("VIX9D", [10], "daily", snapshot("vix9d_daily.json", "observation_date", "close"), lambda: cboe("VIX9D"))
    add("DSPX", [10], "daily", snapshot("dspx_daily.json", "observation_date", "close"), lambda: cboe("DSPX"))
    from scripts.update_spx_put_call_snapshot import fetch_daily
    from macro_platform.spx_options import SOURCE_TEMPLATE, completed_report_date
    from macro_platform.option_sentiment import FIELDS

    @shared_fetch
    def options_day(day):
        # Same verified transport and OCC reconciliation as the writer.
        return fetch_daily(day)

    def pc_latest(field):
        end = pd.Timestamp(completed_report_date())
        for day in pd.bdate_range(end-pd.Timedelta(days=10), end)[::-1]:
            try:
                row = options_day(day.strftime("%Y-%m-%d"))
            except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError):
                continue
            if row and row.get(field) is not None:
                return row["observation_date"], row.get("source_url") or SOURCE_TEMPLATE.format(row["observation_date"])
        raise ValueError("No completed P/C field " + field)

    def spx_pc():
        return pc_latest("ratio")

    add("SPX_PCR", [10], "daily", snapshot("spx_put_call_daily.json", "observation_date", "ratio"), spx_pc)
    sentiment_chart = MACRO_DISPLAY_NUMBER["option_sentiment"]
    def category_pc(field):
        return pc_latest(field)
    for field in FIELDS:
        output.append((field, [sentiment_chart], "daily",
                       snapshot("spx_put_call_daily.json", "observation_date", field),
                       lambda field=field: category_pc(field)))
    output = [(key, sorted(set(charts + [sentiment_chart])) if key == "SPX_PCR" else charts,
               cadence, stored, fetch) for key, charts, cadence, stored, fetch in output]
    # Copper no longer plots VVIX; the active term chart is audited as VVIX_TERM.
    for field, charts in (("m2_hkd", [5]), ("m3_hkd", [5])):
        add(field, charts, "monthly", snapshot("censtat_hkd_money_supply.json", "end_of_month", field),
            lambda field=field: hkma("monthly-statistical-bulletin/financial/monetary-statistics", field, "end_of_month"))
    for field in ("aggr_balance_bf_disc_win", "outstanding_efbn", "ow_lb_bf_disc_win", "mb_bf_disc_win_total"):
        saved = {"aggr_balance_bf_disc_win": "aggr_balance", "mb_bf_disc_win_total": "monetary_base_total"}.get(field, field)
        add(field, [5,6], "monthly", snapshot("hkma_monetary_statistics.json", "end_of_month", saved),
            lambda field=field: hkma("monthly-statistical-bulletin/monetary-operation/monetary-base-endperiod", field, "end_of_month"))
    for field in ("hibor_overnight", "hibor_1m", "hibor_3m", "disc_win_base_rate", "closing_balance"):
        add(field, [7], "daily", snapshot("hkma_banking_liquidity_daily.json", "end_of_date", field),
            (lambda field=field: hibor(field)) if field.startswith("hibor_") else
            (lambda field=field: hkma_daily_value(field)))
    for country, chart in (("china", 13), ("japan", 14)):
        for tenor in (("2y", "10y", "30y") if country == "japan" else ("2y", "10y")):
            key = f"{country}_{tenor}"
            add(key, [chart,18] if key == "japan_10y" else [chart], "daily", snapshot(f"{country}_gov_yields.json", "observation_date", key),
                lambda country=country,key=key: asia(country,key))
    def cftc_yen():
        from scripts.update_cftc_yen import fetch_cftc_yen
        from macro_platform.cftc_yen import API_URL
        frame = fetch_cftc_yen(get=lambda url, **kwargs: get(url, params=kwargs["params"]))
        return latest(frame, "observation_date", "net_contracts"), API_URL
    add("CFTC_JPY_NONCOMM_NET", [18], "weekly",
        snapshot("cftc_jpy_weekly.json", "observation_date", "net_contracts"), cftc_yen)
    for key, symbol in (("SPX", "^GSPC"), ("RSP", "RSP")):
        add(key, [11], "daily", snapshot("us_equity_daily.json", "date", "close", key),
            lambda key=key: us_equity(key))
    for code in ("000300", "000852", "932000"):
        add(code, [12, 13] if code == "000300" else [12], "daily", snapshot("china_equity_daily.json", "date", "close", code),
            lambda code=code: csindex(code))
    from macro_platform.treasury_cash import read_verified_tga_snapshot
    saved_tga = read_verified_tga_snapshot(ROOT / "data_snapshots/treasury_tga_daily.json")
    add("TGA_DAILY", [], "daily", latest(saved_tga, "observation_date", "TGA_DAILY"), tga)
    add("comex_stock_t", [16], "daily", snapshot("copper_market_daily.json", "date", "comex_stock_t"), cme)
    for field in ("lme_stock_t", "lme_3m_usd_t"):
        add(field, [16], "daily", snapshot("copper_market_daily.json", "date", field), lambda field=field: lme(field))
    for field in ("tc_usd_dmt", "rc_cents_lb"):
        output.append((field, [MACRO_DISPLAY_NUMBER["copper_tcrc"]], "weekly", snapshot("copper_tcrc_weekly.json", "observation_date", field), copper_tcrc_source))
    from macro_platform.ai_credit import (
        SOURCE_URL as CDS_URL, SERIES as CDS_SERIES, INFRASTRUCTURE_SERIES, NVIDIA_ISSUER_URL,
        load_cds_snapshot, nvidia_issuer_reference, parse_nvidia_issuer_reference, parse_source,
    )
    saved_cds = load_cds_snapshot()
    def public_cds(key):
        issuer_date = ""
        if key == "sn_nvidia":
            try:
                issuer_date = parse_nvidia_issuer_reference(get(NVIDIA_ISSUER_URL).text)["observation_date"]
            except (requests.RequestException, ValueError):
                pass
        try:
            public = parse_source(get(CDS_URL).json())
        except (requests.RequestException, KeyError, TypeError, ValueError):
            if issuer_date:
                return issuer_date, NVIDIA_ISSUER_URL
            raise
        aggregate_date = max(row["observation_date"] for row in public["series"][key]["records"]
                             if row["spread_bps"] is not None)
        if issuer_date > aggregate_date:
            return issuer_date, NVIDIA_ISSUER_URL
        return aggregate_date, CDS_URL
    for key in CDS_SERIES:
        points = saved_cds.get("series", {}).get(key, {}).get("records", [])
        stored = max((r["observation_date"] for r in points if r["spread_bps"] is not None), default=None)
        if key == "sn_nvidia" and (reference := nvidia_issuer_reference(saved_cds)):
            stored = reference["observation_date"]
        identifier = "NVIDIA_CDS_5Y" if key == "sn_nvidia" else key.upper() + "_CDS_5Y"
        chart = "infrastructure_cds" if key in INFRASTRUCTURE_SERIES else "nvidia_cds"
        output.append((identifier, [MACRO_DISPLAY_NUMBER[chart]], "daily", stored, lambda key=key: public_cds(key)))
    from macro_platform.ai_credit import CDX_SERIES, load_cdx_snapshot, parse_cdx_source
    saved_cdx = load_cdx_snapshot()
    @shared_fetch
    def live_cdx():
        return parse_cdx_source(get(CDS_URL).json())
    for key in CDX_SERIES:
        records = saved_cdx.get(key) or ()
        output.append((key.upper(), [MACRO_DISPLAY_NUMBER["nvidia_cds"]], "daily",
                       records[-1][0] if records else None,
                       lambda key=key: (live_cdx()[key][-1][0], CDS_URL)))
    output.append(("OVXCLS", [MACRO_DISPLAY_NUMBER["cross_asset_vol"]], "daily",
                   snapshot("fred_cache/OVXCLS.json", "date", "value"), lambda: cboe("OVX")))
    output.append(("SRF_USAGE", [1], "daily", snapshot("srf_usage_daily.json", "observation_date", "accepted_usd"), srf_usage_source))
    from macro_platform.japan_corridor import load_payload
    corridor = load_payload()
    for key in ('deposit', 'loan', 'tona', 'repo'):
        node = corridor.get('series', {}).get(key, {})
        stored = node.get('verified_through') or max((r['date'] for r in node.get('records', [])), default=None)
        output.append(('JP_CORRIDOR_' + key.upper(), [MACRO_DISPLAY_NUMBER['japan_corridor']], 'daily',
                       stored, lambda key=key: japan_corridor_latest(key)))
    from macro_platform.fred_observations import TIC_JAPAN_SERIES
    for symbol in TIC_JAPAN_SERIES:
        output.append((symbol, [MACRO_DISPLAY_NUMBER["japan_holdings"]], "monthly",
                       snapshot(f"fred_cache/{symbol}.json", "date", "value"),
                       lambda symbol=symbol: fred(symbol)))
    from macro_platform.jpy_implied_vol import SOURCE_URL as SAXO_URL, parse_quote
    from scripts.update_eurusd_1m_atm import collect_observations as collect_minkabu
    volatility_chart = MACRO_DISPLAY_NUMBER["cross_asset_vol"]
    yen_carry = MACRO_DISPLAY_NUMBER[16]

    @shared_fetch
    def minkabu_observations():
        return collect_minkabu(get=get)

    def minkabu_latest(pair):
        row = minkabu_observations()[pair][-1]
        return row["observation_date"], row["source_url"]

    for pair, charts in (("EURUSD", [volatility_chart]), ("USDJPY", [volatility_chart, yen_carry])):
        output.append((pair + "_1M_MINKABU", charts, "daily",
            snapshot(f"{pair.lower()}_1m_minkabu.json", "observation_date", "value"),
            lambda pair=pair: minkabu_latest(pair)))
    for symbol in ("DCOILBRENTEU", "DCOILWTICO"):
        output.append((symbol, [volatility_chart], "daily",
                       snapshot(f"fred_cache/{symbol}.json", "date", "value"),
                       lambda symbol=symbol: fred(symbol)))
    from macro_platform.japan_short_rates import ARCHIVE_URL, COLUMN
    from scripts.update_japan_3m import collect_observations as collect_japan_3m
    def japan_3m_latest():
        today = pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None).normalize()
        observations, sources = collect_japan_3m(today)
        day = latest(observations, "observation_date", COLUMN)
        key = day.replace("-", "") if day else ""
        endpoint = next((url for url in sources[1:] if url[-12:-4] == key), ARCHIVE_URL)
        return day, endpoint
    output.append(("MOF_TBILL_3M_AVERAGE_AUCTION", [yen_carry], "weekly",
                   snapshot("japan_3m_auctions.json", "observation_date", COLUMN), japan_3m_latest))
    from macro_platform.topix import SOURCE_URL as TOPIX_URL
    from scripts.update_topix_snapshot import read_history_page
    def topix_latest():
        from datetime import time as clock_time
        now = pd.Timestamp.now(tz="Asia/Tokyo")
        today = now.tz_localize(None).normalize()
        cutoff = today if now.time() >= clock_time(16) else today - pd.Timedelta(days=1)
        response = get(TOPIX_URL, params={
            "styl": "stock", "from": (today - pd.Timedelta(days=45)).strftime("%Y%m%d"),
            "to": today.strftime("%Y%m%d"), "timeFrame": "d", "page": 1,
        })
        return latest(read_history_page(response, cutoff), "observation_date", "topix_close"), TOPIX_URL
    output.append(("TOPIX", [yen_carry], "daily",
                   snapshot("topix_daily.json", "observation_date", "close"), topix_latest))
    output.append(("USDJPY_3M_ATM_SAXO", [MACRO_DISPLAY_NUMBER[16]], "daily",
                   snapshot("jpy_3m_atm_saxo.json", "observation_date", "value"),
                   lambda: (parse_quote(get(SAXO_URL).text)["observation_date"], SAXO_URL)))
    from macro_platform.jpy_risk_reversal import parse_quote as parse_rr
    output.append(("USDJPY_1M_25D_RR_SAXO", [MACRO_DISPLAY_NUMBER[16]], "daily",
                   snapshot("jpy_1m_25d_rr_saxo.json", "observation_date", "value"),
                   lambda: (parse_rr(get(SAXO_URL).text)["observation_date"], SAXO_URL)))
    from macro_platform.bank_ah import BANKS, calculate_premium
    @shared_fetch
    def bank_quote(symbol):
        # Use the collector's verified public transport and instrument/currency
        # validation. A second request shape must not falsely fail this audit
        # while the live collector itself succeeds. This reads LIVE data only.
        from scripts.update_bank_ah import fetch
        return fetch(symbol)
    def bank_latest(key):
        _, a, h, _ = BANKS[key]
        frame = calculate_premium(bank_quote(a), bank_quote(h), bank_quote("HKDCNY=X"))
        day = latest(frame, "observation_date", "h_discount_pct")
        if not day:
            raise ValueError("No common completed bank/FX date")
        return day, f"https://finance.yahoo.com/quote/{h}/history/"
    for key in BANKS:
        output.append(("BANK_AH_" + key, [MACRO_DISPLAY_NUMBER[7]], "daily",
            snapshot("bank_ah_daily.json", "observation_date", "h_discount_pct", key),
            lambda key=key: bank_latest(key)))
    def qcam_latest():
        from macro_platform.jpy_option_history import discover_reports, parse_pdf
        from scripts.update_jpy_option_history import get as get_qcam
        reports = discover_reports(get_qcam)
        url = reports[max(reports)]
        response = get_qcam(url)
        response.raise_for_status()
        return parse_pdf(response.content, url)['observation_date'], url
    output.append(("USDJPY_3M_IV_QCAM", [MACRO_DISPLAY_NUMBER[16]], "monthly",
                   snapshot("jpy_implied_qcam_monthly.json", "observation_date", "value"), qcam_latest))
    from macro_platform.dealer_gamma import SOURCE_URL as GEX_URL, parse_csv as parse_gex
    output.append(("SPX_GEX", [MACRO_DISPLAY_NUMBER[10]], "daily",
                   snapshot("spx_gex_daily.json", "observation_date", "gex_usd"),
                   lambda: (parse_gex(get(GEX_URL).text)[-1]["observation_date"], GEX_URL)))
    output.append(("MOVE", sorted({MACRO_DISPLAY_NUMBER[9], volatility_chart}), "daily",
                   snapshot("move_daily.json", "observation_date", "close"), lambda: yahoo("^MOVE")))
    output = [(key, sorted({*charts, volatility_chart}) if key == "DGS10" else charts,
               cadence, stored, fetch) for key, charts, cadence, stored, fetch in output]
    for symbol in ("BAMLH0A0HYM2", "BAMLC0A0CM"):
        output.append((symbol, [MACRO_DISPLAY_NUMBER["nvidia_cds"]], "daily", None,
                       lambda symbol=symbol: credit_oas(symbol)))
    return output


def check(job):
    key, charts, cadence, stored, fetch = job
    row = {"id": key, "charts": charts, "cadence": cadence, "repository_latest": stored,
           "checked_at": datetime.now(timezone.utc).isoformat()}
    try:
        result = fetch()
        if len(result) == 4:
            source, url, verification_method, live_error = result
            row["verification_method"] = verification_method
            row["live_probe_note"] = live_error
        elif len(result) == 3:
            source, url, verification_method = result
            row["verification_method"] = verification_method
        else:
            source, url = result
            verification_method = "live"
            row["verification_method"] = verification_method
        if source is not None:
            when = pd.Timestamp(source)
            today = pd.Timestamp.now(tz="Asia/Hong_Kong").tz_localize(None).normalize()
            if pd.isna(when) or when.normalize() > today:
                raise ValueError("Source returned an invalid or future observation date")
            source = when.strftime("%Y-%m-%d")
        row.update({"source_latest": source, "source_url": url})
        row["status"] = (
            "unverified" if source is None else
            "live_only" if stored is None else
            "pipeline_lag" if source > stored else
            "source_behind_repository" if source < stored else
            "snapshot_verified" if verification_method == "snapshot" else
            "at_source_latest"
        )
    except Exception as error:
        row.update({"source_latest": None, "status": "unverified", "error": type(error).__name__ + ": " + str(error)[:220]})
    if key in ("DCOILBRENTEU", "DCOILWTICO"):
        row["live_probe_note"] = "EIA现货基准：日度观察、批次发布（通常每周）；不可用行情新闻或期货填补。"
    if key.startswith("CFTC_") and key.endswith("_LEV_SHORT"):
        row["live_probe_note"] = "CFTC新日程每周两次：周三发布周一、周五发布周三统计；节假日顺延。"
    if row.get("source_latest") is None and row.get("status") != "unverified":
        row["status"] = "unverified"
    return row


def mark_pending_market_reports(rows):
    # A recent completed US equity observation confirms that the exchange was open.
    # A daily options report can be published later than the index close.
    reference = max((r["source_latest"] for r in rows
                     if r["id"] in {"SPX", "RSP", "^NDX"} and r.get("source_latest")
                     and r.get("verification_method") == "live"), default=None)
    daily = {"SPX", "RSP", "^NDX", "SP500", "VIXCLS", "VXVCLS", "VXNCLS",
             "VVIX_TERM", "VIX9D", "DSPX", "SKEW", "VIXEQ", "COR3M", "MOVE", "SPX_PCR", "INDEX_PCR", "EQUITY_PCR", "ETP_PCR", "TOTAL_PCR", "SPX_GEX", "OVXCLS"}
    for row in rows:
        if (reference and row["id"] in daily and row["status"] == "at_source_latest"
                and row["source_latest"] < reference):
            row["status"] = "awaiting_publication"
            row["live_probe_note"] = f"已核实美股交易日 {reference}，目前可核实的源数据截至 {row['source_latest']}。"


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="all_source_freshness.json")
    parser.add_argument("--retry-from")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    reset_probe_cache()
    rows = json.loads(Path(args.retry_from).read_text())["sources"] if args.retry_from else []
    config = jobs()
    current = {key: (charts, cadence) for key, charts, cadence, *_ in config}
    rows = [dict(row, charts=current[row["id"]][0], cadence=current[row["id"]][1]) for row in rows if row["id"] in current]
    retry = {row["id"] for row in rows if row["status"] in ("unverified", "source_behind_repository", "pipeline_lag", "live_only", "awaiting_publication")}
    retry.update(job[0] for job in config if job[0] not in {row["id"] for row in rows})
    # Daily observations can advance while recovery runs across a market close.
    # Never carry a previous daily success into the final verification pass.
    retry.update(key for key, (_, cadence) in current.items() if cadence in ("daily", "semiweekly"))
    rows = [row for row in rows if row["id"] not in retry]
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(check, job) for job in config if not args.retry_from or job[0] in retry]
        for future in as_completed(tasks):
            row = future.result(); rows.append(row)
            print(row["id"], row["repository_latest"], "->", row["source_latest"], row["status"], flush=True)
    mark_pending_market_reports(rows)
    payload = {"checked_at": datetime.now(timezone.utc).isoformat(), "chart_numbering": CHART_NUMBERING,
               "sources": sorted(rows,key=lambda r:r["id"]),
               "elapsed_seconds": round(time.monotonic()-started, 3), **_PROBE_STATS}
    Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    from collections import Counter
    counts = dict(Counter(row["status"] for row in rows))
    print("SOURCE CHECK SUMMARY", counts)
    from scripts.refresh_audited_sources import FAMILIES
    expected_snapshots = set().union(*FAMILIES.values())
    if args.strict and any(row["status"] in ("unverified", "pipeline_lag") or
                           (row["status"] == "live_only" and row["id"] in expected_snapshots)
                           for row in rows):
        raise SystemExit("Some sources are unverified or ahead of repository data; see the saved report")


if __name__ == "__main__":
    main()
