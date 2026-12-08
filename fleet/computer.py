#!/usr/bin/env python3
"""One entry for operating a screen: which tool for which kind of target, when to stop, and a record of how it went.

An agent that has to drive an interface asks here first. The answer is the tool that does it in the background (its own
browser, a simulator, an attached test device, a virtual machine, accessibility actions), or a refusal with the reason.
There is no foreground mode: nothing here moves the pointer, takes the focus or types into whatever is in front. If the
background way does not work, the work stops and says so; it is never upgraded to taking over the desktop.

Never operated, by any tool: a lock screen, a system authorisation or administrator prompt, a CAPTCHA, a password field
of the system or of a real person's account, chat applications, and anything personal (mail, banking, trading, password
managers). Signing in to our own app under test with the repository's test account, inside a simulator, a virtual
machine or a test build, is ordinary testing and is done.

  python3 computer.py route --target ios-simulator
  python3 computer.py route --target ios-device
  python3 computer.py run --target web --card TON-1 --agent QA-Neon-S -- agent-browser --session t1 open http://127.0.0.1:8787
  python3 computer.py check          one real pass per route on this machine: open, read the state, act, verify; recorded
  python3 computer.py desk           this machine's own desktop: locked or not, how long since a person touched it
  python3 computer.py rotate --to landscape|portrait|restore     turn the attached Android device by adb, remembering how it was
  python3 computer.py stats          how each tool has done
  python3 computer.py dump           this machine's waiting records (what Studio collects)

Standard library only, no import of the dispatch core: the same file runs on every machine (macOS and Windows). Runs are
recorded in the core's ledger where that exists (Studio); elsewhere they are appended to ~/.butler/tool_run.jsonl, which
Studio collects (upkeep.py). Every record has its own id, so collecting twice adds nothing.
"""
from __future__ import annotations

import datetime as dt
import http.server
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HOME = Path.home()
WIN = sys.platform == "win32"
def _build_path() -> str:
    if not WIN:
        return f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin"
    base = os.environ.get("PATH", "")
    extras = [
        os.path.join(os.environ.get("ANDROID_HOME") or "", "platform-tools"),
        os.path.join(os.environ.get("ANDROID_HOME") or "", "emulator"),
        r"D:\Android\Sdk\platform-tools",
        r"D:\Android\Sdk\emulator",
        r"D:\agent\android-sdk\platform-tools",
        r"D:\agent\android-sdk\emulator",
    ]
    add = [p for p in extras if p and not p.startswith(("platform-tools", "emulator")) and os.path.isdir(p)]
    return ";".join(add + ([base] if base else []))


PATH = _build_path()
SHARED = Path("/Users/Shared/butler")            # a Mac whose agents run under a second account: the entry is also here, where every account can read it
BUF = (SHARED / "runs" / ("tool_run.%d.jsonl" % os.getuid()) if not sys.platform.startswith("win") and Path(__file__).resolve().parent == SHARED and (SHARED / "runs").is_dir()
       else HOME / ".butler" / "tool_run.jsonl")       # where runs wait on a machine that has no ledger of its own; one file per account in the shared place
BUF_MAX = 1_000_000                             # bytes; past this only the newest lines are kept (they were collected long ago)
DB = Path(os.environ.get("DISPATCH_SHADOW_STATE", HOME / ".local/state/dispatch-shadow")) / "core.db"
DDL = """
CREATE TABLE IF NOT EXISTS tool_run(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, tool TEXT, machine TEXT, target TEXT, app TEXT, card TEXT, agent TEXT,
  ok INTEGER, refused INTEGER NOT NULL DEFAULT 0, secs REAL, note TEXT, uid TEXT);
"""
COLS = ("at", "tool", "machine", "target", "app", "card", "agent", "ok", "refused", "secs", "note", "uid")
IDLE_MIN_S = 180          # somebody touched this machine's keyboard or mouse within this long: its own desktop is left alone
SAVER_NOTE = ("屏保在跑，没有锁屏：机器是空闲的，照常在后台干活。屏保留着护屏，不要关它，也不要为了关它去动鼠标键盘；"
              "确实要看真实画面（截图、录屏）才能做的那一步，写在卡上，其余照做")
MIN_N = 5                 # runs before a tool's success rate is allowed to reorder the candidates

# target -> candidates, first usable wins until the record says otherwise.
#   bin: the program that must be present. asset: a project that must have passed its trial (asset table) before it is offered.
#   desk: it acts on this machine's own desktop session, so the lock screen and a person at the keyboard stop it.
ROUTES = {
    "web": [{"tool": "agent-browser", "bin": "agent-browser",
             "how": "自己起的无界面浏览器，用 --session <名字> 隔离，和负责人的浏览器无关；用完 close。读页面用 snapshot，不靠截图。"}],
    "ios-simulator": [{"tool": "simctl", "bin": "xcrun",
                       "how": "xcrun simctl 启动、装包、开链接、截图都不需要模拟器窗口在前台；界面操作写成 XCUITest 用 xcodebuild test 跑。"}],
    "ios-device": [{"tool": "devicectl", "bin": "xcrun",
                    "how": "xcrun devicectl 装包、启停被测应用、读取设备与屏幕状态，界面测试与性能采集用 xcodebuild test -destination id=<udid> 或 xcrun xctrace 后台执行，不经过宿主机桌面。真机锁屏或出现系统信任/密码弹窗时止步，不解锁、不绕过。"}],
    "android": [{"tool": "adb", "bin": "adb",
                 "how": "adb 直接对设备或模拟器发指令（input、uiautomator dump、screencap），不经过这台机器的鼠标键盘。针对自家测试包（com.orbitapp.android*）的系统 VPN 授权弹窗、通知授权与 ColorOS「继续安装」确认，负责人已授权全自动处理（D1956）：调用 `computer.py grant-test-auth --serial <序列号> --pkg <包名>` 自动授权/点击确认。设备锁屏时止步，不解锁。"}],
    "mac-vm": [{"tool": "tart", "bin": "tart",
                "how": "在 Tart 虚拟机里做：那是一块独立的测试桌面，装包、点界面、来宾内本地网络授权弹窗、测试账号 sudo 输密与截图都在里面自动完成（D1956），不碰宿主机的桌面。"}],
    "mac-app": [{"tool": "peekaboo", "bin": "peekaboo", "asset": "openclaw/Peekaboo", "desk": True,
                 "how": "Peekaboo 的后台操作（试用通过后才会给出）。"},
                {"tool": "agent-desktop", "bin": "agent-desktop", "desk": True,
                 "how": "agent-desktop 的无障碍动作（snapshot、click、set-value、toggle…），不带 --headed：不移动指针、不抢焦点。只操作这次任务自己启动的开发或测试版应用。"}],
    "windows-app": [{"tool": "slipwing", "bin": "slipwing", "asset": "narmi924/slipwing", "desk": True, "how": "Slipwing（试用通过后才会给出）。"},
                    {"tool": "cua-driver", "bin": "cua-driver", "asset": "trycua/cua", "desk": True, "how": "Cua Driver（试用通过后才会给出）。"},
                    {"tool": "pc-control", "bin": "pc-control", "asset": "VortexJer/PC-Control", "desk": True, "how": "PC-Control（试用通过后才会给出）。"},
                    {"tool": "uia", "bin": "powershell", "desk": True,
                     "how": "Windows UI Automation 的模式调用（Invoke、Toggle、Value），不发鼠标键盘事件；只操作我们自己的应用窗口。出现 UAC 或登录界面就止步。"}],
}
TARGET_WORDS = {"web": "网页", "ios-simulator": "iOS 模拟器", "ios-device": "iOS 真机", "android": "安卓模拟器或测试平板", "mac-vm": "Mac 虚拟机", "mac-app": "Mac 上的应用", "windows-app": "Windows 上的应用"}
# What agents do themselves and where it stops, in one sentence for the dispatch core's prompts (dispatch_shadow.STANDING_RULES).
TEAM_RULE = ("界面测试能在 iOS 模拟器、已配对的 iOS 真机、安卓模拟器、Studio 上接着的安卓真机/平板、自己起的浏览器、Tart 虚拟机里做的，都是 agent 的活，不归负责人；"
             "安卓平板要横屏用 adb 转（computer.py rotate --to landscape），不用人去掰；测试设备与 Tart 虚拟机里针对自家测试包（OrbitApp / com.orbitapp.android*）的 VPN 授权、通知授权、ColorOS「继续安装」与来宾本地网络/sudo 授权，已获批全自动处理（D1956，安卓用 computer.py grant-test-auth 自动点过），不再等负责人；"
             "统一入口每台机器都有：Studio 是 ~/dev/butler-panel/fleet/computer.py，其余机器是 ~/.butler/computer.py（Windows 用 python 跑）；只走后台方式，后台做不了就止步写明原因，不抢鼠标、不抢焦点；"
             "锁屏、宿主机系统隐私授权/UAC、验证码、宿主机与真人私人账号的密码框、聊天软件和个人应用一律不操作；"
             "在模拟器、虚拟机或测试构建里，用仓库自带的测试账号登录我们自己的被测应用是正常测试，照常做")
TEST_PKG_RE = re.compile(r"^com\.orbitapp\.android(?:\.[A-Za-z0-9_]+)+$")
NOTIFICATION_PERM_RE = re.compile(
    r"(?:发送|推送|显示|接收)通知|通知权限|\bsend\s+(?:you\s+)?notifications?\b|\bpost\s+notifications?\b",
    re.I,
)
NEVER_APP = re.compile(r"微信|wechat|weixin|discord|telegram|slack|messages|信息|whatsapp|qq|钉钉|飞书|lark|mail|邮件|outlook|keychain|钥匙串|1password|bitwarden|"
                       r"银行|bank|券商|交易|trading|broker|支付|alipay|paypal|system settings|系统设置|securityagent|loginwindow|consent\.exe|uac", re.I)
PHYSICAL = re.compile(r"(^|\s)(--headed|mouse-move|mouse-click|mouse-down|mouse-up|mouse-wheel|hover|drag|double-click|triple-click|key-down|key-up)(\s|$)")
WIN_PHYSICAL = re.compile(r"\b(SendInput|mouse_event|keybd_event|SetCursorPos)\b|Cursor\]::Position|SendKeys::Send", re.I)
UNLOCK = re.compile(r"input\s+(keyevent\s+(26|82|KEYCODE_POWER|KEYCODE_MENU|KEYCODE_WAKEUP)|swipe|text)|locksettings|wm\s+dismiss-keyguard", re.I)
IOS_FORBID = re.compile(r"\b(erase|reset|reboot|restart|unpair|credentials|hid)\b", re.I)
WIN_BRIDGE = HOME / ".butler" / "desk_bridge.json"
WIN_BRIDGE_VER = 2


def iso(t: dt.datetime | None = None) -> str:
    return (t or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def argv_of(cmd: list[str]) -> list[str]:
    """On Windows a tool installed by npm is a .cmd shim: it is found by its full path and started through cmd."""
    if not WIN or not cmd:
        return cmd
    full = shutil.which(cmd[0])
    if full and full.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", full] + cmd[1:]
    return [full or cmd[0]] + cmd[1:]


def call(cmd: list[str], timeout: int = 15) -> tuple[int, str]:
    """(exit code, what it printed). 124 when it ran out of time, 127 when it could not be started."""
    try:
        r = subprocess.run(argv_of(cmd), stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=dict(os.environ, PATH=PATH))
        return r.returncode, (r.stdout or "") + (r.stderr or "" if r.returncode else "")
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError as e:
        return 127, str(e)


def out(cmd: list[str], timeout: int = 15) -> str:
    code, text = call(cmd, timeout)
    return text if code == 0 else ""


def machine() -> str:
    """The fleet's name for this machine (~/.config/butler/machine-name), else its host name."""
    try:
        name = (HOME / ".config/butler/machine-name").read_text(encoding="utf-8").strip()
    except OSError:
        name = ""
    if not name:
        try:
            name = (HOME / ".butler/machine-name").read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
    if not name:
        try:
            name = (SHARED / "machine-name").read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
    return (os.environ.get("FLEET_MACHINE") or name or (os.environ.get("COMPUTERNAME") if WIN else out(["/bin/hostname", "-s"])) or "unknown").strip()[:40]


def _win_desk_local() -> dict:
    """Windows, read only, in the calling process's own session."""
    import ctypes
    from ctypes import wintypes as wt
    res = {"locked": None, "idle_s": None, "session": None, "console": None, "in_session": False, "signed_in": None, "desktop": None}
    k32, u32, wts = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32"), ctypes.WinDLL("wtsapi32")
    me = wt.DWORD()
    k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(me))
    k32.WTSGetActiveConsoleSessionId.restype = wt.DWORD
    con = k32.WTSGetActiveConsoleSessionId()
    res["session"], res["console"] = me.value, None if con == 0xFFFFFFFF else con

    class Level1(ctypes.Structure):
        _fields_ = [("SessionId", wt.ULONG), ("SessionState", wt.c_int if hasattr(wt, "c_int") else ctypes.c_int), ("SessionFlags", wt.LONG), ("WinStationName", wt.WCHAR * 33), ("UserName", wt.WCHAR * 21),
                    ("DomainName", wt.WCHAR * 18), ("LogonTime", ctypes.c_longlong), ("ConnectTime", ctypes.c_longlong), ("DisconnectTime", ctypes.c_longlong),
                    ("LastInputTime", ctypes.c_longlong), ("CurrentTime", ctypes.c_longlong), ("IncomingBytes", wt.DWORD), ("OutgoingBytes", wt.DWORD), ("IncomingFrames", wt.DWORD),
                    ("OutgoingFrames", wt.DWORD), ("IncomingCompressedBytes", wt.DWORD), ("OutgoingCompressedBytes", wt.DWORD)]

    class InfoEx(ctypes.Structure):
        _fields_ = [("Level", wt.DWORD), ("Data", Level1)]

    wts.WTSQuerySessionInformationW.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.DWORD)]
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    if res["console"] is not None:
        buf, n = ctypes.c_void_p(), wt.DWORD()
        if wts.WTSQuerySessionInformationW(None, res["console"], 25, ctypes.byref(buf), ctypes.byref(n)) and buf.value:      # 25: WTSSessionInfoEx
            d = ctypes.cast(buf, ctypes.POINTER(InfoEx)).contents.Data
            res["signed_in"] = bool(d.UserName)
            res["locked"] = True if d.SessionFlags == 0 else False if d.SessionFlags == 1 else None     # WTS_SESSIONSTATE_LOCK, _UNLOCK; anything else is unknown
            if d.LastInputTime and d.CurrentTime >= d.LastInputTime:                                    # filled for remote sessions, zero for the console
                res["idle_s"] = int((d.CurrentTime - d.LastInputTime) / 10_000_000)
            wts.WTSFreeMemory(buf)
        if res["signed_in"] is False:
            res["locked"] = True                              # nobody is signed in: the sign-in screen is what is showing
    if res["session"] not in (None, 0) and res["session"] == res["console"]:
        res["in_session"] = True

        class LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]
        li = LastInput(ctypes.sizeof(LastInput), 0)
        k32.GetTickCount.restype = wt.DWORD
        if u32.GetLastInputInfo(ctypes.byref(li)):
            res["idle_s"] = ((k32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) // 1000
        u32.OpenInputDesktop.restype = wt.HANDLE
        h = u32.OpenInputDesktop(0, False, 0x0001)            # refused while the secure desktop (lock screen, administrator prompt) is in front
        if not h:
            res["desktop"], res["locked"] = "secure", True
        else:
            name, need = ctypes.create_unicode_buffer(64), wt.DWORD()
            u32.GetUserObjectInformationW(wt.HANDLE(h), 2, name, ctypes.sizeof(name), ctypes.byref(need))
            res["desktop"] = name.value
            res.update(saver_or_lock(name.value, res["locked"], saver_is_secure()))
            u32.CloseDesktop(wt.HANDLE(h))
    return res


def _win_bridge_req(path: str, payload: dict | None = None, timeout: int = 5, cfg: dict | None = None) -> dict | None:
    """Loopback call into this user's own interactive-session helper (started by an /IT scheduled task when signed in)."""
    try:
        info = cfg or json.loads(WIN_BRIDGE.read_text(encoding="utf-8"))
        port, tok = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path),
        data=body,
        headers={"Authorization": "Bearer " + tok, **({"Content-Type": "application/json"} if body is not None else {})},
        method="GET" if body is None else "POST",
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _win_bridge_live() -> dict | None:
    """Query the Session-1 helper, automatically restarting its scheduled task if it is down or running an older file."""
    ping = _win_bridge_req("/desk", timeout=3)
    if isinstance(ping, dict) and ping.get("bridge_ver") == WIN_BRIDGE_VER:
        return ping
    if isinstance(ping, dict):
        _win_bridge_req("/shutdown", {}, timeout=2)
        time.sleep(0.5)
    try:
        r = subprocess.run(["schtasks", "/run", "/tn", "Butler-Desktop-Bridge"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=0x08000000)
        if r.returncode != 0:
            return ping if isinstance(ping, dict) else None
    except (OSError, subprocess.TimeoutExpired):
        return ping if isinstance(ping, dict) else None
    for _ in range(10):
        time.sleep(0.25)
        ping = _win_bridge_req("/desk", timeout=2)
        if isinstance(ping, dict) and ping.get("bridge_ver") == WIN_BRIDGE_VER:
            return ping
    return ping if isinstance(ping, dict) else None


def win_desk() -> dict:
    """Windows, read only. The console session's lock state comes from the session manager and can be read from anywhere
    (a service, an ssh login). The time of the last key or mouse event (GetLastInputInfo) and the desktop that is taking
    input exist only inside the desktop session itself; when called from Session 0 on a workstation with the user's own
    interactive bridge running in the console session, they are read through that loopback bridge, otherwise they stay
    unknown and unknown is treated as "do not touch"."""
    res = _win_desk_local()
    if not res.get("in_session") and res.get("session") == 0 and res.get("console") not in (None, 0) and res.get("signed_in") and res.get("locked") is not True:
        bridged = _win_bridge_live()
        if isinstance(bridged, dict) and bridged.get("in_session") and bridged.get("session") == res["console"]:
            out = dict(bridged)
            out.pop("bridge_ver", None)
            return out
    return res


def saver_is_secure() -> bool | None:
    """Windows: does leaving the screen saver land on the lock screen. None when it cannot be read."""
    try:
        import winreg
    except ImportError:
        return None
    said = []
    for path in (r"Software\Policies\Microsoft\Windows\Control Panel\Desktop", r"Control Panel\Desktop"):       # a policy, where there is one, wins
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                said.append(str(winreg.QueryValueEx(k, "ScreenSaverIsSecure")[0]).strip())
        except OSError:
            continue
    return (said[0] != "0") if said else None


def saver_or_lock(desktop: str, locked: bool | None, secure: bool | None) -> dict:
    """What the desktop that is taking input says. A screen saver that does not lock is not a lock screen: the session is
    still open behind it, nobody is at the machine, and background work goes on while it keeps protecting the panel. It
    is left running. Any other desktop that is not the ordinary one (sign-in, lock, administrator prompt) is a lock."""
    name = (desktop or "").lower()
    if name == "default":
        return {}
    if name == "screen-saver":
        if secure is False and locked is False:
            return {"screensaver": True}
        return {"screensaver": True, "locked": True if secure or locked else None}     # it locks on the way out, or that cannot be read
    return {"locked": True}


def desk_state() -> dict:
    """This machine's own desktop: is the screen locked, and how long since a person touched it. Read only. What cannot be
    read is None, and the caller treats None as a reason to stay away."""
    if sys.platform == "darwin":
        root = out(["/usr/sbin/ioreg", "-n", "Root", "-d1"])
        hid = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out(["/usr/sbin/ioreg", "-c", "IOHIDSystem"]))
        return {"locked": ("CGSSessionScreenIsLocked" in root) if root else None, "idle_s": int(hid.group(1)) // 1_000_000_000 if hid else None,
                "in_session": not os.environ.get("SSH_CONNECTION")}      # an ssh login is outside the desktop session: accessibility calls do not reach its windows
    if WIN:
        try:
            return win_desk()
        except Exception as e:                                 # an API that is not there on this build: nothing is known
            return {"locked": None, "idle_s": None, "in_session": False, "error": str(e)[:80]}
    return {"locked": None, "idle_s": None, "in_session": False}


def desk_refusal(desk: dict) -> str | None:
    """Why this machine's own desktop is left alone right now, or None. Anything unknown counts as a reason."""
    if desk.get("locked"):
        return "这台机器锁着屏；不解锁，也不改成别的办法。能放进虚拟机或模拟器里做的，改用 mac-vm 或 ios-simulator"
    if not desk.get("in_session"):
        return "这个进程不在桌面会话里（ssh 或后台服务），够不到桌面上的窗口，也读不到有没有人在用；要由桌面会话里的工位来做"
    if desk.get("locked") is None:
        return "读不到这台机器是否锁屏，不动它的桌面"
    if desk.get("idle_s") is None:
        return "读不到最近一次键盘鼠标的时间，不确定有没有人在用，不动它的桌面"
    if desk["idle_s"] < IDLE_MIN_S:
        return "有人正在用这台机器（%d 秒前动过键盘或鼠标），现在不动它的桌面" % desk["idle_s"]
    return None


def ios_udid() -> str | None:
    """The attached, paired physical iOS device to use (wired before local-network), or None."""
    if WIN or os.environ.get("DISPATCH_NO_DEVICES"):
        return None
    code, text = call(["xcrun", "devicectl", "list", "devices", "--json-output", "-"], 20)
    if code:
        return None
    try:
        devs = json.loads(text)["result"]["devices"]
    except (ValueError, KeyError, TypeError):
        return None
    found = []
    for d in devs:
        hw = d.get("hardwareProperties") or (d.get("properties") or {}).get("hardware") or {}
        con = d.get("connectionProperties") or (d.get("properties") or {}).get("connection") or {}
        if (hw.get("reality") == "physical" and hw.get("platform") == "iOS" and hw.get("udid")
                and con.get("pairingState") == "paired" and con.get("tunnelState") != "unavailable"
                and con.get("transportType") in ("wired", "localNetwork")):
            found.append((0 if con.get("transportType") == "wired" else 1, str(hw["udid"])))
    return sorted(found)[0][1] if found else None


def ios_device_state(udid: str | None = None) -> str:
    """none: no paired physical iOS device attached. locked: locked, awaiting trust/passcode, or unreadable. ok otherwise."""
    udid = udid or ios_udid()
    if not udid:
        return "none"
    code, text = call(["xcrun", "devicectl", "device", "info", "lockState", "--device", udid, "--json-output", "-"], 20)
    if code:
        return "locked"
    try:
        r = json.loads(text)["result"]
    except (ValueError, KeyError, TypeError):
        return "locked"
    if r.get("passcodeRequired") is not False or r.get("unlockedSinceBoot") is not True:
        return "locked"
    return "ok"


def android_state(serial: str | None = None) -> str:
    """none: nothing attached. locked: the lock screen is showing, or the state cannot be read. ok otherwise."""
    serial = serial or adb_serial()
    if not serial:
        return "none"
    if serial.startswith("emulator-"):
        return "ok"
    text = out(["adb", "-s", serial, "shell", "dumpsys", "window"], 30)
    if not text or re.search(r"isKeyguardShowing=true|mDreamingLockscreen=true|mShowingLockscreen=true", text):
        return "locked"
    return "ok"


def android_emulators(has=shutil.which) -> tuple[str | None, list[str]]:
    """Installed Android emulator binary and configured AVD names on this machine, if any."""
    emu = has("emulator", path=PATH)
    if not emu:
        return None, []
    avds = [ln.strip() for ln in out([emu, "-list-avds"], 15).splitlines() if ln.strip() and not ln.strip().startswith("INFO")]
    return (emu, avds) if avds else (None, [])


def ready(con) -> None:
    con.executescript(DDL)
    if "uid" not in [r[1] for r in con.execute("PRAGMA table_info(tool_run)")]:
        con.execute("ALTER TABLE tool_run ADD COLUMN uid TEXT")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS tool_run_uid ON tool_run(uid) WHERE uid IS NOT NULL")


def db():
    """The ledger, or None where there is none or it is busy right now: the record then waits in the buffer and is collected."""
    if not DB.exists():
        return None
    try:
        con = sqlite3.connect(DB, timeout=20, isolation_level=None)
        ready(con)
        return con
    except sqlite3.OperationalError:
        return None


def trial_passed(con, asset: str) -> bool:
    if con is None:
        return False
    try:
        row = con.execute("SELECT state FROM asset WHERE key=?", ("repo:" + asset,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row and row[0] in ("试用", "稳定"))


def rates(con) -> dict[tuple, tuple]:
    """(tool, target) -> (runs, share that worked). A refusal is the tool doing its job, not a failure: it is not counted."""
    if con is None:
        return {}
    return {(r[0], r[1]): (r[2], r[3] / r[2]) for r in con.execute(
        "SELECT tool, target, count(*), sum(ok) FROM tool_run WHERE refused=0 AND at>=? GROUP BY 1, 2", (iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=45)),))}


def route(target: str, app: str | None = None, con=None, desk: dict | None = None, has=shutil.which) -> dict:
    """The tool for this target on this machine right now, or why nothing is offered."""
    if target not in ROUTES:
        return {"refuse": "不认识的对象 %s；可选：%s" % (target, "、".join(ROUTES))}
    if app and NEVER_APP.search(app):
        return {"refuse": "「%s」属于聊天、个人或系统授权类，任何工具都不操作" % app}
    seen = rates(con)
    cands = [c for c in ROUTES[target] if has(c["bin"], path=PATH) and (not c.get("asset") or trial_passed(con, c["asset"]))]
    if not cands:
        return {"refuse": "这台机器上没有能在后台操作%s的工具" % TARGET_WORDS[target]}
    def key(c):
        n, rate = seen.get((c["tool"], target), (0, None))
        return (1 if n >= MIN_N and rate < 0.8 else 0, cands.index(c))      # a tool measured as unreliable here goes last; otherwise the listed order
    best = sorted(cands, key=key)[0]
    if best.get("desk"):
        why = desk_refusal(desk if desk is not None else desk_state())
        if why:
            return {"refuse": why, "tool": best["tool"]}
    if target == "ios-device":
        udid = ios_udid()
        state = ios_device_state(udid)
        if state != "ok":
            return {"refuse": "没有接着并配对好的 iOS 真机" if state == "none" else "iOS 真机锁着屏或需要解锁/信任授权；不解锁、不绕过弹窗。能用模拟器验证的改用 ios-simulator", "tool": best["tool"]}
    emu_how = None
    emu_avds: list[str] = []
    if target == "android":
        state = android_state()
        if state != "ok":
            emu_bin, emu_avds = android_emulators(has) if state == "none" else (None, [])
            if emu_bin and emu_avds:
                pick = next((a for a in emu_avds if "nb" in a.lower() or "sol" in a.lower()), emu_avds[0])
                emu_how = (
                    "当前尚未启动安卓模拟器（本机可用 AVD：%s）。请先在后台无界面拉起 1 台模拟器（例如：`\"%s\" -avd %s -no-window -no-audio -no-boot-anim`），"
                    "等 `adb wait-for-device` 且 `adb -s emulator-5554 shell getprop sys.boot_completed` 返回 `1` 后，用 `adb -s emulator-5554` 执行装包、截图与 UI 自动化"
                    "（若遇旧测试包版本更高报 `INSTALL_FAILED_VERSION_DOWNGRADE`，直接先 `adb -s emulator-5554 uninstall <包名>` 或加 `-d` 覆盖）；"
                    "测完务必执行 `adb -s emulator-5554 emu kill` 当场关掉模拟器释放内存。"
                    % ("、".join(emu_avds[:5]), emu_bin, pick)
                )
            else:
                return {"refuse": "没有接着的安卓设备或模拟器" if state == "none" else "安卓设备锁着屏；不解锁。模拟器不受影响：用 -s 指定模拟器", "tool": best["tool"]}
    n, rate = seen.get((best["tool"], target), (0, None))
    return {"tool": best["tool"], "how": emu_how or best["how"], "background": True, "runs": n, "worked": round(rate, 2) if n else None,
            **({"udid": udid} if target == "ios-device" and udid else {}),
            **({"avds": emu_avds[:5]} if emu_avds else {}),
            "stop": "遇到锁屏、宿主机系统授权/管理员确认、验证码、宿主机或真人私人账号的密码框就停下写在卡上；后台方式做不了也停下，不换成前台操作。"
                    "测试设备与虚拟机中针对自家测试包（OrbitApp / com.orbitapp.android*）的 VPN 弹窗、通知授权、继续安装与来宾授权均按 D1956 自动完成；用仓库测试账号登录自家被测应用属于正常测试"}


def _unroll_ps(line: str) -> str:
    """Decode PowerShell -EncodedCommand blobs so guards inspect the real script instead of base64 letter collisions."""
    import base64
    for _ in range(3):
        m = re.search(r"-(?:EncodedCommand|ec)['\",\s]+([A-Za-z0-9+/=]{16,})['\"]?", line, re.I)
        if not m:
            break
        try:
            dec = base64.b64decode(m.group(1)).decode("utf-16-le", errors="ignore")
        except ValueError:
            break
        line = line[:m.start()] + " " + dec + " " + line[m.end():]
    return line


def guard(target: str, cmd: list[str]) -> str | None:
    """Why this command is not run, or None. The entry has no foreground mode and unlocks nothing."""
    line = _unroll_ps(" ".join(cmd))
    if target in ("mac-app", "windows-app") and (PHYSICAL.search(line) or (target == "windows-app" and WIN_PHYSICAL.search(line))):
        hit = PHYSICAL.search(line)
        tok = hit.group(2) if hit else WIN_PHYSICAL.search(line).group(0)
        return "这条命令要移动指针或发真实按键（%s），统一入口不做前台操作" % tok
    if target == "android" and UNLOCK.search(line) and android_state() != "ok":
        return "设备锁着屏，这条命令会去动锁屏，不执行"
    if target == "ios-device" and IOS_FORBID.search(line):
        return "这条命令会重启、抹除、解绑真机或发送底层 HID 事件（%s），统一入口不执行" % IOS_FORBID.search(line).group(1)
    if NEVER_APP.search(line) and target in ("mac-app", "windows-app", "ios-device"):
        return "命令里的对象属于聊天、个人或系统授权类，不操作"
    return None


def record(con, tool: str, target: str, app, card, agent, ok, refused: bool, secs: float, note: str) -> None:
    """Into the ledger where there is one; otherwise appended to this machine's buffer for Studio to collect."""
    row = {"at": iso(), "tool": tool, "machine": machine(), "target": target, "app": (app or "")[:60] or None, "card": card, "agent": agent,
           "ok": None if refused else int(bool(ok)), "refused": int(refused), "secs": round(secs, 1), "note": (note or "")[:300], "uid": uuid.uuid4().hex}
    if con is not None:
        try:
            con.execute("INSERT INTO tool_run(%s) VALUES(%s)" % (", ".join(COLS), ",".join("?" * len(COLS))), [row[c] for c in COLS])
            return
        except sqlite3.OperationalError:
            pass
    try:
        BUF.parent.mkdir(parents=True, exist_ok=True)
        if BUF.exists() and BUF.stat().st_size > BUF_MAX:
            BUF.write_text("".join(BUF.read_text(encoding="utf-8").splitlines(True)[-2000:]), encoding="utf-8")
        with open(BUF, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def ingest(con, text: str, as_machine: str | None = None) -> int:
    """Records collected from another machine's buffer. One that is already here (same id) is skipped; a line that is not a
    record is skipped. The machine name is the collector's, not the file's."""
    n = 0
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(row.get("uid") or "")) or row.get("target") not in ROUTES or not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:]{8}Z", str(row.get("at") or "")):
            continue
        if as_machine:
            row["machine"] = as_machine
        for k in ("tool", "app", "card", "agent", "note"):
            row[k] = None if row.get(k) is None else str(row[k])[:300]
        row["ok"] = None if row.get("ok") is None else int(bool(row["ok"]))
        row["refused"], row["secs"] = int(bool(row.get("refused"))), float(row.get("secs") or 0)
        cur = con.execute("INSERT OR IGNORE INTO tool_run(%s) VALUES(%s)" % (", ".join(COLS), ",".join("?" * len(COLS))), [row.get(c) for c in COLS])
        n += cur.rowcount
    return n


def _win_bridge_exec(cmd: list[str], timeout: int = 600) -> dict | None:
    """When in Session 0 on Windows, run a background windows-app command inside the signed-in user's console session."""
    if not WIN or _win_desk_local().get("in_session"):
        return None
    return _win_bridge_req("/run", {"cmd": argv_of(cmd), "cwd": os.getcwd(), "timeout": timeout}, timeout=timeout + 15)


def serve_desk_bridge(restart: bool = False) -> int:
    """Interactive-session loopback helper on Windows (`schtasks /create ... /it`). Never moves the pointer or steals focus."""
    if not WIN:
        return 2
    me = _win_desk_local()
    if not me.get("in_session"):
        return 0
    try:
        old = json.loads(WIN_BRIDGE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if isinstance(old, dict):
        ping = _win_bridge_req("/desk", timeout=2, cfg=old)
        if isinstance(ping, dict) and ping.get("session") == me.get("session"):
            if not restart and ping.get("bridge_ver") == WIN_BRIDGE_VER:
                return 0
            _win_bridge_req("/shutdown", {}, timeout=2, cfg=old)
            time.sleep(0.5)
    token = uuid.uuid4().hex + uuid.uuid4().hex

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth(self) -> bool:
            if self.headers.get("Authorization") == "Bearer " + token:
                return True
            self._send(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            if not self._auth():
                return
            if self.path == "/desk":
                self._send(200, dict(_win_desk_local(), bridged=True, bridge_ver=WIN_BRIDGE_VER))
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self):
            if not self._auth():
                return
            if self.path == "/shutdown":
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if self.path != "/run":
                self._send(404, {"error": "not_found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
            except (ValueError, OSError):
                self._send(400, {"error": "bad_json"})
                return
            cmd = [str(x) for x in (body.get("cmd") or [])]
            if not cmd:
                self._send(400, {"error": "empty_cmd"})
                return
            why = desk_refusal(_win_desk_local()) or guard("windows-app", cmd)
            if why:
                self._send(200, {"refused": why})
                return
            cwd = body.get("cwd")
            lim = max(1, min(int(body.get("timeout") or 90), 600))
            try:
                r = subprocess.run(cmd, cwd=cwd if cwd and os.path.isdir(cwd) else None, stdin=subprocess.DEVNULL,
                                   capture_output=True, encoding="utf-8", errors="replace", timeout=lim,
                                   env=dict(os.environ, PATH=PATH), creationflags=0x08000000)
                self._send(200, {"code": r.returncode, "stdout": r.stdout or "", "stderr": r.stderr or ""})
            except subprocess.TimeoutExpired:
                self._send(200, {"code": 124, "stdout": "", "stderr": ""})
            except OSError as e:
                self._send(200, {"code": 127, "stdout": "", "stderr": str(e)[:120]})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    WIN_BRIDGE.parent.mkdir(parents=True, exist_ok=True)
    WIN_BRIDGE.write_text(json.dumps({"port": srv.server_address[1], "token": token, "pid": os.getpid(), "session": me["session"], "ver": WIN_BRIDGE_VER}), encoding="utf-8")
    user = os.environ.get("USERNAME") or ""
    if user:
        subprocess.run(["icacls", str(WIN_BRIDGE), "/inheritance:r", "/grant:r", "%s:(F)" % user], stdin=subprocess.DEVNULL, capture_output=True, creationflags=0x08000000)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
    return 0


def run(target: str, cmd: list[str], app=None, card=None, agent=None, timeout: int = 600) -> int:
    con = db()
    r = route(target, app, con)
    why = r.get("refuse") or guard(target, cmd)
    if why:
        record(con, r.get("tool") or "-", target, app, card, agent, None, True, 0, why)
        print(json.dumps({"refused": why}, ensure_ascii=False))
        return 3
    t0 = time.time()
    if WIN and target == "windows-app" and not _win_desk_local().get("in_session"):
        res = _win_bridge_exec(cmd, timeout)
        if res is None:
            why = "桌面会话桥未响应，无法从后台服务会话操作桌面窗口"
            record(con, r["tool"], target, app, card, agent, None, True, 0, why)
            print(json.dumps({"refused": why}, ensure_ascii=False))
            return 3
        if res.get("refused"):
            record(con, r["tool"], target, app, card, agent, None, True, 0, res["refused"])
            print(json.dumps({"refused": res["refused"]}, ensure_ascii=False))
            return 3
        if res.get("stdout") and sys.stdout:
            sys.stdout.write(res["stdout"])
        if res.get("stderr") and sys.stderr:
            sys.stderr.write(res["stderr"])
        code = int(res.get("code", 1))
        note = "超过 %d 秒" % timeout if code == 124 else "退出码 %d" % code
        record(con, r["tool"], target, app, card, agent, code == 0, False, time.time() - t0, note)
        return code
    try:
        p = subprocess.run(argv_of(cmd), stdin=subprocess.DEVNULL, timeout=timeout, env=dict(os.environ, PATH=PATH))
        code, note = p.returncode, "退出码 %d" % p.returncode
    except subprocess.TimeoutExpired:
        code, note = 124, "超过 %d 秒" % timeout
    except OSError as e:
        code, note = 127, str(e)[:120]
    record(con, r["tool"], target, app, card, agent, code == 0, False, time.time() - t0, note)
    return code


# ---------------------------------------------------------------- one real pass per route
# Each pass does what an agent would: open or find the thing, read its state or control tree, act on it, and verify the
# effect by reading it back or by a picture. It returns (worked, what happened); worked None means it stood down, with the
# reason. Everything a pass starts or changes it puts back.

PAGE = ("<!doctype html><html lang='zh'><meta charset='utf-8'><title>fleet check</title><label for='n'>name</label><input id='n'>"
        "<button id='b' type='button' onclick=\"k++;document.getElementById('out').textContent=document.getElementById('n').value+' '+k\">add</button>"
        "<p id='out'>none</p><script>var k=0</script></html>")


def png_size(head: bytes) -> tuple[int, int] | None:
    return struct.unpack(">II", head[16:24]) if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24 else None


def scen_web(tool: str) -> tuple[bool | None, str]:
    d = tempfile.mkdtemp(prefix="fleet-web-")
    Path(d, "index.html").write_text(PAGE, encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=d, **k)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ses = "fleet-check-%d" % os.getpid()
    ab = lambda *a, t=60: call(["agent-browser", "--session", ses, *a], t)
    try:
        code, text = ab("open", "http://127.0.0.1:%d/index.html" % srv.server_address[1], t=120)
        if code:
            return False, "打不开本机页面：" + text.strip()[-100:]
        code, tree = ab("snapshot", "-i")
        refs = len(set(re.findall(r"@?\be\d+\b", tree)))
        if code or not refs:
            return False, "读不到页面的控件树"
        if ab("fill", "#n", "fleet")[0] or ab("click", "#b")[0]:
            return False, "读到 %d 个控件，但填写或点击没成功" % refs
        got = ab("get", "text", "#out")[1].strip()
        shot = Path(d, "page.png")
        ab("screenshot", str(shot))
        kb = shot.stat().st_size // 1024 if shot.exists() else 0
        ok = "fleet 1" in got and kb > 0
        return ok, "打开本机页面→读到 %d 个可操作控件→填写并点按钮→页面显示「%s」%s→截图 %d KB" % (refs, got[:20], "，和预期一致" if "fleet 1" in got else "，和预期不符", kb)
    finally:
        ab("close", t=30)
        srv.shutdown()
        shutil.rmtree(d, ignore_errors=True)


def brightness(png: Path) -> float | None:
    """Mean byte value of a small copy of the picture: enough to tell a dark screen from a light one."""
    bmp = png.with_suffix(".bmp")
    if call(["sips", "-s", "format", "bmp", "-Z", "64", str(png), "--out", str(bmp)], 30)[0] or not bmp.exists():
        return None
    b = bmp.read_bytes()
    px = b[struct.unpack("<I", b[10:14])[0]:]
    return sum(px) / len(px) if px else None


def scen_ios(tool: str) -> tuple[bool | None, str]:
    sim = lambda *a, t=60: call(["xcrun", "simctl", *a], t)
    code, text = sim("list", "devices", "available", "-j")
    try:
        devs = [dict(d, rt=rt) for rt, ds in json.loads(text)["devices"].items() for d in ds]
    except (ValueError, KeyError):
        return None, "这台机器上没有可用的 iOS 模拟器（没装 Xcode 的模拟器运行环境）"
    if sum(1 for d in devs if d.get("state") == "Booted") >= 2:
        return None, "已经有 2 台模拟器在跑（别的任务在用），这次不再多开一台"
    free = sorted((d for d in devs if d.get("state") == "Shutdown" and "iPhone" in d.get("name", "")), key=lambda d: d["rt"], reverse=True)
    if not free:
        return None, "没有空着的 iPhone 模拟器"
    udid, name = free[0]["udid"], free[0]["name"]
    d = Path(tempfile.mkdtemp(prefix="fleet-sim-"))

    def shot(path: Path) -> None:
        code, text = sim("io", udid, "screenshot", str(path))
        many = re.findall(r"--display=(\d+)\s+\S+ \((primary)\)", text) or re.findall(r"--display=(\d+)()", text)
        if code and many:                                   # a device with two screens (the folding one) wants to be told which
            sim("io", udid, "screenshot", "--display=" + many[0][0], str(path))
    if sim("boot", udid, t=180)[0] or sim("bootstatus", udid, "-b", t=300)[0]:
        sim("shutdown", udid)
        return False, "%s 启动不起来" % name
    try:
        was = sim("ui", udid, "appearance")[1].strip() or "light"
        apps = sim("listapps", udid)[1].count("CFBundleIdentifier")
        sim("launch", udid, "com.apple.Preferences")
        time.sleep(5)
        shot(d / "a.png")
        want = "light" if was == "dark" else "dark"
        sim("ui", udid, "appearance", want)
        time.sleep(4)
        now = sim("ui", udid, "appearance")[1].strip()
        shot(d / "b.png")
        la, lb = brightness(d / "a.png"), brightness(d / "b.png")
        seen = la is not None and lb is not None and (lb < la - 8 if want == "dark" else lb > la + 8)
        sim("ui", udid, "appearance", was)
        return now == want and seen, "后台启动 %s（不开窗口）→读到 %d 个应用、外观是 %s→打开设置并切到 %s→回读是 %s，两张截图亮度 %s→%s%s→已还原并关机" % (
            name, apps, was, want, now, "%.0f" % la if la is not None else "?", "%.0f" % lb if lb is not None else "?", "，画面确实变了" if seen else "，画面没有跟着变")
    finally:
        sim("shutdown", udid)
        shutil.rmtree(d, ignore_errors=True)


ROT_MEMO = HOME / ".butler" / "android_rotation.json"


def adb(*a: str, serial: str | None = None, t: int = 30) -> tuple[int, str]:
    return call(["adb", *(["-s", serial] if serial else []), *a], t)


def adb_serial() -> str | None:
    """The attached device to use: a real one before an emulator."""
    rows = [l.split("\t")[0] for l in out(["adb", "devices"]).splitlines()[1:] if l.endswith("\tdevice")]
    return (sorted(rows, key=lambda s: s.startswith("emulator-")) or [None])[0]


def screen_wh(serial: str) -> tuple[int, int] | None:
    try:
        r = subprocess.run(argv_of(["adb", "-s", serial, "exec-out", "screencap", "-p"]), stdin=subprocess.DEVNULL, capture_output=True, timeout=40, env=dict(os.environ, PATH=PATH))
    except (subprocess.TimeoutExpired, OSError):
        return None
    return png_size(r.stdout[:32])


def rotate(to: str, serial: str | None = None, card=None, agent=None, con=None) -> dict:
    """Turn the attached Android device by adb so nobody has to turn it by hand. The setting it had is remembered once and
    `restore` puts it back. A locked device is left alone. Verified by the shape of a screenshot, not by the setting."""
    con = con if con is not None else db()
    t0 = time.time()

    def done(ok, note, refused=False):
        record(con, "adb", "android", None, card, agent, ok, refused, time.time() - t0, note)
        return {"ok": bool(ok), "refused": note} if refused else {"ok": bool(ok), "note": note}
    if to not in ("landscape", "portrait", "restore"):
        return {"ok": False, "note": "用法：rotate --to landscape|portrait|restore"}
    serial = serial or adb_serial()
    if not serial:
        return done(None, "没有接着的安卓设备或模拟器", True)
    if android_state(serial) != "ok":
        return done(None, "设备锁着屏或读不到状态；不解锁", True)
    get = lambda k: adb("shell", "settings", "get", "system", k, serial=serial)[1].strip()
    put = lambda k, v: adb("shell", "settings", "put", "system", k, str(v), serial=serial)
    try:
        memo = json.loads(ROT_MEMO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        memo = {}
    before = screen_wh(serial)
    if to == "restore":
        old = memo.pop(serial, None)
        if not old:
            return done(True, "没有要还原的记录")
        put("user_rotation", old["user"])
        put("accelerometer_rotation", old["accel"])
        time.sleep(2)
        ROT_MEMO.write_text(json.dumps(memo), encoding="utf-8")
        after = screen_wh(serial)
        return done(get("user_rotation") == str(old["user"]), "已还原为原来的方向设置，画面 %s→%s" % (before, after))
    want = (lambda wh: wh[0] > wh[1]) if to == "landscape" else (lambda wh: wh[0] < wh[1])
    if before and want(before):
        return done(True, "本来就是%s（%d×%d）" % ("横屏" if to == "landscape" else "竖屏", *before))
    if serial not in memo:
        memo[serial] = {"user": get("user_rotation") or "0", "accel": get("accelerometer_rotation") or "0"}
        ROT_MEMO.parent.mkdir(parents=True, exist_ok=True)
        ROT_MEMO.write_text(json.dumps(memo), encoding="utf-8")
    put("accelerometer_rotation", 0)
    cur = get("user_rotation")
    for r in [x for x in ("1", "0", "3", "2") if x != cur]:
        put("user_rotation", r)
        time.sleep(2)
        after = screen_wh(serial)
        if after and want(after):
            return done(True, "用 adb 转成%s：画面 %s→%d×%d（没有人去掰设备）；用 rotate --to restore 还原" % ("横屏" if to == "landscape" else "竖屏", "%d×%d" % before if before else "?", *after))
    top = re.search(r"topResumedActivity=\S+ \S+ ([\w.]+)/", adb("shell", "dumpsys", "activity", "activities", serial=serial)[1])
    return done(False, "方向设置已改，但画面没有转过来：前台应用%s把方向锁住了" % ("（%s）" % top.group(1) if top else ""))


def _parse_bounds_center(bounds: str) -> tuple[int, int] | None:
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
    if not m:
        return None
    x1, y1, x2, y2 = (int(g) for g in m.groups())
    return ((x1 + x2) // 2, (y1 + y2) // 2) if x2 > x1 and y2 > y1 else None


def _iter_tagged_nodes(elem, inherited_pkg: str = ""):
    for child in elem:
        eff_pkg = child.attrib.get("package") or inherited_pkg
        if child.tag == "node":
            yield child, eff_pkg
        yield from _iter_tagged_nodes(child, eff_pkg)


def _dialog_text(nodes: list) -> str:
    return " ".join(
        ((n.attrib.get("text") or "") + " " + (n.attrib.get("content-desc") or "")).strip()
        for n in nodes
    )


def _mentions_our_app(text: str, pkg: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in ("OrbitApp", "orbitapp", (pkg or "").lower()) if w)


def find_test_auth_button(xml_text: str, pkg: str = "com.orbitapp.android.lab") -> tuple[str, tuple[int, int]] | None:
    """Inspect an Android uiautomator XML dump for owner-approved (D1956) system authorization dialogs belonging
    specifically to our own OrbitApp test builds (VPN consent, notification permission, ColorOS '继续安装').
    Returns (dialog_kind, (tap_x, tap_y)) or None. Pure function so unit & property tests can fuzz it directly."""
    import xml.etree.ElementTree as ET
    if not xml_text or "<hierarchy" not in xml_text or not TEST_PKG_RE.fullmatch(pkg or ""):
        return None
    try:
        root = ET.fromstring(xml_text[xml_text.index("<hierarchy"):])
    except ET.ParseError:
        return None
    tagged = list(_iter_tagged_nodes(root))
    deny_texts = {"取消", "拒绝", "不允许", "Cancel", "Deny", "Don't allow"}

    # 1. Android system VPN consent dialog (com.android.vpndialogs), strictly naming our own app inside the dialog
    vpn_nodes = [n for n, p in tagged if p == "com.android.vpndialogs"]
    if vpn_nodes and _mentions_our_app(_dialog_text(vpn_nodes), pkg):
        for n in vpn_nodes:
            if (n.attrib.get("enabled") or "true").lower() == "false":
                continue
            rid = (n.attrib.get("resource-id") or "").lower()
            txt = (n.attrib.get("text") or n.attrib.get("content-desc") or "").strip()
            if txt in deny_texts:
                continue
            if rid.endswith(":id/button1") or txt in ("确定", "允许", "始终允许", "OK", "Allow"):
                pt = _parse_bounds_center(n.attrib.get("bounds") or "")
                if pt:
                    return ("vpn_consent", pt)

    # 2. Android notification permission dialog only (never location/contacts/camera/etc.), strictly naming our app inside the dialog
    perm_pkgs = {"com.android.permissioncontroller", "com.google.android.permissioncontroller"}
    perm_nodes = [n for n, p in tagged if p in perm_pkgs]
    perm_text = _dialog_text(perm_nodes)
    if perm_nodes and _mentions_our_app(perm_text, pkg) and NOTIFICATION_PERM_RE.search(perm_text):
        for n in perm_nodes:
            if (n.attrib.get("enabled") or "true").lower() == "false":
                continue
            rid = (n.attrib.get("resource-id") or "").lower()
            txt = (n.attrib.get("text") or n.attrib.get("content-desc") or "").strip()
            if txt in deny_texts:
                continue
            if rid.endswith("permission_allow_button") or txt in ("允许", "Allow"):
                pt = _parse_bounds_center(n.attrib.get("bounds") or "")
                if pt:
                    return ("runtime_permission", pt)

    # 3. ColorOS / Android package installer confirmation ("继续安装") for our own test APK, scoped strictly to installer nodes
    installer_pkgs = {"com.oplus.appdetail", "com.coloros.safecenter", "com.android.packageinstaller", "com.google.android.packageinstaller"}
    inst_nodes = [n for n, p in tagged if p in installer_pkgs]
    if inst_nodes and _mentions_our_app(_dialog_text(inst_nodes), pkg):
        for n in inst_nodes:
            if (n.attrib.get("enabled") or "true").lower() == "false":
                continue
            txt = (n.attrib.get("text") or n.attrib.get("content-desc") or "").strip()
            if txt in ("继续安装", "安装", "仍然安装", "Install", "Install anyway", "Continue"):
                pt = _parse_bounds_center(n.attrib.get("bounds") or "")
                if pt:
                    return ("installer_confirm", pt)
    return None


def grant_test_auth(serial: str | None = None, pkg: str = "com.orbitapp.android.lab", card=None, agent=None, con=None) -> dict:
    """Owner-approved (D1956) automation for our own OrbitApp test builds on attached Android test devices/emulators:
    1) sets ACTIVATE_VPN=allow via appops where the ROM permits shell appops (Samsung Fold8, AVD);
    2) grants POST_NOTIFICATIONS;
    3) checks the foreground UI for Android VpnDialogs / PermissionController / ColorOS '继续安装' belonging to our app and taps allow.
    Strictly refuses non-OrbitApp packages, the production package, and locked devices; returns ok=False unless VPN authorization actually took effect."""
    con = con if con is not None else db()
    t0 = time.time()

    def done(ok, note, refused=False, extra=None):
        record(con, "adb", "android", pkg, card, agent, ok, refused, time.time() - t0, note)
        base = {"ok": bool(ok), "refused": note} if refused else {"ok": bool(ok), "note": note}
        if extra:
            base.update(extra)
        return base

    if not TEST_PKG_RE.fullmatch(pkg or ""):
        return done(None, "只允许对自家测试包（com.orbitapp.android.<suffix>，不含正式包）自动授权，拒绝：%s" % pkg, True)
    serial = serial or adb_serial()
    if not serial:
        return done(None, "没有接着的安卓设备或模拟器", True)
    if android_state(serial) != "ok":
        return done(None, "设备锁着屏或读不到状态；不解锁", True)

    adb("shell", "appops", "set", pkg, "ACTIVATE_VPN", "allow", serial=serial)
    adb("shell", "pm", "grant", pkg, "android.permission.POST_NOTIFICATIONS", serial=serial)

    clicked: list[str] = []
    for _ in range(3):
        adb("shell", "uiautomator", "dump", "/sdcard/fleet_auth_ui.xml", serial=serial, t=20)
        xml_txt = adb("shell", "cat", "/sdcard/fleet_auth_ui.xml", serial=serial)[1]
        adb("shell", "rm", "-f", "/sdcard/fleet_auth_ui.xml", serial=serial)
        hit = find_test_auth_button(xml_txt, pkg)
        if not hit:
            break
        kind, (cx, cy) = hit
        adb("shell", "input", "tap", str(cx), str(cy), serial=serial)
        clicked.append("%s@(%d,%d)" % (kind, cx, cy))
        time.sleep(1.0)

    vpn_code, vpn_raw = adb("shell", "appops", "get", pkg, "ACTIVATE_VPN", serial=serial)
    vpn_mode = (vpn_raw or "").strip()
    vpn_ok = (vpn_code == 0) and bool(re.search(r"ACTIVATE_VPN:\s*allow\b", vpn_mode))
    note = "pkg=%s serial=%s vpn=%s clicked=%s" % (pkg, serial, "allow" if vpn_ok else (vpn_mode[:40] or "pending_dialog"), ",".join(clicked) or "none")
    return done(vpn_ok, note, extra={"serial": serial, "pkg": pkg, "vpn_allow": vpn_ok, "vpn_raw": vpn_mode, "clicked": clicked})


def scen_android(tool: str) -> tuple[bool | None, str]:
    serial = adb_serial()
    if not serial:
        return None, "没有接着的安卓设备或模拟器"
    if android_state(serial) != "ok":
        return None, "设备锁着屏或读不到状态；不解锁"
    front = lambda: re.search(r"topResumedActivity=\S+ \S+ ([\w.]+)/", adb("shell", "dumpsys", "activity", "activities", serial=serial)[1])
    home = bool(front()) and "launcher" in front().group(1)
    if home:                                                # a home screen does not turn: open the system's settings for the pass and go back home after it
        adb("shell", "am", "start", "-a", "android.settings.SETTINGS", serial=serial)
        time.sleep(3)
    try:
        return _android_pass(serial, front)
    finally:
        if home:
            adb("shell", "am", "start", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME", serial=serial)


def _android_pass(serial: str, front) -> tuple[bool | None, str]:
    adb("shell", "uiautomator", "dump", "/sdcard/fleet_ui.xml", serial=serial, t=40)
    tree = adb("shell", "cat", "/sdcard/fleet_ui.xml", serial=serial)[1]
    adb("shell", "rm", "-f", "/sdcard/fleet_ui.xml", serial=serial)
    nodes = tree.count("<node")
    top = front()
    before = screen_wh(serial)
    if not nodes or not before:
        return False, "读不到设备的控件树或截图"
    turned = rotate("portrait" if before[0] > before[1] else "landscape", serial, agent="check")
    mid = screen_wh(serial)
    rotate("restore", serial, agent="check")
    time.sleep(1)
    after = screen_wh(serial)
    ok = bool(turned.get("ok")) and mid is not None and (mid[0] > mid[1]) != (before[0] > before[1]) and after == before
    return ok, "读到前台应用 %s 的 %d 个控件→用 adb 转屏→截图 %d×%d 变成 %s→还原后 %s%s" % (
        top.group(1) if top else "?", nodes, before[0], before[1], "%d×%d" % mid if mid else "?", "%d×%d" % after if after else "?", "" if ok else "；" + str(turned.get("note") or turned.get("refused") or "")[:60])


def scen_vm(tool: str) -> tuple[bool | None, str]:
    code, text = call(["tart", "list", "--format", "json"], 60)
    try:
        vms = json.loads(text) if not code else None
    except ValueError:
        vms = None
    if vms is None:
        return False, "读不到虚拟机清单：" + text.strip()[-80:]
    up = [v for v in vms if v.get("Running") or str(v.get("State", "")).lower() == "running"]
    if not up:
        return None, "有 %d 个虚拟机镜像，没有一台在运行；检查不为自己另起一台（那会占掉 CI 的名额）" % len(vms)
    ip = call(["tart", "ip", up[0].get("Name", "")], 30)[1].strip()
    return bool(re.fullmatch(r"[\d.]{7,15}", ip)), "读到 %d 个镜像、%d 台在跑→取到运行中那台的地址%s（只读：检查不进别人的虚拟机里操作）" % (len(vms), len(up), "" if ip else "失败")


def scen_mac_app(tool: str) -> tuple[bool | None, str]:
    """Calculator, started in the background by this pass and closed by it: read its controls, press 7 by an accessibility
    action, read the display back. (Written against agent-desktop 1.4.0; it only runs on an unlocked, idle Mac.)"""
    if out(["pgrep", "-x", "Calculator"]).strip():
        return None, "计算器已经开着，是别人的窗口，不拿它做检查"
    ad = lambda *a, t=40: call(["agent-desktop", *a], t)
    code, text = ad("launch", "Calculator")
    if code:
        return False, "后台启动计算器没成功：%s" % re.sub(r"\s+", " ", text)[-160:]
    try:
        time.sleep(2)
        before = ad("snapshot", "--app", "Calculator", "-i")[1]
        refs = set(re.findall(r"@[\w-]+:e\d+", before))
        hit = re.search(r"(@[\w-]+:e\d+)", ad("find", "--app", "Calculator", "--role", "button", "--name", "7", "--exact")[1])
        if not refs or not hit:
            return False, "读不到计算器的控件"
        if ad("click", hit.group(1))[0]:
            return False, "读到 %d 个控件，但按不下 7" % len(refs)
        time.sleep(1)
        after = ad("snapshot", "--app", "Calculator")[1]
        ok = after.count('"7"') > ad("snapshot", "--app", "Calculator", "-i")[1].count('"7"') or after.count('"7"') > before.count('"7"')
        return ok, "后台启动计算器→读到 %d 个可操作控件→用无障碍动作按 7→显示区%s出现 7→关闭" % (len(refs), "" if ok else "没有")
    finally:
        call(["pkill", "-x", "Calculator"], 10)


WIN_FORM = r'''
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
$f = New-Object System.Windows.Window; $f.Title = '__TITLE__'; $f.ShowInTaskbar = $false; $f.ShowActivated = $false
$f.WindowStyle = 'None'; $f.Left = -3000; $f.Top = -3000; $f.Width = 200; $f.Height = 100
$sp = New-Object System.Windows.Controls.StackPanel
$b = New-Object System.Windows.Controls.Button; $b.Content = 'add'; [System.Windows.Automation.AutomationProperties]::SetAutomationId($b, 'btn')
$l = New-Object System.Windows.Controls.TextBlock; $l.Text = 'none'; [System.Windows.Automation.AutomationProperties]::SetAutomationId($l, 'lab')
$b.Add_Click({ $l.Text = 'added 1' }); $sp.Children.Add($b) | Out-Null; $sp.Children.Add($l) | Out-Null; $f.Content = $sp
$app = New-Object System.Windows.Application; [void]$app.Run($f)
'''
WIN_UIA = r'''
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$child = Start-Process powershell -PassThru -WindowStyle Hidden -ArgumentList '-Sta', '-NoProfile', '-EncodedCommand', '__FORM__'
try {
  $w = $null
  for ($i = 0; $i -lt 40 -and -not $w; $i++) { Start-Sleep -Milliseconds 500
    $w = $A::RootElement.FindFirst('Children', (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, '__TITLE__'))) }
  if (-not $w) { 'RESULT nowindow'; return }
  $n = $w.FindAll('Descendants', [System.Windows.Automation.Condition]::TrueCondition).Count
  $byId = { param($id) $w.FindFirst('Descendants', (New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, $id))) }
  $before = (& $byId 'lab').Current.Name
  (& $byId 'btn').GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  Start-Sleep -Milliseconds 800
  'RESULT nodes={0} before={1} after={2}' -f $n, $before, (& $byId 'lab').Current.Name
} finally { Stop-Process -Id $child.Id -Force -ErrorAction SilentlyContinue }
'''


def scen_ios_device(tool: str) -> tuple[bool | None, str]:
    udid = ios_udid()
    if not udid:
        return None, "没有接着并配对好的 iOS 真机"
    if ios_device_state(udid) != "ok":
        return None, "iOS 真机锁着屏或读不到状态；不解锁"
    c1, ddi_txt = call(["xcrun", "devicectl", "device", "info", "ddiServices", "--device", udid, "--json-output", "-"], 25)
    c2, dsp_txt = call(["xcrun", "devicectl", "device", "info", "displays", "--device", udid, "--json-output", "-"], 25)
    _, xct_txt = call(["xcrun", "xctrace", "list", "devices"], 25)
    try:
        ddi_ok = bool(json.loads(ddi_txt)["result"]["ddiMetadata"].get("isUsable")) if not c1 else False
        dsps = json.loads(dsp_txt)["result"].get("displays") or [] if not c2 else []
    except (ValueError, KeyError, TypeError):
        ddi_ok, dsps = False, []
    xct_ok = udid in xct_txt
    ok = ddi_ok and len(dsps) > 0 and xct_ok
    return ok, "只读核验 iOS 真机（%s，%d 块屏幕，DDI %s，xctrace %s；检查不改动真机状态、不截个人画面）" % (
        udid[:14] + "…", len(dsps), "就绪" if ddi_ok else "未就绪", "可见" if xct_ok else "不可见")


def scen_win_app(tool: str) -> tuple[bool | None, str]:
    """A small window of our own, shown without taking the focus and off the visible area; its button is pressed through
    UI Automation's Invoke pattern (no key or mouse event is sent) and its label is read back."""
    import base64
    enc = lambda s: base64.b64encode(s.encode("utf-16-le")).decode()
    title = "fleet-check-%d" % os.getpid()
    cmd = ["powershell", "-Sta", "-NoProfile", "-EncodedCommand", enc(WIN_UIA.replace("__FORM__", enc(WIN_FORM.replace("__TITLE__", title))).replace("__TITLE__", title))]
    if WIN and not _win_desk_local().get("in_session"):
        res = _win_bridge_exec(cmd, 90)
        if res is None or res.get("refused"):
            return None, (res or {}).get("refused") or "桌面会话桥未响应"
        code, text = int(res.get("code", 1)), (res.get("stdout") or "") + (res.get("stderr") or "" if res.get("code") else "")
    else:
        code, text = call(cmd, 90)
    m = re.search(r"RESULT nodes=(\d+) before=(\w+) after=(.+)", text)
    if not m:
        return False, "自己的测试窗口没有出现在控件树里" if "nowindow" in text else "UI Automation 调用没有结果：" + text.strip()[-80:]
    ok = m.group(2) == "none" and m.group(3).strip() == "added 1"
    return ok, "开一个自己的测试窗口（不抢焦点）→读到 %s 个控件→用 Invoke 模式按按钮（不发键鼠事件）→标签从 %s 变成 %s→关掉" % (m.group(1), m.group(2), m.group(3).strip())


SCENARIOS = {"web": scen_web, "ios-simulator": scen_ios, "ios-device": scen_ios_device, "android": scen_android, "mac-vm": scen_vm, "mac-app": scen_mac_app, "windows-app": scen_win_app}
ONLY_ON = {"ios-simulator": False, "ios-device": False, "mac-vm": False, "mac-app": False, "windows-app": True}       # target -> is it a Windows thing; the rest runs anywhere


def check(only: list[str] | None = None) -> list[dict]:
    """One real pass per route this machine has a tool for. A route that stands down is recorded as that, with its reason;
    it is not a failure."""
    con, res = db(), []
    for target, fn in SCENARIOS.items():
        if (only and target not in only) or ONLY_ON.get(target, WIN) != WIN or not any(shutil.which(c["bin"], path=PATH) for c in ROUTES[target]):
            continue
        r = route(target, None, con)
        if r.get("refuse"):
            record(con, r.get("tool") or "-", target, None, None, "check", None, True, 0, r["refuse"])
            res.append({"target": target, "stood_down": r["refuse"]})
            continue
        t0 = time.time()
        try:
            ok, note = fn(r["tool"])
        except Exception as e:
            ok, note = False, "检查本身出了错：%s" % str(e)[:120]
        record(con, r["tool"], target, None, None, "check", ok, ok is None, time.time() - t0, note)
        res.append({"target": target, "tool": r["tool"], "secs": round(time.time() - t0, 1), **({"stood_down": note} if ok is None else {"ok": ok, "note": note})})
    return res


def stats(con=None, days: int = 45) -> list[dict]:
    con = con if con is not None else db()
    if con is None:
        return []
    since = iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days))
    try:
        rows = con.execute("SELECT tool, target, machine, count(*), sum(CASE WHEN refused=0 THEN 1 ELSE 0 END), sum(CASE WHEN refused=0 THEN ok ELSE 0 END), "
                           "sum(refused), avg(CASE WHEN refused=0 THEN secs END), max(at) FROM tool_run WHERE at>=? GROUP BY 1, 2, 3 ORDER BY 2, 1", (since,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"tool": r[0], "target": TARGET_WORDS.get(r[1], r[1]), "machine": r[2], "runs": r[4], "worked": r[5] or 0, "stopped": r[6], "avg_s": round(r[7], 1) if r[7] is not None else None,
             "last": r[8]} for r in rows]


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")          # a Windows console would otherwise print in its own code page
        except (AttributeError, ValueError):
            pass

    def opt(name, default=None):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default
    if not argv or argv[0] not in ("route", "run", "check", "stats", "desk", "desk-bridge", "rotate", "grant-test-auth", "dump"):
        print(__doc__)
        return 2
    if argv[0] == "grant-test-auth":
        r = grant_test_auth(opt("--serial"), opt("--pkg", "com.orbitapp.android.lab"), opt("--card"), opt("--agent"))
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r.get("ok") else 3
    if argv[0] == "desk-bridge":
        return serve_desk_bridge("--restart" in argv)
    if argv[0] == "dump":                                    # this machine's waiting records, as they are, for Studio to collect
        for f in [HOME / ".butler" / "tool_run.jsonl"] + (sorted((SHARED / "runs").glob("tool_run.*.jsonl")) if (SHARED / "runs").is_dir() else []):
            try:
                data = f.read_bytes()
                sys.stdout.buffer.write(data if not data or data.endswith(b"\n") else data + b"\n")
            except OSError:
                pass
        return 0
    if argv[0] == "desk":
        d = desk_state()
        why = desk_refusal(d)
        note = SAVER_NOTE if d.get("screensaver") and not why else None
        print(json.dumps(dict(d, machine=machine(), leave_alone=why, **({"note": note} if note else {})), ensure_ascii=False, indent=1))
        return 0
    if argv[0] == "rotate":
        r = rotate(opt("--to", ""), opt("--serial"), opt("--card"), opt("--agent"))
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r.get("ok") else 3
    if argv[0] == "route":
        print(json.dumps(route(opt("--target", ""), opt("--app"), db()), ensure_ascii=False, indent=1))
        return 0
    if argv[0] == "check":
        print(json.dumps(check([x for x in (opt("--only") or "").split(",") if x] or None), ensure_ascii=False, indent=1))
        return 0
    if argv[0] == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=1))
        return 0
    if "--" not in argv:
        print("用法：computer.py run --target <对象> [--app 名字] [--card TON-n] [--agent 名字] -- 命令 …")
        return 2
    cut = argv.index("--")
    head = argv[:cut]
    get = lambda name: head[head.index(name) + 1] if name in head and head.index(name) + 1 < len(head) else None
    return run(get("--target") or "", argv[cut + 1:], get("--app"), get("--card"), get("--agent"), int(get("--timeout") or 600))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
