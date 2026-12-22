"""Refresh only lagging source families with their existing validated collectors.

The workflow publishes validated observations and the before/after audit.
"""
import json
import argparse
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
FAMILIES = {
    "update_chart_fallbacks.py": {"GC=F", "SI=F", "china_2y", "china_10y"},
    "macro_platform.crypto_closes": {"BTC-USD", "ETH-USD"},
    "update_us_index_cot.py": {"CFTC_ES_LEV_SHORT", "CFTC_NQ_LEV_SHORT"},
    "update_bank_ah.py": {"BANK_AH_ABC", "BANK_AH_ICBC", "BANK_AH_CCB"},
    "update_move_index.py": {"MOVE"},
    "update_dealer_gamma.py": {"SPX_GEX"},
    "update_dxy_snapshot.py": {"DX-Y.NYB"},
    "update_jpy_implied_vol.py": {"USDJPY_3M_ATM_SAXO"},
    "update_eurusd_1m_atm.py": {"EURUSD_1M_MINKABU", "USDJPY_1M_MINKABU"},
    "update_topix_snapshot.py": {"TOPIX"},
    "update_japan_3m.py": {"MOF_TBILL_3M_AVERAGE_AUCTION"},
    "update_jpy_risk_reversal.py": {"USDJPY_1M_25D_RR_SAXO"},
    "update_jpy_option_history.py": {"USDJPY_3M_IV_QCAM"},
    "update_cftc_yen.py": {"CFTC_JPY_NONCOMM_NET"},
    "update_copper_tcrc.py": {"tc_usd_dmt", "rc_cents_lb"},
    "update_japan_corridor.py": {"JP_CORRIDOR_DEPOSIT", "JP_CORRIDOR_LOAN", "JP_CORRIDOR_TONA", "JP_CORRIDOR_REPO"},
    "sync_fred_verified_cache.py": {"^NDX", "OVXCLS", "DCOILBRENTEU", "DCOILWTICO", "VXNCLS", "IORB", "EFFR", "SOFR", "RRPONTSYAWARD", "DGS3MO", "DGS2", "DGS10", "DGS30",
        "DFII5", "DFII10", "T10YIE", "WALCL", "WRESBAL", "RRPONTSYD", "SRFTSYD", "VIXCLS", "VXVCLS", "SP500", "GVZCLS",
        "FORTREASPOS42609", "FORLTTREASPOS42609", "FORLTTREASNET42609", "FORLTTREASVALCHG42609"},
    "update_usdhkd_snapshot.py": {"HKD=X"},
    "update_yen_market.py": {"JPY=X"},
    "update_japan_gov_yields.py": {"japan_2y", "japan_10y", "japan_30y"},
    "update_correlation_snapshot.py": {"COR1M", "COR3M"},
    "update_copper_snapshot.py": {"HG=F", "CL=F", "comex_stock_t", "lme_stock_t", "lme_3m_usd_t"},
    "update_us_equity_snapshot.py": {"SPX", "RSP"},
    "update_china_equity_snapshot.py": {"000300", "000852", "932000"},
    "update_hk_market_daily.py": {"0700.HK", "0388.HK", "^HSI", "HSTECH"},
    "update_hkma_daily_snapshot.py": {"hibor_overnight", "hibor_1m", "hibor_3m", "disc_win_base_rate", "closing_balance"},
    "update_hkma_snapshot.py": {"m2_hkd", "m3_hkd", "aggr_balance_bf_disc_win", "outstanding_efbn",
        "ow_lb_bf_disc_win", "mb_bf_disc_win_total"},
    "sync_tga_daily_snapshot.py": {"TGA_DAILY"},
    "update_vixeq_snapshot.py": {"VIXEQ"},
    "update_tail_risk_snapshot.py": {"SKEW", "VVIX", "VVIX_TERM", "VIX9D", "DSPX"},
    "update_spx_put_call_snapshot.py": {"SPX_PCR", "INDEX_PCR", "EQUITY_PCR", "ETP_PCR", "TOTAL_PCR"},
    "update_nikkei225_snapshot.py": {"^N225"},
    "update_srf_usage.py": {"SRF_USAGE"},
    "update_ai_cds_snapshot.py": {"CDX_HY5", "CDX_IG5", "NVIDIA_CDS_5Y", "SN_AMD_CDS_5Y", "SN_ALPHABET_CDS_5Y",
                                  "SN_MICROSOFT_CDS_5Y", "SN_AMAZON_CDS_5Y", "SN_ORACLE_CDS_5Y", "SN_BROADCOM_CDS_5Y", "SN_COREWEAVE_CDS_5Y"},
}


def recovery_plan(report):
    # A temporarily unreachable probe or missing stored snapshot also deserves
    # its validated collector. Live-only feeds without a writer are excluded.
    retry = {row["id"] for row in report["sources"]
             if row["status"] in ("pipeline_lag", "unverified", "live_only")}
    # Fresh close may be delayed at one transport, or the dated report may
    # arrive during the run. Retry only the risk-chart families in this case.
    risk_ids = set().union(*(FAMILIES[name] for name in (
        "update_move_index.py", "update_dealer_gamma.py", "update_correlation_snapshot.py",
        "update_vixeq_snapshot.py", "update_tail_risk_snapshot.py", "update_spx_put_call_snapshot.py",
        "update_us_index_cot.py", "update_eurusd_1m_atm.py"))) | {"VIXCLS","VXNCLS","VXVCLS","OVXCLS","SP500","DGS10"}
    retry.update(row["id"] for row in report["sources"] if row["id"] in risk_ids
                 and row["status"] in ("awaiting_publication", "source_behind_repository"))
    jobs = [(script, sorted(retry.intersection(sources))) for script, sources in FAMILIES.items()
            if retry.intersection(sources)]
    covered = set().union(*(FAMILIES.values()))
    unhandled = sorted(row["id"] for row in report["sources"]
                       if row["status"] == "pipeline_lag" and row["id"] not in covered)
    return jobs, unhandled


def recover(report, run=subprocess.run):
    jobs, unhandled = recovery_plan(report)
    def refresh(item):
        script, sources = item
        print("Refresh observed lag or unavailable source:", script, sources, flush=True)
        try:
            command = ([sys.executable, "-m", script] if script.startswith("macro_platform.")
                       else [sys.executable, str(ROOT/"scripts"/script)])
            run(command, cwd=ROOT, check=True, timeout=240)
            return {"script": script, "sources": sources, "status": "collector_completed"}
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            print("Collector did not complete; retaining its last-good snapshot:", type(error).__name__, flush=True)
            return {"script": script, "sources": sources, "status": "collector_failed", "error": str(error)}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(refresh, jobs))
    for key in unhandled:
        print("ERROR: lagging source has no recovery collector:", key, flush=True)
    return {"collectors": results, "unhandled_pipeline_lag": unhandled}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report")
    parser.add_argument("--output", default="source_recovery.json")
    args = parser.parse_args()
    result = recover(json.loads(Path(args.report).read_text()))
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

