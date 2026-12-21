import unittest
from datetime import date
from macro_platform.spx_tail_iv import parse_page, interpolate_30d, merge_snapshot

HTML = """
<p>Data as of 18 December 2026 (end of day)</p>
<table><tr><th>Session</th><th>30-day ATM IV</th><th>25-delta RR</th></tr>
<tr><td>2026-12-18</td><td>13.85%</td><td>+4.94</td></tr>
<tr><td>2026-12-17</td><td>16.64%</td><td>+5.56</td></tr></table>
<table><tr><th>Delta</th><th>28d</th><th>63d</th><th>91d</th></tr>
<tr><td>ATM</td><td>13.74%</td><td>14.65%</td><td>15.32%</td></tr>
<tr><td>25Δ put</td><td>16.84%</td><td>18.50%</td><td>19.48%</td></tr>
<tr><td>10Δ put</td><td>21.29%</td><td>23.83%</td><td>25.12%</td></tr></table>"""

class TailIVTest(unittest.TestCase):
    def test_latest_and_history(self):
        day, rows = parse_page(HTML, date(2026,12,21))
        data = merge_snapshot({}, day, rows)["records"]
        self.assertEqual(day, "2026-12-18")
        self.assertAlmostEqual(data[-1]["put10_iv"], 21.6106, places=4)
        self.assertNotIn("put10_iv", data[0])

    def test_no_extrapolation(self):
        with self.assertRaises(ValueError):
            interpolate_30d([35, 63], [20, 22])

    def test_missing_wing_does_not_invent_values(self):
        day, rows = parse_page(HTML.replace("21.29%", "—"), date(2026,12,21))
        self.assertTrue(all("put10_iv" not in r for r in rows))

    def test_stale_snapshot_rejected(self):
        with self.assertRaises(ValueError):
            merge_snapshot({"records":[{"observation_date":"2026-12-21"}]}, "2026-12-18", [])

    def test_bad_source_date(self):
        with self.assertRaises(ValueError):
            parse_page(HTML, date(2026,12,17))

if __name__ == "__main__":
    unittest.main()
