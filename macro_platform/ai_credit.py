"""Public five-year CDS aggregates and source-identified NVIDIA 1Y quotes."""
from __future__ import annotations

import csv
import json
import math
import re
from datetime import date, datetime
from html import unescape
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go

from macro_platform.chart_axes import RANGE_OFFSETS, apply_time_axis
from macro_platform.nvidia_cds import load_nvidia_cds
from macro_platform import spacex_cds

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data_snapshots/ai_cds_daily.json"
NVIDIA_5Y_BACKFILL = SNAPSHOT.with_name("nvidia_5y_cds_backfill.csv")
SOURCE_URL = "https://irates.today/chart_data.json"
METHOD_URL = "https://irates.today/capex.html#method"
NVIDIA_ISSUER_URL = "https://irates.today/name/nvidia.html"
AMAZON_ISSUER_URL = "https://irates.today/name/amazon.html"
SPACEX_SOURCE_URL = spacex_cds.SOURCE_URL
ATTRIBUTION = "Open-Sourced Rates Observatory, irates.today"
NVIDIA_1Y_NAME = "NVIDIA 1Y"
HY_OAS_NAME = "HY OAS (R1)"
HY_OAS_URL = "https://fred.stlouisfed.org/series/BAMLH0A0HYM2"
IG_OAS_NAME = "IG OAS (R2)"
IG_OAS_URL = "https://fred.stlouisfed.org/series/BAMLC0A0CM"
CDX_METHOD_URL = "https://irates.today/credit.html#method"
CDX_SNAPSHOT = SNAPSHOT.with_name("cdx_credit_daily.json")
CDX_SERIES = {
    "cdx_hy5": ("CDX HY 5Y (spread)", "CDX HY 5Y（参考）", 1, "#ea580c"),
    "cdx_ig5": ("CDX IG 5y", "CDX IG 5Y（参考）", 2, "#0891b2"),
}
CREDIT_SERIES = {
    "sn_nvidia": ("NVIDIA 5Y", "#16a34a"),
    "sn_amd": ("AMD 5Y", "#785db0"),
    "sn_alphabet": ("Alphabet 5Y（谷歌）", "#0891b2"),
    "sn_microsoft": ("Microsoft 5Y（微软）", "#d97706"),
    "sn_amazon": ("Amazon 5Y（亚马逊）", "#c02675"),
}
SOFTBANK_KEY = "sn_softbank"
SOFTBANK_SNAPSHOT = SNAPSHOT.with_name("softbank_cds_reported.json")
INFRASTRUCTURE_SERIES = {
    "sn_oracle": ("Oracle 5Y（甲骨文）", "#5070dd"),
    "sn_broadcom": ("Broadcom 5Y（博通）", "#0f766e"),
    "sn_coreweave": ("CoreWeave 5Y（预付款推算）", "#dc2626"),
    spacex_cds.KEY: ("SpaceX 5Y", "#9333ea"),
    SOFTBANK_KEY: ("SoftBank Group 5Y（软银集团 · 报价点）", "#b45309"),
}
SERIES = {**CREDIT_SERIES, **{key: value for key, value in INFRASTRUCTURE_SERIES.items() if key not in (spacex_cds.KEY, SOFTBANK_KEY)}}


def checked_day(value, today=None):
    if not isinstance(value, str):
        raise ValueError("An ISO observation date is required")
    day = date.fromisoformat(value)
    if day.isoformat() != value or day > (today or date.today()):
        raise ValueError("Invalid/future observation date")
    return value


def parse_nvidia_issuer_reference(html):
    """Read the dated 5Y trade observation in the publisher's issuer-page headline."""
    text = " ".join(unescape(re.sub(r"<[^>]*>", " ", html)).split())
    match = re.search(
        r"Nvidia['’]s five-year credit default swap last traded at "
        r"([0-9]+(?:\.[0-9]+)?) basis points on (\d{1,2} [A-Za-z]+ \d{4}), "
        r"on ([1-9]\d*) five-year prints?\b",
        text,
    )
    if match is None:
        raise ValueError("Missing dated NVIDIA five-year trade observation")
    spread, day, count = match.groups()
    day = datetime.strptime(day, "%d %B %Y").date().isoformat()
    spread = float(spread)
    if not math.isfinite(spread) or spread <= 0:
        raise ValueError("Invalid NVIDIA issuer spread")
    return {"observation_date": checked_day(day), "spread_bps": spread,
            "reported_trade_count": int(count)}


def nvidia_issuer_reference(payload):
    """Expose a supplemental observation only while it leads the aggregate."""
    reference = payload.get("nvidia_issuer_observation")
    if not isinstance(reference, dict):
        return None
    try:
        day = checked_day(reference["observation_date"])
        spread = reference["spread_bps"]
        count = reference["reported_trade_count"]
    except (KeyError, ValueError):
        return None
    if (type(spread) not in (int, float) or not math.isfinite(spread) or spread <= 0
            or type(count) is not int or count <= 0):
        return None
    records = payload.get("series", {}).get("sn_nvidia", {}).get("records", [])
    last = next((row["observation_date"] for row in reversed(records)
                 if row["spread_bps"] is not None), "")
    return reference if day > last else None


def _validate_cdx_series(series):
    for key in CDX_SERIES:
        records = series[key]
        days = [checked_day(day) for day, _ in records]
        if not days or days != sorted(set(days)):
            raise ValueError("Invalid CDX observation calendar")
        for _, value in records:
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value <= 0):
                raise ValueError("Invalid CDX spread")
    return {key: series[key] for key in CDX_SERIES}


def parse_cdx_source(payload):
    days = [checked_day(day) for day in payload["dates"]]
    if not days or days != sorted(set(days)) or days[-1] > checked_day(payload["built"]):
        raise ValueError("Invalid CDX source calendar")
    catalogue = {entry["id"]: entry for entry in payload["catalogue"]}
    series = {}
    for key, (source_label, _, _, _) in CDX_SERIES.items():
        entry = catalogue[key]
        values = payload["series"][key]
        if entry["unit"] != "bp" or entry["label"].casefold() != source_label.casefold() or len(values) != len(days):
            raise ValueError("Unexpected CDX spread descriptor: " + key)
        series[key] = [[day, value] for day, value in zip(days, values) if value is not None]
    return _validate_cdx_series(series)


def load_cdx_snapshot(path=CDX_SNAPSHOT):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload["source_url"] != SOURCE_URL:
            raise ValueError("Unexpected CDX data source")
        return _validate_cdx_series(payload["series"])
    except (OSError, KeyError, TypeError, ValueError):
        return {}


def merge_cdx_history(saved, observed):
    merged = {}
    for key, records in observed.items():
        previous = saved.get(key, [])
        if previous and records[-1][0] < previous[-1][0]:
            merged[key] = previous
            continue
        history = dict(previous)
        history.update(dict(records))
        merged[key] = [[day, history[day]] for day in sorted(history)]
    return merged


def parse_source(payload, today=None):
    """Whitelist bp CDS series and retain nulls on their original calendar."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid CDS source document")
    built = checked_day(payload.get("built"), today)
    days = [checked_day(day, today) for day in payload.get("dates", [])]
    if not days or days != sorted(set(days)) or days[-1] > built:
        raise ValueError("CDS source calendar is missing, duplicate or unsorted")
    catalogue = {entry["id"]: entry for entry in payload.get("catalogue", [])}
    nodes = {}
    for key, (label, _) in SERIES.items():
        entry = catalogue.get(key, {})
        values = payload.get("series", {}).get(key)
        if key == "sn_amazon" and not entry and values is None:
            continue
        # IDs alone do not establish the measure or units.
        expected = "5y CDS"
        if entry.get("unit") != "bp" or expected not in entry.get("label", ""):
            raise ValueError("Missing/wrong CDS spread descriptor: " + key)
        if not isinstance(values, list) or len(values) != len(days):
            raise ValueError("Truncated CDS calendar: " + key)
        records = []
        for day, value in zip(days, values):
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError("Invalid CDS bp observation: " + key)
                value = float(value)
            records.append({"observation_date": day, "spread_bps": value})
        if not any(row["spread_bps"] is not None for row in records):
            raise ValueError("No priced observations: " + key)
        implied = "(upfront-implied)" in entry["label"]
        if implied != (key == "sn_coreweave"):
            raise ValueError("Unexpected CDS pricing basis: " + key)
        nodes[key] = {"label": label, "source_label": entry["label"], "unit": "bp", "tenor": "5Y",
                      "quote_basis": "upfront_implied" if implied else "source_aggregate",
                      "records": records}
    return {"schema_version": 1, "built": built, "source_asof": days[-1],
            "source_calendar_count": len(days),
            "source": ATTRIBUTION, "source_url": SOURCE_URL, "methodology_url": METHOD_URL,
            "methodology": "Daily SEC SBS traded-spread medians; five-year bucket 4.4–5.6 years. "
                           "CoreWeave is upfront-implied, using the source's flat hazard and 40% recovery. "
                           "No bid/ask or real-time closing quotes.",
            "series": nodes}


def load_cds_snapshot(path=None):
    try:
        payload = json.loads(Path(path or SNAPSHOT).read_text(encoding="utf-8"))
        if payload.get("source_url") != SOURCE_URL or payload.get("source") != ATTRIBUTION:
            raise ValueError("Unknown CDS snapshot source")
        checked_day(payload["built"])
        checked_day(payload["source_asof"])
        nodes = payload["series"]
        if not isinstance(nodes, dict) or not nodes:
            raise ValueError("Missing CDS series")
        for key, node in nodes.items():
            if key not in SERIES:
                continue
            if node.get("unit") != "bp" or node.get("tenor") != "5Y":
                raise ValueError("Wrong CDS measure")
            if key == "sn_coreweave" and node.get("quote_basis") != "upfront_implied":
                raise ValueError("Wrong CoreWeave pricing basis")
            days = []
            for row in node["records"]:
                day = checked_day(row["observation_date"])
                if day > payload["source_asof"]:
                    raise ValueError("Observation beyond source calendar")
                days.append(day)
                value = row["spread_bps"]
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                          or not math.isfinite(value) or value < 0):
                    raise ValueError("Invalid CDS spread")
            if days != sorted(set(days)):
                raise ValueError("Duplicate/unsorted CDS observations")
        payload["series"] = {key: nodes[key] for key in SERIES if key in nodes}
        return payload
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def load_nvidia_1y():
    quotes = load_nvidia_cds()
    return quotes.loc[quotes.tenor.eq("1Y")]


def _nvidia_chart_records(records, issuer):
    """Prefer publisher aggregates and use attributed references for missing dates."""
    by_date = {row["observation_date"]: row for row in records}
    if records and NVIDIA_5Y_BACKFILL.is_file():
        first, last = records[0]["observation_date"], records[-1]["observation_date"]
        with NVIDIA_5Y_BACKFILL.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                day = row["observation_date"]
                if not first <= day <= last or by_date.get(day, {}).get("spread_bps") is not None:
                    continue
                basis = "盘中参考" if row["quote_basis"] == "intraday_reference" else "补充成交"
                by_date[day] = {**row, "spread_bps": float(row["spread_bps"]),
                                "observation_note": f"{basis} · {row['source']}"}
    if issuer:
        day = issuer["observation_date"]
        count = issuer["reported_trade_count"]
        by_date[day] = {**issuer, "observation_note": f"公开成交参考 · irates.today · {count} 笔 5Y 成交"}
    return [by_date[day] for day in sorted(by_date)]


def load_infrastructure_cds():
    payload = load_cds_snapshot()
    spacex = spacex_cds.load_snapshot()
    if spacex:
        quotes = {row["observation_date"]: row for row in spacex["records"]}
        first = min(quotes)
        oracle = payload.get("series", {}).get("sn_oracle", {}).get("records", [])
        sessions = {row["observation_date"] for row in oracle
                    if first <= row["observation_date"] <= spacex["source_asof"]}
        sessions.update(quotes)
        payload.setdefault("series", {})[spacex_cds.KEY] = {
            "records": [quotes.get(day, {"observation_date": day, "spread_bps": None})
                        for day in sorted(sessions)],
            "source_asof": spacex["source_asof"],
            "quote_basis": "dtcc_reported_spread",
        }
    softbank = load_softbank_quotes()
    if softbank:
        payload.setdefault("series", {})[SOFTBANK_KEY] = {
            "records": softbank,
            "source_asof": softbank[-1]["observation_date"],
            "quote_basis": "reported_spot_quote",
        }
    return payload


def load_softbank_quotes(path=None):
    """Load dated SoftBank Group quotes published with explicit five-year spreads."""
    try:
        data = json.loads(Path(path or SOFTBANK_SNAPSHOT).read_text(encoding="utf-8"))
        if (data["issuer"], data["tenor"], data["unit"]) != ("SoftBank Group Corp.", "5Y", "bp"):
            return []
        records = data["records"]
        dates = [checked_day(row["observation_date"]) for row in records]
        if dates != sorted(set(dates)):
            return []
        for row in records:
            spread = row["spread_bps"]
            if (isinstance(spread, bool) or not math.isfinite(spread) or spread <= 0
                    or not row["source_url"].startswith("https://") or not row["observation_note"]):
                return []
        return records
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def cds_summary(payload=None, *, nvidia_1y=None, series=CREDIT_SERIES, include_nvidia_1y=True):
    payload = load_cds_snapshot() if payload is None else payload
    rows = []
    for key, (label, _) in series.items():
        node = payload.get("series", {}).get(key, {})
        points = [row for row in node.get("records", []) if row.get("spread_bps") is not None]
        reference = nvidia_issuer_reference(payload) if key == "sn_nvidia" else None
        last = reference or (points[-1] if points else {})
        first = points[0] if points else {}
        calendar = None if key in (spacex_cds.KEY, SOFTBANK_KEY) else payload.get("source_calendar_count") or max(
            (len(n.get("records", [])) for n in payload.get("series", {}).values()), default=0)
        asof = node.get("source_asof", payload.get("source_asof"))
        lag = ((date.fromisoformat(asof) - date.fromisoformat(last["observation_date"])).days
               if last and asof and reference is None else None)
        quote_age = ((date.today() - date.fromisoformat(last["observation_date"])).days
                     if last and key == SOFTBANK_KEY else None)
        status = (("公开报道时点报价 · 已过期（超过3个自然日）" if quote_age > 3 else "公开报道时点报价")
                  if points and key == SOFTBANK_KEY else
                  "发行人页面成交参考" if reference else
                  "公开源未提供5Y CDS" if node.get("availability") == "not_published" else
                  "未取得可计价观测" if not points else
                  "最新观测落后源截止日" if lag else "与源截止日一致")
        basis = {"upfront_implied": "预付款推算利差（源站）",
                 "dtcc_reported_spread": "DTCC 直接报告利差的日中位数",
                 "reported_spot_quote": "公开报道的 5Y 时点报价"}
        rows.append({"公司 / 指数": label, "最新CDS（bp）": last.get("spread_bps"),
                     "实际观测日": last.get("observation_date", "缺失"), "观测数": len(points),
                     "首个观测日": first.get("observation_date", "缺失"),
                     "源日历天数": calendar,
                     "源日历覆盖率（%）": round(len(points) / calendar * 100, 1) if calendar else None,
                     "距源截止日（天）": None if key == SOFTBANK_KEY else lag,
                     **({"软银报价距今（天）": quote_age} if SOFTBANK_KEY in series else {}), "数据状态": status,
                     "口径": (f"公开成交参考 · {reference['reported_trade_count']} 笔 5Y 成交" if reference else
                            basis.get(node.get("quote_basis"), "日度成交汇总") if points else "暂无可计价CDS观测")})
    if not include_nvidia_1y or "sn_nvidia" not in series:
        return pd.DataFrame(rows)
    nvidia_1y = load_nvidia_1y() if nvidia_1y is None else nvidia_1y
    latest = nvidia_1y.iloc[-1] if not nvidia_1y.empty else None
    rows.append({
        "公司 / 指数": NVIDIA_1Y_NAME,
        "最新CDS（bp）": latest.spread_bps if latest is not None else None,
        "实际观测日": latest.observation_date.date().isoformat() if latest is not None else "缺失",
        "观测数": len(nvidia_1y),
        "首个观测日": nvidia_1y.observation_date.iloc[0].date().isoformat() if latest is not None else "缺失",
        "数据状态": "最新已导入报价" if latest is not None else "暂无 1Y 报价",
        "口径": "美元优先无担保 CDS 平价利差",
    })
    return pd.DataFrame(rows)


def build_cds_figure(date_range="5Y", payload=None, *, hy_oas=None, ig_oas=None, nvidia_1y=None,
                     series=CREDIT_SERIES, cdx=None, include_nvidia_1y=True):
    payload = load_cds_snapshot() if payload is None else payload
    fig = go.Figure()
    missing = []
    asof = payload.get("source_asof")
    cutoff = pd.Timestamp(asof) - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"]) if asof else None
    for key, (label, color) in series.items():
        node = payload.get("series", {}).get(key, {})
        records = node.get("records", [])
        records = [r for r in records if cutoff is None or pd.Timestamp(r["observation_date"]) >= cutoff]
        if key == "sn_nvidia":
            records = _nvidia_chart_records(records, nvidia_issuer_reference(payload))
        if not any(row["spread_bps"] is not None for row in records):
            missing.append(label)
            continue
        notes = {row["observation_date"]: row["observation_note"]
                 for row in records if row.get("observation_note")}
        reported_points = node.get("quote_basis") == "reported_spot_quote"
        fig.add_trace(go.Scatter(
            x=[row["observation_date"] for row in records],
            y=[row["spread_bps"] if row["spread_bps"] is not None else float("nan") for row in records],
            mode="markers" if reported_points else "lines+markers", name=label, connectgaps=False,
            line=dict(color=color, width=0 if reported_points else 2.1, dash="dash" if node.get("quote_basis") == "upfront_implied" else "solid"),
            marker=dict(size=7, color=color) if reported_points else dict(size=3.5),
            meta={"observation_notes": notes} if notes else None,
            customdata=[notes.get(row["observation_date"], "") for row in records] if notes else None,
            hovertemplate=label + ": %{y:.2f} bp" + ("<br>%{customdata}" if notes else "") + "<extra></extra>",
        ))
    if not include_nvidia_1y:
        nvidia_1y = None
    if include_nvidia_1y and "sn_nvidia" in series and nvidia_1y is None:
        nvidia_1y = load_nvidia_1y()
    if nvidia_1y is not None and nvidia_1y.empty:
        missing.append(NVIDIA_1Y_NAME)
    elif nvidia_1y is not None:
        start = nvidia_1y.observation_date.max() - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"])
        view = nvidia_1y.loc[nvidia_1y.observation_date.ge(start)]
        fig.add_trace(go.Scatter(
            x=view.observation_date, y=view.spread_bps, mode="lines+markers", name=NVIDIA_1Y_NAME,
            line=dict(color="#0f766e", width=2.2, dash="dash"), marker=dict(size=3.5),
            connectgaps=False, hovertemplate=NVIDIA_1Y_NAME + ": %{y:.2f} bp<extra></extra>",
        ))
    credit_axes = set()
    for oas, name, color, label, axis in (
        (hy_oas, HY_OAS_NAME, "#be123c", "HY OAS", 1),
        (ig_oas, IG_OAS_NAME, "#0369a1", "IG OAS", 2),
    ):
        if oas is None:
            continue
        if oas.empty:
            missing.append(name)
        else:
            start = oas.observation_date.max() - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"])
            view = oas.loc[oas.observation_date.ge(start)]
            fig.add_trace(go.Scatter(
                x=view.observation_date, y=view.oas_pct, mode="lines", name=name,
                yaxis=f"y{axis+1}", line=dict(color=color, width=2.4, dash="dash"),
                connectgaps=False, hovertemplate=label + ": %{y:.2f}%<extra></extra>",
            ))
            credit_axes.add(axis)
    for key, (_, label, axis, color) in CDX_SERIES.items():
        records = (cdx or {}).get(key, [])
        if not records:
            if cdx is not None:
                missing.append(label)
            continue
        start = pd.Timestamp(records[-1][0]) - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"])
        view = [(day, bp) for day, bp in records if pd.Timestamp(day) >= start]
        fig.add_trace(go.Scatter(
            x=[day for day, _ in view], y=[bp / 100 for _, bp in view], mode="lines", name=label,
            yaxis=f"y{axis+1}", connectgaps=False, line=dict(color=color, width=2, dash="dot"),
            hovertemplate=label + ": %{y:.3f}%<extra></extra>",
        ))
        credit_axes.add(axis)
    for axis in sorted(credit_axes):
        fig.update_layout(**{f"yaxis{axis+1}": dict(title=f"R{axis} · %", overlaying="y",
            side="right", anchor="free", position=.88 if axis == 1 else 1, showgrid=False)})
    if credit_axes:
        fig.update_layout(xaxis_domain=[0, .8], margin_r=140)
    fig.update_layout(height=460, yaxis_title="CDS spread · bp", hovermode="x unified",
        paper_bgcolor="white", plot_bgcolor="white", meta={"missing_series": missing,
        "source_asof": asof, "attribution": ATTRIBUTION, "show_observation_markers": True,
        "preserve_axis_titles": [f"y{axis+1}" for axis in sorted(credit_axes)]})
    return apply_time_axis(fig, date_range) if fig.data else fig
