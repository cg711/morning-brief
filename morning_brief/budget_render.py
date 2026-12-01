"""Speak an accepted budget report in dollars (the writer only ever wrote units) and publish it to the Budget feed.
Runs on a background thread and shares the speech lock with every other episode, so only one Kokoro runs at a time."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime
from typing import Callable

from . import budget_jobs, budget_report, db, id3, music as music_mod, notify as notify_mod, pipeline, speech
from .config import Settings

log = logging.getLogger(__name__)
LOCK_WAIT_S = 30 * 60
LOCK_RETRY_S = 60
FAILED = ("Budget episode failed", "Open Morning Brief to see what went wrong.")


def day_label(for_date: str) -> str:
    d = date.fromisoformat(for_date)
    return f"{d.strftime('%A')}, {d.strftime('%B')} {d.day}"


def episode_title(for_date: str) -> str:
    d = date.fromisoformat(for_date)
    return f"Budget — {d.strftime('%A')}, {d.strftime('%b')} {d.day}"


def passages(report: dict, for_date: str, factor: float) -> list[str]:
    paragraphs = [p.strip() for p in budget_report.script_text(report, factor).split("\n\n") if p.strip()]
    return [f"Your budget brief for {day_label(for_date)}."] + paragraphs


def description(report: dict, factor: float) -> str:
    return budget_report.to_dollars(f"{report['headline']}\n\n{report['summary']}", factor, speech=False)


def render(settings: Settings, job_id: int, *, synthesize: Callable | None = None,
           now: Callable[[], datetime] = pipeline.utc_now, lock_wait_s: float = LOCK_WAIT_S,
           lock_retry_s: float = LOCK_RETRY_S, sleep: Callable[[float], None] = time.sleep,
           notify: Callable | None = None) -> str:
    """Speak and publish one job. 'ready', 'failed', or 'gone' (deleted / not speaking)."""
    synthesize = synthesize or (speech.fake_synthesize if settings.fake_speech else speech.synthesize)
    notify = notify or notify_mod.send
    conn = None
    try:
        conn = db.connect(settings.db_path)
        waited = 0.0
        while True:
            try:
                with pipeline.run_lock(settings):
                    status = _render_locked(settings, conn, job_id, synthesize, now)
                    break
            except pipeline.RunInProgress:
                if waited >= lock_wait_s:
                    budget_jobs.fail(conn, job_id, "speech lock busy for 30 minutes", now())
                    status = "failed"
                    break
                sleep(lock_retry_s)
                waited += lock_retry_s
    except Exception as exc:
        log.exception("budget job %s: render crashed", job_id)
        if conn is not None:
            try:
                budget_jobs.fail(conn, job_id, f"speech failed: {type(exc).__name__}", now())
            except Exception:
                log.exception("budget job %s: could not mark failed", job_id)
        status = "failed"
    finally:
        if conn is not None:
            conn.close()
    if status == "failed":
        try:
            notify(settings, *FAILED, ["warning"])
        except Exception:
            log.exception("budget job %s: failure push failed", job_id)
    return status


def _render_locked(settings: Settings, conn, job_id: int, synthesize: Callable, now: Callable) -> str:
    row = budget_jobs.get_job(conn, job_id)
    if row is None or row["status"] != "speaking" or not row["report_json"]:
        return "gone"
    if not budget_jobs.begin_render(conn, job_id, now()):
        return "gone"
    report = json.loads(row["report_json"])
    final = budget_jobs.audio_path(settings.budget_dir, job_id)
    audio = synthesize(passages(report, row["for_date"], row["unit_factor"]), settings.voice, settings.models_dir,
                       music_mod.stings(settings, speech.SAMPLE_RATE))
    mp3, _ = id3.try_tag(audio.mp3, title=episode_title(row["for_date"]), chapters=[], duration=audio.duration)
    settings.budget_dir.mkdir(parents=True, exist_ok=True)
    partial = final.with_name(final.name + ".tmp")
    partial.write_bytes(mp3)
    os.replace(partial, final)
    for old in budget_jobs.mark_published(conn, job_id, audio_bytes=len(mp3), duration_s=audio.duration, now=now()):
        budget_jobs.audio_path(settings.budget_dir, old).unlink(missing_ok=True)
    log.info("budget job %s published: %.0f s of audio", job_id, audio.duration)
    return "ready"


def start(settings: Settings, job_id: int, **kwargs) -> threading.Thread:
    thread = threading.Thread(target=render, args=(settings, job_id), kwargs=kwargs,
                              name=f"budget-render-{job_id}", daemon=True)
    thread.start()
    return thread


def resume(settings: Settings, conn, **kwargs) -> list[threading.Thread]:
    """A restart left these jobs in 'speaking'. A job whose render had already started (render_attempts >= 1) is
    likely what killed the process: fail it rather than loop. Speak the rest again, one after another."""
    ids = []
    for row in budget_jobs.speaking_jobs(conn):
        if row["render_attempts"] >= 1:
            budget_jobs.fail(conn, row["id"], "interrupted during speech", pipeline.utc_now())
        else:
            ids.append(row["id"])
    if not ids:
        return []

    def target():
        for job_id in ids:
            render(settings, job_id, **kwargs)
    thread = threading.Thread(target=target, name="budget-resume", daemon=True)
    thread.start()
    log.info("resuming speech for budget jobs %s", ids)
    return [thread]
