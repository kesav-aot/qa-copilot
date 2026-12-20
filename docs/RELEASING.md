# Releasing

A release is a merged pull request with a label on it. Nobody runs a command.

| Label | From 0.4.1 to | Use for |
|---|---|---|
| `release:patch` | 0.4.2 | fixes |
| `release:minor` | 0.5.0 | new features that change nothing for existing users |
| `release:major` | 1.0.0 | anything that makes an existing test, config or pipeline stop working |

A pull request with none of these merges without releasing anything. If two are
added, the biggest wins.

## What happens after the merge

`.github/workflows/release-on-merge.yml`, in order. Each step runs only if the
one before succeeded.

1. **Every gate in `ci.yml` runs again on the merged code**: the tests on three
   operating systems, the leak-proof demo, the bundle check, the mutation gate
   and the GitHub Action against the demo app. A release is never built from
   code that has not passed all of them.
2. **No LICENSE, no release.** Without one the code is not open source,
   whatever the README says, so the job stops here.
3. **The version is bumped in all four places** (`pyproject.toml`,
   `packaging/mcpb/manifest.json`, `.claude-plugin/plugin.json`,
   `.claude-plugin/marketplace.json`) by `scripts/bump_version.py`, which then
   checks that they agree.
4. **A commit `Release vX.Y.Z` and the tag `vX.Y.Z`** are pushed to `main`.
5. **The wheel, the sdist and the Claude Desktop extension (`.mcpb`)** are built
   from that commit, and each gets a provenance attestation, so anyone can check
   that a download came from this workflow:
   `gh attestation verify <file> --repo kesav-aot/qa-copilot`.
6. **PyPI**, only if publishing is switched on (below).
7. **A GitHub release** with those files, install notes, and release notes
   written from the merged pull requests' titles. Good PR titles are good
   release notes.
8. **The major tag** (`v0`, later `v1`) moves to the new release, so pipelines
   using `kesav-aot/qa-copilot@v0` pick it up.
9. **A smoke test** downloads the wheel from the release onto a clean machine,
   installs it, runs it and checks it reports the new version.

## One-time setup

These are done once, by someone with admin rights on the repository.

### 1. Labels

Create the three labels (`release:patch`, `release:minor`, `release:major`)
under *Issues → Labels*, or:

```bash
gh label create release:patch --color 0e8a16 --description "Release a fix version on merge"
gh label create release:minor --color 1d76db --description "Release a feature version on merge"
gh label create release:major --color b60205 --description "Release a breaking version on merge"
```

### 2. A LICENSE

The owner's decision: who owns the code, and which license. Add the file to the
repository root. Make `"license"` in `.claude-plugin/marketplace.json` say the
same thing (it currently says `MIT`).

### 3. Letting the release job push to `main`

The job pushes the version commit and the tag as `github-actions[bot]`. If
`main` is protected (it should be), allow that:

- **Rulesets** (*Settings → Rules → Rulesets*): add *GitHub Actions* to the
  bypass list of the rule that protects `main`, or
- **Classic branch protection**: tick *Allow specified actors to bypass
  required pull requests* and add the GitHub Actions app.

Also check *Settings → Actions → General → Workflow permissions* allows
*Read and write*.

Without this, step 4 fails and nothing is published.

### 4. PyPI (optional)

Publishing to PyPI uses Trusted Publishing: PyPI trusts this workflow directly,
and no token is stored anywhere.

1. On pypi.org, under *Your account → Publishing*, add a pending publisher:
   owner `kesav-aot`, repository `qa-copilot`, workflow
   `release-on-merge.yml`, environment left empty.
2. In the repository, *Settings → Secrets and variables → Actions →
   Variables*, add `PUBLISH_TO_PYPI` = `true`.

Until both are done, releases go to GitHub only. Turning PyPI on later needs no
change to the workflow.

## When something goes wrong

- **It failed before step 4** (gates, LICENSE): nothing was published. Fix it
  and merge another pull request with the label.
- **It failed after the tag was pushed**: the version is taken. Do not delete
  and reuse a tag that anyone may have fetched; fix the problem and release the
  next patch version.
- **A bad release went out**: on GitHub, mark the release as a pre-release or
  delete it. On PyPI, *yank* it (it stays installable for anyone who pinned it,
  but nobody gets it by default). Then release the fix as the next patch, which
  also moves the major tag past the bad one.
- **Everyone on `@v0` got a breaking change**: that change needed
  `release:major`. Move the major tag back by hand
  (`git tag -f v0 v0.X.Y && git push -f origin v0`), then release it again as
  a major version.

## The old manual workflow

`.github/workflows/release.yml` still exists and can be run by hand from the
Actions tab. Remove it once a labelled release has gone through, or keep it as
a fallback.
