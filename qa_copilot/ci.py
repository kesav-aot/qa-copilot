"""Running tests in a pipeline: `qa-copilot ci`.

What a pipeline needs that a person at a terminal does not:

* **One exit code that means something.** 0 everything passed; 1 a test
  failed; 2 a test could not run at all - it needs approval, it is not a
  valid test, or the setup is broken. "Could not run" is never "passed".
* **JUnit XML**, which GitHub, GitLab, Jenkins and Azure DevOps all display.
* **One HTML report** for the whole run, with the screenshots, to keep as a
  build artifact.
* **Honest retries.** A test that fails and then passes is reported as
  flaky, never quietly as passed.
* **No surprises about secrets.** The values come from the pipeline's secret
  variables (QA_SECRET__...); `qa-copilot ci-secrets` lists the *names*
  needed. Nothing written here contains a value: every result has already
  passed through the engine's sanitiser, and is scrubbed again on the way out.

Approval is not relaxed for pipelines. A test that changes data still needs
a person to approve its exact fingerprint first; without that it is reported
as needing approval and the job does not pass.
"""

from __future__ import annotations

import fnmatch
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import yaml

from qa_copilot.sanitize import sanitizer

PLAIN_SUFFIXES = {".txt", ".md", ".test", ".feature"}
PLAN_SUFFIXES = {".yaml", ".yml", ".json"}

EXIT_PASSED, EXIT_FAILED, EXIT_NOT_RUN = 0, 1, 2


@dataclass
class Item:
    """One test to run, or one that could not even be prepared."""

    source: str
    name: str
    plan: dict[str, Any] | None = None
    problem: str | None = None


@dataclass
class Outcome:
    source: str
    name: str
    status: str  # passed | failed | error | blocked | invalid | flaky
    duration_ms: int = 0
    detail: str = ""
    attempts: int = 1
    report: dict[str, Any] = field(default_factory=dict)
    plan: dict[str, Any] = field(default_factory=dict)


class CIError(RuntimeError):
    """The run cannot start; the message says why, for a person to fix."""


# --- choosing what to run ------------------------------------------------------


def collect(copilot, *, suites: list[str], paths: list[str], environment: str | None) -> list[Item]:
    items: list[Item] = []
    for suite in suites:
        try:
            names = copilot.library.resolve_suite(suite)
        except Exception as exc:  # noqa: BLE001 - reported as a test that cannot run
            items.append(Item(f"suite {suite}", suite, problem=str(exc)))
            continue
        for slug in names:
            try:
                plan = copilot.library.load(slug).model_dump(mode="json", exclude_none=True)
                items.append(Item(f"suite {suite}", plan.get("name") or slug, plan=plan))
            except Exception as exc:  # noqa: BLE001
                items.append(Item(f"suite {suite}", slug, problem=str(exc)))

    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise CIError(f"there is no file or folder called {raw}")
        files = (
            sorted(p for p in path.rglob("*") if p.suffix.lower() in PLAIN_SUFFIXES | PLAN_SUFFIXES)
            if path.is_dir()
            else [path]
        )
        for file in files:
            items.extend(_items_from_file(copilot, file, environment))
    if not items:
        raise CIError("nothing to run: give --suite NAME or a test file or folder")
    return items


def _items_from_file(copilot, file: Path, environment: str | None) -> list[Item]:
    from qa_copilot.plain.compiler import looks_like_plain_english

    source = str(file)
    text = file.read_text(encoding="utf-8")
    if file.suffix.lower() in PLAN_SUFFIXES and not looks_like_plain_english(text):
        try:
            plan = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            return [Item(source, file.stem, problem=f"not valid YAML: {exc}")]
        if not isinstance(plan, dict):
            return [Item(source, file.stem, problem="not a test plan")]
        return [Item(source, str(plan.get("name") or file.stem), plan=plan)]

    compiled = copilot.compile_plain(text, environment, name=file.stem)
    out = []
    for test in compiled.get("tests", []):
        if test.get("plan"):
            out.append(Item(source, test["name"], plan=test["plan"]))
        else:
            problems = "; ".join(
                f"line {p['line']}: {p['problem']}" for p in test.get("problems", [])
            )
            out.append(Item(source, test["name"], problem=f"not understood - {problems}"))
    return out


# --- pointing an environment somewhere else -------------------------------------


def apply_base_urls(config, overrides: list[str]) -> list[str]:
    """``staging=https://pr-12.preview.example.com`` for a preview deploy.

    Accepted only for hosts that settings.yaml allows: the address decides
    where real credentials get typed, and a pipeline variable is too easy a
    thing to set to an attacker's host.
    """
    applied = []
    for override in overrides:
        name, sep, url = override.partition("=")
        name, url = name.strip(), url.strip()
        if not sep or not name or not url:
            raise CIError(f"--base-url wants NAME=URL, got {override!r}")
        if name not in config.environments:
            raise CIError(f"--base-url names {name!r}, which is not a configured environment")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise CIError(f"--base-url {url!r} is not a web address")
        allowed = config.policy.allowed_hosts
        if not any(fnmatch.fnmatch(parsed.hostname.lower(), p.lower()) for p in allowed):
            raise CIError(
                f"{parsed.hostname} is not in policy.allowed_hosts "
                f"({', '.join(allowed) or 'empty'}). Add a pattern such as "
                f"'*.preview.example.com' to config/settings.yaml if it should be."
            )
        env = config.environments[name]
        base = f"{parsed.scheme}://{parsed.netloc}"
        if env.api_base_url in (None, env.base_url):
            env.api_base_url = base
        env.base_url = base
        applied.append(f"{name} -> {base}")
    return applied


# --- running ---------------------------------------------------------------------


async def run(copilot, items: list[Item], *, retries: int = 0, headless: bool = True) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for item in items:
        if item.plan is None:
            outcomes.append(Outcome(item.source, item.name, "invalid", detail=item.problem or ""))
            continue
        attempts, report = 0, {}
        while True:
            attempts += 1
            report = await copilot.run(item.plan, headless=headless, report=False)
            status = report.get("status", "error")
            if status not in ("failed", "error") or attempts > retries:
                break
        if status == "passed" and attempts > 1:
            status = "flaky"
        outcomes.append(
            Outcome(
                item.source,
                item.name,
                status,
                duration_ms=int(report.get("duration_ms") or 0),
                detail=_why(report),
                attempts=attempts,
                report=report,
                plan=item.plan,
            )
        )
    return outcomes


def _why(report: dict[str, Any]) -> str:
    status = report.get("status")
    if status == "blocked":
        policy = report.get("policy") or {}
        violations = policy.get("violations") or report.get("violations") or []
        if violations:
            return "blocked by policy: " + "; ".join(map(str, violations))
        fingerprint = policy.get("fingerprint") or report.get("fingerprint") or ""
        return (
            "this test changes data and has not been approved. A person must run: "
            f"qa-copilot approve {fingerprint}"
        ).strip()
    if status == "invalid":
        return "; ".join(map(str, report.get("errors") or [])) or "not a valid test"
    failure = report.get("failure") or {}
    return str(failure.get("detail") or "")


def exit_code(outcomes: list[Outcome]) -> int:
    statuses = {o.status for o in outcomes}
    if statuses & {"failed", "error"}:
        return EXIT_FAILED
    if statuses & {"blocked", "invalid"}:
        return EXIT_NOT_RUN
    return EXIT_PASSED


def counts(outcomes: list[Outcome]) -> dict[str, int]:
    out: dict[str, int] = {}
    for o in outcomes:
        out[o.status] = out.get(o.status, 0) + 1
    return out


# --- writing it down ----------------------------------------------------------


def write_junit(outcomes: list[Outcome], path: Path, *, report_path: str | None = None) -> None:
    root = ET.Element("testsuites", name="qa-copilot")
    by_source: dict[str, list[Outcome]] = {}
    for o in outcomes:
        by_source.setdefault(o.source, []).append(o)
    total_time = 0.0
    for source, group in by_source.items():
        suite = ET.SubElement(
            root,
            "testsuite",
            name=source,
            tests=str(len(group)),
            failures=str(sum(o.status == "failed" for o in group)),
            errors=str(sum(o.status in ("error", "invalid") for o in group)),
            skipped=str(sum(o.status == "blocked" for o in group)),
            time=f"{sum(o.duration_ms for o in group) / 1000:.3f}",
        )
        for o in group:
            seconds = o.duration_ms / 1000
            total_time += seconds
            case = ET.SubElement(suite, "testcase", name=o.name, classname=source, time=f"{seconds:.3f}")
            detail = sanitizer.scrub(o.detail or "")
            if o.status == "failed":
                ET.SubElement(case, "failure", message=detail[:500]).text = detail
            elif o.status in ("error", "invalid"):
                ET.SubElement(case, "error", message=detail[:500]).text = detail
            elif o.status == "blocked":
                # Not a pass: shown as skipped, and the exit code is 2.
                ET.SubElement(case, "skipped", message=detail[:500])
            notes = []
            if o.status == "flaky":
                notes.append(f"FLAKY: failed, then passed on attempt {o.attempts}")
            if report_path:
                notes.append(f"report: {report_path}")
            if notes:
                ET.SubElement(case, "system-out").text = "\n".join(notes)
    root.set("tests", str(len(outcomes)))
    root.set("failures", str(sum(o.status == "failed" for o in outcomes)))
    root.set("time", f"{total_time:.3f}")
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


_ICON = {
    "passed": "✅", "flaky": "⚠️", "failed": "❌", "error": "❌",
    "blocked": "⛔", "invalid": "⛔",
}


def markdown_summary(outcomes: list[Outcome], *, report_path: str | None = None) -> str:
    c = counts(outcomes)
    head = ", ".join(f"{n} {s}" for s, n in sorted(c.items()))
    lines = [f"### QA Copilot: {head}", "", "| | Test | Took | Detail |", "|---|---|---|---|"]
    for o in outcomes:
        detail = sanitizer.scrub(o.detail or "").replace("|", "\\|").replace("\n", " ")[:180]
        if o.status == "flaky":
            detail = f"flaky - passed on attempt {o.attempts}"
        lines.append(
            f"| {_ICON.get(o.status, '?')} {o.status} | {o.name} | "
            f"{o.duration_ms / 1000:.1f}s | {detail} |"
        )
    if report_path:
        lines += ["", f"Report with screenshots: `{report_path}` (in the build artifacts)."]
    return "\n".join(lines) + "\n"


def render_text(outcomes: list[Outcome]) -> str:
    width = max([len(o.name) for o in outcomes] + [20])
    lines = []
    for o in outcomes:
        lines.append(f"{o.status.upper():8} {o.name:<{width}}  {o.duration_ms / 1000:6.1f}s")
        if o.status not in ("passed",):
            detail = o.detail if o.status != "flaky" else f"passed on attempt {o.attempts}"
            for line in sanitizer.scrub(detail or "").splitlines()[:6]:
                lines.append(f"         {line}")
    c = counts(outcomes)
    lines.append("")
    lines.append("  " + ", ".join(f"{n} {s}" for s, n in sorted(c.items())))
    return "\n".join(lines)


def html_report(copilot, outcomes: list[Outcome], title: str) -> dict[str, Any] | None:
    tests = [
        {"name": o.name, "plan": o.plan, "report": o.report}
        for o in outcomes
        if o.report
    ]
    holder: dict[str, Any] = {}
    copilot._attach_report(holder, title=title, kind="suite", tests=tests)
    return holder.get("html_report")


# --- what the pipeline must provide -------------------------------------------


def secret_names(copilot, items: list[Item]) -> list[dict[str, Any]]:
    """The secret variable *names* the selected tests may need. Never values.

    Every account usable in an environment the tests touch: a test that asks
    for "someone who can review tasks" is resolved at run time, so naming
    only the accounts written into the tests would miss those.
    """
    from qa_copilot.dsl.schema import TestPlan
    from qa_copilot.secrets.env import ref_to_env_var

    environments: set[str] = set()
    for item in items:
        if item.plan:
            try:
                environments.update(TestPlan.model_validate(item.plan).environments())
            except Exception:  # noqa: BLE001
                environments.add(str(item.plan.get("environment")))
    env_provider = copilot.config.secrets.provider == "env"
    out = []
    for alias, identity in sorted(copilot.config.identities.items()):
        if not any(identity.available_in(e) for e in environments):
            continue
        refs = [identity.username_ref, identity.password_ref, *identity.extra_refs.values()]
        if identity.api_token_ref:
            refs.append(identity.api_token_ref)
        for ref in [r for r in refs if r]:
            name = ref_to_env_var(ref) if env_provider else ref
            out.append({"account": alias, "variable": name, "set": bool(os.environ.get(name))})
    return out


async def main(copilot, args) -> int:
    """The whole command; returns the exit code. Prints nothing secret."""
    # A pipeline has no browser to open a report in.
    os.environ["QA_COPILOT_OPEN_REPORTS"] = "0"
    started = time.monotonic()
    try:
        applied = apply_base_urls(copilot.config, args.base_url or [])
        items = collect(
            copilot, suites=args.suite or [], paths=args.tests or [], environment=args.environment
        )
    except CIError as exc:
        print(f"qa-copilot ci: {exc}")
        return EXIT_NOT_RUN
    for line in applied:
        print(f"  using {line}")

    outcomes = await run(copilot, items, retries=args.retries, headless=not args.headed)
    took = time.monotonic() - started

    report = html_report(copilot, outcomes, args.title or "Pipeline test run")
    report_path = None
    if report and report.get("path"):
        report_path = report["path"]
        if args.report_dir:
            target = Path(args.report_dir)
            target.mkdir(parents=True, exist_ok=True)
            copied = target / Path(report_path).name
            copied.write_bytes(Path(report_path).read_bytes())
            report_path = str(copied)

    print(sanitizer.scrub(render_text(outcomes)))
    print(f"  in {took:.0f}s")
    if report_path:
        print(f"  report: {report_path}")
    if args.junit:
        write_junit(outcomes, Path(args.junit), report_path=report_path)
        print(f"  junit:  {args.junit}")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(sanitizer.scrub(markdown_summary(outcomes, report_path=report_path)))

    code = exit_code(outcomes)
    if code == EXIT_PASSED and args.fail_on_flaky and any(o.status == "flaky" for o in outcomes):
        code = EXIT_FAILED
    return code
