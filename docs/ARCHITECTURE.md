<div align="center">

# Butler Architecture Notes

**🇺🇸 English** &nbsp;·&nbsp; [**🇨🇳 简体中文（点击切换）**](./ARCHITECTURE.zh-CN.md) &nbsp;·&nbsp; [**Back to README**](../README.md)

</div>

---

## End-to-End Data Flow

Butler deliberately avoids maintaining a separate business database. Tasks, comments, and run histories live in the issue tracker as the single source of truth; the web server renders only what requires human attention, while Python stdlib daemons run on a 24/7 coordinator machine.

![Butler system architecture showing data flow across you, Butler, health probes, leads and work threads, scheduler, and execution hosts.](./images/architecture-en.png)

---

## Six Engineering Decisions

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
