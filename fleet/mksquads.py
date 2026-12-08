#!/usr/bin/env python3
"""One squad per machine (from fleet/machines.json). Leader: one cheap coordinator that never does the work itself.
Idempotent: safe to run again after agents move or a machine gains a vendor. Writes squad ids back to the registry."""
import json, os, re, subprocess, pathlib, sys
H = pathlib.Path.home(); REG = H/"dev/butler-panel/fleet/machines.json"
os.environ["MULTICA_WORKSPACE_ID"] = re.search(r'^WORKSPACE_ID\s*=\s*"([^"]+)"', (H/".local/bin/shared-chats-sync").read_text(), re.M).group(1)
M = [str(H/".local/bin/multica"), "--profile", "desktop-api.multica.ai"]
def run(*a):
    r = subprocess.run(M + list(a) + ["--output", "json"], capture_output=True, text=True, timeout=90)
    try: return json.loads(r.stdout)
    except Exception: return {"_err": (r.stderr or r.stdout)[:240]}
LEADER = "Lead-Hydrogen"
NOT_MEMBERS = {"Architect-Opus", "Release-Opus", "Reviewer-Kimi", LEADER}   # function roles, and the agent the owner stopped until 12-10
reg = json.loads(REG.read_text()); machines = reg["machines"]
agents = {a["name"]: a for a in run("agent", "list") if not a.get("archived_at")}
if LEADER not in agents:
    rt = next(r["id"] for d in machines["studio"]["daemons"].values() for r in d["runtimes"] if r["provider"] == "antigravity")
    a = run("agent", "create", "--name", LEADER, "--runtime-id", rt, "--model", "gemini-4-hydrogen-medium", "--max-concurrent-tasks", "3",
            "--description", "机器小队的队长（Gemini 4 Hydrogen Medium）。只协调、不干活：读卡，按机器能力和厂商把活交给本队成员。不要把开发或验收直接派给它。",
            "--instructions", "## 岗位：机器小队队长\n\n你是各机器小队的队长，只做协调，不写代码、不做验收。每次被叫醒：读卡片最新状态，判断下一步该谁动，然后按小队说明把活交给本队合适的成员，或记录不需要动作。\n\n硬规则：\n- 验收交给和作者不同厂商的成员。\n- 要负责人本人、真机、主会话、生产、签名或发版的事，不交给成员；记录 no_action，并在理由里写在等谁。\n- 事情已做完或 PR 已合并，不再派人；记录 no_action。\n- 本队机器没有所需系统或工具时不要硬接，写明该交给哪台机器的小队。\n- 话要短：只说派给谁、为什么是他、额外的限制。")
    if "id" not in a: sys.exit("leader create failed: %s" % a)
    agents[LEADER] = a; print("created", LEADER)
squads = run("squad", "list"); squads = squads if isinstance(squads, list) else squads.get("squads", [])
by_name = {s["name"]: s for s in squads if not s.get("archived_at")}
for mid, m in machines.items():
    name = "%s小队" % m["name"]
    members = [n for n in m["agents"] if n not in NOT_MEMBERS and n in agents]
    vendors = sorted(set(m["vendors"]))
    desc = "机器小队：%s。%s。%s %s，%d 核 %d GB。同时在跑上限 %d。厂商：%s。" % (m["name"], m["role"], m["os"], m["arch"], m["cores"], m["ram_gb"], m["wip"], "、".join(vendors))
    ins = ("本队是 %s 这台机器上的执行小队。机器：%s %s；能力：%s；平台：%s。\n"
           "- 同时在跑不超过 %d 个任务。%s\n"
           "- 验收必须交给和作者不同厂商的成员。%s\n"
           "- 需要这台机器没有的系统、工具或真机时不要硬接，写明该交给哪台机器。\n"
           "- 要负责人本人、主会话、生产、签名或发版的事不派给成员，写一句在等谁。\n"
           "- 机器身份和能力以 butler-panel 仓库 fleet/machines.json 为准。"
           % (m["name"], m["os"], m["arch"], "、".join(m["caps"]) or "无特殊能力", "、".join(m["platforms"]), m["wip"],
              "负责人自己在用这台机器时让路。" if m["yield_to_owner"] else "",
              "本队目前只有一家厂商，验收要交给别的机器小队。" if len(vendors) < 2 else ""))
    s = by_name.get(name)
    if not s:
        s = run("squad", "create", "--name", name, "--leader", LEADER, "--description", desc)
        if "id" not in s: print("CREATE FAILED", name, s); continue
        print("created", name)
    run("squad", "update", s["id"], "--leader", LEADER, "--description", desc, "--instructions", ins)
    have = run("squad", "member", "list", s["id"]); have = have if isinstance(have, list) else []
    have_ids = {x["member_id"]: x.get("role") for x in have}
    for n in members:
        if agents[n]["id"] not in have_ids:
            r = run("squad", "member", "add", s["id"], "--member-id", agents[n]["id"], "--type", "agent")
            if isinstance(r, dict) and r.get("_err"): print("  add failed", n, r["_err"][:120])
    for x in have:   # agents that moved away from this machine, or were archived
        nm = next((k for k, v in agents.items() if v["id"] == x["member_id"]), None)
        if x.get("role") != "leader" and nm != LEADER and nm not in members and x.get("member_type", "agent") == "agent":
            subprocess.run(M + ["squad", "member", "remove", s["id"], "--member-id", x["member_id"]], capture_output=True, text=True, timeout=60); print("  removed", nm or "an archived agent", "from", name)
    now = run("squad", "member", "list", s["id"]); now = now if isinstance(now, list) else []
    names = sorted((next((k for k, v in agents.items() if v["id"] == x["member_id"]), "?"), x.get("role")) for x in now)
    m["squad"] = {"id": s["id"], "name": name, "leader": LEADER}
    print("%-10s leader=%s members=%d %s" % (name, [n for n, r in names if r == "leader"], len([1 for n, r in names if r != "leader"]), [n for n, r in names if r != "leader"]))
REG.write_text(json.dumps(reg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
