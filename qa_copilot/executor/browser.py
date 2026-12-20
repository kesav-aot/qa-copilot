"""Playwright browser session — the only place in the system that types a secret.

This module is on the trusted side of the boundary (``SecretValue.reveal()`` is
permitted here). Two obligations come with that:

* every element a secret is typed into is registered as a screenshot mask;
* nothing returned from this module is handed to the model without passing
  through :mod:`qa_copilot.sanitize.sanitizer` first.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qa_copilot.config import Environment, LoginRecipe
from qa_copilot.dsl.schema import Target
from qa_copilot.executor import faults
from qa_copilot.executor.resolver import ResolutionError, resolve
from qa_copilot.identity.broker import Credentials
from qa_copilot.sanitize import sanitizer
from qa_copilot.secrets.base import SecretValue

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Browser, Locator, Page, Playwright


class ExecutionError(RuntimeError):
    pass


async def _locator(page: "Page", target: Target) -> "Locator":
    """One element, or an explanation. See :mod:`qa_copilot.executor.resolver`."""
    return await resolve(page, target)


@dataclass
class BrowserSession:
    session_id: str
    environment: Environment
    page: "Page"
    browser: "Browser"
    playwright: "Playwright"
    artifact_dir: Path
    timeout_ms: int = 30_000
    authenticated_as: str | None = None
    _secret_targets: list[Target] = field(default_factory=list)
    _console: list[str] = field(default_factory=list)
    _dialogs: list[str] = field(default_factory=list)
    _window_stack: list["Page"] = field(default_factory=list)
    # Everyone else who has signed in during this test, each in a browser
    # context of their own: alias -> (their page, their window stack).
    _actors: dict[str, tuple["Page", list["Page"]]] = field(default_factory=dict)

    # --- several people in one test ---------------------------------------
    def actors(self) -> list[str]:
        """Who has signed in during this test, current person first."""
        current = [self.authenticated_as] if self.authenticated_as else []
        return current + sorted(self._actors)

    def has_actor(self, alias: str) -> bool:
        return alias == self.authenticated_as or alias in self._actors

    async def become(self, alias: str) -> str:
        """Make ``alias`` the person the next steps act as.

        Each person gets a browser context of their own - separate cookies
        and storage, like a separate browser profile - because a second sign-in
        in the first person's browser is redirected straight past the form by
        the session that is still there, and fails.

        Returns what happened, so the caller knows whether to sign in:
        ``same`` (already them), ``switched`` (back to someone still signed
        in), ``fresh`` (nobody has signed in yet; use this page) or ``new``
        (a clean context for a new person).
        """
        if alias == self.authenticated_as:
            return "same"
        if self.authenticated_as is not None:
            self._actors[self.authenticated_as] = (self.page, self._window_stack)
        if alias in self._actors:
            self.page, self._window_stack = self._actors.pop(alias)
            self.authenticated_as = alias
            await self.page.bring_to_front()
            return "switched"
        if self.authenticated_as is None:
            return "fresh"
        context = await self.browser.new_context(
            ignore_https_errors=not self.environment.verify_tls
        )
        await faults.instrument(context)
        self.page = await context.new_page()
        self._window_stack = []
        self.authenticated_as = None  # until the sign-in succeeds
        self.watch_console()
        return "new"

    def use_environment(self, environment: Environment) -> None:
        """Point relative addresses at another application.

        The person and their browser context stay the same: that is what lets
        a single sign-on session carry from one application to the next.
        """
        self.environment = environment

    # --- windows the app opens itself -------------------------------------
    def watch_console(self) -> None:
        """Keep the page's errors, so a step that failed for a JavaScript reason
        can say so instead of only reporting the symptom."""
        def record(kind: str, text: str, where: str = "") -> None:
            # "Failed to load resource: 404" is useless without the URL.
            suffix = f"  [{where}]" if where else ""
            line = f"{kind}: {(text or '').strip()[:200]}{suffix}"
            self._console.append(line)
            del self._console[:-40]  # keep the tail; early noise is rarely the cause

        try:
            self.page.context.on(
                "console",
                lambda msg: record(msg.type, msg.text, (msg.location or {}).get("url", ""))
                if msg.type in ("error", "warning")
                else None,
            )
            self.page.context.on("pageerror", lambda err: record("pageerror", str(err)))
            # A page that asks "Are you sure?" in a browser dialog is waiting for
            # an answer; left alone the browser dismisses it, which cancels the
            # very thing the step clicked. Say yes, and keep the question so the
            # report can show it was asked.
            self.page.context.on("dialog", lambda dialog: self._answer(dialog))
        except Exception:
            pass

    def _answer(self, dialog: Any) -> None:
        self._dialogs.append(f"{dialog.type}: {(dialog.message or '').strip()[:200]}")
        del self._dialogs[:-20]
        asyncio.ensure_future(self._accept(dialog))

    @staticmethod
    async def _accept(dialog: Any) -> None:
        try:
            await dialog.accept()
        except Exception:
            pass  # already answered, or the page went away

    def take_dialogs(self) -> list[str]:
        """Browser dialogs answered since the last call."""
        seen, self._dialogs = self._dialogs, []
        return seen

    def console_errors(self) -> list[str]:
        return [line for line in self._console if line.startswith(("error", "pageerror"))][-10:]

    async def _follow_popup(self, timeout_ms: int = 700) -> str | None:
        """Make the window the last click opened the page steps run against.

        Asks the browser context which pages exist rather than subscribing to
        its "page" event. The event version never worked: registering
        ``context.on("page", list.append)`` raises, because Playwright sets an
        attribute on the handler and a built-in method has no ``__dict__``, and
        the failure was swallowed. So popups were recorded nowhere, the click
        reported success, and every later step ran against the untouched
        opener - a document popup and a target=_blank product link failing the
        same way for the same invisible reason.

        Polling the context has no registration to fail, and needs nothing to
        have been set up beforehand.
        """
        deadline = time.monotonic() + timeout_ms / 1000
        known = {id(page) for page in [self.page, *self._window_stack]}
        while True:
            fresh = [
                page
                for page in self.page.context.pages
                if id(page) not in known and not page.is_closed()
            ]
            if fresh:
                popup = fresh[-1]
                try:
                    await popup.wait_for_load_state("domcontentloaded", timeout=5_000)
                except Exception:
                    pass  # a slow window is still the right one to be in
                self._window_stack.append(self.page)
                self.page = popup
                return popup.url
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.05)

    async def switch_to_new_window(self, timeout_ms: int = 10_000) -> str | None:
        """Wait for a window the application opened, and work in it.

        The automatic follow after a click waits a few hundred milliseconds,
        which is enough for window.open and not enough for a target=_blank tab
        on a slow page. Asked for explicitly, it is worth waiting properly.
        """
        return await self._follow_popup(timeout_ms=timeout_ms)

    async def back_to_opener(self) -> str | None:
        """Return to the window that opened the current one."""
        if not self._window_stack:
            return None
        popup, self.page = self.page, self._window_stack.pop()
        try:
            await popup.close()
        except Exception:
            pass
        return self.page.url

    # --- navigation & interaction ----------------------------------------
    def url(self) -> str:
        try:
            return self.page.url
        except Exception:
            return ""

    async def navigate(self, path: str) -> str:
        url = path if path.startswith("http") else self.environment.base_url.rstrip("/") + "/" + path.lstrip("/")
        await self.page.goto(url, wait_until="domcontentloaded")
        return self.page.url

    # A click no longer follows a window on its own. It used to try for 700ms,
    # which made the behaviour depend on how fast the window happened to open:
    # sometimes the steps afterwards ran in the new window, sometimes in the old
    # one, and the report looked identical either way. "Switch to the new
    # window" says it instead, and waits properly.
    async def click(self, target: Target, timeout_ms: int | None = None) -> str | None:
        locator = await _locator(self.page, target)
        await locator.first.click(timeout=timeout_ms or self.timeout_ms)
        return None

    async def double_click(self, target: Target, timeout_ms: int | None = None) -> str | None:
        locator = await _locator(self.page, target)
        await locator.first.dblclick(timeout=timeout_ms or self.timeout_ms)
        return None

    async def drag(
        self,
        source: Target,
        destination: Target,
        offset_x: int | None = None,
        offset_y: int | None = None,
    ) -> str:
        """Drag one element onto another with real, stepped pointer movement.

        Playwright's own drag_to jumps the pointer from one point to the other.
        dragula (the form.io builder) and diagram-js (the BPMN and DMN editors)
        both ignore that: they start a drag only after the pointer has moved a
        few pixels with the button held, and they work out the drop position
        from the moves that follow. So this presses, nudges, travels in steps,
        lingers a moment over the destination, and only then lets go.
        """
        timeout = self.timeout_ms
        src = (await _locator(self.page, source)).first
        dst = (await _locator(self.page, destination)).first
        await src.wait_for(state="visible", timeout=timeout)
        await dst.wait_for(state="visible", timeout=timeout)
        # Destination first, source last: the source must be on screen when the
        # button goes down, and the destination is re-measured after that.
        await dst.scroll_into_view_if_needed(timeout=timeout)
        await src.scroll_into_view_if_needed(timeout=timeout)

        box = await src.bounding_box()
        if box is None:
            raise ExecutionError(f"{source.summary()} has no position on the page to drag from")
        start_x, start_y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

        mouse = self.page.mouse
        await mouse.move(start_x, start_y)
        await mouse.down()
        try:
            await mouse.move(start_x + 6, start_y + 6, steps=3)  # past the drag threshold
            box = await dst.bounding_box()
            if box is None:
                raise ExecutionError(
                    f"{destination.summary()} has no position on the page to drop onto"
                )
            end_x = box["x"] + (box["width"] / 2 if offset_x is None else min(offset_x, box["width"] - 1))
            end_y = box["y"] + (box["height"] / 2 if offset_y is None else min(offset_y, box["height"] - 1))
            # Arrive just short and finish with a small move inside the target:
            # drop zones highlight on movement within them, not on arrival, and
            # the last position is the one the drop is measured from.
            await mouse.move(end_x - 3, end_y - 3, steps=15)
            await mouse.move(end_x, end_y, steps=3)
            await asyncio.sleep(0.15)
        finally:
            await mouse.up()
        await asyncio.sleep(0.2)  # let the editor finish placing what was dropped
        return f"dropped at {round(end_x)},{round(end_y)}"

    async def fill(self, target: Target, value: str, timeout_ms: int = 10_000) -> None:
        locator = await _locator(self.page, target)
        await locator.first.fill(value, timeout=timeout_ms)

    async def fill_secret(self, target: Target, secret: SecretValue, timeout_ms: int = 10_000) -> None:
        """Type a secret and remember the field so screenshots mask it."""
        self._secret_targets.append(target)
        locator = await _locator(self.page, target)
        await locator.first.fill(secret.reveal(), timeout=timeout_ms)

    async def select(self, target: Target, option: str, timeout_ms: int = 10_000) -> None:
        locator = await _locator(self.page, target)
        await locator.first.select_option(option, timeout=timeout_ms)

    async def wait_for(
        self,
        target: Target | None = None,
        url_contains: str | None = None,
        timeout_ms: int = 10_000,
        reload_every_s: int | None = None,
    ) -> int:
        """Wait; returns how many times the page was reloaded to get there."""
        if reload_every_s and target is not None:
            return await self._wait_reloading(target, timeout_ms, reload_every_s)
        if target is not None:
            # The element is usually not on the page yet — that is the whole
            # reason someone wrote a wait. Resolution therefore has to be
            # retried until the deadline; resolving once against the page as it
            # is right now turns every "wait for X to appear" into an instant
            # failure, and the timeout is never spent.
            deadline = time.monotonic() + timeout_ms / 1000
            while True:
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                try:
                    locator = await _locator(self.page, target)
                    await locator.first.wait_for(
                        state="visible", timeout=max(remaining_ms, 1)
                    )
                    break
                except Exception:
                    # Out of time: re-raise, so the caller still gets the
                    # resolver's "here is what IS on the page" explanation.
                    if time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.25)
        if url_contains is not None:
            await self.page.wait_for_url(f"**{url_contains}**", timeout=timeout_ms)
        return 0

    async def _wait_reloading(self, target: Target, timeout_ms: int, every_s: int) -> int:
        """Look, reload, look again - until it shows or the time is up.

        For what only appears after a refresh: a task list fed by a workflow
        engine, a dashboard fed by a job. A plain wait would watch a page that
        is never going to change.
        """
        deadline = time.monotonic() + timeout_ms / 1000
        reloads = 0
        while True:
            look_ms = int(min(every_s * 1000, max((deadline - time.monotonic()) * 1000, 1)))
            try:
                locator = await _locator(self.page, target)
                await locator.first.wait_for(state="visible", timeout=max(look_ms, 1))
                return reloads
            except Exception:
                if time.monotonic() >= deadline:
                    raise
            await self.page.reload(wait_until="domcontentloaded")
            reloads += 1

    async def read_value(self, source: str, target: Target | None) -> str:
        """The value a 'remember' step keeps: an element's text, the number
        in it, or the last part of the address."""
        from urllib.parse import unquote, urlparse

        if source == "url_part":
            parts = [p for p in urlparse(self.page.url).path.split("/") if p]
            if not parts:
                raise AssertionError(f"the address {self.page.url} has no part to remember")
            return unquote(parts[-1])
        locator = (await _locator(self.page, target)).first  # type: ignore[arg-type]
        await locator.wait_for(state="visible", timeout=self.timeout_ms)
        text = (await locator.inner_text()).strip()
        if source == "text":
            if not text:
                raise AssertionError("that element has no text to remember")
            return text[:200]
        # "number": the first ID-like token. A label ("Submission ID") often
        # sits beside its value rather than around it, so look at the row or
        # box that holds the label when the label itself has no number.
        found = _first_id(text)
        if found is None:
            around = await locator.evaluate(
                "e => (e.closest('tr, li, dl, dd, p, .row, [class*=field], [class*=detail]')"
                " || e.parentElement || e).innerText"
            )
            found = _first_id(str(around or ""))
        if found is None:
            raise AssertionError(f"there is no number in {text[:80]!r} or around it")
        return found

    # --- assertions -------------------------------------------------------
    async def visibility(self, target: Target, timeout_ms: int = 5_000) -> tuple[str, str]:
        """('visible' | 'hidden' | 'missing', explanation).

        Assertions need the three-way answer: "I could not find that at all, and
        here is what is on the page" is a different — and far more useful —
        message than "it was not visible".
        """
        try:
            locator = await _locator(self.page, target)
        except ResolutionError as exc:
            return "missing", str(exc)
        try:
            await locator.first.wait_for(state="visible", timeout=timeout_ms)
            return "visible", ""
        except Exception:
            return "hidden", "I found it, but it is not visible on the page"

    async def is_visible(self, target: Target, timeout_ms: int = 5_000) -> bool:
        try:
            locator = await _locator(self.page, target)
            await locator.first.wait_for(state="visible", timeout=timeout_ms)
            return True
        except ResolutionError:
            # "not found" is a legitimate answer to "is this visible?"
            return False
        except Exception:
            return False

    async def text_present(self, expected: str, timeout_ms: int = 5_000) -> bool:
        try:
            await self.page.get_by_text(expected).first.wait_for(state="visible", timeout=timeout_ms)
            return True
        except Exception:
            return False

    # --- authentication ---------------------------------------------------
    async def login(
        self, recipe: LoginRecipe, creds: Credentials, *, landing: str | None = None
    ) -> dict[str, Any]:
        """Drive the configured login form. The plan never described these steps
        and never saw either value.

        ``landing`` is where this particular account is known to land; it is
        checked in place of the recipe's ``success_url_contains``, which was
        recorded from whichever account happened to be set up first.
        """
        await self.navigate(recipe.path)
        self._secret_targets.extend([recipe.username_target, recipe.password_target])
        timeout = self.timeout_ms
        # Wait for the field before typing into it. A form rendered by
        # JavaScript is not there the instant the page load event fires, and
        # filling straight away meant waiting out the whole timeout and then
        # reporting it as though the credentials were wrong.
        username = await _locator(self.page, recipe.username_target)
        await username.first.wait_for(state="visible", timeout=timeout)
        await username.first.fill(creds.username.reveal(), timeout=timeout)
        password = await _locator(self.page, recipe.password_target)
        await password.first.wait_for(state="visible", timeout=timeout)
        await password.first.fill(creds.password.reveal(), timeout=timeout)
        for name, target in recipe.extra_targets.items():
            value = creds.extras.get(name)
            if value is None:
                raise RuntimeError(
                    f"the login form for this environment needs a {name!r} value, but "
                    f"identity {creds.identity!r} has no extra_refs entry for {name!r}"
                )
            self._secret_targets.append(target)
            extra = await _locator(self.page, target)
            await extra.first.wait_for(state="visible", timeout=timeout)
            await extra.first.fill(value.reveal(), timeout=timeout)
        submit = await _locator(self.page, recipe.submit_target)
        form_url = self.page.url
        await submit.first.click()

        ok = True
        detail = "submitted"
        expected = landing or recipe.success_url_contains
        if expected:
            try:
                await self.page.wait_for_url(f"**{expected}**", timeout=10_000)
                detail = "redirected to expected URL"
            except Exception:
                ok = False
                detail = f"did not reach a URL containing {expected!r}"
        elif recipe.leaves_sign_in:
            ok, detail = await self._left_sign_in(form_url)
            # Under this rule an error on screen also means failure, even if
            # the URL moved: some forms re-render at a new address to show it.
            if ok and recipe.failure_target is not None and await self.is_visible(
                recipe.failure_target, 1_000
            ):
                ok, detail = False, "login form reported an error"
        if ok and recipe.success_target is not None:
            ok = await self.is_visible(recipe.success_target)
            detail = "success indicator visible" if ok else "success indicator not found"
        if not ok and recipe.failure_target is not None and await self.is_visible(recipe.failure_target, 1_000):
            detail = "login form reported an error"

        if ok:
            self.authenticated_as = creds.identity
        return {
            "authenticated": ok,
            "identity": creds.identity,
            "detail": detail,
            "url": self.page.url,
            "secret_values_exposed": False,
        }

    async def _left_sign_in(self, form_url: str) -> tuple[bool, str]:
        """Wait until the browser is back in the application, off the form.

        With the form on the application, that means a different page. With
        the form on another host (Keycloak, any single sign-on), it means
        coming back to the application's host at all - staying on the
        identity provider is how an expired or temporary password looks.
        """
        from urllib.parse import urlparse

        app_host = urlparse(self.environment.base_url).netloc
        form = urlparse(form_url)

        def back_in_app(url: str) -> bool:
            now = urlparse(url)
            if now.netloc != app_host:
                return False
            if form.netloc != app_host:
                return True
            return now.path.rstrip("/") != form.path.rstrip("/")

        try:
            await self.page.wait_for_url(back_in_app, timeout=max(self.timeout_ms, 15_000))
        except Exception:
            where = urlparse(self.page.url)
            return False, f"still on the sign-in page ({where.netloc}{where.path})"
        return True, "left the sign-in page"

    # --- artifacts (always sanitised) -------------------------------------
    async def screenshot(self, name: str = "screenshot") -> str:
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        # JPEG: a fraction of the size of PNG, so every picture of even a long
        # run fits inside the one report file.
        path = self.artifact_dir / f"{name}-{uuid.uuid4().hex[:8]}.jpg"
        masks = []
        for secret_target in self._secret_targets:
            try:
                masks.append((await _locator(self.page, secret_target)).first)
            except Exception:
                continue  # the field is gone; the type=password mask below still applies
        # Password inputs are masked whether or not we were the one to fill them.
        masks.append(self.page.locator("input[type=password]"))
        shot = {"path": str(path), "full_page": False, "type": "jpeg", "quality": 80}
        try:
            await self.page.screenshot(mask=masks, **shot)
        except Exception:
            # One of the remembered fields could not be found to mask. Never
            # fall back to no mask at all: password fields are still hidden,
            # or no picture is taken.
            try:
                await self.page.screenshot(
                    mask=[self.page.locator("input[type=password]")], **shot
                )
            except Exception as exc:
                raise ExecutionError(
                    "no screenshot was taken: the password fields could not be hidden"
                ) from exc
        return str(path)

    async def _eval(self, script: str, default: Any) -> Any:
        """Page evaluation that never turns a test failure into a crash."""
        try:
            return await self.page.evaluate(script)
        except Exception:
            return default

    async def snapshot(self, max_chars: int = 4_000) -> dict[str, Any]:
        """A scrubbed, bounded view of the page for the model to reason about."""
        try:
            title = await self.page.title()
        except Exception:
            title = ""
        body = await self._eval(
            "() => document.body ? document.body.innerText : ''", ""
        )
        headings = await self._eval(
            "() => Array.from(document.querySelectorAll('h1,h2,h3')).slice(0,20).map(e => e.innerText.trim())",
            [],
        )
        controls = await self._eval(
            """() => Array.from(document.querySelectorAll('a,button,input,select,[role=button]'))
                    .slice(0, 60)
                    .map(e => ({
                        tag: e.tagName.toLowerCase(),
                        type: e.getAttribute('type') || null,
                        name: e.getAttribute('name') || null,
                        testid: e.getAttribute('data-testid') || null,
                        label: (e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').trim().slice(0, 60)
                    }))""",
            [],
        )
        # Values are never read back off the page; only structure and labels.
        return sanitizer.scrub(
            {
                "url": self.page.url,
                "title": title,
                "headings": headings,
                "controls": controls,
                "text": (body or "")[:max_chars],
                "truncated": len(body or "") > max_chars,
            }
        )

    async def close(self) -> None:
        try:
            await self.browser.close()
        except Exception:
            pass
        finally:
            try:
                await self.playwright.stop()
            except Exception:
                pass


_ID = re.compile(r"\b(?:[A-Za-z]{1,10}[-_#]?)?\d[\w-]*\b")


def _first_id(text: str) -> str | None:
    """'Submission ID: 6604ae1c' -> '6604ae1c'; 'Order #A-1042' -> 'A-1042'."""
    for match in _ID.finditer(text or ""):
        token = match.group(0).strip("-_#")
        if token and any(ch.isdigit() for ch in token):
            return token
    return None


def is_browser_missing(exc: BaseException) -> bool:
    """Is this failure 'the browser was never downloaded' rather than a real fault?"""
    text = str(exc)
    return "Executable doesn" in text or "playwright install" in text


_download_started = False


def start_browser_download() -> bool:
    """Fetch the browser in the background, once per process.

    Deliberately unconditional rather than guarded by whether the cache
    directory exists: Playwright pins one build per version, so a directory left
    by a different version — or by an interrupted download — contains no browser
    this code can use, and checking only for the directory means the download is
    skipped forever.
    """
    global _download_started
    if _download_started:
        return False
    _download_started = True
    import subprocess
    import sys

    try:
        subprocess.Popen(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


async def open_session(
    environment: Environment,
    artifact_dir: Path,
    *,
    headless: bool = True,
    browser_name: str = "chromium",
    timeout_ms: int = 30_000,
) -> BrowserSession:
    from playwright.async_api import async_playwright

    if browser_name not in {"chromium", "firefox", "webkit"}:
        raise ExecutionError(f"unsupported browser {browser_name!r}")

    pw = await async_playwright().start()
    browser = None
    try:
        launcher = getattr(pw, browser_name)
        try:
            browser = await launcher.launch(headless=headless)
        except Exception as exc:
            if not is_browser_missing(exc):
                raise
            # Playwright's own message tells the reader to run a terminal
            # command, which is the one thing the people this is built for
            # cannot be asked to do. Start the download and say so plainly.
            started = start_browser_download()
            raise ExecutionError(
                "The test browser is not installed. "
                + (
                    "I have started downloading it — it is about 500 MB and takes "
                    "a few minutes. Run this again once it finishes."
                    if started
                    else "Download it with: playwright install chromium"
                )
            ) from exc
        context = await browser.new_context(ignore_https_errors=not environment.verify_tls)
        await faults.instrument(context)  # only during a strength check
        page = await context.new_page()
    except BaseException:
        # Otherwise a half-built session leaves a browser process running.
        if browser is not None:
            await browser.close()
        await pw.stop()
        raise

    session = BrowserSession(
        session_id=uuid.uuid4().hex[:12],
        environment=environment,
        page=page,
        browser=browser,
        playwright=pw,
        artifact_dir=artifact_dir,
        timeout_ms=timeout_ms,
    )
    session.watch_console()
    return session
