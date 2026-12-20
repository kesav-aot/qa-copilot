"""A local setup page, so nobody has to open a terminal — or type a credential
into a chat window.

Started by the ``open_setup`` MCP tool or ``qa-copilot setup``. It binds to
127.0.0.1 on a port the operating system picks, behind a one-time token, and
serves a single form. On submit it runs the same wizard as ``qa-copilot init``:
a real browser looks at the sign-in page, finds the fields, signs in to prove
the details work, and only then writes the configuration.

The password travels from the browser on this machine into the secret store
inside this process. It is not returned by any endpoint, not written to the
status, and not logged. The model is given a URL and, afterwards, an alias — it
has no way to read the value back.

Deliberately built on http.server: this must not add a dependency, and it must
not be reachable from anywhere but this machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import io
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

# Long enough that someone can go and find the test account's password, short
# enough that a forgotten tab is not left listening all day.
IDLE_TIMEOUT_SECONDS = 30 * 60


def _configured_setup_timeout(config_dir: Path) -> int:
    """How patient to be, from the workspace's settings, with a safe fallback."""
    try:
        from qa_copilot.config import load_config

        return load_config(config_dir).setup_timeout_ms
    except Exception:
        return 60_000


class SetupSession:
    """State for one run of the setup page. Holds no credential after use."""

    def __init__(self, config_dir: Path, secrets_file: Path, work_dir: Path) -> None:
        self.config_dir = config_dir
        self.timeout_ms = _configured_setup_timeout(config_dir)
        self.secrets_file = secrets_file
        self.work_dir = work_dir
        self.token = secrets.token_urlsafe(24)
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.status: dict[str, Any] = {"state": "waiting", "detail": "Nothing submitted yet."}
        self.httpd: ThreadingHTTPServer | None = None

    # -- status ------------------------------------------------------------
    def set_status(self, **fields: Any) -> None:
        with self.lock:
            self.status = dict(fields)

    def public_status(self) -> dict[str, Any]:
        """What may leave this process. Never contains a credential: the fields
        are fixed here rather than copied from anything the browser sent."""
        with self.lock:
            s = dict(self.status)
        return {
            "state": s.get("state", "waiting"),
            "detail": s.get("detail", ""),
            "environment": s.get("environment"),
            "alias": s.get("alias"),
            "url": s.get("url"),
            # Rebuilt field by field: an entry can only ever carry these keys.
            "accounts": [_safe_account(a) for a in s.get("accounts") or []],
        }

    @property
    def url(self) -> str:
        assert self.httpd is not None
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/?t={self.token}"

    def expired(self) -> bool:
        return (time.monotonic() - self.started) > IDLE_TIMEOUT_SECONDS

    # -- the work ----------------------------------------------------------
    def fill_existing(self, form: dict[str, str]) -> dict[str, Any]:
        """Add the missing credentials for an identity that already exists."""
        import os

        from qa_copilot.config import load_config
        from qa_copilot.secrets.env import ref_to_env_var
        from qa_copilot.setup.writer import append_secrets

        alias = (form.get("alias") or "").strip()
        try:
            config = load_config(self.config_dir)
            identity = config.identities[alias]
        except Exception:
            return {"state": "failed", "detail": f"No account called {alias!r}."}

        refs = {"username": identity.username_ref, "password": identity.password_ref}
        refs.update(identity.extra_refs)
        values: dict[str, str] = {}
        for name in refs:
            value = form.get(f"field_{name}") or ""
            if not value:
                return {"state": "failed", "detail": f"The {name} is needed."}
            values[name] = value

        environment = identity.environments[0] if identity.environments else None
        if environment:
            try:
                problem = asyncio.run(_verify_login(self.config_dir, environment, alias, values))
            except BrowserUnavailable as exc:
                return {"state": "failed", "detail": str(exc)}
            if problem:
                return {
                    "state": "failed",
                    "detail": f"Those details did not sign in. Nothing was saved.\n\n{problem}",
                }

        written = append_secrets(
            self.secrets_file, {ref_to_env_var(refs[n]): v for n, v in values.items()}
        )
        # The provider reads os.environ at resolve time, so setting these makes
        # the account usable in the running assistant without a restart.
        for name, value in values.items():
            os.environ[ref_to_env_var(refs[name])] = value
        del values

        return {
            "state": "done",
            "environment": environment,
            "alias": alias,
            "detail": f"Saved {len(written)} values for {alias}.",
        }

    def inspect(self, form: dict[str, str]) -> dict[str, Any]:
        """Look at the sign-in page and report which credentials it asks for.

        Nothing can be assumed here. A form may want a PIN, a clinic code or a
        tenant as well as a username and a password, and the only way to know is
        to open it. No credential is involved in this step at all.
        """
        app_url = (form.get("app_url") or "").strip()
        if not app_url:
            return {"ok": False, "problems": ["Give the address of your app first."]}
        if not app_url.startswith(("http://", "https://")):
            app_url = "https://" + app_url
        login_path = (form.get("login_path") or "/login").strip() or "/login"
        # An absolute address is left alone: with single sign-on the form lives
        # on the identity provider, not on the application.
        if not login_path.startswith(("/", "http://", "https://")):
            login_path = "/" + login_path

        try:
            found = asyncio.run(_look_at_login(app_url, login_path, self.timeout_ms))
        except Exception as exc:
            return {"ok": False, "problems": [f"Could not open that page: {exc}"]}

        if not found.complete:
            return {"ok": False, "problems": found.problems or ["I could not read that form."]}

        fields = [
            {"name": "username", "label": "Username or email", "kind": "text"},
            {"name": "password", "label": "Password", "kind": "password"},
        ]
        for name, extra in found.extras.items():
            fields.append(
                {
                    "name": name,
                    "label": _label_for(name, extra),
                    "kind": "password",  # an unknown extra credential is a secret
                }
            )
        # Same identity provider as an app already set up? Then its accounts
        # can be reused and nothing needs typing at all. Names only.
        from urllib.parse import urlparse as _urlparse

        from qa_copilot.setup.accounts import apps_signing_in_at, looks_like_formsflow

        host = _urlparse(found.form_url).netloc
        return {
            "ok": True,
            "fields": fields,
            "found": found.username.describe(),
            "sign_in_host": host,
            "same_sign_in": apps_signing_in_at(self.config_dir, host),
            # Which role presets to offer first.
            "formsflow": looks_like_formsflow(f"{login_path} {found.form_url}", app_url),
        }

    def _add_public_environment(self, app_url: str, environment: str) -> dict[str, Any]:
        """Write an environment with no sign-in recipe and no account.

        Tests against it navigate and assert; there is nothing to authenticate
        as, so no identity is created and no secret is stored.
        """
        from urllib.parse import urlparse

        from qa_copilot.setup.writer import ConfigWriteError, allow_environment, append_under_key

        if not app_url.startswith(("http://", "https://")):
            app_url = "https://" + app_url
        parsed = urlparse(app_url)
        # A netloc alone is too weak a test: urlparse reads "not a url at all"
        # as a host called "not", so a sentence would be accepted as an address.
        host = parsed.netloc.split("@")[-1].split(":")[0]
        if not re.fullmatch(r"[A-Za-z0-9._-]+|\[[0-9A-Fa-f:]+\]", host or ""):
            return {
                "state": "failed",
                "detail": (
                    f"{app_url!r} is not a web address. It should look like "
                    f"http://localhost:3000 or https://example.com."
                ),
            }
        base = f"{parsed.scheme}://{parsed.netloc}"

        try:
            append_under_key(
                self.config_dir / "environments.yaml",
                "environments",
                environment,
                {"base_url": base},
            )
        except ConfigWriteError as exc:
            return {"state": "failed", "detail": str(exc)}
        allow_environment(self.config_dir / "settings.yaml", environment)

        return {
            "state": "done",
            "environment": environment,
            "alias": None,
            "url": base,
            "detail": (
                f"Added {environment} for {base}. There is no sign-in, so there "
                f"is no account and nothing secret was stored. Ask the assistant "
                f"to write a test against it."
            ),
        }

    def provision(self, form: dict[str, str]) -> dict[str, Any]:
        """Run the wizard with the form's answers. Returns a safe summary."""
        from qa_copilot.sanitize import sanitizer
        from qa_copilot.setup.writer import free_account_name
        from qa_copilot.setup.wizard import run_wizard

        app_url = (form.get("app_url") or "").strip()
        if not app_url:
            return {"state": "failed", "detail": "The address of your app is needed."}
        environment = (form.get("environment") or "local").strip() or "local"

        # A public site has nothing to sign in to, and asking for a username and
        # a password anyway is how someone gets stuck: they have no credentials
        # to give, so there is no way through the form at all.
        if form.get("no_login"):
            return self._add_public_environment(app_url, environment)

        if form.get("accounts"):
            return self._provision_many(form, app_url, environment)

        username = (form.get("username") or "").strip()
        password = form.get("password") or ""
        if not username or not password:
            return {
                "state": "failed",
                "detail": (
                    "A username and password are needed to sign in. If this site "
                    "needs no sign-in, tick 'this site needs no sign-in' instead."
                ),
            }

        account = free_account_name(
            self.config_dir, (form.get("account") or "admin").strip() or "admin", environment
        )
        wanted = [
            re.sub(r"[^a-z0-9]+", "_", c.strip().lower()).strip("_")
            # Commas only: "Design Forms" is one ability, design_forms.
            for c in (form.get("capabilities") or "").split(",")
        ]
        capabilities = ", ".join(dict.fromkeys(c for c in wanted if c)) or "browse"

        extra_values = {
            key[len("extra_") :]: value
            for key, value in form.items()
            if key.startswith("extra_") and value
        }

        answers = iter(["y", account, capabilities, username])

        def reader(_prompt: str = "") -> str:
            return next(answers)

        # run_wizard narrates to stdout, which in the MCP server is the protocol
        # channel. Capture it, and scrub it before it is ever shown.
        narration = io.StringIO()
        try:
            with contextlib.redirect_stdout(narration):
                code = asyncio.run(
                    run_wizard(
                        config_dir=self.config_dir,
                        url=app_url,
                        environment=environment,
                        login_path=(form.get("login_path") or "/login").strip() or "/login",
                        headless=True,
                        secrets_file=self.secrets_file,
                        work_dir=self.work_dir,
                        reader=reader,
                        password_reader=lambda _p="": password,
                        extra_values=extra_values,
                        setup_timeout_ms=self.timeout_ms,
                    )
                )
        except Exception as exc:  # a broken address, an unreachable host, a crash
            return {"state": "failed", "detail": f"Setup could not finish: {exc}"}
        finally:
            del password  # do not leave it in this frame for a traceback to print

        detail = sanitizer.scrub(_plain(narration.getvalue()))
        if code != 0:
            return {"state": "failed", "detail": detail or "Setup did not complete."}

        alias = account.upper().replace("-", "_")
        if not alias.endswith("USER"):
            alias += "_USER"
        return {
            "state": "done",
            "environment": environment,
            "alias": alias,
            "url": app_url,
            "detail": detail,
        }


    def _provision_many(self, form: dict[str, str], app_url: str, environment: str) -> dict[str, Any]:
        """A new app with several accounts, each checked on its own.

        The first account that signs in creates the app (that is the wizard,
        which also learns what a wrong password looks like); the rest are
        added to it. One wrong password costs that account, not the others.
        """
        from qa_copilot.setup.accounts import add_account

        try:
            cards = _account_cards(form.get("accounts") or "")
        except ValueError as exc:
            return {"state": "failed", "detail": str(exc)}

        results: list[dict[str, Any]] = []
        created = False
        for card in cards:
            if not created:
                single = {
                    "app_url": app_url,
                    "environment": environment,
                    "login_path": form.get("login_path") or "/login",
                    "account": card.account,
                    "capabilities": ", ".join(card.capabilities),
                    "username": card.values.get("username", ""),
                    "password": card.values.get("password", ""),
                    **{
                        f"extra_{k}": v
                        for k, v in card.values.items()
                        if k not in ("username", "password")
                    },
                }
                outcome = self.provision(single)
                single.clear()
                created = outcome["state"] == "done"
                results.append(
                    {
                        "account": card.account,
                        "alias": outcome.get("alias") if created else None,
                        "state": outcome["state"],
                        "detail": "Signed in and saved." if created else outcome.get("detail", ""),
                    }
                )
            else:
                results.append(
                    add_account(self.config_dir, self.secrets_file, environment, card)
                )
            card.values.clear()
        return _summary(environment, results, url=app_url)

    def link(self, form: dict[str, str]) -> dict[str, Any]:
        """A connected app that uses the same sign-in as one already set up."""
        from qa_copilot.setup.accounts import link_app

        result = link_app(
            self.config_dir,
            app_url=(form.get("app_url") or "").strip(),
            environment=(form.get("environment") or "").strip() or "app",
            login_path=(form.get("login_path") or "/").strip() or "/",
            same_as=(form.get("same_as") or "").strip(),
        )
        # Fixed fields only, whatever link_app returned.
        return {
            "state": result.get("state"),
            "environment": result.get("environment"),
            "alias": result.get("alias"),
            "url": result.get("url"),
            "detail": result.get("detail"),
            "accounts": [_safe_account(a) for a in result.get("accounts") or []],
        }

    def add_to_existing(self, form: dict[str, str]) -> dict[str, Any]:
        """More accounts for an app that is already set up: no form to find."""
        from qa_copilot.setup.accounts import add_accounts

        environment = (form.get("environment") or "").strip()
        try:
            cards = _account_cards(form.get("accounts") or "")
        except ValueError as exc:
            return {"state": "failed", "detail": str(exc)}
        results = add_accounts(self.config_dir, self.secrets_file, environment, cards)
        for card in cards:
            card.values.clear()
        return _summary(environment, results)


def _account_cards(raw: str) -> list:
    """Parse the page's account cards. Raises ValueError with a plain message."""
    from qa_copilot.setup.accounts import AccountRequest, capabilities_from

    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError("The account details could not be read. Reload the page.") from None
    if not isinstance(data, list) or not data:
        raise ValueError("Add at least one account.")
    if len(data) > 25:
        raise ValueError("At most 25 accounts at a time.")
    cards = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("The account details could not be read. Reload the page.")
        values = item.get("values") or {}
        cards.append(
            AccountRequest(
                account=str(item.get("account") or "user"),
                capabilities=capabilities_from(str(item.get("capabilities") or "")),
                values={str(k): str(v) for k, v in values.items() if isinstance(v, str)},
            )
        )
    return cards


def _safe_account(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "account": entry.get("account"),
        "alias": entry.get("alias"),
        "state": entry.get("state"),
        "detail": entry.get("detail"),
    }


def _summary(environment: str, results: list[dict[str, Any]], url: str | None = None) -> dict[str, Any]:
    done = [r for r in results if r.get("state") == "done"]
    if not done:
        state, detail = "failed", "No account could sign in, so nothing was saved."
    elif len(done) < len(results):
        state = "done"
        detail = f"Saved {len(done)} of {len(results)} accounts. The others are explained below."
    else:
        state, detail = "done", f"Saved {len(done)} account{'s' if len(done) != 1 else ''}."
    return {
        "state": state,
        "environment": environment,
        "alias": done[0]["alias"] if done else None,
        "url": url,
        "detail": detail,
        "accounts": [_safe_account(r) for r in results],
    }


def pending_identities(config_dir: Path) -> list[dict[str, Any]]:
    """Accounts that are configured but have no usable credentials yet.

    The first version of this page could only ever add a *new* environment and
    account. That is the wrong shape for the commonest case: an identity already
    written into identities.yaml — by hand, or by a colleague — whose secrets
    were never filled in. Those accounts could not be completed here at all.
    """
    import os

    from qa_copilot.config import load_config
    from qa_copilot.secrets.env import load_dotenv, ref_to_env_var

    try:
        config = load_config(config_dir)
    except Exception:
        return []

    # Values already in the .env count as configured. Without this the page
    # offers to re-enter credentials that are perfectly fine.
    if config.dotenv_path:
        load_dotenv(config.dotenv_path)

    pending = []
    for alias, identity in sorted(config.identities.items()):
        refs = {"username": identity.username_ref, "password": identity.password_ref}
        refs.update(identity.extra_refs)
        if not identity.username_ref or not identity.password_ref:
            continue
        if all(ref and ref_to_env_var(ref) in os.environ for ref in refs.values()):
            continue  # already usable
        environment = identity.environments[0] if identity.environments else None
        pending.append(
            {
                "alias": alias,
                "environment": environment,
                "description": identity.description or "",
                # username and password always; then whatever else this login
                # form demands — a PIN, a tenant, a second factor's static code.
                "fields": ["username", "password", *sorted(identity.extra_refs)],
            }
        )
    return pending


async def _verify_login(config_dir: Path, environment: str, alias: str, values: dict) -> str:
    """Sign in for real before anything is written. Returns '' when it worked."""
    from qa_copilot.config import load_config
    from qa_copilot.executor.browser import open_session
    from qa_copilot.identity.broker import Credentials
    from qa_copilot.secrets.base import SecretValue

    config = load_config(config_dir)
    env = config.environment(environment)
    if env.login is None:
        return f"environment {environment!r} has no sign-in recipe to check against"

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
    try:
        session = await open_session(
        env, config.artifacts_path, headless=True, timeout_ms=config.setup_timeout_ms
    )
    except Exception as exc:
        # Not a credential problem, and must not be reported as one.
        raise BrowserUnavailable(_browser_problem(exc)) from exc

    try:
        result = await session.login(env.login, creds)
    except Exception as exc:
        return f"could not complete the sign-in form: {exc}"
    finally:
        await session.close()
    if not result.get("authenticated"):
        return result.get("detail") or "the sign-in did not succeed with those details"
    return ""


async def _look_at_login(app_url: str, login_path: str, timeout_ms: int = 60_000):
    """Open the sign-in page in a real browser and report what is on it."""
    from urllib.parse import urlparse

    from qa_copilot.config import Environment
    from qa_copilot.executor.browser import open_session
    from qa_copilot.setup.discover import discover_login, sign_in_url

    parsed = urlparse(app_url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    session = await open_session(
        Environment(name="setup-probe", base_url=base),
        Path("artifacts"),
        headless=True,
        timeout_ms=timeout_ms,
    )
    try:
        return await discover_login(session.page, sign_in_url(base, login_path), timeout_ms=timeout_ms)
    finally:
        await session.close()


class BrowserUnavailable(RuntimeError):
    """The browser could not start, so nothing was tested either way."""


def _browser_problem(exc: Exception) -> str:
    """Turn a browser launch failure into something a QA engineer can act on."""
    from qa_copilot.executor.browser import is_browser_missing, start_browser_download

    if is_browser_missing(exc):
        start_browser_download()
        return (
            "The test browser has not finished downloading yet. I have started it "
            "now — it is about 500 MB and takes a few minutes. Leave this page "
            "open, then press the button again."
        )
    return f"could not start a browser: {exc}"


def _label_for(name: str, extra: Any) -> str:
    """Prefer what the page itself calls the field; fall back to its key."""
    label = (extra.detail or {}).get("label") or (extra.detail or {}).get("placeholder")
    return str(label).strip() if label else name.replace("_", " ").title()


def _plain(text: str) -> str:
    """Strip the wizard's terminal colour codes for display in a browser."""
    import re

    return re.sub(r"\033\[[0-9;]*m", "", text).strip()


def _handler(session: SetupSession):
    class Handler(BaseHTTPRequestHandler):
        # Silence the default stderr access log; this process may be speaking
        # MCP and the noise is not useful to anyone.
        def log_message(self, *_args: Any) -> None:
            return

        def _authorised(self, query: dict[str, list[str]]) -> bool:
            given = (query.get("t") or [""])[0]
            return secrets.compare_digest(given, session.token)

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            # This page must never be embedded or fetched by another origin.
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            self._send(code, json.dumps(payload).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802 - http.server's interface
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorised(query):
                self._send(403, b"Not for you.", "text/plain")
                return
            if parsed.path == "/status":
                self._json(200, session.public_status())
                return
            if parsed.path != "/":
                self._send(404, b"No.", "text/plain")
                return
            self._send(200, page(session).encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            try:
                self._post()
            except Exception as exc:
                # Without this the connection closes unanswered and the page can
                # only say "Failed to fetch", which points at the network rather
                # than at whatever actually went wrong.
                self._json(
                    500,
                    {
                        "state": "failed",
                        "detail": f"Something went wrong in the setup service: {exc}",
                    },
                )

        def _post(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path not in ("/submit", "/fill", "/inspect", "/add", "/link"):
                self._send(404, b"No.", "text/plain")
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            form = {k: (v[0] if v else "") for k, v in parse_qs(raw, keep_blank_values=True).items()}
            if not secrets.compare_digest(form.get("t", ""), session.token):
                self._json(403, {"state": "failed", "detail": "Wrong or missing token."})
                return

            if parsed.path == "/inspect":
                self._json(200, session.inspect(form))
                return

            session.set_status(state="running", detail="Signing in to check the details…")
            if parsed.path == "/fill":
                result = session.fill_existing(form)
            elif parsed.path == "/add":
                result = session.add_to_existing(form)
            elif parsed.path == "/link":
                result = session.link(form)
            else:
                result = session.provision(form)
            session.set_status(**result)
            self._json(200, session.public_status())

    return Handler


def start(
    config_dir: Path, secrets_file: Path, work_dir: Path, *, port: int = 0
) -> SetupSession:
    """Start the setup page on the loopback interface and return the session."""
    session = SetupSession(config_dir, secrets_file, work_dir)
    # 127.0.0.1, never 0.0.0.0: nothing outside this machine may reach the form.
    session.httpd = ThreadingHTTPServer(("127.0.0.1", port), _handler(session))
    thread = threading.Thread(target=session.httpd.serve_forever, daemon=True)
    thread.start()
    return session


def page(session: SetupSession) -> str:
    from qa_copilot.setup.accounts import FORMSFLOW_PRESETS, ROLE_PRESETS, environments_with_sign_in

    apps = environments_with_sign_in(session.config_dir)
    pending = pending_identities(session.config_dir)
    presets = {"Common roles": ROLE_PRESETS, "formsflow": FORMSFLOW_PRESETS}
    tabs = [("new", "Connect an app", 0)]
    if apps:
        tabs.append(("more", "Add accounts", 0))
    if pending:
        tabs.append(("wait", "Waiting for passwords", len(pending)))
    return (
        _PAGE.replace("{{TOKEN}}", html.escape(session.token))
        .replace("{{TABS}}", _tabs_html(tabs))
        .replace("{{INVENTORY}}", _inventory_html(apps, pending))
        .replace("{{PENDING}}", _pending_html(pending))
        .replace("{{EXISTING}}", _existing_html(apps))
        .replace("{{PRESETS_JSON}}", _script_json(presets))
        .replace("{{APPS_JSON}}", _script_json(apps))
    )


def _script_json(value: Any) -> str:
    """JSON that is safe inside a <script> element: no way to close it early."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _tabs_html(tabs: list[tuple[str, str, int]]) -> str:
    """One task at a time. With nothing set up yet there is only one task, and
    no tabs at all."""
    if len(tabs) < 2:
        return ""
    buttons = "".join(
        f'<button type="button" role="tab" class="tab" data-tab="{key}" id="tab-{key}"'
        f' aria-controls="panel-{key}" aria-selected="{"true" if i == 0 else "false"}">'
        f"{html.escape(label)}"
        + (f'<span class="count">{count}</span>' if count else "")
        + "</button>"
        for i, (key, label, count) in enumerate(tabs)
    )
    return f'<nav class="tabs" role="tablist" aria-label="What to do">{buttons}</nav>'


def _host(url: str) -> str:
    parsed = urlparse(url or "")
    return parsed.netloc or url or ""


def _inventory_html(apps: list[dict[str, Any]], pending: list[dict[str, Any]]) -> str:
    """What is set up already: every app, and every account and whether it can
    sign in. Names only - never a reference to where a secret lives."""
    if not apps and not pending:
        return (
            '<section class="inv"><h2>Your apps</h2>'
            '<p class="empty">Nothing yet. The first app you connect appears here, '
            "with its accounts.</p></section>"
        )
    waiting = {p["alias"] for p in pending}
    rows = []
    for a in apps:
        chips = "".join(
            f'<li class="{"wait" if alias in waiting else "ready"}">{html.escape(alias)}'
            f'<span class="sr"> {"needs a password" if alias in waiting else "ready"}</span></li>'
            for alias in a["accounts"]
        ) or '<li class="none">No accounts yet</li>'
        rows.append(
            '<li class="app">'
            f'<div class="name"><b>{html.escape(a["environment"])}</b>'
            f'<span>{html.escape(_host(a["base_url"]))}</span></div>'
            f'<ul class="who">{chips}</ul>'
            f'<button type="button" class="link" data-add-to="{html.escape(a["environment"])}">'
            "Add an account</button></li>"
        )
    known = {alias for a in apps for alias in a["accounts"]}
    loose = [p for p in pending if p["alias"] not in known]
    if loose:
        chips = "".join(
            f'<li class="wait">{html.escape(p["alias"])}<span class="sr"> needs a password</span></li>'
            for p in loose
        )
        rows.append(f'<li class="app"><div class="name"><b>Other accounts</b></div><ul class="who">{chips}</ul></li>')
    legend = (
        '<p class="key"><span class="ready">Ready</span><span class="wait">Needs a password</span></p>'
        if waiting else ""
    )
    return f'<section class="inv"><h2>Your apps</h2><ul class="apps">{"".join(rows)}</ul>{legend}</section>'


def _existing_html(apps: list[dict[str, Any]]) -> str:
    """Add accounts to an app that is already set up - no form to find again."""
    if not apps:
        return ""
    options = "".join(
        f'<option value="{html.escape(a["environment"])}">{html.escape(a["environment"])}'
        f' ({html.escape(_host(a["base_url"]))})</option>'
        for a in apps
    )
    return (
        '<section class="panel" id="panel-more" role="tabpanel" aria-labelledby="tab-more" hidden>'
        '<header class="phead"><h2>Add accounts to an app</h2>'
        "<p>Another role for an app you have already connected: a reviewer, a "
        "client, a read-only user. Its sign-in form is known, so only the accounts "
        "are needed.</p></header>"
        '<form id="more" autocomplete="off">'
        '<label class="f"><span class="t">App</span>'
        f'<select name="environment" id="more-env">{options}</select></label>'
        '<p class="have" id="more-have"></p>'
        '<div class="accounts" id="more-accounts"></div>'
        '<div class="actions">'
        '<button type="button" class="ghost" id="more-add">Add another account</button>'
        '<button type="submit" class="primary" id="more-go">Check these accounts and save</button>'
        "</div>"
        '<div class="out" id="more-out" aria-live="polite"></div></form></section>'
    )


_FIELD_LABELS = {
    "username": ("Username or email", "text"),
    "password": ("Password", "password"),
}


def _pending_html(accounts: list[dict[str, Any]]) -> str:
    """Accounts that exist but cannot sign in yet."""
    if not accounts:
        return ""

    cards = []
    for a in accounts:
        rows = []
        for field in a["fields"]:
            label, kind = _FIELD_LABELS.get(field, (field.replace("_", " ").capitalize(), "password"))
            auto = "username" if kind == "text" else "new-password"
            rows.append(
                f'<label class="f"><span class="t">{html.escape(label)}</span>'
                f'<input type="{kind}" name="field_{html.escape(field)}" autocomplete="{auto}" required></label>'
            )
        where = f'<span class="env">{html.escape(a["environment"])}</span>' if a["environment"] else ""
        desc = f'<p class="desc">{html.escape(a["description"])}</p>' if a["description"] else ""
        cards.append(
            f'<form class="acct" data-alias="{html.escape(a["alias"])}" autocomplete="off">'
            f'<div class="head"><b>{html.escape(a["alias"])}</b>{where}</div>{desc}'
            f'<div class="grid">{"".join(rows)}</div>'
            '<div class="actions"><button type="submit" class="primary">Check these details and save</button></div>'
            '<div class="out" aria-live="polite"></div></form>'
        )

    return (
        '<section class="panel" id="panel-wait" role="tabpanel" aria-labelledby="tab-wait" hidden>'
        '<header class="phead"><h2>Waiting for passwords</h2>'
        "<p>These accounts are set up but cannot sign in until their details are "
        "added. Each is checked by signing in before anything is saved.</p></header>"
        + "".join(cards)
        + "</section>"
    )


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Set up QA Copilot</title>
<meta name="referrer" content="no-referrer">
<style>
  /* This page takes passwords, so it loads nothing from anywhere else: no web
     fonts, no images, no scripts but its own. The look comes from type,
     colour and layout. Two fields of colour: a deep green-black rail that
     says where you are and what is safe, and a white working area. Green is
     kept for one meaning - verified, saved, can sign in. */
  :root {
    color-scheme: light dark;
    --bg: light-dark(#ffffff, #07130d);
    --ink: light-dark(#0b0b10, #e9f2ec);
    --dim: light-dark(#4d5560, #a3b3aa);
    --faint: light-dark(#79818c, #75877d);
    --line: light-dark(#dfe4e2, #1c3127);
    --field: light-dark(#ffffff, #0b1d14);
    --field-line: light-dark(#c3cbc8, #2a4437);
    --soft: light-dark(#f3f7f5, #0c1d14);
    --rail: light-dark(#0b0b10, #030a06);
    --rail-ink: #f2f6f3;
    --rail-dim: #a6b1ab;
    --rail-line: #24302a;
    --go: #00a862;
    --go-ink: light-dark(#00733f, #3fd18f);
    --mist: light-dark(#eafaf2, #0b2a1b);
    --bad: light-dark(#b42318, #ff8a7a);
    --bad-soft: light-dark(#fff1ef, #2a1210);
    --btn: light-dark(#0b0b10, #e9f2ec);
    --btn-ink: light-dark(#ffffff, #07130d);
    --ring: 0 0 0 3px light-dark(#00a86240, #3fd18f55);
    --sans: "Inter", ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  }
  :root[data-theme=light] { color-scheme: light }
  :root[data-theme=dark] { color-scheme: dark }
  * { box-sizing: border-box; min-width: 0 }
  html { -webkit-text-size-adjust: 100% }
  body { margin: 0; background: var(--bg); color: var(--ink); font: 16px/1.55 var(--sans); overflow-x: clip }
  button, input, select { font: inherit; color: inherit }

  .shell { display: grid; grid-template-columns: minmax(300px, 400px) minmax(0, 1fr); min-height: 100vh }

  /* --- the rail ----------------------------------------------------------- */
  /* The colour runs the whole height; what is on it stays in view. */
  .rail { background: var(--rail); color: var(--rail-ink) }
  .rail-in {
    padding: 40px clamp(24px, 3vw, 44px) 48px;
    position: sticky; top: 0; min-height: 100vh; max-height: 100vh; overflow-y: auto;
    display: flex; flex-direction: column; gap: 32px;
  }
  .mark { display: flex; align-items: center; gap: 10px; font-weight: 650; font-size: 15px; letter-spacing: -.005em }
  .mark svg { flex: none }
  .rail h1 { font-size: clamp(32px, 3.4vw, 42px); line-height: 1.05; letter-spacing: -.025em; margin: 0; font-weight: 700 }
  .lede { margin: 12px 0 0; color: var(--rail-dim); font-size: 16px; max-width: 32ch }
  .trust { list-style: none; margin: 0; padding: 0; display: grid; gap: 14px; font-size: 14.5px; color: var(--rail-dim) }
  .trust li { display: grid; grid-template-columns: 22px 1fr; gap: 10px; align-items: start }
  .trust li::before {
    content: ""; width: 22px; height: 22px; border-radius: 50%; margin-top: 1px;
    background: var(--go) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 22 22'%3E%3Cpath d='M6.5 11.5l3 3 6-6.5' fill='none' stroke='%23fff' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center/22px no-repeat;
  }
  .trust b { color: var(--rail-ink); font-weight: 600; display: block }

  .inv { border-top: 1px solid var(--rail-line); padding-top: 24px; margin-top: auto }
  .inv h2 { font-size: 15px; font-weight: 650; margin: 0 0 12px; color: var(--rail-ink) }
  .inv .empty { color: var(--rail-dim); font-size: 14px; margin: 0 }
  .apps { list-style: none; margin: 0; padding: 0; display: grid; gap: 14px }
  .app { background: #ffffff0d; border: 1px solid var(--rail-line); border-radius: 12px; padding: 14px 16px }
  .app .name { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px }
  .app .name b { font-size: 15.5px }
  .app .name span { color: var(--rail-dim); font: 13px var(--mono); overflow-wrap: anywhere }
  .who { list-style: none; margin: 10px 0 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px }
  .who li { font: 12.5px/1 var(--mono); padding: 6px 9px 6px 22px; border-radius: 999px; position: relative; border: 1px solid var(--rail-line) }
  .who li::before { content: ""; position: absolute; left: 9px; top: 50%; width: 7px; height: 7px; margin-top: -3.5px; border-radius: 50% }
  .who li.ready::before { background: var(--go) }
  .who li.wait::before { border: 1.5px solid #f0b429; width: 4px; height: 4px; margin-top: -3.5px }
  .who li.none { padding-left: 9px; color: var(--rail-dim); font-family: var(--sans) }
  .who li.none::before { display: none }
  .key { display: flex; gap: 16px; margin: 12px 0 0; font-size: 12.5px; color: var(--rail-dim) }
  .key span { position: relative; padding-left: 14px }
  .key span::before { content: ""; position: absolute; left: 0; top: 50%; width: 7px; height: 7px; margin-top: -4px; border-radius: 50%; background: var(--go) }
  .key .wait::before { background: none; border: 1.5px solid #f0b429; width: 4px; height: 4px }
  .link { background: none; border: 0; padding: 0; margin-top: 12px; color: #6fe0a8; font-size: 14px; font-weight: 600; cursor: pointer; min-height: 32px }
  .link:hover { text-decoration: underline; text-underline-offset: 3px }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap }

  /* --- the work area --------------------------------------------------- */
  .work { padding: 40px clamp(20px, 5vw, 72px) 96px; max-width: 920px; width: 100% }
  .tabs { display: flex; gap: 4px; padding: 4px; background: var(--soft); border-radius: 12px; margin: 0 0 36px; width: fit-content; max-width: 100%; overflow-x: auto }
  .tab { border: 0; background: none; padding: 10px 16px; border-radius: 9px; font-size: 15px; font-weight: 600; color: var(--dim); cursor: pointer; white-space: nowrap; min-height: 44px; display: inline-flex; align-items: center; gap: 8px }
  .tab[aria-selected=true] { background: var(--bg); color: var(--ink); box-shadow: 0 1px 2px #0000001a, 0 0 0 1px var(--line) }
  .tab .count { background: #f0b429; color: #0b0b10; font-size: 12px; font-weight: 700; border-radius: 999px; padding: 1px 8px }
  .phead h2 { font-size: clamp(26px, 2.6vw, 32px); line-height: 1.1; letter-spacing: -.02em; margin: 0 0 8px; font-weight: 700 }
  .phead p { margin: 0 0 28px; color: var(--dim); max-width: 62ch }

  /* where you are in connecting an app */
  .stepper { list-style: none; margin: 0 0 32px; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; counter-reset: s }
  .stepper li { counter-increment: s; border-top: 3px solid var(--line); padding-top: 10px; font-size: 14px; font-weight: 600; color: var(--faint) }
  .stepper li::before { content: counter(s); display: block; font-size: 12.5px; font-weight: 600; color: var(--faint); margin-bottom: 2px }
  .stepper li.on { border-color: var(--ink); color: var(--ink) }
  .stepper li.on::before { color: var(--ink) }
  .stepper li.done { border-color: var(--go); color: var(--go-ink) }
  .stepper li.done::before { content: "Done"; color: var(--go-ink) }

  /* --- fields ------------------------------------------------------------ */
  .f { display: block; margin: 0 0 22px }
  .f .t { display: block; font-weight: 600; font-size: 15px; margin-bottom: 2px }
  .f .h { display: block; color: var(--dim); font-size: 13.5px; margin-bottom: 8px }
  .f .t + input, .f .t + select { margin-top: 6px }
  input[type=text], input[type=password], select {
    display: block; width: 100%; min-height: 48px; padding: 11px 14px; font-size: 16px;
    border: 1px solid var(--field-line); border-radius: 10px; background: var(--field);
    transition: border-color .12s, box-shadow .12s;
  }
  input:hover, select:hover { border-color: var(--dim) }
  input:focus, select:focus { outline: none; border-color: var(--go); box-shadow: var(--ring) }
  input[name=app_url], input[name=login_path] { font-family: var(--mono); font-size: 15px }
  input::placeholder { color: var(--faint) }
  input:disabled, select:disabled { background: var(--soft); color: var(--dim) }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); column-gap: 20px }

  .switch { display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; align-items: center; margin: 0 0 26px; padding: 14px 16px; border: 1px solid var(--line); border-radius: 12px; cursor: pointer }
  .switch input { appearance: none; width: 42px; height: 24px; margin: 0; border-radius: 999px; background: var(--field-line); position: relative; cursor: pointer; transition: background .15s }
  .switch input::after { content: ""; position: absolute; top: 3px; left: 3px; width: 18px; height: 18px; border-radius: 50%; background: #fff; transition: transform .15s; box-shadow: 0 1px 2px #0003 }
  .switch input:checked { background: var(--go) }
  .switch input:checked::after { transform: translateX(18px) }
  .switch input:focus-visible { outline: none; box-shadow: var(--ring) }
  .switch b { font-weight: 600 }
  .switch span { grid-column: 2; color: var(--dim); font-size: 13.5px }

  /* --- buttons ----------------------------------------------------------- */
  .actions { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 8px }
  button.primary, button.ghost, .shared button {
    min-height: 48px; padding: 0 22px; border-radius: 10px; font-size: 15.5px; font-weight: 600; cursor: pointer;
    border: 1px solid transparent; transition: background .12s, border-color .12s, transform .05s;
  }
  button.primary { background: var(--btn); color: var(--btn-ink) }
  button.primary:hover { background: light-dark(#2a2a33, #ffffff) }
  button.ghost { background: var(--bg); color: var(--ink); border-color: var(--field-line) }
  button.ghost:hover { border-color: var(--ink) }
  button:active { transform: translateY(1px) }
  button:focus-visible { outline: none; box-shadow: var(--ring) }
  button[disabled] { opacity: .6; cursor: progress }
  button[hidden] { display: none }

  /* --- one account ----------------------------------------------------- */
  .accounts { display: grid; gap: 16px; margin: 0 0 16px }
  .account, form.acct { border: 1px solid var(--line); border-radius: 14px; padding: 20px 22px 4px; background: var(--bg) }
  form.acct { margin: 0 0 16px; padding-bottom: 20px }
  .account .head, form.acct .head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 0 14px }
  .account .head b, form.acct .head b { font-size: 16px; font-weight: 650 }
  form.acct .head b { font-family: var(--mono); font-size: 15px }
  form.acct .env { color: var(--dim); font-size: 13.5px; margin-left: auto }
  form.acct .desc { color: var(--dim); margin: -8px 0 16px; font-size: 14.5px }
  .remove { background: none; border: 0; color: var(--dim); font-size: 14px; cursor: pointer; padding: 8px; margin: -8px; min-height: 44px }
  .remove:hover { color: var(--bad) }
  .roles { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 20px }
  .chip { min-height: 40px; padding: 0 14px; border-radius: 999px; border: 1px solid var(--field-line); background: var(--bg); font-size: 14.5px; font-weight: 500; cursor: pointer }
  .chip:hover { border-color: var(--ink) }
  .chip[aria-pressed=true] { background: var(--ink); color: var(--bg); border-color: var(--ink) }
  .chip:disabled { cursor: default; opacity: .6 }
  .result:empty { display: none }
  .result { margin: 0 0 18px; font-size: 14.5px; white-space: pre-wrap }
  .account.saved { border-color: var(--go); background: var(--mist) }
  .account.saved .roles, .account.saved .remove, .account.saved label:has([data-field]) { display: none }
  .account.failed { border-color: var(--bad) }
  .tag { display: inline-flex; align-items: center; gap: 6px; font-weight: 650 }
  .tag.ok { color: var(--go-ink) }
  .tag.bad { color: var(--bad) }
  .tag.ok::before { content: ""; width: 16px; height: 16px; border-radius: 50%; background: var(--go) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M4.5 8.3l2.2 2.2 4.6-5' fill='none' stroke='%23fff' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center/16px no-repeat }
  .tag.bad::before { content: "!"; width: 16px; height: 16px; border-radius: 50%; background: var(--bad); color: var(--bg); font-size: 11px; font-weight: 800; display: inline-grid; place-items: center }

  .found { margin: 0 0 22px; padding: 14px 16px; border-radius: 12px; background: var(--mist); font-size: 14.5px }
  .found b { color: var(--go-ink) }
  .found code { font: 13.5px var(--mono); overflow-wrap: anywhere }
  .shared { border: 1px solid var(--go); background: var(--mist); border-radius: 14px; padding: 18px 20px; margin: 0 0 22px }
  .shared p { margin: 0 0 14px }
  .shared .or { color: var(--dim); font-size: 14px; margin: 14px 0 0 }
  .shared button { background: var(--go); color: #fff }
  .shared button:hover { background: #00965a }
  .have { color: var(--dim); font-size: 14.5px; margin: -6px 0 18px }

  /* --- what happened ---------------------------------------------------- */
  .out:empty, #out:empty { display: none }
  .out, #out { margin-top: 22px; padding: 16px 18px; border-radius: 12px; border: 1px solid var(--line); background: var(--soft); white-space: pre-wrap; font-size: 15px }
  .out.ok, #out.ok { border-color: var(--go); background: var(--mist) }
  .out.bad, #out.bad { border-color: var(--bad); background: var(--bad-soft) }
  .out.busy::before, #out.busy::before { content: ""; display: inline-block; width: 14px; height: 14px; margin: 0 10px -2px 0; border: 2px solid var(--field-line); border-top-color: var(--ink); border-radius: 50%; animation: spin .8s linear infinite }
  @keyframes spin { to { transform: rotate(360deg) } }

  /* Narrow: the task comes first. The rail keeps what to trust before typing
     a password, in one line each; the tabs stand in for the list of apps. */
  @media (max-width: 860px) {
    .shell { grid-template-columns: minmax(0, 1fr) }
    .rail-in { position: static; min-height: 0; max-height: none; padding: 24px max(5vw, 16px); gap: 18px }
    .rail h1 { font-size: 32px }
    .lede { margin-top: 8px; font-size: 15px; max-width: none }
    .trust { gap: 8px; font-size: 14px }
    .trust li { grid-template-columns: 18px 1fr; gap: 8px }
    .trust li::before { width: 18px; height: 18px; background-size: 18px }
    .trust .more { display: none }
    .inv { display: none }
    .work { padding: 24px max(5vw, 16px) 72px }
  }
  @media (max-width: 560px) {
    .tabs { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); width: 100% }
    .tab { white-space: normal; justify-content: center; text-align: center; line-height: 1.2; padding: 8px 6px; font-size: 14px }
    .tab .count { padding: 1px 6px }
    .stepper li { font-size: 13px }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { transition: none !important; animation: none !important }
  }
</style></head><body>
<div class="shell">
<aside class="rail"><div class="rail-in">
  <div class="mark"><svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><rect width="26" height="26" rx="7" fill="#00a862"/><path d="M7.5 13.5l3.6 3.6L18.5 9" fill="none" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>QA Copilot</div>
  <div>
    <h1>Set up QA Copilot</h1>
    <p class="lede">Connect the app you test and the accounts it signs in with. Every role, in one visit.</p>
  </div>
  <ul class="trust">
    <li><span><b>Only on this computer</b><span class="more">The assistant cannot see this page.</span></span></li>
    <li><span><b>Passwords stay in your secret store</b><span class="more">Each account is proved by signing in before it is saved.</span></span></li>
    <li><span><b>The assistant gets a nickname</b><span class="more">It knows ADMIN_USER and what it may do, never the password.</span></span></li>
  </ul>
  {{INVENTORY}}
</div></aside>

<main class="work">
{{TABS}}

<section class="panel" id="panel-new" role="tabpanel" aria-labelledby="tab-new">
  <header class="phead"><h2>Connect an app</h2>
  <p>Give its address. QA Copilot opens the sign-in page itself to see what it asks for, then checks every account you add by signing in.</p></header>
  <ol class="stepper" id="stepper" aria-label="Progress">
    <li class="on" data-step="1">Where it is</li>
    <li data-step="2">Its sign-in form</li>
    <li data-step="3">Test accounts</li>
  </ol>
  <form id="f" autocomplete="off">
    <input type="hidden" name="t" value="{{TOKEN}}">

    <label class="f"><span class="t">Web address of your app</span>
      <span class="h">On your own machine, something like http://localhost:3000</span>
      <input type="text" name="app_url" id="app_url" placeholder="https://app.example.com" required inputmode="url" spellcheck="false"></label>

    <label class="switch"><input type="checkbox" id="nologin" name="no_login" value="1">
      <b>This site needs no sign-in</b>
      <span>For a public site. Nothing is asked about accounts and nothing secret is stored.</span></label>

    <div class="grid">
      <label class="f"><span class="t">Call it</span>
        <span class="h">A short name you will use in tests</span>
        <input type="text" name="environment" id="environment" value="local" spellcheck="false"></label>
      <label class="f" id="login-path-field"><span class="t">Sign-in page</span>
        <span class="h">The path, or a full address if sign-in is elsewhere</span>
        <input type="text" name="login_path" id="login_path" value="/login" spellcheck="false"></label>
    </div>

    <div class="actions"><button type="button" class="primary" id="look">Look at the sign-in page</button></div>

    <div id="creds" hidden>
      <div class="found" id="found"></div>
      <div class="shared" id="shared" hidden></div>
      <div class="accounts" id="accounts"></div>
    </div>
    <div class="actions">
      <button type="button" class="ghost" id="add-account" hidden>Add another account</button>
      <button type="submit" class="primary" id="go" hidden>Check these details and save</button>
    </div>
    <div id="out" aria-live="polite"></div>
  </form>
</section>

{{EXISTING}}

{{PENDING}}
</main>
</div>

<script>
{
const TOKEN = "{{TOKEN}}";
const PRESETS = {{PRESETS_JSON}};
const APPS = {{APPS_JSON}};
const LABELS = {username: ['Username or email', 'text'], password: ['Password', 'password']};
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => [...(el || document).querySelectorAll(s)];

function esc(t) {
  const d = document.createElement('div');
  d.textContent = t == null ? '' : String(t);
  return d.innerHTML;
}

// A result box: busy while a browser works, then green or red.
function say(box, kind, html) {
  box.className = (box.id === 'out' ? '' : 'out ') + (kind || '');
  box.innerHTML = html;
}
const tag = (ok, text) => '<span class="tag ' + (ok ? 'ok' : 'bad') + '">' + esc(text) + '</span> ';

// --- tabs ------------------------------------------------------------------
function show(name) {
  $$('.tab').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === name)));
  $$('.panel').forEach(p => { p.hidden = p.id !== 'panel-' + name; });
}
$$('.tab').forEach(t => t.addEventListener('click', () => show(t.dataset.tab)));
$$('[data-add-to]').forEach(b => b.addEventListener('click', () => {
  const sel = $('#more-env');
  if (!sel) return;
  sel.value = b.dataset.addTo;
  sel.dispatchEvent(new Event('change'));
  show('more');
  $('#panel-more').scrollIntoView({behavior: 'smooth', block: 'start'});
}));

// --- accounts waiting for a password --------------------------------------
$$('form.acct').forEach(form => {
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = $('button', form), box = $('.out', form);
    btn.disabled = true; btn.textContent = 'Signing in to check…';
    say(box, 'busy', 'Opening a browser to try these details.');
    const data = new URLSearchParams();
    data.append('t', TOKEN);
    data.append('alias', form.dataset.alias);
    for (const [k, v] of new FormData(form)) data.append(k, v);
    try {
      const j = await (await fetch('/fill', {method: 'POST', body: data})).json();
      if (j.state === 'done') {
        say(box, 'ok', tag(true, 'Saved') + esc(form.dataset.alias) +
          ' can sign in now. Go back to your assistant and ask it to run the test.');
        btn.textContent = 'Saved';
        $$('input', form).forEach(i => { i.value = ''; i.disabled = true; });
      } else {
        say(box, 'bad', tag(false, 'Not saved') + esc(j.detail || ''));
        btn.disabled = false; btn.textContent = 'Try again';
      }
    } catch (err) {
      say(box, 'bad', tag(false, 'Could not reach the setup service') + esc(err));
      btn.disabled = false; btn.textContent = 'Try again';
    }
  });
});

// --- one account card ----------------------------------------------------
// `fields` is what the sign-in form asks for: [{name,label,kind}]. A role
// fills in the nickname and what the account may do; both stay editable.
function roleGroups(formsflow) {
  const order = formsflow ? ['formsflow', 'Common roles'] : ['Common roles'];
  return order.filter(g => PRESETS[g]);
}

function accountCard(fields, formsflow) {
  const card = document.createElement('div');
  card.className = 'account';
  const chips = roleGroups(formsflow).flatMap(g =>
    Object.entries(PRESETS[g]).map(([key, r]) =>
      '<button type="button" class="chip" aria-pressed="false" data-preset="' +
      esc(g + '|' + key) + '">' + esc(r.label) + '</button>'));
  card.innerHTML =
    '<div class="head"><b>Account</b><button type="button" class="remove">Remove</button></div>' +
    '<div class="roles" role="group" aria-label="Role">' + chips.join('') +
    '<button type="button" class="chip" aria-pressed="false" data-preset="">Something else</button></div>' +
    '<div class="grid">' +
    '<label class="f"><span class="t">Nickname</span>' +
    '<span class="h">"reviewer" becomes REVIEWER_USER</span>' +
    '<input type="text" data-account required spellcheck="false"></label>' +
    '<label class="f"><span class="t">What it can do</span>' +
    '<span class="h">Words, separated by commas</span>' +
    '<input type="text" data-caps value="browse" spellcheck="false"></label>' +
    fields.map(fl =>
      '<label class="f"><span class="t">' + esc(fl.label) + '</span>' +
      '<input type="' + (fl.kind === 'text' ? 'text' : 'password') + '" data-field="' +
      esc(fl.name) + '" autocomplete="' + (fl.kind === 'text' ? 'username' : 'new-password') +
      '" spellcheck="false" required></label>').join('') +
    '</div><div class="result" aria-live="polite"></div>';
  $$('.chip', card).forEach(chip => chip.addEventListener('click', () => {
    $$('.chip', card).forEach(c => c.setAttribute('aria-pressed', String(c === chip)));
    const nick = $('[data-account]', card), caps = $('[data-caps]', card);
    if (!chip.dataset.preset) { nick.value = ''; caps.value = 'browse'; nick.focus(); return; }
    const [group, key] = chip.dataset.preset.split('|');
    nick.value = key;
    caps.value = PRESETS[group][key].capabilities.join(', ');
    const first = $('[data-field]', card);
    if (first) first.focus();
  }));
  $('.remove', card).addEventListener('click', () => {
    const box = card.parentElement;
    card.remove();
    renumber(box);
  });
  return card;
}

function renumber(box) {
  const cards = $$('.account', box);
  const open = cards.filter(c => !c.classList.contains('saved'));
  cards.forEach((c, i) => {
    $('.head b', c).textContent = 'Account ' + (i + 1);
    $('.remove', c).hidden = c.classList.contains('saved') || open.length === 1;
  });
}

function addCard(box, fields, formsflow) {
  const card = accountCard(fields, formsflow);
  box.appendChild(card);
  renumber(box);
  return card;
}

// Only cards not saved yet: after a partial success, "try again" retries the
// ones that failed and leaves the saved ones alone.
const openCards = box => $$('.account:not(.saved)', box);

function collect(cards) {
  return JSON.stringify(cards.map(c => {
    const values = {};
    $$('[data-field]', c).forEach(i => { values[i.dataset.field] = i.value; });
    return {
      account: $('[data-account]', c).value.trim(),
      capabilities: $('[data-caps]', c).value,
      values,
    };
  }));
}

function showResults(cards, results) {
  const saved = [];
  (results || []).forEach((r, i) => {
    const c = cards[i];
    if (!c) return;
    const res = $('.result', c);
    if (r.state === 'done') {
      saved.push(r.alias);
      c.classList.remove('failed');
      c.classList.add('saved');
      res.innerHTML = tag(true, 'Saved as ' + r.alias) + esc(r.detail);
      $$('input, select, .chip', c).forEach(i => {
        if (i.dataset && i.dataset.field) i.value = '';
        i.disabled = true;
      });
    } else {
      c.classList.add('failed');
      res.innerHTML = tag(false, 'Not saved') + esc(r.detail);
    }
  });
  if (cards[0] && cards[0].parentElement) renumber(cards[0].parentElement);
  return saved;
}

function nextStep(aliases) {
  if (!aliases.length) return '';
  return '\\n\\nGo back to your assistant and ask it to write a test. It knows these ' +
    'accounts as ' + aliases.join(', ') + '.';
}

// --- connect an application ----------------------------------------------
const f = $('#f'), out = $('#out'), go = $('#go'), look = $('#look'),
      creds = $('#creds'), box = $('#accounts'), addBtn = $('#add-account'),
      nologin = $('#nologin'), found = $('#found');
let formFields = [], isFormsflow = false;
// Once the first account has created the app, later attempts add to it.
let createdEnv = null;

function step(n) {
  $$('#stepper li').forEach(li => {
    const k = Number(li.dataset.step);
    li.className = k < n ? 'done' : (k === n ? 'on' : '');
  });
}

nologin.addEventListener('change', () => {
  const off = nologin.checked;
  // No sign-in means no form to inspect and no credentials to collect.
  $('#login-path-field').hidden = off;
  $('#stepper').hidden = off;
  look.hidden = off;
  go.hidden = !off;
  addBtn.hidden = true;
  creds.hidden = true;
  box.innerHTML = '';
  say(out, '', '');
  go.textContent = off ? 'Save this app' : 'Check these details and save';
});

addBtn.addEventListener('click', () => {
  const card = addCard(box, formFields, isFormsflow);
  $('.chip', card).focus();
});

// Step one. Which credentials a form wants cannot be guessed - some ask for a
// PIN or a clinic code as well - so the cards are built from what is on it.
look.addEventListener('click', async () => {
  if (!f.app_url.value.trim()) { f.app_url.focus(); return; }
  look.disabled = true; look.textContent = 'Opening your sign-in page…';
  say(out, 'busy', 'Looking at the form in a browser on this computer.');
  const data = new URLSearchParams();
  data.append('t', TOKEN);
  data.append('app_url', f.app_url.value);
  data.append('login_path', f.login_path.value);
  try {
    const j = await (await fetch('/inspect', {method: 'POST', body: data})).json();
    if (!j.ok) {
      say(out, 'bad', tag(false, 'I could not read that sign-in page') + '\\n\\n' +
        esc((j.problems || []).join('\\n')));
      look.disabled = false; look.textContent = 'Try again';
      return;
    }
    formFields = j.fields;
    isFormsflow = !!j.formsflow;
    found.innerHTML = '<b>Found the sign-in form</b> at <code>' + esc(j.sign_in_host) +
      '</code>. It asks for ' + esc(formFields.map(x => x.label.toLowerCase()).join(', ')) + '.';
    box.innerHTML = '';
    addCard(box, formFields, isFormsflow);
    offerShared(j.sign_in_host, j.same_sign_in || []);
    creds.hidden = false;
    say(out, '', '');
    look.hidden = true; go.hidden = false; addBtn.hidden = false;
    step(3);
    $('.chip', box).focus();
  } catch (err) {
    say(out, 'bad', tag(false, 'Could not reach the setup service') + esc(err));
    look.disabled = false; look.textContent = 'Try again';
  }
});

// The effort saver: an app that signs in at the same identity provider as
// one already set up can use the same accounts, and nothing is typed again.
const shared = $('#shared');
function offerShared(host, apps) {
  shared.hidden = !apps.length;
  if (!apps.length) { shared.innerHTML = ''; return; }
  shared.innerHTML = apps.map(a =>
    '<p>This app signs in at <b>' + esc(host) + '</b>, the same place as <b>' + esc(a.environment) +
    '</b>. Its accounts (' + esc(a.accounts.join(', ')) + ') can work here too, with ' +
    'nothing typed again.</p><button type="button" class="use-shared" data-env="' +
    esc(a.environment) + '">Use the same accounts as ' + esc(a.environment) + '</button>'
  ).join('') + '<p class="or">Or add different accounts for this app below.</p>';
  $$('.use-shared', shared).forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true; btn.textContent = 'Signing in to check…';
    say(out, 'busy', 'Signing in to the new app with an existing account, to prove the sign-in is shared.');
    const data = new URLSearchParams();
    data.append('t', TOKEN);
    data.append('app_url', f.app_url.value);
    data.append('environment', f.environment.value);
    data.append('login_path', f.login_path.value);
    data.append('same_as', btn.dataset.env);
    try {
      const j = await (await fetch('/link', {method: 'POST', body: data})).json();
      if (j.state === 'done') {
        say(out, 'ok', tag(true, 'Done') + esc(j.detail) +
          esc(nextStep((j.accounts || []).map(a => a.alias))));
        btn.textContent = 'Linked'; creds.hidden = true; go.hidden = true; addBtn.hidden = true;
        step(4);
      } else {
        say(out, 'bad', tag(false, 'Not linked') + esc(j.detail));
        btn.disabled = false; btn.textContent = 'Try again';
      }
    } catch (err) {
      say(out, 'bad', tag(false, 'Could not reach the setup service') + esc(err));
      btn.disabled = false; btn.textContent = 'Try again';
    }
  }));
}

f.addEventListener('submit', async (e) => {
  e.preventDefault();
  const cards = openCards(box);
  const data = new URLSearchParams();
  data.append('t', TOKEN);
  data.append('app_url', f.app_url.value);
  data.append('environment', createdEnv || f.environment.value);
  data.append('login_path', f.login_path.value);
  if (nologin.checked) {
    data.append('no_login', '1');
  } else {
    if (!cards.length) return;
    data.append('accounts', collect(cards));
  }
  go.disabled = true; go.textContent = nologin.checked ? 'Saving…' : 'Signing in to check…';
  say(out, 'busy', nologin.checked ? 'Saving.' :
    'Opening a browser to sign in with each account. This can take a moment.');
  try {
    const j = await (await fetch(createdEnv ? '/add' : '/submit', {method: 'POST', body: data})).json();
    const saved = showResults(cards, j.accounts);
    if (saved.length) createdEnv = j.environment;
    if (j.state === 'done' && nologin.checked) {
      say(out, 'ok', tag(true, 'Done') + 'Saved ' + esc(j.environment) +
        '. No sign-in needed.\\n\\nGo back to your assistant and ask it to write a test.');
      go.textContent = 'Saved';
      return;
    }
    const left = openCards(box).length;
    if (j.state === 'done' && !left) {
      say(out, 'ok', tag(true, 'Done') + esc(j.detail) + '\\n\\nApp: ' +
        esc(j.environment) + esc(nextStep(saved)));
      go.textContent = 'Saved';
      go.disabled = false; go.hidden = true; addBtn.hidden = true;
      step(4);
    } else {
      say(out, saved.length ? '' : 'bad',
        tag(!!saved.length, saved.length ? 'Partly done' : 'That did not work') +
        esc(j.detail || 'No detail.') +
        (left ? '\\n\\nFix the accounts marked "Not saved" and press the button again.' : ''));
      go.disabled = false; go.textContent = 'Try again';
    }
  } catch (err) {
    say(out, 'bad', tag(false, 'Could not reach the setup service') + esc(err));
    go.disabled = false; go.textContent = 'Try again';
  }
});

// --- add accounts to an app already set up ---------------------------------
const more = $('#more');
if (more) {
  const envSel = $('#more-env'), mbox = $('#more-accounts'), mout = $('#more-out'), mgo = $('#more-go');
  const app = () => APPS.find(a => a.environment === envSel.value);
  const fieldsFor = () => app().fields.map(n => ({
    name: n,
    label: (LABELS[n] || [n.replace(/_/g, ' ')])[0],
    kind: (LABELS[n] || [null, 'password'])[1],
  }));
  const reset = () => {
    const a = app();
    $('#more-have').textContent = a.accounts.length ?
      'Already set up: ' + a.accounts.join(', ') : 'No accounts yet.';
    mbox.innerHTML = ''; say(mout, '', '');
    addCard(mbox, fieldsFor(), a.formsflow);
  };
  envSel.addEventListener('change', reset);
  reset();
  $('#more-add').addEventListener('click', () => addCard(mbox, fieldsFor(), app().formsflow));
  more.addEventListener('submit', async (e) => {
    e.preventDefault();
    const cards = openCards(mbox);
    if (!cards.length) return;
    const data = new URLSearchParams();
    data.append('t', TOKEN);
    data.append('environment', envSel.value);
    data.append('accounts', collect(cards));
    mgo.disabled = true; mgo.textContent = 'Signing in to check…';
    say(mout, 'busy', 'Opening a browser to sign in with each account.');
    try {
      const j = await (await fetch('/add', {method: 'POST', body: data})).json();
      const saved = showResults(cards, j.accounts);
      app().accounts.push(...saved);
      say(mout, j.state === 'done' ? 'ok' : 'bad',
        tag(j.state === 'done', j.detail || '') + esc(nextStep(saved)));
    } catch (err) {
      say(mout, 'bad', tag(false, 'Could not reach the setup service') + esc(err));
    }
    mgo.disabled = false; mgo.textContent = 'Check these accounts and save';
  });
}
}
</script>
</body></html>
"""
