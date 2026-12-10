from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

import requests

from macro_platform.cboe_history import CHART_HISTORY, QUOTE, supplement_closes


NOW = datetime(2026, 11, 10, 0, 30, tzinfo=timezone.utc)
PREVIOUS = [{"observation_date": "2026-11-06", "close": 47.42}]


def response(payload):
    return Mock(spec=requests.Response, **{"json.return_value": payload})


class CboeCloseSupplementTests(unittest.TestCase):
    def test_lagging_csv_keeps_history_and_adds_only_completed_chart_closes(self):
        payload = {"symbol": "_VIXEQ", "timestamp": "2026-11-09 22:00:00", "data": [
            {"date": "2026-11-06", "close": "48.00"},
            {"date": "2026-11-09", "close": "43.90"},
            {"date": "2026-11-10", "close": "100.00"},
        ]}
        get = Mock(return_value=response(payload))
        records, url = supplement_closes(PREVIOUS, "VIXEQ", NOW, get)
        self.assertEqual(url, CHART_HISTORY.format("VIXEQ"))
        self.assertEqual(records, PREVIOUS + [{"observation_date": "2026-11-09", "close": 43.90}])
        payload["timestamp"] = "2026-11-09 20:00:00"
        self.assertEqual(supplement_closes(PREVIOUS, "VIXEQ", NOW, get), (PREVIOUS, None))

    def test_dispersion_mirror_requires_matching_index_and_overlapping_close(self):
        epoch = lambda day: int(datetime(2026, 11, day, 14, 30, tzinfo=timezone.utc).timestamp())
        meta = {"symbol": "^DSPX", "instrumentType": "INDEX", "dataGranularity": "1d",
                "exchangeTimezoneName": "America/New_York",
                "currentTradingPeriod": {"regular": {"start": epoch(9), "end": epoch(9) + 23400}}}
        closes = [47.42, 40.65]
        node = {"meta": meta, "timestamp": [epoch(6), epoch(9)],
                "indicators": {"quote": [{"close": closes}]}}
        def get(url, **kwargs):
            if "yahoo" in url:
                return response({"chart": {"result": [node]}})
            raise requests.HTTPError("Cboe unavailable")
        records, url = supplement_closes(PREVIOUS, "DSPX", NOW, get)
        self.assertIn("yahoo", url)
        self.assertEqual(records[-1], {"observation_date": "2026-11-09", "close": 40.65})
        closes[0] = 1
        self.assertEqual(supplement_closes(PREVIOUS, "DSPX", NOW, get), (PREVIOUS, None))
        closes[0] = 47.42
        meta["symbol"] = "^SPX"
        self.assertEqual(supplement_closes(PREVIOUS, "DSPX", NOW, get), (PREVIOUS, None))

    def test_only_confirmed_vix_close_can_supplement_the_chart_history(self):
        quote = {"symbol": "_VIX", "data": {"symbol": "^VIX", "security_type": "index",
                 "current_price": 19.92, "close": 19.92, "last_trade_time": "2026-11-09T16:15:01"}}
        history = response({"symbol": "_VIX", "timestamp": "2026-11-09 22:00:00", "data": []})
        get = Mock(side_effect=[history, response(quote)])
        records, url = supplement_closes(PREVIOUS, "VIX", NOW, get)
        self.assertEqual(url, QUOTE.format("VIX"))
        self.assertEqual(records[-1], {"observation_date": "2026-11-09", "close": 19.92})
        quote["data"]["last_trade_time"] = "2026-11-09T15:00:00"
        get = Mock(side_effect=[history, response(quote)])
        self.assertEqual(supplement_closes(PREVIOUS, "VIX", NOW, get), (PREVIOUS, None))

    def test_partial_history_still_checks_latest_confirmed_vix_close(self):
        now = datetime(2026, 11, 11, 1, tzinfo=timezone.utc)
        history = response({"symbol": "_VIX", "timestamp": "2026-11-11 00:09:00", "data": [
            {"date": "2026-11-09", "close": 19.92}]})
        quote = response({"symbol": "_VIX", "data": {"symbol": "^VIX", "security_type": "index",
            "current_price": 19.46, "close": 19.46, "last_trade_time": "2026-11-10T16:15:01"}})
        get = Mock(side_effect=[history, quote])
        records, url = supplement_closes(PREVIOUS, "VIX", now, get)
        self.assertEqual([r["observation_date"] for r in records], ["2026-11-06", "2026-11-09", "2026-11-10"])
        self.assertEqual(url, QUOTE.format("VIX"))

    def test_yahoo_vix_fallback_requires_exact_index_and_completed_close(self):
        import pandas as pd
        from scripts import sync_fred_verified_cache as sync

        symbol = {
            "symbol": "^VIX", "instrumentType": "INDEX", "dataGranularity": "1d",
            "exchangeTimezoneName": "America/New_York",
        }
        node = {
            "meta": symbol,
            "timestamp": [pd.Timestamp(f"2026-11-{day:02}T15:00Z").timestamp()
                          for day in (27, 30)],
            "indicators": {"quote": [{"close": [23.81, 21.96]}]},
        }
        session = Mock()
        session.get.return_value = response({"chart": {"result": [node]}})
        with patch.object(sync, "completed_date", return_value=pd.Timestamp("2026-11-27").date()):
            frame = sync._fetch_yahoo_index(session, "VIXCLS")
            self.assertEqual(frame.value.tolist(), [23.81])
            self.assertIn("%5EVIX", frame.attrs["latest_source_url"])
        symbol["symbol"] = "^VIX9D"
        with self.assertRaisesRegex(ValueError, "No completed daily closes"):
            sync._fetch_yahoo_index(session, "VIXCLS")
