# QA Agency — instructions for Claude Code

This repo runs an AI QA agency: a PO agent plans, persona tester agents test client apps, findings are triaged and filed.

- Roles: `agency/roles/po_agent.md`, `agency/roles/tester_agent.md`. Personas: `agency/personas.yaml`.
- One folder per client in `clients/<name>/` (profile, apps matrix, accounts map, scenarios, schedules, context/).
- Runs write to `runs/<client>/<runId>/` (plan, charter, findings, evidence, report).
- Never commit secrets: `.env`, `clients/*/accounts.yaml` are git-ignored. Credentials come from env vars only.
- Only test staging/UAT unless the client config says otherwise. Prefix all test data with `QA-AGENCY-<runId>`, and clean up after.
- When asked "run QA for <client>", act as the PO agent: read the client folder, write the charter, then dispatch.
