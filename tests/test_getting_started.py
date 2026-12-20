"""Telling a person how to use it, from inside their assistant."""

from __future__ import annotations

import asyncio
import json

from qa_copilot import guide, mcp_server


def _state(**over):
    base = {"apps": ["demo"], "ready_accounts": ["ADMIN_USER"],
            "accounts_waiting_for_a_password": [], "saved_tests": 2, "has_run_before": True}
    return {**base, **over}


def test_the_next_step_follows_where_things_stand():
    assert "Connect your app" in guide.next_step(_state(apps=[]))
    assert "no password yet" in guide.next_step(
        _state(ready_accounts=[], accounts_waiting_for_a_password=["ADMIN_USER"])
    )
    assert "first test" in guide.next_step(_state(has_run_before=False))
    assert "REVIEWER_USER cannot sign in" in guide.next_step(
        _state(accounts_waiting_for_a_password=["REVIEWER_USER"])
    )
    assert "all set" in guide.next_step(_state())


def test_the_guide_names_accounts_never_secrets(copilot):
    out = guide.getting_started(copilot)
    text = json.dumps(out)
    assert "ADMIN_USER" in json.dumps(out["where_things_stand"])
    for secret in ("Adm1n-Demo-Pass!", "admin@qa.local", "secret://"):
        assert secret not in text
    assert out["next_step"] and out["you_can_say"] and out["menu"]


def test_every_menu_prompt_renders_with_and_without_its_arguments():
    async def main():
        listed = {p.name for p in await mcp_server.mcp.list_prompts()}
        for spec in guide.PROMPTS:
            assert spec["name"] in listed
            full = {name: "an admin disables a user" for name, _, _ in spec["args"]}
            text = (await mcp_server.mcp.get_prompt(spec["name"], full)).messages[0].content.text
            assert "{" not in text.replace("{name}", ""), text
            optional = {n: "x" for n, _, required in spec["args"] if required}
            await mcp_server.mcp.get_prompt(spec["name"], optional)

    asyncio.run(main())


def test_no_prompt_asks_for_a_password():
    for spec in guide.PROMPTS:
        lowered = spec["text"].lower()
        assert "password" not in lowered or "do not ask" in lowered, spec["name"]


def test_qa_copilot_on_its_own_says_what_to_type_next(tmp_path, capsys):
    from qa_copilot.cli import main

    assert main(["--config", str(tmp_path / "nothing"), "--state", str(tmp_path / "s")]) == 0
    out = capsys.readouterr().out
    assert "Nothing is set up" in out and "qa-copilot setup" in out


def test_the_terminal_next_step_follows_where_things_stand():
    assert guide.terminal_next_step(_state(apps=[]))[0] == "qa-copilot setup"
    assert guide.terminal_next_step(_state(ready_accounts=[]))[0] == "qa-copilot setup"
    assert guide.terminal_next_step(_state(has_run_before=False))[0] == "qa-copilot run my-test.txt"
    assert "REVIEWER_USER" in guide.terminal_next_step(
        _state(accounts_waiting_for_a_password=["REVIEWER_USER"]))[1]
    assert guide.terminal_next_step(_state())[0].startswith("qa-copilot strength")


def test_the_terminal_guide_names_accounts_never_secrets(copilot):
    text = guide.render_for_terminal(guide.state_of(copilot))
    assert "ADMIN_USER" in text
    assert "Adm1n-Demo-Pass!" not in text and "secret://" not in text
