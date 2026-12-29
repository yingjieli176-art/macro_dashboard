"""Guard stable runtime against obsolete GitHub Actions auto-patching it.

This is a structural workflow regression test, not a network test.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

RETIRED_MIGRATIONS = (
    "switch-hk-money-to-yoy.yml",
    "extend-hk-money-yoy-history.yml",
    "upgrade-hk-chart5-2-daily.yml",
    "upgrade-us-tga-freshness.yml",
    "add-hk-market-history-fallback.yml",
    "add-hsi-to-hk-overlays.yml",
    "refine-hk-money-trend-momentum.yml",
    "migrate-chart5-platform-core.yml",
    "add-us-equity-risk-chart.yml",
)
OFFICIAL_REFRESHES = (
    "update-move-index.yml",
    "update-dealer-gamma.yml",
    "update-jpy-implied-vol.yml",
    "update-hkma-daily-snapshot.yml",
    "update-hkma-snapshot.yml",
    "update-hkma-base-rate-history.yml",
    "update-hk-market-daily.yml",
    "update-copper-snapshot.yml",
    "sync-fred-verified-cache.yml",
    "sync-tga-official-snapshot.yml",
    "update-vixeq-snapshot.yml",
    "update-correlation-snapshot.yml",
    "update-tail-risk-snapshot.yml",
    "update-spx-put-call.yml",
    "update-hstech-snapshot.yml",
    "update-usdhkd-snapshot.yml",
    "update-censtat-money-supply.yml",
    "update-hkma-monetary-base-history.yml",
)


def workflow_events(filename):
    """Extract top-level events, ignoring in-job 'on'/'schedule' strings."""
    content = (WORKFLOWS / filename).read_text(encoding="utf-8")
    match = re.search(r"(?m)^on:\s*\n(.*?)(?=^[A-Za-z_][\w-]*:|\Z)", content, re.S | re.M)
    if match is None:
        raise AssertionError(f"No workflow trigger block: {filename}")
    events = set()
    for line in match.group(1).splitlines():
        event = re.match(r"^  ([a-z][\w_-]*):", line)
        if event:
            events.add(event.group(1))
    return events, content


class WorkflowSafetyTests(unittest.TestCase):
    def test_three_hour_schedule_covers_every_reusable_collector_once(self):
        master = "dashboard-refresh.yml"
        events, content = workflow_events(master)
        self.assertEqual(events, {"schedule", "push", "workflow_dispatch"})
        self.assertEqual(re.findall(r"cron: '([^']+)'", content), ["17 1-22/3 * * *"])
        calls = re.findall(r"uses: \./\.github/workflows/(\S+)", content)
        reusable = set()
        for path in WORKFLOWS.glob("*.yml"):
            triggers, _ = workflow_events(path.name)
            if path.name not in {master, "dashboard-refresh-watchdog.yml"}:
                self.assertNotIn("schedule", triggers, path.name)
            if "workflow_call" in triggers:
                reusable.add(path.name)
                self.assertEqual(triggers, {"workflow_call", "workflow_dispatch"})
        self.assertCountEqual(calls, reusable)
        watchdog_events, watchdog = workflow_events("dashboard-refresh-watchdog.yml")
        self.assertEqual(watchdog_events, {"schedule", "workflow_dispatch"})
        self.assertIn("actions: write", watchdog)
        self.assertIn("scripts/check_refresh_watchdog.py", watchdog)
        self.assertIn("ops/refresh-request.json", content)
        self.assertIn("needs: [all-source-freshness]", content)
        self.assertIn("ref: main", workflow_events("all-source-freshness.yml")[1])

    def test_serialized_hkma_writers_checkout_the_latest_main_after_queueing(self):
        for name in ("update-hkma-snapshot.yml", "update-hkma-monetary-base-history.yml"):
            content = (WORKFLOWS / name).read_text()
            self.assertIn("group: hkma-monetary-statistics-data", content)
            self.assertIn("cancel-in-progress: false", content)
            self.assertIn("ref: main", content)

    def test_every_runtime_code_patcher_is_manual_only(self):
        for path in WORKFLOWS.glob("*.yml"):
            content = path.read_text()
            if re.search(r"git add[^\n]*(?:app\.py|macro_platform/|data\.py)", content):
                with self.subTest(workflow=path.name):
                    events, _ = workflow_events(path.name)
                    self.assertEqual(events, {"workflow_dispatch"})

    def test_completed_migrations_cannot_be_dispatched_again(self):
        for name in RETIRED_MIGRATIONS:
            with self.subTest(workflow=name):
                self.assertFalse((WORKFLOWS / name).exists())

    def test_verified_data_updaters_remain_scheduled_and_do_not_write_app_code(self):
        for name in OFFICIAL_REFRESHES:
            with self.subTest(workflow=name):
                events, content = workflow_events(name)
                self.assertIn("workflow_call", events, name)
                self.assertIn("workflow_dispatch", events, name)
                self.assertIn("data_snapshots/", content)
                self.assertNotRegex(
                    content, r"(?m)^\s*git add\s+(?:app\.py|data\.py|macro_platform/)",
                )
                self.assertNotIn("python scripts/apply_hk_freshness_v3.py", content)

    def test_snapshot_publishers_retry_without_force_pushing(self):
        for name in OFFICIAL_REFRESHES:
            with self.subTest(workflow=name):
                content = (WORKFLOWS / name).read_text()
                self.assertIn("bash scripts/push_snapshot.sh", content)
        helper = (ROOT / "scripts/push_snapshot.sh").read_text()
        self.assertIn("git rebase origin/main", helper)
        self.assertNotIn("--force", helper)

    def test_runtime_contract_is_not_accidentally_removed(self):
        app = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("CHART_BUILD = ", app)
        for number in range(1, 16):
            self.assertIn(f"render_macro_chart_{number}(", app)
        self.assertIn("_macro_snapshot_revision", app)
        self.assertIn("_safe_hk_bundle", app)
        self.assertIn("_build_macro_figures_parallel", app)
        data = (ROOT / "data.py").read_text(encoding="utf-8")
        self.assertIn("parse_dts_tga_rows", data)
        self.assertIn("read_verified_tga_snapshot", data)

    def test_initial_date_findings_do_not_skip_recovery_or_final_strict_checks(self):
        content = (WORKFLOWS / 'viewport-axis-regression.yml').read_text()
        initial = content.split('- name: Verify raw dates and compare all 17 charts with live sources', 1)[1].split('- name: Refresh confirmed lag', 1)[0]
        self.assertIn('continue-on-error: true', initial)
        self.assertIn('|| audit_status=$?', initial)
        self.assertIn('--output all_source_freshness_before.json', initial)
        final = content.split('- name: Verify dates again after source refreshes', 1)[1].split('- uses: actions/upload-artifact', 1)[0]
        self.assertNotIn('continue-on-error', final)
        self.assertIn('--output all_source_freshness.json --strict', final)
        self.assertIn('--retry-from all_source_freshness_before.json', final)
        self.assertIn('test "$audit_status" -eq 0 && test "$probe_status" -eq 0', final)


if __name__ == "__main__":
    unittest.main()

