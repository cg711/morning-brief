import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from morning_brief.app import create_app
from tests.helpers import NOW

PKG = Path(__file__).parent.parent / "morning_brief"
STATIC = PKG / "static"


@pytest.fixture
def client(settings):
    app = create_app(settings, clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False)
    with TestClient(app) as c:
        yield c


FONTS = ("Anton-Regular.woff2", "VT323-Regular.woff2", "Archivo-Variable.woff2")


def test_fonts_are_served_from_static(client):
    total = 0
    for name in FONTS:
        r = client.get(f"/static/fonts/{name}")
        assert r.status_code == 200, name
        assert r.content[:4] == b"wOF2", name
        total += len(r.content)
    assert total < 300_000
    assert (STATIC / "fonts" / "OFL.txt").read_text().strip()


def test_css_declares_the_three_families_with_swap():
    css = (STATIC / "app.css").read_text()
    faces = re.findall(r"@font-face\s*\{[^}]*\}", css)
    for family in ("Anton", "VT323", "Archivo"):
        block = next((f for f in faces if re.search(rf"font-family:\s*[\"']?{family}[\"']?\s*;", f)), None)
        assert block, family
        assert re.search(r"font-display:\s*swap", block), family
        assert "/static/fonts/" in block and ".woff2" in block, family
    for token in ("--paper: #ece4d2", "--ink: #16120f", "--rust: #bf4a2c",
                  "--butter: #e9dc7a", "--sage: #9fb48a", "--sky: #8fb3c9"):
        assert token in css, token
    assert "prefers-color-scheme: dark" in css
    assert "prefers-reduced-motion: reduce" in css


def _has_rule(css, selector):
    pattern = r"(?:^|[\n,}])[ \t]*" + re.escape(selector) + r"(?![\w-])[^{};]*\{"
    return re.search(pattern, css) is not None


def test_css_ships_the_window_class_contract():
    css = (STATIC / "app.css").read_text()
    for selector in (".win-wrap", "details.win", "details.win > summary", "details.win > summary .name",
                     ".chip.attn", "details.win > summary .peek", ".sq.fill", "details.win > .body",
                     ".topbar", ".topbar .logo", ".topnav", ".wave", ".wave .run", ".wave .run b",
                     ".chip.sage", ".chip.sky", "button.danger", ".small-button"):
        assert _has_rule(css, selector), selector
    assert not _has_rule(css, ".nonexistent-class")


def test_dark_mode_block_redefines_the_palette():
    css = (STATIC / "app.css").read_text()
    block = re.search(r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root\s*\{([^}]*)\}", css)
    assert block
    for token in ("--paper", "--ink", "--rust"):
        assert re.search(rf"{token}:\s*#", block.group(1)), token
    assert "color-scheme: light dark" in css


EXTERNAL = re.compile(
    r"""(?:\b(?:href|src|srcset|action|poster|data)\s*=\s*["']?\s*(?:https?:)?//"""
    r"""|url\(\s*["']?\s*(?:https?:)?//"""
    r"""|image-set\(\s*(?:url\(\s*)?["']?\s*(?:https?:)?//"""
    r"""|@import\s+(?:url\()?\s*["']?\s*(?:https?:)?//)""",
    re.IGNORECASE,
)


@pytest.mark.parametrize("bad", [
    '<a href="https://x.test/">', "<a href=https://x.test/>", "<img src='//x.test/a.png'>",
    '<img srcset="https://x.test/a.png 2x">', '<form action="http://x.test/">', "<img src=http://x.test/a.png>",
    "a { background: url(https://x.test/a.png) }", 'a { background: url("//x.test/a.png") }',
    "a { background: image-set('https://x.test/a.png' 1x) }", 'a { background: image-set(url(https://x.test/a.png) 1x) }',
    '@import "https://x.test/a.css";', "@import url(//x.test/a.css);",
])
def test_external_reference_pattern_flags_violations(bad):
    assert EXTERNAL.search(bad), bad


@pytest.mark.parametrize("ok", [
    '<a href="/static/app.css">', '<input placeholder="https://example.test/">', "a { background: url(/static/x.png) }",
    '<p>see https://example.test/ for more</p>',
])
def test_external_reference_pattern_allows_local_and_text(ok):
    assert not EXTERNAL.search(ok), ok


def test_no_external_hosts_in_templates_or_css():
    files = [STATIC / "app.css", *sorted((PKG / "templates").rglob("*.html"))]
    for f in files:
        assert not EXTERNAL.search(f.read_text()), f"external reference in {f}"


def test_base_has_topbar_block_with_logo(client):
    page = client.get("/").text
    assert 'class="topbar"' in page
    assert 'href="/"' in page and "/feed/cover.png" in page
    assert 'class="logo"' in page


def test_logout_button_lives_in_the_topbar_when_login_is_on(settings):
    app = create_app(replace(settings, ui_password="pw", worker_token="w" * 40),
                     clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False)
    with TestClient(app) as c:
        assert c.post("/login", data={"password": "pw", "next": "/"}, follow_redirects=False).status_code == 303
        page = c.get("/").text
    bar = re.search(r'<header class="topbar">.*?</header>', page, re.S)
    assert bar and 'hx-post="/logout"' in bar.group(0)
