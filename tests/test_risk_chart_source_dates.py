"""Offline regressions for display charts 4,5,6,7,9."""
from datetime import datetime, timezone
from unittest.mock import Mock, patch
import unittest

import pandas as pd
from macro_platform.cboe_history import fetch_history_csv
from macro_platform.eia_spot import parse_history
from macro_platform.option_sentiment import parse_available_categories, parse_categories
from macro_platform import us_index_cot
from scripts.update_spx_put_call_snapshot import fetch_daily
from scripts.refresh_audited_sources import recovery_plan
from scripts.probe_all_sources import mark_pending_market_reports

NOW = datetime(2026, 12, 22, 0, 15, tzinfo=timezone.utc)


class RiskChartSourceDatesTests(unittest.TestCase):
    def test_cboe_alternate_official_host_has_newer_completed_close(self):
        a = Mock(text="DATE,VIXEQ\n12/18/2026,20.0\n12/22/2026,22.0")
        b = Mock(text="DATE,VIXEQ\n12/18/2026,20.0\n12/21/2026,21.0")
        fetch = Mock(side_effect=[a, b])
        _, url, records = fetch_history_csv("VIXEQ", fetch, NOW)
        self.assertIn("cdn-api.cboe.com", url)
        self.assertEqual(records[-1], {"observation_date": "2026-12-21", "close": 21.0})

    def test_eia_exact_daily_benchmark_and_missing_dates(self):
        document = """<html><h1>Europe Brent Spot Price FOB (Dollars per Barrel)</h1><table>
        <tr><td>2026 Nov-30 to Dec- 4</td><td>99.13</td><td>98.28</td><td>101.81</td><td>99.52</td><td>96.89</td></tr>
        <tr><td>2026 Dec- 7 to Dec-11</td><td>95.19</td><td>101.36</td><td>95.70</td><td>90.83</td><td>84.37</td></tr>
        <tr><td>2026 Dec-14 to Dec-18</td><td>84.28</td><td>83.33</td><td></td><td></td><td></td></tr>
        </table></html>"""
        frame = parse_history(document, "DCOILBRENTEU", NOW)
        self.assertEqual(frame.date.max(), pd.Timestamp("2026-12-15"))
        self.assertEqual(frame.value.iloc[-1], 83.33)
        with self.assertRaises(ValueError):
            parse_history(document, "DCOILWTICO", NOW)

    def test_category_independent_and_spx_not_invented(self):
        data = {"ratios": [{"name": "INDEX PUT/CALL RATIO", "value": 0.5}],
                "INDEX OPTIONS": [{"name": "VOLUME", "call": 20, "put": 10, "total": 30}]}
        self.assertEqual(parse_available_categories(data)["INDEX_PCR"], 0.5)
        with self.assertRaises(ValueError):
            parse_categories(data)
        missing = Mock(status_code=404)
        found = Mock(status_code=200, json=lambda: data)
        with patch("scripts.update_spx_put_call_snapshot.requests.get", side_effect=[missing, found]):
            row = fetch_daily("2026-12-21", NOW)
        self.assertEqual(row["INDEX_PCR"], 0.5)
        self.assertNotIn("ratio", row)
        self.assertIn("cdn-api.cboe.com", row["source_url"])

    def test_cot_updates_within_seven_days(self):
        old = {"ES":[{"observation_date":"2026-12-16","short":200}],
               "NQ":[{"observation_date":"2026-12-16","short":300}]}
        def live(symbol, since):
            return pd.DataFrame([{"observation_date":"2026-12-18", "short": 100 if symbol=="ES" else 150}])
        with patch.object(us_index_cot, "load_positions", return_value=old), patch.object(us_index_cot, "_fetch_live_positions", side_effect=live) as requested:
            result = us_index_cot.load_current_positions()
        self.assertEqual(requested.call_count, 2)
        self.assertEqual(result["ES"][-1]["observation_date"],"2026-12-18")
        self.assertEqual(result["NQ"][-1]["short"],150)

    def test_pending_categories_and_stale_mirror_retried(self):
        rows = [{"id":"SPX","source_latest":"2026-12-21","status":"at_source_latest","verification_method":"live"}]
        for key in ("INDEX_PCR","ETP_PCR","SPX_PCR","OVXCLS","SPX_GEX"):
            rows.append({"id":key,"source_latest":"2026-12-18","status":"at_source_latest","verification_method":"live"})
        rows.append({"id":"VIXEQ","source_latest":"2026-12-18","status":"source_behind_repository"})
        mark_pending_market_reports(rows)
        self.assertTrue(all(r["status"]=="awaiting_publication" for r in rows[1:-1]))
        jobs, _ = recovery_plan({"sources":rows})
        planned = dict(jobs)
        self.assertEqual(planned["update_spx_put_call_snapshot.py"], ["ETP_PCR","INDEX_PCR","SPX_PCR"])
        self.assertEqual(planned["update_vixeq_snapshot.py"], ["VIXEQ"])
        self.assertIn("OVXCLS", planned["sync_fred_verified_cache.py"])

if __name__ == "__main__":
    unittest.main()
