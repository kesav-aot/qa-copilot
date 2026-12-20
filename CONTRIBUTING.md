# Contributing

Thank you for helping. A few things make a change easy to accept.

## Set up

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,demo]"
.venv/bin/playwright install chromium
.venv/bin/python -m pytest -q
```

The tests drive a real browser against `demo_app/`, so they need the
browser installed. A full run takes a few minutes.

## What every change keeps true

- **No credential reaches the model.** If your change returns anything new
  from an MCP tool, the CLI, a report or a pipeline file, add a test that
  greps it for the demo credentials (see `tests/test_ci.py` for the pattern).
- **No new way to approve.** Approval is a person running
  `qa-copilot approve`. Nothing the model or a pipeline can call may grant it.
- **The security modules do not get weaker.** CI runs mutation testing on
  `sanitize/`, `policy/`, `identity/` and `secrets/`, and fails if any of them
  catches fewer deliberate bugs than `mutation-baseline.json` records. All
  five are at 100%, so new code in them needs tests that kill its mutants:
  run `mutmut run && python scripts/mutation_gate.py` and `mutmut show <name>`
  for any survivor. A mutant that cannot change behaviour (two spellings of
  one codec, say) may be marked `# pragma: no mutate` with the reason on the
  same line. Never mark one just to make the gate pass.

## Writing

Error messages and docs are read by QA engineers who may not write code.
Say what happened and what to do next, in plain words. A message that only
says "not found" is a bug.

## Pull requests

CI runs on macOS, Windows and Linux; much of this tool's history is
Windows-only fixes, so please do not skip that job. To release a merged
change, a maintainer adds a `release:patch`, `release:minor` or
`release:major` label — see [docs/RELEASING.md](docs/RELEASING.md).
