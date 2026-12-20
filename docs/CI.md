# Running tests in CI

QA Copilot runs the same tests in a pipeline that you run on your machine,
with the same rule: no password is ever written in a test or a config file. In
CI, the passwords come from the pipeline's own secret store.

## What the pipeline needs

1. **The tests and the config folder** in the repository: `english-tests/`
   (or wherever yours are), `config/settings.yaml`, `config/environments.yaml`,
   `config/identities.yaml`. These name accounts but never hold their passwords.
2. **One secret variable per credential.** To list exactly which ones:

   ```bash
   qa-copilot ci-secrets english-tests/
   ```

   ```
   Add these as secret variables in your pipeline (names only - the values
   are the test accounts' credentials):

     set      QA_SECRET__DEMO__ADMIN__USERNAME                  (ADMIN_USER)
     set      QA_SECRET__DEMO__ADMIN__PASSWORD                  (ADMIN_USER)
   ```

   It prints names only, and says `set` or `MISSING` for each one in the
   current shell, so it also works as a pre-flight check inside the pipeline.

3. **A browser.** `python -m playwright install --with-deps chromium`.

## GitHub Actions

```yaml
name: UI tests
on: [pull_request]

jobs:
  qa:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: kesav-aot/qa-copilot@v0
        with:
          tests: english-tests/
          retries: 1
        env:
          QA_SECRET__DEMO__ADMIN__USERNAME: ${{ secrets.QA_ADMIN_USERNAME }}
          QA_SECRET__DEMO__ADMIN__PASSWORD: ${{ secrets.QA_ADMIN_PASSWORD }}
```

`@v0` follows the newest 0.x release; it becomes `@v1` at 1.0. Pin a full
version (`@v0.5.0`) if you want nothing to change under you.

The action installs QA Copilot and Chromium (cached between runs), runs the
tests, writes a summary table on the run's page, and uploads the HTML report
with every step's screenshot as an artifact.

| Input | What it does |
|---|---|
| `tests` | Test files or folders, space separated. |
| `suite` | Suite names from `config/suites.yaml`, instead of or as well as `tests`. |
| `environment` | Environment for English tests that do not name one. |
| `base-url` | `ENV=URL`: point an environment at a preview deploy (see below). |
| `retries` | Rerun a failed test this many times. A pass on retry is reported as **flaky**. |
| `fail-on-flaky` | `true` to fail the job on a flaky test too. |
| `strength` | `report` or `enforce`: after the tests pass, check they would notice a bug (see below). Default `off`. |
| `config` | The config folder, default `config`. |
| `working-directory` | Where the tests and config live, default `.`. |
| `artifact-name` | Name of the report artifact; empty to skip the upload. |

Outputs: `exit-code` and `junit` (the path of the JUnit XML file).

## Any other CI

Everything the action does is one command:

```bash
pip install qa-copilot          # or: pip install git+https://github.com/kesav-aot/qa-copilot
python -m playwright install --with-deps chromium
qa-copilot ci english-tests/ --junit out/junit.xml --report-dir out/ --retries 1
```

**GitLab CI**

```yaml
ui-tests:
  image: python:3.12
  script:
    - pip install qa-copilot
    - python -m playwright install --with-deps chromium
    - qa-copilot ci english-tests/ --junit out/junit.xml --report-dir out/
  artifacts:
    when: always
    paths: [out/]
    reports:
      junit: out/junit.xml
```

Add `QA_SECRET__…` as masked CI/CD variables under *Settings → CI/CD →
Variables*.

**Jenkins**

```groovy
stage('UI tests') {
  steps {
    withCredentials([
      string(credentialsId: 'qa-admin-user', variable: 'QA_SECRET__DEMO__ADMIN__USERNAME'),
      string(credentialsId: 'qa-admin-pass', variable: 'QA_SECRET__DEMO__ADMIN__PASSWORD'),
    ]) {
      sh 'qa-copilot ci english-tests/ --junit out/junit.xml --report-dir out/'
    }
  }
  post { always { junit 'out/junit.xml'; archiveArtifacts 'out/**' } }
}
```

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Every test passed (flaky ones included, unless `--fail-on-flaky`). |
| `1` | A test failed or hit an error: something to look at. |
| `2` | A test could not run at all: it needs approval, it is not valid, or the setup is wrong. Nothing about the app was learned. |

The difference between `1` and `2` matters: `2` is never a product bug, so do
not file one.

## Tests that change data

A test that creates, changes or deletes something needs a person to approve it
before it runs, and that approval belongs to the person's machine: it is
deliberately not stored in the repository. In CI such a test is reported as
needing approval (exit code `2`) together with the command a person would run,
and nothing is executed.

So the pipeline runs the read-only tests, and the ones that change data are run
by a person. If your team decides CI should run them too, that is a policy
decision to make on purpose, not a flag to flip; see
[ROADMAP.md](ROADMAP.md#3-cicd).

## Preview deployments

To test a pull request's preview deploy instead of the usual address:

```bash
qa-copilot ci english-tests/ --base-url "qa=https://pr-142.preview.example.com"
```

The host must match a pattern in `policy.allowed_hosts` in
`config/settings.yaml`, so a pipeline cannot be pointed somewhere arbitrary and
hand it the test accounts' passwords:

```yaml
policy:
  allowed_hosts:
    - "*.preview.example.com"
```

## Flaky tests

With `--retries 1`, a test that fails and then passes is reported as **flaky**
in the summary and in the JUnit file, rather than silently passing. Flaky tests
still pass the job unless `--fail-on-flaky` is given. Either way, look at them:
the usual causes are a fixed `Wait N seconds` where `Wait up to … for … to
appear` belongs, or a check on text that appears before the page has finished.

## Would the tests notice a bug?

A suite that always passes may be checking nothing. With `strength: report`,
after the tests pass, each one is run again with something broken: the test
itself (a wrong expected text, a skipped step, an account with fewer rights),
and the app (each data request the page makes answers with an error, then
with nothing). Whatever a test failed to notice is listed in the job summary.
`strength: enforce` also fails the job when anything was missed.

The app is broken inside the test browser, so this works for any web
application in any language, without its source code, and the broken request
never reaches the server. Each test takes several runs, so enforce it on a
focused suite rather than everything. Outside GitHub:

```bash
qa-copilot strength english-tests/ --max-app 4   # exit 1 when something was missed
```

## What CI never sees

The JUnit file, the summary, the HTML report and the logs go through the same
filter as everything else, which removes any value from the secret store. This
repository's own CI checks that on every run by searching its JUnit output for
the demo passwords.
