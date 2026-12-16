"""A different source's calendar must not split an observed series."""
from app_test_helpers import builders, frame, load_functions

import unittest
from unittest.mock import patch

import pandas as pd
import plotly.graph_objects as go
import requests

import data
from macro_platform.chart_axes import RANGE_OFFSETS
from macro_platform.echarts_axes import build_adaptive_echarts_option
from macro_platform.us_equity_risk import load_vixeq_snapshot








def values(trace):
    return pd.Series(trace.y, index=pd.DatetimeIndex(trace.x))


class SeriesCalendarIntegrity(unittest.TestCase):
    def test_term_chart_keeps_source_calendars_and_never_fills_missing_legs(self):
        ns = builders()
        sources = {
            "VIXCLS": frame(["2026-10-01", "2026-10-02", "2026-10-04", "2026-10-05"],
                            "VIXCLS", [20., None, 24., float("inf")]),
            "VXVCLS": frame(["2026-10-01", "2026-10-03", "2026-10-04", "2026-10-05"],
                            "VXVCLS", [22., 23., 21., 25.]),
            "SP500": frame(["2026-10-01"], "SP500", [6000.]),
        }
        requested = []
        def load(column):
            requested.append(column)
            return sources[column].copy()
        ns["get_fred_series"] = load
        ns["load_vixeq_snapshot"] = lambda: frame([], "VIXEQ", [])
        risk = ns["build_fig9"]("1M")
        self.assertNotIn("VXVCLS", requested)
        self.assertNotIn("VIX3M−VIX (R2)", {t.name for t in risk.data})
        for window in RANGE_OFFSETS:
            term = ns["build_fig10"](window)
            self.assertEqual([t.name for t in term.data], ["VIX", "VIX3M", "VIX/VIX3M (R1)"])
            for column, name in (("VIXCLS", "VIX"), ("VXVCLS", "VIX3M")):
                trace = next(t for t in term.data if t.name == name)
                self.assertEqual(list(pd.to_datetime(trace.x)), list(sources[column].observation_date))
            spread = term.data[2]
            self.assertEqual(list(pd.Series(spread.y).dropna()), [20./22., 24./21.])
            self.assertEqual(list(pd.Series(spread.y).isna()), [False, True, True, False, True])
            option = build_adaptive_echarts_option(term, window)
            self.assertEqual([s["yAxisIndex"] for s in option["series"]], [0, 0, 1])
            self.assertTrue(option["series"][2]["connectNulls"])

    def test_term_chart_reports_failed_leg_without_losing_available_vix(self):
        ns = builders()
        def load(column):
            if column == "VXVCLS":
                raise OSError("unavailable")
            return frame(["2026-10-01"], column, [20.])
        ns["get_fred_series"] = load
        figure = ns["build_fig10"]("1M")
        self.assertEqual([t.name for t in figure.data], ["VIX"])
        self.assertEqual(set(figure.layout.meta["missing_series"]), {"VIX3M", "VIX/VIX3M (R1)", "SKEW 5D MA (R2)", "VVIX (R3)", "VVIX/VIX (R4)", "VIX9D/VIX (R1)", "SPX P/C 63D MA (R6)", "GEX 做市商伽马（十亿美元，R5）", "DSPX"})

    def test_equity_correlation_calendar_and_removed_series(self):
        ns = builders()
        dates = pd.date_range("2026-10-01", periods=5)
        ns["get_fred_series"] = lambda c: frame(dates, c, [20., 21., 22., 23., 24.])
        ns["load_vixeq_snapshot"] = lambda: frame(
            dates.delete(2), "VIXEQ", [40., 42., 46., 48.])
        correlations = {
            "COR1M": frame(dates.delete(1), "COR1M", [10., None, 12., 13.]),
            "COR3M": frame(dates.union(pd.DatetimeIndex(["2026-10-06"])),
                           "COR3M", [15., 16., 17., 18., 19., 20.]),
        }
        ns["load_correlation_snapshot"] = lambda symbol: correlations[symbol].copy()
        fig = ns["build_fig9"]("5Y")
        self.assertEqual({t.name for t in fig.data},
                         {"VIX", "VIXEQ", "S&P 500 (R1)", "VIXEQ/VIX (R2)", "COR3M (R3)", "VXN−VIX (R6)"})
        trace = next(t for t in fig.data if t.name == "COR3M (R3)")
        self.assertEqual(list(pd.to_datetime(trace.x)), list(correlations["COR3M"].observation_date))
        self.assertEqual(trace.yaxis, "y4")
        for window in RANGE_OFFSETS:
            option = build_adaptive_echarts_option(fig, window)
            self.assertEqual(len(option["yAxis"]), 8)
            axes = {series['name']: series['yAxisIndex'] for series in option['series']}
            self.assertEqual(axes['VIX'], 0)
            self.assertEqual(axes['VIXEQ'], 7)
            self.assertEqual(option['yAxis'][axes['VIXEQ']]['position'], 'right')
            for name, axis in (("VIXEQ/VIX (R2)", 2), ("COR3M (R3)", 3)):
                series = next(s for s in option["series"] if s["name"] == name)
                self.assertEqual(series["yAxisIndex"], axis)
                self.assertFalse(series["connectNulls"])
                self.assertTrue(option["yAxis"][axis]["scale"])
                self.assertNotIn("min", option["yAxis"][axis])
                self.assertNotIn("max", option["yAxis"][axis])

    def test_sp500_null_on_latest_vix_date_recovers_the_actual_close(self):
        from unittest.mock import Mock
        dates = ["2026-12-14", "2026-12-15"]
        sources = {"SP500": frame(dates, "SP500", [6984.58, None]),
                   "VIXCLS": frame(dates, "VIXCLS", [20., 21.])}
        ns = builders()
        equity = Mock()
        equity.load_current_equity_history.return_value = frame(dates, "close", [6984.58, 6893.46])
        ns.update(_equity_drawdown=equity, _fred_series=lambda key: sources[key].copy())
        load_functions({"get_fred_series"}, ns)
        with patch("macro_platform.market_history.latest_us_session", return_value=pd.Timestamp(dates[-1])):
            figure = ns["build_fig9"]("1M")
        equity.load_current_equity_history.assert_called_once_with("SPX")
        option = build_adaptive_echarts_option(figure, "1M")
        spx = next(line for line in option["series"] if line["name"] == "S&P 500 (R1)")
        self.assertEqual(spx["data"][-1], ["2026-12-15T00:00:00", 6893.46])

    def test_correlation_failure_does_not_hide_available_risk_series(self):
        ns = builders()
        dates = ["2026-10-01", "2026-10-02"]
        ns["get_fred_series"] = lambda c: frame(dates, c, [20., 21.])
        ns["load_vixeq_snapshot"] = lambda: frame(dates, "VIXEQ", [40., 42.])
        ns["load_correlation_snapshot"] = lambda symbol: (_ for _ in ()).throw(OSError("unavailable"))
        fig = ns["build_fig9"]("1M")
        self.assertEqual(fig.layout.meta["missing_series"], ["COR3M (R3)", "MOVE 债市波动率（R4）", "MOVE/VIX (R5)"])
        self.assertIn("VIXEQ/VIX (R2)", {t.name for t in fig.data})

    def test_equity_ratio_uses_same_date_valid_legs_and_independent_axis(self):
        ns = builders()
        dates = pd.date_range("2026-10-01", periods=9)
        risk = {
            "VIXCLS": frame(dates, "VIXCLS", [20., None, 0., -1., float("inf"), 20., 20., 20., 25.]),
            "VXVCLS": frame(dates.union(pd.DatetimeIndex(["2026-10-10"])), "VXVCLS", [22.] * 10),
            "SP500": frame(["2026-10-11"], "SP500", [6000.]),
        }
        ns["get_fred_series"] = lambda c: risk[c].copy()
        ns["load_vixeq_snapshot"] = lambda: frame(
            dates.delete(7), "VIXEQ", [40., 41., 42., 43., 44., float("inf"), -2., 75.])
        fig = ns["build_fig9"]("1M")
        ratio = next(t for t in fig.data if t.name == "VIXEQ/VIX (R2)")
        self.assertEqual(list(pd.to_datetime(ratio.x)), list(dates))
        self.assertEqual(list(pd.Series(ratio.y).dropna()), [2., 3.])
        self.assertEqual(list(pd.Series(ratio.y).isna()), [False] + [True] * 7 + [False])
        self.assertEqual(ratio.yaxis, "y3")
        self.assertIn("x<extra>", ratio.hovertemplate)
        for window in RANGE_OFFSETS:
            option = build_adaptive_echarts_option(fig, window)
            rendered = next(s for s in option["series"] if s["name"] == ratio.name)
            self.assertEqual(rendered["yAxisIndex"], 2)
            self.assertIsNone(rendered["data"][1][1])
            self.assertFalse(rendered["connectNulls"])
            axis = option["yAxis"][2]
            self.assertTrue(axis["scale"])
            self.assertNotIn("min", axis)
            self.assertNotIn("max", axis)

    def test_equity_ratio_missing_leg_is_reported_without_hiding_other_series(self):
        ns = builders()
        dates = ["2026-10-01", "2026-10-02"]
        ns["get_fred_series"] = lambda c: frame(dates, c, [20., 21.])
        ns["load_vixeq_snapshot"] = lambda: frame([], "VIXEQ", [])
        fig = ns["build_fig9"]("1M")
        self.assertIn("VIXEQ/VIX (R2)", fig.layout.meta["missing_series"])
        self.assertEqual({t.name for t in fig.data}, {"VIX", "S&P 500 (R1)", "VXN−VIX (R6)"})

    def test_real_policy_and_equity_sources_keep_exact_dates_in_all_windows(self):
        ns = builders()
        with patch.object(requests.sessions.Session, "request", side_effect=requests.Timeout("offline")):
            policy = {c: getter() for c, getter in (
                ("IORB", data.get_iorb), ("RRPONTSYAWARD", data.get_rrp_rate),
                ("EFFR", data.get_effr), ("SOFR", data.get_sofr),
                ("SRFTSYD", lambda: data._fred_series("SRFTSYD")))}
            risk = {c: data._fred_series(c) for c in ("VIXCLS", "VXVCLS", "SP500")}
        risk["VIXEQ"] = load_vixeq_snapshot()
        for c, getter in (("IORB", "get_iorb"), ("RRPONTSYAWARD", "get_rrp_rate"),
                          ("EFFR", "get_effr"), ("SOFR", "get_sofr")):
            ns[getter] = lambda c=c: policy[c].copy()
        ns["get_fred_series"] = lambda c: (policy if c == "SRFTSYD" else risk)[c].copy()
        ns["load_vixeq_snapshot"] = lambda: risk["VIXEQ"].copy()
        for window in RANGE_OFFSETS:
            for number, sources, names in (
                (1, policy, {"IORB": "IORB", "RRPONTSYAWARD": "ON RRP", "EFFR": "EFFR", "SOFR": "SOFR", "SRFTSYD": "SRF"}),
                (9, risk, {"VIXCLS": "VIX", "VIXEQ": "VIXEQ", "SP500": "S&P 500 (R1)"}),
            ):
                fig = ns[f"build_fig{number}"](window)
                latest = max(f.observation_date.max() for f in sources.values())
                for column, name in names.items():
                    with self.subTest(chart=number, window=window, series=name):
                        original = sources[column]
                        expected = original.loc[original.observation_date >= latest - RANGE_OFFSETS[window]]
                        trace = next(t for t in fig.data if t.name == name)
                        pd.testing.assert_series_equal(values(trace), pd.Series(
                            expected[column].to_numpy(), index=pd.DatetimeIndex(expected.observation_date)),
                            check_names=False)

    def test_source_failure_and_true_missing_readings_remain_distinct(self):
        ns = builders()
        dates = ["2026-10-01", "2026-10-02", "2026-10-04"]
        ns["get_iorb"] = lambda: (_ for _ in ()).throw(requests.Timeout("IORB unavailable"))
        for getter, c in (("get_rrp_rate", "RRPONTSYAWARD"), ("get_effr", "EFFR"), ("get_sofr", "SOFR")):
            ns[getter] = lambda c=c: frame(dates, c, [4., None, 4.1])
        fig = ns["build_fig1"]("1M")
        self.assertEqual(len(fig.data), 3)
        self.assertIn("IORB", fig.layout.meta["missing_series"])
        self.assertIn("SRF", fig.layout.meta["missing_series"])
        self.assertTrue(pd.isna(fig.data[0].y[1]))
        risk = {"VIXCLS": frame(dates, "VIXCLS", [20., None, 21.]),
                "VXVCLS": frame(["2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"],
                                 "VXVCLS", [22., 22., 22., 23.]),
                "SP500": frame(dates, "SP500", [6000., 6100., 6200.])}
        ns["get_fred_series"] = lambda c: risk[c].copy()
        ns["load_vixeq_snapshot"] = lambda: frame(dates, "VIXEQ", [40., 41., 42.])
        fig = ns["build_fig9"]("1M")
        trace = next(t for t in fig.data if t.name == "VIX")
        self.assertEqual(list(pd.to_datetime(trace.x)), list(pd.to_datetime(dates)))
        self.assertTrue(pd.isna(trace.y[1]))
        term = ns["build_fig10"]("1M")
        spread = next(t for t in term.data if t.name == "VIX/VIX3M (R1)")
        self.assertEqual(list(pd.Series(spread.y).isna()), [False, True, True, False])
        rendered = next(s for s in build_adaptive_echarts_option(fig, "1M")["series"] if s["name"] == "VIX")
        self.assertIsNone(rendered["data"][1][1])
        self.assertFalse(rendered["connectNulls"])

    def test_metals_do_not_inherit_other_markets_dates_or_fabricate_ratios(self):
        ns = builders()
        dates = ["2026-10-01", "2026-10-02", "2026-10-03"]
        ns["_load_yahoo_histories"] = lambda symbols: {
            "GC=F": frame(dates, "close", [4000., None, 4100.]),
            "SI=F": frame([dates[0], dates[2]], "close", [50., 51.])}
        ns["get_fred_series"] = lambda c: frame([dates[0], "2026-10-04"], c, [20., 21.])
        fig = ns["build_fig11"]("1M")
        self.assertEqual(len(next(t for t in fig.data if t.name == "Gold").x), 3)
        self.assertEqual(len(next(t for t in fig.data if t.name == "Silver (R1)").x), 2)
        ratio = next(t for t in fig.data if t.name == "Gold/Silver Ratio (R2)")
        self.assertEqual(len(ratio.x), 3)
        self.assertTrue(pd.isna(ratio.y[1]))
        self.assertAlmostEqual(ratio.y[0], 80.)
        axes = {s["name"]: s["yAxisIndex"] for s in build_adaptive_echarts_option(fig, "1M")["series"]}
        self.assertEqual(axes["Gold/Silver Ratio (R2)"], 2)
        self.assertEqual(axes["Gold Volatility · GVZ (R3)"], 3)

    def test_eth_only_dates_cannot_change_btc_volatility(self):
        ns = builders()
        dates = pd.date_range("2026-08-01", periods=60)
        btc = pd.Series([100000. + i * 200 + (i % 3) * 300 for i in range(60)])
        eth_dates = dates.union(pd.DatetimeIndex([dates[20] + pd.Timedelta(hours=12)]))
        ns["_load_yahoo_histories"] = lambda symbols: {
            "BTC-USD": frame(dates, "close", btc),
            "ETH-USD": frame(eth_dates, "close", [4000.] * len(eth_dates))}
        fig = ns["build_fig12"]("3M")
        actual = next(t for t in fig.data if t.name == "BTC 30D 实际波动率 · R3")
        expected = btc.pct_change(fill_method=None).rolling(30, min_periods=20).std() * 365. ** .5 * 100.
        pd.testing.assert_series_equal(values(actual), pd.Series(expected.to_numpy(), index=dates), check_names=False, check_freq=False)
        self.assertEqual(len(next(t for t in fig.data if t.name == "BTC · USD").x), 60)
        axes = {s["name"]: s["yAxisIndex"] for s in build_adaptive_echarts_option(fig, "3M")["series"]}
        self.assertEqual(axes["ETH/BTC 强弱 · R2"], 2)
        self.assertEqual(axes["BTC 30D 实际波动率 · R3"], 3)


if __name__ == "__main__":
    unittest.main()

