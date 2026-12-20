"""The browser setup page — the route for a QA engineer with no terminal.

The point of this file is the last two tests: the credential must reach `.env`
and nothing else, and no endpoint may hand it back. Everything the assistant is
allowed to learn goes through `public_status`, which builds its reply from fixed
keys rather than echoing what the form sent.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
import yaml

from qa_copilot.setup import webui

PASSWORD = "Adm1n-Demo-Pass!"
USERNAME = "admin@qa.local"


@pytest.fixture(autouse=True)
def _no_leftover_secrets():
    """Filling an account sets os.environ so a running assistant sees it at once.

    That is deliberate, and it means one test's secrets would otherwise make the
    next one think the account was already configured.
    """
    import os

    def clear() -> None:
        prefixes = ("QA_SECRET__THEIRS__", "QA_SECRET__MYAPP__")
        for key in [k for k in os.environ if k.startswith(prefixes)]:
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


@pytest.fixture
def session(workspace):
    s = webui.start(workspace / "config", workspace / ".env", workspace)
    yield s
    s.httpd.shutdown()


def get(url: str):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read().decode()


def submit(session, **fields) -> dict:
    form = {
        "t": session.token,
        "environment": "myapp",
        "login_path": "/login",
        "account": "admin",
        "capabilities": "browse,manage_users",
        "username": USERNAME,
        "password": PASSWORD,
        **fields,
    }
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(f"{session.url.split('?')[0]}submit", data, timeout=120) as r:
        return json.loads(r.read())


# --- the boundary -----------------------------------------------------------


def test_it_listens_on_loopback_only(session):
    assert session.httpd.server_address[0] == "127.0.0.1"


def test_the_page_needs_the_token(session):
    base = session.url.split("?")[0]
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base)
    assert exc.value.code == 403


def test_a_wrong_token_is_refused(session):
    base = session.url.split("?")[0]
    with pytest.raises(urllib.error.HTTPError) as exc:
        get(base + "?t=not-the-token")
    assert exc.value.code == 403


def test_the_form_is_served_with_the_token(session):
    status, body = get(session.url)
    assert status == 200
    assert "Set up QA Copilot" in body
    assert 'id="look"' in body, "step one is to look at the sign-in page"


def test_no_credential_fields_exist_before_the_page_has_been_inspected(session):
    """They are built from what the form turns out to ask for, not assumed."""
    _, body = get(session.url)
    assert 'name="password"' not in body
    assert 'name="username"' not in body


def test_submitting_without_the_token_is_refused(session):
    data = urllib.parse.urlencode({"t": "wrong", "app_url": "http://x"}).encode()
    req = urllib.request.Request(f"{session.url.split('?')[0]}submit", data)
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req, timeout=10)
    assert exc.value.code == 403


# --- the work it does -------------------------------------------------------


def test_it_writes_a_working_setup(session, workspace, demo_server):
    result = submit(session, app_url=demo_server)
    assert result["state"] == "done", result
    assert result["alias"] == "ADMIN_USER"
    assert result["environment"] == "myapp"

    environments = yaml.safe_load((workspace / "config" / "environments.yaml").read_text(encoding="utf-8"))
    entry = environments["environments"]["myapp"]
    assert entry["base_url"] == demo_server
    assert entry["login"]["username_target"] == {"testid": "login-username"}

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    assert identities["identities"]["ADMIN_USER"]["capabilities"] == ["browse", "manage_users"]


def test_a_wrong_password_is_reported_and_writes_nothing(session, workspace, demo_server):
    result = submit(session, app_url=demo_server, password="definitely-not-right")
    assert result["state"] == "failed"
    assert not (workspace / ".env").exists()


def test_missing_details_are_refused_before_a_browser_opens(session, workspace):
    result = submit(session, app_url="", username="", password="")
    assert result["state"] == "failed"
    assert not (workspace / ".env").exists()


# --- the regressions that matter --------------------------------------------


def test_the_credential_only_ever_reaches_the_dotenv_file(session, workspace, demo_server):
    submit(session, app_url=demo_server)
    holding = [
        p for p in workspace.rglob("*") if p.is_file() and PASSWORD in p.read_text(errors="ignore")
    ]
    assert [p.name for p in holding] == [".env"]


def test_no_endpoint_hands_the_credential_back(session, demo_server):
    result = submit(session, app_url=demo_server)
    assert PASSWORD not in json.dumps(result)
    assert USERNAME not in json.dumps(result)

    _, status_body = get(f"{session.url.split('?')[0]}status?t={session.token}")
    assert PASSWORD not in status_body
    assert USERNAME not in status_body


def test_the_status_is_built_from_fixed_keys_not_echoed_input(session):
    """A future field on the form must not become a field on the status."""
    session.set_status(
        state="done",
        password="leaked",
        note="also leaked",
        accounts=[{"alias": "A_USER", "state": "done", "password": "leaked"}],
    )
    status = session.public_status()
    assert set(status) == {"state", "detail", "environment", "alias", "url", "accounts"}
    assert "leaked" not in json.dumps(status), "an account entry must not carry extra keys"


# --- the page itself, driven as a person would ------------------------------


async def test_the_form_works_in_a_real_browser(session, workspace, demo_server):
    """The endpoint tests bypass the page's own JavaScript; this does not.

    Two accounts in one visit, the second with a wrong password first: the
    first is saved, the second says why it was not, and pressing the button
    again after fixing it retries only that one.
    """
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        try:
            await page.goto(session.url)
            await page.fill("[name=app_url]", demo_server)
            await page.fill("[name=environment]", "myapp")

            # Step one: the page asks the app what it wants, then builds itself.
            await page.click("#look")
            await page.wait_for_selector("#accounts [data-field=password]", timeout=90_000)
            fields = await page.eval_on_selector_all(
                "#accounts [data-field]", "els => els.map(e => e.dataset.field)"
            )
            assert fields == ["username", "password"], fields

            first = page.locator("#accounts .account").nth(0)
            await first.locator("[data-preset='Common roles|admin']").click()
            assert await first.locator("[data-preset='Common roles|admin']").get_attribute(
                "aria-pressed"
            ) == "true"
            assert await first.locator("[data-account]").input_value() == "admin"
            assert "manage_users" in await first.locator("[data-caps]").input_value()
            await first.locator("[data-field=username]").fill(USERNAME)
            await first.locator("[data-field=password]").fill(PASSWORD)

            await page.click("#add-account")
            second = page.locator("#accounts .account").nth(1)
            await second.locator("[data-account]").fill("shopper")
            await second.locator("[data-field=username]").fill("user@qa.local")
            await second.locator("[data-field=password]").fill("not-the-password")

            await page.click("#go")
            await page.wait_for_function(
                "document.querySelector('#go').textContent === 'Try again'", timeout=120_000
            )
            assert "Saved as ADMIN_USER" in await first.inner_text()
            assert "Not saved" in await second.inner_text()
            assert await first.locator("[data-field=password]").input_value() == "", (
                "the password must not be left sitting in the form afterwards"
            )

            await second.locator("[data-field=password]").fill("Us3r-Demo-Pass!")
            await page.click("#go")
            await page.wait_for_function(
                "document.querySelector('#go').textContent === 'Saved'", timeout=120_000
            )
            body = await page.inner_text("#out")
            assert "SHOPPER_USER" in body
            assert PASSWORD not in body and "Us3r-Demo-Pass!" not in body

            identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
            assert set(identities["identities"]) == {"ADMIN_USER", "SHOPPER_USER"}
        finally:
            await browser.close()

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    assert "ADMIN_USER" in identities["identities"]


# --- completing an account that already exists ------------------------------
# The gap this closes: the page could only ever add a *new* environment and
# account. An identity already in identities.yaml with no secrets — written by
# hand, or by a colleague — could not be completed here at all.


def _existing_account(workspace, demo_server, *, extras: str = "") -> None:
    (workspace / "config" / "environments.yaml").write_text(
        "environments:\n"
        "  theirs:\n"
        f"    base_url: {demo_server}\n"
        "    login:\n"
        "      path: /login\n"
        "      username_target: { testid: login-username }\n"
        "      password_target: { testid: login-password }\n"
        "      submit_target: { testid: login-submit }\n"
        "      success_url_contains: /dashboard\n"
    )
    (workspace / "config" / "identities.yaml").write_text(
        "identities:\n"
        "  THEIR_USER:\n"
        "    description: An account someone added by hand.\n"
        "    capabilities: [browse]\n"
        "    username_ref: secret://theirs/them/username\n"
        "    password_ref: secret://theirs/them/password\n"
        f"{extras}"
        "    environments: [theirs]\n"
    )


def fill(session, alias="THEIR_USER", **fields) -> dict:
    form = {"t": session.token, "alias": alias, **fields}
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(f"{session.url.split('?')[0]}fill", data, timeout=120) as r:
        return json.loads(r.read())


def test_an_existing_account_is_listed_as_pending(workspace, demo_server):
    _existing_account(workspace, demo_server)
    pending = webui.pending_identities(workspace / "config")
    assert [p["alias"] for p in pending] == ["THEIR_USER"]
    assert pending[0]["fields"] == ["username", "password"]


def test_extra_login_fields_are_asked_for(workspace, demo_server):
    """A form wanting a PIN as well must ask for it, or the account stays unusable."""
    _existing_account(
        workspace, demo_server, extras="    extra_refs:\n      pin: secret://theirs/them/pin\n"
    )
    assert webui.pending_identities(workspace / "config")[0]["fields"] == [
        "username",
        "password",
        "pin",
    ]


def test_filling_an_existing_account_writes_its_secrets(session, workspace, demo_server):
    _existing_account(workspace, demo_server)
    result = fill(session, field_username=USERNAME, field_password=PASSWORD)
    assert result["state"] == "done", result
    assert result["alias"] == "THEIR_USER"

    written = (workspace / ".env").read_text(encoding="utf-8")
    assert "QA_SECRET__THEIRS__THEM__USERNAME" in written
    assert "QA_SECRET__THEIRS__THEM__PASSWORD" in written


def test_a_wrong_password_for_an_existing_account_saves_nothing(session, workspace, demo_server):
    _existing_account(workspace, demo_server)
    result = fill(session, field_username=USERNAME, field_password="not-the-password")
    assert result["state"] == "failed"
    assert not (workspace / ".env").exists()


def test_a_missing_extra_field_is_refused(session, workspace, demo_server):
    _existing_account(
        workspace, demo_server, extras="    extra_refs:\n      pin: secret://theirs/them/pin\n"
    )
    result = fill(session, field_username=USERNAME, field_password=PASSWORD, field_pin="")
    assert result["state"] == "failed"
    assert "pin" in result["detail"]
    assert not (workspace / ".env").exists()


def test_extra_fields_are_written_with_their_own_reference(
    session, workspace, demo_server, monkeypatch
):
    """The demo app has no PIN field, so the sign-in check is stubbed; what is
    under test is that every reference, extras included, reaches the store."""
    _existing_account(
        workspace, demo_server, extras="    extra_refs:\n      pin: secret://theirs/them/pin\n"
    )

    async def signs_in(*_args, **_kwargs) -> str:
        return ""

    monkeypatch.setattr(webui, "_verify_login", signs_in)
    result = fill(session, field_username=USERNAME, field_password=PASSWORD, field_pin="4821")
    assert result["state"] == "done", result
    written = (workspace / ".env").read_text(encoding="utf-8")
    assert "QA_SECRET__THEIRS__THEM__PIN" in written


def test_the_filled_account_is_usable_without_a_restart(session, workspace, demo_server):
    """The provider reads os.environ at resolve time, so a running assistant
    must see the account become usable the moment the page is submitted."""
    _existing_account(workspace, demo_server)
    assert webui.pending_identities(workspace / "config")
    fill(session, field_username=USERNAME, field_password=PASSWORD)
    assert webui.pending_identities(workspace / "config") == []


# --- a form whose fields cannot be guessed ----------------------------------


def inspect(session, **fields) -> dict:
    form = {"t": session.token, "login_path": "/login", **fields}
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(f"{session.url.split('?')[0]}inspect", data, timeout=120) as r:
        return json.loads(r.read())


def test_inspection_reports_an_ordinary_forms_two_fields(session, demo_server):
    result = inspect(session, app_url=demo_server)
    assert result["ok"], result
    assert [f["name"] for f in result["fields"]] == ["username", "password"]


def test_inspection_finds_a_third_credential_and_names_it_as_the_page_does(
    session, demo_server
):
    """Nobody declared a PIN anywhere; the form was read and it asked for one."""
    result = inspect(session, app_url=demo_server, login_path="/pin-login")
    assert result["ok"], result
    assert [f["name"] for f in result["fields"]] == ["username", "password", "pin"]
    assert result["fields"][2]["label"] == "2nd Level Passcode"
    assert result["fields"][2]["kind"] == "password", "an unknown extra field is a secret"


def test_a_page_with_no_sign_in_form_is_reported_not_guessed(session, demo_server):
    result = inspect(session, app_url=demo_server, login_path="/no-such-page")
    assert not result["ok"]
    assert result["problems"]


def test_a_page_that_redirects_to_the_sign_in_form_still_works(session, demo_server):
    """Giving the address of a protected page is the obvious mistake to make;
    following the redirect means it is not a mistake at all."""
    result = inspect(session, app_url=demo_server, login_path="/dashboard")
    assert result["ok"], result
    assert [f["name"] for f in result["fields"]] == ["username", "password"]


def test_a_three_field_form_is_set_up_end_to_end(session, workspace, demo_server):
    """Discovery, sign-in check, config and secrets — all three credentials."""
    result = submit(
        session,
        app_url=demo_server,
        login_path="/pin-login",
        environment="pinapp",
        extra_pin="4821",
    )
    assert result["state"] == "done", result

    environments = yaml.safe_load((workspace / "config" / "environments.yaml").read_text(encoding="utf-8"))
    recipe = environments["environments"]["pinapp"]["login"]
    assert recipe["extra_targets"]["pin"], "the PIN's location must be recorded"

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    assert identities["identities"]["ADMIN_USER"]["extra_refs"] == {
        "pin": "secret://pinapp/admin/pin"
    }
    assert "QA_SECRET__PINAPP__ADMIN__PIN" in (workspace / ".env").read_text(encoding="utf-8")


def test_a_wrong_pin_is_rejected_like_a_wrong_password(session, workspace, demo_server):
    result = submit(
        session,
        app_url=demo_server,
        login_path="/pin-login",
        environment="pinapp",
        extra_pin="0000",
    )
    assert result["state"] == "failed"
    assert not (workspace / ".env").exists()


# --- what a person who just installed this is asked about -------------------


def test_the_page_reports_a_browser_problem_instead_of_dropping_the_connection(
    session, workspace, demo_server, monkeypatch
):
    """A fresh install has no browser yet. The handler used to let that escape,
    http.server closed the connection unanswered, and the page could only say
    'TypeError: Failed to fetch' — which points at the network, not the cause."""
    _existing_account(workspace, demo_server)

    async def no_browser(*_a, **_k):
        raise RuntimeError("Executable doesn't exist at .../ms-playwright/chromium-1234/chrome")

    monkeypatch.setattr("qa_copilot.executor.browser.open_session", no_browser)
    monkeypatch.setattr(
        "qa_copilot.executor.browser.start_browser_download", lambda: True
    )

    result = fill(session, field_username=USERNAME, field_password=PASSWORD)
    assert result["state"] == "failed"
    assert "browser" in result["detail"].lower()
    assert "did not sign in" not in result["detail"], (
        "a browser that never started is not a wrong password"
    )


def test_any_unexpected_failure_still_answers_the_page(session, workspace, demo_server):
    _existing_account(workspace, demo_server)

    def explode(_self, _form):
        raise ValueError("something nobody predicted")

    original = webui.SetupSession.fill_existing
    webui.SetupSession.fill_existing = explode
    try:
        data = urllib.parse.urlencode({"t": session.token, "alias": "THEIR_USER"}).encode()
        req = urllib.request.Request(f"{session.url.split('?')[0]}fill", data)
        try:
            body = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read())
        assert body["state"] == "failed"
        assert "something nobody predicted" in body["detail"]
    finally:
        webui.SetupSession.fill_existing = original


# --- a site with no sign-in -------------------------------------------------
# Someone with a public site was asked for a username and a password, had none
# to give, and so had no way through the form at all.


def test_a_public_site_needs_no_credentials(session, workspace):
    result = submit(session, app_url="http://example.internal", environment="public",
                    no_login="1", username="", password="")
    assert result["state"] == "done", result
    assert result["environment"] == "public"
    assert result["alias"] is None, "there is no account, so there is no alias"

    import yaml

    environments = yaml.safe_load((workspace / "config" / "environments.yaml").read_text(encoding="utf-8"))
    entry = environments["environments"]["public"]
    assert entry["base_url"] == "http://example.internal"
    assert "login" not in entry, "a public site has no sign-in recipe"


def test_nothing_secret_is_stored_for_a_public_site(session, workspace):
    submit(session, app_url="http://example.internal", environment="public", no_login="1")
    assert not (workspace / ".env").exists()
    assert not (workspace / "config" / "identities.yaml").exists()


def test_a_public_environment_is_added_to_the_allow_list(session, workspace):
    submit(session, app_url="http://example.internal", environment="public", no_login="1")
    import yaml

    policy = yaml.safe_load((workspace / "config" / "settings.yaml").read_text(encoding="utf-8"))["policy"]
    assert "public" in policy["allowed_environments"]


def test_without_the_tickbox_credentials_are_still_required(session, workspace):
    result = submit(session, app_url="http://example.internal", username="", password="")
    assert result["state"] == "failed"
    assert "no sign-in" in result["detail"], "and it must point at the tickbox"


def test_a_bare_hostname_is_accepted_and_made_absolute(session, workspace):
    result = submit(session, app_url="example.internal", environment="public", no_login="1")
    assert result["state"] == "done", result
    assert result["url"] == "https://example.internal"


def test_something_that_is_not_a_web_address_is_refused(session, workspace):
    result = submit(session, app_url="not a url at all", environment="public", no_login="1")
    assert result["state"] == "failed"


def test_the_page_lets_an_account_have_abilities_of_its_own(session):
    """Only four fixed abilities were offered, so a formsflow designer could
    not be marked as one, and form-building tests had no account to ask for."""
    html = webui.page(session)
    assert "data-caps" in html, "each account card has a free-text abilities field"
    # formsflow roles are offered ready-made, with the capabilities the skill uses.
    for capability in ("design_forms", "review_tasks", "submit_forms"):
        assert capability in html


# --- more accounts for an app already set up --------------------------------
# The user report: every further role meant running setup again under a
# made-up environment name, because an existing environment was refused.


def add(session, environment, accounts) -> dict:
    form = {"t": session.token, "environment": environment, "accounts": json.dumps(accounts)}
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(f"{session.url.split('?')[0]}add", data, timeout=120) as r:
        return json.loads(r.read())


def test_accounts_are_added_to_an_app_that_is_already_set_up(session, workspace, demo_server):
    _existing_account(workspace, demo_server)
    result = add(
        session,
        "theirs",
        [
            {"account": "reviewer", "capabilities": "browse, review_tasks",
             "values": {"username": USERNAME, "password": PASSWORD}},
            {"account": "client", "capabilities": "browse",
             "values": {"username": "user@qa.local", "password": "wrong"}},
        ],
    )
    assert result["state"] == "done"
    assert [(a["alias"], a["state"]) for a in result["accounts"]] == [
        ("REVIEWER_USER", "done"), (None, "failed"),
    ]
    assert PASSWORD not in json.dumps(result) and USERNAME not in json.dumps(result)

    _, status_body = get(f"{session.url.split('?')[0]}status?t={session.token}")
    assert "REVIEWER_USER" in status_body
    assert PASSWORD not in status_body and USERNAME not in status_body


def test_unreadable_account_cards_are_refused_plainly(session, workspace, demo_server):
    _existing_account(workspace, demo_server)
    form = {"t": session.token, "environment": "theirs", "accounts": "{not json"}
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen(f"{session.url.split('?')[0]}add", data, timeout=30) as r:
        result = json.loads(r.read())
    assert result["state"] == "failed"
    assert "could not be read" in result["detail"]


def test_the_page_offers_apps_already_set_up_without_any_secret(session, workspace, demo_server):
    _existing_account(workspace, demo_server)
    html = webui.page(session)
    assert 'id="more-env"' in html and ">theirs" in html
    assert "secret://" not in html, "the page names fields, never where secrets live"


async def test_adding_an_account_through_the_page(session, workspace, demo_server):
    from playwright.async_api import async_playwright

    _existing_account(workspace, demo_server)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        try:
            await page.goto(session.url)
            # From the list of apps in the side rail, straight to its form.
            await page.click("[data-add-to=theirs]")
            assert await page.is_visible("#panel-more")
            assert not await page.is_visible("#panel-new"), "one task at a time"
            assert "THEIR_USER" in await page.inner_text("#more-have")
            card = page.locator("#more-accounts .account").nth(0)
            # Not a formsflow app, so its roles are the common ones; any other
            # role is one click away and typed in.
            assert await card.locator("[data-preset='formsflow|reviewer']").count() == 0
            await card.locator("[data-preset='']").click()
            await card.locator("[data-account]").fill("reviewer")
            await card.locator("[data-caps]").fill("browse, review_tasks")
            await card.locator("[data-field=username]").fill(USERNAME)
            await card.locator("[data-field=password]").fill(PASSWORD)
            await page.click("#more-go")
            await page.wait_for_function(
                "document.querySelector('#more-out').textContent.includes('Saved')",
                timeout=120_000,
            )
            assert "REVIEWER_USER" in await page.inner_text("#more-out")
        finally:
            await browser.close()

    identities = yaml.safe_load((workspace / "config" / "identities.yaml").read_text(encoding="utf-8"))
    assert identities["identities"]["REVIEWER_USER"]["capabilities"] == ["browse", "review_tasks"]
