import unittest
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

    def test_once_above_existing_numbered_chart_slots(self):
        source = (Path(__file__).resolve().parents[1]/"app.py").read_text()
        self.assertEqual(source.count("\nrender_us_risk_score()"),1)
        self.assertLess(source.index("\nrender_us_risk_score()"),source.index("for number in MACRO_DISPLAY_ORDER:\n    if number in section_headers"))
        self.assertNotIn("risk_score", (Path(__file__).resolve().parents[1]/"macro_platform/dashboard_layout.py").read_text())


if __name__ == "__main__":
    unittest.main()
