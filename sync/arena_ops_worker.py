#!/usr/bin/env python3
"""Mac Studio Resident Worker for Butler (Multi-Model Compare + High-Effort Continuation):
1. Reply-Anchored Multi-Model Compare across 11 models (including MiniMax M4 High on WinBox & GPT-6.2 Astra XHigh)
2. Parallel proposal generation + active session synthesis + verbatim archive
3. Strict High/XHigh Effort Lock + Zero-Loss Streaming Partial Preservation + Same-Effort Continuation
4. On-demand Cross-Machine File Resolver (`/api/files/resolve` -> `/api/vault/ingest`) for inline chat preview & download
5. Remote maintenance helpers (`refresh_digest`, `sync_tokens`, `check_logins`, `cutover_claude_studio`, `restart_relays`)
"""
from __future__ import annotations

import base64
import concurrent.futures
import json
import mimetypes
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid

HOME = pathlib.Path.home()
REPO_SYNC = pathlib.Path(__file__).resolve().parent
if str(REPO_SYNC) not in sys.path:
    sys.path.insert(0, str(REPO_SYNC))

from relay_common import (  # noqa: E402
    BUTLER_BASE,
    SECRET_FILE,
    _hmac_headers,
    fetch_signals,
    iso_now,
    log,
    redact,
)

TASKS_URL = f"{BUTLER_BASE}/api/relay/tasks"
ARENA_POST_URL = f"{BUTLER_BASE}/api/relay/arena"
OPS_POST_URL = f"{BUTLER_BASE}/api/relay/ops"
VAULT_INGEST_URL = f"{BUTLER_BASE}/api/vault/ingest"
FILE_ERR_URL = f"{BUTLER_BASE}/api/relay/file-error"

AGY_BIN = str(HOME / ".local/bin/agy")
CLAUDE_BIN = str(HOME / ".local/bin/claude")
CODEX_BIN = "/opt/homebrew/bin/codex"
MCODE_BIN = "/opt/homebrew/bin/mcode"
GROK_BIN = str(HOME / ".local/bin/grok")
GH_BIN = "/opt/homebrew/bin/gh"
CAPSULE_PATH = HOME / "shared-chats/memory/CAPSULE.md"
RESEARCH_CWD = str(HOME)

ARENA_MODELS = {
    "minimax-m4": {
        "vendor": "minimax",
        "cli": "mcode",
        "arg": "minimax/MiniMax-M4",
        "effort": "high",
        "label": "MiniMax M4 High",
    },
    "claude-opus-5-5": {
        "vendor": "anthropic",
        "cli": "claude",
        "arg": "claude-opus-5-5",
        "effort": "high",
        "label": "Claude Opus 5.5",
    },
    "claude-fable-5-2": {
        "vendor": "anthropic",
        "cli": "claude",
        "arg": "claude-fable-5-2",
        "effort": "high",
        "label": "Claude Fable 5.2",
    },
    "gpt-6.2-astra": {
        "vendor": "openai",
        "cli": "codex",
        "arg": "gpt-6.2-astra",
        "effort": "xhigh",
        "label": "GPT-6.2 Astra XHigh",
    },
    "gpt-6.2-sol": {
        "vendor": "openai",
        "cli": "codex",
        "arg": "gpt-6.2-sol",
        "effort": "xhigh",
        "label": "GPT-6.2 Sol XHigh",
    },
    "gemini-4-neon-xhigh": {
        "vendor": "google",
        "cli": "agy",
        "arg": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "label": "Gemini 4 Neon XHigh",
    },
    "gemini-4-carbon-high": {
        "vendor": "google",
        "cli": "agy",
        "arg": "gemini-4-carbon-high",
        "effort": "high",
        "label": "Gemini 4 Carbon High",
    },
    "claude-sonnet-5-5": {
        "vendor": "anthropic",
        "cli": "claude",
        "arg": "claude-sonnet-5-5",
        "effort": "high",
        "label": "Claude Sonnet 5.5",
    },
    "gpt-6.1-terra": {
        "vendor": "openai",
        "cli": "codex",
        "arg": "gpt-6.1-terra",
        "effort": "high",
        "label": "GPT-6.1 Terra",
    },
    "gemini-4-hydrogen-high": {
        "vendor": "google",
        "cli": "agy",
        "arg": "gemini-4-hydrogen-high",
        "effort": "high",
        "label": "Gemini 4 Hydrogen High",
    },
    "grok-4.7-build-fast": {
        "vendor": "xai",
        "cli": "grok",
        "arg": "grok-4.7-build-fast",
        "effort": "high",
        "label": "Grok 4.7 Fast",
    },
}

DIRECTOR_BY_TARGET = {
    "butler": ("gemini-4-neon-xhigh", "Butler · Neon 主控"),
    "carbon": ("gemini-4-carbon-high", "Carbon 主控"),
    "oldmbp-opus": ("claude-opus-5-5", "Opus 5.5 主控"),
    "fable": ("claude-fable-5-2", "Fable 5.2 主控"),
    "sol-62": ("gpt-6.2-sol", "Sol 6.2 主控"),
}

DENY_PATH_RE = re.compile(
    r"(?:^|[/\\])(?:\.ssh|\.gnupg|\.aws|\.env(?:\..+)?|\.netrc|\.npmrc|\.pypirc|id_rsa|id_ed25519|authorized_keys|known_hosts|"
    r".*(?:secret|token|password|credential|cookie|keychain|private[_-]?key).*)(?:$|[/\\])",
    re.I,
)
TEXT_EXTS = {
    ".md", ".txt", ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".html",
    ".json", ".yaml", ".yml", ".toml", ".sh", ".sql", ".rs", ".go", ".swift", ".kt", ".cs", ".csv", ".log",
}

_BUSY_RUNS: set[str] = set()
_BUSY_LOCK = threading.Lock()


def _base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")}
    env["PATH"] = f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    return env


def _post_json(url: str, payload: dict, timeout: int = 10) -> dict:
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs = {**_hmac_headers(body), "x-arena-worker": "v2"}
        req = urllib.request.Request(url, data=body, method="POST", headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
    except Exception as e:
        log("arena_ops post err:", url, e)
        return {}


def _fetch_pending_tasks() -> dict:
    try:
        hdrs = {**_hmac_headers(b""), "x-arena-worker": "v2"}
        req = urllib.request.Request(TASKS_URL, method="GET", headers=hdrs)
        with urllib.request.urlopen(req, timeout=6) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
    except Exception:
        return {}


def _is_safe_user_file_path(raw_path: str) -> bool:
    p = raw_path.strip()
    if not p or len(p) > 600 or "\x00" in p:
        return False
    if DENY_PATH_RE.search(p):
        return False
    low = p.lower().replace("\\", "/")
    if any(low.startswith(bad) for bad in ("/etc/", "/var/db/", "/private/etc/", "c:/windows/", "/system/")):
        return False
    return True


def _resolve_and_upload_file(req_obj: dict):
    req_id = str(req_obj.get("id") or "")
    raw_path = str(req_obj.get("path") or "").strip()
    if not req_id:
        return
    try:
        clean_p = re.sub(r"^file://(?:localhost)?", "", raw_path)
        clean_p = re.sub(r"#L\d+(?:-L?\d+)?$", "", clean_p)
        clean_p = urllib.request.url2pathname(clean_p) if "%" in clean_p else clean_p
        if clean_p.startswith("~/"):
            clean_p = str(HOME / clean_p[2:])

        if not _is_safe_user_file_path(clean_p):
            _post_json(FILE_ERR_URL, {"reqId": req_id, "error": "安全策略限制：不允许读取凭证、密钥或系统敏感路径"})
            return

        data_bytes: bytes | None = None
        fname = pathlib.Path(clean_p.replace("\\", "/")).name or "file"
        source_host = "studio"

        candidates = [pathlib.Path(clean_p)]
        if clean_p.startswith("/Users/dev_host/Desktop/OrbitCore/"):
            candidates.append(HOME / "OrbitCore" / clean_p[len("/Users/dev_host/Desktop/OrbitCore/") :])
        if "/shared-chats/" in clean_p:
            tail_sc = clean_p.split("/shared-chats/", 1)[1]
            candidates.append(HOME / "shared-chats" / tail_sc)

        for cand in candidates:
            if cand.is_file():
                sz = cand.stat().st_size
                if sz > 16 * 1024 * 1024:
                    _post_json(FILE_ERR_URL, {"reqId": req_id, "error": f"文件过大（{sz/1e6:.1f} MB > 16 MB 上限）"})
                    return
                data_bytes = cand.read_bytes()
                fname = cand.name
                source_host = "studio"
                break

        if data_bytes is None:
            peer_hosts: list[str] = []
            if clean_p.startswith("/Users/dev_laptop/"):
                peer_hosts = ["newmbp"]
            elif clean_p.startswith("/Users/dev_host/"):
                peer_hosts = ["oldmbp"]
            elif re.match(r"^[A-Za-z]:[/\\]", clean_p) or clean_p.startswith("/c/Users/"):
                win_p = clean_p
                if win_p.startswith("/c/"):
                    win_p = "C:\\" + win_p[3:].replace("/", "\\")
                else:
                    win_p = win_p.replace("/", "\\")
                clean_p = win_p
                peer_hosts = ["winbox", "tonii"]
            else:
                peer_hosts = ["oldmbp", "newmbp", "macmini"]

            for host in peer_hosts:
                try:
                    if host in ("winbox", "tonii"):
                        ps_cmd = (
                            f"$p = '{clean_p.replace(chr(39), chr(39)*2)}'; "
                            "if (Test-Path -LiteralPath $p -PathType Leaf) { "
                            "$fi = Get-Item -LiteralPath $p; "
                            "if ($fi.Length -le 16777216) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($fi.FullName)) } }"
                        )
                        r = subprocess.run(
                            ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", host, "powershell", "-NoProfile", "-Command", ps_cmd],
                            capture_output=True, text=True, timeout=12,
                        )
                        b64_str = (r.stdout or "").strip()
                        if r.returncode == 0 and b64_str:
                            data_bytes = base64.b64decode(b64_str)
                            source_host = host
                            break
                    else:
                        py_snip = (
                            "import pathlib,sys,base64;"
                            f"p=pathlib.Path({json.dumps(clean_p)}).expanduser();"
                            "sys.stdout.write(base64.b64encode(p.read_bytes()).decode()) if p.is_file() and p.stat().st_size<=16777216 else None"
                        )
                        r = subprocess.run(
                            ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", host, "python3", "-c", py_snip],
                            capture_output=True, text=True, timeout=12,
                        )
                        b64_str = (r.stdout or "").strip()
                        if r.returncode == 0 and b64_str:
                            data_bytes = base64.b64decode(b64_str)
                            source_host = host
                            break
                except Exception:
                    continue

        if data_bytes is None or not len(data_bytes):
            _post_json(FILE_ERR_URL, {"reqId": req_id, "error": f"未找到该文件或设备离线：{fname}"})
            return

        ext = pathlib.Path(fname).suffix.lower()
        if ext in TEXT_EXTS:
            try:
                txt_clean = redact(data_bytes.decode("utf-8", errors="replace"))
                data_bytes = txt_clean.encode("utf-8")
            except Exception:
                pass

        low_p = clean_p.lower()
        proj = "other"
        if any(k in low_p for k in ("orbitcore", "orbitapp", "softnet", "butler-panel/public/proto")):
            proj = "orbitapp"
        elif any(k in low_p for k in ("butler-panel", "brain-hub", "shared-chats")):
            proj = "butler-fleet"
        elif "market-desk" in low_p:
            proj = "market-desk"
        elif "coach" in low_p:
            proj = "learning-coach"
        elif any(k in low_p for k in ("writing-lab", "hist10473", "b231927")):
            proj = "writing-lab"

        mime_guess = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        meta = {
            "reqId": req_id,
            "name": fname,
            "sourcePath": clean_p,
            "mime": mime_guess,
            "kind": "deliverable",
            "project": proj,
            "sourceHost": source_host,
            "pinned": bool(re.search(r"FINAL|终稿|里程碑", fname, re.I)),
        }
        headers = _hmac_headers(data_bytes)
        headers["content-type"] = "application/octet-stream"
        headers["x-vault-meta"] = base64.b64encode(json.dumps(meta, ensure_ascii=False).encode("utf-8")).decode("ascii")
        req = urllib.request.Request(VAULT_INGEST_URL, data=data_bytes, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as e:
        _post_json(FILE_ERR_URL, {"reqId": req_id, "error": redact(str(e))[:200]})
    finally:
        with _BUSY_LOCK:
            _BUSY_RUNS.discard(req_id)


def _push_live_draft(run_id: str, model_id: str, full_draft: str, is_director: bool = False, status_text: str | None = None):
    safe_txt = redact(full_draft)[-36000:]
    if is_director:
        payload = {"runId": run_id, "directorUpdate": {"status": "running", "draftText": safe_txt}}
        if status_text:
            payload["directorUpdate"]["statusText"] = status_text
        _post_json(ARENA_POST_URL, payload)
    else:
        payload = {"runId": run_id, "modelId": model_id, "status": "running", "draftText": safe_txt}
        if status_text:
            payload["statusText"] = status_text
        _post_json(ARENA_POST_URL, payload)


def _stream_single_pass(
    run_id: str,
    model_id: str,
    prompt: str,
    prefix_text: str = "",
    pass_timeout: int = 300,
    allow_tools: bool = True,
    is_director: bool = False,
    spec_override: dict | None = None,
) -> tuple[str, bool, str]:
    """Run one high/xhigh model pass with live token streaming and hard wall-clock watchdog.
    Returns (pass_text, is_partial, error_str). NEVER discards streamed text on timeout and NEVER downgrades effort!
    """
    spec = spec_override or ARENA_MODELS[model_id]
    cli = spec["cli"]
    env = _base_env()
    cwd = RESEARCH_CWD if allow_tools else tempfile.gettempdir()

    proc: subprocess.Popen | None = None
    timed_out = threading.Event()
    grok_sid = ""

    def _kill_watchdog():
        timed_out.set()
        if proc is not None:
            try:
                proc.terminate()
                time.sleep(0.6)
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass

    draft = ""
    final_res = ""
    last_push = 0.0
    saw_agy_timeout = False

    try:
        if cli == "agy":
            cmd = [
                AGY_BIN,
                "--model",
                spec["arg"],
                "--dangerously-skip-permissions",
                "--disable-slash-commands",
                "--output-format",
                "stream-json",
                "--print-timeout",
                f"{max(60, pass_timeout - 8)}s",
                f"-p={prompt}",
            ]
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    s = ln.strip()
                    if "print_timeout" in s or "DEADLINE_EXCEEDED" in s:
                        saw_agy_timeout = True
                    if not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    tp = ev.get("type") or ev.get("event")
                    if tp == "step_update":
                        su = ev.get("step_update") or {}
                        if su.get("step_type") == "agent_response" and su.get("text_delta"):
                            draft += str(su["text_delta"])
                    elif tp == "text_delta" and ev.get("delta"):
                        draft += str(ev["delta"])
                    elif tp == "result":
                        res_obj = ev.get("result")
                        if isinstance(res_obj, dict):
                            if isinstance(res_obj.get("response"), str) and res_obj.get("response"):
                                final_res = str(res_obj["response"])
                            if res_obj.get("reason") == "print_timeout" or res_obj.get("status") == "DEADLINE_EXCEEDED":
                                saw_agy_timeout = True
                        elif isinstance(res_obj, str) and res_obj:
                            final_res = res_obj
                    elif ev.get("response") and isinstance(ev.get("response"), str):
                        final_res = str(ev["response"])
                    elif ev.get("content") and isinstance(ev.get("content"), str) and tp in ("assistant", "message"):
                        draft = str(ev["content"])
                    if ev.get("reason") == "print_timeout" or ev.get("status") == "DEADLINE_EXCEEDED":
                        saw_agy_timeout = True
                    now = time.time()
                    cur = final_res or draft
                    if cur and now - last_push >= 0.8:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + cur, is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            if "print_timeout" in stderr_txt or "DEADLINE_EXCEEDED" in stderr_txt:
                saw_agy_timeout = True
            out_txt = (final_res or draft).strip()
            is_part = bool(timed_out.is_set() or saw_agy_timeout)
            err = "" if (out_txt or is_part) else redact(stderr_txt.strip())[:260]
            return out_txt, is_part, err

        if cli == "claude":
            tools_arg = "Read,Grep,Glob,LS" if allow_tools else ""
            cmd = [
                CLAUDE_BIN,
                "-p",
                "--model",
                spec["arg"],
                "--effort",
                spec.get("effort", "high"),
                "--no-session-persistence",
                "--strict-mcp-config",
                "--output-format",
                "stream-json",
                "--include-partial-messages",
                "--verbose",
            ]
            if allow_tools:
                cmd += ["--allowedTools", tools_arg]
            else:
                cmd += ["--tools", ""]
            cmd += ["--", prompt]
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            claude_api_err = ""
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    s = ln.strip()
                    if not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    tp = ev.get("type")
                    if tp == "stream_event":
                        dt = ((ev.get("event") or {}).get("delta") or {})
                        if dt.get("type") == "text_delta" and dt.get("text"):
                            draft += str(dt["text"])
                    elif tp == "result":
                        if ev.get("is_error"):
                            claude_api_err = str(ev.get("result") or "Claude CLI 调用异常")
                        elif ev.get("result"):
                            final_res = str(ev["result"])
                    now = time.time()
                    cur = final_res or draft
                    if cur and now - last_push >= 0.8:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + cur, is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            out_txt = "" if (claude_api_err and not draft.strip()) else (final_res or draft).strip()
            raw_err = (claude_api_err or stderr_txt.strip() or f"Claude rc={proc.returncode}")
            if not out_txt and re.search(r"authenticate|oauth|not logged in|login|expired", raw_err, re.I):
                agy_fallback_arg = (
                    "claude-sonnet-5-5-high" if "sonnet" in spec["arg"] else "claude-opus-5-5-high"
                )
                log(f"[arena] {model_id} standalone Claude CLI OAuth expired; falling back to AGY {agy_fallback_arg}")
                fb_spec = {
                    "vendor": "anthropic",
                    "cli": "agy",
                    "arg": agy_fallback_arg,
                    "effort": "high",
                    "label": spec["label"],
                }
                return _stream_single_pass(
                    run_id, model_id, prompt, prefix_text=prefix_text,
                    pass_timeout=pass_timeout, allow_tools=allow_tools, is_director=is_director,
                    spec_override=fb_spec,
                )
            is_part = bool(timed_out.is_set() or (proc.returncode not in (0, None) and len(out_txt) >= 80 and not final_res))
            err = "" if out_txt else redact(raw_err)[:260]
            return out_txt, is_part, err

        if cli == "mcode" and os.path.exists(MCODE_BIN):
            effort = spec.get("effort", "high")
            cmd = [
                MCODE_BIN,
                "exec",
                "--cwd",
                cwd,
                "--model",
                spec["arg"],
                "--effort",
                effort,
                "--mode",
                "lightweight",
                "--no-ptc",
                "--permission",
                "off",
                "--output-format",
                "stream-json",
                "--input",
                "-",
            ]
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            assert proc.stdin is not None
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except Exception:
                pass
            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            completed_items: list[str] = []
            cur_delta = ""
            saw_exec_done = False
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    s = ln.strip()
                    if not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    tp = ev.get("type") or ""
                    if tp in ("item.started", "item.updated", "item.completed"):
                        it = ev.get("item") or {}
                        if it.get("type") == "agent_message":
                            if tp == "item.completed" and it.get("content"):
                                completed_items.append(str(it["content"]))
                                cur_delta = ""
                            elif it.get("contentDelta"):
                                cur_delta += str(it["contentDelta"])
                    elif tp == "exec.completed":
                        saw_exec_done = True
                        res_obj = ev.get("result") or {}
                        if isinstance(res_obj.get("output"), str) and res_obj.get("output"):
                            final_res = str(res_obj["output"])
                    elif tp == "turn.completed":
                        saw_exec_done = True
                    combined_now = final_res or "\n\n".join(completed_items + ([cur_delta] if cur_delta else [])).strip()
                    now = time.time()
                    if combined_now and now - last_push >= 0.8:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + combined_now, is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            out_txt = (final_res or "\n\n".join(completed_items + ([cur_delta] if cur_delta else []))).strip()
            is_part = bool(timed_out.is_set() or (len(out_txt) >= 80 and not saw_exec_done and proc.returncode not in (0, None)))
            err = "" if out_txt else redact(stderr_txt.strip() or f"MiniMax Code rc={proc.returncode}")[:260]
            return out_txt, is_part, err

        if cli in ("codebuddy_winbox", "mcode"):
            # Stream MiniMax M4 at --effort high directly from WinBox over UTF-8 PowerShell + stream-json!
            prompt_b64 = base64.b64encode(prompt.encode("utf-8")).decode("ascii")
            effort = spec.get("effort", "high")
            ps_script = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$pf = Join-Path $env:TEMP ("arena_m4_" + [guid]::NewGuid().ToString("N") + ".txt")
$mcp = Join-Path $env:TEMP "arena_empty_mcp.json"
[System.IO.File]::WriteAllText($mcp, '{{"mcpServers":{{}}}}', [System.Text.UTF8Encoding]::new($false))
[System.IO.File]::WriteAllBytes($pf, [Convert]::FromBase64String("{prompt_b64}"))
try {{
  $pt = [System.IO.File]::ReadAllText($pf, [System.Text.UTF8Encoding]::new($false))
  & codebuddy -p --model {spec['arg']} --effort {effort} --tools "" --strict-mcp-config --mcp-config $mcp --no-session-persistence --output-format stream-json --include-partial-messages -y $pt
}} finally {{
  Remove-Item $pf -ErrorAction SilentlyContinue
}}
"""
            enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            proc = subprocess.Popen(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "winbox", f"powershell -NoProfile -NonInteractive -EncodedCommand {enc}"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    s = ln.strip()
                    if not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    tp = ev.get("type")
                    if tp == "stream_event":
                        dt = ((ev.get("event") or {}).get("delta") or {})
                        if dt.get("type") == "text_delta" and dt.get("text"):
                            draft += str(dt["text"])
                    elif tp == "result" and ev.get("result"):
                        final_res = str(ev["result"])
                    now = time.time()
                    cur = final_res or draft
                    if cur and now - last_push >= 0.8:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + cur, is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            out_txt = (final_res or draft).strip()
            is_part = bool(timed_out.is_set() or (proc.returncode not in (0, None) and len(out_txt) >= 80 and not final_res))
            err = "" if out_txt else redact(stderr_txt.strip() or f"MiniMax WinBox rc={proc.returncode}")[:260]
            return out_txt, is_part, err

        if cli == "codex":
            effort = spec.get("effort", "high")
            cmd = [
                CODEX_BIN,
                "exec",
                "-C",
                cwd,
                "-m",
                spec["arg"],
                "-c",
                f'model_reasoning_effort="{effort}"',
                "--skip-git-repo-check",
                "--ephemeral",
                "-s",
                "read-only",
                "--json",
                "-",
            ]
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            assert proc.stdin is not None
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except Exception:
                pass

            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            completed_items: list[str] = []
            cur_delta = ""
            saw_turn_complete = False
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    s = ln.strip()
                    if not s.startswith("{"):
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    tp = ev.get("type") or ""
                    if tp == "turn.completed":
                        saw_turn_complete = True
                    elif tp in ("item.updated", "item.completed"):
                        it = ev.get("item") or {}
                        if it.get("type") == "agent_message" and it.get("text"):
                            if tp == "item.completed":
                                completed_items.append(str(it["text"]))
                                cur_delta = ""
                            else:
                                cur_delta = str(it["text"])
                    elif "delta" in tp and ev.get("delta"):
                        cur_delta += str(ev["delta"])
                    combined_now = "\n\n".join(completed_items + ([cur_delta] if cur_delta else [])).strip()
                    now = time.time()
                    if combined_now and now - last_push >= 0.8:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + combined_now, is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            out_txt = "\n\n".join(completed_items + ([cur_delta] if cur_delta else [])).strip()
            is_part = bool(timed_out.is_set() or (len(out_txt) >= 80 and not saw_turn_complete and proc.returncode not in (0, None)))
            err = "" if out_txt else redact(stderr_txt.strip() or f"Codex rc={proc.returncode}")[:260]
            return out_txt, is_part, err

        if cli == "grok":
            grok_sid = str(uuid.uuid4())
            cmd = [GROK_BIN, "-m", spec["arg"], "--cwd", cwd, "-s", grok_sid]
            if allow_tools:
                cmd += ["--tools", "Read,Grep,Glob,LS", "--always-approve"]
            else:
                cmd += ["--tools", ""]
            cmd += ["-p", prompt]
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
            timer = threading.Timer(pass_timeout, _kill_watchdog)
            timer.daemon = True
            timer.start()
            chunks: list[str] = []
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    chunks.append(ln)
                    now = time.time()
                    if now - last_push >= 0.9:
                        last_push = now
                        _push_live_draft(run_id, model_id, prefix_text + "".join(chunks), is_director=is_director)
            finally:
                timer.cancel()
            stderr_txt = ""
            try:
                if proc.stderr:
                    stderr_txt = proc.stderr.read() or ""
                proc.wait(timeout=5)
            except Exception:
                pass
            out_txt = "".join(chunks).strip()
            is_part = bool(timed_out.is_set())
            err = "" if out_txt else redact(stderr_txt.strip() or f"Grok rc={proc.returncode}")[:260]
            return out_txt, is_part, err

        return "", False, f"不支持的 CLI: {cli}"
    finally:
        if grok_sid:
            subprocess.run(
                [GROK_BIN, "sessions", "delete", grok_sid],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=8, env=env, check=False,
            )


MAX_ARENA_PASSES = 3  # Physical 3-round circuit breaker to prevent runaway subscription burn
_MODEL_BRAND_TOKEN = (
    r"(?:Claude(?:\s+(?:Opus|Sonnet|Fable|Code))?(?:\s+\d[\w.-]*)?|Opus(?:\s+\d[\w.-]*)?|Fable(?:\s+\d[\w.-]*)?|"
    r"Anthropic|OpenAI(?:\s+Codex)?|GPT-\d[\w.-]*(?:\s+(?:Sol|Astra|Terra))?|Sol\s*6\.2|Astra|Terra|"
    r"Gemini(?:\s+\d[\w.-]*)?(?:\s+(?:Neon|Carbon|Hydrogen))?|Antigravity(?:\s+Neon)?|Neon|Carbon|Hydrogen|"
    r"MiniMax(?:\s+M\d)?|mcode|Grok(?:\s+\d[\w.-]*)?|xAI)"
)
# Strip ONLY author self-identification ("我是 Claude Opus", "作为 GPT-6.2 Sol", "**[Gemini]**:")
# so technical architecture words ("修复 Claude CLI 登录或 Codex config.toml") stay 100% intact!
_SELF_ATTRIBUTION_PATTERNS = (
    re.compile(
        rf"(?i)(?:我是|作为|本模型(?:是|为)?|笔者(?:作为)?|站在)\s*(?:{_MODEL_BRAND_TOKEN}(?:\s*[/、与和]\s*{_MODEL_BRAND_TOKEN})*)\s*(?:视角|角度|模型|主控|选手)?",
    ),
    re.compile(
        rf"(?i)\b(?:I\s+am|As(?:\s+an?)?|Speaking\s+as|From\s+the\s+perspective\s+of)\s+{_MODEL_BRAND_TOKEN}\b",
    ),
    re.compile(
        rf"(?im)^[*#\s]*[【\[]?\s*(?:选手|模型|方案来源)?\s*[:：]?\s*{_MODEL_BRAND_TOKEN}\s*[】\]]?[*]*\s*[:：]\s*",
    ),
)


def strip_author_self_attribution(text: str) -> str:
    """Remove speaker/model self-identification without erasing technical vendor dependency terms."""
    out = text or ""
    out = _SELF_ATTRIBUTION_PATTERNS[0].sub("本方案", out)
    out = _SELF_ATTRIBUTION_PATTERNS[1].sub("This proposal", out)
    out = _SELF_ATTRIBUTION_PATTERNS[2].sub("", out)
    return out


def build_anonymized_council_packet(
    run_id: str,
    reviewer_id: str,
    stage1_outputs: dict[str, str],
    base_prompt: str,
) -> tuple[str, dict[str, str]]:
    """Build an anonymized, position-shuffled peer cross-critique prompt (absorbed from Karpathy llm-council).

    - Strips ONLY author self-attribution (preserving technical terms like `Claude CLI` / `Codex config.toml`).
    - Deterministically shuffles candidate order per `(run_id, reviewer_id)` to eliminate position bias.
    - Returns `(critique_prompt, {"候选方案 A": model_id, ...})`.
    """
    valid_ids = sorted(m for m, txt in (stage1_outputs or {}).items() if txt and txt.strip())
    rng = random.Random(f"council:{run_id}:{reviewer_id}")
    rng.shuffle(valid_ids)

    label_to_model: dict[str, str] = {}
    sections: list[str] = []
    for idx, m_id in enumerate(valid_ids):
        letter = chr(ord("A") + idx)
        tag = f"候选方案 {letter}"
        label_to_model[tag] = m_id
        sanitized_body = strip_author_self_attribution(stage1_outputs[m_id].strip())[:6500]
        sections.append(f"### 【{tag}】\n{sanitized_body}")

    critique_prompt = (
        f"{base_prompt}\n\n---\n\n"
        "【第二阶段：匿名交叉评审（已隐去作者身份自称并随机打乱顺序，保留全部真实技术依赖词）】\n"
        "以下是各模型的第一轮独立方案：\n\n"
        + "\n\n---\n\n".join(sections)
        + "\n\n---\n\n"
        "请做独立异厂审查，直接指出问题（不客套、不空泛打分）：\n"
        "1. **逐份方案硬伤与重复逻辑检查**：指出每份 `候选方案 X` 的明显缺陷，以及哪处和现有模块功能重叠（能直接复用哪个既有入口、删掉哪些多余设计）；\n"
        "2. **拒绝自评并保留有效异议**：**不要把方案里的自评或单测自述当成独立 QA 通过**；如果某份少数派方案给出了可验证的证据或抓住了别人漏掉的安全/兼容问题，单独列出来保留；\n"
        "3. **边界反例与回退条件**：给出能让当前最优方案出错的最短反例，以及 `候选方案 X > 候选方案 Y ...` 的取舍结论。"
    )
    return critique_prompt, label_to_model


def decode_council_critique(critique_text: str, label_to_model: dict[str, str]) -> str:
    """Annotate `候选方案 X` back to real model labels so the Director synthesis sees true attribution."""
    out = critique_text or ""
    for tag, m_id in sorted(label_to_model.items(), key=lambda kv: len(kv[0]), reverse=True):
        lbl = ARENA_MODELS.get(m_id, {}).get("label", m_id)
        out = out.replace(tag, f"{tag}（实为 {lbl}）")
    return out


def _build_continuation_prompt(original_prompt: str, partial_text: str) -> str:
    tail_anchor = partial_text.strip()[-100:]
    return (
        f"{original_prompt}\n\n"
        "---\n\n"
        "【同档位断点续写指令（严禁降低推理深度、严禁重写前文）】\n"
        "以下是你刚刚在 High 高推理档位下已经写出的前半部分内容（因单轮时长上限在末尾截断）：\n\n"
        f"{partial_text[-14000:]}\n\n"
        "---\n\n"
        f"请严格保持完全一致的深度、结构与文风，**紧接上面最后一句「{tail_anchor}」正后方无缝往下续写剩余未完成的部分**。"
        "绝对不要重复已经写过的段落，也不要输出任何寒暄或解释，直接输出续写正文："
    )


def _run_single_arena_model(
    run_id: str,
    model_id: str,
    full_prompt: str,
    role_note: str = "",
    existing_prefix: str = "",
    allow_tools: bool = True,
    pass_timeout: int = 300,
    auto_continue_passes: int = 1,
    start_passes: int = 0,
) -> str:
    spec = ARENA_MODELS.get(model_id)
    if not spec:
        _post_json(ARENA_POST_URL, {"runId": run_id, "modelId": model_id, "status": "error", "error": f"未知模型: {model_id}"})
        return ""

    if existing_prefix.strip() and start_passes >= MAX_ARENA_PASSES:
        clean_cap = redact(existing_prefix.strip())
        _post_json(
            ARENA_POST_URL,
            {
                "runId": run_id,
                "modelId": model_id,
                "status": "partial",
                "statusText": f"🛡 已达 {MAX_ARENA_PASSES} 轮封顶熔断（保护额度，已存 {len(clean_cap)} 字）",
                "draftText": clean_cap[-36000:],
                "finalText": clean_cap[-36000:],
                "passCount": start_passes,
                "canContinue": False,
            },
        )
        return clean_cap

    t0 = time.time()
    effort_tag = spec.get("effort", "high").upper()
    _post_json(
        ARENA_POST_URL,
        {
            "runId": run_id,
            "modelId": model_id,
            "status": "running",
            "statusText": role_note or f"{effort_tag} 档深度推演中…",
            "draftText": redact(existing_prefix)[-36000:] if existing_prefix else "",
            "error": "",
            "passCount": start_passes,
            "canContinue": False,
        },
    )

    combined = existing_prefix
    passes_used = start_passes
    try:
        cur_prompt = _build_continuation_prompt(full_prompt, combined) if combined.strip() else full_prompt
        passes_used += 1
        seg, is_part, err = _stream_single_pass(
            run_id, model_id, cur_prompt, prefix_text=combined, pass_timeout=pass_timeout, allow_tools=allow_tools
        )
        if seg:
            combined = (combined + ("\n" if combined and not combined.endswith("\n") else "") + seg).strip()

        # Seamless same-effort auto-continuation capped strictly by MAX_ARENA_PASSES!
        passes_left = min(auto_continue_passes, max(0, MAX_ARENA_PASSES - passes_used))
        while is_part and passes_left > 0 and len(combined.strip()) >= 80:
            passes_left -= 1
            passes_used += 1
            _push_live_draft(
                run_id,
                model_id,
                combined,
                status_text=f"{effort_tag} 输出较长（第 {passes_used}/{MAX_ARENA_PASSES} 轮，已存 {len(combined)} 字），无缝续写中…",
            )
            cont_p = _build_continuation_prompt(full_prompt, combined)
            seg2, is_part2, _ = _stream_single_pass(
                run_id, model_id, cont_p, prefix_text=combined + "\n", pass_timeout=pass_timeout, allow_tools=False
            )
            if seg2:
                combined = (combined + "\n" + seg2).strip()
            is_part = is_part2

        ms = int((time.time() - t0) * 1000)
        clean_final = redact(combined.strip())

        if not clean_final:
            _post_json(
                ARENA_POST_URL,
                {
                    "runId": run_id,
                    "modelId": model_id,
                    "status": "error",
                    "error": err or "模型未返回有效内容",
                    "elapsedMs": ms,
                    "passCount": passes_used,
                    "canContinue": False,
                },
            )
            return ""

        if is_part:
            hit_cap = passes_used >= MAX_ARENA_PASSES
            _post_json(
                ARENA_POST_URL,
                {
                    "runId": run_id,
                    "modelId": model_id,
                    "status": "partial",
                    "statusText": (
                        f"🛡 已达 {MAX_ARENA_PASSES} 轮封顶熔断（保留 {len(clean_final)} 字）"
                        if hit_cap
                        else f"⏸ {effort_tag} 未完待续（第 {passes_used}/{MAX_ARENA_PASSES} 轮，已存 {len(clean_final)} 字）"
                    ),
                    "draftText": clean_final[-36000:],
                    "finalText": clean_final[-36000:],
                    "elapsedMs": ms,
                    "passCount": passes_used,
                    "canContinue": not hit_cap,
                },
            )
            return clean_final

        _post_json(
            ARENA_POST_URL,
            {
                "runId": run_id,
                "modelId": model_id,
                "status": "done",
                "statusText": f"✓ {effort_tag} 完成",
                "finalText": clean_final[-36000:],
                "error": "",
                "elapsedMs": ms,
                "passCount": passes_used,
                "canContinue": False,
            },
        )
        return clean_final
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        clean_so_far = redact(combined.strip())
        if len(clean_so_far) >= 80:
            # Even on unexpected exception, NEVER lose already streamed High output!
            _post_json(
                ARENA_POST_URL,
                {
                    "runId": run_id,
                    "modelId": model_id,
                    "status": "partial",
                    "statusText": f"⏸ 中断但已保留 {len(clean_so_far)} 字",
                    "draftText": clean_so_far[-36000:],
                    "finalText": clean_so_far[-36000:],
                    "error": redact(str(e))[:200],
                    "elapsedMs": ms,
                    "canContinue": True,
                },
            )
            return clean_so_far
        _post_json(
            ARENA_POST_URL,
            {
                "runId": run_id,
                "modelId": model_id,
                "status": "error",
                "error": redact(str(e))[:300],
                "elapsedMs": ms,
                "canContinue": False,
            },
        )
        return ""


def _build_arena_prompt(run_obj: dict) -> tuple[str, bool]:
    """Build the exact unified prompt shared across all participating models.
    Returns (base_prompt, allow_tools).
    """
    user_insight = str(run_obj.get("prompt") or "").strip()
    anchor_text = str(run_obj.get("anchorText") or "").strip()
    anchor_who = str(run_obj.get("anchorWho") or "AI").strip()
    ctx_turns = run_obj.get("contextTurns") or []
    mode = str(run_obj.get("mode") or "diverge")
    variants = max(1, min(4, int(run_obj.get("variants") or (3 if mode == "diverge" else 1))))
    inc_cap = bool(run_obj.get("includeCapsule", True))

    # Pure multi-version brainstorm runs much faster and cleaner without unnecessary filesystem wandering unless asked
    wants_repo_lookup = bool(re.search(r"代码|文件|源码|仓库|日志|查一下|核实|shared-chats|PR|提交|commit|diff|路径", user_insight + " " + anchor_text[:300]))
    allow_tools = False if (mode == "diverge" and variants >= 2 and not wants_repo_lookup) else True

    blocks: list[str] = []
    if allow_tools:
        blocks.append(
            "【运行环境与只读查阅授权】\n"
            "你正运行在负责人的 Mac Studio 中枢上，拥有本机代码仓库（`~/OrbitCore`、`~/dev/butler-panel`、`/Volumes/Work`）"
            "以及全主控共享记忆总线（`~/shared-chats/DIGEST.md`、`~/shared-chats/memory/`、`~/shared-chats/chats/*.md`）的**只读查阅权限**。\n"
            "仅在确需核实源码细节或跨主控事实时使用只读工具精准查证；若上下文已充足请直接深思作答，**严禁修改任何文件**。"
        )
    else:
        blocks.append(
            "【独立同题盲测说明】\n"
            "本次为多模型同题独立头脑风暴，所有受邀模型拿到完全一字不差的同一份背景与命题。请直接输出你的高质量原创思考与方案，无需调用外部命令行工具。"
        )

    if inc_cap and CAPSULE_PATH.exists():
        try:
            cap_txt = CAPSULE_PATH.read_text(encoding="utf-8", errors="ignore")[:3600]
            blocks.append(f"【全局背景：近期上下文摘要】\n{cap_txt}")
        except Exception:
            pass

    if isinstance(ctx_turns, list) and ctx_turns:
        ctx_lines = []
        for t in ctx_turns[-8:]:
            role_lbl = "负责人" if t.get("from") == "me" else (t.get("who") or "助手")
            ctx_lines.append(f"**{role_lbl}**：{str(t.get('text') or '')[:1400]}")
        blocks.append("【本轮对话前序上下文】\n" + "\n\n".join(ctx_lines))

    if anchor_text:
        blocks.append(f"【本次对比引用的 {anchor_who} 原回复】\n{anchor_text[:6000]}")

    if user_insight:
        blocks.append(f"【负责人的命题、见解与约束要求】\n{user_insight}")

    if mode == "diverge" and variants >= 2:
        if variants == 3:
            blocks.append(
                "【输出格式：请独立给出 3 个取向不同的方案（直接写干货，少空话）】\n"
                "按以下 3 个梯度分别写清具体做法：\n"
                "- **方案 V1｜稳妥改动**：改动最小、贴合现有代码结构、马上能上线的做法。\n"
                "- **方案 V2｜结构重理**：跳出局部补丁，把数据流或交互结构顺手理顺的做法。\n"
                "- **方案 V3｜彻底重设计**：不受历史包袱限制的长期做法（同时说明怎么兜底可用性）。\n\n"
                "每个方案写明：① **核心思路**；② **关键实现或交互细节**；③ **优缺点、风险与落地步骤**。"
            )
        else:
            blocks.append(
                f"【交付格式：请独立输出 {variants} 个定位截然不同、互补对照的高水准方案】\n"
                "每个方案均需包含：① 方案名与一句话核心主张；② 具体结构/交互/实现细节；③ 优劣势与落地代价。"
            )
    elif not user_insight:
        blocks.append("【任务要求】\n请针对上述锚定回复进行独立深度复核、挑出盲区并给出你认为更优的架构或设计定论（结论先行、言之有物）。")
    else:
        blocks.append("【交付要求】\n请直接针对负责人的关注点给出你最硬核、最鲜明的独立方案与判断（结论先行、逻辑锋利、去 AI 套话）。")

    return "\n\n---\n\n".join(blocks), allow_tools


def _run_director_synthesis(run_obj: dict, outputs_by_model: dict[str, str]):
    """Have the active channel's Host Director personally converge all models' outputs into
    fusion recommendations + a structured comparison matrix!
    """
    run_id = str(run_obj.get("id") or "")
    target_key = str(run_obj.get("targetKey") or "butler")
    default_dir_id, default_dir_lbl = DIRECTOR_BY_TARGET.get(target_key, ("gemini-4-neon-xhigh", "Butler 主控"))
    dir_cfg = run_obj.get("director") or {}
    dir_model_id = str(dir_cfg.get("modelId") or default_dir_id)
    if dir_model_id not in ARENA_MODELS:
        dir_model_id = default_dir_id
    dir_label = str(dir_cfg.get("label") or default_dir_lbl)

    valid_items = [(m_id, txt.strip()) for m_id, txt in outputs_by_model.items() if txt and len(txt.strip()) >= 20]
    if not valid_items:
        _post_json(
            ARENA_POST_URL,
            {"runId": run_id, "directorUpdate": {"status": "error", "error": "暂无可收敛的有效模型输出"}},
        )
        return

    mode = str(run_obj.get("mode") or "diverge")
    variants = max(1, min(4, int(run_obj.get("variants") or (3 if mode == "diverge" else 1))))
    user_insight = str(run_obj.get("prompt") or "").strip()
    anchor_text = str(run_obj.get("anchorText") or "").strip()

    t0 = time.time()
    _post_json(
        ARENA_POST_URL,
        {
            "runId": run_id,
            "directorUpdate": {
                "modelId": dir_model_id,
                "label": dir_label,
                "status": "running",
                "statusText": f"{dir_label} 正在汇总 {len(valid_items)} 个模型的方案…",
                "draftText": "",
            },
        },
    )

    submissions_txt = []
    for m_id, txt in valid_items:
        m_lbl = ARENA_MODELS.get(m_id, {}).get("label", m_id)
        submissions_txt.append(f"### 【选手：{m_lbl}（`{m_id}`）】\n{txt[:9000]}")

    if mode == "diverge" and variants >= 2:
        matrix_rule = (
            "## 二、方案横向对比表\n"
            "输出一张 Markdown 表格，列为：`| 模型 | V1 稳妥改动 | V2 结构重理 | V3 彻底重设计 | 主要亮点与短板 |`（若为 2 份方案则对应调整列），简明对比各自做法。"
        )
    else:
        matrix_rule = (
            "## 二、各模型方案对比表\n"
            "输出一张 Markdown 表格，列为：`| 模型 | 核心做法 | 最有价值的细节 | 潜在问题或代价 | 推荐度 |`。"
        )

    synth_prompt = (
        f"你是当前对话频道的 **{dir_label}**。刚刚针对同一个问题收集了 {len(valid_items)} 个模型的独立回答。\n"
        "请把各家真正有用的做法合在一起，给出一份清楚、好落地的**汇总建议**（直接说结论和具体改动，不要写套话或造新词）：\n\n"
        f"【引用的原消息】\n{anchor_text[:2500] or '（无）'}\n\n"
        f"【当前要解决的问题】\n{user_insight or '多模型方案对比与汇总'}\n\n"
        "---\n\n"
        + "\n\n---\n\n".join(submissions_txt)
        + "\n\n---\n\n"
        "请按以下三节输出中文 Markdown：\n\n"
        "## 一、推荐落地方案\n"
        "整理出 **1～2 套最值得采用的具体方案**，写清：\n"
        "- **核心做法**\n"
        "- **采纳了哪些要点与有效反例**（写明吸收了哪个模型的哪条具体设计、保留了哪条边界反例，不把模型自评当独立验收）\n"
        "- **具体改哪些模块、复用哪个现有入口、能顺手删掉什么重复代码**（不另起平行系统）\n"
        "- **怎么验证有效、什么情况下回退**（写清实测衡量方式、最短边界反例和回滚条件）\n\n"
        f"{matrix_rule}\n\n"
        "## 三、主要分歧与取舍建议\n"
        "用 2～3 条短句把各家真正的分歧讲清楚，区分『已确认的事实』和『待验证的假设』，给出直接建议。"
    )

    seg, is_part, err = _stream_single_pass(
        run_id, dir_model_id, synth_prompt, prefix_text="", pass_timeout=260, allow_tools=False, is_director=True
    )
    if is_part and len(seg.strip()) >= 80:
        cont_p = _build_continuation_prompt(synth_prompt, seg)
        seg2, _, _ = _stream_single_pass(
            run_id, dir_model_id, cont_p, prefix_text=seg + "\n", pass_timeout=200, allow_tools=False, is_director=True
        )
        if seg2:
            seg = (seg + "\n" + seg2).strip()

    ms = int((time.time() - t0) * 1000)
    clean_dir = redact(seg.strip())
    if clean_dir:
        _post_json(
            ARENA_POST_URL,
            {
                "runId": run_id,
                "directorUpdate": {
                    "modelId": dir_model_id,
                    "label": dir_label,
                    "status": "done",
                    "statusText": f"✓ {dir_label} 已完成收敛矩阵",
                    "finalText": clean_dir[-36000:],
                    "error": "",
                    "elapsedMs": ms,
                },
            },
        )
    else:
        _post_json(
            ARENA_POST_URL,
            {
                "runId": run_id,
                "directorUpdate": {
                    "modelId": dir_model_id,
                    "label": dir_label,
                    "status": "error",
                    "error": err or "主控收敛未返回内容",
                    "elapsedMs": ms,
                },
            },
        )


def _execute_arena_run(run_obj: dict):
    run_id = str(run_obj.get("id") or "")
    models = [m for m in (run_obj.get("models") or []) if m in ARENA_MODELS][:8]
    user_insight = str(run_obj.get("prompt") or "").strip()
    anchor_text = str(run_obj.get("anchorText") or "").strip()
    mode = str(run_obj.get("mode") or "diverge")
    synthesize = bool(run_obj.get("synthesize", True))

    if not run_id or not models or (not user_insight and not anchor_text):
        return

    base_prompt, allow_tools = _build_arena_prompt(run_obj)
    _post_json(ARENA_POST_URL, {"runId": run_id, "exactPrompt": redact(base_prompt)[-24000:]})

    log(f"[arena] start {run_id} mode={mode} models={models} synth={synthesize} tools={allow_tools}")
    outputs_by_model: dict[str, str] = {}
    try:
        if mode == "redteam" and len(models) >= 2:
            lead = models[0]
            reviewers = models[1:]
            for rv in reviewers:
                _post_json(
                    ARENA_POST_URL,
                    {"runId": run_id, "modelId": rv, "status": "queued", "statusText": f"等待 {ARENA_MODELS[lead]['label']} 出方案后异厂挑刺…"},
                )
            lead_ans = _run_single_arena_model(run_id, lead, base_prompt, "主笔高档位推演中…", allow_tools=allow_tools)
            outputs_by_model[lead] = lead_ans
            rt_prompt = (
                f"{base_prompt}\n\n---\n\n"
                f"【第 1 顺位模型（{ARENA_MODELS[lead]['label']}）刚刚给出的答复】\n{lead_ans[:12000]}\n\n---\n\n"
                "请你作为**异厂独立红队审查官**，直接挑出上述原回复与第 1 顺位方案中的漏洞、盲区、审美平庸处或工程隐患，并给出你的改进定论："
            )
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(reviewers))) as pool:
                fut_map = {
                    pool.submit(_run_single_arena_model, run_id, rv, rt_prompt, "异厂独立挑刺中…", "", allow_tools): rv
                    for rv in reviewers
                }
                for fut in concurrent.futures.as_completed(fut_map):
                    rv = fut_map[fut]
                    try:
                        outputs_by_model[rv] = fut.result() or ""
                    except Exception:
                        outputs_by_model[rv] = ""
        elif mode == "council" and len(models) >= 2:
            # Stage 1: Blind independent proposals in parallel (capped at <=2 passes so Stage 2 fits inside MAX_ARENA_PASSES=3)
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(models))) as pool:
                fut_map = {
                    pool.submit(
                        _run_single_arena_model,
                        run_id, m, base_prompt, "阶段 1/2：盲评独立初案推演中…", "", allow_tools, 260, 1, 0
                    ): m
                    for m in models
                }
                stage1_map: dict[str, str] = {}
                for fut in concurrent.futures.as_completed(fut_map):
                    m = fut_map[fut]
                    try:
                        stage1_map[m] = fut.result() or ""
                    except Exception:
                        stage1_map[m] = ""

            valid_stage1 = {m: txt for m, txt in stage1_map.items() if len(txt.strip()) >= 40}
            if len(valid_stage1) >= 2:
                def _run_stage2_member(rv_id: str) -> tuple[str, str]:
                    s1_txt = stage1_map.get(rv_id, "").strip()
                    c_prompt, lbl_map = build_anonymized_council_packet(run_id, rv_id, valid_stage1, base_prompt)
                    _push_live_draft(
                        run_id, rv_id, f"## 一、独立方案\n\n{s1_txt}\n\n---\n\n## 二、匿名交叉评审\n\n*(正在评审其他匿名候选方案…)*",
                        status_text="阶段 2/2：匿名互评中…",
                    )
                    seg2, _, _ = _stream_single_pass(
                        run_id, rv_id, c_prompt,
                        prefix_text=f"## 一、独立方案\n\n{s1_txt}\n\n---\n\n## 二、匿名交叉评审\n\n",
                        pass_timeout=240, allow_tools=False,
                    )
                    clean_s2 = redact((seg2 or "").strip())
                    ui_combined = (
                        f"## 一、独立方案\n\n{s1_txt}\n\n---\n\n## 二、匿名交叉评审（隐去模型名乱序互评）\n\n{clean_s2}"
                        if clean_s2 else s1_txt
                    )
                    dir_combined = (
                        f"## 一、独立方案\n\n{s1_txt}\n\n---\n\n## 二、匿名交叉评审（已还原对应模型）\n\n{decode_council_critique(clean_s2, lbl_map)}"
                        if clean_s2 else s1_txt
                    )
                    _post_json(
                        ARENA_POST_URL,
                        {
                            "runId": run_id,
                            "modelId": rv_id,
                            "status": "done",
                            "statusText": "✓ 匿名互评完成",
                            "finalText": redact(ui_combined)[-36000:],
                            "passCount": MAX_ARENA_PASSES,
                            "canContinue": False,
                        },
                    )
                    return ui_combined, dir_combined

                with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(valid_stage1))) as pool:
                    fut2 = {pool.submit(_run_stage2_member, m): m for m in valid_stage1}
                    for fut in concurrent.futures.as_completed(fut2):
                        m = fut2[fut]
                        try:
                            _, dir_txt = fut.result()
                            outputs_by_model[m] = dir_txt
                        except Exception:
                            outputs_by_model[m] = stage1_map.get(m, "")
                for m in models:
                    if m not in outputs_by_model:
                        outputs_by_model[m] = stage1_map.get(m, "")
            else:
                outputs_by_model.update(stage1_map)
        else:
            role_lbl = "同题独立发散中…" if mode == "diverge" else "独立深思交锋中…"
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(models))) as pool:
                fut_map = {
                    pool.submit(_run_single_arena_model, run_id, m, base_prompt, role_lbl, "", allow_tools): m
                    for m in models
                }
                for fut in concurrent.futures.as_completed(fut_map):
                    m = fut_map[fut]
                    try:
                        outputs_by_model[m] = fut.result() or ""
                    except Exception:
                        outputs_by_model[m] = ""

        if synthesize and len(models) >= 2:
            _run_director_synthesis(run_obj, outputs_by_model)
    finally:
        _post_json(ARENA_POST_URL, {"runId": run_id, "runFinished": True})
        with _BUSY_LOCK:
            _BUSY_RUNS.discard(run_id)
        log(f"[arena] finished {run_id}")


def _execute_arena_continue(cont_obj: dict):
    """Resume a partial High/XHigh model output from its exact cutoff WITHOUT downgrading effort,
    or re-run Director Synthesis on demand.
    """
    job_id = str(cont_obj.get("id") or "")
    act = str(cont_obj.get("action") or "continue")
    run_obj = cont_obj.get("run") or {}
    run_id = str(run_obj.get("id") or "")
    model_id = str(cont_obj.get("modelId") or "")
    re_synth = bool(cont_obj.get("reSynthesize", True))

    try:
        if not run_id:
            return
        if act == "resynthesize":
            existing_map: dict[str, str] = {}
            for m_id, slot in (run_obj.get("results") or {}).items():
                txt = str((slot or {}).get("finalText") or (slot or {}).get("draftText") or "").strip()
                if txt:
                    existing_map[m_id] = txt
            _run_director_synthesis(run_obj, existing_map)
            return

        if model_id not in ARENA_MODELS:
            return
        slot = (run_obj.get("results") or {}).get(model_id) or {}
        existing_txt = str(slot.get("finalText") or slot.get("draftText") or "").strip()
        built_prompt, orig_allow_tools = _build_arena_prompt(run_obj)
        base_prompt = str(run_obj.get("exactPrompt") or "").strip() or built_prompt
        is_fresh_retry = not existing_txt
        prev_passes = 0 if is_fresh_retry else int(slot.get("passCount") or 1)
        rem_auto = max(0, MAX_ARENA_PASSES - prev_passes - 1)

        new_full = _run_single_arena_model(
            run_id,
            model_id,
            base_prompt,
            role_note="保持原高档位重新推演中…" if is_fresh_retry else f"保持原 High 档位断点续写中（第 {min(MAX_ARENA_PASSES, prev_passes + 1)}/{MAX_ARENA_PASSES} 轮）…",
            existing_prefix=existing_txt,
            allow_tools=orig_allow_tools if is_fresh_retry else False,
            pass_timeout=300,
            auto_continue_passes=min(1, rem_auto),
            start_passes=prev_passes,
        )

        if re_synth and bool((run_obj.get("director") or {}).get("enabled", True)):
            existing_map = {}
            for m_id, s_obj in (run_obj.get("results") or {}).items():
                if m_id == model_id and new_full:
                    existing_map[m_id] = new_full
                else:
                    t_s = str((s_obj or {}).get("finalText") or (s_obj or {}).get("draftText") or "").strip()
                    if t_s:
                        existing_map[m_id] = t_s
            if len(existing_map) >= 2:
                _run_director_synthesis(run_obj, existing_map)
    finally:
        with _BUSY_LOCK:
            _BUSY_RUNS.discard(job_id)


def _execute_recommend_job(rec_obj: dict):
    rec_id = str(rec_obj.get("id") or "")
    user_q = str(rec_obj.get("prompt") or "").strip()[:1200]
    quota_txt = str(rec_obj.get("quotaSummary") or "").strip()[:800]
    if not rec_id:
        return
    try:
        prompt = (
            "你是 Butler 多模型对比的模型推荐助手。请根据问题复杂度与各池当前额度，从以下 11 个模型里挑 3～6 个最合适的，"
            "并选一种模式（注意省额度：简单明确的问题只挑 2～3 个模型走 parallel 即可，不要动辄开多轮对比；只有存在多种架构路线取舍时才选 council 匿名交叉评审；diverge 适合设计或需要多套备选方案；redteam 适合主写+异厂挑错）：\n"
            "- minimax-m4（审美极强、创意灵动）\n"
            "- claude-opus-5-5（复杂架构、深度攻坚）\n"
            "- claude-fable-5-2（品味、机制设计、严密审校）\n"
            "- gpt-6.2-astra（OpenAI 最新全能、空间发散）\n"
            "- gpt-6.2-sol（严密数理、异厂红队）\n"
            "- gemini-4-neon-xhigh（全局统筹、跨界整合）\n"
            "- gemini-4-carbon-high（工程全栈、落地高产）\n"
            "- claude-sonnet-5-5 / gpt-6.1-terra / gemini-4-hydrogen-high / grok-4.7-build-fast\n\n"
            f"当前实时额度水位：{quota_txt or '各池正常'}\n"
            f"待议内容：{user_q or '架构与设计方案发散收敛'}\n\n"
            '只输出严格 JSON：{"models":["id1","id2","id3"],"mode":"diverge","variants":3,"reason":"不超过40字的一句话理由"}'
        )
        grok_sid = str(uuid.uuid4())
        try:
            r = subprocess.run(
                [GROK_BIN, "-m", "grok-4.7-build-fast", "--cwd", tempfile.gettempdir(), "-s", grok_sid, "--tools", "", "-p", prompt],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=4,
                env=_base_env(),
                cwd=tempfile.gettempdir(),
            )
        finally:
            subprocess.run(
                [GROK_BIN, "sessions", "delete", grok_sid],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, env=_base_env(), check=False,
            )
        out = (r.stdout or "").strip()
        m = re.search(r"\{[\s\S]*\}", out)
        if m:
            parsed = json.loads(m.group(0))
            picked = [x for x in (parsed.get("models") or []) if x in ARENA_MODELS][:6]
            if len(picked) >= 2:
                raw_mode = str(parsed.get("mode") or "diverge")
                mode = raw_mode if raw_mode in ("diverge", "parallel", "redteam", "council") else "diverge"
                variants = max(1, min(3, int(parsed.get("variants") or (3 if mode == "diverge" else 1))))
                _post_json(
                    ARENA_POST_URL,
                    {
                        "recommendId": rec_id,
                        "models": picked,
                        "mode": mode,
                        "variants": variants,
                        "reason": redact(str(parsed.get("reason") or ""))[:90],
                        "usedModel": "Grok 4.7 Fast",
                    },
                )
                return
    except Exception as e:
        log("[recommend] hydrogen warn:", e)
    finally:
        with _BUSY_LOCK:
            _BUSY_RUNS.discard(rec_id)


def sync_claude_snapshot_from_oldmbp() -> str:
    """Copy & rewrite cwd of oldmbp Opus/Fable sessions into Mac Studio without killing oldmbp local windows."""
    studio_dir = HOME / ".claude/projects/-Users-studio-OrbitCore"
    studio_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for label, sid in (("Opus 5.5", "00000000-0000-4000-8000-000000000059"), ("Fable 5.2", "00000000-0000-4000-8000-000000000060")):
        inc = studio_dir / f"{sid}.jsonl.incoming"
        dst = studio_dir / f"{sid}.jsonl"
        r = subprocess.run(
            [
                "rsync", "-az", "--timeout=25", "-e", "ssh -o ConnectTimeout=4 -o BatchMode=yes",
                f"oldmbp:/Users/dev_host/.claude/projects/-Users-zheng-li-Desktop-OrbitCore/{sid}.jsonl",
                str(inc),
            ],
            capture_output=True, text=True, timeout=35, check=False,
        )
        if r.returncode == 0 and inc.exists():
            txt = inc.read_text(encoding="utf-8", errors="ignore").replace("/Users/dev_host/Desktop/OrbitCore", "/Users/studio/OrbitCore")
            dst.write_text(txt, encoding="utf-8")
            inc.unlink(missing_ok=True)
            lines.append(f"✅ {label}：已复制并改口至 Mac Studio（{dst.stat().st_size/1e6:.1f} MB）")
        else:
            lines.append(f"⚠️ {label}：保持 Studio 现有副本")
    return "\n".join(lines)


def _execute_ops_job(ops_obj: dict):
    ops_id = str(ops_obj.get("id") or "")
    act = str(ops_obj.get("action") or "")
    if not ops_id:
        return
    env = _base_env()
    out_lines: list[str] = []
    status = "done"
    try:
        _post_json(OPS_POST_URL, {"opsId": ops_id, "status": "running", "output": f"正在 Mac Studio 执行「{act}」…"})
        if act == "refresh_digest":
            r1 = subprocess.run(["/opt/homebrew/bin/python3", str(HOME / ".local/bin/shared-chats-sync")], capture_output=True, text=True, timeout=55, env=env)
            out_lines.append(f"[1/3] 7 机聊天记录同步完成（rc={r1.returncode}）")
            r2 = subprocess.run(["/opt/homebrew/bin/python3", str(HOME / ".local/bin/shared-chats-digest")], capture_output=True, text=True, timeout=95, env=env)
            out_lines.append(f"[2/3] 两级记忆池摘要刷新完成（rc={r2.returncode}）")
            r3 = subprocess.run(["/opt/homebrew/bin/python3", str(HOME / ".local/bin/butler-sync"), "--mode", "hub"], capture_output=True, text=True, timeout=45, env=env)
            out_lines.append(f"[3/3] 已推送最新快照至 Butler（rc={r3.returncode}）")
        elif act == "sync_tokens":
            r1 = subprocess.run(["/opt/homebrew/bin/python3", str(HOME / "dev/butler-panel/sync/token_ledger.py")], capture_output=True, text=True, timeout=60, env=env)
            out_lines.append(f"[1/2] 7 机算力账本增量扫描完成（rc={r1.returncode}）")
            r2 = subprocess.run(["/opt/homebrew/bin/python3", str(HOME / ".local/bin/butler-sync"), "--mode", "hub"], capture_output=True, text=True, timeout=45, env=env)
            out_lines.append(f"[2/2] 用量统计已更新（rc={r2.returncode}）")
        elif act == "check_logins":
            for label, cmd in (
                ("Antigravity (agy)", [AGY_BIN, "--version"]),
                ("Claude CLI", [CLAUDE_BIN, "--version"]),
                ("Codex CLI", [CODEX_BIN, "--version"]),
                ("Grok CLI", [GROK_BIN, "--version"]),
                ("GitHub CLI", [GH_BIN, "auth", "status"]),
            ):
                rc_p = subprocess.run(cmd, capture_output=True, text=True, timeout=8, env=env)
                first = ((rc_p.stdout or "") + "\n" + (rc_p.stderr or "")).strip().splitlines()[0] if ((rc_p.stdout or "") + (rc_p.stderr or "")).strip() else "ok"
                out_lines.append(f"{'✅' if rc_p.returncode == 0 else '⚠️'} {label}：{redact(first)[:90]}")
        elif act == "cutover_claude_studio":
            out_lines.append(sync_claude_snapshot_from_oldmbp())
            subprocess.run(["/opt/homebrew/bin/python3", str(HOME / ".local/bin/butler-sync"), "--mode", "hub"], capture_output=True, text=True, timeout=40, env=env)
        elif act == "restart_relays":
            uid = os.getuid()
            for svc in ("com.butler.claude-session-relay", "com.butler.codex-sol-relay", "com.butler.butler-arena-ops"):
                r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{uid}/{svc}"], capture_output=True, text=True, timeout=8)
                out_lines.append(f"{'✅' if r.returncode == 0 else '⚠️'} 重启守护 {svc}（rc={r.returncode}）")
        else:
            status = "error"
            out_lines.append(f"未知指令：{act}")
    except Exception as e:
        status = "error"
        out_lines.append(f"执行异常：{redact(str(e))[:240]}")
    finally:
        _post_json(OPS_POST_URL, {"opsId": ops_id, "status": status, "output": redact("\n".join(out_lines))[:4000], "finishedAt": iso_now()})
        with _BUSY_LOCK:
            _BUSY_RUNS.discard(ops_id)


def poll_and_dispatch_once():
    data = _fetch_pending_tasks()
    if not data:
        return
    for frec in data.get("fileReqs") or []:
        fid = str(frec.get("id") or "")
        with _BUSY_LOCK:
            if not fid or fid in _BUSY_RUNS:
                continue
            _BUSY_RUNS.add(fid)
        threading.Thread(target=_resolve_and_upload_file, args=(frec,), daemon=True).start()

    for rec in data.get("recommendReqs") or []:
        rid = str(rec.get("id") or "")
        with _BUSY_LOCK:
            if not rid or rid in _BUSY_RUNS:
                continue
            _BUSY_RUNS.add(rid)
        threading.Thread(target=_execute_recommend_job, args=(rec,), daemon=True).start()

    for run_obj in data.get("arenaRuns") or []:
        aid = str(run_obj.get("id") or "")
        with _BUSY_LOCK:
            if not aid or aid in _BUSY_RUNS:
                continue
            _BUSY_RUNS.add(aid)
        threading.Thread(target=_execute_arena_run, args=(run_obj,), daemon=True).start()

    for cont_obj in data.get("arenaContinues") or []:
        cid = str(cont_obj.get("id") or "")
        with _BUSY_LOCK:
            if not cid or cid in _BUSY_RUNS:
                continue
            _BUSY_RUNS.add(cid)
        threading.Thread(target=_execute_arena_continue, args=(cont_obj,), daemon=True).start()

    for ops_obj in data.get("opsReqs") or []:
        oid = str(ops_obj.get("id") or "")
        with _BUSY_LOCK:
            if not oid or oid in _BUSY_RUNS:
                continue
            _BUSY_RUNS.add(oid)
        threading.Thread(target=_execute_ops_job, args=(ops_obj,), daemon=True).start()


def arena_ops_daemon_loop():
    worker_file = pathlib.Path(__file__).resolve()
    common_file = worker_file.parent / "relay_common.py"
    boot_mtime = max(
        worker_file.stat().st_mtime if worker_file.exists() else 0.0,
        common_file.stat().st_mtime if common_file.exists() else 0.0,
    )
    last_arena_wake = 0
    last_ops_wake = 0
    last_poll = 0.0
    last_mtime_check = 0.0
    log("arena_ops_worker v25 standalone ready (11-model diverge-converge matrix + independent hot-reload)")
    while True:
        try:
            now = time.time()
            if now - last_mtime_check >= 3.0:
                last_mtime_check = now
                cur_mtime = max(
                    worker_file.stat().st_mtime if worker_file.exists() else 0.0,
                    common_file.stat().st_mtime if common_file.exists() else 0.0,
                )
                if cur_mtime > boot_mtime + 0.5:
                    with _BUSY_LOCK:
                        is_busy = bool(_BUSY_RUNS)
                    if not is_busy:
                        log("arena_ops_worker detected code update while idle; exiting for launchd clean restart.")
                        os._exit(0)
            _, wakes = fetch_signals()
            aw = int(wakes.get("__arena__") or 0)
            ow = int(wakes.get("__ops__") or 0)
            if aw > last_arena_wake or ow > last_ops_wake or (now - last_poll >= 5.0):
                last_arena_wake = max(last_arena_wake, aw)
                last_ops_wake = max(last_ops_wake, ow)
                last_poll = now
                poll_and_dispatch_once()
        except Exception as e:
            log("arena_ops loop warn:", e)
        time.sleep(0.5)


if __name__ == "__main__":
    arena_ops_daemon_loop()
