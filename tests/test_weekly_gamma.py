import json
import os
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from app_test_helpers import builders, frame
from macro_platform.weekly_gamma import API_URL, SERIES, aggregate_weekly
from scripts import update_weekly_gamma as updater


MONDAY = date(2026, 11, 23)
FRIDAY = date(2026, 11, 27)


def row(expiry, exposure=1e10, symbol="SPX"):
    return dict(date=MONDAY.isoformat(), expiration_date=expiry,
                gamma_exposure=exposure, underlying_price=1000, underlying_ticker=symbol)


def page(*rows, cursor=None):
    payload = {"status": "OK", "results": list(rows)}
    if cursor is not None:
        payload["next_url"] = cursor
    return Mock(status_code=200, json=Mock(return_value=payload))


class WeeklyGammaTests(unittest.TestCase):
    def test_both_weekly_series_use_r5_with_their_own_observation_dates(self):
        ns = builders()
        ns["get_fred_series"] = lambda key: frame(["2026-11-23"], key, [20])
        ns["_weekly_gamma"].load_weekly_snapshot = lambda: {
            "SPX": frame(["2026-11-23"], "GEX_BN", [1.0]),
            "NDX": frame(["2026-11-24"], "GEX_BN", [-2.0]),
        }
        traces = {trace.name: trace for trace in ns["build_fig10"]("1Y").data}
        for symbol, day, value in [("SPX", "2026-11-23", 1.0), ("NDX", "2026-11-24", -2.0)]:
            trace = traces[SERIES[symbol]]
            self.assertEqual(trace.yaxis, "y6")
            self.assertEqual(list(pd.DatetimeIndex(trace.x).strftime("%Y-%m-%d")), [day])
            self.assertEqual(list(trace.y), [value])

    def test_signed_same_week_sum_includes_zero_dte_and_holiday_shift(self):
        rows = [row("2026-11-20"), row("2026-11-23", 3e10),
                row("2026-11-25", -2e10), row("2026-11-30")]
        self.assertEqual(aggregate_weekly(rows, FRIDAY), {"2026-11-23": 1.0})

    def test_incomplete_latest_day_and_duplicate_expiry_fail(self):
        valid = row("2026-11-23")
        for rows in ([valid, valid], [valid, row("2026-11-25", None)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                aggregate_weekly(rows, FRIDAY)

    def test_cursor_is_followed_and_original_params_are_not_reapplied(self):
        cursor = API_URL + "?cursor=second"
        session = Mock()
        rows = [row("2026-11-23"), row("2026-11-25")]
        session.get.side_effect = [page(rows[0], cursor=cursor), page(rows[1])]
        self.assertEqual(list(updater.fetch_rows(session, "SPX", MONDAY, FRIDAY)), rows)
        self.assertIsNone(session.get.call_args.kwargs["params"])
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

    def test_repeated_or_off_origin_cursor_stops_before_next_request(self):
        for cursor, calls in [(API_URL + "?cursor=loop", 2), ("https://example.org/?cursor=x", 1)]:
            with self.subTest(cursor=cursor):
                session = Mock()
                session.get.return_value = page(row("2026-11-23"), cursor=cursor)
                with self.assertRaises(ValueError):
                    list(updater.fetch_rows(session, "SPX", MONDAY, FRIDAY))
                self.assertEqual(session.get.call_count, calls)

    def test_empty_continuation_cannot_be_treated_as_complete(self):
        session = Mock()
        session.get.side_effect = [page(row("2026-11-23"), cursor=API_URL + "?cursor=next"), page()]
        with self.assertRaisesRegex(RuntimeError, "continuation"):
            list(updater.fetch_rows(session, "SPX", MONDAY, FRIDAY))

    def test_page_failure_preserves_failed_symbol_and_writes_verified_peer(self):
        prior = {"SPX": {"2026-11-20": 2.0}, "NDX": {"2026-11-20": 3.0}}
        cursor = API_URL + "?cursor=next"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "weekly_gex_daily.json"
            path.write_text(json.dumps(prior), encoding="utf-8")
            with (patch.object(updater, "SNAPSHOT", path),
                  patch.object(updater, "completed_date", return_value=FRIDAY),
                  patch.dict(os.environ, {"MASSIVE_API_KEY": "offline-test"}),
                  patch.object(updater.requests, "Session") as factory):
                session = factory.return_value.__enter__.return_value
                session.get.side_effect = [page(row("2026-11-23"), cursor=cursor),
                                           Mock(status_code=503), page(row("2026-11-23", symbol="NDX"))]
                with self.assertRaisesRegex(SystemExit, "SPX"):
                    updater.update()
            updated = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(updated["SPX"], prior["SPX"])
            self.assertEqual(updated["NDX"], {**prior["NDX"], "2026-11-23": 1.0})
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_validation_checks_both_symbols_without_creating_snapshot(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "weekly_gex_daily.json"
            with (patch.object(updater, "SNAPSHOT", path),
                  patch.object(updater, "completed_date", return_value=FRIDAY),
                  patch.dict(os.environ, {"MASSIVE_API_KEY": "offline-test"}),
                  patch.object(updater.requests, "Session") as factory):
                session = factory.return_value.__enter__.return_value
                session.get.side_effect = [page(row("2026-11-23")), page(row("2026-11-23", symbol="NDX"))]
                updater.update(MONDAY)
                self.assertEqual(session.get.call_count, 2)
                for call in session.get.call_args_list:
                    self.assertEqual(call.kwargs["params"]["limit"], 2)
            self.assertFalse(path.exists())
