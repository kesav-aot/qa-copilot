"""Test strength: changing a test in ways that ought to break it.

Two tests of the same page against the live demo app. The strong one checks
text only the user list shows and signs in as an admin; the weak one checks
text that is on every page. The weak one must be told so, in plain words.
"""

from __future__ import annotations

import json

from qa_copilot.strength import changes_for, static_warnings

SECRETS = ["Adm1n-Demo-Pass!", "Us3r-Demo-Pass!", "admin@qa.local", "user@qa.local"]

STRONG = """# Admin reaches user management
Log in as an admin
Go to /users
Check the page shows "User Management"
"""

# "Users" is in the navigation bar on every page once signed in, so this
# passes without ever opening the user list - the classic weak test.
WEAK = """# Admin reaches user management, weakly
Log in as an admin
Go to /users
Check the page shows "Users"
"""


def outcome(result, kind):
    return [c["result"] for c in result["tests"][0]["changes"] if c["kind"] == kind]


async def test_a_strong_test_catches_every_change(copilot):
    result = await copilot.check_strength(STRONG)
    test = result["tests"][0]
    assert test["verdict"] == "measured", test
    results = {c["change"]: c["result"] for c in test["changes"]}
    assert "missed" not in results.values(), json.dumps(test, indent=1)
    # A less privileged account does not see User Management: the test proves
    # the permission.
    assert outcome(result, "weaker account") == ["caught"]
    assert outcome(result, "no sign-in") == ["caught"]


async def test_a_weak_test_is_told_what_it_misses_and_why(copilot):
    result = await copilot.check_strength(WEAK)
    test = result["tests"][0]
    skipped_nav = [
        c for c in test["changes"] if c["kind"] == "skipped step" and "/users" in c["change"]
    ]
    assert skipped_nav and skipped_nav[0]["result"] == "missed"
    assert "only that page shows" in skipped_nav[0]["what_it_means"]
    assert "MISSED" in result["text"]
    for secret in SECRETS:
        assert secret not in json.dumps(result)


async def test_a_test_that_changes_data_is_not_measured(copilot):
    result = await copilot.check_strength(
        "# Disable\nLog in as an admin\nGo to /users\nClick Disable for Rae Rivera\n"
        'Check the page shows "disabled"\n'
    )
    test = result["tests"][0]
    assert test["verdict"] == "not_measured"
    assert "changes data" in test["reason"]
    assert test["not_measured_because"] == "needs_approval"  # declined on purpose
    assert test["changes"] == []


async def test_a_failing_test_is_not_measured(copilot):
    result = await copilot.check_strength(
        '# Wrong\nLog in as an admin\nGo to /users\nCheck the page shows "Not on this page"\n'
    )
    assert "does not pass as it is" in result["tests"][0]["reason"]
    # Told apart from a test skipped on purpose, so the command can fail on it.
    assert result["tests"][0]["not_measured_because"] == "failing"


def test_changes_never_add_an_action(copilot):
    plan = copilot.compile_plain(STRONG)["tests"][0]["plan"]
    original = [s["action"] for s in plan["steps"]]
    for change in changes_for(plan, copilot.broker, limit=25):
        actions = [s["action"] for s in change.plan["steps"]]
        assert len(actions) <= len(original)
        assert set(actions) <= set(original)


def test_a_test_with_no_checks_is_flagged_without_running():
    assert static_warnings({"steps": [{"action": "navigate", "path": "/"}]})
    url_only = {"steps": [{"action": "assert", "kind": "url_contains", "expected": "/x"}]}
    assert "only checks the address" in static_warnings(url_only)[0]


def test_a_named_account_is_only_swapped_for_one_with_fewer_rights(copilot):
    from qa_copilot.strength import _weaker_identity

    broker = copilot.broker
    # The admin lacks the shopper's create_order, but has rights of its own:
    # an admin seeing a shopper's page is not a bug, so no swap.
    assert _weaker_identity({"identity": "STANDARD_USER"}, "demo", broker) is None
    # Nor the other way: the shopper's rights are not a subset of the admin's.
    assert _weaker_identity({"identity": "ADMIN_USER"}, "demo", broker) is None
    # By capability the test says what matters, so anyone lacking it will do.
    assert _weaker_identity({"capability": "manage_users"}, "demo", broker) == "STANDARD_USER"


def test_a_hand_over_test_is_only_changed_in_ways_that_can_run(copilot):
    """Swapping or removing the first person's sign-in left a later 'Switch
    back to' pointing at nobody: the run crashed and counted as caught."""
    plan = {"name": "h", "environment": "demo", "steps": [
        {"action": "authenticate", "capability": "manage_users"},
        {"action": "navigate", "path": "/users"},
        {"action": "authenticate", "identity": "STANDARD_USER"},
        {"action": "navigate", "path": "/dashboard"},
        {"action": "switch_actor", "identity": "ADMIN_USER"},
        {"action": "assert", "kind": "text", "expected": "User Management"},
    ]}
    for change in changes_for(plan, copilot.broker, limit=20):
        signed: set[str] = set()
        for step in change.plan["steps"]:
            if step["action"] == "authenticate":
                signed.add(step.get("identity") or "ADMIN_USER")
            if step["action"] == "switch_actor":
                assert step["identity"] in signed, (change.description, change.plan["steps"])
    kinds = [c.description for c in changes_for(plan, copilot.broker, limit=20)]
    assert 'skipped "log in as someone who can manage users"' not in kinds
    assert any(d.startswith("signed in as STANDARD_USER") for d in kinds)
