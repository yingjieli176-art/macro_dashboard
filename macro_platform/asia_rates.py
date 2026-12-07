from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Iterable

import pandas as pd
import plotly.graph_objects as go
import requests
from macro_platform.request_runtime import http_get, observed_cache
import streamlit as st

from macro_platform.chart_axes import RANGE_OFFSETS, apply_time_axis

CHINA_TREASURY_URL = "https://datacenter.eastmoney.com/api/data/get"
JAPAN_CURRENT_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"
JAPAN_HISTORY_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv"

JAPAN_SNAPSHOT = Path(__file__).resolve().parents[1] / "data_snapshots/japan_gov_yields.json"

CHINA_SNAPSHOT = JAPAN_SNAPSHOT.with_name("china_gov_yields.json")

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MacroDashboard/1.0)",
    "Accept": "*/*",
}


def _empty_frame(prefix: str) -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "observation_date",
            f"{prefix}_2y",
            f"{prefix}_10y",
            f"{prefix}_10y_2y_pct",
            *(["japan_30y", "japan_30y_10y_pct"] if prefix == "japan" else []),
        ]
    )


def _cutoff_date() -> pd.Timestamp:
    return pd.Timestamp.now(tz="Asia/Hong_Kong").tz_localize(None).normalize() - pd.DateOffset(years=5, days=14)


def fetch_china_gov_yields(get=http_get, timeout=(3, 10)) -> pd.DataFrame:
    """Daily China 2Y / 10Y government yields from Eastmoney's macro dataset."""
    rows: list[dict] = []
    cutoff = _cutoff_date()

    try:
        for page in range(1, 8):
            params = {
                "type": "RPTA_WEB_TREASURYYIELD",
                "sty": "ALL",
                "st": "SOLAR_DATE",
                "sr": "-1",
                "token": "894050c76af8597a853f5b408b759f5d",
                "p": str(page),
                "ps": "500",
                "pageNo": str(page),
                "pageNum": str(page),
            }
            response = get(
                CHINA_TREASURY_URL,
                params=params,
                headers=HTTP_HEADERS,
                timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json() or {}
            result = payload.get("result") or {}
            page_rows = result.get("data") or []
            if not page_rows:
                break
            rows.extend(page_rows)

            dates = pd.to_datetime(
                [item.get("SOLAR_DATE") for item in page_rows],
                errors="coerce",
            )
            if dates.notna().any() and dates.min() <= cutoff:
                break

            total_pages = int(result.get("pages") or page)
            if page >= total_pages:
                break
    except Exception:
        if not rows:
            return _empty_frame("china")

    if not rows:
        return _empty_frame("china")

    frame = pd.DataFrame(rows)
    source_spread = pd.to_numeric(frame.get("EMM01276014"), errors="coerce")
    out = pd.DataFrame(
        {
            "observation_date": pd.to_datetime(frame.get("SOLAR_DATE"), errors="coerce"),
            "china_2y": pd.to_numeric(frame.get("EMM00588704"), errors="coerce"),
            "china_10y": pd.to_numeric(frame.get("EMM00166466"), errors="coerce"),
        }
    )

    # The source 2Y yield is an observed statistic. Never synthesize a 2Y
    # observation from 10Y minus a separately reported curve spread: that
    # would label a calculated quantity as a primary market fixing.
    # The spread itself may be quoted by the upstream provider when a leg is
    # absent; otherwise recompute from the two observed yield legs.
    today = pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize()
    out = out.loc[out.observation_date.le(today)]
    for field in ("china_2y", "china_10y"):
        out[field] = out[field].where(out[field].between(-10, 30))
    computed_spread = out["china_10y"] - out["china_2y"]
    out["china_10y_2y_pct"] = computed_spread.combine_first(source_spread.loc[out.index])
    out["china_10y_2y_pct"] = out["china_10y_2y_pct"].where(out["china_10y_2y_pct"].between(-10, 30))

    out = (
        out.dropna(subset=["observation_date"])
        .dropna(
            how="all",
            subset=["china_2y", "china_10y", "china_10y_2y_pct"],
        )
        .sort_values("observation_date")
        .drop_duplicates("observation_date", keep="last")
    )
    return out[out["observation_date"] >= cutoff].reset_index(drop=True)


def saved_china_yields():
    try:
        payload = json.loads(CHINA_SNAPSHOT.read_text())
        if payload["source_url"] != CHINA_TREASURY_URL:
            raise ValueError("Unexpected China Treasury source")
        frame = pd.DataFrame(payload["records"], columns=_empty_frame("china").columns)
        frame["observation_date"] = pd.to_datetime(frame.observation_date, errors="raise")
        return frame
    except (OSError, ValueError, KeyError, TypeError):
        return _empty_frame("china")


@observed_cache(paths=lambda: [CHINA_SNAPSHOT])
def load_china_gov_yields():
    saved = saved_china_yields()
    live = fetch_china_gov_yields()
    if saved.empty:
        return live
    if live.empty:
        return saved
    return (pd.concat([saved, live]).drop_duplicates("observation_date", keep="last")
            .sort_values("observation_date").reset_index(drop=True))


def _parse_japanese_date(value: object) -> pd.Timestamp:
    text = str(value or "").strip()
    if not text:
        return pd.NaT

    # Current MOF files use Japanese eras, e.g. R8.9.28. Handle western
    # dates too so the loader survives a future publication-format change.
    if text[:4].isdigit():
        parsed = pd.to_datetime(text, errors="coerce")
        return pd.Timestamp(parsed) if not pd.isna(parsed) else pd.NaT

    era_base = {"S": 1925, "H": 1988, "R": 2018}
    era = text[:1]
    base = era_base.get(era)
    try:
        year_part, month_part, day_part = text[1:].split(".")
        if base is None:
            return pd.NaT
        return pd.Timestamp(
            year=base + int(year_part),
            month=int(month_part),
            day=int(day_part),
        )
    except Exception:
        return pd.NaT


def _read_japan_csv(url: str, *, offline=False) -> pd.DataFrame:
    get = requests.get if offline else http_get
    response = get(url, headers=HTTP_HEADERS, timeout=(12.0, 35.0) if offline else (3.0, 10.0))
    response.raise_for_status()
    raw = pd.read_csv(
        io.BytesIO(response.content),
        encoding="cp932",
        skiprows=1,
        na_values=["-", ""],
    )
    if raw.empty or "基準日" not in raw.columns:
        return _empty_frame("japan")

    two_col = "2年" if "2年" in raw.columns else None
    ten_col = "10年" if "10年" in raw.columns else None
    thirty = raw.get("30年", pd.Series(float("nan"), index=raw.index))
    if two_col is None or ten_col is None:
        return _empty_frame("japan")

    out = pd.DataFrame(
        {
            "observation_date": raw["基準日"].map(_parse_japanese_date),
            "japan_2y": pd.to_numeric(raw[two_col], errors="coerce"),
            "japan_10y": pd.to_numeric(raw[ten_col], errors="coerce"),
            "japan_30y": pd.to_numeric(thirty, errors="coerce"),
        }
    )
    out["japan_10y_2y_pct"] = out["japan_10y"] - out["japan_2y"]
    today = pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None).normalize()
    out = out.loc[out.observation_date.le(today)]
    for field in ("japan_2y", "japan_10y", "japan_30y"):
        out[field] = out[field].where(out[field].between(-10, 30))
    out["japan_10y_2y_pct"] = out["japan_10y"] - out["japan_2y"]
    out["japan_30y_10y_pct"] = out["japan_30y"] - out["japan_10y"]
    return (out.dropna(subset=["observation_date"]).sort_values("observation_date")
            .drop_duplicates("observation_date", keep="last"))


def _read_japan_snapshot() -> pd.DataFrame:
    try:
        frame = pd.DataFrame(json.loads(JAPAN_SNAPSHOT.read_text())["records"])
        frame["observation_date"] = pd.to_datetime(frame["observation_date"], errors="coerce")
        for field in ("japan_2y", "japan_10y", "japan_30y"):
            frame[field] = pd.to_numeric(frame.get(field, pd.Series(float("nan"), index=frame.index)), errors="coerce")
            frame[field] = frame[field].where(frame[field].between(-10, 30))
        frame["japan_10y_2y_pct"] = frame["japan_10y"] - frame["japan_2y"]
        frame["japan_30y_10y_pct"] = frame["japan_30y"] - frame["japan_10y"]
        today = pd.Timestamp.now(tz="Asia/Tokyo").tz_localize(None).normalize()
        return frame.loc[frame.observation_date.le(today)].dropna(subset=["japan_2y", "japan_10y", "japan_30y"], how="all")
    except (OSError, ValueError, TypeError, KeyError):
        return _empty_frame("japan")


@observed_cache(paths=lambda: [JAPAN_SNAPSHOT], ttl=300)
def load_japan_gov_yields() -> pd.DataFrame:
    """Prioritize current MOF fixes and keep verified history across cold starts."""
    snapshot = _read_japan_snapshot()
    frames = [snapshot] if not snapshot.empty else []
    # Fetch the current release before spending the shared request budget on
    # the large archive. A partial archive must not cache September for an hour.
    current = _empty_frame("japan")
    try:
        current = _read_japan_csv(JAPAN_CURRENT_URL)
    except Exception:
        pass
    cutoff = _cutoff_date()
    if (snapshot.empty or snapshot.observation_date.min() > cutoff + pd.Timedelta(days=7)
            or snapshot.loc[snapshot.japan_30y.notna(), "observation_date"].min() > cutoff + pd.Timedelta(days=7)
            or not snapshot.japan_30y.notna().any()):
        try:
            history = _read_japan_csv(JAPAN_HISTORY_URL)
            if not history.empty:
                frames.append(history)
        except Exception:
            pass
    if not current.empty:
        frames.append(current)
    if not frames:
        return _empty_frame("japan")
    combined = _merge_japan_yields(frames)
    return combined.loc[combined.observation_date.ge(cutoff)].reset_index(drop=True)


def _merge_japan_yields(frames):
    """Last valid fixing per field/date; never fill across publication dates."""
    combined = (pd.concat(frames, ignore_index=True)
                .groupby("observation_date", as_index=False, sort=True).last())
    for tenor in ("2y", "10y", "30y"):
        field = f"japan_{tenor}"
        combined[field] = pd.to_numeric(combined.get(field, pd.Series(float("nan"), index=combined.index)), errors="coerce")
    combined["japan_10y_2y_pct"] = combined.japan_10y - combined.japan_2y
    combined["japan_30y_10y_pct"] = combined.japan_30y - combined.japan_10y
    return combined


def _latest_date(frames: Iterable[pd.DataFrame]) -> pd.Timestamp | None:
    candidates: list[pd.Timestamp] = []
    for frame in frames:
        if frame.empty or "observation_date" not in frame.columns:
            continue
        value = pd.to_datetime(frame["observation_date"], errors="coerce").max()
        if not pd.isna(value):
            candidates.append(pd.Timestamp(value))
    return max(candidates) if candidates else None


def _slice(frame: pd.DataFrame, start: pd.Timestamp) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    dates = pd.to_datetime(frame["observation_date"], errors="coerce")
    return frame.loc[dates >= start].copy()


def _add_trace(
    fig: go.Figure,
    frame: pd.DataFrame,
    column: str,
    name: str,
    *,
    width: float,
    dash: str | None = None,
    yaxis: str | None = None,
    suffix: str = "%",
) -> None:
    if frame.empty or column not in frame.columns or frame[column].notna().sum() == 0:
        return

    # Eastmoney/MOF can include dated rows with a null fixing. Keep those null
    # rows in the Plotly trace and explicitly connect across them. Plotly does
    # not invent a value or hover point for the null date; it only draws the
    # segment between the surrounding published observations.
    plot_frame = (
        frame.loc[:, ["observation_date", column]]
        .dropna(subset=["observation_date"])
        .groupby("observation_date", as_index=False, sort=True)
        .last()
    )
    if plot_frame[column].notna().sum() == 0:
        return

    line = {"width": width}
    if dash:
        line["dash"] = dash
    trace = go.Scatter(
        x=plot_frame["observation_date"],
        y=plot_frame[column],
        name=name,
        mode="lines",
        line=line,
        connectgaps=True,
        hovertemplate=f"{name}: %{{y:.2f}}{suffix}<extra></extra>",
    )
    if yaxis:
        trace.update(yaxis=yaxis)
    fig.add_trace(trace)


def build_china_rates_figure(date_range: str, us_real_yield: pd.DataFrame | None = None,
                           csi300: pd.DataFrame | None = None) -> go.Figure:
    """China yields, FRED DFII5 and CSI 300 on independent source dates."""
    try:
        china = load_china_gov_yields()
    except Exception:
        china = _empty_frame("china")
    real = us_real_yield if us_real_yield is not None else pd.DataFrame()
    index = csi300 if csi300 is not None else pd.DataFrame()
    latest = _latest_date((china, real, index))
    fig = go.Figure()
    if latest is not None:
        start = latest - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"])
        china, real, index = _slice(china, start), _slice(real, start), _slice(index, start)
        _add_trace(fig, china, "china_2y", "China 2Y", width=2.1)
        _add_trace(fig, china, "china_10y", "China 10Y", width=2.8)
        _add_trace(fig, real, "DFII5", "US 5Y Real · TIPS", width=2.5, dash="dash")
        _add_trace(fig, china, "china_10y_2y_pct", "China 10Y−2Y (R1)",
                   width=2.0, dash="dot", yaxis="y2", suffix=" pp")
        _add_trace(fig, index, "close", "沪深300 (R2)", width=2.5,
                   yaxis="y3", suffix=" pts")
    expected = ("China 2Y", "China 10Y", "US 5Y Real · TIPS", "China 10Y−2Y (R1)")
    if csi300 is not None:
        expected += ("沪深300 (R2)",)
    fig = _finish_rates_figure(fig, date_range, latest, expected)
    if csi300 is not None:
        fig.update_layout(meta=dict(fig.layout.meta or {}, axis_order=["y", "y2", "y3"]))
        fig.update_layout(
            margin=dict(l=64, r=126, t=74, b=36, pad=2),
            xaxis=dict(domain=[0.0, 0.9]),
            yaxis2=dict(anchor="free", position=0.92),
            yaxis3=dict(title="沪深300 (pts)", overlaying="y", side="right",
                        anchor="free", position=0.995, showgrid=False, fixedrange=True,
                        tickformat=",.0f"),
        )
    return fig


def build_japan_rates_figure(date_range: str, nikkei: pd.DataFrame | None = None,
                             yen_index: pd.DataFrame | None = None) -> go.Figure:
    """Japan yields, Nikkei closes (R2), and USD/JPY spot exchange rate (R3)."""
    try:
        japan = load_japan_gov_yields()
    except Exception:
        japan = _empty_frame("japan")
    index = nikkei if nikkei is not None else pd.DataFrame()
    yen = yen_index if yen_index is not None else pd.DataFrame()
    latest = _latest_date((japan, index, yen))
    fig = go.Figure()
    if latest is not None:
        start = latest - RANGE_OFFSETS.get(date_range, RANGE_OFFSETS["1Y"])
        japan, index, yen = _slice(japan, start), _slice(index, start), _slice(yen, start)
        if not japan.empty:
            japan = japan.copy()
            japan["japan_10y_2y_pct"] = (pd.to_numeric(japan["japan_10y"], errors="coerce")
                                         - pd.to_numeric(japan["japan_2y"], errors="coerce"))
            japan["japan_30y_10y_pct"] = (
                pd.to_numeric(japan.get("japan_30y", pd.Series(float("nan"), index=japan.index)), errors="coerce")
                - pd.to_numeric(japan["japan_10y"], errors="coerce"))
        _add_trace(fig, japan, "japan_2y", "Japan 2Y", width=2.1)
        _add_trace(fig, japan, "japan_10y", "Japan 10Y", width=2.8)
        _add_trace(fig, japan, "japan_30y", "Japan 30Y", width=2.5)
        _add_trace(fig, japan, "japan_10y_2y_pct", "Japan 10Y−2Y (R1)",
                   width=2.0, dash="dot", yaxis="y2", suffix=" pp")
        _add_trace(fig, japan, "japan_30y_10y_pct", "Japan 30Y−10Y (R1)",
                   width=2.0, dash="dash", yaxis="y2", suffix=" pp")
        _add_trace(fig, index, "close", "Nikkei 225 (R2)", width=2.5, yaxis="y3", suffix=" pts")
        _add_trace(fig, yen, "usd_jpy_close", "USD/JPY (R3)", width=2.5,
                   dash="dash", yaxis="y4", suffix=" JPY per USD")
    expected = ("Japan 2Y", "Japan 10Y", "Japan 30Y", "Japan 10Y−2Y (R1)",
                "Japan 30Y−10Y (R1)", "Nikkei 225 (R2)")
    if yen_index is not None:
        expected += ("USD/JPY (R3)",)
    fig = _finish_rates_figure(fig, date_range, latest,
                              expected, nikkei_axis=True, yen_axis=yen_index is not None)
    fig.update_layout(yaxis2_title="10Y−2Y / 30Y−10Y spread (pp)")
    return fig


def _finish_rates_figure(fig, date_range, latest, expected, nikkei_axis=False, yen_axis=False):
    missing = [name for name in expected if not any(t.name == name for t in fig.data)]
    if missing:
        fig.update_layout(meta={"missing_series": missing})
    fig.update_layout(
        height=470,
        template="plotly_white",
        hovermode="x unified",
        dragmode=False,
        margin=dict(l=64, r=76, t=74, b=36, pad=2),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.09,
            xanchor="left",
            x=0.0,
            font=dict(size=10),
            bgcolor="rgba(255,255,255,0)",
        ),
        yaxis=dict(
            title="Yield (%)",
            showgrid=True,
            gridcolor="#e5e7eb",
            griddash="dot",
            zeroline=False,
            fixedrange=True,
            tickformat=".2f",
        ),
        yaxis2=dict(
            title="10Y−2Y spread (pp)",
            overlaying="y",
            side="right",
            showgrid=False,
            fixedrange=True,
            tickformat=".2f",
        ),
        paper_bgcolor="white",
        plot_bgcolor="white",
    )

    if nikkei_axis:
        fig.update_layout(
            margin=dict(l=64, r=126, t=74, b=36, pad=2),
            xaxis=dict(domain=[0.0, 0.9]),
            yaxis2=dict(anchor="free", position=0.92),
            yaxis3=dict(title="Nikkei 225 (pts)", overlaying="y", side="right",
                        anchor="free", position=0.995, showgrid=False, fixedrange=True,
                        tickformat=",.0f"),
        )
    if yen_axis:
        fig.update_layout(
            margin=dict(l=64, r=170, t=74, b=36, pad=2),
            xaxis=dict(domain=[0.0, 0.82]),
            yaxis2=dict(anchor="free", position=0.84),
            yaxis3=dict(position=0.915),
            yaxis4=dict(title="USD/JPY (JPY per USD)", overlaying="y", side="right",
                        anchor="free", position=0.995, showgrid=False, fixedrange=True,
                        tickformat=".2f"),
        )
    if latest is None:
        fig.add_annotation(text="数据暂不可用", x=0.5, y=0.5,
                           xref="paper", yref="paper", showarrow=False)
        return fig

    # Apply the selected viewport last so no later layout update can widen it.
    return apply_time_axis(fig, date_range, latest=latest)

