"""The phrase rules: ordinary English in, Test DSL steps out.

Every rule carries its own examples, and ``qa_copilot.plain.phrasebook`` builds
the user-facing reference from this list — so the documentation cannot drift
from what actually parses.

Rule order is significant. "Check the page shows X" must be tried before
"Check the X box", and "Go to the Users page" before "Click ...", or the wrong
rule wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

# --- shared fragments -------------------------------------------------------

Q = r"[\"'“”‘’]"
QUOTED = rf"{Q}(?P<what>[^\"'“”‘’]+){Q}"
END = r"\s*[.!]?\s*$"


def unquote(text: str | None) -> str:
    if not text:
        return ""
    text = text.strip().strip(".!,")
    match = re.match(rf"^{Q}(.*){Q}$", text)
    return (match.group(1) if match else text).strip()


@dataclass
class Built:
    """What a rule produced: DSL steps, a plain explanation, maybe a warning."""

    steps: list[dict[str, Any]] = field(default_factory=list)
    explain: str = ""
    warning: str | None = None
    error: str | None = None
    suggestion: str | None = None

    @classmethod
    def fail(cls, error: str, suggestion: str | None = None) -> "Built":
        return cls(error=error, suggestion=suggestion)


@dataclass
class Rule:
    name: str
    category: str
    pattern: re.Pattern[str]
    build: Callable[[re.Match[str], Any], Built]
    summary: str
    examples: list[str]


_SELECTOR = re.compile(r"(?i)^(?:css|selector)\s*[=:]\s*(?P<css>\S.*)$")


def _phrase_target(text: str | None, keep_quotes: bool = False) -> dict[str, Any]:
    """A phrase, or — when the author wrote ``css=...`` — an exact selector.

    Some things on a page have no name a person could say: a blank diagram
    canvas, an icon-only palette entry. The escape hatch keeps a test that
    needs one of those in plain English instead of forcing the whole file into
    the DSL for the sake of a single line.
    """
    raw = (text or "").strip()
    selector = _SELECTOR.match(raw) or _SELECTOR.match(unquote(raw))
    if selector:
        return {"css": selector.group("css").strip()}
    name = unquote(raw)
    if keep_quotes and name and re.match(rf"^{Q}.*{Q}[.!,]?$", raw):
        # Quoted means "exactly this". Without the quotes the resolver reads a
        # trailing word as a kind of thing, and a palette entry called
        # "Text Field" is searched for as a field called "Text".
        return {"describe": f'"{name}"'}
    return {"describe": name}


def _target(match: re.Match[str], key: str = "what") -> dict[str, Any]:
    """Build a late-binding target from a phrase, honouring 'in the X row'."""
    target = _phrase_target(match.group(key))
    within = match.groupdict().get("within")
    if within and "describe" in target:
        target["within"] = unquote(within)
    return target


def _say(target: dict[str, Any]) -> str:
    if target.get("describe"):
        return unquote(target["describe"])
    return f"the element matching {target.get('css')}"


# --- authentication ---------------------------------------------------------

_CAPABILITY_PHRASE = re.compile(
    r"(?i)^(?:someone|a user|a person|anyone|an account)?\s*"
    r"(?:who|that)?\s*(?:can|has permission to|is able to)\s+(?P<cap>.+)$"
)


def _resolve_actor(who: str, ctx) -> tuple[dict[str, Any] | None, str, str | None]:
    """Turn 'an admin' / 'ADMIN_USER' / 'someone who can manage settings' into an
    authenticate step. Returns (step, explanation, error)."""
    raw = who.strip().strip(".")
    cleaned = re.sub(r"(?i)^(?:an?|the)\s+", "", raw).strip()

    # 1. An explicit alias, however they capitalised it.
    aliases = {a.upper(): a for a in ctx.identities}
    key = re.sub(r"[\s-]+", "_", cleaned).upper()
    if key in aliases:
        alias = aliases[key]
        return (
            {"action": "authenticate", "identity": alias},
            f"log in as {alias} — the password comes from the secret store, "
            f"it is never in this file",
            None,
        )

    # 2. "someone who can manage settings"
    phrase = _CAPABILITY_PHRASE.match(cleaned)
    if phrase:
        wanted = re.sub(r"[\s-]+", "_", phrase.group("cap").strip().strip(".")).lower()
        if wanted in ctx.capabilities:
            return (
                {"action": "authenticate", "capability": wanted},
                f"log in as whoever can {wanted.replace('_', ' ')}",
                None,
            )
        return (
            None,
            "",
            f'no test account can "{phrase.group("cap").strip()}". '
            f"Available: {ctx.capability_list()}",
        )

    # 3. A role word — "an admin", "a standard user", "a customer".
    for pattern, capabilities in _ROLE_WORDS:
        if pattern.search(cleaned):
            for capability in capabilities:
                if capability in ctx.capabilities:
                    return (
                        {"action": "authenticate", "capability": capability},
                        f"log in as {cleaned} (a test account that can "
                        f"{capability.replace('_', ' ')})",
                        None,
                    )

    return (
        None,
        "",
        f'I do not know who "{raw}" is.\n'
        f"  Test accounts you can use: {ctx.identity_list()}\n"
        f"  Or say what they need to do: \"log in as someone who can "
        f"{next(iter(sorted(ctx.capabilities)), 'browse')}\"",
    )


_ROLE_WORDS: list[tuple[re.Pattern[str], list[str]]] = [
    # formsflow's three roles, and the words the qa-formsflow skill tells
    # setup to use for them. Before "user", which would otherwise take
    # "a designer user" for a plain browse account.
    (re.compile(r"(?i)\b(form\s+)?designers?\b"), ["design_forms"]),
    (re.compile(r"(?i)\breviewers?\b"), ["review_tasks"]),
    (re.compile(r"(?i)\b(client|submitter|applicant)s?\b"), ["submit_forms", "browse"]),
    (re.compile(r"(?i)\badmin(istrator)?\b"), ["manage_users", "manage_settings", "admin"]),
    (re.compile(r"(?i)\bsuper ?user\b"), ["manage_settings", "admin"]),
    (re.compile(r"(?i)\b(standard|normal|regular|ordinary|basic)\b"), ["browse"]),
    (re.compile(r"(?i)\b(customer|shopper|buyer)\b"), ["create_order", "browse"]),
    (re.compile(r"(?i)\b(viewer|read[- ]only)\b"), ["browse"]),
    (re.compile(r"(?i)\buser\b"), ["browse"]),
]


def _build_login(match: re.Match[str], ctx) -> Built:
    step, explain, error = _resolve_actor(match.group("who"), ctx)
    if error:
        return Built.fail(error)
    return Built(steps=[step], explain=explain)  # type: ignore[list-item]


def _build_switch_actor(match: re.Match[str], ctx) -> Built:
    """'Switch to the client': back to someone who signed in earlier.

    Same words for who as 'Log in as', so a test reads the same either way.
    """
    step, _explain, error = _resolve_actor(match.group("who"), ctx)
    if error:
        return Built.fail(error)
    step = {**step, "action": "switch_actor"}  # type: ignore[dict-item]
    who = step.get("identity") or "whoever can " + str(step.get("capability")).replace("_", " ")
    return Built(
        steps=[step],
        explain=f"carry on as {who}, who signed in earlier in this test (nothing is typed)",
    )


def _build_login_bare(match: re.Match[str], ctx) -> Built:
    return Built.fail(
        "say who to log in as",
        f'try "log in as an admin", or one of: {ctx.identity_list()}',
    )


def _build_logout(match: re.Match[str], ctx) -> Built:
    return Built(
        steps=[{"action": "click", "target": {"describe": "Sign out"}}],
        explain="click Sign out",
        warning='assumes the link is called "Sign out"; if it is not, say '
        '"click <whatever it says>" instead',
    )


# --- navigation -------------------------------------------------------------

def _to_path(where: str) -> tuple[str, bool]:
    """Return (path, was_guessed)."""
    text = unquote(where)
    if text.startswith(("http://", "https://", "/")):
        return text, False
    cleaned = re.sub(r"(?i)\b(the|a|an|page|screen|tab|section|view)\b", " ", text)
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", cleaned).strip("-").lower()
    return "/" + cleaned, True


def _build_navigate(match: re.Match[str], ctx) -> Built:
    path, guessed = _to_path(match.group("where"))
    return Built(
        steps=[{"action": "navigate", "path": path}],
        explain=f"go to {path}",
        warning=(
            f"I worked out {path!r} from your wording — I will find out at run time "
            f"whether that page exists. If it lives somewhere else, write the "
            f'address itself, e.g. "Go to /admin/users"'
            if guessed
            else None
        ),
    )


# --- interaction ------------------------------------------------------------

_PASSWORDY = re.compile(r"(?i)\b(password|passwd|pwd|api[_-]?key|token|secret)\b")


_KIND_WORDS = {
    "button", "buttons", "link", "links", "field", "fields", "box", "boxes",
    "checkbox", "check box", "dropdown", "drop down", "select", "tab", "tabs",
    "heading", "title", "icon", "menu", "menu item", "option", "input", "row",
    "page", "screen", "form", "toggle", "switch", "textarea",
}


def _build_click(match: re.Match[str], ctx) -> Built:
    groups = match.groupdict()
    within = (groups.get("within") or "").strip().lower().strip(".")
    if within in _KIND_WORDS:
        # "Click the Sign in button" — the preposition is part of the label.
        whole = f"{groups.get('what', '')} {groups.get('within', '')}".strip()
        return Built(
            steps=[{"action": "click", "target": {"describe": whole}}],
            explain=f"click {whole}",
        )
    target = _target(match)
    if not _say(target).strip():
        return Built.fail("say what to click", 'e.g. "click the Save button"')
    return Built(
        steps=[{"action": "click", "target": target}],
        explain=f"click {_say(target)}"
        + (f" in the {target['within']!r} row" if target.get("within") else ""),
    )


def _build_drag(match: re.Match[str], ctx) -> Built:
    source = _phrase_target(match.group("what"), keep_quotes=True)
    destination = _phrase_target(match.group("to"), keep_quotes=True)
    if not _say(source).strip() or not _say(destination).strip():
        return Built.fail(
            "say what to drag and where to drop it",
            'e.g. "Drag Text Field onto the form area"',
        )
    step: dict[str, Any] = {"action": "drag", "target": source, "to": destination}
    explain = f"drag {_say(source)} and drop it on {_say(destination)}"
    if match.groupdict().get("x"):
        step["offset_x"], step["offset_y"] = int(match.group("x")), int(match.group("y"))
        explain += f", {step['offset_x']} across and {step['offset_y']} down from its top-left corner"
    return Built(steps=[step], explain=explain)


def _build_type(match: re.Match[str], ctx) -> Built:
    value = unquote(match.group("value"))
    target = _target(match, "field")
    if _PASSWORDY.search(target.get("describe", "")) or _PASSWORDY.search(value):
        return Built.fail(
            "that looks like a credential, and credentials must never be written "
            "in a test file",
            'use "log in as <who>" instead — the real value is fetched from the '
            "secret store at the moment it is needed",
        )
    return Built(
        steps=[{"action": "fill", "target": target, "value": value}],
        explain=f"type {value!r} into {_say(target)}",
    )


def _build_select(match: re.Match[str], ctx) -> Built:
    return Built(
        steps=[
            {
                "action": "select",
                "target": _target(match, "field"),
                "option": unquote(match.group("value")),
            }
        ],
        explain=f"choose {unquote(match.group('value'))!r} from "
        f"{unquote(match.group('field'))}",
    )


def _build_tick(match: re.Match[str], ctx) -> Built:
    target = _target(match)
    return Built(
        steps=[{"action": "click", "target": target}],
        explain=f"tick {_say(target)}",
    )


# --- waiting ----------------------------------------------------------------

def _build_wait_text(match: re.Match[str], ctx) -> Built:
    target = _phrase_target(match.group("what"))
    return Built(
        steps=[{"action": "wait_for", "target": target, "timeout_ms": 15_000}],
        explain=f"wait for {_say(target)!r} to appear (up to 15s)",
    )


def _build_wait_long(match: re.Match[str], ctx) -> Built:
    """'Wait up to 2 minutes for "Approved" to appear, refreshing the page'.

    For a change that arrives from another application through a background
    job: it can take minutes, and on many pages it only shows after a reload.
    """
    amount = int(match.group("n"))
    unit = match.group("unit").lower()
    seconds = amount * 60 if unit.startswith("m") else amount
    if seconds > 600:
        return Built.fail(
            "the longest wait is 10 minutes",
            "a step that needs longer is usually waiting for something that "
            "is not going to happen; check the other application by hand first",
        )
    seconds = max(seconds, 1)
    target = _phrase_target(match.group("what"))
    step: dict[str, Any] = {"action": "wait_for", "target": target, "timeout_ms": seconds * 1000}
    how = f"up to {amount} {unit}"
    if match.group("refresh"):
        every = int(match.group("every") or 0) or min(max(seconds // 12, 5), 30)
        step["reload_every_s"] = min(max(every, 2), 120)
        how += f", refreshing the page every {step['reload_every_s']}s"
    return Built(steps=[step], explain=f"wait for {_say(target)!r} to appear ({how})")


def _build_use_app(match: re.Match[str], ctx) -> Built:
    """'Switch to the bpm app': the following steps work in another application."""
    name = match.group("app").strip().lower()
    known = {e.lower(): e for e in ctx.environments}
    if name not in known:
        return Built.fail(
            f'there is no app called "{match.group("app")}"',
            f"apps you can use: {', '.join(ctx.environments) or '<none configured>'}",
        )
    app = known[name]
    return Built(
        steps=[{"action": "use_environment", "environment": app}],
        explain=f"carry on in {app}: addresses and sign-ins now use that app",
    )


def _build_remember(match: re.Match[str], ctx) -> Built:
    name = match.group("name")
    groups = match.groupdict()
    if groups.get("url"):
        return Built(
            steps=[{"action": "remember", "name": name, "source": "url_part"}],
            explain=f"remember the last part of the address as {{{name}}}",
        )
    source = "number" if groups.get("kind", "").lower() in {"number", "id"} else "text"
    target = _phrase_target(match.group("what"))
    what = "the number in or next to" if source == "number" else "the text of"
    return Built(
        steps=[{"action": "remember", "name": name, "source": source, "target": target}],
        explain=f"remember {what} {_say(target)!r} as {{{name}}} — write {{{name}}} "
        f"in a later step to use it",
    )


def _build_wait_seconds(match: re.Match[str], ctx) -> Built:
    seconds = min(int(match.group("n")), 30)
    return Built(
        steps=[{"action": "pause", "seconds": seconds}],
        explain=f"wait {seconds} seconds",
        warning="a fixed wait makes tests slow and flaky. Prefer "
        '"wait for <something> to appear"',
    )


# --- assertions -------------------------------------------------------------

def _build_check_text(match: re.Match[str], ctx) -> Built:
    what = unquote(match.group("what"))
    return Built(
        steps=[{"action": "assert", "kind": "text", "expected": what}],
        explain=f"check the page shows {what!r}",
    )


def _build_check_visible(match: re.Match[str], ctx) -> Built:
    target = _target(match)
    return Built(
        steps=[{"action": "assert", "kind": "visible", "target": target}],
        explain=f"check {_say(target)} is on the page",
    )


def _build_check_not_visible(match: re.Match[str], ctx) -> Built:
    target = _target(match)
    return Built(
        steps=[{"action": "assert", "kind": "not_visible", "target": target}],
        explain=f"check {_say(target)} is NOT on the page",
    )


def _build_check_url(match: re.Match[str], ctx) -> Built:
    expected = unquote(match.group("what"))
    return Built(
        steps=[{"action": "assert", "kind": "url_contains", "expected": expected}],
        explain=f"check the web address contains {expected!r}",
    )


def _build_check_status(match: re.Match[str], ctx) -> Built:
    code = int(match.group("code"))
    return Built(
        steps=[{"action": "assert", "kind": "status", "expected": code}],
        explain=f"check the last API call returned {code}",
    )


# --- api --------------------------------------------------------------------

def _build_api(match: re.Match[str], ctx) -> Built:
    method = match.group("method").upper()
    path = match.group("path").rstrip(".,;")
    step: dict[str, Any] = {"action": "api_request", "method": method, "path": path}
    explain = f"call {method} {path}"

    who = match.groupdict().get("who")
    if who:
        actor, _, error = _resolve_actor(who, ctx)
        if error:
            return Built.fail(error)
        if actor and actor.get("identity"):
            step["identity"] = actor["identity"]
            explain += f" as {actor['identity']}"
        elif actor and actor.get("capability"):
            # Keep the capability rather than pinning an alias: the plan stays
            # portable, and the broker applies least privilege at run time.
            step["capability"] = actor["capability"]
            chosen = ctx.identity_for_capability(actor["capability"])
            explain += (
                f" as {chosen}" if chosen
                else f" as whoever can {actor['capability'].replace('_', ' ')}"
            )

    code = match.groupdict().get("code")
    if code:
        step["expect_status"] = int(code)
        explain += f", expecting {code}"
    return Built(steps=[step], explain=explain)


# --- misc -------------------------------------------------------------------

def _build_screenshot(match: re.Match[str], ctx) -> Built:
    name = unquote(match.groupdict().get("name") or "") or "screenshot"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "screenshot"
    return Built(steps=[{"action": "screenshot", "name": slug}], explain=f"take a screenshot ({slug})")


def _build_switch_new(match: re.Match[str], ctx) -> Built:
    return Built(
        steps=[{"action": "switch_window", "to": "new"}],
        explain="work in the window or tab the last click opened",
    )


def _build_switch_back(match: re.Match[str], ctx) -> Built:
    return Built(
        steps=[{"action": "switch_window", "to": "previous"}],
        explain="close that window and carry on in the previous one",
    )


def _build_note(match: re.Match[str], ctx) -> Built:
    return Built(steps=[], explain=f"note: {match.group('text').strip()}")


# --- the rule table ---------------------------------------------------------
#
# Order matters. Assertions come before actions so "Check the page shows X" is
# not read as "Check the X box"; navigation comes before clicking.

RULES: list[Rule] = [
    Rule(
        "note", "Notes",
        re.compile(r"(?i)^(?:note|comment|reminder)\s*[:\-]\s*(?P<text>.+)$"),
        _build_note,
        "A comment. Recorded in the report, does nothing.",
        ["Note: this covers ticket QA-4417"],
    ),
    # --- windows and tabs
    Rule(
        "switch to the new window", "Moving around",
        re.compile(
            r"(?i)^(?:switch|move|go)\s+(?:over\s+)?to\s+(?:the\s+)?"
            r"(?:new(?:ly\s+opened)?\s+)?(?:window|tab|popup|pop-up)" + END
        ),
        _build_switch_new,
        "Work in the window or tab the last click opened. Needed when a link "
        "opens a product, document or report in a new tab: without it every "
        "later step runs against the page you were already on.",
        [
            "Switch to the new window",
            "Switch to the new tab",
            "Go to the new tab",
        ],
    ),
    Rule(
        "back to the previous window", "Moving around",
        re.compile(
            r"(?i)^(?:switch|move|go)\s+back\s+to\s+(?:the\s+)?"
            r"(?:previous|original|first|opener|earlier)\s+(?:window|tab|page)" + END
        ),
        _build_switch_back,
        "Close the window that was opened and carry on in the one before it.",
        [
            "Go back to the previous tab",
            "Switch back to the original window",
        ],
    ),
    # --- authentication
    Rule(
        "log in", "Signing in",
        re.compile(
            r"(?i)^(?:log|sign)\s*-?\s*in"
            r"(?:\s+to\s+(?:the\s+)?\S+)?\s+as\s+(?P<who>.+?)" + END
        ),
        _build_login,
        "Sign in as a test account. Never write a password — name the person or "
        "what they need to be able to do.",
        [
            "Log in as an admin",
            "Log in as ADMIN_USER",
            "Sign in as a standard user",
            "Log in as someone who can manage settings",
        ],
    ),
    # --- several applications (before "switch person": "Switch to the bpm
    # app" names an app, not a person)
    Rule(
        "use another app", "Several apps",
        re.compile(
            r"(?i)^(?:(?:switch|move|go)\s+(?:over\s+|back\s+)?to|use|now\s+in)\s+(?:the\s+)?"
            r"(?P<app>[\w.-]+)\s+(?:app|application|site|environment|system)" + END
        ),
        _build_use_app,
        "Carry on in another application: later addresses and sign-ins use it. "
        "The same person stays signed in, so with single sign-on nothing is "
        "typed again. For a block of steps, write 'In bpm:' and indent them.",
        ["Switch to the bpm app", "Use the analytics app", "Go back to the web app"],
    ),
    Rule(
        "remember", "Several apps",
        re.compile(
            r"(?i)^(?:remember|note|save|keep)\s+(?:the\s+)?(?:"
            r"(?P<url>(?:last\s+part\s+of\s+the\s+|id\s+in\s+the\s+)?(?:page\s+)?(?:address|url))"
            r"|(?P<kind>number|id|text)\s+(?:of|in|from|next\s+to|beside|for|shown\s+(?:in|next\s+to|for))\s+"
            r"(?P<what>.+?))"
            r"\s+as\s+\{?(?P<name>[A-Za-z][A-Za-z0-9_]{0,31})\}?" + END
        ),
        _build_remember,
        "Read a value off the page — a submission number, an order ID — to use "
        "later as {name}, for example to find the same record in another app.",
        [
            'Remember the number next to "Submission ID" as request',
            'Remember the text of the "Order reference" field as order',
            "Remember the last part of the address as form_id",
        ],
    ),
    Rule(
        "switch person", "Signing in",
        # Not "go to": that is navigation. Windows and tabs are matched above.
        re.compile(r"(?i)^(?:switch|change)\s+(?:back\s+)?to\s+(?P<who>.+?)" + END),
        _build_switch_actor,
        "Carry on as someone who signed in earlier in this test. Each person "
        "has their own browser, so the first is still signed in and nothing is "
        "typed again. For a test that passes work from one person to another.",
        ["Switch to the client", "Switch back to ADMIN_USER", "Switch to the reviewer"],
    ),
    Rule(
        "log in (no actor)", "Signing in",
        re.compile(r"(?i)^(?:log|sign)\s*-?\s*in" + END),
        _build_login_bare,
        "Rejected — say who.",
        [],
    ),
    Rule(
        "log out", "Signing in",
        re.compile(r"(?i)^(?:log|sign)\s*-?\s*out" + END),
        _build_logout,
        "Click the Sign out link.",
        ["Log out"],
    ),
    # --- assertions (before actions)
    Rule(
        "check status", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert)?\s*(?:that\s+)?"
            r"(?:the\s+)?(?:response|request|call|api)?\s*"
            r"(?:status|status code|response code)\s*(?:code\s*)?"
            r"(?:is|was|should be|equals|=)?\s*(?P<code>\d{3})" + END
        ),
        _build_check_status,
        "Check the status code of the most recent API call.",
        ["Check the status is 403", "The response status should be 200"],
    ),
    Rule(
        "check url", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert)?\s*(?:that\s+)?"
            r"(?:the\s+)?(?:url|address|link|page address)\s+"
            r"(?:should\s+)?(?:contains?|includes?|is|ends with|has)\s+(?P<what>.+?)" + END
        ),
        _build_check_url,
        "Check the browser address bar.",
        ["Check the URL contains /users", "The URL should contain /dashboard"],
    ),
    Rule(
        "check not visible", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert)?\s*(?:that\s+)?"
            r"(?:i\s+|we\s+|the user\s+)?(?:should\s+not|can\s?not|cannot|do\s+not|does\s+not|is\s+not|are\s+not)"
            r"\s+(?:see|show|display|be)\w*\s+(?P<what>.+?)"
            r"(?:\s+in\s+the\s+(?P<within>.+?)\s+row)?" + END
        ),
        _build_check_not_visible,
        "Check something is absent.",
        ["Check I should not see the Delete button", "Verify that Disable is not shown"],
    ),
    Rule(
        "check not shown", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert)?\s*(?:that\s+)?"
            r"(?P<what>.+?)\s+(?:is|are)\s+(?:not|no longer)\s+"
            r"(?:shown|displayed|visible|present|there)" + END
        ),
        _build_check_not_visible,
        "Check something is absent.",
        ['Check "Disable" is no longer shown', "Verify the Save button is not visible"],
    ),
    Rule(
        "check page shows", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert|make sure)?\s*(?:that\s+)?"
            r"(?:the\s+)?(?:page|screen|it|result|response|table|list)\s+"
            r"(?:should\s+)?(?:shows?|says?|displays?|contains?|includes?|reads?)\s+"
            r"(?P<what>.+?)" + END
        ),
        _build_check_text,
        "Check some text appears anywhere on the page.",
        [
            'Check the page shows "User Management"',
            'The page should say "Order placed"',
        ],
    ),
    Rule(
        "check text displayed", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert|make sure)\s*(?:that\s+)?"
            r"(?P<what>.+?)\s+(?:is|are)\s+"
            r"(?:shown|displayed|present|there|visible on the page)" + END
        ),
        _build_check_text,
        "Check some text appears.",
        ['Verify "Access denied" is displayed'],
    ),
    Rule(
        "check i see", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert|make sure)?\s*(?:that\s+)?"
            r"(?:i|we|the user)\s+(?:can\s+)?(?:should\s+)?(?:see|sees)\s+(?P<what>.+?)"
            r"(?:\s+in\s+the\s+(?P<within>.+?)\s+row)?" + END
        ),
        _build_check_visible,
        "Check an element is on the page.",
        ["Check I can see the Save button", "Verify I see Sign out"],
    ),
    Rule(
        "check visible", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert|make sure)\s*(?:that\s+)?"
            r"(?P<what>.+?)\s+(?:is|are)\s+visible" + END
        ),
        _build_check_visible,
        "Check an element is on the page.",
        ["Check the Users heading is visible"],
    ),
    Rule(
        "check bare text", "Checking",
        re.compile(
            r"(?i)^(?:check|verify|confirm|expect|assert|make sure)\s+(?:that\s+)?"
            + QUOTED + END
        ),
        lambda m, ctx: _build_check_text(m, ctx),
        "Check some exact text appears.",
        ['Check "Orders today"'],
    ),
    # --- api
    Rule(
        "api call", "API",
        re.compile(
            r"(?i)^(?:call|send|make|issue|do|perform)?\s*(?:an?\s+)?"
            r"(?P<method>GET|POST|PUT|PATCH|DELETE|HEAD)\s+(?:request\s+)?(?:to\s+)?"
            r"(?P<path>/\S+)"
            r"(?:\s+as\s+(?P<who>.+?))?"
            r"(?:\s*(?:and|,)?\s*(?:it\s+)?(?:should\s+)?(?:returns?|gives?|expect(?:ing)?)\s+(?P<code>\d{3}))?"
            + END
        ),
        _build_api,
        "Call an API endpoint. The auth token is attached by the runner; you never "
        "see it or write it.",
        [
            "Call GET /api/users as an admin",
            "GET /api/users should return 200",
            "DELETE /api/orders/1 as an admin, expecting 204",
        ],
    ),
    # --- waiting
    Rule(
        "wait long", "Waiting",
        re.compile(
            r"(?i)^wait\s+(?:for\s+)?(?:up\s+to|at\s+most)\s+(?P<n>\d+)\s*"
            r"(?P<unit>minutes?|mins?|m|seconds?|secs?|s)\s+for\s+(?:the\s+page\s+to\s+show\s+)?"
            r"(?P<what>.+?)(?:\s+to\s+(?:appear|show(?:\s+up)?|be\s+(?:shown|visible)))?"
            r"(?P<refresh>\s*,?\s*(?:refreshing|reloading)(?:\s+the\s+page)?"
            r"(?:\s+every\s+(?P<every>\d+)\s*(?:seconds?|secs?|s))?)?" + END
        ),
        _build_wait_long,
        "Wait longer — up to 10 minutes — for something that comes from another "
        "app or a background job. Add 'refreshing the page' when it only shows "
        "after a reload. The report says how long it actually took.",
        [
            'Wait up to 2 minutes for "Approved" to appear, refreshing the page',
            'Wait up to 90 seconds for "Leave request" to appear',
            'Wait up to 5 minutes for "Done", refreshing every 20 seconds',
        ],
    ),
    Rule(
        "wait for", "Waiting",
        re.compile(
            r"(?i)^wait\s+(?:for|until)\s+(?:the\s+)?(?:page\s+(?:to\s+)?(?:shows?|says?|displays?)\s+)?"
            r"(?P<what>.+?)(?:\s+(?:to\s+)?appears?)?" + END
        ),
        _build_wait_text,
        "Wait for something to show up, up to 15 seconds.",
        ['Wait for the page to show "Done"', "Wait for the Save button"],
    ),
    Rule(
        "wait seconds", "Waiting",
        re.compile(r"(?i)^(?:wait|pause|sleep)\s+(?:for\s+)?(?P<n>\d+)\s*(?:s|secs?|seconds?)?" + END),
        _build_wait_seconds,
        "Wait a fixed number of seconds. Discouraged — prefer waiting for something.",
        ["Wait 2 seconds"],
    ),
    # --- navigation (before click)
    Rule(
        "navigate", "Moving around",
        re.compile(
            r"(?i)^(?:go\s+to|navigate\s+to|open|visit|browse\s+to|load)\s+(?P<where>.+?)" + END
        ),
        _build_navigate,
        "Go to a page. Give the address if you know it; a name will be guessed at.",
        ["Go to /users", "Open the Dashboard page", "Visit https://example.com/help"],
    ),
    # --- forms
    Rule(
        "select from", "Filling in forms",
        re.compile(
            r"(?i)^(?:select|choose|pick|set)\s+(?P<value>.+?)\s+"
            r"(?:from|in)\s+(?P<field>.+?)" + END
        ),
        _build_select,
        "Pick an option from a dropdown.",
        ['Select "Premium" from the Plan dropdown', "Choose United Kingdom from Country"],
    ),
    Rule(
        "type into", "Filling in forms",
        re.compile(
            r"(?i)^(?:type|enter|input|write|put)\s+(?P<value>.+?)\s+"
            r"(?:into|in)\s+(?P<field>.+?)" + END
        ),
        _build_type,
        "Type into a field. Never a password — use 'log in as'.",
        ['Type "blue widget" into the Search box', "Enter 2 in the Quantity field"],
    ),
    Rule(
        "fill with", "Filling in forms",
        re.compile(
            r"(?i)^(?:fill\s+(?:in\s+)?|set\s+)(?P<field>.+?)\s+"
            r"(?:with|to|=)\s+(?P<value>.+?)" + END
        ),
        _build_type,
        "Type into a field, named first.",
        ['Fill in Email with someone@example.com', 'Set Quantity to 3'],
    ),
    Rule(
        "tick", "Filling in forms",
        re.compile(
            r"(?i)^(?:tick|untick|toggle|switch\s+on|switch\s+off|turn\s+on|turn\s+off)\s+"
            r"(?:the\s+)?(?P<what>.+?)(?:\s+(?:check\s?box|box|toggle|switch))?" + END
        ),
        _build_tick,
        "Toggle a checkbox or switch.",
        ['Tick "Remember me"', "Turn on Email notifications"],
    ),
    Rule(
        "check the box", "Filling in forms",
        re.compile(
            r"(?i)^check\s+(?:the\s+)?(?P<what>.+?)\s+(?:check\s?box|box|toggle|switch)" + END
        ),
        _build_tick,
        "Toggle a checkbox. ('Tick' is clearer — 'check' also starts an assertion.)",
        ['Check the "Remember me" checkbox'],
    ),
    # --- dragging --------------------------------------------------------
    Rule(
        "drag onto", "Dragging",
        re.compile(
            r"(?i)^drag\s+(?:and\s+drop\s+)?(?:the\s+)?"
            r"(?P<what>[\"“‘'][^\"“”‘’']+[\"”’']|.+?)\s+"
            r"(?:and\s+drop\s+(?:it\s+)?)?(?:onto|on\s+to|into|in\s+to|on|over|to)\s+"
            r"(?P<to>.+?)"
            r"(?:\s+at\s+(?P<x>\d+)\s*,\s*(?P<y>\d+))?" + END
        ),
        _build_drag,
        "Pick something up and drop it somewhere else — how form builders and "
        "diagram editors are driven. Add 'at 300, 200' to choose the spot inside "
        "the destination, measured from its top-left corner. For something with "
        "no name on screen, such as a blank canvas, write css= and its selector.",
        [
            'Drag "Text Field" onto the form area',
            "Drag the Task card to the Done column",
            'Drag css=.palette .entry[title="Create Task"] onto css=.canvas at 300, 200',
        ],
    ),
    # --- double-clicking (before plain clicking) ------------------------
    Rule(
        "double click in named row", "Clicking",
        re.compile(
            r"(?i)^(?:double[-\s]?click|dbl[-\s]?click)\s+(?:on\s+)?(?P<what>.+?)\s+"
            r"(?:in|on|of|from|within)\s+(?:the\s+)?(?P<within>.+?)\s+row" + END
        ),
        lambda m, ctx: Built(
            steps=[{"action": "double_click", "target": _target(m)}],
            explain=f"double-click {_say(_target(m))} in the '{unquote(m.group('within'))}' row",
        ),
        "Double-click something inside a particular row.",
        ['Double-click "ln1, fn1" in the URGENT row'],
    ),
    Rule(
        "double click", "Clicking",
        re.compile(
            r"(?i)^(?:double[-\s]?click|dbl[-\s]?click)\s+(?:on\s+)?(?P<what>.+?)" + END
        ),
        lambda m, ctx: Built(
            steps=[{"action": "double_click", "target": {"describe": unquote(m.group("what"))}}],
            explain=f'double-click {unquote(m.group("what"))}',
        ),
        "Double-click something. Needed for grids and rows that ignore a single click.",
        ['Double-click the "ln1, fn1" row', "Double-click the first row"],
    ),
    # --- clicking (last: the most generic)
    Rule(
        "click quoted", "Clicking",
        re.compile(
            r"(?i)^(?:click|press|tap|hit)\s+(?:on\s+)?(?:the\s+)?" + QUOTED
            + r"(?:\s+(?:button|link|tab|option))?" + END
        ),
        lambda m, ctx: Built(
            steps=[{"action": "click", "target": {"describe": unquote(m.group("what"))}}],
            explain=f'click "{unquote(m.group("what"))}"',
        ),
        "Click something whose label you have quoted exactly. Quote it when the "
        'label contains a word like "for" or "in".',
        ['Click "Save for later"'],
    ),
    # Two separate rules, because "in" is treacherous: without the mandatory
    # trailing "row", "Click the Sign in button" parses as what="the Sign",
    # within="button".
    Rule(
        "click in named row", "Clicking",
        re.compile(
            r"(?i)^(?:click|press|tap|hit|choose|select)\s+(?:on\s+)?(?P<what>.+?)\s+"
            r"(?:in|on|of|from|within)\s+(?:the\s+)?(?P<within>.+?)\s+row" + END
        ),
        _build_click,
        "Click something inside a particular row.",
        ['Click "Edit" in the Kit Osei row'],
    ),
    Rule(
        "click for row", "Clicking",
        re.compile(
            r"(?i)^(?:click|press|tap|hit|choose|select)\s+(?:on\s+)?(?P<what>.+?)\s+"
            r"for\s+(?:the\s+)?(?P<within>.+?)" + END
        ),
        _build_click,
        "Click something belonging to one record — the usual way to act on a "
        "single row in a table.",
        ["Click Disable for Rae Rivera"],
    ),
    Rule(
        "click", "Clicking",
        re.compile(r"(?i)^(?:click|press|tap|hit)\s+(?:on\s+)?(?P<what>.+?)" + END),
        _build_click,
        "Click a button, link, or anything else.",
        ['Click the Save button', 'Click "Add to cart"', "Click the second Disable button"],
    ),
    # --- misc
    Rule(
        "screenshot", "Evidence",
        re.compile(
            r"(?i)^(?:take|capture|grab|save)\s+(?:a\s+)?(?:screen\s?shot|picture|screen\s?grab)"
            r"(?:\s+(?:called|named|of)\s+(?P<name>.+?))?" + END
        ),
        _build_screenshot,
        "Save a picture of the page. Password fields are always masked.",
        ["Take a screenshot", 'Take a screenshot called "after checkout"'],
    ),
]
