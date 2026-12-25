"""ECharts viewport autoscaling checks (no network access needed)."""
import unittest
import ast
import json
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go

from macro_platform.echarts_axes import build_adaptive_echarts_option, summarize_series_dates, expected_viewport_y_bounds, build_safe_echarts_option


class EchartsNativeAxes(unittest.TestCase):
    def test_bars_keep_zero_and_original_samples_in_both_native_adapters(self):
        dates = pd.date_range("2026-08-04", periods=8, freq="7D")
        for values in ([5.0]*8, [-5.0]*8, [-5.0, 3.0]*4):
            fig = go.Figure([
                go.Scatter(x=dates, y=[150.0]*8, name="USD/JPY"),
                go.Bar(x=dates, y=values, name="CFTC JPY", yaxis="y2", marker=dict(color="#8a61c4", opacity=0.6)),
            ])
            for builder in (build_adaptive_echarts_option, build_safe_echarts_option):
                option = builder(fig, "1M")
                self.assertEqual([s["type"] for s in option["series"]], ["line", "bar"])
                self.assertTrue(option["yAxis"][0]["scale"])
                self.assertFalse(option["yAxis"][1]["scale"])
                self.assertNotIn("markLine", option["series"][1])
                self.assertEqual(option["series"][1]["data"], [[day.isoformat(), value] for day,value in zip(dates,values)])
                self.assertEqual(option["series"][1]["itemStyle"]["color"], "#8a61c4")
                for media in option["media"]:
                    self.assertFalse(media["option"]["yAxis"][1]["scale"])
                bounds = expected_viewport_y_bounds(fig, "1M")
                self.assertLessEqual(bounds["yaxis2"][0], 0)
                self.assertGreaterEqual(bounds["yaxis2"][1], 0)
                self.assertGreater(bounds["yaxis"][0], 100)

    def test_time_axis_stays_at_plot_edge_when_secondary_axis_crosses_zero(self):
        dates = pd.date_range("2026-09-01", periods=3)
        fig = go.Figure([
            go.Scatter(x=dates, y=[4.0, 4.2, 4.1], name="10Y"),
            go.Scatter(x=dates, y=[-0.2, 0.0, 0.3], name="10Y−2Y (R1)", yaxis="y2"),
        ])
        fig.update_layout(yaxis2=dict(overlaying="y", side="right", zeroline=True))
        for builder in (build_adaptive_echarts_option, build_safe_echarts_option):
            option = builder(fig)
            self.assertFalse(option["xAxis"]["axisLine"]["onZero"])
            self.assertTrue(all(not axis["axisLine"]["onZero"] for axis in option["yAxis"]))
            self.assertEqual([point[1] for point in option["series"][1]["data"]], [-0.2, 0.0, 0.3])
            self.assertTrue(all("markLine" not in series for series in option["series"]))
            self.assertFalse(option["media"][-1]["option"]["xAxis"]["axisLine"]["onZero"])

    def test_mobile_axis_title_retains_copper_inventory_unit(self):
        fig = go.Figure(go.Scatter(x=pd.date_range("2026-09-01", periods=3),
                                  y=[300, 310, 305], name="COMEX 库存"))
        fig.update_layout(yaxis_title="Exchange inventory · kt")
        for builder in (build_adaptive_echarts_option, build_safe_echarts_option):
            option = builder(fig)
            self.assertTrue(all(media["option"]["yAxis"][0]["name"] == "L\nkt"
                                for media in option["media"] if "query" in media))

    def test_mobile_layout_preserves_five_independent_axes_and_observations(self):
        dates = pd.date_range("2026-09-01", periods=5)
        fig = go.Figure()
        for index in range(5):
            ref = "y" if index == 0 else f"y{index + 1}"
            fig.add_trace(go.Scatter(x=dates, y=[index + 1, float('nan'), 3, 4, 5],
                                     name=f"Indicator {index}", yaxis=ref))
            fig.update_layout(**{"yaxis" if index == 0 else f"yaxis{index + 1}":
                                 dict(title="Rate (%)", range=[6, 0] if index == 2 else [0, 6])})
        for builder in (build_adaptive_echarts_option, build_safe_echarts_option):
            option = builder(fig, "1M")
            self.assertEqual([item["yAxisIndex"] for item in option["series"]], list(range(5)))
            self.assertTrue(all(item["data"][1][1] is None for item in option["series"]))
            for media in option["media"]:
                layout = media["option"]
                self.assertNotIn("series", layout)
                self.assertNotIn("dataZoom", layout)
                self.assertEqual(len(layout["yAxis"]), 5)
                self.assertTrue(all(axis["scale"] for axis in layout["yAxis"]))
                self.assertTrue(layout["yAxis"][2]["inverse"])
                if "query" in media:
                    self.assertEqual(layout["legend"]["type"], "plain")
                    self.assertEqual([name for name in layout["legend"]["data"] if name != "\n"],
                                     [item["name"] for item in option["series"]])
                    self.assertTrue(all(axis["show"] for axis in layout["yAxis"]))
                    self.assertLess(layout["grid"]["right"], option["grid"]["right"])
                else:
                    self.assertEqual(layout["grid"], option["grid"])
                    self.assertEqual(layout["legend"]["type"], option["legend"]["type"])
                    self.assertEqual([axis["offset"] for axis in layout["yAxis"]],
                                     [axis["offset"] for axis in option["yAxis"]])
            json.dumps(option, allow_nan=False)

    def test_year_month_labels_are_explicit_across_calendar_boundary(self):
        fig = go.Figure(go.Scatter(
            x=pd.date_range("2025-09-01", "2026-10-01", freq="7D"),
            y=[2.0] * len(pd.date_range("2025-09-01", "2026-10-01", freq="7D")),
        ))
        for period in ("5Y", "1Y", "6M", "3M", "1M"):
            with self.subTest(period=period):
                option = build_adaptive_echarts_option(fig, period)
                labels = option["xAxis"]["axisLabel"]["formatter"]
                self.assertEqual(labels["year"], "{yyyy}-01")
                self.assertEqual(labels["month"], "{yyyy}-{MM}")
                self.assertEqual(labels["day"], "{MM}-{dd}")
                self.assertEqual(option["xAxis"]["splitNumber"], 6)
                self.assertTrue(option["xAxis"]["axisLabel"]["hideOverlap"])
                json.dumps(option, allow_nan=False)

    def test_one_month_uses_filtered_data_without_zero_floor(self):
        dates = pd.date_range("2021-10-01", "2026-10-01", freq="7D")
        vals = [0.7 if d.year < 2025 else 3.62 + ((i % 12) * 0.02)
                for i, d in enumerate(dates)]
        fig = go.Figure(data=[go.Scatter(x=dates, y=vals, mode="lines", name="IORB")])
        option = build_adaptive_echarts_option(fig, "1M")
        self.assertIsNotNone(option)
        self.assertEqual(option["yAxis"][0]["scale"], True)
        self.assertNotIn("min", option["yAxis"][0])
        self.assertNotIn("max", option["yAxis"][0])
        self.assertEqual(option["dataZoom"][0]["filterMode"], "filter")
        self.assertEqual(option["dataZoom"][1]["filterMode"], "filter")
        start = pd.Timestamp(option["dataZoom"][0]["startValue"])
        end = pd.Timestamp(option["dataZoom"][0]["endValue"])
        self.assertGreaterEqual((end-start).days, 27)
        self.assertLessEqual((end-start).days, 32)
        self.assertTrue(any(v[1] < 1.0 for v in option["series"][0]["data"]))
        self.assertNotIn("toolbox", option)

    def test_native_streamlit_accepts_rich_and_minimal_options(self):
        """Exercise native Streamlit's spec validation, not just a mocked renderer."""
        from streamlit.testing.v1 import AppTest
        dates = pd.date_range("2026-08-01", periods=31, freq="D")
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=dates, y=[100+i for i in range(31)], name="BTC"))
        fig.add_trace(go.Scatter(x=dates, y=[0.04+i*0.0002 for i in range(31)],
                                 name="ETH/BTC", yaxis="y2"))
        fig.update_layout(yaxis2=dict(side="right", overlaying="y"))
        for build in (build_adaptive_echarts_option, build_safe_echarts_option):
            with self.subTest(builder=build.__name__):
                spec = build(fig, "1M")
                code = ("import streamlit as st\n"
                        "st.echarts_chart(" + repr(spec) +
                        ", height=465, width='stretch', key='test', theme=None)\n")
                # AppTest may not expose script compilation failures through
                # runner.exception. Validate the source and rendered element.
                compile(code, "<native-echarts-test>", "exec")
                runner = AppTest.from_string(code, default_timeout=25).run()
                self.assertFalse(
                    runner.exception,
                    [str(problem.message) for problem in runner.exception],
                )
                self.assertEqual(len(runner.get("echarts_chart")), 1)

    def test_minimal_native_rescue_keeps_crypto_independent_y_and_real_dates(self):
        dates = pd.date_range("2025-10-01", "2026-10-01", freq="D")
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=dates, y=[100 + i * 0.1 for i in range(len(dates))],
                                 name="BTC · USD"))
        fig.add_trace(go.Scatter(x=dates, y=[0.06 + 0.00001 * i for i in range(len(dates))],
                                 name="ETH/BTC 强弱 · R2", yaxis="y2"))
        fig.add_trace(go.Scatter(x=dates, y=[None if i == 30 else 55 + i/30
                                             for i in range(len(dates))],
                                 name="30D Vol · R2", yaxis="y3"))
        fig.update_layout(yaxis2=dict(overlaying="y", side="right"),
                          yaxis3=dict(overlaying="y", side="right"))
        for period in ("5Y", "1Y", "6M", "3M", "1M"):
            with self.subTest(range=period):
                options = build_safe_echarts_option(fig, period)
                self.assertEqual(len(options["series"]), 3)
                self.assertEqual(len(options["yAxis"]), 3)
                self.assertTrue(all(axis["scale"] for axis in options["yAxis"]))
                self.assertTrue(all("min" not in a and "max" not in a
                                    for a in options["yAxis"]))
                self.assertEqual([s["yAxisIndex"] for s in options["series"]], [0, 1, 2])
                self.assertIsNone(options["series"][2]["data"][30][1])
                self.assertTrue(all(z["filterMode"] == "filter"
                                    for z in options["dataZoom"]))
                self.assertEqual(options["series"][0]["data"][0][0], dates[0].isoformat())
                json.dumps(options, allow_nan=False)

    def test_independent_right_axis(self):
        dates = pd.date_range("2026-09-01", periods=20, freq="D")
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=dates, y=[3.8 + x/100 for x in range(20)], name="Left"))
        fig.add_trace(go.Scatter(x=dates, y=[200 + x for x in range(20)], name="Right", yaxis="y2"))
        fig.update_layout(yaxis2=dict(side="right", overlaying="y"))
        options = build_adaptive_echarts_option(fig, "1M")
        self.assertEqual(len(options["yAxis"]), 2)
        self.assertEqual(options["yAxis"][1]["position"], "right")
        self.assertTrue(options["yAxis"][1]["scale"])
        self.assertEqual(options["series"][1]["yAxisIndex"], 1)

    def test_all_standard_us_charts_use_same_responsive_renderer(self):
        source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        renderer = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_render_standard_macro_chart"
        )
        self.assertIn('_render_adaptive_macro_figure', ast.get_source_segment(source, renderer))
        common = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_render_adaptive_macro_figure")
        engine = ast.get_source_segment(source, common)
        self.assertIn('_get_echarts_renderer', engine)
        self.assertIn('plotly_chart', engine)
        self.assertIn('_recoverable_echarts_option', engine)
        self.assertNotIn('range_key == "normal_corridor_range"', engine)
        for chart_no in range(1, 4):
            chart_name = f"render_macro_chart_{chart_no}"
            render_method = next(
                node for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == chart_name
            )
            self.assertTrue(any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "_render_standard_macro_chart"
                for call in ast.walk(render_method)
            ))
        # Chart 4 has a custom three-axis layout and explanatory notes, so it
        # calls the shared adaptive renderer directly rather than the standard
        # one-parameter description wrapper.
        chart4 = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "render_macro_chart_4"
        )
        chart4_calls = [
            call.func.id for call in ast.walk(chart4)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        ]
        self.assertIn("_render_adaptive_macro_figure", chart4_calls)
        self.assertNotIn("_render_standard_macro_chart", chart4_calls)

    def test_exact_month_viewport_y_bounds_exclude_five_year_extremes(self):
        dates = pd.date_range("2021-10-01", "2026-10-01", freq="7D")
        fig = go.Figure(data=[go.Scatter(
            x=dates,
            y=[0.6 if d.year < 2025 else 3.65 + (i % 7) * 0.02
               for i, d in enumerate(dates)],
            name="Treasury"
        )])
        recent = expected_viewport_y_bounds(fig, "1M")["yaxis"]
        long = expected_viewport_y_bounds(fig, "5Y")["yaxis"]
        self.assertGreater(recent[0], 3.5)
        self.assertLess(recent[1], 3.9)
        self.assertLess(long[0], 1)
        self.assertGreater(long[1] - long[0], recent[1] - recent[0])

    def test_echarts_chart_options_are_json_serializable(self):
        dates = pd.date_range("2026-09-01", periods=25, freq="D")
        fig = go.Figure([go.Scatter(x=dates, y=[3.75 + i / 500 for i in range(25)])])
        config = build_adaptive_echarts_option(fig, "1M")
        json.dumps(config, allow_nan=False)
        self.assertTrue(all(axis.get("scale") is True for axis in config["yAxis"]))
        self.assertEqual(config["yAxis"][0]["boundaryGap"], ["7%", "7%"])

    def test_no_observations(self):
        self.assertIsNone(build_adaptive_echarts_option(go.Figure(), "1M"))

    def test_curve_primary_and_spreads_use_independent_scales(self):
        dates = pd.date_range("2026-04-01", periods=28, freq="7D")
        fig = go.Figure()
        nominal = [4.9 + i * 0.01 for i in range(28)]
        two_year = [4.5 + i * 0.007 for i in range(28)]
        fig.add_trace(go.Scatter(x=dates, y=nominal, name="10Y"))
        fig.add_trace(go.Scatter(x=dates, y=two_year, name="2Y"))
        fig.add_trace(go.Scatter(
            x=dates, y=[a-b for a,b in zip(nominal, two_year)],
            yaxis="y2", name="10Y−2Y (R1)"
        ))
        fig.update_layout(yaxis2=dict(overlaying="y", side="right"))
        opts = build_adaptive_echarts_option(fig, "6M")
        self.assertEqual(opts["series"][2]["yAxisIndex"], 1)
        self.assertEqual(len(opts["yAxis"]), 2)
        self.assertTrue(all(ax["scale"] for ax in opts["yAxis"]))
        self.assertTrue(all(dz["filterMode"] == "filter" for dz in opts["dataZoom"]))

    def test_observation_dates_and_stale_warning(self):
        dates = ["2026-10-01", "2026-10-02"]
        fig = go.Figure(data=[go.Scatter(x=dates, y=[4.2, 4.3], name="2Y")])
        result = summarize_series_dates(
            fig, now=pd.Timestamp("2026-10-15"), maximum_age_days=7
        )
        self.assertEqual(result["latest_by_name"]["2Y"], "2026-10-02")
        self.assertEqual(result["stale_names"], ["2Y"])
        self.assertEqual(result["future_names"], [])


    def test_hkd_reference_guides_do_not_anchor_the_dynamic_axis(self):
        dates = pd.date_range("2026-09-01", periods=30, freq="D")
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=dates, y=[7.78 + i * 0.0002 for i in range(30)],
            name="USD/HKD",
        ))
        for name, level in [
            ("Strong-side CU 7.75", 7.75),
            ("Linked Rate Center 7.80", 7.80),
            ("Weak-side CU 7.85", 7.85),
        ]:
            fig.add_trace(go.Scatter(x=dates, y=[level] * len(dates), name=name))
        fig.add_hrect(y0=7.75, y1=7.85, fillcolor="rgba(148,163,184,0.08)", line_width=0)
        fig.add_hrect(y0=7.84, y1=7.85, fillcolor="rgba(220,38,38,0.09)", line_width=0)
        fig.update_layout(yaxis=dict(range=[7.87, 7.73]))
        opts = build_adaptive_echarts_option(fig, "1M")
        self.assertEqual(len(opts["series"]), 1)
        self.assertEqual(opts["series"][0]["name"], "USD/HKD")
        self.assertTrue(opts["yAxis"][0]["inverse"])
        self.assertTrue(opts["yAxis"][0]["scale"])
        self.assertNotIn("min", opts["yAxis"][0])
        self.assertNotIn("max", opts["yAxis"][0])
        self.assertEqual(
            [item["yAxis"] for item in opts["series"][0]["markLine"]["data"]],
            [7.75, 7.80, 7.85],
        )
        self.assertEqual(len(opts["series"][0]["markArea"]["data"]), 2)
        self.assertTrue(all(zoom["filterMode"] == "filter" for zoom in opts["dataZoom"]))
        json.dumps(opts, allow_nan=False)

    def test_all_remaining_macro_charts_use_viewport_adaptive_renderer(self):
        source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        helper = functions["_render_adaptive_macro_figure"]
        helper_calls = [
            node.func.attr for node in ast.walk(helper)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        ]
        self.assertIn("echarts_chart", helper_calls) if "echarts_chart" in helper_calls else self.assertIn(
            "renderer", [node.func.id for node in ast.walk(helper)
                         if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
        )
        for name in ["_render_hk_macro_chart"] + [
            f"render_macro_chart_{i}" for i in range(9, 16)
        ]:
            with self.subTest(renderer=name):
                calls = [
                    node.func.id for node in ast.walk(functions[name])
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                ]
                self.assertIn("_render_adaptive_macro_figure", calls)
                self.assertFalse(any(
                    isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "plotly_chart"
                    for node in ast.walk(functions[name])
                ))


if __name__ == "__main__":
    unittest.main()

