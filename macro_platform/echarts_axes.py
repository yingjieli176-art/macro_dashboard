"""Plotly time-series adapter for Streamlit 1.64 native Apache ECharts.

ECharts dataZoom(filterMode='filter') removes observations outside the viewport
from axis extent calculations. yAxis.scale=True disables the zero baseline.
Together this gives native, fully client-side X/Y autoscaling even after an
arbitrary zoom-box selection, without a Streamlit rerun.
Bar axes include zero so column heights retain their magnitude meaning.
"""
from __future__ import annotations

import math
from copy import deepcopy
import unicodedata

import pandas as pd

from macro_platform.chart_axes import RANGE_OFFSETS, _visible_y_ranges, _figure_latest



def _axis_unit(axis, traces):
    """Compact display-only unit from Plotly axis titles and hover values."""
    text = str(getattr(getattr(axis, "title", None), "text", None) or "").lower()
    for trace in traces:
        template = str(getattr(trace, "hovertemplate", None) or "")
        start = template.find("%{y")
        if start != -1:
            end = template.find("}", start)
            if end != -1:
                text += " " + template[end + 1:].split("<extra>", 1)[0].strip().lower()
    if "usd/jpy" in text or "jpy per usd" in text:
        return "USD/JPY"
    if "usd/hkd" in text:
        return "USD/HKD"
    if "hk$ bn" in text:
        return "HK$ bn"
    if "usd/oz" in text:
        return "USD/oz"
    if "usd/dmt" in text:
        return "USD/dmt"
    if "us cents/lb" in text:
        return "US cents/lb"
    if "usd/bbl" in text or "$/bbl" in text:
        return "USD/bbl"
    if "bbl/t" in text:
        return "bbl/t"
    if "usd/t" in text or "$/t" in text:
        return "USD/t"
    if "usd t" in text or text.endswith(" t"):
        return "USD tn"
    if "usd b" in text or text.endswith(" b"):
        return "USD bn"
    if " pp" in text or "(pp)" in text:
        return "pp"
    if "%" in text:
        return "%"
    if " pts" in text or "index" in text:
        return "pts"
    if " hkd" in text:
        return "HKD"
    if " usd" in text:
        return "USD"
    if " x" in text:
        return "×"
    return ""


def _axis_readable_title(source_axis, index, traces):
    title = str(getattr(getattr(source_axis, "title", None), "text", None) or "").strip()
    unit = _axis_unit(source_axis, traces)
    if index == 0:
        if title and len(title) <= 25:
            return title
        return "Left · " + (unit or "value")
    return f"R{index} · {unit or 'value'}"


def _price_reference_annotations(option, fig):
    """Price guides attach to real series; initial highs match the selected period."""
    references = (fig.layout.meta or {}).get("price_reference_lines", [])
    zoom = (option.get("dataZoom") or [{}])[0]
    lower = pd.Timestamp(zoom["startValue"]) if zoom.get("startValue") is not None else None
    upper = pd.Timestamp(zoom["endValue"]) if zoom.get("endValue") is not None else None
    for series in option["series"]:
        items = []
        for ref in references:
            if ref["series"] != series["name"]:
                continue
            high = ref["kind"] == "最高收盘"
            value, label = ref["value"], ref["label"]
            if high:
                visible = [(pd.Timestamp(day), price) for day, price in series["data"]
                           if price is not None and math.isfinite(price)
                           and (lower is None or pd.Timestamp(day) >= lower)
                           and (upper is None or pd.Timestamp(day) <= upper)]
                if not visible:
                    continue
                date, value = max(visible, key=lambda point: point[1])
                label = f'{ref["short"]} 高 {value:,.2f}\n{date:%Y-%m-%d}'
            side = ref.get("side", "start")
            items.append({"name": series["name"] + " · " + ref["kind"], "yAxis": value,
                          "lineStyle": {"color": ref["color"], "width": 1.2,
                                        "type": "dotted" if high else "dashed"},
                          "label": {"show": True, "formatter": label,
                                    "position": f'inside{side.title()}{"Top" if high else "Bottom"}',
                                    "fontSize": 10, "color": ref["color"],
                                    "backgroundColor": "rgba(255,255,255,0.85)", "padding": [2, 3]}})
        if items:
            series["markLine"] = {"silent": True, "symbol": ["none", "none"], "data": items}
    return option


def _responsive_chart_layout(option, fig, axis_map):
    """Keep every independent axis; compact only the narrow-container layout.

    Media options contain presentation only, so rotation cannot reset zoom,
    replace observations, or merge axes. The final default restores desktop
    geometry when a phone rotates or a browser window grows again.
    """
    option = _price_reference_annotations(option, fig)
    # Financial observation thresholds follow their own series axis, not the left axis.
    thresholds = {"VIX/VIX3M (R1)": (1.0, "1.00"), "VIX9D/VIX (R1)": (1.0, "1.00"),
                  "VVIX (R3)": (110.0, "110"),
                  "VIX9D/VIX (R4)": (1.0, "1.00"),
                  "Total P/C": (1.0, "1.00"),
                  "P/C Z-score Spread (R2)": (0.0, "0")}
    for series in option["series"]:
        threshold = thresholds.get(series["name"])
        if threshold is None:
            continue
        value, label = threshold
        mark = series.setdefault("markLine", {"silent": True, "symbol": ["none", "none"], "data": []})
        mark["data"].append({"name": "Observation threshold " + label, "yAxis": value,
                             "lineStyle": {"color": "#a8b0ba", "width": 1, "type": "solid"},
                             "label": {"show": True, "formatter": label, "position": "insideEndTop",
                                       "fontSize": 10, "color": "#64748b"}})
    # Keep disabled legend labels and symbols readable on the white canvas.
    inactive_color = "#000000"
    option["legend"].update({"inactiveColor": inactive_color, "inactiveBorderColor": inactive_color})
    option["legend"].setdefault("lineStyle", {})["inactiveColor"] = inactive_color
    explicit_titles = (fig.layout.meta or {}).get("preserve_axis_titles", ())
    compact_titles = []
    for ref, index in sorted(axis_map.items(), key=lambda pair: pair[1]):
        source = getattr(fig.layout, "yaxis" if ref == "y" else "yaxis" + ref[1:], None)
        title = str(getattr(getattr(source, "title", None), "text", None) or "")
        if ref in explicit_titles and title:
            option["yAxis"][index]["name"] = title
            compact = title.replace(" · ", "\n")
            if "\n" not in compact:
                compact = ("L" if index == 0 else f"R{index}") + "\n" + compact
            if (fig.layout.meta or {}).get("yen_combined"):
                unit = _axis_unit(source, [t for t in fig.data if (t.yaxis or "y") == ref])
                compact = ("L" if index == 0 else f"R{index}") + "\n" + (unit or title.rsplit(" · ", 1)[-1])
            compact_titles.append(compact)
            continue
        traces = [trace for trace in fig.data if (getattr(trace, "yaxis", None) or "y") == ref]
        unit = _axis_unit(source, traces)
        if not unit:
            # Preserve compact source units such as kt for copper inventories.
            suffix = title.rsplit(" · ", 1)[-1].strip()
            unit = suffix if suffix and len(suffix) <= 12 else "value"
        label = "L" if index == 0 else f"R{index}"
        compact_titles.append(f"{label}\n{unit}")

    if (fig.layout.meta or {}).get("yen_combined"):
        # Reserve space for the complete multi-row legend on desktop.
        option["grid"]["top"] = 210
    desktop = {key: deepcopy(option[key]) for key in ("legend", "grid", "yAxis", "xAxis")}
    for axis in desktop["yAxis"]:
        axis["nameRotate"] = 90
        axis.setdefault("nameTextStyle", {}).update({"lineHeight": 12, "align": "center"})
        axis["nameTextStyle"].setdefault("fontSize", 12)
        axis.setdefault("axisLabel", {}).setdefault("fontSize", 12)
        axis["axisLabel"].setdefault("margin", 8)
        axis.setdefault("splitNumber", 5)
    if "toolbox" in option:
        desktop["toolbox"] = deepcopy(option["toolbox"])

    media = []
    extra_title_space = 12 * max(0, max((title.count("\n") for title in compact_titles), default=0) - 1)
    # Estimate legend rows conservatively at each band's lower width. Explicit
    # row breaks keep the plain legend complete without a pagination control.
    for maximum, usable, spacing, label_size in (
        (700, 456, 48, 10),
        (480, 336, 44, 10),
        (360, 236, 40, 9),
    ):
        # Seven independent copper axes need narrower numeric columns on a
        # phone. Keep >80px for data at 360px screens without hiding any axis.
        compact_units = len(option["yAxis"]) > 5 and maximum <= 480
        if compact_units:
            # The risk chart's eighth axis must retain a usable phone plot.
            spacing = 28 if len(option["yAxis"]) >= 8 else 30
        names, used, rows = [], 0, 1
        for series in option["series"]:
            name = series["name"]
            if name in names:
                continue
            width = 30 + sum(10 if unicodedata.east_asian_width(char) in "WF" else 6.2 for char in name)
            if used and used + width > usable:
                names.append("\n")
                rows += 1
                used = 0
            names.append(name)
            used += width
        axes = deepcopy(option["yAxis"])
        for index, axis in enumerate(axes):
            label, unit = compact_titles[index].split("\n", 1)
            if compact_units:
                unit = {"USD/t": "$/t", "USD/bbl": "$/bbl", "USD/dmt": "$/dmt",
                        "US cents/lb": "¢/lb"}.get(unit, unit)
            axis.update({
                "show": True,
                "name": f"{label}\n{unit}",
                "nameLocation": "end", "nameRotate": 0, "nameGap": 10,
                "nameTextStyle": {"fontSize": 9, "lineHeight": 12,
                                  "align": "center", "color": "#475569"},
                "offset": max(0, index - 1) * spacing,
                "splitNumber": 3,
                "axisLabel": {"color": "#475569", "fontSize": label_size,
                              "hideOverlap": True, "margin": 4},
            })
        override = {
            "legend": {"type": "plain", "top": 26, "left": 4, "right": 4,
                       "data": names, "itemWidth": 14, "itemHeight": 8,
                       "itemGap": 8, "textStyle": {"fontSize": 10, "lineHeight": 14}},
            "grid": {"left": 42, "right": 38 + max(0, len(axes) - 2) * spacing,
                     "top": 26 + rows * 22 + 40 + extra_title_space, "bottom": 58, "containLabel": False},
            "yAxis": axes,
            "xAxis": {"splitNumber": 3, "axisLabel": {"margin": 8, "fontSize": 9}},
        }
        if "toolbox" in option:
            override["toolbox"] = {"right": 4, "top": 0, "itemSize": 13}
        media.append({"query": {"maxWidth": maximum}, "option": override})
    # Reset every property introduced by a media override, including the
    # legend's explicit row breaks and toolbox icon size.
    desktop["legend"].update({"data": [series["name"] for series in option["series"]],
                              "type": "plain", "left": 4, "right": 4,
                              "itemWidth": 25, "itemHeight": 14,
                              "itemGap": 10})
    desktop["legend"].setdefault("textStyle", {})["lineHeight"] = 14
    desktop["legend"]["textStyle"].setdefault("fontSize", 12)
    desktop["xAxis"].setdefault("axisLabel", {}).setdefault("fontSize", 12)
    desktop["xAxis"]["axisLabel"].setdefault("margin", 8)
    desktop["xAxis"].setdefault("splitNumber", 5)
    if "toolbox" in desktop:
        desktop["toolbox"]["itemSize"] = 15
    media.append({"option": desktop})
    option["media"] = media
    return option



SRF_JPY_BAR_WIDTH = 8


def _trace_geometry(series, trace):
    metadata = getattr(trace, "meta", None)
    if isinstance(metadata, dict) and metadata.get("observation_notes"):
        series["observationNotes"] = metadata["observation_notes"]
    shape = getattr(getattr(trace, "line", None), "shape", None)
    if shape == "hv":
        series["step"] = "end"
    if getattr(trace, "mode", None) == "markers" and getattr(trace.line, "width", None) == 0:
        series.update(type="scatter", symbol="diamond", symbolSize=trace.marker.size,
                      itemStyle={"color": trace.marker.color}, z=5)
        return
    if getattr(trace, "type", "") != "bar":
        return
    marker = getattr(trace, "marker", None)
    opacity = getattr(marker, "opacity", None)
    if opacity is None:
        opacity = getattr(trace, "opacity", None)
    border = getattr(marker, "line", None)
    same_width = str(trace.name).startswith(("SRF 实际用量", "CFTC JPY"))
    width = {"barWidth": SRF_JPY_BAR_WIDTH, "barMinWidth": SRF_JPY_BAR_WIDTH,
             "barMaxWidth": SRF_JPY_BAR_WIDTH} if same_width else {"barMinWidth": 1, "barMaxWidth": 16}
    series.update(type="bar", **width, z=1,
                  itemStyle={"color": getattr(marker, "color", None) or "#8a61c4",
                             "opacity": 0.6 if opacity is None else opacity,
                             "borderColor": getattr(border, "color", None) or "transparent",
                             "borderWidth": getattr(border, "width", None) or 0},
                  markLine={"silent": True, "symbol": ["none", "none"],
                            "label": {"show": False},
                            "lineStyle": {"color": "#94a3b8", "width": 1, "type": "solid"},
                            "data": [{"yAxis": 0}]})


def _closed_session_gap(trace, day):
    # A different series can have genuine observations on a US holiday.
    # Only omit *empty* points for known regular-session series.
    meta = getattr(trace, "meta", None)
    calendar = meta.get("session_calendar") if isinstance(meta, dict) else None
    if calendar is None:
        name = (getattr(trace, "name", None) or "").strip()
        if not name.startswith(("SPX ", "SPX/", "S&P 500", "NASDAQ-100", "RSP ",
                                "VVIX ", "VVIX/", "VIX9D/", "VXN−VIX", "VIXEQ",
                                "COR3M", "DSPX", "SKEW ", "Index P/C", "Equity P/C",
                                "ETP P/C", "Total P/C")):
            return False
    elif calendar != "us_regular":
        return False
    from macro_platform.market_history import us_regular_closed
    return us_regular_closed(day)


def build_safe_echarts_option(fig, date_range="1Y"):
    """Minimal native ECharts rescue path, independent of the rich adapter.

    All valid observations retain their *actual dates* and numerical values;
    unsupported Plotly decorations are omitted. The browser still filters X
    samples before independently auto-fitting each Y axis. Never fabricate
    or interpolate a missing observation in the process.
    """
    date_range = date_range if date_range in RANGE_OFFSETS else "1Y"
    series = []
    hidden_by_default = {}
    # Opt-in stable slots keep explicit R labels valid when a source is absent.
    axis_map = {ref: index for index, ref in enumerate((fig.layout.meta or {}).get("axis_order", []))}
    latest = None
    for trace in fig.data:
        if trace.visible is False or (isinstance(trace.meta, dict) and trace.meta.get("plotly_only")):
            continue
        xs, ys = getattr(trace, "x", None), getattr(trace, "y", None)
        if xs is None or ys is None:
            continue
        ref = getattr(trace, "yaxis", None) or "y"
        points = []
        for x, y in zip(xs, ys):
            try:
                when = pd.Timestamp(x)
                if pd.isna(when):
                    continue
                if when.tzinfo is not None:
                    when = when.tz_localize(None)
            except (TypeError, ValueError, OverflowError):
                continue
            try:
                value = float(y)
                if not math.isfinite(value):
                    value = None
                else:
                    # Display-only rounding avoids e.g. 3.429999999999998
                    # in native ECharts hover panels. Original market
                    # observations stay unchanged in Plotly/source files.
                    value = round(value, 8)
            except (TypeError, ValueError, OverflowError):
                value = None
            # Keep the original date and a null gap even if this source did
            # not report a value. Skipping points shifts sparse chart series
            # and would silently fabricate a continuous line.
            if value is None and _closed_session_gap(trace, when):
                continue
            points.append([when.isoformat(), value])
            if value is not None:
                latest = when if latest is None else max(latest, when)
        if not any(value is not None for _, value in points):
            continue
        if ref not in axis_map:
            axis_map[ref] = len(axis_map)
        series.append({
            "name": str(getattr(trace, "name", None) or "Series"),
            "type": "line",
            "showSymbol": bool((fig.layout.meta or {}).get("show_observation_markers")) or "markers" in str(getattr(trace, "mode", "")),
            "symbolSize": 4,
            "connectNulls": bool(getattr(trace, "connectgaps", False)),
            "data": points,
            "yAxisIndex": axis_map[ref],
            "animation": False,
        })
        if trace.visible == "legendonly":
            hidden_by_default[series[-1]["name"]] = False
        color = getattr(getattr(trace, "line", None), "color", None)
        if isinstance(color, str) and color:
            series[-1]["lineStyle"] = {"color": color}
            series[-1]["itemStyle"] = {"color": color}
        if isinstance(getattr(trace, "meta", None), dict) and trace.meta.get("observation_cadence") in ("daily", "weekly", "monthly"):
            series[-1]["observation_cadence"] = trace.meta["observation_cadence"]
            for key in ('publication_schedule', 'publication_month'):
                if key in trace.meta:
                    series[-1][key] = trace.meta[key]
        _trace_geometry(series[-1], trace)
    if latest is None or not series:
        return None
    axes = []
    for ref, index in axis_map.items():
        source = getattr(fig.layout, "yaxis" if ref == "y" else "yaxis" + ref[1:], None)
        prior = getattr(source, "range", None)
        inverse = False
        if prior is not None and len(prior) == 2:
            try:
                inverse = float(prior[0]) > float(prior[1])
            except (ValueError, TypeError):
                pass
        axes.append({
            "type": "value", "scale": not any(s["type"] == "bar" and s["yAxisIndex"] == index for s in series), "inverse": inverse,
            "position": "left" if index == 0 else "right",
            "offset": max(index - 1, 0) * 55,
            "name": _axis_readable_title(source, index, [
                trace for trace in fig.data
                if (getattr(trace, "yaxis", None) or "y") == ref
            ]),
            "nameLocation": "middle", "nameGap": 42,
            "splitLine": {"show": index == 0},
        })
    window_start = (latest - RANGE_OFFSETS[date_range]).isoformat()
    return _responsive_chart_layout({
        "animation": False,
        "legend": {"type": "plain", "top": 14, "selected": hidden_by_default},
        "grid": {
            "left": 80, "right": 55 + max(0, len(axes)-1)*70,
            "top": 68, "bottom": 72,
        },
        "tooltip": {"trigger": "axis"},
        "xAxis": {
            "type": "time",
            # Plain ECharts string template: no JavaScript functions/objects.
            "axisLabel": {
                "hideOverlap": True,
                "formatter": "{MM}-{dd}" if date_range in ("1M", "3M") else "{yyyy}-{MM}",
            },
        },
        "yAxis": axes,
        "dataZoom": [
            {"type": "inside", "xAxisIndex": 0, "filterMode": "filter",
             "startValue": window_start, "endValue": latest.isoformat()},
            {"type": "slider", "show": True, "height": 22, "bottom": 12,
             "xAxisIndex": 0, "filterMode": "filter",
             "startValue": window_start, "endValue": latest.isoformat()},
        ],
        "series": series,
    }, fig, axis_map)



def build_adaptive_echarts_option(fig, date_range="1Y"):
    """Convert a Plotly chart to a native ECharts time-series option object."""
    date_range = date_range if date_range in RANGE_OFFSETS else "1Y"
    series = []
    hidden_by_default = {}
    y_axis_map = {ref: index for index, ref in enumerate((fig.layout.meta or {}).get("axis_order", []))}
    original_axis_refs = {ref: "yaxis" if ref == "y" else "yaxis" + ref[1:]
                          for ref in y_axis_map}
    latest = None
    # The HKD convertibility guide lines are chart annotations, not
    # observations. Keeping them as data would pin the Y axis near 7.75-7.85.
    reference_names = {
        "Strong-side CU 7.75",
        "Linked Rate Center 7.80",
        "Weak-side CU 7.85",
    }
    reference_lines = []

    for trace in fig.data:
        if trace.visible is False or (isinstance(trace.meta, dict) and trace.meta.get("plotly_only")):
            continue
        xs, ys = getattr(trace, "x", None), getattr(trace, "y", None)
        if xs is None or ys is None:
            continue
        axis_ref = getattr(trace, "yaxis", None) or "y"
        if axis_ref not in y_axis_map:
            y_axis_map[axis_ref] = len(y_axis_map)
            original_axis_refs[axis_ref] = (
                "yaxis" if axis_ref == "y" else "yaxis" + axis_ref[1:]
            )
        points = []
        for x, y in zip(xs, ys):
            try:
                timestamp = pd.Timestamp(x)
                if pd.isna(timestamp):
                    continue
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.tz_localize(None)
                timestamp_text = timestamp.isoformat()
                number = float("nan") if y is None or y is pd.NA else float(y)
                if not math.isfinite(number):
                    if _closed_session_gap(trace, timestamp):
                        continue
                    number = None
                else:
                    number = round(number, 8)
                    latest = timestamp if latest is None else max(latest, timestamp)
                points.append([timestamp_text, number])
            except (ValueError, TypeError, OverflowError):
                continue
        if not points:
            continue
        line = getattr(trace, "line", None)
        line_style = {"width": float(getattr(line, "width", None) or 2.3)}
        color = getattr(line, "color", None)
        if isinstance(color, str) and color:
            line_style["color"] = color
        dash = str(getattr(line, "dash", None) or "").lower()
        if dash in ("dash", "longdash", "dashdot", "longdashdot"):
            line_style["type"] = "dashed"
        elif dash == "dot":
            line_style["type"] = "dotted"
        trace_name = str(getattr(trace, "name", None) or "Series")
        if getattr(trace, "visible", True) == "legendonly":
            hidden_by_default[trace_name] = False
        finite_values = [value for _, value in points if value is not None]
        if (
            axis_ref == "y" and trace_name in reference_names
            and finite_values
            and all(abs(value - finite_values[0]) < 1e-10 for value in finite_values)
        ):
            reference_lines.append({
                "name": trace_name,
                "yAxis": finite_values[0],
                "lineStyle": line_style,
                "label": {"show": False},
            })
            continue
        series.append({
            "name": trace_name,
            "type": "bar" if getattr(trace, "type", "") == "bar" else "line",
            "showSymbol": bool((fig.layout.meta or {}).get("show_observation_markers")) or "markers" in str(getattr(trace, "mode", "")),
            "symbolSize": 4,
            "connectNulls": bool(getattr(trace, "connectgaps", False)),
            "lineStyle": line_style,
            "yAxisIndex": y_axis_map[axis_ref],
            "data": points,
            "emphasis": {"focus": "series"},
            "animation": False,
        })
        if isinstance(color, str) and color:
            # ECharts uses itemStyle for legend symbols and tooltip markers.
            # Match them to the explicit line color instead of its palette.
            series[-1]["itemStyle"] = {"color": color}
        if isinstance(getattr(trace, "meta", None), dict) and trace.meta.get("observation_cadence") in ("daily", "weekly", "monthly"):
            series[-1]["observation_cadence"] = trace.meta["observation_cadence"]
            for key in ('publication_schedule', 'publication_month'):
                if key in trace.meta:
                    series[-1][key] = trace.meta[key]
        _trace_geometry(series[-1], trace)

    if latest is None or not series:
        return None

    primary_series = next((item for item in series if item["yAxisIndex"] == y_axis_map.get("y")), None)
    if primary_series is not None and reference_lines:
        primary_series["markLine"] = {
            "silent": True,
            "symbol": ["none", "none"],
            "data": reference_lines,
        }

    # Preserve HKD linked-exchange-rate bands as annotations, rather than
    # inserting synthetic points that would prevent viewport Y autoscaling.
    mark_areas = []
    for shape in fig.layout.shapes or []:
        if getattr(shape, "type", None) != "rect" or str(getattr(shape, "yref", "")) not in ("y", "y1"):
            continue
        xref = str(getattr(shape, "xref", "") or "")
        if xref not in ("paper", "x domain", "x"):
            continue
        try:
            lower = float(shape.y0)
            upper = float(shape.y1)
            if not (math.isfinite(lower) and math.isfinite(upper)):
                continue
            # Only translate horizontal bands covering the full X domain.
            if float(shape.x0) != 0.0 or float(shape.x1) != 1.0:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        mark_areas.append([
            {"yAxis": min(lower, upper),
             "itemStyle": {"color": str(shape.fillcolor or "rgba(148,163,184,0.08)")}},
            {"yAxis": max(lower, upper)},
        ])
    if primary_series is not None and mark_areas:
        primary_series["markArea"] = {
            "silent": True,
            "label": {"show": False},
            "data": mark_areas,
        }
    start = latest - RANGE_OFFSETS[date_range]
    axes = []
    for axis_ref, index in sorted(y_axis_map.items(), key=lambda pair: pair[1]):
        source_axis = getattr(fig.layout, original_axis_refs[axis_ref], None)
        old_range = getattr(source_axis, "range", None)
        reversed_range = (
            old_range is not None and len(old_range) == 2
            and old_range[0] is not None and old_range[1] is not None
            and float(old_range[0]) > float(old_range[1])
        )
        traces_on_axis = [
            trace for trace in fig.data
            if (getattr(trace, "yaxis", None) or "y") == axis_ref
            and getattr(trace, "visible", True) not in (False, "legendonly")
        ]
        axes.append({
            "type": "value",
            "name": _axis_readable_title(source_axis, index, traces_on_axis),
            "nameLocation": "middle",
            "nameGap": 52 if index == 0 else 45,
            "nameTextStyle": {"fontSize": 10, "color": "#475569"},
            "scale": not any(s["type"] == "bar" and s["yAxisIndex"] == index for s in series),
            "splitNumber": 5,
            "boundaryGap": ["7%", "7%"],
            "inverse": reversed_range,
            "position": "left" if index == 0 else "right",
            "offset": max(0, index - 1) * 58,
            "splitLine": {"show": index == 0, "lineStyle": {"color": "#edf1f5", "type": "dashed"}},
            "axisLine": {"show": True, "lineStyle": {"color": "#cbd5e1"}},
            "axisLabel": {
                "color": "#475569", "fontSize": 10,
                "hideOverlap": True, "margin": 8,
            },
        })
    return _responsive_chart_layout({
        "animation": False,
        "legend": {
            "type": "plain",
            "selected": hidden_by_default,
            "top": 31, "left": 12,
            "textStyle": {"color": "#475569", "fontSize": 11},
        },
        "grid": {
            "top": 96,
            "bottom": 75,
            "left": 81,
            "right": 50 + max(0, len(axes) - 1) * 70,
            "containLabel": False,
        },
        "tooltip": {"trigger": "axis", "axisPointer": {"type": "cross"}},
        "xAxis": {
            "type": "time",
            "scale": True,
            "axisLabel": {
                "color": "#475569", "fontSize": 10,
                "hideOverlap": True, "margin": 10,
                # ECharts defaults to '2026' at January and 'Sep' elsewhere;
                # use explicit calendar labels so year/month never disappear.
                # Compact day ticks remain distinguishable in 1M/3M views.
                # All templates are JSON-compatible (no JavaScript callbacks).
                "formatter": {
                    "year": "{yyyy}-01",
                    "month": "{yyyy}-{MM}",
                    "day": "{MM}-{dd}",
                    "hour": "{MM}-{dd} {HH}:{mm}",
                    "minute": "{HH}:{mm}",
                    "second": "{HH}:{mm}:{ss}",
                },
            },
            "splitNumber": 6,
            "splitLine": {"show": True, "lineStyle": {"color": "#f1f5f9", "type": "dashed"}},
        },
        "yAxis": axes,
        "dataZoom": [
            {
                "type": "inside",
                "xAxisIndex": [0],
                "filterMode": "filter",
                "startValue": start.isoformat(),
                "endValue": latest.isoformat(),
            },
            {
                "type": "slider",
                "show": True,
                "height": 22,
                "bottom": 16,
                "xAxisIndex": [0],
                "filterMode": "filter",
                "startValue": start.isoformat(),
                "endValue": latest.isoformat(),
            },
        ],
        "series": series,
    }, fig, y_axis_map)



def option_observation_health(option, *, chart_key="", now=None):
    """Expose the *plotted* last observation, not the snapshot download date.

    This inspects already-serialized ECharts series. A monthly observation is
    allowed a longer lag than a daily market close; no data is extrapolated.
    """
    now = pd.Timestamp.now(tz="Asia/Hong_Kong").tz_localize(None).normalize() if now is None else pd.Timestamp(now)
    if now.tzinfo is not None:
        now = now.tz_localize(None)
    now = now.normalize()
    latest_by_name = {}
    stale_names = []
    future_names = []
    stale_details = []
    monthly_names = []
    due_by_name = {}
    cadence_by_name = {}
    monthly_chart = chart_key in ("hk_5_range", "hk_6_range")
    for series in option.get("series", []):
        name = str(series.get("name", "Series"))
        observations = series.get("data", [])
        # Each point is [ISO date, numeric value]; keep the actual last
        # finite observation date even when the selected viewport is shorter.
        valid_dates = []
        for point in observations:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                continue
            try:
                when = pd.Timestamp(point[0])
                if pd.notna(when) and math.isfinite(float(point[1])):
                    valid_dates.append(when.tz_localize(None) if when.tzinfo else when)
            except (ValueError, TypeError, OverflowError):
                continue
        if not valid_dates:
            continue
        latest = max(valid_dates)
        latest_by_name[name] = latest.strftime("%Y-%m-%d")
        age = (now - latest.normalize()).days
        monthly = monthly_chart and (
            chart_key == "hk_6_range" or any(
                key in name for key in ("M2 ", "M3 ", "Monetary Base", "Money Growth")
            )
        )
        # Daily observations must not silently remain a week behind. Weekly
        # series have their own cadence; monthly data is due after the next
        # month's publication cycle, with one day of processing allowance.
        weekly = series.get("observation_cadence") == "weekly" or any(
            key in name for key in ("WALCL", "WRESBAL", "WTREGEN", "Reserve Balances", "Weekly fallback", "CFTC JPY")
        )
        monthly = monthly or series.get("observation_cadence") == "monthly"
        due = (latest.normalize() + pd.offsets.MonthEnd(2) + pd.Timedelta(days=7)
               if monthly else latest.normalize() + pd.Timedelta(days=10)
               if weekly else latest.normalize() + pd.offsets.BDay(2))
        if monthly and series.get('publication_schedule') == 'qcam_monthly':
            try:
                issue = pd.Timestamp(series['publication_month']+'-01')
                if issue-pd.Timedelta(days=10) <= latest <= issue+pd.Timedelta(days=30):
                    due = issue+pd.offsets.MonthBegin(1)+pd.Timedelta(days=14)
            except (KeyError, TypeError, ValueError):
                pass
        schedule = series.get("publication_schedule")
        cadence = "月频" if monthly else "周频" if weekly else "日频"
        if schedule == "eia_weekly_spot":
            # Daily benchmark observations are released in weekly batches.
            # This is a conservative window, not a live release-date check.
            due = latest.normalize() + pd.Timedelta(days=9)
            cadence = "日度观察/周度发布"
        elif schedule == "cftc_twice_weekly":
            # Monday observation -> Friday next report, Wednesday -> next
            # Wednesday report, with one calendar day for HK time difference;
            # holidays remain subject to the official live release calendar.
            due = latest.normalize() + pd.Timedelta(days={0: 5, 2: 8}.get(latest.weekday(), 8))
            cadence = "每周两次"
        due_by_name[name] = due.strftime("%Y-%m-%d")
        cadence_by_name[name] = cadence
        if monthly:
            monthly_names.append(name)
        if now > due:
            stale_names.append(name)
            stale_details.append(f"{name}（截至 {latest:%Y-%m-%d}，距今 {age} 天，{cadence}）")
        if age < 0:
            future_names.append(name)
    return {
        "latest_by_name": latest_by_name,
        "stale_names": stale_names,
        "future_names": future_names,
        "stale_details": stale_details,
        "monthly_names": monthly_names,
        "due_by_name": due_by_name,
        "cadence_by_name": cadence_by_name,
    }



def summarize_series_dates(fig, *, now: pd.Timestamp | None = None,
                           maximum_age_days: int = 10) -> dict:
    """Report actual observation dates, not chart rendering/update timestamps.

    Never imply a last-good cached reading is fresh because it was loaded today.
    """
    now = pd.Timestamp.now(tz="Asia/Hong_Kong").tz_localize(None) if now is None else pd.Timestamp(now)
    if now.tzinfo is not None:
        now = now.tz_localize(None)
    now = now.normalize()
    latest_by_name = {}
    stale_names = []
    future_names = []
    for trace in fig.data:
        xs, ys = getattr(trace, "x", None), getattr(trace, "y", None)
        if xs is None or ys is None:
            continue
        latest = None
        for x, y in zip(xs, ys):
            try:
                value = float(y)
                if not math.isfinite(value):
                    continue
                timestamp = pd.Timestamp(x)
                if pd.isna(timestamp):
                    continue
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.tz_localize(None)
                latest = timestamp if latest is None else max(latest, timestamp)
            except (ValueError, TypeError, OverflowError):
                continue
        if latest is None:
            continue
        name = str(getattr(trace, "name", None) or "Series")
        latest_by_name[name] = latest.strftime("%Y-%m-%d")
        age = (now - latest.normalize()).days
        if age > maximum_age_days:
            stale_names.append(name)
        if age < 0:
            future_names.append(name)
    return {
        "latest_by_name": latest_by_name,
        "stale_names": stale_names,
        "future_names": future_names,
    }


def expected_viewport_y_bounds(fig, date_range="1Y") -> dict[str, list[float]]:
    """Audit the initial viewport independently of client chart rendering.

    This does not force ECharts Y limits; keeping ECharts limits automatic is
    required for them to change after drag/slider zoom interactions.
    """
    latest = _figure_latest(fig)
    if latest is None or pd.isna(latest):
        return {}
    window = date_range if date_range in RANGE_OFFSETS else "1Y"
    start = latest - RANGE_OFFSETS[window]
    return _visible_y_ranges(fig, start, latest)
