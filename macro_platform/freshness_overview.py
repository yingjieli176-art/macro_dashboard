"""One inventory for all plotted charts, including derived series."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pandas as pd
from macro_platform.dashboard_layout import (
    CHART_NUMBERING, DISPLAY_US_INDEX_COT_25_ORDER, DISPLAY_US_CROSSASSET_24_ORDER, DISPLAY_US_CROSSASSET_23_ORDER, DISPLAY_US_CREDIT_JP_CORRIDOR_CN_21_ORDER,
    DISPLAY_US_JP_CN_20_ORDER, MACRO_DISPLAY_NUMBER, PREVIOUS_DISPLAY_ORDER, legacy_chart_numbers,
)

SHOW_SOURCE_ENDPOINT = True
SOURCE_REPORT = Path(__file__).resolve().parents[1] / "data_snapshots/all_source_freshness.json"


def figure_rows(figures, now=None):
    try:
        from macro_platform.echarts_axes import option_observation_health
    except ImportError:
        option_observation_health = None
    rows = []
    for number in range(1, max(len(MACRO_DISPLAY_NUMBER), max(figures, default=0)) + 1):
        figure = figures.get(number)
        if figure is None or not getattr(figure, "data", None):
            rows.append({"图表": number, "指标": "整图", "实际观测日": "缺失", "频率": "—", "状态": "待恢复"})
            continue
        for trace in figure.data:
            if str(trace.name) in {"Strong-side CU 7.75", "Linked Rate Center 7.80", "Weak-side CU 7.85"}:
                # Convertibility guide levels are annotations, not dated
                # source observations. Keep the inventory equal to the chart.
                continue
            dates = []
            xs, ys = getattr(trace, "x", None), getattr(trace, "y", None)
            for day, value in zip(xs if xs is not None else [], ys if ys is not None else []):
                try:
                    when = pd.Timestamp(day)
                    if pd.notna(when) and math.isfinite(float(value)):
                        dates.append(when)
                except (ValueError, TypeError, OverflowError):
                    continue
            if not dates:
                rows.append({"图表": number, "指标": trace.name, "实际观测日": "缺失", "频率": "—", "状态": "待恢复"})
                continue
            last = max(dates)
            monthly = number == MACRO_DISPLAY_NUMBER[6] or (number == MACRO_DISPLAY_NUMBER[5] and any(s in trace.name for s in ("M2 ", "M3 ", "Monetary Base")))
            weekly = any(name in trace.name for name in ("Reserve Balances", "Weekly fallback", "CFTC JPY", "TC（", "RC（"))
            cadence = "monthly" if monthly else "weekly" if weekly else "daily"
            metadata = trace.meta if isinstance(trace.meta, dict) else {}
            if metadata.get('observation_cadence') in ('daily', 'weekly', 'monthly'):
                cadence = metadata['observation_cadence']
            item = {"name": trace.name, "data": [[last.isoformat(), 1]], "observation_cadence": cadence}
            for key in ('publication_schedule', 'publication_month'):
                if key in metadata:
                    item[key] = metadata[key]
            health = option_observation_health({"series": [item]}, now=now) if option_observation_health else {}
            status = ("时效适配器暂不可用" if not health else
                      "超出频率窗口" if health["stale_names"] else "在频率窗口内")
            if health.get("future_names"):
                status = "日期异常"
            rows.append({"图表": number, "指标": trace.name, "实际观测日": last.strftime("%Y-%m-%d"),
                         "频率": health.get("cadence_by_name", {}).get(trace.name, {"monthly": "月频", "weekly": "周频", "daily": "日频"}[cadence]), "状态": status})
    return rows


def _local_time(value):
    try:
        when = pd.Timestamp(value)
        if when.tzinfo is None:
            when = when.tz_localize("UTC")
        return when.tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M:%S GMT+8")
    except (ValueError, TypeError):
        return str(value or "未取得")


def source_rows(path=SOURCE_REPORT):
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return None, []
    if report.get("chart_numbering") == "display_us_index_cot_25":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[DISPLAY_US_INDEX_COT_25_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") == "display_us_crossasset_vol_two_credit_jp_holdings_cn_24":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[DISPLAY_US_CROSSASSET_24_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") == "display_us_crossasset_vol_credit_jp_holdings_cn_23":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[DISPLAY_US_CROSSASSET_23_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") == "display_us_credit_jp_corridor_cn_21":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[DISPLAY_US_CREDIT_JP_CORRIDOR_CN_21_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") == "display_us_credit_jp_cn_20":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[PREVIOUS_DISPLAY_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") in {"display_us_jp_cn_18", "display_us_jp_cn_19"}:
        report["sources"] = [dict(row, charts=([DISPLAY_US_JP_CN_20_ORDER.index("copper_tcrc") + 1]
                             if row["id"] in {"tc_usd_dmt", "rc_cents_lb"} else
                             [number + (number >= 18) for number in row["charts"]]))
                             for row in report.get("sources", [])]
        report["chart_numbering"] = "display_us_jp_cn_20"
    if report.get("chart_numbering") == "display_us_jp_cn_20":
        report["sources"] = [dict(row, charts=sorted(
            MACRO_DISPLAY_NUMBER[DISPLAY_US_JP_CN_20_ORDER[number - 1]] for number in row["charts"]
        )) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    if report.get("chart_numbering") in {"display_17", "display_18"}:
        report["sources"] = [dict(row, charts=legacy_chart_numbers(row["charts"])) for row in report.get("sources", [])]
        report["chart_numbering"] = CHART_NUMBERING
    for row in report.get("sources", []):
        if row["id"] in {"SN_ORACLE_CDS_5Y", "SN_BROADCOM_CDS_5Y", "SN_COREWEAVE_CDS_5Y"}:
            row["charts"] = [MACRO_DISPLAY_NUMBER["infrastructure_cds"]]
    labels = {"at_source_latest": "与本次源站返回一致",
              "snapshot_verified": "使用最近一次已验快照（实时接口限流）",
              "awaiting_publication": "最新交易日数据待核实",
              "pipeline_lag": "本地落后源站",
              "source_behind_repository": "源站本次导出较旧，保留较新已验数据",
              "live_only": "页面实时构建，核对图表日期", "unverified": "源站尚未核实"}
    return _local_time(report.get("checked_at")), [{"源指标": row["id"], "图表": (",".join(map(str,row["charts"]))
        if report.get("chart_numbering") == CHART_NUMBERING else "待按新图号复核"),
        "本地数据日期": row.get("repository_latest") or "实时构建",
        "数据渠道": row.get("source_url") or "待核实",
        "源站数据日期": row.get("source_latest") or "未取得", "核对结果": labels.get(row["status"],row["status"]),
        "本次核对时间": _local_time(row.get("checked_at")), "说明": row.get("error") or row.get("live_probe_note", "")}
        for row in report.get("sources", [])
        if row.get("id") not in {"NVIDIA_CDS_1Y", "SN_INTEL_CDS_5Y",
                                 "SN_NEBIUS_CDS_5Y", "CDX_IG5_CDS_5Y"}]


_audit_lock = threading.Lock()
_audit_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dashboard-source-audit")
_audit_future = None
_audit_started = 0.0


def _repair_page_snapshots(root, staging, report):
    # Run the same collectors as CI against private copies. Page readers must
    # never see partially written JSON or a collector's intermediate files.
    for directory in ("scripts", "macro_platform", "data_snapshots"):
        shutil.copytree(root / directory, staging / directory, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(root / "data.py", staging / "data.py")
    snapshots = staging / "data_snapshots"
    before = {p.relative_to(snapshots): p.read_bytes() for p in snapshots.rglob("*.json")}
    subprocess.run([sys.executable, str(staging / "scripts/refresh_audited_sources.py"), str(report),
                    "--output", str(staging / "recovery.json")],
                   cwd=staging, check=True, timeout=1800, stdout=subprocess.DEVNULL)
    for path in snapshots.rglob("*.json"):
        name = path.relative_to(snapshots)
        content = path.read_bytes()
        previous = before.get(name)
        if content == previous:
            continue
        target = root / "data_snapshots" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            temp.write(content)
        try:
            # Preserve snapshots updated by a live feed or deployment during recovery.
            if (target.read_bytes() if target.exists() else None) == previous:
                os.replace(temp.name, target)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def _check_all_sources():
    from scripts.refresh_audited_sources import recovery_plan

    root = SOURCE_REPORT.parents[1]
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "source_dates.json"
        probe = [sys.executable, str(root / "scripts/probe_all_sources.py")]
        subprocess.run([*probe, "--output", str(output)],
                       cwd=root, check=True, timeout=1500, stdout=subprocess.DEVNULL)
        plan, _ = recovery_plan(json.loads(output.read_text()))
        if plan:
            _repair_page_snapshots(root, Path(folder), output)
            verified = Path(folder) / "verified.json"
            subprocess.run([*probe, "--retry-from", str(output), "--output", str(verified)],
                           cwd=root, check=True, timeout=1500, stdout=subprocess.DEVNULL)
            output = verified
        checked_at, rows = source_rows(output)
        if not rows:
            raise ValueError("全量核对未返回指标")
        return checked_at, rows


def _current_audit(*, opened=False):
    global _audit_future, _audit_started
    with _audit_lock:
        if _audit_future is None or (_audit_future.done() and (opened or time.monotonic() - _audit_started >= 7200)):
            _audit_future = _audit_pool.submit(_check_all_sources)
            _audit_started = time.monotonic()
        return _audit_future


def _display_source_audit(polling):
    import streamlit as st
    audit = _current_audit()
    if polling and audit.done():
        st.rerun()
    if audit.done():
        try:
            checked_at, rows = audit.result()
            origin = "页面全量核对"
        except Exception:
            st.warning("页面全量源站核对失败，以下显示最近一次后台报告。")
            checked_at, rows = source_rows()
            origin = "后台核对"
    else:
        st.caption("正在核对全部源指标并补取落后数据。完成前显示上次后台报告。")
        checked_at, rows = source_rows()
        origin = "后台核对"
    if not rows:
        st.warning("暂无可显示的源站核对结果。")
        return
    st.caption(f"{origin} · {checked_at} · {len(rows)} 个源指标")
    issues = [r for r in rows if r["核对结果"] != "与本次源站返回一致"]
    if issues:
        st.warning(f"{len(issues)} 个源指标需要单独说明")
        st.dataframe(pd.DataFrame(issues), hide_index=True, width="stretch")
    with st.expander("查看全部源指标核对明细"):
        st.dataframe(pd.DataFrame(rows), hide_index=True, height=330, width="stretch")


def render_freshness_overview(figures, *, quote_rows=None, news=None):
    import streamlit as st
    opened = not st.session_state.get("_source_audit_on_open")
    polling = not _current_audit(opened=opened).done()
    st.session_state["_source_audit_on_open"] = True
    st.fragment(run_every=15 if polling else None)(_display_source_audit)(polling)
    plotted = figure_rows(figures)
    with st.expander(f"数据最新时间 · {max(len(MACRO_DISPLAY_NUMBER), max(figures, default=0))} 张图 / {len(plotted)} 条曲线", expanded=False):
        st.dataframe(pd.DataFrame(plotted)[["图表", "指标", "实际观测日", "频率", "状态"]],
                     hide_index=True, height=380, width="stretch")
        if quote_rows:
            st.markdown("**市场概览与自选报价**")
            st.dataframe(pd.DataFrame(quote_rows), hide_index=True, height=260, width="stretch")
        items = (news or {}).get("items") or []
        times = [str(item["time"]) for item in items if item.get("time")]
        if times:
            st.caption("最新快讯时间：" + times[0])
