"""Stylesheet and script URLs carry a content hash, so a deploy is never shown with a browser's cached old copy."""
import hashlib
import re
from pathlib import Path

from fastapi.testclient import TestClient

from morning_brief.app import create_app
from tests.helpers import NOW

STATIC = Path(__file__).parents[1] / "morning_brief" / "static"


def test_assets_are_linked_with_their_content_hash(settings):
    app = create_app(settings, clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False,
                     notifier=lambda *a: None)
    with TestClient(app) as client:
        page = client.get("/").text
        for name in ("app.css", "htmx.min.js", "fold.js", "app.js"):
            digest = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]
            url = f"/static/{name}?v={digest}"
            assert url in page, name
            assert client.get(url).status_code == 200
        assert not re.search(r'(?:href|src)="/static/[^"?]*"', page)
