"""QA agency orchestrator.

Plan only:
  python orchestrator/run.py --client huspy --coverage smoke --dry-run
Live (tonight's first run: web, one market):
  python orchestrator/run.py --client huspy --coverage smoke --surfaces web --markets ae
Feature deep dive:
  python orchestrator/run.py --client huspy --target feature:matching --coverage deep

Flow: load config -> expand matrix -> PO agent writes charter.md -> tester agents (one headless
Claude Code process per job, driving the app via Playwright MCP / mobile MCP) -> multi-actor
scenarios -> PO triage -> report.md + issues.json in runs/<client>/<runId>/.
"""
import argparse, concurrent.futures as cf, datetime, itertools, json, os, pathlib, shutil, subprocess, sys
import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # dry-run works without it
    load_dotenv = None

ROOT = pathlib.Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- config
def load(client):
    c = ROOT / "clients" / client
    acc = c / "accounts.yaml"
    uc = c / "use_cases.yaml"
    return {
        "dir": c,
        "apps": yaml.safe_load((c / "apps.yaml").read_text()),
        "personas": yaml.safe_load((ROOT / "agency/personas.yaml").read_text())["personas"],
        "schedules": yaml.safe_load((c / "schedules.yaml").read_text()),
        "scenarios": [yaml.safe_load(p.read_text()) for p in sorted((c / "scenarios").glob("*.yaml"))],
        "use_cases": yaml.safe_load(uc.read_text()) if uc.exists() else {"use_cases": [], "coverage_defaults": {}},
        "accounts": yaml.safe_load(acc.read_text()) if acc.exists() else {},
    }


def surface_enabled(apps, surface, brand, market):
    s = apps["surfaces"][surface]
    if not s.get("enabled", True):
        return False
    if surface == "web":
        return bool((s.get("base_urls", {}).get(brand) or {}).get(market))
    return bool((s.get("app_ids") or {}).get(brand))


# ---------------------------------------------------------------- planning
def expand_cells(apps, coverage, f):
    cells = []
    for brand, b in apps["brands"].items():
        if f.brands and brand not in f.brands:
            continue
        for market in b["markets"]:
            if f.markets and market not in f.markets:
                continue
            locales = apps["markets"][market]["locales"]
            if coverage != "deep":
                locales = locales[:1]
            for surface, locale in itertools.product(apps["surfaces"], locales):
                if f.surfaces and surface not in f.surfaces:
                    continue
                cells.append({"brand": brand, "market": market, "surface": surface, "locale": locale,
                              "rtl": bool(b["rtl"] or locale == "ar"),
                              "ready": surface_enabled(apps, surface, brand, market)})
    return cells


def pick_personas(cfg, coverage, f):
    if f.personas:
        return f.personas
    pol = cfg["apps"].get("coverage_policy", {}).get(coverage, {})
    p = pol.get("personas", "all")
    return list(cfg["personas"]) if p == "all" else p


def pick_use_cases(cfg, coverage, target):
    lib = cfg["use_cases"]
    ucs = lib["use_cases"]
    want = lib.get("coverage_defaults", {}).get(coverage, "all")
    if want == "all_P0_P1":
        ucs = [u for u in ucs if u["priority"] in ("P0", "P1")]
    elif isinstance(want, list):
        ucs = [u for u in ucs if u["id"] in want]
    if target.startswith("feature:"):
        feat = target.split(":", 1)[1].lower()
        hit = [u for u in lib["use_cases"] if feat in (u["id"] + u["title"]).lower()]
        ucs = hit or ucs
    if not cfg["apps"].get("environment", {}).get("allow_writes", False):
        ucs = [u for u in ucs if not u.get("writes")]
    return ucs


def plan(cfg, coverage, target, f):
    cells = expand_cells(cfg["apps"], coverage, f)
    personas = pick_personas(cfg, coverage, f)
    ucs = pick_use_cases(cfg, coverage, target)
    jobs = []
    for c in cells:
        for p in personas:
            if p == "arabic_rtl_agent" and not c["rtl"]:
                continue
            mine = [u["id"] for u in ucs if p in u.get("personas", [])] or [u["id"] for u in ucs[:2]]
            if p == "designer" or p == "performance_watcher":
                mine = mine[:2]  # explorers: keep it short
            # split long lists so each job stays inside its time box
            for i in range(0, len(mine), 3):
                jobs.append({"id": f"{c['brand']}-{c['market']}-{c['surface']}-{c['locale']}-{p}-{i//3}",
                             "cell": c, "persona": p, "use_cases": mine[i:i + 3]})
    scenarios = [s["id"] for s in cfg["scenarios"]
                 if target in ("project", None) or target.split(":")[-1] in s["id"]
                 or target.startswith("release")]
    if f.max_jobs:
        jobs = jobs[:f.max_jobs]
    return {"cells": len(cells), "cells_ready": sum(c["ready"] for c in cells), "jobs": jobs,
            "scenarios": scenarios, "use_cases": [u["id"] for u in ucs]}


# ---------------------------------------------------------------- credentials
def resolve_account(cfg, market, slot):
    a = (cfg["accounts"].get(market) or {}).get(slot)
    if not a:
        return None
    return {"user": os.environ.get(a["user_env"], ""), "password": os.environ.get(a.get("pass_env", ""), ""),
            "user_env": a["user_env"]}


def otp(cfg):
    o = cfg["accounts"].get("otp") or {}
    return os.environ.get(o.get("value_env", ""), "")


def write_secrets(cfg, path):
    """dotenv file for Playwright MCP --secrets: masks these values in snapshots/logs."""
    lines = []
    for market, slots in cfg["accounts"].items():
        if market == "otp" or not isinstance(slots, dict):
            continue
        for slot, a in slots.items():
            for k in ("user_env", "pass_env"):
                if a.get(k) and os.environ.get(a[k]):
                    lines.append(f"{a[k]}={os.environ[a[k]]}")
    if otp(cfg):
        lines.append(f"TEST_OTP={otp(cfg)}")
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


# ---------------------------------------------------------------- MCP configs
def browser_server(cell, out_dir, secrets, name_suffix=""):
    args = ["-y", "@playwright/mcp@latest", "--headless", "--isolated",
            "--output-dir", str(out_dir), "--secrets", str(secrets), "--caps", "vision"]
    if cell.get("viewport") == "mobile":
        args += ["--device", "iPhone 15"]
    else:
        args += ["--viewport-size", "1440x900"]
    if cell.get("browser"):
        args += ["--browser", cell["browser"]]
    return {"command": "npx", "args": args}


def mobile_server():
    return {"command": "npx", "args": ["-y", "@mobilenext/mobile-mcp@latest"]}


def mcp_config(surface, out_dir, secrets, cell, actors=None):
    if surface == "web":
        if actors:
            servers = {f"app_{a}": browser_server(cell, out_dir / a, secrets) for a in actors}
        else:
            servers = {"app": browser_server(cell, out_dir, secrets)}
    else:
        servers = {"app": mobile_server()}
    return {"mcpServers": servers}


# ---------------------------------------------------------------- prompts
def app_target(cfg, cell):
    s = cfg["apps"]["surfaces"][cell["surface"]]
    if cell["surface"] == "web":
        return f"Open {s['base_urls'][cell['brand']][cell['market']]} in the browser."
    app_id = s["app_ids"][cell["brand"]]
    plat = "Android emulator" if cell["surface"] == "android" else "iOS simulator/device"
    return (f"The app `{app_id}` is installed on the {plat}. Use the mobile tools to list devices, "
            f"pick the first booted one, and launch the app.")


def tester_prompt(cfg, job, run_id, market_data):
    persona = cfg["personas"][job["persona"]]
    ucs = [u for u in cfg["use_cases"]["use_cases"] if u["id"] in job["use_cases"]]
    slot = next((u.get("account") for u in ucs if u.get("account")), "agent_1")
    acc = resolve_account(cfg, job["cell"]["market"], slot)
    env = cfg["apps"].get("environment", {})
    creds = (f"Login: {acc['user']}  password/PIN: {acc['password'] or '(none, OTP only)'}  OTP: {otp(cfg) or '(ask: none configured)'}"
             if acc and acc["user"] else "No test account configured: test only what is reachable without logging in, and report that login was not covered.")
    vars_ = {**market_data.get(job["cell"]["market"], {}), "runId": run_id, "persona": job["persona"],
             "phone_prefix": cfg["apps"]["markets"][job["cell"]["market"]].get("phone_prefix", "")}
    uc_text = yaml.safe_dump(ucs, allow_unicode=True, sort_keys=False)
    for k, v in vars_.items():
        uc_text = uc_text.replace("{" + str(k) + "}", str(v))
    return f"""You are a tester agent in an AI QA agency. Follow these role rules:
{(ROOT / 'agency/roles/tester_agent.md').read_text()}

## Your persona
{yaml.safe_dump({job['persona']: persona}, allow_unicode=True, sort_keys=False)}
Stay in character: act as this persona would, notice what this persona would notice.

## Your cell
brand={job['cell']['brand']} market={job['cell']['market']} surface={job['cell']['surface']} locale={job['cell']['locale']} rtl={job['cell']['rtl']}
Environment: {env.get('name', 'staging')}  allow_writes={env.get('allow_writes', False)}
{app_target(cfg, job['cell'])}
Switch the app/site language to `{job['cell']['locale']}` first if it is not already.
{creds}

## Use cases to cover (intent-level; find your own way through the UI)
{uc_text}

## Rules
- Only create data whose name starts with QA-AGENCY-{run_id}. Delete what you created at the end (if allow_writes).
- If allow_writes is false: NEVER submit, save, publish, send or delete anything. Look only.
- Never contact real clients, never send messages to real phone numbers or emails.
- Time box: about {job.get('minutes', 20)} minutes of work. Stop when done or blocked twice on the same step.

## Output (mandatory)
- Save a screenshot for every finding (the browser/mobile tool screenshot), note its file name.
- Append each finding as ONE JSON line (finding schema above) to `findings.jsonl` in your working directory, using the Write tool (read it first if it exists, then rewrite with the new line appended).
- At the end write `summary.md`: use cases covered (pass/fail/blocked), what you could not test and why, overall impression as the persona in 3 lines.
"""


def scenario_prompt(cfg, scen, cell, run_id):
    m = cell["market"]
    data = scen.get("data_by_market", {}).get(m, {})
    actors = list(scen["actors"])
    lines = []
    for a, spec in scen["actors"].items():
        slot = spec["account"].replace("{market}.", "")
        acc = resolve_account(cfg, m, slot)
        lines.append(f"- {a}: tools prefixed `mcp__app_{a}__` (its own isolated browser). Login: "
                     f"{acc['user'] if acc else 'NOT CONFIGURED'} / {acc['password'] if acc else ''}")
    text = yaml.safe_dump(scen, allow_unicode=True, sort_keys=False)
    for k, v in {**data, "runId": run_id, "match_sla": scen.get("match_sla", "5 min")}.items():
        text = text.replace("{" + k + "}", str(v))
    return f"""You run a MULTI-ACTOR scenario. You control {len(actors)} real-estate agents at once, each in a separate browser session:
{chr(10).join(lines)}
OTP if asked: {otp(cfg) or '(none configured)'}
{app_target(cfg, cell)} (do this in every actor's browser; log each actor in with its own account)
Cell: brand={cell['brand']} market={m} locale={cell['locale']}

Execute the steps in order, each with the browser of the named actor. `sync` = make sure both previous
steps finished. For `expect` steps poll (refresh every ~30s) until the SLA, then record pass/fail with timing.
Then run each negative variant if time allows.

{text}

Rules: data names start with QA-AGENCY-{run_id}; clean up at the end; never contact real people.
Output: findings.jsonl (one JSON finding per line, tester finding schema, persona="scenario:{scen['id']}")
and summary.md with a step-by-step pass/fail table including measured match latency.
Tester finding schema reference:
{(ROOT / 'agency/roles/tester_agent.md').read_text()}
"""


# ---------------------------------------------------------------- execution
def claude(args, prompt, cwd, minutes, log):
    cmd = [args.claude_bin, "-p", prompt, "--output-format", "json",
           "--strict-mcp-config", "--mcp-config", str(cwd / "mcp.json"),
           "--allowedTools", "mcp__app", "mcp__app_agent_a", "mcp__app_agent_b", "Write", "Read", "Edit",
           "--permission-mode", "acceptEdits",
           "--max-budget-usd", str(args.budget_per_job)]
    if args.model:
        cmd += ["--model", args.model]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=minutes * 60)
        (cwd / "claude_output.json").write_text(r.stdout or "")
        if r.returncode:
            (cwd / "claude_stderr.txt").write_text(r.stderr or "")
        log(f"  done {cwd.name} rc={r.returncode}")
        return r.returncode
    except subprocess.TimeoutExpired:
        log(f"  TIMEOUT {cwd.name} after {minutes} min")
        (cwd / "summary.md").write_text(f"Timed out after {minutes} minutes.\n")
        return 124


def run_job(args, cfg, job, run_dir, run_id, secrets, market_data, log):
    d = run_dir / "jobs" / job["id"]
    (d / "evidence").mkdir(parents=True, exist_ok=True)
    (d / "mcp.json").write_text(json.dumps(mcp_config(job["cell"]["surface"], d / "evidence", secrets, job["cell"]), indent=2))
    job["minutes"] = args.minutes_per_job
    prompt = tester_prompt(cfg, job, run_id, market_data)
    (d / "prompt.md").write_text(prompt)
    log(f"  start {job['id']}  use_cases={job['use_cases']}")
    return claude(args, prompt, d, args.minutes_per_job, log)


def run_scenario(args, cfg, scen, cell, run_dir, run_id, secrets, log):
    d = run_dir / "scenarios" / f"{scen['id']}-{cell['brand']}-{cell['market']}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "mcp.json").write_text(json.dumps(
        mcp_config("web", d / "evidence", secrets, cell, actors=list(scen["actors"])), indent=2))
    prompt = scenario_prompt(cfg, scen, cell, run_id)
    (d / "prompt.md").write_text(prompt)
    log(f"  start scenario {d.name}")
    return claude(args, prompt, d, args.minutes_per_job * 2, log)


def po_step(args, run_dir, prompt, name, log):
    (run_dir / "mcp.json").write_text(json.dumps({"mcpServers": {}}))
    (run_dir / f"{name}_prompt.md").write_text(prompt)
    log(f"PO: {name}")
    return claude(args, prompt, run_dir, 15, log)


def charter_prompt(cfg, p, run_id, coverage, target):
    ctx = "\n\n".join(f"### {f.name}\n{f.read_text(errors='ignore')[:20000]}"
                      for f in sorted((cfg["dir"] / "context").glob("*")) if f.is_file() and f.suffix in (".md", ".txt", ".yaml"))
    return f"""{(ROOT / 'agency/roles/po_agent.md').read_text()}

You are the PO for client `{cfg['apps']['client']}`, run {run_id}, coverage={coverage}, target={target}.
Client profile:
{(cfg['dir'] / 'profile.md').read_text()}
Release context (may be empty):
{ctx or '(none provided yet)'}
Planned jobs (already dispatched automatically, do NOT change them):
{json.dumps([{k: j[k] for k in ('id', 'persona', 'use_cases')} for j in p['jobs']], indent=1)}
Scenarios: {p['scenarios']}

Write `charter.md` in the working directory: steps 1-3 of your role (change summary, risk map, why these
jobs), plus a list of coverage gaps (what this run does NOT cover and what we need from the client to cover it)."""


def triage_prompt(cfg, run_dir, run_id):
    parts = []
    for f in sorted(run_dir.glob("**/findings.jsonl")):
        parts.append(f"## {f.parent.name}\n{f.read_text(errors='ignore')}")
    for f in sorted(run_dir.glob("**/summary.md")):
        parts.append(f"## summary {f.parent.name}\n{f.read_text(errors='ignore')}")
    return f"""{(ROOT / 'agency/roles/po_agent.md').read_text()}

Do steps 5 and 7 of your role for run {run_id} (client {cfg['apps']['client']}). Raw tester output:

{chr(10).join(parts) or '(no findings files were produced; say so and diagnose from what is missing)'}

Write two files in the working directory:
1. `issues.json`: deduplicated confirmed issues [{{"title","severity","type","cells":[...],"personas":[...],"steps","expected","actual","evidence":[relative paths],"status":"confirmed|unconfirmed"}}].
2. `report.md`: readiness per market (GO / GO with known issues / NO-GO), top 5 risks, issue table by severity,
   coverage achieved vs planned, what was not tested and why, and next actions. Keep it skimmable for a client."""


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", required=True)
    ap.add_argument("--coverage", default="smoke", choices=["smoke", "release", "deep"])
    ap.add_argument("--target", default="project", help="project | feature:<name> | release")
    ap.add_argument("--markets", nargs="*"); ap.add_argument("--brands", nargs="*")
    ap.add_argument("--surfaces", nargs="*"); ap.add_argument("--personas", nargs="*")
    ap.add_argument("--max-jobs", type=int, default=0)
    ap.add_argument("--minutes-per-job", type=int, default=20)
    ap.add_argument("--budget-per-job", type=float, default=3.0, help="USD cap per Claude process")
    ap.add_argument("--parallel", type=int, default=0, help="override budget.max_parallel_cells")
    ap.add_argument("--no-scenarios", action="store_true")
    ap.add_argument("--model", default="")
    ap.add_argument("--claude-bin", default=os.environ.get("CLAUDE_BIN", "claude"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if load_dotenv:
        load_dotenv(ROOT / ".env")
    cfg = load(a.client)
    p = plan(cfg, a.coverage, a.target, a)
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    run_dir = ROOT / "runs" / a.client / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "plan.json").write_text(json.dumps(p, indent=2, ensure_ascii=False))
    logf = open(run_dir / "run.log", "a")

    def log(msg):
        line = f"{datetime.datetime.now():%H:%M:%S} {msg}"
        print(line, flush=True); logf.write(line + "\n"); logf.flush()

    ready = [j for j in p["jobs"] if j["cell"]["ready"]]
    skipped = [j["id"] for j in p["jobs"] if not j["cell"]["ready"]]
    log(f"run {run_id}: {p['cells']} cells ({p['cells_ready']} ready), {len(p['jobs'])} jobs "
        f"({len(ready)} runnable), use cases {p['use_cases']}, scenarios {p['scenarios']}")
    if skipped:
        log(f"  not runnable (missing URL / app id / disabled surface): {len(skipped)} jobs")
    if a.dry_run:
        return
    if not shutil.which(a.claude_bin):
        sys.exit(f"`{a.claude_bin}` not found. Install Claude Code: npm i -g @anthropic-ai/claude-code")
    if not ready:
        sys.exit("Nothing runnable: fill surfaces.web.base_urls / app_ids in apps.yaml (and enabled: true).")

    secrets = run_dir / "secrets.env"
    write_secrets(cfg, secrets)
    market_data = next((s.get("data_by_market", {}) for s in cfg["scenarios"]), {})
    try:
        po_step(a, run_dir, charter_prompt(cfg, p, run_id, a.coverage, a.target), "charter", log)

        par = a.parallel or cfg["schedules"].get("budget", {}).get("max_parallel_cells", 4)
        web = [j for j in ready if j["cell"]["surface"] == "web"]
        mobile = [j for j in ready if j["cell"]["surface"] != "web"]
        with cf.ThreadPoolExecutor(max_workers=par) as ex:
            futs = [ex.submit(run_job, a, cfg, j, run_dir, run_id, secrets, market_data, log) for j in web]
            # one emulator/simulator per platform -> mobile jobs run one at a time
            for j in mobile:
                run_job(a, cfg, j, run_dir, run_id, secrets, market_data, log)
            cf.wait(futs)

        if not a.no_scenarios:
            done = set()
            for scen in [s for s in cfg["scenarios"] if s["id"] in p["scenarios"]]:
                for j in web:
                    key = (j["cell"]["brand"], j["cell"]["market"])
                    if key in done:
                        continue
                    done.add(key)
                    run_scenario(a, cfg, scen, j["cell"], run_dir, run_id, secrets, log)

        po_step(a, run_dir, triage_prompt(cfg, run_dir, run_id), "triage", log)
        log(f"report: {run_dir / 'report.md'}")
    finally:
        secrets.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
