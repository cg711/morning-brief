import json
from datetime import datetime, timedelta, timezone

import pytest

from morning_brief import budget_jobs
from morning_brief.config import ConfigError, Settings

NOW = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)  # 8:00 AM Central
SNAP = {"as_of": "2026-12-01", "categories": [{"name": "Groceries", "balance": 3.0}]}


def _claim_and_publish(conn, tmp_path, for_date, now):
    job = budget_jobs.create_job(conn, for_date, SNAP, 37.5, now)
    budget_jobs.claim(conn, now)
    assert budget_jobs.accept_report(conn, job, {"headline": "h"}, now)
    return job


def test_create_replaces_queued_same_date(conn):
    first = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    second = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    assert budget_jobs.get_job(conn, first) is None
    assert budget_jobs.get_job(conn, second)["status"] == "queued"


def test_create_refuses_while_claimed(conn):
    budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    assert budget_jobs.claim(conn, NOW) is not None
    with pytest.raises(budget_jobs.JobBusy):
        budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)


def test_create_refuses_while_speaking(conn, tmp_path):
    _claim_and_publish(conn, tmp_path, "2026-12-01", NOW)
    with pytest.raises(budget_jobs.JobBusy):
        budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)


def test_claim_returns_snapshot_not_factor(conn):
    job = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    result = budget_jobs.claim(conn, NOW)
    assert result == (job, SNAP)
    assert "unit_factor" not in json.dumps(result)
    assert "37.5" not in json.dumps(result)
    assert budget_jobs.claim(conn, NOW) is None


def test_claimable_count(conn):
    assert budget_jobs.claimable_count(conn, NOW) == 0
    budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    assert budget_jobs.claimable_count(conn, NOW) == 1
    budget_jobs.claim(conn, NOW)
    assert budget_jobs.claimable_count(conn, NOW) == 0
    # an expired claim counts as claimable again
    assert budget_jobs.claimable_count(conn, NOW + budget_jobs.CLAIM_TTL + timedelta(seconds=1)) == 1


def test_three_failed_attempts_stop_claims(conn):
    job = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    for n in range(3):
        started = NOW + timedelta(minutes=n * 10)
        assert budget_jobs.claim(conn, started + timedelta(seconds=1)) is not None
        out = budget_jobs.release_run(conn, started, started + timedelta(minutes=5), count_attempt=True)
    assert out == {"released": [], "failed": [job]}
    row = budget_jobs.get_job(conn, job)
    assert row["status"] == "failed" and row["snapshot_json"] is None
    assert budget_jobs.claimable_count(conn, NOW + timedelta(hours=1)) == 0


def test_release_ignores_claims_before_run_started(conn):
    budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    budget_jobs.claim(conn, NOW)
    out = budget_jobs.release_run(conn, NOW + timedelta(minutes=1), NOW + timedelta(minutes=2), count_attempt=True)
    assert out == {"released": [], "failed": []}


def test_accept_report_needs_claim(conn):
    job = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    assert not budget_jobs.accept_report(conn, job, {"headline": "h"}, NOW)
    budget_jobs.claim(conn, NOW)
    assert budget_jobs.accept_report(conn, job, {"headline": "h"}, NOW)
    row = budget_jobs.get_job(conn, job)
    assert row["status"] == "speaking" and json.loads(row["report_json"]) == {"headline": "h"}


def test_publish_nulls_snapshot_and_returns_older_same_date(conn, tmp_path):
    older = _claim_and_publish(conn, tmp_path, "2026-12-01", NOW)
    assert budget_jobs.mark_published(conn, older, audio_bytes=10, duration_s=1.0, now=NOW) == []
    newer = _claim_and_publish(conn, tmp_path, "2026-12-01", NOW + timedelta(hours=2))
    assert budget_jobs.mark_published(conn, newer, audio_bytes=10, duration_s=1.0,
                                      now=NOW + timedelta(hours=2)) == [older]
    assert budget_jobs.get_job(conn, older) is None
    row = budget_jobs.get_job(conn, newer)
    assert row["status"] == "published" and row["snapshot_json"] is None


def test_fail_nulls_snapshot(conn):
    job = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    budget_jobs.claim(conn, NOW)
    assert budget_jobs.fail(conn, job, "nope", NOW)
    row = budget_jobs.get_job(conn, job)
    assert row["status"] == "failed" and row["snapshot_json"] is None and row["problems"] == "nope"


def test_housekeeping_misses_yesterday_and_deletes_after_14_days(conn, tmp_path):
    stale = budget_jobs.create_job(conn, "2026-11-30", SNAP, 37.5, NOW - timedelta(days=1))
    old = _claim_and_publish(conn, tmp_path, "2026-11-10", NOW - timedelta(days=21))
    budget_jobs.mark_published(conn, old, audio_bytes=1, duration_s=1.0, now=NOW - timedelta(days=21))
    audio = budget_jobs.audio_path(tmp_path, old)
    audio.write_bytes(b"x")
    today = budget_jobs.create_job(conn, "2026-12-01", SNAP, 37.5, NOW)
    result = budget_jobs.housekeeping(conn, tmp_path, NOW)
    assert result == {"missed": [stale], "deleted": [old]}
    row = budget_jobs.get_job(conn, stale)
    assert row["status"] == "missed" and row["snapshot_json"] is None
    assert budget_jobs.get_job(conn, old) is None and not audio.exists()
    assert budget_jobs.get_job(conn, today)["status"] == "queued"


def test_audio_path(tmp_path):
    assert budget_jobs.audio_path(tmp_path, 7) == tmp_path / "7.mp3"


def test_budget_token_empty_disables():
    base = {"FEED_TOKEN": "f" * 40}
    assert not Settings.from_env(base).budget_enabled
    assert Settings.from_env({**base, "BUDGET_TOKEN": "b" * 40}).budget_enabled
    with pytest.raises(ConfigError):
        Settings.from_env({**base, "BUDGET_TOKEN": "short"})
