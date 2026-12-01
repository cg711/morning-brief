import json
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from morning_brief import budget_jobs
from morning_brief.app import create_app
from tests.helpers import NOW
from tests.test_budget_report import report, snapshot

WTOKEN = "w" * 40
BTOKEN = "b" * 40
WORKER = {"Authorization": f"Bearer {WTOKEN}"}
BUDGET = {"X-Budget-Token": BTOKEN}


def _client(settings, renders, **overrides):
    s = replace(settings, **{"worker_token": WTOKEN, "budget_token": BTOKEN, **overrides})
    app = create_app(s, clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False,
                     notifier=lambda *a: None, start_budget_render=renders.append)
    return TestClient(app)


@pytest.fixture
def renders():
    return []


@pytest.fixture
def api(settings, renders):
    with _client(settings, renders) as c:
        yield c


def new_job(api, factor=37.5, for_date="2026-09-25"):
    r = api.post("/api/budget/jobs", json={"for_date": for_date, "snapshot": snapshot(), "unit_factor": factor},
                 headers=BUDGET)
    assert r.status_code == 201, r.text
    return r.json()["job_id"]


def test_routes_404_when_disabled(settings, renders):
    with _client(settings, renders, budget_token="") as c:
        assert c.post("/api/budget/jobs", json={}, headers=BUDGET).status_code == 404
        assert c.get("/api/budget/jobs/1", headers=BUDGET).status_code == 404
        assert c.post("/api/budget/claim", headers=WORKER).status_code == 404
        assert c.post("/api/budget/submit/1", json={}, headers=WORKER).status_code == 404
        assert c.post("/api/budget/fail/1", json={}, headers=WORKER).status_code == 404
        assert "budget" not in c.get("/api/work", headers=WORKER).json()


def test_create_requires_budget_token(api):
    body = {"for_date": "2026-09-25", "snapshot": snapshot(), "unit_factor": 37.5}
    assert api.post("/api/budget/jobs", json=body).status_code == 401
    assert api.post("/api/budget/jobs", json=body, headers={"X-Budget-Token": "x" * 40}).status_code == 401


def test_worker_token_cannot_create_or_read_jobs(api):
    body = {"for_date": "2026-09-25", "snapshot": snapshot(), "unit_factor": 37.5}
    assert api.post("/api/budget/jobs", json=body, headers=WORKER).status_code == 401
    job = new_job(api)
    assert api.get(f"/api/budget/jobs/{job}", headers=WORKER).status_code == 401


def test_budget_token_cannot_claim(api):
    new_job(api)
    assert api.post("/api/budget/claim", headers=BUDGET).status_code == 401


@pytest.mark.parametrize("body", [
    {"for_date": "2026-09-25", "snapshot": {}, "unit_factor": 0},
    {"for_date": "2026-09-25", "snapshot": {}, "unit_factor": -1},
    {"for_date": "not a date", "snapshot": {}, "unit_factor": 2},
    {"for_date": "2026-09-25", "snapshot": [], "unit_factor": 2},
    {"for_date": "2026-09-25", "snapshot": {}, "unit_factor": "2"},
])
def test_create_rejects_bad_bodies(api, body):
    assert api.post("/api/budget/jobs", json=body, headers=BUDGET).status_code == 422


def test_create_rejects_huge_body(api):
    big = {"for_date": "2026-09-25", "snapshot": {"x": "a" * (2 * 1024 * 1024)}, "unit_factor": 2}
    assert api.post("/api/budget/jobs", json=big, headers=BUDGET).status_code == 413


def test_claim_response_never_contains_factor(api):
    job = new_job(api, factor=41.37)
    r = api.post("/api/budget/claim", headers=WORKER)
    assert r.status_code == 200
    assert r.json() == {"job_id": job, "snapshot": snapshot()}
    assert b"unit_factor" not in r.content and b"41.37" not in r.content
    assert api.post("/api/budget/claim", headers=WORKER).status_code == 204


def test_submit_invalid_returns_problems_and_stays_claimed(api, renders):
    job = new_job(api)
    api.post("/api/budget/claim", headers=WORKER)
    bad = report()
    bad["summary"] = "Spent $5."
    r = api.post(f"/api/budget/submit/{job}", json=bad, headers=WORKER)
    assert r.status_code == 422 and r.json()["problems"]
    assert budget_jobs.get_job(api.app.state.conn, job)["status"] == "claimed"
    assert renders == []
    assert b"37.5" not in r.content


def test_submit_bad_json(api):
    job = new_job(api)
    api.post("/api/budget/claim", headers=WORKER)
    r = api.post(f"/api/budget/submit/{job}", content=b"{nope", headers={**WORKER, "Content-Type": "application/json"})
    assert r.status_code == 422


def test_submit_valid_moves_to_speaking(api, renders):
    job = new_job(api)
    api.post("/api/budget/claim", headers=WORKER)
    r = api.post(f"/api/budget/submit/{job}", json=report(), headers=WORKER)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert budget_jobs.get_job(api.app.state.conn, job)["status"] == "speaking"
    assert renders == [job]


def test_submit_unclaimed_is_404(api):
    job = new_job(api)
    assert api.post(f"/api/budget/submit/{job}", json=report(), headers=WORKER).status_code == 404
    assert api.post("/api/budget/submit/999", json=report(), headers=WORKER).status_code == 404


def test_fail_route(api):
    job = new_job(api)
    api.post("/api/budget/claim", headers=WORKER)
    assert api.post(f"/api/budget/fail/{job}", json={"reason": "stuck"}, headers=WORKER).status_code == 204
    row = budget_jobs.get_job(api.app.state.conn, job)
    assert row["status"] == "failed" and row["problems"] == "stuck"
    assert api.post("/api/budget/fail/999", json={}, headers=WORKER).status_code == 404


def test_second_create_while_claimed_is_409(api):
    new_job(api)
    api.post("/api/budget/claim", headers=WORKER)
    r = api.post("/api/budget/jobs", json={"for_date": "2026-09-25", "snapshot": snapshot(), "unit_factor": 2},
                 headers=BUDGET)
    assert r.status_code == 409 and r.json() == {"error": "busy"}


def test_get_job_status_and_report(api):
    job = new_job(api)
    r = api.get(f"/api/budget/jobs/{job}", headers=BUDGET).json()
    assert r == {"status": "queued", "report": None, "problems": None, "episode_path": None}
    api.post("/api/budget/claim", headers=WORKER)
    api.post(f"/api/budget/submit/{job}", json=report(), headers=WORKER)
    conn = api.app.state.conn
    budget_jobs.mark_published(conn, job, audio_bytes=1, duration_s=1.0, now=NOW)
    r = api.get(f"/api/budget/jobs/{job}", headers=BUDGET).json()
    assert r["status"] == "published" and r["report"] == report() and r["episode_path"] == f"/budget/{job}"
    assert api.get("/api/budget/jobs/999", headers=BUDGET).status_code == 404


def test_work_includes_budget_count(api):
    assert api.get("/api/work", headers=WORKER).json()["budget"] == 0
    new_job(api)
    assert api.get("/api/work", headers=WORKER).json()["budget"] == 1


def test_writer_report_budget_kind_releases_claim(api):
    job = new_job(api)
    started = NOW - timedelta(minutes=1)
    api.post("/api/budget/claim", headers=WORKER)
    body = {"kind": "budget", "outcome": "failed", "started_at": started.isoformat(), "detail": "x"}
    assert api.post("/api/writer/report", content=json.dumps(body),
                    headers={**WORKER, "Content-Type": "application/json"}).status_code == 204
    row = budget_jobs.get_job(api.app.state.conn, job)
    assert row["status"] == "queued" and row["claim_attempts"] == 1


def test_writer_ok_report_without_submit_counts_as_failed(api):
    job = new_job(api)
    started = NOW - timedelta(minutes=1)
    api.post("/api/budget/claim", headers=WORKER)
    body = {"kind": "budget", "outcome": "ok", "started_at": started.isoformat()}
    api.post("/api/writer/report", content=json.dumps(body), headers={**WORKER, "Content-Type": "application/json"})
    assert budget_jobs.get_job(api.app.state.conn, job)["status"] == "queued"
