"""`qa-copilot init` — point QA Copilot at an application without writing YAML.

It asks plain questions, opens a real browser to find the sign-in form, takes
the password without echoing it, proves the details work by signing in, and
writes the configuration itself.

The password goes straight from the prompt into the secret store. It is never
printed, never logged, and never returned from any function here.
"""

from __future__ import annotations

import getpass
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from qa_copilot.config import Environment, LoginRecipe
from qa_copilot.secrets.env import ref_to_env_var
from qa_copilot.setup.discover import discover_login, find_error_target, sign_in_url
from qa_copilot.setup.writer import (
    ConfigWriteError,
    allow_environment,
    append_secrets,
    append_under_key,
)

BOLD, DIM, GREEN, RED, RESET = "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[0m"

_SUGGESTED_CAPABILITIES = [
    ("browse", "look at pages that any signed-in user can see"),
    ("manage_users", "add, edit or disable other people's accounts"),
    ("manage_settings", "change application or account settings"),
    ("create_order", "place an order / submit the main thing this app does"),
]


@dataclass
class Answers:
    url: str
    environment: str
    login_path: str
    account: str
    capabilities: list[str]
    username: str


def _say(text: str = "") -> None:
    print(text)


def _ask(question: str, default: str | None = None, *, reader=input) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        answer = reader(f"  {question}{suffix}\n  > ").strip()
        if answer:
            return answer
        if default is not None:
            return default
        _say("  (an answer is needed)")


def _ask_yes(question: str, default: bool = True, *, reader=input) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = reader(f"  {question} [{hint}] ").strip().lower()
    return default if not answer else answer.startswith("y")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text.strip().lower()).strip("_")


def _default_environment_name(url: str) -> str:
    host = (urlparse(url).hostname or "app").split(".")[0]
    for known in ("qa", "staging", "stage", "test", "uat", "dev", "sandbox"):
        if known in url.lower():
            return known
    return _slug(host) or "app"


async def _fill(page, target, value: str, timeout_ms: int) -> None:
    """Wait for a field, then type into it.

    Filling straight after a page load fails on any form that JavaScript
    renders: the locator waits out the whole timeout and the error names the
    field, which reads as though the details were wrong rather than early.
    """
    from qa_copilot.executor.resolver import resolve

    locator = (await resolve(page, target)).first
    await locator.wait_for(state="visible", timeout=timeout_ms)
    await locator.fill(value, timeout=timeout_ms)


async def run_wizard(
    *,
    config_dir: Path,
    url: str | None = None,
    environment: str | None = None,
    login_path: str | None = None,
    headless: bool = True,
    secrets_file: Path | None = None,
    work_dir: Path | None = None,
    reader=input,
    password_reader=getpass.getpass,
    extra_values: dict[str, str] | None = None,
    setup_timeout_ms: int = 60_000,
) -> int:
    secrets_file = secrets_file or Path(".env")
    work_dir = work_dir or Path.cwd()
    from qa_copilot.executor.browser import open_session

    _say()
    _say(f"{BOLD}Let's point QA Copilot at your application.{RESET}")
    _say(f"{DIM}  Nothing is written until the end, and your password is never shown.{RESET}")
    _say()

    url = url or _ask("What is the web address of the app you want to test?", reader=reader)
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"

    environment = environment or _ask(
        "What should we call this environment?", _default_environment_name(url), reader=reader
    )
    environment = _slug(environment)

    environments_file = config_dir / "environments.yaml"
    identities_file = config_dir / "identities.yaml"

    def _existing(path: Path, key: str) -> dict:
        import yaml

        if not path.is_file():
            return {}
        return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(key) or {}

    if environment in _existing(environments_file, "environments"):
        _say(f"{RED}  There is already an environment called {environment!r}.{RESET}")
        _say("  Remove it from config/environments.yaml first, or pick another name.")
        return 2

    login_path = login_path or _ask(
        "Where is the sign-in page?", urlparse(url).path or "/login", reader=reader
    )
    if not login_path.startswith(("/", "http://", "https://")):
        login_path = "/" + login_path

    # --- look at the page -------------------------------------------------
    _say()
    _say(f"  Opening a browser to look at {base}{login_path} …")
    probe_env = Environment(name=environment, base_url=base)
    # Setup runs against a page nobody has described yet, so it waits longer
    # than a test step does.
    session = await open_session(
        probe_env, Path("artifacts"), headless=headless, timeout_ms=setup_timeout_ms
    )
    try:
        found = await discover_login(
            session.page, sign_in_url(base, login_path), timeout_ms=setup_timeout_ms
        )

        if not found.complete:
            _say(f"{RED}  I could not work out the sign-in form.{RESET}")
            for problem in found.problems:
                _say(f"    {problem}")
            if found.inventory:
                from qa_copilot.executor.resolver import format_inventory

                _say()
                _say("  Here is what I did find on that page:")
                _say(format_inventory(found.inventory))
            return 2

        _say(f"{GREEN}  Found the sign-in form:{RESET}")
        _say(f"    username field  →  {found.username.describe()}")
        _say(f"    password field  →  {found.password.describe()}")
        _say(f"    sign-in button  →  {found.submit.describe()}")
        _say()
        if not _ask_yes("Does that look right?", reader=reader):
            _say("  Nothing was written. Give me the address of the form itself and try again.")
            return 1

        # --- the account ---------------------------------------------------
        _say()
        _say(f"{BOLD}  Now a test account to sign in with.{RESET}")
        account = _slug(
            _ask("What should we call it? (a short name, like admin)", "admin", reader=reader)
        )
        alias = account.upper() + ("" if account.upper().endswith("USER") else "_USER")

        # Check this before anything is written. The old order wrote the secrets
        # and the environment first and only then discovered the clash, leaving
        # a half-configured workspace behind.
        if alias in _existing(identities_file, "identities"):
            _say()
            _say(f"{RED}  There is already an account called {alias!r}.{RESET}")
            _say(f"  Pick a different name than {account!r}, or remove that entry from")
            _say(f"  {identities_file}.")
            _say(f"{DIM}  Nothing was written.{RESET}")
            return 2

        _say()
        _say("  What should this account be able to do? Tests will ask for accounts")
        _say("  by these words instead of by name, so they keep working when")
        _say("  accounts get renamed.")
        for name, meaning in _SUGGESTED_CAPABILITIES:
            _say(f"      {name:16} {DIM}{meaning}{RESET}")
        capabilities = [
            _slug(c)
            for c in re.split(r"[,\s]+", _ask("Which ones? (comma separated)", "browse", reader=reader))
            if c.strip()
        ]

        _say()
        username = _ask(f"Username or email for the {account} account?", reader=reader)
        password = password_reader("  Password? (not shown, not saved to your shell history)\n  > ")
        if not password:
            _say(f"{RED}  No password given; nothing was written.{RESET}")
            return 2

        # --- prove it works ---------------------------------------------------
        _say()
        _say("  Checking those details work …")
        # Deliberately not reloading. Discovery has this page open and has just
        # found the fields on it; going back to the same address asks the server
        # for it a second time, and plenty of sign-in URLs do not answer twice
        # the same way. A Keycloak openid-connect/auth endpoint needs fresh
        # parameters and answers a bare second visit with an error page, so the
        # fields that had just been found were no longer there to fill.
        from qa_copilot.executor.resolver import resolve

        if found.extras and not extra_values:
            _say(
                f"{RED}  This sign-in form also asks for: "
                f"{', '.join(sorted(found.extras))}.{RESET}"
            )
            _say("  Use the setup page, which asks for whatever the form needs:")
            _say("      qa-copilot setup")
            _say(f"{DIM}  Nothing was written.{RESET}")
            return 2

        extras = {k: v for k, v in (extra_values or {}).items() if k in found.extras}
        # The wrong-password probe is optional, so it does not deserve the
        # full budget: a page that will not serve it again should cost seconds.
        probe_timeout_ms = min(setup_timeout_ms, 10_000)
        # Where the form really is, which is not always where it was asked
        # for: formsflow and most single-sign-on apps redirect their own
        # address to the identity provider.
        form_url = session.page.url
        try:
            await _fill(session.page, found.username.target, username, setup_timeout_ms)
            await _fill(session.page, found.password.target, password, setup_timeout_ms)
            for name, value in extras.items():
                await _fill(session.page, found.extras[name].target, value, setup_timeout_ms)
            submit = await resolve(session.page, found.submit.target)
            await submit.first.click(timeout=setup_timeout_ms)
        except Exception as exc:
            # A raw "Locator.fill: Timeout exceeded" tells the reader nothing
            # they can act on, and reads as though the credentials were rejected
            # rather than as a field that was not there.
            seconds = setup_timeout_ms // 1000
            landed_on = session.page.url
            _say()
            _say(
                f"{RED}  The sign-in form did not become usable within "
                f"{seconds} seconds.{RESET}"
            )
            _say(f"  The browser is on: {landed_on}")
            if landed_on.rstrip("/") != (sign_in_url(base, login_path)).rstrip("/"):
                _say(f"{RED}  That is not the address the form was found on.{RESET}")
                _say("  The page sent the browser somewhere else - a sign-in URL")
                _say("  that needs query parameters, or a session that changed.")
                _say("  Give the address of the form itself, with any parameters.")
            else:
                _say("  For a slower application, raise setup_timeout_ms in")
                _say("  config/settings.yaml and try again.")
            try:
                from qa_copilot.executor.resolver import page_inventory, format_inventory

                inventory = await page_inventory(session.page)
                if inventory:
                    _say()
                    _say("  Here is what is on that page now:")
                    _say(format_inventory(inventory))
            except Exception:
                pass
            _say(f"{DIM}  ({type(exc).__name__}){RESET}")
            _say(f"{DIM}  Nothing was written.{RESET}")
            return 1
        # Where the form lives decides what "signed in" looks like. On the
        # application itself, it means leaving the sign-in page. On another
        # site - single sign-on, Keycloak - it means coming back to the
        # application at all. The old check compared the path the browser
        # landed on with the sign-in *address*; with an absolute address those
        # can never be equal, so a failed Keycloak sign-in, which leaves the
        # browser on Keycloak's own login-actions page, was reported as
        # "Signed in" and that Keycloak page saved as the success URL.
        sign_in = urlparse(form_url or sign_in_url(base, login_path))
        app_host = urlparse(base).netloc
        elsewhere = sign_in.netloc != app_host
        if elsewhere:
            try:
                await session.page.wait_for_url(
                    lambda u: urlparse(u).netloc == app_host,
                    timeout=min(setup_timeout_ms, 30_000),
                )
            except Exception:
                pass  # judged below, with the page as it is
        try:
            await session.page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:
            pass

        now = urlparse(session.page.url)
        landed = now.path or "/"
        error_target = await find_error_target(session.page)
        still_signing_in = (
            now.netloc != app_host
            if elsewhere
            else landed.rstrip("/") == sign_in.path.rstrip("/")
        )

        if still_signing_in or error_target is not None:
            _say(f"{RED}  Signing in did not work — I am still on the sign-in page.{RESET}")
            if elsewhere:
                _say(f"    The browser stayed on {now.netloc} and never came back to {app_host}.")
            if error_target is not None:
                _say(f"    The page shows an error: {error_target.summary()}")
            else:
                # No error message usually means the sign-in site wants
                # something more - a new password, a one-time code, terms to
                # accept. Its heading says which.
                try:
                    headings = await session.page.evaluate(
                        "() => Array.from(document.querySelectorAll('h1,h2,#kc-page-title'))"
                        ".map(e => e.innerText.trim()).filter(Boolean).slice(0, 3)"
                    )
                except Exception:
                    headings = []
                if headings:
                    _say(f"    The page is asking: {' / '.join(headings)}")
                    _say("    If that is a new password, a code or terms to accept, sign in")
                    _say("    once by hand to deal with it, then try again.")
            _say("    Check the username and password, then try again.")
            _say(f"{DIM}    Nothing was written.{RESET}")
            return 1

        _say(f"{GREEN}  Signed in. Landed on {landed}{RESET}")

        # A failed sign-in should fail fast later, so find the error element too.
        # This is a convenience, not a requirement: it needs the sign-in page a
        # second time, and a URL that only answers once - an OIDC authorisation
        # endpoint - cannot give it. Losing it costs a slower failure later; it
        # must not cost the setup that has otherwise just succeeded.
        failure_target = None
        try:
            await session.page.goto(sign_in_url(base, login_path), wait_until="domcontentloaded")
            await _fill(session.page, found.username.target, username, probe_timeout_ms)
            await _fill(
                session.page, found.password.target, "deliberately-wrong-" + "x" * 8,
                probe_timeout_ms,
            )
            for name, value in extras.items():
                await _fill(session.page, found.extras[name].target, value, probe_timeout_ms)
            submit = await resolve(session.page, found.submit.target)
            await submit.first.click(timeout=probe_timeout_ms)
        except Exception:
            _say(
                f"{DIM}  (could not check what a wrong password looks like; "
                f"this page only answers once){RESET}"
            )
            probe_failed = True
        else:
            probe_failed = False
        try:
            await session.page.wait_for_load_state("networkidle", timeout=8_000)
        except Exception:
            pass
        if not probe_failed:
            failure_target = await find_error_target(session.page)
        if failure_target is not None:
            _say(f"{DIM}  (a wrong password shows: {failure_target.summary()}){RESET}")
    finally:
        await session.close()

    # --- write it -----------------------------------------------------------
    recipe = LoginRecipe(
        path=login_path,
        username_target=found.username.target,
        password_target=found.password.target,
        submit_target=found.submit.target,
        extra_targets={name: found.extras[name].target for name in extras},
        # Not success_url_contains: that is where *this* account landed, and
        # the next role added to this environment lands somewhere else.
        leaves_sign_in=True,
        sign_in_host=urlparse(form_url).netloc or None,
        failure_target=failure_target,
    )
    env_body = {
        "base_url": base,
        "login": recipe.model_dump(mode="json", exclude_none=True),
    }
    user_ref = f"secret://{environment}/{account}/username"
    pass_ref = f"secret://{environment}/{account}/password"
    extra_refs = {name: f"secret://{environment}/{account}/{name}" for name in extras}
    identity_body = {
        "description": f"Test account for {environment} ({account}).",
        "capabilities": capabilities,
        "username_ref": user_ref,
        "password_ref": pass_ref,
        "environments": [environment],
    }
    if landed != "/":
        identity_body["landing_paths"] = {environment: landed}
    if extra_refs:
        identity_body["extra_refs"] = extra_refs

    try:
        secrets_to_write = {
            ref_to_env_var(user_ref): username,
            ref_to_env_var(pass_ref): password,
        }
        secrets_to_write.update(
            {ref_to_env_var(ref): extras[name] for name, ref in extra_refs.items()}
        )
        append_secrets(secrets_file, secrets_to_write)
        append_under_key(environments_file, "environments", environment, env_body)
        append_under_key(identities_file, "identities", alias, identity_body)
    except ConfigWriteError as exc:
        _say(f"{RED}  {exc}{RESET}")
        return 2

    changed = allow_environment(config_dir / "settings.yaml", environment)

    _say()
    _say(f"{GREEN}{BOLD}  Done.{RESET}")
    _say(f"    wrote  {environments_file}   (how to sign in)")
    _say(f"    wrote  {identities_file}     (the {alias} account)")
    _say(f"    wrote  {secrets_file}                  (the password, kept out of git)")
    if changed:
        _say(f"    added  {environment!r} to the policy allow-list")

    starter = work_dir / "my-first-test.txt"
    if not starter.exists():
        starter.write_text(
            f"# My first test\n"
            f"Environment: {environment}\n"
            f"\n"
            f"Log in as {alias}\n"
            f"Check the URL contains {landed}\n"
            f"Take a screenshot called \"signed in\"\n",
            encoding="utf-8",
        )
        _say(f"    wrote  {starter}                   (a test you can run right now)")

    _say()
    _say(f"{BOLD}  Try it:{RESET}")
    _say(f"      qa-copilot check {starter}")
    _say(f"      qa-copilot run {starter} --headed")
    _say()
    _say(f"{DIM}  Then read docs/WRITING-TESTS.md to write your own.{RESET}")
    return 0
