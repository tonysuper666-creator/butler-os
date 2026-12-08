#!/usr/bin/env python3
"""Build fleet/machines.json from the live runtime list, then give every runtime a `<机器>-<厂商>` display name.
Identity is the daemon id (one per daemon install), never the host name: 旧MBP and Studio both report Mac.lan."""
import json, os, re, subprocess, pathlib, sys, datetime as dt
H = pathlib.Path.home(); REPO = pathlib.Path(__file__).resolve().parent.parent
os.environ["MULTICA_WORKSPACE_ID"] = re.search(r'^WORKSPACE_ID\s*=\s*"([^"]+)"', (H/".local/bin/shared-chats-sync").read_text(), re.M).group(1)
M = [str(H/".local/bin/multica"), "--profile", "desktop-api.multica.ai"]
def q(*a):
    r = subprocess.run(M + list(a) + ["--output", "json"], capture_output=True, text=True, timeout=60)
    try: return json.loads(r.stdout)
    except Exception: return {"_err": (r.stderr or r.stdout)[:200]}
APPLY = "--apply" in sys.argv
MACHINES = {
 "studio":  {"name": "Studio", "ssh": "studio",  "os": "macos",   "arch": "arm64", "ram_gb": 36, "cores": 18, "platforms": ["apple", "server", "any"], "caps": ["xcode", "ios-simulator", "tart-vm", "release-gate", "go"], "wip": 6, "yield_to_owner": False, "role": "苹果主工位；生产的告警、备份、续期和发版门也在这台"},
 "oldmbp":  {"name": "旧MBP",  "ssh": "oldmbp",  "os": "macos",   "arch": "arm64", "ram_gb": 48, "cores": 18, "platforms": ["apple", "server", "any"], "caps": ["xcode", "ios-simulator", "ios-device", "tart-vm", "go"], "wip": 6, "yield_to_owner": True, "role": "苹果第二工位；总控重启从它取签名历史，它关机或没登录时总控起不来（备份和快照已在 Studio；TON-2559 统一后不再是生产依赖）"},
 "newmbp":  {"name": "新MBP",  "ssh": "newmbp",  "os": "macos",   "arch": "arm64", "ram_gb": 48, "cores": 18, "platforms": ["server", "any"], "caps": [], "wip": 4, "yield_to_owner": True, "role": "苹果备用工位（装 Xcode 后可接 iOS）"},
 "winbox":  {"name": "WinBox", "ssh": "winbox",  "os": "windows", "arch": "x64",   "ram_gb": 32, "cores": 16, "platforms": ["windows", "android", "server", "any"], "caps": ["dotnet", "android-build", "android-emulator", "windows-real-machine", "desktop-ui", "go"],
             "wip": 8, "yield_to_owner": False, "role": "Windows x64 与安卓主工位（Butler-Desktop-Bridge 已连通桌面会话）"},
 "tonii":   {"name": "5090",   "ssh": "tonii",   "os": "windows", "arch": "x64",   "ram_gb": 32, "cores": 16, "platforms": ["windows", "any"], "caps": ["dotnet", "gpu-rtx5090", "windows-real-machine"], "wip": 4, "yield_to_owner": True, "role": "Windows x64 第二工位，兼显卡任务"},
 # zenbook: its daemon is in the desktop session (measured 12-06); it stands down while locked or in use
 "zenbook": {"name": "骁龙本", "ssh": "zenbook", "os": "windows", "arch": "arm64", "ram_gb": 48, "cores": 18, "platforms": ["windows", "any"], "caps": ["dotnet-arm64", "windows-arm64-real-machine", "desktop-ui"], "wip": 3, "yield_to_owner": True, "role": "Windows ARM64 原生测试"},
 "macmini": {"name": "mini",   "ssh": "macmini", "os": "macos",   "arch": "arm64", "ram_gb": 16, "cores": 12, "platforms": ["any"], "caps": ["mini-sandbox-jobs"], "wip": 2, "yield_to_owner": False, "role": "文档、调研、沙箱任务；不跑虚拟机"},
}
HOST = {"winbox": "winbox", "mac-mini-us": "macmini", "newmbp": "newmbp", "tonii": "tonii", "zenbook": "zenbook", "release-gate-studio": "studio"}
rts = q("runtime", "list"); agents = [a for a in q("agent", "list") if not a.get("archived_at")]
def machine_of(r):
    cn = r.get("custom_name") or ""; host = re.sub(r"^\w+ \((.*)\)$", r"\1", r.get("name") or "")
    for mid, m in MACHINES.items():
        if cn.startswith(m["name"]): return mid
    if host in HOST: return HOST[host]
    if host == "Mac.lan": return "studio"   # the only unnamed Mac.lan daemon; 旧MBP's are already labelled
    return None
daemons = {}; plan = []
for r in rts:
    mid = machine_of(r)
    if not mid: print("UNKNOWN runtime", r.get("name")); continue
    d = daemons.setdefault(r["daemon_id"], {"machine": mid, "profile": "team" if "team" in (r.get("custom_name") or "") else "release-gate" if "release-gate" in r["name"] else "default", "runtimes": []})
    assert d["machine"] == mid, ("one daemon on two machines?", r["name"])
    tag = {"team": "-team", "release-gate": "-发版门", "default": ""}[d["profile"]]
    want = "%s%s-%s" % (MACHINES[mid]["name"], tag, r["provider"])
    d["runtimes"].append({"id": r["id"], "provider": r["provider"], "label": want})
    if (r.get("custom_name") or "") != want: plan.append((r["id"], r.get("custom_name") or r["name"], want))
for mid, m in MACHINES.items():
    m["daemons"] = {k: {"profile": v["profile"], "runtimes": v["runtimes"]} for k, v in daemons.items() if v["machine"] == mid}
    rids = {x["id"] for v in m["daemons"].values() for x in v["runtimes"]}
    m["agents"] = sorted(a["name"] for a in agents if a.get("runtime_id") in rids)
    vset = {x["provider"] for v in m["daemons"].values() for x in v["runtimes"] if any(a.get("runtime_id") == x["id"] for a in agents)}
    if any(a.get("runtime_id") in rids and (a.get("model") or "").lower().startswith("minimax") for a in agents):
        vset.add("minimax")
    m["vendors"] = sorted(vset)
out = {"version": 1, "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
       "identity": "机器身份 = 守护进程编号（daemon_id）。不要用主机名：旧MBP 和 Studio 的主机名都是 Mac.lan。运行环境的备注名统一为 <机器>-<厂商>。",
       "machines": MACHINES}
print("daemons:", {k[:13]: (v["machine"], v["profile"], len(v["runtimes"])) for k, v in daemons.items()})
for mid, m in MACHINES.items(): print("  %-8s %-7s agents=%2d vendors=%s" % (mid, m["name"], len(m["agents"]), m["vendors"]))
print("renames planned:", len(plan)); [print("   %s -> %s" % (a, b)) for _, a, b in plan]
if APPLY:
    (REPO/"fleet").mkdir(exist_ok=True)
    for rid, _, want in plan:
        r = subprocess.run(M + ["runtime", "rename", rid, want], capture_output=True, text=True, timeout=40)
        if r.returncode: print("RENAME FAILED", want, (r.stderr or r.stdout)[:160])
    prev = {}
    try: prev = json.loads((REPO/"fleet/machines.json").read_text())["machines"]
    except Exception: pass
    for mid, m in MACHINES.items():   # keep what mksquads.py wrote
        if (prev.get(mid) or {}).get("squad"): m["squad"] = prev[mid]["squad"]
    (REPO/"fleet/machines.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("written", REPO/"fleet/machines.json")
