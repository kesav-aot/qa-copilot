---
name: qa-run-test
description: Validate, gate, and execute a QA Copilot Test DSL plan against a configured environment, then report the sanitised result. Use when someone asks to run, execute, or re-run a test plan.
---

# Run a test plan

## Sequence

1. `validate_test_plan` first, always. Running an unvalidated plan wastes a
   browser launch on a schema error.
2. Read the policy verdict:
   - `can_execute: true` → proceed.
   - `requires_approval` and not approved → **stop**. Show the human the
     fingerprint and the command `qa-copilot approve <fingerprint>`. Do not
     rewrite the plan to dodge the gate; that is a policy violation, not a fix.
   - `allowed: false` → report the violations. These are not negotiable.
3. `run_test_plan`. Use `headless: true` unless a human asked to watch.

## Reading the report

The report is already sanitised. It gives you per-step status, durations,
artifact paths, and on failure a screenshot plus a scrubbed page snapshot.

**Screenshots are automatic.** Every step that touches the page gets one,
whether or not the test asked — you never need to add a screenshot step to get
evidence. They are collected into an HTML report (`html_report` in the result)
which is opened in the person's browser when the run ends.

Summarise for a human, in this shape:

- **Verdict** — passed / failed / error / blocked, and at which step.
- **What actually happened** — quote the failing step's `detail`, not the whole trace.
- **Evidence** — the screenshot path and the relevant part of the page snapshot.
- **Next action** — a defect, a flaky selector, a stale test, or an environment problem.
- **Report** — always, as the last line: where the HTML report is, from
  `html_report.path`. Do this even when nobody asked for a report or for
  screenshots. The `qa-report` skill has the detail.

Distinguish these carefully:

| Report shape | Usually means |
|---|---|
| `status: failed` on an `assert` | The application did not do what the test expected — a candidate defect. |
| `status: error` on a `click`/`fill` timeout | The selector or the page state, more often than the application. |
| `authentication as X failed` | Test identity, not the feature under test. Check with the human before filing anything. |
| `status: blocked` | Policy. Nothing ran. |

Never claim a test passed unless `status` is exactly `passed`.

## After a pass: would it notice a bug?

A new test that passes has proved only that the app did not crash on the way
through. When someone has just written a test, or asks whether a test is any
good, call `check_test_strength` with the same text. It runs the test a few
more times with something broken: the test (an account with fewer rights, a
wrong expected text, a skipped step) and the app (each data request the page
made answers with a server error, then with no data). It reports each as
caught or **missed**. App breaks happen in the test browser, so they work on
any web app and never reach its server.

- Report the missed ones in plain words, each with the one-line fix it suggests
  (usually one more `Check` line). Do not call a test weak in general terms.
- A missed **app** break ("GET /api/orders answered with a server error") means
  the test only checks things that are on the page whatever the data is, such
  as a heading. Suggest checking a value that comes from that request.
- It refuses tests that need approval (they change data) and tests that do not
  pass as written. Say so rather than working around it.
- It takes several runs, so offer it rather than running it after every test.

## Tests with several people or apps

The report labels each step with who did it and in which app, but only when a
test has more than one of either. When a hand-over step fails, say whose step
it was: "the reviewer could not see the task", not "step 9 failed". A `Wait up
to ... refreshing the page` step that timed out usually means the other app or
background job did not do its part in time. Quote how long it waited, and treat
it as a candidate defect or an environment problem, not a selector problem.

## If something looks like a leak

If any field in the report looks like a real credential, or the response is a
`SECURITY_VIOLATION`, stop and tell the human immediately. Do not repeat the
value back in your summary.
