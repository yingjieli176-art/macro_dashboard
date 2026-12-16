from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import Mock, patch
import ast
from types import SimpleNamespace
import time

import pandas as pd
import plotly.graph_objects as go

from macro_platform.dashboard_layout import CHART_NUMBERING, MACRO_DISPLAY_NUMBER
from macro_platform.freshness_overview import figure_rows, source_rows
from scripts.probe_all_sources import check, jobs, fred
from scripts import sync_fred_verified_cache as sync


class FullFreshness(unittest.TestCase):
    def test_japan_cold_start_preserves_newer_snapshot_when_live_release_fails(self):
        from macro_platform import asia_rates as asia
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"japan.json"
            path.write_text(json.dumps({"records":[
                {"observation_date":"2021-01-04","japan_2y":.1,"japan_10y":.5},
                {"observation_date":"2026-10-21","japan_2y":1.1,"japan_10y":2.5}]}))
            with patch.object(asia,"JAPAN_SNAPSHOT",path), \
                 patch.object(asia,"_read_japan_csv",side_effect=TimeoutError) as get:
                asia.load_japan_gov_yields.clear()
                frame=asia.load_japan_gov_yields()
                self.assertEqual(frame.observation_date.max(),pd.Timestamp("2026-10-21"))
                self.assertEqual(frame.japan_10y.iloc[-1],2.5)
                self.assertAlmostEqual(frame.japan_10y_2y_pct.iloc[-1],1.4)
                self.assertEqual([call.args[0] for call in get.call_args_list], [asia.JAPAN_CURRENT_URL, asia.JAPAN_HISTORY_URL])
                # A scheduled replacement invalidates the same process cache.
                payload=json.loads(path.read_text());payload["records"][-1]["japan_10y"]=2.6
                path.write_text(json.dumps(payload)+" ")
                self.assertEqual(asia.load_japan_gov_yields().japan_10y.iloc[-1],2.6)
            asia.load_japan_gov_yields.clear()

    def test_reverse_repo_uses_only_completed_overnight_results_and_dollar_units(self):
        operations = [{"operationType": "Reverse Repo", "term": "Overnight", "auctionStatus": "Results",
                       "operationDate": f"2026-09-{day:02d}", "totalAmtAccepted": 237_000_000,
                       "details": [{"percentAwardRate": 3.75}]} for day in range(1,21)]
        for operation_type, term, status in (("Repo", "Overnight", "Results"),
                                              ("Reverse Repo", "Term", "Results"),
                                              ("Reverse Repo", "Overnight", "Announcement")):
            operations.append(dict(operations[0], operationType=operation_type, term=term, auctionStatus=status,
                                   operationDate="2026-10-01", totalAmtAccepted=999_000_000_000))
        payload={"repo":{"operations":operations}}
        amounts=sync._reverse_repo_frame(payload,"RRPONTSYD")
        rates=sync._reverse_repo_frame(payload,"RRPONTSYAWARD")
        self.assertEqual(amounts.date.max(),pd.Timestamp("2026-09-20"))
        self.assertAlmostEqual(amounts.value.iloc[-1],.237)
        self.assertEqual(rates.value.iloc[-1],3.75)
        payload["repo"]["operations"][0]["details"].append({"percentAwardRate":4.0})
        with self.assertRaises(ValueError):sync._reverse_repo_frame(payload,"RRPONTSYAWARD")

    def test_h41_reserve_balances_keeps_weekly_average_instead_of_wednesday_level(self):
        html="""<table><thead><tr><th rowspan="2">Reserve balances</th>
        <th>Averages of daily figures</th><th>Wednesday Oct 14, 2026</th></tr>
        <tr><th>Week ended Oct 14, 2026</th><th>Wednesday Oct 14, 2026</th></tr></thead>
        <tbody><tr><td>Reserve balances with Federal Reserve Banks</td><td>3022140</td><td>3030854</td></tr></tbody></table>
        <table><thead><tr><th>Assets, liabilities, and capital</th><th>Eliminations from consolidation</th>
        <th>Wednesday Oct 14, 2026</th></tr></thead>
        <tbody><tr><td>Total assets</td><td>0</td><td>6755639</td></tr></tbody></table>"""
        self.assertEqual(sync._h41_current_frame(html,"WRESBAL").value.iloc[0],3022140)
        self.assertEqual(sync._h41_current_frame(html,"WALCL").value.iloc[0],6755639)
        with self.assertRaises(ValueError):sync._h41_current_frame(html.replace("Week ended","Other"),"WRESBAL")

    def test_fred_api_fallback_keeps_dates_and_does_not_leak_request_details(self):
        frame=pd.DataFrame({"date":pd.to_datetime(["2026-10-20"]),"value":[4.]})
        with patch('scripts.probe_all_sources.get',side_effect=TimeoutError('export unavailable')), \
             patch.object(sync,'_fetch_api',return_value=frame):
            # A requests transport failure is handled, while arbitrary coding
            # errors must still remain errors rather than becoming success.
            import requests
            with patch('scripts.probe_all_sources.get',side_effect=requests.Timeout('export unavailable')):
                self.assertEqual(fred('T10YIE')[0],'2026-10-20')
        with patch('scripts.probe_all_sources.get',side_effect=requests.Timeout('export unavailable')), \
             patch.object(sync,'_fetch_api',side_effect=RuntimeError('secret-bearing-request-url')):
            row=check(('T10YIE',[2],'daily','2026-10-19',lambda:fred('T10YIE')))
        self.assertEqual(row['status'],'unverified')
        self.assertNotIn('secret-bearing',row['error'])

    def test_long_open_page_checks_revision_after_startup_window(self):
        source = Path(__file__).resolve().parents[1] / "app.py"
        node = next(n for n in ast.parse(source.read_text()).body
                    if isinstance(n,ast.FunctionDef) and n.name=="_poll_source_completion")
        node.decorator_list=[]
        state={"_source_watch_until":0,"_source_watch_revision":("old",),"_late_dashboard_jobs":{},
               "hk_5_range_time_window":"1M"}
        ui=SimpleNamespace(session_state=state,rerun=Mock())
        # A fresh CI VM can have a monotonic uptime below the 60s throttle.
        # Model an actually long-open page without depending on runner uptime.
        ns={"st":ui,"time":SimpleNamespace(monotonic=lambda:1000.),
            "_macro_snapshot_revision":lambda:("new",)}
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),"exec"),ns)
        ns["_poll_source_completion"]()
        ui.rerun.assert_called_once()
        self.assertEqual(state["hk_5_range_time_window"],"1M")
        ns["_poll_source_completion"]()
        ui.rerun.assert_called_once()

    def test_long_open_live_feeds_expire_without_a_snapshot_change(self):
        from test_dashboard_loading import load_helpers
        ns=load_helpers()
        with patch.object(ns["time"],"time",return_value=21600):before=ns["_macro_snapshot_revision"]()
        with patch.object(ns["time"],"time",return_value=43199):same=ns["_macro_snapshot_revision"]()
        with patch.object(ns["time"],"time",return_value=43200):after=ns["_macro_snapshot_revision"]()
        self.assertEqual(before,same)
        self.assertNotEqual(before,after)

    def test_market_keeps_automatic_refresh_and_retired_watchlist_is_absent(self):
        source=Path(__file__).resolve().parents[1]/"app.py"
        tree=ast.parse(source.read_text())
        self.assertNotIn("render_watchlists", {n.name for n in tree.body if isinstance(n, ast.FunctionDef)})
        clock = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                     and n.name == "_dashboard_refresh_clock")
        period = next(kw.value.value for kw in clock.decorator_list[0].keywords if kw.arg == "run_every")
        self.assertEqual(period, 6 * 3600)
        clock.decorator_list = []
        state = {}
        ui = SimpleNamespace(session_state=state, rerun=Mock())
        ns = {"st": ui, "time": SimpleNamespace(monotonic=Mock(side_effect=[0, 21599, 21600, 21601]))}
        exec(compile(ast.Module(body=[clock], type_ignores=[]), str(source), "exec"), ns)
        for _ in range(2):
            ns["_dashboard_refresh_clock"]()
        ui.rerun.assert_not_called()
        ns["_dashboard_refresh_clock"]()
        ns["_dashboard_refresh_clock"]()
        ui.rerun.assert_called_once()

    def test_inventory_covers_every_chart_and_previously_omitted_live_sources(self):
        config = jobs()
        self.assertEqual({c for _, charts, _, _, _ in config for c in charts}, set(MACRO_DISPLAY_NUMBER.values()))
        mapped = {row[0]: row[1] for row in config}
        yen_carry = MACRO_DISPLAY_NUMBER[16]
        relative_strength = MACRO_DISPLAY_NUMBER[4]
        for source in ("DGS10", "japan_10y", "JPY=X", "DX-Y.NYB"):
            self.assertIn(yen_carry, mapped[source])
        self.assertNotIn(yen_carry, mapped["DGS2"])
        self.assertNotIn(yen_carry, mapped["japan_2y"])
        self.assertIn(relative_strength, mapped["SP500"])
        self.assertIn(relative_strength, mapped["^N225"])
        self.assertEqual(mapped["WALCL"], [])
        self.assertEqual(mapped["WRESBAL"], [])
        self.assertEqual(mapped["RRPONTSYD"], [])
        self.assertTrue({"GC=F","SI=F","BTC-USD","ETH-USD","^N225","china_2y","japan_2y","GVZCLS"}
                        <= {row[0] for row in config})

    def test_source_reports_follow_chart_identities_across_layouts(self):
        cases = (
            (CHART_NUMBERING, [10, 25, 26, 15]),
            ("display_us_index_cot_25", [9, 24, 25, 14]),
            ("display_us_crossasset_vol_two_credit_jp_holdings_cn_24", [8, 23, 24, 13]),
            ("display_us_crossasset_vol_credit_jp_holdings_cn_23", [8, 22, 23, 12]),
            ("display_us_credit_jp_corridor_cn_21", [7, 20, 21, 11]),
            ("display_us_credit_jp_cn_20", [7, 19, 20, 10]),
            ("display_us_jp_cn_20", [20, 18, 19, 9]),
            ("display_us_jp_cn_19", [19, 17, 18, 9]),
        )
        ids = ["NVIDIA_CDS_5Y", "tc_usd_dmt", "BTC-USD", "japan_10y"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sources.json"
            for numbering, charts in cases:
                with self.subTest(numbering=numbering):
                    path.write_text(json.dumps({"chart_numbering": numbering, "sources": [
                        {"id": key, "charts": [chart], "status": "at_source_latest"}
                        for key, chart in zip(ids, charts)
                    ]}))
                    _, rows = source_rows(path)
                    self.assertEqual({row["源指标"]: row["图表"] for row in rows},
                                     dict(zip(ids, ["10", "25", "26", "15"])))

    def test_hibor_audit_uses_text_relay_when_direct_hkab_page_has_no_fixing(self):
        from scripts import probe_all_sources as probe
        direct = type("Response", (), {"text": "<html>Loading...</html>"})()
        relay = type("Response", (), {"text": """Rates as at 11:15a.m.
            Hong Kong Time on 2026-10-30.
            Overnight 2.77464
            3 Months 3.21256
            Historical Rates 2026"""})()
        with patch.object(probe, "get", side_effect=[direct, relay]):
            self.assertEqual(probe.hibor("hibor_3m")[0], "2026-10-30")

    def test_yahoo_rate_limit_uses_fresh_verified_snapshot_status(self):
        from scripts import probe_all_sources as probe
        with patch.object(probe, "yahoo", side_effect=RuntimeError("HTTP 429")), \
             patch.object(probe, "snapshot", return_value="2026-10-30"):
            result = probe.yahoo_with_snapshot("^N225", "nikkei225_daily.json", "close")
        self.assertEqual(result[0], "2026-10-30")
        self.assertEqual(result[2], "snapshot")
        job = ("^N225", [4, 14], "daily", "2026-10-30", lambda: result)
        row = probe.check(job)
        self.assertEqual(row["status"], "snapshot_verified")
        self.assertEqual(row["verification_method"], "snapshot")
        self.assertIn("429", row["live_probe_note"])

    def test_hkma_daily_page_parser_extracts_dated_rate_and_balance(self):
        from scripts.probe_all_sources import parse_hkma_daily_page
        page = """<div>Discount Window</div><div>Base Rate : 4.25%</div>
        <div>Closing Aggregate Balance (HK$) | 53,999 mn</div>
        <div>Date and Time : 18:30, 30/10/2026</div>"""
        self.assertEqual(parse_hkma_daily_page(page, "disc_win_base_rate"),
                         ("2026-10-30", 4.25))
        self.assertEqual(parse_hkma_daily_page(page, "closing_balance"),
                         ("2026-10-30", 53999.0))

    def test_hkma_daily_audit_walks_back_to_latest_published_business_day(self):
        from scripts import probe_all_sources as probe
        empty = type("Response", (), {"text": "<html>Loading...</html>"})()
        published = type("Response", (), {"text": """Discount Window Base Rate : 4.25%
            Closing Aggregate Balance | 53,999 mn
            Date and Time : 18:30, 30/10/2026"""})()
        with patch.object(probe, "get", side_effect=[empty, empty, published]) as source:
            observed, url = probe.hkma_daily_value(
                "closing_balance", today=pd.Timestamp("2026-11-02").date()
            )
        self.assertEqual(observed, "2026-10-30")
        self.assertIn("/2026/10/ms-20261030/", url)
        self.assertEqual(source.call_count, 3)

    def test_hkab_home_summary_parser_reads_latest_fixing(self):
        from scripts.update_hkma_daily_snapshot import parse_hkab_latest
        page = """Last update 2026-10-30
            HKAB HKD Interest Settlement Rates Highlights
            Overnight 2.77464
            1 Week 2.66923
            1 Month 2.70923
            3 Months 3.21256
            Exchange Rates Highlights"""
        row = parse_hkab_latest(page)
        self.assertEqual(row["end_of_date"], "2026-10-30")
        self.assertEqual(row["hibor_overnight"], 2.77464)
        self.assertEqual(row["hibor_3m"], 3.21256)

    def test_hibor_audit_uses_last_published_fixing_on_explicit_hkab_holiday(self):
        from scripts import probe_all_sources as probe
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            snapshots = root / "data_snapshots"
            snapshots.mkdir()
            (snapshots / "hkma_banking_liquidity_daily.json").write_text(json.dumps({
                "records": [{
                    "end_of_date": "2026-10-30",
                    "hibor_overnight": 2.65,
                    "hibor_3m": 3.21256,
                }]
            }))
            response = type("Response", (), {
                "text": "This is a non-working day. Please select another day."
            })()
            with patch.object(probe, "ROOT", root), patch.object(probe, "get", return_value=response):
                self.assertEqual(probe.hibor("hibor_overnight")[0], "2026-10-30")
                self.assertEqual(probe.hibor("hibor_3m")[0], "2026-10-30")

    def test_transport_failure_is_unverified_and_newer_source_is_not_green(self):
        def fail(): raise TimeoutError("source unavailable")
        row = check(("X", [1], "daily", "2026-10-19", fail))
        self.assertEqual(row["status"], "unverified")
        row = check(("X", [1], "daily", "2026-10-19", lambda: ("2026-10-20", "official")))
        self.assertEqual(row["status"], "pipeline_lag")

    def test_every_curve_including_derived_and_missing_chart_is_listed(self):
        fig = go.Figure(go.Scatter(x=pd.to_datetime(["2026-10-19","2026-10-20"]),
                                 y=[4.,None], name="10Y−2Y (R1)"))
        monthly = go.Figure(go.Scatter(x=pd.to_datetime(["2026-09-30"]), y=[1.], name="Balance"))
        balance = MACRO_DISPLAY_NUMBER[6]
        rows = figure_rows({3:fig, balance:monthly}, now="2026-10-21")
        self.assertEqual(len(rows),len(MACRO_DISPLAY_NUMBER))
        self.assertEqual(next(r for r in rows if r["图表"]==3)["实际观测日"],"2026-10-19")
        self.assertEqual(next(r for r in rows if r["图表"]==balance)["频率"],"月频")
        self.assertEqual(next(r for r in rows if r["图表"]==MACRO_DISPLAY_NUMBER[7])["状态"],"待恢复")

    def test_reference_guide_levels_are_not_dated_observations(self):
        fig=go.Figure(go.Scatter(x=["2026-10-20"],y=[7.8],name="USD/HKD"))
        for name in ("Strong-side CU 7.75","Linked Rate Center 7.80","Weak-side CU 7.85"):
            fig.add_trace(go.Scatter(x=["2026-10-21"],y=[7.8],name=name))
        chart = MACRO_DISPLAY_NUMBER[8]
        rows=[r for r in figure_rows({chart:fig}) if r["图表"]==chart]
        self.assertEqual([r["指标"] for r in rows],["USD/HKD"])

    def test_gvz_original_export_uses_named_value_column(self):
        text="DATE,GVZ\n"+"\n".join(f"{d:%m/%d/%Y},21.5" for d in pd.date_range(end="2026-10-20",periods=20))
        session=Mock();session.get.return_value=Mock(text=text)
        frame=sync._fetch_primary(session,"GVZCLS")
        self.assertEqual(frame.date.max(),pd.Timestamp("2026-10-20"))
        self.assertEqual(frame.value.iloc[-1],21.5)

    def test_hk_independent_series_do_not_drop_a_newer_completed_close(self):
        from macro_platform import hk_liquidity as hk
        def market(symbol,label,window):
            dates=pd.to_datetime(["2026-10-19","2026-10-20"]+([] if symbol=="HSTECH" else ["2026-10-21"]))
            return pd.DataFrame({"observation_date":dates,label:range(100,100+len(dates))})
        with patch.object(hk,"_market_history",side_effect=market):
            figures=hk.build_hk_liquidity_figures("1Y")
        for fig in (figures[0],figures[3]):
            for trace in fig.data:
                if trace.name.startswith("Tencent Price"):
                    self.assertEqual(max(pd.to_datetime(trace.x)),pd.Timestamp("2026-10-21"))
                if trace.name.startswith("HSTECH Index"):
                    # Outer calendar rows must not create an observation.
                    actual=[pd.Timestamp(d) for d,v in zip(trace.x,trace.y) if pd.notna(v)]
                    self.assertEqual(max(actual),pd.Timestamp("2026-10-20"))

