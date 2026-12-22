"""Import a client's test case workbook into clients/<client>/cases/.

  python scripts/import_cases.py --client huspy "~/Downloads/H3 Test Repository _ Real State App.xlsx"

Rules live in clients/<client>/cases/mapping.yaml. Tester names, dates and free-text comments stay
in the workbook: only the last pass/fail per testing group is kept. Prints what changed.
"""
import argparse, collections, hashlib, pathlib, re, sys
import openpyxl, yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
FLAGS = {"🇦🇪": "ae", "🇪🇸": "es", "🇮🇹": "it", "🇸🇦": "sa"}
ALL = ["ae", "es", "it", "sa"]
NAMES = {"uae": "ae", "spain": "es", "es": "es", "italy": "it", "it": "it", "ksa": "sa"}
COLS = {"product": "Product", "scope": "Country Scope", "area": "Area", "given": "GIVEN", "when": "WHEN",
        "then": "THEN", "priority": "Critical Flow", "state": "STATE"}
AREAS = {"VIsits": "Visits", "PROFILE": "Profile", "HOME": "Home", "APP": "App", "Client HUB": "Client Hub",
         "Buy/rent Opportunity Creation": "Buy/Rent Opportunity Creation", "My Schedule Widget": "My Schedule",
         "Sell/Lease Oppo": "Sell/Lease Opportunity"}
RESULTS = {"pass (staging)": "pass", "pass (prod)": "pass", "fail": "fail", "not ready": "not_ready"}


def text(v):
    return re.sub(r"[ \t]+", " ", str(v)).strip() if v is not None else ""


def markets(scope, given):
    """Markets from the flags, corrected when GIVEN names its market. Returns (markets, corrected)."""
    base = ALL if "🌍" in scope else [m for f, m in FLAGS.items() if f in scope]
    name = r"(?:UAE|Spain|Italy|KSA|ES|IT)"
    m = re.match(rf"\[?({name}(?:(?:\s*,\s*|\s*/\s*|\s+or\s+){name})*)(?:\]|:|\s*\(|\s+(?:buy|sell)\b)", given)
    if m:
        named = [NAMES[n.lower()] for n in re.findall(name, m[1])]
    elif re.search(r"non-UAE", given, re.I):
        named = [x for x in base if x != "ae"]
    elif re.search(r"PSP is not enabled|market without PSP", given):
        named = [x for x in base if x != "es"]
    elif re.search(r"PSP is enabled", given):
        named = ["es"]
    else:
        named = base
    named = [x for x in ALL if x in named]
    return named, set(named) != set(base)


def results(header, row, state_col):
    """Last human verdicts: the first tester column is the product owner, the rest are 'others'."""
    testers = [i for i in range(state_col + 1, len(header))
               if header[i] and not header[i].startswith(("Comments", "Testing Date", "Readiness"))]
    out = {}
    for i in testers:
        r = RESULTS.get(text(row[i]).lower())
        if r:
            out.setdefault("po" if i == testers[0] else "others", []).append(r)
    # a single fail outweighs passes from the other testers
    rank = ["fail", "not_ready", "pass"]
    return {k: min(v, key=rank.index) for k, v in out.items()}


def build(ws, tab, rules):
    head_row = next(r for r in range(1, 10) if any(text(c.value).startswith("GIVEN") for c in ws[r]))
    header = [text(c.value) for c in ws[head_row]]
    col = {k: next(i for i, h in enumerate(header) if h.startswith(v)) for k, v in COLS.items()}
    rows = []
    for cells in ws.iter_rows(min_row=head_row + 1):
        row = [c.value for c in cells]
        d = {k: text(row[i]) for k, i in col.items()}
        if d["when"] and d["then"]:
            rows.append((cells[0].row, row, d, {"Web App": "web", "KARVEL": "karvel"}.get(d["product"], "agent_app")))
    wordings = collections.Counter(f"{p}|{d['given']}|{d['when']}" for _, _, d, p in rows)
    cases = []
    for row_no, row, d, product in rows:
        mk, corrected = markets(d["scope"], d["given"])
        gw = d["given"] + "\n" + d["when"]
        needs = [n["need"] for n in rules["needs"]
                 if tab["team"] in n.get("teams", [tab["team"]]) and re.search(n["match"], gw, re.I)]
        writes = (not re.search(rules["read_only"], d["when"], re.I)
                  or bool(re.search(rules["read_only_unless"], d["when"], re.I)))
        if (writes and tab["team"] in ("properties", "portals") and "portal_publish" not in needs
                and re.search(rules["portal_push_when_given"], d["given"], re.I)):
            needs.append("portal_publish")
        if product == "karvel":
            surfaces = ["karvel"]
        elif product == "web":
            surfaces = ["web"]
        elif tab.get("separate_web_rows") or "mobile" in needs:
            surfaces = ["android", "ios"]
        else:
            surfaces = ["web", "android", "ios"]
        # id = hash of the wording, so it survives rows moving; per-country variants of one row add their scope
        key = f"{product}|{d['given']}|{d['when']}"
        if wordings[key] > 1:
            key += f"|{d['scope']}"
        c = {"id": f"{tab['prefix']}-" + hashlib.sha1(key.encode()).hexdigest()[:6],
             "area": AREAS.get(d["area"], d["area"]), "priority": d["priority"], "state": d["state"],
             "markets": mk, "surfaces": surfaces, "writes": writes}
        if needs:
            c["needs"] = needs
        if re.search(rules["stop_before_submit"], d["when"], re.I):
            c["stop_before_submit"] = True
        if "(assumed" in d["then"].lower():
            c["assumed"] = True
        if corrected:
            c["scope_in_sheet"] = d["scope"]
        c.update({k: d[k] for k in ("given", "when", "then")})
        known = results(header, row, col["state"])
        if known:
            c["human_results"] = known
        c["sheet"] = f"{ws.title}!{row_no}"
        cases.append(c)
    return cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("workbook"); ap.add_argument("--client", required=True)
    a = ap.parse_args()
    out = ROOT / "clients" / a.client / "cases"
    rules = yaml.safe_load((out / "mapping.yaml").read_text())
    wb = openpyxl.load_workbook(pathlib.Path(a.workbook).expanduser(), data_only=True)
    old = {c["id"]: c for p in out.glob("*.cases.yaml") for c in yaml.safe_load(p.read_text())["cases"]}
    new = {}
    for key, tab in rules["tabs"].items():
        ws = next((w for w in wb if w.title.startswith(key + " (")), None)
        if ws is None:
            sys.exit(f"Tab '{key} (…)' not found in the workbook.")
        cases = build(ws, tab, rules)
        for c in cases:
            if c["id"] in new:
                sys.exit(f"Duplicate case {c['id']} ({c['sheet']} and {new[c['id']]['sheet']}): make GIVEN or WHEN differ.")
            new[c["id"]] = c
        (out / f"{tab['team']}.cases.yaml").write_text(
            "# Generated by scripts/import_cases.py. Do not edit: change the sheet or mapping.yaml and re-import.\n"
            + yaml.safe_dump({"source": ws.title, "cases": cases}, allow_unicode=True, sort_keys=False, width=110))
    q = next((w for w in wb if w.title.startswith("Open questions")), None)
    if q is not None:
        names = rules.get("open_question_areas", {})
        qs = [{"area": names.get(text(r[1]), text(r[1])), "question": text(r[2]), **({"answer": text(r[3])} if text(r[3]) else {})}
              for r in q.iter_rows(min_row=2, max_col=4, values_only=True) if text(r[2])]
        (out / "open_questions.yaml").write_text(
            "# Generated by scripts/import_cases.py from the 'Open questions' tab.\n"
            + yaml.safe_dump({"questions": qs}, allow_unicode=True, sort_keys=False, width=110))
    gone, added = old.keys() - new.keys(), new.keys() - old.keys()
    changed = [i for i in new.keys() & old.keys()
               if any(new[i].get(k) != old[i].get(k) for k in ("then", "state", "priority", "markets"))]
    print(f"{len(new)} cases ({len(added)} new, {len(changed)} changed, {len(gone)} removed)")
    print("state:", dict(collections.Counter(c["state"] for c in new.values())))
    fixed = [c for c in new.values() if "scope_in_sheet" in c]
    print(f"{len(fixed)} cases where GIVEN names other markets than Country Scope:")
    for c in fixed:
        print(f"  {c['sheet']}: {c['scope_in_sheet']} -> {','.join(c['markets'])} | {c['given'][:70]}")


if __name__ == "__main__":
    main()
