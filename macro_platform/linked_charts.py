"""ECharts component with client-side legend/axis visibility linkage.

Streamlit's native JSON-only chart cannot register legend event handlers.
Serve the pinned Apache ECharts module from this app, with no CDN dependency.
"""
from pathlib import Path

import streamlit.components.v2 as components


GUIDE_SYNC_VERSION = 2
RENDER_VERSION = 4
COMPONENT_NAME = "macro_linked_chart_v4"


def _component():
    # Re-register the identical definition for the current Streamlit runtime.
    # A process-level cached callable can outlive its registry after restart.
    frontend = Path(__file__).with_name("frontend")
    return components.component(
        COMPONENT_NAME,
        html='<div class="macro-chart-shell"><div class="macro-chart-header"><div class="macro-chart-periods" data-testid="macroPeriodControls" role="group" aria-label="时间范围">'
             + ''.join(f'<button type="button" data-period="{period}" disabled>{period}</button>' for period in ('5Y','1Y','6M','3M','1M'))
             + '</div><div class="macro-chart-tools"><button type="button" class="macro-chart-lock" '
             'aria-label="锁定最新日期" title="锁定最新日期（默认关闭）" aria-pressed="false">锁定最新日期</button>'
             '<button type="button" aria-label="Download as PNG" title="下载图片">↓</button>'
             '<button type="button" aria-label="Fullscreen" title="全屏">⛶</button>'
             '<button type="button" class="macro-chart-series-toggle" disabled>隐藏全部参数</button>'
             '</div></div><div data-testid="macroEChartsChart" '
             'aria-busy="true" style="height:465px;width:100%;min-width:0"></div>'
             '<p role="alert" class="macro-chart-error" hidden></p></div>',
        # A newline keeps attribute selectors from being mistaken for file globs.
        css='.macro-chart-shell{position:relative;width:100%;min-width:0}\n'
            '.macro-chart-header{display:flex;flex-wrap:wrap;align-items:center;'
            'justify-content:space-between;gap:6px;padding-bottom:8px}'
            '.macro-chart-periods{display:flex;gap:0}'
            '.macro-chart-periods button{background:#fff;border:1px solid #d1d5db;color:#334155;'
            'font-family:inherit;font-size:.80rem;font-weight:400;line-height:1.25;'
            'min-height:0;min-width:0;height:auto;padding:3px 10px;cursor:pointer}'
            '.macro-chart-periods button[aria-pressed=true]{color:#ef4444;background:#fff1f2;border-color:#ef4444}'
            '.macro-chart-time{font-size:11px;color:#64748b;text-align:right;margin:3px 0 0}'
            '.macro-chart-tools{display:flex;align-items:center;flex-wrap:wrap;gap:4px}'
            '.macro-chart-tools button{border:0;background:#fff;color:#64748b;'
            'cursor:pointer;font-size:15px;padding:0 5px}'
            '.macro-chart-tools .macro-chart-lock,.macro-chart-tools .macro-chart-series-toggle{'
            'font-size:12px;border:1px solid #cbd5e1;'
            'border-radius:4px;padding:3px 8px;margin-right:4px;white-space:nowrap}'
            '.macro-chart-tools .macro-chart-lock[aria-pressed=true]{background:#e0f2fe;'
            'color:#075985;border-color:#0284c7}'
            '.macro-chart-shell:fullscreen{background:#fff;width:100vw;height:100vh}'
            '.macro-chart-error{color:#b91c1c;font-size:12px}',
        js=(frontend / "linked_charts.js").read_text(encoding="utf-8"),
        isolate_styles=False,
    )


def render_echarts_chart(option, *, height=465, width="stretch", key=None, theme=None):
    # Keep component identity stable across periods. The requested period
    # travels as data so the existing canvas can apply its new X window.
    logical_key, _, schema = str(key or "").partition("_schema_")
    parts = logical_key.rsplit("_", 1)
    legend_key = parts[0] if len(parts) == 2 and parts[1] in {"5Y", "1Y", "6M", "3M", "1M"} else logical_key
    if schema:
        legend_key += "_schema_" + schema
    price_series = [series for series in option.get("series", []) if any(
        str(line.get("name", "")).endswith(" · 最高收盘")
        for line in (series.get("markLine") or {}).get("data", []))]
    footer_height = 16 + 20 * len(price_series) if price_series else 0
    component_height = height + footer_height
    from macro_platform.parameter_guide import compact_parameter_labels, readable_chart_option
    import streamlit as st
    from macro_platform.guide_sync import save_guides

    chart_key = legend_key.partition("_schema_")[0]
    period_options = ("6M", "3M", "1M") if chart_key.startswith("us_risk_score_chart_") else ("5Y", "1Y", "6M", "3M", "1M")

    result_key = "_guide_result_" + legend_key

    def handle_save():
        state = st.session_state.get(legend_key)
        event = state.get("save_guides") if isinstance(state, dict) else getattr(state, "save_guides", None)
        if isinstance(event, dict) and event.get("id"):
            result = save_guides(st.session_state, chart_key, event)
            st.session_state[result_key] = dict(result, id=event["id"])

    return _component()(data={"guide_sync": True,
                              "guide_result": st.session_state.get(result_key),
                              "option": readable_chart_option(option), "height": component_height,
                              "parameter_labels": compact_parameter_labels(option),
                              "price_footer_height": footer_height,
                              "period": parts[1] if len(parts) == 2 else None,
                              "period_options": list(period_options),
                              "legend_state_key": legend_key},
                        on_save_guides_change=handle_save,
                        key=legend_key or key, height="content", width=width)
