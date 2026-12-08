#!/usr/bin/env python3
from __future__ import annotations
"""Three-Machine Agent Appliance Provisioner, Zombie Reaper & 10-Metric Doctor (`TON-2717`).

Targets the 24/7 dedicated Agent Appliance triad:
  - `studio`  (Mac Studio M3 Ultra / primary brain, Android physical QA & macOS Tart CI)
  - `oldmbp`  (MacBook Pro / isolated `team` workstation, wired iPhone Duo & Apple builds)
  - `winbox`  (Windows 11 Pro / Session 0->1 focusless UIA bridge, Windows builds & NQ desk)

Plus fleet-wide `.codex/config.toml` implicit-`xhigh` burn protection & `200k` native
auto-compaction alignment across `winbox`, `newmbp`, `tonii`, and `oldmbp` (`dev_host` + `team`).

Python 3.9+ compatible (stdlib only; zero external dependencies).
"""

import argparse
import base64
import datetime
import errno
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:
    tomllib = None  # Python 3.9 fallback uses pure-Python root-table parser

HOME = pathlib.Path.home()
SCRIPT_PATH = pathlib.Path(__file__).resolve()
REPO_ROOT = SCRIPT_PATH.parent.parent
FLEET_COMPUTER_PY = REPO_ROOT / "fleet" / "computer.py"

STATUS_OUT_DEFAULT = HOME / ".local/state/butler-work-eta/agent-appliance-status.json"
LOCK_FILE = HOME / ".local/state/butler-work-eta/agent-appliance.lock"

GITHUB_NETBUTLER_URL = "https://github.com/example-org/orbitapp"
STUDIO_MIRROR_DIR = pathlib.Path("/Users/Shared/butler/git-mirrors/orbitapp.git")
STUDIO_FALLBACK_MIRROR_DIR = HOME / ".butler/git-mirrors/orbitapp.git"
OLDMBP_MIRROR_DIR = "/Users/Shared/butler/git-mirrors/orbitapp.git"
WINBOX_MIRROR_DIR = r"D:\butler\git-mirrors\orbitapp.git"

TARGET_AUTO_COMPACT_TOKENS = 200000
COMPACT_PROMPT_ZH = """请用精炼平实的中文压缩当前会话历史，严禁丢失以下 5 类关键事实：
1. 老板已拍板的决定、长期红线，以及【为什么这么定 / 明确否决掉的方案】；
2. 当前正在推进的工单号（TON-xxxx）、PR 编号、修改过的文件路径与测试/发版实况；
3. 答应过老板尚未完成的后续动作、定时复查点或打开的生产/签发窗口；
4. 涉及 7 台机器（studio, oldmbp, newmbp, winbox, tonii, zenbook, macmini）的边界与锁状态；
5. 如需回查跨主控全局记忆，随时读取 ~/shared-chats/DIGEST.md 与 ~/shared-chats/memory/projects/*.md。"""

SSH_BASE_OPTS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=8",
    "-o",
    "ServerAliveInterval=10",
    "-o",
    "ServerAliveCountMax=2",
]

# Processes that must NEVER be touched by the orphan headless-browser reaper.
PROTECTED_PROCESS_TOKENS = (
    "keepawake",
    "caffeinate",
    "claude.app",
    "claude desktop",
    "tradingview",
    "sunshine",
    "uuremote",
    "tailscale",
    "multica.app",
    "chatgpt.app",
    "openai.codex",
    "skycomputeruseclient",
    "nbci",
    "tart",
    "softnet",
    "xcode",
    "simulator",
    "nb-network-watchdog",
)

ACTIVE_AGENT_ANCESTOR_TOKENS = (
    "multica",
    "claude",
    "codex",
    "agy",
    "antigravity",
    "studio_brain_relay",
    "codex_sol_relay",
    "claude_session_relay",
    "computer.py",
)


def iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run_local(
    cmd: List[str],
    timeout: int = 30,
    input_bytes: Optional[bytes] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    env = dict(os.environ)
    if os.name != "nt":
        env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra_env:
        env.update(extra_env)
    try:
        r = subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        return (
            r.returncode,
            r.stdout.decode("utf-8", errors="replace"),
            r.stderr.decode("utf-8", errors="replace"),
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s: {' '.join(cmd[:4])}"
    except Exception as exc:
        return 125, "", str(exc)


def run_ssh(
    host: str,
    remote_cmd: str,
    timeout: int = 35,
    input_bytes: Optional[bytes] = None,
) -> Tuple[int, str, str]:
    return run_local(["ssh", *SSH_BASE_OPTS, host, remote_cmd], timeout=timeout, input_bytes=input_bytes)


def run_winbox_ps(
    host: str,
    ps_script: str,
    timeout: int = 40,
    input_bytes: Optional[bytes] = None,
) -> Tuple[int, str, str]:
    """Run UTF-8 PowerShell script via `-EncodedCommand` to avoid quoting & codepage issues."""
    wrapped = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        + ps_script
    )
    encoded = base64.b64encode(wrapped.encode("utf-16le")).decode("ascii")
    if os.name == "nt" and host == "winbox":
        return run_local(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            timeout=timeout, input_bytes=input_bytes,
        )
    return run_ssh(
        host,
        f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded}",
        timeout=timeout,
        input_bytes=input_bytes,
    )


# ---------------------------------------------------------------------------
# 1. Lossless TOML Root-Table Parser & Idempotent `.codex/config.toml` Patcher
# ---------------------------------------------------------------------------


def _split_toml_root_and_tables(raw: str) -> Tuple[str, str]:
    """Split a TOML document into `(root_part, tables_part)` at the first `[table]` header.

    Tracks multiline strings (`\"\"\"` / `'''`), single-line strings (`"` / `'`), comments (`#`),
    and bracketed array values (`notify = [ ... ]`) so table headers are never misdetected,
    and `tables_part` is preserved byte-for-byte without touching a single character.
    """
    n = len(raw)
    i = 0
    in_str: Optional[str] = None
    bracket_depth = 0
    at_line_start = True
    line_start_idx = 0

    while i < n:
        ch = raw[i]

        if in_str is not None:
            if in_str in ('"""', "'''"):
                if in_str == '"""' and ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if raw.startswith(in_str, i):
                    i += 3
                    in_str = None
                    continue
                i += 1
                continue
            else:
                if in_str == '"' and ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                elif ch == "\n":
                    in_str = None
                    at_line_start = True
                    line_start_idx = i + 1
                i += 1
                continue

        # Not inside string
        if ch == "\n":
            at_line_start = True
            line_start_idx = i + 1
            i += 1
            continue

        if at_line_start and ch in (" ", "\t", "\r"):
            i += 1
            continue

        if ch == "#":
            nl = raw.find("\n", i)
            if nl == -1:
                break
            i = nl + 1
            at_line_start = True
            line_start_idx = i
            continue

        if at_line_start and bracket_depth == 0 and ch == "[":
            return raw[:line_start_idx], raw[line_start_idx:]

        at_line_start = False

        if raw.startswith('"""', i):
            in_str = '"""'
            i += 3
            continue
        if raw.startswith("'''", i):
            in_str = "'''"
            i += 3
            continue
        if ch == '"':
            in_str = '"'
            i += 1
            continue
        if ch == "'":
            in_str = "'"
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        i += 1

    return raw, ""


def _iter_root_statements(root_text: str) -> List[Dict[str, Any]]:
    """Parse `root_text` into ordered chunks preserving exact original text & line endings.

    Each item is `{"kind": "other"|"kv", "key": Optional[str], "val_raw": Optional[str], "raw": str}`.
    """
    items: List[Dict[str, Any]] = []
    n = len(root_text)
    i = 0

    while i < n:
        start = i
        # Consume one logical line or multiline value statement
        # Peek first non-whitespace on line
        j = i
        while j < n and root_text[j] in (" ", "\t"):
            j += 1
        if j >= n:
            items.append({"kind": "other", "key": None, "val_raw": None, "raw": root_text[start:]})
            break
        if root_text[j] in ("\r", "\n", "#"):
            nl = root_text.find("\n", j)
            end = n if nl == -1 else nl + 1
            items.append({"kind": "other", "key": None, "val_raw": None, "raw": root_text[start:end]})
            i = end
            continue

        # Match `key = `
        m = re.match(r'[ \t]*([A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*"|\'[^\']*\')[ \t]*=[ \t]*', root_text[i:])
        if not m:
            nl = root_text.find("\n", i)
            end = n if nl == -1 else nl + 1
            items.append({"kind": "other", "key": None, "val_raw": None, "raw": root_text[start:end]})
            i = end
            continue

        raw_key = m.group(1)
        key = raw_key[1:-1] if (len(raw_key) >= 2 and raw_key[0] in ('"', "'") and raw_key[-1] == raw_key[0]) else raw_key
        val_start = i + m.end()
        k = val_start
        in_str: Optional[str] = None
        bracket_depth = 0
        val_end_before_eol = val_start

        while k < n:
            ch = root_text[k]
            if in_str is not None:
                if in_str in ('"""', "'''"):
                    if in_str == '"""' and ch == "\\" and k + 1 < n:
                        k += 2
                        continue
                    if root_text.startswith(in_str, k):
                        k += 3
                        in_str = None
                        val_end_before_eol = k
                        continue
                    k += 1
                    continue
                else:
                    if in_str == '"' and ch == "\\" and k + 1 < n:
                        k += 2
                        continue
                    if ch == in_str:
                        in_str = None
                        val_end_before_eol = k + 1
                    k += 1
                    continue

            if ch == "\n" and bracket_depth == 0:
                k += 1
                break
            if ch == "#" and bracket_depth == 0:
                nl = root_text.find("\n", k)
                k = n if nl == -1 else nl + 1
                break
            if root_text.startswith('"""', k):
                in_str = '"""'
                k += 3
                continue
            if root_text.startswith("'''", k):
                in_str = "'''"
                k += 3
                continue
            if ch == '"':
                in_str = '"'
                k += 1
                continue
            if ch == "'":
                in_str = "'"
                k += 1
                continue
            if ch == "[":
                bracket_depth += 1
            elif ch == "]" and bracket_depth > 0:
                bracket_depth -= 1
                if bracket_depth == 0:
                    val_end_before_eol = k + 1
            elif ch not in (" ", "\t", "\r", "\n"):
                val_end_before_eol = k + 1
            k += 1

        val_raw = root_text[val_start:val_end_before_eol].strip()
        items.append(
            {
                "kind": "kv",
                "key": key,
                "val_raw": val_raw,
                "raw": root_text[start:k],
            }
        )
        i = k

    return items


def parse_codex_root_values(raw: str) -> Dict[str, Any]:
    """Extract root-table key/value pairs without modifying anything (works on Python 3.9+)."""
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw.lstrip("\ufeff"))
            return {k: v for k, v in parsed.items() if not isinstance(v, dict)}
        except Exception:
            pass

    root_part, _ = _split_toml_root_and_tables(raw.lstrip("\ufeff"))
    out: Dict[str, Any] = {}
    for st in _iter_root_statements(root_part):
        if st["kind"] != "kv":
            continue
        k = st["key"]
        v = st["val_raw"] or ""
        if v.startswith('"""') and v.endswith('"""') and len(v) >= 6:
            out[k] = v[3:-3]
        elif v.startswith("'''") and v.endswith("'''") and len(v) >= 6:
            out[k] = v[3:-3]
        elif (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            out[k] = v[1:-1]
        elif re.fullmatch(r"-?\d+", v):
            out[k] = int(v)
        elif v in ("true", "false"):
            out[k] = v == "true"
        else:
            out[k] = v
    return out


def _format_toml_string_multiline(text: str, nl: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\n", nl)
    return f'"""{normalized}"""'


def patch_codex_config_toml(
    raw: str,
    *,
    downgrade_xhigh: bool = True,
    downgrade_priority_tier: bool = False,
    token_limit: int = TARGET_AUTO_COMPACT_TOKENS,
    compact_prompt: str = COMPACT_PROMPT_ZH,
    ensure_defaults: Optional[Dict[str, str]] = None,
) -> Tuple[str, List[str]]:
    """Surgically update only top-level Codex config keys while keeping all tables byte-identical."""
    clean_raw = raw.lstrip("\ufeff")
    nl = "\r\n" if "\r\n" in clean_raw else "\n"
    root_part, tables_part = _split_toml_root_and_tables(clean_raw)
    stmts = _iter_root_statements(root_part)
    changes: List[str] = []
    seen_keys: Dict[str, int] = {}

    prompt_literal = _format_toml_string_multiline(compact_prompt, nl)

    for idx, st in enumerate(stmts):
        if st["kind"] != "kv":
            continue
        key = st["key"]
        val_raw = st["val_raw"] or ""
        seen_keys[key] = idx

        if key == "model_reasoning_effort" and downgrade_xhigh and val_raw in ('"xhigh"', "'xhigh'"):
            st["raw"] = f'model_reasoning_effort = "high"{nl}'
            st["val_raw"] = '"high"'
            changes.append("model_reasoning_effort: xhigh -> high")
        elif key == "service_tier" and downgrade_priority_tier and val_raw in ('"priority"', "'priority'"):
            st["raw"] = f'service_tier = "default"{nl}'
            st["val_raw"] = '"default"'
            changes.append("service_tier: priority -> default")
        elif key == "model_auto_compact_token_limit":
            if val_raw != str(token_limit):
                st["raw"] = f"model_auto_compact_token_limit = {token_limit}{nl}"
                st["val_raw"] = str(token_limit)
                changes.append(f"model_auto_compact_token_limit: {val_raw} -> {token_limit}")
        elif key == "compact_prompt":
            expected_stmt = f"compact_prompt = {prompt_literal}{nl}"
            if st["raw"] != expected_stmt:
                st["raw"] = expected_stmt
                st["val_raw"] = prompt_literal
                changes.append("compact_prompt: aligned")
        elif ensure_defaults and key in ensure_defaults:
            target_lit = ensure_defaults[key]
            if val_raw != target_lit:
                st["raw"] = f"{key} = {target_lit}{nl}"
                st["val_raw"] = target_lit
                changes.append(f"{key}: {val_raw} -> {target_lit}")

    # Determine insertion index before trailing blank lines at the bottom of root_part
    insert_at = len(stmts)
    while insert_at > 0 and stmts[insert_at - 1]["kind"] == "other" and not stmts[insert_at - 1]["raw"].strip():
        insert_at -= 1

    additions: List[Dict[str, Any]] = []
    if ensure_defaults:
        for req_k, req_lit in ensure_defaults.items():
            if req_k not in seen_keys:
                additions.append(
                    {"kind": "kv", "key": req_k, "val_raw": req_lit, "raw": f"{req_k} = {req_lit}{nl}"}
                )
                changes.append(f"{req_k}: added {req_lit}")

    if "model_auto_compact_token_limit" not in seen_keys:
        additions.append(
            {
                "kind": "kv",
                "key": "model_auto_compact_token_limit",
                "val_raw": str(token_limit),
                "raw": f"model_auto_compact_token_limit = {token_limit}{nl}",
            }
        )
        changes.append(f"model_auto_compact_token_limit: added {token_limit}")

    if "compact_prompt" not in seen_keys:
        additions.append(
            {
                "kind": "kv",
                "key": "compact_prompt",
                "val_raw": prompt_literal,
                "raw": f"compact_prompt = {prompt_literal}{nl}",
            }
        )
        changes.append("compact_prompt: added")

    if additions:
        # Ensure previous chunk ends with a newline before inserting new root keys
        if insert_at > 0 and not stmts[insert_at - 1]["raw"].endswith("\n"):
            stmts[insert_at - 1]["raw"] += nl
        stmts[insert_at:insert_at] = additions
        if tables_part and insert_at + len(additions) == len(stmts):
            stmts.append({"kind": "other", "key": None, "val_raw": None, "raw": nl})

    if not changes:
        return clean_raw, []

    new_root = "".join(s["raw"] for s in stmts)
    patched = new_root + tables_part

    # Mathematical AST safety proof when Python >= 3.11 (`tomllib` available)
    if tomllib is not None and clean_raw.strip():
        orig_ast = tomllib.loads(clean_raw)
        new_ast = tomllib.loads(patched)
        for k, v in orig_ast.items():
            if isinstance(v, dict):
                if new_ast.get(k) != v:
                    raise RuntimeError(f"TOML table preservation check failed for [{k}]")
            elif k not in (
                "model_reasoning_effort",
                "service_tier",
                "model_auto_compact_token_limit",
                "compact_prompt",
                *(ensure_defaults.keys() if ensure_defaults else ()),
            ):
                if new_ast.get(k) != v:
                    raise RuntimeError(f"TOML root key preservation check failed for {k!r}")

    return patched, changes


# ---------------------------------------------------------------------------
# 2. Remote Config Read/Write & Provisioning Helpers
# ---------------------------------------------------------------------------


CODEX_TARGETS: List[Dict[str, Any]] = [
    {
        "id": "studio",
        "required": True,
        "kind": "local",
        "path": str(HOME / ".codex/config.toml"),
        "downgrade_xhigh": True,
        "downgrade_priority_tier": False,
        "ensure_defaults": None,
    },
    {
        "id": "oldmbp:dev_host",
        "required": True,
        "kind": "ssh_posix",
        "host": "oldmbp",
        "path": "/Users/dev_host/.codex/config.toml",
        "downgrade_xhigh": True,
        "downgrade_priority_tier": False,
        "ensure_defaults": None,
    },
    {
        "id": "oldmbp:team",
        "required": True,
        "kind": "oldmbp_team",
        "host": "oldmbp",
        "path": "/Users/team/.codex/config.toml",
        "fallback_shared_path": "/Users/Shared/butler/codex-team-config.toml",
        "downgrade_xhigh": True,
        "downgrade_priority_tier": False,
        "ensure_defaults": {
            "model_reasoning_effort": '"high"',
            "approval_policy": '"never"',
            "sandbox_mode": '"danger-full-access"',
        },
    },
    {
        "id": "winbox",
        "required": True,
        "kind": "ssh_win",
        "host": "winbox",
        "path": r"C:\Users\DEVUSER\.codex\config.toml",
        "downgrade_xhigh": True,
        "downgrade_priority_tier": True,
        "ensure_defaults": None,
    },
    {
        "id": "newmbp",
        "required": False,  # Personal laptop: enforced whenever online, gracefully skipped if asleep
        "kind": "ssh_posix",
        "host": "newmbp",
        "path": "/Users/dev_laptop/.codex/config.toml",
        "downgrade_xhigh": True,
        "downgrade_priority_tier": False,
        "ensure_defaults": None,
    },
    {
        "id": "tonii",
        "required": False,  # Personal 5090 desktop: ONLY touch .codex/config.toml when online
        "kind": "ssh_win",
        "host": "tonii",
        "path": r"C:\Users\DEVUSER\.codex\config.toml",
        "downgrade_xhigh": True,
        "downgrade_priority_tier": False,
        "ensure_defaults": None,
    },
]


def _read_target_config(target: Dict[str, Any]) -> Tuple[str, Optional[str], str]:
    """Return `(status, content, detail)` where status in `'ok'|'missing'|'unreachable'|'err'`."""
    kind = target["kind"]
    path = target["path"]
    if kind == "local":
        p = pathlib.Path(path)
        if not p.exists():
            return "missing", "", f"{path} missing"
        return "ok", p.read_text(encoding="utf-8"), "ok"

    if kind == "ssh_posix":
        rc, out, err = run_ssh(
            target["host"],
            f"if [ -f {path} ]; then cat {path}; else echo '__MISSING__'; fi",
            timeout=15,
        )
        if rc != 0:
            return "unreachable", None, err.strip() or f"ssh rc={rc}"
        if out.strip() == "__MISSING__":
            return "missing", "", "missing"
        return "ok", out, "ok"

    if kind == "oldmbp_team":
        rc, out, err = run_ssh(
            "oldmbp",
            f'ssh -o BatchMode=yes -o ConnectTimeout=5 team-local "if [ -f {path} ]; then cat {path}; else echo __MISSING__; fi"',
            timeout=18,
        )
        if rc != 0:
            # Check fallback shared path if team-local isn't writable/reachable
            fb = target["fallback_shared_path"]
            rc2, out2, err2 = run_ssh("oldmbp", f"if [ -f {fb} ]; then cat {fb}; else echo '__MISSING__'; fi", timeout=12)
            if rc2 == 0 and out2.strip() != "__MISSING__":
                return "ok_fallback", out2, f"via {fb}"
            return "unreachable", None, (err or err2).strip()
        if out.strip() == "__MISSING__":
            return "missing", "", "missing"
        return "ok", out, "ok"

    if kind == "ssh_win":
        ps = (
            f"$p = '{path}'; "
            "if (-not (Test-Path -LiteralPath $p)) { Write-Output '__MISSING__' } "
            "else { [Console]::Out.Write([System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8)) }"
        )
        rc, out, err = run_winbox_ps(target["host"], ps, timeout=20)
        if rc != 0:
            return "unreachable", None, err.strip() or f"ssh rc={rc}"
        if out.strip() == "__MISSING__":
            return "missing", "", "missing"
        return "ok", out, "ok"

    return "err", None, f"unknown kind {kind}"


def _write_target_config(target: Dict[str, Any], content: str) -> Tuple[bool, str]:
    kind = target["kind"]
    path = target["path"]
    payload = content.encode("utf-8")
    b64 = base64.b64encode(payload).decode("ascii")

    if kind == "local":
        p = pathlib.Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        bak = p.with_name("config.toml.bak-ton2717")
        if p.exists() and not bak.exists():
            shutil.copy2(p, bak)
        tmp = p.with_name(".config.toml.tmp-ton2717")
        tmp.write_bytes(payload)
        tmp.replace(p)
        return True, str(p)

    if kind == "ssh_posix":
        cmd = (
            f"set -e; mkdir -p $(dirname {path}); "
            f"if [ -f {path} ] && [ ! -f {path}.bak-ton2717 ]; then cp -p {path} {path}.bak-ton2717; fi; "
            f"cat > {path}.tmp-ton2717 && mv {path}.tmp-ton2717 {path}"
        )
        rc, _, err = run_ssh(target["host"], cmd, timeout=20, input_bytes=payload)
        return (rc == 0), (path if rc == 0 else err.strip())

    if kind == "oldmbp_team":
        inner = (
            f"set -e; mkdir -p $(dirname {path}); "
            f"if [ -f {path} ] && [ ! -f {path}.bak-ton2717 ]; then cp -p {path} {path}.bak-ton2717; fi; "
            f"cat > {path}.tmp-ton2717 && chmod 600 {path}.tmp-ton2717 && mv {path}.tmp-ton2717 {path}"
        )
        rc, _, err = run_ssh(
            "oldmbp",
            f"ssh -o BatchMode=yes -o ConnectTimeout=5 team-local '{inner}'",
            timeout=20,
            input_bytes=payload,
        )
        # Also mirror reference template to /Users/Shared/butler/codex-team-config.toml
        fb = target["fallback_shared_path"]
        run_ssh(
            "oldmbp",
            f"mkdir -p /Users/Shared/butler && cat > {fb}.tmp && chmod 644 {fb}.tmp && mv {fb}.tmp {fb}",
            timeout=15,
            input_bytes=payload,
        )
        if rc == 0:
            return True, f"{path} (+ mirror {fb})"
        return False, f"team-local failed ({err.strip()}); wrote fallback {fb}"

    if kind == "ssh_win":
        ps = (
            f"$p = '{path}'; "
            "$dir = Split-Path -Parent $p; "
            "if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }; "
            "$bak = $p + '.bak-ton2717'; "
            "if ((Test-Path -LiteralPath $p) -and -not (Test-Path -LiteralPath $bak)) { Copy-Item -LiteralPath $p -Destination $bak }; "
            "$b64 = [Console]::In.ReadToEnd().Trim(); "
            "$bytes = [System.Convert]::FromBase64String($b64); "
            "$tmp = $p + '.tmp-ton2717'; "
            "[System.IO.File]::WriteAllBytes($tmp, $bytes); "
            "Move-Item -Force -LiteralPath $tmp -Destination $p; "
            "Write-Output 'WRITTEN_OK'"
        )
        rc, out, err = run_winbox_ps(target["host"], ps, timeout=25, input_bytes=b64.encode("ascii"))
        return (rc == 0 and "WRITTEN_OK" in out), (path if rc == 0 else err.strip())

    return False, f"unknown kind {kind}"


def provision_codex_configs() -> Dict[str, Any]:
    results: Dict[str, Any] = {}
    for target in CODEX_TARGETS:
        tid = target["id"]
        st, raw, detail = _read_target_config(target)
        if st == "unreachable":
            results[tid] = {
                "status": "failed" if target["required"] else "offline_skipped",
                "detail": detail,
                "changes": [],
            }
            continue
        raw_text = raw or ""
        patched, changes = patch_codex_config_toml(
            raw_text,
            downgrade_xhigh=bool(target["downgrade_xhigh"]),
            downgrade_priority_tier=bool(target["downgrade_priority_tier"]),
            ensure_defaults=target.get("ensure_defaults"),
        )
        if not changes and st == "ok":
            # Ensure shared reference mirror on oldmbp exists even when team config is already aligned
            if target["kind"] == "oldmbp_team":
                fb = target["fallback_shared_path"]
                run_ssh(
                    "oldmbp",
                    f"if [ ! -f {fb} ]; then mkdir -p /Users/Shared/butler && cat > {fb} && chmod 644 {fb}; fi",
                    timeout=12,
                    input_bytes=patched.encode("utf-8"),
                )
            results[tid] = {"status": "unchanged", "detail": target["path"], "changes": []}
            continue

        ok, wdetail = _write_target_config(target, patched)
        results[tid] = {
            "status": "updated" if ok else "failed",
            "detail": wdetail,
            "changes": changes,
        }
    return results


# ---------------------------------------------------------------------------
# 3. `computer.py` Unified Deployment & Bare Git Mirror Freshness
# ---------------------------------------------------------------------------


def _canonical_computer_py_bytes() -> Optional[bytes]:
    # Strictly read-only read of canonical fleet/computer.py (never modifies fleet/*)
    for cand in (
        FLEET_COMPUTER_PY,
        pathlib.Path("/Users/Shared/butler/computer.py"),
        HOME / ".butler/computer.py",
    ):
        if cand.exists() and cand.is_file():
            return cand.read_bytes().replace(b"\r\n", b"\n")
    return None


def provision_computer_py() -> Dict[str, Any]:
    data = _canonical_computer_py_bytes()
    if not data:
        return {"ok": False, "error": "canonical computer.py not found"}
    sha = hashlib.sha256(data).hexdigest()
    updated: List[str] = []

    # 1. Studio (~/.butler/computer.py & /Users/Shared/butler/computer.py)
    for local_dest in (HOME / ".butler/computer.py", pathlib.Path("/Users/Shared/butler/computer.py")):
        try:
            local_dest.parent.mkdir(parents=True, exist_ok=True)
            need_write = (not local_dest.exists()) or (hashlib.sha256(local_dest.read_bytes()).hexdigest() != sha)
            if need_write:
                tmp = local_dest.with_name(".computer.py.tmp")
                tmp.write_bytes(data)
                os.chmod(tmp, 0o755)
                tmp.replace(local_dest)
                updated.append(f"studio:{local_dest}")
            elif not os.access(local_dest, os.X_OK):
                os.chmod(local_dest, 0o755)
                updated.append(f"studio:chmod:{local_dest}")
        except Exception as exc:
            return {"ok": False, "sha256": sha, "error": f"studio {local_dest}: {exc}"}

    # 2. OldMBP (/Users/dev_host/.butler/computer.py, /Users/Shared/butler/computer.py, /Users/team/.butler/computer.py)
    rc, out, err = run_ssh(
        "oldmbp",
        "shasum -a 256 /Users/dev_host/.butler/computer.py /Users/Shared/butler/computer.py 2>/dev/null || true; "
        "test -x /Users/dev_host/.butler/computer.py && test -x /Users/Shared/butler/computer.py && echo EXEC_OK || echo EXEC_MISS",
        timeout=15,
    )
    need_oldmbp = (
        rc != 0
        or out.count(sha) < 2
        or "EXEC_OK" not in out
    )
    if need_oldmbp:
        sync_cmd = (
            "set -e; mkdir -p /Users/dev_host/.butler /Users/Shared/butler; "
            "chmod 755 /Users/Shared/butler; "
            "cat > /Users/Shared/butler/.computer.py.tmp; "
            "chmod 755 /Users/Shared/butler/.computer.py.tmp; "
            "cp -p /Users/Shared/butler/.computer.py.tmp /Users/dev_host/.butler/.computer.py.tmp; "
            "mv /Users/Shared/butler/.computer.py.tmp /Users/Shared/butler/computer.py; "
            "mv /Users/dev_host/.butler/.computer.py.tmp /Users/dev_host/.butler/computer.py; "
            "ssh -o BatchMode=yes -o ConnectTimeout=5 team-local "
            "'mkdir -p ~/.butler && cp -p /Users/Shared/butler/computer.py ~/.butler/computer.py && chmod 755 ~/.butler/computer.py' || true"
        )
        rc2, _, err2 = run_ssh("oldmbp", sync_cmd, timeout=20, input_bytes=data)
        if rc2 != 0:
            return {"ok": False, "sha256": sha, "error": f"oldmbp: {err2.strip()}"}
        updated.append("oldmbp:/Users/Shared/butler/computer.py+/Users/dev_host/.butler/computer.py+/Users/team/.butler/computer.py")
    else:
        # Ensure team ~/.butler/computer.py also matches
        run_ssh(
            "oldmbp",
            "ssh -o BatchMode=yes -o ConnectTimeout=5 team-local "
            f"'if [ ! -x ~/.butler/computer.py ] || [ \"$(shasum -a 256 ~/.butler/computer.py 2>/dev/null | awk \"{{print \\$1}}\")\" != \"{sha}\" ]; then "
            "mkdir -p ~/.butler && cp -p /Users/Shared/butler/computer.py ~/.butler/computer.py && chmod 755 ~/.butler/computer.py; fi' || true",
            timeout=15,
        )

    # 3. WinBox (C:\Users\DEVUSER\.butler\computer.py — exact bytes for identical SHA-256)
    rc_w, out_w, err_w = run_winbox_ps(
        "winbox",
        r"$p = 'C:\Users\DEVUSER\.butler\computer.py'; if (Test-Path -LiteralPath $p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() } else { 'MISSING' }",
        timeout=15,
    )
    if rc_w != 0:
        return {"ok": False, "sha256": sha, "error": f"winbox hash probe: {err_w.strip()}"}
    if sha not in out_w.strip().lower():
        b64 = base64.b64encode(data).decode("ascii")
        ps_write = (
            r"$p = 'C:\Users\DEVUSER\.butler\computer.py'; "
            "$d = Split-Path -Parent $p; "
            "New-Item -ItemType Directory -Force -Path $d | Out-Null; "
            "$b64 = [Console]::In.ReadToEnd().Trim(); "
            "$b = [System.Convert]::FromBase64String($b64); "
            "[System.IO.File]::WriteAllBytes($p + '.tmp', $b); "
            "Move-Item -Force -LiteralPath ($p + '.tmp') -Destination $p; "
            "Write-Output 'WINBOX_SYNC_OK'"
        )
        rc_w2, out_w2, err_w2 = run_winbox_ps("winbox", ps_write, timeout=25, input_bytes=b64.encode("ascii"))
        if rc_w2 != 0 or "WINBOX_SYNC_OK" not in out_w2:
            return {"ok": False, "sha256": sha, "error": f"winbox write: {err_w2.strip()}"}
        updated.append(r"winbox:C:\Users\DEVUSER\.butler\computer.py")

    return {"ok": True, "sha256": sha, "updated": updated}


def _resolve_studio_mirror_dir() -> pathlib.Path:
    if STUDIO_MIRROR_DIR.exists() or os.access("/Users/Shared", os.W_OK):
        return STUDIO_MIRROR_DIR
    return STUDIO_FALLBACK_MIRROR_DIR


def provision_git_mirrors() -> Dict[str, Any]:
    report: Dict[str, Any] = {}
    studio_mirror = _resolve_studio_mirror_dir()

    # 1. Studio bare mirror
    studio_mirror.parent.mkdir(parents=True, exist_ok=True)
    if not (studio_mirror / "HEAD").exists():
        seed_repo = HOME / "brain-hub/android-dev/orbitapp"
        src = str(seed_repo) if (seed_repo / ".git").exists() else GITHUB_NETBUTLER_URL
        run_local(["git", "clone", "--bare", "--no-hardlinks", src, str(studio_mirror)], timeout=180)

    run_local(["git", "-C", str(studio_mirror), "config", "core.sharedRepository", "everybody"], timeout=10)
    run_local(["git", "-C", str(studio_mirror), "config", "remote.origin.url", GITHUB_NETBUTLER_URL], timeout=10)
    run_local(
        ["git", "-C", str(studio_mirror), "config", "--replace-all", "remote.origin.fetch", "+refs/heads/*:refs/heads/*"],
        timeout=10,
    )
    run_local(
        ["git", "-C", str(studio_mirror), "config", "--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*"],
        timeout=10,
    )
    rc_sf, _, err_sf = run_local(["git", "-C", str(studio_mirror), "fetch", "--prune", "--quiet", "origin"], timeout=120)
    run_local(["git", "-C", str(studio_mirror), "symbolic-ref", "HEAD", "refs/heads/main"], timeout=10)
    run_local(["chmod", "-R", "a+rX", str(studio_mirror)], timeout=20)
    run_local(["git", "config", "--global", "--replace-all", "safe.directory", str(studio_mirror)], timeout=10)
    _, s_head, _ = run_local(["git", "-C", str(studio_mirror), "rev-parse", "HEAD"], timeout=10)
    report["studio"] = {
        "ok": rc_sf == 0 and len(s_head.strip()) == 40,
        "path": str(studio_mirror),
        "head": s_head.strip(),
        "error": "" if rc_sf == 0 else err_sf.strip()[:200],
    }

    # 2. OldMBP bare mirror (syncs over 40Gbps Thunderbolt 5 bridge from Studio mirror)
    oldmbp_cmd = (
        f"set -e; mkdir -p /Users/Shared/butler/git-mirrors; "
        f"chmod 755 /Users/Shared/butler /Users/Shared/butler/git-mirrors; "
        f"if [ ! -f {OLDMBP_MIRROR_DIR}/HEAD ]; then "
        f"  git clone --bare studio:{studio_mirror} {OLDMBP_MIRROR_DIR}; "
        f"fi; "
        f"git -C {OLDMBP_MIRROR_DIR} config core.sharedRepository everybody; "
        f"git -C {OLDMBP_MIRROR_DIR} config remote.origin.url studio:{studio_mirror}; "
        f"git -C {OLDMBP_MIRROR_DIR} config --replace-all remote.origin.fetch '+refs/heads/*:refs/heads/*'; "
        f"git -C {OLDMBP_MIRROR_DIR} config --add remote.origin.fetch '+refs/tags/*:refs/tags/*'; "
        f"GIT_TERMINAL_PROMPT=0 git -C {OLDMBP_MIRROR_DIR} fetch --prune --quiet origin; "
        f"git -C {OLDMBP_MIRROR_DIR} symbolic-ref HEAD refs/heads/main; "
        f"chmod -R a+rX /Users/Shared/butler/git-mirrors; "
        f"git config --global --replace-all safe.directory {OLDMBP_MIRROR_DIR}; "
        f"ssh -o BatchMode=yes -o ConnectTimeout=5 team-local "
        f"'git config --global --replace-all safe.directory {OLDMBP_MIRROR_DIR}' || true; "
        f"git -C {OLDMBP_MIRROR_DIR} rev-parse HEAD"
    )
    rc_of, out_of, err_of = run_ssh("oldmbp", oldmbp_cmd, timeout=120)
    o_head = out_of.strip().splitlines()[-1].strip() if out_of.strip() else ""
    report["oldmbp"] = {
        "ok": rc_of == 0 and len(o_head) == 40,
        "path": OLDMBP_MIRROR_DIR,
        "head": o_head,
        "error": "" if rc_of == 0 else err_of.strip()[:200],
    }

    # 3. WinBox bare mirror (NVMe D:\butler\git-mirrors\orbitapp.git)
    winbox_ps = (
        "$ErrorActionPreference = 'Stop'; "
        "$env:GIT_TERMINAL_PROMPT = '0'; "
        f"$m = '{WINBOX_MIRROR_DIR}'; "
        "New-Item -ItemType Directory -Force -Path (Split-Path -Parent $m) | Out-Null; "
        "if (-not (Test-Path -LiteralPath ($m + '\\HEAD'))) { "
        f"  git clone --bare '{GITHUB_NETBUTLER_URL}' $m | Out-Null "
        "}; "
        f"git -C $m config remote.origin.url '{GITHUB_NETBUTLER_URL}'; "
        "git -C $m config --replace-all remote.origin.fetch '+refs/heads/*:refs/heads/*'; "
        "git -C $m config --add remote.origin.fetch '+refs/tags/*:refs/tags/*'; "
        "git -C $m fetch --prune --quiet origin; "
        "git -C $m symbolic-ref HEAD refs/heads/main; "
        "git config --global --replace-all safe.directory 'D:/butler/git-mirrors/orbitapp.git'; "
        "(git -C $m rev-parse HEAD).Trim()"
    )
    rc_wf, out_wf, err_wf = run_winbox_ps("winbox", winbox_ps, timeout=150)
    w_head = out_wf.strip().splitlines()[-1].strip() if out_wf.strip() else ""
    report["winbox"] = {
        "ok": rc_wf == 0 and len(w_head) == 40,
        "path": WINBOX_MIRROR_DIR,
        "head": w_head,
        "error": "" if rc_wf == 0 else err_wf.strip()[:200],
    }

    return report


# ---------------------------------------------------------------------------
# 4. Safe Orphan Headless Browser & Temp Directory Reaper (`--reap`)
# ---------------------------------------------------------------------------


def parse_ps_etime_seconds(etime_str: str) -> int:
    """Parse macOS/POSIX `ps -o etime=` (`[[dd-]hh:]mm:ss`) into elapsed seconds."""
    s = etime_str.strip()
    if not s:
        return 0
    days = 0
    if "-" in s:
        d_part, s = s.split("-", 1)
        try:
            days = int(d_part)
        except ValueError:
            return 0
    parts = s.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 3:
        h, m, sec = nums
    elif len(nums) == 2:
        h, m, sec = 0, nums[0], nums[1]
    else:
        return 0
    return days * 86400 + h * 3600 + m * 60 + sec


def is_orphan_headless_browser_candidate(
    pid: int,
    proc_table: Dict[int, Dict[str, Any]],
    min_age_sec: int = 3600,
) -> Tuple[bool, str]:
    """Pure, deterministic filter deciding if `pid` is an orphan headless automation browser.

    NEVER matches desktop Chrome/Edge, Claude Desktop, TradingView, Sunshine, UURemote,
    keepawake/caffeinate, or any browser whose parent chain has an active agent/daemon.
    """
    info = proc_table.get(pid)
    if not info:
        return False, "missing"
    age = int(info.get("age_sec") or 0)
    if age < min_age_sec:
        return False, "young"

    cmd = str(info.get("args") or "")
    cmd_l = cmd.lower()

    # Belt-and-suspenders hard exclusion of personal/desktop/daemon tools
    for prot in PROTECTED_PROCESS_TOKENS:
        if prot in cmd_l:
            return False, f"protected:{prot}"

    is_agent_browser_bin = bool(
        re.search(r"(?:^|[/\\ ])agent-browser(?:\.exe)?(?:\s|$)", cmd_l)
    )
    is_headless_automation_browser = (
        ("--headless" in cmd_l)
        and any(
            tok in cmd_l
            for tok in (
                "agent-browser",
                "playwright",
                "ms-playwright",
                "puppeteer",
                "chrome-for-testing",
                "chromium",
                "headless_shell",
            )
        )
    )
    if not (is_agent_browser_bin or is_headless_automation_browser):
        return False, "not_automation_headless"

    # Walk ancestor chain up to PID 1 / root
    visited = {pid}
    cur_ppid = int(info.get("ppid") or 0)
    depth = 0
    while cur_ppid > 1 and cur_ppid not in visited and depth < 32:
        visited.add(cur_ppid)
        depth += 1
        parent = proc_table.get(cur_ppid)
        if not parent:
            break
        p_args_l = str(parent.get("args") or "").lower()
        for active_tok in ACTIVE_AGENT_ANCESTOR_TOKENS:
            if active_tok in p_args_l:
                return False, f"active_ancestor:{cur_ppid}:{active_tok}"
        cur_ppid = int(parent.get("ppid") or 0)

    return True, f"orphan_age_{age}s"


def _parse_posix_ps_table(ps_out: str, current_user: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    table: Dict[int, Dict[str, Any]] = {}
    for line in ps_out.splitlines():
        s = line.strip()
        if not s:
            continue
        parts = s.split(None, 4)
        if len(parts) < 5:
            continue
        pid_s, ppid_s, etime_s, user_s, args_s = parts
        if not pid_s.isdigit() or not ppid_s.isdigit():
            continue
        pid = int(pid_s)
        table[pid] = {
            "pid": pid,
            "ppid": int(ppid_s),
            "age_sec": parse_ps_etime_seconds(etime_s),
            "user": user_s,
            "args": args_s,
            "killable": (current_user is None) or (user_s == current_user),
        }
    return table


def _reap_posix_host(host: Optional[str], current_user: str) -> Dict[str, Any]:
    ps_cmd = ["ps", "-axo", "pid=,ppid=,etime=,user=,args="]
    if host is None:
        rc, out, err = run_local(ps_cmd, timeout=15)
    else:
        rc, out, err = run_ssh(host, "ps -axo pid=,ppid=,etime=,user=,args=", timeout=15)
    if rc != 0:
        return {"ok": False, "error": err.strip(), "reaped_pids": [], "reaped_dirs": []}

    table = _parse_posix_ps_table(out)
    my_pid = os.getpid() if host is None else -1
    reaped_pids: List[Dict[str, Any]] = []

    for pid, info in sorted(table.items()):
        if pid == my_pid:
            continue
        eligible, reason = is_orphan_headless_browser_candidate(pid, table, min_age_sec=3600)
        if not eligible:
            continue
        proc_user = info["user"]
        if host is None and proc_user == current_user:
            try:
                os.kill(pid, 15)
                reaped_pids.append({"pid": pid, "user": proc_user, "reason": reason, "cmd": info["args"][:140]})
            except OSError:
                pass
        elif host == "oldmbp":
            if proc_user == "dev_host":
                krc, _, _ = run_ssh("oldmbp", f"kill -TERM {pid} 2>/dev/null || true", timeout=10)
                if krc == 0:
                    reaped_pids.append({"pid": pid, "user": proc_user, "reason": reason, "cmd": info["args"][:140]})
            elif proc_user == "team":
                krc, _, _ = run_ssh(
                    "oldmbp",
                    f"ssh -o BatchMode=yes -o ConnectTimeout=5 team-local 'kill -TERM {pid} 2>/dev/null || true'",
                    timeout=12,
                )
                if krc == 0:
                    reaped_pids.append({"pid": pid, "user": proc_user, "reason": reason, "cmd": info["args"][:140]})

    # Reap orphan `/tmp/butler-uia-*` directories older than 24h (86400s)
    reaped_dirs: List[str] = []
    if host is None:
        cutoff = time.time() - 86400
        for tmp_root in (pathlib.Path("/tmp"), pathlib.Path("/private/tmp")):
            if not tmp_root.exists():
                continue
            for p in tmp_root.glob("butler-uia-*"):
                try:
                    if p.is_symlink():
                        continue
                    if p.stat().st_mtime < cutoff:
                        if p.is_dir():
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            p.unlink()
                        reaped_dirs.append(str(p))
                except Exception:
                    pass
    else:
        clean_py = (
            "python3 -c 'import glob,os,shutil,time; c=time.time()-86400; out=[]\n"
            "for p in glob.glob(\"/private/tmp/butler-uia-*\"):\n"
            "  try:\n"
            "    if not os.path.islink(p) and os.stat(p).st_mtime < c:\n"
            "      shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)\n"
            "      out.append(p)\n"
            "  except Exception: pass\n"
            "print(\"\\n\".join(out))'"
        )
        rc_d, out_d, _ = run_ssh(host, clean_py, timeout=15)
        if rc_d == 0 and out_d.strip():
            reaped_dirs.extend([ln.strip() for ln in out_d.splitlines() if ln.strip()])

    return {"ok": True, "reaped_pids": reaped_pids, "reaped_dirs": reaped_dirs}


def _reap_winbox() -> Dict[str, Any]:
    # Keep the SSH command short enough for cmd.exe. Both transports execute
    # the same UTF-8 payload and return only counts and confirmed removals.
    script = SCRIPT_PATH.with_name("reap_winbox.ps1").read_bytes()
    protected_pattern = "|".join(re.escape(token) for token in PROTECTED_PROCESS_TOKENS)
    command = f"$protectedPattern = '{protected_pattern}'; & ([ScriptBlock]::Create([Console]::In.ReadToEnd()))"
    rc, out, err = run_winbox_ps(
        "winbox", command, timeout=60, input_bytes=script,
    )
    if rc:
        return {"ok": False, "error": err.strip() or f"PowerShell exited {rc}"}
    try:
        return json.loads(out)
    except ValueError as exc:
        return {"ok": False, "error": f"Invalid reaper result: {exc}"}


def reap_all_orphans() -> Dict[str, Any]:
    return {
        "studio": _reap_posix_host(None, os.environ.get("USER", "studio")),
        "oldmbp": _reap_posix_host("oldmbp", "dev_host"),
        "winbox": _reap_winbox(),
    }


# ---------------------------------------------------------------------------
# 5. Three-Machine 10 Hard-Metric Verification (`--verify`)
# ---------------------------------------------------------------------------


def _probe_studio() -> Dict[str, Any]:
    _, pmset_out, _ = run_local(["pmset", "-g"], timeout=8)
    _, lctl_out, _ = run_local(["launchctl", "list"], timeout=8)
    _, ps_out, _ = run_local(["ps", "-axo", "pid=,comm=,args="], timeout=8)

    # Disk headroom (`/` and `/Volumes/Work` in GiB)
    disks: Dict[str, float] = {}
    for mp in ("/", "/Volumes/Work"):
        if os.path.exists(mp):
            st = os.statvfs(mp)
            disks[mp] = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 1)

    # computer.py hashes
    comp_paths = {
        "home": HOME / ".butler/computer.py",
        "shared": pathlib.Path("/Users/Shared/butler/computer.py"),
    }
    comp_info: Dict[str, Any] = {}
    for label, cp in comp_paths.items():
        if cp.exists():
            comp_info[label] = {
                "path": str(cp),
                "sha256": hashlib.sha256(cp.read_bytes()).hexdigest(),
                "executable": os.access(cp, os.X_OK),
            }
        else:
            comp_info[label] = {"path": str(cp), "sha256": "", "executable": False}

    # Git mirror HEAD
    mirror_dir = _resolve_studio_mirror_dir()
    rc_mh, m_head, _ = run_local(["git", "-C", str(mirror_dir), "rev-parse", "HEAD"], timeout=8)

    # ADB OPPO Pad mini (`OPD2515`)
    adb_bin = "/opt/homebrew/bin/adb"
    pad_info: Dict[str, Any] = {"attached": False, "serial": "", "model": "", "awake": False, "unlocked": False}
    if os.path.exists(adb_bin):
        _, adb_devs, _ = run_local([adb_bin, "devices", "-l"], timeout=8)
        for ln in adb_devs.splitlines()[1:]:
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "device":
                serial = parts[0]
                m_mod = re.search(r"model:(\S+)", ln)
                model_code = m_mod.group(1) if m_mod else "unknown"
                _, dump_out, _ = run_local(
                    [
                        adb_bin,
                        "-s",
                        serial,
                        "shell",
                        "dumpsys window | grep -E 'isKeyguardShowing|mShowingLockscreen|mDreamingLockscreen'; "
                        "dumpsys power | grep -E 'mWakefulness='",
                    ],
                    timeout=10,
                )
                locked = bool(
                    re.search(r"isKeyguardShowing=true|mShowingLockscreen=true|mDreamingLockscreen=true", dump_out)
                )
                awake = bool(re.search(r"mWakefulness=(?:Awake|1)\b", dump_out))
                pad_info = {
                    "attached": True,
                    "serial": serial,
                    "model": model_code,
                    "awake": awake,
                    "unlocked": not locked,
                }
                break

    # macOS Tart CI slots (`nb-studio-macos-1` & `nb-studio-macos-2`)
    slot1_supervisor = bool(re.search(r"slot\.py\s+1\b", ps_out)) and ("local.nbci.macos-slot.1" in lctl_out)
    slot2_supervisor = bool(re.search(r"slot\.py\s+2\b", ps_out)) and ("local.nbci.macos-slot.2" in lctl_out)
    vm1_running = "nb-studio-macos-1" in ps_out
    vm2_running = "nb-studio-macos-2" in ps_out

    return {
        "sleep_zero": bool(re.search(r"\bsleep\s+0\b", pmset_out)),
        "pad_keepalive_loaded": "com.butler.android-pad-keepalive" in lctl_out,
        "multica_daemon_online": ("com.multica.daemon" in lctl_out) and ("multica daemon" in ps_out),
        "computer_py": comp_info,
        "git_mirror": {"path": str(mirror_dir), "head": m_head.strip() if rc_mh == 0 else ""},
        "oppo_pad": pad_info,
        "ci_slots": {
            "slot1_online": slot1_supervisor,
            "slot2_online": slot2_supervisor,
            "vm1_active": vm1_running,
            "vm2_active": vm2_running,
        },
        "disks_free_gb": disks,
    }


def evaluate_duo_physical(
    devicectl_json: Optional[Dict[str, Any]],
    devicectl_text: str = "",
) -> Tuple[bool, str]:
    """Strictly evaluate whether physical iPhone Duo is connected via wired/tunnel.

    Fail-closed structured evaluation: only returns (True, detail) when structured
    `devicectl --json-output` proves a physical iPhone19,4 / iPhone Duo is in
    `connected` state AND either `transportType` is wired (`wired`/`usb`) or
    `tunnelState` is `connected` (while never `localNetwork`, `disconnected`, or
    another non-connected state). Missing/malformed JSON or text-only output
    always fails closed with (False, "RED: ...").
    """
    if isinstance(devicectl_json, dict):
        result = devicectl_json.get("result")
        devices = result.get("devices") if isinstance(result, dict) else None
        if isinstance(devices, list):
            candidates: List[str] = []
            for dev in devices:
                if not isinstance(dev, dict):
                    continue
                props = dev.get("properties") if isinstance(dev.get("properties"), dict) else {}
                hw = dev.get("hardwareProperties") if isinstance(dev.get("hardwareProperties"), dict) else {}
                p_hw = props.get("hardware") if isinstance(props.get("hardware"), dict) else {}
                dp = dev.get("deviceProperties") if isinstance(dev.get("deviceProperties"), dict) else {}
                p_state = props.get("state") if isinstance(props.get("state"), dict) else {}
                cp = dev.get("connectionProperties") if isinstance(dev.get("connectionProperties"), dict) else {}
                p_conn = props.get("connection") if isinstance(props.get("connection"), dict) else {}

                reality = str(hw.get("reality") or p_hw.get("reality") or "").strip().lower()
                if reality != "physical":
                    continue

                product = str(
                    hw.get("productType")
                    or hw.get("thinningProductType")
                    or p_hw.get("productType")
                    or p_hw.get("thinningProductType")
                    or ""
                ).strip()
                name = str(dp.get("name") or p_state.get("name") or "").strip()
                marketing = str(hw.get("marketingName") or p_hw.get("marketingName") or "").strip()
                if product != "iPhone19,4" and "iPhone Duo" not in name and "iPhone Duo" not in marketing:
                    continue

                transport = str(cp.get("transportType") or p_conn.get("transportType") or "").strip()
                tunnel_state = str(cp.get("tunnelState") or p_conn.get("tunnelState") or "").strip()
                conn_state = str(p_conn.get("state") or cp.get("state") or "").strip()
                pairing_state = str(cp.get("pairingState") or p_conn.get("pairingState") or "").strip()

                t_low = transport.lower()
                ts_low = tunnel_state.lower()
                cs_low = conn_state.lower()
                ps_low = pairing_state.lower()

                reasons: List[str] = []
                if t_low == "localnetwork":
                    reasons.append("transportType=localNetwork")
                if ts_low == "disconnected" or cs_low == "disconnected":
                    reasons.append(f"disconnected (tunnelState={tunnel_state or 'none'}, state={conn_state or 'none'})")
                if ps_low and ps_low != "paired":
                    reasons.append(f"pairingState={pairing_state}")
                if ts_low and ts_low not in ("connected", "disconnected"):
                    reasons.append(f"tunnelState={tunnel_state}")
                if cs_low and cs_low not in ("connected", "disconnected"):
                    reasons.append(f"state={conn_state}")

                is_connected = (cs_low == "connected") or (ts_low == "connected")
                is_wired_or_tunnel = (t_low in ("wired", "usb")) or (ts_low == "connected")

                if not reasons and is_connected and is_wired_or_tunnel:
                    label = name or product or "iPhone Duo"
                    detail = (
                        f"{label} ({product or 'iPhone19,4'}) physical connected "
                        f"[transportType={transport or 'unknown'}, tunnelState={tunnel_state or 'unknown'}, "
                        f"state={conn_state or 'unknown'}]"
                    )
                    return True, detail

                if not is_connected and not any("disconnected" in r for r in reasons):
                    reasons.append(f"not connected (state={conn_state or 'none'}, tunnelState={tunnel_state or 'none'})")
                if not is_wired_or_tunnel and t_low != "localnetwork":
                    reasons.append(f"not wired/tunnel (transportType={transport or 'none'}, tunnelState={tunnel_state or 'none'})")

                label = name or product or "iPhone Duo"
                candidates.append(f"{label} ({product or 'iPhone19,4'}): {', '.join(reasons)}")

            if candidates:
                return False, "RED: " + "; ".join(candidates)
            return False, "RED: no physical iPhone19,4 / iPhone Duo found in devicectl JSON"

    # Fail-closed: plain text output cannot reliably prove structured connection/transport state.
    text = devicectl_text if isinstance(devicectl_text, str) else ""
    for ln in text.splitlines():
        low = ln.lower()
        if "iphone19,4" in low or "iphone duo" in low:
            snippet = " ".join(ln.split())
            return (
                False,
                f"RED: structured devicectl JSON unavailable (fail-closed; text fallback cannot prove wired/tunnel state: {snippet})",
            )

    return False, "RED: structured devicectl JSON unavailable (fail-closed; no physical iPhone19,4 / iPhone Duo verified)"


def _probe_oldmbp() -> Dict[str, Any]:
    remote_py = r"""python3 -c '
import hashlib, json, os, re, subprocess, tempfile

def run(cmd, timeout=12):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return 1, "", str(e)

_, pmset_out, _ = run(["pmset", "-g"])
_, ps_out, _ = run(["ps", "-axo", "user=,pid=,args="])
_, dev_out, _ = run(["xcrun", "devicectl", "list", "devices"], timeout=15)

dev_json = None
tmp_dev = None
try:
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tmp_dev = tf.name
    rc_dj, _, _ = run(["xcrun", "devicectl", "list", "devices", "--json-output", tmp_dev], timeout=15)
    if rc_dj == 0 and os.path.exists(tmp_dev):
        with open(tmp_dev, "r", encoding="utf-8") as fp:
            raw_dj = json.load(fp)
        devs = (raw_dj.get("result") or {}).get("devices") or []
        phys = [
            d for d in devs
            if (d.get("hardwareProperties") or {}).get("reality") == "physical"
            or ((d.get("properties") or {}).get("hardware") or {}).get("reality") == "physical"
        ]
        dev_json = {"result": {"devices": phys}}
except Exception:
    dev_json = None
finally:
    if tmp_dev and os.path.exists(tmp_dev):
        try:
            os.unlink(tmp_dev)
        except OSError:
            pass

st = os.statvfs("/")
free_gb = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 1)

comp = {}
for k, p in [("dev_host", "/Users/dev_host/.butler/computer.py"), ("shared", "/Users/Shared/butler/computer.py")]:
    if os.path.exists(p):
        with open(p, "rb") as fp:
            h = hashlib.sha256(fp.read()).hexdigest()
        comp[k] = {"path": p, "sha256": h, "executable": os.access(p, os.X_OK)}
    else:
        comp[k] = {"path": p, "sha256": "", "executable": False}

rc_g, g_head, _ = run(["git", "-C", "/Users/Shared/butler/git-mirrors/orbitapp.git", "rev-parse", "HEAD"])
rc_t, t_out, t_err = run([
    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "team-local",
    "export PATH=$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin; "
    "claude --version 2>&1; "
    "git -C /Users/Shared/butler/git-mirrors/orbitapp.git rev-parse HEAD 2>&1; "
    "test -x /Users/Shared/butler/computer.py && echo TEAM_COMP_EXEC_OK || echo TEAM_COMP_EXEC_NO"
], timeout=15)

t_lines = [x.strip() for x in t_out.splitlines() if x.strip()]
team_claude = t_lines[0] if len(t_lines) >= 1 else ""
team_mirror_head = t_lines[1] if len(t_lines) >= 2 and len(t_lines[1]) == 40 else ""
team_comp_exec = "TEAM_COMP_EXEC_OK" in t_out

print(json.dumps({
    "sleep_zero": bool(re.search(r"\bsleep\s+0\b", pmset_out)),
    "keepawake_online": ("butler-headless-keepawake" in ps_out) or ("caffeinate" in ps_out),
    "multica_dev_host": bool(re.search(r"^dev_host\s+\d+\s+.*multica daemon", ps_out, re.M)),
    "multica_team": bool(re.search(r"^team\s+\d+\s+.*multica daemon", ps_out, re.M)),
    "computer_py": comp,
    "team_computer_py_exec": team_comp_exec,
    "git_mirror_head": g_head.strip() if rc_g == 0 else "",
    "team_mirror_head": team_mirror_head,
    "devicectl_json": dev_json,
    "devicectl_text": dev_out,
    "team_claude_version": team_claude,
    "disks_free_gb": {"/": free_gb},
}))
'"""
    rc, out, err = run_ssh("oldmbp", remote_py, timeout=30)
    if rc != 0:
        return {"reachable": False, "error": err.strip() or f"rc={rc}"}
    try:
        data = json.loads(out.strip())
        duo_ok, duo_detail = evaluate_duo_physical(
            data.pop("devicectl_json", None),
            data.pop("devicectl_text", ""),
        )
        data["iphone_duo_connected"] = duo_ok
        data["iphone_duo_detail"] = duo_detail
        data["reachable"] = True
        return data
    except Exception as exc:
        return {"reachable": False, "error": f"json parse: {exc}"}


def winbox_recovery(repair: bool = False) -> Dict[str, Any]:
    script = SCRIPT_PATH.with_name("winbox_recovery.ps1").read_bytes()
    command = "& ([ScriptBlock]::Create([Console]::In.ReadToEnd()))"
    if repair:
        command += " -Repair"
    rc, out, err = run_winbox_ps("winbox", command, timeout=45, input_bytes=script)
    if rc:
        return {"ok": False, "error": err.strip() or f"PowerShell exited {rc}"}
    try:
        return json.loads(out)
    except ValueError as exc:
        return {"ok": False, "error": f"Invalid recovery result: {exc}"}


def _winbox_power_ok(probe: Dict[str, Any]) -> bool:
    return all(probe.get(key) == "0x00000000" for key in ("ac_standby_hex", "ac_hibernate_hex", "ac_video_hex"))


def _probe_winbox() -> Dict[str, Any]:
    task_names = "'Butler-Desktop-Bridge'" if os.name == "nt" else "'Butler-Desktop-Bridge', 'Claude-NQ-Watchdog'"
    ps = (
        "$mc = @(Get-CimInstance Win32_Process -Filter \"Name='multica.exe'\" | "
        "Where-Object { $_.CommandLine -match '\\bdaemon\\s+start\\b' } | Select-Object -ExpandProperty ProcessId); "
        "$cp = 'C:\\Users\\DEVUSER\\.butler\\computer.py'; "
        "$cp_hash = if (Test-Path -LiteralPath $cp) { (Get-FileHash -LiteralPath $cp -Algorithm SHA256).Hash.ToLower() } else { '' }; "
        "$cp_exec = $false; "
        "if ($cp_hash -ne '') { "
        "  $null = & python $cp stats 2>$null; "
        "  $cp_exec = ($LASTEXITCODE -eq 0) "
        "}; "
        "$mh = ''; "
        "if (Test-Path -LiteralPath 'D:\\butler\\git-mirrors\\orbitapp.git\\HEAD') { "
        "  $mh = ((git -C 'D:\\butler\\git-mirrors\\orbitapp.git' rev-parse HEAD 2>$null) -join '').Trim() "
        "}; "
        "$tasks = @{}; "
        f"foreach ($tn in @({task_names})) {{ "
        "  $t = Get-ScheduledTask -TaskPath '\\' -TaskName $tn -ErrorAction SilentlyContinue; "
        "  $tasks[$tn] = if ($t) { $t.State.ToString() } else { 'Missing' } "
        "}; "
        "$disks = @{}; "
        "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object { "
        "  $disks[$_.DeviceID] = [math]::Round($_.FreeSpace / 1GB, 1) "
        "}; "
        "@{ "
        "  multica_pids = $mc; "
        "  computer_py = @{ path = $cp; sha256 = $cp_hash; executable = $cp_exec }; "
        "  git_mirror_head = $mh; "
        "  scheduled_tasks = $tasks; "
        "  disks_free_gb = $disks "
        "} | ConvertTo-Json -Depth 4 -Compress"
    )
    rc, out, err = run_winbox_ps("winbox", ps, timeout=35)
    if rc != 0:
        return {"reachable": False, "error": err.strip() or f"rc={rc}"}
    try:
        data = json.loads(out.strip())
        health = winbox_recovery()
        data.update(health.get("after") or {})
        if health.get("error"):
            data["recovery_error"] = health["error"]
        data["reachable"] = True
        return data
    except Exception as exc:
        return {"reachable": False, "error": f"json parse: {exc}"}


def _verify_codex_configs(targets: List[Dict[str, Any]]) -> Tuple[bool, Dict[str, Any]]:
    details: Dict[str, Any] = {}
    all_ok = True
    for target in targets:
        tid = target["id"]
        st, raw, msg = _read_target_config(target)
        if st == "unreachable":
            if target["required"]:
                all_ok = False
                details[tid] = {"ok": False, "status": "unreachable", "detail": msg}
            else:
                details[tid] = {"ok": True, "status": "offline_skipped", "detail": msg}
            continue
        if not raw:
            all_ok = False
            details[tid] = {"ok": False, "status": st, "detail": "empty or missing"}
            continue
        vals = parse_codex_root_values(raw)
        effort = vals.get("model_reasoning_effort", "(unset)")
        tier = vals.get("service_tier", "(unset)")
        limit = vals.get("model_auto_compact_token_limit")
        prompt = str(vals.get("compact_prompt") or "")

        no_implicit_xhigh = effort != "xhigh"
        tier_ok = (tier != "priority") if target["downgrade_priority_tier"] else True
        limit_ok = limit == TARGET_AUTO_COMPACT_TOKENS
        prompt_ok = len(prompt.strip()) >= 80 and "shared-chats/DIGEST.md" in prompt

        extra_ok = True
        if target.get("ensure_defaults"):
            for req_k, req_lit in target["ensure_defaults"].items():
                expected_val = req_lit.strip("\"'")
                if str(vals.get(req_k, "")) != expected_val:
                    extra_ok = False

        item_ok = no_implicit_xhigh and tier_ok and limit_ok and prompt_ok and extra_ok
        if not item_ok:
            all_ok = False
        details[tid] = {
            "ok": item_ok,
            "status": st,
            "model_reasoning_effort": effort,
            "service_tier": tier,
            "model_auto_compact_token_limit": limit,
            "has_compact_prompt": prompt_ok,
        }
    return all_ok, details


def _parse_semver(text: str) -> Tuple[int, int, int]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def verify_winbox(status_out: pathlib.Path) -> Dict[str, Any]:
    probe = _probe_winbox()
    config = next(t for t in CODEX_TARGETS if t["id"] == "winbox")
    config_ok, config_detail = _verify_codex_configs([dict(config, kind="local")])
    rc, upstream, _ = run_local(["git", "ls-remote", "--exit-code", GITHUB_NETBUTLER_URL, "refs/heads/main"])
    head = probe.get("git_mirror_head", "")
    computer = probe.get("computer_py") or {}
    disks = probe.get("disks_free_gb") or {}
    source = FLEET_COMPUTER_PY.read_bytes().replace(b"\r\n", b"\n")
    checks = {
        "power_keepawake": _winbox_power_ok(probe),
        "virtual_display": (probe.get("virtual_display") or {}).get("ok") is True,
        "multica_daemon": bool(probe.get("multica_pids")),
        "computer_py": computer.get("executable") is True and computer.get("sha256") == hashlib.sha256(source).hexdigest(),
        "mirror_matches_upstream": rc == 0 and upstream.split() == [head, "refs/heads/main"],
        "desktop_bridge": (probe.get("scheduled_tasks") or {}).get("Butler-Desktop-Bridge") in ("Running", "Ready"),
        "codex_config": config_ok,
        "disk_headroom": {"C:", "D:", "E:"}.issubset(disks) and all(gb > 100 for gb in disks.values()),
    }
    report = {
        "scope": "winbox",
        "generated_at": iso_now(),
        "overall_pass": all(checks.values()),
        "checks": checks,
        "probe": probe,
        "codex_config": config_detail,
        "upstream_main": upstream.split()[0] if rc == 0 and upstream.strip() else None,
    }
    write_report(status_out, report)
    return report


def verify_all(status_out: pathlib.Path = STATUS_OUT_DEFAULT) -> Dict[str, Any]:
    started = time.time()
    studio = _probe_studio()
    oldmbp = _probe_oldmbp()
    winbox = _probe_winbox()
    codex_ok, codex_details = _verify_codex_configs(CODEX_TARGETS)

    # Upstream orbitapp main commit (for freshness comparison)
    rc_up, up_out, _ = run_local(
        ["git", "ls-remote", GITHUB_NETBUTLER_URL, "refs/heads/main"],
        timeout=15,
    )
    upstream_head = up_out.split()[0].strip() if (rc_up == 0 and up_out.strip()) else ""

    # Metric 1: Power & Anti-Sleep across 3 machines
    w_no_sleep = _winbox_power_ok(winbox)
    m1_pass = bool(
        studio["sleep_zero"]
        and studio["pad_keepalive_loaded"]
        and oldmbp.get("reachable")
        and oldmbp.get("sleep_zero")
        and oldmbp.get("keepawake_online")
        and w_no_sleep
    )

    # Metric 2: Multica Daemon online across 3 machines
    m2_pass = bool(
        studio["multica_daemon_online"]
        and oldmbp.get("reachable")
        and oldmbp.get("multica_dev_host")
        and oldmbp.get("multica_team")
        and winbox.get("reachable")
        and len(winbox.get("multica_pids") or []) >= 1
    )

    # Metric 3: Unified UI entrypoint `computer.py` hash-consistent & executable across 3 machines
    comp_entries = [
        ("studio:home", studio["computer_py"]["home"]),
        ("studio:shared", studio["computer_py"]["shared"]),
        ("oldmbp:dev_host", (oldmbp.get("computer_py") or {}).get("dev_host") or {}),
        ("oldmbp:shared", (oldmbp.get("computer_py") or {}).get("shared") or {}),
        ("winbox:home", winbox.get("computer_py") or {}),
    ]
    comp_hashes = [e.get("sha256", "") for _, e in comp_entries]
    comp_execs = [bool(e.get("executable")) for _, e in comp_entries]
    m3_pass = bool(
        all(len(h) == 64 for h in comp_hashes)
        and len(set(comp_hashes)) == 1
        and all(comp_execs)
        and oldmbp.get("team_computer_py_exec") is True
    )

    # Metric 4: Local Git bare mirrors readable & up-to-date across 3 machines (+ team on OldMBP)
    s_head = studio["git_mirror"]["head"]
    o_head = oldmbp.get("git_mirror_head", "")
    ot_head = oldmbp.get("team_mirror_head", "")
    w_head = winbox.get("git_mirror_head", "")
    heads = [s_head, o_head, ot_head, w_head]
    m4_pass = bool(
        all(len(h) == 40 for h in heads)
        and len(set(heads)) == 1
        and (not upstream_head or s_head == upstream_head)
    )

    # Metric 5: Studio physical OPPO Pad mini Awake+Unlocked & nb-studio-macos-1/2 online
    pad = studio["oppo_pad"]
    ci = studio["ci_slots"]
    m5_pass = bool(
        pad.get("attached")
        and pad.get("awake")
        and pad.get("unlocked")
        and ci.get("slot1_online")
        and ci.get("slot2_online")
    )

    # Metric 6: OldMBP physical iPhone Duo connected (wired/tunnel) & team `claude --version` >= 2.1.337
    team_claude_ver = str(oldmbp.get("team_claude_version") or "")
    m6_pass = bool(
        oldmbp.get("reachable")
        and oldmbp.get("iphone_duo_connected")
        and _parse_semver(team_claude_ver) >= (2, 1, 337)
    )

    # Metric 7: WinBox `\Butler-Desktop-Bridge` & `\Claude-NQ-Watchdog` Ready/Running
    w_tasks = winbox.get("scheduled_tasks") or {}
    m7_pass = bool(
        winbox.get("reachable")
        and (winbox.get("virtual_display") or {}).get("ok") is True
        and w_tasks.get("Butler-Desktop-Bridge") in ("Ready", "Running")
        and w_tasks.get("Claude-NQ-Watchdog") in ("Ready", "Running")
    )

    # Metric 8: `.codex/config.toml` burn guard & 200k auto-compaction active
    m8_pass = codex_ok

    # Metric 9: Disk headroom > 100 GB across all working drives on 3 machines
    all_disks: Dict[str, float] = {}
    for mp, gb in (studio.get("disks_free_gb") or {}).items():
        all_disks[f"studio:{mp}"] = float(gb)
    for mp, gb in (oldmbp.get("disks_free_gb") or {}).items():
        all_disks[f"oldmbp:{mp}"] = float(gb)
    for mp, gb in (winbox.get("disks_free_gb") or {}).items():
        all_disks[f"winbox:{mp}"] = float(gb)
    m9_pass = bool(
        len(all_disks) >= 5
        and oldmbp.get("reachable")
        and winbox.get("reachable")
        and all(gb > 100.0 for gb in all_disks.values())
    )

    # Metric 10: `/usr/bin/python3 -m py_compile sync/agent_appliance.py` passes (macOS system Python 3.9)
    rc_py39, _, err_py39 = run_local(["/usr/bin/python3", "-m", "py_compile", str(SCRIPT_PATH)], timeout=10)
    _, ver_py39, _ = run_local(["/usr/bin/python3", "--version"], timeout=5)
    m10_pass = rc_py39 == 0

    checks = [
        {
            "id": 1,
            "key": "power_keepawake",
            "title": "电源与防休眠 (Power & Keepawake)",
            "pass": m1_pass,
            "evidence": {
                "studio": {
                    "sleep_zero": studio["sleep_zero"],
                    "android_pad_keepalive": studio["pad_keepalive_loaded"],
                },
                "oldmbp": {
                    "sleep_zero": oldmbp.get("sleep_zero"),
                    "keepawake_online": oldmbp.get("keepawake_online"),
                },
                "winbox": {
                    "ac_standby_hex": winbox.get("ac_standby_hex"),
                    "ac_hibernate_hex": winbox.get("ac_hibernate_hex"),
                    "ac_video_hex": winbox.get("ac_video_hex"),
                },
            },
        },
        {
            "id": 2,
            "key": "multica_daemon",
            "title": "Multica Daemon 三机在线",
            "pass": m2_pass,
            "evidence": {
                "studio": studio["multica_daemon_online"],
                "oldmbp_dev_host": oldmbp.get("multica_dev_host"),
                "oldmbp_team": oldmbp.get("multica_team"),
                "winbox_pids": winbox.get("multica_pids"),
            },
        },
        {
            "id": 3,
            "key": "computer_py_consistency",
            "title": "统一界面入口 computer.py 哈希一致且可执行",
            "pass": m3_pass,
            "evidence": {
                "sha256": comp_hashes[0] if comp_hashes else "",
                "all_hashes_match": len(set(comp_hashes)) == 1,
                "targets": {k: v for k, v in comp_entries},
                "oldmbp_team_shared_exec": oldmbp.get("team_computer_py_exec"),
            },
        },
        {
            "id": 4,
            "key": "git_bare_mirrors",
            "title": "三机本地 Git 裸仓镜像 orbitapp.git HEAD 可读且最新",
            "pass": m4_pass,
            "evidence": {
                "upstream_main": upstream_head,
                "studio": s_head,
                "oldmbp_dev_host": o_head,
                "oldmbp_team": ot_head,
                "winbox_nvme_d": w_head,
            },
        },
        {
            "id": 5,
            "key": "studio_devices_and_ci",
            "title": "Studio 真机 OPPO Pad mini Awake 未锁屏 + nb-studio-macos-1/2 在线",
            "pass": m5_pass,
            "evidence": {
                "oppo_pad": pad,
                "ci_slots": ci,
            },
        },
        {
            "id": 6,
            "key": "oldmbp_devices_and_workstation",
            "title": "OldMBP 真机 iPhone Duo devicectl 已连接 + team claude 2.1.337",
            "pass": m6_pass,
            "evidence": {
                "iphone_duo_connected": oldmbp.get("iphone_duo_connected"),
                "iphone_duo_detail": oldmbp.get("iphone_duo_detail"),
                "team_claude_version": team_claude_ver,
            },
        },
        {
            "id": 7,
            "key": "winbox_bridge_and_watchdog",
            "title": "WinBox \\Butler-Desktop-Bridge 与 \\Claude-NQ-Watchdog 守护就绪",
            "pass": m7_pass,
            "evidence": {**w_tasks, "virtual_display": winbox.get("virtual_display")},
        },
        {
            "id": 8,
            "key": "codex_config_guard",
            "title": "多机 .codex/config.toml 防隐式 xhigh 漏烧与 200k 自动压缩生效",
            "pass": m8_pass,
            "evidence": codex_details,
        },
        {
            "id": 9,
            "key": "disk_headroom",
            "title": "三机所有工作盘剩余空间 > 100 GB",
            "pass": m9_pass,
            "evidence": all_disks,
        },
        {
            "id": 10,
            "key": "py39_compat",
            "title": "Python 3.9 兼容性 (/usr/bin/python3 -m py_compile)",
            "pass": m10_pass,
            "evidence": {
                "python": ver_py39.strip(),
                "returncode": rc_py39,
                "stderr": err_py39.strip(),
            },
        },
    ]

    passed_count = sum(1 for c in checks if c["pass"])
    report = {
        "schema": "butler.agent_appliance_status.v1",
        "issue": "TON-2717",
        "generated_at": iso_now(),
        "duration_sec": round(time.time() - started, 2),
        "overall_pass": passed_count == len(checks),
        "passed_count": passed_count,
        "total_checks": len(checks),
        "checks": checks,
    }

    write_report(status_out, report)
    return report


def write_report(status_out: pathlib.Path, report: Dict[str, Any]) -> None:
    status_out.parent.mkdir(parents=True, exist_ok=True)
    tmp = status_out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(status_out)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Three-Machine Agent Appliance Provisioner & Doctor (TON-2717)")
    parser.add_argument("--provision", action="store_true", help="Align Codex configs, sync computer.py, refresh Git mirrors, and reap orphans")
    parser.add_argument("--repair-winbox", action="store_true", help="Restore WinBox AC timeouts, Apollo and the known virtual display, then read back their state")
    parser.add_argument("--reap", action="store_true", help="Safely reap >60m orphan headless browsers and >24h /tmp/butler-uia-* dirs")
    parser.add_argument("--verify", action="store_true", help="Verify the fleet from Studio or the local workstation from WinBox")
    parser.add_argument(
        "--output",
        default=str(STATUS_OUT_DEFAULT.with_name("winbox-status.json") if os.name == "nt" else STATUS_OUT_DEFAULT),
        help="Path to write JSON verification report",
    )
    args = parser.parse_args(argv)

    if not (args.provision or args.reap or args.verify or args.repair_winbox):
        parser.error("Specify at least one of --provision, --reap, --repair-winbox, or --verify")

    if os.name == "nt" and args.provision:
        parser.error("--provision runs on Studio; WinBox supports local --verify and --reap")

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("a+b") as lf:
        try:
            if os.name == "nt":
                import msvcrt
                lf.seek(0)
                msvcrt.locking(lf.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            print(json.dumps({"skipped": "another agent_appliance.py instance holds the lock"}))
            return 0

        summary: Dict[str, Any] = {"timestamp": iso_now()}
        exit_code = 0

        if args.provision:
            summary["provision"] = {
                "codex_configs": provision_codex_configs(),
                "computer_py": provision_computer_py(),
                "git_mirrors": provision_git_mirrors(),
                "reap": reap_all_orphans(),
            }
        elif args.reap:
            summary["reap"] = {"winbox": _reap_winbox()} if os.name == "nt" else reap_all_orphans()
            if not all(result.get("ok") for result in summary["reap"].values()):
                exit_code = 1

        if args.repair_winbox:
            summary["winbox_recovery"] = winbox_recovery(repair=True)
            if not summary["winbox_recovery"]["ok"]:
                exit_code = 1

        if args.verify:
            verify = verify_winbox if os.name == "nt" else verify_all
            verify_report = verify(pathlib.Path(args.output))
            summary["verify"] = verify_report
            if not verify_report["overall_pass"]:
                exit_code = 1

        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
