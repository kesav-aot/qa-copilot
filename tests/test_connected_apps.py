"""One test across two applications that work together.

The demo app answers on 127.0.0.1 and on localhost. Browsers keep cookies per
host, so the two names behave as two applications with separate sign-ins:
something is submitted in one, and looked up in the other.
"""

from __future__ import annotations

import json

import pytest

from qa_copilot.config import Environment

SECRETS = ["Adm1n-Demo-Pass!", "Us3r-Demo-Pass!", "admin@qa.local", "user@qa.local"]


@pytest.fixture
def apps(copilot, demo_server):
    """'demo' is the first app; 'partner' is the second, on another host name."""
    demo = copilot.config.environments["demo"]
    partner_url = demo_server.replace("127.0.0.1", "localhost")
    copilot.config.environments["partner"] = Environment(
        name="partner",
        base_url=partner_url,
        api_base_url=partner_url,
        login=demo.login,
        group="shop",
    )
    copilot.config.environments["demo"].group = "shop"
    copilot.config.identities["ADMIN_USER"].environments.append("partner")
    copilot.config.policy.allowed_environments.append("partner")
    return copilot


CROSS_APP = """# A request made in one app is found in the other
Log in as an admin
Go to /submit-request
Remember the number next to "Submission ID" as request

In partner:
  Log in as an admin
  Go to /lookup/{request}
  Check the page shows "found"

Go to /lookup/{request}
Check the URL contains 127.0.0.1
"""


async def test_a_value_made_in_one_app_is_found_in_the_other(apps):
    result = await apps.run_plain(CROSS_APP)
    report = result["results"][0]["report"]
    assert result["overall"] == "passed", json.dumps(report, indent=1)[:3000]

    steps = report["steps"]
    assert [s["app"] for s in steps] == [
        "demo", "demo", "demo",
        "partner", "partner", "partner", "partner",
        "demo", "demo", "demo",
    ]
    remembered = next(s for s in steps if s["action"] == "remember")
    assert "remembered request" in remembered["detail"]

    blob = json.dumps(result, default=str)
    for secret in SECRETS:
        assert secret not in blob


def test_the_steps_compile_to_a_round_trip(apps):
    compiled = apps.compile_plain(CROSS_APP)
    assert compiled["understood"], compiled
    plan = compiled["tests"][0]["plan"]
    moves = [s["environment"] for s in plan["steps"] if s["action"] == "use_environment"]
    assert moves == ["partner", "demo"], "the block goes in, and comes back out"


def test_steps_that_are_not_indented_under_an_app_are_caught(apps):
    compiled = apps.compile_plain("# T\nLog in as an admin\nIn partner:\nGo to /users\n")
    assert not compiled["understood"]
    assert "nothing is indented" in json.dumps(compiled)


def test_the_one_line_form(apps):
    compiled = apps.compile_plain("# T\nLog in as an admin\nIn partner: Go to /users\n")
    plan = compiled["tests"][0]["plan"]
    assert [s["action"] for s in plan["steps"]] == [
        "authenticate", "use_environment", "navigate", "use_environment",
    ]


def test_an_unknown_app_is_named_with_the_choices(apps):
    compiled = apps.compile_plain("# T\nSwitch to the billing app\n")
    text = json.dumps(compiled)
    assert "no app called" in text and "partner" in text


def test_switch_to_the_admin_still_means_a_person(apps):
    compiled = apps.compile_plain("# T\nLog in as an admin\nSwitch to the admin\n")
    assert compiled["tests"][0]["plan"]["steps"][1]["action"] == "switch_actor"


async def test_a_blocked_app_inside_a_test_blocks_the_whole_test(apps):
    """Policy must see every app a test enters, not only the one it starts in."""
    apps.config.environments["production"] = Environment(name="production", base_url="https://x")
    plan = {
        "name": "sneaky",
        "environment": "demo",
        "steps": [
            {"action": "use_environment", "environment": "production"},
            {"action": "navigate", "path": "/"},
        ],
    }
    verdict = apps.validate(plan)
    assert verdict["policy"]["allowed"] is False
    assert "production" in json.dumps(verdict["policy"]["violations"])
    ran = await apps.run(plan)
    assert ran["status"] == "blocked"


async def test_an_account_is_never_signed_in_to_an_app_it_was_not_set_up_for(apps):
    """STANDARD_USER is set up for demo only. Its password must not be typed
    into partner's form just because a test moved there."""
    result = await apps.run_plain(
        "# T\nLog in as a standard user\nIn partner:\n  Log in as STANDARD_USER\n"
    )
    assert result["overall"] != "passed"
    blob = json.dumps(result, default=str)
    assert "partner" in blob
    for secret in SECRETS:
        assert secret not in blob


async def test_waiting_with_refreshes_for_something_from_another_system(apps):
    result = await apps.run_plain(
        "# T\nGo to /eventually/job-1?after=3\n"
        'Wait up to 30 seconds for "Ready" to appear, refreshing every 2 seconds\n'
    )
    report = result["results"][0]["report"]
    assert result["overall"] == "passed", json.dumps(report, indent=1)[:2000]
    wait = report["steps"][1]["detail"]
    assert "refresh" in wait and "appeared after" in wait


async def test_a_wait_without_refreshing_does_not_see_a_page_that_never_reloads(apps):
    result = await apps.run_plain(
        '# T\nGo to /eventually/job-2?after=2\nWait up to 5 seconds for "Ready" to appear\n'
    )
    assert result["overall"] == "failed"


def test_the_longest_wait_is_ten_minutes(apps):
    compiled = apps.compile_plain('# T\nWait up to 11 minutes for "Done"\n')
    assert "10 minutes" in json.dumps(compiled)


def test_the_assistant_can_see_which_apps_work_together(apps):
    groups = {e["name"]: e.get("group") for e in apps.list_environments()}
    assert groups["demo"] == groups["partner"] == "shop"
