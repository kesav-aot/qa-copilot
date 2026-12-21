# QA Copilot — plain-English test automation that never sees your passwords

Tests are written in ordinary English by the people who own them. No selectors,
no YAML, no code — and never a password:

```
# Admin can disable a user

Log in as an admin
Go to /users
Click Disable for Rae Rivera
Check the page shows "disabled"
```

```console
$ qa-copilot run my-test.txt

Admin can disable a user                                    PASSED  (1.2s)
────────────────────────────────────────────────────────────────────────
  ✓  log in as ADMIN_USER
  ✓  go to /users
  ✓  click Disable in the "Rae Rivera" row
  ✓  page shows "disabled"
```

An AI assistant can write those tests, and a QA engineer can read, edit and
re-run them without the assistant. **[Start with the writing
guide.](docs/WRITING-TESTS.md)**

Every run comes back with evidence nobody had to ask for: **a screenshot after
each step, and an HTML report** with those screenshots in it, opened in your
browser when the run ends. See [Screenshots and reports](#screenshots-and-reports).

## The other half: the model never learns a credential

The model decides *what* to test and *who* to test as. It never learns a single
credential. A trusted local layer resolves aliases into real values microseconds
before typing them into a browser, and scrubs everything on the way back.

```
QA engineer ──▶ AI agent ──▶ Test DSL plan ──▶ policy gate ──▶ secure executor ──▶ app
                (aliases)     (no secrets)     (human approval)  (resolves secrets)
                    ▲                                                   │
                    └──────────── sanitised artifacts ◀─────────────────┘
```

The boundary is code, not instruction. There is no `get_secret` tool to call, no
`approve_plan` tool to self-clear, and every MCP response passes an egress guard
that discards the payload if a known secret survives sanitisation.

## Install it (no terminal, no clone)

If you are a QA engineer, this is the only section you need.

1. Download **`qa-copilot-<version>.mcpb`** from
   [the latest release](https://github.com/kesav-aot/qa-copilot/releases/latest).
2. Open Claude Desktop → **Settings → Extensions** and drag the file in.
   (Double-clicking works only if `.mcpb` is associated with Claude Desktop,
   which on Windows it often is not.)
3. Restart Claude Desktop, then say: **"Set up QA Copilot for my app."**

It opens a page in your own browser, looks at your application's sign-in form,
and asks for exactly the credentials that form wants — a PIN as well, if it has
one. Those go straight into a local file only you can read. The assistant is
told the account's nickname and what it may do, never the credential.

The first launch takes a few minutes while it fetches its own Python and a test
browser. Nothing else is needed: no clone, no `pip`, no virtualenv.

Full instructions, including what to do when something goes wrong:
**[docs/INSTALL-DESKTOP.md](docs/INSTALL-DESKTOP.md)**.

Using Claude Code instead? `/plugin marketplace add kesav-aot/qa-copilot`, then
`/plugin install qa-copilot@qa-copilot`. Same launcher, same setup page.

## Working on QA Copilot itself

Everything below is for developing this tool, not for using it.

## Try it in two commands

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,demo]" && .venv/bin/playwright install chromium
cp .env.example .env
.venv/bin/python scripts/demo.py
```

`scripts/demo.py` starts a small target app, speaks MCP over stdio exactly as an
AI client would, runs a real Chromium login, hits the approval gate on a
destructive plan, and finishes by grepping every byte the "model" received for
the four demo credentials. That last check is the whole product claim.

## What the model sees

```json
{"identities": [
  {"alias": "ADMIN_USER",
   "description": "Administrator who can manage users and settings.",
   "capabilities": ["browse", "manage_settings", "manage_users"],
   "credentials_configured": true}
]}
```

Aliases, capabilities, and whether the credentials resolve. Not the username, not
the password, not even the `secret://` reference they live behind.

## No selectors, ever

`Click Disable for Rae Rivera` is not compiled to a selector in advance. It is
resolved against the page as it actually is, when the step runs. Two rules govern
the failure path, because that is where a non-coding user is either unblocked or
lost:

**Never silently pick.**

```
✗  click Disable

   "Disable" matches 2 things on this page, so I stopped rather than guess:
     1. "Disable" (button) in the row "Rae Rivera rae@qa.local active Disable"
     2. "Disable" (button) in the row "Kit Osei kit@qa.local active Disable"

   Narrow it down, for example:
     - "the first Disable"
     - "Disable in the <row text> row"
```

**Never just say "not found".**

```
✗  click the Export button

   I could not find "Export" (button) on http://127.0.0.1:8099/users.
     buttons you can use here:   "Disable"
     headings you can use here:  "User Management"
     links you can use here:     "Dashboard", "Users", "Sign out"
```

A test that quietly clicked the wrong Delete button is worse than one that
stopped and asked.

## What the model writes

```yaml
version: 1
name: Admin can reach user management
environment: demo
steps:
  - action: authenticate
    capability: manage_users      # or: identity: ADMIN_USER
  - action: navigate
    path: /users
  - action: assert
    kind: visible
    target: { testid: users-heading }
```

The plan says *who*, never *what credential*. The environment's login recipe
(`config/environments.yaml`) describes how the form is filled; the model does not
choose that, so it cannot be talked into filling a password field somewhere else.

`fill` rejects credential-shaped values at schema-validation time. For a form the
canned login recipe cannot drive, `fill_secret` takes a `secret://` reference —
the plan still carries only the alias.

## Screenshots and reports

Nobody new to a test tool thinks to write "take a screenshot", and the picture
of the page is the first thing they want afterwards. So it is the default:

- **A screenshot after every step** that touches the page. Password fields, and
  any field a secret was typed into, are masked.
- **An HTML report after every run** — verdict, each step in plain words with
  its screenshot, and on a failure what went wrong and what the page said. It
  is one self-contained file (screenshots inside it, as JPEG to keep it small),
  so it can be attached to a ticket or sent on. It shares the setup page's
  look, works in light and dark mode, and opens on the failures.
- **It reaches the person.** Started from the assistant, the report opens in
  the browser and the assistant is told to hand over its location every time.
  From the command line the path is printed; add `--open` to open it.
- **Runs are kept**, so `qa-copilot report` (or the `generate_report` tool)
  can rebuild the last report or put several runs into one — a day's testing,
  a release sign-off.

```yaml
# config/settings.yaml
evidence:
  screenshots: every_step   # every_step | key_steps | failures_only
report:
  auto: true
  open: true
```

## Skills, including your own

A skill is written know-how the assistant loads before a job. They are served
by the MCP server (`list_skills`, `get_skill`) as well as shipped as plugin
files, because a Claude Desktop extension is only an MCP server and never reads
a skills folder.

| Skill | For |
|---|---|
| `qa-write-test` | Writing a test in plain English |
| `qa-run-test` | Running one and reading the result |
| `qa-report` | Delivering the report; combined and sign-off reports |
| `qa-analyze-failure` | Working out why a run failed |
| `qa-automate-test-case` / `qa-generate-test` | Manual test cases and DSL plans |
| `qa-formsflow` | Testing [formsflow.ai](https://github.com/AOT-Technologies/forms-flow-ai): the form.io drag-and-drop designer, BPMN and DMN editors, bundles, Keycloak sign-in |
| `qa-project-skill` | Writing a skill for **your** product |

**Your own skills** live in the workspace's `project-skills/` folder, one folder
each with a `SKILL.md`. Ask the assistant — *"make a skill for our claims
portal"* — and it writes one with `save_project_skill`, or write the file by
hand. A project skill appears in every later conversation and replaces a
built-in skill of the same name. A skill containing anything that looks like a
credential is refused.

## Drag and drop

Form builders and diagram editors are driven by dragging, so there is a
sentence for it:

```
Drag "Text Field" onto the form area
Drag css=.djs-palette .entry[data-action="create.task"] onto css=#canvas at 420, 220
```

It is done with real, stepped pointer movement, which is what dragula (form.io)
and diagram-js (bpmn-js) need. `css=` stands in for anything with no name on
screen, in any step.

## The twenty-six MCP tools

New to it? Ask your assistant *"what can QA Copilot do?"*, or pick **Start here** from its menu (the + button in Claude Desktop, or / in Claude Code). Ready-made prompts there cover connecting an app, writing a test, a hand-over between people or apps, running tests, why something failed, and whether a test would notice a bug.

Testing:

| Tool | Purpose |
|---|---|
| `list_environments` | Names and base URLs. |
| `list_identities` | Aliases, descriptions, capabilities. |
| `list_capabilities` | Every capability any identity holds. |
| `get_test_plan_schema` | The live JSON Schema for the Test DSL. |
| `validate_test_plan` | Schema + policy verdict + risk + fingerprint. No execution. |
| `run_test_plan` | Execute, if policy allows. Returns a sanitised report. |
| `run_test_suite` | Run several saved plans; each passes the same gate. |
| `recent_activity` | Tail of the audit log. |

Getting tests in and out:

| Tool | Purpose |
|---|---|
| `list_test_cases` | Ingest manual test cases and triage each one. |
| `analyze_test_case` | One case in full, with every finding against it. |
| `draft_plan_from_test_case` | Scaffold a plan, with honest TODOs. |
| `save_test_plan` | Put a reviewed plan in the library. |

Plain English:

| Tool | Purpose |
|---|---|
| `get_phrasebook` | Every phrase a test may be written in. |
| `check_plain_test` | Compile English to a plan and read it back. Runs nothing. |
| `run_plain_test` | Compile and run, in one step. |

Connecting an application:

| Tool | Purpose |
|---|---|
| `open_setup` | Open a setup page in the user's own browser. Takes no arguments, so no credential can be passed through it. |
| `setup_status` | Whether that page has been filled in. Returns an alias, never a credential. |
| `getting_started` | How to use it, fitted to this workspace: where things stand, the next step, things to say. |
| `list_test_plans` | The library and the defined suites. |
| `get_test_plan` | One saved plan, to edit and save back. |

Reports and skills:

| Tool | Purpose |
|---|---|
| `list_reports` | Earlier runs, newest first. |
| `generate_report` | One HTML report from one or more earlier runs. Runs nothing. |
| `list_skills` | Built-in and project skills. |
| `get_skill` | One skill's instructions. |
| `save_project_skill` | Save a skill for the team's own product. Refuses credentials. |

Deliberately absent: anything that reads a secret, an env var, the config, or a
file other than a test case or a skill; anything that evaluates JavaScript; and anything that approves a plan.

## The approval gate

The policy engine infers risk from the plan itself and takes the higher of that
and the author's declared risk — so a plan cannot be marked `risk: low` into
running. Destructive verbs, `DELETE` calls and `fill_secret` all raise it.

Medium and above needs a human:

```bash
$ .venv/bin/qa-copilot validate examples/disable-user.yaml
  "risk": "medium", "requires_approval": true, "can_execute": false
  "next_step": "a human must approve this plan: `qa-copilot approve 8ce194a70f2ca942…`"

$ .venv/bin/qa-copilot approve 8ce194a70f2ca942913a24600050effa --note "reviewed"
```

The fingerprint is a hash of the canonical plan, so approving one plan approves
exactly that plan. Change a selector and the approval no longer applies.

## From a manual test case to a running test

`testcases/` holds manual cases in Markdown, CSV/TSV, Excel, Gherkin, Jira JSON
exports and plain text. Ingestion normalises them, then triages each one:

```bash
$ qa-copilot cases
ID       FORMAT    STEPS RISK    AUTO  TITLE
TC-1002  markdown      3 medium  yes   Admin can disable an active user
TC-9001  markdown      3 low     NO    BAD EXAMPLE — a test case that must not be ...
         BLOCKER: the case states no expected result, so any generated test would assert nothing
         BLOCKER: the test case appears to contain a literal credential
```

Drafting produces a scaffold, never a finished test — it maps what it can read
with confidence and says so about the rest:

```bash
$ qa-copilot draft TC-1003 --environment demo
steps:
- action: authenticate
  capability: browse
- action: navigate
  path: /users
- action: assert
  kind: text
  expected: Access denied

# coverage: 100% of steps mapped
# TODO: step 1: confirm the path '/users' — it was guessed from the wording
# TODO: expected result 'Access is refused' needs an explicit assertion
```

That case is titled "Standard user cannot **manage users**". A naive reader picks
up "manage users" and authenticates as an admin — and the negative test then
passes for entirely the wrong reason. The analyser reads the actor from the
preconditions, notices the case is negative, and picks `browse` instead.

Drafting is **refused outright** for a case containing a literal credential, so
the value never gets copied into a plan, a file, or the conversation.

Reviewed plans go into `plans/` and group into suites:

```bash
qa-copilot draft TC-1003 --environment demo --save
qa-copilot suite authz
```

A suite runs every plan through the same policy gate, so an unapproved
destructive plan comes back `blocked` while the rest still run — and the suite
reports `failed`, never a pass.

## Several people, several apps

Real workflows cross roles and applications: a client submits, a reviewer
approves in another app, the client sees the result. One test can say all of
it:

```
Log in as a client
Go to /form
Click Leave Request
Click Submit
Remember the number next to "Submission ID" as request

In bpm:
    Log in as a reviewer
    Wait up to 2 minutes for "{request}" to appear, refreshing the page

Switch back to the client
Check the page shows "Submitted"
```

Each person gets a browser of their own, so nobody signs in twice. Setup takes
every role's account in one visit, and when a second app shares the first one's
sign-in it offers to reuse those accounts, with nothing typed again. See
[WRITING-TESTS §12–14](docs/WRITING-TESTS.md#12-more-than-one-person).

## In CI

```yaml
- uses: kesav-aot/qa-copilot@v0
  with:
    tests: english-tests/
  env:
    QA_SECRET__DEMO__ADMIN__PASSWORD: ${{ secrets.QA_ADMIN_PASSWORD }}
```

Or `qa-copilot ci` in any other pipeline. JUnit, an HTML report with every
screenshot, flaky-test reporting, and passwords only from the pipeline's secret
store. Tests that change data still need a person's approval, so CI reports
them and does not run them. See **[docs/CI.md](docs/CI.md)**.

## Setup for a real application

```bash
qa-copilot init          # finds your login form in a browser, writes the config
qa-copilot mcp-config                      # connect to Claude Code
qa-copilot mcp-config --desktop --install  # connect to Claude Desktop
```

`init` asks plain questions, opens a real browser to locate the sign-in fields,
takes the password without echoing it, proves it works by signing in, and writes
`config/` and `.env` itself. See **[docs/CONNECT.md](docs/CONNECT.md)**.

<details>
<summary>Or configure it by hand</summary>

1. **Store the secrets.** `secret://demo/admin/password` → env var
   `QA_SECRET__DEMO__ADMIN__PASSWORD`. Switch `config/settings.yaml` to the
   `file` provider for a Fernet-encrypted local vault, or add a Vault/AWS/GCP
   backend in `qa_copilot/secrets/` — it is one `SecretProvider` subclass.
2. **Describe the environment** in `config/environments.yaml`, including the
   login recipe. This is the only place login mechanics are written down.
3. **Describe the identities** in `config/identities.yaml` — capabilities and
   `secret://` references.
4. **Check the wiring:** `.venv/bin/qa-copilot doctor`.
5. **Connect the agent.** Claude Code picks up `.mcp.json`, or install the
   plugin (`.claude-plugin/plugin.json` bundles the MCP server, three skills,
   three subagents, and the credential-guard hook). Antigravity reads the same
   core through `.agents/plugins/qa-copilot/`.

Keep `production` in `policy.blocked_environments`. The engine refuses it before
anything launches.

</details>

## CLI

```bash
qa-copilot                              # where things stand and what to type next
qa-copilot doctor                       # config, secrets and Playwright wiring
qa-copilot identities --environment demo
qa-copilot schema                       # the Test DSL JSON Schema
qa-copilot validate examples/disable-user.yaml
qa-copilot run my-test.txt [--headed] [--open]   # plain English or a DSL plan
qa-copilot report [RUN_ID ...] [--title "..."]   # HTML report; --list shows runs
qa-copilot skills [NAME]                 # the skills, or one in full
qa-copilot check my-test.txt             # what did it understand? runs nothing
qa-copilot words                         # every phrase you can write
qa-copilot approve <fingerprint> [--note "..."]
qa-copilot revoke <fingerprint>
qa-copilot audit --limit 30

qa-copilot cases                        # ingest and triage manual test cases
qa-copilot analyze TC-1002              # one case, with every finding
qa-copilot draft TC-1002 --environment demo [--out f.yaml] [--save]
qa-copilot plans                        # the library and the suites
qa-copilot suite authz [--stop-on-failure]

qa-copilot roles [list|add NAME --environment E --can CAP]  # roles, before or after their accounts
qa-copilot strength english-tests/       # would these tests notice a bug? breaks the
                                         # test and the app's data requests, any web app
qa-copilot ci english-tests/ --junit out/junit.xml  # for pipelines; exit 0/1/2
qa-copilot ci-secrets english-tests/     # which secret variables the pipeline needs
qa-copilot --version
```

## Layout

```
qa_copilot/
  plain/        plain English → DSL: grammar, compiler, phrasebook, writer
  report.py     results rendered for a person, not a machine
  htmlreport.py the HTML report, and the record of each run
  skills.py     built-in and project skills, served over MCP
  dsl/          Test DSL — pydantic schema, the stable AI↔execution contract
  ingest/       manual test cases → normalised cases → analysis → draft plans
  library.py    reviewed plans on disk, and named suites
  secrets/      SecretValue + pluggable providers (env, encrypted file)
  identity/     alias/capability → credentials, least-privilege selection
  policy/       risk inference, environment rules, approval store
  executor/     Playwright session, API client, plan runner  ← only code that reveals secrets
                resolver.py — finds an element from an English phrase, at run time
  sanitize/     exact-value + pattern redaction, the egress tripwire
  audit/        append-only scrubbed JSONL
  engine.py     wiring; every model-visible return value leaves through scrub()
  mcp_server.py the MCP tools
  cli.py        the human half — approval lives here and nowhere else

config/         environments, identities, policy, suites
english-tests/  sample plain-English tests
testcases/      sample manual test cases in every supported format
plans/          the plan library
examples/       three runnable plans
demo_app/       throwaway target application
skills/ agents/ rules/ hooks/   Claude plugin content, shared with Antigravity
docs/           threat model
```

## Tests

```bash
.venv/bin/python -m pytest -q
```

The suite asserts the security properties directly, not just the happy path:
`SecretValue.reveal()` raises outside the executor; identity views contain no
`secret://`; a wrong password fails closed without echoing itself; the audit log
records the alias and never the value; the egress guard discards a payload when
the sanitiser is sabotaged; no forbidden tool name exists on the MCP surface;
ingestion refuses a path outside its directory; a plan name cannot become a
path traversal; and a test case containing a credential is never drafted.

The security modules are also mutation-tested on every pull request: small
bugs are planted in the sanitiser, the policy engine, the identity broker and
the secret store, and the build fails if the tests catch fewer of them than
`mutation-baseline.json` records. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Docs

- **[docs/CONNECT.md](docs/CONNECT.md)** — point it at your own application and
  wire it into Claude Code. Ten minutes, no YAML.
- **[docs/WRITING-TESTS.md](docs/WRITING-TESTS.md)** — for the QA engineer who
  will write the tests. No jargon, no code. Start here if that is you.
- **[docs/MANUAL-TESTING.md](docs/MANUAL-TESTING.md)** — verify all of this
  yourself by hand, including a section on deliberately trying to break the
  secret boundary.
- **[docs/CI.md](docs/CI.md)**: run the tests in GitHub Actions, GitLab,
  Jenkins or anything else.
- **[docs/RELEASING.md](docs/RELEASING.md)**: how a labelled pull request
  becomes a release.
- **[docs/ROADMAP.md](docs/ROADMAP.md)**: what was planned, what was built,
  and what still needs a decision.
- **[docs/THREAT-MODEL.md](docs/THREAT-MODEL.md)** — where the claim holds, where
  it is defence in depth, and where it does not hold at all.

## Status

Built: plain-English tests with runtime element resolution, secure login, the
policy gate, sanitised reporting, automatic screenshots and HTML reports,
drag and drop, skills served over MCP (including a team's own and one for
formsflow), test-case ingestion from six formats, drafting
with gap analysis, the plan library, suites, several accounts per setup,
several people and apps per test, a CI command and GitHub Action, test-strength
checks, mutation testing of the security modules, and release on a labelled
merge.

Not yet built: the test-data broker (creating and reserving fixtures on demand),
non-Playwright adapters, and live Jira/TestRail/Zephyr connectors — ingestion is
file-based for now.

## License

MIT. See [LICENSE](LICENSE).
