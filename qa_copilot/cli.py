"""qa-copilot CLI — the human half of the loop.

Approval lives here and only here. The MCP server exposes no tool that can
approve a plan, so a model cannot clear its own gate.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import contextlib
import json
import sys
from pathlib import Path

import yaml

from qa_copilot.dsl.schema import json_schema
from qa_copilot.engine import QACopilot
from qa_copilot.plain import render_phrasebook
from qa_copilot.policy.engine import fingerprint
from qa_copilot.report import render_report, render_suite, render_understanding


def _load_plan(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".yaml", ".yml"}:
        return yaml.safe_load(text)
    return json.loads(text)


def _copilot(args) -> QACopilot:
    return QACopilot.load(Path(args.config), Path(args.state))


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_environments(args) -> int:
    _print(_copilot(args).list_environments())
    return 0


def cmd_identities(args) -> int:
    _print(_copilot(args).list_identities(args.environment))
    return 0


def cmd_roles(args) -> int:
    """List the roles, or define one with no secret for each tester to complete."""
    from qa_copilot.setup.accounts import define_role

    if args.action == "add":
        if not args.name or not args.environment:
            print("usage: qa-copilot roles add NAME --environment APP --can a,b", file=sys.stderr)
            return 2
        result = define_role(
            Path(args.config), args.environment, args.name, args.can or "browse", args.description
        )
        print(result["detail"], file=sys.stdout if result["state"] == "done" else sys.stderr)
        return 0 if result["state"] == "done" else 1
    _print(_copilot(args).list_identities(args.environment))
    return 0


def cmd_ci(args) -> int:
    """Run tests the way a pipeline needs: exit code, JUnit, one report."""
    from qa_copilot import ci

    return asyncio.run(ci.main(_copilot(args), args))


def cmd_ci_secrets(args) -> int:
    """The secret variable names a pipeline must provide. Names, never values."""
    from qa_copilot import ci

    copilot = _copilot(args)
    try:
        items = ci.collect(
            copilot, suites=args.suite or [], paths=args.tests or [], environment=args.environment
        )
    except ci.CIError as exc:
        print(f"qa-copilot ci-secrets: {exc}", file=sys.stderr)
        return 2
    needed = ci.secret_names(copilot, items)
    if args.json:
        _print(needed)
        return 0
    if not needed:
        print("These tests need no secrets.")
        return 0
    print("Add these as secret variables in your pipeline (names only - the values")
    print("are the test accounts' credentials):\n")
    for row in needed:
        mark = "set    " if row["set"] else "MISSING"
        print(f"  {mark}  {row['variable']:48}  ({row['account']})")
    return 0 if all(r["set"] for r in needed) else 1


def cmd_strength(args) -> int:
    """Would these tests notice if something broke? Break things and see.

    Takes files, folders and suites, like ``ci``. Exit code 1 when any test
    missed a break, 2 when a test could not even be prepared."""
    from qa_copilot import ci

    copilot = _copilot(args)
    try:
        items = ci.collect(
            copilot, suites=args.suite or [], paths=args.tests or [], environment=args.environment
        )
    except ci.CIError as exc:
        print(f"qa-copilot strength: {exc}", file=sys.stderr)
        return 2
    results: list[dict] = []
    texts: list[str] = []
    unprepared = False
    for item in items:
        if item.plan is None:
            unprepared = True
            texts.append(f"{item.name}\n  not measured: {item.problem}\n")
            continue
        result = asyncio.run(
            copilot.check_strength(
                plan=item.plan, max_changes=args.max,
                break_app=not args.test_only, max_app_breaks=args.max_app,
            )
        )
        results.extend(result.get("tests") or [])
        texts.append(result.get("text", ""))
    if args.json:
        _print({"tests": results})
    else:
        print("\n".join(t.rstrip() + "\n" for t in texts if t).rstrip())
    missed = any(c["result"] == "missed" for t in results for c in t["changes"])
    # A test that fails or is not valid could not be measured at all: that is
    # not a pass. One that needs approval is skipped on purpose.
    unprepared = unprepared or any(
        t.get("not_measured_because") in ("failing", "invalid") for t in results
    )
    return 1 if missed else (2 if unprepared else 0)


def cmd_schema(args) -> int:
    _print(json_schema())
    return 0


def cmd_validate(args) -> int:
    result = _copilot(args).validate(_load_plan(Path(args.plan)))
    _print(result)
    return 0 if result.get("valid") and result.get("policy", {}).get("allowed") else 1


def _read(path: Path) -> str:
    if not path.is_file():
        print(f"There is no file called {path}", file=sys.stderr)
        raise SystemExit(2)
    return path.read_text(encoding="utf-8")


def _show_report(result: dict, args, announce: bool = True) -> None:
    """Say where the HTML report is, and open it if asked."""
    info = result.get("html_report") or {}
    if not info.get("path"):
        if info.get("error"):
            print(info["error"], file=sys.stderr)
        return
    if announce:
        print(f"  Full report, with a screenshot of every step: {info['path']}\n")
    if getattr(args, "open", False):
        import webbrowser

        webbrowser.open(info["link"])


def cmd_run(args) -> int:
    """Run a test. Takes plain English or a DSL plan — it works out which."""
    copilot = _copilot(args)
    path = Path(args.plan)
    text = _read(path)

    if not copilot.is_plain_english(text):
        plan = _load_plan(path)
        report = asyncio.run(copilot.run(plan, headless=not args.headed))
        if args.json:
            _print(report)
        else:
            print(render_report(report, plan))
        _show_report(report, args, announce=False)  # render_report already said where
        return 0 if report.get("status") == "passed" else 1

    result = asyncio.run(
        copilot.run_plain(
            text,
            args.environment,
            headless=not args.headed,
            name=path.stem.replace("-", " ").replace("_", " "),
        )
    )
    if args.json:
        _print(result)
        _show_report(result, args, announce=False)
        return 0 if result.get("overall") == "passed" else 1

    if not result["understood"]:
        print("I could not understand parts of this test, so I did not run it.\n")
        print(render_understanding(result["compiled"]))
        print("Run `qa-copilot words` to see every phrase I know.")
        return 2

    for entry in result["results"]:
        print(render_report(entry["report"], entry["plan"]))
    if len(result["results"]) > 1:
        print(render_suite(
            {
                "plans_run": len(result["results"]),
                "counts": result["counts"],
                "results": [
                    {
                        "plan": e["name"],
                        "status": e["report"].get("status"),
                        "duration_ms": e["report"].get("duration_ms"),
                        "failure": (e["report"].get("failure") or {}).get("detail"),
                        "reason": e["report"].get("reason"),
                    }
                    for e in result["results"]
                ],
            }
        ))
    _show_report(result, args)
    return 0 if result["overall"] == "passed" else 1


def cmd_check(args) -> int:
    """Show what QA Copilot understood, without running anything."""
    copilot = _copilot(args)
    path = Path(args.plan)
    text = _read(path)

    if not copilot.is_plain_english(text):
        result = copilot.validate(_load_plan(path))
        _print(result)
        return 0 if result.get("valid") and result.get("policy", {}).get("allowed") else 1

    compiled = copilot.compile_plain(
        text, args.environment, name=path.stem.replace("-", " ").replace("_", " ")
    )
    if args.json:
        _print(compiled)
    else:
        print(render_understanding(compiled))
        for test in compiled["tests"]:
            for note in test.get("notes", []):
                print(f"  ! {note}")
            for warning in test.get("warnings", []):
                print(f"  ! {warning}")
    return 0 if compiled["understood"] else 1


def cmd_init(args) -> int:
    """Point QA Copilot at an application, without writing any YAML."""
    from qa_copilot.setup.wizard import run_wizard

    return asyncio.run(
        run_wizard(
            config_dir=Path(args.config),
            url=args.url,
            environment=args.environment,
            login_path=args.login_path,
            headless=not args.headed,
        )
    )


def _desktop_config_path() -> Path:
    """Where Claude Desktop keeps its MCP settings, per platform."""
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform.startswith("win"):
        import os

        return Path(os.environ.get("APPDATA", "")) / "Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def _antigravity_config_path() -> Path:
    """Where Antigravity keeps its global MCP settings.

    There is also a per-project ``.agents/mcp_config.json``; this is the one
    that applies wherever you open the editor.
    """
    return Path.home() / ".gemini/config/mcp_config.json"


def _install_into(
    path: Path,
    server: dict,
    force: bool,
    *,
    host: str,
    missing: str,
    after: list[str],
    create_parent: bool = False,
) -> int:
    """Merge our entry into a host's MCP config, keeping everything else.

    Shared by every host we can install into, so a fix to the backup or the
    corrupt-file handling cannot apply to one and not the others.
    """
    from datetime import datetime

    if not path.parent.is_dir():
        if create_parent and path.parent.parent.is_dir():
            path.parent.mkdir(parents=True, exist_ok=True)
        else:
            print(
                f"{host}'s settings folder is not there:\n  {path.parent}\n{missing}",
                file=sys.stderr,
            )
            return 2

    existing: dict = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as exc:
            print(
                f"{path} is not valid JSON ({exc}). Fix or move it, then try again.",
                file=sys.stderr,
            )
            return 2

    servers = existing.setdefault("mcpServers", {})
    if "qa-copilot" in servers and not force:
        print(
            f"{host} already has a qa-copilot server configured.\n"
            "Re-run with --force to replace it.",
            file=sys.stderr,
        )
        return 1

    backup = None
    if path.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_suffix(f".json.backup-{stamp}")
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")

    servers["qa-copilot"] = server
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    print(f"Added qa-copilot to {host}.\n  {path}")
    if backup:
        print(f"  previous settings backed up to {backup.name}")
    print()
    for line in after:
        print(line)
    return 0


def _install_desktop(server: dict, force: bool) -> int:
    return _install_into(
        _desktop_config_path(),
        server,
        force,
        host="Claude Desktop",
        missing="Install Claude Desktop and open it once, then run this again.",
        after=[
            "Now quit Claude Desktop completely and reopen it — it only reads this",
            "file at startup. Look for the tools icon in the message box.",
        ],
    )


def _install_antigravity(server: dict, force: bool) -> int:
    return _install_into(
        _antigravity_config_path(),
        server,
        force,
        host="Antigravity",
        missing="Install Antigravity and open it once, then run this again.",
        after=[
            "Now reload Antigravity's MCP servers: the … at the top of the agent",
            "panel → MCP Servers → Manage MCP Servers → refresh. Or restart it.",
        ],
        # ~/.gemini exists as soon as Antigravity has run, but the config/
        # subdirectory is only created when something writes settings.
        create_parent=True,
    )


def cmd_mcp_config(args) -> int:
    """Print the exact configuration to connect this to Claude Code, Claude
    Desktop or another agent, with absolute paths so it works from any
    directory."""
    root = Path.cwd().resolve()

    # On Windows the virtualenv's own executable comes first, and it is the most
    # reliable thing to hand a host: it is started directly, with no shell, so
    # nothing depends on PATH or PATHEXT — both of which the host may have
    # stripped. Elsewhere the shell launcher comes first, because it provisions
    # its own Python and so also works for someone who has never run pip.
    if sys.platform.startswith("win"):
        candidates = [
            root / ".venv" / "Scripts" / "qa-copilot-mcp.exe",
            root / "packaging" / "launcher" / "qa-copilot-launch.cmd",
        ]
    else:
        candidates = [
            root / "packaging" / "launcher" / "qa-copilot-launch",
            root / ".venv" / "bin" / "qa-copilot-mcp",
        ]

    server = next((c for c in candidates if c.is_file()), None)
    if server is None:
        listed = "\n  ".join(str(c) for c in candidates)
        print(
            f"None of these exist:\n  {listed}\n"
            f"Run this from the QA Copilot directory, after creating the "
            f"virtualenv.",
            file=sys.stderr,
        )
        return 2

    config = {
        "command": str(server),
        "args": [],
        "env": {
            "QA_COPILOT_CONFIG": str(root / args.config),
            "QA_COPILOT_STATE": str(root / args.state),
        },
    }

    if args.json:
        _print({"mcpServers": {"qa-copilot": config}})
        return 0

    if args.desktop:
        if args.install:
            return _install_desktop(config, args.force)
        path = _desktop_config_path()
        print("Connect QA Copilot to Claude Desktop")
        print("=" * 36)
        print()
        print("Let me do it for you:")
        print()
        print("    qa-copilot mcp-config --desktop --install")
        print()
        print(f"Or add this to {path} by hand, under \"mcpServers\":")
        print()
        print(json.dumps({"mcpServers": {"qa-copilot": config}}, indent=2))
        print()
        print("Then quit Claude Desktop completely and reopen it.")
        return 0

    if args.antigravity:
        if args.install:
            return _install_antigravity(config, args.force)
        path = _antigravity_config_path()
        print("Connect QA Copilot to Antigravity")
        print("=" * 33)
        print()
        print("Let me do it for you:")
        print()
        print("    qa-copilot mcp-config --antigravity --install")
        print()
        print(f"Or add this to {path} by hand, under \"mcpServers\":")
        print()
        print(json.dumps({"mcpServers": {"qa-copilot": config}}, indent=2))
        print()
        print("For one project only, put the same thing in .agents/mcp_config.json")
        print("inside that project instead.")
        print()
        print("Then reload: the … at the top of the agent panel → MCP Servers →")
        print("Manage MCP Servers. In the CLI, /mcp.")
        return 0

    print("Connect QA Copilot to Claude Code")
    print("=" * 33)
    print()
    print("Option 1 — one command, works from any project:")
    print()
    print(f"    claude mcp add-json qa-copilot --scope user '{json.dumps(config)}'")
    print()
    print("Option 2 — paste this into your MCP settings by hand:")
    print()
    print(json.dumps({"mcpServers": {"qa-copilot": config}}, indent=2))
    print()
    print("Then run /mcp inside Claude Code. You should see qa-copilot with 17 tools.")
    print()
    print("Scopes: --scope user makes it available in every project (recommended);")
    print("        --scope project writes .mcp.json into the current repo, shared")
    print("        with anyone who clones it.")
    return 0


def cmd_setup(args) -> int:
    """Open the setup page in a browser and wait for it to be filled in.

    The same page the `open_setup` MCP tool serves, for someone who would rather
    start it themselves than ask an assistant to.
    """
    import time
    import webbrowser

    from qa_copilot.config import load_config
    from qa_copilot.setup import webui

    config_dir = Path(args.config).resolve()
    config = load_config(config_dir)
    session = webui.start(
        config_dir=config_dir,
        secrets_file=config.dotenv_path or (config_dir.parent / ".env"),
        work_dir=config_dir.parent,
        port=args.port,
    )

    print("Set up QA Copilot in your browser:")
    print()
    print(f"    {session.url}")
    print()
    print("Nothing you type there is sent anywhere. Press Ctrl-C when you are done.")
    if not args.no_browser:
        with contextlib.suppress(Exception):
            webbrowser.open(session.url)

    try:
        while not session.expired():
            status = session.public_status()
            if status["state"] == "done":
                print()
                print(f"Done. Environment {status['environment']!r}, account {status['alias']}.")
                return 0
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
        return 1
    print("\nThe setup page timed out. Run this again when you are ready.")
    return 1


def cmd_words(args) -> int:
    """The phrasebook: everything QA Copilot understands."""
    print(render_phrasebook())
    return 0


def cmd_approve(args) -> int:
    copilot = _copilot(args)
    fp = args.fingerprint
    if args.plan:
        fp = fingerprint(copilot.parse(_load_plan(Path(args.plan))))
    if not fp:
        print("provide a fingerprint or --plan", file=sys.stderr)
        return 2
    approver = args.approver or getpass.getuser()
    _print(copilot.approve(fp, approver, args.note or ""))
    return 0


def cmd_revoke(args) -> int:
    ok = _copilot(args).revoke(args.fingerprint)
    print("revoked" if ok else "no such approval", file=sys.stderr if not ok else sys.stdout)
    return 0 if ok else 1


def cmd_audit(args) -> int:
    for entry in _copilot(args).audit.tail(args.limit):
        print(json.dumps(entry, default=str))
    return 0


# --- MVP 2: ingestion, library, suites ------------------------------------


def cmd_cases(args) -> int:
    result = _copilot(args).ingest_test_cases(args.source)
    if args.json:
        _print(result)
        return 0 if not result.get("errors") else 1
    for error in result.get("errors", []):
        print(f"  ! {error}", file=sys.stderr)
    header = f"{'ID':40} {'FORMAT':9} {'STEPS':>5} {'RISK':7} {'AUTO':5} TITLE"
    print(header)
    print("-" * len(header))
    for case in result.get("cases", []):
        analysis = case["analysis"]
        print(
            f"{case['id'][:40]:40} {case['format']:9} {case['steps']:>5} "
            f"{analysis['inferred_risk']:7} {'yes' if analysis['automatable'] else 'NO':5} "
            f"{case['title'][:40]}"
        )
        for blocker in case.get("blockers", []):
            print(f"{'':40} BLOCKER: {blocker}")
    print(f"\n{len(result.get('cases', []))} case(s) from {len(result.get('files_read', []))} file(s)")
    return 1 if result.get("errors") else 0


def cmd_analyze(args) -> int:
    result = _copilot(args).analyze_test_case(args.case_id, args.environment)
    if "error" in result:
        print(result["error"], file=sys.stderr)
        return 1
    if args.json:
        _print(result)
        return 0
    case = result["case"]
    print(f"{case['id']}: {case['title']}")
    print(f"  source   {case['source']} ({case['format']})")
    print(f"  steps    {len(case['steps'])}, preconditions {len(case['preconditions'])}, "
          f"expected {len(case['expected_results'])}")
    summary = result["analysis"]
    print(f"  risk     {summary['inferred_risk']}  automatable: {summary['automatable']}")
    print(f"  actor    capability={summary['suggested_capability']} "
          f"identity={summary['suggested_identity']}")
    print("\nFindings:")
    for finding in result["findings"]:
        where = f" [{finding['location']}]" if finding.get("location") else ""
        fix = f"\n{'':12}→ {finding['suggestion']}" if finding.get("suggestion") else ""
        print(f"  {finding['severity'].upper():8} {finding['kind']:9}{where} {finding['message']}{fix}")
    return 0 if summary["automatable"] else 1


def cmd_draft(args) -> int:
    copilot = _copilot(args)
    result = copilot.draft_plan_from_test_case(args.case_id, args.environment)
    if "error" in result:
        print(result["error"], file=sys.stderr)
        return 1
    if result.get("refused"):
        print(f"REFUSED: {result['reason']}\n", file=sys.stderr)
        for step in result.get("remediation", []):
            print(f"  - {step}", file=sys.stderr)
        return 2

    body = (
        yaml.safe_dump(result["draft_plan"], sort_keys=False, allow_unicode=True)
        if args.dsl
        else result["plain_english"]
    )
    if args.json:
        _print(result)
    else:
        print(body)
        print(f"// {result['step_coverage_percent']}% of the original steps were understood")

    if args.out:
        Path(args.out).write_text(body, encoding="utf-8")
        print(f"\nwrote {args.out}", file=sys.stderr)
    if args.save:
        _print(copilot.save_plan(result["draft_plan"]))
    return 0


def cmd_plans(args) -> int:
    result = _copilot(args).list_plans()
    if args.json:
        _print(result)
        return 0
    header = f"{'SLUG':46} {'ENV':8} {'STEPS':>5} {'APPROVED':>8}  FINGERPRINT"
    print(header)
    print("-" * len(header))
    for plan in result["plans"]:
        if "error" in plan:
            print(f"{plan['slug'][:46]:46} !! {plan['error'][:60]}")
            continue
        print(
            f"{plan['slug'][:46]:46} {plan['environment'][:8]:8} {plan['steps']:>5} "
            f"{'yes' if plan['approved'] else 'no':>8}  {plan['fingerprint']}"
        )
    if result["suites"]:
        print("\nSuites:")
        for name, members in result["suites"].items():
            print(f"  {name}: {', '.join(members)}")
    return 0


def cmd_suite(args) -> int:
    copilot = _copilot(args)
    if args.list:
        _print(copilot.library.suites())
        return 0
    result = asyncio.run(
        copilot.run_suite(
            suite=args.name,
            plans=args.plan,
            headless=not args.headed,
            stop_on_failure=args.stop_on_failure,
        )
    )
    if "error" in result:
        print(result["error"], file=sys.stderr)
        return 2
    if args.json:
        _print(result)
    else:
        print(render_suite(result))
    _show_report(result, args, announce=not args.json)
    return 0 if result["overall"] == "passed" else 1


def cmd_report(args) -> int:
    """List earlier runs, or build one report from one or more of them."""
    copilot = _copilot(args)
    if args.list:
        runs = copilot.list_reports(args.limit)["runs"]
        if args.json:
            _print(runs)
            return 0
        if not runs:
            print("Nothing has been run yet.")
            return 0
        for run in runs:
            summary = ", ".join(f"{v} {k}" for k, v in (run.get("counts") or {}).items())
            print(f"  {run['run_id']}  {str(run.get('created_at', ''))[:16]}  {summary:<22} {run.get('title')}")
        return 0
    result = copilot.generate_report(args.run or None, args.title)
    if "error" in result:
        print(result["error"], file=sys.stderr)
        return 2
    if args.json:
        _print(result)
    else:
        print(f"Report written: {result['path']}")
    if not args.no_open:
        import webbrowser

        webbrowser.open(result["link"])
    return 0


def cmd_skills(args) -> int:
    """List the skills, or print one."""
    copilot = _copilot(args)
    if args.name:
        skill = copilot.get_skill(args.name)
        if "error" in skill:
            print(skill["error"], file=sys.stderr)
            return 2
        print(skill["instructions"])
        return 0
    listing = copilot.list_skills()
    for skill in listing["skills"]:
        print(f"  {skill['name']:<24} [{skill['source']}]")
        print(f"      {skill['description'][:150]}")
    print(f"\nYour own skills go in: {listing['project_skill_folder']}")
    return 0


# macOS refuses to let a sandboxed app (Claude Desktop) execute anything inside
# these folders. The failure looks like "Operation not permitted" in Claude's log
# and is very hard to guess at from there, so it is checked up front.
_TCC_PROTECTED = ("Documents", "Desktop", "Downloads", "Movies", "Music", "Pictures")


def _tcc_warning(root: Path) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        relative = root.resolve().relative_to(Path.home())
    except ValueError:
        return None
    if not relative.parts or relative.parts[0] not in _TCC_PROTECTED:
        return None
    return (
        f"this project lives in ~/{relative.parts[0]}, which macOS protects. "
        f"Claude Code works, but Claude Desktop will fail to start the server "
        f"with 'Operation not permitted'. Move the project somewhere like "
        f"~/qa-copilot, or grant Claude Desktop Full Disk Access"
    )


def cmd_doctor(args) -> int:
    """Check that config, secrets and Playwright are actually wired up."""
    problems: list[str] = []
    warnings: list[str] = []
    copilot = _copilot(args)

    tcc = _tcc_warning(copilot.config.root)
    if tcc:
        warnings.append(tcc)
    if " " in str(copilot.config.root):
        warnings.append(
            "there is a space in this project's path. It works, but some agent "
            "hosts launch servers through a shell and quote badly — a path "
            "without spaces is one less thing to debug"
        )

    if not copilot.config.environments:
        problems.append("no environments configured")
    if not copilot.config.identities:
        problems.append("no identities configured")

    for identity in copilot.list_identities():
        if not identity["credentials_configured"]:
            problems.append(
                f"identity {identity['alias']} has no resolvable credentials "
                f"(provider: {copilot.provider.name})"
            )
    for env in copilot.config.environments.values():
        if env.login is None:
            problems.append(f"environment {env.name} has no login recipe")

    try:
        import playwright  # noqa: F401
    except ImportError:
        problems.append("playwright is not installed (pip install playwright)")
    else:
        chromium = list(Path.home().glob("Library/Caches/ms-playwright/chromium*")) or list(
            Path.home().glob(".cache/ms-playwright/chromium*")
        )
        if not chromium:
            problems.append("no chromium build found (run: playwright install chromium)")

    library = copilot.library
    if not copilot.config.plans_path.is_dir():
        problems.append(f"plan directory {copilot.config.plan_dir!r} does not exist")
    for entry in library.list():
        if "error" in entry:
            problems.append(f"plan {entry['slug']} does not parse: {entry['error']}")
    for suite_name in library.suites():
        try:
            library.resolve_suite(suite_name)
        except Exception as exc:  # noqa: BLE001 - reported to the user
            problems.append(f"suite {suite_name!r}: {exc}")
    if not copilot.config.testcases_path.is_dir():
        problems.append(
            f"test-case directory {copilot.config.testcase_dir!r} does not exist "
            f"(only needed for `qa-copilot cases`)"
        )

    if problems:
        print("Problems found:")
        for p in problems:
            print(f"  - {p}")
        for w in warnings:
            print(f"  ! {w}")
        return 1
    print("All checks passed.")
    for w in warnings:
        print(f"  ! {w}")
    return 0


def _version() -> str:
    """The version actually running: a checkout's pyproject.toml, a bundle's
    VERSION file, else the installed metadata (stale for an editable install)."""
    import re

    here = Path(__file__).resolve()
    pyproject = here.parents[1] / "pyproject.toml"
    if pyproject.is_file():
        found = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"))
        if found:
            return found.group(1)
    for candidate in (here.parents[1] / "VERSION", here.parents[2] / "VERSION"):
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip()
    try:
        from importlib.metadata import version

        return version("qa-copilot")
    except Exception:  # noqa: BLE001
        return "unknown"


def cmd_start(args) -> int:
    """Where things stand and what to type next: what a bare qa-copilot shows."""
    from qa_copilot.guide import render_for_terminal, state_of

    try:
        state = state_of(_copilot(args)) if Path(args.config).is_dir() else None
    except Exception:  # noqa: BLE001 - a half-made setup still gets told where to go
        state = None
    print(render_for_terminal(state))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qa-copilot",
        description="Secret-blind QA automation",
        epilog="New here? Run qa-copilot on its own, or qa-copilot setup.",
    )
    if sys.version_info >= (3, 14):  # "did you mean run?" for a mistyped command
        p.suggest_on_error = True
    p.add_argument("--config", default="config", help="config directory")
    p.add_argument("--state", default=".qa-copilot", help="state directory")
    p.add_argument("--version", action="version", version=f"qa-copilot {_version()}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser(
        "start", aliases=["guide"], help="where things stand and what to type next"
    ).set_defaults(func=cmd_start)
    sub.add_parser("doctor", help="check the setup").set_defaults(func=cmd_doctor)
    sub.add_parser("environments", help="list environments").set_defaults(func=cmd_environments)
    sub.add_parser("schema", help="print the Test DSL JSON Schema").set_defaults(func=cmd_schema)

    ident = sub.add_parser("identities", help="list identities")
    ident.add_argument("--environment")
    ident.set_defaults(func=cmd_identities)

    strength_p = sub.add_parser(
        "strength",
        aliases=["mutate"],
        help="would a test notice if something broke? breaks the test and the app's "
        "data requests, and lists what it missed",
    )
    strength_p.add_argument("tests", nargs="*", help="test files or folders (English or plans)")
    strength_p.add_argument("--suite", action="append", help="a suite from config/suites.yaml")
    strength_p.add_argument("--environment", help="default environment for English tests")
    strength_p.add_argument("--max", type=int, default=10, help="changes to the test, per test")
    strength_p.add_argument(
        "--max-app", type=int, default=6, help="breaks in the app's data requests, per test"
    )
    strength_p.add_argument(
        "--test-only", action="store_true", help="only change the test; leave the app alone"
    )
    strength_p.add_argument("--json", action="store_true")
    strength_p.set_defaults(func=cmd_strength)

    def selection(parser) -> None:
        parser.add_argument("tests", nargs="*", help="test files or folders (English or plans)")
        parser.add_argument("--suite", action="append", help="a suite from config/suites.yaml")
        parser.add_argument("--environment", help="default environment for English tests")

    ci_p = sub.add_parser(
        "ci", help="run tests in a pipeline: exit code, JUnit XML and one HTML report"
    )
    selection(ci_p)
    ci_p.add_argument("--junit", help="write JUnit XML here")
    ci_p.add_argument("--report-dir", help="copy the HTML report here, to keep as an artifact")
    ci_p.add_argument("--retries", type=int, default=0, help="rerun a failed test this often")
    ci_p.add_argument("--fail-on-flaky", action="store_true", help="a flaky test fails the job")
    ci_p.add_argument(
        "--base-url", action="append", metavar="ENV=URL",
        help="point an environment at a preview deploy; host must be in policy.allowed_hosts",
    )
    ci_p.add_argument("--title", help="title of the HTML report")
    ci_p.add_argument("--headed", action="store_true", help=argparse.SUPPRESS)
    ci_p.set_defaults(func=cmd_ci)

    cis = sub.add_parser("ci-secrets", help="the secret variable names a pipeline must provide")
    selection(cis)
    cis.add_argument("--json", action="store_true")
    cis.set_defaults(func=cmd_ci_secrets)

    roles = sub.add_parser(
        "roles",
        help="list roles, or add one with no password for each tester to fill in",
    )
    roles.add_argument("action", nargs="?", choices=["list", "add"], default="list")
    roles.add_argument("name", nargs="?", help="the role, e.g. reviewer")
    roles.add_argument("--environment", help="which app the role is for")
    roles.add_argument("--can", help="what it may do, comma separated, e.g. browse,review_tasks")
    roles.add_argument("--description")
    roles.set_defaults(func=cmd_roles)

    val = sub.add_parser("validate", help="validate a plan and show the policy decision")
    val.add_argument("plan")
    val.set_defaults(func=cmd_validate)

    run = sub.add_parser("run", help="run a test (plain English or a DSL plan)")
    run.add_argument("plan", metavar="FILE")
    run.add_argument("--environment", help="which environment to run against")
    run.add_argument("--headed", action="store_true", help="show the browser")
    run.add_argument("--json", action="store_true", help="machine-readable output")
    run.add_argument("--open", action="store_true", help="open the HTML report when done")
    run.set_defaults(func=cmd_run)

    check = sub.add_parser(
        "check", help="show what QA Copilot understood, without running anything"
    )
    check.add_argument("plan", metavar="FILE")
    check.add_argument("--environment")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_check)

    sub.add_parser(
        "words", help="every phrase you can write in a test"
    ).set_defaults(func=cmd_words)

    init = sub.add_parser(
        "init", help="point QA Copilot at an application (finds the login form for you)"
    )
    init.add_argument("--url", help="the app's web address")
    init.add_argument("--environment", help="what to call it, e.g. qa")
    init.add_argument("--login-path", help="path to the sign-in page, e.g. /signin")
    init.add_argument("--headed", action="store_true", help="watch the browser work")
    init.set_defaults(func=cmd_init)

    mcpc = sub.add_parser(
        "mcp-config", help="connect this to Claude Code, Claude Desktop or Antigravity"
    )
    mcpc.add_argument("--desktop", action="store_true", help="target Claude Desktop")
    mcpc.add_argument(
        "--antigravity", action="store_true", help="target Google Antigravity"
    )
    mcpc.add_argument(
        "--install",
        action="store_true",
        help="write the settings (with --desktop or --antigravity)",
    )
    mcpc.add_argument("--force", action="store_true", help="replace an existing entry")
    mcpc.add_argument("--json", action="store_true")
    mcpc.set_defaults(func=cmd_mcp_config)

    setup = sub.add_parser(
        "setup", help="point QA Copilot at an application, in your browser"
    )
    setup.add_argument("--port", type=int, default=0, help="fix the port (default: any free one)")
    setup.add_argument("--no-browser", action="store_true", help="just print the link")
    setup.set_defaults(func=cmd_setup)

    app = sub.add_parser("approve", help="approve a plan for execution (humans only)")
    app.add_argument("fingerprint", nargs="?")
    app.add_argument("--plan", help="compute the fingerprint from a plan file")
    app.add_argument("--approver")
    app.add_argument("--note")
    app.set_defaults(func=cmd_approve)

    rev = sub.add_parser("revoke", help="revoke an approval")
    rev.add_argument("fingerprint")
    rev.set_defaults(func=cmd_revoke)

    cases = sub.add_parser("cases", help="ingest and analyse manual test cases")
    cases.add_argument("--source", help="file or subdirectory under the test-case directory")
    cases.add_argument("--json", action="store_true")
    cases.set_defaults(func=cmd_cases)

    ana = sub.add_parser("analyze", help="show one test case and every finding against it")
    ana.add_argument("case_id")
    ana.add_argument("--environment")
    ana.add_argument("--json", action="store_true")
    ana.set_defaults(func=cmd_analyze)

    draft = sub.add_parser("draft", help="scaffold a Test DSL plan from a manual test case")
    draft.add_argument("case_id")
    draft.add_argument("--environment", required=True)
    draft.add_argument("--out", help="write the draft to this file")
    draft.add_argument(
        "--dsl", action="store_true", help="emit the DSL plan instead of plain English"
    )
    draft.add_argument("--save", action="store_true", help="save straight into the plan library")
    draft.add_argument("--json", action="store_true")
    draft.set_defaults(func=cmd_draft)

    plans = sub.add_parser("plans", help="list the plan library and the defined suites")
    plans.add_argument("--json", action="store_true")
    plans.set_defaults(func=cmd_plans)

    suite = sub.add_parser("suite", help="run a named suite, or an explicit list of plans")
    suite.add_argument("name", nargs="?")
    suite.add_argument("--plan", action="append", help="plan slug; repeatable")
    suite.add_argument("--list", action="store_true", help="show the defined suites")
    suite.add_argument("--headed", action="store_true")
    suite.add_argument("--json", action="store_true")
    suite.add_argument("--stop-on-failure", action="store_true")
    suite.add_argument("--open", action="store_true", help="open the HTML report when done")
    suite.set_defaults(func=cmd_suite)

    rep = sub.add_parser(
        "report", help="build an HTML report from earlier runs (the latest, by default)"
    )
    rep.add_argument("run", nargs="*", metavar="RUN_ID", help="runs to include, in order")
    rep.add_argument("--title", help="a heading for the report")
    rep.add_argument("--list", action="store_true", help="list earlier runs instead")
    rep.add_argument("--limit", type=int, default=20)
    rep.add_argument("--no-open", action="store_true", help="do not open it in the browser")
    rep.add_argument("--json", action="store_true")
    rep.set_defaults(func=cmd_report)

    skl = sub.add_parser("skills", help="list the skills, or print one")
    skl.add_argument("name", nargs="?")
    skl.set_defaults(func=cmd_skills)

    aud = sub.add_parser("audit", help="tail the audit log")
    aud.add_argument("--limit", type=int, default=30)
    aud.set_defaults(func=cmd_audit)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        return cmd_start(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
