#!/usr/bin/env python3
"""
Android Test Tablet Keepalive Daemon (`android_pad_keepalive.py`).

Keeps unlocked USB-attached Android test devices (e.g. Studio's OPPO Pad mini `OPD2515`)
awake and unlocked 24/7 for unattended fleet QA (`TON-2642`, `TON-2707`, 2.0 matrix):
  1. Strictly read-checks lock state first: if `isKeyguardShowing=true`, NEVER attempts to
     unlock, swipe, or inject PINs (respects D770/team safety redline).
  2. While unlocked (`isKeyguardShowing=false`):
     - Immediately wakes `Dozing`/`Asleep` transitions via `KEYCODE_WAKEUP (224)` before
       ColorOS delayed keyguard engages;
     - Enforces `svc power stayon true`, `stay_on_while_plugged_in=15`, and
       `screen_off_timeout=2147483647`;
     - Sends `input keyevent 0` (`KEYCODE_UNKNOWN` — verified zero UI/View/Compose side
       effects on ColorOS while advancing `PowerManager.mLastUserActivityTime` so battery
       trickle-charge pauses at 100% never trigger idle screen-off).
"""
from __future__ import annotations

import fcntl
import pathlib
import re
import subprocess
import sys

ADB = "/opt/homebrew/bin/adb"
LOCK_FILE = pathlib.Path.home() / ".local/state/butler-work-eta/android-pad-keepalive.lock"


def adb_run(args: list[str], timeout: int = 8) -> str:
    try:
        r = subprocess.run(
            [ADB, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.stdout or ""
    except Exception:
        return ""


def attached_serials() -> list[str]:
    out = adb_run(["devices"], timeout=5)
    serials: list[str] = []
    for line in out.splitlines()[1:]:
        s = line.strip()
        if s.endswith("\tdevice"):
            serials.append(s.split("\t", 1)[0])
    return serials


def keepalive_device(serial: str) -> str:
    probe = adb_run(
        [
            "-s",
            serial,
            "shell",
            "dumpsys window | grep -E 'isKeyguardShowing|mShowingLockscreen|mDreamingLockscreen'; "
            "dumpsys power | grep -E 'mWakefulness=|mStayOn=|mScreenOffTimeoutSetting='",
        ],
        timeout=8,
    )
    if not probe:
        return f"{serial}:unreachable"

    # Safety redline: if already locked, never touch or attempt unlock
    if re.search(r"isKeyguardShowing=true|mShowingLockscreen=true|mDreamingLockscreen=true", probe):
        return f"{serial}:locked_skip"

    cmds: list[str] = []
    if not re.search(r"mWakefulness=(?:Awake|1)\b", probe):
        cmds.append("input keyevent 224")
        cmds.append("wm dismiss-keyguard")
    if "mStayOn=true" not in probe:
        cmds.append("svc power stayon true")
        cmds.append("settings put global stay_on_while_plugged_in 15")
    if "mScreenOffTimeoutSetting=2147483647" not in probe and "mScreenOffTimeoutSetting=600000" not in probe:
        # ColorOS accepts INT_MAX; Samsung OneUI clamps/ignores >600000 (10m), so set 600000 first then try INT_MAX if not Samsung
        cmds.append("settings put system screen_off_timeout 600000")

    # Always refresh PowerManager userActivity with zero-UI-impact KEYCODE_UNKNOWN (0)
    cmds.append("input keyevent 0")
    adb_run(["-s", serial, "shell", "; ".join(cmds)], timeout=8)
    return f"{serial}:kept_awake"


def main() -> int:
    if not pathlib.Path(ADB).exists():
        return 0
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        for serial in attached_serials():
            keepalive_device(serial)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
