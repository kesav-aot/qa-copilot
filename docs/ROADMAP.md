# Roadmap: several accounts, connected apps, CI/CD, mutation testing, open-source release

Status: **built, except what needs an owner's decision.** The sections below
are the design as planned; [What was built](#what-was-built) at the end says
where the build differs and what is still open.

It covers five requests:

| # | Request | From | What it means in one line |
|---|---|---|---|
| 1 | Add several logins during setup | a user | One setup visit configures every role an app has |
| 2 | Connected apps | a user | One test can act in app A and check the result in app B |
| 3 | CI/CD | senior | Our tests run on every PR, and users can run their suites in their pipelines |
| 4 | Mutation testing | senior | Prove our tests catch bugs, and tell users when *their* tests catch nothing |
| 5 | Autonomous open-source release | senior | A merged PR can become a published release without anyone running commands |

Request 1 needs two pieces of work: **several accounts in setup** and
**several roles in one test**. A team with several roles wants both, since a
formsflow test usually goes client submits → reviewer approves → client sees
the result.

Every section ends with what it means for the one claim this product makes:
**a credential never enters the model's context.** A feature that weakens that
claim is not worth having.

---

## Where things stand today

Found by reading the code, not assumed:

- **Setup makes one environment and one account per visit.** If you try to add
  a second account to an environment that already exists, it is refused
  (`setup/wizard.py`: *"There is already an environment called…"*). So today
  a second role means a second setup under a different environment name.
- **The sign-in recipe expects every account to land on the same page.**
  `success_url_contains` is recorded from the first account
  (`wizard.py`, checked in `executor/browser.py:349`). A role that lands
  somewhere else after sign-in would be reported as a failed sign-in.
- **A test has one browser session.** A second "Log in as" in the same test
  reuses the first user's cookies, so on most apps the sign-in page redirects
  straight into the app and the second sign-in fails.
- **A test targets one environment** (`TestPlan.environment`). It cannot act in
  two applications.
- **A test cannot carry a value forward.** There is no way to read a submission
  number in one place and search for it in another.
- **Waiting is short.** `wait_for` allows at most 120 s and never reloads the
  page, so a change that reaches another app through a background job cannot
  be waited for.
- **CI:** there is a release workflow and nothing else. The 583 tests do not
  run on pull requests.
- **Approvals are local on purpose.** `.gitignore` says *"an approval that could
  be committed could be shipped."* A CI runner has no person at a terminal, so
  CI needs its own approval rule (see 3b).
- **There is no LICENSE file.** Without one, nobody may legally use, change or
  share the code, so it is not open source yet.
- **The version is written in four places:** `pyproject.toml`,
  `packaging/mcpb/manifest.json`, `.claude-plugin/plugin.json` and
  `.claude-plugin/marketplace.json`.

---

## 1a. Several accounts in one setup visit

### What the user sees

The setup page becomes three steps instead of one long form:

1. **The app.** Address and sign-in page → *Look at the sign-in page.* This
   is done once per app, however many accounts follow.
2. **The accounts.** A list of account cards, starting with one. Each card has
   a nickname, what it is allowed to do, and the fields the form asked for.
   *+ Add another account* adds a card. Each card is checked by signing in on
   its own, and shows its own result (✓ saved, or ✗ and why). One wrong
   password does not throw away the other accounts.
3. **Done.** A summary of every account, as the aliases the assistant will see.

There is also a new entry point at the top of the page: **Add accounts to an app
you have already set up.** You pick the app from a list. Its sign-in form is
already known, so you go straight to step 2. This replaces "run setup again
with a different environment name".

### Role presets

Typing capabilities by hand for every role is where people get stuck. The
account card gets a *Role* dropdown that fills the capabilities in:

- **Generic:** Admin, Standard user, Read-only.
- **formsflow** (offered when the sign-in page is Keycloak and the app looks
  like formsflow): Designer (`design_forms`), Reviewer (`review_tasks`),
  Client/submitter (`submit_forms`), Admin. These match the `qa-formsflow` skill.

The capabilities stay editable. The preset only saves typing.

### Roles defined once for the team, passwords filled in by each person

A team lead often knows the roles but not everyone's passwords. They can commit
`config/identities.yaml` with the roles and **no secrets**. The existing
*Accounts waiting for credentials* section of the setup page already lists
accounts like that, and each tester fills in only their own passwords, which
stay on their machine. This needs no new mechanism, just documentation and a
`qa-copilot roles add` command, so the lead never edits YAML by hand.

There will be **no CSV or spreadsheet import of passwords.** A file of passwords
gets emailed, committed and left in Downloads. Importing role names and
capabilities from a spreadsheet is fine, because it holds no secret.

### Changes in the code

- Split `run_wizard` into three functions: **discover** (find the form),
  **verify account** (sign in with one set of details), and **write**. Today
  they are one function, which is why an existing environment can only be
  refused.
- `writer.py`: add `add_identity(environment, …)`, which writes an account
  without touching `environments.yaml`.
- `webui.py`: a `/accounts` endpoint that takes several cards and verifies them
  one after another in **one** browser (a fresh context per account). Return a
  result for each card. Reuse `_verify_login`, which `fill_existing` already
  uses for the same purpose.
- **Fix the sign-in success check.** Move the landing page from the
  environment's recipe to the account (`identity.landing_path`, optional). For
  the environment, success means *"left the sign-in page, with no error
  shown"*, which holds for every role. Recipes that already have
  `success_url_contains` keep working.

### Secret-blind check

The same path as today. Each value goes from the browser on this machine into
`.env` inside the setup process, is never returned by an endpoint, and is
cleared from memory after use. The new endpoint returns a list of
`{alias, state, detail}`, built field by field and never copied from the
request, so a value cannot leak through an echoed field. The test that already
checks `public_status` gets a sibling test for the list.

**Rough size:** 4–5 days, including tests.

---

## 1b. Several roles in one test

### What the test author writes

```
# A submitted form reaches the reviewer and comes back approved
Environment: formsflow

Log in as a client
Go to /form
Click "Leave request"
Fill in "Days" with "3"
Click Submit
Remember the text of "Submission ID" as request

Log in as a reviewer
Go to /task
Click the task for {request}
Click Approve

Switch to the client
Go to /form/submissions
Check the row for {request} shows "Approved"
```

### How it works

- **One browser context per person.** The first time a test says
  `Log in as X`, X gets a fresh context: separate cookies and storage, like a
  separate browser profile. Saying `Switch to X` later brings that context back
  **without signing in again**, so the client is still signed in at the end.
- The step list and the report show **who did each step**, and every
  screenshot is labelled with that person.
- `Log out` stays available for tests that are about signing out.
- A test with a single `Log in as` behaves exactly as it does today.

The DSL gets an `actor` field on steps (optional, default: whoever signed in
last) and a `switch_actor` step. The plain-English grammar gets
`Switch to <who>` and `As <who>, <step>`.

### Secret-blind check

No new path to a secret. Each context fills the recipe's own fields. Masking
of password fields and typed-secret fields applies to each context's
screenshots, and a test will prove that a second account's password is masked
too.

**Rough size:** 4–5 days.

---

## 2. Connected applications

Two different situations, and setup supports both:

| Situation | Example | Accounts |
|---|---|---|
| **Shared sign-in** | formsflow web, its BPM (Camunda) and analytics (Redash) all use one Keycloak | The same accounts work in every app |
| **Separate sign-in** | An ordering site and a separate warehouse app | Each app has its own accounts |

### 2a. Setup: describe the apps once

After the first app is set up, the page offers **+ Add a connected app**:

1. Address of the connected app → the page looks at its sign-in form.
2. **The effort saver:** if that form is on the same sign-in host as an app
   that is already set up (the same Keycloak realm, for example), the page says
   so: *"This uses the same sign-in as **web**. Use the same accounts?"* With
   *Yes*, no credentials are asked for at all. Setup signs in once with an
   existing account to prove it works, and adds the new app to those accounts.
3. With *No*, or for a different sign-in host, you go to the account cards
   from 1a.

The result in config:

```yaml
# config/environments.yaml
environments:
  web:       { base_url: https://forms.qa.example, group: formsflow, login: {…} }
  bpm:       { base_url: https://bpm.qa.example,   group: formsflow, login: {…} }
  analytics: { base_url: https://insight.qa.example, group: formsflow, login: {…} }

# config/identities.yaml: one set of secrets, three apps
identities:
  REVIEWER_USER:
    capabilities: [review_tasks]
    username_ref: secret://formsflow/reviewer/username
    password_ref: secret://formsflow/reviewer/password
    environments: [web, bpm, analytics]
```

`group` is a label for the people reading the config and for policy (below).
Sharing accounts is expressed the way it is today: one identity listing several
environments.

### 2b. Tests that cross apps

```
# Approving a request starts the BPM process and shows in analytics
Environment: web

Log in as a reviewer
Go to /task
Click Approve for {request}

In bpm:
  Go to /camunda/app/cockpit
  Wait up to 2 minutes for "Leave approval" to appear, refreshing the page

In analytics:
  Go to /dashboards/leave
  Check the page shows "1 approved"
```

New pieces:

- **`In <app>:`**: the following steps run against that app's address. With
  shared sign-in the browser is already signed in through the identity
  provider, so the app opens signed in. With separate sign-in, `Log in as`
  inside the block uses that app's recipe.
- **`Remember … as <name>` and `{name}`**: carries a value (a submission
  number, an order ID) from one app to another. These are page text, never
  secrets, and they still pass through the sanitiser.
- **`Wait up to N minutes for … , refreshing the page`**: for changes that
  arrive through a background job. It polls on an interval and the limit is
  configurable (default cap 10 minutes). The report says how long the wait
  actually took, which shows when the integration is getting slower.
- **Checks through an API**: `api_request` takes an `environment`, so a test
  can confirm a record exists in the other system without opening its UI.

### 2c. Less effort for users

- The skills (`qa-write-test`, `qa-formsflow`) learn the cross-app phrases, so
  a request like *"check that approving in web shows up in analytics"* produces
  this test directly.
- `list_environments` returns each app's `group`, so the assistant can see
  which apps are connected without being told.
- A **ready-made formsflow template**: setup can create `web`, `bpm` and
  `analytics` in one go from a single Keycloak address.

### Secret-blind check

This is the riskiest change in the document, because it moves credentials
across hosts. Rules:

- A credential is typed only into the sign-in recipe of an environment that is
  listed in **that identity's** `environments`. A cross-app test cannot send
  web's password to an app the identity was not set up for. This is enforced
  in the executor, not the grammar.
- The policy check runs on **every** environment a test touches. One blocked
  environment (production) blocks the whole test.
- "Same sign-in" is offered only when the sign-in **host** matches. It is never
  guessed from the app's name.

**Rough size:** 7–8 days (setup 3, test steps 3, waits/variables/skills 2).

---

## 3. CI/CD

### 3a. For this repository (do first, it protects everything else)

A `ci.yml` workflow on every pull request and every push to `main`:

| Job | What | Why |
|---|---|---|
| tests | `pytest` on Ubuntu, macOS, Windows × Python 3.11 / 3.13 | Many recent fixes were Windows-only (launcher, CreateProcess, Python discovery) |
| leak proof | `scripts/demo.py` | Its last step greps everything the "model" received for the demo credentials. That is the product claim, so it gates every PR |
| bundle | `build_mcpb.py` + `check_mcpb.py` | Catches a broken extension before release day, not on it |
| lint | `ruff` | Cheap |

Playwright's browser is cached between runs. Make these required checks on
`main` through branch protection.

**Rough size:** 1 day.

### 3b. For users: run your suites in your pipeline

**A `qa-copilot ci` command** built for pipelines:

```bash
qa-copilot ci --suite smoke --environment staging \
  --junit results.xml --report-dir qa-report
```

- Runs plain-English tests and saved plans together, headless.
- Writes **JUnit XML**, which GitHub, GitLab, Jenkins and Azure DevOps all
  display natively, plus the usual HTML report with screenshots.
- Exit codes a pipeline can use: `0` passed, `1` a test failed, `2` a test
  was blocked by policy or setup is broken. "Blocked" is never treated as
  "passed".
- `--retries 1` reruns a failed test once. A test that passes on retry is
  reported as **flaky**, never quietly as passed.
- On GitHub it also writes a summary table to the job page.

**Secrets in CI already work.** The `env` provider reads
`QA_SECRET__WEB__REVIEWER__PASSWORD` and similar names. These become CI
secret variables. `qa-copilot ci-secrets` prints the variable **names** each
suite needs (never values), so the user knows exactly what to add to the CI
secret settings.

**Preview environments** have a new address on every PR:
`--base-url staging=https://pr-123.preview.example`. To stop a pipeline from
typing real credentials into an arbitrary host, an override is accepted only
if it matches `policy.allowed_hosts` (for example `*.preview.example`) in
`settings.yaml`.

**A GitHub Action**, `kesav-aot/qa-copilot-action@v1`:

```yaml
- uses: kesav-aot/qa-copilot-action@v1
  with:
    suite: smoke
    environment: staging
  env:
    QA_SECRET__STAGING__ADMIN__USERNAME: ${{ secrets.QA_ADMIN_USERNAME }}
    QA_SECRET__STAGING__ADMIN__PASSWORD: ${{ secrets.QA_ADMIN_PASSWORD }}
```

It installs QA Copilot, caches the browser, runs the suite, and uploads the
report as a build artifact. Typical use: run after every deploy to staging
(`deployment_status` or `workflow_run`). GitLab CI and Jenkins get a
copy-paste example in `docs/CI.md`. Templates for them come later if users
ask.

### The approval question (needs a decision)

Plans of medium risk and above need a human approval, and approvals are kept
local on purpose. A pipeline has nobody at the terminal. Options:

| Option | How it works | Trade-off |
|---|---|---|
| **A. Low risk only in CI** | CI runs low-risk tests. Medium and above are reported as *needs approval* and fail the job | Safest. Destructive flows are never run automatically |
| **B. Reviewed approval list** | `config/ci-approvals.yaml` lists plan fingerprints. Changes to that file require a CODEOWNERS review. Honoured only when `QA_COPILOT_CI=1` | Destructive tests can run in CI, and each approval is a reviewed PR. Weakens the "never committed" rule into "committed only through review" |
| C. Approve everything in CI | — | Not offered. It removes the gate |

**Recommendation: A now, B when a team actually needs destructive tests in
CI.** The fingerprint rule stays in both. Changing one step in a plan
invalidates its approval.

### Secret-blind check

CI logs are a new place a value could leak. A test will run `qa-copilot ci` with
known fake secrets and grep stdout, stderr, the JUnit file and the HTML report
for them, the same proof `demo.py` gives for the model's side.

**Rough size:** 5–6 days (command + JUnit 2, action 1, base-URL guard 1,
docs and examples 1–2).

---

## 4. Mutation testing (two features)

### 4a. For our own code: do the 583 tests actually catch bugs?

Mutation testing makes many small changes to the source code, for example
`>=` → `>`, `True` → `False`, or deleting a line. It runs the tests against
each change. A change that leaves every test passing is a **surviving mutant**:
a bug the tests would not notice.

- Tool: **mutmut** (Python, mature, works with pytest).
- **Start with the security modules**: `sanitize/`, `policy/`, `identity/`,
  `secrets/`, and the egress guard in `engine.py`. A surviving mutant there
  means a way to leak a secret or skip an approval that no test would catch.
  Then `plain/` (grammar, compiler) and `executor/resolver.py`.
- Runs **nightly and on demand**, not on every PR. It takes too long
  (hundreds of mutants × the test suite).
- First run sets a **baseline score** per module. After that, the release gate
  (section 5) requires the security modules to stay at or above their
  baseline. Each surviving mutant in a security module becomes an issue.

**Rough size:** 2–3 days (setup, baseline, first round of missing tests).

### 4b. For users' tests: "Would this test notice if something broke?"

A test that always passes is worse than no test, because it gives false
confidence. QA Copilot already runs tests, so it can check them the same way:
it changes the **test**, not the app, and expects each change to make it fail.

```console
$ qa-copilot mutate english-tests/admin-user-management.txt

Admin can disable a user                     strength 3/5
─────────────────────────────────────────────────────────
  ✓ caught    expected "disabled" changed to "zq-not-there"
  ✓ caught    skipped "Click Disable for Rae Rivera"
  ✓ caught    signed in as STANDARD_USER instead of ADMIN_USER
  ✗ MISSED    skipped "Go to /users"
              The test still passed without opening the page. The check
              "page shows disabled" may be matching text that is on every
              page. Check something only /users shows.
  ✗ MISSED    did not sign in at all
              The test passed with nobody signed in, so it does not prove
              the page is protected.
```

Kinds of change, each with a plain-English explanation of what a miss means:

| Change | If the test still passes, then… |
|---|---|
| Change an expected text to nonsense | the check matches something that is always there |
| Skip one action (click, fill, choose) | nothing checks what that action did |
| Sign in as a **less privileged** account | the test does not prove the permission (important once roles from 1b exist) |
| Do not sign in | the test does not prove the page is protected |
| Flip "shows" ↔ "does not show" | the check passes either way |

Plus a free **static check** with no run: `check_plain_test` warns about a test
with no checks at all, or a test whose only check is the URL.

Exposed as `qa-copilot mutate` and an MCP tool `check_test_strength`. The
result goes into the HTML report. In CI, run it nightly, never per PR.

**Cost:** every change is a full browser run. Default cap: 10 changes per
test, run in parallel contexts.

**Safety rules (non-negotiable):**

- A change may **remove** a step, **change an expected value**, or **swap in a
  less privileged account**. It never **adds** an action.
- Tests that need approval (medium risk and above) are **not mutated by
  default**. Skipping one step before a *Delete* can change which row gets
  deleted. Mutating such a test needs its own approval
  (`qa-copilot approve --mutation <fingerprint>`).
- The usual environment policy applies. Production is never touched.

**Rough size:** 6–7 days.

---

## 5. Autonomous open-source release

### Before anything is published (decisions, not code)

1. **Ownership.** The repo is under a personal account (`kesav-aot`). If the
   code was written as AOT Technologies work, the company must agree to open
   source it, and it should probably move to the `AOT-Technologies`
   organisation, next to `forms-flow-ai`. **Settle this first.**
2. **License.** There is none. Apache-2.0 matches forms-flow-ai and includes a
   patent grant. MIT is the simpler alternative.
3. **Open-source files:** `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md` (how to
   report a vulnerability privately, which matters for a tool that handles
   credentials), `CODE_OF_CONDUCT.md`, `CODEOWNERS`, issue and PR templates,
   Dependabot.
4. **History check.** Before making the repo public, scan the full git history
   for secrets (gitleaks or trufflehog), not just the current files.
5. **PyPI name.** Check that `qa-copilot` is free on PyPI.

### The pipeline

```
PR merged to main with a release label (release:patch / minor / major)
  │
  ├─ gates: CI from 3a on all OSes · demo leak proof · mutation score of
  │         security modules ≥ baseline (4a) · check_mcpb
  │
  ├─ scripts/bump_version.py   writes the new version into all four files
  ├─ commit + tag vX.Y.Z
  ├─ build: wheel + sdist + .mcpb
  ├─ provenance attestation + SBOM for each file
  ├─ publish: PyPI (Trusted Publishing, no stored token) · GitHub Release
  │           (notes written from the merged PR titles) · plugin marketplace
  │           entry (same commit) · the GitHub Action's v1 tag
  └─ smoke: install from PyPI in a fresh runner, run `qa-copilot doctor`
```

**Why a label and not commit messages?** Tools like release-please and
semantic-release work out the version from commit messages written as
`feat: …` / `fix: …`. This repo's commits are plain sentences, which read
better. A label on the PR keeps that style, and **choosing the label is the one
human decision** in the release. Everything after it is automatic. A PR with no
release label merges without a release.

**Fully autonomous** (a scheduled weekly patch release whenever `main` changed
and every gate is green) is possible later. I suggest earning trust with the
label version first.

**Rolling back:** yank the PyPI version, mark the GitHub release as a
pre-release, and point the marketplace at the previous version. This goes into
`docs/RELEASING.md`.

**Rough size:** 3–4 days, after the decisions above.

---

## Order of work

| Step | What | Rough size | Why in this order |
|---|---|---|---|
| 0 | CI for this repo (3a) · decide ownership and license | 1 day | Every later change gets tested on all three OSes from day one |
| 1 | Several accounts in setup (1a) | 4–5 days | The direct user request, and the base for 1b and 2 |
| 2 | Several roles in one test (1b) | 4–5 days | Needed for real formsflow flows |
| 3 | Connected apps (2) | 7–8 days | Builds on 1a's setup split and 1b's contexts |
| 4 | Mutation testing of our code (4a) | 2–3 days | Hardens the security modules before CI use widens |
| 5 | CI for users (3b) | 5–6 days | Needs a stable feature set to pin a v1 action to |
| 6 | Release automation (5) | 3–4 days | Releases everything above |
| 7 | Test-strength check for users (4b) | 6–7 days | Most useful once roles exist, since swapping a role is the strongest change |

About **7 weeks** for one person in total. Steps 4 and 6 can run in parallel
with steps 1–3 if a second person is available.

These sizes are estimates from reading the code, not measurements. Step 3 is
the most likely to grow, because every SSO setup redirects a little
differently.

---

## Decisions needed

| # | Decision | Who | Suggested |
|---|---|---|---|
| 1 | Who owns the code, and may it be open-sourced? | senior / AOT | Move to AOT-Technologies |
| 2 | License | senior | Apache-2.0 |
| 3 | Approvals in CI | senior | Option A (low risk only) for now |
| 4 | Release trigger | senior | PR label |
| 5 | Mutation cost: nightly only, or also before release? | senior | Nightly, and as a release gate for the security modules |
| 6 | formsflow template in setup (web + bpm + analytics in one go)? | product | Yes. It is the main user base |

---

## What was built

| # | Piece | Where | Docs |
|---|---|---|---|
| 1a | Several accounts in one setup visit; add accounts to an app later; declare a role before its account exists | `setup/accounts.py`, `setup/webui.py`, `qa-copilot roles` | [WRITING-TESTS §12](WRITING-TESTS.md#12-more-than-one-person) |
| 1b | Several people in one test, a browser each (`Switch to`); a landing page per account | `executor/browser.py`, `executor/runner.py` | same |
| 2 | Several apps in one test (`In bpm:`, `Switch to the bpm app`); `Remember … as {name}`; waits of up to 10 minutes with refreshing; setup offers to reuse accounts when apps share a sign-in | `plain/compiler.py`, `setup/accounts.py` (`link_app`) | [WRITING-TESTS §13–14](WRITING-TESTS.md#13-more-than-one-app) |
| 3a | CI for this repository: tests on 3 OSes × 2 Pythons, the leak-proof demo, bundle and version checks, mutation gate, and the action run against the demo app | `.github/workflows/ci.yml` | [CONTRIBUTING](../CONTRIBUTING.md) |
| 3b | CI for users: `qa-copilot ci`, `qa-copilot ci-secrets`, a GitHub Action, JUnit, a step summary, retries with flaky reporting, preview URLs limited by `policy.allowed_hosts` | `ci.py`, `action.yml` | [CI.md](CI.md) |
| 4a | Mutation testing of the security modules, with a recorded baseline that may only rise | `pyproject.toml` `[tool.mutmut]`, `scripts/mutation_gate.py`, `mutation-baseline.json` | [CONTRIBUTING](../CONTRIBUTING.md) |
| 4b | Test strength for users: `qa-copilot strength` and the `check_test_strength` tool. Breaks the test, and the app's data requests from the browser, so it works on any web app in any language | `strength.py`, `executor/faults.py`, action input `strength` | [WRITING-TESTS §15](WRITING-TESTS.md#15-would-this-test-notice-a-bug) |
| 5 | Release when a PR labelled `release:patch`, `release:minor` or `release:major` is merged | `.github/workflows/release-on-merge.yml`, `scripts/bump_version.py` | [RELEASING.md](RELEASING.md) |

**Where the build differs from the plan**

- **Mutation testing runs on every pull request**, not nightly. The security
  modules take seconds to mutate, so there was no reason to wait. All five are
  at 100%, and the baseline is 100%, so any new code in them must come with
  tests that kill its mutants. The few mutants that cannot change behaviour
  (two spellings of one codec, for example) are marked `# pragma: no mutate`
  with the reason beside them. Killing the survivors found one real bug: the
  last-chance output check read `repr()` of a payload, where a backslash is
  doubled, so a password containing `\` would have slipped past it.
- **Mutation testing for users breaks the app as well as the test.** Mutating
  an application's source needs its code and a tool per language. Instead, the
  strength check answers the page's own data requests with an error or with
  nothing, in the test browser. That works for any web app, and a broken
  request never reaches the server.
- **Approvals in CI follow Option A.** Tests that change data are reported as
  needing approval (exit code 2) and are not run. Nothing was added that lets
  a pipeline approve them.
- **Test strength is not offered for tests that need approval.** Skipping the
  step before a Delete can change what gets deleted.
- **Test strength only swaps a named account for one with strictly fewer
  rights.** An account with *different* rights (an admin for a shopper) may
  rightly see the same page, and reporting that as a missed bug was a false
  alarm.
- **No one-shot formsflow template** (web, bpm and analytics in one form).
  Setup recognises formsflow, offers its roles, and offers to reuse accounts
  when the second app shares Keycloak, which covers most of it with one extra
  click per app.
- **No CODE_OF_CONDUCT** was added. SECURITY.md, CONTRIBUTING.md, CODEOWNERS, a
  PR template, an issue template and Dependabot were.

**Still open: these need an owner, not code**

1. **Ownership and LICENSE** (decisions 1 and 2). The release workflow refuses
   to run without a LICENSE file. Note that `.claude-plugin/marketplace.json`
   already says `"license": "MIT"`, which should match whatever is chosen.
2. **PyPI.** Publishing is off until a trusted publisher is set up on PyPI and
   the repository variable `PUBLISH_TO_PYPI` is `true`. See
   [RELEASING.md](RELEASING.md).
3. **Branch protection.** The release job pushes a version commit and a tag to
   `main`; branch protection has to allow that (see RELEASING.md).
4. **The old manual `release.yml`** still exists. Remove it once a labelled
   release has gone through, or keep it as a fallback.
