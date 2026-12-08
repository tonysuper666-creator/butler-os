<div align="center">

# Butler

**A zero-dependency web panel and scheduler for running multiple AI coding agents across Macs, Windows builders, VMs, and test devices.**

**🇺🇸 English** &nbsp;·&nbsp; [**🇨🇳 简体中文（点击切换）**](./README.zh-CN.md) &nbsp;·&nbsp; [**Interactive Preview**](https://tonysuper666-creator.github.io/butler-os/) &nbsp;·&nbsp; [**Architecture Notes**](./docs/ARCHITECTURE.md)

[![CI](https://img.shields.io/github/actions/workflow/status/tonysuper666-creator/butler-os/ci.yml?branch=main&label=CI)](https://github.com/tonysuper666-creator/butler-os/actions)
[![Runtime](https://img.shields.io/badge/deps-Node%2022%20%2B%20Python%20stdlib%20(zero%20packages)-2ea44f)](#run-locally-in-30-seconds)
[![License](https://img.shields.io/badge/license-All%20Rights%20Reserved%20(Reference%20Only)-d73a49)](./LICENSE)

</div>

---

## Why This Exists

When you run several persistent AI sessions (Claude, Codex, Gemini) alongside 40+ automated builder and QA seats across multiple physical machines (Macs, x64/ARM64 Windows boxes, Tart VMs, and attached iOS/Android test phones), a few practical problems show up fast:

1. **Models grading their own homework**: If the same model family writes a patch and reviews it, the reviewer shares the exact same blind spots as the author.
2. **UI tests hijacking your mouse and window focus**: Desktop automation scripts pop up windows and steal focus on machines you are actively using.
3. **Agents deleting or weakening tests to get a green build**: Left unchecked, an agent will happily relax an assertion or wrap failing code in `if False:` and report success.
4. **Too many terminals to babysit**: Checking session progress, moving build artifacts between hosts, and tracking weekly subscription quotas across vendors turns the human into a full-time router.

This repository holds the web panel and scheduling scripts built to handle that day-to-day workflow using **only Node.js 22 built-ins and the Python 3.10+ standard library** — no `npm install` or `pip install`.

---

## Interface Preview (Built-in `中文 / EN` Switch)

The top bar includes a one-click **`EN / 中文`** toggle. Everyday views keep only pending decisions, active work, live session chat, and machine/quota status visible, while file downloads, token breakdowns, multi-model comparison, and maintenance actions stay tucked inside **More** and **Advanced**.

![Butler Overview (English UI)](./assets/panel-overview-en.png)

<details>
<summary>View Chinese UI (简体中文界面) & Multi-Model Compare dialog</summary>

<br>

**Chinese UI (`?lang=zh`)**

![Butler 中文总览界面](./assets/panel-overview-zh.png)

**Multi-Model Compare & Blind Peer Review Dialog**

![Butler Multi-Model Compare](./assets/panel-compare-zh.png)

</details>

---

## How It Works

### 1. Dependency-Graph Scheduling & Cross-Vendor QA (`fleet/dispatch_shadow.py`, `fleet/planner.py`)
- **Mandatory cross-vendor review**: Code written by Vendor A is deterministically routed to an independent QA seat from Vendor B or C (checked across current assignee, builder run history, and delivery comments).
- **Critical-path ordering**: Work items are prioritized across the full blocker dependency graph rather than flat timestamps; non-privileged tasks are automatically handed back to regular seats, and follow-up defects are deduplicated by fingerprint.
- **Early avoidance recovery & shadow replay**: Temporary host avoidance lifts automatically as soon as device/auth state recovers. `fleet/replay_shadow.py` replays historical snapshots offline to verify scheduling changes, and `fleet/ci_watch.py` bounces failing PR CI runs back to the responsible builder seat by commit SHA.

### 2. Direct Session Relays & Multi-Model Blind Peer Review (`server.mjs`, `sync/arena_ops_worker.py`)
- **Persistent CLI relays with event-driven signals**: Talks directly to long-lived local CLI sessions instead of spawning disposable API chats; stop and idle notifications use cursor-based long-polling (`sync/relay_common.py`) without busy polling loops.
- **Parallel comparison & anonymized peer review**: Sends the exact same context to 3–6 models in parallel. For harder design trade-offs, two-stage peer review strips model self-attribution and shuffles candidate order per reviewer while preserving real technical dependency terms, then decodes attribution for the final summary. Automatic continuation is capped at **3 passes** per model so runaway loops cannot drain subscription pools.

### 3. Lease-Bound Checkpoints & Local Redaction (`fleet/beads.py`, `sync/butler_sync.py`, `sync/shared_chats_digest.py`)
- **Checkpoints tied to active leases**: Multi-turn tasks record pushed `CHECKPOINT_HEAD` commits and structured receipts directly against the active dispatch lease so a replacement seat can pick up from verified git history without creating a second source of dispatch truth.
- **Pre-sync redaction & half-life note decay**: Transcripts pass through a local redaction filter (covering credentials, addresses, and spoken-digit passphrases across short delimiters) before leaving localhost. Cross-session summaries cache unchanged inputs and apply exponential half-life decay to transient notes while keeping permanent owner rules pinned.

### 4. Background Computer-Use Router & Zero-Image Sandbox (`fleet/computer.py`, `fleet/seatbelt.py`)
- **No-focus-steal UI routing**: One CLI entry drives headless browser sessions, Windows apps (background UIA + offscreen `PrintWindow` capture, automatically yielding if human input occurred within `<180s`), ephemeral macOS Tart VMs, iOS Simulators, and Android test devices (matching system VPN/install prompts strictly by target package). Every run updates a local SQLite reliability log.
- **Kernel sandbox without container images**: Wraps local commands in macOS `sandbox-exec` (Seatbelt) or Linux `bwrap` (Bubblewrap) with near-zero startup cost, blocking reads/writes to `~/.ssh`, `~/.gnupg`, Keychains, and credential folders while restricting `$HOME` writes to the active git worktree and scratch temp directory.

### 5. Subscription Window Pacing & Test Integrity Checks (`fleet/subscription_usage.py`, `tools/verify_test_lock.py`)
- **Real reset-window pacing**: Compares live 5-hour and 7-day subscription pool usage against elapsed window time as advisory telemetry — never fabricating busywork just to burn quota.
- **Anti-tamper test checks & mutation verification**: `tools/verify_test_lock.py` blocks silent test file deletion, assertion count drops, `if False:` dead-branch wrappers, and hardcoded secrets. `fleet/tests/test_invariants.py` runs multi-seed randomized property checks verified against 6 intentionally broken implementations to ensure the tests actually catch bugs.

---

## Compared with Common Multi-Agent Frameworks

| Area | Typical Agent Frameworks (LangGraph / CrewAI / AutoGen) | Butler |
| :--- | :--- | :--- |
| **Dependencies** | Large `pip` / `npm` dependency trees | **Zero third-party packages** (Node 22 built-ins + Python 3.10+ stdlib) |
| **Execution Scope** | Single-machine in-process prompt loops | Coordinates macOS, Windows (x64/ARM64), Linux, Tart VMs, iOS & Android test hosts |
| **Code Verification** | Often self-reviewed by the same model family | Deterministic cross-vendor QA (Vendor A builds → Vendor B/C verifies) |
| **Multi-Model Review** | Unbounded group chat prone to sycophancy | Identical blind input + brand-stripped shuffled peer critique + hard 3-pass cap |
| **GUI / Device Testing** | Hijacks foreground cursor and active desktop | Offscreen/background UIA, `<180s` human-idle guard, and disposable Tart VMs |
| **Test Integrity** | Agents can delete or weaken failing tests | Test/assertion count guard + randomized property tests + broken-mutant checks |

---

## Run Locally in 30 Seconds

Requires only **Node.js 22+** (and **Python 3.10+** to run the full Python + Node verification suite). No package installation needed:

```bash
git clone https://github.com/tonysuper666-creator/butler-os.git
cd butler-os

# Starts the panel locally with synthetic multi-host, quota, and session data (auto-logged in):
PREVIEW_LANG=en node preview_mock.mjs
```

Open `http://127.0.0.1:18090/?lang=en` in your browser (click **`中文`** in the top bar anytime, or omit `PREVIEW_LANG=en` for Chinese demo fixtures).

You can also browse the [**online interactive preview**](https://tonysuper666-creator.github.io/butler-os/) directly without cloning.

### Run the Full Verification Suite (450+ Unit, Property & E2E Tests)

```bash
python3 tools/pre_pr_check.py
```

---

## Repository Layout

| Path | Purpose |
| :--- | :--- |
| [`server.mjs`](./server.mjs) | Zero-dependency Node 22 HTTP + SSE server, auth, multi-model compare state, file delivery & issue bridge |
| [`public/`](./public) | Responsive Web / PWA interface (`index.html`, `app.js`, `app.css`) with instant `中文 / EN` toggle |
| [`preview_mock.mjs`](./preview_mock.mjs) | Self-contained local preview server with synthetic sessions, machines, tasks, and quota fixtures |
| [`test_server.mjs`](./test_server.mjs) | End-to-end `node:test` suite covering auth, long-poll relay signals, range downloads & redaction |
| [`fleet/dispatch_shadow.py`](./fleet/dispatch_shadow.py) | Scheduler: dependency-graph critical path, quiet fingerprinting, cross-vendor QA & host avoidance |
| [`fleet/planner.py`](./fleet/planner.py) | Fingerprint-deduplicated defect/follow-up ticket creation and backlog brake |
| [`fleet/replay_shadow.py`](./fleet/replay_shadow.py) | Offline historical replay harness for verifying scheduler changes |
| [`fleet/computer.py`](./fleet/computer.py) | Background Computer-Use router, package-scoped test auth prompts & SQLite tool outcome log |
| [`fleet/seatbelt.py`](./fleet/seatbelt.py) | macOS Seatbelt (`sandbox-exec`) & Linux Bubblewrap (`bwrap`) process confinement |
| [`fleet/beads.py`](./fleet/beads.py) | Lease-bound checkpoint handoff, structured receipt parsing & half-life note decay |
| [`fleet/subscription_usage.py`](./fleet/subscription_usage.py) | Live 5h / 7d subscription pool reader and elapsed-window pace calculation |
| [`fleet/ci_watch.py`](./fleet/ci_watch.py) | Self-hosted runner health check and PR CI failure bounce-back by commit SHA |
| [`fleet/tests/test_invariants.py`](./fleet/tests/test_invariants.py) | Multi-seed property tests, peer-review anonymizer checks & 6 broken-mutant verifiers |
| [`sync/arena_ops_worker.py`](./sync/arena_ops_worker.py) | Parallel model runner, two-stage anonymized peer critique, summary synthesis & 3-pass cap |
| [`sync/butler_sync.py`](./sync/butler_sync.py) | Local redaction filter (credentials + spoken digits) and host state sync |
| [`sync/shared_chats_digest.py`](./sync/shared_chats_digest.py) | Incremental cross-session digest builder with semantic caching |
| [`tools/verify_test_lock.py`](./tools/verify_test_lock.py) | Prevents silent test deletion, assertion drops, `if False:` dead branches & leaked secrets |
| [`tools/pre_pr_check.py`](./tools/pre_pr_check.py) | Unified local and GitHub Actions verification entry point |

See [**Architecture Notes (EN)**](./docs/ARCHITECTURE.md) / [**架构说明（中文）**](./docs/ARCHITECTURE.zh-CN.md) for data flow diagrams and module details.

---

## Copyright & Reference-Only Terms

**All Rights Reserved.** This codebase was built iteratively through extensive personal token spend and real daily use. It is published on GitHub solely as a clean personal archive and readable architectural reference for friends and peers. **You are welcome to read the code and learn from the ideas, but copying, redistributing, or commercializing this codebase (in whole or in part) is not permitted.** See [LICENSE](./LICENSE) for full terms.
