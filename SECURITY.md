# Security

QA Copilot handles test-account credentials, and its one claim is narrow: a
credential configured in the secret store never enters the model's context.
[docs/THREAT-MODEL.md](docs/THREAT-MODEL.md) says exactly where that holds.

## Reporting a vulnerability

**Please do not open a public issue.** Use GitHub's private reporting
instead: the **Security** tab of this repository → **Report a vulnerability**.

Especially wanted:

- any way for a credential to reach a tool response, a report, a screenshot,
  the audit log, a pipeline log or a JUnit file;
- any way for the model to approve a plan, or run one that needs approval;
- any way to make the executor type a credential into a host other than the
  sign-in form configured for that account.

You should get a first answer within a week. Fixes for a confirmed issue are
released through the normal release pipeline, with credit if you want it.

## Supported versions

Only the latest release gets security fixes.
