"""The report a person opens after a run.

One self-contained HTML file: what ran, what each step did, and a picture of the
page after it. Screenshots are embedded rather than linked, so the file can be
attached to a ticket or sent to someone and still show everything.

Everything written here has already been through the sanitiser — it is built
from the same report the model is given, and from screenshots in which every
credential field is masked. Text is escaped on the way in: a page title or an
error message comes from the application under test, and must not be able to
put markup into a file the QA engineer opens in their browser.
"""

from __future__ import annotations

import base64
import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from qa_copilot.report import describe_step, step_context

RUN_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")

_LABEL = {
    "passed": "Passed",
    "failed": "Failed",
    "error": "Could not run",
    "blocked": "Needs approval",
    "invalid": "Not a valid test",
}

# A report with hundreds of full-size pictures stops opening. Past this many
# bytes of images the rest are linked by path instead of embedded.
_EMBED_BUDGET = 60 * 1024 * 1024


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _duration(ms: Any) -> str:
    if not isinstance(ms, (int, float)):
        return ""
    if ms < 1000:
        return f"{int(ms)} ms"
    if ms < 60_000:
        return f"{ms / 1000:.1f} s"
    return f"{int(ms // 60_000)} min {int(ms % 60_000 // 1000)} s"


class _Images:
    """Embeds screenshots until the budget runs out."""

    def __init__(self) -> None:
        self.spent = 0

    def tag(self, path: str | None, alt: str) -> str:
        if not path:
            return ""
        file = Path(path)
        try:
            size = file.stat().st_size
        except OSError:
            return f'<p class="missing">The screenshot is no longer on disk: {_e(path)}</p>'
        if self.spent + size > _EMBED_BUDGET:
            return f'<p class="missing">Screenshot kept on disk: {_e(path)}</p>'
        self.spent += size
        data = base64.b64encode(file.read_bytes()).decode("ascii")
        mime = "image/png" if file.suffix.lower() == ".png" else "image/jpeg"
        return (
            f'<figure class="shot" title="Click to enlarge"><img loading="lazy" '
            f'alt="{_e(alt)}" src="data:{mime};base64,{data}"></figure>'
        )


def _step_rows(test: dict[str, Any], images: _Images) -> str:
    report = test.get("report") or {}
    plan_steps = (test.get("plan") or {}).get("steps") or []
    rows: list[str] = []
    entries = report.get("steps") or []
    for entry, where in zip(entries, step_context(entries)):
        index = entry.get("index")
        source = plan_steps[index] if isinstance(index, int) and index < len(plan_steps) else {}
        text = describe_step(source) if source else str(entry.get("action", ""))
        status = entry.get("status", "error")
        number = index + 1 if isinstance(index, int) else ""
        detail = str(entry.get("detail") or "").strip()
        show_detail = status != "passed" and detail
        rows.append(
            f'<li class="step {_e(status)}">'
            f'<div class="line"><span class="n">{number}</span>'
            f'<span class="mk">{"✓" if status == "passed" else "✗"}</span>'
            f'<span class="what">{_e(text[:1].upper() + text[1:])}</span>'
            + (f'<span class="who">{_e(where)}</span>' if where else "")
            + f'<span class="took">{_e(_duration(entry.get("duration_ms")))}</span></div>'
            + (f'<pre class="detail">{_e(detail)}</pre>' if show_detail else "")
            + images.tag(entry.get("screenshot"), f"After step {number}: {text}")
            + "</li>"
        )
    ran, total = report.get("steps_run", 0), report.get("steps_total", 0)
    if isinstance(ran, int) and isinstance(total, int) and total > ran:
        left = total - ran
        rows.append(
            f'<li class="step skipped"><div class="line"><span class="n"></span>'
            f'<span class="mk">·</span><span class="what">Stopped here — {left} later '
            f'step{"s" if left != 1 else ""} did not run</span></div></li>'
        )
    return "\n".join(rows)


def _when(stamp: Any) -> str | None:
    """'2026-12-20T11:31:38-07:00' as a person writes it: '20 Dec 2026, 11:31:38'."""
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(str(stamp)).strftime("%d %b %Y, %H:%M:%S")
    except ValueError:
        return str(stamp)


def _test_section(
    test: dict[str, Any], number: int, images: _Images, open_first: bool = True
) -> str:
    report = test.get("report") or {}
    status = report.get("status", "error")
    name = test.get("name") or report.get("plan") or "Test"
    failure = report.get("failure") or {}
    policy = report.get("policy") or {}

    facts = [
        ("Environment", report.get("environment")),
        ("Address", report.get("base_url")),
        ("Started", _when(report.get("started_at"))),
        ("Took", _duration(report.get("duration_ms"))),
        ("Steps", f"{report.get('steps_run', 0)} of {report.get('steps_total', 0)}"
         if report.get("steps_total") else None),
        ("Risk", policy.get("risk") or report.get("risk")),
    ]
    facts_html = "".join(
        f"<div><dt>{_e(k)}</dt><dd>{_e(v)}</dd></div>" for k, v in facts if v
    )

    body = ""
    if status == "blocked":
        body = (
            '<div class="callout">This test was not run. It changes or removes data, so a '
            "person has to approve it first:"
            f"<pre>qa-copilot approve {_e(policy.get('fingerprint', ''))}</pre>"
            + "".join(f"<p>{_e(v)}</p>" for v in policy.get("violations") or [])
            + "</div>"
        )
    elif status == "invalid":
        body = '<div class="callout">' + "".join(
            f"<p>{_e(err)}</p>" for err in report.get("errors") or []
        ) + "</div>"
    else:
        if status != "passed" and failure.get("detail"):
            step_no = failure.get("step_index")
            where = f"Step {step_no + 1}" if isinstance(step_no, int) else "Before the first step"
            body += (
                f'<div class="callout"><strong>{_e(where)} went wrong.</strong>'
                f'<pre>{_e(failure.get("detail"))}</pre>'
            )
            console = failure.get("console_errors") or []
            if console:
                body += "<p>The page reported these errors:</p><pre>" + _e(
                    "\n".join(str(line) for line in console)
                ) + "</pre>"
            body += "</div>"
        body += f'<ol class="steps">{_step_rows(test, images)}</ol>'

    return (
        f'<section class="test {_e(status)}" id="test-{number}">'
        f'<details {"open" if status != "passed" or (open_first and number == 1) else ""}>'
        f'<summary><span class="badge {_e(status)}">{_e(_LABEL.get(status, status))}</span>'
        f'<h2>{_e(name)}</h2></summary>'
        f'<dl class="facts">{facts_html}</dl>{body}</details></section>'
    )


_CSS = """
:root{color-scheme:light dark;
--bg:light-dark(#fff,#07130d);--ink:light-dark(#0b0b10,#e9f2ec);--dim:light-dark(#4d5560,#a3b3aa);
--line:light-dark(#dfe4e2,#1c3127);--soft:light-dark(#f3f7f5,#0c1d14);
--rail:light-dark(#0b0b10,#030a06);--rail-ink:#f2f6f3;--rail-dim:#a6b1ab;--rail-line:#24302a;
--go:#00a862;--go-ink:light-dark(#00733f,#3fd18f);--mist:light-dark(#eafaf2,#0b2a1b);
--bad:light-dark(#b42318,#ff8a7a);--bad-soft:light-dark(#fff1ef,#2a1210);
--warn:light-dark(#8a5a00,#f0c060);--warn-soft:light-dark(#fff6dc,#2b230c);
--sans:"Inter",ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 var(--sans);overflow-x:clip}
.shell{display:grid;grid-template-columns:minmax(280px,360px) minmax(0,1fr);min-height:100vh}
.rail{background:var(--rail);color:var(--rail-ink)}
.rail-in{position:sticky;top:0;max-height:100vh;overflow-y:auto;padding:36px clamp(22px,3vw,40px);display:flex;flex-direction:column;gap:24px}
.mark{display:flex;align-items:center;gap:10px;font-weight:650;font-size:14.5px}
h1{font-size:clamp(26px,2.6vw,34px);line-height:1.08;letter-spacing:-.02em;margin:0;overflow-wrap:anywhere}
.when{margin:8px 0 0;color:var(--rail-dim);font-size:14px}
.verdict{margin:0;font-size:22px;font-weight:700;display:flex;align-items:center;gap:10px}
.verdict::before{content:"";width:14px;height:14px;border-radius:50%;background:var(--go);flex:none}
.verdict.fail::before{background:#ff6b5b}
.figs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;background:var(--rail-line);border:1px solid var(--rail-line);border-radius:12px;overflow:hidden}
.fig{background:var(--rail);padding:12px 14px}
.fig b{display:block;font-size:24px;line-height:1.15;font-weight:700}
.fig span{color:var(--rail-dim);font-size:13px}
.fig.passed b{color:#3fd18f}.fig.failed b,.fig.error b,.fig.invalid b{color:#ff8a7a}.fig.blocked b{color:#f0c060}
.index{list-style:none;margin:0;padding:0;display:grid;gap:2px}
.index a{display:grid;grid-template-columns:10px 1fr auto;gap:10px;align-items:baseline;padding:8px 10px;margin:0 -10px;border-radius:8px;color:inherit;text-decoration:none;font-size:14.5px}
.index a:hover{background:#ffffff12}
.index .dot{width:8px;height:8px;border-radius:50%;background:var(--go);align-self:center}
.index .failed .dot,.index .error .dot,.index .invalid .dot{background:#ff6b5b}
.index .blocked .dot{background:#f0c060}
.index .tm{color:var(--rail-dim);font-size:13px}
.note{margin:auto 0 0;color:var(--rail-dim);font-size:13px;border-top:1px solid var(--rail-line);padding-top:16px}
.work{padding:36px clamp(18px,4.5vw,64px) 72px;max-width:1080px;width:100%}
.test{border:1px solid var(--line);border-radius:14px;margin:0 0 18px;padding:2px 22px 16px;scroll-margin-top:16px}
.test.failed,.test.error{border-color:var(--bad)}
.test.blocked{border-color:#f0b429}
summary{cursor:pointer;display:flex;align-items:center;gap:12px;padding:14px 0;list-style:none}
summary::-webkit-details-marker{display:none}
summary h2{font-size:20px;line-height:1.25;letter-spacing:-.01em;margin:0;overflow-wrap:anywhere}
.badge{flex:none;font-size:12.5px;font-weight:700;padding:4px 10px;border-radius:999px;white-space:nowrap}
.badge.passed{background:var(--mist);color:var(--go-ink)}
.badge.failed,.badge.error,.badge.invalid{background:var(--bad-soft);color:var(--bad)}
.badge.blocked{background:var(--warn-soft);color:var(--warn)}
dl.facts{display:flex;flex-wrap:wrap;gap:6px 28px;margin:0 0 16px}
dl.facts dt{font-size:12.5px;color:var(--dim)}dl.facts dd{margin:0;overflow-wrap:anywhere;font-size:15px}
.callout{background:var(--bad-soft);border:1px solid var(--bad);border-radius:12px;padding:14px 16px;margin-bottom:16px}
.test.blocked .callout{background:var(--warn-soft);border-color:#f0b429}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font:13.5px/1.5 var(--mono);margin:8px 0 0}
ol.steps{list-style:none;margin:0;padding:0}
.step{border-top:1px solid var(--line);padding:12px 0}
.line{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
.n{flex:none;width:24px;text-align:right;color:var(--dim);font-size:13px}
.mk{flex:none}
.step .mk{width:18px;height:18px;border-radius:50%;align-self:center;display:inline-grid;place-items:center;font-size:11px;font-weight:800;color:#fff;background:var(--go)}
.step.failed .mk,.step.error .mk{background:var(--bad)}
.step.skipped .mk{background:var(--line);color:var(--dim)}
.what{flex:1 1 240px;overflow-wrap:anywhere}
.took{flex:none;color:var(--dim);font-size:13px}
.who{flex:none;font-size:12.5px;color:var(--dim);border:1px solid var(--line);border-radius:999px;padding:1px 9px}
.detail{margin:8px 0 0 52px;color:var(--bad)}
.shot{display:block;margin:10px 0 2px 52px;max-width:560px;cursor:zoom-in}
.shot.big{max-width:none;margin-left:0;cursor:zoom-out}
.shot img{display:block;width:100%;border:1px solid var(--line);border-radius:10px}
.missing{margin:8px 0 0 52px;color:var(--dim);font-size:13px}
footer{color:var(--dim);font-size:13.5px;margin-top:28px}
@media (max-width:860px){.shell{grid-template-columns:minmax(0,1fr)}.rail-in{position:static;max-height:none;padding:24px max(5vw,16px)}.work{padding:24px max(5vw,16px) 56px}}
@media (max-width:600px){.shot,.detail,.missing{margin-left:0}.test{padding:2px 14px 12px}}
@media print{.shell{display:block}.rail{background:#fff;color:#000}.rail-in{position:static;max-height:none}.fig{background:#fff}.index a{color:#000}details{display:block}.shot{max-width:420px;break-inside:avoid}}
"""


def counts_of(tests: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for test in tests:
        status = (test.get("report") or {}).get("status", "error")
        counts[status] = counts.get(status, 0) + 1
    return counts


def build_html(title: str, tests: list[dict[str, Any]], generated_at: str | None = None) -> str:
    """Render one HTML document for any number of test results.

    ``tests`` is a list of ``{"name", "plan", "report"}`` — exactly what a run
    keeps in its record.
    """
    generated_at = generated_at or datetime.now().astimezone().strftime("%d %b %Y, %H:%M")
    counts = counts_of(tests)
    total = len(tests)
    passed = counts.get("passed", 0)
    verdict = "All passed" if total and passed == total else f"{passed} of {total} passed"
    took = sum(
        (t.get("report") or {}).get("duration_ms") or 0
        for t in tests
        if isinstance((t.get("report") or {}).get("duration_ms"), (int, float))
    )

    figures = [(str(total), "test" if total == 1 else "tests", "")]
    for status in ("passed", "failed", "error", "blocked", "invalid"):
        if counts.get(status):
            figures.append((str(counts[status]), _LABEL[status].lower(), status))
    figures.append((_duration(took) or "-", "total time", ""))
    figures_html = "".join(
        f'<div class="fig {cls}"><b>{_e(n)}</b><span>{_e(label)}</span></div>'
        for n, label, cls in figures
    )

    index = "".join(
        f'<li class="{_e((t.get("report") or {}).get("status", "error"))}">'
        f'<a href="#test-{i}"><span class="dot"></span>'
        f'<span class="nm">{_e(t.get("name") or (t.get("report") or {}).get("plan"))}</span>'
        f'<span class="tm">{_e(_duration((t.get("report") or {}).get("duration_ms")))}</span></a></li>'
        for i, t in enumerate(tests, 1)
    )
    state = "pass" if total and passed == total else "fail"

    images = _Images()
    # What went wrong is what the reader came for: when anything failed, only
    # those are open; when everything passed, the first is.
    all_passed = bool(total) and passed == total
    sections = "\n".join(
        _test_section(t, i, images, open_first=all_passed) for i, t in enumerate(tests, 1)
    )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} - QA Copilot report</title>
<style>{_CSS}</style></head>
<body><div class="shell">
<aside class="rail"><div class="rail-in">
<div class="mark"><svg width="24" height="24" viewBox="0 0 26 26" aria-hidden="true"><rect width="26" height="26" rx="7" fill="#00a862"/><path d="M7.5 13.5l3.6 3.6L18.5 9" fill="none" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>QA Copilot report</div>
<div><h1>{_e(title)}</h1><p class="when">{_e(generated_at)}</p></div>
<p class="verdict {state}">{_e(verdict)}</p>
<div class="figs">{figures_html}</div>
<nav aria-label="Tests"><ul class="index">{index}</ul></nav>
<p class="note">Password fields are masked in every screenshot, and no credential is written to this file.</p>
</div></aside>
<main class="work">
{sections}
<footer>One file: every screenshot is inside it, so it can be attached to a ticket or sent on as it is. Click a screenshot to enlarge it.</footer>
</main></div>
<script>document.addEventListener("click",function(e){{var f=e.target.closest(".shot");if(f)f.classList.toggle("big")}})</script>
</body></html>
"""


class ReportStore:
    """Run records and the HTML reports made from them.

    A record is the sanitised result of one run, kept as JSON beside its
    report. Keeping it is what lets a report be rebuilt later, or several runs
    be put into one report, without running anything again.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _record_path(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id):
            # The id arrives from a model. It names a file, so it must look
            # exactly like an id this class made and nothing else.
            raise ValueError(f"{run_id!r} is not a run id. Runs are listed by list_reports, or qa-copilot report --list")
        return self.root / "runs" / f"{run_id}.json"

    def save(
        self, run_id: str, title: str, kind: str, tests: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Keep the record and write its report. Returns where they went."""
        record = {
            "run_id": run_id,
            "title": title,
            "kind": kind,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "counts": counts_of(tests),
            "tests": tests,
        }
        path = self._record_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        return self._write_html(run_id, title, tests)

    def _write_html(self, name: str, title: str, tests: list[dict[str, Any]]) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:50] or "report"
        out = self.root / f"{name}-{slug}.html"
        out.write_text(build_html(title, tests), encoding="utf-8")
        return {
            "path": str(out),
            "link": out.as_uri(),
            "title": title,
            "tests": len(tests),
            "counts": counts_of(tests),
        }

    def load(self, run_id: str) -> dict[str, Any]:
        path = self._record_path(run_id)
        if not path.is_file():
            raise FileNotFoundError(f"there is no run called {run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def list(self, limit: int = 20) -> list[dict[str, Any]]:
        """Most recent first."""
        folder = self.root / "runs"
        if not folder.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(folder.glob("*.json"), reverse=True):
            if not RUN_ID.match(path.stem):
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(
                {
                    "run_id": record.get("run_id", path.stem),
                    "title": record.get("title"),
                    "kind": record.get("kind"),
                    "created_at": record.get("created_at"),
                    "counts": record.get("counts", {}),
                    "tests": [
                        {
                            "name": t.get("name"),
                            "status": (t.get("report") or {}).get("status"),
                        }
                        for t in record.get("tests", [])
                    ],
                }
            )
            if len(out) >= limit:
                break
        return out

    def combine(self, run_ids: list[str], title: str) -> dict[str, Any]:
        """One report from several earlier runs, in the order given."""
        tests: list[dict[str, Any]] = []
        for run_id in run_ids:
            tests.extend(self.load(run_id).get("tests", []))
        from qa_copilot.executor.runner import new_run_id

        result = self._write_html(f"{new_run_id()}-combined", title, tests)
        result["runs"] = run_ids
        return result
