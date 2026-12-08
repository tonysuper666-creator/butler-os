import unittest
import sqlite3
import datetime as dt
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_core as tc
import dispatch_shadow as core
import intel
import model_fit as fit

T = dt.datetime(2026, 12, 7, tzinfo=dt.timezone.utc)


def rec(e, i, **kw):
    r = dict(model="gpt-6.2-sol", effort=e, family="Codex", src="core", effort_src="dispatch",
             difficulty="normal", domain="dev", result="ok", checked_by="Claude", verdict="pass",
             at="2026-12-07", lease=i, wait_s=5, run_s=60, usd=.2, in_tok=200, cache_tok=0, out_tok=100, usage_scope="exact_trigger")
    r.update(kw)
    return r


class FitTests(unittest.TestCase):
    def tearDown(self):
        core.FIT.clear()

    def test_unknown_and_backfill_not_credited(self):
        rows = [rec("medium", i, effort_src="unknown") for i in range(10)]
        rows += [rec("medium", i, src="backfill") for i in range(10,20)]
        self.assertEqual(fit.profiles(rows), {})
        self.assertEqual(intel.level("gpt-6.2-sol", "Extra High"), "xhigh")
        self.assertEqual(fit.effort({"model":"grok-4.7"}), "")
        self.assertEqual(fit.effort({"model":"grok-4.7","effort":"medium"}), "medium")

    def test_exact_difficulty_and_real_independent_evidence(self):
        rows = [rec("high", i) for i in range(10)]
        rows += [rec("medium", i+10, difficulty="light") for i in range(10)]
        p = fit.profiles(rows)
        a = {"model":"gpt-6.2-sol","effort":"medium"}
        self.assertTrue(fit.proven(fit.evidence(p,a,"dev","light")))
        self.assertFalse(fit.proven(fit.evidence(p,a,"dev","normal")))
        self.assertEqual(fit.rank(p,a,"dev","normal"),(0,3))
        rows += [rec("medium", i+20, checked_by=None) for i in range(10)]
        self.assertFalse(fit.proven(fit.evidence(fit.profiles(rows),a,"dev","normal")))

    def test_retries_cost_coverage_and_regression(self):
        rows = [rec("medium", i) for i in range(9)]
        rows += [rec("medium", 10, result="failed", checked_by=None, verdict=None, usd=None)]
        rows += [rec("medium", 11, result="failed", fault="quota")]
        a = {"model":"gpt-6.2-sol","effort":"medium"}
        p = fit.evidence(fit.profiles(rows),a,"dev","normal")
        self.assertEqual((p["n"],p["ok"],p["outside"]),(10,9,1))
        self.assertIsNone(p["usd_per_delivery"])
        self.assertEqual(p["sec_per_delivery"],72.2)
        self.assertTrue(fit.proven(p))
        rows += [rec("medium", i, verdict="returned", rework=1) for i in range(12,19)]
        p = fit.evidence(fit.profiles(rows),a,"dev","normal")
        self.assertTrue(fit.poor(p))

    def test_new_dispatch_has_provenance_old_backfill_does_not(self):
        with sqlite3.connect(":memory:") as db:
            db.row_factory=sqlite3.Row
            it=intel.Intel(db)
            for i,src in enumerate(("core","backfill"),1):
                it.open(i,T,"TON-1","B","gpt-6.2-sol","Codex","studio","dev","light","继续做",src=src,effort="medium")
                it.close(i,"ok",None,3,60)
            self.assertEqual([r[0] for r in db.execute("SELECT effort_src FROM work ORDER BY lease")],["dispatch","unknown"])

    def test_reconcile_terminal_lease_does_not_invent_effort_or_quality(self):
        from pathlib import Path
        import tempfile
        import core_store
        with tempfile.TemporaryDirectory() as tmp:
            st=core_store.Store(Path(tmp)/"core.db")
            it=intel.Intel(st.db)
            n=st.issue("TON-9","Builder-H","studio","继续做","fp",T)
            it.open(n,T,"TON-9","Builder-H","gpt-6.2-sol","Codex","studio","dev","normal","继续做")
            st.mark(n,"done",T,run_id="test-run",secs=83)
            self.assertEqual(it.reconcile_closed(),1)
            self.assertEqual(it.reconcile_closed(),0)
            row=it._rows("SELECT * FROM work WHERE lease=?",n)[0]
            self.assertEqual((row["result"],row["run_s"],row["effort_src"]),("ok",83,"unknown"))
            self.assertIsNone(row["verdict"])
            self.assertIsNone(row["in_tok"])
            st.db.close()

    def test_actual_model_and_level_in_runtime_usage(self):
        self.assertEqual(fit.reported({"usage":[{"model":"gemini-4-neon-medium"}]}),("gemini-4-neon","medium"))
        self.assertEqual(fit.reported({"usage":[{"model":"gpt-6.2-sol"}]}),("gpt-6.2-sol",""))
        self.assertEqual(fit.reported({"usage":[{"model":"gpt-6.2-sol"},{"model":"gpt-6.2-astra"}]}),("",""))
        self.assertEqual(fit.band({}, {"model":"gpt-6.2-sol","effort":"high"},"dev","normal"),1)

    def roster(self):
        return {"agents": {
            "Builder-X": dict(tc.agent("codex","winbox"),model="gpt-6.2-astra",effort="xhigh"),
            "Builder-H": dict(tc.agent("codex","winbox"),model="gpt-6.2-astra",effort="high"),
            "Builder-M": dict(tc.agent("antigravity","winbox"),model="gemini-4-neon-medium",effort="medium"),
            "QA-H": dict(tc.agent("antigravity","winbox"),model="gemini-4-neon-high",effort="high"),
            "QA-M": dict(tc.agent("claude","winbox"),model="claude-sonnet-5-5",effort="medium"),
            "QA-Same": dict(tc.agent("codex","winbox"),model="gpt-6.2-sol",effort="medium"),
        }}

    def card(self,d="light",**kwargs):
        c=tc.card(actor="agent_build",assignee="Builder-X",assignee_vendor="codex",status="todo",comments=[],metadata={},**kwargs)
        c["label"].update(difficulty=d,work="engineering",next_action="按既有规格修改",exits=["agent"])
        return c

    def test_fresh_light_medium_normal_high_hard_keeps_expert(self):
        for d,name in (("light","Builder-M"),("normal","Builder-H"),("hard","Builder-X")):
            p=core.propose(self.card(d),self.roster(),tc.FLEET,tc.QUOTA,tc.NO_LOAD)
            self.assertEqual(p["agent"],name)
            self.assertEqual(p["model_fit"]["difficulty"],d)

    def test_active_continuity_pin_and_critical_exit(self):
        for key,value in (("runs",[{"status":"running"}]),("metadata",{"core.pin_agent":True})):
            c=self.card(); c[key]=value
            self.assertIn("blocked",core.propose(c,self.roster(),tc.FLEET,tc.QUOTA,tc.NO_LOAD))
        c=self.card(); c["label"]["exits"]=["agent","release"]
        self.assertIn("blocked",core.propose(c,self.roster(),tc.FLEET,tc.QUOTA,tc.NO_LOAD))
        c.update(assignee="Builder-H", built_by="Builder-H")
        self.assertEqual(core.propose(c,self.roster(),tc.FLEET,tc.QUOTA,tc.NO_LOAD)["agent"],"Builder-H")

    def test_qa_independence_and_effort(self):
        c=self.card("normal")
        c.update(status="in_review",built_vendor="codex")
        c["label"].update(actor="agent_qa",work="verify")
        p=core.propose(c,self.roster(),tc.FLEET,tc.QUOTA,tc.NO_LOAD)
        self.assertEqual(p["agent"],"QA-M")
        self.assertNotEqual(p["vendor"],"codex")
        self.assertEqual(p["model_fit"]["wanted"], "medium")

    def test_opus_and_xhigh_only_after_two_task_failures(self):
        roster = self.roster()
        roster["agents"]["Builder-H"]["model"] = "claude-opus-5-5"
        c = self.card("normal")
        c["tries"] = [{"work":"继续做","state":"failed","reason":"quota"}]
        failure = {"work":"继续做","state":"failed","reason":"assertion failed"}
        for i in range(3):
            with self.subTest(failures=i):
                p = core.propose(c, roster, tc.FLEET, tc.QUOTA, tc.NO_LOAD)
                self.assertEqual(p["agent"], "Builder-X" if i == 2 else "Builder-M")
                self.assertEqual(p["model_fit"]["difficulty"], "hard" if i == 2 else "normal")
            c["tries"].append(failure)
        c["tries"] = []
        del roster["agents"]["Builder-M"]
        self.assertIn("blocked", core.propose(c, roster, tc.FLEET, tc.QUOTA, tc.NO_LOAD))
        c["label"]["difficulty"] = "light"
        roster["agents"]["Runner-Hydrogen"] = dict(tc.agent("antigravity","winbox"), model="gemini-4-hydrogen-medium")
        self.assertEqual(core.propose(c, roster, tc.FLEET, tc.QUOTA, tc.NO_LOAD)["agent"], "Runner-Hydrogen")

    def test_work_and_levels_keep_distinct_first_pass_and_token_cost(self):
        rows = [rec("medium", 1, domain="docs", work_type="docs"),
                rec("medium", 2, domain="docs", work_type="research", verdict="returned"),
                rec("high", 3, domain="docs", work_type="docs", checked_by=None, out_tok=500)]
        p = fit.profiles(rows)
        doc, research, high = [p[("gpt-6.2-sol", e, w, "normal")] for e,w in
                               (("medium","docs"), ("medium","research"), ("high","docs"))]
        self.assertEqual((doc["first_pass_rate"], research["first_pass_rate"], high["first_pass_rate"]), (1, 0, None))
        self.assertEqual((doc["tokens_per_delivery"], high["tokens_per_delivery"]), (300, 700))

    def test_hourly_ledger_replay_preserves_observed_levels_and_totals(self):
        with patch.object(sys, "path", [str(Path(core.__file__).resolve().parents[1] / "sync"), *sys.path]):
            import token_ledger
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token_ledger.sqlite3"
            with patch.object(token_ledger, "STATE_DIR", Path(tmp)), patch.object(token_ledger, "DB_PATH", path):
                db = token_ledger.init_db()
            buckets = {}
            for session, effort in (("s1", "medium"), ("s2", "high"), ("s3", "medium"), ("s3", "high")):
                token_ledger._add_bucket(buckets, "2026-12-07T01", "2026-12-07", session, "gpt-6.2-sol-" + effort,
                                         "openai", "winbox", "Multica", "test", 20, 5, 10)
            with db:
                for _ in range(2):
                    token_ledger.upsert_hourly_buckets(db, buckets)
            db.close()
            ledger = {r["effort"]: r for r in intel.ledger_view(T, lambda *args: 1, path)}
            self.assertEqual({e: r["calls"] for e,r in ledger.items()}, {"medium": 1, "high": 1, "": 2})
            self.assertEqual(sum(r["in"] + r["cache"] + r["out"] for r in ledger.values()), 140)

    def test_token_counts_and_api_prices_do_not_compare_subscription_pools(self):
        agents = {"A": {"model":"gpt-a", "effort":"high"}, "B": {"model":"gpt-b", "effort":"high"}}
        rows = [rec("high", i, model="gpt-a", in_tok=800, usd=None) for i in range(10)]
        rows += [rec("high", i+10, model="gpt-b", in_tok=200, usd=None) for i in range(10)]
        self.assertEqual(fit.order(fit.profiles(rows), ["A","B"], agents, "engineering", "normal"), ["A","B"])
        # An actual time advantage wins with independent QA; cheap API list rates never do.
        rows = [dict(r, run_s=20, usd=100) if r["model"]=="gpt-b" else dict(r,usd=.01) for r in rows]
        self.assertEqual(fit.order(fit.profiles(rows), ["A","B"], agents, "engineering", "normal"), ["B","A"])

    def test_unpriced_run_does_not_become_free(self):
        u=core.run_usage([{"provider":"mcode","model":"unknown","input_tokens":10,"output_tokens":10,"cache_read_tokens":0,"cache_write_tokens":0}])
        self.assertIsNone(u["usd"])


if __name__=="__main__":
    unittest.main()
