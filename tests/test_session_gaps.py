import unittest
import pandas as pd
import plotly.graph_objects as go
from macro_platform.option_sentiment import FIELDS, build_figure
from macro_platform.echarts_axes import build_adaptive_echarts_option, build_safe_echarts_option


class SessionGaps(unittest.TestCase):
    def test_holidays_do_not_break_pc_or_mask_missing_session(self):
        dates = pd.bdate_range("2025-01-13", "2026-12-15")
        holidays = pd.to_datetime(["2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26"])
        days = dates.difference(holidays)
        missing = pd.Timestamp("2026-12-09")
        categories = pd.DataFrame({"observation_date": days,
                                   **{key: [1 + i % 5 for i in range(len(days))] for key in FIELDS}})
        spx = pd.DataFrame({"observation_date": days.drop(missing), "SPX_PCR": 1.1})
        fig = build_figure(categories, spx, pd.DataFrame({"observation_date": days, "VVIX": 110}),
                           pd.DataFrame({"observation_date": days, "VIX9D": 19}),
                           pd.DataFrame({"observation_date": dates, "VIXCLS": 20}), window=5)
        self.assertEqual(len(fig.data), 11)
        for trace in fig.data:
            values = pd.Series(trace.y, index=pd.to_datetime(trace.x))
            self.assertTrue(values.index.intersection(holidays).empty)
            self.assertEqual(bool(pd.isna(values.loc[missing])), trace.name.startswith("SPX"))
            self.assertFalse(trace.connectgaps)

    def test_common_adapters_keep_real_values_and_other_calendars(self):
        dates = ["2026-09-04", "2026-09-07", "2026-09-08", "2026-09-09"]
        fig = go.Figure()
        for name, value in [("NASDAQ-100", None), ("BTC", None), ("VVIX (R3)", 105)]:
            fig.add_trace(go.Scatter(name=name, x=dates, y=[100, value, None, 101], mode="lines"))
        for adapter in (build_adaptive_echarts_option, build_safe_echarts_option):
            series = adapter(fig, "1Y")["series"]
            self.assertEqual([[p[1] for p in t["data"]] for t in series],
                             [[100, None, 101], [100, None, None, 101], [100, 105, None, 101]])
            self.assertEqual(series[0]["data"][1][0][:10], "2026-09-08")
