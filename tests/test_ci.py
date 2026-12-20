"""`qa-copilot ci`: what a pipeline gets back, against the live demo app.

The last assertion of most tests here is the product claim again, for a new
place a value could leak: the build log, the JUnit file and the job summary
are kept and shown to everyone with access to the pipeline.
"""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from qa_copilot import ci

SECRETS = ["Adm1n-Demo-Pass!", "Us3r-Demo-Pass!", "admin@qa.local", "user@qa.local"]
ROOT = Path(__file__).resolve().parents[1]

PASSING = """# Admin reaches user management
Log in as an admin
Go to /users
Check the page shows "User Management"
"""
FAILING = """# Expects something that is not there
Log in as an admin
Go to /users
Check the page shows "There is no such text"
"""


def args(tmp_path, *tests, **extra):
    base = dict(
        tests=[str(t) for t in tests], suite=None, environment=None,
        junit=str(tmp_path / "out" / "junit.xml"), report_dir=str(tmp_path / "out"),
        retries=0, fail_on_flaky=False, base_url=None, title=None, headed=False,
    )
    base.update(extra)
    return argparse.Namespace(**base)


def write(tmp_path, name, text) -> Path:
    folder = tmp_path / "tests"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text)
    return path


def no_secrets_anywhere(tmp_path, captured: str) -> None:
    blobs = [captured]
    for path in (tmp_path / "out").rglob("*"):
        if path.is_file():
            blobs.append(path.read_text(errors="ignore"))
    for blob in blobs:
        for secret in SECRETS:
            assert secret not in blob


async def test_a_failure_fails_the_job_and_everything_is_written(copilot, tmp_path, capsys, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    write(tmp_path, "a.txt", PASSING)
    write(tmp_path, "b.txt", FAILING)

    code = await ci.main(copilot, args(tmp_path, tmp_path / "tests"))
    out = capsys.readouterr().out
    assert code == ci.EXIT_FAILED

    suites = ET.parse(tmp_path / "out" / "junit.xml").getroot()
    cases = {c.get("name"): c for c in suites.iter("testcase")}
    assert cases["Admin reaches user management"].find("failure") is None
    assert cases["Expects something that is not there"].find("failure") is not None

    table = summary.read_text(encoding="utf-8")
    assert "1 failed" in table and "1 passed" in table
    assert list((tmp_path / "out").glob("*.html")), "the HTML report is kept with the build"
    no_secrets_anywhere(tmp_path, out + table)


async def test_all_passing_is_exit_zero(copilot, tmp_path, capsys):
    write(tmp_path, "a.txt", PASSING)
    assert await ci.main(copilot, args(tmp_path, tmp_path / "tests")) == ci.EXIT_PASSED


async def test_an_unapproved_change_does_not_run_and_does_not_pass(copilot, tmp_path, capsys):
    plan = ROOT / "examples" / "disable-user.yaml"
    code = await ci.main(copilot, args(tmp_path, plan))
    assert code == ci.EXIT_NOT_RUN
    case = next(ET.parse(tmp_path / "out" / "junit.xml").getroot().iter("testcase"))
    skipped = case.find("skipped")
    assert skipped is not None and "qa-copilot approve" in skipped.get("message")


async def test_a_test_that_is_not_understood_does_not_run(copilot, tmp_path, capsys):
    write(tmp_path, "a.txt", "# Nonsense\nFrobnicate the widget\n")
    code = await ci.main(copilot, args(tmp_path, tmp_path / "tests"))
    assert code == ci.EXIT_NOT_RUN
    assert "not understood" in capsys.readouterr().out


async def test_a_test_that_passes_on_retry_is_reported_as_flaky(copilot, tmp_path, capsys):
    # The page says "Ready" only once a moment has passed since the first visit.
    write(
        tmp_path, "a.txt",
        '# Ready eventually\nGo to /eventually/flaky-ci?after=0.3\nCheck the page shows "Ready"\n',
    )
    code = await ci.main(copilot, args(tmp_path, tmp_path / "tests", retries=1))
    out = capsys.readouterr().out
    assert code == ci.EXIT_PASSED
    assert "FLAKY" in out
    xml = (tmp_path / "out" / "junit.xml").read_text(encoding="utf-8")
    assert "FLAKY: failed, then passed on attempt 2" in xml


async def test_flaky_can_be_made_to_fail_the_job(copilot, tmp_path, capsys):
    write(
        tmp_path, "a.txt",
        '# Ready eventually\nGo to /eventually/flaky-ci-2?after=0.3\nCheck the page shows "Ready"\n',
    )
    code = await ci.main(
        copilot, args(tmp_path, tmp_path / "tests", retries=1, fail_on_flaky=True)
    )
    assert code == ci.EXIT_FAILED


async def test_a_suite_runs_by_name(copilot, tmp_path, capsys):
    import shutil

    shutil.copytree(ROOT / "plans", copilot.config.plans_path, dirs_exist_ok=True)
    code = await ci.main(copilot, args(tmp_path, suite=["smoke"]))
    assert code == ci.EXIT_PASSED, capsys.readouterr().out
    assert "suite smoke" in (tmp_path / "out" / "junit.xml").read_text(encoding="utf-8")


async def test_a_suite_whose_plan_is_missing_does_not_pass(copilot, tmp_path, capsys):
    code = await ci.main(copilot, args(tmp_path, suite=["smoke"]))
    assert code == ci.EXIT_NOT_RUN
    assert "not in the library" in capsys.readouterr().out


def test_a_preview_address_must_be_on_an_allowed_host(copilot):
    with pytest.raises(ci.CIError, match="allowed_hosts"):
        ci.apply_base_urls(copilot.config, ["demo=https://evil.example.net"])

    copilot.config.policy.allowed_hosts = ["*.preview.example.com"]
    applied = ci.apply_base_urls(copilot.config, ["demo=https://pr-12.preview.example.com/x"])
    assert applied == ["demo -> https://pr-12.preview.example.com"]
    assert copilot.config.environments["demo"].base_url == "https://pr-12.preview.example.com"


def test_a_bad_address_stops_the_run_before_anything_starts(copilot, tmp_path, capsys):
    import asyncio

    code = asyncio.run(ci.main(copilot, args(tmp_path, base_url=["demo=https://evil.example.net"])))
    assert code == ci.EXIT_NOT_RUN
    assert "allowed_hosts" in capsys.readouterr().out


def test_the_secret_names_a_pipeline_needs_and_never_the_values(copilot, tmp_path):
    write(tmp_path, "a.txt", PASSING)
    items = ci.collect(copilot, suites=[], paths=[str(tmp_path / "tests")], environment=None)
    needed = ci.secret_names(copilot, items)
    names = {row["variable"] for row in needed}
    assert "QA_SECRET__DEMO__ADMIN__PASSWORD" in names
    assert all(row["set"] for row in needed if row["variable"].startswith("QA_SECRET__DEMO__"))
    blob = json.dumps(needed)
    for secret in SECRETS:
        assert secret not in blob


def test_nothing_to_run_is_said_plainly(copilot):
    with pytest.raises(ci.CIError, match="nothing to run"):
        ci.collect(copilot, suites=[], paths=[], environment=None)
