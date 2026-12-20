"""A second application that signs in on the same identity provider.

formsflow web, its BPM and its analytics all sign in through one Keycloak. Once
the first is set up, the others should need nothing typed again: setup notices
the shared sign-in host, proves it by signing in with an existing account, and
adds the new app to those accounts.

Here the demo's own identity provider plays Keycloak. "web" is the app on
localhost; "bpm" is the app on 127.0.0.1; both send the browser to the
provider on 127.0.0.1 to sign in.
"""

from __future__ import annotations

import os

import pytest
import yaml

from qa_copilot.setup import webui
from qa_copilot.setup.accounts import apps_signing_in_at, link_app

USERNAME, PASSWORD = "admin@qa.local", "Adm1n-Demo-Pass!"


@pytest.fixture(autouse=True)
def _clean_environ():
    def clear():
        for key in [k for k in os.environ if k.startswith("QA_SECRET__WEB__")]:
            del os.environ[key]

    clear()
    yield
    clear()


@pytest.fixture
def workspace(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "settings.yaml").write_text(
        "secrets:\n  provider: env\n  dotenv: .env\n"
        "policy:\n  allowed_environments: [demo]\n"
        "  blocked_environments: [production]\n"
        "  approval_required_risk: medium\n  max_steps: 100\n"
    )
    return tmp_path


def _idp(demo_server: str, back_to: str) -> str:
    return f"{demo_server}/idp/auth?redirect_uri={back_to}/listing"


@pytest.fixture
def web(workspace, demo_server):
    """The first app, set up the ordinary way: one account, through the IdP."""
    port = demo_server.rsplit(":", 1)[-1]
    app_url = f"http://localhost:{port}"
    session = webui.SetupSession(workspace / "config", workspace / ".env", workspace)
    result = session.provision(
        {
            "app_url": app_url,
            "login_path": _idp(demo_server, app_url),
            "environment": "web",
            "account": "designer",
            "capabilities": "browse, design_forms",
            "username": USERNAME,
            "password": PASSWORD,
        }
    )
    assert result["state"] == "done", result["detail"][-800:]
    return workspace


def test_the_first_app_records_where_it_really_signs_in(web, demo_server):
    envs = yaml.safe_load((web / "config" / "environments.yaml").read_text(encoding="utf-8"))["environments"]
    assert envs["web"]["login"]["sign_in_host"] == demo_server.split("//")[1]


def test_a_second_app_on_the_same_identity_provider_reuses_the_accounts(web, demo_server):
    before = (web / ".env").read_text(encoding="utf-8")
    result = link_app(
        web / "config",
        app_url=demo_server,
        environment="bpm",
        login_path=_idp(demo_server, demo_server),
        same_as="web",
    )
    assert result["state"] == "done", result["detail"]
    assert result["alias"] == "DESIGNER_USER"
    assert (web / ".env").read_text(encoding="utf-8") == before, "nothing secret is asked for or stored"

    envs = yaml.safe_load((web / "config" / "environments.yaml").read_text(encoding="utf-8"))["environments"]
    assert envs["bpm"]["group"] == envs["web"]["group"] == "web"
    identities = yaml.safe_load((web / "config" / "identities.yaml").read_text(encoding="utf-8"))["identities"]
    assert identities["DESIGNER_USER"]["environments"] == ["web", "bpm"]

    settings = yaml.safe_load((web / "config" / "settings.yaml").read_text(encoding="utf-8"))
    assert "bpm" in settings["policy"]["allowed_environments"]


def test_an_app_on_another_sign_in_host_is_refused_before_anything_is_typed(web, demo_server):
    """Reusing accounts means typing their passwords into the new app's form,
    so the form must be on the same identity provider - checked first."""
    port = demo_server.rsplit(":", 1)[-1]
    result = link_app(
        web / "config",
        app_url=f"http://localhost:{port}",
        environment="elsewhere",
        login_path="/login",  # the app's own form, on localhost, not the IdP
        same_as="web",
    )
    assert result["state"] == "failed"
    assert "nothing was typed" in result["detail"]
    envs = yaml.safe_load((web / "config" / "environments.yaml").read_text(encoding="utf-8"))["environments"]
    assert "elsewhere" not in envs


def test_setup_notices_the_shared_sign_in(web, demo_server):
    host = demo_server.split("//")[1]
    offered = apps_signing_in_at(web / "config", host)
    assert offered == [{"environment": "web", "accounts": ["DESIGNER_USER"], "group": None}]
    assert PASSWORD not in repr(offered) and USERNAME not in repr(offered)


def test_the_page_offers_the_shared_accounts_after_looking(web, demo_server):
    session = webui.SetupSession(web / "config", web / ".env", web)
    seen = session.inspect(
        {"app_url": demo_server, "login_path": _idp(demo_server, demo_server)}
    )
    assert seen["ok"], seen
    assert [a["environment"] for a in seen["same_sign_in"]] == ["web"]


async def test_a_test_crosses_the_linked_apps_signed_in_once(web, demo_server):
    import asyncio

    from qa_copilot.config import load_config
    from qa_copilot.engine import QACopilot

    result = await asyncio.to_thread(
        link_app, web / "config", app_url=demo_server, environment="bpm",
        login_path=_idp(demo_server, demo_server), same_as="web",
    )
    assert result["state"] == "done", result["detail"]
    copilot = QACopilot(load_config(web / "config"), state_dir=web / "state")
    run = await copilot.run_plain(
        "# Across\nEnvironment: web\nLog in as a designer\n"
        "In bpm:\n  Log in as a designer\n  Check the URL contains listing\n"
    )
    assert run["overall"] == "passed", run["results"][0]["report"]
