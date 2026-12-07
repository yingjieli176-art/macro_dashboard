from copy import deepcopy

from scripts.publish_source_refresh import report_has_new_information


def test_same_day_audit_metadata_does_not_trigger_deployment():
    previous = {"checked_at": "2026-12-02T01:00:00Z", "sources": [
        {"id": "DGS10", "repository_latest": "2026-11-30", "status": "at_source_latest"}
    ]}
    new = deepcopy(previous)
    new["checked_at"] = "2026-12-02T02:00:00Z"
    new["sources"][0]["checked_at"] = new["checked_at"]
    assert not report_has_new_information(previous, new)
    new["sources"][0]["source_latest"] = "2026-12-01"
    assert report_has_new_information(previous, new)


def test_unchanged_observations_publish_a_new_six_hour_verification():
    previous = {"checked_at": "2026-12-07T00:30:00Z", "sources": []}
    current = dict(previous, checked_at="2026-12-07T06:30:00Z")
    assert report_has_new_information(previous, current)
