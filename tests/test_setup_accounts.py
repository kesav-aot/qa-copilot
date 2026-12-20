"""Several accounts for one application, without running setup again.

The user report behind this: every role an app has - admin, reviewer, client -
meant a fresh setup under a made-up environment name, because setup refused an
environment that already existed. These tests drive the real demo app.
"""

from __future__ import annotations

import os

import pytest
import yaml

from qa_copilot.setup.accounts import (
    AccountRequest,
    add_account,
    add_accounts,
    alias_for,
    capabilities_from,
    environments_with_sign_in,
)

ADMIN = {"username": "admin@qa.local", "password": "Adm1n-Demo-Pass!"}
USER = {"username": "user@qa.local", "password": "Us3r-Demo-Pass!"}


@pytest.fixture(autouse=True)
def _clean_environ():
    def clear():
        for key in [k for k in os.environ if k.startswith("QA_SECRET__SHOP__")]:
            del os.environ[key]

    clear()
    yield
    clear()


@pytest.fixture
def workspace(tmp_path, demo_server):
    config = tmp_path / "config"
    config.mkdir()
    (config / "settings.yaml").write_text(
        "secrets:\n  provider: env\n  dotenv: .env\n"
        "policy:\n  allowed_environments: [shop]\n"
        "  blocked_environments: [production]\n"
        "  approval_required_risk: medium\n  max_steps: 100\n"
    )
    # success_url_contains points where *another* role landed. A second
    # account landing on /dashboard must still be accepted.
    (config / "environments.yaml").write_text(
        "environments:\n"
        "  shop:\n"
        f"    base_url: {demo_server}\n"
        "    login:\n"
        "      path: /login\n"
        "      username_target: { testid: login-username }\n"
        "      password_target: { testid: login-password }\n"
        "      submit_target: { testid: login-submit }\n"
        "      success_url_contains: /somewhere-the-first-role-landed\n"
        "      failure_target: { testid: login-error }\n"
    )
    (config / "identities.yaml").write_text("identities: {}\n")
    return tmp_path


def _add(workspace, *requests):
    return add_accounts(workspace / "config", workspace / ".env", "shop", list(requests))


def test_several_accounts_are_added_to_an_app_that_already_exists(workspace):
    results = _add(
        workspace,
        AccountRequest("reviewer", ["browse", "review_tasks"], dict(ADMIN)),
        AccountRequest("client", ["browse", "submit_forms"], dict(USER)),
    )
    assert [r["state"] for r in results] == ["done", "done"], results
    assert [r["alias"] for r in results] == ["REVIEWER_USER", "CLIENT_USER"]

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    reviewer = identities["identities"]["REVIEWER_USER"]
    assert reviewer["capabilities"] == ["browse", "review_tasks"]
    assert reviewer["environments"] == ["shop"]
    # Where this account lands is recorded on the account, not the app.
    assert reviewer["landing_paths"] == {"shop": "/dashboard"}

    env = (workspace / ".env").read_text(encoding="utf-8")
    assert "QA_SECRET__SHOP__CLIENT__PASSWORD=" in env


def test_one_wrong_password_does_not_lose_the_other_accounts(workspace):
    results = _add(
        workspace,
        AccountRequest("reviewer", ["browse"], {**ADMIN, "password": "wrong"}),
        AccountRequest("client", ["browse"], dict(USER)),
    )
    assert [r["state"] for r in results] == ["failed", "done"]
    assert "Nothing was saved" in results[0]["detail"]

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    assert list(identities["identities"]) == ["CLIENT_USER"]
    assert "REVIEWER" not in (workspace / ".env").read_text(encoding="utf-8")


def test_the_credential_only_ever_reaches_the_dotenv_file(workspace):
    results = _add(workspace, AccountRequest("client", ["browse"], dict(USER)))
    assert results[0]["state"] == "done"
    assert USER["password"] not in repr(results)
    for path in workspace.rglob("*"):
        if path.is_file() and path.name != ".env":
            assert USER["password"] not in path.read_text(errors="ignore"), path


def test_a_taken_nickname_gets_a_free_alias_instead_of_a_refusal(workspace):
    _add(workspace, AccountRequest("client", ["browse"], dict(USER)))
    second = _add(workspace, AccountRequest("client", ["browse"], dict(ADMIN)))[0]
    assert second["state"] == "done"
    assert second["alias"] == "SHOP_CLIENT_USER"
    assert "was taken" in second["detail"]


def test_missing_fields_are_named_before_any_browser_opens(workspace):
    called = []

    async def verify(*_a):
        called.append(1)
        return True, "", "/"

    result = add_account(
        workspace / "config", workspace / ".env", "shop",
        AccountRequest("client", ["browse"], {"username": "x"}), verify=verify,
    )
    assert result["state"] == "failed" and "password" in result["detail"]
    assert not called


def test_an_unknown_app_is_refused(workspace):
    result = add_account(
        workspace / "config", workspace / ".env", "nope",
        AccountRequest("client", ["browse"], dict(USER)),
    )
    assert result["state"] == "failed"


def test_the_app_list_names_fields_and_never_values(workspace):
    _add(workspace, AccountRequest("client", ["browse"], dict(USER)))
    apps = environments_with_sign_in(workspace / "config")
    assert apps[0]["environment"] == "shop"
    assert apps[0]["fields"] == ["username", "password"]
    assert apps[0]["accounts"] == ["CLIENT_USER"]
    assert USER["password"] not in repr(apps) and USER["username"] not in repr(apps)


async def test_an_added_account_signs_in_in_a_real_test(workspace):
    """The account's own landing page wins over the app's, so the test passes."""
    import asyncio

    from qa_copilot.engine import QACopilot
    from qa_copilot.config import load_config

    await asyncio.to_thread(_add, workspace, AccountRequest("client", ["browse"], dict(USER)))
    copilot = QACopilot(load_config(workspace / "config"))
    result = await copilot.run_plain("Environment: shop\nLog in as CLIENT_USER\n")
    assert result["overall"] == "passed", result


def test_aliases_and_capabilities_are_normalised():
    assert alias_for("Reviewer") == "REVIEWER_USER"
    assert alias_for("power user") == "POWER_USER"
    assert capabilities_from("browse, Design Forms,, browse") == ["browse", "design_forms"]
    assert capabilities_from("") == ["browse"]


def test_a_lead_defines_a_role_with_no_secret_and_testers_see_it_waiting(workspace):
    from qa_copilot.setup.accounts import define_role
    from qa_copilot.setup.webui import pending_identities

    result = define_role(workspace / "config", "shop", "Reviewer", "browse, review_tasks")
    assert result["state"] == "done" and result["alias"] == "REVIEWER_USER"
    assert not (workspace / ".env").exists(), "defining a role stores no secret"

    waiting = pending_identities(workspace / "config")
    assert [w["alias"] for w in waiting] == ["REVIEWER_USER"]


def test_the_roles_command(workspace, capsys):
    from qa_copilot.cli import main

    code = main([
        "--config", str(workspace / "config"), "roles", "add", "client",
        "--environment", "shop", "--can", "browse,submit_forms",
    ])
    assert code == 0
    assert "CLIENT_USER" in capsys.readouterr().out
