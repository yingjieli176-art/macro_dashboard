"""Risk assessment above Chart 1, using actual dated repository observations.

The score is a transparent heuristic (not a calibrated crash probability).
A relative rank over one calendar month supplements fixed risk-band anchors.
No price interpolation, future data, guessed positioning or fictitious dates.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import json
import math
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1] / "data_snapshots"
MODEL_VERSION = "risk-score-v1"
GROUPS = (
    ("宏观利率", 25), ("信用市场", 25), ("二阶期权", 15),
    ("做市商对冲", 15), ("一阶情绪", 10), ("股市价格与宽度", 10),
)
ANCHOR_SCORES = (1, 20, 40, 60, 80, 100)
MIN_TOTAL_COVERAGE = 0.80
MIN_GROUP_COVERAGE = 0.60


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    group: int
    unit: str
    weight: float  # share inside dimension; 0 = reference only
    anchors: tuple = ()  # ordered from lowest to highest risk
    max_age: int = 4  # calendar days, covers normal weekends/publication delay
    source: str = ""
    note: str = ""


# Absolute reference bands are intentionally fixed to prevent a calm month from
# automatically manufacturing a crisis at its local maximum. These thresholds
# are analytical assumptions, not empirically backtested signals.
METRICS = (
    Metric("move", "MOVE", 0, "点", 20, (45,60,75,90,115,160), source="ICE / Yahoo ^MOVE"),
    Metric("move_vix", "MOVE/VIX", 0, "倍", 10, (1.5,2.5,3.5,4.5,6,8), source="MOVE + VIX（同日）", note="利率与股票波动率相对背离"),
    Metric("us10", "美债10Y", 0, "%", 20, (2,3,4,4.75,5.25,6), source="美国财政部 / FRED DGS10"),
    Metric("real10", "美债10Y实际利率", 0, "%", 15, (0,0.75,1.5,2.25,3,4), source="美国财政部 / FRED DFII10"),
    Metric("jp10", "日债10Y", 0, "%", 20, (0.25,0.75,1.5,2.25,3,4), source="日本财务省"),
    Metric("jp10_chg", "日债10Y近5观测日变化", 0, "bp", 10, (-30,-10,0,10,25,50), source="日本财务省", note="近5个实际观测日的收益率变化"),
    Metric("jpyiv", "USDJPY 1M ATM IV", 0, "%", 5, (3,5,7,10,15,25), source="MINKABU（东京报价）"),
    Metric("us2", "美债2Y", 0, "%", 0, source="美国财政部 / FRED DGS2"),
    Metric("curve", "美债10Y−2Y", 0, "bp", 0, source="美国财政部（同日）", note="曲线风险非单调，参考"),
    Metric("jp30", "日债30Y", 0, "%", 0, source="日本财务省"),
    Metric("effr", "有效联邦基金利率", 0, "%", 0, source="纽约联储 / FRED EFFR"),
    Metric("hy_oas", "高收益债 OAS", 1, "bp", 15, (200,275,350,450,650,1000), source="ICE / FRED BAMLH0A0HYM2"),
    Metric("ig_oas", "投资级债 OAS", 1, "bp", 10, (45,65,90,120,180,300), source="ICE / FRED BAMLC0A0CM"),
    Metric("cdx_hy", "CDX HY 5Y", 1, "bp", 15, (180,250,330,450,650,1000), source="irates.today（利差口径）"),
    Metric("cdx_ig", "CDX IG 5Y", 1, "bp", 10, (30,45,60,80,120,200), source="irates.today"),
    Metric("nvda", "NVIDIA 5Y CDS", 1, "bp", 10, (25,50,85,130,200,350), 10, "公开SEC SBS成交中位数"),
    Metric("orcl", "Oracle 5Y CDS", 1, "bp", 12, (35,70,120,220,350,600), 10, "公开SEC SBS成交中位数"),
    Metric("crwv", "CoreWeave 5Y CDS（推算）", 1, "bp", 13, (100,250,450,700,1000,1600), 10, "公开SEC SBS upfront推算", "非实时收盘报价"),
    Metric("avgo", "Broadcom 5Y CDS", 1, "bp", 8, (25,55,85,130,210,350), 10, "公开SEC SBS成交中位数"),
    Metric("amd", "AMD 5Y CDS", 1, "bp", 7, (30,60,90,140,220,350), 10, "公开SEC SBS成交中位数"),
    Metric("msft", "Microsoft 5Y CDS", 1, "bp", 0, max_age=10, source="公开SEC SBS成交中位数"),
    Metric("goog", "Alphabet 5Y CDS", 1, "bp", 0, max_age=10, source="公开SEC SBS成交中位数"),
    Metric("amzn", "Amazon 5Y CDS", 1, "bp", 0, max_age=10, source="公开SEC SBS成交中位数"),
    Metric("gpu", "GPU租价", 1, "USD/h", 0, source="暂无连续同口径源", note="不计分"),
    Metric("skew", "SKEW", 2, "点", 20, (105,120,135,150,165,180), source="Cboe（原始值）", note="相对尾部定价，非绝对崩盘概率"),
    Metric("vvix", "VVIX", 2, "点", 30, (60,80,95,110,135,170), source="Cboe"),
    Metric("vix3m_ratio", "VIX/VIX3M", 2, "倍", 25, (.65,.80,.90,1,1.12,1.35), source="Cboe（同日）"),
    Metric("vix9_ratio", "VIX9D/VIX", 2, "倍", 10, (.65,.80,.90,1,1.15,1.4), source="Cboe（同日）"),
    Metric("put10", "SPX 30D 10Δ Put绝对IV", 2, "%", 15, (10,17,23,30,45,70), source="Options Skew Analytics（曲面插值）", max_age=4),
    Metric("put10atm", "10Δ Put IV−ATM IV", 2, "百分点", 0, source="Options Skew Analytics（同日）"),
    Metric("gex", "SPX GEX（模型）", 3, "十亿美元", 50, (15,9,4,0,-4,-12), source="SqueezeMetrics", note="正Gamma有潜在缓冲作用；非真实净持仓"),
    Metric("cor1", "COR1M", 3, "点", 20, (0,8,16,25,40,65), source="Cboe"),
    Metric("cor3", "COR3M", 3, "点", 15, (0,8,16,25,40,65), source="Cboe"),
    Metric("vxn_vix", "VXN−VIX", 3, "点", 15, (0,2,4,7,12,20), source="Cboe（同日）"),
    Metric("vixeq_vix", "VIXEQ/VIX", 3, "倍", 0, source="Cboe（同日）", note="离散度非单调风险，仅参考"),
    Metric("dspx", "DSPX", 3, "点", 0, source="Cboe"),
    Metric("vanna", "Vanna净敞口", 3, "", 0, source="无可靠净敞口源", note="不计分"),
    Metric("vix", "VIX", 4, "点", 60, (9,13,18,24,35,55), source="Cboe / FRED同指数"),
    Metric("equity_pcr", "Equity Put/Call", 4, "倍", 20, (.35,.50,.65,.85,1.1,1.5), source="Cboe成交量", note="仅度量恐慌方向，不推断交易净流"),
    Metric("total_pcr", "Total Put/Call", 4, "倍", 20, (.5,.7,.85,1.05,1.3,1.7), source="Cboe成交量"),
    Metric("spx_pcr", "SPX+SPXW Put/Call", 4, "倍", 0, source="Cboe / OCC成交量核对"),
    Metric("margin", "融资余额", 4, "", 0, source="FINRA（月度；未接入连续源）"),
    Metric("spx_dd", "SPX距252观测日高点回撤", 5, "%", 35, (0,2,5,10,20,35), source="SPX实际收盘"),
    Metric("ndx_dd", "纳指100距252观测日高点回撤", 5, "%", 30, (0,2,5,10,20,35), source="NASDAQ100实际收盘 / FRED"),
    Metric("breadth", "近5观测日RSP−SPX收益差", 5, "百分点", 35, (4,2,0,-2,-5,-9), source="RSP/SPX同日收盘", note="等权ETF宽度代理，非上涨家数"),
    Metric("es_short", "ES杠杆基金空头", 5, "张", 0, max_age=10, source="CFTC", note="总空头不是净仓位"),
    Metric("nq_short", "NQ杠杆基金空头", 5, "张", 0, max_age=10, source="CFTC", note="总空头不是净仓位"),
    Metric("nvda_stock", "NVDA股价", 5, "", 0, source="暂无连续同口径快照"),
    Metric("sox", "SOX指数", 5, "", 0, source="暂无连续同口径快照"),
)


def level(score):
    if score is None:
        return None
    return 1 if score <= 20 else 2 if score <= 40 else 3 if score <= 60 else 4 if score < 80 else 5


def rounded(score):
    return int(math.floor(score + .5)) if score is not None else None


def absolute_score(value, anchors):
    """Piecewise linear interpolation on risk-ordered bands, in either direction."""
    if len(anchors) != len(ANCHOR_SCORES) or len(set(anchors)) != len(ANCHOR_SCORES):
        raise ValueError("Six absolute score thresholds required")
    pairs = sorted(zip(anchors, ANCHOR_SCORES))
    if value <= pairs[0][0]:
        return float(pairs[0][1])
    if value >= pairs[-1][0]:
        return float(pairs[-1][1])
    for (x0, y0), (x1, y1) in zip(pairs, pairs[1:]):
        if x0 <= value <= x1:
            return y0 + (y1-y0)*(value-x0)/(x1-x0)
    raise AssertionError("unreachable")


def _series(rows, field=None, dayfield="observation_date"):
    """Admission of actual dated numeric values only, never fill blanks."""
    out = {}
    for row in rows or ():
        try:
            raw_day, raw_value = (row[dayfield], row[field]) if field else row[:2]
            stamp = date.fromisoformat(str(raw_day)[:10])
            if isinstance(raw_value, bool):
                continue
            value = float(raw_value)
            if math.isfinite(value):
                out[stamp] = value
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            continue
    return dict(sorted(out.items()))


def _combine(a, b, op):
    out = {}
    for day in sorted(a.keys() & b.keys()):
        try:
            value = op(a[day], b[day])
            if math.isfinite(value):
                out[day] = value
        except (ValueError, ZeroDivisionError):
            continue
    return out


def _change(a, n=5, percent=False):
    rows = sorted(a.items())
    out = {}
    for i in range(n, len(rows)):
        day, value = rows[i]
        old_day, old = rows[i-n]
        if (day-old_day).days > 12:
            continue
        if percent and old > 0:
            out[day] = (value/old-1)*100
        elif not percent:
            out[day] = (value-old)*100
    return out


def _drawdown(a):
    rows = [(d,v) for d,v in sorted(a.items()) if v > 0]
    out = {}
    for i in range(251, len(rows)):
        day, close = rows[i]
        high = max(v for _,v in rows[i-251:i+1])
        out[day] = (1-close/high)*100
    return out


def load_series(root=ROOT, credit_frames=None, fred_root=None):
    """Read the same snapshots as the existing charts; optional live FRED frames."""
    root = Path(root)
    fred_root = Path(fred_root) if fred_root else root / "fred_cache"
    cache = {}
    def read(path):
        path = Path(path)
        if path not in cache:
            try:
                obj = json.loads(path.read_text(encoding="utf-8"))
                cache[path] = obj if isinstance(obj, dict) else {}
            except (OSError, ValueError, TypeError):
                cache[path] = {}
        return cache[path]
    def records(name, field="close", scale=1, dayfield="observation_date"):
        return {d:v*scale for d,v in _series(read(root/f"{name}.json").get("records"), field, dayfield).items()}
    def fred(sid, scale=1):
        blob = read(fred_root/f"{sid}.json")
        data = _series(blob.get("records"), "value", "date") if blob.get("series_id") == sid else {}
        frame = (credit_frames or {}).get(sid)
        if frame is not None and not frame.empty and "observation_date" in frame:
            value_col = sid if sid in frame else "oas_pct" if "oas_pct" in frame else None
            if value_col:
                live = _series(frame[["observation_date", value_col]].itertuples(index=False, name=None))
                if live and (not data or max(live) >= max(data)):
                    data.update(live)
        return {d:v*scale for d,v in sorted(data.items())}
    def nested(name, key, field, dayfield="observation_date"):
        s = read(root/f"{name}.json").get("series",{}).get(key,{})
        return _series(s.get("records") if isinstance(s,dict) else s, field, dayfield)
    data = {
        "move": records("move_daily"), "vix": fred("VIXCLS"), "vix3m": fred("VXVCLS"),
        "vix9": records("vix9d_daily"), "vxn": fred("VXNCLS"), "vixeq": records("vixeq_daily"),
        "us10": fred("DGS10"), "us2": fred("DGS2"), "real10": fred("DFII10"), "effr": fred("EFFR"),
        "jp10": records("japan_gov_yields","japan_10y"), "jp30": records("japan_gov_yields","japan_30y"),
        "jpyiv": records("usdjpy_1m_minkabu","value"), "hy_oas": fred("BAMLH0A0HYM2",100),
        "ig_oas": fred("BAMLC0A0CM",100), "skew": records("skew_daily"), "vvix": records("vvix_daily"),
        "put10": records("spx_tail_iv_daily","put10_iv"), "put10atm": records("spx_tail_iv_daily","put10_atm"),
        "gex": records("spx_gex_daily","gex_usd",1e-9), "cor1": records("cor1m_daily"), "cor3": records("cor3m_daily"),
        "dspx": records("dspx_daily"), "equity_pcr": records("spx_put_call_daily","EQUITY_PCR"),
        "total_pcr": records("spx_put_call_daily","TOTAL_PCR"), "spx_pcr": records("spx_put_call_daily","ratio"),
        "es_short": nested("us_index_cot_weekly","ES","short"), "nq_short": nested("us_index_cot_weekly","NQ","short"),
    }
    for key, sid in (("cdx_hy","cdx_hy5"),("cdx_ig","cdx_ig5")):
        data[key] = _series(read(root/"cdx_credit_daily.json").get("series",{}).get(sid))
    for key,sid in (("nvda","nvidia"),("orcl","oracle"),("crwv","coreweave"),("avgo","broadcom"),("amd","amd"),
                    ("msft","microsoft"),("goog","alphabet"),("amzn","amazon")):
        data[key] = nested("ai_cds_daily","sn_"+sid,"spread_bps")
    # Suppress an equity/options holiday bar from any lagging vendor. Other
    # calendars (JGB/FX, Treasuries and credit) remain independent.
    from macro_platform.market_history import us_regular_closed
    from functools import lru_cache
    closed = lru_cache(maxsize=None)(us_regular_closed)
    for key in ("vix","vix3m","vix9","vxn","vixeq","skew","vvix","put10","put10atm",
                "gex","cor1","cor3","dspx","equity_pcr","total_pcr","spx_pcr"):
        data[key] = {d:v for d,v in data[key].items() if not closed(d)}
    spx = {d:v for d,v in nested("us_equity_daily","SPX","close","date").items() if not closed(d)}
    rsp = {d:v for d,v in nested("us_equity_daily","RSP","close","date").items() if not closed(d)}
    ndx = {d:v for d,v in fred("NASDAQ100").items() if not closed(d)}
    data["spx_close"] = spx
    data["spx_dd"] = _drawdown(spx)
    data["ndx_dd"] = _drawdown(ndx)
    # Align the two equity histories BEFORE calculating the same 5-session return.
    shared = spx.keys() & rsp.keys()
    spx_ret = _change({d:spx[d] for d in shared}, percent=True)
    rsp_ret = _change({d:rsp[d] for d in shared}, percent=True)
    data["breadth"] = _combine(rsp_ret,spx_ret,lambda a,b:a-b)
    data["jp10_chg"] = _change(data["jp10"])
    for key,a,b,op in (
        ("move_vix","move","vix",lambda a,b:a/b),
        ("curve","us10","us2",lambda a,b:(a-b)*100),
        ("vix3m_ratio","vix","vix3m",lambda a,b:a/b),
        ("vix9_ratio","vix9","vix",lambda a,b:a/b),
        ("vxn_vix","vxn","vix",lambda a,b:a-b),
        ("vixeq_vix","vixeq","vix",lambda a,b:a/b),
    ):
        data[key] = _combine(data[a],data[b],op)
    return data


def _month_start(asof):
    return (pd.Timestamp(asof) - pd.DateOffset(months=1)).date()


def summarize(data, asof):
    """Latest valid observations and one-calendar-month raw statistics.

    Window statistics are computed from genuine observations, not forward fills.
    Sparse data (<5 actual samples) use only the absolute score when still fresh.
    Historical use of this function does not claim historical publication times.
    """
    start = _month_start(asof)
    rows = []
    for m in METRICS:
        available = [(d,v) for d,v in sorted(data.get(m.key,{}).items()) if d<=asof]
        month = [(d,v) for d,v in available if d>=start]
        values = [v for _,v in month]
        last_day, last = available[-1] if available else (None,None)
        age = (asof-last_day).days if last_day else None
        fresh = age is not None and age <= m.max_age
        base = rank = score = None
        if m.weight and fresh:
            base = absolute_score(last,m.anchors)
            if len(values)>=5:
                # Midrank empirical percentile; direction follows absolute bands.
                signed = 1 if m.anchors[-1]>m.anchors[0] else -1
                target = signed*last
                rank = 100*(sum(signed*v<target for v in values)+.5*sum(signed*v==target for v in values))/len(values)
                score = min(100,max(1,.8*base+.2*rank))
            else:
                score = base
        status = ("无有效数据" if last is None else "过期，不计分" if not fresh else
                  "仅参考" if not m.weight else "仅绝对评分（样本<5）" if rank is None else
                  "当日" if age==0 else f"滞后{age}日（仍有效）")
        rows.append(dict(metric=m,date=last_day,latest=last,count=len(values),
                         mean=sum(values)/len(values) if values else None,
                         low=min(values) if values else None, high=max(values) if values else None,
                         change=last-values[0] if len(values)>=2 else None,
                         base=base,rank=rank,score=score,status=status,age=age))
    groups = []
    numerator = coverage = 0.
    for i,(name,weight) in enumerate(GROUPS):
        assigned = [r for r in rows if r["metric"].group==i and r["metric"].weight]
        total = sum(r["metric"].weight for r in assigned)
        valid = [r for r in assigned if r["score"] is not None]
        present = sum(r["metric"].weight for r in valid)
        cov = present/total
        score = sum(r["score"]*r["metric"].weight for r in valid)/present if present else None
        contribution = score*weight/100 if score is not None and cov>=MIN_GROUP_COVERAGE else None
        groups.append(dict(name=name,weight=weight,score=score if cov>=MIN_GROUP_COVERAGE else None,
                           coverage=cov,contribution=contribution))
        coverage += weight/100*cov
        if contribution is not None:
            numerator += contribution
    complete = coverage>=MIN_TOTAL_COVERAGE and all(g["score"] is not None for g in groups)
    score = min(100,max(1,numerator)) if complete else None
    return dict(asof=asof,start=start,rows=rows,groups=groups,coverage=coverage,score=score,level=level(rounded(score)))


RISK_HISTORY_MONTHS = 6
RISK_PERIODS = ("6M", "3M", "1M")
RISK_LINE_NAMES = ("综合风险评分",) + tuple(name + "评分" for name, _ in GROUPS)


def history_scores(data, asof):
    """Recompute six months of actual-session scores with unchanged rules.

    The one-month lookback remains the scoring window on EACH date, regardless
    of display period. Trim input once to bound retrospective computation.
    A missing score is None, never a synthetic zero or interpolated point.
    """
    start = (pd.Timestamp(asof) - pd.DateOffset(months=RISK_HISTORY_MONTHS)).date()
    earliest = _month_start(start) - timedelta(days=max(m.max_age for m in METRICS))
    trimmed = {key:{day:value for day,value in series.items() if earliest<=day<=asof}
               for key,series in data.items()}
    sessions = [day for day in sorted(trimmed.get("spx_close",{})) if start<=day<=asof]
    rows = []
    for day in sessions:
        result = summarize(trimmed,day)
        rows.append({"date":day,"score":rounded(result["score"]),"level":result["level"],
                     "coverage":result["coverage"],
                     "groups":{g["name"]:rounded(g["score"]) for g in result["groups"]}})
    return rows


def build_history_figure(history):
    """Same Plotly→native ECharts line workflow as every other macro chart."""
    import plotly.graph_objects as go

    colors = ("#243447", "#547a8a", "#9b635d", "#8b7798", "#63846d", "#987e54", "#6c7aab")
    fig = go.Figure()
    dates = [row["date"].isoformat() for row in history]
    has_total = any(row["score"] is not None for row in history)
    for i,name in enumerate(RISK_LINE_NAMES):
        values = [row["score"] if i==0 else row["groups"].get(GROUPS[i-1][0]) for row in history]
        fig.add_trace(go.Scatter(x=dates,y=values,name=name,mode="lines",
                                 connectgaps=False,visible=True if i==0 or (not has_total and any(v is not None for v in values)) else "legendonly",
                                 line=dict(color=colors[i],width=2.8 if i==0 else 1.7),
                                 meta=dict(observation_cadence="daily",session_calendar="us_regular"),
                                 hovertemplate="%{y:.0f} 分<extra>%{fullData.name}</extra>"))
    fig.update_layout(yaxis=dict(title="风险评分（1–100分）"),xaxis=dict(type="date"),
                      meta=dict(risk_score_history=True))
    return fig


def render(st, data, asof, render_chart=None):
    """Independent assessment module; renderer supplied by the dashboard."""

    result = summarize(data, asof)
    score = rounded(result["score"])
    st.markdown('<div class="section-title">美股风险评分 · 历史走势</div>', unsafe_allow_html=True)
    st.markdown(f"**综合风险：{score} / 100 · Level {result['level']}**" if score is not None else
                "**综合风险：暂不评分（有效数据覆盖不足）**")
    st.caption(f"评估基准：{asof} 美股收盘日 · 统计区间：{result['start']} 至 {asof} · 有效权重覆盖 {result['coverage']:.1%} · {MODEL_VERSION}（规则模型，非回测概率）")
    history = history_scores(data, asof)
    if render_chart is not None:
        st.caption("近6个月逐交易日重算 · 1M / 3M / 6M切换仅改变展示时间，不改变评分口径。默认综合评分，点击图例可查看各维度；覆盖不足不计分（断线）。")
        render_chart(build_history_figure(history))
    group_table = [{"维度":g["name"],"权重":f'{g["weight"]}%',"评分":rounded(g["score"]),
                    "加权得分":round(g["contribution"],2) if g["contribution"] is not None else None,
                    "有效权重覆盖":f'{g["coverage"]:.1%}'} for g in result["groups"]]
    st.dataframe(pd.DataFrame(group_table),hide_index=True,width="stretch")
    def val(x):
        return round(x,2) if x is not None else None
    details = []
    for r in result["rows"]:
        m = r["metric"]
        details.append({"维度":GROUPS[m.group][0],"指标":m.label,"单位":m.unit,"最新观测日":r["date"].isoformat() if r["date"] else "—",
                        "最新":val(r["latest"]),"月内均值":val(r["mean"]),"月内最低":val(r["low"]),"月内最高":val(r["high"]),
                        "月内变化":val(r["change"]),"观测数":r["count"],"维度内权重":f"{m.weight:g}%" if m.weight else "参考",
                        "绝对分":rounded(r["base"]),"月内风险分位":val(r["rank"]),"评分":rounded(r["score"]),
                        "状态":r["status"],"来源":m.source,
                        "评分阈值（1/20/40/60/80/100）":" / ".join(f"{a:g}" for a in m.anchors) if m.anchors else "—","说明":m.note})
    columns = ["维度","指标","最新观测日","最新","单位","评分","状态","月内均值","月内最低","月内最高","月内变化","观测数","维度内权重"]
    with st.expander("最近一个月指标统计与评分依据"):
        st.dataframe(pd.DataFrame(details)[columns],hide_index=True,width="stretch",height=560)
    with st.expander("最近一个月逐交易日评分与口径"):
        daily = [{"交易日":row["date"].isoformat(), "总分":row["score"], "等级":row["level"],
                  "覆盖率":f'{row["coverage"]:.1%}', **row["groups"]}
                 for row in reversed(history) if row["date"]>=result["start"]]
        st.dataframe(pd.DataFrame(daily),hide_index=True,width="stretch")
        st.caption("逐日分数按截至该交易日的实际观测重算；无历史发布时间档案，不代表当时实时可知。没有为缺失日伪造价格。")
        st.caption("评分=80%固定风险阈值线性插值+20%最近一月风险方向经验分位（少于5笔只使用绝对评分）。各维度按有效指标剩余权重归一；总覆盖低于80%或任一维度有效权重低于60%不发布总分。过期观测仅展示并剔除；一般允许4日、稀疏CDS/CFTC允许10日。月内变化是末次与月内首笔观测差。阈值为可审查的分析假设，未经回测；参考项不计分。")
        st.dataframe(pd.DataFrame(details)[["指标","维度内权重","绝对分","月内风险分位","评分",
                                                "评分阈值（1/20/40/60/80/100）","来源","说明"]],
                     hide_index=True,width="stretch")
        st.caption("等级：1–20 = Level 1；21–40 = Level 2；41–60 = Level 3；61–79 = Level 4；80–100 = Level 5。按四舍五入后的整数评分确定等级。")
