"""The one entry for operating a screen: background tools only, a stop where a person's desktop, a lock screen or a
system prompt begins, and a record that tells a tool working from a tool rightly refusing."""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["DISPATCH_NO_DEVICES"] = "1"
import computer  # noqa: E402
import dispatch_shadow as core  # noqa: E402

FREE = {"locked": False, "idle_s": 9000, "in_session": True}
ALL = lambda name, path=None: "/bin/" + name
ONLY = lambda *names: (lambda name, path=None: "/bin/" + name if name in names else None)


def mem():
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript(computer.DDL)
    con.execute("CREATE TABLE asset(key TEXT PRIMARY KEY, state TEXT)")
    return con


class Routing(unittest.TestCase):
    def setUp(self):
        self.keep = (computer.android_state, computer.ios_udid, computer.ios_device_state)
        computer.android_state = lambda serial=None: "ok"
        computer.ios_udid = lambda: "00008160-0016684436680036"
        computer.ios_device_state = lambda udid=None: "ok"

    def tearDown(self):
        computer.android_state, computer.ios_udid, computer.ios_device_state = self.keep

    def test_each_target_gets_a_background_tool(self):
        con = mem()
        got = {t: computer.route(t, None, con, FREE, ALL) for t in computer.ROUTES}
        self.assertEqual({t: r.get("tool") for t, r in got.items()},
                         {"web": "agent-browser", "ios-simulator": "simctl", "ios-device": "devicectl", "android": "adb", "mac-vm": "tart", "mac-app": "agent-desktop", "windows-app": "uia"})
        self.assertTrue(all(r["background"] for r in got.values()))

    def test_a_locked_screen_or_a_person_at_the_keyboard_stops_work_on_the_desktop_only(self):
        con = mem()
        self.assertIn("锁着屏", computer.route("mac-app", None, con, {"locked": True, "idle_s": 99999, "in_session": True}, ALL)["refuse"])
        self.assertIn("正在用", computer.route("mac-app", None, con, {"locked": False, "idle_s": 20, "in_session": True}, ALL)["refuse"])
        for t in ("web", "ios-simulator", "mac-vm", "android"):                 # none of these touch this machine's desktop
            self.assertEqual(computer.route(t, None, con, {"locked": True, "idle_s": 1}, ALL).get("refuse"), None, t)

    def test_a_screen_saver_that_does_not_lock_is_not_a_lock_screen(self):
        """The zenbook keeps its OLED screen saver on and has no password: agents work behind it, and it is left running."""
        self.assertEqual(computer.saver_or_lock("Default", False, False), {})
        self.assertEqual(computer.saver_or_lock("Screen-saver", False, False), {"screensaver": True})
        self.assertIs(computer.saver_or_lock("Screen-saver", False, True)["locked"], True)        # leaving it lands on the lock screen
        self.assertIs(computer.saver_or_lock("Screen-saver", True, False)["locked"], True)        # the session manager says locked
        self.assertIsNone(computer.saver_or_lock("Screen-saver", False, None)["locked"])          # cannot tell: unknown, which stops the work
        self.assertIsNone(computer.saver_or_lock("Screen-saver", None, False)["locked"])
        self.assertEqual(computer.saver_or_lock("Winlogon", False, False), {"locked": True})
        con = mem()
        idle = {"locked": False, "idle_s": 15411, "in_session": True, "desktop": "Screen-saver", "screensaver": True}
        self.assertIsNone(computer.desk_refusal(idle))
        self.assertEqual(computer.route("windows-app", None, con, idle, ALL)["tool"], "uia")
        self.assertIn("锁着屏", computer.desk_refusal(dict(idle, locked=True)))
        self.assertNotIn("TON-", computer.SAVER_NOTE)

    def test_chat_personal_and_system_prompts_are_never_operated(self):
        con = mem()
        for app in ("微信", "Discord", "System Settings", "1Password", "某某银行", "consent.exe"):
            self.assertIn("不操作", computer.route("mac-app", app, con, FREE, ALL)["refuse"], app)
        self.assertEqual(computer.route("mac-app", "OrbitApp Dev", con, FREE, ALL)["tool"], "agent-desktop")

    def test_there_is_no_foreground_mode_and_nothing_is_unlocked(self):
        self.assertIn("前台", computer.guard("mac-app", ["agent-desktop", "mouse-click", "100", "200"]))
        self.assertIn("前台", computer.guard("mac-app", ["agent-desktop", "click", "@e3", "--headed"]))
        self.assertIsNone(computer.guard("mac-app", ["agent-desktop", "click", "@e3"]))
        self.assertIsNone(computer.guard("android", ["adb", "shell", "input", "keyevent", "26"]))     # an unlocked test device may be driven
        computer.android_state = lambda serial=None: "locked"
        self.assertIn("锁屏", computer.guard("android", ["adb", "shell", "input", "keyevent", "26"]))
        self.assertIn("锁着屏", computer.route("android", None, mem(), FREE, ALL)["refuse"])
        computer.android_state = lambda serial=None: "none"
        self.assertIn("没有接着", computer.route("android", None, mem(), FREE, ALL)["refuse"])

    def test_a_new_tool_is_offered_only_after_its_trial_and_the_record_reorders(self):
        con = mem()
        self.assertEqual(computer.route("mac-app", None, con, FREE, ALL)["tool"], "agent-desktop")       # Peekaboo is installed but not tried: not offered
        con.execute("INSERT INTO asset VALUES('repo:openclaw/Peekaboo', '试用')")
        self.assertEqual(computer.route("mac-app", None, con, FREE, ALL)["tool"], "peekaboo")
        for i in range(6):                                                       # ... and it turns out to fail here while the old tool works
            computer.record(con, "peekaboo", "mac-app", None, None, None, i == 0, False, 3, "")
            computer.record(con, "agent-desktop", "mac-app", None, None, None, True, False, 2, "")
        self.assertEqual(computer.route("mac-app", None, con, FREE, ALL)["tool"], "agent-desktop")
        self.assertIn("没有能在后台", computer.route("mac-app", None, con, FREE, ONLY("xcrun"))["refuse"])

    def test_a_refusal_is_recorded_as_a_stop_not_as_a_failure(self):
        con = mem()
        computer.record(con, "agent-desktop", "mac-app", None, "TON-1", "a", None, True, 0, "锁着屏")
        computer.record(con, "agent-desktop", "mac-app", None, "TON-1", "a", True, False, 2.0, "")
        s = computer.stats(con)[0]
        self.assertEqual((s["runs"], s["worked"], s["stopped"]), (1, 1, 1))

    def test_what_cannot_be_read_counts_as_a_reason_to_stay_away(self):
        con = mem()
        service = {"locked": False, "idle_s": None, "in_session": False}          # Windows over ssh: the session manager says unlocked, nothing says who is at the keyboard
        self.assertIn("不在桌面会话", computer.route("windows-app", None, con, service, ALL)["refuse"])
        self.assertIn("读不到最近一次", computer.route("windows-app", None, con, {"locked": False, "idle_s": None, "in_session": True}, ALL)["refuse"])
        self.assertIn("是否锁屏", computer.route("mac-app", None, con, {"locked": None, "idle_s": 900, "in_session": True}, ALL)["refuse"])
        self.assertEqual(computer.route("windows-app", None, con, FREE, ALL)["tool"], "uia")
        self.assertEqual(computer.route("web", None, con, service, ALL)["tool"], "agent-browser")       # its own browser needs no desktop

    def test_records_from_other_machines_come_in_once(self):
        con = mem()
        computer.ready(con)
        keep, computer.DB = computer.DB, Path(tempfile.mkdtemp()) / "none.db"     # a machine without a ledger writes to its buffer
        buf, computer.BUF = computer.BUF, Path(tempfile.mkdtemp()) / "tool_run.jsonl"
        try:
            computer.record(computer.db(), "uia", "windows-app", None, "TON-9", "QA-Neon-Z", None, True, 0, "锁着屏")
            computer.record(computer.db(), "agent-browser", "web", None, "TON-9", "QA-Neon-Z", True, False, 3.2, "打开→点击→断言")
            text = computer.BUF.read_text(encoding="utf-8") + "not a record\n" + '{"uid": "x", "target": "web"}\n'
        finally:
            computer.DB, computer.BUF = keep, buf
        self.assertEqual(computer.ingest(con, text, "zenbook"), 2)
        self.assertEqual(computer.ingest(con, text, "zenbook"), 0)                 # collected again: nothing is added
        self.assertEqual(con.execute("SELECT machine, tool, ok, refused FROM tool_run ORDER BY id").fetchall(), [("zenbook", "uia", None, 1), ("zenbook", "agent-browser", 1, 0)])

    def test_the_core_tells_models_which_interface_work_is_the_agents_own(self):
        self.assertIn("模拟器", core.STANDING_RULES)
        self.assertIn("不抢鼠标", core.STANDING_RULES)


class TestAuthTightening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.keep_state = computer.android_state
        self.keep_serial = computer.adb_serial
        self.keep_adb = computer.adb
        self.keep_sleep = computer.time.sleep
        self.keep_db = computer.DB
        self.keep_buf = computer.BUF
        computer.android_state = lambda serial=None: "ok"
        computer.adb_serial = lambda: "SER123"
        computer.time.sleep = lambda _s: None
        computer.DB = Path(self.tmp.name) / "none.db"
        computer.BUF = Path(self.tmp.name) / "tool_run.jsonl"

    def tearDown(self):
        computer.android_state = self.keep_state
        computer.adb_serial = self.keep_serial
        computer.adb = self.keep_adb
        computer.time.sleep = self.keep_sleep
        computer.DB = self.keep_db
        computer.BUF = self.keep_buf
        self.tmp.cleanup()

    def _run_cli(self, argv):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = computer.main(argv)
        return code, buf.getvalue()

    def test_rejects_production_package_everywhere(self):
        vpn_xml = (
            '<hierarchy>'
            '<node package="com.android.vpndialogs" text="OrbitApp 想要设置一个 VPN 连接" bounds="[0,0][1080,800]"/>'
            '<node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" bounds="[600,900][900,1020]"/>'
            '</hierarchy>'
        )
        self.assertIsNone(computer.TEST_PKG_RE.fullmatch("com.orbitapp.android"))
        self.assertIsNone(computer.find_test_auth_button(vpn_xml, "com.orbitapp.android"))

        called = []
        computer.adb = lambda *a, **k: (called.append(a) or (0, ""))
        res = computer.grant_test_auth(serial="SER123", pkg="com.orbitapp.android", con=mem())
        self.assertFalse(res["ok"])
        self.assertIn("refused", res)
        self.assertEqual(called, [])
        code, _ = self._run_cli(["grant-test-auth", "--serial", "SER123", "--pkg", "com.orbitapp.android"])
        self.assertEqual(code, 3)

    def test_vpn_dialog_matches_only_when_naming_our_app_inside_dialog(self):
        foreign_vpn = (
            '<hierarchy>'
            '<node package="com.android.vpndialogs" text="网络连接请求" bounds="[100,400][980,500]"/>'
            '<node package="com.android.vpndialogs" text="Clash 想要设置一个 VPN 连接" bounds="[100,500][980,800]"/>'
            '<node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" bounds="[600,900][900,1020]"/>'
            '</hierarchy>'
        )
        foreign_vpn_with_distractor = (
            '<hierarchy>'
            '<node package="com.orbitapp.android.lab" text="OrbitApp" bounds="[0,0][1080,1920]"/>'
            '<node package="com.android.vpndialogs" text="OtherVPN wants to set up a VPN connection" bounds="[100,500][980,800]"/>'
            '<node package="com.android.vpndialogs" resource-id="android:id/button1" text="OK" bounds="[600,900][900,1020]"/>'
            '</hierarchy>'
        )
        our_vpn_zh = (
            '<hierarchy>'
            '<node package="com.android.vpndialogs" text="OrbitApp（测试）想要设置一个 VPN 连接" bounds="[100,500][980,800]"/>'
            '<node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" bounds="[600,900][900,1020]"/>'
            '</hierarchy>'
        )
        our_vpn_en = (
            '<hierarchy>'
            '<node package="com.android.vpndialogs" text="OrbitApp Lab wants to set up a VPN connection" bounds="[100,500][980,800]"/>'
            '<node package="com.android.vpndialogs" resource-id="android:id/button1" text="OK" bounds="[600,900][900,1020]"/>'
            '</hierarchy>'
        )
        self.assertIsNone(computer.find_test_auth_button(foreign_vpn, "com.orbitapp.android.lab"))
        self.assertIsNone(computer.find_test_auth_button(foreign_vpn_with_distractor, "com.orbitapp.android.lab"))
        self.assertEqual(computer.find_test_auth_button(our_vpn_zh, "com.orbitapp.android.lab"), ("vpn_consent", (750, 960)))
        self.assertEqual(computer.find_test_auth_button(our_vpn_en, "com.orbitapp.android.lab"), ("vpn_consent", (750, 960)))

    def test_permission_dialog_matches_only_our_notification_permission(self):
        our_location = (
            '<hierarchy>'
            '<node package="com.android.permissioncontroller" text="允许 OrbitApp 获取此设备的位置信息吗？" bounds="[100,500][980,700]"/>'
            '<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_foreground_only_button" text="仅在使用该应用时允许" bounds="[200,800][880,900]"/>'
            '<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" bounds="[200,920][880,1020]"/>'
            '</hierarchy>'
        )
        foreign_contacts_distractor = (
            '<hierarchy>'
            '<node package="com.orbitapp.android.lab" text="OrbitApp 发送通知" bounds="[0,0][1080,1920]"/>'
            '<node package="com.android.permissioncontroller" text="允许 陌生应用 访问您的通讯录吗？" bounds="[100,500][980,700]"/>'
            '<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" bounds="[200,920][880,1020]"/>'
            '</hierarchy>'
        )
        foreign_notif_distractor = (
            '<hierarchy>'
            '<node package="com.android.systemui" text="OrbitApp" bounds="[0,0][1080,120]"/>'
            '<node package="com.android.permissioncontroller" text="允许 陌生应用 发送通知吗？" bounds="[100,500][980,700]"/>'
            '<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" bounds="[200,920][880,1020]"/>'
            '</hierarchy>'
        )
        our_notif_zh = (
            '<hierarchy>'
            '<node package="com.android.permissioncontroller" text="要允许“OrbitApp”向您发送通知吗？" bounds="[100,500][980,700]"/>'
            '<node package="com.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="允许" bounds="[200,920][880,1020]"/>'
            '</hierarchy>'
        )
        our_notif_en = (
            '<hierarchy>'
            '<node package="com.google.android.permissioncontroller" text="Allow OrbitApp to send you notifications?" bounds="[100,500][980,700]"/>'
            '<node package="com.google.android.permissioncontroller" resource-id="com.android.permissioncontroller:id/permission_allow_button" text="Allow" bounds="[200,920][880,1020]"/>'
            '</hierarchy>'
        )
        self.assertIsNone(computer.find_test_auth_button(our_location, "com.orbitapp.android.lab"))
        self.assertIsNone(computer.find_test_auth_button(foreign_contacts_distractor, "com.orbitapp.android.lab"))
        self.assertIsNone(computer.find_test_auth_button(foreign_notif_distractor, "com.orbitapp.android.lab"))
        self.assertEqual(computer.find_test_auth_button(our_notif_zh, "com.orbitapp.android.lab"), ("runtime_permission", (540, 970)))
        self.assertEqual(computer.find_test_auth_button(our_notif_en, "com.orbitapp.android.lab"), ("runtime_permission", (540, 970)))

    def test_installer_dialog_rejects_foreign_app_with_background_distractor(self):
        foreign_install_distractor = (
            '<hierarchy>'
            '<node package="com.orbitapp.android.lab" text="OrbitApp" bounds="[0,0][1080,1920]"/>'
            '<node package="com.oplus.appdetail" text="其他软件 发现新版本" bounds="[0,0][1080,1920]"/>'
            '<node package="com.oplus.appdetail" text="继续安装" bounds="[400,1500][700,1620]"/>'
            '</hierarchy>'
        )
        our_install = (
            '<hierarchy>'
            '<node package="com.oplus.appdetail" text="OrbitApp 发现新版本" bounds="[0,0][1080,1920]"/>'
            '<node package="com.oplus.appdetail" text="继续安装" bounds="[400,1500][700,1620]"/>'
            '</hierarchy>'
        )
        self.assertIsNone(computer.find_test_auth_button(foreign_install_distractor, "com.orbitapp.android.lab"))
        self.assertEqual(computer.find_test_auth_button(our_install, "com.orbitapp.android.lab"), ("installer_confirm", (550, 1560)))

    def test_grant_test_auth_fails_with_nonzero_exit_when_vpn_not_allowed(self):
        def fake_adb(*args, serial=None, t=30):
            if args[:3] == ("shell", "appops", "get"):
                return (0, "Uid mode: ACTIVATE_VPN: ignore\n")
            if args[:2] == ("shell", "cat"):
                return (0, "<hierarchy><node package='com.orbitapp.android.lab' text='登录'/></hierarchy>")
            return (0, "")

        computer.adb = fake_adb
        con = mem()
        res = computer.grant_test_auth(serial="SER123", pkg="com.orbitapp.android.lab", con=con)
        self.assertFalse(res["ok"])
        self.assertFalse(res["vpn_allow"])
        self.assertEqual(res["clicked"], [])
        self.assertEqual(con.execute("SELECT ok, refused FROM tool_run").fetchone(), (0, 0))
        code, _ = self._run_cli(["grant-test-auth", "--serial", "SER123", "--pkg", "com.orbitapp.android.lab"])
        self.assertEqual(code, 3)

    def test_grant_test_auth_succeeds_with_zero_exit_when_vpn_allowed(self):
        tapped = []

        def fake_adb(*args, serial=None, t=30):
            if args[:3] == ("shell", "input", "tap"):
                tapped.append((args[3], args[4]))
                return (0, "")
            if args[:2] == ("shell", "cat"):
                if not tapped:
                    return (0, '<hierarchy><node package="com.android.vpndialogs" text="OrbitApp 想要设置一个 VPN 连接" bounds="[0,0][1080,800]"/><node package="com.android.vpndialogs" resource-id="android:id/button1" text="确定" bounds="[600,900][900,1020]"/></hierarchy>')
                return (0, "<hierarchy/>")
            if args[:3] == ("shell", "appops", "get"):
                return (0, "Uid mode: ACTIVATE_VPN: allow\n" if tapped else "ACTIVATE_VPN: ignore\n")
            return (0, "")

        computer.adb = fake_adb
        con = mem()
        res = computer.grant_test_auth(serial="SER123", pkg="com.orbitapp.android.lab", con=con)
        self.assertTrue(res["ok"])
        self.assertTrue(res["vpn_allow"])
        self.assertEqual(res["clicked"], ["vpn_consent@(750,960)"])
        self.assertEqual(con.execute("SELECT ok, refused FROM tool_run").fetchone(), (1, 0))

        tapped.clear()
        code, _ = self._run_cli(["grant-test-auth", "--serial", "SER123", "--pkg", "com.orbitapp.android.lab"])
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
