"""Detect a missing 3-hour dashboard run and verify a replacement is registered."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import time

GRACE = timedelta(minutes=20)
EARLY = timedelta(minutes=15)
INTERVAL = timedelta(hours=3)
WORKFLOW = "dashboard-refresh.yml"


def utc_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def due_slot(now):
    """Beijing 00:17/03:17/...; allow 20 minutes for GitHub scheduling."""
    eligible = now.astimezone(timezone.utc) - GRACE
    slot = eligible.replace(minute=17, second=0, microsecond=0)
    slot -= timedelta(hours=(slot.hour - 1) % 3)
    if slot > eligible:
        slot -= INTERVAL
    return slot


def decision(runs, now):
    slot = due_slot(now)
    active = [r for r in runs if r.get("status") != "completed"]
    if active:
        latest = max(active, key=lambda r: utc_time(r["created_at"]))
        return "active", slot, latest
    latest = max(runs, key=lambda r: utc_time(r["created_at"]), default=None)
    if latest and utc_time(latest["created_at"]) >= slot - EARLY:
        return "present", slot, latest
    return "dispatch", slot, latest


def api(repo, suffix, *args):
    return subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/{suffix}", *args],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout


def runs(repo):
    payload = json.loads(api(repo, f"workflows/{WORKFLOW}/runs?branch=main&per_page=20"))
    return payload["workflow_runs"]


def report(message):
    print(message, flush=True)
    filename = os.environ.get("GITHUB_STEP_SUMMARY")
    if filename:
        with Path(filename).open("a", encoding="utf-8") as handle:
            handle.write(message + "\n\n")


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    initial = runs(repo)
    action, slot, latest = decision(initial, datetime.now(timezone.utc))
    report(f"Required refresh slot (UTC): {slot.isoformat()}; decision: {action}")
    if latest:
        report(f"Latest: {latest['html_url']} ({latest['status']}/{latest.get('conclusion')})")
    if action == "active":
        if datetime.now(timezone.utc) - utc_time(latest["created_at"]) > timedelta(hours=1):
            report("ERROR: refresh has been active for more than one hour; investigate without stacking another run.")
            return 1
        return 0
    if action == "present":
        if latest.get("conclusion") not in ("success", None):
            report("Run was triggered but completed unsuccessfully; check collector and source audit logs. Do not confuse failed source data with a missing trigger.")
        return 0

    # Recheck immediately before dispatch to avoid duplicating a delayed schedule.
    before = runs(repo)
    action, _, _ = decision(before, datetime.now(timezone.utc))
    if action != "dispatch":
        report(f"Recovery no longer needed: {action}")
        return 0
    known_ids = {r["id"] for r in before}
    api(repo, f"workflows/{WORKFLOW}/dispatches", "--method", "POST", "-f", "ref=main")
    for _ in range(12):
        time.sleep(5)
        registered = [r for r in runs(repo) if r["id"] not in known_ids]
        if registered:
            newest = max(registered, key=lambda r: utc_time(r["created_at"]))
            report(f"Verified replacement run registered: {newest['html_url']} ({newest['status']})")
            return 0
    report("ERROR: dispatch accepted but no new run was observed within 60 seconds; check Actions.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
