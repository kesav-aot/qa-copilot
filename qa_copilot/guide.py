"""How to use QA Copilot, told to the person from inside their assistant.

People found the tool by being told "ask Claude to test it", then did not
know what to ask. This answers "what can you do?" with what fits *their*
workspace right now: nothing connected yet, accounts waiting for a
password, or ready to write and run tests. It names things, never secrets.
"""

from __future__ import annotations

from typing import Any

# What a person can say, grouped by what they are trying to do. Written as
# they would say it, not as tool names.
SAY_THIS: list[tuple[str, list[str]]] = [
    ("Connect", [
        "Connect my app at https://staging.example.com",
        "Add a reviewer account to the web app",
    ]),
    ("Write and run", [
        "Write a test that an admin can disable a user, then run it",
        "Test that a client submits a form and a reviewer approves it",
        "Turn test case TC-1002 into a test",
        "Run the smoke suite",
    ]),
    ("Understand", [
        "Why did that test fail?",
        "Would this test notice if the app broke?",
        "Make one report of today's runs",
    ]),
]

# The prompts this server offers in the host's menu ("+" in Claude Desktop,
# "/" in Claude Code). Each starts one of the jobs above.
PROMPTS: list[dict[str, Any]] = [
    {
        "name": "start_here",
        "title": "Start here: what can QA Copilot do?",
        "description": "A short tour, and the next step for this workspace.",
        "args": [],
        "text": (
            "Call getting_started and show me its guide: where things stand, the "
            "one next step, and a few things I can say. Keep it short."
        ),
    },
    {
        "name": "connect_my_app",
        "title": "Connect an app or add accounts",
        "description": "Opens the setup page. Passwords go there, never into the chat.",
        "args": [],
        "text": (
            "I want to connect an application, or add test accounts to one. Call "
            "open_setup and give me the link. Do not ask me for any password."
        ),
    },
    {
        "name": "write_a_test",
        "title": "Write a test",
        "description": "Describe what should work; get a plain-English test, checked and run.",
        "args": [("what", "What should work, in your words", True)],
        "text": (
            "Write a plain-English QA Copilot test for this: {what}\n"
            "Load the qa-write-test skill first (and qa-formsflow for formsflow). "
            "Check it with check_plain_test, show me what it understood, then run "
            "it with run_plain_test and give me the report link."
        ),
    },
    {
        "name": "test_a_handover",
        "title": "Test a hand-over between people or apps",
        "description": "One person does something, another sees or acts on it.",
        "args": [("flow", "Who does what, in order", True)],
        "text": (
            "Write one QA Copilot test for this hand-over: {flow}\n"
            "Use 'Log in as' the first time each person appears and 'Switch back "
            "to' after that; use 'In <app>:' blocks for other apps, 'Remember ... "
            "as {{name}}' to carry a value, and 'Wait up to N minutes ... "
            "refreshing the page' for anything another app does. Check it, run "
            "it, and give me the report link."
        ),
    },
    {
        "name": "run_my_tests",
        "title": "Run my tests",
        "description": "Run a saved suite or test, and get one report.",
        "args": [("which", "A suite or test name; empty for a list to choose from", False)],
        "text": (
            "Run my QA Copilot tests: {which}\n"
            "If that is empty, list my saved tests and suites with "
            "list_test_plans and ask which to run. Give me the report link."
        ),
    },
    {
        "name": "why_did_it_fail",
        "title": "Why did it fail?",
        "description": "Reads the last failure and says whether it is the app, the test or the setup.",
        "args": [],
        "text": (
            "Look at my most recent QA Copilot run with list_reports and "
            "recent_activity. Load the qa-analyze-failure skill. Tell me in plain "
            "words what failed, whether it looks like a bug in the app, a problem "
            "with the test, or the setup, and what to do next."
        ),
    },
    {
        "name": "is_my_test_strong",
        "title": "Would my test notice a bug?",
        "description": "Breaks the test and the app on purpose and lists what it missed.",
        "args": [("test", "The test, or its name", True)],
        "text": (
            "Check whether this QA Copilot test would notice a bug, with "
            "check_test_strength: {test}\n"
            "List what it missed in plain words, each with the one check that "
            "would fix it."
        ),
    },
]

# For people who also use a terminal. The assistant never asks anyone to.
COMMANDS: list[tuple[str, str]] = [
    ("qa-copilot setup", "open the setup page"),
    ("qa-copilot check my-test.txt", "see what a test means, without running it"),
    ("qa-copilot run my-test.txt", "run it and open the report"),
    ("qa-copilot words", "every phrase a test can use"),
    ("qa-copilot strength my-test.txt", "would it notice a bug?"),
    ("qa-copilot ci english-tests/", "run tests in a pipeline"),
]


def state_of(copilot) -> dict[str, Any]:
    return _state(copilot)


def _state(copilot) -> dict[str, Any]:
    apps = sorted(copilot.config.environments)
    accounts = copilot.broker.list_identities()
    ready = [a["alias"] for a in accounts if a.get("credentials_configured")]
    waiting = [a["alias"] for a in accounts if not a.get("credentials_configured")]
    try:
        saved = len(copilot.library.list())
    except Exception:  # noqa: BLE001 - a broken library must not hide the guide
        saved = 0
    try:
        runs = len(copilot.reports.list(1))
    except Exception:  # noqa: BLE001
        runs = 0
    return {
        "apps": apps,
        "ready_accounts": ready,
        "accounts_waiting_for_a_password": waiting,
        "saved_tests": saved,
        "has_run_before": bool(runs),
    }


def next_step(state: dict[str, Any]) -> str:
    if not state["apps"]:
        return (
            "Connect your app first. Say \"connect my app\", and you will get a "
            "page on your computer where the address and test accounts go."
        )
    if state["accounts_waiting_for_a_password"] and not state["ready_accounts"]:
        return (
            "Your accounts are set up but have no password yet. Say \"open "
            "setup\" and add them there - never in the chat."
        )
    if not state["has_run_before"]:
        return (
            "Write your first test. Say what should work, for example: "
            "\"write a test that an admin can open the users page, then run it\"."
        )
    if state["accounts_waiting_for_a_password"]:
        return (
            f"{', '.join(state['accounts_waiting_for_a_password'])} cannot sign in "
            "yet. Say \"open setup\" to add their passwords, or carry on testing "
            "with the others."
        )
    return (
        "You are all set. Describe the next thing that should work, or ask "
        "\"would this test notice a bug?\" about one you rely on."
    )


def terminal_next_step(state: dict[str, Any]) -> tuple[str, str]:
    """The same next step, said as the command to type."""
    if not state["apps"] or not state["ready_accounts"]:
        return ("qa-copilot setup",
                "opens a page in your browser for the app's address and its test accounts")
    if not state["has_run_before"]:
        return ("qa-copilot run my-test.txt",
                "after writing what should work in my-test.txt, for example: "
                "Log in as ADMIN_USER / Go to /users / Check the page says \"Users\"")
    if state["accounts_waiting_for_a_password"]:
        return ("qa-copilot setup",
                f"to give {', '.join(state['accounts_waiting_for_a_password'])} a password")
    return ("qa-copilot strength my-test.txt", "checks a test you rely on would notice a bug")


def render_for_terminal(state: dict[str, Any] | None) -> str:
    """What a person sees when they type qa-copilot on its own."""
    lines = ["QA Copilot - tests written in plain English, without handing over passwords", ""]
    if state is None:
        lines += ["Nothing is set up in this folder yet.", ""]
        state = {"apps": [], "ready_accounts": [], "accounts_waiting_for_a_password": [],
                 "saved_tests": 0, "has_run_before": False}
    else:
        apps = ", ".join(state["apps"]) or "none yet"
        ready = ", ".join(state["ready_accounts"]) or "none yet"
        lines += [f"Apps:      {apps}", f"Accounts:  {ready}"]
        if state["accounts_waiting_for_a_password"]:
            lines.append(f"No password yet: {', '.join(state['accounts_waiting_for_a_password'])}")
        lines.append("")
    command, why = terminal_next_step(state)
    lines += ["Next:", f"  {command}", f"    {why}", "", "Other things you can do:"]
    width = max(len(c) for c, _ in COMMANDS)
    lines += [f"  {c.ljust(width)}  {d}" for c, d in COMMANDS if c != command]
    lines += [
        f"  {'qa-copilot mcp-config'.ljust(width)}  use it from Claude instead, and just ask",
        "",
        "Every command: qa-copilot --help",
    ]
    return "\n".join(lines)


def getting_started(copilot) -> dict[str, Any]:
    state = _state(copilot)
    return {
        "where_things_stand": state,
        "next_step": next_step(state),
        "you_can_say": [{"to": group, "say": lines} for group, lines in SAY_THIS],
        "menu": [
            {"title": p["title"], "what_it_does": p["description"]} for p in PROMPTS
        ],
        "menu_hint": (
            "These are in your assistant's menu: the + button in Claude Desktop, "
            "or type / in Claude Code and look for qa-copilot."
        ),
        "good_to_know": [
            "Never type a password into the chat. Accounts are added on the setup page.",
            "Every run photographs each step and makes one report file you can send on.",
            "Tests are plain English. You can edit them in any text editor.",
            "Tests that change data wait for a person to approve them.",
        ],
        "terminal_commands": [{"command": c, "does": d} for c, d in COMMANDS],
        "how_to_show_this": (
            "Show next_step first, then three or four you_can_say lines and the "
            "menu_hint. Mention terminal_commands only if they use a terminal."
        ),
    }
