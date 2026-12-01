"""Budget analysis jobs posted by Budget Coach (a separate app) and written by the server writer.

A job carries a snapshot of the user's budget in UNITS and the unit factor (dollars per unit). The factor is stored
here so speech can say dollars, and must never be handed to the writer: claim() returns the snapshot only.
The snapshot is deleted as soon as the job ends (published, failed or missed); the report and factor are kept for
RETENTION, like the episode."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import TZ

CLAIM_TTL = timedelta(minutes=20)
MAX_CLAIM_ATTEMPTS = 3
RETENTION = timedelta(days=14)
GAVE_UP = "the writer failed 3 times on this budget analysis"
BUSY = ("claimed", "speaking")
_write_lock = threading.RLock()


class JobBusy(Exception):
    """A job for that date is being written or spoken right now."""


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def audio_path(directory: Path, job_id: int) -> Path:
    return Path(directory) / f"{job_id}.mp3"


def get_job(conn, job_id: int):
    return conn.execute("SELECT * FROM budget_jobs WHERE id = ?", (job_id,)).fetchone()


def create_job(conn, for_date: str, snapshot: dict, unit_factor: float, now: datetime) -> int:
    with _write_lock:
        marks = ",".join("?" * len(BUSY))
        busy = conn.execute(f"SELECT 1 FROM budget_jobs WHERE for_date = ? AND status IN ({marks})",
                            (for_date, *BUSY)).fetchone()
        if busy:
            raise JobBusy(for_date)
        conn.execute("DELETE FROM budget_jobs WHERE for_date = ? AND status = 'queued'", (for_date,))
        return conn.execute(
            "INSERT INTO budget_jobs (for_date, created_at, snapshot_json, unit_factor, status, updated_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?)",
            (for_date, _iso(now), json.dumps(snapshot), float(unit_factor), _iso(now))).lastrowid


def _release_expired(conn, now: datetime) -> None:
    conn.execute("UPDATE budget_jobs SET status = 'queued', claimed_at = NULL, updated_at = ? "
                 "WHERE status = 'claimed' AND claimed_at < ?", (_iso(now), _iso(now - CLAIM_TTL)))


def claimable_count(conn, now: datetime) -> int:
    """How many jobs claim() would hand out now (read-only; expired claims count as queued)."""
    return conn.execute(
        "SELECT COUNT(*) AS n FROM budget_jobs WHERE status = 'queued' OR (status = 'claimed' AND claimed_at < ?)",
        (_iso(now - CLAIM_TTL),)).fetchone()["n"]


def claim(conn, now: datetime) -> tuple[int, dict] | None:
    """The oldest queued job as (job_id, snapshot). Never the unit factor."""
    with _write_lock:
        _release_expired(conn, now)
        row = conn.execute("SELECT id, snapshot_json FROM budget_jobs WHERE status = 'queued' "
                           "ORDER BY created_at, id LIMIT 1").fetchone()
        if row is None:
            return None
        conn.execute("UPDATE budget_jobs SET status = 'claimed', claimed_at = ?, updated_at = ? WHERE id = ?",
                     (_iso(now), _iso(now), row["id"]))
        return row["id"], json.loads(row["snapshot_json"])


def release_run(conn, started_at: datetime, now: datetime, *, count_attempt: bool) -> dict:
    """A writer run that began at started_at ended without finishing: requeue the earliest job it claimed (claimed at
    or after started_at). The MAX_CLAIM_ATTEMPTS-th counted release fails the job for good."""
    released, failed = [], []
    with _write_lock:
        rows = conn.execute("SELECT id, claimed_at, claim_attempts FROM budget_jobs "
                            "WHERE status = 'claimed' AND claimed_at IS NOT NULL").fetchall()
        mine = sorted(((datetime.fromisoformat(r["claimed_at"]), r["id"], r) for r in rows
                       if datetime.fromisoformat(r["claimed_at"]) >= started_at), key=lambda m: (m[0], m[1]))
        for _, _, row in mine[:1]:
            attempts = row["claim_attempts"] + (1 if count_attempt else 0)
            if attempts >= MAX_CLAIM_ATTEMPTS:
                conn.execute("UPDATE budget_jobs SET status = 'failed', problems = ?, snapshot_json = NULL, "
                             "claimed_at = NULL, claim_attempts = ?, updated_at = ? WHERE id = ?",
                             (GAVE_UP, attempts, _iso(now), row["id"]))
                failed.append(row["id"])
            else:
                conn.execute("UPDATE budget_jobs SET status = 'queued', claimed_at = NULL, claim_attempts = ?, "
                             "updated_at = ? WHERE id = ?", (attempts, _iso(now), row["id"]))
                released.append(row["id"])
    return {"released": released, "failed": failed}


def accept_report(conn, job_id: int, report: dict, now: datetime) -> bool:
    with _write_lock:
        return conn.execute("UPDATE budget_jobs SET status = 'speaking', report_json = ?, problems = NULL, "
                            "updated_at = ? WHERE id = ? AND status = 'claimed'",
                            (json.dumps(report), _iso(now), job_id)).rowcount == 1


def fail(conn, job_id: int, reason: str, now: datetime) -> bool:
    with _write_lock:
        return conn.execute("UPDATE budget_jobs SET status = 'failed', problems = ?, snapshot_json = NULL, "
                            "claimed_at = NULL, updated_at = ? WHERE id = ? AND status IN ('queued', 'claimed', "
                            "'speaking')", (reason, _iso(now), job_id)).rowcount == 1


def begin_render(conn, job_id: int, now: datetime) -> bool:
    with _write_lock:
        return conn.execute("UPDATE budget_jobs SET render_attempts = render_attempts + 1, updated_at = ? "
                            "WHERE id = ? AND status = 'speaking'", (_iso(now), job_id)).rowcount == 1


def speaking_jobs(conn) -> list:
    return conn.execute("SELECT id, render_attempts FROM budget_jobs WHERE status = 'speaking' ORDER BY id").fetchall()


def mark_published(conn, job_id: int, *, audio_bytes: int, duration_s: float, now: datetime) -> list[int]:
    """Publish job_id; delete (and return the ids of) older published jobs for the same date. The caller removes
    their audio files."""
    with _write_lock:
        row = get_job(conn, job_id)
        conn.execute("UPDATE budget_jobs SET status = 'published', snapshot_json = NULL, audio_bytes = ?, "
                     "duration_s = ?, published_at = ?, updated_at = ? WHERE id = ?",
                     (audio_bytes, duration_s, _iso(now), _iso(now), job_id))
        older = [r["id"] for r in conn.execute(
            "SELECT id FROM budget_jobs WHERE for_date = ? AND status = 'published' AND id != ?",
            (row["for_date"], job_id))]
        for old in older:
            conn.execute("DELETE FROM budget_jobs WHERE id = ?", (old,))
        return older


def published(conn, since: datetime | None = None) -> list:
    if since is None:
        return conn.execute("SELECT * FROM budget_jobs WHERE status = 'published' "
                            "ORDER BY published_at DESC").fetchall()
    return conn.execute("SELECT * FROM budget_jobs WHERE status = 'published' AND published_at >= ? "
                        "ORDER BY published_at DESC", (_iso(since),)).fetchall()


def housekeeping(conn, audio_dir: Path, now: datetime) -> dict:
    """Jobs still waiting from an earlier day are missed; finished rows older than RETENTION go, with their audio."""
    today = now.astimezone(TZ).date().isoformat()
    with _write_lock:
        missed = [r["id"] for r in conn.execute(
            "SELECT id FROM budget_jobs WHERE status IN ('queued', 'claimed') AND for_date < ?", (today,))]
        for job_id in missed:
            conn.execute("UPDATE budget_jobs SET status = 'missed', snapshot_json = NULL, claimed_at = NULL, "
                         "updated_at = ? WHERE id = ?", (_iso(now), job_id))
        # speech that never finished on an earlier day (a crash mid-render): end it instead of leaving it speaking
        conn.execute("UPDATE budget_jobs SET status = 'failed', problems = 'speech never finished', "
                     "snapshot_json = NULL, updated_at = ? WHERE status = 'speaking' AND for_date < ?",
                     (_iso(now), today))
        deleted = [r["id"] for r in conn.execute(
            "SELECT id FROM budget_jobs WHERE status IN ('published', 'failed', 'missed') AND updated_at < ?",
            (_iso(now - RETENTION),))]
        for job_id in deleted:
            conn.execute("DELETE FROM budget_jobs WHERE id = ?", (job_id,))
            audio_path(audio_dir, job_id).unlink(missing_ok=True)
    return {"missed": missed, "deleted": deleted}
