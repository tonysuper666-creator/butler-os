import datetime as dt
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

for _p in (Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import subscription_usage as su
import dispatch_shadow as core
from test_channel_watch import acw

T = dt.datetime(2026,12,7,20,tzinfo=dt.timezone.utc)


def run(rid="one", provider="mcode", model="unknown", status="completed", **kw):
    u = dict(provider=provider, model=model, input_tokens=10, cache_write_tokens=2, cache_read_tokens=100, output_tokens=3)
    u.update(kw)
    return dict(id=rid, started_at="2026-12-07T19:00:00Z", completed_at="2026-12-07T19:01:00Z",
                status=status, usage=[u])


class Usage(unittest.TestCase):
    def test_raw_counters_and_native_channel(self):
        with sqlite3.connect(":memory:") as db:
            su.ensure(db)
            first=run()
            failed=run("two",status="failed")
            bad=run("three",cache_write_tokens=None)
            su.record(db, [su.fact(first),su.fact(first),su.fact(failed),su.fact(bad),su.fact(run("cb","codebuddy","minimax-m4"))])
            out=su.report(db,T,path=Path("/nonexistent"))
            r=out["families"][0]
            self.assertEqual((r["family"],r["runs"],r["complete"]),("MiniMax",3,2))
            self.assertEqual([r[k] for k in su.FIELDS],[30,4,300,9])
            self.assertEqual(r["native_offpeak_candidates"],3)
            self.assertIsNone(out["models"][0]["model"])
            self.assertEqual(su.measurements(run("other","antigravity","claude-sonnet")["usage"])[0]["family"],"Antigravity Claude/GPT")
            self.assertIsNone(su.measurements(run("proxy","claude","minimax-m4")["usage"])[0]["family"])
            su.record(db,[su.fact(run("three"))])
            self.assertEqual(su.report(db,T,path=Path("/nonexistent"))["families"][0]["complete"],3)
            su.record(db,[su.fact(bad)])  # replay of incomplete row does not erase known data
            self.assertEqual(su.report(db,T,path=Path("/nonexistent"))["families"][0]["complete"],3)

    def test_missing_and_multirun_not_free(self):
        u=core.run_usage(run()["usage"])
        self.assertEqual(u,{"in":12,"cache":100,"out":3,"usd":None})
        self.assertIsNone(core.run_usage(run(input_tokens=True)["usage"]))
        self.assertIsNone(core.run_usage(run(cache_read_tokens=-1)["usage"]))
        one={"id":"1","usage":u}
        two={"id":"2","usage":u}
        self.assertEqual(core.lease_usage([one,two,one])["in"],24)
        self.assertIsNone(core.lease_usage([one,{"id":"3","usage":None}]))
        self.assertIsNone(core.lease_usage([one,{"id":"1","usage":dict(u,out=4)}]))

    def test_quota_replay_reset_and_bad_values(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"quota.json"
            def take(t, used, reset, observed=None):
                return acw.record_quota_readings({"minimax":{"used":used,"reset":reset,"source":"minimax-api",
                     "observed_at":acw.iso(observed or t)}}, t, str(p))
            end="2026-12-08T20:00:00Z"
            self.assertTrue(take(T,10,end))
            self.assertFalse(take(T+dt.timedelta(minutes=10),10,end,T))
            self.assertFalse(take(T+dt.timedelta(minutes=10),float("nan"),end))
            self.assertTrue(take(T+dt.timedelta(hours=2),13,end))
            later=T+dt.timedelta(hours=2)
            self.assertEqual(su.quota_view(later,p)[0]["delta_pp"],3)
            self.assertEqual(acw.observed_rates(later,str(p))["MiniMax"],1.5)
            self.assertTrue(take(T+dt.timedelta(days=1,hours=1),1,"2026-12-15T20:00:00Z"))
            self.assertIsNone(su.quota_view(T+dt.timedelta(days=1,hours=1),p)[0]["delta_pp"])
            self.assertEqual(acw.observed_rates(T+dt.timedelta(days=1,hours=1),str(p)),{})
            self.assertFalse(su.quota_view(T+dt.timedelta(days=1,hours=5),p)[0]["fresh"])

    def test_offpeak_boundary_and_future(self):
        self.assertTrue(su.offpeak_candidate("2026-12-07T23:30:00Z","2026-12-08T00:59:59Z"))
        self.assertFalse(su.offpeak_candidate("2026-12-07T23:30:00Z","2026-12-08T01:00:00Z"))
        self.assertFalse(su.offpeak_candidate("2026-12-07T14:59:59Z","2026-12-07T15:01:00Z"))
        self.assertFalse(su.offpeak_candidate(None,"2026-12-07T15:01:00Z"))

    def test_codex_only_newest_actual_week_not_file_mtime_or_five_hour(self):
        with tempfile.TemporaryDirectory() as d, patch.object(acw,"now",lambda:T):
            p=Path(d)
            for name, time, window, used in (("old","2026-12-07T15:00:00Z",10080,10),
                                              ("latest","2026-12-07T19:00:00Z",10080,25),
                                              ("short","2026-12-07T19:59:00Z",300,98)):
                (p/(name+".jsonl")).write_text(json.dumps({"timestamp":time,"payload":{"rate_limits":{"limit_id":"codex","primary":{"used_percent":used,"window_minutes":window,"resets_at":T.timestamp()+86400}}}})+"\n")
            self.assertEqual(acw.codex_weekly(str(p))[0],25)

    def test_pace_curve_and_expiry_surplus_harvester(self):
        # 1. Near reset (3h left on 168h weekly window) with 60% unused -> harvest_surplus!
        p_harvest = su.pace_verdict(40.0, "2026-12-07T23:00:00Z", T, window_hours=168.0)
        self.assertEqual(p_harvest["verdict"], "harvest_surplus")
        self.assertEqual(p_harvest["remaining_pct"], 60.0)
        self.assertTrue(p_harvest["advisory_only"])
        # Out-of-range unverified reset horizon returns None instead of guessing
        self.assertIsNone(su.pace_verdict(20.0, "2027-02-01T00:00:00Z", T, window_hours=168.0))

        # 2. Heavy early burn (55% burned only 8h into a 168h weekly window) -> over_pace!
        p_over = su.pace_verdict(55.0, "2026-12-14T12:00:00Z", T, window_hours=168.0)
        self.assertEqual(p_over["verdict"], "over_pace")

        # 3. Exhausted (>=98%)
        self.assertEqual(su.pace_verdict(98.5, "2026-12-07T22:00:00Z", T, window_hours=168.0)["verdict"], "exhausted")

        # 4. 5h rolling window (<45m left with 45% unused -> harvest_surplus)
        self.assertEqual(su.window_hours_for_pool("Claude · 5h", "claude-5h"), 5.0)
        p_5h = su.pace_verdict(55.0, "2026-12-07T20:30:00Z", T, window_hours=5.0)
        self.assertEqual(p_5h["verdict"], "harvest_surplus")

        harvestable = su.harvestable_pools([
            {"pool": "Codex", "fresh": True, "pace": p_harvest},
            {"pool": "Claude", "fresh": True, "pace": p_over},
        ])
        self.assertEqual([x["pool"] for x in harvestable], ["Codex"])

if __name__=="__main__":
    unittest.main()
