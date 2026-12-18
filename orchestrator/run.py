"""QA agency orchestrator (skeleton).

Usage:
  python orchestrator/run.py --client huspy --coverage smoke --dry-run
  python orchestrator/run.py --client huspy --target feature:matching --coverage deep

Flow: load config -> expand matrix -> PO agent writes charter -> dispatch tester agents
(per cell, in parallel) -> multi-actor scenarios -> PO triage -> report + file issues.
--dry-run prints the plan without driving any app.
"""
import argparse, itertools, json, pathlib, datetime
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(client):
    c = ROOT / "clients" / client
    return {
        "apps": yaml.safe_load((c / "apps.yaml").read_text()),
        "personas": yaml.safe_load((ROOT / "agency/personas.yaml").read_text())["personas"],
        "schedules": yaml.safe_load((c / "schedules.yaml").read_text()),
        "scenarios": [yaml.safe_load(p.read_text()) for p in (c / "scenarios").glob("*.yaml")],
    }


def expand_cells(apps, coverage):
    cells = []
    for brand, b in apps["brands"].items():
        for market in b["markets"]:
            locales = apps["markets"][market]["locales"]
            if coverage != "deep":
                locales = locales[:1]            # primary locale only
            for surface, locale in itertools.product(apps["surfaces"], locales):
                cells.append({"brand": brand, "market": market, "surface": surface,
                              "locale": locale, "rtl": b["rtl"] or locale == "ar"})
    return cells


def pick_personas(personas, coverage):
    if coverage == "smoke":
        return ["busy_agent"]
    return list(personas)


def plan(cfg, coverage, target):
    cells = expand_cells(cfg["apps"], coverage)
    personas = pick_personas(cfg["personas"], coverage)
    jobs = [{"cell": c, "persona": p} for c in cells for p in personas
            if not (p == "arabic_rtl_agent" and not c["rtl"])]
    scenarios = [s["id"] for s in cfg["scenarios"]
                 if target in ("project", None) or target.split(":")[-1] in s["id"]]
    return {"cells": len(cells), "jobs": jobs, "scenarios": scenarios}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", required=True)
    ap.add_argument("--coverage", default="smoke", choices=["smoke", "release", "deep"])
    ap.add_argument("--target", default="project")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    cfg = load(a.client)
    p = plan(cfg, a.coverage, a.target)
    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    out = ROOT / "runs" / a.client / run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "plan.json").write_text(json.dumps(p, indent=2, ensure_ascii=False))
    print(f"run {run_id}: {p['cells']} cells, {len(p['jobs'])} tester jobs, scenarios {p['scenarios']}")
    if a.dry_run:
        return
    # TODO phase 2: PO agent (Claude Agent SDK) reads context/ + plan.json -> charter.md
    # TODO phase 2: tester agents per job via Playwright MCP (web) / Appium or mobile MCP (apps)
    # TODO phase 3: scenario_runner for multi-actor scenarios with shared state + sync barriers
    # TODO phase 3: PO triage -> tracker + report.md
    raise SystemExit("Live run not wired yet: phase 2. Use --dry-run.")


if __name__ == "__main__":
    main()
