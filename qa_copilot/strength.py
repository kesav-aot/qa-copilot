"""Would this test notice if something broke?

A test that always passes is worse than no test: it gives confidence it has
not earned. This finds out by breaking things in small ways that ought to make
it fail, running the test against each, and reporting the ones it did not
notice, with what that means in plain words.

Two kinds of break. Changes to the *test*:

* an expected text becomes nonsense   -> the check matches something always there
* one action is skipped               -> nothing checks what that action did
* a less privileged account signs in  -> the test does not prove the permission
* nobody signs in                     -> the test does not prove the page is protected
* "shows" becomes "does not show"     -> the check passes either way

and breaks in the *application*, made from outside it so they work on any web
app in any language (see executor/faults.py):

* one data request answers with a server error -> nothing checked needs that data
* one data request answers with no data         -> nothing checked shows that data

Safety. A change only ever removes a step, changes what a check expects, or
signs in as someone with *fewer* rights. It never adds an action. Only tests
that need no approval are checked: a changed version of one can never be
riskier than the original, and every changed version still goes through the
policy gate like any other run. A test that changes data is not checked at
all - skipping the step before a "Delete" can change which row is deleted.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from qa_copilot.executor import faults

NONSENSE = "zq-no-such-text-{n}"
ACTIONS = {"click", "double_click", "fill", "select", "drag", "navigate", "switch_window"}


@dataclass
class Change:
    kind: str
    description: str
    if_missed: str
    plan: dict[str, Any]
    status: str = "not run"  # caught | missed | skipped | not run
    detail: str = ""
    fault: faults.Fault | None = None  # set for a break in the application


@dataclass
class Strength:
    name: str
    verdict: str  # measured | not_measured
    reason: str = ""
    # Why not measured: "invalid" and "failing" are problems with the test;
    # "needs_approval" is the tool declining, which is correct.
    because: str = ""
    changes: list[Change] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def caught(self) -> int:
        return sum(c.status == "caught" for c in self.changes)

    @property
    def ran(self) -> int:
        return sum(c.status in ("caught", "missed") for c in self.changes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "verdict": self.verdict,
            "reason": self.reason,
            **({"not_measured_because": self.because} if self.because else {}),
            "strength": f"{self.caught}/{self.ran}" if self.ran else None,
            "warnings": self.warnings,
            "changes": [
                {
                    "kind": c.kind,
                    "change": c.description,
                    "result": c.status,
                    **({"what_it_means": c.if_missed} if c.status == "missed" else {}),
                    **({"detail": c.detail} if c.detail else {}),
                }
                for c in self.changes
            ],
        }


# --- reading a test without running it ------------------------------------------


def static_warnings(plan: dict[str, Any]) -> list[str]:
    """Weaknesses visible without running anything."""
    steps = plan.get("steps") or []
    checks = [s for s in steps if s.get("action") == "assert"]
    if not checks:
        return ["it never checks anything, so it can only fail if the app crashes"]
    if all(s.get("kind") == "url_contains" for s in checks):
        return [
            "it only checks the address, which proves the page was reached, not "
            "that the page shows the right thing"
        ]
    return []


# --- making the changes -----------------------------------------------------------


def _say_step(step: dict[str, Any]) -> str:
    from qa_copilot.report import describe_step

    return describe_step(step)


def changes_for(plan: dict[str, Any], broker, limit: int = 10) -> list[Change]:
    """The changed versions worth running, most telling first."""
    steps: list[dict[str, Any]] = plan.get("steps") or []
    last_check = max((i for i, s in enumerate(steps) if s.get("action") == "assert"), default=-1)
    found: list[Change] = []

    def variant(edit) -> dict[str, Any]:
        new = copy.deepcopy(plan)
        edit(new["steps"])
        new["name"] = f"{plan.get('name', 'test')} [strength check]"
        return new

    # 1. A less privileged account, then nobody at all.
    for i, step in enumerate(steps):
        if step.get("action") != "authenticate":
            continue
        weaker = _weaker_identity(step, plan.get("environment", ""), broker)
        # Later "Switch back to" steps that mean this person. A change to the
        # sign-in must carry through to them, or the switch fails for a reason
        # that says nothing about the test, and would be counted as caught.
        later = _switches_to(steps, i, plan.get("environment", ""), broker)
        if weaker:
            found.append(
                Change(
                    "weaker account",
                    f"signed in as {weaker} instead of "
                    f"{step.get('identity') or 'someone who can ' + str(step.get('capability'))}",
                    "the test passed for an account that should not have been able to do "
                    "this, so it does not prove the permission. Add a check for something "
                    "only that kind of account can see or do.",
                    variant(lambda s, i=i, w=weaker, later=later: _swap_person(s, i, later, w)),
                )
            )
        if later:
            # Nobody to switch back to without this sign-in: not a fair change.
            continue
        found.append(
            Change(
                "no sign-in",
                f"skipped \"{_say_step(step)}\"",
                "the test passed with nobody signed in, so it does not prove the page "
                "is protected. If it should be, check for something only a signed-in "
                "person sees.",
                variant(lambda s, i=i: s.pop(i)),
            )
        )

    # 2. Each check made impossible, or turned around.
    for i, step in enumerate(steps):
        if step.get("action") != "assert":
            continue
        kind = step.get("kind")
        if kind == "text":
            nonsense = NONSENSE.format(n=i + 1)
            found.append(
                Change(
                    "wrong expectation",
                    f"expected \"{nonsense}\" instead of \"{step.get('expected')}\"",
                    "the check passed whatever it was told to expect, so it is not "
                    "really checking the page.",
                    variant(lambda s, i=i, t=nonsense: s[i].__setitem__("expected", t)),
                )
            )
        elif kind in ("visible", "not_visible"):
            flipped = "not_visible" if kind == "visible" else "visible"
            found.append(
                Change(
                    "turned around",
                    f"\"{_say_step(step)}\" turned into its opposite",
                    "the check passes either way, so it says nothing. The thing it looks "
                    "for may match something else on the page; name it more exactly.",
                    variant(lambda s, i=i, k=flipped: s[i].__setitem__("kind", k)),
                )
            )
        elif kind == "status":
            found.append(
                Change(
                    "wrong expectation",
                    f"expected status 599 instead of {step.get('expected')}",
                    "the status check passed whatever status it was told to expect.",
                    variant(lambda s, i=i: s[i].__setitem__("expected", "599")),
                )
            )

    # 3. Each action before the last check, skipped.
    for i, step in enumerate(steps[: max(last_check, 0)]):
        if step.get("action") not in ACTIONS:
            continue
        found.append(
            Change(
                "skipped step",
                f"skipped \"{_say_step(step)}\"",
                "the test still passed without this step, so nothing checks what it "
                "did. Add a check for its effect - or, for a 'Go to', check something "
                "only that page shows; a check matching text that is on every page "
                "passes anywhere.",
                variant(lambda s, i=i: s.pop(i)),
            )
        )
    return found[:limit]


def _swap_person(steps: list[dict[str, Any]], i: int, later: list[int], alias: str) -> None:
    """Sign in as ``alias`` at step i, and switch back to them, not the original."""
    steps[i] = {"action": "authenticate", "identity": alias}
    for j in later:
        steps[j] = {"action": "switch_actor", "identity": alias}


def _switches_to(steps: list[dict[str, Any]], i: int, environment: str, broker) -> list[int]:
    """Indexes of later switch_actor steps that go back to the person step i
    signs in."""
    def who(step: dict[str, Any]) -> str | None:
        try:
            return broker.resolve(
                identity=step.get("identity"), capability=step.get("capability"),
                environment=environment,
            ).alias
        except Exception:  # noqa: BLE001 - unknown: compare what was written
            return step.get("identity") or f"can:{step.get('capability')}"

    person = who(steps[i])
    out = []
    for j in range(i + 1, len(steps)):
        if steps[j].get("action") == "authenticate" and who(steps[j]) == person:
            break  # signed in afresh: later switches mean that sign-in
        if steps[j].get("action") == "switch_actor" and who(steps[j]) == person:
            out.append(j)
    return out


def _weaker_identity(step: dict[str, Any], environment: str, broker) -> str | None:
    """An account without the right this sign-in is for - fewest rights first.

    For "log in as someone who can manage users" that is anyone who cannot.
    For a named account the test does not say which right matters, so only an
    account with strictly fewer rights counts: one that merely has different
    rights (an admin in place of a shopper) may rightly see the same page.
    """
    try:
        original = broker.resolve(
            identity=step.get("identity"), capability=step.get("capability"),
            environment=environment,
        )
    except Exception:  # noqa: BLE001
        return None
    needed = {step["capability"]} if step.get("capability") else set(original.capabilities)
    candidates = sorted(
        (len(identity.capabilities), alias)
        for alias, identity in broker.config.identities.items()
        if alias != original.alias
        and identity.available_in(environment)
        and needed - set(identity.capabilities)
        and (step.get("capability") or set(identity.capabilities) < needed)
    )
    return candidates[0][1] if candidates else None


# --- running them ------------------------------------------------------------------


async def measure(
    copilot,
    plan: dict[str, Any],
    *,
    limit: int = 10,
    headless: bool = True,
    break_app: bool = True,
    app_limit: int = 6,
) -> Strength:
    name = str(plan.get("name") or "test")
    result = Strength(name, "not_measured", warnings=static_warnings(plan))

    verdict = copilot.validate(plan)
    policy = verdict.get("policy") or {}
    if not verdict.get("valid"):
        result.reason = "it is not a valid test"
        result.because = "invalid"
        return result
    if policy.get("requires_approval"):
        result.reason = (
            "it changes data. Changing such a test - skipping the step before a "
            "Delete, say - can change what gets deleted, so its strength is not "
            "measured automatically."
        )
        result.because = "needs_approval"
        return result

    with faults.recording() as seen:
        original = await copilot.run(plan, headless=headless, report=False)
    if original.get("status") != "passed":
        result.reason = (
            "it does not pass as it is. Make it pass first: a test that already fails "
            "cannot show whether it notices anything."
        )
        result.because = "failing"
        return result

    result.verdict = "measured"
    result.changes = changes_for(plan, copilot.broker, limit=limit)
    if break_app:
        hosts = _app_hosts(copilot.config)
        result.changes += app_changes_for(plan, seen.worth_breaking(hosts), limit=app_limit)
    for change in result.changes:
        if change.fault is None:
            report = await copilot.run(change.plan, headless=headless, report=False)
        else:
            with faults.injecting(change.fault) as injection:
                report = await copilot.run(change.plan, headless=headless, report=False)
            if not injection.hits:
                change.status = "skipped"
                change.detail = "the page did not make that request this time"
                continue
        status = report.get("status")
        if status == "passed":
            change.status = "missed"
        elif status in ("failed", "error"):
            change.status = "caught"
        else:
            # blocked or invalid: the change could not run, which says nothing.
            change.status = "skipped"
            change.detail = str(report.get("reason") or report.get("errors") or status)
    return result


def _app_hosts(config) -> set[str]:
    """The hosts of the applications under test: only their requests are broken,
    never a third party's."""
    hosts: set[str] = set()
    for env in config.environments.values():
        for url in (env.base_url, getattr(env, "api_base_url", None)):
            if url:
                hosts.add((urlsplit(url).hostname or "").lower())
    hosts.discard("")
    return hosts


def app_changes_for(
    plan: dict[str, Any], endpoints: list[faults.Endpoint], limit: int = 6
) -> list[Change]:
    """Breaks in the application: every data request with a server error first,
    then with no data, until the limit."""
    found: list[Change] = []
    for kind in ("error", "empty"):
        for endpoint in endpoints:
            fault = faults.Fault(endpoint, kind)
            if kind == "error":
                meaning = (
                    f"the test passed while {endpoint.says()} was failing, so nothing it "
                    "checks depends on that request. Check something the page shows "
                    "only when that data arrives - a number, a row, a name."
                )
            else:
                meaning = (
                    f"the test passed while {endpoint.says()} returned nothing, so it "
                    "does not check the data that request brings. Check a value from it."
                )
            found.append(
                Change("broken app" if kind == "error" else "empty app", fault.says(),
                       meaning, plan, fault=fault)
            )
    return found[:limit]


def render(strengths: list[Strength]) -> str:
    lines: list[str] = []
    for s in strengths:
        if s.verdict != "measured":
            lines.append(f"{s.name}")
            lines.append(f"  not measured: {s.reason}")
        else:
            lines.append(f"{s.name:<52} strength {s.caught}/{s.ran}")
            lines.append("─" * 70)
            for c in s.changes:
                mark = {"caught": "✓ caught ", "missed": "✗ MISSED ", "skipped": "· skipped"}.get(
                    c.status, "· " + c.status
                )
                lines.append(f"  {mark}  {c.description}")
                if c.status == "missed":
                    for chunk in _wrap(c.if_missed, 62):
                        lines.append(f"              {chunk}")
        for warning in s.warnings:
            lines.append(f"  ! {warning}")
        lines.append("")
    return "\n".join(lines)


def _wrap(text: str, width: int) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width) or [""]
