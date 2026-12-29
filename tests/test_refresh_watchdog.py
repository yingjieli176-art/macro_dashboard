from datetime import datetime, timezone
import unittest

from scripts.check_refresh_watchdog import decision, due_slot


def utc(s):
    return datetime.fromisoformat(s.replace("Z","+00:00"))


def run(created_at, status="completed", conclusion="success"):
    return {"id": 1, "created_at": created_at, "status": status, "conclusion": conclusion}


class RefreshWatchdogTests(unittest.TestCase):
    def test_slots_and_grace(self):
        self.assertEqual(due_slot(utc("2026-12-29T01:36:00Z")), utc("2026-12-28T22:17:00Z"))
        self.assertEqual(due_slot(utc("2026-12-29T01:37:00Z")), utc("2026-12-29T01:17:00Z"))
        self.assertEqual(due_slot(utc("2026-12-29T04:47:00Z")), utc("2026-12-29T04:17:00Z"))

    def test_missing_slot_needs_dispatch(self):
        self.assertEqual(decision([run("2026-12-29T01:18:00Z")], utc("2026-12-29T04:47:00Z"))[0], "dispatch")
        self.assertEqual(decision([], utc("2026-12-29T04:47:00Z"))[0], "dispatch")

    def test_recent_completed_or_failed_is_not_a_missing_trigger(self):
        for conclusion in ("success", "failure"):
            self.assertEqual(decision([run("2026-12-29T04:19:00Z", conclusion=conclusion)], utc("2026-12-29T04:47:00Z"))[0], "present")

    def test_pending_run_prevents_duplicate(self):
        for status in ("queued", "in_progress", "waiting"):
            self.assertEqual(decision([run("2026-12-29T01:18:00Z", status=status)], utc("2026-12-29T04:47:00Z"))[0], "active")

    def test_recent_manual_run_satisfies_slot(self):
        self.assertEqual(decision([run("2026-12-29T04:10:00Z")], utc("2026-12-29T04:47:00Z"))[0], "present")


if __name__ == "__main__":
    unittest.main()
