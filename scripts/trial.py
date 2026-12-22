"""Run the same known cases on several models and compare the verdicts with the client's own testers.

  python scripts/trial.py --client huspy --dry-run          # show the plan and the most it can cost
  python scripts/trial.py --client huspy                    # run all models, one after the other
  python scripts/trial.py --client huspy --models haiku     # only one model
  python scripts/trial.py --client huspy --report <trialId> # rebuild the comparison, runs nothing

Writes runs/<client>/trial-<trialId>.md. The runs do not change the nightly case rotation.
"""
import argparse, csv, datetime, math, pathlib, subprocess, sys
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def read_csv(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def score(expected, rows):
    """expected: {case id: 'pass'|'fail'}; rows: case_results.csv of one model."""
    got = {r["case"]: r["status"] for r in rows}
    s = {"agree": [], "missed": [], "false_alarm": [], "no_verdict": []}
    for case, want in expected.items():
        have = got.get(case, "not_run")
        kind = ("no_verdict" if have not in ("pass", "fail") else "agree" if have == want
                else "missed" if want == "fail" else "false_alarm")
        s[kind].append(case)
    return s


def report(expected, results):
    """results: {model: (case rows, usage rows)} -> markdown"""
    n = len(expected)
    out = ["# Model trial", "", f"{n} cases with a known answer: {list(expected.values()).count('fail')} the client's testers "
           f"failed, {list(expected.values()).count('pass')} they passed.", "",
           "| Model | Agrees with testers | Missed failures | False alarms | No verdict | Cost | Cost per verdict | Minutes per case |",
           "|---|---|---|---|---|---|---|---|"]
    status, actual = {}, {}
    for model, (rows, usage) in results.items():
        s = score(expected, rows)
        cost = sum(float(u["cost_usd"] or 0) for u in usage)
        secs = sum(float(u["seconds"] or 0) for u in usage)
        verdicts = n - len(s["no_verdict"])
        out.append(f"| {model} | {len(s['agree'])} of {n} | {len(s['missed'])} | {len(s['false_alarm'])} | {len(s['no_verdict'])} "
                   f"| ${cost:.2f} | {f'${cost / verdicts:.2f}' if verdicts else '-'} | {secs / 60 / n:.1f} |")
        stopped = [u["call"] for u in usage if u["ended"] == "timeout"]
        if stopped:
            out.append(f"\n{model}: {len(stopped)} session(s) timed out. Their cost is not counted.\n")
        status[model] = {r["case"]: r["status"] for r in rows}
        actual[model] = {r["case"]: r["actual"] for r in rows}
    out += ["", "Costs are at API prices. A missed failure is the worst result: the model said pass where a tester saw a bug.", "",
            "## Check by hand", "", "The bug may be fixed since, or the web app may differ from the phone app the testers used.", ""]
    for case, want in expected.items():
        odd = {m: status[m].get(case, "not_run") for m in results if status[m].get(case, "not_run") != want}
        if odd:
            out.append(f"- **{case}**: testers said {want}")
            out += [f"  - {m}: {st}. {' '.join((actual[m].get(case) or '').split())[:300]}" for m, st in odd.items()]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", required=True)
    ap.add_argument("--models", nargs="*")
    ap.add_argument("--report", metavar="TRIAL_ID")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--claude-bin", default="")
    a = ap.parse_args()
    t = yaml.safe_load((ROOT / "clients" / a.client / "trial.yaml").read_text())
    expected = {c: want for want in ("fail", "pass") for c in t["cases"][f"expect_{want}"]}
    unknown = set(a.models or []) - set(t["models"])
    if unknown:
        sys.exit(f"Unknown models: {', '.join(sorted(unknown))}. Known: {', '.join(t['models'])}")
    models = {m: v for m, v in t["models"].items() if not a.models or m in a.models}
    trial = a.report or datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    runs = ROOT / "runs" / a.client

    if not a.report:
        per_job = yaml.safe_load((ROOT / "clients" / a.client / "apps.yaml").read_text())["cases"]["per_job"]
        sessions = math.ceil(len(expected) / per_job)
        print(f"{len(expected)} cases x {len(models)} models, {sessions} sessions each. "
              f"Hard limit ${sum(v['max_usd'] for v in models.values()) * sessions} at API prices.", flush=True)
        for name, m in models.items():
            cmd = [sys.executable, str(ROOT / "orchestrator/run.py"), "--client", a.client, "--coverage", "deep",
                   "--markets", t["market"], "--surfaces", t["surface"], "--cases", *expected,
                   "--model", m["id"], "--budget-per-job", str(m["max_usd"]), "--run-id", f"trial-{trial}-{name}",
                   "--no-history", "--no-po", "--no-scenarios"]
            cmd += ["--claude-bin", a.claude_bin] if a.claude_bin else []
            cmd += ["--dry-run"] if a.dry_run else []
            print(f"== {name} ({m['id']})", flush=True)
            if subprocess.run(cmd).returncode:
                sys.exit(f"The {name} run failed, so the trial stopped. Finished models: --report {trial}")
            if not a.dry_run and not any(int(u["output"] or 0) for u in read_csv(runs / f"trial-{trial}-{name}" / "usage.csv")):
                sys.exit("Claude did no work in this run (logins missing in .env, plan limit reached, or not signed in). Trial stopped.")
        if a.dry_run:
            return

    done = {m: (read_csv(runs / f"trial-{trial}-{m}" / "case_results.csv"), read_csv(runs / f"trial-{trial}-{m}" / "usage.csv"))
            for m in t["models"]}
    done = {m: v for m, v in done.items() if v[0]}
    if not done:
        sys.exit(f"No results found for trial {trial}.")
    out = runs / f"trial-{trial}.md"
    out.write_text(report(expected, done))
    print(out.read_text() + f"\nSaved to {out}")


if __name__ == "__main__":
    main()
