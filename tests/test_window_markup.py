import re
from dataclasses import replace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from morning_brief import db, deepdives, house, house_audio
from morning_brief.app import create_app
from tests.helpers import NOW, deep_dive_script

ALL_ON = dict(worker_token="w" * 40, budget_token="b" * 40, house_brief=True, personal_segment=True,
              daily_mode="worker")


def make_client(settings, **overrides):
    app = create_app(replace(settings, **overrides), clock=lambda: NOW, start_run=lambda t: True,
                     start_render=lambda t: None, start_scheduler=False, start_house=lambda: None)
    return TestClient(app)


@pytest.fixture
def plain(settings):
    with make_client(settings, worker_token="w" * 40) as c:
        yield c


@pytest.fixture
def full(settings):
    with make_client(settings, **ALL_ON) as c:
        yield c


def window(html, key):
    """The opening <details> tag of the window with this fold key."""
    found = re.search(rf'<details class="win[^"]*" data-fold="{re.escape(key)}"[^>]*>', html)
    assert found, f"no window {key}"
    return found.group(0)


def publish_ready(conn, title="Alpha"):
    t = deepdives.add_topic(conn, title, "", NOW)
    deepdives.claim(conn, NOW)
    deepdives.accept_script(conn, t, deep_dive_script(sections=3), NOW)
    deepdives.publish(conn, t, title=title, word_count=2400, duration_s=4000.0, audio_bytes=1, now=NOW, chapters=None)
    return t


def test_every_main_section_is_a_window(full):
    html = full.get("/").text
    for key in ("today", "notes", "house", "deep-dives", "budget", "past"):
        assert 'class="win' in window(html, key)


def test_defaults_open_and_folded(full):
    html = full.get("/").text
    for key in ("today", "deep-dives"):
        assert " open" in window(html, key)
    for key in ("notes", "house", "budget", "past"):
        assert " open" not in window(html, key)


def test_attention_renders_open_with_chip(settings):
    with make_client(settings, **ALL_ON) as c:
        conn = c.app.state.conn
        rid = db.start_run(conn, date="2026-09-25", trigger="schedule", model="m", started_at=NOW.isoformat())
        db.finish_run(conn, rid, "failed", NOW.isoformat(), error="WriterError: nope")
        publish_ready(conn)
        sam = house.add_member(conn, "Sam", NOW)
        memo = house.add_memo(conn, sam, 2.0, NOW, 10)
        samples = np.zeros(4800, dtype=np.float32)
        house_audio.save_wav(house.memo_path(c.app.state.settings.house_dir, memo), samples)
        html = c.get("/").text
    assert " open" in window(html, "today") and 'class="chip attn">failed' in html
    assert 'class="chip attn">ready' in html
    assert " open" in window(html, "house") and 'class="chip attn">approve' in html
    assert " open" not in window(html, "notes")


def test_section_ids_and_htmx_targets_unchanged(full):
    html = full.get("/").text
    for sid in ("today", "notes-card", "house-card", "deep-dives", "budget"):
        assert html.count(f'id="{sid}"') == 1, sid
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    targets = set(re.findall(r'hx-target="#([^"]+)"', html))
    assert targets and targets <= ids


def test_disabled_sections_render_nothing(plain):
    html = plain.get("/").text
    for key in ("notes", "house", "budget"):
        assert f'data-fold="{key}"' not in html
    nav = re.search(r'<nav class="topnav".*?</nav>', html, re.S).group(0)
    for target in ("notes-card", "house-card", "budget"):
        assert f'href="#{target}"' not in nav
    assert 'data-fold="today"' in html and 'data-fold="deep-dives"' in html and 'data-fold="past"' in html


def test_nav_links_point_at_present_sections(full, plain):
    for client in (full, plain):
        html = client.get("/").text
        nav = re.search(r'<nav class="topnav".*?</nav>', html, re.S).group(0)
        hrefs = re.findall(r'href="#([^"]+)"', nav)
        assert hrefs
        for target in hrefs:
            assert html.count(f'id="{target}"') == 1, target
    assert 'href="#house-card"' in re.search(r'<nav class="topnav".*?</nav>', full.get("/").text, re.S).group(0)


def test_ribbon_shows_date_and_is_not_read_twice(plain):
    html = plain.get("/").text
    run = re.search(r'<div class="wave"[^>]*>\s*<div class="run">(.*?)</div>\s*</div>', html, re.S)
    assert run, "no ribbon"
    body = run.group(1)
    assert body.count("FRI SEP 25") == 2
    assert body.count('aria-hidden="true"') == 1


def test_hostile_titles_are_escaped_in_peek_and_ribbon(plain):
    publish_ready(plain.app.state.conn, "<b>x</b>")
    html = plain.get("/").text
    assert "<b>x</b>" not in html
    ribbon = re.search(r'<div class="wave".*?<main', html, re.S).group(0)
    assert "&lt;b&gt;x&lt;/b&gt;" in ribbon
    assert "&lt;b&gt;x&lt;/b&gt;" in window_html(html, "deep-dives")


def window_html(html, key):
    start = html.index(f'data-fold="{key}"')
    return html[start:start + 2000]


def test_partial_swaps_return_a_window(plain):
    today = plain.get("/partials/today").text
    assert 'id="today"' in today and 'details class="win' in today
    dd = plain.get("/partials/deep-dives").text
    assert 'id="deep-dives"' in dd and 'details class="win' in dd


def test_public_pages_do_not_touch_static_or_external_hosts():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "morning_brief" / "templates"
    for name in ("share.html", "house_page.html"):
        text = (root / name).read_text()
        assert "/static/" not in text, name
        assert not re.search(r"""(?:href|src)\s*=\s*["']?(?:https?:)?//|url\(\s*["']?(?:https?:)?//|@import""", text, re.I), name


def test_public_pages_have_the_new_look():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "morning_brief" / "templates"
    for name in ("share.html", "house_page.html"):
        text = (root / name).read_text()
        assert "box-shadow: 5px 5px 0" in text and "border-radius: 12px" not in text, name
