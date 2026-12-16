import unittest
import pandas as pd
from macro_platform.option_sentiment import CATEGORIES, parse_categories, compute_sentiment

class OptionSentimentTests(unittest.TestCase):
    def test_volume_reconciliation_and_missing(self):
        payload = {"ratios": []}
        for key, (name, volume) in CATEGORIES.items():
            payload["ratios"].append({"name": name, "value": 0.5})
            payload[volume] = [{"name": "VOLUME", "call": 200, "put": 100, "total": 300},
                               {"name": "OPEN INTEREST", "call": 1, "put": 100, "total": 101}]
        self.assertEqual(parse_categories(payload)["EQUITY_PCR"], 0.5)
        payload["EQUITY OPTIONS"][0]["total"] = 301
        with self.assertRaises(ValueError):
            parse_categories(payload)

    def test_no_cross_date_division(self):
        dates = pd.bdate_range("2026-01-01", periods=8)
        categories = pd.DataFrame({"observation_date": dates, "INDEX_PCR": 1.2,
            "EQUITY_PCR": 0.6, "ETP_PCR": 1.0, "TOTAL_PCR": 0.9})
        spx = pd.DataFrame({"observation_date": dates.delete(5), "SPX_PCR": 1.5})
        result = compute_sentiment(categories, spx, 1)
        self.assertAlmostEqual(result.loc[dates[0], "SPX_EQUITY"], 2.5)
        self.assertTrue(pd.isna(result.loc[dates[5], "SPX_EQUITY"]))
        self.assertAlmostEqual(result.loc[dates[0], "INDEX_EQUITY"], 2.0)

    def test_later_vvix_date_kept(self):
        from macro_platform.option_sentiment import build_figure
        dates = pd.bdate_range("2026-01-01", periods=8)
        spx = pd.DataFrame({"observation_date": dates[:7], "SPX_PCR": 1.2})
        empty = pd.DataFrame({"observation_date": [], "INDEX_PCR": [], "EQUITY_PCR": [], "ETP_PCR": [], "TOTAL_PCR": []})
        vvix = pd.DataFrame({"observation_date": dates, "VVIX": 110.0})
        fig = build_figure(categories=empty, spx=spx, vvix=vvix, window=1)
        trace = next(t for t in fig.data if t.name == "VVIX (R3)")
        self.assertEqual(pd.Timestamp(trace.x[-1]), dates[-1])
        self.assertEqual(trace.y[-1], 110)

    def test_category_history_survives_spx_failure(self):
        from unittest.mock import patch, Mock
        from scripts.update_spx_put_call_snapshot import fetch_daily
        payload = {"ratios": []}
        for name, volume in CATEGORIES.values():
            payload["ratios"].append({"name": name, "value": 0.5})
            payload[volume] = [{"name": "VOLUME", "call": 20, "put": 10, "total": 30}]
        with patch("scripts.update_spx_put_call_snapshot.requests.get",
                   return_value=Mock(status_code=200, json=lambda: payload)):
            row = fetch_daily("2026-12-09")
        self.assertEqual(row["INDEX_PCR"], 0.5)
        self.assertNotIn("ratio", row)
