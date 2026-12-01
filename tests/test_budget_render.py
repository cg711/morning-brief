import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from morning_brief import budget_jobs, budget_render, podcast, scheduler, speech
from morning_brief.app import create_app
from tests.helpers import NOW
from tests.test_budget_report import report, snapshot

BTOKEN = "b" * 40


def speaking_job(conn, for_date="2026-09-25", now=NOW, factor=10.0):
    job = budget_jobs.create_job(conn, for_date, snapshot(), factor, now)
    budget_jobs.claim(conn, now)
    r = report()
    r["script"] = "Groceries cost [[u:4.0]] more.\n\n" + r["script"]
    budget_jobs.accept_report(conn, job, r, now)
    return job


def capture():
    spoken = []

    def synth(passages, voice, models_dir, music=None):
        spoken.extend(passages)
        return speech.fake_synthesize(passages, voice, models_dir, music)
    return spoken, synth


@pytest.fixture
def bsettings(settings):
    return replace(settings, budget_token=BTOKEN, music=False)


def test_render_speaks_dollars_not_units(conn, bsettings):
    job = speaking_job(conn)
    spoken, synth = capture()
    assert budget_render.render(bsettings, job, synthesize=synth, now=lambda: NOW) == "ready"
    text = " ".join(p for p in spoken if isinstance(p, str))
    assert "[[u:" not in text and "40 dollars" in text
    assert spoken[0] == "Your budget brief for Friday, September 25."
    row = budget_jobs.get_job(conn, job)
    assert row["status"] == "published" and row["snapshot_json"] is None
    path = budget_jobs.audio_path(bsettings.budget_dir, job)
    assert path.stat().st_size == row["audio_bytes"]


def test_render_publishes_and_deletes_older_same_date_audio(conn, bsettings):
    first = speaking_job(conn)
    budget_render.render(bsettings, first, synthesize=speech.fake_synthesize, now=lambda: NOW)
    second = speaking_job(conn, now=NOW + timedelta(hours=1))
    budget_render.render(bsettings, second, synthesize=speech.fake_synthesize, now=lambda: NOW + timedelta(hours=1))
    assert not budget_jobs.audio_path(bsettings.budget_dir, first).exists()
    assert budget_jobs.get_job(conn, first) is None
    assert budget_jobs.audio_path(bsettings.budget_dir, second).exists()


def test_render_failure_pushes_and_fails_job(conn, bsettings):
    job = speaking_job(conn)
    pushes = []

    def broken(*a, **k):
        raise RuntimeError("kokoro exploded")
    assert budget_render.render(bsettings, job, synthesize=broken, now=lambda: NOW,
                                notify=lambda s, title, msg, tags: pushes.append(title)) == "failed"
    assert budget_jobs.get_job(conn, job)["status"] == "failed"
    assert pushes == ["Budget episode failed"]


def test_render_gone_when_not_speaking(conn, bsettings):
    job = budget_jobs.create_job(conn, "2026-09-25", snapshot(), 10.0, NOW)
    assert budget_render.render(bsettings, job, synthesize=speech.fake_synthesize, now=lambda: NOW) == "gone"


def test_resume_renders_speaking_jobs(conn, bsettings):
    job = speaking_job(conn)
    threads = budget_render.resume(bsettings, conn, synthesize=speech.fake_synthesize)
    for t in threads:
        t.join(10)
    assert budget_jobs.get_job(conn, job)["status"] == "published"


def test_budget_feed_xml():
    eps = [{"id": 7, "title": "Budget — Friday, Sep 25", "published_at": NOW.isoformat(),
            "updated_at": NOW.isoformat(), "audio_bytes": 123, "duration_s": 200.4,
            "description": "Groceries ran over\n\nSpent $40 more."}]
    root = ET.fromstring(podcast.build_budget_feed(eps, "https://brief.test", "tok"))
    item = root.find("channel/item")
    assert item.find("guid").text == "budget-7"
    assert item.find("enclosure").get("url").startswith("https://brief.test/audio/tok/budget/7.mp3?v=")
    assert "$40" in item.find("description").text
    assert root.find("channel/title").text == podcast.BUDGET_TITLE


@pytest.fixture
def api(bsettings):
    s = replace(bsettings, worker_token="w" * 40)
    app = create_app(s, clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False,
                     notifier=lambda *a: None, start_budget_render=lambda j: None)
    with TestClient(app) as c:
        yield c


def publish(conn, settings, for_date, now):
    job = speaking_job(conn, for_date=for_date, now=now)
    budget_render.render(settings, job, synthesize=speech.fake_synthesize, now=lambda: now)
    return job


def test_feed_route_hides_episodes_older_than_2_days(api, bsettings):
    conn = api.app.state.conn
    old = publish(conn, bsettings, "2026-09-22", NOW - timedelta(days=3))
    new = publish(conn, bsettings, "2026-09-25", NOW)
    r = api.get(f"/feed/budget/{bsettings.feed_token}.xml")
    assert r.status_code == 200
    assert b"budget-%d" % new in r.content and b"budget-%d" % old not in r.content
    assert b"$" in r.content and b"[[u:" not in r.content
    assert api.get("/feed/budget/wrong.xml").status_code in (403, 404)


def test_audio_and_page_routes(api, bsettings):
    conn = api.app.state.conn
    job = publish(conn, bsettings, "2026-09-25", NOW)
    assert api.get(f"/audio/{bsettings.feed_token}/budget/{job}.mp3").status_code == 200
    page = api.get(f"/budget/{job}")
    assert page.status_code == 200
    assert "$40" in page.text and "[[u:" not in page.text and "Groceries ran over" in page.text
    assert page.text.count('<details class="win"') >= 2 and 'data-fold="bp-summary"' in page.text
    assert 'data-fold="bp-transcript"' in page.text and "transcript.txt" in page.text
    assert api.get("/budget/999").status_code == 404


def test_index_shows_budget_card_only_when_enabled(api, settings, bsettings):
    publish(api.app.state.conn, bsettings, "2026-09-25", NOW)
    page = api.get("/").text
    assert 'id="budget"' in page and "/feed/budget/" in page
    app = create_app(replace(settings, worker_token="w" * 40), clock=lambda: NOW, start_run=lambda t: True,
                     start_scheduler=False, notifier=lambda *a: None)
    with TestClient(app) as c:
        assert 'id="budget"' not in c.get("/").text
        assert c.get(f"/feed/budget/{settings.feed_token}.xml").status_code == 404


def test_prune_calls_budget_housekeeping(conn, bsettings):
    stale = budget_jobs.create_job(conn, "2026-09-20", snapshot(), 10.0, NOW - timedelta(days=5))
    scheduler.prune_job(conn, bsettings, lambda: NOW)
    assert budget_jobs.get_job(conn, stale)["status"] == "missed"


def test_resume_fails_jobs_interrupted_during_speech(conn, bsettings):
    job = speaking_job(conn)
    budget_jobs.begin_render(conn, job, NOW)        # a render started, then the process died
    fresh = speaking_job(conn, for_date="2026-09-26")
    threads = budget_render.resume(bsettings, conn, synthesize=speech.fake_synthesize)
    for t in threads:
        t.join(10)
    row = budget_jobs.get_job(conn, job)
    assert row["status"] == "failed" and "interrupted" in row["problems"]
    assert budget_jobs.get_job(conn, fresh)["status"] == "published"


def test_housekeeping_fails_speaking_jobs_from_earlier_days(conn, bsettings):
    job = speaking_job(conn, for_date="2026-09-20", now=NOW - timedelta(days=5))
    budget_jobs.housekeeping(conn, bsettings.budget_dir, NOW)
    assert budget_jobs.get_job(conn, job)["status"] == "failed"
