"""Add accounts to an application that is already set up.

Setup used to make one environment and one account per visit, and refused an
environment that already existed. So every further role - a reviewer, a
client, a read-only user - meant running setup again under a made-up
environment name, and asking a tester to do that once per role is how a tool
gets abandoned.

Here the environment's sign-in form is already known, so adding an account
is only: sign in with these details to prove they work, then store them.
Each account is checked and written on its own, so one wrong password costs
that account, not the others.

Credentials go from the caller into ``.env`` and nowhere else. Every function
returns a summary built field by field - alias, state, detail - and never a
value that came in.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Roles people actually have, so nobody has to invent capability words for
# the common cases. The capabilities stay editable; a preset only saves typing.
ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "admin": {"label": "Admin", "capabilities": ["browse", "manage_users", "manage_settings"]},
    "standard": {"label": "Standard user", "capabilities": ["browse"]},
    "readonly": {"label": "Read-only", "capabilities": ["browse", "read_only"]},
}
# formsflow decides what a person sees from their Keycloak group; these match
# the capabilities the qa-formsflow skill asks for.
FORMSFLOW_PRESETS: dict[str, dict[str, Any]] = {
    "designer": {"label": "Designer", "capabilities": ["browse", "design_forms"]},
    "reviewer": {"label": "Reviewer", "capabilities": ["browse", "review_tasks"]},
    "client": {"label": "Client (submits forms)", "capabilities": ["browse", "submit_forms"]},
    "admin": {"label": "Admin", "capabilities": ["browse", "manage_users", "manage_settings"]},
}


@dataclass
class AccountRequest:
    """One account card from the setup page."""

    account: str
    capabilities: list[str]
    values: dict[str, str] = field(repr=False)  # never printed, never returned
    description: str | None = None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def alias_for(account: str) -> str:
    upper = slug(account).upper()
    return upper if upper.endswith("USER") else upper + "_USER"


def capabilities_from(text: str | list[str]) -> list[str]:
    """Commas only: "Design Forms" is one ability, design_forms."""
    parts = text if isinstance(text, list) else (text or "").split(",")
    return list(dict.fromkeys(c for c in (slug(p) for p in parts) if c)) or ["browse"]


def environments_with_sign_in(config_dir: Path) -> list[dict[str, Any]]:
    """Apps that accounts can be added to, with the fields their form asks for.

    Field *names* only. This feeds the setup page, so it must never carry a
    value, and it does not need one.
    """
    from qa_copilot.config import load_config

    try:
        config = load_config(config_dir)
    except Exception:
        return []
    out = []
    for name, env in sorted(config.environments.items()):
        if env.login is None:
            continue
        accounts = sorted(a for a, i in config.identities.items() if name in i.environments)
        out.append(
            {
                "environment": name,
                "base_url": env.base_url,
                "fields": ["username", "password", *sorted(env.login.extra_targets)],
                "accounts": accounts,
                "group": env.group,
                "formsflow": looks_like_formsflow(env.login.path, env.base_url),
            }
        )
    return out


def looks_like_formsflow(login_path: str, base_url: str) -> bool:
    text = f"{login_path} {base_url}".lower()
    return "forms-flow" in text or "formsflow" in text or "kc-login" in text


async def verify_account(
    environment, values: dict[str, str], alias: str, timeout_ms: int = 60_000
) -> tuple[bool, str, str]:
    """Sign in with these details. Returns (worked, detail, landed path).

    Judged as "left the sign-in page with no error", not by the recipe's
    success_url_contains: that was recorded from the first account set up,
    and a reviewer lands somewhere else than a designer does.
    """
    from qa_copilot.executor.browser import open_session
    from qa_copilot.identity.broker import Credentials
    from qa_copilot.secrets.base import SecretValue

    recipe = environment.login.model_copy(
        update={"success_url_contains": None, "success_target": None, "leaves_sign_in": True}
    )
    creds = Credentials(
        identity=alias,
        username=SecretValue(f"{alias}.username", values["username"]),
        password=SecretValue(f"{alias}.password", values["password"]),
        extras={
            k: SecretValue(f"{alias}.{k}", v)
            for k, v in values.items()
            if k not in ("username", "password")
        },
    )
    session = await open_session(environment, Path("artifacts"), headless=True, timeout_ms=timeout_ms)
    try:
        try:
            result = await session.login(recipe, creds)
        except Exception as exc:
            return False, f"could not complete the sign-in form: {exc}", ""
        landed = urlparse(session.page.url).path or "/"
        if not result.get("authenticated"):
            return False, _explain(result.get("detail") or ""), landed
        return True, "signed in", landed
    finally:
        await session.close()


def _explain(detail: str) -> str:
    if detail.startswith("still on the sign-in page"):
        return (
            f"Those details did not sign in - the browser is {detail}. Check the "
            f"username and password. If the sign-in site wants a new password, a "
            f"one-time code or terms accepted, sign in once by hand first."
        )
    if "reported an error" in detail:
        return "The sign-in form showed an error for those details. Check them and try again."
    return detail or "the sign-in did not succeed with those details"


def add_account(
    config_dir: Path,
    secrets_file: Path,
    environment: str,
    request: AccountRequest,
    *,
    verify=None,
) -> dict[str, Any]:
    """Check one account by signing in, then store it. Returns a safe summary."""
    import asyncio

    from qa_copilot.config import load_config
    from qa_copilot.secrets.env import ref_to_env_var
    from qa_copilot.setup.writer import (
        ConfigWriteError,
        append_secrets,
        append_under_key,
        free_account_name,
    )

    wanted = slug(request.account) or "user"
    try:
        config = load_config(config_dir)
        env = config.environment(environment)
    except Exception:
        return _result(wanted, "failed", f"There is no app called {environment!r}.")
    if env.login is None:
        return _result(
            wanted, "failed", f"{environment} has no sign-in, so there is no account to add."
        )

    fields = ["username", "password", *sorted(env.login.extra_targets)]
    values = {name: request.values.get(name) or "" for name in fields}
    missing = [name for name in fields if not values[name]]
    if missing:
        return _result(wanted, "failed", f"The {', '.join(missing)} is needed.")

    account = free_account_name(config_dir, wanted, environment)
    alias = alias_for(account)

    try:
        worked, detail, landed = asyncio.run(
            (verify or verify_account)(env, values, alias, config.setup_timeout_ms)
        )
    except Exception as exc:
        from qa_copilot.setup.webui import _browser_problem

        return _result(wanted, "failed", _browser_problem(exc))
    if not worked:
        return _result(wanted, "failed", f"Nothing was saved. {detail}")

    refs = {name: f"secret://{environment}/{account}/{name}" for name in fields}
    body: dict[str, Any] = {
        "description": request.description or f"Test account for {environment} ({account}).",
        "capabilities": capabilities_from(request.capabilities),
        "username_ref": refs["username"],
        "password_ref": refs["password"],
        "environments": [environment],
    }
    extra = {n: r for n, r in refs.items() if n not in ("username", "password")}
    if extra:
        body["extra_refs"] = extra
    if landed and landed != "/":
        body["landing_paths"] = {environment: landed}

    try:
        # Identity first: if it cannot be written, no orphaned secret is left
        # in .env. The secrets cannot clash - the account name is fresh.
        append_under_key(config_dir / "identities.yaml", "identities", alias, body)
        append_secrets(secrets_file, {ref_to_env_var(refs[n]): values[n] for n in fields})
    except ConfigWriteError as exc:
        return _result(wanted, "failed", str(exc))
    # The env provider reads os.environ when a test runs, so this makes the
    # account usable in the running assistant without a restart.
    for name in fields:
        os.environ[ref_to_env_var(refs[name])] = values[name]
    values.clear()

    renamed = "" if account == wanted else f" ({wanted!r} was taken, so it is {alias})"
    return {
        "account": wanted,
        "alias": alias,
        "environment": environment,
        "state": "done",
        "landed": landed,
        "detail": f"Signed in and saved{renamed}.",
    }


def add_accounts(
    config_dir: Path,
    secrets_file: Path,
    environment: str,
    requests: list[AccountRequest],
    *,
    verify=None,
) -> list[dict[str, Any]]:
    """Each account on its own: one wrong password does not lose the others."""
    return [
        add_account(config_dir, secrets_file, environment, r, verify=verify) for r in requests
    ]


def _result(account: str, state: str, detail: str) -> dict[str, Any]:
    return {"account": account, "alias": None, "state": state, "detail": detail}


def define_role(
    config_dir: Path,
    environment: str,
    account: str,
    capabilities: list[str] | str,
    description: str | None = None,
) -> dict[str, Any]:
    """Write an account with no secret, for each tester to complete locally.

    A team lead knows the roles but not everyone's passwords. The entry this
    writes holds only secret:// references, so identities.yaml can be
    committed; the setup page then lists the account under "waiting for
    credentials" on every tester's machine, and each fills in their own.
    """
    from qa_copilot.config import load_config
    from qa_copilot.setup.writer import ConfigWriteError, append_under_key

    config = load_config(config_dir)
    try:
        env = config.environment(environment)
    except Exception:
        return {"state": "failed", "detail": f"There is no app called {environment!r}."}
    if env.login is None:
        return {"state": "failed", "detail": f"{environment} has no sign-in to have roles for."}

    name = slug(account)
    if not name:
        return {"state": "failed", "detail": "Give the role a name, like reviewer."}
    alias = alias_for(name)
    refs = {
        field_name: f"secret://{environment}/{name}/{field_name}"
        for field_name in ["username", "password", *sorted(env.login.extra_targets)]
    }
    body: dict[str, Any] = {
        "description": description or f"{name.replace('_', ' ').capitalize()} on {environment}.",
        "capabilities": capabilities_from(capabilities),
        "username_ref": refs.pop("username"),
        "password_ref": refs.pop("password"),
        "environments": [environment],
    }
    if refs:
        body["extra_refs"] = refs
    try:
        append_under_key(config_dir / "identities.yaml", "identities", alias, body)
    except ConfigWriteError as exc:
        return {"state": "failed", "detail": str(exc)}
    return {
        "state": "done",
        "alias": alias,
        "environment": environment,
        "detail": (
            f"Added {alias} with no password. Each tester fills in their own on "
            f"the setup page, under 'Accounts waiting for credentials'."
        ),
    }


# --- applications that share a sign-in ----------------------------------------


def sign_in_host(environment) -> str:
    """Where an app's sign-in form lives: recorded by setup, or worked out."""
    login = environment.login
    if login is None:
        return ""
    if login.sign_in_host:
        return login.sign_in_host
    if login.path.startswith(("http://", "https://")):
        return urlparse(login.path).netloc
    return urlparse(environment.base_url).netloc


def apps_signing_in_at(config_dir: Path, host: str) -> list[dict[str, Any]]:
    """Apps already set up whose sign-in form is on ``host``, with their accounts.

    Matched on the host only, never guessed from a name: sharing accounts
    means typing their passwords into the new app's form, so it is offered
    only where it is the same form on the same identity provider.
    """
    from qa_copilot.config import load_config

    if not host:
        return []
    try:
        config = load_config(config_dir)
    except Exception:
        return []
    out = []
    for name, env in sorted(config.environments.items()):
        if env.login is None or sign_in_host(env) != host:
            continue
        accounts = sorted(a for a, i in config.identities.items() if name in i.environments)
        if accounts:
            out.append({"environment": name, "accounts": accounts, "group": env.group})
    return out


def _broker(config):
    from qa_copilot.identity.broker import IdentityBroker
    from qa_copilot.secrets import build_provider

    sc = config.secrets
    kwargs: dict[str, Any] = {}
    if sc.provider == "env" and sc.dotenv:
        kwargs["dotenv"] = config.dotenv_path
    if sc.provider == "file":
        kwargs["path"] = config.secret_file_path or (config.root / "secrets.enc.yaml")
    return IdentityBroker(config, build_provider(sc.provider, **kwargs))


async def _discover_and_sign_in(app_url, login_path, env_name, creds, timeout_ms, expected_host):
    """Find the new app's form, then sign in on it with an existing account.

    The host is checked before anything is typed: an existing account's
    password goes only into a form on the identity provider it belongs to.
    """
    from qa_copilot.config import Environment, LoginRecipe
    from qa_copilot.executor.browser import open_session
    from qa_copilot.setup.discover import discover_login, sign_in_url

    parsed = urlparse(app_url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    session = await open_session(
        Environment(name=env_name, base_url=base), Path("artifacts"),
        headless=True, timeout_ms=timeout_ms,
    )
    try:
        found = await discover_login(session.page, sign_in_url(base, login_path), timeout_ms)
        if not found.complete:
            return None, " ".join(found.problems) or "I could not read that sign-in form.", ""
        form_host = urlparse(found.form_url).netloc
        if form_host != expected_host:
            return None, f"HOST:{form_host}", ""
        recipe = LoginRecipe(
            path=login_path,
            username_target=found.username.target,
            password_target=found.password.target,
            submit_target=found.submit.target,
            extra_targets={n: f.target for n, f in found.extras.items()},
            leaves_sign_in=True,
            sign_in_host=urlparse(found.form_url).netloc or None,
        )
        result = await session.login(recipe, creds)
        landed = urlparse(session.page.url).path or "/"
        if not result.get("authenticated"):
            return None, _explain(result.get("detail") or ""), landed
        return recipe, "", landed
    finally:
        await session.close()


def link_app(
    config_dir: Path,
    *,
    app_url: str,
    environment: str,
    login_path: str,
    same_as: str,
    group: str | None = None,
    sign_in=None,
) -> dict[str, Any]:
    """Add an app that signs in the same way as ``same_as``, reusing its accounts.

    Nothing secret is asked for or stored: the accounts already have their
    credentials. One of them signs in to the new app to prove it really is
    the same sign-in, and only then is anything written.
    """
    import asyncio

    from qa_copilot.config import load_config
    from qa_copilot.setup.writer import (
        ConfigWriteError,
        add_to_entry_list,
        allow_environment,
        append_under_key,
        set_entry_value,
    )

    environment = slug(environment)
    if not app_url.startswith(("http://", "https://")):
        app_url = "https://" + app_url
    if not login_path.startswith(("/", "http://", "https://")):
        login_path = "/" + login_path
    config = load_config(config_dir)
    if environment in config.environments:
        return {"state": "failed", "detail": f"There is already an app called {environment!r}."}
    try:
        source = config.environment(same_as)
    except Exception:
        return {"state": "failed", "detail": f"There is no app called {same_as!r}."}

    broker = _broker(config)
    members = sorted(a for a, i in config.identities.items() if same_as in i.environments)
    usable = [a for a in members if _has_credentials(broker, config.identities[a])]
    if not usable:
        return {
            "state": "failed",
            "detail": f"None of {same_as}'s accounts has its password filled in yet, so "
            f"there is nothing to sign in with. Fill one in first.",
        }
    alias = usable[0]
    creds = broker.credentials(config.identities[alias])

    try:
        recipe, problem, landed = asyncio.run(
            (sign_in or _discover_and_sign_in)(
                app_url, login_path, environment, creds, config.setup_timeout_ms,
                sign_in_host(source),
            )
        )
    except Exception as exc:
        from qa_copilot.setup.webui import _browser_problem

        return {"state": "failed", "detail": _browser_problem(exc)}
    finally:
        del creds
    if recipe is None and problem.startswith("HOST:"):
        return {
            "state": "failed",
            "detail": f"That app signs in at {problem[5:]}, not at {sign_in_host(source)} "
            f"like {same_as}, so its accounts are not shared and nothing was typed into "
            f"it. Add accounts for it instead.",
        }
    if recipe is None:
        return {
            "state": "failed",
            "detail": f"Signing in to the new app as {alias} did not work, so nothing was "
            f"saved. {problem}",
        }

    group = slug(group or source.group or same_as)
    parsed = urlparse(app_url)
    body: dict[str, Any] = {
        "base_url": f"{parsed.scheme}://{parsed.netloc}",
        "group": group,
        "login": recipe.model_dump(mode="json", exclude_none=True),
    }
    try:
        append_under_key(config_dir / "environments.yaml", "environments", environment, body)
        if source.group != group:
            set_entry_value(config_dir / "environments.yaml", "environments", same_as, "group", group)
        for member in members:
            add_to_entry_list(
                config_dir / "identities.yaml", "identities", member, "environments", environment
            )
    except ConfigWriteError as exc:
        return {"state": "failed", "detail": str(exc)}
    allow_environment(config_dir / "settings.yaml", environment)

    return {
        "state": "done",
        "environment": environment,
        "alias": alias,
        "url": body["base_url"],
        "accounts": [
            {"account": a.lower(), "alias": a, "state": "done", "detail": f"Now also works in {environment}."}
            for a in members
        ],
        "detail": (
            f"Added {environment}, sharing {same_as}'s sign-in: {', '.join(members)} work in "
            f"both. {alias} signed in to prove it. Nothing secret was asked for or stored."
        ),
        "landed": landed,
    }


def _has_credentials(broker, identity) -> bool:
    try:
        return all(
            broker.provider.has(ref)
            for ref in [identity.username_ref, identity.password_ref, *identity.extra_refs.values()]
            if ref
        ) and bool(identity.username_ref and identity.password_ref)
    except Exception:
        return False
