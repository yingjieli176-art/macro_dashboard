from types import SimpleNamespace
from unittest.mock import Mock, patch
import html

import pandas as pd

from app_test_helpers import load_functions
from macro_platform import equity_drawdown, us_index_cot


def test_missing_guide_cannot_hide_chart_source():
    markdown = Mock()
    module = SimpleNamespace(CHART_PARAMETER_GUIDES={})
    reload = Mock(return_value=module)
    ns = load_functions({"add_sources"}, {
        "_parameter_guide": module, "importlib": SimpleNamespace(reload=reload),
        "st": SimpleNamespace(markdown=markdown), "html": html,
        "readable_display_text": str,
    })
    ns["add_sources"]([("CFTC", us_index_cot.REPORT_URL)], "us_index_cot")
    reload.assert_called_once_with(module)
    assert us_index_cot.REPORT_URL in markdown.call_args.args[0]


def test_open_equity_chart_adds_only_newer_closes_and_preserves_history():
    saved = pd.DataFrame({"observation_date": pd.to_datetime(["2026-11-27", "2026-11-30"]),
                          "close": [100.0, 101.0]})
    recent = pd.DataFrame({"observation_date": pd.to_datetime(["2026-11-30", "2026-12-01"]),
                           "close": [1.0, 102.0]})
    with patch.object(equity_drawdown, "completed_us_date", return_value=pd.Timestamp("2026-12-01")), \
         patch.object(equity_drawdown, "load_equity_history", return_value=saved), \
         patch.object(equity_drawdown, "_fetch_recent_equity", return_value=recent):
        result = equity_drawdown.load_current_equity_history("SPX")
    assert result.close.tolist() == [100.0, 101.0, 102.0]


def test_open_cot_chart_preserves_official_dates_during_partial_refresh():
    saved = {"ES": [{"observation_date": "2026-11-24", "short": 100}],
             "NQ": [{"observation_date": "2026-11-24", "short": 50}]}
    new = pd.DataFrame([{"observation_date": "2026-12-01", "short": 90}])
    with patch.object(us_index_cot, "load_positions", return_value=saved.copy()), \
         patch.object(us_index_cot, "date") as clock, \
         patch.object(us_index_cot, "_fetch_live_positions", side_effect=[new, pd.DataFrame()]):
        clock.today.return_value = pd.Timestamp("2026-12-05").date()
        result = us_index_cot.load_current_positions()
    assert result["ES"] == saved["ES"] + new.to_dict("records")
    assert result["NQ"] == saved["NQ"]
