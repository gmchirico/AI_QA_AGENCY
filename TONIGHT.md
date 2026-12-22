# Go live tonight: checklist

Goal for tonight: an automatic nightly **web smoke run** on one market (Huspy UAE),
plus the two-agent lead/property match scenario, with a report in `runs/huspy/<runId>/report.md`
the next morning. Android follows as soon as the emulator has the app; iOS needs a simulator build.

## 0. What you need from Huspy (blockers)
- [ ] Web URL to test (staging preferred). If you only have production, set
      `environment: {name: production, allow_writes: false}` in `clients/huspy/apps.yaml`:
      testers then only look, never save or send anything.
- [ ] At least **2 agent logins** for the market (agent_1, agent_2) + how OTP works (fixed test OTP?).

## 1. Base tools (~10 min)
```bash
brew install python@3.12 node git
git clone https://github.com/gmchirico/ai_qa_agency ~/Projects/ai_qa_agency
cd ~/Projects/ai_qa_agency
python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
npm i -g @anthropic-ai/claude-code
claude            # log in once (or set ANTHROPIC_API_KEY in .env), then /exit
```

## 2. Web driver (~3 min)
```bash
npx -y @playwright/mcp@latest --help >/dev/null   # pre-download the MCP server
npx playwright install chromium webkit
```

## 3. Secrets (~5 min) — type them yourself, never paste them in chat
```bash
cp .env.example .env
cp clients/huspy/accounts.example.yaml clients/huspy/accounts.yaml
open -e .env      # add HUSPY_AE_AGENT1_USER / _PASS, HUSPY_AE_AGENT2_USER / _PASS, HUSPY_STAGING_TEST_OTP
```

## 4. Point it at the app
In `clients/huspy/apps.yaml` → `surfaces.web.base_urls.huspy.ae: "https://…"`.

## 5. First run by hand (~20-30 min, watch it)
```bash
python orchestrator/run.py --client huspy --coverage smoke --surfaces web --markets ae --dry-run
python orchestrator/run.py --client huspy --coverage smoke --surfaces web --markets ae --max-jobs 1
open runs/huspy/*/report.md
```
Each job folder has `prompt.md`, `findings.jsonl`, `summary.md`, `evidence/` (screenshots).

## 6. Schedule it nightly at 01:00
```bash
sed "s|REPO_PATH|$PWD|" scripts/com.qaagency.nightly.plist > ~/Library/LaunchAgents/com.qaagency.nightly.plist
launchctl load ~/Library/LaunchAgents/com.qaagency.nightly.plist
launchctl start com.qaagency.nightly     # optional: test it now
```
Keep the Mac plugged in, and in System Settings → Energy allow it to not sleep (or
`sudo pmset repeat wakeorpoweron MTWRFSU 00:55:00`). Logs: `/tmp/qa-agency-nightly.log`.

## 7. Android (when ready, ~30 min)
1. `brew install --cask android-studio` → Device Manager → create `pixel_8_api_35` **with Google Play**.
2. Start it, sign in to Play Store with a test Google account, install the Huspy agent app
   (`com.huspy.agent`) — or `adb install huspy.apk` if Huspy sends an APK.
3. `npx -y @mobilenext/mobile-mcp@latest` once to pre-download.
4. In `apps.yaml` set `surfaces.android.enabled: true`. The nightly script boots the emulator itself.

## 8. iOS (later)
The simulator cannot install App Store / TestFlight apps. Ask Huspy for a **simulator `.app` build**
(`xcrun simctl install booted Huspy.app`), or plug in a real iPhone. Then `surfaces.ios.enabled: true`.

## Cost control
`--budget-per-job` (default 3 USD), `--minutes-per-job` (20), `--max-jobs`, and
`schedules.yaml → budget.max_parallel_cells`. Smoke on one market ≈ 1 login job + about 9 written-case
jobs (18 cases, 2 per job) + 1 scenario + 2 PO calls. Change `max_cases` in `apps.yaml → cases` to run more or fewer.
Every run writes `usage.csv` with the cost, tokens and time of each Claude call.

Two testers never share a login, so the number of `agent_N` logins per market sets how many run at once.
To go faster, add `agent_3`, `agent_4`, … to `accounts.yaml` and `.env`.
