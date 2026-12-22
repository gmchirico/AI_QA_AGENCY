import argparse, copy, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "orchestrator"), str(ROOT / "scripts")]
import import_cases, run

CELL = {"brand": "huspy", "market": "ae", "surface": "web", "locale": "en", "rtl": False, "ready": True}


def case(i, **kw):
    return {"id": f"T-{i}", "area": "Home", "priority": "P0", "state": "STAG READY", "markets": ["ae"], "surfaces": ["web"],
            "writes": False, "given": "g", "when": "w", "then": "t", "sheet": f"T!{i}", **kw}


def cfg(cases, history=None, writes=True):
    return {"cases": cases, "case_history": history or {}, "apps": {
        "environment": {"allow_writes": writes},
        "cases": {"states": ["STAG READY"], "available_needs": ["second_agent"], "per_job": 6,
                  "coverage": {"smoke": {"priorities": ["P0"], "max_cases": 3}}}}}


ARGS = argparse.Namespace(cases=None, max_cases=0)


class Markets(unittest.TestCase):
    def check(self, scope, given, want):
        self.assertEqual(import_cases.markets(scope, given)[0], want)

    def test_flags_and_text(self):
        self.check("🌍", "Home", ["ae", "es", "it", "sa"])
        self.check("🇪🇸, 🇮🇹", "Address step", ["es", "it"])
        self.check("🇦🇪", "Spain or Italy: status New", ["es", "it"])
        self.check("🌍", "Non-UAE: open buy opp", ["es", "it", "sa"])
        self.check("🇦🇪🇪🇸", "UAE, KSA or Spain (Villalba agents): open buy opp", ["ae", "es", "sa"])


class Picking(unittest.TestCase):
    def ids(self, c, args=ARGS):
        return [x["id"] for x in run.pick_cases(c, "smoke", "project", CELL, args)[0]]

    def test_leaves_out_what_cannot_run(self):
        c = [case(1), case(2, state="DEV READY"), case(3, needs=["ops_user"]), case(4, markets=["es"]),
             case(5, surfaces=["ios"]), case(6, priority="P1"), case(7, writes=True)]
        self.assertEqual(self.ids(cfg(c, writes=False)), ["T-1"])

    def test_rotation(self):
        h = {"T-1|ae|web": {"status": "pass", "run_id": "2"}, "T-2|ae|web": {"status": "pass", "run_id": "1"},
             "T-3|ae|web": {"status": "fail", "run_id": "2"}}
        c = [case(1), case(2), case(3), case(4), case(5, human_results={"po": "fail"})]
        self.assertEqual(self.ids(cfg(c, h)), ["T-3", "T-5", "T-4"])

    def test_failures_do_not_fill_the_run(self):
        h = {f"T-{i}|ae|web": {"status": "fail", "run_id": "1"} for i in (1, 2, 3)}
        self.assertEqual(self.ids(cfg([case(i) for i in range(1, 7)], h)), ["T-1", "T-4", "T-5"])

    def test_two_agent_cases_get_two_browsers(self):
        jobs = run.case_jobs(None, CELL, [case(1), case(2, needs=["second_agent"])], 6)
        self.assertEqual([(j["cases"], j.get("actors")) for j in jobs],
                         [(["T-1"], None), (["T-2"], ["agent_a", "agent_b"])])


class HuspyLibrary(unittest.TestCase):
    def test_ids_unique_and_prompts_render(self):
        c = run.load("huspy")
        ids = [x["id"] for x in c["cases"]]
        self.assertEqual(len(ids), len(set(ids)))
        c = copy.deepcopy(c)
        c["accounts"] = {"ae": {f"agent_{i}": {"user_env": "NOPE"} for i in (1, 2)}}
        args = argparse.Namespace(cases=None, max_cases=0, brands=None, markets=["ae"], surfaces=["web"], personas=None,
                                  no_cases=False, max_jobs=0)
        jobs = [j for j in run.plan(c, "release", "project", args)["jobs"] if j.get("cases")]
        self.assertTrue(any(j.get("actors") for j in jobs))
        for j in jobs:
            prompt = run.case_prompt(c, j, "RUN", {})
            for i in j["cases"]:
                self.assertIn(i, prompt)


if __name__ == "__main__":
    unittest.main()
