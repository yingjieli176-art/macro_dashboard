import unittest
from importlib.util import find_spec
from datetime import date, timedelta
from pathlib import Path

from macro_platform import risk_score as r

DAY = date(2026,12,21)


class MonthlyRiskScore(unittest.TestCase):
    def fixture(self):
        return {m.key: {DAY-timedelta(days=i): m.anchors[2] for i in range(10)}
                for m in r.METRICS if m.weight}

    def test_level_boundaries_and_monotonic_anchors(self):
        self.assertEqual([r.level(x) for x in (1,20,21,40,41,60,61,79,80,100)],
                         [1,1,2,2,3,3,4,4,5,5])
        for m in r.METRICS:
            if m.weight:
                self.assertEqual([r.absolute_score(x,m.anchors) for x in m.anchors],list(r.ANCHOR_SCORES))

    def test_no_future_data_stale_and_sparse(self):
        d = self.fixture()
        d["vix"] = {DAY-timedelta(days=5):45,DAY+timedelta(days=1):55}
        d["put10"] = {DAY-timedelta(days=1):21}
        s = r.summarize(d,DAY)
        rows = {x["metric"].key:x for x in s["rows"]}
        self.assertIsNone(rows["vix"]["score"])
        self.assertEqual(rows["vix"]["date"],DAY-timedelta(days=5))
        self.assertEqual(rows["put10"]["count"],1)
        self.assertIsNone(rows["put10"]["rank"])
        self.assertIsNone(s["score"])  # 60% of first-order has gone missing

    def test_coverage_and_group_weighted_score(self):
        d = self.fixture()
        a = r.summarize(d,DAY)
        self.assertAlmostEqual(a["coverage"],1)
        self.assertAlmostEqual(a["score"],42)
        self.assertEqual(a["level"],3)
        self.assertAlmostEqual(sum(x["contribution"] for x in a["groups"]),a["score"])
        d.pop("orcl")
        b = r.summarize(d,DAY)
        self.assertAlmostEqual(b["coverage"],.97)
        self.assertAlmostEqual(b["score"],42)
        d.pop("hy_oas");d.pop("ig_oas");d.pop("crwv")
        self.assertIsNone(r.summarize(d,DAY)["score"])

    def test_month_stats_and_exact_date_join(self):
        d = self.fixture()
        d["vix"] = {date(2026,11,20):50,date(2026,11,21):20,DAY:25}
        row = next(x for x in r.summarize(d,DAY)["rows"] if x["metric"].key=="vix")
        self.assertEqual(row["count"],2)
        self.assertEqual(row["change"],5)
        self.assertEqual(row["mean"],22.5)
        self.assertEqual(r._combine({DAY:20},{DAY-timedelta(days=1):4},lambda a,b:a/b),{})

    def history_fixture(self):
        sessions = [DAY-timedelta(days=i) for i in range(220) if (DAY-timedelta(days=i)).weekday()<5]
        d = {m.key:{day:m.anchors[2] for day in sessions} for m in r.METRICS if m.weight}
        d["spx_close"] = {day:100 for day in sessions}
        return d

    def test_history_uses_six_months_of_actual_sessions_and_same_daily_model(self):
        d = self.history_fixture()
        d["vix"][DAY+timedelta(days=1)] = 999
        d["spx_close"][DAY+timedelta(days=1)] = 100
        rows = r.history_scores(d,DAY)
        self.assertTrue(120 <= len(rows) <= 135)
        self.assertGreaterEqual(rows[0]["date"],date(2026,6,21))
        self.assertEqual(rows[-1]["date"],DAY)
        for row in rows:
            expected = r.summarize(d,row["date"])
            self.assertEqual(row["score"],r.rounded(expected["score"]))
            self.assertEqual(row["level"],expected["level"])
            self.assertEqual(row["coverage"],expected["coverage"])

    def test_history_leaves_missing_total_as_gap(self):
        d = self.history_fixture()
        d["vix"] = {day:value for day,value in d["vix"].items() if day < DAY-timedelta(days=5)}
        rows = r.history_scores(d,DAY)
        self.assertIsNone(rows[-1]["score"])
        self.assertIsNone(rows[-1]["groups"]["一阶情绪"])
        self.assertTrue(any(row["score"] is not None for row in rows[:-1]))

    @unittest.skipUnless(find_spec("plotly"), "Plotly required for renderer-level test")
    def test_shared_renderer_with_three_viewports_and_gaps(self):
        from macro_platform.echarts_axes import build_adaptive_echarts_option, build_safe_echarts_option
        d = self.history_fixture()
        rows = r.history_scores(d,DAY)
        # An interior missing score should remain disconnected in every viewport.
        rows[-3]["score"] = None
        fig = r.build_history_figure(rows)
        self.assertEqual(len(fig.data),7)
        self.assertEqual(list(fig.data[0].y),[row["score"] for row in rows])
        self.assertEqual([trace.visible for trace in fig.data],[True]+["legendonly"]*6)
        for builder in (build_adaptive_echarts_option,build_safe_echarts_option):
            for period in r.RISK_PERIODS:
                opts = builder(fig,period)
                self.assertEqual(len(opts["series"]),7)
                self.assertTrue(all(s["type"]=="line" and not s["connectNulls"] for s in opts["series"]))
                self.assertEqual(opts["series"][0]["data"][-3][1],None)
                self.assertEqual(len(opts["series"][0]["data"]),len(rows))
                self.assertTrue(all(z["filterMode"]=="filter" for z in opts["dataZoom"]))
                self.assertEqual(opts["yAxis"][0]["scale"],True)
                self.assertTrue(all(opts["legend"]["selected"].get(name) is False for name in r.RISK_LINE_NAMES[1:]))

    def test_once_above_existing_numbered_chart_slots(self):
        source = (Path(__file__).resolve().parents[1]/"app.py").read_text()
        self.assertEqual(source.count("\nrender_us_risk_score()"),1)
        self.assertLess(source.index("\nrender_us_risk_score()"),source.index("for number in MACRO_DISPLAY_ORDER:\n    if number in section_headers"))
        self.assertNotIn("risk_score", (Path(__file__).resolve().parents[1]/"macro_platform/dashboard_layout.py").read_text())


if __name__ == "__main__":
    unittest.main()
