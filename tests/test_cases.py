import argparse, collections, copy, json, os, pathlib, sys, tempfile, threading, time, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "orchestrator"), str(ROOT / "scripts")]
import import_cases, run, trial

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

    def test_case_without_a_verdict_goes_behind_the_untried(self):
        h = {"T-1|ae|web": {"status": "not_run", "run_id": "1"}, "T-2|ae|web": {"status": "pass", "run_id": "0"}}
        self.assertEqual(self.ids(cfg([case(1), case(2), case(3), case(4)], h)), ["T-3", "T-4", "T-1"])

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
            self.assertLessEqual(len(j["cases"]), 2)
            j["accounts"] = ["agent_1", "agent_2"][:len(j.get("actors") or [1])]
            prompt = run.case_prompt(c, j, "RUN", {})
            for i in j["cases"]:
                self.assertIn(i, prompt)
            self.assertNotIn("human_results", prompt)

    def test_trial_cases_match_the_testers(self):
        lib = {x["id"]: x for x in run.load("huspy")["cases"]}
        t = run.yaml.safe_load((ROOT / "clients/huspy/trial.yaml").read_text())
        for want in ("pass", "fail"):
            for i in t["cases"][f"expect_{want}"]:
                self.assertEqual(set(lib[i]["human_results"].values()), {want}, i)
                self.assertTrue(t["market"] in lib[i]["markets"] and t["surface"] in lib[i]["surfaces"] and not lib[i].get("needs"), i)


class Scheduling(unittest.TestCase):
    """Two jobs never hold the same login or phone at the same time."""
    def run_all(self, jobs, logins, par=6):
        c = {"accounts": {m: {f"agent_{i}": {"user_env": f"T_{m}_{i}"} for i in range(1, n + 1)} for m, n in logins.items()},
             "use_cases": {"use_cases": []}}
        env = {f"T_{m}_{i}": f"{m}{i}" for m, n in logins.items() for i in range(1, n + 1)}
        lock, held, peak, done = threading.Lock(), collections.Counter(), collections.Counter(), []

        def start(j):
            keys = [f"{j['cell']['market']}.{s}" for s in j["accounts"]] + [j["cell"]["surface"], "all"]
            with lock:
                held.update(keys)
                for k in keys:
                    peak[k] = max(peak[k], held[k])
            time.sleep(0.02)
            with lock:
                held.subtract(keys)
                done.append(j["id"])
            if j.get("boom"):
                raise ValueError("boom")
        with mock.patch.dict(os.environ, env):
            run.run_jobs(jobs, c, par, start, log=lambda m: None)
        self.assertEqual(sorted(done), sorted(j["id"] for j in jobs))
        return peak

    def job(self, i, market="ae", surface="web", **kw):
        return {"id": str(i), "cell": {"market": market, "surface": surface}, "cases": ["x"], "use_cases": [], **kw}

    def test_one_tester_per_login(self):
        pair = self.job("pair", actors=["agent_a", "agent_b"])
        peak = self.run_all([self.job(i) for i in range(6)] + [pair] + [self.job(9, boom=True)], {"ae": 2})
        self.assertEqual((peak["ae.agent_1"], peak["ae.agent_2"], peak["web"]), (1, 1, 2))

    def test_phones_have_their_own_queues(self):
        jobs = [self.job(f"{s}{i}", surface=s) for s in ("android", "ios") for i in range(3)]
        peak = self.run_all(jobs, {"ae": 4})
        self.assertEqual((peak["android"], peak["ios"], peak["all"]), (1, 1, 2))

    def test_web_limit(self):
        self.assertEqual(self.run_all([self.job(i) for i in range(8)], {"ae": 5}, par=3)["web"], 3)

    def test_same_user_twice_is_one_login(self):
        c = {"accounts": {"ae": {"agent_1": {"user_env": "A"}, "agent_2": {"user_env": "B"}, "agent_3": {"user_env": "C"}}}}
        with mock.patch.dict(os.environ, {"A": "x", "B": "x", "C": ""}):
            self.assertEqual(run.login_pool(c, "ae"), ["agent_1"])


class Collecting(unittest.TestCase):
    def test_stopped_session_keeps_finished_cases(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(run, "ROOT", pathlib.Path(d)):
            rd = pathlib.Path(d) / "runs/c/R"
            (rd / "jobs/a/results").mkdir(parents=True)
            (rd / "jobs/a/results/T-1.json").write_text(json.dumps({"id": "T-1", "status": "pass"}))
            c = cfg([case(i) for i in range(1, 5)], {"T-2|ae|web": {"status": "fail", "run_id": "Q"}})
            jobs = [{"id": "a", "cell": CELL, "cases": ["T-1", "T-2", "T-3"], "call": {"ended": "max_budget", "started": True}},
                    {"id": "b", "cell": CELL, "cases": ["T-4"], "call": {"ended": "api_error", "started": False}}]
            run.collect_case_results(c, "c", rd, "R", jobs, lambda m: None)
            got = {k.split("|")[0]: (v["status"], v["run_id"]) for k, v in c["case_history"].items()}
        self.assertEqual(got, {"T-1": ("pass", "R"), "T-2": ("fail", "R"), "T-3": ("not_run", "R")})


class Trial(unittest.TestCase):
    def test_score(self):
        rows = [{"case": c, "status": s} for c, s in (("a", "fail"), ("b", "pass"), ("c", "fail"), ("d", "blocked"))]
        self.assertEqual(trial.score({"a": "fail", "b": "fail", "c": "pass", "d": "pass"}, rows),
                         {"agree": ["a"], "missed": ["b"], "false_alarm": ["c"], "no_verdict": ["d"]})


if __name__ == "__main__":
    unittest.main()
