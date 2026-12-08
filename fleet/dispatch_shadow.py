#!/usr/bin/env python3
"""Dispatch shadow: say, for every open card, who has to act next - and what a rule-based matcher
plus a small-model last check would dispatch right now.

Shadow means read-only: it never dispatches, assigns, comments or changes a card. It writes one
report (JSON + Markdown) that agents and the panel can read, and keeps a log comparing what it
would have done with what was actually dispatched.

Pipeline per round:
  1. program gathers facts   - open cards, last comments, runs, real PR state, referenced cards
  2. small model labels      - who is next (with a verbatim quote from the card that is checked)
  3. program matches by rule - platform/capability, different vendor for QA, quota, online, WIP
  4. small model last check  - go / hold on each proposed dispatch (a hold needs a checkable quote)
Only cards whose content changed since the last round are sent to the model again.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_store  # noqa: E402
import beads
import planner  # noqa: E402
import computer
import evals
import intel  # noqa: E402
import model_fit
import subscription_usage
import roadmap as rmap  # noqa: E402

HOME = Path.home()
HERE = Path(__file__).resolve().parent
MACHINES_FILE = HERE / "machines.json"
STATE_DIR = Path(os.environ.get("DISPATCH_SHADOW_STATE", HOME / ".local/state/dispatch-shadow"))
OUT_DIR = Path(os.environ.get("DISPATCH_SHADOW_OUT", HOME / ".local/state/shared-chats/digest-out/memory"))
STATE_FILE = STATE_DIR / "state.json"
HISTORY_FILE = STATE_DIR / "history.jsonl"
LOCK_FILE = STATE_DIR / "lock"
LEDGER_FILE = Path(os.environ.get("DISPATCH_LEDGER_FILE", HOME / "shared-chats/memory/LEDGER.json"))
MULTICA = [str(HOME / ".local/bin/multica"), "--profile", "desktop-api.multica.ai"]
GH = "/opt/homebrew/bin/gh"
MODEL_ORDER = ["gemini-4-hydrogen-medium", "gpt-6.1-terra"]
PLAN_MODELS = MODEL_ORDER + ["grok"]      # planning asks three vendors in turn: no one model, and no agent at all, is needed to open a card
JUDGE_ORDER: list[str] = []               # this round's order for the core's own model calls: open families only, measured best first
CALLS: list[tuple] = []                   # (model, answered, seconds) of every such call, written to the model record at the end of the round
FAULT_HOLDS: dict = {}                    # vendor, model or login that just failed for a reason of its own: not handed work until it is due back
CLIENT_YIELDS: dict = {}                  # "machine:client" -> until: seats that take no new work for a few minutes so their client can update (upkeep.give_way)
CLIENT_BY_VENDOR = {"claude": "claude", "codex": "codex", "antigravity": "agy", "grok": "grok"}
FIT: dict = {}                            # exact, provenance-aware model/effort/field/difficulty evidence
BANDS: dict = {}                          # (model, reasoning level, field of work) -> 0 proven, 1 unknown, 2 measured and poor; from the fleet's own record
RUNTIMES: dict = {}                       # (machine, family) -> 7d runtime outcome record from INTEL.runtimes, for quota headroom promotion
JUDGE_EXTRA: list[str] = []               # models that earned a place among the core's own judges by their trial (intel.review_trials)
JUDGE_TRIAL: list[str] = []               # models on trial: one of them answers first in one round out of ten
JUDGE_SECS = 60                           # what one round may spend judging cards; what is left keeps its earlier judgment and is asked next round
TRIAL_PER_ROUND = 3                       # ... and only this many of that round's judgments: a slow model on trial must not hold the round up
TRIAL_ASKED: list[str] = []               # this round's calls to a model on trial
INTEL = None                              # the model record (intel.Intel) of the running round
DEP_LOOKUPS = 12                          # how many of the cards one card waits on are looked up in a round; the rest are named in its facts
FAULT_HOLD_MIN = {"quota": 30, "model": 15, "login": 60}
REFUSED_WORD = "回了做不了："            # how a lease that ended in a refusal is marked; the agent's reason follows
# "this machine has no …": the next one is another machine. 「请程序改派」「请程序重新调度」 and the unified entry's own
# `refuse:` were not read as hand-backs, so TON-2743 went to the same machine six times in a day (12-07), each time
# answered "no Android device or emulator attached here".
_ELSEWHERE = r"请(?:程序|调度程序|调度核心|主会话|负责人)?(?:重新)?改派|请(?:程序|调度程序|调度核心|主会话)重新调度"
_NO_TOOL = r"(?:本机|这台机器上?)(?:无|没有|不具备|缺)|refuse:"
REFUSED = re.compile(_ELSEWHERE + r"|做不了|无法实测|暂无法|未实测|无法(?:完成|执行|继续)|均未启动|未开始|" + _NO_TOOL)
NO_TOOL = re.compile(_NO_TOOL)             # ... which a reply that plainly passed may mention in passing (two tests skipped for a missing tool)
# ... and so may it say that another card belongs on another machine ("结果：达到，四项全过。顺带：同批的 TON-… 需要安卓真机，
# 请程序重新调度到 …"). Only where that sentence names a card and none it names is the card being worked on: agents name their
# own card too ("剩下 TON-2743 的安卓部分在这台机器上做不了，请程序改派"), and "half passed, 请改派 a machine with Go" is this work.
ELSEWHERE = re.compile(_ELSEWHERE)
THIS_CARD = re.compile(r"本卡|这张卡|本次|本任务|这次的")
CLEAR_PASS, NOT_PASS = re.compile(r"验收通过|结果[：:]\s*(?:通过|达到|达成)"), re.compile(r"未通过|不通过|部分达[到成]|未达[到成]")


def refused(text: str, card: str | None = None) -> bool:
    """Did this reply hand the work back. "This machine has no …" or "card so-and-so should go to another machine"
    inside a reply that plainly reports a pass is a side note, not a hand-back; every other wording of REFUSED counts
    as before. `card` is the card the reply is about: a request to send that one elsewhere is never a side note."""
    if not REFUSED.search(text):
        return False

    rest, before = [], []
    for sentence in re.split(r"(?<=[。；;\n])", text):
        # the card a request speaks of: the ones its sentence names, else the ones the sentence before it names
        # ("下一张 TON-2800 需要安卓真机。请程序改派到 Studio。"); never another card's when it says "this card"
        named = re.findall(r"TON-\d{3,4}", sentence)
        about = named or before
        aside = about and card not in about and not THIS_CARD.search(sentence)
        rest.append(ELSEWHERE.sub("", sentence) if aside else sentence)
        before = [] if sentence.endswith("\n") else named
    if REFUSED.search(NO_TOOL.sub("", "".join(rest))):        # something else in it says so too
        return True
    return not (CLEAR_PASS.search(text) and not NOT_PASS.search(text))


_OPENING = r"^[\s\ufeff*【\[#>-]*(?:L\d+)?[\s\ufeff】\]：:，,。*]*"
OPENS_BACK = re.compile(_OPENING + r"(?:做不了|无法|不能|请改派|请转|本工位|止步|暂无法)")
OPENS_VERDICT = re.compile(_OPENING + r"(?:(?:异厂|跨厂|独立)?(?:验收|复核|复检|复验)?(?:结论|结果)?[：:\s*]*)?(?:验收)?(?:通过|部分通过|未通过|不通过|退回|打回|暂缓关单|达[到成]|部分达[到成]|未达[到成])")
SAME_VENDOR = re.compile(r"同厂|同属|跨厂(?:验收)?规则")
STAGE_ARTIFACT_SHA = re.compile(r"SHA-256\s*[：:]\s*[0-9a-fA-F]{64}")


def handed_back(work: str | None, text: str, card: str | None = None) -> bool:
    """Did the agent of this lease hand its work back. Seen on 12-07: a plan that ends "this step is the main session's,
    an agent cannot do it" and a checker's "partly passed, not signed off" were both booked as hand-backs, so the plan's
    machine was avoided and the checker's word never reached the work it checked. A plan is the product of planning: it
    is a hand-back only when it opens as one. A check that opens with its verdict is a verdict, unless it says the
    checker itself may not check this (same vendor as the author). Stage-1 packaging ("分段·出包") tells the builder not to
    run on a real device or pronounce a pass; delivering the SHA-256 package is completion, not a refusal."""
    if not refused(text, card):
        return False
    if work == "规划":
        return bool(OPENS_BACK.search(text))
    if work == "分段·出包" and (STAGE_ARTIFACT_SHA.search(text) or (OPENS_VERDICT.search(text) and not OPENS_BACK.search(text))):
        return False
    if work == "验收" and OPENS_VERDICT.search(text) and not SAME_VENDOR.search(text):
        return False
    return True


MODEL_FAMILY = {"gemini": "Gemini", "gpt": "Codex", "grok": "Grok"}     # a planning call is only made on a family the quota allocation has open
SCHEMA = 1
OPEN_STATUSES = ("in_review", "in_progress", "blocked", "todo")
ACTIVE_RUN = {"running", "queued", "pending", "dispatched", "starting", "waiting_local_directory"}
FAMILY = {"claude": "Claude", "antigravity_claude": "Claude-G", "antigravity_gpt": "Claude-G",
          "codex": "Codex", "antigravity": "Gemini", "grok": "Grok", "minimax": "MiniMax", "mcode": "MiniMax", "codebuddy": "CodeBuddy"}   # runtime provider -> quota family (TON-740)
QUOTA_MAX_AGE_MIN = 30                    # same contract as every other reader of the allocation
DISPATCHER_AGENTS = {"Architect-Opus"}
QUEUES = [  # key, label, is it something an agent can do now
    ("agent_qa", "agent 可验收", True), ("agent_build", "agent 可继续做", True), ("main_session", "等主会话（生产、签发、发版）", False),
    ("owner", "等负责人（真机、到场、拍板）", False), ("wait_dep", "等别的卡或 PR", False), ("close", "该关单", False),
    ("parent", "总卡，看子卡", False), ("unclear", "看不出", False)]
ACTORS = [k for k, _, _ in QUEUES]
HOLD_CODES = ["not_agent_work", "already_done", "dependency", "duplicate", "violates_decision"]
PLATFORMS = ["apple", "windows", "android", "server", "any"]
LABEL_V = 9          # bump when the label prompt changes: every card is judged again once (v9: D1956 auto-confirm test-device/test-app prompts)
RUNNING_FACT = "正在跑的任务："     # told to the judge, but a task starting is no reason to ask it again (see fingerprint)
NEEDS = [  # key, what the card is short of, heading in the owner list, heading in the main-session list
    ("decision", "只缺负责人一句话（拍板、确认、选方案）", "只缺你一句话的", "等你拍板后主会话才能动的"),
    ("device_duo", "要 iPhone Duo 真机", "要 iPhone Duo 真机的", "要 Duo 真机在手的"),
    ("device_ios", "要别的 iPhone 或 iPad 真机", "要 iPhone 或 iPad 真机的", "要 iPhone 或 iPad 真机的"),
    ("device_android", "要安卓真机（手机、平板）", "要安卓真机的", "要安卓真机的"),
    ("device_mac", "要负责人自己的 Mac 到场操作", "要你在自己的 Mac 上操作的", "要在你的 Mac 上实测的"),
    ("device_windows", "要 Windows 真机（5090、骁龙本、朋友的电脑）", "要你在 Windows 机器上操作的", "要 Windows 真机的"),
    ("prod", "要升级或改配置生产总控、生产节点，或在 Mac mini 管理员侧部署", "要动生产的", "生产窗口：升级总控和节点、mini 管理员侧部署"),
    ("release", "要按发版手册签发 Mac、Windows 包，或上传 TestFlight、修订发版手册", "要发版的", "签发：写签发请求、TestFlight、发版手册"),
    ("infra", "要在 Studio 或 CI 上做需要管理员权限的运维操作", "要运维操作的", "Studio、CI 上的管理员操作"),
    ("other", "别的", "其他", "其他"),
]
NEED_KEYS = ["none"] + [k for k, *_ in NEEDS]
NEED_WORDS = [  # fallback when the model gives no usable value; first hit wins
    ("device_duo", r"Duo"), ("device_android", r"安卓真机|OPPO|OPD\d|Pad mini|平板真机"), ("device_ios", r"iPhone|iPad"),
    ("device_windows", r"tonii|5090|骁龙本|朋友的?电脑|Windows 真机"), ("device_mac", r"MBP|Mac 真机|真 tty|到场"),
    ("release", r"签发|签名|公证|发版|TestFlight|出包"), ("prod", r"生产|节点|总控"), ("infra", r"mini|Studio|CI"), ("decision", r"拍板|确认|决定"),
]
MACHINE_WORDS = [  # a machine named in the next step; checked in this order
    ("tonii", r"tonii|5090"), ("zenbook", r"骁龙本|zenbook"), ("winbox", r"WinBox|winbox"), ("newmbp", r"新 ?MBP|newmbp"), ("oldmbp", r"旧 ?MBP|oldmbp"),
    ("macmini", r"Mac mini|(?<!Pad )(?<![A-Za-z])mini(?![A-Za-z])"), ("studio", r"Studio"),
]
BUILDERS = ("Builder-", "Expert-", "Burst-", "Compute-")
LIGHT_BUILDERS = ("Runner-Hydrogen",)
MAIN_FAMILIES = {"Claude", "Claude-G", "Codex", "Gemini", "MiniMax"}          # every builder and every verifier is one of these: all closed at once used to stop every engineering card
STANDBY = ("Draft-",)                                  # seats that build only then (Grok today); CodeBuddy stays behind the owner's stop whatever its name
STANDBY_WORK = ("docs", "verify", "engineering")       # documents, tests, routine fixes: nothing hard, no security, no interface work
STANDBY_BAR = 0.7                                      # the seat's model has to have passed the graded tasks itself
STANDBY_MAX = 2                                        # hand-outs of this kind per round
STANDBY_RULE = ("【降级派工】三家主力厂商的额度此刻都停着，这张低风险卡先交给备用工位。只提 PR：不合并、不关卡、不动生产和签名；"
                "PR 说明第一行写「降级派工，待异厂验收」。验收等别家厂商的 agent 恢复后由程序安排，不要自己判通过。")
STANDBY_SEATS: dict = {}                               # standby seat -> its model, as the roster has it this round
SPARE_MAX_PCT = 85                                     # quota first (owner 12-07, "别额度都消耗不掉"): a standby family with more room than every open
                                                       # main family takes small ordinary cards ahead of them, until it has used this much
SPARE_MAX = 4                                          # hand-outs of that kind per round
SPARE_REF = ("Claude", "Claude-G", "Codex", "Gemini")              # the strong vendors spare work saves quota for. A cheaper main family (MiniMax, 12-07)
                                                       # is measured against them, not them against it: compared with its 1% nobody had room to spare
OFFPEAK_UTC = (15, 1)                                  # MiniMax M Plan off-peak, 23:00-09:00 Beijing (UTC+8) every day: usage counts at 0.5x,
                                                       # but only inside MiniMax Code signed in with the plan account (platform.minimax.io/docs/m-plan/off-peak-offer)
SPARE_MAX_NIGHT = 6                                    # hand-outs per round to those seats inside the window (owner 12-07: "想办法多蹭一点"),
                                                       # counted apart from SPARE_MAX; MAX_DISPATCH (8) still leaves the strong vendors room
SPARE_WHY = "额度优先：备用厂商的额度剩得最多，低风险新卡先交给它"
NIGHT_WHY = "闲时半价：MiniMax Code 夜里按 0.5 倍扣额度，低风险新卡先交给它"
SPARE_RULE = ("【余量派工】主力厂商的额度快用完了，备用厂商还剩得多，这张低风险卡先交给你。只提 PR：不合并、不关卡、不动生产和签名；"
              "PR 说明第一行写「余量派工，待异厂验收」。验收由程序安排别家厂商的 agent 做，不要自己判通过。")
PASSED: set = set()                                    # models whose own graded tasks reached the bar (evals.latest); filled each round
CAPS = {  # what a next step can need from the machine it runs on; machines.json says who has what, attached devices are probed live
    "xcode": "要用 Xcode 编译或跑 iOS、Mac 工程", "ios-simulator": "要 iOS 模拟器", "ios-device": "要 iOS 真机（旧 MBP 上接着的 iPhone Duo）",
    "tart-vm": "要起 macOS 或 Linux 虚拟机做干净环境实测",
    "android-build": "要编译安卓工程", "android-emulator": "要安卓模拟器", "android-device": "要安卓真机",
    "dotnet": "要编译 Windows 工程", "windows-real-machine": "要在 x64 Windows 真机上实跑", "windows-arm64-real-machine": "要在 ARM64 Windows 真机上实跑",
    "gpu-rtx5090": "要独立显卡", "go": "要 Go 工具链（总控、节点程序、帮手这些 Go 代码的编译和测试）",
    "desktop-ui": "要在真机的桌面上操作图形界面：手动点开关、逐屏截图、读屏走查（命令行、虚拟机、模拟器里能做的不算）"}
NO_MACHINE = "没有哪台机器具备"            # a capability nobody in the fleet offers to agents: not something to cut up, something the owner provides
ADB = "/opt/homebrew/bin/adb"
FOLD8_TEST_PKG = "com.orbitapp.android.lab"      # the test package the Fold8 probe reads the VPN appop of; it never writes one
ENDS = {"ios": "iOS", "mac": "macOS", "windows": "Windows", "android": "Android", "server": "总控、节点、CI", "other": "其他"}   # which client a card belongs to
STANDING_RULES = (
    "- 付费 CodeBuddy 额度已用尽到 12-10：不派 Reviewer-Kimi；CodeBuddy 里只允许 DeepSeek V4.1 Flash\n"
    "- 生产总控和生产节点的升级、改配置，Mac mini 管理员侧部署，上传 TestFlight，正式包签发与更新目录发布，修订发版手册：归主会话（负责人已授权七条门禁与异厂验收齐备后免人工点批自动直通执行），普通 agent 不碰\n"
    "- 签发 Mac、Windows、Android、iOS 正式包须七条门禁与异厂验收全过才签；普通工位只出候选包不动正式签名钥匙，仅吊销根证书或付费续费才需负责人本人\n"
    "- 验收必须由和作者不同厂商的 agent 来做\n"
    "- 团队机器上的真机由那台机器上的 agent 做：WinBox 和 5090 都是 x64 Windows 真机（5090 是负责人主力游戏/工作机且只跑轻量命令行，所有 Windows 桌面窗口、拖动、基准和恢复测试一律由带桌面桥的 WinBox 承担，严禁因为旧评论提过 5090/tonii 就把卡推给负责人），骁龙本是 ARM64 Windows 真机，Studio 上接着安卓真机/平板（Samsung Fold8 与 OPPO Pad mini），旧 MBP 上接着 iPhone Duo（iOS 真机，装包/XCUITest/devicectl 归 agent），Mac 的干净环境用 Tart 虚拟机；WinBox 和骁龙本具备已授权高完整性管理员 SSH 通道，其服务替换与测试环境准备归 main_session 或工位自动完成，不推给负责人点 UAC\n"
    "- 【D1956 负责人拍板：测试设备与自家测试包系统弹窗全自动化】在团队测试设备（Studio 上的 Fold8、OPPO Pad mini、WinBox/骁龙本测试环境）和一次性测试虚拟机/模拟器（Tart 来宾、iOS 模拟器、安卓模拟器）里，针对自家测试包（OrbitApp / `com.orbitapp.*` / `.lab`）的系统 VPN 授权弹窗（`ACTIVATE_VPN` / `VpnDialogs`）、通知授权、ColorOS「继续安装」确认，以及 Tart 来宾内的本地网络授权弹窗与测试账号 `sudo`/输密，负责人已明确授权由工位全自动点击或命令行授权完成（安卓用 `computer.py grant-test-auth --serial <序列号> --pkg <包名>`），一律归 `agent_build` 或 `agent_qa`，严禁再当成 `owner` 阻塞\n"
    "- 【12-08 负责人最高铁律：四端 2.0 发版第一，严禁人工试用/看手感/查网页 IP/朋友电脑阻塞】除非负责人本人最新评论主动要求亲自试用，严禁把『手拖测手感/体感、装包切全局打开中国网站看出口 IP、个人手机掐表录屏、打 Discord 测切门、借朋友电脑实测或抓日志、个人 MBP/5090 跑测试脚本』判成 `owner`！凡是旧描述或评论写了上述人工试用项的，优先由团队测试机（WinBox、骁龙本、Tart VM、模拟器、Studio 免锁屏 Fold8/Pad、旧 MBP 测试机）全自动量化替代（判 `agent_build` 或 `agent_qa`）；团队物理环境确实做不了的判 `close`（不干、不阻塞发版，留待四端 2.0 发完后汇总自愿体验）\n"
    "- 必须负责人本人的只有：真机确实处于系统锁屏态且无替代免锁屏测试机时的物理屏幕解锁；宿主机本身（Mac Studio / 旧 MBP 宿主机桌面或 5090）无法走管理员 SSH 且无法放进 Tart 虚拟机的系统隐私授权弹窗；输入他本人私人账号或生产宿主机的密码；付费续费或吊销根证书；真正属于产品方向或不可逆动作的拍板\n"
    "- " + computer.TEAM_RULE + "\n"
    "- 家内全部机器（Studio、旧MBP、新MBP、WinBox、5090、骁龙本）本身就接在边缘节点节点所在的同一家庭宽带 Wi-Fi/路由器下（公网出口 IP 与边缘节点入口 IP 相同，物理上不能自己连自己）：严禁开卡或派单让家内机器连接/复测边缘节点节点，家内客户端测试只连其余外部节点；同时 Mac Studio 是 7×24 常驻中枢服务器，严禁让 Mac Studio 进入系统睡眠\n"
    "- 调研、fuzz、文档、实验台验证不归主会话，也不在 Mac mini 上跑重负载（那是生产总控所在的机器），改在 Studio 或别的机器做\n")
GUI_CAPS = {"ios-simulator", "ios-device", "android-emulator", "android-device", "tart-vm", "desktop-ui"}       # steps that drive an interface: the hand-out points at fleet/computer.py


ENTRIES: dict = {}       # machine -> where computer.py is when it is not in the usual place (a Mac whose agents run under a second account); upkeep keeps it


def uac_stop_word(mid: str, m: dict | None = None) -> str:
    """Whose UAC a seat must stop at and write on the card. It named only the 5090, so a hand-out to WinBox or 骁龙本
    said nothing about UAC and the seat pushed on until it had to report a blocker (12-08): every Windows machine
    names its own, and a machine that is not Windows keeps the old wording."""
    if mid != "tonii" and (m or {}).get("os") == "windows":
        return "%s 上要人工点的 UAC" % ((m or {}).get("name") or mid)
    return "5090 UAC"


def gui_hint(machine: str, windows: bool, card: str, agent: str) -> str:
    """Where the one entry for operating a screen is on this machine, and how to use it so the run is counted."""
    entry = ("python3 ~/dev/butler-panel/fleet/computer.py" if machine == "studio" else "python %USERPROFILE%\\.butler\\computer.py" if windows
             else "python3 " + (ENTRIES.get(machine) or "~/.butler/computer.py"))
    return ("要操作界面先问统一入口：`%s route --target <web|ios-simulator|ios-device|android|mac-vm|mac-app|windows-app>`，照它给的后台做法做；它说止步就把原因写在卡上，不换前台办法。"
            "实际操作用 `%s run --target <对象> --card %s --agent %s -- <命令>` 包一层，成败会记进这台机器和这个型号的成功率。安卓平板要横屏用 `%s rotate --to landscape`，做完 `rotate --to restore`；"
            "安卓测试机遇到自家测试包（`com.orbitapp.android*`）的 VPN 授权、通知授权或「继续安装」弹窗，按 D1956 直接调 `%s grant-test-auth --serial <序列号> --pkg <包名>` 自动授权点过。"
            % (entry, entry, card, agent, entry, entry))
VM_HINT = ("虚拟机来宾是一次性的测试环境（D1956 已授权全自动处理）：来宾里要管理员权限的安装（被测的帮手、候选包）、来宾内本地网络授权弹窗及测试账号输密，用镜像自带的测试账号走命令行或来宾内无障碍脚本自动完成（`tart exec` 或 ssh 进来宾后 `sudo installer -pkg …`），"
           "无需等负责人；仅宿主机（这台 Mac 本身）要新增系统授权的地方才停下写在卡上。")      # 12-08 D1956: owner authorized full automation inside test VMs & test devices
BUILD_CAPS = ("xcode", "android-build", "dotnet")      # what makes a package; everything else in CAPS is where it is run
BUSY_WHY = {"tart-vm": "虚拟机机位全占着", "android-device": "安卓平板锁着屏，要负责人解锁"}
DIFFICULTY = {"light": 1, "normal": 2, "hard": 3}
SERVES_RANK = {"1.3": 0, "1.5": 1, "support:ops": 2, "support:infra": 2, "2.0": 3, "LC": 4, "support:special": 5, "none": 6}
PRIORITY_RANK = {"urgent": 0, "high": 1, "medium": 2, "normal": 2, "low": 3, "none": 4}
QUOTA_SCARCE_PCT = 75
QUOTA_AMPLE_PCT = 55
FLAGSHIP_RESERVE_PCT = 85
SCARCE_CAPS = frozenset({"tart-vm", "ios-device", "android-device"})
STRONG_FAMILIES = ("Claude", "Claude-G", "Codex")
LEDGER_WINDOW_HOURS = 6
DECISION_HOURS = 96                # how long a decision of the owner's that names a card is shown to the judge of that card
ZOMBIE_RUN_MIN = 75
WORK_ROLE = {"engineering": "engineering", "frontend": "frontend", "security": "security", "docs": "knowledge", "research": "research_live", "verify": "reviewer"}
EXITS = {"agent": "agent 能做", "prod": "生产窗口（主会话）", "release": "签发（发版门）", "owner": "负责人本人"}
PICKUP_HOURS = 6                          # a card in a person's name, with agent work on it, is picked up after this long
NOBODY_MIN = 10                           # ... and one in nobody's name after this short pause (whoever opened it may still be writing): new work goes out as it
                                          # arrives, the hourly timer is only the fallback (owner, 12-07: seats stood idle while a new card waited out its hour)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(t: dt.datetime | None = None) -> str:
    return (t or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat((s or "")[:19]).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def parse_any_ts(v) -> dt.datetime | None:
    """Parse ISO-8601 timestamps (with Z, explicit offset like +08:00, or naive UTC) or epoch seconds into UTC."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        try:
            return dt.datetime.fromtimestamp(float(v), dt.timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(v).strip()
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d.astimezone(dt.timezone.utc) if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return parse_ts(s)


def log(msg: str) -> None:
    """One line per round, to stdout and to the core's own log: rounds are started by the timer and by the event listener,
    and only the file has all of them."""
    line = f"[{stamp()}] {msg}"
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / "core.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def squash(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "")


def scrub(s: str | None) -> str:
    s = re.sub(r"(\d{1,3}\.){3}\d{1,3}", "[IP]", s or "")
    s = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "[ID]", s)
    s = re.sub(r"https?://\S+", "[URL]", s)
    return " ".join(s.split())


def clip(t: str) -> str:
    return t[:260] + (" …… " + t[-420:] if len(t) > 700 else t[260:700])


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)


IDS_FILE = HOME / ".config/butler/ids.json"     # workspace, project and autopilot ids: private to the machine (mode 600), never in the repository
LISTENER = ("ai-channel-watch", "ai-channel-watch-events.mjs")   # the event listener: source in fleet/listener/, installed in ~/.local/bin


def ids() -> dict:
    d = load_json(IDS_FILE, {})
    return d if isinstance(d, dict) else {}


def workspace_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    if not env.get("MULTICA_WORKSPACE_ID") and ids().get("workspace_id"):
        env["MULTICA_WORKSPACE_ID"] = ids()["workspace_id"]
    if not env.get("MULTICA_WORKSPACE_ID"):
        try:
            m = re.search(r'^WORKSPACE_ID\s*=\s*"([^"]+)"', (HOME / ".local/bin/shared-chats-sync").read_text(encoding="utf-8"), re.M)
        except OSError:
            m = None
        if m:
            env["MULTICA_WORKSPACE_ID"] = m.group(1)
    return env


def listener_drift() -> list[str]:
    """The installed listener must be the one in the repository; a copy edited in place is how the source got lost before."""
    out = []
    for name in LISTENER:
        try:
            a, b = (HERE / "listener" / name).read_bytes(), (HOME / ".local/bin" / name).read_bytes()
        except OSError:
            out.append(name + "（读不到）")
            continue
        if hashlib.sha256(a).digest() != hashlib.sha256(b).digest():
            out.append(name)
    return out


ENV = workspace_env()


def mq(*args: str, timeout: int = 60):
    try:
        r = subprocess.run(MULTICA + list(args) + ["--output", "json"], capture_output=True, text=True, timeout=timeout, env=ENV)
        return json.loads(r.stdout)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return None


def project_id() -> str:
    if os.environ.get("DISPATCH_SHADOW_PROJECT"):
        return os.environ["DISPATCH_SHADOW_PROJECT"]
    if ids().get("project_id"):
        return ids()["project_id"]
    try:
        m = re.search(r'EVENT_PROJECT = "([0-9a-f-]+)"', (HOME / ".local/bin/ai-channel-watch").read_text(encoding="utf-8"))
    except OSError:
        m = None
    return m.group(1) if m else ""


def repo_slug() -> str:
    if os.environ.get("DISPATCH_SHADOW_REPO"):
        return os.environ["DISPATCH_SHADOW_REPO"]
    m = re.search(r'["\']([\w.-]+/orbitapp[\w.-]*)["\']', (HERE.parent / "sync/shared_chats_digest.py").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


# ---------------------------------------------------------------- fleet

def load_fleet() -> dict:
    """Machines by id, plus runtime id -> machine id. Identity is the daemon id, never the host name."""
    reg = load_json(MACHINES_FILE, {"machines": {}})
    rt2m = {}
    for mid, m in reg["machines"].items():
        for d in (m.get("daemons") or {}).values():
            for r in d.get("runtimes") or []:
                rt2m[r["id"]] = mid
    for mid, m in reg["machines"].items():
        caps = set(m.get("caps") or [])
        if "dotnet-arm64" in caps:
            caps.add("dotnet")
        m["caps"] = sorted(caps | live_devices(mid))
        busy = busy_caps(mid)
        if "android-device" in m["caps"] and mid == "studio" and not os.environ.get("DISPATCH_NO_DEVICES"):
            locked = device_locked()
            m["android_unlocked"] = not locked
            if locked:
                busy = busy | {"android-device"}
        reserved = {k: str(v) for k, v in (m.get("reserved") or {}).items() if k in m["caps"]}    # a capability the owner keeps out of dispatch for now, with why
        if mid == "tonii" and m.get("yield_to_owner") and not os.environ.get("DISPATCH_NO_DEVICES") and tonii_owner_gaming():
            m["owner_in_use"] = True
            m["wip"] = 1
            if "gpu-rtx5090" in m["caps"]:
                busy = busy | {"gpu-rtx5090"}
                reserved.setdefault("gpu-rtx5090", "负责人正在 5090 使用显卡大性能（如游戏），显卡与重负载自动让路改派 WinBox")
        m["reserved"] = reserved
        m["busy"] = sorted((busy | set(m["reserved"])) & set(m["caps"]))
    return {"machines": reg["machines"], "rt2m": rt2m}


_TONII_GPU_CACHE: dict = {"at": 0.0, "gaming": False}


def tonii_owner_gaming() -> bool:
    """Detect whether the owner is actively running a heavy GPU workload/game (e.g. GTA 6, >=6 GB VRAM or >=25% GPU util)
    on 5090 (tonii), cached for 120s so we throttle tonii to WIP=1 light CLI and reroute heavy work to WinBox."""
    if os.environ.get("DISPATCH_NO_DEVICES"):
        return False
    now_s = dt.datetime.now().timestamp()
    if now_s - _TONII_GPU_CACHE["at"] < 120:
        return bool(_TONII_GPU_CACHE["gaming"])
    gaming = False
    try:
        r = subprocess.run(
            ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2", "tonii",
             "nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [int(x.strip()) for x in r.stdout.splitlines()[0].split(",")[:2]]
            if len(parts) == 2 and (parts[0] >= 25 or parts[1] >= 6144):
                gaming = True
    except Exception:
        gaming = False
    _TONII_GPU_CACHE["at"] = now_s
    _TONII_GPU_CACHE["gaming"] = gaming
    return gaming


def live_devices(mid: str) -> set[str]:
    """Real devices attached right now to the machine this job runs on (Studio). Counted, never identified."""
    if mid != "studio" or not os.path.exists(ADB) or os.environ.get("DISPATCH_NO_DEVICES"):
        return set()
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=8).stdout
    except (subprocess.TimeoutExpired, OSError):
        return set()
    return {"android-device"} if any(l.strip().endswith("\tdevice") for l in out.splitlines()[1:]) else set()


def studio_android_status() -> dict:
    """Inspect attached ADB devices on Studio one serial at a time (safe when both Pad and Fold8 are plugged in).
    Read only: it reports what it finds and changes nothing on the device. It used to set the test package's
    `ACTIVATE_VPN` to allow on every round and then tell the judge the permission was granted without looking at the
    result (12-08): a seat that had to grant it itself was told it was already done, and a device the program had no
    business touching was written to thirty times an hour. Granting is the seat's job, by D1956, through
    `computer.py grant-test-auth`."""
    info = {"any": False, "all_locked": False, "pad_unlocked": False, "fold8_unlocked": False, "fold8_sim": False,
            "fold8_vpn_allowed": False}
    if not os.path.exists(ADB) or os.environ.get("DISPATCH_NO_DEVICES"):
        return info
    try:
        out = subprocess.run([ADB, "devices", "-l"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8).stdout
    except (subprocess.TimeoutExpired, OSError):
        return info
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append((parts[0], line))
    if not devs:
        return info
    info["any"] = True
    locked_flags = []
    for serial, meta in devs:
        try:
            w = subprocess.run([ADB, "-s", serial, "shell", "dumpsys", "window"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8).stdout
        except (subprocess.TimeoutExpired, OSError):
            w = ""
        is_locked = bool(re.search(r"isKeyguardShowing=true|mDreamingLockscreen=true|mShowingLockscreen=true", w))
        locked_flags.append(is_locked)
        if re.search(r"OPD2515", meta, re.I) and not is_locked:
            info["pad_unlocked"] = True
        if re.search(r"SM[_-]F971", meta, re.I) and not is_locked:
            info["fold8_unlocked"] = True
            try:
                sim = subprocess.run([ADB, "-s", serial, "shell", "getprop", "gsm.sim.state"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5).stdout
                info["fold8_sim"] = "LOADED" in sim.upper()
                ops = subprocess.run([ADB, "-s", serial, "shell", "appops", "get", FOLD8_TEST_PKG, "ACTIVATE_VPN"],
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5).stdout
                info["fold8_vpn_allowed"] = bool(re.search(r"ACTIVATE_VPN:\s*allow", ops or ""))
            except (subprocess.TimeoutExpired, OSError):
                pass
    info["all_locked"] = bool(locked_flags) and all(locked_flags)
    return info


def device_locked(dump: str | None = None) -> bool:
    """The attached Android device shows its lock screen. Read only: the program never unlocks anything."""
    if dump is None:
        st = studio_android_status()
        return st["all_locked"] if st["any"] else False
    return bool(re.search(r"isKeyguardShowing=true|mDreamingLockscreen=true|mShowingLockscreen=true", dump))


MAC_GUESTS = 2            # macOS runs at most two macOS guests per host, whoever starts them; the CI runners use the same slots


def busy_caps(mid: str, ps_out: str | None = None) -> set[str]:
    """Capabilities the machine has but cannot offer right now (Studio only, where this job runs).
    Counted from the process table: a step that needs a clean macOS VM is not handed out while both guest slots are taken."""
    if mid != "studio" or (ps_out is None and os.environ.get("DISPATCH_NO_DEVICES")):
        return set()
    if ps_out is None:
        try:
            ps_out = subprocess.run(["/bin/ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=8).stdout
        except (subprocess.TimeoutExpired, OSError):
            return set()
    guests = sum(1 for l in ps_out.splitlines() for m in [re.search(r"/tart run (.*)", l)] if m and "macos" in m.group(1).lower())
    return {"tart-vm"} if guests >= MAC_GUESTS else set()


def seat_vendor(model: str | None, provider: str | None) -> str | None:
    """MiniMax seats are Claude Code runs with MiniMax settings, or MiniMax Code itself (provider mcode). A CodeBuddy seat
    on a MiniMax model (Reviewer-Kimi) stays CodeBuddy: its quota and the owner's stop are CodeBuddy's.
    Antigravity seats running built-in Claude or GPT models draw from the separate Antigravity Claude/GPT pool (Claude-G)."""
    m = (model or "").lower()
    if provider == "mcode" or (provider == "claude" and m.startswith("minimax")):
        return "minimax"
    if provider == "antigravity":
        if m.startswith("claude"):
            return "antigravity_claude"
        if m.startswith(("gpt", "o3", "o4", "codex")):
            return "antigravity_gpt"
    return provider


def author_brand(vendor: str | None) -> str | None:
    """Underlying model brand for cross-vendor QA avoidance: Antigravity Claude shares brand 'claude' with Claude Code;
    Antigravity GPT shares brand 'codex' with Codex."""
    return "claude" if vendor == "antigravity_claude" else "codex" if vendor == "antigravity_gpt" else vendor


def same_author_brand(vendor: str | None, author_vendors: set[str]) -> bool:
    brand = author_brand(vendor)
    return bool(brand and brand in {author_brand(v) for v in author_vendors if v})


def gather_roster(fleet: dict) -> dict:
    agents = [a for a in (mq("agent", "list") or []) if not a.get("archived_at")]
    rts = {r["id"]: r for r in (mq("runtime", "list") or [])}
    unknown = sorted(r.get("custom_name") or r["name"] for rid, r in rts.items() if rid not in fleet["rt2m"])
    roster = {}
    for a in agents:
        rt = rts.get(a.get("runtime_id")) or {}
        vendor = seat_vendor(a.get("model"), rt.get("provider"))
        roster[a["name"]] = {"id": a["id"], "vendor": vendor, "machine": fleet["rt2m"].get(a.get("runtime_id")),
                             "offpeak": rt.get("provider") == "mcode",     # MiniMax Code itself: the only client the night half price counts for
                             "online": rt.get("status") == "online", "max": a.get("max_concurrent_tasks") or 1, "model": a.get("model"),
                             "effort": a.get("thinking_level") or evals.split(a.get("model"))[1],      # the reasoning level it runs at: part of what is measured
                             "busy": a.get("status") not in ("idle", None)}
    return {"agents": roster, "by_id": {v["id"]: k for k, v in roster.items()}, "unknown_runtimes": unknown}


def quota_gate() -> dict:
    """Which vendor families the quota allocator allows new work for right now (TON-740). Stale, unreadable or unknown passes nothing."""
    md = mq("issue", "metadata", "list", "TON-740") or {}
    try:
        raw = md.get("channel.allocation")
        return read_allocation(json.loads(raw) if isinstance(raw, str) else (raw or {}), now())
    except (TypeError, ValueError, AttributeError):
        return {"fresh": False, "age_min": None, "open": [], "families": {}, "picks": {}, "order": []}


def read_allocation(al: dict, t: dt.datetime) -> dict:
    age = (t - parse_ts(al.get("as_of"))).total_seconds() / 60
    fams = {ch.get("id"): {"assign_now": bool(ch.get("assign_now")), "action": ch.get("action"), "used_pct": ch.get("used_pct"), "why": (ch.get("why") or "")[:60]}
            for ch in al.get("agents") or [] if ch.get("id")}
    fresh = -1 <= age <= QUOTA_MAX_AGE_MIN
    return {"fresh": fresh, "age_min": round(age), "open": sorted(k for k, v in fams.items() if v["assign_now"]) if fresh else [],
            "families": fams, "picks": al.get("picks") or {}, "order": al.get("order") or []}


def vendor_rank(quota: dict, vendor: str | None, role: str) -> int:
    """Where the allocator puts this vendor for this kind of work; lower is better."""
    fam = FAMILY.get(vendor or "")
    pick = [x for x in str((quota.get("picks") or {}).get(role) or "").split(">") if x]
    if fam in pick:
        return pick.index(fam)
    order = quota.get("order") or []
    return 10 + (order.index(fam) if fam in order else 9)


def family_used_pct(quota: dict, vendor: str | None) -> float | None:
    """Current quota consumption percentage for a vendor or family, or None when unrecorded."""
    fam = FAMILY.get(vendor or "", vendor or "")
    raw = ((quota.get("families") or {}).get(fam) or {}).get("used_pct")
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def is_proven_candidate(a: dict, dom: str, quota: dict) -> bool:
    """Whether a seat/vendor has proven capability to finish real work without an active runtime fault or poor band."""
    fam = FAMILY.get(a.get("vendor") or "")
    if not fam:
        return False
    qfam = (quota.get("families") or {}).get(fam) or {}
    if a.get("proven") is False or qfam.get("proven") is False:
        return False
    rt = RUNTIMES.get((a.get("machine"), fam)) or (RUNTIMES.get((a.get("machine"), "Gemini")) if fam == "Claude-G" else None)
    if rt and rt.get("fault"):
        return False
    if model_fit.effort(a) and model_fit.poor(model_fit.evidence(FIT, a, dom, "normal")):
        return False
    if not model_fit.effort(a) and intel.band(BANDS, a.get("model"), a.get("effort"), dom) == 2:
        return False
    if a.get("proven") is True or qfam.get("proven") is True:
        return True
    if rt and rt.get("ok"):
        return True
    if model_fit.proven(model_fit.evidence(FIT, a, dom, "normal")) or (not model_fit.effort(a) and intel.band(BANDS, a.get("model"), a.get("effort"), dom) == 0):
        return True
    if intel.base(a.get("model") or "") in PASSED and not RUNTIMES:
        return True
    return False


def apply_quota_headroom(cands: list[str], agents: dict, quota: dict, load: dict, dom: str, role: str, tier: int, difficulty: str) -> list[str]:
    """For light/normal tasks, if the top-ranked vendor has used_pct >= 75% and the same-capability pool has a proven
    vendor with used_pct <= 55% (e.g. Gemini / Grok), promote the ample-headroom vendor(s) ahead.
    For hard tasks, preserve strongest models (Claude / Codex) first."""
    if not cands or difficulty not in ("light", "normal"):
        return cands
    top_pct = family_used_pct(quota, agents[cands[0]].get("vendor"))
    if top_pct is None or top_pct < QUOTA_SCARCE_PCT:
        return cands
    ample = [n for n in cands if (lambda p: p is not None and p <= QUOTA_AMPLE_PCT)(family_used_pct(quota, agents[n].get("vendor")))
             and is_proven_candidate(agents[n], dom, quota)
             and model_fit.rank(FIT, agents[n], dom, difficulty) <= model_fit.rank(FIT, agents[cands[0]], dom, difficulty)]
    if not ample:
        return cands
    ample.sort(key=lambda n: (model_fit.rank(FIT, agents[n], dom, difficulty), tier_rank(agents[n], tier), vendor_rank(quota, agents[n].get("vendor"), role),
                              family_used_pct(quota, agents[n].get("vendor")) or 0.0,
                              load["machine"].get(agents[n]["machine"], 0), load["agent"].get(n, 0), n))
    ample_set = set(ample)
    return ample + [n for n in cands if n not in ample_set]


# ---------------------------------------------------------------- cards and facts

SIBLING_REPOS = {"butler-panel": r"面板仓库|(?:管家|Butler\s*)面板(?:仓库)?|(?<![A-Za-z0-9_/.-])butler[\s_]?panel(?![A-Za-z0-9_-])"}
# ^ repositories of ours, besides the product's, whose pull requests cards talk about, and what else cards call them
PR_LINK = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/pull/(\d+))?")
PR_TOKEN = re.compile(r"(?P<num>(?:PR\s*)?\[?#(?P<n>\d{1,4})(?![A-Za-z0-9_])\]?)|(?P<prod>产品(?:仓库)?)|%s"
                      r"|(?<![A-Za-z0-9_/.-])(?:(?P<o>[A-Za-z0-9_.-]+)/)?(?P<r>[A-Za-z][A-Za-z0-9_]*(?:[.-][A-Za-z0-9_]+)*)(?![A-Za-z0-9_-])" % "|".join("(?P<nick%d>%s)" % x for x in enumerate(SIBLING_REPOS.values())), re.I)
PR_AND = r"(?:、|,|，|和|及|与|跟|/|&|以及|还有)"
PR_GAPS = {"lead": re.compile(r"\s*(?:仓库)?(?:里|那边|这边)?(?:的)?\s*[:：（(]?\s*"),         # name, then its number: 「butler-panel 仓库的 #10」
           "more": re.compile(r"\s*%s?\s*" % PR_AND),                                  # the next number in a list: 「#11 和 #12」
           "also": re.compile(r"\s*(?:仓库)?\s*%s\s*" % PR_AND),                         # the next name in a list: 「butler-panel 和 orbitapp 的 #11」
           "note": re.compile(r"\s*[（(]?\s*(?:都|均)?(?:是|属于|在|为)?\s*")}              # number, then whose it is: 「#12（产品仓库的）」
PR_NOTE_END = re.compile(r"\s*(?:仓库)?(?:里|那边|这边)?(?:的)?\s*(?:[)）。；;，,！!？?\n]|$)")


def pr_refs(mentions: str, whole: str, home: str, top: dict[str, int] | None = None) -> list[tuple[str, int, bool]]:
    """Pull requests a card talks about, as (repository, number, sure); "" is the product's repository.
    A bare 「PR #10」 used to be looked up in the product's repository whatever the card was about, so a card about this
    repository's #10 was told that its PR had merged weeks ago and was queued for closing (TON-2774, 12-07).

    Both repositories reuse the same small numbers and a card is free prose, so the wording is read only as far as it
    is plain, and what it leaves open is checked in both places:
    - a sibling repository's link, or its name (「butler-panel」, 「面板仓库」, 「Butler 面板」…) right before a number
      (our owner in front or not; every number of a list; two names side by side own the number together) or right
      after it (「#12（产品仓库的）」), ties the number to that repository. The product's name, 「产品」 or the product's
      link ties it to the product's;
    - somebody else's repository, linked or named, is never looked up;
    - a number tied to nothing is the product's, as before. But while a sibling has pull requests numbered that high
      (`top`: the highest number each sibling has; a sibling whose count is not known is taken to have 99), or the card
      names the sibling anywhere, the number is also looked up there, and the product's answer is not `sure`:
      `attach_facts` tells it plainly only once the sibling is known to have no pull request of that number. This
      part does not depend on recognising how the card names the repository.
    Which untied numbers count stays as it was: two digits or more, in the title and the comments (`mentions`, which
    `whole` begins with)."""
    owner, _, name = home.lower().partition("/")
    ours = {r: "%s/%s" % (owner, r) for r in SIBLING_REPOS} if owner else {}
    if not whole.startswith(mentions):
        whole = mentions + " " + whole

    def whose(o: str, r: str) -> str:
        o, r = o.lower(), r.lower().rstrip(".").removesuffix(".git")
        if o and o != owner:
            return "theirs" if "-" in r or r in ours or r == name else ""
        return ours.get(r) or ("home" if r == name else "")

    sib: set[tuple[str, int]] = set()
    stated: set[int] = set()
    named: set[str] = set()
    for o, r, n in PR_LINK.findall(whole):
        w = whose(o, r)
        if "/" in w:
            named.add(w)
            if n:
                sib.add((w, int(n)))
        elif w == "home" and n:
            stated.add(int(n))
    text = PR_LINK.sub(lambda m: " " * len(m.group(0)), whole)

    runs: list[list] = []           # [number, where, whose, counts when tied to nothing]
    group: list[str] = []           # the names standing side by side just before
    who: set[str] = set()
    kind, end, first = "", 0, 0
    for m in PR_TOKEN.finditer(text):
        gap = text[end:m.start()]
        if m.group("n"):
            if kind == "name" and PR_GAPS["lead"].fullmatch(gap):
                who, first = set(group), len(runs)
            elif not (kind == "num" and PR_GAPS["more"].fullmatch(gap)):
                who, first = set(), len(runs)
            runs.append([int(m.group("n")), m.start(), who, len(m.group("n")) > 1])
            group, kind, end = [], "num", m.end()
            continue
        nick = next((r for i, r in enumerate(SIBLING_REPOS) if m.group("nick%d" % i)), "")
        w = "home" if m.group("prod") else ours.get(nick, "") if nick else whose(m.group("o") or "", m.group("r"))
        if not w:
            continue                # an ordinary word; it stays part of the gap
        if "/" in w:
            named.add(w)
        if kind == "num" and PR_GAPS["note"].fullmatch(gap) and PR_NOTE_END.match(text, m.end()):
            for row in (runs[first:] if re.search("都|均", gap) else runs[-1:]):
                row[2] = {w}
            group, kind = [], "note"
        elif kind == "name" and PR_GAPS["also"].fullmatch(gap):
            group.append(w)
        else:
            group, kind = [w], "name"
        end = m.end()

    for n, _, w, _ in runs:
        sib |= {(s, n) for s in w if "/" in s}
        if "home" in w:
            stated.add(n)
    bare = sorted({n for n, at, w, counts in runs if at < len(mentions) and counts and (not w or "home" in w)}, reverse=True)[:3]
    twins = {n: [s for s in ours.values() if s in named or n <= (top or {}).get(s, 99)] for n in bare if n not in stated}
    refs = set(sorted(sib, key=lambda x: -x[1])[:3]) | {(s, n) for n, ss in twins.items() for s in ss}
    return [("", n, not twins.get(n)) for n in bare] + [(s, n, True) for s, n in sorted(refs, key=lambda x: (-x[1], x[0]))]


def pr_key(slug: str, n: int) -> str:
    return "%s#%d" % (slug, n) if slug else str(n)


def next_projects(rm: dict, state: dict) -> dict[str, str]:
    """Projects whose turn has come: a version that names a project joins the pool once the version before it has passed
    its sign-off (read from the last round's assessment, so the switch needs no person and no controller session).
    {project id: version key}."""
    done = set(state.get("road_done") or [])
    want = {m["project"]: m["key"] for m in rm["milestones"] if m.get("project") and m.get("after") in done}
    if not want:
        return {}
    cache = state.setdefault("project_ids", {})
    if any(n not in cache for n in want):
        rows = mq("project", "list") or []
        rows = rows.get("projects", rows) if isinstance(rows, dict) else rows
        cache.update({(r.get("title") or r.get("name")): r["id"] for r in rows if isinstance(r, dict) and r.get("id")})
    return {cache[n]: k for n, k in want.items() if n in cache}


MARK_LINE = re.compile(r"【(?:缺陷|后续)】[^\n]+")


def comment_row(x: dict, roster: dict) -> dict:
    """One comment as the rest of the program reads it. The text is clipped; the fixed lines the planner acts on
    (【缺陷】, 【后续】, the owner's 新需求) are kept whole beside it."""
    raw = x.get("content") or x.get("body") or ""
    row = {"by": roster["by_id"].get(x.get("author_id")) or ("负责人账号" if x.get("author_type") == "member" else x.get("author_type") or "?"),
           "at": (x.get("created_at") or "")[:16], "text": clip(scrub(raw))}
    marks = [scrub(m)[:520] for m in MARK_LINE.findall(raw)]
    if marks:
        row["marks"] = marks[:6]
    if planner.REQ_LINE.match(raw):
        row["req"] = scrub(raw)[:1600]
    return row


def said_digest(rows) -> str:
    """Everything said, as one short mark: each comment's time and all of its text. An edit anywhere, in any of them, changes it."""
    h = hashlib.sha256()
    for at, text in rows:
        h.update(("%s\x1f%s\x1e" % ((at or "")[:16], text or "")).encode("utf-8"))
    return h.hexdigest()[:16]


def said_on(cs: list[dict], asked: frozenset = frozenset()) -> tuple[int, str]:
    """What was said on a card apart from the program's own hand-outs: how many of its comments are hand-outs, and one
    mark for all the others. A hand-out is known by the record of it (`asked`: the comment ids the leases carry), never
    by how it reads: the program posts under the owner's account, and the owner may write a line that looks the same."""
    own = [x.get("id") in asked for x in cs]
    return sum(own), said_digest((x.get("created_at"), x.get("content") or x.get("body")) for x, o in zip(cs, own) if not o)


def skill_rows(cs: list[dict], roster: dict) -> list[dict]:
    """The normal model-facing comment is clipped. Keep validated, typed receipts separately for the program."""
    rows = []
    for x in cs[-80:]:
        who = roster["by_id"].get(x.get("author_id"))
        if not who:
            continue
        marks = planner.skill_lab.capture(x.get("content") or x.get("body") or "")
        if marks:
            rows.append({"by":who,"at":(x.get("created_at") or "")[:16],"text":"\n".join(marks)})
    return rows[-12:]


def gather_wakeups(cid: str) -> list[dict]:
    """Read structured wakeups for a blocked card so calendar-gated cards with a future `at` wakeup are not re-dispatched."""
    raw = mq("issue", "wakeup", "list", cid)
    ws = raw.get("wakeups", raw) if isinstance(raw, dict) else raw
    if not isinstance(ws, list):
        return []
    return [
        {
            "id": w.get("id"),
            "kind": w.get("kind"),
            "mode": w.get("mode"),
            "enabled": bool(w.get("enabled")),
            "next_fire_at": w.get("next_fire_at") or w.get("at"),
            "fire_count": w.get("fire_count") or 0,
            "disabled_at": w.get("disabled_at"),
            "timed_out_at": w.get("timed_out_at"),
            "paused_reason": w.get("paused_reason"),
        }
        for w in ws if isinstance(w, dict)
    ]


def gather_cards(roster: dict, state: dict, extra: dict[str, str] | None = None, asked: frozenset = frozenset()) -> list[dict]:
    rows = []
    for proj, mkey in [(project_id(), None)] + list((extra or {}).items()):
        for st in OPEN_STATUSES:
            d = mq("issue", "list", "--project", proj, "--status", st, "--limit", "100")
            rr = d.get("issues", d) if isinstance(d, dict) else d
            rows += [dict(r, _milestone=mkey) for r in (rr or []) if isinstance(r, dict)]
    ident = {r["id"]: r["identifier"] for r in rows}
    kids: dict[str, list[str]] = {}
    for r in rows:
        if r.get("parent_issue_id"):
            kids.setdefault(r["parent_issue_id"], []).append(r["identifier"])
    prev = state.get("cards") or {}

    def enrich(r: dict) -> dict:
        cid = r["identifier"]
        la = r.get("last_activity_at") or r.get("updated_at") or ""
        old = prev.get(cid) or {}
        if old.get("last_activity") == la and old.get("comments") is not None and "skill_comments" in old and "receipt_rows" in old and "said" in old:
            comments, n_comments = old["comments"], old.get("n_comments", 0)
            skill_comments = old["skill_comments"]
            receipts = old["receipt_rows"]
            n_asks, said = old.get("n_asks", 0), old["said"]
        else:
            c = mq("issue", "comment", "list", cid)
            cs = c.get("comments", c) if isinstance(c, dict) else c
            cs = sorted([x for x in (cs or []) if isinstance(x, dict)], key=lambda x: x.get("created_at") or "")
            n_comments = len(cs)
            comments = [comment_row(x, roster) for x in cs[-3:]]
            skill_comments = skill_rows(cs, roster)
            receipts = beads.receipt_rows(cs, roster["by_id"])
            n_asks, said = said_on(cs, asked)
        runs = mq("issue", "runs", cid) or []
        runs = sorted((x for x in runs if isinstance(x, dict)), key=lambda x: x.get("created_at") or "")   # the platform lists the newest first
        wakeups = gather_wakeups(cid) if r.get("status") == "blocked" else []
        a = roster["by_id"].get(r.get("assignee_id"))
        t = parse_ts(la)
        return {"id": cid, "uuid": r["id"], "metadata": dict(r.get("metadata") or {}, **({"roadmap.milestone": r["_milestone"]} if r.get("_milestone") else {})),
                "parent_id": ident.get(r.get("parent_issue_id")),
                "blocked_by": [ident.get(b.get("id") if isinstance(b, dict) else b) or (b.get("identifier") if isinstance(b, dict) else str(b)) for b in r.get("blocked_by") or []],
                "title": scrub(r.get("title"))[:120], "status": r.get("status"),
                "priority": str(r.get("priority") or (r.get("metadata") or {}).get("priority") or "").strip().lower() or None,
                "assignee": a or ("负责人" if r.get("assignee_type") == "member" else "无"),
                "assignee_vendor": (roster["agents"].get(a) or {}).get("vendor"), "parent": ident.get(r.get("parent_issue_id")) or ("有" if r.get("parent_issue_id") else None),
                "open_children": sorted(kids.get(r["id"], [])), "last_activity": la, "idle_hours": round((now() - t).total_seconds() / 3600, 1) if t else None,
                "idle_min": round((now() - t).total_seconds() / 60) if t else None,
                "desc": scrub(r.get("description"))[:500], "comments": comments, "skill_comments": skill_comments, "receipt_rows": receipts, "n_comments": n_comments,
                "n_asks": n_asks, "said": said, "n_ended": sum(1 for x in runs if x.get("status") not in ACTIVE_RUN),
                "active": [roster["by_id"].get(x.get("agent_id"), "?") for x in runs if x.get("status") in ACTIVE_RUN],
                "wakeups": wakeups,
                "usage_facts": [subscription_usage.fact(x, FAMILY.get((roster["agents"].get(roster["by_id"].get(x.get("agent_id"))) or {}).get("vendor") or "")) for x in runs],
                "runs": [{"id": x.get("id"), "agent": roster["by_id"].get(x.get("agent_id"), "?"), "created": x.get("created_at"), "status": x.get("status"),
                          "started": x.get("started_at"), "trigger": x.get("trigger_comment_id"), "usage": run_usage(x.get("usage")), "reported_model": model_fit.reported(x), "why": run_why(x),
                          "secs": (lambda s, e: round((e - s).total_seconds()) if s and e else None)(parse_ts(x.get("started_at") or x.get("created_at")), parse_ts(x.get("completed_at")))}
                         for x in runs[-30:]]}

    with cf.ThreadPoolExecutor(8) as pool:
        return list(pool.map(enrich, rows))


def run_usage(usage) -> dict | None:
    """Legacy projection of reported counters; never invent missing counters."""
    rows = subscription_usage.measurements(usage)
    v = subscription_usage.total(rows)
    if not v:
        return None
    return {"in": v["input_tokens"] + v["cache_write_tokens"],
            "cache": v["cache_read_tokens"], "out": v["output_tokens"], "usd": None}


def lease_usage(runs: list[dict]) -> dict | None:
    """Include unsuccessful attempts; unknown or duplicate run records cannot look cheap."""
    by = {}
    for r in runs:
        if not r.get("id"):
            return None
        uid = r["id"]
        if uid in by and by[uid] != r.get("usage"):
            return None
        by[uid] = r.get("usage")
    if not by or not all(isinstance(u, dict) and all(subscription_usage.count(u.get(k)) is not None for k in ("in", "cache", "out")) for u in by.values()):
        return None
    return {k: sum(u[k] for u in by.values()) for k in ("in", "cache", "out")} | {"usd": None}



def attributable_usage(l: dict, mine: list[dict], c: dict):
    """A run may be dispatched again by CI/another comment. Only an exact
    dispatch trigger and one explicitly observed model/effort can earn a
    per-lease model token sample. Otherwise the independent run facts remain."""
    trigger = l.get("comment_id")
    if not trigger or len(c.get("runs") or []) >= 30 or not all(r.get("trigger")==trigger for r in mine):
        return None
    identities = {tuple(r.get("reported_model") or ("","")) for r in mine}
    if len(identities)!=1 or not all(next(iter(identities))):
        return None
    u=lease_usage(mine)
    return dict(u, scope="exact_trigger", model=next(iter(identities))[0], effort=next(iter(identities))[1]) if u else None


def attach_facts(cards: list[dict], state: dict) -> None:
    """Real PR state and the state of cards a card points at. Merged/closed PRs and finished cards are cached."""
    repo = repo_slug()
    pr_cache = state.setdefault("pr_cache", {})
    ton_cache = state.setdefault("ton_cache", {})
    open_status = {c["id"]: c["status"] for c in cards}
    label = {"done": "已完成", "in_review": "待验收", "in_progress": "进行中", "todo": "待办", "blocked": "阻塞", "backlog": "未排期", "cancelled": "已取消"}

    def text_of(c: dict) -> str:
        return c["title"] + " " + " ".join(x["text"] for x in c["comments"])

    judged = state.get("cards") or {}

    def tons(c: dict) -> list[str]:
        """Cards whose state this card is told. First the ones it is waiting on: its prerequisites and the cards its
        last judgment named. They were not looked up unless the card's opening lines or last two comments happened to
        name them, so when one finished nothing changed for the card and it was never judged again (12-07: 16 of the
        49 cards waiting on another card; TON-2663 waited 15 hours on a card finished at 04:18Z)."""
        t = c["desc"][:200] + " " + " ".join(x["text"] for x in c["comments"][-2:])
        first = waits(c)[:DEP_LOOKUPS]
        return first + [x for x in dict.fromkeys(re.findall(r"TON-\d{3,4}", t)) if x != c["id"] and x not in first][:3]

    def waits(c: dict) -> list[str]:
        """Its prerequisites, then every card its last judgment named while it was waiting (any mention: looking one
        up too many costs nothing, missing the one it waits on leaves it waiting)."""
        old = (judged.get(c["id"]) or {}).get("label") or {}
        named_then = re.findall(r"TON-\d{3,4}", "%s %s" % (old.get("evidence") or "", old.get("next_action") or "")) if old.get("actor") == "wait_dep" else []
        return [x for x in dict.fromkeys([b for b in c.get("blocked_by") or [] if isinstance(b, str) and b.startswith("TON-")] + named_then) if x != c["id"]]

    def highest(slug: str):
        try:
            r = subprocess.run([GH, "pr", "list", "--repo", slug, "--state", "all", "--limit", "1", "--json", "number"], capture_output=True, text=True, timeout=40, env=ENV)
            return slug, max(x["number"] for x in json.loads(r.stdout))        # an empty list is no answer either
        except (subprocess.TimeoutExpired, ValueError, OSError, KeyError, TypeError):
            return slug, None

    # the highest PR number each sibling repository has, asked every round: a number above it cannot be the sibling's.
    # A round that cannot ask leaves room above the last answer instead of trusting it.
    seen_top = state.setdefault("pr_top", {})
    top = {}
    for slug, n in map(highest, ["%s/%s" % (repo.split("/")[0], r) for r in SIBLING_REPOS] if repo else []):
        if n is not None:
            n = seen_top[slug] = max(n, seen_top.get(slug, 0))       # numbers only go up
        top[slug] = n if n is not None else seen_top[slug] + 20 if slug in seen_top else 99

    def refs(c: dict) -> list[tuple[str, int, bool]]:
        return pr_refs(text_of(c), text_of(c) + " " + (c.get("desc") or ""), repo, top)

    def unsure(text: str) -> str:
        """The product's PR of the same number as a sibling's this card names. Told without the words the closing
        rules look for, so it can neither close the card nor hold it open."""
        return "产品仓库同号的那个%s，这张卡指的多半不是它" % ("合并于" + text[3:] if text.startswith("已合并") else "已关闭" if text.startswith("已关闭") else "还开着")

    def named(ref: tuple[str, int]) -> str:
        return "%sPR #%d" % (ref[0].split("/")[-1] + " " if ref[0] else "", ref[1])

    def pr(ref: tuple[str, int]):
        n = ref
        try:
            r = subprocess.run([GH, "pr", "view", str(ref[1]), "--repo", ref[0] or repo, "--json", "state,mergedAt,updatedAt,labels,mergeStateStatus,isDraft"],
                               capture_output=True, text=True, timeout=40, env=ENV)
            d = json.loads(r.stdout)
        except (subprocess.TimeoutExpired, OSError):
            return n, None
        except ValueError:          # no such number there (it may be opened later, so this is asked again next round)
            return n, {"final": False, "missing": True} if "Could not resolve to a PullRequest" in (getattr(r, "stderr", "") or "") else None
        upd = d.get("updatedAt") or d.get("mergedAt")
        if d["state"] == "MERGED":
            return n, {"final": True, "updated_at": upd, "text": "已合并（%s）" % (d.get("mergedAt") or "")[5:16].replace("T", " ")}
        if d["state"] == "CLOSED":
            return n, {"final": True, "updated_at": upd, "text": "已关闭未合并"}
        rtm = any(l["name"] == "ready-to-merge" for l in d.get("labels") or [])
        words = {"CLEAN": "，检查已过", "BLOCKED": "，检查或审批未过", "DIRTY": "，有冲突", "UNSTABLE": "，有检查没过"}
        mss = d.get("mergeStateStatus") if d.get("mergeStateStatus") in words else (pr_cache.get(pr_key(*ref)) or {}).get("mss")
        return n, {"final": False, "updated_at": upd, "mss": mss, "text": "未合并" + ("，草稿" if d.get("isDraft") else "") + ("，已贴 ready-to-merge" if rtm else "，还没贴 ready-to-merge")
                   + words.get(mss, "")}

    def ton(i: str):
        d = mq("issue", "get", i)
        d = d.get("issue", d) if isinstance(d, dict) else {}
        return i, d.get("status")

    need_pr = sorted({r[:2] for c in cards for r in refs(c) if not (pr_cache.get(pr_key(*r[:2])) or {}).get("final")}) if repo else []
    need_ton = sorted({t for c in cards for t in tons(c) if t not in open_status and ton_cache.get(t) not in ("done", "cancelled")})
    with cf.ThreadPoolExecutor(8) as pool:
        for ref, v in pool.map(pr, need_pr):
            if v:
                pr_cache[pr_key(*ref)] = v
        for i, st in pool.map(ton, need_ton):
            if st:
                ton_cache[i] = st
    adb_st = studio_android_status() if not os.environ.get("DISPATCH_NO_DEVICES") else {"pad_unlocked": False, "fold8_unlocked": False, "fold8_sim": False}
    pad_unlocked = bool(adb_st.get("pad_unlocked"))
    fold8_unlocked = bool(adb_st.get("fold8_unlocked"))
    pad_pat = re.compile(r"OPPO|OPD2515|Pad\s*mini|安卓平板|平板真机", re.I)
    fold8_pat = re.compile(r"Fold\s*8|SM[-_]F971", re.I)
    for c in cards:
        rs = refs(c)
        got = {r[:2]: pr_cache.get(pr_key(*r[:2])) or {} for r in rs}
        # the product's answer for a number the card may mean a sibling's by: plain only once every sibling it was
        # looked up in is known not to have that number (a lookup that failed proves nothing)
        twins = {r[:2]: [v.get("missing") for k, v in got.items() if k[0] and k[1] == r[1]] for r in rs if not r[0]}
        sure = {r[:2]: r[2] or not r[0] and bool(twins[r[:2]]) and all(twins[r[:2]]) for r in rs}
        seen = [(r, got[r[:2]]) for r in rs if got[r[:2]].get("text")]
        known = [(r, v) for r, v in seen if sure[r[:2]]]
        f = ["%s：%s" % (named(r), v["text"] if sure[r[:2]] else unsure(v["text"])) for r, v in seen]
        f += ["%s：%s" % (t, label.get(open_status.get(t) or ton_cache.get(t), open_status.get(t) or ton_cache.get(t))) for t in tons(c) if open_status.get(t) or ton_cache.get(t)]
        if len(waits(c)) > DEP_LOOKUPS:
            f.append("它等的卡里还有 %d 张这一轮没查：%s" % (len(waits(c)) - DEP_LOOKUPS, "、".join(waits(c)[DEP_LOOKUPS:])))
        if c["active"]:
            f.append(RUNNING_FACT + "、".join(c["active"]))
        old_entry = judged.get(c["id"]) if isinstance(judged.get(c["id"]), dict) else None
        old_lab = (old_entry or {}).get("label") or {}
        # A device line is one of the facts a judgment rests on: the round it first appears the card is judged and checked
        # again (fingerprint), once. Nothing more is needed to lift an older "waits for the owner to unlock"; wiping the
        # judgment whenever it still said so had the card asked about every round (12-08: TON-2550, each of ~30 rounds an hour).
        c_blob = "%s %s %s" % (c.get("title") or "", (c.get("desc") or "")[:400], old_lab.get("next_action") or "")
        if fold8_unlocked and fold8_pat.search(c_blob):
            sim_note = "且已加载 SIM 卡" if adb_st.get("fold8_sim") else ""
            vpn_note = ("且 `.lab` 测试包 `ACTIVATE_VPN` 实测已是 `allow`"
                        if adb_st.get("fold8_vpn_allowed") else
                        "但 `.lab` 测试包 `ACTIVATE_VPN` 实测还不是 `allow`：探测只读、不替工位改授权，工位按 D1956 自己调 `computer.py grant-test-auth --serial <Fold8序列号> --pkg %s` 授权后再实测" % FOLD8_TEST_PKG)
            f.append("Studio 安卓真机（Samsung Fold8 / SM-F971B）实时探测：当前已通过 USB 接入 Studio、授权 adb（device）、亮屏未锁屏%s，%s，Studio 工位可直接用 `adb -s <Fold8序列号>` 实测，无需等负责人接入、解锁或点 VPN 授权（实测中严禁发送电源键熄屏锁机）" % (sim_note, vpn_note))
        if pad_unlocked and not fold8_pat.search(c_blob) and (
            pad_pat.search(c_blob) or old_lab.get("needs") == "device_android" or "android-device" in (old_lab.get("caps") or ())
        ):
            f.append("Studio 安卓平板（OPPO Pad mini / OPD2515）实时探测：当前已开机亮屏且处于解锁状态（锁屏超时已设无限），负责人 D1956 已授权对自家测试包（`com.orbitapp.android*`）的 VPN 弹窗、通知授权与 ColorOS「继续安装」确认走 `computer.py grant-test-auth --serial <Pad序列号> --pkg <包名>` 全自动点击放行，Studio 工位可直接实测，无需等负责人解锁或点弹窗（严禁发送电源键熄屏锁机；测休眠恢复请用 `dumpsys deviceidle` 模拟）")
        c["facts"] = "；".join(f) or "（卡里没提到可查的 PR 或卡片）"
        c["facts_steady"] = "；".join(x for x in f if not x.startswith(RUNNING_FACT))
        c["open_prs"] = [r[1] for r, v in known if not v["final"]]
        pr_upds = [v.get("updated_at") for r, v in known if v.get("updated_at")]
        c["pr_updated_at"] = max(pr_upds) if pr_upds else c.get("pr_updated_at")


# ---------------------------------------------------------------- small model

def call_name(model: str) -> str:
    return model + "-medium" if model.startswith("gemini-") and not re.search(r"-(low|medium|high|xhigh)$", model) else model     # the Gemini command line wants a level


def judge_order(quota: dict, t: dt.datetime | None = None) -> list[str]:
    """Which models the core's own judgments go to this round, in order. A family the allocator has closed and a model that
    just failed are left out; among the rest the one the record shows answering best goes first. With a stale allocation
    nothing is dispatched anyway, and the cheap judgments keep their usual order."""
    if not quota["fresh"]:
        return list(MODEL_ORDER)
    usual = PLAN_MODELS + [m for m in JUDGE_EXTRA if m not in PLAN_MODELS]
    fine = lambda m: (MODEL_FAMILY.get(re.split(r"[-.]", m)[0]) in quota["open"] and "model:%s" % m not in FAULT_HOLDS
                      and "vendor:%s" % MODEL_FAMILY.get(re.split(r"[-.]", m)[0]) not in FAULT_HOLDS)
    order = sorted((m for m in usual if fine(m)), key=lambda m: (intel.band(BANDS, m, None, "judge"), usual.index(m)))
    slot = int((t or now()).timestamp() // 300)
    trial = [m for m in JUDGE_TRIAL if fine(m) and m not in order]
    if trial and order and slot % 10 == 0:                   # behind it stand the usual models, so a trial model that fails costs one call and nothing else
        order.insert(0, trial[(slot // 10) % len(trial)])
    return order


def flush_calls(store, t: dt.datetime) -> None:
    """Write this round's model calls to the record. A model that did not answer three times running sits out a quarter of an hour."""
    streak: dict[str, int] = {}
    for m, ok, secs in CALLS:
        if INTEL:
            INTEL.call(t, m, "judge", ok, secs)
        streak[m] = 0 if ok else streak.get(m, 0) + 1
    for m, n in streak.items():
        if n >= 3:
            fault_hold(store, "model", {"model": m}, "连续 %d 次没有答复" % n, t)
            store.audit("model_fallback", t, None, model=m, note="连续 %d 次没有答复，让位 %d 分钟" % (n, FAULT_HOLD_MIN["model"]))
    CALLS.clear()
    TRIAL_ASKED.clear()


def call_model(prompt: str, timeout: int = 120, order: list[str] | None = None) -> tuple[str, str]:
    for m in (JUDGE_ORDER or MODEL_ORDER) if order is None else order:
        if m in JUDGE_TRIAL:
            if len(TRIAL_ASKED) >= TRIAL_PER_ROUND:
                continue
            TRIAL_ASKED.append(m)
        out_file, t0, answered = None, time.time(), False
        try:
            if m.startswith("gemini-"):
                agy = shutil.which("agy", path=ENV["PATH"]) or str(HOME / ".local/bin/agy")
                cmd = [agy, "--model", m, "--disable-slash-commands", f"-p={prompt}"]
            elif m.startswith("grok"):
                cmd = [shutil.which("grok", path=ENV["PATH"]) or str(HOME / ".local/bin/grok")] + (["-m", m] if m != "grok" else []) + ["-p", prompt]
            else:
                out_file = Path(tempfile.mkstemp(prefix="shadow-", suffix=".out")[1])
                cmd = ["/opt/homebrew/bin/codex", "exec", "-m", m, "-c", 'model_reasoning_effort="low"', "--skip-git-repo-check",
                       "--ephemeral", "-s", "read-only", "-o", str(out_file), prompt]
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, env=ENV, cwd=tempfile.gettempdir())
            out = (r.stdout or "").strip()
            if out_file is not None and out_file.exists():
                out = out_file.read_text(encoding="utf-8").strip()
            if r.returncode == 0 and "{" in out:
                answered = True
                return out, m
        except (subprocess.TimeoutExpired, OSError):
            pass
        finally:
            CALLS.append((m, answered, time.time() - t0))
            if out_file is not None:
                out_file.unlink(missing_ok=True)
    return "", ""


def parse_obj(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def card_block(c: dict) -> str:
    cm = "\n".join("  [%s] %s: %s" % (x["at"], x["by"], x["text"]) for x in c["comments"]) or "  （没有评论）"
    return ("卡片 %s | 状态 %s | 指派给 %s（厂商 %s） | 闲置 %s 小时 | 父卡 %s | 未完成子卡 %s\n标题：%s\n说明：%s\n最近评论（按时间先后）：\n%s\n【程序刚查到的事实】%s"
            % (c["id"], c["status"], c["assignee"], c["assignee_vendor"] or "-", c["idle_hours"], c["parent"] or "无", ",".join(c["open_children"]) or "无",
               c["title"], c["desc"] or "（空）", cm, c["facts"]))


def card_source(c: dict) -> str:
    return squash(c["title"] + c["desc"] + "".join(x["text"] for x in c["comments"]) + c["facts"] + STANDING_RULES)


def verbatim(quote: str | None, source: str) -> bool:
    q = squash(quote)
    return len(q) >= 6 and q in source


def roadmap_block(rm: dict | None, directives: list[dict]) -> str:
    if not rm or not rm["milestones"]:
        return ""
    ms = "；".join("%s（%s%s）" % (m["key"], m["name"], "，截止 " + m["due"] if m["due"] else "") for m in rm["milestones"])
    out = ("serves：这张卡是为哪个版本目标服务的，只取一个：%s；不属于任何产品版本、而是支撑团队运转的工作，填 support:infra（CI、机器、调度）、"
           "support:ops（生产总控、节点、备份）或 support:special（调研、fuzz、工具）；实在分不出填 none。\n" % ms)
    scoped = [d for d in directives if d["effect"] == "hold" and d.get("scope")]
    if scoped:
        out += ("held_by：负责人下过暂停指示。只有当这张卡本身要交付的东西明确落在某条指示的范围里才填那条的编号，否则填空串；这张卡的验收、截图、补测这些收尾跟着卡走，卡在范围里它们也在。held_quote 从卡片里逐字抄 8~30 个字说明它为什么落在范围里。\n"
                + "".join("  %s：%s（范围：%s）\n" % (d["id"], d["text"], d["scope"]) for d in scoped))
    return out


def label_prompt(c: dict, rm: dict | None = None, directives: list[dict] = (), decisions: list[str] = ()) -> str:
    road = roadmap_block(rm, list(directives))
    said = ("负责人最近的拍板里和这张卡有关的（比卡片上更早的说法新，以它为准；他已经答过或授权过的事不再是 owner）：\n" + "".join("  - %s\n" % d for d in decisions)) if decisions else ""
    return (
        "你是 AI 团队派单前的判断员。只根据下面这张卡片判断：这张卡现在卡在谁手里、下一步该谁动。只输出一行 JSON，不要解释，不要执行任何操作，不要调用工具。\n\n"
        "判的是剩下的活里**最先要做的那一步**由谁做。后面才轮到负责人或主会话的步骤写进 exits，不决定 next_actor：agent 能先出候选包、先写脚本、先在团队机器或虚拟机里跑的，就是 agent 的卡。\n\n"
        "next_actor 只能取一个：\n"
        "- agent_build：还需要某个 AI agent 继续写代码、改文档、构建、取证或跑测试，而且它自己就能做\n"
        "- agent_qa：产出已交，等另一家厂商的 AI agent 独立验收或复核，agent 自己就能验。团队机器上的真机也算 agent 能验：WinBox/5090（x64 Windows 真机）、骁龙本（ARM64 Windows 真机）、Studio 上接着的安卓平板、旧 MBP 上接着的 iPhone Duo（iOS 真机）、Tart 虚拟机\n"
        "- main_session：下一步是这几件之一：升级或改配置生产总控、生产节点；在 Mac mini 管理员侧部署；七条门禁与异厂验收齐备后的正式签名出包、上传 TestFlight、推更新目录；修订发版手册；卡上写明由主会话在负责人的 Windows 机器（tonii）已登录桌面里补跑、由主会话导出证书或代签、由主会话交接隔离环境的地址和测试账号的。负责人已授权门禁齐备后由主会话无人值守自动直通执行，不要因为涉及正式签发或生产窗口就判成 owner。调研、fuzz、文档、实验台验证、出候选包都不算，那些是普通 agent 的活\n"
        "- owner：下一步必须负责人本人亲手做：物理折叠/展开 iPhone Duo 或解锁其屏幕、他自己的新 MBP、朋友的电脑；点宿主机本身（Mac 宿主机桌面或 5090）的系统隐私授权、5090 上的 UAC、FileVault 重启解锁、解锁屏幕；用他本人的私人账号（Discord、Tailscale 控制台、Apple 账号后台登录）；亲手输入他本人私人账号或生产宿主机的密码（被测应用的测试账号由测试代码在模拟器、虚拟机、测试真机里登录，是正常测试，归 agent；按 D1956，Studio 安卓测试机 Fold8/OPPO Pad mini 与模拟器上自家测试包 `com.orbitapp.android*` 的系统 VPN 授权弹窗、通知授权、ColorOS「继续安装」确认，以及 iOS/安卓模拟器和 Tart 虚拟机来宾内的本地网络授权弹窗、管理员 sudo 输密与首次开关，全部由工位用 `computer.py grant-test-auth` 或环境内自动化脚本自己处理，一律归 agent_build 或 agent_qa，绝不归他）；付费购买；吊销根证书；卡上明确写明要他本人试用体验、到场或做战略方案二选一。下面几种不是 owner：(1) 同一个要他做的动作已经由卡里点名的另一张卡承接（「并入 TON-xxxx」「等 TON-xxxx 的解锁」「TON-xxxx 的子卡在等他」），这张填 wait_dep，evidence 抄带那张卡号的原话；(2) 只是需要一个 Windows 已登录桌面（Session 1、前台窗口、交互桌面、讲述人和物理键盘），不涉及 5090 UAC、私人密码或他本人的账号：卡上写了主会话可做的填 main_session，否则填 agent_qa 或 agent_build；(3) 验收口径怎么取、某项测试要不要豁免、选哪个技术方案：不花钱、可以改回、不用他的身份，填 agent_build 交架构工位裁（豁免或选定之后要第一次发给朋友或团队外的人用的除外，那一步要他点头，仍是 owner）；(4) 要抓的现象已经不在、前提已经没了、已被别的卡取代：填 close；PR 已合并且异厂验收已过、卡上没有留给他的步骤，只是有人写了「他用着不满意会自己说」这类不用他回话的话：也填 close；(5) 在团队安卓测试机（Fold8、OPPO Pad mini）或 Tart 虚拟机里给自家测试包（`.lab` / OrbitApp）点 VPN 授权、「继续安装」或来宾内本地网络/sudo 授权（D1956 已授权全自动处理）：填 agent_qa 或 agent_build。卡上写明要他本人试用、确认或点头之后才能关的，仍是 owner。他说过「先不做」「等我方便」的事也仍是 owner（事情还是要他做，只是不急），next_action 以「他说先不做：」开头\n"
        "- close：事情已经做完并验证过（PR 已合并、验收已过、没有剩下的活），卡片该关掉了\n"
        "- wait_dep：在等另一张没完成的卡或另一个没合并的 PR\n"
        "- parent：这是总卡，本身不用干活，看子卡\n"
        "- unclear：卡里信息不足以判断\n\n"
        "【程序刚查到的事实】是最新的真实状态：卡片评论里的说法和它冲突时以事实为准（评论说「等合并」，事实是 PR 已合并，就不再是在等合并）。\n"
        "platform：这张卡下一步的活属于哪个平台，apple（iOS、Mac、Xcode）、windows、android、server（节点、后端、CI、脚本）、any（文档、调研或不挑机器）。\n"
        "must_run：下一步是否必须在该平台的机器上真正编译或实跑（true），还是读代码、读日志、看 CI 就能做（false）。\n"
        "needs：下一步缺的是什么，只取一个：none（agent 自己就能做，什么都不缺）、" + "、".join("%s（%s）" % (k, d) for k, d, *_ in NEEDS) + "。\n"
        "caps：下一步必须用到的机器能力，可以多个，用不到就给空数组：" + "、".join("%s（%s）" % kv for kv in CAPS.items()) + "。"
        "下一步本身就是去某台机器上安装或配置某项能力的，不要把那项还没装上的能力写进 caps。\n"
        "end：这张卡属于哪一端，只取一个：ios、mac、windows、android、server（总控、节点、CI、脚本、团队基础设施）、other（跨端或分不出）。\n"
        "difficulty：下一步的难度。light（规格明确的小改、文档、取证、照着命令跑）、normal（常规开发或验收）、hard（方案没定、跨模块、安全或并发、已经失败过）。\n"
        "work：下一步是哪类活，只取一个：engineering、frontend（界面）、security、docs、research、verify（验收、实测、取证）。\n"
        "exits：这张卡剩下的全部活一共要经过哪几种手，可以多个，按先后排：agent（agent 能做）、prod（主会话的生产窗口）、release（签发）、owner（负责人本人）。\n" + road + said + "\n"
        + '输出格式：{"next_actor":"%s","evidence":"从卡片或事实里逐字抄 8~30 个字作为依据","next_action":"下一步具体做什么，40 字以内","platform":"%s","must_run":true或false,"needs":"%s","caps":[],"end":"ios|mac|windows|android|server|other","difficulty":"light|normal|hard","work":"engineering|frontend|security|docs|research|verify","exits":[]%s}\n\n'
        % ("|".join(ACTORS), "|".join(PLATFORMS), "|".join(NEED_KEYS), ',"serves":"版本或none","held_by":"","held_quote":""' if road else "") + card_block(c))


def check_prompt(c: dict, p: dict, fleet: dict) -> str:
    m = fleet["machines"].get(p["machine"]) or {}
    caps = "%s %s，%s" % (m.get("os"), m.get("arch"), "、".join(m.get("caps") or []) or "无特殊能力")
    said = ("\n负责人最近的拍板（优先于卡片里更早的评论）：\n" + "".join("  - %s\n" % d for d in (c.get("decisions") or ()))) if c.get("decisions") else ""
    return (
        "你是 AI 团队派单前的最后一道检查。确定性程序已经按硬规则（机器能力、厂商、额度、并发）挑好了下面这次派单。你只做一件事：读卡片原文和事实，判断这次派单现在该不该发出去。只输出一行 JSON，不要解释，不要执行任何操作，不要调用工具。\n\n"
        "verdict 取 go 或 hold。hold 时 reason 只能取一个：\n"
        "- not_agent_work：卡里写明下一步要负责人本人或他的私人设备、主会话的生产操作或签发，被派的 agent 做不了（团队机器上的真机不算，agent 能做）\n"
        "- already_done：这件事已经做完、已验收或 PR 已合并，没有剩下的活\n"
        "- dependency：在等另一张没完成的卡或没合并的 PR\n"
        "- duplicate：已经有任务正在跑\n"
        "- violates_decision：违反下面的负责人拍板\n"
        "【硬纪律】【程序刚查到的事实】与负责人最新拍板是最新的真实状态，和历史评论冲突时一律以事实和最新拍板为准：只要事实里已写明设备/平板/桌面当前处于解锁在线状态，或前置已完成，严禁再拿早期评论里的「等负责人解锁/到场/点 UAC」判 hold！机器合不合适已经由程序查过，不用你判。拿不准就 go。\n\n负责人的有效拍板：\n" + STANDING_RULES + said +
        '\n输出格式：{"verdict":"go|hold","reason":"%s 或空","evidence":"从卡片、事实或拍板里逐字抄 8~30 个字","note":"30 字以内"}\n\n' % "|".join(HOLD_CODES)
        + "【这次派单】把 %s 派给 %s（厂商 %s，在 %s：%s），要它：%s\n\n" % (c["id"], p["agent"], p["vendor"], m.get("name"), caps, p["kind"]) + card_block(c))


def fingerprint(c: dict, road: str = "") -> str:
    """What a judgment rests on; a card is judged again when this changes. Two things the program does itself are left
    out, because each made it ask about a card it had just judged (12-07: 3,275 judgments in a day for about 140 open
    cards, 2,678 of them a card judged once more): its own hand-out comment, and the line that says a task is running.
    A reply, a person's word, an edit of any comment, a status, a PR or a prerequisite that moved still change it, and
    so does any task coming to its end, with or without a word (`ended` counts the finished ones; a start does not
    move it): what was judged while a task ran is judged again on the card as it is once the task is over."""
    own, said = (c["n_asks"], c["said"]) if "said" in c else (0, said_digest((x.get("at"), x.get("text")) for x in c["comments"]))
    ended = c["n_ended"] if "n_ended" in c else sum(1 for r in c.get("runs") or [] if r.get("status") not in ACTIVE_RUN)
    key = json.dumps([SCHEMA, LABEL_V, road, c["status"], c["assignee"], c["n_comments"] - own, said, c.get("facts_steady", c["facts"]), c["open_children"], ended]
                     + ([c["decisions"]] if c.get("decisions") else []), ensure_ascii=False)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def kept_fp(c: dict) -> str | None:
    """What the state remembers a card by: nothing for one whose judgment failed or was put off, so the next round asks again."""
    return None if c.get("again") or c["label"].get("failed") else c["fp"]


def outdated(label: dict | None) -> bool:
    """Was this judgment made under an earlier wording of the judge's rules. Such a judgment may stand on the board until
    the card's turn comes, but nothing is handed out and nothing is closed on it: the rules were changed because the old
    ones judged some cards wrongly."""
    return (label or {}).get("v") != LABEL_V


def label_cards(cards: list[dict], state: dict, par: int = 3, rm: dict | None = None, directives: list[dict] = (), road: str = "", scarce: bool = False,
                budget: float = 0, clock=time.time) -> int:
    """Each card that changed since it was last judged is judged again. A judgment that failed is no judgment: the card
    is asked about again next round, and until an answer comes it keeps what it was judged before (`again`).
    `scarce`: the only judge left is a slow one (the main vendors are closed). Then cards never judged go first, a few
    changed ones follow, and the rest keep their earlier judgment for one more round, so that a round stays short.
    `budget`: seconds the judging may take. A new instruction on the roadmap makes every card due at once; that must not
    stop the round from handing out work. Cards never judged are always asked; of the rest, those nobody is working on go
    first, the most recently active before the others. What is not reached keeps its earlier judgment (`late`) and gets no
    new hand-out until it has been judged under the new state of things."""
    prev = state.get("cards") or {}
    todo = []
    said = active_ledger_decisions(now(), hours=DECISION_HOURS)
    for c in cards:
        c["decisions"] = card_decisions(c, said)             # part of what the judgment rests on: a new one makes the card due
        c["fp"] = fingerprint(c, road)
        old = prev.get(c["id"]) or {}
        lab = old.get("label") or {}
        if old.get("fp") == c["fp"] and lab.get("actor") and not lab.get("failed"):
            c["label"] = lab
        else:
            c["earlier"] = lab if lab.get("actor") and not lab.get("failed") else None
            todo.append(c)
    if scarce:
        todo.sort(key=lambda c: bool(c.get("earlier")))
        for c in todo[par:]:
            if c.get("earlier"):
                c["label"], c["again"], c["late"] = c["earlier"], True, outdated(c["earlier"])
        todo = [c for c in todo if not c.get("again")]
    todo.sort(key=lambda c: str(c.get("last_activity") or ""), reverse=True)
    todo.sort(key=lambda c: (bool(c.get("earlier")), bool(c.get("active"))))
    started, asked = clock(), []

    def one(c: dict) -> None:
        if budget and c.get("earlier") and clock() - started > budget:
            c["label"], c["again"], c["late"] = c["earlier"], True, True
            return
        asked.append(c["id"])
        t = time.time()
        raw, model = call_model(label_prompt(c, rm, directives, c["decisions"]) if c.get("decisions") else label_prompt(c, rm, directives))
        js = parse_obj(raw)
        actor = js.get("next_actor") if js.get("next_actor") in ACTORS else None
        if not actor and c.get("earlier"):                   # no usable answer: what it was judged before stands, and it is asked again next round
            c["label"], c["again"], c["late"] = c["earlier"], True, outdated(c["earlier"])
            return
        text = c["title"] + " " + (js.get("next_action") or "")
        needs = js.get("needs") if js.get("needs") in NEED_KEYS else next((k for k, pat in NEED_WORDS if re.search(pat, text)), "other")
        if (actor or "unclear") in ("owner", "main_session") and needs == "none":
            needs = next((k for k, pat in NEED_WORDS if re.search(pat, text)), "other")
        caps = [x for x in js.get("caps") or [] if x in CAPS] if isinstance(js.get("caps"), list) else []
        if "tart-vm" not in caps and (re.search(r"Tart", js.get("next_action") or "", re.I) or (js.get("platform") == "apple" and re.search(r"虚拟机|干净(的)? ?(macOS|环境|系统)", js.get("next_action") or ""))):
            caps.append("tart-vm")
        c["label"] = {"actor": actor or "unclear", "model": model or "none", "evidence": (js.get("evidence") or "")[:80], "verbatim": verbatim(js.get("evidence"), card_source(c)),
                      "next_action": (js.get("next_action") or "")[:80], "platform": js.get("platform") if js.get("platform") in PLATFORMS else "any", "needs": needs,
                      "must_run": bool(js.get("must_run")), "secs": round(time.time() - t, 1), "at": stamp(), "failed": not actor, "v": LABEL_V,
                      "caps": caps,
                      "end": js.get("end") if js.get("end") in ENDS else "other",
                      "difficulty": js.get("difficulty") if js.get("difficulty") in DIFFICULTY else "normal",
                      "work": js.get("work") if js.get("work") in WORK_ROLE else "engineering",
                      "exits": [x for x in dict.fromkeys(js.get("exits") or []) if x in EXITS] if isinstance(js.get("exits"), list) else [],
                      "serves": str(js.get("serves") or "") or None, "held_by": str(js.get("held_by") or "") or None,
                      "held_quote": str(js.get("held_quote") or "")[:60] or None, "held_verbatim": verbatim(js.get("held_quote"), card_source(c))}

    if todo:
        with cf.ThreadPoolExecutor(par) as pool:
            list(pool.map(one, todo))
    return len(asked)


# ---------------------------------------------------------------- rule-based matcher

APPLE_AFFINITY_RE = re.compile(
    r"\b(?:xcode|xcodebuild|xcrun|simctl|tart|launchdaemon|launchagent|launchctl|networkextension|packettunnel|"
    r"systemextension|scutil|pfctl|utun\d*|codesign|swiftui|testflight|macos|ios)\b|"
    r"mac\s*(?:端|本机|上|实测|环境|客户端|应用|虚拟机|mini)|ios\s*(?:端|真机|模拟器|应用)", re.I)
TAILSCALE_RE = re.compile(r"\btailscale\b", re.I)
WIN_CONTEXT_RE = re.compile(r"\b(?:windows|win1[01]|winbox|tonii|5090|zenbook|wintun|ndis|wfp|msi|msiexec|regedit|powershell|netsh|uac)\b|骁龙本?|注册表", re.I)
WIN_ONLY_SUBSYS_RE = re.compile(r"\b(?:wintun|ndis|wfp|regedit|hklm|hkcu|msiexec|msi|sc\.exe|netsh)\b|注册表", re.I)
WIN_SHARED_SUBSYS_RE = re.compile(r"网卡|驱动|适配器|安装包|服务|防火墙|路由表|uac", re.I)
WIN_LOCAL_ACTION_RE = re.compile(r"实测|实跑|复测|验证|测试|安装|卸载|回滚|诊断|排查|取证|本机|真机|状态|残留|冲突", re.I)
MEMBER_VENDOR_PATS = (
    ("antigravity", r"\b(?:antigravity|carbon|gemini[-\s]*\d|neon)\b"),
    ("claude", r"\b(?:claude(?:\s*code)?|opus)\b"),
    ("codex", r"\b(?:codex|sol[-\s]*6)\b"),
    ("grok", r"\bgrok\b"),
    ("minimax", r"\b(?:minimax|mcode|m4-[smw])\b"),
)
LEDGER_DEVICE_GROUPS = (
    ("winbox", re.compile(r"\bwinbox\b", re.I), (), ()),
    ("duo", re.compile(r"\bduo\b|iphone\s*duo", re.I), ("device_duo",), ("ios-device",)),
    ("zenbook", re.compile(r"骁龙|zenbook|arm64\s*windows", re.I), (), ("windows-arm64-real-machine",)),
    ("tonii", re.compile(r"\btonii\b|\b5090\b|rtx\s*5090", re.I), (), ("gpu-rtx5090",)),
    ("tablet", re.compile(r"平板|pad\s*mini|opd\d+|oppo|安卓真机|android\s*真机", re.I), ("device_android",), ("android-device",)),
    ("ios_device", re.compile(r"\biphone\b|\bipad\b|ios\s*真机", re.I), ("device_ios",), ("ios-device",)),
    ("mbp", re.compile(r"newmbp|oldmbp|新\s*mbp|旧\s*mbp|\bmbp\b|mac\s*真机", re.I), ("device_mac",), ()),
    ("macmini", re.compile(r"mac\s*mini|(?<!pad )(?<![a-z])mini(?![a-z])", re.I), (), ()),
    ("studio", re.compile(r"\bstudio\b", re.I), (), ()),
    ("tart", re.compile(r"\btart\b|mac\s*虚拟机", re.I), (), ("tart-vm",)),
)


def is_pure_windows(m: dict) -> bool:
    """A seat whose machine only hosts Windows (no Apple runtime)."""
    plats = m.get("platforms") or []
    return m.get("os") == "windows" or ("windows" in plats and "apple" not in plats)


def is_windows_machine(m: dict) -> bool:
    """A machine that is genuinely running Windows."""
    return m.get("os") == "windows" or "windows" in (m.get("platforms") or [])


def needs_apple_affinity(c: dict) -> bool:
    """Cards belonging to mac/ios or diagnosing Mac/iOS local environments (Tailscale/Xcode/Tart, etc.) even when must_run=False."""
    lab = c.get("label") or {}
    plan_end = planner.plan_of(c.get("metadata") or {}).get("end")
    end = lab.get("end") if lab.get("end") not in (None, "other") else plan_end
    text = "%s %s" % (c.get("title") or "", lab.get("next_action") or "")
    if end in ("mac", "ios") or lab.get("platform") == "apple":
        return True
    if APPLE_AFFINITY_RE.search(text) and end not in ("windows", "android"):
        return True
    if TAILSCALE_RE.search(text) and not WIN_CONTEXT_RE.search(text) and end not in ("windows", "android"):
        return True
    return False


def needs_windows_affinity(c: dict) -> bool:
    """Windows local NIC / driver / registry / MSI real-machine tests that must never run on a non-Windows machine."""
    lab = c.get("label") or {}
    plan_end = planner.plan_of(c.get("metadata") or {}).get("end")
    end = lab.get("end") if lab.get("end") not in (None, "other") else plan_end
    if end in ("mac", "ios", "android"):
        return False
    if lab.get("platform") == "windows" and lab.get("must_run"):
        return True
    text = "%s %s" % (c.get("title") or "", lab.get("next_action") or "")
    if WIN_ONLY_SUBSYS_RE.search(text) and (WIN_LOCAL_ACTION_RE.search(text) or end == "windows" or lab.get("platform") == "windows"):
        return True
    if (end == "windows" or lab.get("platform") == "windows" or WIN_CONTEXT_RE.search(text)) and WIN_SHARED_SUBSYS_RE.search(text) and WIN_LOCAL_ACTION_RE.search(text):
        return True
    return False


def serves_key(c: dict) -> str:
    """Canonical critical-path bucket a card serves: 1.3, 1.5, support:ops, support:infra, 2.0, LC, support:special, or none."""
    md = c.get("metadata") or {}
    ms = c.get("milestone") or md.get("roadmap.milestone")
    if not ms:
        for cid in planner.serves_of(md):
            head = cid.partition("-")[0]
            if head in SERVES_RANK:
                ms = head
                break
    if ms:
        return str(ms)
    sup = c.get("support") or md.get("roadmap.support")
    if sup:
        return "support:" + str(sup)
    ls = str((c.get("label") or {}).get("serves") or "").strip()
    return ls if ls in SERVES_RANK else "none"


def is_urgent_mainline_card(c: dict) -> bool:
    """True for urgent mainline work (1.3, 1.5, infra/ops, owner req/reg/defect, urgent priority) that takes precedence over secondary chores."""
    sk = serves_key(c)
    if sk in ("1.3", "1.5", "support:ops", "support:infra"):
        return True
    pr = str(c.get("priority") or (c.get("metadata") or {}).get("priority") or "").strip().lower()
    if pr == "urgent":
        return True
    p = planner.plan_of(c.get("metadata") or {})
    return p.get("source") in ("req", "defect", "reg")


def unlock_weight(c: dict) -> int:
    """How many open cards stand behind this one, directly or through others (`unlocks`, set each round from `waiting_behind`),
    never fewer than the prerequisite links the card system itself records. 12-08: TON-2843, TON-2807 and TON-2625 each held
    twelve cards back and TON-2541 fifteen, yet counted 0-2, because the waits were written in the cards' judgments, not as links."""
    return max(int(c.get("unlocks") or 0), len(c.get("blocking") or []))


def mark_unlocks(cards: list[dict]) -> dict[str, set[str]]:
    behind = waiting_behind(cards)
    for c in cards:
        c["behind"] = sorted(behind.get(c["id"]) or ())
        c["unlocks"] = len(c["behind"])
    return behind


def dispatch_sort_key(c: dict, directives: list[dict] = ()) -> tuple:
    """Strict critical-path ordering:
    focus directive -> serves (1.3 > 1.5 > support:ops/support:infra > 2.0 > LC > none)
    -> card priority (urgent > high > medium > low) -> real code/fix work before rubric/docs -> blocker count -> idle minutes."""
    sk = serves_key(c)
    pr = str(c.get("priority") or (c.get("metadata") or {}).get("priority") or "").strip().lower()
    work = str((c.get("label") or {}).get("work") or "")
    code_first = 0 if work in ("engineering", "frontend", "security") else 1
    idle_m = c.get("idle_min") if c.get("idle_min") is not None else (c.get("idle_hours") or 0) * 60
    return (
        rmap.focus_rank(c, c.get("milestone"), list(directives)),
        SERVES_RANK.get(sk, 6),
        PRIORITY_RANK.get(pr, 4),
        code_first,
        -unlock_weight(c),
        -idle_m,
    )


def sort_for_dispatch(cards: list[dict], directives: list[dict] = ()) -> list[dict]:
    cards.sort(key=lambda c: dispatch_sort_key(c, directives))
    return cards


def is_heavy_build(c: dict) -> bool:
    lab = c.get("label") or {}
    return lab.get("actor") == "agent_build" and (lab.get("difficulty") or "normal") in ("normal", "hard")


def _comment_vendors(x: dict, agents: dict, card: str | None = None) -> tuple[set[str], bool]:
    """(the vendors one comment says delivered, whether it is a delivery at all). Core dispatches, hand-backs and
    checkers' comments are neither."""
    txt, by, out = x.get("text") or "", x.get("by") or "", set()
    if txt.startswith(CORE_TAG) or refused(txt, card):
        return out, False
    if by in agents:
        return ({agents[by]["vendor"]} if agents[by].get("vendor") else out, True) if not by.startswith("QA-") else (out, False)
    for n, a in agents.items():
        if not n.startswith("QA-") and a.get("vendor") and "[@%s]" % n not in txt and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(n), txt):
            out.add(a["vendor"])
    if re.search(r"提交|合并|合入|交付|实现|完成|修复|改动|PR\s*#?\d+|作者|主控", txt, re.I):
        for vend, pat in MEMBER_VENDOR_PATS:
            if re.search(pat, txt, re.I) and not re.search(r"(?:请|待|等|交由|派给)\s*" + pat + r"[^，。\n]{0,8}(?:验收|复核)", txt, re.I):
                out.add(vend)
    return out, bool(out)


def comment_delivery_vendors(c: dict, roster: dict) -> set[str]:
    """Vendor(s) of the most recent delivery/hand-off comment on `c` (ignoring core dispatches and refusals)."""
    for x in reversed(c.get("comments") or []):
        out, delivery = _comment_vendors(x, roster.get("agents") or {}, c.get("id"))
        if delivery:
            return out
    return set()


def own_delivery_vendors(c: dict, roster: dict) -> set[str]:
    """Every vendor that has delivered on this card itself: who built it, every delivery comment (read as the latest one
    is: any seat that is not a checker, a scout's findings included) and every builder seat's finished run. Not only
    the latest: a second builder's fix sits on top of the first builder's work, a build on top of the scout's findings,
    and neither vendor may check the two together. A hand-back is not a delivery, and of runs only builders' count: a
    scout's or an architect's run that left no word on the card delivered nothing to it (on TON-2111 such runs would
    have brought back two of the three vendors the umbrella card wrongly kept off it)."""
    agents, seats = roster.get("agents") or {}, BUILDERS + LIGHT_BUILDERS + STANDBY
    out = {v for v in (c.get("built_vendor"), (agents.get(c.get("built_by") or "") or {}).get("vendor")) if v}
    for x in c.get("comments") or []:
        out |= _comment_vendors(x, agents, c.get("id"))[0]
    for r in c.get("runs") or []:
        ag = r.get("agent") or ""
        if ag in agents and ag.startswith(seats) and r.get("status") not in ACTIVE_RUN and agents[ag].get("vendor"):
            out.add(agents[ag]["vendor"])
    return out


def qa_author_vendors(c: dict, roster: dict, cards_by_id: dict | None = None) -> set[str]:
    """All vendors whose work is being verified on `c`: current assignee, builder run, recent delivery comment, and parent/origin card."""
    agents = roster.get("agents") or {}
    vendors: set[str] = set()
    for direct in (c.get("assignee_vendor"), (agents.get(c.get("assignee") or "") or {}).get("vendor"),
                   c.get("built_vendor"), (agents.get(c.get("built_by") or "") or {}).get("vendor"), c.get("parent_vendor")):
        if direct:
            vendors.add(direct)
    for r in reversed(c.get("runs") or []):
        ag = r.get("agent") or ""
        if ag in agents and not ag.startswith("QA-") and r.get("status") not in ACTIVE_RUN:
            if agents[ag].get("vendor"):
                vendors.add(agents[ag]["vendor"])
            break
    vendors |= comment_delivery_vendors(c, roster)
    # a checker that handed the card back as "same vendor as the author" has read whose work it is (a PR merged from
    # another card, seen on TON-2613: two Neon checkers in a row): nobody of its vendor is sent next
    for x in c.get("comments") or []:
        by = x.get("by") or ""
        if by.startswith("QA-") and (agents.get(by) or {}).get("vendor") and SAME_VENDOR.search(x.get("text") or "") and refused(x.get("text") or "", c.get("id")):
            vendors.add(agents[by]["vendor"])
    plan_md = planner.plan_of(c.get("metadata") or {})
    ev_blob = "%s %s" % (plan_md.get("evidence") or "", c.get("desc") or "")
    m_ev = re.search(r"（([\w-]+)\s+在\s+TON-\d+\s+上[：:]", ev_blob)
    if m_ev and m_ev.group(1) in agents and not m_ev.group(1).startswith("QA-"):
        if not vendors or not m_ev.group(1).startswith(FUNCTION_ROLES):
            if agents[m_ev.group(1)].get("vendor"):
                vendors.add(agents[m_ev.group(1)]["vendor"])
    parent_objs = []
    if isinstance(c.get("parent_card"), dict):
        parent_objs.append(c["parent_card"])
    ref_ids = [plan_md.get("from"), c.get("parent_id"), c.get("parent") if isinstance(c.get("parent"), str) and c["parent"].startswith("TON-") else None]
    for rid in dict.fromkeys(x for x in ref_ids if x):
        pc = (cards_by_id or {}).get(rid)
        if isinstance(pc, dict) and not pc.get("is_gate") and rid != rmap.ROOT:
            parent_objs.append(pc)
    # An umbrella card (a decision list, a version's total card) collects what all its children delivered. A child that
    # has a delivery of its own is verified against that; taking the umbrella's vendors as well left TON-2111 with 13 of
    # 16 checkers "same vendor as the author" for 14 hours (12-07). A child with no delivery of its own (a QA card cut
    # from the card that was built) still takes its parent's. What stands in for the umbrella is everything delivered
    # on the child, not its latest delivery alone: with a first version by one vendor and a fix by another, both are
    # the authors (before this the first one's vendor was sent to check its own work).
    own = own_delivery_vendors(c, roster)
    for pc in parent_objs:
        if own and (pc.get("label") or {}).get("actor") == "parent":
            vendors |= own
            continue
        for pv in (pc.get("built_vendor"), (agents.get(pc.get("built_by") or "") or {}).get("vendor")):
            if pv:
                vendors.add(pv)
        vendors |= comment_delivery_vendors(pc, roster)
        p_asg = pc.get("assignee") or ""
        p_av = pc.get("assignee_vendor") or (agents.get(p_asg) or {}).get("vendor")
        if p_av and not p_asg.startswith("QA-"):
            if not (p_asg.startswith(FUNCTION_ROLES) and (pc.get("label") or {}).get("actor") == "parent" and vendors):
                vendors.add(p_av)
    return vendors


def build_card_lookup(cards: list[dict], state: dict | None = None, roster: dict | None = None) -> dict[str, dict]:
    """Lookup map across open cards, cached state cards and recently closed cards, with built_vendor pre-filled."""
    agents = (roster or {}).get("agents") or {}
    out: dict[str, dict] = {}
    for g in (state or {}).get("gone") or []:
        if isinstance(g, dict) and g.get("id"):
            out[g["id"]] = g
    for cid, old in ((state or {}).get("cards") or {}).items():
        if isinstance(old, dict):
            out[cid] = dict(old, id=cid)
    for c in cards:
        if "built_by" not in c:
            built = next((r["agent"] for r in reversed(c.get("runs") or []) if r["agent"].startswith(BUILDERS + LIGHT_BUILDERS + STANDBY) and r["status"] not in ACTIVE_RUN), None)
            c["built_by"] = built
            c["built_vendor"] = (agents.get(built) or {}).get("vendor") if built else c.get("built_vendor")
        out[c["id"]] = c
    return out


def card_decisions(c: dict, decisions: list[dict], top: int = 4) -> list[str]:
    """What the owner recently decided about this card: the decisions that name it, newest last. The judge reads one
    card at a time; his answers are given in the chat or on the owner's list, so 5 of the 35 cards in his lane on
    12-07 asked him again for something he had already answered. Only decisions that name the card: a decision about
    "WinBox" does not answer every card that runs there."""
    pat = re.compile(r"(?<![A-Za-z0-9])%s(?![0-9])" % re.escape(c["id"]), re.I)
    return [x for x in (for_judge(d["text"], d["blob"]) for d in decisions if pat.search(d["blob"])) if x][-top:]


SECRET_WORDS = re.compile(r"密码|口令|密钥|私钥|验证码|认证码|邀请码|配对码|PIN|passcode|订阅(?:地址|链接)|分享链接|token|secret|passw|api[ _-]?key|cookie|证书指纹", re.I)


def for_judge(text: str, whole: str = "") -> str | None:
    """A decision as the judge's model may read it, or None when it may not. The ledger is the owner's own words: on
    12-07 it held an e-mail address and a line about a test account's password. A decision that speaks of a secret
    anywhere in its entry (`whole`), not only in the part shown, is left out; addresses and long strings are masked.
    So is every run of four or more digits that is not a card's or a PR's number: a short code needs no keyword next
    to it ("测试账号登录用 88888888"), and the judge needs no such number to say whose turn it is."""
    if SECRET_WORDS.search("%s %s" % (text or "", whole)):
        return None
    s = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[邮箱]", scrub(text))
    s = re.sub(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_+/=-]{24,}(?![A-Za-z0-9_-])", "[串]", s)
    return re.sub(r"(?<!TON-)(?<![#\d])\d{4,}", "[数]", s)[:120]


AUTO_GATE_BOT_RE = re.compile(r"auto-gate-bot|全自动无人值守门禁|老板已授权免点批直通|免人工点批直通放行|直通放行\s*TON-")


def active_ledger_decisions(t: dt.datetime, ledger_file: Path | None = None, hours: float | None = None) -> list[dict]:
    """Read active `decision` entries added to LEDGER.json within the last 6 hours (or `hours`)."""
    raw = load_json(ledger_file or LEDGER_FILE, None)
    if not raw:
        return []
    candidates: list[tuple[dict, str]] = []
    if isinstance(raw, list):
        candidates = [(x, "") for x in raw if isinstance(x, dict)]
    elif isinstance(raw, dict):
        for k in ("entries", "items", "decisions", "records", "ledger"):
            val = raw.get(k)
            if isinstance(val, list):
                candidates += [(x, "decision" if k == "decisions" else "") for x in val if isinstance(x, dict)]
        if not candidates:
            candidates = [(v, "") for v in raw.values() if isinstance(v, dict)]
    out = []
    for e, default_kind in candidates:
        kind = str(e.get("kind") or e.get("type") or e.get("category") or default_kind or "").strip().lower()
        if kind not in ("decision", "decisions"):
            continue
        st = str(e.get("status") or e.get("state") or "").strip().lower()
        is_active = (st == "active") if st else (bool(e.get("active", True)) and not e.get("superseded_by") and not e.get("archived"))
        if not is_active:
            continue
        dts = parse_any_ts(e.get("ts") or e.get("at") or e.get("created_at") or e.get("updated_at"))
        if not dts:
            continue
        age_s = (t - dts).total_seconds()
        if not (-300 <= age_s <= (hours or LEDGER_WINDOW_HOURS) * 3600):
            continue
        parts = [str(e.get(f) or "") for f in ("id", "title", "text", "decision", "summary", "content", "note", "scope", "body", "detail", "quote")]
        for lf in ("tags", "cards", "keywords", "devices", "targets"):
            if isinstance(e.get(lf), list):
                parts += [str(x) for x in e[lf] if x]
            elif isinstance(e.get(lf), str):
                parts.append(e[lf])
        blob = " ".join(p for p in parts if p).strip()
        if blob and not AUTO_GATE_BOT_RE.search(blob):
            summary = str(e.get("decision") or e.get("text") or e.get("summary") or e.get("title") or e.get("content") or blob).strip()
            out.append({"ts": dts, "blob": blob, "text": summary})
    out.sort(key=lambda x: x["ts"])
    return out


def _device_hits(blob: str, needs: str = "", caps: list | tuple = ()) -> set[str]:
    hits: set[str] = set()
    for name, pat, need_keys, cap_keys in LEDGER_DEVICE_GROUPS:
        if pat.search(blob) or (needs and needs in need_keys) or any(cp in cap_keys for cp in caps):
            hits.add(name)
    return hits


def invalidate_by_ledger(cards: list[dict], state: dict, t: dt.datetime, ledger_file: Path | None = None, store=None) -> list[dict]:
    """Invalidate stale cached judgments on owner/blocked cards when a newer active decision in LEDGER.json (last 6h)
    mentions the card ID (TON-xxxx) or a matching device keyword (winbox, duo, 骁龙, zenbook, 平板, etc.)."""
    decisions = active_ledger_decisions(t, ledger_file=ledger_file)
    if not decisions:
        return []
    prev_cards = state.get("cards") or {}
    events = []
    for c in cards:
        cid = c["id"]
        old = prev_cards.get(cid)
        if not isinstance(old, dict):
            continue
        old_lab = old.get("label") or {}
        is_waiting_gate = (
            c.get("status") == "blocked"
            or old_lab.get("actor") == "owner"
            or bool((old.get("proposal") or {}).get("blocked"))
            or (old.get("check") or {}).get("verdict") == "hold"
        )
        if not is_waiting_gate:
            continue
        judged_at = parse_any_ts(old_lab.get("at") or old.get("at"))
        unblocked_at = parse_any_ts(old.get("ledger_unblocked_at"))
        floor_ts = max((x for x in (judged_at, unblocked_at) if x is not None), default=None)
        c_blob = " ".join([
            c.get("title") or "", c.get("desc") or "",
            " ".join(x.get("text") or "" for x in (c.get("comments") or [])),
            old_lab.get("next_action") or "", old_lab.get("evidence") or "",
            str((old.get("proposal") or {}).get("blocked") or ""),
        ])
        c_devs = _device_hits(c_blob, old_lab.get("needs") or "", old_lab.get("caps") or ())
        matched = []
        id_pat = re.compile(r"(?<![A-Za-z0-9])%s(?![0-9])" % re.escape(cid), re.I)
        for d in decisions:
            if floor_ts and d["ts"] <= floor_ts:
                continue
            if id_pat.search(d["blob"]) or (c_devs and (c_devs & _device_hits(d["blob"]))):
                matched.append(d)
        if not matched:
            continue
        latest = matched[-1]
        old["fp"] = None
        old["proposal"] = None
        old["check"] = None
        old["ledger_unblocked_at"] = c["ledger_unblocked_at"] = stamp(latest["ts"])
        note = "负责人最新拍板（%s）：%s" % (stamp(latest["ts"])[5:16].replace("T", " "), scrub(latest["text"])[:140])
        base_facts = c.get("facts") or ""
        if note not in base_facts:
            c["facts"] = note if not base_facts or base_facts == "（卡里没提到可查的 PR 或卡片）" else (base_facts + "；" + note)
        if store is not None:
            store.release(cid, t)
            events.append(store.audit("ledger_unblock", t, cid, note=scrub(latest["text"])[:120]))
        else:
            events.append({"kind": "ledger_unblock", "card": cid, "note": scrub(latest["text"])[:120]})
    return events


def machine_fits(m: dict, platform: str, must_run: bool, caps: list[str] | tuple = ()) -> bool:
    """The machine has every capability the step needs. When the step names capabilities they decide (the tablet hangs on a Mac);
    the platform word only decides for steps that name none and must really run there."""
    if any(x not in (m.get("caps") or []) for x in caps):
        return False
    return bool(caps) or not must_run or platform == "any" or platform in (m.get("platforms") or [])


def named_machine(c: dict, fleet: dict) -> str | None:
    """A machine the next step names outright (「在 tonii 上实跑」). A rule, not a model call."""
    text = c["label"]["next_action"]
    return next((mid for mid, pat in MACHINE_WORDS if mid in fleet["machines"] and re.search(pat, text)), None)


STAGE_BUILD, STAGE_RUN = "分段·出包", "分段·实测"


def stage_plan(caps: list[str] | tuple, fleet: dict):
    """None: one machine has everything the step needs. A list of two groups: the package is made on one machine and run on
    another. A string: why it cannot be done at all. Machines are not asked to grow capabilities; the work is cut to fit them."""
    caps = sorted(set(caps))
    ms = list(fleet["machines"].values())
    has = lambda group: any(all(x in (m.get("caps") or []) for x in group) for m in ms)
    if not caps or has(caps):
        return None
    missing = [x for x in caps if not has([x])]
    if missing:
        return "%s：%s" % (NO_MACHINE, "、".join(missing))
    build, run = [x for x in caps if x in BUILD_CAPS], [x for x in caps if x not in BUILD_CAPS]
    if build and run and has(build) and has(run):
        return [build, run]
    return "没有一台机器同时具备 %s，也分不成出包和实测两段" % "、".join(caps)


def stage_index(c: dict) -> tuple[int, dict | None]:
    """Which segment is due, read from the lease history and the card: 1 only when the last settled lease was the packaging
    segment, it really ran, and its agent left a package with a SHA-256 on the card afterwards. Anything else starts at 0."""
    hist = c.get("tries") or []
    if not hist or hist[-1]["work"] != STAGE_BUILD or hist[-1]["state"] != "done" or str(hist[-1].get("reason") or "").startswith(("空跑", REFUSED_WORD)):
        return 0, None
    l = hist[-1]
    for x in reversed(c["comments"]):
        m = re.search(r"\b[0-9a-f]{64}\b", x["text"])
        if x["by"] == l["agent"] and x["at"] >= (l["issued_at"] or "")[:16] and m:
            return 1, {"by": l["agent"], "sha": m.group(0)}
    return 0, None


def exploring(c: dict) -> bool:
    """One ordinary, low-risk step in ten goes to a model the record knows too little about in that field, so the record
    can grow. Never a hard step, never security, never anything that passes production, the release gate or the owner."""
    lab = c.get("label") or {}
    if lab.get("difficulty") == "hard" or lab.get("work") == "security" or any(x != "agent" for x in lab.get("exits") or []):
        return False
    return int(hashlib.sha1((c["id"] + stamp()[:10]).encode()).hexdigest(), 16) % 10 == 0


def tier_of(a: dict) -> int:
    """How strong the agent's model is: 1 cheap and quick, 2 standard, 3 the strongest. The model is fixed per agent, so
    choosing the model for a step means choosing the agent."""
    model = (a.get("model") or "").lower()
    if re.search(r"terra|hydrogen|hy4|hunyuan|flash|grok|haiku", model):
        return 1
    return 3 if re.search(r"astra|opus|carbon|fable", model) else 2


def tier_rank(a: dict, want: int) -> tuple:
    """Exactly the wanted strength first, then stronger, and weaker last."""
    gap = tier_of(a) - want
    return (0 if gap == 0 else 1 if gap > 0 else 2, abs(gap))


def standby_card(c: dict, tier: int, staged: bool) -> bool:
    """Small and ordinary enough for a standby seat: a build step, documents, tests or a routine fix, no desktop work."""
    lab = c["label"]
    return bool(not staged and tier <= 2 and lab["actor"] == "agent_build" and lab.get("work") in STANDBY_WORK
                and not set(lab.get("caps") or ()) & GUI_CAPS)


def standby_open(c: dict, quota: dict, tier: int, staged: bool) -> bool:
    """The last tier: the allocation is current, none of the three main vendors may take work, and the card is small and
    ordinary enough to go to a standby seat. Whatever comes out is a PR for another vendor to verify."""
    return bool(quota["fresh"] and quota["open"] and not MAIN_FAMILIES & set(quota["open"]) and standby_card(c, tier, staged))


def offpeak(t: dt.datetime) -> bool:
    """Inside MiniMax's off-peak window (UTC hours OFFPEAK_UTC[0] to OFFPEAK_UTC[1], across midnight)."""
    return t.hour >= OFFPEAK_UTC[0] or t.hour < OFFPEAK_UTC[1]


def night_families(roster: dict, t: dt.datetime) -> list:
    """Families with a half-price seat online right now: none outside the window."""
    if not offpeak(t):
        return []
    return sorted({FAMILY.get(a.get("vendor") or "") for a in roster["agents"].values() if a.get("offpeak") and a.get("online")} - {None, ""})


def spare_families(quota: dict) -> set:
    """Quota first (owner 12-07): families the allocation has open, other than the three strong ones, that have used less
    than every open strong family, and less than SPARE_MAX_PCT. Unknown numbers count for nothing: no figure, no spare
    family. CodeBuddy never: it stays behind the owner's stop. At night a family with half-price seats is spare on its own
    figure alone (night_only)."""
    if not quota.get("fresh"):
        return set()
    return day_spare(quota) | night_only(quota)


def day_spare(quota: dict) -> set:
    ref = [f for f in SPARE_REF if f in quota["open"]] or [f for f in MAIN_FAMILIES if f in quota["open"]]   # strong three all stopped: measure against the cheaper main family still open
    mains = [family_used_pct(quota, f) for f in ref]
    if not quota.get("fresh") or not mains or any(p is None for p in mains):
        return set()
    return {f for f in quota["open"] if f not in ref and f not in SPARE_REF and f != "CodeBuddy"
            for p in [family_used_pct(quota, f)] if p is not None and p < SPARE_MAX_PCT and p < min(mains)}


def night_only(quota: dict) -> set:
    """Families spare only because it is night and their half-price seats are online (quota["night"], set each round):
    half price beats any other family's room. Only those seats take the work: the same family's full-price seats do not."""
    if not quota.get("fresh"):
        return set()
    return {f for f in quota.get("night") or () if f in quota["open"] and f not in SPARE_REF and f != "CodeBuddy"
            for p in [family_used_pct(quota, f)] if p is not None and p < SPARE_MAX_PCT} - day_spare(quota)


def half_price(a: dict, quota: dict) -> bool:
    """This seat's work counts at half price right now."""
    return bool(a.get("offpeak") and FAMILY.get(a.get("vendor") or "") in (quota.get("night") or ()))


def spare_seat_ok(a: dict, quota: dict) -> bool:
    """A family spare only at night lends only its half-price seats."""
    return FAMILY.get(a.get("vendor") or "") not in night_only(quota) or half_price(a, quota)


def spare_builder(n: str, a: dict, spare_fams: set, dom: str, d: str) -> bool:
    """A Builder- seat of a cheaper family with room to spare (MiniMax) that may take spare work like a standby seat."""
    return bool(n.startswith("Builder-") and FAMILY.get(a.get("vendor") or "") in spare_fams and spare_fit(a, dom, d))


def spare_fit(a: dict, dom: str, d: str) -> bool:
    """A seat may take spare work: its model passed its own graded tasks, it has no poor record in this field of work
    and no runtime fault on its machine."""
    fam = FAMILY.get(a.get("vendor") or "")
    return bool(intel.base(a.get("model") or "") in PASSED and not model_fit.poor(model_fit.evidence(FIT, a, dom, d))
                and not (RUNTIMES.get((a.get("machine"), fam)) or {}).get("fault"))


def spare_open(c: dict, quota: dict, tier: int, staged: bool) -> bool:
    """While main vendors may still take work but a standby family has more room left than all of them, that family's
    passed standby seats take this card first, under the standby tier's rules (PR only, another vendor verifies)."""
    return bool(spare_families(quota) and standby_card(c, tier, staged))


def routing_difficulty(c: dict, kind: str) -> str:
    lab = c.get("label") or {}
    d = lab.get("difficulty")
    if d == "hard" or lab.get("work") == "security":
        return "hard"
    failures = 0
    for attempt in reversed(c.get("tries") or []):
        if attempt.get("work") != kind:
            continue
        reason = attempt.get("reason") or ""
        if (attempt["state"] == "failed" and intel.fault_kind(reason) == "task") or reason.startswith("空跑"):
            failures += 1
            if failures == 2:
                return "hard"
        elif attempt["state"] == "done" and not reason:
            break
    return d if d in DIFFICULTY else "normal"


def propose(c: dict, roster: dict, fleet: dict, quota: dict, load: dict, avoid: frozenset = frozenset(), holds: dict | None = None,
            cards_by_id: dict | None = None, t: dt.datetime | None = None) -> dict | None:
    """Hard rules only. Returns the proposal, or a dict with `blocked` saying which rule left nobody."""
    lab = c["label"]
    agents = roster["agents"]
    kind = "验收" if lab["actor"] == "agent_qa" else "继续做"
    if planner.SOAK_GARBAGE.search(c.get("title") or ""):
        return {"blocked": "低效占机长测（负责人拍板禁派）", "kind": kind}
    if c.get("active") or any(r.get("status") in ACTIVE_RUN for r in c.get("runs") or []):
        return {"blocked": "已有任务在跑", "kind": kind}
    now_t = t or now()
    wait = wakeup_not_before(c, now_t)
    if wait:
        return _time_gate_block(wait, now_t, kind)
    want = named_machine(c, fleet)
    mname = lambda mid: fleet["machines"][mid]["name"]
    caps = list(lab.get("caps") or ())
    if want and want in fleet["machines"]:
        wm = fleet["machines"][want]
        needs_win_gui = want == "tonii" and bool(re.search(r"前台|桌面|WinUI|--capture|窗口", "%s %s" % (lab.get("next_action") or "", c.get("title") or ""), re.I))
        if needs_win_gui and "desktop-ui" not in caps:
            caps.append("desktop-ui")
        want_unusable = (
            "@" + want in avoid
            or (bool(caps) and not machine_fits(wm, lab["platform"], lab["must_run"], caps))
            or any(x in (wm.get("busy") or []) for x in caps)
            or (wm.get("owner_in_use") and is_heavy_build(c))
        )
        if want_unusable and any(
            mid != want and "@" + mid not in avoid and machine_fits(om, lab["platform"], lab["must_run"], caps)
            and not any(x in (om.get("busy") or []) for x in caps)
            for mid, om in fleet["machines"].items()
        ):
            want = None
    plan = stage_plan(caps, fleet)
    if isinstance(plan, str):
        return {"blocked": plan, "kind": kind}
    stage = None
    if plan:                                                # no machine has it all: package on one, run on another
        i, art = stage_index(c)
        stage = {"i": i, "n": len(plan), "caps": plan[i], "artifact": art}
        caps, want = plan[i], None
    difficulty = routing_difficulty(c, (STAGE_BUILD if stage["i"] == 0 else STAGE_RUN) if stage else kind)
    tier = DIFFICULTY[difficulty]
    role = "hard" if tier >= 3 else "light" if tier <= 1 else WORK_ROLE.get(lab.get("work"), "engineering")
    standby = standby_open(c, quota, tier, bool(stage)) and not any(not n.startswith("@") for n in avoid)
    kept = bool((c.get("metadata") or {}).get("core.pin_agent") or c.get("built_by") or set(lab.get("exits") or ()) - {"agent"}
                or (c.get("assignee") and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(c["assignee"]), lab.get("next_action") or "")))
    fresh = (c.get("status") == "todo" and not c.get("runs")
             and not any(x.get("by") == c.get("assignee") for x in c.get("comments") or []))
    spare = (not standby and fresh and not kept and spare_open(c, quota, tier, bool(stage))     # pinned, named, started or built by someone: stays theirs
             and not any(not n.startswith("@") for n in avoid))
    spare_fams = spare_families(quota) if spare else set()
    heavy_build = is_heavy_build(c)
    apple_only = not stage and needs_apple_affinity(c) and not (want and is_pure_windows(fleet["machines"].get(want) or {}))
    windows_only = not stage and needs_windows_affinity(c) and not (want and not is_windows_machine(fleet["machines"].get(want) or {}))
    if lab["actor"] == "agent_qa" and (c.get("metadata") or {}).get("core.standby"):
        tier = 3                                            # prefer a stronger independent verifier within the allowed effort
    fit_d = difficulty

    def ok(name: str) -> str | None:
        a = agents.get(name)
        if not a or not a["machine"]:
            return "不在登记表里"
        m = fleet["machines"][a["machine"]]
        if not a["online"]:
            return "运行环境不在线"
        if name == "Reviewer-Kimi" or a["vendor"] == "codebuddy":
            return "负责人拍板不派"                    # CodeBuddy stays stopped until the owner lifts it
        if not quota["fresh"]:
            return "额度记录不是最新的，不放行"        # owner rule 12-06: unknown or stale quota never passes
        if FAMILY.get(a["vendor"] or "") not in quota["open"]:
            return "厂商额度停派"                      # also what an unknown vendor gets
        if (fresh and not kept and not is_urgent_mainline_card(c)
                and serves_key(c) in ("2.0", "LC", "support:special")
                and fit_d != "hard" and lab.get("work") not in ("security", "frontend")
                and FAMILY.get(a["vendor"] or "") in STRONG_FAMILIES
                and (family_used_pct(quota, a["vendor"]) or 0) >= FLAGSHIP_RESERVE_PCT
                and any(FAMILY.get(v) in quota["open"] and (family_used_pct(quota, v) or 100) < FLAGSHIP_RESERVE_PCT
                        for v in ("minimax", "grok", "antigravity", "antigravity_claude"))):
            return "主力额度紧缺（≥85%），保留给 1.3/1.5 主线与真实缺陷"
        hit = (FAULT_HOLDS.get("vendor:%s" % FAMILY.get(a["vendor"] or "")) or FAULT_HOLDS.get("model:%s" % a["model"])
               or FAULT_HOLDS.get("runtime:%s/%s" % (a["machine"], a["vendor"])))
        if hit:
            return {"quota": "厂商额度刚耗尽，等额度表更新", "model": "这个型号暂时不可用", "login": "这台机器上的登录失效"}[hit["kind"]]
        if name in avoid:
            return "刚在这张卡上没做成"
        if fit_d != "hard" and model_fit.reserved(a):
            return "该工位只接疑难或两次任务失败后的升级单"
        if "@" + a["machine"] in avoid:
            return "这台机器上刚回了做不了"
        if name in (holds or {}):
            return "连续起不来，暂停到 %s" % (holds[name].get("hold_until") or "")[11:16]
        cli = CLIENT_BY_VENDOR.get(a["vendor"] or "") or ("agy" if str(a.get("vendor") or "").startswith("antigravity_") else None)
        until = CLIENT_YIELDS.get("%s:%s" % (a["machine"], cli))
        if until:
            return "这台机器上这家的客户端在等空档更新，到 %s 前不派新活" % until[11:16]
        if apple_only and is_pure_windows(m):
            return "机器不具备该平台或能力"
        if windows_only and not is_windows_machine(m):
            return "机器不具备该平台或能力"
        if not machine_fits(m, lab["platform"], lab["must_run"], caps) and not (want == a["machine"] and not caps):
            return "机器不具备该平台或能力"        # the step names this very machine and asks for nothing it lacks (install aapt on Studio): the platform word (android) says what the tool is for, not where it runs
        busy = [x for x in caps if x in (m.get("busy") or [])]
        if busy:
            return (m.get("reserved") or {}).get(busy[0]) or "机器上的" + BUSY_WHY.get(busy[0], "能力暂时用不了")   # the VM slots free up by themselves; a locked tablet goes to the owner's list
        running_now = (load.get("running") or {}).get(name, 0)
        if heavy_build and (running_now >= 1 or (a["max"] > 1 and load["agent"].get(name, 0) >= 1)):
            return "工位已有在跑任务，重卡不叠派"
        if load["agent"].get(name, 0) >= a["max"]:
            return "agent 已满"
        if load["machine"].get(a["machine"], 0) >= (m.get("wip") or 99):
            return "机器并发已满"
        if name.startswith(STANDBY) and intel.base(a["model"]) not in PASSED:
            return "备用工位的型号没过分级真题"
        return None

    def why_nobody(names: tuple, but: str) -> str:
        reasons: dict[str, int] = {}
        for n in agents:
            if n.startswith(names) and n != but:
                w = ok(n)
                if w:
                    reasons[w] = reasons.get(w, 0) + 1
        return "、".join("%s×%d" % kv for kv in sorted(reasons.items(), key=lambda kv: -kv[1])[:3])

    reroute = None
    packaging = bool(stage) and stage["i"] == 0
    running = bool(stage) and stage["i"] == 1
    if lab["actor"] == "agent_build" or packaging:
        name = c["assignee"]
        unassigned = name not in agents
        why = "卡没有指派给 agent" if unassigned else ok(name)
        if name.startswith(NEVER_DISPATCH):
            return {"blocked": "%s：职能角色，不由程序派工" % name, "kind": kind}
        if why and name.startswith(FUNCTION_ROLES) and why != "机器不具备该平台或能力":
            return {"blocked": "%s：%s" % (name, why), "kind": kind}      # busy, offline, out of quota: the role will be back. A step its machine cannot run at all
                                                                          # (12-07: an architect on Windows holding a card whose next step is Xcode and a Mac VM) waits for nobody:
                                                                          # a builder that can run it is asked by comment, the card stays in the role's name
        if not why and want and agents[name]["machine"] != want:
            why = "下一步点名要在%s上做，它在%s" % (mname(want), mname(agents[name]["machine"]))
        wait_min = NOBODY_MIN if name == "无" else PICKUP_HOURS * 60
        idle_min = c["idle_min"] if c.get("idle_min") is not None else (c.get("idle_hours") or 0) * 60
        if unassigned and idle_min < wait_min and not stage and not planner.plan_of(c["metadata"]):   # a card the program opened is meant to be picked up now
            return {"blocked": "%s：卡没有指派给 agent，闲置满 %s后程序挑人接" % (name, "%d 分钟" % wait_min if wait_min < 60 else "%d 小时" % (wait_min // 60)), "kind": kind}
        dom, trying = lab.get("work") or "engineering", exploring(c)
        names = BUILDERS + (LIGHT_BUILDERS if fit_d == "light" else ()) + (("QA-",) if running else ()) + (STANDBY if standby or spare else ())

        def spare_seat(n: str) -> bool:
            """A standby seat, or a builder of a cheaper main family (MiniMax), of a family with room to spare, free now,
            whose model passed its graded tasks and has no poor record in this field of work and no runtime fault on its
            machine (ok() checks the rest)."""
            a = agents[n]
            fam = FAMILY.get(a.get("vendor") or "")
            return bool(spare and (n.startswith(STANDBY) or spare_builder(n, a, spare_fams, dom, fit_d)) and fam in spare_fams and not ok(n)
                        and (not want or a["machine"] == want) and spare_fit(a, dom, fit_d) and spare_seat_ok(a, quota))
        if why and not unassigned and fit_d != "hard" and model_fit.reserved(agents[name]) and (
                c.get("metadata", {}).get("core.pin_agent") or set(lab.get("exits") or ()) - {"agent"} or
                re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(name), lab.get("next_action") or "")):
            return {"blocked": "%s：%s" % (name, why), "kind": kind}
        if (not why and not unassigned and not name.startswith(FUNCTION_ROLES) and c.get("status") == "todo"
                and not c.get("runs") and not any(x.get("by") == name for x in c.get("comments") or [])):
            current = agents[name]
            if (not stage and not c.get("built_by") and not c.get("metadata", {}).get("core.pin_agent")
                    and not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(name), lab.get("next_action") or "")
                    and not set(lab.get("exits") or ()) - {"agent"}
                    ):
                eligible = [n for n in agents if n.startswith(names) and n != name and not ok(n)
                            and (not want or agents[n]["machine"] == want)
                            and model_fit.effort(agents[n])
                            and model_fit.rank(FIT, agents[n], dom, fit_d) < model_fit.rank(FIT, current, dom, fit_d)
                            and ((fit_d == "hard" and model_fit.effort(current) in ("low","medium") and model_fit.effort(agents[n]) in ("high","xhigh","max","ultra") and tier_of(agents[n]) >= tier_of(current))
                                 or (fit_d != "hard" and (fit_d == "light" or model_fit.effort(agents[n]) == "high" or model_fit.proven(model_fit.evidence(FIT, agents[n], dom, fit_d)))))
                            and (agents[n]["vendor"] == current["vendor"] or (family_used_pct(quota, agents[n].get("vendor")) or 0) < QUOTA_SCARCE_PCT)
                            and model_fit.rank(FIT, agents[n], dom, fit_d)[0] == 0]
                if eligible and model_fit.effort(current):
                    why = "新单按下一步难度匹配推理档位"
                if (spare and why in (None, "新单按下一步难度匹配推理档位") and not name.startswith(STANDBY)
                        and FAMILY.get(current.get("vendor") or "") not in spare_fams and any(spare_seat(n) for n in agents if n != name)):
                    why = NIGHT_WHY if any(spare_seat(n) and half_price(agents[n], quota) for n in agents if n != name) else SPARE_WHY
            asg_pct = family_used_pct(quota, agents[name].get("vendor"))
            if fit_d != "hard" and asg_pct is not None and asg_pct >= QUOTA_SCARCE_PCT:
                alt = [n for n in agents if n.startswith(names) and n != name and not ok(n) and (not want or agents[n]["machine"] == want)
                       and (lambda p: p is not None and p <= QUOTA_AMPLE_PCT)(family_used_pct(quota, agents[n].get("vendor")))
                       and is_proven_candidate(agents[n], dom, quota)
                       and model_fit.rank(FIT, agents[n], dom, fit_d) <= model_fit.rank(FIT, current, dom, fit_d)]
                if alt and not why:
                    why = "首选厂商额度已用 %d%%，改由高余量工位接单" % round(asg_pct)
        if why and why not in ("额度记录不是最新的，不放行", "agent 已满", "机器并发已满"):
            # the assignee cannot do it (wrong machine, offline, out of quota, keeps failing, heavy WIP=1, nobody assigned): a builder that can, takes it
            vendor = c["assignee_vendor"]
            pool = [n for n in agents if n.startswith(names) and n != name and not ok(n) and (not want or agents[n]["machine"] == want)]
            legacy_dom = intel.domain(None, lab.get("work"), difficulty)
            band = lambda n: model_fit.band(FIT, agents[n], dom, fit_d) if model_fit.effort(agents[n]) else intel.band(BANDS, agents[n]["model"], agents[n].get("effort"), legacy_dom)
            strong_first = lambda n: (0 if FAMILY.get(agents[n].get("vendor") or "") in STRONG_FAMILIES else 1) if difficulty == "hard" else 0
            pool.sort(key=lambda n: (0 if n == c.get("built_by") and not running else 1,       # whoever built it last carries on
                                     (tier_rank(agents[n], tier), strong_first(n)) if fit_d == "hard" else (),
                                     model_fit.rank(FIT, agents[n], dom, fit_d),
                                     (0 if band(n) == 1 else 1) if trying else band(n), tier_rank(agents[n], tier),
                                     strong_first(n),
                                     (agents[n]["vendor"] == vendor) if running else (agents[n]["vendor"] != vendor),
                                     vendor_rank(quota, agents[n]["vendor"], role),
                                     load["machine"].get(agents[n]["machine"], 0), load["agent"].get(n, 0), n))
            if not c.get("built_by") or pool[:1] != [c.get("built_by")] or running:
                if why == "新单按下一步难度匹配推理档位":
                    pool = [n for n in pool if n in eligible]
                if fit_d != "hard":
                    pool = model_fit.order(FIT, pool, agents, dom, fit_d)
                pool = apply_quota_headroom(pool, agents, quota, load, dom, role, tier, fit_d)
                if spare:
                    first = sorted((n for n in pool if spare_seat(n)), key=lambda n: not half_price(agents[n], quota))   # stable: half price first
                    pool = first + [n for n in pool if n not in first]
            if pool:
                reroute = "%s：%s" % (name, why)
                cands = pool
            else:
                others = why_nobody(names, name)
                return {"blocked": "%s：%s%s" % (name, why, "；别的 agent 也接不了（%s）" % others if others else ""), "kind": kind,
                        **({"stage": stage} if stage else {})}
        elif why:
            return {"blocked": "%s：%s" % (name, why), "kind": kind}
        else:
            cands = [name]
    else:
        author_vendors = qa_author_vendors(c, roster, cards_by_id)
        mentioned = [n for n in agents if any("[@%s]" % n in x["text"] for x in c["comments"][-1:])]
        mentioned += [n for n in agents if n not in mentioned and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(n), lab["next_action"])]   # the next step names who should verify
        pool = [n for n in agents if n.startswith("QA-")]
        cands, reasons = [], {}
        for n in dict.fromkeys(mentioned + pool):
            why = "和作者同厂商" if same_author_brand(agents[n]["vendor"], author_vendors) else ok(n)
            if not why and "vendor:" + (author_brand(agents[n].get("vendor")) or "") in avoid:
                why = "这个厂商刚在这张卡上以同厂为由退过单"      # its own word, kept for as long as the card is open
            if why:
                reasons[why] = reasons.get(why, 0) + 1
            else:
                cands.append(n)
        if not cands:
            return {"blocked": "没有合格的验收 agent（%s）" % "、".join("%s×%d" % kv for kv in reasons.items()), "kind": kind, **({"stage": stage} if stage else {})}
        named = [n for n in cands if n in mentioned]
        if named:
            cands = named
        else:
            qa_role = "security" if lab.get("work") == "security" else "reviewer"

            def cap_group(n: str) -> tuple:
                a = agents[n]
                m = fleet["machines"][a["machine"]]
                on_platform = lab["platform"] != "any" and lab["platform"] in (m.get("platforms") or [])
                return (0 if a["machine"] == want else 1, 0 if on_platform else 1)

            def rank(n: str):
                a = agents[n]
                strong_qa = (0 if FAMILY.get(a.get("vendor") or "") in STRONG_FAMILIES else 1) if difficulty == "hard" else 0
                return (*cap_group(n), (tier_rank(a, tier), strong_qa) if fit_d == "hard" else (),
                        model_fit.rank(FIT, a, "verify", fit_d),
                        intel.band(BANDS, a["model"], a.get("effort"), "verify") if not model_fit.effort(a) else 1, tier_rank(a, tier),
                        strong_qa, vendor_rank(quota, a["vendor"], qa_role),
                        load["machine"].get(a["machine"], 0), load["agent"].get(n, 0), n)

            cands.sort(key=rank)
            best_grp = cap_group(cands[0])
            same_cap = [n for n in cands if cap_group(n) == best_grp]
            rest_cap = [n for n in cands if cap_group(n) != best_grp]
            if fit_d != "hard":
                same_cap = model_fit.order(FIT, same_cap, agents, "verify", fit_d)
            same_cap = apply_quota_headroom(same_cap, agents, quota, load, "verify", qa_role, tier, fit_d)
            spare_qa = (spare_families(quota) if fit_d != "hard" and qa_role != "security" and lab.get("work") != "frontend"
                        and not (c.get("metadata") or {}).get("core.standby")      # built by a standby/spare seat: the stronger verifier it was raised to stays first
                        and not set(lab.get("caps") or ()) & GUI_CAPS and not any(not n.startswith("@") for n in avoid) else set())
            if spare_qa:                        # quota first: an ordinary check goes to the family with room to spare (never its own work: excluded above)
                first = sorted((n for n in same_cap if FAMILY.get(agents[n].get("vendor") or "") in spare_qa and spare_fit(agents[n], "verify", fit_d)
                                and spare_seat_ok(agents[n], quota)), key=lambda n: not half_price(agents[n], quota))
                same_cap = first + [n for n in same_cap if n not in first]
            cands = same_cap + rest_cap
    a = agents[cands[0]]
    p = {"agent": cands[0], "vendor": a["vendor"], "machine": a["machine"], "kind": kind, "tier": tier_of(a), "want_tier": tier}
    fit_dom = "verify" if running or kind == "验收" and not packaging else lab.get("work") or "engineering"
    p["model_fit"] = model_fit.describe(FIT, a, fit_dom, fit_d)
    p["model_fit"]["domain"] = intel.domain(kind, lab.get("work"), fit_d, cands[0])
    if cands[0].startswith(STANDBY) and kind == "继续做":
        p["standby"] = True
        if spare:
            p["spare"] = sorted(spare_fams)
    elif (spare and kind == "继续做" and spare_builder(cands[0], a, spare_fams, lab.get("work") or "engineering", fit_d)
          and spare_seat_ok(a, quota)):
        p.update(standby=True, spare=sorted(spare_fams))            # a spare hand-out to a cheaper builder: same rules, PR only, another vendor verifies
    if (p.get("spare") or kind == "验收") and half_price(a, quota):
        p["offpeak"] = True
    if reroute:
        p.update(reroute=reroute, squad=((fleet["machines"][a["machine"]].get("squad") or {}).get("name")))
    if stage:
        need = "、".join(CAPS[x].replace("要", "", 1) for x in (lab.get("caps") or ()))
        if packaging:
            p.update(kind=STAGE_BUILD, verb="做第 1 段（出包）", stage=stage, ask=(
                "%s。【分两段做 1/2】这一步要用到：%s。没有一台机器同时具备，所以你在本机只做到出包为止：%s构建出可安装的包，用 `multica issue comment add --attachment` 贴在本卡，"
                "评论最后一行写「产物：文件名｜提交：完整提交号｜SHA-256：…」。真机实测由程序交给有真机的机器做，你不用等，也不要自己判通过。只出测试用的候选包：不动正式签名钥匙，不发布，不碰生产。"
                % (lab["next_action"], need, "把代码改完后从你的分支" if lab["actor"] == "agent_build" else "不改代码，从待验的 PR 头")))
        else:
            art = stage["artifact"] or {}
            p.update(kind=STAGE_RUN, verb="做第 2 段（实测）", stage=stage, ask=(
                "【分两段做 2/2】包在本卡 %s 的评论附件里（SHA-256 以 %s 开头）。用 `multica attachment` 取下来，先核对 SHA-256，再在本机接着的真机或环境上装上实测：%s。"
                "把命令、退出码、关键数字或截图贴回本卡，写清通过还是没通过；没通过写清现象，程序会交回开发。不要自己重新构建。设备锁屏或弹系统授权时停下并在卡上说明，不要解锁、不要绕过。"
                % (art.get("by"), (art.get("sha") or "")[:12], lab["next_action"])))
    return p


HOLD_WORDS = {"dependency": "等前置", "already_done": "已经做完", "not_agent_work": "agent 做不了"}
OWNER_SAID = re.compile(r"负责人(?!已拍板|已授权|已确认|之前|此前)|本人|他的|她的|私人|钥匙串密码|桌面(?!端|版|应用|客户端|程序|环境|窗口|组件|截图|对比)")
OWNER_EXPLICIT_WAIT = re.compile(r"(?:等|需|要|请|由|缺|只能(?:由)?|只有)\s*负责人|负责人(?:本人|亲自|到场|操作|解锁|登录|插)|钥匙串密码|私人|他的|她的|本人|桌面(?!端|版|应用|客户端|程序|环境|窗口|组件|截图|对比)")
OWNER_ACTION = re.compile(
    r"(?:输入|填写|提供)\s*(?:Apple\s*ID\s*(?:的)?密码|(?:短信|两步)验证码)"
    r"|登录\s*个人(?:账|帐)号|(?:用|使用)\s*个人银行卡(?:付款|支付)|^\s*付款[。.!！]?\s*$"
    r"|(?:等待|需要|完成|进行|通过)\s*两步验证(?!界面|页面|文案)|^两步验证$", re.I)
UAC_ACTION = re.compile(r"(?:点(?:击)?|确认|批准|接受)\s*UAC|UAC\s*(?:确认|授权|批准)", re.I)
MAIN_SAID = re.compile(r"主会话|生产|签发|签名|发版|调度核心裁定|主会话裁定|补标合并")


def held_work_lane(c: dict, said: str) -> str | None:
    if OWNER_ACTION.search(said):
        return "owner"
    if UAC_ACTION.search(said):
        # The proposed worker's host can differ from the target of the admin step.
        for context in (said, c["label"].get("next_action"), c.get("title")):
            for machine, pattern in MACHINE_WORDS:
                if machine in ("tonii", "winbox", "zenbook") and re.search(pattern, context or "", re.I):
                    return "owner" if machine == "tonii" else "main_session"
        return "owner"
    if OWNER_SAID.search(said):
        if c["label"].get("actor") in ("agent_build", "agent_qa") and c["label"].get("needs") in (None, "none") and not OWNER_EXPLICIT_WAIT.search(said):
            return None
        return "owner"
    return "main_session" if MAIN_SAID.search(SAID_NOT.sub(" ", said)) else None      # "不碰生产" says the card stays clear of it


PRIV_DESKTOP = re.compile(r"tonii|5090|Session\s*1|已登录桌面|前台窗口|交互桌面", re.I)
PRIV_EXITS = {"prod", "release", "owner"}


def claims_privilege(lab: dict) -> bool:
    """Whether the judgment's own words name something only the main session can do: the production window, signing or release,
    the owner's logged-in desktop. "未触碰生产或签名" says the opposite and does not count."""
    text = SAID_NOT.sub(" ", " ".join(str(lab.get(k) or "") for k in ("evidence", "next_action", "held_quote")))
    return bool(MAIN_SAID.search(text) or UAC_ACTION.search(text) or PRIV_DESKTOP.search(text))


def release_unprivileged(cards: list[dict]) -> list[str]:
    """A card sent to the main session whose judgment names no privileged step, and whose remaining exits include no production
    window, release or owner, is ordinary seat work: it goes back to a build or QA seat (QA when the work is verifying), where
    the matcher then applies the usual rules (capabilities, another vendor verifies). The main session is a single queue of
    one person-sized window; everything that is not its own kept it from the 55 seats that were idle (12-08). A hold by the last
    check, a plan the program wrote and a failed judgment are left as they are."""
    freed = []
    for c in cards:
        lab = c.get("label") or {}
        if lab.get("actor") != "main_session" or lab.get("failed") or lab.get("held_by") or c["metadata"].get("core.hold"):
            continue
        if PRIV_EXITS & set(lab.get("exits") or ()) or claims_privilege(lab):
            continue
        c.setdefault("model_label", lab)
        c["label"] = dict(lab, actor="agent_qa" if lab.get("work") == "verify" else "agent_build", needs="none" if lab.get("needs") in ("prod", "infra", None) else lab.get("needs"),
                          released_from="main_session")
        freed.append(c["id"])
    return freed


def route_hold(c: dict) -> str | None:
    """A step the last check held is not agent work this round. The card moves to the queue its reason names, so the lists say
    who it really waits for and a finished one gets its closing look, instead of standing in an agent queue as if a seat
    could take it (12-07: five such cards, one waiting for the owner's own account, counted as agent work).
    The model's label and the check are kept: an unchanged card is not asked about again, a changed one is judged afresh.
    Closing still needs every hard condition of `closable`; this only says where to look."""
    p, k = c.get("proposal") or {}, c.get("check") or {}
    if not p.get("agent") or k.get("verdict") != "hold" or k.get("reason") not in HOLD_WORDS:
        return None
    said = k.get("evidence") or ""
    lane = {"dependency": "wait_dep", "already_done": "close"}.get(k["reason"]) or held_work_lane(c, said)
    if not lane:
        return None                                         # the quote does not say whose it is: left where it is, shown as held
    c.setdefault("model_label", c["label"])
    c["label"] = dict(c["label"], actor=lane, evidence=said or c["label"].get("evidence"), verbatim=True, held_by="last_check")
    if lane == "main_session":
        c["label"]["needs"] = "infra" if UAC_ACTION.search(said) else "prod"
    elif lane == "owner" and c["label"].get("needs") in (None, "none"):
        c["label"]["needs"] = "device_windows" if UAC_ACTION.search(said) else "other"
    c["proposal"] = {"blocked": "最后检查拦下（%s）：%s" % (HOLD_WORDS[k["reason"]], said), "kind": p.get("kind"), "checked_agent": p["agent"]}
    return lane


def last_check(c: dict, p: dict, fleet: dict) -> dict:
    raw, model = call_model(check_prompt(c, p, fleet))
    js = parse_obj(raw)
    hold = js.get("verdict") == "hold" and js.get("reason") in HOLD_CODES
    checked = verbatim(js.get("evidence"), squash(c["title"] + c["desc"] + "".join(x["text"] for x in c["comments"]) + c["facts"]))
    # a hold only counts with a quote that can be found in the card itself; no answer or no quote -> go.
    # Quoting the standing rules proves nothing about this card (seen live: a build step held with the cross-vendor QA rule);
    # those rules are enforced by the matcher.
    return {"verdict": "hold" if hold and checked else "go", "raw_verdict": js.get("verdict") or "none", "reason": js.get("reason") if hold else "",
            "evidence": (js.get("evidence") or "")[:80], "verbatim": checked, "note": (js.get("note") or "")[:60], "model": model or "none"}


# ---------------------------------------------------------------- acting (only with the LIVE switch)

LIVE_FILE = STATE_DIR / "LIVE"            # {"close": true, "dispatch": true}; delete the file and the job only writes the list again
STORE_FILE = STATE_DIR / "core.db"        # leases, audit trail, agent health, quarantine (core_store.py)
AGAIN_FILE = STATE_DIR / "again"          # an event arrived while a round was running: run one more
DRILL_FILE = STATE_DIR / "drill"          # touch it: the next round runs as if Claude, Codex and Gemini were all closed (a time in it: every round until then)
NEVER_DISPATCH = ("Release-", "Lead-", "Reviewer-")   # the release gate is called on its release card only; the squad leader and Kimi are not workers
FUNCTION_ROLES = ("Architect-", "Release-", "Lead-")   # their cards are not handed to a builder when they cannot take them
SETTLE_HUMAN_MIN = 30                     # a person or a controller session touched the card: leave it alone this long
SETTLE_AGENT_MIN = 3                      # an agent finished: the next step may follow at once
MAX_CLOSE, MAX_DISPATCH = 10, 8           # per round
START_GRACE_MIN = 3                       # a mention creates the run within seconds; none after this long is a failed start
QUEUE_MAX_MIN = 20                        # a run that only sits in the queue this long has not started work
EMPTY_RUN_SECS = 45                       # finished faster than this: the agent looked and left
TRY_HOURS, BAD_TRIES, ALL_TRIES, QUARANTINE_HOURS = 24, 3, 6, 6
CORE_TAG = "【调度核心】"
OWNER_CARD = "TON-2539"                   # the one card that lists what only the owner can do (kept by the main session); the page links to it
CORE_CARD = "TON-2521"                    # the core's own card: its heartbeat is written here for the sentinel on the Mac mini
ALIVE_MIN = 10                            # how often; the sentinel takes stuck runs and merged cards back when this is 30 minutes old
PASS_WORDS = re.compile(r"通过|PASS|pass|LGTM|已合并|合入|已完成")
LAST_WORD = "最后一条评论没写通过，或还提到没做完的事"
SAID_NOT = re.compile(r"(?:未|没有?|不|无需|不需要?)(?:触?碰|触及|涉及|改动?|动|部署|发布|影响)[^，。；,;\n]{0,8}(?:生产|签名|签发)|(?:无|没有|不再|不构成|已无)阻塞|阻塞[^，。；,;\n]{0,4}(?:已|都已)?(?:解除|消除|解决)")
MORE_WORDS = re.compile(r"待负责人|待主会话|阻塞|未通过|不通过|退回|FAIL|尚未|还需|仍需|部分达到|未达到|还没(?:合|做|跑|测)"
                        r"|不置\s*`?done|保持\s*`?(?:in_progress|in_review|进行中)|(?:先|暂|还)不关|不要关|再关|未发生的"   # the verifier says outright that the card stays open
                        r"|(?:待|等|需|缺)[^，。；,;\n]{0,6}(?:真机|生产)|(?:真机|生产)[^，。；,;\n]{0,6}(?:待|未|尚|还没|没有?做)")


def work_left(text: str) -> bool:
    """The comment speaks of something still to do. 「真机实测通过」「未碰生产」「阻塞已解除」 say the opposite and do not count
    (12-07: three finished cards stayed open because a passing comment named the real machine it passed on)."""
    return bool(MORE_WORDS.search(SAID_NOT.sub("", text)))


DRILL_MAX_MIN = 30


def drill_due(t: dt.datetime) -> bool:
    """An empty file is one round; a time in it (at most half an hour ahead) is every round until then."""
    if dry_run() or not DRILL_FILE.exists():
        return False
    try:
        until = parse_ts(DRILL_FILE.read_text().strip() or None)
    except (OSError, ValueError):
        until = None
    live = bool(until) and 0 < (until - t).total_seconds() <= DRILL_MAX_MIN * 60
    if not live:
        DRILL_FILE.unlink(missing_ok=True)
    return live or until is None


def live_switch() -> dict:
    cfg = load_json(LIVE_FILE, {}) if LIVE_FILE.exists() else {}
    return cfg if isinstance(cfg, dict) else {}


def dry_run() -> bool:
    return bool(os.environ.get("DISPATCH_DRY"))      # trial runs: say what would be done, touch nothing


def cross_checked(c: dict, roster: dict) -> bool:
    """A verifier of another vendor finished a run on this card after the last build."""
    seen = False
    for r in reversed(c.get("runs") or []):
        a = roster["agents"].get(r["agent"]) or {}
        if r["agent"].startswith(BUILDERS + LIGHT_BUILDERS + STANDBY):
            return seen and bool(c.get("built_vendor"))
        if r["agent"].startswith("QA-") and r["status"] == "completed" and a.get("vendor") and a["vendor"] != c.get("built_vendor"):
            seen = True
    return False


def qa_done(c: dict, roster: dict) -> bool:
    """For a card that has no merged PR to show: did a verifier finish on it. Where a builder worked on the card, the
    verifier must be of another vendor and come after the last build; where nobody built (the card is itself a check of
    work done elsewhere), the last run that ended must be a verifier's and must have completed."""
    if c.get("built_by"):
        return cross_checked(c, roster)
    last = next((r for r in reversed(c.get("runs") or []) if r["status"] not in ACTIVE_RUN), None)
    return bool(last) and last["agent"].startswith("QA-") and last["status"] == "completed"


def closable(c: dict) -> str | None:
    """Hard conditions for closing a card without a person. Returns why not, or None."""
    last = c["comments"][-1]["text"] if c["comments"] else ""
    if (c.get("metadata") or {}).get("core.hold"):
        return "卡上标了不由程序处理"
    if c.get("is_gate") or c["id"] == rmap.ROOT:
        return "版本的签发卡和路线卡不由程序关"       # a sign-off is the release gate's and the owner's to give
    if c.get("again") or c.get("late"):
        return "这张卡变过或判断规则变过，还没重判；重判后再关"     # "finished" was said of the card as it was, or under the old rules
    if c["label"]["actor"] != "close" or not c["label"]["verbatim"]:
        return "小模型没判该关，或依据核不上"
    if c["label"].get("held_by"):
        return LAST_WORD                             # only the last check called it finished, against the judge: that is a reason to ask another vendor's
                                                     # verifier for the closing look, never to close (12-07: a card closed whose verifier had written 「不置 done」)
    merged = "已合并" in c["facts"] and "：未合并" not in c["facts"]
    if c["status"] not in ("in_review", "in_progress") and not (merged and c["status"] == "todo"):
        return "状态不是进行中或待验收"            # a card nobody moved along whose PR is merged and passed is closed all the same
    if c["active"] or c["open_children"]:
        return "还有任务在跑或有没关的子卡"
    # an open PR blocks; one that was closed unmerged next to a merged one does not. A card with no PR of its own here (a
    # verification, or work merged in another repository) closes on a verifier's finished run instead (qa_done)
    if "：未合并" in c["facts"] or ("已合并" not in c["facts"] and not c.get("qa_done")):
        return "有没合并的 PR，或查不到已合并的 PR"
    if (c.get("metadata") or {}).get("core.standby") and not c.get("cross_checked"):
        return "降级派工做的卡，要别家厂商验收过才关"
    if not PASS_WORDS.search(last) or work_left(last):
        return LAST_WORD
    if (c.get("idle_min") or 0) < settle_min(c):
        return "刚有人动过，稍后再关"              # half an hour after a person or a controller session, a few minutes after an agent's passing run
    return None


def delivered_unanswered(c: dict) -> str | None:
    """The builder whose finished run is the last thing that happened on this card, when the card is still judged as
    「接着做」. Sending the same builder again finds nothing to do (five such runs on 12-06, each a look and a leave); what
    the delivery needs is to be checked. Not when the PR's checks fail or it conflicts: that is the builder's to fix."""
    if c["label"]["actor"] != "agent_build" or re.search(r"有检查没过|有冲突", c.get("facts") or ""):
        return None
    last = next((l for l in reversed(c.get("tries") or [])), None)
    if not last or last.get("work") != "继续做" or last.get("state") != "done" or last.get("reason") or (last.get("secs") or 0) < EMPTY_RUN_SECS:
        return None
    said = c["comments"][-1]["by"] if c["comments"] else None
    return last["agent"] if said == last["agent"] and last["agent"].startswith(BUILDERS + LIGHT_BUILDERS + STANDBY) else None


def settle_min(c: dict) -> int:
    """How long a card rests after its last change before the core may hand it out."""
    last = c["comments"][-1] if c["comments"] else None
    by_person = bool(last) and last["by"] == "负责人账号" and not last["text"].startswith(CORE_TAG)
    return SETTLE_HUMAN_MIN if by_person else SETTLE_AGENT_MIN


def lease_went_stale(l: dict, c: dict, age: float, t: dt.datetime) -> bool:
    """True when a live running lease has exceeded ZOMBIE_RUN_MIN (75 min) with no new comment and no new PR update."""
    if age <= ZOMBIE_RUN_MIN:
        return False
    issued = parse_any_ts(l.get("issued_at"))
    issued_short = (l.get("issued_at") or "")[:16]
    lid_mark = "派单号 L%d）" % l["id"] if l.get("id") is not None else None
    for x in c.get("comments") or []:
        txt = x.get("text") or ""
        if txt.startswith(CORE_TAG) or (lid_mark and lid_mark in txt):
            continue
        at_s = x.get("at") or ""
        ct = parse_any_ts(at_s)
        if at_s > issued_short and ct and (t - ct).total_seconds() / 60 <= ZOMBIE_RUN_MIN:
            return False
    pr_ts = parse_any_ts(c.get("pr_updated_at"))
    if pr_ts and (not issued or pr_ts > issued) and (t - pr_ts).total_seconds() / 60 <= ZOMBIE_RUN_MIN:
        return False
    return True


def settle_lease(l: dict, c: dict | None, online: bool, t: dt.datetime) -> dict | None:
    """What the run records say about one live lease: the new state and why, or None when there is nothing to conclude yet.
    A comment that was posted proves nothing; only a run of the leased agent, made by this dispatch, does."""
    issued = parse_ts(l["issued_at"])
    age = (t - issued).total_seconds() / 60
    if c is None:
        return {"state": "done", "reason": "卡已关闭或移出"}
    floor = issued - dt.timedelta(seconds=60)
    mine = [r for r in c["runs"] if r["agent"] == l["agent"] and
            ((l.get("comment_id") and r.get("trigger") == l["comment_id"]) or (parse_ts(r.get("created")) or floor - dt.timedelta(1)) >= floor)]
    if not mine:
        if l["state"] == "issuing":
            if age < 2:
                return None
            if not any("派单号 L%d）" % l["id"] in x["text"] for x in c["comments"]):
                return {"state": "not_sent", "reason": "派单评论没有发出去"}
        if not online:
            return {"state": "no_start", "reason": "运行环境掉线，没有接单"}
        if age < START_GRACE_MIN:
            return {"state": "pending"} if l["state"] == "issuing" else None
        return {"state": "no_start", "reason": "派出 %d 分钟没有产生任务" % age}
    active = [r for r in mine if r["status"] in ACTIVE_RUN]
    if active:
        r = active[-1]
        if r["status"] == "running":
            if lease_went_stale(l, c, age, t):
                return {"state": "failed", "run_id": r["id"], "secs": r.get("secs") or round(age * 60),
                        "reason": "运行超过 %d 分钟无新评论和 PR 更新，超时收割（%d 分钟）" % (ZOMBIE_RUN_MIN, age), "cancel": r["id"]}
            return None if l["state"] == "running" else {"state": "running", "run_id": r["id"], "started_at": r.get("started")}
        if age > QUEUE_MAX_MIN:
            return {"state": "no_start", "run_id": r["id"], "reason": "排了 %d 分钟没有开工" % age, "cancel": r["id"]}
        return {"state": "pending", "run_id": r["id"]} if l["state"] == "issuing" else None
    r = mine[-1]
    if r["status"] == "completed":
        said = [x["text"] for x in c["comments"] if x["by"] == l["agent"] and x["at"] >= (l["issued_at"] or "")[:16]]
        # looked and left: every run of this lease together was short AND the agent has not said one word since the dispatch.
        # Seen on 12-07, 13 of 13 "empty" runs had answered (a verdict in 35 s, a PR whose last run was a 39 s CI wake-up):
        # the checker's word was dropped and its model was booked a failure.
        secs = sum(x.get("secs") or 0 for x in mine if x["status"] == "completed") if r.get("secs") is not None else None
        empty = secs is not None and secs < EMPTY_RUN_SECS and not said
        # the agent's own last word comes first: one that answered "cannot do it here" did what it was told, however short the run
        reason = REFUSED_WORD + re.sub(r"\s+", " ", said[-1])[:60] if said and handed_back(l.get("work"), said[-1], c["id"]) else "空跑（%d 秒就结束）" % secs if empty else None
        return {"state": "done", "run_id": r["id"], "secs": secs, "reason": reason, "usage": attributable_usage(l,mine,c), "said": said[-1] if said else None}
    return {"state": "failed", "run_id": r["id"], "secs": r.get("secs"), "reason": r.get("why") or r["status"], "usage": attributable_usage(l,mine,c)}


def cancel_run(run_id: str, card: str) -> bool:
    r = subprocess.run(MULTICA + ["issue", "cancel-task", run_id, "--issue", card, "--output", "json"], capture_output=True, text=True, timeout=60, env=ENV)
    return r.returncode == 0


def run_why(x: dict) -> str:
    """Why a run failed, in the run's own words: the platform's code and the text behind it. The code alone
    ("agent_error.unknown") hides a lost login or a used-up quota, and then the failure lands on the agent."""
    parts = [str(x.get(k)) for k in ("failure_reason", "error") if x.get(k)]
    return scrub("：".join(parts))[:160]


def fault_hold(store, kind: str, a: dict, reason: str | None, t: dt.datetime) -> str | None:
    """A fault that is not the agent's own is held where it belongs: the vendor when its quota ran out, the model when it
    is unavailable, the machine's login when that was lost. The agent's own record stays clean; the hold ends by itself."""
    key = {"quota": "vendor:%s" % FAMILY.get(a.get("vendor") or ""), "model": "model:%s" % a.get("model"), "login": "runtime:%s/%s" % (a.get("machine"), a.get("vendor"))}.get(kind)
    if not key:
        return None
    until = stamp(t + dt.timedelta(minutes=FAULT_HOLD_MIN[kind]))
    store.put("fault:" + key, {"kind": kind, "until": until, "at": stamp(t), "why": (reason or "")[:80]})
    return until


def faults_now(store, t: dt.datetime) -> dict:
    return {k[len("fault:"):]: v for k, v in store.items("fault:") if isinstance(v, dict) and (v.get("until") or "") > stamp(t)}


PROBE_MACHINE = "studio"      # ai-channel-check runs on this machine only: its real call proves this machine's logins and nobody else's
PROBE_PROOF = "体检通过"        # the watcher writes this only after a real call answered; "online" or "logged in" alone never carries it


def channel_states() -> dict:
    """channel.<name> records of the status board (TON-740), parsed. Unreadable gives nothing: no hold is lifted on a guess."""
    md = mq("issue", "metadata", "list", "TON-740") or {}
    out = {}
    for k, raw in md.items():
        if not k.startswith("channel.") or k in ("channel.allocation", "channel.minimax-usage"):
            continue
        try:
            v = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            continue
        if isinstance(v, dict):
            out[k[len("channel."):]] = v
    return out


def lift_verified_logins(store, channels: dict, t: dt.datetime) -> list[str]:
    """A lost-login hold (60 min) ends early only on proof: the status board says the channel is ok since AFTER the hold was
    set, and that ok came from a real call (not from a runtime being online or someone saying they logged in again), and the
    hold is on the machine that probe actually ran on. Anything else stays held until its own time is up."""
    lifted = []
    for key, v in faults_now(store, t).items():
        if v.get("kind") != "login" or not key.startswith("runtime:"):
            continue
        machine, _, vendor = key[len("runtime:"):].partition("/")
        ch = channels.get(vendor) or {}
        if (machine != PROBE_MACHINE or ch.get("status") != "ok" or PROBE_PROOF not in (ch.get("detail") or "")
                or (ch.get("since") or "") <= (v.get("at") or "9")):
            continue
        store.put("fault:" + key, {**v, "until": stamp(t), "lifted": stamp(t), "lifted_by": "channel.%s ok since %s" % (vendor, ch.get("since"))})
        store.audit("fault_lifted", t, machine=machine, hold=key, reason="真实体检通过，登录恢复")
        lifted.append(key)
    return lifted


def settle_leases(store, cards: list[dict], roster: dict, t: dt.datetime) -> list[dict]:
    """Bring every live lease in line with the run records; failures count against the agent, a real start clears it."""
    by = {c["id"]: c for c in cards}
    out = []
    for l in store.live():
        a = roster["agents"].get(l["agent"]) or {}
        v = settle_lease(l, by.get(l["card"]), bool(a.get("online")), t)
        if not v:
            continue
        cancel, state, usage, last_word = v.pop("cancel", None), v.pop("state"), v.pop("usage", None), v.pop("said", None)
        if cancel and not dry_run():
            cancel_run(cancel, l["card"])
        store.mark(l["id"], state, t, **v)
        c = by.get(l["card"])
        if INTEL and state in ("done", "failed", "no_start") and v.get("run_id"):
            r = next((r for r in (c or {}).get("runs", []) if r.get("id") == v["run_id"]), {})
            m, e = r.get("reported_model") or ("", "")
            if usage and usage.get("scope") == "exact_trigger":
                m,e=usage["model"],usage["effort"]
            INTEL.runtime_effort(l["id"], m, e, ambiguous=bool(r.get("usage")) and not m)
        said = [x["text"] for x in (c or {}).get("comments") or [] if x["by"] == l["agent"] and x["at"] >= (l["issued_at"] or "")[:16]]
        wait = (parse_ts(v.get("started_at") or l.get("started_at")) - parse_ts(l["issued_at"])).total_seconds() if (v.get("started_at") or l.get("started_at")) else None
        if state in core_store.BAD:
            kind = intel.fault_kind(v.get("reason"), bool(a.get("online")))
            hold = store.agent_failed(l["agent"], v.get("reason") or "", t) if kind == "task" else fault_hold(store, kind, a, v.get("reason"), t)
            out.append(store.audit("no_start" if state == "no_start" else "run_failed", t, l["card"], l["agent"], l["machine"], lease=l["id"], reason=v.get("reason"), hold_until=hold, fault=kind))
            if INTEL:
                INTEL.close(l["id"], state, kind, wait, v.get("secs"), usage, v.get("run_id"))
        elif INTEL and state == "done":
            moot, why = not v.get("run_id"), str(v.get("reason") or "")
            refused, empty = why.startswith(REFUSED_WORD), why.startswith("空跑")
            INTEL.close(l["id"], "moot" if moot else "refused" if refused else "empty" if empty else "ok",
                        "env" if moot or refused else "task" if empty else None, wait, v.get("secs"), usage, v.get("run_id"))
            if l["work"] == "验收" and not (moot or refused or empty):          # the checker's own word goes back onto the work it checked
                word = intel.qa_word(last_word)
                hit = INTEL.checked(l["card"], l["id"], word, FAMILY.get(a.get("vendor") or ""))
                if hit:
                    out.append(store.audit("qa_verdict", t, l["card"], l["agent"], l["machine"], lease=l["id"], on_lease=hit, verdict=word))
        elif INTEL and state == "not_sent":
            INTEL.close(l["id"], "not_sent", "env")
        if state in core_store.BAD:
            pass
        elif state == "running":
            store.agent_ok(l["agent"])
            out.append(store.audit("started", t, l["card"], l["agent"], l["machine"], lease=l["id"], run=v.get("run_id")))
        elif state == "done" and v.get("run_id"):
            if not v.get("reason"):
                store.agent_ok(l["agent"])
            out.append(store.audit("finished", t, l["card"], l["agent"], l["machine"], lease=l["id"], secs=v.get("secs"), note=v.get("reason")))
        elif state == "not_sent":
            out.append(store.audit("not_sent", t, l["card"], l["agent"], l["machine"], lease=l["id"]))
    return out


def card_gate(store, c: dict, t: dt.datetime, quarantined: dict, roster: dict | None = None) -> tuple[str | None, frozenset]:
    """Why this card is not handed out now (None: it may be), and the agents that already failed on it.
    Three failed tries, or six tries of any kind in a day, set the card aside for six hours with the reason on record.
    A seat that handed the card back as «same vendor as the author» is kept off it together with its vendor for as long
    as the card is open, and the machine is not avoided at all: its word was about who may check, not about the machine
    (12-08, TON-2550). `roster` maps a seat to its vendor; without it only the seats themselves are kept off."""
    q = quarantined.get(c["id"])
    if q:
        if q.get("fp") == c["fp"]:
            return "隔离到 %s：%s" % (q["until"][11:16], q["reason"]), frozenset()
        store.release(c["id"], t)                # somebody changed the card: a fresh start
    hist = store.tries(c["id"], t, TRY_HOURS)
    c["tries"] = hist
    bad = [l for l in hist if l["state"] in core_store.BAD]
    if len(bad) >= BAD_TRIES or len(hist) >= ALL_TRIES:
        reason = ("%d 次派单都没做成（%s）" % (len(bad), "；".join("%s：%s" % (l["agent"], l["reason"] or l["state"]) for l in bad[-3:]))
                  if len(bad) >= BAD_TRIES else "一天内派了 %d 次还没走完" % len(hist))
        store.quarantine(c["id"], t, QUARANTINE_HOURS, reason, c["fp"])
        store.audit("quarantine", t, c["id"], reason=reason)
        return "隔离 %d 小时：%s" % (QUARANTINE_HOURS, reason), frozenset()
    avoid = {l["agent"] for l in bad}
    if hist and hist[-1]["state"] == "done" and str(hist[-1]["reason"] or "").startswith("空跑"):
        avoid.add(hist[-1]["agent"])
    changed = store.get("machine:changed") or {}
    avoid |= {"@" + l["machine"] for l in hist if l["state"] == "done" and str(l["reason"] or "").startswith(REFUSED_WORD) and l.get("machine")
              and not same_vendor_handback(l["reason"])
              and refusal_stands(l, changed.get(l["machine"]), t)}   # it said it cannot be done on that machine: the next try goes elsewhere
    agents = (roster or {}).get("agents") or {}
    for l in store.leases_of(c["id"]):            # every lease of this card, not the last day of them: the word stands while the card is open
        if l["state"] == "done" and same_vendor_handback(l.get("reason")):
            avoid.add(l["agent"])
            brand = author_brand((agents.get(l["agent"]) or {}).get("vendor"))
            if brand:
                avoid.add("vendor:" + brand)
    return None, frozenset(avoid)


REFUSAL_HOURS = 6
_DATE = r"(?<![\d-])(?P<date>(?:\d{4}-)?\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}日)"
_TIME = r"(?:[ T]?(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?\s*Z?\s*(?:（UTC）|\(UTC\)|UTC)?"
# “之后的记录” describes the records to check. “之后再验” says when to check them.
NOT_BEFORE = re.compile(_DATE + _TIME + r"\s*(?:(?:之后|以后|后(?![台端面续者来期备]))(?!\s*的)|才能|才到点|才结束|才到|才满|再派|再核|再验)")
TIME_GATE = re.compile(r"时间门|观察窗口|观察期|没到点|还没到")


def wakeup_not_before(c: dict, t: dt.datetime) -> tuple[dt.datetime, str] | None:
    """A blocked card that already carries an active future `at` wakeup is waiting on the platform's calendar gate.
    Re-dispatching or rerouting it before that timestamp only burns turns (TON-2687: blocked with a 2027-01-02T00:00:00Z
    wakeup, still handed out three times)."""
    if c.get("status") != "blocked":
        return None
    earliest: dt.datetime | None = None
    for w in c.get("wakeups") or ():
        if not isinstance(w, dict):
            continue
        if w.get("kind") != "at" or not w.get("enabled"):
            continue
        if w.get("disabled_at") or w.get("timed_out_at") or w.get("paused_reason"):
            continue
        if w.get("mode") == "once" and (w.get("fire_count") or 0) > 0:
            continue
        at = parse_any_ts(w.get("next_fire_at") or w.get("at"))
        if at and at > t and (earliest is None or at < earliest):
            earliest = at
    if earliest is None:
        return None
    return earliest, "blocked 卡片已有未到点 at 唤醒 %s" % stamp(earliest)


def _time_gate_block(wait: tuple[dt.datetime, str], t: dt.datetime, kind: str) -> dict:
    when = stamp(wait[0]).replace("T", " ") if wait[0].year != t.year else stamp(wait[0])[5:].replace("T", " ")
    return {"blocked": "时间没到，%s 之后再派（依据：%s）" % (when, wait[1][:48]), "kind": kind}


def not_before(c: dict, t: dt.datetime) -> tuple[dt.datetime, str] | None:
    """The time before which nothing can be done on this card, and the words that say so. Taken from a blocked card's
    active future `at` wakeup, from the judgment's own next step ("12-09 04:30:26Z 后复核 72 小时观察窗口"), or from a
    seat's recent answer that the time has not come ("观察窗口要到 12-09 04:30:26Z 才到点"). TON-2333 was handed to a
    checker five times in the hour before 12-08 01:30Z, each one answering that the 72 hours end on 12-09; TON-2687
    was blocked with a 2027-01-02 `at` wakeup and still re-dispatched. A date already past is no gate."""
    best = wakeup_not_before(c, t)
    lab = c.get("label") or {}
    said = ["%s %s" % (lab.get("next_action") or "", lab.get("evidence") or "")]
    said += [x["text"] for x in (c.get("comments") or [])[-3:] if not x["text"].startswith(CORE_TAG) and TIME_GATE.search(x["text"]) and refused(x["text"], c.get("id"))]
    for text in said:
        for m in NOT_BEFORE.finditer(text):
            *year, month, day = map(int, re.findall(r"\d+", m["date"]))
            hour, minute, second = (int(m[key] or 0) for key in ("hour", "minute", "second"))
            try:
                at = dt.datetime(year[0] if year else t.year, month, day, hour, minute, second, tzinfo=dt.timezone.utc)
                if not year and (t - at).days > 180:           # "01-02" said in December is next January
                    at = at.replace(year=t.year + 1)
            except ValueError:
                continue
            if at > t and (not best or at > best[0]):
                best = (at, re.sub(r"\s+", " ", text[max(0, m.start() - 24):m.end() + 6]).strip())
    return best


def same_vendor_handback(reason: str | None) -> bool:
    """Did this hand-back say «I am the same vendor as the author». That is about who may check the card and says nothing
    about what the machine can do: 12-08, TON-2550 — QA-Neon-S answered 「同厂回避，请改派 Studio 异厂 QA-Sol-S 或
    QA-M4-S」 at 08:32Z and every other seat on Studio was kept off the card until 14:32Z, because any hand-back booked
    the machine. The same seat had said the same thing on 12-07 15:40Z and was sent again the next day."""
    text = str(reason or "")
    return text.startswith(REFUSED_WORD) and bool(SAME_VENDOR.search(text[len(REFUSED_WORD):]))


def refusal_stands(lease: dict, changed_at: str | None, t: dt.datetime) -> bool:
    """「在这台机器上做不了」 holds for six hours, and no longer than the machine stays as it was: once a tool, the unified
    entry or a capability arrives there, the reason may be gone (12-07: cards kept avoiding the old MBP for a day after
    the entry it lacked had been installed)."""
    at = parse_ts(lease.get("settled_at") or lease.get("issued_at"))
    if not at or (t - at).total_seconds() > REFUSAL_HOURS * 3600:
        return False
    return not (changed_at and (parse_ts(changed_at) or at) > at)


STUDIO_ENTRY = HOME / "dev/butler-panel/fleet/computer.py"      # the unified entry a Studio seat is told to run (gui_hint)


def entry_file_state(mid: str) -> dict:
    """The unified entry file of this machine, as far as the job running here can see it: nothing for a machine it
    cannot read, and for Studio its size and modification time. A seat that answered 「做不了」 because the entry was
    missing or broken there must be tried again once the file is there (12-07: the old MBP was avoided for a day after
    its entry had been installed)."""
    path = STUDIO_ENTRY if mid == "studio" else None
    if path is None:
        return {}
    try:
        st = path.stat()
    except OSError:
        return {"entry": "missing"}
    return {"entry": st.st_size, "entry_mtime": int(st.st_mtime)}


def note_machine_changes(store, fleet: dict, t: dt.datetime) -> None:
    """Remember when a machine last changed in a way that may have removed the reason it was avoided: its registered
    capabilities, its copy of the unified entry, and — on Studio — the entry file itself and the state of the Android
    test devices attached to it. 12-08: TON-2550 / TON-2669 / TON-2824 kept their Studio seats out for up to six hours
    after the entry and the Fold8 had changed, because neither was part of what this recorded."""
    seen, changed = store.get("machine:seen") or {}, store.get("machine:changed") or {}
    entry = (store.get("computer:pushed") or {})
    devices = studio_android_status() if "studio" in fleet["machines"] else {}
    dirty = False
    for mid, m in fleet["machines"].items():
        sig = json.dumps([sorted(m.get("caps") or []), sorted(m.get("platforms") or []), sorted((m.get("reserved") or {}).items()),
                          entry.get(mid), ENTRIES.get(mid), entry_file_state(mid),
                          sorted(devices.items()) if mid == "studio" else None], ensure_ascii=False)
        if seen.get(mid) != sig:
            if mid in seen:
                changed[mid] = stamp(t)
            seen[mid] = sig
            dirty = True
    if dirty:
        store.put("machine:seen", seen)
        store.put("machine:changed", changed)


STOPPED_IDS: set | None = None      # ids of the agents of a vendor the owner has stopped (CodeBuddy); filled each round, or on first use by a script


def wakes_stopped(card: str, body: str) -> bool:
    """A comment that names no agent is answered by the card's own agent. When that agent belongs to a vendor the owner
    has stopped, such a comment is a hand-out by another name, so it is not posted (12-06: a note on TON-2491 woke the
    paid CodeBuddy seat the card is assigned to)."""
    global STOPPED_IDS
    if "mention://agent/" in body:
        return False
    if STOPPED_IDS is None:
        STOPPED_IDS = {a["id"] for a in gather_roster(load_fleet())["agents"].values() if a.get("vendor") == "codebuddy"}
    i = mq("issue", "get", card) or {}
    return i.get("assignee_type") == "agent" and i.get("assignee_id") in STOPPED_IDS


def post_comment(card: str, body: str, key: str) -> str | None:
    """The comment id ('' when the reply does not carry one), or None when it was not posted."""
    if wakes_stopped(card, body):
        log("comment on %s not posted: it names no agent and the card belongs to a stopped vendor's agent" % card)
        return None
    r = subprocess.run(MULTICA + ["issue", "comment", "add", card, "--content-stdin", "--idempotency-key", key, "--output", "json"],
                       input=body, capture_output=True, text=True, timeout=60, env=ENV)
    if r.returncode != 0:
        return None
    try:
        d = json.loads(r.stdout)
        return str((d.get("comment") or d).get("id") or "")
    except (ValueError, AttributeError):
        return ""


def set_done(card: str, note: str) -> bool:
    mq("issue", "metadata", "set", card, "--key", "dispatch.closed", "--type", "string", "--value", note)
    r = subprocess.run(MULTICA + ["issue", "status", card, "done", "--no-start", "--output", "json"], capture_output=True, text=True, timeout=60, env=ENV)
    return r.returncode == 0


def still_idle(card: str) -> bool:
    """Asked again right before handing a card out: a round takes a while and somebody else may have started it."""
    runs = mq("issue", "runs", card)
    return isinstance(runs, list) and not any(isinstance(x, dict) and x.get("status") in ACTIVE_RUN for x in runs)


def act(cards: list[dict], roster: dict, fleet: dict, store, t: dt.datetime, clock=None) -> list[dict]:
    """Close what is provably finished; hand agent work to the agent the rules picked and the small model let through.
    Every hand-out is a lease in the store first: one live lease per card, whoever runs this and however often."""
    cfg, dry, done = live_switch(), dry_run(), []
    if cfg.get("close"):
        for c in [c for c in cards if not closable(c)][:MAX_CLOSE]:
            if dry:
                done.append({"at": stamp(), "kind": "would_close", "card": c["id"], "title": c["title"][:60], "evidence": c["label"]["evidence"]})
                continue
            ok = set_done(c["id"], "调度核心 %s 关单。依据：%s。关错了把状态改回即可。" % (stamp(), c["label"]["evidence"]))
            done.append(store.audit("close" if ok else "close_failed", t, c["id"], title=c["title"][:60], evidence=c["label"]["evidence"]))
    if cfg.get("dispatch"):
        n, cap = 0, int(cfg.get("max_dispatch") or MAX_DISPATCH)
        for c in sorted(cards, key=dispatch_sort_key):
            p, k = c.get("proposal") or {}, c.get("check") or {}
            if n >= cap or not p.get("agent") or k.get("verdict") != "go" or c["active"] or p["agent"].startswith(NEVER_DISPATCH):
                continue
            if wakeup_not_before(c, t):
                continue
            a = roster["agents"].get(p["agent"])
            if not a:
                continue
            fit = p.get("model_fit") or {}
            d = fit.get("difficulty") or routing_difficulty(c, p["kind"])
            if d != "hard" and model_fit.reserved(a):
                continue
            if not fit:
                work = "plan" if p.get("nudge") else "verify" if p["kind"] in (CRIT_WORK, "验收") else c["label"].get("work") or "engineering"
                p["model_fit"] = model_fit.describe(FIT, a, work, d)
            if (c.get("idle_min") or 0) < settle_min(c) or store.held(c["id"]):
                continue
            if p.get("standby") and sum(1 for d in done if d.get("standby") and bool(d.get("spare")) == bool(p.get("spare"))
                                        and bool(d.get("offpeak")) == bool(p.get("offpeak"))) >= (
                    SPARE_MAX_NIGHT if p.get("offpeak") else SPARE_MAX if p.get("spare") else STANDBY_MAX):
                continue
            if dry:
                n += 1
                done.append({"at": stamp(), "kind": "would_dispatch", "card": c["id"], "title": c["title"][:60], "agent": p["agent"], "machine": p["machine"], "work": p["kind"], "idle_min": c.get("idle_min"),
                             **({"standby": True, **({"spare": p["spare"]} if p.get("spare") else {})} if p.get("standby") else {}),
                             **({"offpeak": True} if p.get("offpeak") else {})})
                continue
            if not still_idle(c["id"]):
                continue
            lid = store.issue(c["id"], p["agent"], p["machine"], p["kind"], c["fp"], clock() if clock else t)    # the moment of the hand-out, not of the round's start: a slow round must not eat the start grace
            if lid is None:
                continue
            why = "（原指派做不了：%s）" % p["reroute"] if p.get("reroute") else ""
            prev = next((l for l in reversed(c.get("tries") or []) if l["agent"] != p["agent"] and l["work"] == p["kind"]), None)
            if prev:
                why += ("\n你是接替 %s 的（它那一轮：%s）。先看本卡已有的评论、分支和 PR（%s），在已有成果上接着做：不要从头重做，不要另开分支盖掉别人的提交，已经做过的操作不要再做一遍。"
                        % (prev["agent"], prev.get("reason") or ("已经跑完，产出在卡上" if prev.get("state") == "done" else "没做完"), squash(c.get("facts"))[:80]))
                why += beads.receipt_handoff(c, prev)
            if p.get("standby"):
                why += "\n" + (SPARE_RULE if p.get("spare") else STANDBY_RULE)
            if set(c["label"].get("caps") or []) & GUI_CAPS:
                why += "\n" + gui_hint(p["machine"], fleet["machines"][p["machine"]].get("os") == "windows", c["id"], p["agent"])
            if "tart-vm" in (c["label"].get("caps") or []):
                why += "\n" + VM_HINT
            body = "%s请 [@%s](mention://agent/%s) %s：%s%s\n这是程序派单（机器：%s）。做不了请回一句原因，程序会改派。测试设备与 Tart 虚拟机里针对自家测试包（OrbitApp / `com.orbitapp.android*`）的 VPN 授权、通知授权、「继续安装」和来宾内本地网络/sudo 授权均按 D1956 自动完成（安卓调 `computer.py grant-test-auth`）；仅遇到锁屏、宿主机系统隐私授权/%s、或必须输入真人私人账号密码时才停下写在卡上；不碰生产和正式签名钥匙。范围之外的缺陷或后续工作不要自己开卡，另起一行写「【缺陷】现象｜证据：…」或「【后续】事项｜依据：…」，程序核对后开卡。（派单号 L%d）" % (
                CORE_TAG, p["agent"], a["id"], p.get("verb") or ("验收" if p["kind"] == "验收" else "规划" if p.get("nudge") else "接着做"), p.get("ask") or c["label"]["next_action"], why,
                fleet["machines"][p["machine"]]["name"], uac_stop_word(p["machine"], fleet["machines"][p["machine"]]), lid)
            if p.get("nudge"):
                store.put("nudge:" + c["id"], stamp(t))
            if p.get("mark"):
                store.put(p["mark"], stamp(t))
            cid = post_comment(c["id"], body, "core-L%d-%s" % (lid, c["id"]))
            if cid is None:
                store.mark(lid, "not_sent", t, reason="派单评论没有发出去")
                done.append(store.audit("dispatch_failed", t, c["id"], p["agent"], p["machine"], lease=lid, title=c["title"][:60], work=p["kind"]))
                continue
            store.mark(lid, "pending", t, comment_id=cid or None)
            n += 1
            done.append(store.audit("dispatch", t, c["id"], p["agent"], p["machine"], lease=lid, title=c["title"][:60], work=p["kind"], reroute=p.get("reroute"), waited_min=c.get("idle_min"), model_fit=p.get("model_fit"),
                                    **({"offpeak": True} if p.get("offpeak") else {}),
                                    **(({"standby": True, "spare": p["spare"]} if p.get("spare") else {"standby": True, "closed": sorted(MAIN_FAMILIES)})
                                       if p.get("standby") else {})))
            if p.get("standby"):
                mq("issue", "metadata", "set", c["id"], "--key", "core.standby", "--type", "string", "--value", "%s %s L%d" % (stamp(t), p["agent"], lid))
            if prev:
                done.append(store.audit("substitute", t, c["id"], p["agent"], p["machine"], lease=lid, after=prev["agent"], why=prev.get("reason") or prev.get("state"),
                                        vendor=a.get("vendor"), model=a.get("model")))
            if INTEL:
                lab = c["label"]
                INTEL.open(lid, t, c["id"], p["agent"], a.get("model"), FAMILY.get(a.get("vendor") or ""), p["machine"],
                           intel.domain(p["kind"], lab.get("work"), (p.get("model_fit") or {}).get("difficulty", lab.get("difficulty")), p["agent"]), (p.get("model_fit") or {}).get("difficulty", lab.get("difficulty")), p["kind"],
                           explore=exploring(c) and intel.band(BANDS, a.get("model"), a.get("effort"), intel.domain(None, lab.get("work"), lab.get("difficulty"))) == 1, effort=a.get("effort"),
                           took_over=prev["agent"] if prev else None, work_type=p["model_fit"]["work"])
    return done


# ---------------------------------------------------------------- compare with reality

def record_reality(cards: list[dict], state: dict) -> list[dict]:
    """New worker runs since the last round, next to what the shadow said about that card before the run."""
    prev = state.get("cards") or {}
    seen = set(state.get("seen_runs") or [])
    first_round = not state.get("seen_runs")
    events = []
    for c in cards:
        for r in c["runs"]:
            if not r.get("id") or r["id"] in seen:
                continue
            seen.add(r["id"])
            if first_round or r["agent"] in DISPATCHER_AGENTS:
                continue
            before = (prev.get(c["id"]) or {}).get("label") or {}
            events.append({"at": stamp(), "card": c["id"], "run": r["id"], "agent": r["agent"], "run_created": r.get("created"),
                           "shadow_actor": before.get("actor"), "shadow_agent_work": before.get("actor") in ("agent_qa", "agent_build") if before else None,
                           "shadow_proposed": ((prev.get(c["id"]) or {}).get("proposal") or {}).get("agent")})
    state["seen_runs"] = sorted(seen)[-6000:]
    if events:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with HISTORY_FILE.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return events


def settle_history(cards: list[dict]) -> dict:
    """Totals so far: how often the shadow agreed with what was dispatched, and how the disputed runs ended."""
    runs = {r["id"]: r for c in cards for r in c["runs"] if r.get("id")}
    tot = {"dispatched": 0, "shadow_agreed": 0, "shadow_would_hold": 0, "no_opinion": 0, "held_runs_finished": 0, "held_runs_under_60s": 0, "since": None}
    if not HISTORY_FILE.exists():
        return tot
    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        tot["since"] = tot["since"] or e["at"]
        tot["dispatched"] += 1
        if e.get("shadow_agent_work") is None:
            tot["no_opinion"] += 1
        elif e["shadow_agent_work"]:
            tot["shadow_agreed"] += 1
        else:
            tot["shadow_would_hold"] += 1
            r = runs.get(e["run"])
            if r and r.get("secs") is not None:
                tot["held_runs_finished"] += 1
                tot["held_runs_under_60s"] += r["secs"] < 60
    return tot


# ---------------------------------------------------------------- report

def output_lines(report: dict) -> list[str]:
    o = report.get("output")
    if not o:
        return []
    L = ["## 真实产出（按任务记录和已合并的 PR 数，不按功能数）", "", "| 时段 | 程序派单 | 核对到开工 | 做完 | 空跑或失败 | 合并 PR | 关单 | 实际干活分钟 |", "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for k, name in (("h1", "最近 1 小时"), ("h6", "最近 6 小时"), ("h24", "最近 24 小时")):
        w = o[k]
        L.append("| %s | %d | %d | %d | %d | %s | %d | %d |" % (name, w["dispatched"], w["started"], w["finished"], w["empty_or_failed"],
                                                           "查不到" if w["pr_merged"] is None else w["pr_merged"], w["closed"], w["work_minutes"]))
    L += ["", "- %d 名 agent，在线 %d，此刻真在干活 %d%s。上一次有任务开工：%s。" % (
        o["agents"], o["online"], len(o["working_now"]), "（%s）" % "、".join(o["working_now"]) if o["working_now"] else "",
        "%s 小时前" % o["hours_since_start"] if o["hours_since_start"] is not None else "24 小时内没有")]
    if report.get("idle"):
        L += ["- 没在做的卡为什么没人做："] + ["  - %d 张：%s（%s）" % (g["n"], g["why"], "、".join(g["cards"][:6])) for g in report["idle"]]
    if report.get("critical"):
        L += ["- 关键路径（挡着最多卡的，从底层往上）："] + ["  - `%s` %s：挡着 %d 张（%s）" % (x["id"], x["title"], x["unlocks"], x["state"]) for x in report["critical"]]
    for b in report.get("blockers") or []:
        L.append("- **挡路的东西**：%s，%s（挡着 %s）" % (b["what"], b["do"], "、".join(b["cards"][:8])))
    ci = report.get("ci") or {}
    if ci.get("pools"):
        L.append("- CI 的 runner 池（%d 分钟前）：%s" % (ci.get("age_min") or 0, "；".join("%s 在线 %s/%s%s" % (
            p["name"], p["online"], p["total"], "，已回退到托管机" if p["removed"] else "") for p in ci["pools"])))
        L += ["  - %s" % a["text"] for a in ci.get("alerts") or []]
    return L + [""]


def render(report: dict) -> str:
    q = report["queues"]
    live = report.get("live") or {}
    mode = "、".join(x for x, on in (("自己关单", live.get("close")), ("自己派单", live.get("dispatch"))) if on)
    L = ["# 调度核心清单（%s）" % (mode or "只看不派"), "",
         "> 更新（UTC）：`%s` · 小模型：`%s` · 本轮重判 %d 张 / 共 %d 张未完成 · 用时 %d 秒"
         % (report["updated_at"], report["model"], report["relabelled"], report["total"], report["secs"]),
         "> 程序查事实、按规则配对，小模型做最后判断。%s。给 agent 和面板读。" % (
             "硬条件全过的卡直接关，放行的 agent 活直接派；等主会话和等负责人的只列出来" if mode else "这里只出清单，不派单、不改卡"),
         "> 机器登记表、机器小队和这份清单的说明在 butler-panel 仓库 `fleet/README.md`。", "",
         *(rmap.render({"goal": report["roadmap"]["goal"]}, report["roadmap"]["milestones"], report["roadmap"]["directives"], report["roadmap"]["orphans"]) + [""]
           if (report.get("roadmap") or {}).get("milestones") else []),
         *output_lines(report),
         "## 一、每张卡现在卡在谁手里", "", "| 队列 | 张数 | 最久闲置 |", "| :--- | ---: | ---: |"]
    for key, label, _ in QUEUES:
        rows = q.get(key) or []
        if rows:
            L.append("| %s | %d | %s 小时 |" % (label, len(rows), max((r["idle_hours"] or 0) for r in rows)))
    acts24 = report.get("actions_24h") or []
    if live:
        L += ["", "## 程序最近 24 小时做了什么", ""]
        closed = [e for e in acts24 if e["kind"] == "close"]
        sent = [e for e in acts24 if e["kind"] == "dispatch"]
        started = [e for e in acts24 if e["kind"] == "started"]
        failed = [e for e in acts24 if e["kind"] in ("no_start", "run_failed", "dispatch_failed", "close_failed", "not_sent")]
        L.append("- 关单 %d 张：%s" % (len(closed), "、".join("`%s`" % e["card"] for e in closed[-20:]) or "无"))
        L.append("- 派单 %d 次，核对到真的开工 %d 次：%s" % (len(sent), len(started), "；".join("`%s` → %s（%s）" % (e["card"], e["agent"], e.get("work")) for e in sent[-12:]) or "无"))
        if failed:
            L.append("- 没做成 %d 次（已自动重试或改派）：%s" % (len(failed), "；".join("`%s` %s：%s" % (e["card"], e.get("agent") or "", e.get("reason") or e["kind"]) for e in failed[-8:])))
        if report.get("leases"):
            words = {"issuing": "正在发出", "pending": "已派出，等开工", "running": "在做"}
            L.append("- 手上的单：" + "；".join("`%s` → %s（%s）" % (l["card"], l["agent"], words.get(l["state"], l["state"])) for l in report["leases"]))
        if report.get("quarantine"):
            L.append("- 隔离的卡：" + "；".join("`%s` %s（到 %s 自动放回）" % (x["card"], x["reason"], x["until"][11:16]) for x in report["quarantine"]))
        it = report.get("intel") or {}
        if it.get("holds"):
            L.append("- 出故障后暂时不派的：" + "；".join("%s（%s，到 %s）" % (x["what"], x["kind"], x["until"][11:16]) for x in it["holds"]))
        if it.get("substitutes_24h"):
            L.append("- 近 24 小时接替 %d 次：" % len(it["substitutes_24h"]) + "；".join("%s %s 接 %s" % (x["card"], x["to"], x["after"]) for x in it["substitutes_24h"][-5:]))
        if report.get("agent_holds"):
            L.append("- 暂停派单的 agent：" + "；".join("%s（%s，到 %s）" % (x["agent"], x["reason"], (x["hold_until"] or "")[11:16]) for x in report["agent_holds"]))
        nc = report.get("not_closable") or {}
        if nc:
            L.append("- 判了该关但没关（差硬条件）：" + "；".join("`%s` %s" % kv for kv in list(nc.items())[:12]))
    L += ["", "## 二、agent 现在就能做的", ""]
    acts = [c for key in ("agent_qa", "agent_build") for c in q.get(key) or []]
    if not acts:
        L.append("- 现在没有。板上的卡都在等主会话、负责人或别的卡。")
    for c in acts:
        if c["active"]:
            tail = "已经在跑：%s" % "、".join(c["active"])
        elif (c.get("proposal") or {}).get("agent"):
            p, k = c["proposal"], c.get("check") or {}
            tail = "派给 **%s**（%s，%s）" % (p["agent"], report["machine_names"].get(p["machine"], p["machine"]), p["kind"])
            if p.get("reroute"):
                tail = "原指派做不了（%s），改派给 **%s**（成员 %s，%s）" % (p["reroute"], p.get("squad") or report["machine_names"].get(p["machine"]), p["agent"], p["kind"])
            tail += "；最后检查：放行" if k.get("verdict") == "go" else "；最后检查：先别派（%s，依据「%s」）" % (k.get("reason"), k.get("evidence"))
        else:
            tail = "规则下没有可派的人：%s" % (c.get("proposal") or {}).get("blocked", "未知")
        L.append("- `%s` %s（闲置 %s 小时）→ %s。下一步：%s" % (c["id"], c["title"][:44], c["idle_hours"], tail, c["label"]["next_action"]))
    def line(c: dict) -> str:
        return "- `%s` %s（闲置 %s 小时）：%s%s" % (c["id"], c["title"][:44], c["idle_hours"], c["label"]["next_action"], "" if c["label"]["verbatim"] else "〔依据未能逐字核对〕")

    for key, title, col in (("owner", "三、等负责人的", 2), ("main_session", "四、等主会话的", 3)):
        rows = q.get(key) or []
        L += ["", "## %s（%d 张，按缺什么分组，同一组可以一次做完）" % (title, len(rows)), ""]
        for need in NEEDS:
            grp = sorted([c for c in rows if (c["label"].get("needs") or "other") == need[0]], key=lambda r: -(r["idle_hours"] or 0))
            if grp:
                L += ["**%s（%d 张）**" % (need[col], len(grp)), ""] + [line(c) for c in grp] + [""]
        if not rows:
            L.append("- 无")
    for key, title in (("close", "五、该关单的"), ("wait_dep", "六、等别的卡或 PR 的")):
        rows = sorted(q.get(key) or [], key=lambda r: -(r["idle_hours"] or 0))
        L += ["", "## %s（%d 张）" % (title, len(rows)), ""] + [line(c) for c in rows]
        if not rows:
            L.append("- 无")
    h = report["history"]
    L += ["", "## 七、影子和实际派单的对比（自 %s 起累计）" % (h["since"] or "本轮"), "",
          "- 实际发生的派单：%d 次。影子也认为该派：%d 次；影子认为不该派：%d 次；当时还没有判断：%d 次。"
          % (h["dispatched"], h["shadow_agreed"], h["shadow_would_hold"], h["no_opinion"]),
          "- 影子认为不该派的那些，已跑完 %d 次，其中 %d 次不到 60 秒就结束。" % (h["held_runs_finished"], h["held_runs_under_60s"]),
          "", "## 八、各机器此刻的负载", "", "| 机器 | 定位 | 在跑 / 上限 | agent 数 | 厂商 |", "| :--- | :--- | ---: | ---: | :--- |"]
    for m in report["machines"]:
        L.append("| %s | %s | %d / %d | %d | %s |" % (m["name"], m["role"], m["running"], m["wip"], m["agents"], "、".join(m["vendors"])))
    if report["problems"]:
        L += ["", "## 本轮异常", ""] + ["- " + p for p in report["problems"]]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- roadmap (the data lives on the roadmap card; see roadmap.py)

INTAKE = re.compile(r"^\s*【?(?:路线指示|路线图指示)】?[：:]\s*(.+)", re.S)
INTAKE_END = re.compile(r"^\s*(?:结束|撤销|取消)指示[：:\s]*(D\d+)")
NUDGE_HOURS = 12                          # a stalled milestone gets its planner called at most this often


def roadmap_tree(rm: dict, state: dict, t: dt.datetime) -> list[dict]:
    """The roadmap card's tree with finished cards included (cached ten minutes): what completion is counted from."""
    roots = list(dict.fromkeys([rmap.ROOT] + [x for m in rm["milestones"] for x in m["gate"] + m["roots"]]))
    cache = state.get("roadmap_tree") or {}
    if cache.get("key") == ",".join(roots) and cache.get("at") and (t - parse_ts(cache["at"])).total_seconds() < 600:
        return cache["rows"]

    def kids(root: str) -> list[dict]:
        d = mq("issue", "children", root) or {}
        rows = (d.get("unstaged") or []) + [i for st in d.get("stages") or [] for i in st.get("issues") or []] if isinstance(d, dict) else []
        return [{"id": r["identifier"], "title": scrub(r.get("title"))[:120], "status": r.get("status"), "parent_id": root, "metadata": r.get("metadata") or {},
                 "updated": r.get("updated_at")} for r in rows if isinstance(r, dict) and r.get("identifier")]

    rows: dict[str, dict] = {}
    with cf.ThreadPoolExecutor(6) as pool:
        for lst in pool.map(kids, roots):
            for r in lst:
                rows.setdefault(r["id"], r)
    for root in roots:
        if root not in rows and root != rmap.ROOT:
            d = mq("issue", "get", root)
            d = d.get("issue", d) if isinstance(d, dict) else {}
            if d.get("identifier"):
                rows[root] = {"id": root, "title": scrub(d.get("title"))[:120], "status": d.get("status"), "parent_id": None, "metadata": d.get("metadata") or {}, "updated": d.get("updated_at")}
    state["roadmap_tree"] = {"key": ",".join(roots), "at": stamp(t), "rows": list(rows.values())}
    return state["roadmap_tree"]["rows"]


def roadmap_round(rm: dict, cards: list[dict], state: dict, t: dt.datetime, store=None) -> dict:
    """Hang every open card on its milestone, apply the owner's holds, and work out where each milestone stands.
    What a card serves is read from its metadata. A card made before that was the rule, whose title starts with a criterion
    or matches a version, gets the metadata written once; from then on the title means nothing."""
    tree = roadmap_tree(rm, state, t)
    write = store is not None and not dry_run() and bool(live_switch().get("plan"))
    filled = []
    for cid, ids in planner.backfill_links(rm, cards + tree):
        if write and store.get("serves:" + cid) != ids and mq("issue", "metadata", "set", cid, "--key", "roadmap.serves", "--type", "string", "--value", json.dumps(ids, ensure_ascii=False)) is not None:
            store.put("serves:" + cid, ids)
            filled.append(store.audit("link_backfilled", t, cid, note="登记承接的验收指标：%s" % "、".join(ids)))
    parent_of = {r["id"]: r["parent_id"] for r in tree if r.get("parent_id")}
    parent_of.update({c["id"]: c["parent_id"] for c in cards if c.get("parent_id")})
    directives = rmap.active_directives(rm, t)
    blocking: dict[str, list[str]] = {}
    for c in cards:
        for b in c.get("blocked_by") or []:
            blocking.setdefault(b, []).append(c["id"])
    universe, open_ids = [], {c["id"] for c in cards}
    for c in cards:
        c["milestone"], c["milestone_how"] = rmap.milestone_of(c, rm, parent_of)
        if c["milestone_how"] == "标题" and write and not store.get("msfill:" + c["id"]) and \
                mq("issue", "metadata", "set", c["id"], "--key", "roadmap.milestone", "--type", "string", "--value", c["milestone"]) is not None:
            store.put("msfill:" + c["id"], c["milestone"])
            filled.append(store.audit("link_backfilled", t, c["id"], note="登记服务的版本：%s" % c["milestone"]))
        c["support"] = None if c["milestone"] else rmap.support_of(c)
        c["blocking"] = blocking.get(c["id"], [])
        c["held"] = rmap.held_by(c, c["milestone"], directives)
        universe.append({"id": c["id"], "title": c["title"], "status": c["status"], "milestone": c["milestone"], "lane": c["label"]["actor"], "needs": c["label"].get("needs"),
                         "idle_hours": c["idle_hours"], "running": bool(c["active"]), "blocking": list(dict.fromkeys(c["blocking"] + c.get("behind", []))),
                         "closed_at": None, "serves": rmap.serves(c["metadata"])})
    for r in tree:
        if r["id"] not in open_ids:
            universe.append({"id": r["id"], "title": r["title"], "status": r["status"], "milestone": rmap.milestone_of(r, rm, parent_of)[0], "lane": None, "needs": None,
                             "idle_hours": None, "running": False, "blocking": [], "closed_at": parse_ts(r.get("updated")) if r["status"] == "done" else None,
                             "serves": rmap.serves(r.get("metadata") or {})})
    assessed = rmap.assess(rm, universe, t)
    for m in assessed:                                   # work of this version that agents could take right now, side by side
        m["parallel"] = [c["id"] for c in cards if c["milestone"] == m["key"] and c["label"]["actor"] in ("agent_build", "agent_qa") and not c["active"]
                         and not c["held"] and not any(b in open_ids for b in c.get("blocked_by") or [])][:12]
    orphans = [{"id": c["id"], "title": c["title"][:50]} for c in cards if not c["milestone"] and not c["support"] and c["label"]["actor"] != "parent" and c["id"] != rmap.ROOT]
    support = [{"id": c["id"], "title": c["title"][:50], "kind": c["support"]} for c in cards if c["support"]]
    return {"goal": rm["goal"], "milestones": assessed, "directives": directives, "orphans": orphans, "support": support, "filled": filled,
            "current": (rmap.current(assessed) or {}).get("key")}


def intake_directives(cards: list[dict], rm: dict, store, t: dt.datetime) -> list[dict]:
    """The owner adjusts the roadmap with one sentence: a comment on the roadmap card that starts with 路线指示：.
    A small model proposes the structure, the program accepts only a hold or a focus with a stated scope, records it on the card and answers there."""
    root = next((c for c in cards if c["id"] == rmap.ROOT), None)
    out = []
    for x in (root or {}).get("comments") or []:
        if x["by"] != "负责人账号" or x["text"].startswith(CORE_TAG):
            continue
        add, end = INTAKE.match(x["text"]), INTAKE_END.match(x["text"])
        key = "intake:" + hashlib.sha256((x["at"] + x["text"]).encode("utf-8")).hexdigest()[:16]
        if not (add or end) or store.get(key):
            continue
        store.put(key, stamp(t))
        if dry_run():
            continue
        if end:
            ok = rmap.end_directive(rm["directives"], end.group(1), t)
            reply = "%s指示 %s 已结束，相关的卡恢复正常排单。" % (CORE_TAG, end.group(1)) if ok else "%s没有找到还在生效的指示 %s。" % (CORE_TAG, end.group(1))
        else:
            text = add.group(1).strip()
            raw, _ = call_model(
                "把负责人的一句路线指示整理成结构，只输出一行 JSON，不要解释，不要执行任何操作。\n"
                "effect：hold（暂停一类工作）或 focus（优先做一类工作）。scope：用一句话写清哪类工作受影响，照原话的意思，不要扩大。\n"
                "platforms：受影响的平台，取 apple、windows、android、server 中的若干个，不限平台给空数组。milestones：受影响的版本，取 %s 中的若干个，不限给空数组。until：指示写了截止日就给 YYYY-MM-DD，否则 null。\n"
                '输出格式：{"effect":"hold|focus","scope":"...","platforms":[],"milestones":[],"until":null}\n\n负责人的原话：%s' % ("、".join(m["key"] for m in rm["milestones"]) or "（无）", text))
            js = parse_obj(raw)
            keys = {m["key"] for m in rm["milestones"]}
            try:
                d = rmap.add_directive(rm["directives"], text, t, js.get("effect"), js.get("scope"), [p for p in js.get("platforms") or [] if p in PLATFORMS],
                                       [k for k in js.get("milestones") or [] if k in keys], None,
                                       js.get("until") if re.fullmatch(r"\d{4}-\d\d-\d\d", str(js.get("until") or "")) else None)
                ok = True
                reply = "%s已记下指示 %s：%s。范围：%s%s。程序从下一轮起照此排单；要撤销，在这张卡上回「结束指示 %s」。" % (
                    CORE_TAG, d["id"], "暂停" if d["effect"] == "hold" else "优先", d["scope"] or "按版本或平台", "，到 %s" % d["until"] if d["until"] else "", d["id"])
            except (ValueError, TypeError):
                ok, reply = False, "%s这句指示没能整理成明确的范围，没有生效。请换个说法，写清暂停或优先的是哪类工作。" % CORE_TAG
        if ok and mq("issue", "metadata", "set", rmap.ROOT, "--key", "roadmap.directives", "--type", "string", "--value", json.dumps(rmap.prune(rm["directives"]), ensure_ascii=False)) is None:
            ok, reply = False, "%s指示没能写进路线卡，下一轮不会生效。" % CORE_TAG
            store.put(key, None)
        post_comment(rmap.ROOT, reply, "core-intake-" + key[7:])
        out.append(store.audit("directive" if ok else "directive_failed", t, rmap.ROOT, text=x["text"][:120]))
    return out


def maintenance_cap(road: dict, cards: list[dict]) -> None:
    """Once the mainline has moved on to a version that says how much stays behind ({"keep": {"max": N}}), cards of the
    finished versions and cards without a goal share N parallel slots; the rest of the team is for the current version."""
    cur = next((m for m in road["milestones"] if m["key"] == road["current"]), None)
    cap = (cur.get("keep") or {}).get("max") if cur and isinstance(cur.get("keep"), dict) else None
    if not isinstance(cap, int):
        return
    old = [c for c in cards if c.get("milestone") != cur["key"]]
    used = sum(1 for c in old if c["active"])
    for c in old:
        p = c.get("proposal") or {}
        if not p.get("agent") or (c.get("check") or {}).get("verdict") != "go":
            continue
        if used >= cap:
            c["proposal"] = {"blocked": "主线已转到「%s」，这边只留 %d 个并行" % (cur["name"], cap), "kind": p.get("kind")}
            c["check"] = None
        else:
            used += 1


def nudge_planner(road: dict, cards: list[dict], roster: dict, quota: dict, load: dict, holds: dict, store, t: dt.datetime) -> None:
    """A milestone with open cards and nothing running must not sit there: call the planner on one of its sign-off cards,
    one call a round and each card at most twice a day. Not when every open card waits for the owner, the main session or
    another card and every criterion has a card: a planner cannot move those, the page lists them instead."""
    cur = next((m for m in road["milestones"] if m["key"] == road["current"]), None)
    fresh = bool(cur) and bool(cur.get("project")) and not cur["open"] and not cur["complete"]     # a project took over and has nothing lined up yet
    if not cur or not (cur["stalled"] or fresh):
        return
    if not fresh and not any(cur["lanes"].get(k) for k in ("agent_qa", "agent_build", "unclear")):
        return                                               # criteria nobody carries are opened by the program itself (planner.py), not by calling somebody
    rules = "".join("\n负责人现行指示 %s：%s（范围：%s）。不要为这个范围里的工作建卡或派活。" % (d["id"], d["text"], d.get("scope") or "见原话")
                    for d in road.get("directives") or [] if d["effect"] == "hold")
    for c in cards:
        on_root = not cur["gate"] and c["id"] == rmap.ROOT            # a version that is a whole project has no sign-off card here
        if not (c["id"] in cur["gate"] or on_root) or c["active"] or (c.get("proposal") or {}).get("agent"):
            continue
        last = parse_ts(store.get("nudge:" + c["id"]))
        if (last and (t - last).total_seconds() < NUDGE_HOURS * 3600) or c["metadata"].get("core.hold") or c.get("held") or wakeup_not_before(c, t):
            continue
        who = planner_for(c, roster, quota, load, holds)
        a = roster["agents"].get(who)
        if not a:
            continue
        ask = ("里程碑「%s」停住了：还有 %d 张没完成，但没有一张在跑。请逐条核对退出条件，把现在能做的活放出来（改状态、指派、写清下一步）；只有必须主会话或负责人本人做的才留给他们，并写清缺什么。"
               "没人承接的验收指标由程序自己开卡，不用你建；发现还缺别的工作，每件事另起一行写「【后续】事项｜依据：…」，程序核对后开成卡。" % (cur["name"], cur["open"])) + rules
        if on_root:
            ask = ("前面的版本已经全部过了签发，主线按路线图转到「%s」。请在它的项目里核对现状，把第一批能开工的事列出来：每件事另起一行写「【后续】事项｜依据：…」，程序核对后开成卡并派出去；"
                   "需要负责人定的事单独写一行并注明要他定什么。" % cur["name"]) + rules
        c["proposal"] = {"agent": who, "vendor": a["vendor"], "machine": a["machine"], "kind": "规划", "ask": ask, "nudge": True}
        c["check"] = {"verdict": "go", "reason": "", "evidence": "", "verbatim": True, "note": "里程碑停滞，程序规则触发", "model": "rule"}
        return


STRUCT_HOURS = 24                         # the same card is handed to the planner for restructuring at most this often
CRIT_HOURS = 24                           # the same criterion is sent for an evidence check at most this often
CRIT_LINE = re.compile(r"【指标核对】\s*([\w.\-]+)\s*[：:]\s*(达标|未达标)\s*[｜|]\s*(?:证据|缺)\s*[：:]\s*(.+)")
CRIT_WORK = "核对指标"


def planner_for(c: dict, roster: dict, quota: dict, load: dict, holds: dict) -> str | None:
    """Whoever can do a piece of planning right now: the architect the card is assigned to, any architect, or else the
    strongest builder that can be called. No single agent is needed for the work to go on."""
    agents = roster["agents"]
    first = [c["assignee"]] if c["assignee"].startswith("Architect-") else []
    strong = sorted((n for n in agents if n.startswith(("Expert-", "Builder-")) and tier_of(agents[n]) >= 3), key=lambda n: (vendor_rank(quota, agents[n]["vendor"], "hard"), n))
    return next((n for n in dict.fromkeys(first + sorted(n for n in agents if n.startswith("Architect-")) + strong)
                 if can_call(n, roster, quota, load, holds, routing_difficulty(c, "规划"))), None)


def can_call(name: str | None, roster: dict, quota: dict, load: dict, holds: dict, difficulty: str = "normal") -> bool:
    a = roster["agents"].get(name or "")
    return bool(a) and a["online"] and quota["fresh"] and FAMILY.get(a["vendor"] or "") in quota["open"] and a["vendor"] != "codebuddy" \
        and load["agent"].get(name, 0) < a["max"] and name not in holds and (difficulty == "hard" or not model_fit.reserved(a))


def nudge_structure(cards: list[dict], roster: dict, quota: dict, load: dict, holds: dict, store, t: dt.datetime) -> None:
    """Three shapes that leave a card where nobody can move it, each handed to whoever can plan, once a round:
    a card whose next step needs capabilities that no single machine has and that cannot be cut into build and run;
    a parent whose children are all closed (somebody has to say whether the parent is met or what is still missing), and
    a card whose remaining work needs more than one exit (production window, release gate, the owner): it is cut into one card per exit."""
    for c in cards:
        lab = c["label"]
        if c["active"] or (c.get("proposal") or {}).get("agent") or c["metadata"].get("core.hold") or c.get("held") or c["id"] == rmap.ROOT or c.get("late") or wakeup_not_before(c, t):
            continue                                         # (late: its exits and its "parent" are from a judgment made under older rules)
        all_exits = list(dict.fromkeys(x for x in lab.get("exits") or [] if x in EXITS))
        exits = [x for x in all_exits if x != "agent"]
        # Agent + one human/production exit is precisely the mixed case that
        # needs splitting. Counting only non-agent exits strands preparatory work.
        mixed = "agent" in all_exits and bool(exits)
        split_after = NOBODY_MIN / 60 if mixed else PICKUP_HOURS
        if lab["actor"] == "parent" and not c["open_children"] and (c.get("idle_hours") or 0) >= 3:
            ask = ("这张总卡下面的子卡都已关闭，现在没有人在推它。请逐条核对总卡写的验收条件：都达标就写明「通过」和证据；还差的，每件事另起一行写「【后续】事项｜依据：…」，"
                   "程序核对后开成子卡挂在本卡下；必须负责人本人或主会话的生产窗口才能做的，单独写一行并注明缺什么。不用自己建卡。")
        elif lab["actor"] in ("main_session", "owner") and (mixed or len(exits) >= 2) and not c["open_children"] and (c.get("idle_hours") or 0) >= split_after:
            ask = ("这张卡剩下的活要经过不同的手（%s）。先核对最新事实与已有成果，只拆尚未完成且能独立推进的工作，不把最后的授权或签发当成前面准备工作的阻塞。"
                   "每件事另起一行写「【后续】事项｜依据：…」，一行只走一个出口并注明依赖；程序核对后开成子卡挂在本卡下。"
                   "agent 在授权前可独立完成的部分（出候选包、离线实验台验证、文档、准备正常授权所需材料）单独一行。必须先经负责人、生产或签发的步骤仍保留真实依赖与门禁；"
                   "若没有任何独立可做的部分，请只写明实际阻塞及证据，不开空转卡、不重复索要已给的批准。不用自己建卡。" % "、".join(EXITS[x] for x in all_exits))
        elif str((c.get("proposal") or {}).get("blocked") or "").startswith("没有一台机器同时具备"):
            ask = ("这张卡下一步要用到的能力（%s）不在同一台机器上，也分不成出包和实测两段，所以没有 agent 能独自做完。请按机器拆开：每件事另起一行写「【后续】事项｜依据：…」，"
                   "一行只需要一台机器上的能力，程序核对后开成子卡挂在本卡下；拆完在本卡写明本卡自己还剩什么。不用自己建卡。" % "、".join(lab.get("caps") or []))
        else:
            continue
        who = planner_for(c, roster, quota, load, holds)
        last = parse_ts(store.get("struct:" + c["id"]))
        if (last and (t - last).total_seconds() < STRUCT_HOURS * 3600) or not who:
            continue
        a = roster["agents"][who]
        c["proposal"] = {"agent": who, "vendor": a["vendor"], "machine": a["machine"], "kind": "规划", "ask": ask, "nudge": True, "mark": "struct:" + c["id"]}
        c["check"] = {"verdict": "go", "reason": "", "evidence": "", "verbatim": True, "note": "卡的结构挡住了推进，程序规则触发", "model": "rule"}
        load["agent"][who] = load["agent"].get(who, 0) + 1
        return


def criteria_home(m: dict) -> tuple[str, str]:
    """Where a version's acceptance criteria are kept: (card, metadata key)."""
    return (m["criteria_on"], "roadmap.criteria") if m.get("criteria_on") else (rmap.ROOT, "roadmap.c." + m["key"])


def intake_criteria(cards: list[dict], rm: dict, roster: dict, store, t: dt.datetime) -> list[dict]:
    """A QA agent that was asked to check a criterion answers with one fixed line. 达标 with evidence is written to the roadmap;
    未达标 is kept as the gap the planner is told about. Nobody has to carry the answer over by hand."""
    out = []
    by_id = {c["id"]: c for c in cards}
    for m in rm["milestones"]:
        home, key = criteria_home(m)
        changed = False
        for x in (by_id.get(home) or {}).get("comments") or []:
            hit = CRIT_LINE.search(x["text"])
            if not hit or not x["by"].startswith("QA-") or x["by"] not in roster["agents"]:
                continue
            cid, verdict, text = hit.group(1), hit.group(2), hit.group(3).strip()[:200]
            c = next((c for c in m["criteria"] if c["id"] == cid), None)
            seen = "critin:" + hashlib.sha256((x["at"] + x["text"]).encode("utf-8")).hexdigest()[:16]
            if not c or store.get(seen):
                continue
            store.put(seen, stamp(t))
            if dry_run():
                continue
            if verdict == "达标":
                c.update(met=True, met_evidence=text, met_at=stamp(t), met_by=x["by"])
                changed = True
                store.put("critgap:" + cid, None)
            else:
                store.put("critgap:" + cid, text)
            out.append(store.audit("criterion_met" if verdict == "达标" else "criterion_gap", t, home, x["by"], note="%s：%s" % (cid, text[:80])))
        if changed and mq("issue", "metadata", "set", home, "--key", key, "--type", "string", "--value", json.dumps(m["criteria"], ensure_ascii=False)) is None:
            out.append(store.audit("criterion_failed", t, home, note="指标没能写回路线数据"))
    return out


def verify_criteria(road: dict, rm: dict, cards: list[dict], roster: dict, quota: dict, load: dict, holds: dict, store, t: dt.datetime) -> None:
    """A criterion whose cards are all closed but that has no recorded evidence is not met, it is unknown. One a round is handed
    to a QA agent to check against the evidence the criterion asks for; the answer comes back through intake_criteria."""
    by_id = {c["id"]: c for c in cards}
    for m in road["milestones"]:
        if m["complete"]:
            continue
        src = next((x for x in rm["milestones"] if x["key"] == m["key"]), None)
        home = by_id.get(criteria_home(src)[0]) if src else None
        if not home or home["active"] or (home.get("proposal") or {}).get("agent") or home["metadata"].get("core.hold") or store.held(home["id"]):
            continue
        for x in m["criteria"]:
            last = parse_ts(store.get("crit:" + x["id"]))
            if x["state"] != "工单做完了，还没有达标证据" or (last and (t - last).total_seconds() < CRIT_HOURS * 3600):
                continue
            d = routing_difficulty(home, CRIT_WORK)
            pool = sorted((n for n in roster["agents"] if n.startswith("QA-") and can_call(n, roster, quota, load, holds, d)),
                          key=lambda n: (model_fit.rank(FIT, roster["agents"][n], "verify", d), vendor_rank(quota, roster["agents"][n]["vendor"], "reviewer"), load["agent"].get(n, 0), n))
            if not pool:
                return
            a = roster["agents"][pool[0]]
            ask = ("验收指标 %s「%s」下面挂的卡（%s）都已关闭，但路线图上还没有它的达标证据。它要求的证据是：%s。请只读核对这些卡的评论、PR 和附件，不改代码、不动设备。"
                   "回复的第一行必须是这两种之一：「【指标核对】%s：达标｜证据：卡号、PR 号、哈希或附件名」或「【指标核对】%s：未达标｜缺：还差什么」。"
                   % (x["id"], x["text"], "、".join(x["cards"]), x.get("evidence") or "见指标原文", x["id"], x["id"]))
            home["proposal"] = {"agent": pool[0], "vendor": a["vendor"], "machine": a["machine"], "kind": CRIT_WORK, "verb": "核对验收指标", "ask": ask, "mark": "crit:" + x["id"]}
            home["check"] = {"verdict": "go", "reason": "", "evidence": "", "verbatim": True, "note": "指标的卡都关了但没有证据，程序规则触发", "model": "rule"}
            load["agent"][pool[0]] = load["agent"].get(pool[0], 0) + 1
            return


CLOSE_HOURS = 24                          # a card judged finished that the hard rules will not close is sent for a final look at most this often


def nudge_close(cards: list[dict], roster: dict, quota: dict, load: dict, holds: dict, store, t: dt.datetime) -> None:
    """A card judged finished whose last comment does not say so stays open for ever: the program will not close on a guess and
    nobody is asked. One a round goes to a QA agent of another vendor for the final look; its verdict is what the close rule reads."""
    by_id = {c["id"]: c for c in cards}
    for c in cards:
        if c["label"]["actor"] != "close" or closable(c) != LAST_WORD or (c.get("idle_min") if c.get("idle_min") is not None else (c.get("idle_hours") or 0) * 60) < SETTLE_HUMAN_MIN:
            continue
        if c["active"] or (c.get("proposal") or {}).get("agent") or c.get("held") or store.held(c["id"]) or wakeup_not_before(c, t):
            continue
        last = parse_ts(store.get("closeqa:" + c["id"]))
        if last and (t - last).total_seconds() < CLOSE_HOURS * 3600:
            continue
        own_vendors = qa_author_vendors(c, roster, by_id)
        d = routing_difficulty(c, "验收")
        pool = sorted((n for n in roster["agents"] if n.startswith("QA-") and can_call(n, roster, quota, load, holds, d)),
                      key=lambda n: (same_author_brand(roster["agents"][n]["vendor"], own_vendors), model_fit.rank(FIT, roster["agents"][n], "verify", d), vendor_rank(quota, roster["agents"][n]["vendor"], "reviewer"), load["agent"].get(n, 0), n))
        if not pool:
            return
        a = roster["agents"][pool[0]]
        ask = ("这张卡的活看起来已经做完、PR 已合并，但最后一条评论没有写明通过，程序不会凭猜测关单。请只读核对卡上的验收条件、合并的 PR 和证据，不改代码、不动设备。"
               "都齐了：回复以「验收通过」开头，写明依据（PR 号、哈希或附件名）。还差的：写清差什么、谁能做（agent、主会话的生产窗口、发版门、负责人本人），不要写通过。")
        c["proposal"] = {"agent": pool[0], "vendor": a["vendor"], "machine": a["machine"], "kind": "验收", "verb": "收尾验收", "ask": ask, "mark": "closeqa:" + c["id"]}
        c["check"] = {"verdict": "go", "reason": "", "evidence": "", "verbatim": True, "note": "判了该关但没有通过结论，程序规则触发", "model": "rule"}
        load["agent"][pool[0]] = load["agent"].get(pool[0], 0) + 1
        return


class PlanApi:
    """Everything the planner may do on the platform: ask a model, look for a card, create one, write and read its structure,
    leave a comment. What to open is decided in planner.py from facts it is handed; nothing here decides anything."""

    def __init__(self, cards: list[dict], rm: dict, state: dict, models: list[str]):
        self.uuid = {c["uuid"]: c["id"] for c in cards}
        self.models = models
        self.trial = {} if dry_run() else None               # a trial run (DISPATCH_DRY with DISPATCH_PLAN_PREVIEW) asks the models and checks the answers, and writes nothing
        cache = state.get("project_ids") or {}
        self.projects = {m["key"]: cache[m["project"]] for m in rm["milestones"] if m.get("project") in cache}

    def model(self, prompt: str) -> tuple[str, str]:
        return call_model(prompt, timeout=180, order=self.models)

    def search(self, word: str) -> list[str]:
        if self.trial is not None:
            return []
        d = mq("issue", "search", word, "--include-closed")
        rows = d.get("issues", d) if isinstance(d, dict) else d
        out = []
        for r in [r for r in rows or [] if isinstance(r, dict) and r.get("identifier")][:5]:
            desc = r.get("description")
            if desc is None:
                g = mq("issue", "get", r["identifier"])
                desc = (g.get("issue", g) if isinstance(g, dict) else {}).get("description")
            if word in (desc or ""):
                out.append(r["identifier"])
        return out

    def create(self, tk: dict, desc: str) -> str | None:
        if self.trial is not None:
            self.trial["演练-%d" % (len(self.trial) + 1)] = {"metadata": {}, "parent": tk.get("parent"), "title": tk["title"], "desc": desc}
            return "演练-%d" % len(self.trial)
        args = ["issue", "create", "--title", tk["title"], "--description-stdin", "--project", self.projects.get(tk["milestone"]) or project_id(), "--status", "todo", "--output", "json"]
        args += ["--parent", tk["parent"]] if tk.get("parent") else []
        for d in tk.get("deps") or []:
            args += ["--blocked-by", d]
        try:
            r = subprocess.run(MULTICA + args, input=desc, capture_output=True, text=True, timeout=90, env=ENV)
            self.last_error = scrub((r.stderr or r.stdout or "").strip())[-140:] if r.returncode else ""     # why the platform refused, for the audit trail
            d = json.loads(r.stdout)
            return (d.get("issue") or d).get("identifier") if r.returncode == 0 else None
        except (subprocess.TimeoutExpired, ValueError, OSError, AttributeError) as e:
            self.last_error = getattr(self, "last_error", "") or type(e).__name__
            return None

    def set_meta(self, card: str, key: str, value: str) -> bool:
        if self.trial is not None:
            self.trial.setdefault(card, {"metadata": {}, "parent": True})["metadata"][key] = value
            return True
        return mq("issue", "metadata", "set", card, "--key", key, "--type", "string", "--value", value) is not None

    def set_parent(self, card: str, parent: str) -> bool:
        if self.trial is not None:
            return True
        return mq("issue", "update", card, "--parent", parent) is not None

    def get(self, card: str) -> dict:
        if self.trial is not None:
            return {"id": card, "status": "todo", "metadata": dict(self.trial.get(card, {}).get("metadata") or {}), "parent": self.trial.get(card, {}).get("parent")}
        d = mq("issue", "get", card)
        d = d.get("issue", d) if isinstance(d, dict) else {}
        pid = d.get("parent_issue_id")
        return {"id": d.get("identifier"), "status": d.get("status"), "metadata": d.get("metadata") or mq("issue", "metadata", "list", card) or {},
                "parent": self.uuid.get(pid) or (True if pid else None)}

    def comment(self, card: str, body: str, key: str) -> bool:
        return self.trial is not None or post_comment(card, body, key) is not None


def gone_cards(cards: list[dict], roster: dict, state: dict, t: dt.datetime) -> list[dict]:
    """Cards that were open last round and are done now. They are kept a day, so the planner can look at what a finished
    card left behind even when the round it closed in could not reach a model."""
    prev, open_ids = state.get("cards") or {}, {c["id"] for c in cards}
    keep = [g for g in state.get("gone") or [] if g["id"] not in open_ids and (t - (parse_ts(g["at"]) or t)).total_seconds() < 24 * 3600]
    have = {g["id"] for g in keep}

    def read_comments(g):
        raw = mq("issue", "comment", "list", g["id"])
        cs = raw.get("comments") if isinstance(raw, dict) else raw
        if not isinstance(cs, list):
            return
        cs = sorted((x for x in cs if isinstance(x, dict)), key=lambda x: x.get("created_at") or "")
        recent = cs[-3:]
        if planner.plan_of(g.get("metadata") or {}).get("source") == "follow":
            marked = [x for x in cs[:-3] if "【缺陷】" in (x.get("content") or x.get("body") or "")]
            recent = marked + recent
        g["comments"] = [comment_row(x, roster) for x in recent] or g.get("comments") or []
        g["skill_comments"] = skill_rows(cs, roster)

    # A QA reply can arrive after the first closed snapshot. Rotate through the retained
    # follow-up cards, with at most one extra comment read per round.
    follow_cards = [g for g in keep if planner.plan_of(g.get("metadata") or {}).get("source") == "follow"]
    if follow_cards:
        oldest = min(follow_cards, key=lambda g: g.get("comments_checked_at") or g["at"])
        if t - (parse_ts(oldest.get("comments_checked_at") or oldest["at"]) or t) >= dt.timedelta(minutes=10):
            read_comments(oldest)
            oldest["comments_checked_at"] = stamp(t)
    for cid in [i for i in prev if i not in open_ids and i not in have][:8]:
        d = mq("issue", "get", cid)
        d = d.get("issue", d) if isinstance(d, dict) else {}
        if d.get("status") != "done":
            continue                                         # cancelled or moved away: nothing follows from it
        old = prev[cid]
        g = {"id": cid, "at": stamp(t), "title": scrub(d.get("title"))[:120], "desc": scrub(d.get("description"))[:600],
             "comments": old.get("comments") or [], "skill_comments": [],
             "metadata": d.get("metadata") or {}, "runs": old.get("skill_runs", []), "milestone": old.get("milestone"), "support": old.get("support"),
             "parent": old.get("parent_id"), "serves": rmap.serves(d.get("metadata") or {}),
             "assignee": old.get("assignee"), "assignee_vendor": old.get("assignee_vendor"), "built_vendor": old.get("built_vendor")}
        read_comments(g)
        keep.append(g)
    state["gone"] = keep[-40:]
    return state["gone"]


def stage_words(caps: list[str], fleet: dict) -> list[str]:
    plan = stage_plan(caps, fleet)
    return ["出包（%s）" % "、".join(plan[0]), "实测（%s）" % "、".join(plan[1])] if isinstance(plan, list) else []


PLAN_WORDS = {"ticket_created": "开卡", "ticket_linked": "并入已有的卡", "ticket_rejected": "建议没通过校验", "ticket_none": "判定不用开卡", "ticket_failed": "开卡没成功",
              "plan_failed": "规划没出结果", "link_backfilled": "补登记目标归属"}


def planning_doc(plan: dict, road: dict, store, cards: list[dict], t: dt.datetime) -> dict:
    """What the page shows about planning: why each card was opened, what is still waiting for a decision, and how much of
    every version's exit criteria is carried by a card."""
    acts = [e for e in store.actions(t - dt.timedelta(hours=24), limit=4000) if e["kind"] in PLAN_WORDS]
    n = lambda kind: sum(1 for e in acts if e["kind"] == kind)
    cover = []
    for m in road["milestones"]:
        st = [x["state"] for x in m["criteria"]]
        cover.append({"key": m["key"], "name": m["name"], "criteria": len(st), "met": st.count("已达成"), "carried": st.count("在做"),
                      "unproven": st.count("工单做完了，还没有达标证据"), "uncovered": st.count("没有工单承接"), "parallel": m.get("parallel") or [],
                      "gate_left": [g for g in m.get("gate") or [] if g in {c["id"] for c in cards}],
                      "list": [{"id": x["id"], "text": x["text"][:60], "state": x["state"], "cards": x["cards"][:6]} for x in m["criteria"]]})
    sup: dict[str, int] = {}
    for c in road.get("support") or []:
        sup[c["kind"]] = sup.get(c["kind"], 0) + 1
    return {"live": bool(live_switch().get("plan")), "models": plan.get("models") or [], "created_24h": n("ticket_created"), "linked_24h": n("ticket_linked"),
            "rejected_24h": n("ticket_rejected") + n("ticket_none"), "failed_24h": n("ticket_failed") + n("plan_failed"),
            "decisions": [{"at": e["at"], "what": PLAN_WORDS[e["kind"]], "card": e.get("card"), "title": e.get("title") or "", "source": planner.SOURCES.get(e.get("source") or "", ""),
                           "note": e.get("note") or "", "serves": e.get("milestone"), "criteria": e.get("criteria") or []} for e in acts[-30:]],
            "waiting": [{"source": planner.SOURCES[f["source"]], "evidence": f["evidence"][:140], "state": {"new": "等这一轮或下一轮规划", "retry": "上次没出结果，会再试", "failed": "试了三次没成，稍后再试"}.get(f["state"], f["state"])}
                        for f in (plan.get("waiting") or [])[:12]],
            "coverage": cover, "support": {rmap.SUPPORT[k]: v for k, v in sup.items()}, "orphans": len(road.get("orphans") or []),
            "stranded": plan.get("stranded") or []}


def intel_doc(store, t: dt.datetime) -> dict:
    """What the system page shows of the model record: who is good at what by our own numbers, which models are new and
    where they stand, what is held back after a fault, and who took over from whom."""
    acts = store.actions(t - dt.timedelta(hours=24), 2000)
    profiles = INTEL.profiles(t - dt.timedelta(days=45))
    try:
        grades = evals.latest(store.db)
    except Exception:
        grades = []
    qa = INTEL.db.execute("SELECT count(*), COALESCE(sum(verdict='pass'), 0), COALESCE(sum(verdict='returned'), 0) FROM work WHERE verdict IS NOT NULL AND at>=?", (stamp(t - dt.timedelta(days=45)),)).fetchone()
    return {"domains": intel.DOMAINS, "profiles": [p for p in profiles if p["n"] >= 3],
            "effort_fit": {"profiles": list(FIT.values()), "paired_bench": model_fit.comparisons(store.db, stamp(t - dt.timedelta(days=30))), "trusted_rows": sum(p["n"] for p in FIT.values()),
                           "unknown_or_legacy": INTEL.db.execute("SELECT count(*) FROM work WHERE at>=? AND result IS NOT NULL AND COALESCE(effort_src,'unknown') NOT IN ('dispatch','runtime')", (stamp(t - dt.timedelta(days=45)),)).fetchone()[0]},
            "grades": grades,                               # the graded tasks: every (model, level) measured, best first
            "subscription": subscription_usage.report(INTEL.db, t),
            "arena_30d": intel.arena_view(t - dt.timedelta(days=30)),
            "checked": {"n": qa[0], "passed": qa[1], "returned": qa[2]},
            "facts": intel.facts(INTEL.db, evals.facts_file(), grades, stamp(t - dt.timedelta(days=45))),   # maker's pages, public boards, our own measurements; each with where and when
            "price_gaps": evals.price_gaps(),
            "models": [dict(m, state_text=intel.STATES.get(m["state"], m["state"]), bench=INTEL.bench_score(m["name"])) for m in INTEL.models()],
            "holds": [{"what": k, "kind": intel.FAULT_WORDS[v["kind"]], "until": v["until"], "why": v.get("why")} for k, v in sorted(FAULT_HOLDS.items())],
            "faults_24h": {intel.FAULT_WORDS.get(k, k): n for k, n in sorted(__import__("collections").Counter(a.get("fault") for a in acts if a.get("fault")).items())},
            "substitutes_24h": [{"at": a["at"], "card": a["card"], "to": a["agent"], "after": a.get("after"), "why": a.get("why")} for a in acts if a["kind"] == "substitute"][-12:],
            "explored_24h": INTEL.db.execute("SELECT count(*) FROM work WHERE explore=1 AND at>=?", (stamp(t - dt.timedelta(hours=24)),)).fetchone()[0],
            "judge_order": list(JUDGE_ORDER), "standby": standby_doc(store, acts, t)}


def standby_doc(store, acts: list[dict], t: dt.datetime) -> dict:
    """The last tier, as the page shows it: which seats stand by, which of their models passed the graded tasks, the last drill and what it handed out."""
    month = store.actions(t - dt.timedelta(days=30), 4000)
    drills = [a for a in month if a["kind"] == "drill"]
    return {"rule": "Claude、Codex、Gemini 额度同时停派时，文档、测试和常规修复这类低风险卡交给备用工位：只提 PR 不合并，异厂最强工位验收后才关；CodeBuddy 仍按负责人指示停派",
            "seats": [{"name": n, "model": m, "passed": m in PASSED} for n, m in sorted(STANDBY_SEATS.items())],
            "passed": sorted(set(STANDBY_SEATS.values()) & PASSED), "bar": STANDBY_BAR, "max_per_round": STANDBY_MAX,
            "last_drill": drills[-1]["at"] if drills else None, "drills_30d": len(drills),
            "handed_30d": [{"at": a["at"], "card": a["card"], "to": a["agent"], "machine": a.get("machine")} for a in month if a["kind"] == "dispatch" and a.get("standby")][-10:]}


def upkeep_doc(store, t: dt.datetime) -> dict:
    """What the upkeep job (fleet/upkeep.py) last found, cut down for the system page: disks, tools and projects, what
    has gone stale. A task that has not reported for two days is said out loud."""
    d = load_json(OUT_DIR / "UPKEEP.json", {})
    late = [k for k in ("models", "storage", "assets", "skills", "watch", "audit", "computer", "clients") if not d.get(k) or (t - (parse_ts(d[k].get("at")) or t - dt.timedelta(days=9))).total_seconds() > 2 * 86400 or d[k].get("error")]
    try:
        states = dict(store.db.execute("SELECT state, count(*) FROM asset GROUP BY state").fetchall())
        trying = [dict(r) for r in store._rows("SELECT name, state, licence, version, latest, note FROM asset WHERE kind='开源项目' ORDER BY state, name")][:30]
        cleaned = store.db.execute("SELECT count(*), COALESCE(sum(kb), 0) FROM cleanup WHERE done=1 AND at>=?", (stamp(t - dt.timedelta(days=7)),)).fetchone()
        by_rule = [{"machine": r[0], "rule": r[1], "n": r[2], "gb": round(r[3] / 1048576, 1), "why": r[4], "undo": r[5]} for r in store.db.execute(
            "SELECT machine, rule, count(*), COALESCE(sum(kb), 0), max(evidence), max(undo) FROM cleanup WHERE done=1 AND at>=? GROUP BY 1, 2 ORDER BY 4 DESC", (stamp(t - dt.timedelta(days=7)),))]
    except Exception:
        states, trying, cleaned, by_rule = {}, [], (0, 0), []
    comp, kept = d.get("computer") or {}, next((a.get("kept") for a in reversed(store.actions(t - dt.timedelta(days=2), 2000)) if a["kind"] == "cleanup_runs"), None)
    return {"late": late, "disks": (d.get("storage") or {}).get("machines") or [], "listed_for_cleanup": (d.get("storage") or {}).get("cleaned") or [],
            "cleaned_7d": {"n": cleaned[0], "gb": round(cleaned[1] / 1048576, 1)}, "asset_states": states, "projects": trying,
            "newer": (d.get("watch") or {}).get("newer") or [], "dead_names": (d.get("audit") or {}).get("dead_names") or [],
            "thin_chains": (d.get("audit") or {}).get("thin_chains") or [], "stale": ((d.get("audit") or {}).get("stale") or [])[:20],
            "new_models": (d.get("models") or {}).get("new") or [], "computer": computer.stats(store.db),
            "cleaned_by_rule": by_rule, "kept_why": kept or {}, "rules": (d.get("storage") or {}).get("rules") or [],
            "desks": [{"machine": m.get("machine"), "reached": m.get("reached"), "locked": (m.get("desk") or {}).get("locked"), "idle_s": (m.get("desk") or {}).get("idle_s"),
                       "leave_alone": (m.get("desk") or {}).get("leave_alone"), "collected": m.get("collected"),
                       "passes": [{"target": x.get("target"), "ok": x.get("ok"), "note": (x.get("note") or x.get("stood_down") or "")[:120]} for x in m.get("passes") or []]} for m in comp.get("machines") or []],
            "joint": (comp.get("joint") or [])[:12],                     # which model used which screen tool, and how it went
            "tools": (d.get("assets") or {}).get("computer_tools") or [], "candidates": (d.get("assets") or {}).get("candidates") or [],
            "dependencies": (d.get("assets") or {}).get("dependencies") or [], "fields": (d.get("watch") or {}).get("fields") or {},
            "retiring": (d.get("audit") or {}).get("retiring") or [], "clients": d.get("clients") or {}, "skill_lab": d.get("skills") or {}}


def trace(card: str) -> int:
    """Everything the core did with one card, in order: why it was opened, every hand-out and how it ended, the close."""
    store = core_store.Store(STORE_FILE)
    rows = [(e["at"], "%s%s%s" % (PLAN_WORDS.get(e["kind"], e["kind"]), " → %s" % e["agent"] if e.get("agent") else "",
                                  "：%s" % (e.get("note") or e.get("reason") or e.get("evidence") or e.get("work") or "") if (e.get("note") or e.get("reason") or e.get("evidence") or e.get("work")) else ""))
            for e in store.trail(card)]
    rows += [(l["issued_at"], "派单 L%d → %s（%s）：%s%s" % (l["id"], l["agent"], l["work"], l["state"], "，%s" % l["reason"] if l.get("reason") else "")) for l in store.leases_of(card)]
    for k, rec in store.items("ticket:"):
        if isinstance(rec, dict) and rec.get("card") == card:
            rows.append((rec.get("at") or "", "开单记录 %s：%s" % (k[7:], rec.get("state"))))
    for at, line in sorted(rows):
        print("%s  %s" % (at, line))
    if not rows:
        print("台账里没有 %s 的记录" % card)
    return 0


def ops_tick() -> None:
    """The five-minute timer also drives the operations watch (the CI runner pools, fleet/ci_watch.py). It is started on its
    own before the round takes the lock, so a slow, stuck or failed round never delays it; it keeps its own lock and state."""
    try:
        with open(STATE_DIR / "ops.log", "a", encoding="utf-8") as out:
            for job in ("ci_watch.py", "upkeep.py"):       # upkeep: models, tools, disks (fleet/upkeep.py); it paces itself by the hour
                if (HERE / job).exists():
                    subprocess.Popen([sys.executable, str(HERE / job)], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True, env=ENV)
    except OSError:
        pass


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "trace":
        return trace(sys.argv[2])
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if not dry_run() and (HERE / "ci_watch.py").exists():
        ops_tick()                              # on every wake-up, timer or event: launchd does not start the timer again while a long round of it still runs; the watch paces itself
    lock = LOCK_FILE.open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        AGAIN_FILE.touch()                      # the round that holds the lock runs once more when it is done
        log("another round is running; asked it to run again")
        return 0
    trigger = "event" if "--event" in sys.argv else "timer"
    rc = 0
    for _ in range(3):
        AGAIN_FILE.unlink(missing_ok=True)
        rc = round_once(trigger)
        if not AGAIN_FILE.exists():
            break
        trigger = "event"
    return rc


def round_once(trigger: str = "timer") -> int:
    t0, t = time.time(), now()
    laps, lap_at = {}, [t0]                                   # where a round's seconds go: read, judge, hand out, plan, report

    def lap(name: str) -> None:
        laps[name] = round(time.time() - lap_at[0])
        lap_at[0] = time.time()
    state = load_json(STATE_FILE, {})
    if state.get("schema") != SCHEMA:
        state = {"schema": SCHEMA, "pr_cache": state.get("pr_cache", {}), "ton_cache": state.get("ton_cache", {})}
    global INTEL
    store = core_store.Store(STORE_FILE)
    INTEL = intel.Intel(store.db)  # settle and learn even on the first round after process restart
    repaired = INTEL.reconcile_closed()
    if repaired:
        store.audit("model_history_repaired", t, None, rows=repaired)
        store.db.commit()
    fleet = load_fleet()
    roster = gather_roster(fleet)
    problems = []
    if not roster["agents"]:
        log("cannot read the agent list; nothing written")
        return 1
    if roster["unknown_runtimes"]:
        problems.append("登记表里没有这些运行环境：%s（改 fleet/machines.json）" % "、".join(roster["unknown_runtimes"]))
    root_md = mq("issue", "metadata", "list", rmap.ROOT) or {}
    rm = rmap.parse(root_md, {c: mq("issue", "metadata", "list", c) or {} for c in rmap.criteria_cards(root_md)})
    cards = gather_cards(roster, state, next_projects(rm, state), store.handouts())
    if not cards:
        log("no open cards returned; nothing written")
        return 1
    subscription_usage.record(store.db, (f for c in cards for f in c.pop("usage_facts", [])))
    attach_facts(cards, state)
    events = record_reality(cards, state)
    settled = settle_leases(store, cards, roster, t)
    receipt_counts = {"observed": 0, "bound_leases": 0}
    for c in cards:
        if c.get("receipt_rows"):
            receipt_counts["observed"] += len(c["receipt_rows"])
            receipt_counts["bound_leases"] += len(beads.bound_receipts(c, store.leases_of(c["id"])))
    if not dry_run():
        store.put("beads:receipt-shadow", dict(receipt_counts, at=stamp(t)))
    settled += intake_directives(cards, rm, store, t)
    settled += intake_criteria(cards, rm, roster, store, t)
    directives = rmap.active_directives(rm, t)
    quota = quota_gate()
    FAULT_HOLDS.clear()
    if not dry_run() and any(v.get("kind") == "login" for v in faults_now(store, t).values()):
        lift_verified_logins(store, channel_states(), t)
    FAULT_HOLDS.update(faults_now(store, t))
    CLIENT_YIELDS.clear()
    CLIENT_YIELDS.update({k: v["until"] for k, v in ((store.get("clients:state") or {}).get("yield") or {}).items() if (v.get("until") or "") > stamp(t)})
    BANDS.clear()
    BANDS.update(INTEL.bands(t - dt.timedelta(days=45)))
    FIT.clear()
    FIT.update(model_fit.read(INTEL, t - dt.timedelta(days=45)))
    RUNTIMES.clear()
    RUNTIMES.update(INTEL.runtimes(t - dt.timedelta(days=7)))
    ENTRIES.clear()
    ENTRIES.update(store.get("computer:entries") or {})
    note_machine_changes(store, fleet, t)
    global STOPPED_IDS
    STOPPED_IDS = {a["id"] for a in roster["agents"].values() if a.get("vendor") == "codebuddy"}
    STANDBY_SEATS.clear()
    STANDBY_SEATS.update({n: intel.base(a.get("model")) for n, a in roster["agents"].items() if n.startswith(STANDBY) and a.get("vendor") != "codebuddy"})
    PASSED.clear()
    PASSED.update(g["model"] for g in evals.latest(store.db) if g.get("answered", 0) >= 3 and (g.get("score") or 0) >= STANDBY_BAR)
    quota = dict(quota, night=night_families(roster, t))      # half-price seats online inside the off-peak window
    if quota["fresh"] and drill_due(t):                       # a drill: this one round treats the three main vendors as closed; real cards, real hand-outs
        quota = dict(quota, open=[f for f in quota["open"] if f not in MAIN_FAMILIES], drill=True)
        settled.append(store.audit("drill", t, None, closed=sorted(MAIN_FAMILIES), open=quota["open"]))
        log("drill: the three main vendors count as closed for this round; open: %s" % quota["open"])
    known = INTEL.models()
    JUDGE_EXTRA[:] = [call_name(m["name"]) for m in known if m["judge"] and m["state"] == "pooled"]
    JUDGE_TRIAL[:] = [call_name(m["name"]) for m in known if m["state"] == "trial" and m["name"].startswith(("gemini-", "gpt-", "grok"))]
    JUDGE_ORDER[:] = judge_order(quota, t)
    slow = bool(JUDGE_ORDER) and not any(m.startswith(("gemini-", "gpt-")) for m in JUDGE_ORDER)      # only Grok is left to ask: about a hundred seconds an answer
    lap("read")
    settled += invalidate_by_ledger(cards, state, t, store=store)
    relabelled = label_cards(cards, state, rm=rm, directives=directives, road=rmap.version(rm, t), scarce=slow, budget=JUDGE_SECS)
    fold_owner_chains(cards)
    lap("judge")
    for c in cards:                                          # what the program wrote on a card it opened is not left to be guessed again
        p = planner.plan_of(c["metadata"])
        if p:
            c["model_label"] = c["label"]
            c["label"] = dict(c["label"], caps=list(dict.fromkeys((c["label"].get("caps") or []) + [x for x in p.get("caps") or [] if x in CAPS])),
                              end=p["end"] if c["label"].get("end") == "other" and p.get("end") in ENDS else c["label"].get("end"))
    for cid in release_unprivileged(cards):
        settled.append(store.audit("released_to_seat", t, cid, note="判给主会话，但所写的下一步没有一件是主会话才能做的，退回普通工位"))
    mark_unlocks(cards)
    road = roadmap_round(rm, cards, state, t, store)
    settled += road.pop("filled")
    state["road_done"] = [m["key"] for m in road["milestones"] if m["complete"]]
    for c in cards:
        c["is_gate"] = any(c["id"] in m["gate"] for m in rm["milestones"])
    if not rm["milestones"]:
        problems.append("路线卡 %s 上还没有路线数据，本轮不按版本排优先级" % rmap.ROOT)
    sort_for_dispatch(cards, directives)
    failed = [c["id"] for c in cards if c["label"].get("failed")]
    if failed:
        problems.append("小模型没给出合法判断，按「看不出」处理，下一轮再问：%s" % "、".join(failed[:12]))
    again = [c["id"] for c in cards if c.get("again")]
    if again:
        late = sum(1 for c in cards if c.get("late"))
        problems.append("%d 张卡这一轮没有重新判定（%s），沿用上一次的判断，下一轮再问" % (len(again), "只剩慢的模型可问" if slow else "判卡时间用完，其中 %d 张先不新派" % late if late else "模型没答上"))
    if not quota["fresh"]:
        problems.append("额度分配表（TON-740）不是最新的（%s 分钟前），本轮一单都不放行" % quota.get("age_min"))
    load = count_load(cards, roster)
    holds, quarantined = store.agents_on_hold(t), store.quarantined(t)
    prev = state.get("cards") or {}
    open_ids = {c["id"] for c in cards}
    cards_by_id = build_card_lookup(cards, state, roster)
    mainline_wanted_caps: set[str] = set()
    for mc_card in cards:
        if (mc_card["label"]["actor"] in ("agent_qa", "agent_build")
                and is_urgent_mainline_card(mc_card)
                and not mc_card.get("held")
                and not mc_card["metadata"].get("core.hold")
                and not [b for b in mc_card.get("blocked_by") or [] if b in open_ids]):
            mainline_wanted_caps.update(set(mc_card["label"].get("caps") or ()) & SCARCE_CAPS)
    to_check = []
    for c in cards:
        c["proposal"], c["check"] = None, None
        built = next((r["agent"] for r in reversed(c["runs"]) if r["agent"].startswith(BUILDERS + LIGHT_BUILDERS + STANDBY) and r["status"] not in ACTIVE_RUN), None)
        c["built_by"], c["built_vendor"] = built, (roster["agents"].get(built) or {}).get("vendor")
        c["cross_checked"] = cross_checked(c, roster)
        c["qa_done"] = qa_done(c, roster)
        if c["label"]["actor"] not in ("agent_qa", "agent_build") or c["active"]:
            continue
        deps = [b for b in c.get("blocked_by") or [] if b in open_ids]
        if deps:
            c["proposal"] = {"blocked": "前置卡还没完成：%s" % "、".join(deps), "dep": True}
            continue
        if c["metadata"].get("core.hold"):
            c["proposal"] = {"blocked": "卡上标了不由程序处理（core.hold）"}
            continue
        if c.get("held"):
            c["proposal"] = {"blocked": "负责人指示暂停（%s）：%s" % (c["held"]["id"], c["held"]["text"][:40]), "held": c["held"]["id"]}
            continue
        if not is_urgent_mainline_card(c) and (set(c["label"].get("caps") or ()) & mainline_wanted_caps):
            c["proposal"] = {"blocked": "稀缺真机/虚拟机槽位优先保留给 1.3/1.5 主线"}
            continue
        wait = not_before(c, t)
        if wait:                                            # the card itself says when: a seat sent before then can only answer "not yet"
            c["proposal"] = _time_gate_block(wait, t, "验收" if c["label"]["actor"] == "agent_qa" else "继续做")
            continue
        gate, avoid = card_gate(store, c, t, quarantined, roster)
        who = delivered_unanswered(c)
        if who and not gate:                                # the builder has just handed in and nothing was written since: the next step is another vendor's look, not the same builder again
            c["label"] = dict(c["label"], actor="agent_qa", work="verify", next_action=("核对 %s 刚交付的成果有没有达到卡上的要求；没达到就写明还差什么" % who)[:80])
        if gate:
            c["proposal"] = {"blocked": gate, "kind": "验收" if c["label"]["actor"] == "agent_qa" else "继续做", "quarantined": True}
            continue
        if c.get("late"):                                   # judged before the latest change (or under older rules) and not yet again: nothing new goes out on an old judgment
            c["proposal"] = {"blocked": "这一轮还没轮到重判，下一轮重判后再派", "kind": "验收" if c["label"]["actor"] == "agent_qa" else "继续做"}
            continue
        p = propose(c, roster, fleet, quota, load, avoid, holds, cards_by_id=cards_by_id, t=t)
        c["proposal"] = p
        if p and p.get("agent"):
            old = prev.get(c["id"]) or {}
            was = old.get("proposal") or {}
            same = old.get("fp") == c["fp"] and (was.get("agent") or was.get("checked_agent")) == p["agent"] and old.get("check") and old["check"].get("reason") != "violates_decision"
            c["check"] = old["check"] if same else None
            if not same:
                to_check.append((c, p))     # asked all at once below: one model call after another made a round with six new hand-outs take a minute and a half
            if not same or c["check"]["verdict"] == "go":   # count it, so one round does not pile every card on one agent
                load["agent"][p["agent"]] = load["agent"].get(p["agent"], 0) + 1
                load["machine"][p["machine"]] = load["machine"].get(p["machine"], 0) + 1
                load.setdefault("running", {})[p["agent"]] = (load.get("running") or {}).get(p["agent"], 0) + 1
    if to_check:
        with cf.ThreadPoolExecutor(min(8, len(to_check))) as pool:
            for (c, p), k in zip(to_check, pool.map(lambda cp: last_check(cp[0], cp[1], fleet), to_check)):
                c["check"] = k
    for c in cards:
        route_hold(c)
    maintenance_cap(road, cards)
    nudge_planner(road, cards, roster, quota, load, holds, store, t)
    nudge_structure(cards, roster, quota, load, holds, store, t)
    verify_criteria(road, rm, cards, roster, quota, load, holds, store, t)
    nudge_close(cards, roster, quota, load, holds, store, t)
    acted = settled + act(cards, roster, fleet, store, t, clock=now)
    sent = {e["card"] for e in acted if e.get("kind") == "dispatch"}
    left = sorted(c["id"] for c in cards if (c.get("proposal") or {}).get("agent") and (c.get("check") or {}).get("verdict") == "go" and not c["active"] and c["id"] not in sent
                  and (c.get("idle_min") or 0) >= settle_min(c) and not store.held(c["id"]))      # could have gone out this round and did not: this is what idle seats are measured against
    lap("hand_out")
    # planning is a step of the round like any other: what should exist and does not is opened here, whoever is or is not online.
    # It comes after the hand-outs: a planning model that takes two minutes must not keep waiting work from going out,
    # and a card opened here is handed out by the next round either way (its creation is an event).
    cfg = live_switch()
    if cfg.get("plan") and not dry_run() and not store.get("plan_since"):
        store.put("plan_since", stamp(t))
    models = list(JUDGE_ORDER) if quota["fresh"] else []
    preview = dry_run() and bool(os.environ.get("DISPATCH_PLAN_PREVIEW"))
    api = PlanApi(cards, rm, state, models)
    plan = planner.plan_round(api, rm, road, cards, gone_cards(cards, roster, state, t), ci_status(t), roster, store, t,
                              {"core_tag": CORE_TAG, "root": rmap.ROOT, "dry": dry_run() and not preview, "live": bool(cfg.get("plan")) or preview, "caps": CAPS, "ends": ENDS, "platforms": PLATFORMS,
                               "works": list(WORK_ROLE), "standing": STANDING_RULES, "parse": parse_obj, "squash": squash, "stages": lambda caps: stage_words(caps, fleet),
                               "doable": lambda caps: (lambda p: p if isinstance(p, str) else None)(stage_plan(caps, fleet)),
                               "machines": ["%s：%s" % (m["name"], "、".join(m.get("caps") or []) or "无特殊能力") for m in fleet["machines"].values()],
                               "models": models, "since": store.get("plan_since")})
    acted += plan["events"]
    problems += plan["problems"]
    if preview:
        save_json(OUT_DIR / "PLAN_PREVIEW.json", {"events": plan["events"], "waiting": plan["waiting"], "cards": api.trial})
    queues: dict[str, list] = {}
    for c in cards:
        queues.setdefault(c["label"]["actor"], []).append(
            {k: c.get(k) for k in ("id", "title", "status", "assignee", "idle_hours", "idle_min", "active", "facts", "label", "proposal", "check", "milestone", "milestone_how", "blocking")} | {"held": (c.get("held") or {}).get("id")})
    running = count_load(cards, roster)["machine"]
    working = {}
    for c in cards:
        for r in c["runs"]:
            if r["status"] in ACTIVE_RUN:
                working.setdefault(r["agent"], []).append({"card": c["id"], "title": c["title"][:50], "status": r["status"], "since": r.get("started") or r.get("created")})
    lap("plan")
    done_by = INTEL.runtimes(t - dt.timedelta(days=7)) if INTEL else {}       # which machine really finished work with which vendor
    report = {"schema": SCHEMA, "updated_at": stamp(), "trigger": trigger, "model": MODEL_ORDER[0], "relabelled": relabelled, "total": len(cards), "secs": round(time.time() - t0),
              "queues": queues, "counts": {k: len(v) for k, v in queues.items()}, "history": settle_history(cards), "new_dispatches": events, "problems": problems,
              "live": live_switch(), "acted": acted, "roadmap": road, "actions_24h": store.actions(t - dt.timedelta(hours=24)),
              "leases": store.live(), "quarantine": list(store.quarantined(t).values()), "agent_holds": list(holds.values()),
              "not_closable": {c["id"]: closable(c) for c in cards if c["label"]["actor"] == "close" and closable(c)},
              "quota": quota, "machine_names": {k: v["name"] for k, v in fleet["machines"].items()}, "working": working,
              "agents": {n: {"machine": a["machine"], "vendor": a["vendor"], "model": a["model"], "online": a["online"], "busy": a["busy"]} for n, a in roster["agents"].items()},
              "machines": [{"id": k, "name": v["name"], "role": v["role"], "wip": v.get("wip") or 0, "running": running.get(k, 0), "platforms": v.get("platforms") or [],
                            "caps": v.get("caps") or [], "busy": v.get("busy") or [],
                            "agents": sum(1 for a in roster["agents"].values() if a["machine"] == k),
                            "online": sum(1 for a in roster["agents"].values() if a["machine"] == k and a["online"]),
                            "vendors": sorted({a["vendor"] for a in roster["agents"].values() if a["machine"] == k and a["vendor"]}),
                            "proven": proven(k, sorted({a["vendor"] for a in roster["agents"].values() if a["machine"] == k and a["vendor"]}), done_by)} for k, v in fleet["machines"].items()]}
    report["batches"] = {key: {need: [c["id"] for c in queues.get(key) or [] if (c["label"].get("needs") or "other") == need] for need, *_ in NEEDS}
                         for key in ("owner", "main_session")}
    report["ci"] = ci_status(t)
    if report["ci"].get("stale"):
        problems.append("CI 看守（fleet/ci_watch.py）超过 20 分钟没有更新，runner 池现在没人看")
    if (HERE / "listener").is_dir() and not os.environ.get("DISPATCH_NO_DEVICES") and listener_drift():
        problems.append("事件监听装着的版本和仓库里的不一样：%s（改仓库里的 fleet/listener/，再跑 fleet/listener/install.sh）" % "、".join(listener_drift()))
    rounds = ((store.get("rounds") or []) + [[stamp(t), round(time.time() - t0), len(store.live()), len(left)]])[-600:]
    store.put("rounds", rounds)
    report["left"] = left
    report["output"] = real_output(store, cards, roster, state, t, rounds)
    plan["stranded"] = planner.landed(cards, store, t)
    plan["models"] = models
    if plan["stranded"]:
        problems.append("程序开的卡过了半小时还没有着落：%s" % "、".join("%s（%s）" % (x["card"], x["why"][:24]) for x in plan["stranded"][:6]))
    report["planning"] = planning_doc(plan, road, store, cards, t)
    INTEL.verdicts({**{g["id"]: None for g in state.get("gone") or [] if g.get("status") in (None, "done")}, **{c["id"]: c["label"]["actor"] for c in cards}})
    flush_calls(store, t)
    for name, verdict in INTEL.review_trials(t):
        store.audit("model_state", t, None, model=name, state=verdict)
    report["intel"] = intel_doc(store, t)
    report["upkeep"] = upkeep_doc(store, t)
    report["idle"] = idle_reasons(cards)
    report["critical"] = critical_roots(cards)
    locked = [m["name"] for m in fleet["machines"].values() if "android-device" in (m.get("busy") or [])]
    report["blockers"] = [{"what": "%s 上的安卓平板锁着屏" % "、".join(locked), "who": "owner", "do": "解锁平板并保持亮屏",
                           "cards": [c["id"] for c in cards if "android-device" in (c["label"].get("caps") or []) or c["label"].get("needs") == "device_android"]}] if locked else []
    nobody: dict[str, list[str]] = {}
    for c in cards:
        b = str((c.get("proposal") or {}).get("blocked") or "")
        if b.startswith(NO_MACHINE):
            nobody.setdefault(b.split("：", 1)[-1], []).append(c["id"])
    for m in fleet["machines"].values():
        for why in dict.fromkeys((m.get("reserved") or {}).values()):
            ids = [c["id"] for c in cards if why in str((c.get("proposal") or {}).get("blocked") or "")]
            if ids:
                report["blockers"].append({"what": why, "who": "owner", "do": "放行后程序自己接着派", "cards": ids})
    report["blockers"] += [{"what": "没有机器能做：%s" % "；".join(CAPS.get(x, x) for x in what.split("、")), "who": "owner", "do": "指定一台让 agent 这样用的机器，或由你本人实测",
                            "cards": ids} for what, ids in sorted(nobody.items())]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    lap("report")
    report["laps"] = dict(laps)
    save_json(OUT_DIR / "DISPATCH_SHADOW.json", report)
    (OUT_DIR / "DISPATCH_SHADOW.md").write_text(render(report), encoding="utf-8")
    save_json(OUT_DIR / "BUTLER_SYSTEM.json", system_doc(report, cards))
    prev_state_cards = state.get("cards") or {}
    state["cards"] = {c["id"]: {"fp": kept_fp(c), "last_activity": c["last_activity"], "comments": c["comments"], "skill_comments": c.get("skill_comments", []), "receipt_rows": c.get("receipt_rows", []), "skill_runs": [{"agent":r["agent"],"status":r["status"]} for r in c.get("runs",[]) if c.get("skill_comments") and r["status"]=="completed"], "n_comments": c["n_comments"],
                                **({"n_asks": c["n_asks"], "said": c["said"]} if "said" in c else {}),
                                "label": c.get("model_label") or c["label"], "proposal": c["proposal"], "check": c["check"],
                                "ledger_unblocked_at": c.get("ledger_unblocked_at") or (prev_state_cards.get(c["id"]) or {}).get("ledger_unblocked_at"),
                                "milestone": c.get("milestone"), "support": c.get("support"), "parent_id": c.get("parent_id"),
                                "assignee": c.get("assignee"), "assignee_vendor": c.get("assignee_vendor"), "built_vendor": c.get("built_vendor")} for c in cards}
    state["updated_at"] = stamp()
    save_json(STATE_FILE, state)
    heartbeat(store, t)
    log("core round ok (%s): %d cards, relabelled %d, queues %s, acted %s, live leases %d, %ds %s%s"
        % (trigger, len(cards), relabelled, report["counts"], [(e["kind"], e["card"]) for e in acted] or "nothing", len(report["leases"]), round(time.time() - t0),
           "+".join("%s %d" % kv for kv in laps.items()),
           " | problems: %d" % len(problems) if problems else ""))
    return 0


def merged_prs(state: dict, t: dt.datetime, hours: int = 24) -> list[str] | None:
    """Merge times of the PRs merged in the last `hours` (cached ten minutes). None when the repository cannot be asked."""
    cache = state.get("merged") or {}
    if cache.get("at") and (t - parse_ts(cache["at"])).total_seconds() < 600:
        return cache["rows"]
    repo = repo_slug()
    if not repo:
        return None
    try:
        r = subprocess.run([GH, "pr", "list", "--repo", repo, "--state", "merged", "--limit", "200", "--json", "mergedAt",
                            "--search", "merged:>=%s" % stamp(t - dt.timedelta(hours=hours))], capture_output=True, text=True, timeout=40, env=ENV)
        rows = sorted(x["mergedAt"] for x in json.loads(r.stdout) if x.get("mergedAt"))
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return cache.get("rows")
    state["merged"] = {"at": stamp(t), "rows": rows}
    return rows


def real_output(store, cards: list[dict], roster: dict, state: dict, t: dt.datetime, rounds: list | None = None) -> dict:
    """The system is measured by work that really started and was really delivered, not by how much automation exists.
    Everything here is counted from run records, merged PRs and the core's own audit trail."""
    acts = store.actions(t - dt.timedelta(hours=24), limit=4000)
    merged = merged_prs(state, t)
    runs = [r for c in cards for r in c["runs"] if r.get("created")]

    def window(hours: int) -> dict:
        since = stamp(t - dt.timedelta(hours=hours))
        k = lambda kind: sum(1 for e in acts if e["kind"] == kind and e["at"] >= since)
        mine = [r for r in runs if r["created"][:19] + "Z" >= since]
        return {"dispatched": k("dispatch"), "started": k("started"), "finished": sum(1 for e in acts if e["kind"] == "finished" and e["at"] >= since and not e.get("note")),
                "empty_or_failed": k("no_start") + k("run_failed") + sum(1 for e in acts if e["kind"] == "finished" and e["at"] >= since and e.get("note")),
                "closed": k("close"), "criteria_met": k("criterion_met"),
                "pr_merged": None if merged is None else sum(1 for x in merged if x[:19] + "Z" >= since),
                "runs_started_on_open_cards": sum(1 for r in mine if r.get("started")),
                "work_minutes": round(sum(r["secs"] or 0 for r in mine) / 60), **pace(hours, since, sum(r["secs"] or 0 for r in mine))}

    def pace(hours: int, since: str, work_secs: float) -> dict:
        """How quickly work goes out and how many seats really work, from the records: minutes between a card's last change
        and its hand-out; rounds that ended with something still to hand out; seats working on average."""
        waits = sorted(e["waited_min"] for e in acts if e["kind"] == "dispatch" and e["at"] >= since and e.get("waited_min") is not None)
        rs = [r for r in rounds or [] if r[0] >= since]
        secs = sorted(r[1] for r in rs)
        at = lambda xs, q: xs[min(len(xs) - 1, int(len(xs) * q))] if xs else None
        return {"avg_working": round(work_secs / (hours * 3600), 1), "wait_min_median": at(waits, 0.5), "wait_min_p90": at(waits, 0.9),
                "rounds": len(rs), "round_secs_median": at(secs, 0.5), "round_secs_p90": at(secs, 0.9),
                "rounds_work_left": sum(1 for r in rs if r[3] > 0), "avg_live_leases": round(sum(r[2] for r in rs) / len(rs), 1) if rs else None}

    starts = [e["at"] for e in acts if e["kind"] == "started"] + [r["started"][:19] + "Z" for r in runs if r.get("started")]
    last = max(starts) if starts else None
    working = sorted({r["agent"] for c in cards for r in c["runs"] if r["status"] == "running"})
    return {"h24": window(24), "h6": window(6), "h1": window(1), "last_start": last,
            "hours_since_start": round((t - parse_ts(last)).total_seconds() / 3600, 1) if last else None,
            "agents": len(roster["agents"]), "online": sum(1 for a in roster["agents"].values() if a["online"]), "working_now": working}


def idle_reasons(cards: list[dict]) -> list[dict]:
    """Why the open cards are not being worked on right now, largest group first. Words a person can act on."""
    groups: dict[str, list[str]] = {}
    for c in cards:
        lane, p = c["label"]["actor"], c.get("proposal") or {}
        if any(r["status"] in ACTIVE_RUN for r in c["runs"]):
            continue
        if lane in ("agent_qa", "agent_build"):
            if p.get("agent") and (c.get("check") or {}).get("verdict") == "go":
                why = "程序这一轮就派出去"
            elif p.get("agent"):
                why = "小模型最后检查拦下"
            else:
                b = p.get("blocked") or "规则下没有合格的 agent"
                why = "负责人指示暂停" if p.get("held") else "要负责人解锁安卓平板" if BUSY_WHY["android-device"] in b else "agent 能做，但现在没人能接：" + re.sub(r"^[\w-]+：", "", b)[:24]
            if p.get("dep"):
                why = "等前置卡完成"
        elif lane == "main_session":
            why = "等主会话的生产窗口" if c["label"].get("needs") in ("prod", "infra") else "等签发（主会话写请求、发版门签）"
        elif lane == "owner":
            why = "等负责人本人（设备、账号、拍板）"
        else:
            why = {"wait_dep": "等别的卡或 PR", "close": "该关单，差硬条件", "parent": "总卡，看子卡", "unclear": "卡里信息不足"}.get(lane, lane)
        groups.setdefault(why, []).append(c["id"])
    return [{"why": k, "n": len(v), "cards": v[:12]} for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))]


def critical_roots(cards: list[dict], top: int = 8) -> list[dict]:
    """The cards at the bottom of the dependency graph, most to least unlocked: what everything else waits for, whose seat it is,
    and whether anything is moving it. Waiting cards and parents are never the root, so the list always points at a card
    somebody can act on (12-08: 55 cards waited and the report only said "waiting for another card")."""
    out = []
    for c in cards:
        lab, p = c.get("label") or {}, c.get("proposal") or {}
        if lab.get("actor") in ("wait_dep", "parent") or not c.get("unlocks"):
            continue
        running = bool(c.get("active")) or any(r["status"] in ACTIVE_RUN for r in c.get("runs") or [])
        if running:
            state = "有任务在跑"
        elif lab.get("actor") in ("agent_qa", "agent_build"):
            state = "程序这一轮派出" if p.get("agent") and (c.get("check") or {}).get("verdict") == "go" else "没人接：" + str(p.get("blocked") or "规则下没有合格的 agent")[:40]
        else:
            state = {"main_session": "等主会话", "owner": "等负责人", "close": "该关单"}.get(lab.get("actor"), "卡里信息不足")
        out.append({"id": c["id"], "title": c["title"][:46], "lane": lab.get("actor"), "unlocks": c["unlocks"], "moving": running, "state": state})
    return sorted(out, key=lambda x: (-x["unlocks"], x["id"]))[:top]


def heartbeat(store, t: dt.datetime) -> None:
    """Tell the zero-quota sentinel that the core is alive and acting, so the two never repair the same card:
    while this is fresh the sentinel leaves stuck runs and merged cards to the core, and takes them back when it goes stale."""
    cfg = live_switch()
    last = parse_ts(store.get("alive_at"))
    if dry_run() or not (cfg.get("dispatch") and cfg.get("close")) or (last and (t - last).total_seconds() < ALIVE_MIN * 60):
        return
    if mq("issue", "metadata", "set", CORE_CARD, "--key", "core.alive", "--type", "string", "--value", stamp(t)) is not None:
        store.put("alive_at", stamp(t))


_WAITS = re.compile(r"(?<![同平对相])等待?(?![级等于同])|(?<![期接对招看])待(?![办验遇机命])|前置|依赖|卡在|取决于|尚缺|未(?:完成|合并|合入|关闭|解决|修好|就绪)|还没|尚未|没(?:完成|合并|合入|关|修好)")
_AFTER = re.compile(r"后(?![续面者台端])")
_ASIDE = re.compile(r"(?:参考|参照|对比|比如|例如|类似|如同|详见|回填|服务于?|沿用|照搬)[^，,。；;\n]{0,12}$|见\s*$")


def waited_on(label: dict) -> list[str]:
    """The cards a "waiting on another card" judgment says the card waits on. A card number counts only where the
    clause it stands in says wait / prerequisite / depends or "after X …", before that clause's "after", and not as something
    to compare with or write back to: "等负责人解锁平板；做法参考 TON-2769 的旧结论" waits on nobody's card, and
    "等 TON-2541 出候选包后回填 TON-2551" waits on the first only. The owner is shown what stands behind each of his
    items from this, so a number that merely appears must not put a card at the top of his list."""
    out = []
    text = re.sub(r"(TON-\d{3,4})\s*[,，]\s*(?=TON-\d)", r"\1、", "%s\n%s" % (label.get("evidence") or "", label.get("next_action") or ""))
    for clause in re.split(r"[，,。；;\n]", text):
        parts = _AFTER.split(clause, 1)
        if not _WAITS.search(clause) and len(parts) == 1:          # neither "wait for X" nor "after X …"
            continue
        head = parts[0]
        for m in re.finditer(r"TON-(\d{3,4})((?:/\d{3,4})*)", head):           # "TON-2781/2782" is two cards
            if not _ASIDE.search(head[:m.start()]):
                out += ["TON-" + n for n in [m.group(1)] + m.group(2).split("/")[1:]]
    return list(dict.fromkeys(out))


def fold_owner_chains(cards: list[dict]) -> list[str]:
    """One thing the owner has to do is one row on his list. A card judged "the owner's" whose open child is also the
    owner's, for the same kind of thing (the same `needs`: the tablet, his Windows machine …), waits for that child:
    each of TON-2550 > TON-2667 > TON-2738 repeated "the owner unlocks the tablet" and took a row of its own (12-07).
    Whether two cards ask for the very same act cannot be told from here, so nothing is taken off his list: the folded
    card's own ask is kept (`folded`) and shown in the row of the card it was folded into (system_doc). Every round the
    folds are undone first, so a card whose child is no longer the owner's is his again at once. Returns the folded."""
    for c in cards:
        was = ((c.get("label") or {}).get("folded") or {}).get("was")
        if was:
            c["label"] = was
    owner = {c["id"]: c["label"].get("needs") for c in cards if (c.get("label") or {}).get("actor") == "owner"}
    moved = []
    for c in cards:
        need = owner.get(c["id"])
        kid = next((k for k in c.get("open_children") or [] if owner.get(k) == need), None) if need not in (None, "none", "other") else None
        if kid:
            c["label"] = dict(c["label"], actor="wait_dep", evidence="子卡 %s 也在等负责人，归到那一行" % kid, verbatim=True, held_by=None,
                              folded={"into": kid, "was": c["label"]})
            moved.append(c["id"])
    return moved


def folded_asks(cards: list[dict]) -> dict[str, list[dict]]:
    """For each card the owner's list shows, the cards folded into it (through any number of levels) with what each of
    them asks of him in its own words."""
    by_id, out = {c["id"]: c for c in cards}, {}
    for c in cards:
        f, at, seen = (c.get("label") or {}).get("folded"), c["id"], set()
        while f and at not in seen:
            seen.add(at)
            at = f["into"]
            f = ((by_id.get(at) or {}).get("label") or {}).get("folded")
        if at != c["id"]:
            out.setdefault(at, []).append({"card": c["id"], "next": c["label"]["folded"]["was"].get("next_action") or ""})
    return out


def waiting_behind(cards: list[dict]) -> dict[str, set[str]]:
    """For every open card, the open cards that cannot move before it does, directly or through others: those it is a
    prerequisite of, and those whose judgment says they wait on it. 12-07: 29 of the 49 cards "waiting on another
    card" led back to something only the owner can do, and the owner's list showed none of that."""
    ids = {c["id"] for c in cards}
    after: dict[str, set[str]] = {}
    for c in cards:
        lab = c.get("label") or {}
        on = [b for b in c.get("blocked_by") or [] if b in ids]
        if lab.get("actor") == "wait_dep":
            on += [x for x in waited_on(lab) if x in ids]
        for b in on:
            if b != c["id"]:
                after.setdefault(b, set()).add(c["id"])
    out = {}
    for start in after:
        seen, todo = set(), [start]
        while todo:
            for n in after.get(todo.pop()) or ():
                if n not in seen and n != start:
                    seen.add(n)
                    todo.append(n)
        out[start] = seen
    return out


def system_doc(report: dict, cards: list[dict]) -> dict:
    """What the Butler panel shows about the whole system. Facts only: 'running' is a run whose status is running, nothing else."""
    lane = {"agent_qa": "ready", "agent_build": "ready", "main_session": "main", "owner": "owner", "wait_dep": "dep", "close": "closing", "parent": None, "unclear": "unclear"}
    ends = {k: {"name": v, "running": [], "queued": 0, "ready": 0, "main": 0, "owner": 0, "dep": 0, "closing": 0, "unclear": 0, "held": 0} for k, v in ENDS.items()}
    waits = []
    for c in cards:
        e = ends[c["label"].get("end") or "other"]
        runs = [r for r in c["runs"] if r["status"] in ACTIVE_RUN]
        p = c.get("proposal") or {}
        if any(r["status"] == "running" for r in runs):
            e["running"].append({"card": c["id"], "title": c["title"][:46], "agents": sorted({r["agent"] for r in runs if r["status"] == "running"}), "milestone": c.get("milestone")})
            continue
        if runs:
            e["queued"] += 1
            waits.append({"card": c["id"], "title": c["title"][:46], "end": c["label"].get("end"), "why": "已派出，还在排队没开工", "next": "开工后自动转为在做；排太久程序会改派", "idle_hours": c["idle_hours"]})
            continue
        k = lane.get(c["label"]["actor"])
        if not k:
            continue
        if c.get("held") and k == "ready":           # a hold only changes what the program would otherwise hand out
            k = "held"
        e[k] += 1
        if k == "ready":
            why = "程序正要派给 %s" % p["agent"] if p.get("agent") and (c.get("check") or {}).get("verdict") == "go" else \
                  "小模型拦下：%s" % (c.get("check") or {}).get("evidence") if p.get("agent") else "现在没人能接：%s" % (p.get("blocked") or "规则下没有合格的 agent")
        elif k == "held":
            why = "负责人指示暂停（%s）" % c["held"]["id"]
        else:
            why = {"main": "等主会话（生产、签名、发版）", "owner": "等负责人或真机", "dep": "等别的卡或 PR", "closing": "该关单：%s" % (report["not_closable"].get(c["id"]) or "下一轮关"), "unclear": "卡里信息不足，看不出下一步"}[k]
        waits.append({"card": c["id"], "title": c["title"][:46], "end": c["label"].get("end"), "lane": k, "needs": c["label"].get("needs"), "why": why,
                      "next": c["label"]["next_action"], "idle_hours": c["idle_hours"], "milestone": c.get("milestone")})
    by_id = {c["id"]: c for c in cards}
    behind, also = waiting_behind(cards), folded_asks(cards)
    batches = {}
    for key, col in (("owner", 2), ("main_session", 3)):         # what only the owner, or only the main session, can do: grouped so one sitting clears a group
        batches[key] = [{"need": need[0], "title": need[col], "cards": [{"card": i, "title": by_id[i]["title"][:46], "next": by_id[i]["label"]["next_action"], "idle_hours": by_id[i]["idle_hours"],
                                                                       "milestone": by_id[i].get("milestone"), "ready": exit_ready(by_id[i]) if key == "main_session" else None}
                                                                      for i in ids if i in by_id]}
                        for need in NEEDS for ids in [(report.get("batches") or {}).get(key, {}).get(need[0]) or []] if ids]
        for g in batches[key]:
            for x in g["cards"]:                                  # what one sitting sets moving: the cards that wait on this one, however far down
                x["holds"] = len(behind.get(x["card"]) or ())
                if x["holds"]:
                    x["next"] = "%s（后面压着 %d 张）" % (x["next"], x["holds"])
                if also.get(x["card"]):                           # cards folded into this row: their own asks, so that nothing of his is dropped
                    x["also"] = also[x["card"]]
                    x["next"] += "；上级卡同时在等你：" + "；".join("%s %s" % (a["card"], a["next"]) for a in x["also"])
            g["cards"].sort(key=lambda x: (x["next"].startswith("他说先不做"), -x["holds"]))       # what he put off himself goes last
            g["holds"] = len(set().union(*[behind.get(x["card"]) or set() for x in g["cards"]]))
            if key == "main_session":
                g["ready"] = sum(1 for x in g["cards"] if x["ready"])
                g["title"] = "%s（%d 张里 %d 张代码已合并、可以一次做完）" % (g["title"], len(g["cards"]), g["ready"])
    for key in batches:
        batches[key].sort(key=lambda g: -g["holds"])                  # stable: groups that hold nothing keep the order of NEEDS
    for a in (report.get("ci") or {}).get("alerts") or []:
        if a.get("who") == "owner":
            batches["owner"].insert(0, {"need": "ci", "title": "CI：" + a["text"], "cards": [{"card": a["card"], "title": a["text"][:46], "next": a["text"], "idle_hours": None, "milestone": None}] if a.get("card") else []})
    for b in report.get("blockers") or []:
        batches["owner"].insert(0, {"need": "unlock", "title": "%s：%s，挡着 %d 张卡" % (b["what"], b["do"], len(b["cards"])),
                                    "cards": [{"card": i, "title": by_id[i]["title"][:46], "next": by_id[i]["label"]["next_action"], "idle_hours": by_id[i]["idle_hours"],
                                               "milestone": by_id[i].get("milestone")} for i in b["cards"] if i in by_id]})
    words = PLAN_WORDS | {"dispatch": "派给", "started": "开工", "finished": "做完", "close": "关单", "no_start": "没开工，改派", "run_failed": "任务失败，改派", "quarantine": "隔离",
             "directive": "记下负责人指示", "dispatch_failed": "派单没发出去", "close_failed": "关单没成功", "not_sent": "派单没发出去", "directive_failed": "指示没生效",
             "ledger_unblock": "拍板联动解封", "released_to_seat": "退回普通工位"}
    return {"schema": 1, "updated_at": report["updated_at"], "trigger": report["trigger"], "live": report["live"], "total_open": report["total"],
            "roadmap": report.get("roadmap"), "ends": ends, "batches": batches, "owner_card": OWNER_CARD if OWNER_CARD in by_id else None, "output": report.get("output"), "intel": report.get("intel"), "upkeep": report.get("upkeep"), "planning": report.get("planning"), "idle": report.get("idle"), "critical": report.get("critical"), "blockers": report.get("blockers"), "ci": report.get("ci"),
            "machines": [dict(m, working=[{"agent": n, "card": w["card"], "title": w["title"], "since": w["since"]} for n, ws in report["working"].items()
                                           for w in ws if w["status"] == "running" and (report["agents"].get(n) or {}).get("machine") == m["id"]]) for m in report["machines"]],
            "agents": {n: dict(a, doing=[w for w in report["working"].get(n, [])]) for n, a in report["agents"].items()},
            "waits": sorted(waits, key=lambda w: -(w.get("idle_hours") or 0)),
            "quota": report["quota"],
            "decisions": [{"at": e["at"], "what": words.get(e["kind"], e["kind"]), "card": e.get("card"), "agent": e.get("agent"), "machine": report["machine_names"].get(e.get("machine") or "", e.get("machine")),
                           "note": e.get("reason") or e.get("note") or e.get("reroute") or e.get("evidence") or e.get("title") or ""} for e in (report.get("actions_24h") or [])[-40:]],
            "faults": {"problems": report["problems"], "agent_holds": report["agent_holds"], "quarantine": report["quarantine"],
                       "pending": [l for l in report["leases"] if l["state"] != "running"]}}


def ci_status(t: dt.datetime) -> dict:
    """What the CI watch last wrote (fleet/ci_watch.py, its own timer). Stale is said out loud, never shown as healthy."""
    d = load_json(OUT_DIR / "CI_WATCH.json", None)
    if not isinstance(d, dict) or not d.get("updated_at"):
        return {"missing": True}
    age = (t - (parse_ts(d["updated_at"]) or t)).total_seconds() / 60
    return dict(d, age_min=round(age), stale=age > 20)


def proven(machine: str, vendors: list[str], done_by: dict) -> list[dict]:
    """Per vendor on a machine: did a seat there finish real work in the last seven days, or what stopped it last. Online is not usable."""
    out = []
    for v in vendors:
        r = done_by.get((machine, FAMILY.get(v) or v)) or {}
        if v == "codebuddy":
            out.append({"vendor": v, "state": "stopped", "why": "按负责人指示停用"})
        elif r.get("fault"):
            out.append({"vendor": v, "state": "fault", "why": intel.FAULT_WORDS.get(r["fault"], r["fault"]), "at": r["fault_at"]})
        elif r.get("ok"):
            out.append({"vendor": v, "state": "ok", "n": r["ok"], "at": r["last_ok"]})
        else:
            out.append({"vendor": v, "state": "unproven"})
    return out


def exit_ready(c: dict) -> bool:
    """A card waiting for the production window or the release gate is ready when its code is merged and nothing of it is still open."""
    return "已合并" in c["facts"] and "：未合并" not in c["facts"] and not c["open_children"]


def count_load(cards: list[dict], roster: dict) -> dict:
    """Real work in hand: runs that are active on open cards, plus agents the platform reports as working elsewhere."""
    load = {"agent": {}, "machine": {}, "running": {}}
    for c in cards:
        for n in c["active"]:
            load["agent"][n] = load["agent"].get(n, 0) + 1
        runs = c.get("runs") or []
        for r in runs:
            if r.get("status") == "running" and r.get("agent"):
                load["running"][r["agent"]] = load["running"].get(r["agent"], 0) + 1
        if not runs:
            for n in c["active"]:
                load["running"][n] = load["running"].get(n, 0) + 1
    for n, a in roster["agents"].items():
        if a.get("busy") and not load["agent"].get(n):
            load["agent"][n] = 1
        if a.get("busy") and not load["running"].get(n):
            load["running"][n] = 1
    for n, k in load["agent"].items():
        mid = (roster["agents"].get(n) or {}).get("machine")
        if mid:
            load["machine"][mid] = load["machine"].get(mid, 0) + k
    return load


if __name__ == "__main__":
    sys.exit(main())
