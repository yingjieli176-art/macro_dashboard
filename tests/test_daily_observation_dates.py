"""Completed daily bars keep source dates across session and UTC rollovers."""
import json
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

import pandas as pd
import requests
from datetime import date, datetime, timezone

from macro_platform.market_history import completed_daily_closes


def bar(day, zone, next_day, instrument="ETF"):
    def epoch(value):
        return int(pd.Timestamp(value, tz=zone).timestamp())
    return {"meta": {"exchangeTimezoneName": zone, "instrumentType": instrument,
            "currentTradingPeriod": {"regular": {"start": epoch(next_day + " 09:30"),
                                                   "end": epoch(next_day + " 16:00")}}},
            "timestamp": [epoch(day + " 09:30")],
            "indicators": {"quote": [{"close": [123.45]}]}}


class DailyObservationDates(unittest.TestCase):
    def test_fred_refresh_keeps_newer_published_copy_when_primary_feed_lags(self):
        from scripts import sync_fred_verified_cache as sync
        primary=pd.DataFrame({"date":pd.to_datetime(["2026-11-04"]),"value":[16.61]})
        newer=pd.DataFrame({"date":pd.to_datetime(["2026-11-05"]),"value":[27.01]})
        with patch.object(sync,"_fetch_vix_yahoo",return_value=primary), \
             patch.object(sync,"_fetch_primary",return_value=primary), \
             patch.object(sync,"_fetch_csv",return_value=newer), \
             patch.object(sync,"_fetch_api") as api:
            _,payload,error=sync.refresh_one("VIXCLS")
        self.assertEqual(payload["coverage_end"],"2026-11-05")
        self.assertEqual(payload["records"][-1]["value"],27.01)
        self.assertEqual(error,"")
        api.assert_not_called()

    def test_closed_index_uses_timestamped_quote_when_last_bar_is_missing(self):
        node = bar("2026-12-15", "America/New_York", "2026-12-16", "INDEX")
        node["meta"].update(symbol="^GSPC", currency="USD", dataGranularity="1d",
                            regularMarketPrice=6893.46, postMarketPrice=9999,
                            regularMarketTime=int(pd.Timestamp("2026-12-15 21:34:59Z").timestamp()))
        node["indicators"]["quote"][0]["close"] = [None]
        result = completed_daily_closes(node, "2026-12-16 00:30Z")
        self.assertEqual(result.close.tolist(), [6893.46])
        self.assertEqual(result.observation_date.iloc[0], pd.Timestamp("2026-12-15"))
        self.assertTrue(completed_daily_closes(node, "2026-12-15 21:20Z").empty)
        node["indicators"]["quote"][0]["close"] = [6900.]
        node["meta"]["regularMarketTime"] = int(pd.Timestamp("2026-12-15 20:30Z").timestamp())
        self.assertTrue(completed_daily_closes(node, "2026-12-16 00:30Z").empty)

    def test_us_equity_deadline_rolls_across_weekend_and_market_holiday(self):
        from macro_platform.market_history import latest_us_session
        for clock, day in [("2026-12-15 21:14Z", "2026-12-14"), ("2026-12-15 21:15Z", "2026-12-15"),
                           ("2026-12-27 22:00Z", "2026-12-24"), ("2026-11-11 22:00Z", "2026-11-11")]:
            self.assertEqual(latest_us_session(pd.Timestamp(clock)), pd.Timestamp(day))

    def test_spx_report_cutoff_advances_after_publication_hour(self):
        from macro_platform.spx_options import completed_report_date
        self.assertEqual(completed_report_date(datetime(2026,11,5,22,59,tzinfo=timezone.utc)),date(2026,11,4))
        self.assertEqual(completed_report_date(datetime(2026,11,5,23,0,tzinfo=timezone.utc)),date(2026,11,5))

    def test_cme_activity_date_accepts_single_digit_and_excel_dates(self):
        from scripts.update_copper_snapshot import parse_cme_stocks
        for text in ("Activity Date: 11/4/2026", "Activity Date: 11/04/2026", "Activity Date 2026-11-04 00:00:00"):
            frame=pd.DataFrame([["COPPER - HIGH GRADE","Short Tons"],[text,None],
                                ["Category","TOTAL TODAY"],["Total Registered (warranted)",100],
                                ["Total Eligible (non-warranted)",200],["TOTAL COPPER",300]])
            self.assertEqual(parse_cme_stocks(frame,today=date(2026,11,6))["date"],"2026-11-04")
        frame.iloc[1,0]="Report Date: 11/4/2026"
        with self.assertRaises(ValueError):
            parse_cme_stocks(frame,today=date(2026,11,6))

    def test_live_history_compares_hosts_instead_of_accepting_old_first_response(self):
        source = Path(__file__).resolve().parents[1] / "app.py"
        node = next(n for n in ast.parse(source.read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "get_yahoo_daily_history")
        node.decorator_list = []
        frames = [pd.DataFrame({"observation_date":pd.to_datetime([day]), "close":[value]})
                  for day,value in [("2026-11-04",7688.62),("2026-11-05",7353.73)]]
        ns={"pd":pd,"requests":requests,"quote":quote,"http_get":Mock(return_value=Mock(
            json=lambda:{"chart":{"result":[{}]}})),
            "completed_daily_closes":Mock(side_effect=frames)}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),"exec"),ns)
        result=ns["get_yahoo_daily_history"]("^GSPC")
        self.assertEqual(result.close.tolist(),[7353.73])
        self.assertEqual(ns["http_get"].call_count,2)

    def test_winter_us_postmarket_keeps_just_completed_session(self):
        node = bar("2026-11-05", "America/New_York", "2026-11-06")
        self.assertTrue(completed_daily_closes(node, "2026-11-05T20:00Z").empty)
        frame = completed_daily_closes(node, "2026-11-05T22:00Z")
        self.assertEqual(frame.observation_date.dt.strftime("%Y-%m-%d").tolist(), ["2026-11-05"])
        self.assertEqual(frame.close.tolist(), [123.45])

    def test_summer_us_uses_exchange_timezone(self):
        node = bar("2026-07-02", "America/New_York", "2026-07-06")
        self.assertTrue(completed_daily_closes(node, "2026-07-02T19:00Z").empty)
        self.assertEqual(len(completed_daily_closes(node, "2026-07-02T20:20Z")), 1)

    def test_dxy_does_not_use_us_equity_close_cutoff(self):
        node = bar("2026-11-05", "America/New_York", "2026-11-06", "INDEX")
        node["meta"]["symbol"] = "DX-Y.NYB"
        self.assertTrue(completed_daily_closes(node, "2026-11-05T22:00Z").empty)
        self.assertEqual(len(completed_daily_closes(node, "2026-11-06T06:00Z")), 1)

    def test_explicit_short_session_takes_precedence(self):
        node = bar("2026-11-27", "America/New_York", "2026-11-30")
        node["tradingPeriods"] = {"regular": [[{
            "start": int(pd.Timestamp("2026-11-27T14:30Z").timestamp()),
            "end": int(pd.Timestamp("2026-11-27T18:00Z").timestamp())}]]}
        self.assertTrue(completed_daily_closes(node, "2026-11-27T17:00Z").empty)
        self.assertEqual(len(completed_daily_closes(node, "2026-11-27T18:10Z")), 1)

    def test_cash_markets_do_not_wait_until_local_midnight(self):
        for zone, now in [("Asia/Hong_Kong", "2026-11-05T08:20Z"),
                          ("Asia/Tokyo", "2026-11-05T06:50Z")]:
            with self.subTest(zone=zone):
                self.assertEqual(len(completed_daily_closes(bar("2026-11-05", zone, "2026-11-06"), now)), 1)

    def test_unknown_venue_and_futures_require_session_evidence(self):
        for zone, instrument in [("Europe/London", "ETF"), ("America/New_York", "FUTURE")]:
            node = bar("2026-11-05", zone, "2026-11-06", instrument)
            self.assertTrue(completed_daily_closes(node, "2026-11-05T23:00Z").empty)

    def test_known_cme_contracts_keep_closed_day_during_next_overnight_session(self):
        for symbol in ("GC=F", "SI=F", "HG=F", "CL=F"):
            node = bar("2026-11-05", "America/New_York", "2026-11-06", "FUTURE")
            node["meta"]["symbol"] = symbol
            self.assertTrue(completed_daily_closes(node, "2026-11-05T21:30Z").empty)
            self.assertEqual(len(completed_daily_closes(node, "2026-11-06T01:00Z")),1)

    def test_cme_fallback_does_not_admit_next_day_at_new_york_midnight(self):
        for symbol in ("GC=F", "SI=F", "HG=F", "CL=F"):
            node = bar("2026-11-13", "America/New_York", "2026-11-13", "FUTURE")
            node["meta"]["symbol"] = symbol
            self.assertTrue(completed_daily_closes(node, "2026-11-13T05:58Z").empty)
            node["timestamp"].insert(0, int(pd.Timestamp("2026-11-12T09:30", tz="America/New_York").timestamp()))
            node["indicators"]["quote"][0]["close"].insert(0, 120.)
            result = completed_daily_closes(node, "2026-11-13T05:58Z")
            self.assertEqual(result.observation_date.dt.strftime("%Y-%m-%d").tolist(), ["2026-11-12"])

    def test_fred_key_uses_workflow_environment_and_safe_secrets_fallback(self):
        import os
        from types import SimpleNamespace
        from tests.app_test_helpers import load_functions
        secrets = Mock()
        secrets.get.return_value = "desktop-key"
        ns = load_functions({"_fred_api_key"}, {"os":os, "st":SimpleNamespace(secrets=secrets)}, filename="data.py")
        with patch.dict(os.environ, {"FRED_API_KEY":"  workflow-key  "}):
            self.assertEqual(ns["_fred_api_key"](), "workflow-key")
            secrets.get.assert_not_called()
        with patch.dict(os.environ, {"FRED_API_KEY":""}):
            self.assertEqual(ns["_fred_api_key"](), "desktop-key")
            secrets.get.side_effect = RuntimeError("No secrets file")
            self.assertEqual(ns["_fred_api_key"](), "")

    def test_crypto_daily_boundary_is_utc_even_with_local_metadata(self):
        node = bar("2026-11-05", "America/New_York", "2026-11-06", "CRYPTOCURRENCY")
        node["timestamp"] = [int(pd.Timestamp(day).timestamp()) for day in
                             ["2026-11-05T00:00Z", "2026-11-06T00:00Z"]]
        node["indicators"]["quote"][0]["close"] = [100., 90.]
        frame = completed_daily_closes(node, "2026-11-06T01:00Z")
        self.assertEqual(frame.observation_date.dt.strftime("%Y-%m-%d").tolist(), ["2026-11-05"])

    def test_rolling_nikkei_window_retains_old_verified_history(self):
        from scripts.update_nikkei225_snapshot import save_snapshot
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nikkei.json"
            path.write_text(json.dumps({"records": [{"date":"2020-11-04", "close":24000},
                                                     {"date":"2026-11-04", "close":50000}]}))
            frame = pd.DataFrame({"observation_date": pd.to_datetime(["2026-11-04", "2026-11-05"]),
                                  "close": [50000, 49000]})
            save_snapshot(frame, path)
            self.assertEqual([row["date"] for row in json.loads(path.read_text())["records"]],
                             ["2020-11-04", "2026-11-04", "2026-11-05"])
            with_gap = pd.DataFrame({
                "observation_date": pd.to_datetime(["2026-11-03", "2026-11-06"]),
                "close": [49000, 48000],
            })
            self.assertTrue(save_snapshot(with_gap, path))
            updated = path.read_bytes()
            self.assertEqual(json.loads(updated)["records"], [
                {"date": "2020-11-04", "close": 24000},
                {"date": "2026-11-03", "close": 49000},
                {"date": "2026-11-04", "close": 50000},
                {"date": "2026-11-05", "close": 49000},
                {"date": "2026-11-06", "close": 48000},
            ])
            self.assertFalse(save_snapshot(frame, path))
            self.assertEqual(path.read_bytes(), updated)
            with self.assertRaisesRegex(ValueError, "No completed"):
                save_snapshot(frame.iloc[:0], path)
            self.assertEqual(path.read_bytes(), updated)



if __name__ == "__main__":
    unittest.main()
