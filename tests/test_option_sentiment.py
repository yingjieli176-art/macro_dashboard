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

    def test_pc_only(self):
        from macro_platform.option_sentiment import build_figure, FIELDS
        dates = pd.bdate_range("2025-01-01", periods=320)
        categories = pd.DataFrame({"observation_date": dates, **{k: [1, 2] * 160 for k in FIELDS}})
        spx = pd.DataFrame({"observation_date": dates, "SPX_PCR": 1.2})
        for window in (1, 5, 20, 63):
            fig = build_figure(categories, spx, window=window)
            self.assertEqual(len(fig.data), 9)
            self.assertEqual({t.yaxis for t in fig.data}, {"y", "y2", "y3"})
            self.assertFalse(any("VIX" in t.name for t in fig.data))
            self.assertEqual(fig.layout.meta["missing_series"], [])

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
