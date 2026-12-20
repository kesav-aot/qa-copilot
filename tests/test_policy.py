import pytest

from qa_copilot.config import PolicyConfig
from qa_copilot.dsl.schema import Risk, TestPlan
from qa_copilot.policy.engine import ApprovalStore, PolicyEngine, fingerprint


@pytest.fixture
def engine(tmp_path):
    return PolicyEngine(
        PolicyConfig(allowed_environments=["demo"]), ApprovalStore(tmp_path / "approvals")
    )


def plan(steps, environment="demo", risk="low", name="p"):
    return TestPlan.model_validate(
        {"version": 1, "name": name, "environment": environment, "risk": risk, "steps": steps}
    )


READ_ONLY = [
    {"action": "navigate", "path": "/dashboard"},
    {"action": "assert", "kind": "text", "expected": "Dashboard"},
]


def test_read_only_plan_runs_without_approval(engine):
    d = engine.evaluate(plan(READ_ONLY))
    assert d.risk is Risk.LOW
    assert d.can_execute and not d.requires_approval


def test_destructive_verb_raises_risk_and_demands_approval(engine):
    d = engine.evaluate(
        plan([{"action": "click", "target": {"testid": "disable-user-1"}}, *READ_ONLY])
    )
    assert d.risk is Risk.MEDIUM
    assert d.requires_approval and not d.can_execute


def test_api_delete_is_high_risk(engine):
    d = engine.evaluate(plan([{"action": "api_request", "method": "DELETE", "path": "/api/users/1"}]))
    assert d.risk is Risk.HIGH


def test_declared_risk_cannot_be_lowered_below_inferred(engine):
    d = engine.evaluate(plan([{"action": "api_request", "method": "DELETE", "path": "/x"}], risk="low"))
    assert d.risk is Risk.HIGH


def test_declared_risk_is_honoured_when_higher_than_inferred(engine):
    assert engine.evaluate(plan(READ_ONLY, risk="high")).risk is Risk.HIGH


def test_blocked_environment_is_never_allowed(engine):
    d = engine.evaluate(plan(READ_ONLY, environment="production"))
    assert not d.allowed and not d.can_execute
    assert any("blocked" in v for v in d.violations)


def test_environment_outside_the_allow_list_is_refused(engine):
    d = engine.evaluate(plan(READ_ONLY, environment="qa2"))
    assert not d.allowed


def test_human_approval_unblocks_exactly_one_plan(engine):
    p = plan([{"action": "click", "target": {"testid": "disable-user-1"}}, *READ_ONLY])
    d = engine.evaluate(p)
    assert not d.can_execute

    engine.approvals.approve(d.fingerprint, approver="qa-lead")
    assert engine.evaluate(p).can_execute

    # Any edit changes the fingerprint, so the approval no longer applies.
    edited = plan(
        [{"action": "click", "target": {"testid": "disable-user-2"}}, *READ_ONLY]
    )
    assert not engine.evaluate(edited).can_execute


def test_fingerprint_is_stable_and_order_independent_of_dict_keys():
    a = plan(READ_ONLY)
    b = TestPlan.model_validate(
        {"steps": READ_ONLY, "environment": "demo", "name": "p", "risk": "low", "version": 1}
    )
    assert fingerprint(a) == fingerprint(b)


def test_plan_without_assertions_warns(engine):
    d = engine.evaluate(plan([{"action": "navigate", "path": "/x"}]))
    assert any("no assertions" in w for w in d.warnings)


def test_an_assertion_mentioning_a_destructive_word_is_not_destructive(engine):
    """'Check the Delete button is not shown' is the authorization test you most
    want running unattended — it must not be gated behind an approval."""
    plan_ = plan(
        [
            {"action": "navigate", "path": "/users"},
            {
                "action": "assert",
                "kind": "not_visible",
                "target": {"describe": "the Delete button"},
            },
        ]
    )
    decision = engine.evaluate(plan_)
    assert decision.risk is Risk.LOW
    assert decision.can_execute


def test_clicking_something_destructive_is_still_flagged(engine):
    decision = engine.evaluate(
        plan(
            [
                {"action": "click", "target": {"describe": "the Delete button"}},
                {"action": "assert", "kind": "text", "expected": "gone"},
            ]
        )
    )
    assert decision.risk is Risk.MEDIUM


def test_taking_a_screenshot_named_after_a_deletion_is_not_destructive(engine):
    decision = engine.evaluate(
        plan(
            [
                {"action": "screenshot", "name": "after-delete"},
                {"action": "assert", "kind": "text", "expected": "gone"},
            ]
        )
    )
    assert decision.risk is Risk.LOW


# --- found by mutation testing ------------------------------------------------
# Each kills a change to policy/engine.py that the tests above let through:
# a way past the approval gate with every test still green.


@pytest.mark.parametrize(
    ("method", "risk"),
    [("GET", Risk.LOW), ("POST", Risk.LOW), ("PUT", Risk.MEDIUM), ("PATCH", Risk.MEDIUM),
     ("DELETE", Risk.HIGH)],
)
def test_an_api_call_that_changes_data_needs_approval(engine, method, risk):
    d = engine.evaluate(plan([{"action": "api_request", "method": method, "path": "/api/x"}]))
    assert d.risk is risk
    assert d.requires_approval is (risk is not Risk.LOW)


def test_the_fingerprint_is_a_32_character_hash_of_the_canonical_plan():
    a = plan(READ_ONLY)
    fp = fingerprint(a)
    assert len(fp) == 32 and int(fp, 16) >= 0
    import hashlib
    import json

    canonical = json.dumps(a.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    assert fp == hashlib.sha256(canonical.encode()).hexdigest()[:32], (
        "the CLI prints this exact fingerprint for a person to approve; it "
        "must not drift between versions"
    )


def test_an_approval_records_who_and_why_and_can_be_revoked(tmp_path):
    store = ApprovalStore(tmp_path / "deep" / "approvals")  # parents are created
    record = store.approve("abc123", approver="rae", note="reviewed")
    assert store.is_approved("abc123")
    saved = store.get("abc123")
    assert saved == record
    assert {k: saved[k] for k in ("fingerprint", "approver", "note")} == {
        "fingerprint": "abc123", "approver": "rae", "note": "reviewed",
    }
    assert saved["approved_at"].endswith("+00:00"), "timestamps are UTC"
    assert store.revoke("abc123") is True
    assert not store.is_approved("abc123")
    assert store.get("abc123") is None
    assert store.revoke("abc123") is False, "revoking twice says nothing was there"


def test_an_approval_store_reopens_an_existing_folder(tmp_path):
    ApprovalStore(tmp_path / "approvals").approve("fp", approver="a")
    assert ApprovalStore(tmp_path / "approvals").is_approved("fp")


def test_a_decision_reports_every_field_the_caller_reads(engine):
    d = engine.evaluate(plan([{"action": "click", "target": {"testid": "delete-x"}}, *READ_ONLY]))
    out = d.to_dict()
    assert out == {
        "allowed": True,
        "risk": "medium",
        "requires_approval": True,
        "approved": False,
        "can_execute": False,
        "fingerprint": d.fingerprint,
        "violations": [],
        "warnings": d.warnings,
    }


def test_the_highest_risk_in_a_plan_wins_whatever_the_order(engine):
    steps = [
        {"action": "api_request", "method": "DELETE", "path": "/api/x"},
        {"action": "click", "target": {"testid": "disable-1"}},
    ]
    assert engine.evaluate(plan(steps)).risk is Risk.HIGH
    assert engine.evaluate(plan(list(reversed(steps)))).risk is Risk.HIGH


# --- pinning the gate down (mutation testing found these unguarded) --------------


def test_filling_a_secret_by_hand_needs_approval(engine):
    d = engine.evaluate(plan([
        {"action": "fill_secret", "target": {"label": "PIN"}, "secret_ref": "secret://demo/pin"},
        *READ_ONLY,
    ]))
    assert d.risk is Risk.MEDIUM and d.requires_approval


def test_the_allow_list_refusal_names_the_list(engine):
    d = engine.evaluate(plan(READ_ONLY, environment="qa2"))
    assert d.violations == ["environment 'qa2' is not in the allow-list ['demo']"]


def test_the_step_limit_is_inclusive(tmp_path):
    engine = PolicyEngine(PolicyConfig(max_steps=2), ApprovalStore(tmp_path / "a"))
    assert engine.evaluate(plan(READ_ONLY)).allowed
    d = engine.evaluate(plan([*READ_ONLY, {"action": "navigate", "path": "/x"}]))
    assert d.violations == ["plan has 3 steps, policy limit is 2"]


CSS_CLICK = {"action": "click", "target": {"css": "#save"}}


def test_a_css_selector_is_a_warning_by_default(engine):
    d = engine.evaluate(plan([{"action": "navigate", "path": "/x"}, CSS_CLICK, *READ_ONLY]))
    # The step before it has no selector at all; that must not end the check.
    assert d.warnings == ["step 1 uses a raw CSS selector; prefer role/label/testid"]
    assert d.allowed


def test_a_css_selector_is_refused_when_policy_forbids_it(tmp_path):
    engine = PolicyEngine(PolicyConfig(allow_css_selectors=False), ApprovalStore(tmp_path / "a"))
    d = engine.evaluate(plan([CSS_CLICK, *READ_ONLY]))
    assert d.violations == ["step 0 uses a raw CSS selector, which policy forbids"]
    assert not d.allowed
    assert engine.evaluate(plan(READ_ONLY)).allowed  # no selector, no problem


@pytest.mark.parametrize("css_on", ["target", "to"])
def test_both_ends_of_a_drag_are_checked_for_css(tmp_path, css_on):
    engine = PolicyEngine(PolicyConfig(allow_css_selectors=False), ApprovalStore(tmp_path / "a"))
    drag = {"action": "drag", "target": {"text": "Text Field"}, "to": {"text": "Canvas"}}
    drag[css_on] = {"css": ".drop-zone"}
    d = engine.evaluate(plan([drag, *READ_ONLY]))
    assert d.violations == ["step 0 uses a raw CSS selector, which policy forbids"]


def test_the_no_assertion_warning_is_exact_and_only_when_needed(engine):
    d = engine.evaluate(plan([{"action": "navigate", "path": "/x"}]))
    assert d.warnings == [
        "plan contains no assertions — it can pass without verifying anything"
    ]
    assert engine.evaluate(plan(READ_ONLY)).warnings == []


def test_an_approval_with_no_note_records_an_empty_note(tmp_path):
    store = ApprovalStore(tmp_path / "a")
    assert store.approve("f" * 32, approver="qa-lead")["note"] == ""
    assert store.get("f" * 32)["note"] == ""
