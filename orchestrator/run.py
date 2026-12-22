"""QA agency orchestrator.

Plan only:
  python orchestrator/run.py --client huspy --coverage smoke --dry-run
Live (tonight's first run: web, one market):
  python orchestrator/run.py --client huspy --coverage smoke --surfaces web --markets ae
Feature deep dive:
  python orchestrator/run.py --client huspy --target feature:match --coverage deep
One or more written cases:
  python orchestrator/run.py --client huspy --cases OPP-c18d5d GRO-c944ce --markets ae

Flow: load config -> expand matrix -> PO agent writes charter.md -> tester agents (one headless
Claude Code process per job, driving the app via Playwright MCP / mobile MCP) -> multi-actor
scenarios -> PO triage -> report.md + issues.json in runs/<client>/<runId>/.
"""
import argparse, collections, concurrent.futures as cf, csv, datetime, fcntl, itertools, json, os, pathlib, re, shutil, subprocess, sys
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
    qs = c / "cases" / "open_questions.yaml"
    hist = ROOT / "runs" / client / "case_history.json"
    return {
        "dir": c,
        "apps": yaml.safe_load((c / "apps.yaml").read_text()),
        "personas": yaml.safe_load((ROOT / "agency/personas.yaml").read_text())["personas"],
        "schedules": yaml.safe_load((c / "schedules.yaml").read_text()),
        "scenarios": [yaml.safe_load(p.read_text()) for p in sorted((c / "scenarios").glob("*.yaml"))],
        "use_cases": yaml.safe_load(uc.read_text()) if uc.exists() else {"use_cases": [], "coverage_defaults": {}},
        "cases": [x for p in sorted((c / "cases").glob("*.cases.yaml"))
                  for x in yaml.load(p.read_text(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))["cases"]],
        "open_questions": yaml.safe_load(qs.read_text())["questions"] if qs.exists() else [],
        "case_history": json.loads(hist.read_text()) if hist.exists() else {},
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
    return [n for n, d in cfg["personas"].items() if not d.get("cases_only")] if p == "all" else p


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


# ---------------------------------------------------------------- written cases (clients/<client>/cases)
def case_policy(cfg, coverage):
    c = cfg["apps"].get("cases", {})
    return {"states": c.get("states", []), "available": set(c.get("available_needs", [])),
            "per_job": c.get("per_job", 2), **c.get("coverage", {}).get(coverage, {})}


def case_blocked_by(cfg, case, cell, pol):
    """Why a case cannot run in this cell, or None."""
    if case["state"] not in pol["states"]:
        return f"state {case['state']}"
    missing = [n for n in case.get("needs", []) if n not in pol["available"]]
    if missing:
        return "needs " + ", ".join(missing)
    if "second_agent" in case.get("needs", []) and cell["surface"] != "web":
        return "needs a second device"
    if case["writes"] and not cfg["apps"].get("environment", {}).get("allow_writes", False):
        return "writes not allowed"
    return None


def pick_cases(cfg, coverage, target, cell, f):
    """Cases to run in this cell, most useful first, plus a count of what was left out and why."""
    pol = case_policy(cfg, coverage)
    left_out = collections.Counter()
    picked = []
    only = set(f.cases or [])
    feat = target.split(":", 1)[1].lower() if target.startswith("feature:") else None
    for c in cfg["cases"]:
        if cell["market"] not in c["markets"] or cell["surface"] not in c["surfaces"]:
            continue
        if only and c["id"] not in only:
            continue
        if feat and feat not in c["area"].lower():
            continue
        if not only and c["priority"] not in pol.get("priorities", ["P0", "P1", "P2"]):
            left_out[f"priority {c['priority']}"] += 1
            continue
        why = case_blocked_by(cfg, c, cell, pol)
        if why:
            left_out[why] += 1
            continue
        picked.append(c)

    def rank(c):
        h = cfg["case_history"].get(f"{c['id']}|{cell['market']}|{cell['surface']}")
        human_fail = "fail" in (c.get("human_results") or {}).values()
        # re-check our own failures, then cases without a verdict (never tried first, known human failures
        # first), then the oldest verdict. A case that was tried and got no verdict goes behind the untried.
        group = 0 if h and h["status"] == "fail" else 1 if not h or h["status"] == "not_run" else 2
        return (group, h["run_id"] if h else "", c["priority"], not human_fail)
    picked.sort(key=rank)
    limit = 0 if only else f.max_cases or pol.get("max_cases", 0)
    if limit and len(picked) > limit:
        left_out["waiting for a later run"] += len(picked) - limit
        # our own open failures may take a third of the run, so new cases keep moving
        fails = [c for c in picked if rank(c)[0] == 0]
        keep = fails[:max(1, limit // 3)]
        rest = [c for c in picked if rank(c)[0] != 0]
        picked = (keep + rest + fails[len(keep):])[:limit]
    return picked, left_out


def case_jobs(cfg, cell, cases, per_job):
    """Group by area so one tester stays in one part of the app; two-agent cases get their own jobs."""
    groups = collections.defaultdict(list)
    for c in cases:
        groups["second_agent" in c.get("needs", [])].append(c)
    jobs = []
    for pair, group in sorted(groups.items()):
        group.sort(key=lambda c: c["area"])
        for i in range(0, len(group), per_job):
            chunk = group[i:i + per_job]
            kind = "pair" if pair else "cases"
            job = {"id": f"{cell['brand']}-{cell['market']}-{cell['surface']}-{cell['locale']}-{kind}-{i // per_job}",
                   "cell": cell, "persona": "case_tester", "use_cases": [], "cases": [c["id"] for c in chunk]}
            if pair:
                job["actors"] = ["agent_a", "agent_b"]
            jobs.append(job)
    return jobs


def plan(cfg, coverage, target, f):
    cells = expand_cells(cfg["apps"], coverage, f)
    personas = pick_personas(cfg, coverage, f)
    ucs = pick_use_cases(cfg, coverage, target)
    if f.cases:
        ucs, personas = [], []
        unknown = set(f.cases) - {c["id"] for c in cfg["cases"]}
        if unknown:
            sys.exit(f"Unknown case ids: {', '.join(sorted(unknown))}")
    jobs = []
    for c in cells:
        for p in personas:
            if p == "case_tester":
                continue
            if p == "arabic_rtl_agent" and not c["rtl"]:
                continue
            mine = [u["id"] for u in ucs if p in u.get("personas", [])] or [u["id"] for u in ucs[:2]]
            if p == "designer" or p == "performance_watcher":
                mine = mine[:2]  # explorers: keep it short
            # split long lists so each job stays inside its time box
            for i in range(0, len(mine), 3):
                jobs.append({"id": f"{c['brand']}-{c['market']}-{c['surface']}-{c['locale']}-{p}-{i//3}",
                             "cell": c, "persona": p, "use_cases": mine[i:i + 3]})
    left_out = {}
    if not f.no_cases and (not f.personas or "case_tester" in f.personas):
        seen = set()
        for c in cells:
            key = (c["brand"], c["market"], c["surface"])
            if key in seen:  # cases run once per market and surface, in its first language
                continue
            seen.add(key)
            picked, why = pick_cases(cfg, coverage, target, c, f)
            if picked or why:
                left_out["-".join(key)] = dict(why)
            jobs += case_jobs(cfg, c, picked, case_policy(cfg, coverage)["per_job"])
    scenarios = [] if f.cases else [s["id"] for s in cfg["scenarios"]
                 if target in ("project", None) or target.split(":")[-1] in s["id"]
                 or target.startswith("release")]
    if f.max_jobs:
        jobs = jobs[:f.max_jobs]
    return {"cells": len(cells), "cells_ready": sum(c["ready"] for c in cells), "jobs": jobs,
            "scenarios": scenarios, "use_cases": [u["id"] for u in ucs], "cases_left_out": left_out}


# ---------------------------------------------------------------- credentials
def resolve_account(cfg, market, slot):
    a = (cfg["accounts"].get(market) or {}).get(slot)
    if not a:
        return None
    return {"user": os.environ.get(a["user_env"], ""), "password": os.environ.get(a.get("pass_env", ""), ""),
            "user_env": a["user_env"]}


def login_pool(cfg, market):
    """agent_N slots of a market with a login filled in, one per distinct user."""
    pool, users = [], set()
    slots = [s for s in cfg["accounts"].get(market) or {} if re.fullmatch(r"agent_\d+", s)]
    for slot in sorted(slots, key=lambda s: int(s.split("_")[1])):
        user = resolve_account(cfg, market, slot)["user"]
        if user and user not in users:
            users.add(user)
            pool.append(slot)
    return pool


def account_needs(cfg, job):
    """(fixed slot or None, how many agent logins). Persona jobs without any login still test the login screen."""
    if job.get("cases"):
        return None, len(job.get("actors") or [1])
    slot = next((u["account"] for u in cfg["use_cases"]["use_cases"]
                 if u["id"] in job["use_cases"] and u.get("account")), None)
    if slot:
        return slot, 0
    return None, 1 if login_pool(cfg, job["cell"]["market"]) else 0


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
            f"pick the first booted {'Android' if cell['surface'] == 'android' else 'iOS'} one (never the other "
            f"platform: another tester may be using it), and launch the app.")


def tester_prompt(cfg, job, run_id, market_data):
    persona = cfg["personas"][job["persona"]]
    ucs = [u for u in cfg["use_cases"]["use_cases"] if u["id"] in job["use_cases"]]
    acc = resolve_account(cfg, job["cell"]["market"], job["accounts"][0]) if job.get("accounts") else None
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


def case_prompt(cfg, job, run_id, market_data):
    cell, m = job["cell"], job["cell"]["market"]
    actors = job.get("actors")
    cases = [c for c in cfg["cases"] if c["id"] in job["cases"]]
    areas = {c["area"] for c in cases}
    if actors:
        login = "You control two agents, each in its own browser:\n" + "\n".join(
            f"- {a}: tools prefixed `mcp__app_{a}__`. Login: {acc['user']}  password/PIN: {acc['password'] or '(none, OTP only)'}"
            for a, acc in ((a, resolve_account(cfg, m, s)) for a, s in zip(actors, job["accounts"])))
    else:
        acc = resolve_account(cfg, m, job["accounts"][0])
        login = f"Login: {acc['user']}  password/PIN: {acc['password'] or '(none, OTP only)'}"
    fields = ("id", "area", "priority", "given", "when", "then", "stop_before_submit", "assumed")  # not human_results: testers must not see the answer
    text = yaml.safe_dump([{k: c[k] for k in fields if k in c} for c in cases], allow_unicode=True, sort_keys=False)
    qs = [q for q in cfg["open_questions"]
          if any(w[:5].lower() in a.lower() for a in areas for w in q["area"].split() if len(w) > 3) or q["area"] == "All"]
    return f"""You are a tester agent in an AI QA agency. Follow these role rules:
{(ROOT / 'agency/roles/tester_agent.md').read_text()}

## Your persona
{yaml.safe_dump({'case_tester': cfg['personas']['case_tester']}, allow_unicode=True, sort_keys=False)}
## Your cell
brand={cell['brand']} market={m} surface={cell['surface']} locale={cell['locale']} rtl={cell['rtl']}
Environment: {cfg['apps'].get('environment', {}).get('name', 'staging')}  allow_writes={cfg['apps'].get('environment', {}).get('allow_writes', False)}
{app_target(cfg, cell)}
Switch the app/site language to `{cell['locale']}` first if it is not already.
{login}
OTP: {otp(cfg) or '(none configured)'}

## Written cases to verify
These come from the client's own test repository. Follow "Written cases" in your role rules.
{text}
## Open questions the client has not answered yet
{yaml.safe_dump(qs, allow_unicode=True, sort_keys=False) if qs else '(none for these areas)'}

## Rules
- Test data: {yaml.safe_dump(market_data.get(m, {}), allow_unicode=True, default_flow_style=True).strip()}, phone prefix {cfg['apps']['markets'][m].get('phone_prefix', '')}
- Only create data whose name starts with QA-AGENCY-{run_id}-{cell['surface']}-{'-'.join(job['id'].split('-')[-2:])}. Only change, transfer or delete records you created. Clean up at the end.
- Never contact real clients or staff. For Call, WhatsApp, Email and share options, check the option and the prefilled text, then go back without sending.
- Other testers may be working in the same market with other logins. Ignore records you did not create.
- Time box: about {job.get('minutes', 20)} minutes. The session can be stopped at any moment, so save each result before you start the next case.

## Output (mandatory)
- `results/<case id>.json`: one file per case, written as soon as that case is decided and before anything else:
  {{"id","status":"pass|fail|blocked|not_available|question|not_run","actual","evidence":[]}}.
- `findings.jsonl`: one line per failed case (finding schema above, plus "case_id").
- `summary.md`: a table of case, status and one-line reason, then what blocked you.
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
def call_record(f, rc):
    """Cost and size of one Claude call, from its JSON output (missing when it was killed)."""
    try:
        o = json.loads(f.read_text())
    except (OSError, ValueError):
        o = {}
    o = o if isinstance(o, dict) else {}
    use = list((o.get("modelUsage") or {}).values())
    total = lambda k: sum(u.get(k, 0) for u in use)
    ended = "timeout" if rc == 124 else o.get("terminal_reason") or o.get("subtype") or f"exit code {rc}"
    return {"rc": rc, "ended": ended, "model": " ".join(o.get("modelUsage") or {}),
            "turns": o.get("num_turns", ""), "seconds": round(o.get("duration_ms", 0) / 1000),
            "cost_usd": round(o.get("total_cost_usd") or 0, 4), "input": total("inputTokens"),
            "output": total("outputTokens"), "cache_read": total("cacheReadInputTokens"),
            "cache_write": total("cacheCreationInputTokens"),
            # False when Claude never got to work (plan limit, not signed in): says nothing about the cases
            "started": rc == 124 or bool(use)}


def claude(args, prompt, cwd, minutes, log, out="claude_output.json"):
    cmd = [args.claude_bin, "-p", prompt, "--output-format", "json",
           "--strict-mcp-config", "--mcp-config", str(cwd / "mcp.json"),
           "--allowedTools", "mcp__app", "mcp__app_agent_a", "mcp__app_agent_b", "Write", "Read", "Edit",
           "--permission-mode", "acceptEdits",
           "--max-budget-usd", str(args.budget_per_job)]
    if args.model:
        cmd += ["--model", args.model]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=minutes * 60)
        (cwd / out).write_text(r.stdout or "")
        if r.returncode:
            (cwd / "claude_stderr.txt").write_text(r.stderr or "")
        rec = call_record(cwd / out, r.returncode)
        log(f"  done {cwd.name} rc={r.returncode} {rec['ended']} ${rec['cost_usd']}")
    except subprocess.TimeoutExpired:
        log(f"  TIMEOUT {cwd.name} after {minutes} min")
        (cwd / "summary.md").write_text(f"Timed out after {minutes} minutes.\n")
        rec = call_record(cwd / out, 124)
    args.usage.append({"call": f"{cwd.name}/{out.removesuffix('.json')}", **rec})
    return rec


def run_job(args, cfg, job, run_dir, run_id, secrets, market_data, log):
    d = run_dir / "jobs" / job["id"]
    (d / "evidence").mkdir(parents=True, exist_ok=True)
    (d / "results").mkdir(exist_ok=True)
    (d / "mcp.json").write_text(json.dumps(mcp_config(job["cell"]["surface"], d / "evidence", secrets, job["cell"], actors=job.get("actors")), indent=2))
    job["minutes"] = args.minutes_per_job
    prompt = (case_prompt if job.get("cases") else tester_prompt)(cfg, job, run_id, market_data)
    (d / "prompt.md").write_text(prompt)
    log(f"  start {job['id']}  {job.get('cases') or job['use_cases']}  as {', '.join(job.get('accounts', [])) or 'no login'}")
    job["call"] = claude(args, prompt, d, args.minutes_per_job, log)


def run_jobs(jobs, cfg, par, start, log=print):
    """Run jobs side by side. Two jobs never share a login, and each phone platform runs one job at a time,
    so a job starts only when its login(s) and its device are free. Jobs behind a waiting one may overtake it."""
    pending, running, busy = list(jobs), {}, set()

    def claim(job):
        cell = job["cell"]
        slot, n = account_needs(cfg, job)
        slots = [slot] if slot else [s for s in login_pool(cfg, cell["market"]) if f"{cell['market']}.{s}" not in busy][:n]
        take = {f"{cell['market']}.{s}" for s in slots}
        if cell["surface"] != "web":
            take.add(f"device.{cell['surface']}")
        if (not slot and len(slots) < n) or take & busy:
            return None
        job["accounts"] = slots
        return take

    with cf.ThreadPoolExecutor(max_workers=max(1, len(pending))) as ex:
        while pending or running:
            for job in list(pending):
                web = job["cell"]["surface"] == "web"
                if web and sum(j["cell"]["surface"] == "web" for j, _ in running.values()) >= par:
                    continue
                take = claim(job)
                if take is not None:
                    busy |= take
                    pending.remove(job)
                    running[ex.submit(start, job)] = (job, take)
            if not running:
                raise RuntimeError(f"no free login for {[j['id'] for j in pending]}")
            for fut in cf.wait(running, return_when=cf.FIRST_COMPLETED).done:
                job, take = running.pop(fut)
                busy -= take
                if fut.exception():  # one broken job must not cost the night's report
                    log(f"  ERROR {job['id']}: {fut.exception()!r}")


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
    return claude(args, prompt, run_dir, 15, log, out=f"{name}_output.json")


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
{json.dumps([{k: j[k] for k in ('id', 'persona', 'use_cases', 'cases') if j.get(k)} for j in p['jobs']], indent=1)}
Written cases left out of this run, by reason: {json.dumps(p['cases_left_out'])}
Unanswered client questions: {len([q for q in cfg['open_questions'] if not q.get('answer')])} (clients/{cfg['apps']['client']}/cases/open_questions.yaml)
Scenarios: {p['scenarios']}

Write `charter.md` in the working directory: steps 1-3 of your role (change summary, risk map, why these
jobs), plus a list of coverage gaps (what this run does NOT cover and what we need from the client to cover it)."""


def collect_case_results(cfg, client, run_dir, run_id, jobs, log, save_history=True):
    """Merge every job's results/*.json into case_results.csv and the history that drives rotation."""
    lib = {c["id"]: c for c in cfg["cases"]}
    rows, tried = [], {}
    for j in jobs:
        if not j.get("cases"):
            continue
        got = {}
        for f in (run_dir / "jobs" / j["id"] / "results").glob("*.json"):
            try:
                r = json.loads(f.read_text(errors="ignore"))
                got[r["id"]] = r
            except (ValueError, KeyError, TypeError):
                log(f"  unreadable case result {j['id']}/{f.name}")
        call = j.get("call", {})
        for cid in j["cases"]:
            r = got.get(cid, {"status": "not_run", "actual": f"no result recorded, session ended: {call.get('ended', 'never started')}"})
            c, cell = lib[cid], j["cell"]
            human = c.get("human_results", {})
            rows.append({"case": cid, "sheet": c["sheet"], "area": c["area"], "priority": c["priority"],
                         "market": cell["market"], "surface": cell["surface"], "status": r.get("status", "not_run"),
                         "human_po": human.get("po", ""), "human_others": human.get("others", ""),
                         "given": c["given"], "when": c["when"], "actual": r.get("actual", "")})
            tried[f"{cid}|{cell['market']}|{cell['surface']}"] = call.get("started", False)
    if not rows:
        return
    with open(run_dir / "case_results.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if save_history:
        hist = cfg["case_history"]
        for r in rows:
            key = f"{r['case']}|{r['market']}|{r['surface']}"
            if r["status"] != "not_run":
                hist[key] = {"status": r["status"], "run_id": run_id}
            elif tried[key]:  # move it back in line; our own open failure stays a failure
                old = hist.get(key, {}).get("status")
                hist[key] = {"status": "fail" if old == "fail" else "not_run", "run_id": run_id}
        (ROOT / "runs" / client / "case_history.json").write_text(json.dumps(hist, indent=1))
    log(f"cases: {dict(collections.Counter(r['status'] for r in rows))} -> {run_dir / 'case_results.csv'}")


def write_usage(run_dir, usage, log):
    if not usage:
        return
    with open(run_dir / "usage.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(usage[0]))
        w.writeheader()
        w.writerows(usage)
    log(f"usage: {len(usage)} Claude calls, ${sum(u['cost_usd'] for u in usage):.2f} at API prices -> {run_dir / 'usage.csv'}")


def triage_prompt(cfg, run_dir, run_id):
    parts = []
    if (run_dir / "case_results.csv").exists():
        parts.append("## written cases (case_results.csv)\n" + (run_dir / "case_results.csv").read_text(encoding="utf-8-sig"))
    for f in sorted(run_dir.glob("**/findings.jsonl")):
        parts.append(f"## {f.parent.name}\n{f.read_text(errors='ignore')}")
    for f in sorted(run_dir.glob("**/summary.md")):
        parts.append(f"## summary {f.parent.name}\n{f.read_text(errors='ignore')}")
    return f"""{(ROOT / 'agency/roles/po_agent.md').read_text()}

Do steps 5 and 7 of your role for run {run_id} (client {cfg['apps']['client']}). Raw tester output:

{chr(10).join(parts) or '(no findings files were produced; say so and diagnose from what is missing)'}

For written cases: a `fail` whose human_po or human_others is already `fail` is known to the client, so list it as
"known, still failing". A `fail` the client's testers passed is new: put it first. `question` results go in their own
section for the product owner, never in the issue list. Quote case ids and sheet rows.

Write two files in the working directory:
1. `issues.json`: deduplicated confirmed issues [{{"title","severity","type","cells":[...],"personas":[...],"steps","expected","actual","evidence":[relative paths],"case_ids":[...],"status":"confirmed|unconfirmed"}}].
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
    ap.add_argument("--cases", nargs="*", help="run only these written case ids")
    ap.add_argument("--max-cases", type=int, default=0, help="override cases.coverage.<level>.max_cases per cell")
    ap.add_argument("--no-cases", action="store_true")
    ap.add_argument("--no-scenarios", action="store_true")
    ap.add_argument("--no-po", action="store_true", help="skip the PO's charter and triage calls")
    ap.add_argument("--no-history", action="store_true", help="do not let this run change the case rotation")
    ap.add_argument("--run-id", default="", help="name of the run folder (default: date and time)")
    ap.add_argument("--model", default="")
    ap.add_argument("--claude-bin", default=os.environ.get("CLAUDE_BIN", "claude"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    a.usage = []

    if load_dotenv:
        load_dotenv(ROOT / ".env")
    cfg = load(a.client)
    p = plan(cfg, a.coverage, a.target, a)
    run_id = a.run_id or datetime.datetime.now().strftime("%Y%m%d-%H%M")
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
    for cell, why in p["cases_left_out"].items():
        n = sum(len(j.get("cases", [])) for j in ready if j["id"].startswith(cell + "-"))
        if n:
            log(f"  {cell}: {n} written cases; left out: {why}")
    if skipped:
        log(f"  not runnable (missing URL / app id / disabled surface): {len(skipped)} jobs")
    if a.dry_run:
        return
    if not shutil.which(a.claude_bin):
        sys.exit(f"`{a.claude_bin}` not found. Install Claude Code: npm i -g @anthropic-ai/claude-code")
    if not ready:
        sys.exit("Nothing runnable: fill surfaces.web.base_urls / app_ids in apps.yaml (and enabled: true).")

    # two runs at once would share logins
    lock = open(ROOT / "runs" / a.client / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(f"Another {a.client} run is still going. Try again when it has finished.")

    # written cases all start from a logged-in agent: without logins they would only burn budget
    no_login = [j for j in ready if j.get("cases")
                and len(login_pool(cfg, j["cell"]["market"])) < account_needs(cfg, j)[1]]
    if no_login:
        log(f"  skipped {len(no_login)} written-case jobs: logins missing in .env")
        ready = [j for j in ready if j not in no_login]
    for m in sorted({j["cell"]["market"] for j in ready}):
        log(f"  {m}: {len(login_pool(cfg, m))} agent logins, so at most that many testers at once")

    secrets = run_dir / "secrets.env"
    write_secrets(cfg, secrets)
    market_data = next((s.get("data_by_market", {}) for s in cfg["scenarios"]), {})
    try:
        if not a.no_po:
            po_step(a, run_dir, charter_prompt(cfg, p, run_id, a.coverage, a.target), "charter", log)

        par = a.parallel or cfg["schedules"].get("budget", {}).get("max_parallel_cells", 4)
        web = [j for j in ready if j["cell"]["surface"] == "web"]
        run_jobs(ready, cfg, par,
                 lambda j: run_job(a, cfg, j, run_dir, run_id, secrets, market_data, log), log)

        collect_case_results(cfg, a.client, run_dir, run_id, ready, log, save_history=not a.no_history)

        if not a.no_scenarios:
            done = set()
            for scen in [s for s in cfg["scenarios"] if s["id"] in p["scenarios"]]:
                for j in web:
                    key = (j["cell"]["brand"], j["cell"]["market"])
                    if key in done:
                        continue
                    done.add(key)
                    run_scenario(a, cfg, scen, j["cell"], run_dir, run_id, secrets, log)

        if not a.no_po:
            po_step(a, run_dir, triage_prompt(cfg, run_dir, run_id), "triage", log)
            log(f"report: {run_dir / 'report.md'}")
    finally:
        write_usage(run_dir, a.usage, log)
        secrets.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
