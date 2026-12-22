# Huspy written cases

Huspy's H3 Test Repository, imported so the testers can run it. The sheet stays the source of truth.

| File | What it is |
|---|---|
| `*.cases.yaml` | One file per Huspy team. Generated, do not edit |
| `open_questions.yaml` | Questions the product owners have not answered yet. Generated |
| `mapping.yaml` | The import rules: markets, surfaces, what a case needs. Edit this one |

## Update from the sheet
Download the sheet as Excel, then:
```bash
python scripts/import_cases.py --client huspy "~/Downloads/H3 Test Repository _ Real State App.xlsx"
git diff --stat clients/huspy/cases
```
It prints how many cases are new, changed or removed. Case ids come from the product, GIVEN and WHEN text, so moving rows is
safe, and rewording GIVEN or WHEN makes a new case. Tester names and comments are not imported.

## What runs
Settings are in `../apps.yaml` under `cases`. A case runs when:
1. Its state is STAG READY or PROD READY.
2. Its market and surface are in the run. Agent App cases also run on web, except Growth, which lists web separately.
3. Everything in its `needs` is listed in `available_needs`.

| Need | Why it is off | To turn it on |
|---|---|---|
| `mobile` | Microphone, push, phone contacts | Huspy app on the emulator |
| `real_call` | Places or records a phone call | Decide on a test number |
| `ops_user` | Ops must act in Karvel | A Karvel test login and a runner for it |
| `portal_publish` | Could reach real listing portals | Huspy confirms staging is not connected |
| `esignature`, `external_feed`, `waiting`, `account_change` | Signing, outside events, long waits, changing the test login | Test by hand |

`second_agent` is on: those cases run with two logins in two browsers (web only).

The nightly smoke run takes 18 P0 cases per market: first our own open failures (at most a third), then
cases that never ran, starting with those Huspy's testers failed, then the oldest.
