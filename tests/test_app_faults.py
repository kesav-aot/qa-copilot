"""Breaking the application from outside: works on any web app, any language.

The demo's /live-orders page loads its count with fetch(), like most
single-page apps. A test that only checks the heading passes even when the
API is down; the strength check must say so, and must not say it about a test
that checks the count.
"""

from __future__ import annotations

import asyncio
import json

from qa_copilot.executor import faults
from qa_copilot.strength import app_changes_for

WEAK = """# Live orders, weakly
Log in as a standard user
Go to /live-orders
Check the page shows "Live orders"
"""

STRONG = """# Live orders, properly
Log in as a standard user
Go to /live-orders
Check the page shows "3 open orders"
"""


def _results(result):
    return {c["change"]: c["result"] for c in result["tests"][0]["changes"]}


async def test_a_test_that_ignores_the_data_is_told_so(copilot):
    result = await copilot.check_strength(WEAK)
    got = _results(result)
    assert got["GET /api/live-orders answered with a server error"] == "missed"
    assert got["GET /api/live-orders answered with no data"] == "missed"
    missed = [c for c in result["tests"][0]["changes"] if c["kind"] == "broken app"][0]
    assert "nothing it checks depends on that request" in missed["what_it_means"]


async def test_a_test_that_checks_the_data_catches_both_breaks(copilot):
    result = await copilot.check_strength(STRONG)
    got = _results(result)
    assert got["GET /api/live-orders answered with a server error"] == "caught"
    assert got["GET /api/live-orders answered with no data"] == "caught"


async def test_the_app_can_be_left_alone(copilot):
    result = await copilot.check_strength(WEAK, break_app=False)
    kinds = {c["kind"] for c in result["tests"][0]["changes"]}
    assert not kinds & {"broken app", "empty app"}


async def test_a_normal_run_is_not_touched(copilot):
    # No strength check in progress: the page gets its real data.
    result = await copilot.run_plain(STRONG)
    assert result["overall"] == "passed"


# --- without a browser -------------------------------------------------------------


def _ep(path, method="GET", host="app.test", shape=""):
    return faults.Endpoint(method, host, path, shape)


def test_only_the_apps_own_data_requests_are_worth_breaking():
    rec = faults.Recording()
    for e in [
        _ep("/api/orders", shape="["),
        _ep("/api/orders", shape="["),          # the same request twice: once
        _ep("/api/orders", method="POST"),       # another method is another request
        _ep("/api/login", method="POST"),        # signing in proves nothing new
        _ep("/oauth/token", method="POST"),
        _ep("/static/app.js"),
        _ep("/api/stats", host="analytics.vendor.test"),  # someone else's
        _ep("/collect", host="app.test"),
    ]:
        rec.note(e)
    worth = rec.worth_breaking({"app.test"})
    assert [(e.method, e.path) for e in worth] == [("GET", "/api/orders"), ("POST", "/api/orders")]


def test_a_broken_answer_looks_like_a_real_failure():
    error = faults.Fault(_ep("/api/orders", shape="["), "error").answer()
    assert error["status"] == 500 and json.loads(error["body"])["error"]
    assert faults.Fault(_ep("/api/orders", shape="["), "empty").answer()["body"] == "[]"
    assert faults.Fault(_ep("/api/me", shape="{"), "empty").answer()["body"] == "{}"
    assert faults.Fault(_ep("/api/me"), "error").says() == "GET /api/me answered with a server error"


def test_server_errors_come_first_then_empty_answers_up_to_the_limit():
    eps = [_ep("/a"), _ep("/b"), _ep("/c")]
    changes = app_changes_for({"name": "t", "steps": []}, eps, limit=4)
    assert [c.description for c in changes] == [
        "GET /a answered with a server error",
        "GET /b answered with a server error",
        "GET /c answered with a server error",
        "GET /a answered with no data",
    ]
    assert all(c.plan == {"name": "t", "steps": []} for c in changes)  # the test is unchanged


def test_nothing_is_attached_outside_a_strength_check():
    class Context:
        routed = False

        async def route(self, *a, **kw):
            Context.routed = True

    asyncio.run(faults.instrument(Context()))
    assert not Context.routed
    with faults.recording():
        asyncio.run(faults.instrument(Context()))
    assert Context.routed
