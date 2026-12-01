import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from morning_brief.app import create_app
from tests.helpers import NOW

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(settings):
    app = create_app(settings, clock=lambda: NOW, start_run=lambda t: True, start_scheduler=False)
    with TestClient(app) as c:
        yield c


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_fold_js_unit_tests_pass():
    result = subprocess.run(["node", "--test", str(ROOT / "tests/js/fold.test.js")], capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_base_loads_fold_js_before_app_js(client):
    html = client.get("/").text
    assert html.index("/static/fold.js") < html.index("/static/app.js")


def test_fold_js_is_served(client):
    response = client.get("/static/fold.js")
    assert response.status_code == 200 and "MBFold" in response.text
