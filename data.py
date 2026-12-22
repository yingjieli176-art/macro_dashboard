import html
import json
import re
import time
import os
import threading
from pathlib import Path
from io import StringIO
import pandas as pd
import requests
import streamlit as st
from macro_platform.background_refresh import BackgroundRefresh
from macro_platform.cboe_history import OVX_HISTORY_URL, parse_ovx_closes
from macro_platform.request_runtime import http_get, request_budget, observed_cache
from macro_platform.fred_observations import validate_observations
from macro_platform.tail_risk import completed_date

from macro_platform.treasury_cash import parse_dts_tga_rows, read_verified_tga_snapshot

FRED_LIVE_SOURCE_VERSION = 2

PRIMARY_PUBLISHER_FEEDS = {
    "DGS3MO": "U.S. Treasury", "DGS2": "U.S. Treasury", "DGS10": "U.S. Treasury",
    "DGS30": "U.S. Treasury", "DFII5": "U.S. Treasury", "DFII10": "U.S. Treasury",
    "IORB": "Federal Reserve", "WALCL": "Federal Reserve H.4.1",
    "WRESBAL": "Federal Reserve H.4.1",
    "EFFR": "New York Fed", "SOFR": "New York Fed",
    "RRPONTSYAWARD": "New York Fed", "RRPONTSYD": "New York Fed",
    "VIXCLS": "Cboe", "VXNCLS": "Cboe", "VXVCLS": "Cboe", "GVZCLS": "Cboe",
    "OVXCLS": "Cboe", "DCOILBRENTEU": "EIA", "DCOILWTICO": "EIA",
}

TGA_SNAPSHOT_PATH = Path(__file__).resolve().parent / 'data_snapshots' / 'treasury_tga_daily.json'

FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"
def _fred_api_key():
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        return key
    try:
        return st.secrets.get("FRED_API_KEY", "")
    except Exception:
        return ""


FRED_API_KEY = _fred_api_key()
EASTMONEY_FOCUS_API = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
EASTMONEY_NEWS_URL = "https://kuaixun.eastmoney.com/"
NEWS_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36", "Referer": EASTMONEY_NEWS_URL, "Accept": "application/json, text/plain, */*"}

FRED_GRAPH_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
ALFRED_GRAPH_URL = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
_FRED_LAST_GOOD = {}
_FRED_LOCK = threading.RLock()
_FRED_REFRESH = BackgroundRefresh()
_FRED_SNAPSHOT_DIR = Path(os.environ.get("MACRO_FRED_CACHE_DIR", str(Path(__file__).resolve().parent / "data_snapshots/fred_cache")))

def _fred_disk_path(series_id):
    if not re.fullmatch(r"[A-Z0-9_]+", series_id):
        raise ValueError("Invalid FRED series ID")
    return _FRED_SNAPSHOT_DIR / (series_id + ".json")

def _save_fred_success(series_id, frame):
    """Persist only validated nonempty data using an atomic replacement."""
    validate_observations(frame, series_id)
    rows = [{"date": d.strftime("%Y-%m-%d"), "value": float(v)} for d, v in zip(frame["observation_date"], frame[series_id])]
    if not rows:
        return
    with _FRED_LOCK:
        previous = _read_fred_success(series_id)
        if previous is not None:
            validate_observations(frame, series_id,
                                  latest_known_date=previous["observation_date"].max())
        _FRED_SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = _fred_disk_path(series_id)
        temp = path.with_suffix(".json.tmp")
        try:
            payload = {"series_id": series_id,
                       "fetched_at": frame.attrs.get("fetched_at", time.time()),
                       "records": rows}
            temp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

def _read_fred_success(series_id):
    try:
        payload = json.loads(_fred_disk_path(series_id).read_text(encoding="utf-8"))
        if payload.get("series_id") != series_id:
            return None
        rows = pd.DataFrame(payload["records"]).rename(columns={"date": "observation_date", "value": series_id})
        frame = _normalize_fred_frame(rows, series_id)
        if frame.empty:
            return None
        validate_observations(frame, series_id)
        frame.attrs.update({"source": "FRED persisted last-good", "is_stale": True, "is_fallback": True, "fetched_at": payload.get("fetched_at")})
        return frame
    except (OSError, ValueError, KeyError, TypeError):
        return None



def _normalize_fred_frame(frame, series_id):
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["observation_date", series_id])
    work = frame.copy()
    date_col = "observation_date" if "observation_date" in work.columns else work.columns[0]
    value_col = series_id if series_id in work.columns else (work.columns[1] if len(work.columns) > 1 else None)
    if value_col is None:
        return pd.DataFrame(columns=["observation_date", series_id])
    work["observation_date"] = pd.to_datetime(work[date_col], errors="coerce")
    work[series_id] = pd.to_numeric(work[value_col], errors="coerce")
    return (
        work.dropna(subset=["observation_date", series_id])
        .sort_values("observation_date")
        .drop_duplicates("observation_date", keep="last")[["observation_date", series_id]]
    )


def _fetch_fred_graph(series_id, *, timeout=(2.5, 5.0)):
    """Read the configured original channel, with FRED as same-series transport."""
    original = None
    if series_id in PRIMARY_PUBLISHER_FEEDS:
        try:
            original = _fetch_original_publisher(series_id)
            if not original.empty:
                from macro_platform.market_history import latest_us_session
                if (series_id not in ("VIXCLS","VXNCLS","VXVCLS","OVXCLS","DCOILBRENTEU","DCOILWTICO")
                        or original.observation_date.max() >= latest_us_session()):
                    return original
        except (requests.RequestException, OSError, RuntimeError, ValueError, KeyError, TypeError):
            pass
    try:
        response = http_get(
            FRED_GRAPH_URL,
            params={"id": series_id},
            headers={"User-Agent": "MacroDashboard/1.0"},
            timeout=timeout,
        )
        response.raise_for_status()
        frame = pd.read_csv(StringIO(response.text))
        if series_id not in frame.columns:
            raise ValueError(f"FRED graph response has no {series_id} series")
        frame = _normalize_fred_frame(frame, series_id)
        if frame.empty:
            raise RuntimeError(f"FRED graph {series_id} 没有返回有效数据。")
        frame.attrs.update({"source": "FRED graph CSV", "is_stale": False, "is_fallback": False})
        if original is not None and not original.empty and original.observation_date.max() >= frame.observation_date.max():
            return original
        return frame
    except (requests.RequestException, ValueError, RuntimeError, KeyError, TypeError, OSError):
        if original is not None and not original.empty:
            return original
        raise


def _fetch_cboe_ovx(_series_id):
    return _fetch_original_publisher("OVXCLS")


def _fetch_original_publisher(series_id):
    from types import SimpleNamespace
    from scripts.sync_fred_verified_cache import _fetch_primary, _fetch_vix_yahoo

    # Use the same parser and publication calendar as scheduled collection.
    with request_budget(10):
        channel = SimpleNamespace(get=http_get)
        try:
            observed = _fetch_primary(channel, series_id)
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError):
            if series_id != "VIXCLS":
                raise
            observed = _fetch_vix_yahoo(channel, series_id)
        if series_id == "VIXCLS" and observed.date.max().date() < completed_date():
            try:
                alternate = _fetch_vix_yahoo(channel, series_id)
                if alternate.date.max() > observed.date.max():
                    observed = alternate
            except (requests.RequestException, OSError, ValueError, KeyError, TypeError):
                pass
    frame = _normalize_fred_frame(
        observed.rename(columns={"date": "observation_date", "value": series_id}), series_id)
    frame.attrs.update({"source": observed.attrs.get("latest_source_url", PRIMARY_PUBLISHER_FEEDS[series_id]),
                        "is_stale": False, "is_fallback": False})
    return frame


def _fetch_fred_api(series_id):
    if not FRED_API_KEY:
        raise RuntimeError("FRED_API_KEY 未设置")
    params = {
        "series_id": series_id,
        "api_key": FRED_API_KEY,
        "file_type": "json",
        "sort_order": "asc",
    }
    response = http_get(FRED_API_URL, params=params, timeout=(2.5, 5.0))
    response.raise_for_status()
    rows = []
    for item in (response.json() or {}).get("observations", []):
        value = item.get("value")
        if value in (None, "", "."):
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        rows.append({"observation_date": item.get("date"), series_id: value})
    frame = _normalize_fred_frame(pd.DataFrame(rows), series_id)
    if frame.empty:
        raise RuntimeError(f"FRED API {series_id} 没有返回有效数据。")
    frame.attrs.update({"source": "FRED API", "is_stale": False, "is_fallback": True})
    return frame


def _fetch_alfred_graph(series_id):
    response = http_get(ALFRED_GRAPH_URL, params={"id": series_id},
                        headers={"User-Agent": "MacroDashboard/1.0"}, timeout=(8, 8))
    response.raise_for_status()
    raw = pd.read_csv(StringIO(response.text))
    vintage_columns = [column for column in raw.columns if re.fullmatch(series_id + r"_\d{8}", column)]
    if len(vintage_columns) != 1 or "observation_date" not in raw.columns:
        raise ValueError(f"ALFRED graph response has no unique {series_id} vintage")
    frame = _normalize_fred_frame(raw.rename(columns={vintage_columns[0]: series_id}), series_id)
    frame.attrs.update({"source": "ALFRED graph CSV", "is_stale": False, "is_fallback": True})
    return frame


def _get_credit_oas(series_id):
    """Use the newest validated observation across available ICE/FRED transports."""
    expected = pd.offsets.BDay().rollback(pd.Timestamp(completed_date()))
    best = None
    with request_budget(8):
        for fetcher in (_fetch_fred_graph, _fetch_fred_api, _fetch_alfred_graph):
            try:
                frame = validate_observations(fetcher(series_id), series_id)
            except (requests.RequestException, RuntimeError, ValueError):
                continue
            if best is None or frame.observation_date.iloc[-1] > best.observation_date.iloc[-1]:
                best = frame
            if best.observation_date.iloc[-1] >= expected:
                break
    if best is not None:
        return best.rename(columns={series_id: "oas_pct"})
    return pd.DataFrame(columns=["observation_date", "oas_pct"])


@observed_cache(ttl=300)
def get_hy_oas():
    return _get_credit_oas("BAMLH0A0HYM2")


@observed_cache(ttl=300)
def get_ig_oas():
    return _get_credit_oas("BAMLC0A0CM")


@st.cache_data(max_entries=64, show_spinner=False)
def _cached_fred_snapshot(series_id, revision):
    return _read_fred_success(series_id)


def _fred_series(series_id):
    """One source cache: changed snapshots and completed refreshes are visible immediately."""
    path = _fred_disk_path(series_id)
    try:
        stat = path.stat()
        revision = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    except OSError:
        revision = (str(path.resolve()), None, None)
    disk = _cached_fred_snapshot(series_id, revision)
    with _FRED_LOCK:
        memory = _FRED_LAST_GOOD.get(series_id)
    def fetched_at(frame):
        try:
            value = float(frame.attrs.get("fetched_at") or 0)
            return value if pd.notna(value) and abs(value) != float("inf") else 0
        except (TypeError, ValueError, OverflowError):
            return 0
    # The matching persisted copy is a fallback; prefer the live memory result
    # when both copies describe the same successful fetch.
    candidates = [x for x in (memory, disk) if isinstance(x, pd.DataFrame) and not x.empty]
    if candidates:
        frame = max(candidates, key=lambda candidate: (
            candidate["observation_date"].max(), fetched_at(candidate))).copy()
        age = time.time() - fetched_at(frame)
        refresh_age = 300 if series_id in ("VIXCLS","VXNCLS","VXVCLS","OVXCLS","SP500","DGS10","DCOILBRENTEU","DCOILWTICO") else 3600
        if age < 0 or age >= refresh_age:
            _FRED_REFRESH.submit(series_id, lambda: _refresh_fred_series(series_id))
        return frame
    # A missing source must not block cold start, nor become an hour-long empty cache.
    _FRED_REFRESH.submit(series_id, lambda: _refresh_fred_series(series_id))
    empty = pd.DataFrame(columns=["observation_date", series_id])
    empty.attrs.update({"source": "FRED unavailable", "is_stale": True,
                        "is_fallback": True, "unavailable": True, "refresh_pending": True})
    return empty


def _refresh_fred_series(series_id):
    """Fetch genuine observations; workers never write widgets/session state."""

    errors = []
    fetchers = (_fetch_fred_graph, _fetch_fred_api)
    for fetcher in fetchers:
        try:
            frame = fetcher(series_id)
            if not frame.empty:
                validate_observations(frame, series_id)
                saved = frame.copy()
                saved.attrs = dict(frame.attrs)
                saved.attrs["fetched_at"] = time.time()
                with _FRED_LOCK:
                    for previous in (_FRED_LAST_GOOD.get(series_id), _read_fred_success(series_id)):
                        if isinstance(previous, pd.DataFrame) and not previous.empty:
                            validate_observations(saved, series_id,
                                latest_known_date=previous["observation_date"].max())
                    try:
                        _save_fred_success(series_id, saved)
                    except OSError:
                        pass
                    _FRED_LAST_GOOD[series_id] = saved
                frame.attrs["fetched_at"] = saved.attrs["fetched_at"]
                return frame
        except Exception as exc:
            errors.append(f"{getattr(fetcher, '__name__', type(fetcher).__name__)}: {type(exc).__name__}: {exc}")

    with _FRED_LOCK:
        previous = _FRED_LAST_GOOD.get(series_id)
    disk = _read_fred_success(series_id)
    candidates = [candidate for candidate in (previous, disk)
                  if isinstance(candidate, pd.DataFrame) and not candidate.empty]
    previous = max(candidates, key=lambda candidate: candidate["observation_date"].max()) if candidates else None
    if isinstance(previous, pd.DataFrame) and not previous.empty:
        stale = previous.copy()
        stale.attrs = dict(previous.attrs)
        stale.attrs.update({
            "is_stale": True,
            "is_fallback": True,
            "fallback_reason": " | ".join(errors),
        })
        return stale

    empty = pd.DataFrame(columns=["observation_date", series_id])
    empty.attrs.update({
        "source": "FRED unavailable",
        "is_stale": True,
        "is_fallback": True,
        "unavailable": True,
        "fallback_reason": " | ".join(errors),
    })
    return empty

def get_dgs3mo(): return _fred_series("DGS3MO")
def get_dgs2(): return _fred_series("DGS2")
def get_dgs30(): return _fred_series("DGS30")
def get_dgs10():
    """Return 10Y nominal Treasury yield with an identity-based fallback.

    Prefer the direct FRED DGS10 series. If that route is temporarily missing
    observations, backfill only those missing dates from DFII10 + T10YIE.
    FRED defines the 10Y breakeven rate from nominal less real yield, so this
    preserves the chart without inventing unrelated market data.
    """
    direct = _fred_series("DGS10").copy()
    real = _fred_series("DFII10").copy()
    breakeven = _fred_series("T10YIE").copy()

    derived = real.merge(breakeven, on="observation_date", how="inner")
    if not derived.empty:
        derived["DGS10"] = (
            pd.to_numeric(derived["DFII10"], errors="coerce")
            + pd.to_numeric(derived["T10YIE"], errors="coerce")
        )
        derived = derived.dropna(subset=["observation_date", "DGS10"])[["observation_date", "DGS10"]]

    if direct.empty:
        if derived.empty:
            return direct
        result = derived.sort_values("observation_date").drop_duplicates("observation_date", keep="last")
        result.attrs.update({
            "source": "Derived from FRED DFII10 + T10YIE",
            "is_stale": bool(real.attrs.get("is_stale") or breakeven.attrs.get("is_stale")),
            "is_fallback": True,
            "derived_fallback": True,
            "identity_derived_dates": [
                d.strftime("%Y-%m-%d") for d in result["observation_date"]
            ],
        })
        return result

    if derived.empty:
        return direct

    # Prefer observed DGS10 where available; use the identity only to fill gaps.
    combined = direct.merge(derived, on="observation_date", how="outer", suffixes=("_direct", "_derived"))
    derived_only = combined["DGS10_direct"].isna() & combined["DGS10_derived"].notna()
    derived_dates = [
        pd.Timestamp(d).strftime("%Y-%m-%d")
        for d in combined.loc[derived_only, "observation_date"]
    ]
    combined["DGS10"] = combined["DGS10_direct"].combine_first(combined["DGS10_derived"])
    result = combined.dropna(subset=["observation_date", "DGS10"])[["observation_date", "DGS10"]]
    result = result.sort_values("observation_date").drop_duplicates("observation_date", keep="last")
    result.attrs = dict(direct.attrs)
    result.attrs["identity_backfill"] = bool(derived_dates)
    result.attrs["identity_derived_dates"] = derived_dates
    return result
def get_dfii5(): return _fred_series("DFII5")
def get_dfii10(): return _fred_series("DFII10")
def get_sofr(): return _fred_series("SOFR")
def get_iorb(): return _fred_series("IORB")
def get_effr(): return _fred_series("EFFR")
def get_rrp_rate(): return _fred_series("RRPONTSYAWARD")
def get_gfdebtn(): return _fred_series("GFDEBTN")
def get_fygfdpun(): return _fred_series("FYGFDPUN")
def get_fdhbfrbn(): return _fred_series("FDHBFRBN")
def get_fdhbfin(): return _fred_series("FDHBFIN")
def get_fdhbpin(): return _fred_series("FDHBPIN")
def get_walcl(): return _fred_series("WALCL")
def get_wresbal(): return _fred_series("WRESBAL")
def get_wtre_gen(): return _fred_series("WTREGEN")

@observed_cache(lambda: (TGA_SNAPSHOT_PATH,))
def get_tga_daily():
    """Official daily U.S. Treasury TGA close (USD trillions).

    Important 2022-04-18 schema change: the *TGA Closing Balance* account
    row puts the close in open_today_bal. This is NOT permission to use
    arbitrary account opening balances. Both the online fetch and offline
    source snapshot share the same label-aware parser.
    """
    snapshot = read_verified_tga_snapshot(TGA_SNAPSHOT_PATH)
    # The GitHub Actions job ships original official published records so
    # Streamlit cold starts never have to block on a remote FiscalData API.
    # A snapshot verified within six hours can be used without a network call.
    if not snapshot.empty and not snapshot.attrs.get("is_stale", True):
        return snapshot

    url = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
    cutoff = (pd.Timestamp.today().normalize() - pd.DateOffset(years=5, months=1)).strftime("%Y-%m-%d")
    try:
        response = http_get(
            url,
            params={
                "filter": f"record_date:gte:{cutoff}",
                # Fetch newest records first, rather than a truncated 2022
                # first-page sample from an ascending multi-year request.
                "sort": "-record_date",
                "fields": "record_date,account_type,close_today_bal,open_today_bal",
                "page[size]": 10000,
                "format": "json",
            },
            headers={"User-Agent": "MacroDashboard/1.0"},
            timeout=8,
        )
        response.raise_for_status()
        rows = (response.json() or {}).get("data") or []
        actual = parse_dts_tga_rows(rows)
        if actual.empty:
            raise RuntimeError("Treasury FiscalData has no recognizable TGA closing-balance observations")
        actual.attrs["is_stale"] = (
            actual["observation_date"].max() <
            pd.Timestamp.today().normalize() - pd.offsets.BDay(2)
        )
        if snapshot.empty or actual["observation_date"].max() >= snapshot["observation_date"].max():
            return actual
    except Exception:
        # Preserved official observations, even if old, are preferable to
        # fabricated values. Existing visual freshness badges use real dates.
        pass
    if not snapshot.empty:
        return snapshot
    weekly = _fred_series("WTREGEN").copy()
    weekly["TGA_DAILY"] = pd.to_numeric(weekly["WTREGEN"], errors="coerce") / 1_000_000.0
    result = weekly[["observation_date", "TGA_DAILY"]].dropna().sort_values("observation_date")
    result.attrs.update({"source": "FRED WTREGEN", "frequency": "weekly",
                         "is_fallback": True,
                         "is_stale": bool(result.empty or (
                             result["observation_date"].max() <
                             pd.Timestamp.today().normalize() - pd.Timedelta(days=10)
                         ))})
    return result

def get_rrp_daily(): return _fred_series("RRPONTSYD")

def _clean_text(value):
    if value is None: return ""
    text = html.unescape(str(value)); text = re.sub(r"<[^>]+>", " ", text); text = re.sub(r"\s+", " ", text)
    return text.strip()

def _find_list(obj):
    if isinstance(obj, list): return obj
    if not isinstance(obj, dict): return []
    for key in ("list", "List", "data", "Data", "items", "Items", "rows", "Rows", "news", "News", "fastNewsList", "FastNewsList"):
        value = obj.get(key)
        if isinstance(value, list): return value
        if isinstance(value, dict):
            result = _find_list(value)
            if result: return result
    for value in obj.values():
        if isinstance(value, dict):
            result = _find_list(value)
            if result: return result
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value): return value
    return []

def _get_field(item, names):
    if not isinstance(item, dict): return ""
    for name in names:
        if name in item and item.get(name) not in (None, ""): return item.get(name)
    return ""

def _extract_title(item):
    title = _clean_text(_get_field(item, ["title", "Title", "newsTitle", "NewsTitle", "showTitle", "ShowTitle", "art_title", "ArtTitle"]))
    if title: return title
    content = _clean_text(_get_field(item, ["content", "Content", "text", "Text"]))
    if not content: return ""
    match = re.match(r"^〖(.+?)〗", content, flags=re.DOTALL)
    return match.group(1).strip() if match else (content if len(content) <= 120 else content[:120] + "...")

def _extract_content(item):
    return _clean_text(_get_field(item, ["summary", "Summary", "digest", "Digest", "content", "Content", "rich_text", "RichText", "text", "Text", "title", "Title", "newsTitle", "NewsTitle"]))

def _extract_time(item):
    text = _clean_text(_get_field(item, ["showTime", "ShowTime", "time", "Time", "createTime", "CreateTime", "create_time", "updateTime", "UpdateTime", "publishTime", "PublishTime", "ctime", "Ctime"]))
    if not text:
        return ""

    now_hkt = pd.Timestamp.now(tz="Asia/Hong_Kong")

    # Numeric time fields are treated as Unix timestamps only. Reject epoch-zero,
    # corrupt or implausible values instead of printing them as if they were a clock.
    if re.fullmatch(r"\d+", text):
        if len(text) not in {10, 13}:
            return ""
        try:
            raw = int(text)
            unit = "ms" if len(text) == 13 else "s"
            dt = pd.to_datetime(raw, unit=unit, utc=True, errors="coerce")
            if pd.isna(dt):
                return ""
            dt = dt.tz_convert("Asia/Hong_Kong")
            if dt.year < 2000 or dt > now_hkt + pd.Timedelta(minutes=5):
                return ""
            return dt.strftime("%H:%M:%S") if dt.date() == now_hkt.date() else dt.strftime(
                "%m-%d %H:%M" if dt.year == now_hkt.year else "%Y-%m-%d %H:%M")
        except Exception:
            return ""

    # Preserve the source date. The old parser discarded it, which could make
    # a prior-day item look as if it had been published today.
    full = re.search(r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})[ T]+(\d{1,2}:\d{2}(?::\d{2})?)", text)
    if full:
        normalized = full.group(1).replace("/", "-").replace(".", "-") + " " + full.group(2)
        dt = pd.to_datetime(normalized, errors="coerce")
        if not pd.isna(dt):
            dt = dt.tz_localize("Asia/Hong_Kong")
            if dt.year < 2000 or dt > now_hkt + pd.Timedelta(minutes=5):
                return ""
            return dt.strftime("%H:%M:%S") if dt.date() == now_hkt.date() else dt.strftime(
                "%m-%d %H:%M" if dt.year == now_hkt.year else "%Y-%m-%d %H:%M")
        return ""

    short = re.search(r"(\d{1,2}[-/.]\d{1,2})[ T]+(\d{1,2}:\d{2}(?::\d{2})?)", text)
    if short:
        date_part = short.group(1).replace("/", "-").replace(".", "-")
        return f"{date_part} {short.group(2)[:5]}"

    clock = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)", text)
    return clock.group(1) if clock else text


def _extract_url(item):
    url = _clean_text(_get_field(item, ["url", "URL", "Url", "newsUrl", "NewsUrl", "articleUrl", "ArticleUrl", "url_h5", "urlH5", "link", "Link"]))
    return url if url.startswith(("http://", "https://")) else EASTMONEY_NEWS_URL

def _extract_id(item): return str(_get_field(item, ["id", "ID", "newsId", "NewsId", "art_code", "ArtCode", "code", "Code"]) or "")

def _request_focus_news(page_size=100):
    params = {"client": "web", "biz": "web_724", "fastColumn": "102", "sortEnd": "", "pageSize": str(page_size), "req_trace": str(int(time.time() * 1000))}
    response = http_get(EASTMONEY_FOCUS_API, params=params, headers=NEWS_HEADERS, timeout=10); response.raise_for_status()
    try: return response.json()
    except ValueError:
        text = response.text.strip(); first_brace = text.find("{"); last_brace = text.rfind("}")
        if first_brace >= 0 and last_brace > first_brace: return json.loads(text[first_brace:last_brace + 1])
        raise RuntimeError("东方财富 7×24 全球直播返回的数据格式无法解析。")

def _parse_focus_news(raw_items):
    result = []; seen = set()
    for item in raw_items:
        if not isinstance(item, dict): continue
        title = _extract_title(item); content = _extract_content(item)
        if not title and not content: continue
        if not title: title = content
        if not content: content = title
        normalized = re.sub(r"\s+", "", (title + content).lower())
        if not normalized or normalized in seen: continue
        seen.add(normalized); result.append({"id": _extract_id(item), "title": title, "content": content, "time": _extract_time(item), "url": _extract_url(item)})
    return result

def fetch_eastmoney_news(limit=50):
    """Fetch and normalize Eastmoney 7×24 news without touching Streamlit state/cache."""
    try:
        raw_items = _find_list(_request_focus_news(page_size=max(100, limit)))
        if not raw_items:
            return [], "东方财富 7×24 全球直播接口没有返回新闻列表。"
        news_items = _parse_focus_news(raw_items)
        if not news_items:
            return [], "东方财富 7×24 全球直播接口返回数据，但没有解析出有效新闻。"
        return news_items[:limit], None
    except Exception as exc:
        return [], f"东方财富 7×24 全球直播：{exc}"


@st.cache_data(ttl=50, show_spinner=False)
def get_eastmoney_news(limit=50):
    return fetch_eastmoney_news(limit=limit)


get_sina_news = get_eastmoney_news

YAHOO_CHART_API = "https://query1.finance.yahoo.com/v8/finance/chart/"
MARKET_SYMBOLS = {"纳斯达克": "^IXIC", "标普500": "^GSPC", "上证指数": "000001.SS", "深证成指": "399001.SZ", "韩国综合": "^KS11", "纳指期货": "NQ=F", "标普期货": "ES=F"}
MARKET_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"}

def _fetch_yahoo_quote(symbol):
    response = http_get(YAHOO_CHART_API + symbol, params={"range": "1d", "interval": "1m", "includePrePost": "true"}, headers=MARKET_HEADERS, timeout=10); response.raise_for_status()
    result = (response.json().get("chart", {}).get("result") or [])
    if not result: raise RuntimeError("没有返回行情数据")
    meta = result[0].get("meta", {}); price = meta.get("regularMarketPrice"); previous = meta.get("previousClose")
    if price is None:
        values = [v for v in ((result[0].get("indicators", {}).get("quote") or [{}])[0]).get("close") or [] if v is not None]
        if values: price = values[-1]
    change = price - previous if price is not None and previous not in (None, 0) else None; change_pct = change / previous * 100 if change is not None else None
    return {"symbol": symbol, "price": price, "change": change, "change_pct": change_pct, "market_state": meta.get("marketState", ""), "currency": meta.get("currency", "")}

@st.cache_data(ttl=60)
def get_market_snapshot():
    rows = []
    for name, symbol in MARKET_SYMBOLS.items():
        try:
            quote = _fetch_yahoo_quote(symbol); quote["name"] = name; rows.append(quote)
        except Exception as exc:
            rows.append({"name": name, "symbol": symbol, "price": None, "change": None, "change_pct": None, "market_state": "", "currency": "", "error": str(exc)})
    return rows

# =========================================================
# PLOTLY DATE AXIS PATCH（已修改：双轴分层 + 对齐修复）
# =========================================================
from plotly.basedatatypes import BaseFigure
_original_update_layout = BaseFigure.update_layout

def _date_ticks(start, end):
    span_days = max(0, (end - start).days)
    # 底部主X轴：全程不显示年份，只显示月份/日期
    if span_days > 1500:
        freq, fmt = "6MS", "%m"    # 5年以上：每半年刻度，仅显示月份数字
    elif span_days > 730:
        freq, fmt = "3MS", "%m"    # 2-5年：每季度刻度，仅显示月份数字
    elif span_days > 330:
        freq, fmt = "2MS", "%b"    # 1-2年：每两月刻度，显示月份缩写
    elif span_days > 150:
        freq, fmt = "MS", "%b"     # 5月-1年：每月刻度，显示月份缩写
    elif span_days > 75:
        freq, fmt = "2W", "%m/%d"  # 2.5-5月：每两周刻度，显示月/日
    elif span_days > 35:
        freq, fmt = "7D", "%m/%d"  # 1-2.5月：每周刻度，显示月/日
    elif span_days > 14:
        freq, fmt = "4D", "%m/%d"  # 2周-1月：每4天刻度，显示月/日
    elif span_days > 7:
        freq, fmt = "2D", "%m/%d"  # 1-2周：每2天刻度，显示月/日
    else:
        freq, fmt = "1D", "%m/%d"  # 1周内：每天刻度，显示月/日

    ticks = pd.date_range(start=start.normalize(), end=end.normalize(), freq=freq)
    if len(ticks) == 0 or ticks[-1] < end.normalize():
        ticks = ticks.append(pd.DatetimeIndex([end.normalize()]))
    ticks = ticks[(ticks >= start.normalize()) & (ticks <= end.normalize())]
    
    # 统一控制最大刻度数，避免拥挤
    if len(ticks) > 12:
        step = max(1, (len(ticks) - 1) // 11)
        ticks = ticks[::step]
        if ticks[-1] != end.normalize():
            ticks = ticks.append(pd.DatetimeIndex([end.normalize()]))
    return ticks, fmt

def _update_layout_with_consistent_date_axes(self, *args, **kwargs):
    xaxis = kwargs.get("xaxis")
    if isinstance(xaxis, dict) and "hoverformat" in xaxis and self.data:
        dates = []
        for trace in self.data:
            if trace.x is not None:
                dates.extend(list(trace.x))
        parsed = pd.Series(pd.to_datetime(dates, errors="coerce")).dropna().sort_values().drop_duplicates()
        
        if not parsed.empty:
            start, end = parsed.iloc[0], parsed.iloc[-1]
            ticks, tick_fmt = _date_ticks(start, end)
            new_kwargs = dict(kwargs)
            new_xaxis = dict(xaxis)
            
            # 主X轴配置：仅显示月/日，刻度水平排列
            new_xaxis.update(
                tickmode="array",
                tickvals=ticks,
                ticktext=[v.strftime(tick_fmt) for v in ticks],
                tickangle=0,
                tickfont=dict(size=9),
                automargin=False,
                ticklabeloverflow="hide past div",
                showline=True,
                mirror=False
            )
            new_kwargs["xaxis"] = new_xaxis

            # 顶部年份轴：仅显示年份，居中对齐，和主轴完全分层
            if "xaxis2" not in kwargs:
                years = []
                year_text = []
                unique_years = sorted(parsed.dt.year.unique().tolist())
                for year in unique_years:
                    year_dates = parsed[parsed.dt.year == year]
                    y0, y1 = year_dates.iloc[0], year_dates.iloc[-1]
                    # 年份标签放在当年中间位置
                    years.append(y0 + (y1 - y0) / 2)
                    year_text.append(str(year))
                
                new_kwargs["xaxis2"] = dict(
                    overlaying="x",
                    anchor="y",
                    side="top",
                    tickmode="array",
                    tickvals=years,
                    ticktext=year_text,
                    showgrid=False,
                    showline=False,
                    ticks="",
                    fixedrange=True,
                    tickfont=dict(size=9, color="#6b7280"),
                    tickangle=0,
                    automargin=False,
                    ticklabelposition="outside top"
                )

            # 统一固定边距：确保四个图表绘图区域严格对齐
            margin = dict(new_kwargs.get("margin") or {})
            margin.update(
                l=60,    # 固定左边距，兼容Y轴标签
                r=20,    # 固定右边距
                t=50,    # 顶部预留年份轴空间
                b=40     # 底部主X轴空间
            )
            new_kwargs["margin"] = margin

            # 统一图例位置，避免挤压图表
            legend = new_kwargs.get("legend")
            if isinstance(legend, dict):
                legend = dict(legend)
                legend["y"] = 1.02
                legend["x"] = 0
                new_kwargs["legend"] = legend

            kwargs = new_kwargs
    return _original_update_layout(self, *args, **kwargs)

BaseFigure.update_layout = _update_layout_with_consistent_date_axes

st.markdown("""<style><nobr>.block-container { max-width: 2200px !important; width: 100% !important; }</nobr></style>""", unsafe_allow_html=True)

