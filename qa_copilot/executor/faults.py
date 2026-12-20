"""Break the application from the outside, to see whether a test notices.

Mutation testing usually changes an application's source code. That needs the
source, and a tool for its language. This works on any web application
instead, whatever it is written in, by breaking it where the browser meets it:
one of the data requests the page makes (fetch / XHR) is answered by us, with
a server error or an empty answer, instead of by the application. If the test
still passes, nothing it checks depends on that data.

Nothing here is active in a normal run. A strength check turns it on for its
own runs only, through the two context variables below:

* ``recording()`` notes which data requests the pages make.
* ``injecting(fault)`` answers one of them for the application.

A faulted request is answered in the browser and never reaches the
application, so breaking a request can never change data on the server.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

# Requests a page makes for data, as opposed to the page, its scripts or images.
DATA_REQUESTS = {"fetch", "xhr"}

# Breaking a sign-in request only proves the sign-in breaks, which every test
# that signs in shows already. Static files are not data.
_NOT_WORTH_BREAKING = re.compile(
    r"(?i)(log-?in|sign-?in|logout|sign-?out|oauth|openid|/token\b|/auth/|session|"
    r"\.(js|mjs|css|map|png|jpe?g|gif|svg|ico|woff2?|ttf)$|"
    r"analytics|telemetry|/collect\b|sentry|hotjar|/beacon)"
)


@dataclass(frozen=True)
class Endpoint:
    method: str
    host: str
    path: str
    shape: str = ""  # "[" or "{" when the answer was JSON of that kind

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.method, self.host, self.path)

    def says(self) -> str:
        return f"{self.method} {self.path}"


@dataclass(frozen=True)
class Fault:
    endpoint: Endpoint
    kind: str  # "error" | "empty"

    def answer(self) -> dict[str, Any]:
        if self.kind == "error":
            return {
                "status": 500,
                "content_type": "application/json",
                "body": json.dumps({"error": "broken on purpose by a QA Copilot strength check"}),
            }
        return {
            "status": 200,
            "content_type": "application/json",
            "body": "[]" if self.endpoint.shape == "[" else "{}",
        }

    def says(self) -> str:
        if self.kind == "error":
            return f"{self.endpoint.says()} answered with a server error"
        return f"{self.endpoint.says()} answered with no data"


@dataclass
class Injection:
    fault: Fault
    hits: int = 0


@dataclass
class Recording:
    endpoints: list[Endpoint] = field(default_factory=list)

    def note(self, endpoint: Endpoint) -> None:
        if all(e.key != endpoint.key for e in self.endpoints):
            self.endpoints.append(endpoint)

    def worth_breaking(self, hosts: set[str]) -> list[Endpoint]:
        """The application's own data requests, in the order the test met them."""
        return [
            e
            for e in self.endpoints
            if e.host in hosts and not _NOT_WORTH_BREAKING.search(e.path)
        ]


_RECORDING: contextvars.ContextVar[Recording | None] = contextvars.ContextVar(
    "qa_copilot_recording", default=None
)
_INJECTION: contextvars.ContextVar[Injection | None] = contextvars.ContextVar(
    "qa_copilot_injection", default=None
)


@contextlib.contextmanager
def recording() -> Iterator[Recording]:
    rec = Recording()
    token = _RECORDING.set(rec)
    try:
        yield rec
    finally:
        _RECORDING.reset(token)


@contextlib.contextmanager
def injecting(fault: Fault) -> Iterator[Injection]:
    injection = Injection(fault)
    token = _INJECTION.set(injection)
    try:
        yield injection
    finally:
        _INJECTION.reset(token)


def _endpoint(request: Any, shape: str = "") -> Endpoint:
    parts = urlsplit(request.url)
    return Endpoint(request.method.upper(), (parts.hostname or "").lower(), parts.path or "/", shape)


async def instrument(context: Any) -> None:
    """Attach whatever the current strength run asked for to a new browser
    context. Does nothing at all in a normal run."""
    rec = _RECORDING.get()
    injection = _INJECTION.get()
    if rec is None and injection is None:
        return

    async def handle(route: Any) -> None:
        request = route.request
        if request.resource_type not in DATA_REQUESTS:
            await route.fallback()
            return
        if injection is not None:
            here = _endpoint(request)
            if here.key == injection.fault.endpoint.key:
                injection.hits += 1
                await route.fulfill(**injection.fault.answer())
                return
            await route.fallback()
            return
        # Recording: let it through, and note what kind of answer came back.
        try:
            response = await route.fetch()
            body = await response.body()
        except Exception:  # noqa: BLE001 - the page will see the failure itself
            await route.fallback()
            return
        first = body.lstrip()[:1].decode("latin-1") if body else ""
        assert rec is not None
        rec.note(_endpoint(request, first if first in "[{" and first else ""))
        await route.fulfill(response=response, body=body)

    await context.route("**/*", handle)
