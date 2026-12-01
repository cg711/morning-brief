"""Budget routes: Budget Coach posts jobs and reads results (X-Budget-Token); the writer claims a job's snapshot and
submits its report (WORKER_TOKEN). Every route 404s while BUDGET_TOKEN is empty. Nothing a WORKER_TOKEN holder can
reach ever includes the unit factor."""
from __future__ import annotations

import json
import logging
import secrets
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import budget_jobs, budget_render, budget_report, podcast

log = logging.getLogger(__name__)

FEED_DAYS = 2
JOB_MAX_BYTES = 2 * 1024 * 1024
REPORT_MAX_BYTES = 256 * 1024


async def _body(request: Request, limit: int) -> bytes | None:
    """The request body, or None when it is over `limit` bytes."""
    try:
        if int(request.headers.get("content-length", "0")) > limit:
            return None
    except ValueError:
        pass
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return body


def _duration(seconds) -> str:
    total = round(seconds or 0)
    return f"{total // 60}:{total % 60:02d}"


def make_router(*, settings, conn, clock, check_worker, start_render, templates=None, check_token=None) -> APIRouter:
    router = APIRouter()

    def episode(row, *, full: bool = False) -> dict:
        report = json.loads(row["report_json"])
        factor = row["unit_factor"]
        d = lambda text: budget_report.to_dollars(text, factor, speech=False)  # noqa: E731
        version = int(datetime.fromisoformat(row["updated_at"]).timestamp())
        out = {"id": row["id"], "title": budget_render.episode_title(row["for_date"]),
               "headline": d(report["headline"]), "duration": _duration(row["duration_s"]),
               "audio_url": f"/audio/{settings.feed_token}/budget/{row['id']}.mp3?v={version}"}
        if full:
            out.update({
                "summary": d(report["summary"]),
                "changes": [d(c) for c in report["changes_since_last"]],
                "trends": [{**t, "detail": d(t["detail"]), "title": d(t["title"])} for t in report["trends"]],
                "over_budget": [{**o, "detail": d(o["detail"])} for o in report["over_budget"]],
                "cut_backs": [{"target": c["target"], "suggestion": d(c["suggestion"]),
                               "monthly_savings": d(c["monthly_savings"])} for c in report["cut_backs"]],
                "deficit_plan": None if report["deficit_plan"] is None else {
                    "needed": d(report["deficit_plan"]["needed"]),
                    "moves": [{"from": m["from"], "amount": d(m["amount"]), "why": d(m.get("why", ""))}
                              for m in report["deficit_plan"]["moves"]]},
                "recurring": [{**r, "detail": d(r["detail"])} for r in report["recurring_review"]],
                "script": [d(p) for p in report["script"].split("\n\n") if p.strip()],
            })
        return out

    def view() -> dict:
        if not settings.budget_enabled:
            return {"enabled": False}
        return {"enabled": True, "episodes": [episode(r) for r in budget_jobs.published(conn)],
                "feed_url": f"{settings.public_base_url}/feed/budget/{settings.feed_token}.xml"}

    router.view = view

    def enabled() -> None:
        if not settings.budget_enabled:
            raise HTTPException(404)

    def check_budget(request: Request) -> None:
        enabled()
        supplied = request.headers.get("x-budget-token", "")
        if not secrets.compare_digest(supplied.encode(), settings.budget_token.encode()):
            raise HTTPException(401)

    def worker(request: Request) -> None:
        enabled()
        check_worker(request)

    @router.post("/api/budget/jobs", status_code=201)
    async def create(request: Request):
        check_budget(request)
        raw = await _body(request, JOB_MAX_BYTES)
        if raw is None:
            return Response(status_code=413)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return JSONResponse({"problems": ["the body must be valid JSON"]}, status_code=422)
        problems = []
        if not isinstance(body, dict):
            return JSONResponse({"problems": ["the body must be a JSON object"]}, status_code=422)
        factor = body.get("unit_factor")
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not factor > 0:
            problems.append("unit_factor must be a positive number")
        if not isinstance(body.get("snapshot"), dict):
            problems.append("snapshot must be an object")
        try:
            for_date = date.fromisoformat(body.get("for_date")).isoformat()
        except (TypeError, ValueError):
            problems.append("for_date must be YYYY-MM-DD")
        if problems:
            return JSONResponse({"problems": problems}, status_code=422)
        try:
            job_id = budget_jobs.create_job(conn, for_date, body["snapshot"], float(factor), clock())
        except budget_jobs.JobBusy:
            return JSONResponse({"error": "busy"}, status_code=409)
        return {"job_id": job_id}

    @router.get("/api/budget/jobs/{job_id}")
    def read(job_id: int, request: Request):
        check_budget(request)
        row = budget_jobs.get_job(conn, job_id)
        if row is None:
            raise HTTPException(404)
        return {"status": row["status"],
                "report": json.loads(row["report_json"]) if row["report_json"] else None,
                "problems": row["problems"],
                "episode_path": f"/budget/{job_id}" if row["status"] == "published" else None}

    @router.post("/api/budget/claim")
    def claim(request: Request):
        worker(request)
        got = budget_jobs.claim(conn, clock())
        if got is None:
            return Response(status_code=204)
        job_id, snapshot = got
        return {"job_id": job_id, "snapshot": snapshot}

    @router.post("/api/budget/submit/{job_id}")
    async def submit(job_id: int, request: Request):
        worker(request)
        raw = await _body(request, REPORT_MAX_BYTES)
        if raw is None:
            return Response(status_code=413)
        row = budget_jobs.get_job(conn, job_id)
        if row is None or row["status"] != "claimed":
            raise HTTPException(404)
        try:
            report = json.loads(raw)
        except (ValueError, RecursionError):
            return JSONResponse({"problems": ["the body must be valid JSON"]}, status_code=422)
        problems = budget_report.validate_report(report, json.loads(row["snapshot_json"]))
        if problems:
            return JSONResponse({"problems": problems}, status_code=422)
        if not budget_jobs.accept_report(conn, job_id, report, clock()):
            raise HTTPException(404)
        start_render(job_id)
        return {"ok": True}

    @router.post("/api/budget/fail/{job_id}", status_code=204)
    async def fail(job_id: int, request: Request):
        worker(request)
        raw = await _body(request, 4096) or b"{}"
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        reason = str(body.get("reason", "")).strip()[:500] if isinstance(body, dict) else ""
        row = budget_jobs.get_job(conn, job_id)
        if row is None or row["status"] != "claimed" or not budget_jobs.fail(
                conn, job_id, reason or "the writer gave no reason", clock()):
            raise HTTPException(404)
        return Response(status_code=204)

    @router.get("/feed/budget/{token}.xml")
    def feed(token: str):
        enabled()
        check_token(token)
        since = clock() - timedelta(days=FEED_DAYS)
        episodes = [{"id": r["id"], "title": budget_render.episode_title(r["for_date"]),
                     "published_at": r["published_at"], "updated_at": r["updated_at"],
                     "audio_bytes": r["audio_bytes"], "duration_s": r["duration_s"],
                     "description": budget_render.description(json.loads(r["report_json"]), r["unit_factor"])}
                    for r in budget_jobs.published(conn, since)]
        return Response(podcast.build_budget_feed(episodes, settings.public_base_url, settings.feed_token),
                        media_type="application/rss+xml")

    @router.get("/audio/{token}/budget/{job_id}.mp3")
    def audio(token: str, job_id: int):
        enabled()
        check_token(token)
        path = budget_jobs.audio_path(settings.budget_dir, job_id)
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="audio/mpeg")

    @router.get("/budget/{job_id}", response_class=HTMLResponse)
    def page(job_id: int, request: Request):
        enabled()
        row = budget_jobs.get_job(conn, job_id)
        if row is None or row["status"] != "published":
            raise HTTPException(404)
        return templates.TemplateResponse(request, "budget_page.html", {
            "ep": episode(row, full=True), "login_enabled": settings.login_enabled})

    return router
