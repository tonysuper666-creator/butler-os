import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import skill_lab as lab
import core_store
import upkeep
import planner
import dispatch_shadow as core

T = dt.datetime(2026,12,7,tzinfo=dt.timezone.utc)
CID = "example/skill#design"
ROSTER = {"agents":{"Builder-S":{"vendor":"codex"},"QA-Same":{"vendor":"codex"},"QA-Other":{"vendor":"claude"},"Builder-O":{"vendor":"claude"},"QA-Third":{"vendor":"antigravity"}},"by_id":{"a":"Builder-S","b":"QA-Other"}}


def doc():
    return {"candidate":CID,"revision":"a"*40,"package_sha256":"b"*64,"artifact_sha256":"c"*64,"environment":"d"*64,
            "checks":dict.fromkeys(("provenance","license","isolated","same_conditions","no_regression"),True),
            "pairs":[{"fixture":str(i)*64,"baseline":{"quality":80,"seconds":100,"tokens":1000},"candidate":{"quality":90,"seconds":80,"tokens":800}} for i in range(1,4)]}


def mark(tag,d):
    return tag+json.dumps(d,separators=(",",":"))


def review(d, verdict="接入"):
    return {"report_sha256":lab.canonical(d),"artifact_sha256":d["artifact_sha256"],"artifacts_checked":True,"reproduced":True,"verdict":verdict}


class Lab(unittest.TestCase):
    def setUp(self):
        self.store = core_store.Store(":memory:")
        self.store.db.executescript(upkeep.DDL+lab.DDL)
        upkeep.put(self.store.db,"lab:"+CID,"技能候选",CID,T,state="待评估")

    def tearDown(self):
        self.store.db.close()

    def test_scanner_content_and_removal_not_based_on_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)/"home"; pkg=home/".claude/skills/example"; pkg.mkdir(parents=True)
            (pkg/"SKILL.md").write_text("---\nname: example\ndescription: fixture\n---\nA")
            first=lab.scan(home)
            self.assertEqual(len(first["copies"]),1)
            self.assertIsNotNone(first["copies"][0]["digest"])
            lab.observe(self.store.db,"studio",first,"one")
            (pkg/"SKILL.md").write_text("---\nname: example\ndescription: fixture\n---\nB")
            changed=lab.observe(self.store.db,"studio",lab.scan(home),"two")
            self.assertEqual(changed["changed"],["claude/example"])
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM skill_revision").fetchone()[0],2)
            lab.observe(self.store.db,"studio",None,"three")
            self.assertEqual(self.store.db.execute("SELECT state FROM skill_copy").fetchone()[0],"已观察")
            (pkg/"SKILL.md").unlink()
            lab.observe(self.store.db,"studio",lab.scan(home),"four")
            self.assertEqual(self.store.db.execute("SELECT state FROM skill_copy").fetchone()[0],"未发现")

    def test_external_links_and_sensitive_files_are_not_fingerprinted(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp)/"home"; root=home/".codex/skills"; root.mkdir(parents=True)
            other=Path(tmp)/"outside";other.mkdir()
            (other/"SKILL.md").write_text("---\nname: outside\ndescription: example\n---")
            (root/"outside").symlink_to(other,target_is_directory=True)
            pkg=root/"test";pkg.mkdir()
            (pkg/"SKILL.md").write_text("---\nname: test\ndescription: example\n---")
            (pkg/".env").write_text("synthetic-not-real")
            rows=lab.scan(home)["copies"]
            self.assertEqual(len(rows),2)
            self.assertTrue(all(r["digest"] is None for r in rows))
            self.assertNotIn("synthetic-not-real",json.dumps(rows))

    def test_objective_gates(self):
        d=doc();self.assertEqual(lab.assess(d),"接入")
        d["pairs"][0]["candidate"]["quality"]=70
        self.assertEqual(lab.assess(d),"不接入")
        d=doc();d["pairs"][1]["fixture"]=d["pairs"][0]["fixture"]
        self.assertIsNone(lab.assess(d))
        d=doc();d["checks"]["license"]=False
        self.assertIsNone(lab.assess(d))
        d=doc()
        for p in d["pairs"]:p["candidate"]=dict(p["baseline"])
        self.assertEqual(lab.assess(d),"再观察")

    def card(self,d,qa="QA-Other",run=True):
        return {"id":"TEST-1","metadata":{"plan":json.dumps({"key":"tech:"+CID+"#1"})},
                "comments":[{"by":"Builder-S","text":mark("【试验】",d)},{"by":qa,"text":mark("【复核】",review(d))}],
                "runs":[{"agent":"Builder-S","status":"completed"},{"agent":qa,"status":"completed" if run else "running"}]}

    def test_exact_card_artifact_and_independent_completed_review(self):
        d=doc()
        for c in (self.card(d,"QA-Same"),self.card(d,run=False)):
            self.assertEqual(lab.verdicts([c],ROSTER,self.store,T),[])
        c=self.card(d);c["metadata"]["plan"]=json.dumps({"key":"tech:wrong/project#1"})
        self.assertEqual(lab.verdicts([c],ROSTER,self.store,T),[])
        c=self.card(d)
        self.assertEqual(len(lab.verdicts([c],ROSTER,self.store,T)),1)
        self.assertEqual(lab.verdicts([c],ROSTER,self.store,T),[])
        self.assertEqual(self.store.db.execute("SELECT state FROM asset").fetchone()[0],"试用")

    def test_receipts_survive_comment_clipping_without_unknown_fields(self):
        d=doc();d["ignored"]="synthetic-private-text"
        c={"author_id":"a","content":"前文 "*1000+"\n"+mark("【试验】",d)}
        out=core.skill_rows([c],ROSTER)
        self.assertEqual(len(out),1)
        self.assertNotIn("synthetic-private-text",out[0]["text"])
        self.assertEqual(list(lab.extract(out[0]["text"],"【试验】"))[0],doc())

    def test_canary_uses_exact_revision_and_regression_stops(self):
        d=doc();lab.verdicts([self.card(d)],ROSTER,self.store,T)
        def usage(i,outcome,author,qa):
            u={k:d[k] for k in ("candidate","revision","package_sha256","artifact_sha256")}
            u.update(outcome=outcome,quality=95,seconds=20,tokens=100)
            check={"report_sha256":lab.canonical(u),"artifact_sha256":u["artifact_sha256"],"artifacts_checked":True,"outcome":outcome}
            return {"id":"TEST-"+str(i),"comments":[{"by":author,"text":mark("【技能成果】",u)},{"by":qa,"text":mark("【技能成果复核】",check)}],
                    "runs":[{"agent":author,"status":"completed"},{"agent":qa,"status":"completed"}]}
        for i in range(2,7):
            c=usage(i,"pass","Builder-S" if i%2==0 else "Builder-O","QA-Other" if i%2==0 else "QA-Third")
            self.assertEqual(len(lab.canary_verdicts([c],ROSTER,self.store,T)),1)
        self.assertEqual(self.store.db.execute("SELECT state FROM asset").fetchone()[0],"稳定")
        lab.canary_verdicts([usage(6,"regression","Builder-S","QA-Other")],ROSTER,self.store,T)
        self.assertEqual(self.store.db.execute("SELECT state FROM asset").fetchone()[0],"待替换")

    def test_new_revision_is_separate_and_negative_preserves_old(self):
        d=doc();lab.verdicts([self.card(d)],ROSTER,self.store,T)
        self.store.db.execute("INSERT INTO skill_upstream VALUES(?,?,?)",(CID,"e"*40,"later"))
        self.assertEqual(planner.tech(self.store)[0]["key"],"tech:"+CID+"@"+"e"*40)
        d["revision"]="e"*40
        d["pairs"][0]["candidate"]["quality"]=60
        c=self.card(d);c["id"]="TEST-2";c["metadata"]["plan"]=json.dumps({"key":"tech:"+CID+"@"+"e"*40+"#1"})
        c["comments"][1]["text"]=mark("【复核】",review(d,"不接入"))
        self.assertEqual(len(lab.verdicts([c],ROSTER,self.store,T)),1)
        self.assertEqual(self.store.db.execute("SELECT state FROM asset").fetchone()[0],"试用")
        self.assertEqual(lab.renewals(self.store.db),[])

    def test_synthetic_worktree_is_released(self):
        r=lab.worktree_pilot()
        self.assertTrue(r["passed"])
        self.assertTrue(r["cleanup"])


    def test_bare_positive_does_not_activate_and_next_candidate_not_starved(self):
        upkeep.put(self.store.db,"repo:alpha/beta","开源项目","alpha/beta",T,state="待评估")
        c={"id":"TEST-1","metadata":{},"comments":[{"by":"Builder-S","text":"【评估】alpha/beta｜结论：接入｜依据：只说好用"}]}
        self.assertEqual(planner.tech_verdicts([c],ROSTER,self.store,T),[])
        self.store.put("plan:tech:alpha/beta",{"state":"done"})
        self.assertEqual(planner.tech(self.store)[0]["key"],"tech:"+CID)

    def test_non_llm_cli_tokens_na_gates_and_anti_bypass(self):
        def cli_doc():
            d = doc()
            d["candidate"] = "example/cli-tool"
            d["checks"]["non_llm_cli"] = True
            for p in d["pairs"]:
                p["baseline"] = {"quality": 100, "seconds": 5.0, "tokens": None}
                p["candidate"] = {"quality": 100, "seconds": 0.3, "tokens": None}
            return d

        # Valid pure-CLI trial passes time gate and survives clean_doc/capture
        d = cli_doc()
        self.assertEqual(lab.assess(d), "接入")
        cleaned = lab.clean_doc("【试验】", d)
        self.assertEqual(cleaned, d)
        self.assertEqual(lab.capture(mark("【试验】", d)), [mark("【试验】", d)])

        # Pure-CLI quality regression -> 不接入; severe slowdown -> 再观察
        d = cli_doc()
        d["pairs"][0]["candidate"]["quality"] = 80
        self.assertEqual(lab.assess(d), "不接入")
        d = cli_doc()
        for p in d["pairs"]:
            p["baseline"]["seconds"] = 0.01
            p["candidate"]["seconds"] = 0.5
        self.assertEqual(lab.assess(d), "再观察")

        # Anti-bypass: null tokens without non_llm_cli=True must be rejected
        d = doc()
        for p in d["pairs"]:
            p["baseline"]["tokens"] = None
            p["candidate"]["tokens"] = None
        self.assertIsNone(lab.assess(d))

        # Anti-bypass: non_llm_cli=True with placeholder numeric tokens or mixed null/int must be rejected
        d = cli_doc()
        d["pairs"][0]["baseline"]["tokens"] = 1
        d["pairs"][0]["candidate"]["tokens"] = 1
        self.assertIsNone(lab.assess(d))
        d = cli_doc()
        d["pairs"][0]["candidate"]["tokens"] = 1
        self.assertIsNone(lab.assess(d))

        # Anti-bypass: non_llm_cli must be strictly True when present; bool tokens rejected
        d = doc()
        d["checks"]["non_llm_cli"] = False
        self.assertIsNone(lab.assess(d))
        d = doc()
        d["pairs"][0]["baseline"]["tokens"] = True
        self.assertIsNone(lab.assess(d))

    def test_canary_enforces_matching_token_mode_for_cli_and_llm(self):
        # 1. LLM trial rejects tokens=None in canary
        llm_d = doc()
        lab.verdicts([self.card(llm_d)], ROSTER, self.store, T)
        bad_llm_u = {k: llm_d[k] for k in ("candidate", "revision", "package_sha256", "artifact_sha256")}
        bad_llm_u.update(outcome="pass", quality=95, seconds=20, tokens=None)
        chk = {"report_sha256": lab.canonical(bad_llm_u), "artifact_sha256": bad_llm_u["artifact_sha256"], "artifacts_checked": True, "outcome": "pass"}
        c_bad = {"id": "TEST-LLM-NULL", "comments": [{"by": "Builder-S", "text": mark("【技能成果】", bad_llm_u)}, {"by": "QA-Other", "text": mark("【技能成果复核】", chk)}],
                 "runs": [{"agent": "Builder-S", "status": "completed"}, {"agent": "QA-Other", "status": "completed"}]}
        self.assertEqual(lab.canary_verdicts([c_bad], ROSTER, self.store, T), [])

        # 2. Pure-CLI trial accepts tokens=None in canary and rejects placeholder tokens=1
        cli_cid = "example/cli-tool"
        upkeep.put(self.store.db, "lab:" + cli_cid, "技能候选", cli_cid, T, state="待评估")
        cli_d = doc()
        cli_d["candidate"] = cli_cid
        cli_d["checks"]["non_llm_cli"] = True
        for p in cli_d["pairs"]:
            p["baseline"] = {"quality": 100, "seconds": 5.0, "tokens": None}
            p["candidate"] = {"quality": 100, "seconds": 0.3, "tokens": None}
        c_trial = {"id": "TEST-CLI-TRIAL", "metadata": {"plan": json.dumps({"key": "tech:" + cli_cid + "#1"})},
                   "comments": [{"by": "Builder-S", "text": mark("【试验】", cli_d)}, {"by": "QA-Other", "text": mark("【复核】", review(cli_d))}],
                   "runs": [{"agent": "Builder-S", "status": "completed"}, {"agent": "QA-Other", "status": "completed"}]}
        self.assertEqual(len(lab.verdicts([c_trial], ROSTER, self.store, T)), 1)

        def cli_usage(card_id, tokens_val, author="Builder-S", qa="QA-Other"):
            u = {k: cli_d[k] for k in ("candidate", "revision", "package_sha256", "artifact_sha256")}
            u.update(outcome="pass", quality=100, seconds=0.3, tokens=tokens_val)
            ck = {"report_sha256": lab.canonical(u), "artifact_sha256": u["artifact_sha256"], "artifacts_checked": True, "outcome": "pass"}
            return {"id": card_id, "comments": [{"by": author, "text": mark("【技能成果】", u)}, {"by": qa, "text": mark("【技能成果复核】", ck)}],
                    "runs": [{"agent": author, "status": "completed"}, {"agent": qa, "status": "completed"}]}

        self.assertEqual(lab.canary_verdicts([cli_usage("TEST-CLI-FAKE", 1)], ROSTER, self.store, T), [])
        self.assertEqual(len(lab.canary_verdicts([cli_usage("TEST-CLI-OK", None)], ROSTER, self.store, T)), 1)
        row = self.store.db.execute("SELECT tokens FROM skill_canary WHERE candidate=? AND card=?", (cli_cid, "TEST-CLI-OK")).fetchone()
        self.assertIsNone(row[0])


if __name__ == "__main__":
    unittest.main()
