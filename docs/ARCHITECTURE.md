<div align="center">

# Butler Architecture Notes

**🇺🇸 English** &nbsp;·&nbsp; [**🇨🇳 简体中文（点击切换）**](./ARCHITECTURE.zh-CN.md) &nbsp;·&nbsp; [**Back to README**](../README.md)

</div>

---

## End-to-End Data Flow

Butler deliberately avoids maintaining a separate business database. Tasks, comments, and run histories live in the issue tracker as the single source of truth; the web server renders only what requires human attention, while Python stdlib daemons run on a 24/7 coordinator machine.

```mermaid
flowchart TB
  subgraph Web["Web / PWA Panel (server.mjs + public/ · Node 22 Built-ins)"]
    UI["Live Chat · Decisions · Active Work · Machines & Quotas · EN/ZH Toggle"]
    Compare["Multi-Model Compare (Parallel Variants / Blind Peer Review / Summary)"]
    Vault["Cross-Host File Preview & Range-Streamed Downloads"]
  end

  subgraph Hub["24/7 Coordinator Host (sync/ + fleet/ · Python Stdlib)"]
    Relays["Native CLI Relays & Long-Poll Signals (claude / codex / studio_brain / relay_common.py)"]
    Scheduler["Scheduler Core (dispatch_shadow.py + planner.py + replay_shadow.py)"]
    Worker["Multi-Model Runner & File Resolver (arena_ops_worker.py)"]
    Digest["Local Redaction & Incremental Digest (butler_sync.py + shared_chats_digest.py)"]
  end

  subgraph Hosts["Execution Hosts & Test Targets (macOS · Windows x64/ARM64 · Tart VMs · iOS/Android)"]
    CU["Background Computer-Use Router (fleet/computer.py)"]
    Sandbox["Kernel Process Confinement (fleet/seatbelt.py · sandbox-exec / bwrap)"]
    Check["Pre-PR Gate & Test Integrity Guard (tools/pre_pr_check.py + verify_test_lock.py)"]
  end

  UI <-->|SSE + HMAC| Relays
  Compare <-->|HMAC| Worker
  Vault <-->|On-demand stream| Worker
  Digest -->|Redacted telemetry| Web
  Scheduler --> Hosts
  Hosts --> CU
  Hosts --> Sandbox
  Hosts --> Check
```

### The new dispatch core

The diagram above and the decisions below describe the public snapshot. The private environment now runs a rewritten dispatch core that keeps state in its own ledger and no longer guesses it from comments or titles.

A task moves through these stages. Only work that ships to users passes through “awaiting release”:

`to do → in progress → in review → awaiting merge → awaiting release → done`

It advances only on facts: a finished run, a commit, a review verdict, a merge record, a build artifact. A verdict holds only for the commit it examined, so a new commit is reviewed again. Shipping a task does not mean the goal is met; goals are judged separately against their acceptance criteria.

When a task cannot be dispatched, the reason is one of six, with a note on what will cause it to be reconsidered:

| Reason | Cleared when |
|---|---|
| Already running, or would change the same code | The earlier task ends |
| A prerequisite is unfinished | It is finished or withdrawn |
| No seat or quota | A slot frees up, quota resets or a channel recovers |
| Needs the owner's authorisation | The owner answers |
| The owner said stop | The owner lifts it |
| Repeated failure | A project lead changes the approach |

The part that decides the next step is a pure function: the same facts always give the same result, with no network, file reads or clock, so any decision can be reproduced in a test. Gathering facts, dispatching and bookkeeping live in other modules.

---

## Six Engineering Decisions

The code in this repository is a snapshot from 14 December and does not include the new dispatch core. The six points below describe the code in that snapshot.

### 1. Why Zero Third-Party Packages
When scripts run unattended across macOS workstations, x64/ARM64 Windows machines, and Linux VMs, `node_modules` trees and compiled Python wheels inevitably drift and break background daemons. Keeping the entire server in Node 22 built-ins (`node:http`, `node:crypto`, `node:test`) and all coordinator scripts in Python 3.10+ stdlib (`sqlite3`, `urllib`, `unittest`) means every machine runs from a bare `git pull`, and full CI completes 450+ tests in ~25 seconds.

### 2. Critical-Path Scheduling & Cross-Vendor QA (`fleet/dispatch_shadow.py`)
Each scheduler pass runs in four deterministic stages:
1. **Fact gathering**: Pulls open issues, recent comments, live PR/CI status, blocker links, and attached physical test devices / VM slots.
2. **Fingerprinted delta labeling**: Only cards whose content or dependency state actually changed ask a small judge model who acts next — requiring a verbatim quote verified against the card text.
3. **Rule matching & cross-vendor enforcement**: Orders ready work along the full dependency graph's critical path. For QA steps, the matcher inspects current assignee, run history, and delivery comments to guarantee Vendor A's work is reviewed by Vendor B or C. Temporary host avoidance lifts automatically once hardware or login state recovers.
4. **Pre-dispatch check & offline replay**: `fleet/replay_shadow.py` replays historical snapshots offline so scheduling changes can be verified before deployment.

### 3. Two-Stage Anonymized Peer Review & 3-Pass Cap (`sync/arena_ops_worker.py`)
When multiple models critique each other's proposals with visible model names, both brand bias and position bias creep in. In `council` mode:
- **Identity stripping without erasing technical facts**: Stage 2 removes speaker self-attribution (`I am Claude Opus...`) and labels entries `Candidate A / B / C` while preserving real CLI/dependency terms, shuffling candidate order deterministically per reviewer (`seed = run_id:reviewer_id`).
- **Hard 3-pass continuation cap**: Long high-effort outputs can continue seamlessly at the same effort tier, but `MAX_ARENA_PASSES = 3` physically refuses a 4th CLI invocation so a stuck loop cannot drain weekly quota.

### 4. Lease-Bound Checkpoints & Pre-Sync Redaction (`fleet/beads.py`, `sync/butler_sync.py`)
- **Single authority for active work**: Multi-turn code tasks emit `CHECKPOINT_HEAD: <sha>` on the dispatch thread only after pushing a verified commit; `beads.py` binds checkpoints and structured receipts directly to the existing dispatch lease rather than creating a parallel task database.
- **Local redaction filter**: Before any session log is written to the shared digest bus or sent to the web server, `butler_sync.py` scrubs API tokens, PEM keys, private addresses, and spoken-digit passphrases (including short Latin prefixes and punctuation delimiters).

### 5. No-Focus-Steal Computer Use & Kernel Confinement (`fleet/computer.py`, `fleet/seatbelt.py`)
- **Background UI routing**: Web checks use isolated headless browser sessions; macOS installer/permission flows run inside `--no-graphics` Tart VMs; Windows UI automation uses UIA trees + offscreen `PrintWindow` capture and yields whenever desktop idle time is `<180s`; Android automation matches VPN/install prompts strictly against the target test package.
- **Zero-image OS sandbox**: `seatbelt.py` generates macOS `sandbox-exec` profiles or Linux `bwrap` arguments on the fly, denying access to `~/.ssh`, `~/.aws`, `~/.gnupg`, Keychains, and token files while confining `$HOME` writes to the active git worktree and temp scratch path.

### 6. Test Integrity & Broken-Mutant Verification (`tools/verify_test_lock.py`, `fleet/tests/test_invariants.py`)
To stop coding agents from "fixing" failures by deleting tests, `verify_test_lock.py` fails the build if any protected test file disappears, test/assertion counts decrease against the base ref, or `if False:` dead wrappers appear. `test_invariants.py` runs multi-seed randomized property checks and verifies them against 6 intentionally broken implementations (same-vendor leak, redaction leak, 4th-pass leak, identity leak) to prove the suite catches real regressions.
