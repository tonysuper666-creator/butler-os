#!/usr/bin/env python3
"""Comprehensive verification suite for updated fleet/computer.py and fleet/machines.json."""
import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

FLEET_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FLEET_DIR))
os.environ["DISPATCH_NO_DEVICES"] = "1"

import computer  # noqa: E402

FREE = {"locked": False, "idle_s": 9000, "in_session": True}
ALL = lambda name, path=None: "/bin/" + name
ONLY = lambda *names: (lambda name, path=None: "/bin/" + name if name in names else None)


def mem():
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript(computer.DDL)
    con.execute("CREATE TABLE asset(key TEXT PRIMARY KEY, state TEXT)")
    return con


class ComputerFullTests(unittest.TestCase):
    def setUp(self):
        self.keep_and = computer.android_state
        self.keep_ios_u = computer.ios_udid
        self.keep_ios_s = computer.ios_device_state
        computer.android_state = lambda serial=None: "ok"
        computer.ios_udid = lambda: "00008160-0016684436680036"
        computer.ios_device_state = lambda udid=None: "ok"

    def tearDown(self):
        computer.android_state = self.keep_and
        computer.ios_udid = self.keep_ios_u
        computer.ios_device_state = self.keep_ios_s

    def test_each_target_gets_a_background_tool(self):
        con = mem()
        got = {t: computer.route(t, None, con, FREE, ALL) for t in computer.ROUTES}
        self.assertEqual(
            {t: r.get("tool") for t, r in got.items()},
            {
                "web": "agent-browser",
                "ios-simulator": "simctl",
                "ios-device": "devicectl",
                "android": "adb",
                "mac-vm": "tart",
                "mac-app": "agent-desktop",
                "windows-app": "uia",
            },
        )
        self.assertTrue(all(r["background"] for r in got.values()))
        self.assertEqual(got["ios-device"]["udid"], "00008160-0016684436680036")

    def test_ios_device_lock_and_disconnect_states(self):
        con = mem()
        computer.ios_udid = lambda: None
        computer.ios_device_state = lambda udid=None: "none"
        self.assertIn("没有接着", computer.route("ios-device", None, con, FREE, ALL)["refuse"])

        computer.ios_udid = lambda: "00008160-0016684436680036"
        computer.ios_device_state = lambda udid=None: "locked"
        self.assertIn("锁着屏", computer.route("ios-device", None, con, FREE, ALL)["refuse"])

    def test_ios_device_guards_forbid_destructive_or_personal_ops(self):
        self.assertIsNone(
            computer.guard(
                "ios-device",
                ["xcodebuild", "test", "-scheme", "OrbitApp", "-destination", "id=00008160-0016684436680036"],
            )
        )
        for bad in (
            ["xcrun", "devicectl", "device", "reboot", "--device", "00008160-0016684436680036"],
            ["xcrun", "devicectl", "manage", "erase", "--device", "00008160-0016684436680036"],
            ["xcrun", "devicectl", "device", "unpair", "--device", "00008160-0016684436680036"],
            ["xcrun", "devicectl", "device", "hid", "button"],
        ):
            self.assertIsNotNone(computer.guard("ios-device", bad), bad)
        self.assertIn("不操作", computer.guard("ios-device", ["xcrun", "devicectl", "device", "process", "launch", "com.tencent.xin.wechat"]))

    def test_unroll_ps_avoids_base64_false_positive_and_catches_encoded_denylist(self):
        enc = lambda s: base64.b64encode(s.encode("utf-16-le")).decode()
        title = "fleet-check-99999"
        good_cmd = [
            "powershell",
            "-Sta",
            "-NoProfile",
            "-EncodedCommand",
            enc(computer.WIN_UIA.replace("__FORM__", enc(computer.WIN_FORM.replace("__TITLE__", title))).replace("__TITLE__", title)),
        ]
        self.assertIsNone(computer.guard("windows-app", good_cmd))
        sneaky_cmd = ["powershell", "-NoProfile", "-EncodedCommand", enc("Start-Process wechat.exe")]
        self.assertIn("不操作", computer.guard("windows-app", sneaky_cmd))

    def test_win_desk_session0_bridge_behavior(self):
        keep_local = computer._win_desk_local
        keep_live = computer._win_bridge_live
        try:
            computer._win_desk_local = lambda: {
                "locked": False,
                "idle_s": None,
                "session": 0,
                "console": 1,
                "in_session": False,
                "signed_in": True,
                "desktop": None,
            }
            computer._win_bridge_live = lambda: {
                "locked": False,
                "idle_s": 600,
                "session": 1,
                "console": 1,
                "in_session": True,
                "signed_in": True,
                "desktop": "Default",
                "bridged": True,
                "bridge_ver": computer.WIN_BRIDGE_VER,
            }
            d = computer.win_desk()
            self.assertTrue(d["in_session"])
            self.assertEqual(d["idle_s"], 600)
            self.assertIsNone(computer.desk_refusal(d))

            # Active human (<180s) still stops work
            computer._win_bridge_live = lambda: {
                "locked": False,
                "idle_s": 42,
                "session": 1,
                "console": 1,
                "in_session": True,
                "signed_in": True,
                "desktop": "Default",
                "bridged": True,
            }
            self.assertIn("正在用", computer.desk_refusal(computer.win_desk()))
        finally:
            computer._win_desk_local = keep_local
            computer._win_bridge_live = keep_live

    def test_ingest_accepts_ios_device_records(self):
        con = mem()
        computer.ready(con)
        keep_db, computer.DB = computer.DB, Path(tempfile.mkdtemp()) / "none.db"
        keep_buf, computer.BUF = computer.BUF, Path(tempfile.mkdtemp()) / "tool_run.jsonl"
        try:
            computer.record(None, "devicectl", "ios-device", "OrbitApp", "TON-2543", "QA-Neon-M", True, False, 4.5, "真机测试通过")
            txt = computer.BUF.read_text(encoding="utf-8")
        finally:
            computer.DB, computer.BUF = keep_db, keep_buf
        self.assertEqual(computer.ingest(con, txt, "oldmbp"), 1)
        row = con.execute("SELECT machine, tool, target, ok FROM tool_run").fetchone()
        self.assertEqual(row, ("oldmbp", "devicectl", "ios-device", 1))

    def test_machines_json_contract(self):
        reg = json.loads((FLEET_DIR / "machines.json").read_text(encoding="utf-8"))
        oldmbp = reg["machines"]["oldmbp"]
        winbox = reg["machines"]["winbox"]
        self.assertIn("ios-device", oldmbp["caps"])
        self.assertIn("desktop-ui", winbox["caps"])
        self.assertNotIn("desktop-ui", winbox.get("reserved") or {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
