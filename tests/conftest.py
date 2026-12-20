from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# A finished run opens its report in the browser. Not during the tests.
os.environ["QA_COPILOT_OPEN_REPORTS"] = "0"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def demo_server(tmp_path_factory):
    """Run the demo target app for the duration of the test session."""
    port = _free_port()
    env = {**os.environ, "FLASK_APP": "demo_app.app", "PYTHONPATH": str(ROOT)}
    log_path = tmp_path_factory.mktemp("demo") / "demo.log"
    log = open(log_path, "wb")  # noqa: SIM115 - closed when the session ends
    proc = subprocess.Popen(
        [sys.executable, "-m", "flask", "run", "--port", str(port), "--host", "127.0.0.1"],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    # A fresh CI machine imports Flask cold: give it a minute, not seconds.
    deadline = time.monotonic() + 60
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            if proc.poll() is not None or time.monotonic() > deadline:  # pragma: no cover
                proc.terminate()
                log.close()
                said = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                pytest.fail(f"demo app did not start. It said:\n{said}")
            time.sleep(0.1)
    yield base
    proc.terminate()
    proc.wait(timeout=10)
    log.close()


@pytest.fixture(autouse=True)
def _reset_demo_data(request):
    """Each test starts from the same demo data, so ordering cannot matter."""
    if "demo_server" not in request.fixturenames:
        yield
        return
    base = request.getfixturevalue("demo_server")
    import urllib.request

    def reset():
        try:
            urllib.request.urlopen(f"{base}/api/test-reset", data=b"", timeout=5).read()
        except Exception:
            pass

    reset()
    yield
    reset()


@pytest.fixture
def copilot(tmp_path, demo_server, monkeypatch):
    """A QACopilot wired to the live demo app with the demo credentials."""
    from qa_copilot.config import load_config
    from qa_copilot.engine import QACopilot

    monkeypatch.setenv("QA_SECRET__DEMO__ADMIN__USERNAME", "admin@qa.local")
    monkeypatch.setenv("QA_SECRET__DEMO__ADMIN__PASSWORD", "Adm1n-Demo-Pass!")
    monkeypatch.setenv("QA_SECRET__DEMO__USER__USERNAME", "user@qa.local")
    monkeypatch.setenv("QA_SECRET__DEMO__USER__PASSWORD", "Us3r-Demo-Pass!")

    config = load_config(ROOT / "config")
    config.environments["demo"].base_url = demo_server
    config.environments["demo"].api_base_url = demo_server
    config.artifact_dir = str(tmp_path / "artifacts")
    # Plans are written during tests; keep the repo's library untouched.
    config.plan_dir = str(tmp_path / "plans")
    config.testcase_dir = str(ROOT / "testcases")
    config.report_dir = str(tmp_path / "reports")
    config.skill_dir = str(tmp_path / "skills")

    return QACopilot(config, state_dir=tmp_path / "state", config_dir=ROOT / "config")


@pytest.fixture(autouse=True)
def _clean_registry():
    from qa_copilot.sanitize import sanitizer

    yield
    sanitizer.registry().clear()
