"""Several people in one test, each in a browser of their own.

The second "Log in as" used to happen in the first person's browser, where
their session was still alive, so the sign-in page sent the browser straight
on and the form was never there to fill. A real workflow - a client submits,
a reviewer approves, the client sees the result - could not be written.
"""

from __future__ import annotations

import json

from qa_copilot.report import render_report

SECRETS = ["Adm1n-Demo-Pass!", "Us3r-Demo-Pass!", "admin@qa.local", "user@qa.local"]

HANDOVER = """# Admin and standard user take turns
Log in as an admin
Go to /users
Check the page shows "User Management"
Log in as a standard user
Go to /users
Check the page shows "Access denied"
Switch to the admin
Go to /users
Check the page shows "User Management"
"""


async def test_two_people_take_turns_without_signing_in_twice(copilot):
    result = await copilot.run_plain(HANDOVER)
    assert result["overall"] == "passed", json.dumps(result["results"][0]["report"], indent=1)[:3000]

    steps = result["results"][0]["report"]["steps"]
    assert [s.get("actor") for s in steps] == [
        "ADMIN_USER", "ADMIN_USER", "ADMIN_USER",
        "STANDARD_USER", "STANDARD_USER", "STANDARD_USER",
        "ADMIN_USER", "ADMIN_USER", "ADMIN_USER",
    ]
    # Back to the admin is a switch, not a second sign-in.
    assert "still signed in" in steps[6]["detail"]

    blob = json.dumps(result, default=str)
    for secret in SECRETS:
        assert secret not in blob


async def test_the_report_says_who_did_each_step(copilot):
    result = await copilot.run_plain(HANDOVER)
    test = result["results"][0]
    text = render_report(test["report"], test["plan"])
    assert "[as STANDARD_USER]" in text and "[as ADMIN_USER]" in text

    html = open(result["html_report"]["path"], encoding="utf-8").read()
    assert 'class="who">as STANDARD_USER<' in html


async def test_a_one_person_test_reads_exactly_as_before(copilot):
    result = await copilot.run_plain(
        "# Admin only\nLog in as an admin\nGo to /users\nCheck the page shows \"User Management\"\n"
    )
    test = result["results"][0]
    assert "[as " not in render_report(test["report"], test["plan"])


def test_switching_to_someone_who_never_signed_in_is_caught_by_check(copilot):
    compiled = copilot.compile_plain("# Wrong order\nLog in as an admin\nSwitch to the standard user\n")
    assert not compiled["understood"]
    problem = compiled["tests"][0]["problems"][0]
    assert problem["line"] == 3 and "Log in as" in problem["suggestion"]


def test_switching_back_by_capability_or_name_is_fine(copilot):
    for line in ("Switch back to ADMIN_USER", "Switch to someone who can manage users"):
        compiled = copilot.compile_plain(
            f"# Back\nLog in as an admin\nLog in as a standard user\n{line}\n"
            'Check the page shows "x"\n'
        )
        assert compiled["understood"], compiled


async def test_a_plan_that_switches_to_a_stranger_still_fails_clearly(copilot):
    plan = {
        "version": 1, "name": "Wrong order", "environment": "demo",
        "steps": [
            {"action": "authenticate", "identity": "ADMIN_USER"},
            {"action": "switch_actor", "identity": "STANDARD_USER"},
        ],
    }
    report = await copilot.run(plan, report=False)
    assert report["status"] in {"failed", "error"}
    detail = report["failure"]["detail"]
    assert "have not signed in in this test" in detail
    assert "ADMIN_USER" in detail and "Log in as" in detail


def test_switch_to_the_new_window_is_still_about_windows(copilot):
    compiled = copilot.compile_plain("# W\nLog in as an admin\nSwitch to the new tab\n")
    actions = [s["action"] for s in compiled["tests"][0]["plan"]["steps"]]
    assert actions == ["authenticate", "switch_window"]
