# QA Agency — setup & instructions

> **Going live tonight? Follow [TONIGHT.md](TONIGHT.md).**

AI QA agency: a **PO agent** plans each run, **persona tester agents** test web + Android + iOS across brands/markets/locales, **multi-actor scenarios** emulate several agents interacting (lead ↔ property match), and findings are triaged into your tracker. First client: **Huspy / Wiyana**.

## Folder layout
```
qa-agency/
├── CLAUDE.md                     # instructions Claude Code reads automatically
├── README.md                     # this file
├── .env.example                  # secrets template -> copy to .env
├── requirements.txt
├── agency/                       # reusable across clients
│   ├── personas.yaml             # 13 personas
│   └── roles/ po_agent.md, tester_agent.md
├── clients/huspy/
│   ├── profile.md                # client profile + open questions
│   ├── apps.yaml                 # test matrix: brands x markets x surfaces x locales
│   ├── accounts.example.yaml     # test-account slots -> copy to accounts.yaml
│   ├── schedules.yaml            # nightly / on-new-build / feature deep dives
│   ├── cases/                    # Huspy's own test cases (H3 Test Repository), see its README
│   ├── use_cases.yaml            # 15 exploratory flows for what the cases don't cover
│   ├── scenarios/                # multi-actor flows (lead_property_match.yaml)
│   └── context/                  # DROP HERE: PRDs, release notes, Figma links, specs
├── orchestrator/run.py           # matrix expansion + plan (dry-run works today)
├── scripts/import_cases.py       # client workbook -> clients/<client>/cases/
├── tests/                        # python -m unittest discover tests
└── runs/                         # outputs per run (git-ignored)
```

## 1. Install (on your Mac — iOS testing needs macOS)
```bash
# base
brew install python@3.12 node git
cd ~/Projects && unzip qa-agency.zip && cd qa-agency
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# web testing
npx playwright install chromium webkit

# Android: Android Studio -> SDK Manager -> create AVDs "pixel_8_api_35" and "low_end_api_30"
brew install --cask android-studio

# iOS: Xcode from App Store, then
xcode-select --install
xcrun simctl list devices          # check iPhone 16 / iPhone SE simulators exist

# Appium (drives both mobile platforms)
npm i -g appium
appium driver install uiautomator2
appium driver install xcuitest

# Optional: Maestro for fast scripted mobile regressions
curl -fsSL "https://get.maestro.mobile.dev" | bash

# Agents
npm i -g @anthropic-ai/claude-code   # Claude Code CLI
```

MCP servers to give the agents "hands" (add in Claude Code with `claude mcp add`):
- Web: Playwright MCP — `claude mcp add playwright -- npx @playwright/mcp@latest`
- Mobile: an Appium or mobile MCP server (e.g. mobile-next/mobile-mcp) — confirm choice in phase 2.

## 2. Secrets & accounts
```bash
cp .env.example .env                                    # fill in, or use 1Password CLI
cp clients/huspy/accounts.example.yaml clients/huspy/accounts.yaml
```
`.env` and `accounts.yaml` are git-ignored. Never paste passwords into chat.

## 3. What you need from Huspy (checklist)
- [ ] Staging/UAT web URLs: Huspy AE, ES, IT + Wiyana SA
- [ ] Android builds (Play internal track / Firebase App Distribution / APK) for Huspy + Wiyana
- [ ] iOS builds (TestFlight invites or simulator `.app` from CI) for Huspy + Wiyana
- [ ] Wiyana bundle IDs (Android + iOS)
- [ ] 3 agent accounts + 1 team lead per market (16 total), staging OTP bypass
- [ ] Languages per market (confirm the `locales` in `apps.yaml`)
- [ ] Matching rules spec + expected match latency
- [ ] Release notes / PRDs / Figma for the new version -> `clients/huspy/context/`
- [ ] Tracker access (Jira/Linear project + API token) and severity definitions
- [ ] OK to create/delete test data on staging; PII rules

## 4. Run
```bash
source .venv/bin/activate
python orchestrator/run.py --client huspy --coverage smoke   --dry-run   # plan only
python orchestrator/run.py --client huspy --coverage release --dry-run
python orchestrator/run.py --client huspy --target feature:match --coverage deep --dry-run
python orchestrator/run.py --client huspy --cases OPP-c18d5d --markets ae   # one written case
```
Or in Claude Code from the folder: `claude` -> "run QA for huspy, release coverage".

Written-case results land in `runs/huspy/<runId>/case_results.csv`, one row per case with its sheet tab and row.
`usage.csv` next to it has the cost, tokens and time of every Claude call. To compare models on 20 known cases: `python scripts/trial.py --client huspy`.

## 5. Add a new client
`cp -r clients/huspy clients/<new>` -> edit profile, apps.yaml, scenarios, schedules.

## Roadmap
- **Phase 1 (now):** structure, profile, matrix, personas, PO + tester roles, first scenario. ✅
- **Phase 2:** live runner: PO charter → persona testers (headless Claude Code + Playwright MCP / mobile MCP) → 2-actor scenario → PO triage report. ✅ (web), Android once the emulator has the app.
- **Phase 3:** multi-actor scenario runner (shared state, sync barriers, cross-surface), mobile cells, tracker filing.
- **Phase 4:** schedules (launchd/GitHub Actions + new-build polling), dashboards, per-client billing.
