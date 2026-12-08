#!/usr/bin/env python3
"""Give the three single-vendor machines a second vendor once the owner has signed the Antigravity CLI in there,
and the old MBP the one kind of verifier it lacks (see ONLY).

Runs on Studio every 10 minutes (launchd com.butler.fleet-onboard). Per machine, in order:
  1. wait until that machine's daemon reports an online runtime of a vendor it had no member for;
  2. make sure the CLI is signed in (macOS: `agy usage` over ssh; Windows: the sign-in lives in the desktop
     session and cannot be read over ssh, so the self-check run below is the probe);
  3. create one member for that vendor (Antigravity: QA-Neon-*, Claude: QA-Sonnet-*, Grok: Draft-Grok-*) as a copy of an
     existing member of the same kind, with this machine's own instructions;
  4. run one read-only self-check card through it;
  5. on success: close the card, refresh fleet/machines.json and the machine squads.
     on failure: archive the agent again (so no dispatcher hands it real work) and retry later.
This script never signs anything in, never copies credentials and never touches a card that is not its own.
`seat --model <name> [--like <seat>] [--name <new seat>] [--dry-run]` is the other use: one command gives a model that
passed its own graded tasks a seat, copied from an existing seat of the same vendor (see `seat`).
`--status` prints where each machine and vendor stands; `--sync-instructions` pushes the text below to existing members; `--dry-run` shows the next step without changing anything.
ONBOARD_FORCE=newmbp:antigravity skips the ssh hint once, for when the owner says a CLI is signed in but ssh cannot see it."""
import base64, datetime as dt, fcntl, json, os, pathlib, re, subprocess, sys, time

H = pathlib.Path.home()
HERE = pathlib.Path(__file__).resolve().parent
REG = HERE / "machines.json"
STATE_DIR = H / ".local/state/fleet-onboard"
STATE = STATE_DIR / "state.json"
LOG = H / "Library/Logs/fleet-onboard.log"
os.environ["MULTICA_WORKSPACE_ID"] = re.search(r'^WORKSPACE_ID\s*=\s*"([^"]+)"', (H / ".local/bin/shared-chats-sync").read_text(), re.M).group(1)
M = [str(H / ".local/bin/multica"), "--profile", "desktop-api.multica.ai"]
PY = "/opt/homebrew/bin/python3"
ACTIVE = ("running", "queued", "pending", "dispatched", "starting")
RETRY_MIN = 20          # minutes between self-check attempts on one machine
MAX_ATTEMPTS = 40       # then stop trying and say so in --status
WAIT_RUN_SECS = 240     # how long one round waits for a self-check run before leaving it to the next round
DRY = "--dry-run" in sys.argv

RED_LINES_WIN = (
    "## 红线（负责人定，没有例外）\n"
    "- 绝不：远程解锁或代登录（包括替他按回车）；跨会话或跨进程注入（WTS、CreateProcessAsUser、复制令牌）；往别的终端、窗口、授权或登录弹窗里模拟输入；"
    "用 `Add-Type` 写 C# 调 SendInput、keybd_event、mouse_event、PostMessage、SetThreadExecutionState。\n"
    "- UAC 弹窗一律不点，写明哪个程序要什么权限，交主会话。中途锁屏就停下，写清做到哪一步。\n"
    "- 不碰生产总控、节点、私钥和签名；不重启、不关机；不改系统设置、驱动、防火墙、Defender；不动他的账户和浏览器登录态。\n"
    "- 测试账号的密码只在登录框里用，不写进卡、评论、截图和日志。截图里不能出现 IP、密码、节点所在城市。\n")
COMMON = ("## 公共规则\n每次任务先遵守工作区技能 `multica-team-operating-rules` 和 `butler-panel-card-rules`。本指令只写本岗位特有的部分，冲突时以技能为准。\n")
ROLE_TAIL = (
    "- **不信自述**：执行者的报告、勾选和绿勾都不是证据。自己拉 PR head，在干净的 worktree 里重跑相关检查，读改动本身。重点查：测试有没有被删、跳过或放宽；"
    "「已完成」的每一条是否真的有对应代码；用户会碰到的缺陷。改动越出卡上文件范围的，只记进卡末「以后再说」。\n"
    "- 验收者和执行者必须是不同厂商。\n"
    "- 通过、合并、退回、置 `done`，全按团队规则 §4。同一张卡第二次退回交 Architect-Opus 裁决。\n"
    "- 不接：安全审计、签名发版（Release-Opus）、架构裁决（Architect-Opus）。\n"
    "- 回执最多 5 行：一句结论，加一条证据（命令和退出码）。\n")

SUFFIX = {"newmbp": "N", "tonii": "T", "zenbook": "Z", "oldmbp": "M"}
# The old MBP had its three vendors before this job existed, but its only verifier is a Codex seat. The two macOS guest
# slots on Studio are the CI runners', so a clean-VM check of anything a Codex seat built had no seat that may take it
# (12-07: the 1.5 Mac upgrade and parity checks stood for hours). Only the missing kind is added there.
ONLY = {"oldmbp": ("antigravity",)}


def vendors_for(mid: str) -> tuple:
    return ONLY.get(mid) or tuple(VENDORS)


ENV = {   # {rt} = runtime family, {model} = model family
    "newmbp": (
        "## 运行环境：newmbp（新 MBP，{rt}，12-06 起）\n"
        "你跑在负责人随身的新 MBP（Apple 芯片，48 GB 内存）的 {rt} runtime 上，模型是 {model}。这台机器他自己在用，你是后台的静音成员。\n"
        "- 只走命令行。不弹任何窗口，不启动模拟器或应用抢焦点，不跑长时间满载的任务。\n"
        "- 这台机器没装 Xcode：需要模拟器、真机或整包构建的活不要接，在卡里写一句「该交给 Studio 小队或旧MBP小队」。能做的是读改动、跑 Swift 包和脚本的命令行测试、看 CI 日志。\n"
        "- 不承载有状态的服务，不碰证书、签名和发版。他合盖出门时本机离线，不要留没推送的本地状态。\n"
        "- 不重启机器，不改系统设置，不动他自己的应用、账户和浏览器登录态。`gh` 没登录就如实写，不绕开认证。\n"),
    "tonii": (
        "## 运行环境：tonii（5090 桌面，{rt}，12-06 起）\n"
        "你跑在 `tonii`（Windows 11 x64，16 线程，32 GB 内存，RTX 5090）的 {rt} runtime 上，模型是 {model}。这是负责人自己用的桌面机，你只用它的空闲算力。\n"
        "- Shell 是 PowerShell。唯一工作区是 `D:\\agent-tonii\\multica-ws`。文中的 `~/…` 指 `%USERPROFILE%\\…`。Windows 上写中文评论先写成工作区里的 UTF-8 文件，再用 `--content-file`。\n"
        "- 绝不碰 `C:\\` 盘里他的个人文件、桌面、文档、游戏目录、`AntiCheatExpert`、交易软件、浏览器登录态和 `HomeNode` 代理栈。\n"
        "- 纯命令行执行：不弹窗口，不操作鼠标键盘，不改系统、显卡和网络设置。界面截图类的验收不在这台机器上做，写一句「该交给 WinBox 小队」。安卓构建和模拟器也不在这台机器上。\n"
        "- 本机装了 `Multica-Tonii-GameGuard`：显卡在用时自动停止接新活。要手动暂停就创建 `D:\\agent-tonii\\PAUSE`。用显卡的任务只在显卡空闲时跑。\n"),
    "zenbook": (
        "## 运行环境：zenbook（骁龙本，{rt}，12-06 起）\n"
        "你跑在 `zenbook`（Windows 11 ARM64，18 核，48 GB 内存，OLED 屏）的 {rt} runtime 上，模型是 {model}。这是一台会带出门的笔记本，也是全队唯一一台 ARM64 Windows。\n"
        "- Shell 是 PowerShell。工作区是 `C:\\agent\\multica-ws`。文中的 `~/…` 指 `%USERPROFILE%\\…`。Windows 上写中文评论先写成工作区里的 UTF-8 文件，再用 `--content-file`。\n"
        "- 纯命令行执行：不弹窗口，不唤醒屏幕。只有卡里写明按 `TON-2470` 租约做 ARM64 界面验收时才例外。\n"
        "- 不重启、不关机，不改电源和显示驱动，不碰他的私人文件和浏览器登录态。删东西先挪到 `C:\\agent\\_trash`。\n"
        "- 你的命令行壳层可能是 x64 模拟运行的。做 ARM64 原生复跑前先看 `dotnet --info` 里的 RID 是不是 `win-arm64`，不是就写「阻塞」，不要把模拟结果当成原生结果。\n"
        "- 本机装了 `Multica-Zenbook-BatteryGuard`：没插电且电量不高时自动让路。要手动暂停就创建 `C:\\agent\\PAUSE`。机器离线不影响别的成员。\n"),
}
ENV["oldmbp"] = (
    "## 运行环境：oldmbp（旧 MacBook Pro 的 team 账户，{rt}，12-07 起）\n"
    "你跑在负责人旧 MacBook Pro 上一个单独的标准账户 `team` 里（Apple 芯片，48 GB 内存）的 {rt} runtime 上，模型是 {model}。"
    "它和 Mac Studio 一起做OrbitApp Mac、iOS 端的构建和实测；Studio 的两个 macOS 虚拟机机位常被 CI 占着，要干净虚拟机的验收多半落在这台。\n"
    "- 可用：完整 Xcode（`swift test` 能跑）、iOS 模拟器、Go、gh、Tart（`~/.local/bin/tart`）。虚拟机镜像先 `tart list` 看有没有现成的，没有再拉。\n"
    "- 真机验收只认 Tart 干净 macOS 虚拟机里的真系统截图和录屏，用实验台和测试账号，不用生产账号。"
    "**Tart 一律加 `--no-graphics` 跑，不开 `--vnc`**；同时最多开 2 台 macOS 虚拟机，用完立刻停掉、删掉自己的克隆。\n"
    "- 来宾里要管理员权限的安装，用镜像自带的测试账号走命令行完成；宿主机上的授权弹窗一律不点，写在卡上。\n"
    "- 这台机器的另一个账户是机主本人在用：不弹窗口、不抢焦点，不动那个账户的任何东西。\n"
    "- 不碰生产主机（mini、搬瓦工、英国节点），不重启机器，不改系统设置。需要管理员权限或生产的事，写【等主会话】。\n")
SELFCHECK = {"macos": "`uname -m`、`sw_vers -productVersion`、`git --version`",
             "windows": "`[System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture`、`(Get-CimInstance Win32_OperatingSystem).Version`、`git --version`"}
FOCUS = {"oldmbp": "要在 Tart 干净虚拟机或 iOS 模拟器里实测的 Mac、iOS 验收", "newmbp": "苹果和通用代码的命令行复核", "tonii": "在 Windows x64 上真正编译或跑单测的复核", "zenbook": "在 ARM64 上原生跑的复核（例如OrbitApp的 ARM64 `dotnet test`、兼容性核对）"}
VENDORS = {     # one new member per vendor the owner has signed in on that machine
    "antigravity": {
        "prefix": "QA-Neon-", "template": {"macos": "QA-Neon-S", "windows": "QA-Neon-W"}, "model": "gemini-4-neon-high", "thinking": "", "rt": "Antigravity", "family": "Gemini 4 Neon",
        "description": "%s 上的跨厂审稿（Gemini 4 Neon）：纯命令行，主审 Codex 成员写的 PR，优先接%s",
        "role": ("## 岗位：跨厂审稿和复跑\n"
                 "- **主审 Codex 成员写的 PR**，也接 Claude 和 Grok 成员的常规验收。优先接%s。Antigravity 成员写的不由你验。\n" + ROLE_TAIL +
                 "- **额度**：Gemini 池用到 100% 或报 429 就停，在卡里写一句，交 Architect-Opus 改派。不要自己换到 Claude 或 GPT 模型。\n"),
    },
    "claude": {
        "prefix": "QA-Sonnet-", "template": {"macos": "QA-Sonnet", "windows": "QA-Sonnet"}, "model": "claude-sonnet-5-5", "thinking": "medium", "rt": "Claude Code", "family": "Claude Sonnet",
        "description": "%s 上的默认验收（Claude Sonnet）：纯命令行，验收 GPT 系和 Gemini 系执行者的交付，优先接%s",
        "role": ("## 岗位：默认验收\n"
                 "- 验收 GPT 系和 Gemini 系执行者的交付。优先接%s。Claude 成员写的不由你验。\n" + ROLE_TAIL +
                 "- **额度**：Claude 是全队最紧的额度。只接点名给你或派单程序分给你的验收，不主动揽活；报限额就停，在卡里写一句，交 Architect-Opus 改派。\n"),
    },
    "grok": {
        "prefix": "Draft-Grok-", "template": {"macos": "Draft-Grok-M", "windows": "Draft-Grok"}, "model": "grok-4.7", "thinking": "high", "rt": "Grok", "family": "Grok 4.7",
        "description": "%s 上的 Grok 一审和调研（Grok 4.7）：给别家作者做第一道核查，起草文档、梳理日志，优先接%s",
        "role": ("## 岗位：异厂一审、调研和起草\n"
                 "- 给 Claude、Codex、Gemini 作者的代码和 PR 做第一道核查，优先接%s。你的一审不单独放行，终审仍要另一家验收成员。\n"
                 "- 边界清楚的调研、文档起草、日志梳理：60 分钟内一次收尾。每条结论附可复现的命令、行号或退出码，没跑过的写「未验证」。\n"
                 "- 写代码不是强项：只做规格明确的小改动，复杂的转回执行成员。\n"
                 "- 不接：安全审计、签名发版（Release-Opus）、架构裁决（Architect-Opus）。\n"
                 "- 回执最多 5 行：一句结论，加一条证据。\n"),
    },
}


def plan_for(mid: str, provider: str, m: dict) -> dict:
    v = VENDORS[provider]
    ins = ENV[mid].format(rt=v["rt"], model=v["family"]) + "\n" + (RED_LINES_WIN + "\n" if m["os"] == "windows" else "") + COMMON + "\n" + v["role"].replace("%s", FOCUS[mid], 1)
    return {"agent": v["prefix"] + SUFFIX[mid], "template": v["template"][m["os"]], "model": v["model"], "thinking": v["thinking"],
            "description": v["description"] % (m["name"], FOCUS[mid]), "instructions": ins, "selfcheck": SELFCHECK[m["os"]]}


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp() -> str:
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    line = "[%s] %s" % (stamp(), msg)
    print(line)
    if not DRY:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def scrub(s: str) -> str:
    s = re.sub(r"https?://\S+", "[link]", s or "")
    s = re.sub(r"(\d{1,3}\.){3}\d{1,3}", "[IP]", s)
    s = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[mail]", s)
    return re.sub(r"\s+", " ", s)[:200]


def mq(*a, timeout=90):
    r = subprocess.run(M + list(a) + ["--output", "json"], capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"_err": scrub(r.stderr or r.stdout)}


def rows(x, *keys):
    if isinstance(x, list):
        return x
    for k in keys:
        if isinstance(x.get(k), list):
            return x[k]
    return []


def ssh_out(host: str, cmd: str) -> str | None:
    try:
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", host, cmd], capture_output=True, text=True, timeout=60, errors="replace")
    except subprocess.TimeoutExpired:
        return None
    return r.stdout if r.returncode in (0, 1) else None


def signed_in_hint(provider: str, m: dict) -> str:
    """What can be read over ssh without touching any credential: yes / no / unreachable / unknown (let the self-check decide).
    ssh never sees the real sign-in (macOS keychain, Windows desktop session), so the only firm answer is `no`: the CLI
    has never been through its first-run sign-in there. A failed Antigravity run prints a sign-in link and may open a
    browser on the owner's desktop, so that one is not tried before the first-run marker exists."""
    if provider == "antigravity" and m["os"] == "macos":
        out = ssh_out(m["ssh"], "~/.local/bin/agy usage 2>&1 | head -c 400; test -f ~/.gemini/antigravity-cli/cache/onboarding.json && echo AGY_MARK_YES")
        return "unreachable" if out is None else "yes" if "Limit Remaining" in out else "unknown" if "AGY_MARK_YES" in out else "no"
    if provider == "antigravity" and m["os"] == "windows":
        ps = r'$d=Join-Path $env:USERPROFILE ".gemini\antigravity-cli"; if((Test-Path "$d\cache\onboarding.json") -or (Test-Path "$d\presence")){"AGY_MARK_YES"}else{"AGY_MARK_NO"}'
        out = ssh_out(m["ssh"], "powershell -NoProfile -EncodedCommand " + base64.b64encode(ps.encode("utf-16-le")).decode())
        return "unreachable" if out is None or "AGY_MARK_" not in out else "unknown" if "AGY_MARK_YES" in out else "no"
    return "unknown"


def last_run(card: str, agent_id: str):
    rs = [r for r in rows(mq("issue", "runs", card), "runs", "items") if r.get("agent_id") == agent_id]
    rs.sort(key=lambda r: r.get("created_at") or "")
    return rs[-1] if rs else None


def agent_replied(card: str, agent_id: str) -> bool:
    return any(c.get("author_type") == "agent" and c.get("author_id") == agent_id for c in rows(mq("issue", "comment", "list", card), "comments", "items"))


def age_secs(ts: str | None) -> float:
    return (now() - dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds() if ts else 1e9


def settle(key: str, st: dict, a: dict, final: bool) -> str:
    """Look at the self-check run. Returns passed / failed / pending. `final` = stop waiting for a run that never ends."""
    run = last_run(st["card"], a["id"])
    status = (run or {}).get("status")
    if status == "completed" and agent_replied(st["card"], a["id"]):
        subprocess.run(M + ["issue", "status", st["card"], "done", "--no-start"], capture_output=True, text=True, timeout=60)
        st.update(stage="done", done_at=stamp(), agent=a["name"])
        st.pop("last_error", None)
        log("%s: %s passed its self-check on %s; onboarded" % (key, a["name"], st["card"]))
        return "passed"
    if status in ACTIVE and not final:
        return "pending"
    r = mq("agent", "archive", a["id"])
    a["archived_at"] = r.get("archived_at") or (None if r.get("_err") else stamp())      # if it did not take, the next round archives it
    subprocess.run(M + ["issue", "status", st["card"], "backlog", "--no-start"], capture_output=True, text=True, timeout=60)   # off the board until the next try
    st.update(stage="waiting_login", last_error=scrub(str((run or {}).get("error") or status or "no run")))
    log("%s: self-check did not pass (%s); %s archived until the next try" % (key, st["last_error"], a["name"]))
    return "failed"


def write_status(state: dict, reg: dict) -> None:
    """One short table for the other controllers, fanned out by the chat bus to ~/shared-chats/memory/ on every machine."""
    L = ["# 新厂商接入状态（新MBP、5090、骁龙本）", "",
         "> 自动更新，来自 Studio 上的 `fleet/mkonboard.py`。**以卡片系统的守护进程里实跑为准**：ssh 里能调通不等于成员能用",
         "> （Mac 上 Claude 的登录多半在钥匙串里，Windows 上 Antigravity 的登录跟桌面会话绑定，ssh 里看到的都不是成员实际用的那份）。",
         "> 没过自检的成员是归档状态，请不要手动恢复：登录好之后脚本会重跑自检，过了自动放出并拉进小队。", "",
         "| 机器 | 厂商 | 成员 | 状态 |", "| :--- | :--- | :--- | :--- |"]
    for mid in SUFFIX:
        for provider in vendors_for(mid):
            v = VENDORS[provider]
            st = state.get("%s:%s" % (mid, provider))
            name = v["prefix"] + SUFFIX[mid]
            if not st:
                txt = "这台机器上没装这家的命令行"
            elif st["stage"] == "done":
                txt = "已上岗（自检卡 %s，%s 通过）" % (st.get("card"), (st.get("done_at") or "")[5:16].replace("T", " "))
            elif st["stage"] == "selfcheck":
                txt = "自检中（%s）" % st.get("card")
            elif st["stage"] == "gave_up":
                txt = "试了 %d 次都没过，已停止重试；登录好后删掉状态文件里这一项即可重来" % st["attempts"]
            elif st.get("hint"):
                txt = "等登录：%s，暂不重试" % {"not signed in yet": "那台机器上这家命令行还没登录过", "machine not reachable": "机器连不上"}.get(st["hint"], st["hint"])
            else:
                txt = "等登录：守护进程里实跑报「%s」，成员已归档；已试 %d 次，会自动重试" % ((st.get("last_error") or "未通过")[:60], st["attempts"])
            L.append("| %s | %s | `%s` | %s |" % (reg[mid]["name"], provider, name, txt))
    out = H / ".local/state/shared-chats/digest-out/memory/FLEET_ONBOARD.md"
    body = "\n".join(L) + "\n"
    if out.parent.exists() and (not out.exists() or out.read_text(encoding="utf-8") != body):
        out.write_text(body, encoding="utf-8")


def seat(argv: list[str]) -> int:
    """One command, one seat for a new model. The rules are intel.seat_plan's: the model has passed its own graded
    tasks, the template is a seat of the same vendor and not a release, lead, review or architect role, CodeBuddy
    stays stopped. The new seat is a copy on the template's runtime with only the model changed, one task at a time;
    the dispatch core sees it from its next round and the model is recorded as on trial."""
    import sqlite3
    sys.path.insert(0, str(HERE))
    import evals, intel
    opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None
    model = opt("--model")
    if not model:
        print("用法：mkonboard.py seat --model <型号> [--like <照哪个工位>] [--name <新工位名>] [--dry-run]")
        return 2
    core_db = pathlib.Path(os.environ.get("DISPATCH_SHADOW_STATE", H / ".local/state/dispatch-shadow")) / "core.db"
    db = sqlite3.connect("file:%s?mode=ro" % core_db, uri=True, timeout=10)
    grades = evals.latest(db)
    db.close()
    agents = {a["name"]: a for a in rows(mq("agent", "list", "--include-archived"), "agents", "items")}
    if not agents:
        print("读不到工位名单，没有建")
        return 1
    plan, why = intel.seat_plan(model, grades, agents, opt("--like"), opt("--name"))
    if not plan:
        print("不建：" + why)
        return 1
    print("%s：照 %s 建在同一台机器的同一个运行环境上，型号 %s（%s，真题 %d 题 %.2f 分），一次一张卡" % (
        plan["name"], plan["like"], plan["model"], plan["family"], plan["answered"], plan["score"] or 0))
    if DRY:
        print("（--dry-run：没有建）")
        return 0
    a = mq("agent", "copy", plan["template_id"], "--runtime-id", plan["runtime_id"], "--model", plan["model"], "--name", plan["name"],
           "--description", plan["description"], "--max-concurrent-tasks", "1")
    if "id" not in a:
        print("没建成：%s" % scrub(str(a.get("_err"))))
        return 1
    log("seat: created %s (%s) like %s" % (plan["name"], plan["model"], plan["like"]))
    w = sqlite3.connect(str(core_db), timeout=30)
    if w.execute("SELECT state FROM model WHERE name=?", (intel.base(model),)).fetchone() != ("pooled",):      # one that already earned its place keeps it
        intel.Intel(w).set_state(intel.base(model), "trial", "已建试用工位 %s" % plan["name"], now())
    w.commit()
    w.close()
    print("建好了。调度核心下一轮就能看到 %s；归档它：multica agent archive <它的编号>" % plan["name"])
    return 0


def main() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if sys.argv[1:2] == ["seat"]:
        return seat(sys.argv[2:])
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if "--status" in sys.argv:
        for k, v in sorted(state.items()):
            print(k, json.dumps(v, ensure_ascii=False))
        return 0
    if "--sync-instructions" in sys.argv:      # push the current text to the members this script created
        reg = json.loads(REG.read_text())["machines"]
        agents = {a["name"]: a for a in rows(mq("agent", "list", "--include-archived"), "agents", "items")}
        for mid in SUFFIX:
            for provider in vendors_for(mid):
                p = plan_for(mid, provider, reg[mid])
                if p["agent"] in agents:
                    r = mq("agent", "update", agents[p["agent"]]["id"], "--instructions", p["instructions"], "--description", p["description"])
                    print(p["agent"], "updated" if "id" in r else r.get("_err"))
        return 0
    lock = (STATE_DIR / "lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0
    reg = json.loads(REG.read_text())["machines"]
    rts = rows(mq("runtime", "list"), "runtimes", "items")
    agents = {a["name"]: a for a in rows(mq("agent", "list", "--include-archived"), "agents", "items")}
    if not rts or not agents:
        log("cannot read runtimes or agents; nothing done")
        return 1
    host_of = {"newmbp": "newmbp", "tonii": "tonii", "zenbook": "zenbook", "oldmbp": "oldmbp"}
    in_use = {a.get("runtime_id") for a in agents.values() if not a.get("archived_at")}
    changed, started = False, []
    for mid in SUFFIX:
        m = reg[mid]
        for provider in vendors_for(mid):
            key = "%s:%s" % (mid, provider)
            plan = plan_for(mid, provider, m)
            name = plan["agent"]
            # a machine with two accounts has two runtimes of one vendor: the one its members already work on is the one that is signed in
            rt = next(iter(sorted((r for r in rts if r.get("provider") == provider and r.get("status") == "online"
                                   and (r.get("daemon_id") in m["daemons"] or (r.get("name") or "").endswith("(%s)" % host_of[mid]))),
                                  key=lambda r: r["id"] not in in_use)), None)
            st = state.get(key)
            if not st:
                if not rt:
                    continue                 # that CLI is not installed on this machine: nothing to do
                st = state[key] = {"stage": "waiting_login", "attempts": 0, "seen_at": stamp()}
            if st["stage"] in ("done", "gave_up"):
                continue
            a = agents.get(name)
            if st["stage"] == "waiting_login" and a and not a.get("archived_at") and st["attempts"] and not DRY:
                r = mq("agent", "archive", a["id"])      # a member that failed its self-check must not stay available
                a["archived_at"] = r.get("archived_at") or (None if r.get("_err") else stamp())
                log("%s: %s archived%s" % (key, name, "" if a["archived_at"] else " FAILED: %s" % r.get("_err")))
                changed = True
            if st["stage"] == "selfcheck" and st.get("card") and a:      # a run from an earlier round
                r = settle(key, st, a, final=age_secs(st.get("checked_at")) > 1800) if not DRY else "pending"
                changed |= r == "passed"
                if r != "failed":
                    continue
            if not rt:
                continue
            if st["attempts"] >= MAX_ATTEMPTS:
                st["stage"] = "gave_up"
                log("%s: gave up after %d attempts" % (key, st["attempts"]))
                continue
            hint = "yes" if key in os.environ.get("ONBOARD_FORCE", "").split(",") else signed_in_hint(provider, m)
            if hint in ("no", "unreachable"):
                st["hint"] = "not signed in yet" if hint == "no" else "machine not reachable"
                continue                     # do not start a run that cannot work
            st.pop("hint", None)
            if age_secs(st.get("checked_at")) < (RETRY_MIN if st["attempts"] < 9 else 3 * RETRY_MIN) * 60:
                continue
            if DRY:
                print(key, "would create/restore", name, "on", rt.get("name"), "and run a self-check")
                continue
            if not a:
                tpl = agents.get(plan["template"])
                if not tpl:
                    log("%s: template %s is missing" % (key, plan["template"]))
                    continue
                args = ["agent", "copy", tpl["id"], "--runtime-id", rt["id"], "--model", plan["model"], "--name", name, "--description", plan["description"],
                        "--instructions", plan["instructions"], "--max-concurrent-tasks", "1", "--custom-args", "[]"]
                a = mq(*(args + (["--thinking-level", plan["thinking"]] if plan["thinking"] else [])))
                if "id" not in a:
                    log("%s: could not create %s: %s" % (key, name, a.get("_err")))
                    continue
                a.setdefault("name", name)
                agents[name] = a
                log("%s: created %s on %s" % (key, name, rt.get("name")))
            elif a.get("archived_at"):
                mq("agent", "restore", a["id"])
                a["archived_at"] = None
            if a.get("runtime_id") != rt["id"]:
                mq("agent", "update", a["id"], "--runtime-id", rt["id"])
            st["attempts"] += 1
            st["checked_at"] = stamp()
            if not st.get("card"):
                c = mq("issue", "create", "--title", "新成员上岗自检：%s（%s，只读，做完即关）" % (name, m["name"]), "--assignee-id", a["id"], "--allow-duplicate",
                       "--description", "这是 %s 接入新一家厂商后的一次上岗自检，不是真实需求。请在本机只读执行 %s，再看一眼 `gh auth status`，然后用一条评论回帖（最多 5 行）："
                       "系统版本和处理器架构、git 版本、gh 是否已登录（只写是或否，不贴输出）、你现在用的模型。不改任何文件、不提 PR、不需要验收。回帖后把本卡置为 done。"
                       % (m["name"], plan["selfcheck"]))
                if not (c.get("identifier") or c.get("id")):
                    log("%s: could not create the self-check card: %s" % (key, c.get("_err")))
                    continue
                st["card"] = c.get("identifier") or c["id"]
            else:
                run = last_run(st["card"], a["id"])
                r = mq("issue", "rerun-task", run["id"], "--fresh") if run else mq("issue", "assign", st["card"], "--to-id", a["id"])
                if isinstance(r, dict) and r.get("_err"):
                    log("%s: could not start the self-check again: %s" % (key, r["_err"]))
            st["stage"] = "selfcheck"
            started.append((key, name))
            log("%s: self-check %s started for %s (attempt %d)" % (key, st["card"], name, st["attempts"]))

    t0 = time.time()                         # give this round's runs a few minutes, so a pass is settled right away
    while started and time.time() - t0 < WAIT_RUN_SECS:
        time.sleep(15)
        for key, name in list(started):
            r = settle(key, state[key], agents[name], final=False)
            if r != "pending":
                started.remove((key, name))
                changed |= r == "passed"
    if not DRY:
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        write_status(state, reg)
        labels_off = any(not (r.get("custom_name") or "").endswith("-" + r["provider"]) for r in rts)
        if changed or labels_off:            # runtime labels, registry, squads
            for script in ("mkregistry.py", "mksquads.py"):
                r = subprocess.run([PY, str(HERE / script)] + (["--apply"] if script == "mkregistry.py" else []), capture_output=True, text=True, timeout=300)
                log("%s exit %d: %s" % (script, r.returncode, scrub((r.stdout or r.stderr)[-160:])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
