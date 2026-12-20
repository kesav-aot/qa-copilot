"""Plan runner — walks a validated, policy-cleared TestPlan.

Returns a report that is sanitised at the boundary. A step failure stops the run
(fail-fast) and the report carries a screenshot of the failure state.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from qa_copilot.audit.log import AuditLog
from qa_copilot.config import Config
from qa_copilot.dsl.schema import TestPlan
from qa_copilot.executor.api import ApiExecutor
from qa_copilot.executor.browser import BrowserSession, ExecutionError, open_session
from qa_copilot.executor.resolver import ResolutionError
from qa_copilot.identity.broker import IdentityBroker
from qa_copilot.sanitize import sanitizer

def safe_dirname(name: str) -> str:
    """Plan names come from a model; they must not steer where files are written."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return (cleaned or "plan")[:60]


_last_run_id = ""
_run_id_lock = threading.Lock()


def new_run_id() -> str:
    """Sortable, and safe to use as a folder name.

    The suffix used to be random, so two runs started in the same second
    sorted in a coin-flip order and "most recent first" was wrong half the
    time. It is now the microsecond in hex - same shape, so reports already
    on disk still list - and never repeats or goes backwards in one process.
    """
    global _last_run_id
    with _run_id_lock:
        now = datetime.now()
        candidate = f"{now:%Y%m%d-%H%M%S}-{now.microsecond:06x}"
        if candidate <= _last_run_id:
            stem, suffix = _last_run_id.rsplit("-", 1)
            candidate = f"{stem}-{int(suffix, 16) + 1:06x}"
        _last_run_id = candidate
        return candidate


# Steps worth a picture when only the important moments are kept.
_KEY_ACTIONS = {"authenticate", "switch_actor", "navigate", "drag", "assert", "switch_window"}
# Steps that never get an automatic picture: one already is a picture, one does
# not touch the page, and one changes nothing to look at.
_NO_AUTO_SHOT = {"screenshot", "api_request", "pause", "use_environment", "remember"}


_UI_ACTIONS = {
    "authenticate", "navigate", "click", "double_click", "drag", "fill", "fill_secret",
    "select", "wait_for", "switch_window", "switch_actor", "screenshot", "remember",
}


class PlanRunner:
    def __init__(
        self,
        config: Config,
        broker: IdentityBroker,
        api: ApiExecutor,
        audit: AuditLog,
    ) -> None:
        self.config = config
        self.broker = broker
        self.api = api
        self.audit = audit

    def _needs_browser(self, plan: TestPlan) -> bool:
        if any(s.action in _UI_ACTIONS for s in plan.steps):
            return True
        return any(
            s.action == "assert" and s.kind in {"visible", "not_visible", "text", "url_contains"}
            for s in plan.steps
        )

    def _wants_shot(self, step: Any) -> bool:
        """Should this step get a picture nobody asked for?"""
        mode = self.config.evidence.screenshots
        if mode == "failures_only" or step.action in _NO_AUTO_SHOT:
            return False
        if step.action == "assert" and step.kind == "status":
            return False  # about the last API call, not about the page
        return mode == "every_step" or step.action in _KEY_ACTIONS

    async def run(
        self, plan: TestPlan, *, headless: bool = True, run_id: str | None = None
    ) -> dict[str, Any]:
        env = self.config.environment(plan.environment)
        run_id = run_id or new_run_id()
        # One folder per run. Without it every run of a test adds to the same
        # pile, and nobody can tell which pictures belong to which result.
        artifact_dir = self.config.artifacts_path / safe_dirname(plan.name) / run_id
        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        session: BrowserSession | None = None
        results: list[dict[str, Any]] = []
        artifacts: list[str] = []
        status = "passed"
        failure: dict[str, Any] | None = None
        self._last_api_status: int | None = None
        # Which application relative steps run against; a plan may move
        # between applications with use_environment.
        self._env_name = plan.environment
        self._apps_used = {plan.environment}
        # Values read off the page by 'remember', used later as {name}.
        self._values: dict[str, str] = {}
        started = time.perf_counter()

        self.audit.write(
            "plan.start", plan=plan.name, environment=plan.environment, steps=len(plan.steps)
        )

        try:
            if self._needs_browser(plan):
                try:
                    session = await open_session(
                        env, artifact_dir, headless=headless,
                        timeout_ms=self.config.timeout_ms,
                    )
                except Exception as exc:  # noqa: BLE001 - reported as a run error
                    self.audit.write("plan.error", plan=plan.name, detail=str(exc))
                    return sanitizer.scrub(
                        {
                            "plan": plan.name,
                            "environment": plan.environment,
                            "run_id": run_id,
                            "started_at": started_at,
                            "status": "error",
                            "steps_run": 0,
                            "steps_total": len(plan.steps),
                            "steps": [],
                            "artifacts": [],
                            "failure": {
                                "step_index": None,
                                "action": "open_browser",
                                # A message we wrote already reads as an
                                # instruction; wrapping it in a class name and a
                                # second suggestion buries that.
                                "detail": (
                                    str(exc)
                                    if isinstance(exc, ExecutionError)
                                    else (
                                        f"could not start the browser: "
                                        f"{type(exc).__name__}: {exc}. "
                                        "Run `qa-copilot doctor`."
                                    )
                                ),
                            },
                            "secret_values_exposed": False,
                        }
                    )

            for index, step in enumerate(plan.steps):
                t0 = time.perf_counter()
                entry: dict[str, Any] = {"index": index, "action": step.action, "status": "passed"}
                try:
                    step = self._with_values(step)
                    detail, api_status = await self._run_step(
                        step, session, plan, artifacts, artifact_dir
                    )
                    if api_status is not None:
                        self._last_api_status = api_status
                    entry["detail"] = detail
                    if session is not None:
                        answered = session.take_dialogs()
                        if answered:
                            entry["dialogs_accepted"] = answered
                            entry["detail"] = (
                                f"{detail} — the page asked "
                                + "; ".join(repr(a) for a in answered)
                                + " and I accepted"
                            )
                    if step.action == "screenshot" and artifacts:
                        entry["screenshot"] = artifacts[-1]
                except AssertionError as exc:
                    entry.update(status="failed", detail=str(exc))
                    status = "failed"
                except ResolutionError as exc:
                    # Already written for a person to read. Do not decorate it.
                    entry.update(status="failed", detail=str(exc), kind="element_not_resolved")
                    status = "failed"
                except Exception as exc:  # noqa: BLE001 - reported, not swallowed
                    entry.update(
                        status="error",
                        detail=f"{type(exc).__name__}: {exc}",
                        trace=traceback.format_exc(limit=3),
                    )
                    status = "error"
                if session is not None and session.authenticated_as:
                    entry["actor"] = session.authenticated_as
                entry["app"] = self._env_name
                entry["duration_ms"] = round((time.perf_counter() - t0) * 1000)
                if (
                    entry["status"] == "passed"
                    and session is not None
                    and self._wants_shot(step)
                ):
                    # Evidence is a bonus. A picture that cannot be taken must
                    # never turn a passing step into a failing one.
                    try:
                        entry["screenshot"] = await session.screenshot(
                            f"step{index + 1:02d}-{step.action}"
                        )
                    except Exception:
                        pass
                results.append(entry)

                if entry["status"] != "passed":
                    failure = {
                        "step_index": index,
                        "action": step.action,
                        "detail": entry["detail"],
                        "step": step.model_dump(mode="json", exclude_none=True),
                    }
                    if session is not None:
                        try:
                            shot = await session.screenshot(f"failure-step{index}")
                            artifacts.append(shot)
                            failure["screenshot"] = shot
                            entry["screenshot"] = shot
                            failure["page"] = await session.snapshot(max_chars=1_500)
                            # A step that "worked" but changed nothing is often a
                            # JavaScript error the page swallowed.
                            console = session.console_errors()
                            if console:
                                failure["console_errors"] = console
                        except Exception:
                            pass
                    break
        finally:
            if session is not None:
                await session.close()

        report = {
            "plan": plan.name,
            "environment": plan.environment,
            "run_id": run_id,
            "started_at": started_at,
            "base_url": env.base_url,
            "risk": str(plan.risk),
            "status": status,
            "steps_run": len(results),
            "steps_total": len(plan.steps),
            "duration_ms": round((time.perf_counter() - started) * 1000),
            "steps": results,
            "artifacts": artifacts,
            "failure": failure,
            "secret_values_exposed": False,
        }
        self.audit.write("plan.finish", plan=plan.name, status=status, steps_run=len(results))
        return sanitizer.scrub(report)

    def _with_values(self, step: Any) -> Any:
        """Put remembered values in place of {name}, just before the step runs.

        Done at run time, not compile time: the value does not exist until an
        earlier step has read it off the page. A {name} nothing remembered is
        left as written, so literal braces in a test still work.
        """
        if not self._values:
            return step
        data = step.model_dump(mode="json", exclude_none=True)

        def fill(value: Any) -> Any:
            if isinstance(value, str):
                return re.sub(
                    r"\{([A-Za-z][A-Za-z0-9_]*)\}",
                    lambda m: self._values.get(m.group(1), m.group(0)),
                    value,
                )
            if isinstance(value, dict):
                return {k: fill(v) for k, v in value.items()}
            if isinstance(value, list):
                return [fill(v) for v in value]
            return value

        filled = fill(data)
        return step if filled == data else type(step).model_validate(filled)

    def _signed_in_actor(self, step: Any, session: BrowserSession | None) -> str:
        """The person a switch_actor step names, who must have signed in already."""
        signed_in = session.actors() if session is not None else []
        if step.identity:
            if step.identity in signed_in:
                return step.identity
            wanted = step.identity
        else:
            holders = [
                alias
                for alias in signed_in
                if step.capability in self.config.identity(alias).capabilities
            ]
            if holders:
                return holders[0]
            wanted = f"someone who can {step.capability.replace('_', ' ')}"
        who = ", ".join(signed_in) or "nobody yet"
        raise ExecutionError(
            f"cannot switch to {wanted}: they have not signed in in this test. "
            f"Signed in so far: {who}. Write 'Log in as ...' for them first."
        )

    async def _run_step(
        self,
        step: Any,
        session: BrowserSession | None,
        plan: TestPlan,
        artifacts: list[str],
        artifact_dir: Path,
    ) -> tuple[str, int | None]:
        action = step.action

        if action in _UI_ACTIONS and session is None:
            raise ExecutionError(f"step {action!r} requires a browser session")

        if action == "switch_actor":
            alias = self._signed_in_actor(step, session)
            await session.become(alias)  # type: ignore[union-attr]
            self.audit.write("actor.switch", identity=alias)
            return f"now acting as {alias}, who is still signed in", None

        if action == "authenticate":
            identity = self.broker.resolve(
                identity=step.identity, capability=step.capability, environment=self._env_name
            )
            # Someone else already signed in gets their own browser context;
            # someone signed in earlier is switched back to, not signed in twice.
            state = await session.become(identity.alias)  # type: ignore[union-attr]
            if state == "switched":
                self.audit.write("actor.switch", identity=identity.alias)
                return f"back to {identity.alias}, who is still signed in", None
            env = self.config.environment(self._env_name)
            if env.login is None:
                raise ExecutionError(
                    f"environment {self._env_name!r} has no login recipe configured"
                )
            creds = self.broker.credentials(identity)
            self.audit.write(
                "auth.attempt", identity=identity.alias, environment=self._env_name
            )
            result = await session.login(  # type: ignore[union-attr]
                env.login, creds, landing=identity.landing_paths.get(self._env_name)
            )
            self.audit.write(
                "auth.result", identity=identity.alias, authenticated=result["authenticated"]
            )
            if not result["authenticated"]:
                raise AssertionError(
                    f"authentication as {identity.alias} failed: {result['detail']}"
                )
            return f"authenticated as {identity.alias} ({result['detail']})", None

        if action == "navigate":
            url = await session.navigate(step.path)  # type: ignore[union-attr]
            return f"at {url}", None

        if action == "click":
            popup_url = await session.click(step.target)  # type: ignore[union-attr]
            if popup_url:
                # Say so loudly: every later step now runs against the new window.
                return (
                    f"clicked {step.target.summary()} — it opened a window, "
                    f"now working in {popup_url}"
                ), None
            return f"clicked {step.target.summary()}", None

        if action == "double_click":
            popup_url = await session.double_click(step.target)  # type: ignore[union-attr]
            if popup_url:
                return (
                    f"double-clicked {step.target.summary()} — it opened a window, "
                    f"now working in {popup_url}"
                ), None
            return f"double-clicked {step.target.summary()}", None

        if action == "drag":
            where = await session.drag(  # type: ignore[union-attr]
                step.target, step.to, step.offset_x, step.offset_y
            )
            return f"dragged {step.target.summary()} onto {step.to.summary()} ({where})", None

        if action == "fill":
            await session.fill(step.target, step.value)  # type: ignore[union-attr]
            return f"filled {step.target.summary()}", None

        if action == "fill_secret":
            secret = self.broker.resolve_secret(step.secret_ref)
            await session.fill_secret(step.target, secret)  # type: ignore[union-attr]
            self.audit.write("secret.injected", ref=step.secret_ref, target=step.target.summary())
            return f"filled {step.target.summary()} from {step.secret_ref} (value not exposed)", None

        if action == "select":
            await session.select(step.target, step.option)  # type: ignore[union-attr]
            return f"selected {step.option!r}", None

        if action == "wait_for":
            t0 = time.monotonic()
            reloads = await session.wait_for(  # type: ignore[union-attr]
                step.target, step.url_contains, step.timeout_ms, step.reload_every_s
            )
            if step.reload_every_s:
                # How long it took is the useful number: it is how slow the
                # integration between the two applications is today.
                took = round(time.monotonic() - t0)
                return f"appeared after {took}s and {reloads} refresh(es)", None
            return "wait satisfied", None

        if action == "use_environment":
            env = self.config.environment(step.environment)
            if session is not None:
                session.use_environment(env)
            self._env_name = step.environment
            self._apps_used.add(step.environment)
            self.audit.write("environment.use", environment=step.environment)
            return f"now working in {step.environment} ({env.base_url})", None

        if action == "remember":
            if session is None:
                raise ExecutionError("remember needs a browser session")
            value = await session.read_value(step.source, step.target)
            self._values[step.name] = value
            return f"remembered {step.name} = {value!r}", None

        if action == "switch_window":
            if step.to == "previous":
                url = await session.back_to_opener()  # type: ignore[union-attr]
                if url is None:
                    return None, "there is no earlier window to go back to"
                return f"back in the earlier window ({url})", None
            url = await session.switch_to_new_window(step.timeout_ms)  # type: ignore[union-attr]
            if url is None:
                return None, (
                    "no new window or tab opened. If the click was meant to open "
                    "one, it did not; if the page changed in place, this step is "
                    "not needed."
                )
            return f"now working in the new window ({url})", None

        if action == "pause":
            await asyncio.sleep(step.seconds)
            return f"waited {step.seconds}s", None

        if action == "screenshot":
            path = await session.screenshot(step.name)  # type: ignore[union-attr]
            artifacts.append(path)
            return f"captured {path}", None

        if action == "api_request":
            identity_alias = step.identity
            if step.capability and not identity_alias:
                identity_alias = self.broker.resolve(
                    identity=None, capability=step.capability, environment=self._env_name
                ).alias
            resp = await self.api.request(
                environment=self._env_name,
                method=step.method,
                path=step.path,
                identity=identity_alias,
                json_body=step.json_body,
            )
            self.audit.write(
                "api.request",
                identity=identity_alias,
                method=step.method,
                path=step.path,
                status=resp["status"],
            )
            if step.expect_status is not None and resp["status"] != step.expect_status:
                raise AssertionError(
                    f"{step.method} {step.path} returned {resp['status']}, "
                    f"expected {step.expect_status}"
                )
            return f"{step.method} {step.path} -> {resp['status']}", resp["status"]

        if action == "assert":
            return await self._run_assert(step, session), None

        raise ExecutionError(f"unsupported action {action!r}")

    async def _run_assert(self, step: Any, session: BrowserSession | None) -> str:
        kind = step.kind
        if kind in {"visible", "not_visible"}:
            if session is None:
                raise ExecutionError("visibility assertions require a browser session")
            state, detail = await session.visibility(step.target)

            if kind == "visible":
                if state == "visible":
                    return f"{step.target.summary()} is visible"
                # Carry the resolver's explanation through — it names what *is*
                # on the page, which is what the reader needs next.
                raise AssertionError(
                    f"I expected to see {step.target.summary()}.\n{detail}"
                )

            if state == "visible":
                raise AssertionError(
                    f"{step.target.summary()} should not be on the page, but it is"
                )
            return (
                f"{step.target.summary()} is absent"
                if state == "missing"
                else f"{step.target.summary()} is present but hidden"
            )

        if kind == "text":
            if session is None:
                raise ExecutionError("text assertions require a browser session")
            if not await session.text_present(str(step.expected)):
                raise AssertionError(f"text {step.expected!r} not found on {session.url()}")
            return f"text {step.expected!r} present"

        if kind == "url_contains":
            if session is None:
                raise ExecutionError("url assertions require a browser session")
            if str(step.expected) not in session.url():
                raise AssertionError(
                    f"URL {session.url()!r} does not contain {step.expected!r}"
                )
            return f"url contains {step.expected!r}"

        if kind == "status":
            actual = getattr(self, "_last_api_status", None)
            if actual is None:
                raise AssertionError("no api_request has run yet, nothing to assert status on")
            if actual != int(step.expected):
                raise AssertionError(f"last API status was {actual}, expected {step.expected}")
            return f"last API status is {step.expected}"

        raise ExecutionError(f"unsupported assertion kind {kind!r}")
