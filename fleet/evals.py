#!/usr/bin/env python3
"""Graded tasks for measuring a model on work like ours, and one way to call every vendor's model.

The six short tasks in intel.py stay as a smoke test: can the model be reached and follow a format. These nine are
graded and are meant to tell models apart. They are cut from this repository's own history: bugs that were really made
here, reviews that really found something, incidents that were really traced. Four kinds:

  fix        a file with a real bug and a description of what went wrong; the answer is the corrected file, and hidden
             unit tests decide. A failed first answer gets one more try with the test output: that is the rework rate.
  review     numbered source with defects planted where real ones were; the score is the share found, less noise.
  ui         the same for an interface file, against the platform's accessibility rules.
  rootcause  several files and a log; the answer names the file, the line and the cause.

Every answer is marked by the program. No model marks another model's paper, and nothing a model writes is run outside
a sandbox that has no network and cannot write outside its own temporary directory.

  python3 evals.py list
  python3 evals.py run <model> [--effort high] [--only fix-traversal,...]
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seatbelt  # noqa: E402

HOME = Path.home()
PATH = "%s/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin" % HOME
DDL = """
CREATE TABLE IF NOT EXISTS eval_run(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL DEFAULT '', family TEXT,
  task TEXT NOT NULL, kind TEXT, level INTEGER, score REAL, passed INTEGER, attempts INTEGER, secs REAL,
  in_tok INTEGER, cache_tok INTEGER, out_tok INTEGER, usd REAL, note TEXT);
CREATE INDEX IF NOT EXISTS eval_model ON eval_run(model, effort, task);
"""
FAMILIES = (("claude-", "Claude"), ("gemini-", "Gemini"), ("grok", "Grok"), ("gpt-", "Codex"), ("codex-", "Codex"),
            ("minimax", "MiniMax"), ("hy4", "CodeBuddy"), ("deepseek", "CodeBuddy"), ("kimi", "CodeBuddy"), ("glm", "CodeBuddy"))
EFFORTS = ("low", "medium", "high", "xhigh", "max")
PASS = 0.6                  # a task counts as passed from this score


def family_of(model: str | None) -> str | None:
    m = (model or "").lower()
    return next((fam for prefix, fam in FAMILIES if m.startswith(prefix)), None)


def split(model: str | None) -> tuple[str, str]:
    """(model, effort) from a name that may carry its reasoning level at the end, as the Gemini names do."""
    m = (model or "").lower()
    hit = re.search(r"-(low|medium|high|xhigh|max)$", m)
    return (m[:hit.start()], hit.group(1)) if hit else (m, "")


# ---------------------------------------------------------------- calling a model, whoever makes it

def _run(cmd: list[str], prompt: str | None, timeout: int, cwd: str) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")}
    env["PATH"] = PATH
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, cwd=cwd,
                           **({} if prompt is not None else {"stdin": subprocess.DEVNULL}))
        return r.returncode, r.stdout or "", r.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as e:
        return 127, "", str(e)


def _usage(o):
    if isinstance(o, dict):
        if isinstance(o.get("input_tokens"), int):
            return o
        return next((u for u in map(_usage, o.values()) if u), None)
    return next((u for u in map(_usage, o) if u), None) if isinstance(o, list) else None


def ask(model: str, prompt: str, effort: str = "", timeout: int = 420) -> dict:
    """One question to one model, with no tools and nothing remembered. Returns the text, the seconds it took and, where
    the command line reports them, the tokens. `error` says why there is no text; it is never guessed."""
    name, level = split(model)
    effort = effort or level
    fam = family_of(name)
    t0 = time.time()
    out = {"text": "", "secs": 0.0, "in_tok": None, "cache_tok": None, "out_tok": None, "error": None}
    with tempfile.TemporaryDirectory(prefix="eval-ask-") as cwd:
        if fam == "Claude":
            code, so, se = _run([str(HOME / ".local/bin/claude"), "-p", "--model", name, *(["--effort", effort] if effort else []),
                                 "--no-session-persistence", "--tools", "", "--output-format", "json"], prompt, timeout, cwd)
            try:
                d = json.loads(so)
                out["text"] = str(d.get("result") or "")
                u = d.get("usage") or {}
                out.update(in_tok=(u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0), cache_tok=u.get("cache_read_input_tokens") or 0, out_tok=u.get("output_tokens"))
                if d.get("is_error"):
                    out["error"], out["text"] = out["text"][:160] or "error", ""
            except ValueError:
                out["error"] = (se or so).strip()[-160:] or "exit %d" % code
        elif fam == "Codex":
            last = Path(cwd) / "last.txt"
            code, so, se = _run(["/opt/homebrew/bin/codex", "exec", "-m", name, *(["-c", 'model_reasoning_effort="%s"' % effort] if effort else []),
                                 "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "--json", "-o", str(last), "-"], prompt, timeout, cwd)
            out["text"] = last.read_text(encoding="utf-8").strip() if last.exists() else ""
            for line in so.splitlines():
                if "input_tokens" in line:
                    try:
                        u = _usage(json.loads(line))
                    except ValueError:
                        continue
                    if u:
                        cached = u.get("cached_input_tokens") or 0
                        out.update(in_tok=u["input_tokens"] - cached, cache_tok=cached, out_tok=u.get("output_tokens"))
            if not out["text"]:
                out["error"] = (se or so).strip()[-160:] or "exit %d" % code
        elif fam == "Gemini":
            code, so, se = _run([str(HOME / ".local/bin/agy"), "--model", name + ("-" + effort if effort else ""), "--disable-slash-commands", "-p=" + prompt], None, timeout, cwd)
            out["text"] = so.strip() if code == 0 else ""
            if not out["text"]:
                out["error"] = (se or so).strip()[-160:] or "exit %d" % code
        elif fam == "Grok":
            code, so, se = _run([str(HOME / ".local/bin/grok"), "-m", name, "-p", prompt], None, timeout, cwd)
            out["text"] = so.strip() if code == 0 else ""
            if not out["text"]:
                out["error"] = (se or so).strip()[-160:] or "exit %d" % code
        elif fam == "MiniMax":
            # Native MiniMax Code is the only route eligible for the subscription off-peak offer.
            # Lightweight mode exposes no workspace, memory, MCP or tool schemas, as the benchmark requires.
            # Fail closed on an unavailable subscription: never silently spend the full-price API route.
            code, so, _ = _run(["mcode", "provider", "list", "--json"], None, 20, cwd)
            try:
                providers = json.loads(so) if code == 0 else {}
                oauth = providers.get("minimaxModelSource") == "token_plan" and any(
                    p.get("providerId") == "minimax_oauth" and p.get("active") for p in providers.get("providers", []))
            except (ValueError, AttributeError, TypeError):
                oauth = False
            if not oauth:
                out["error"] = "MiniMax Code subscription unavailable; API fallback disabled"
            else:
                mm_model = "MiniMax-M4" if name == "minimax-m4" else model
                code, so, _ = _run(["mcode", "exec", "--cwd", cwd, "--model", "minimax/" + mm_model,
                                    "--mode", "lightweight", "--advisor", "off", "--input", "-",
                                    "--max-steps", "1", "--output-format", "json",
                                    * (["--effort", effort] if effort else [])], prompt, timeout, cwd)
                try:
                    d = json.loads(so)
                    actual = d.get("model") or {}
                    if code != 0 or d.get("modelReplacement") or (actual.get("modelId") or "").lower() != mm_model.lower():
                        out["error"] = "MiniMax Code run failed or model replaced (exit %d)" % code
                    else:
                        out["text"] = str(d.get("output") or "")
                        u = d.get("usage") or {}
                        inp, writes = u.get("inputTokens"), u.get("cacheWriteTokens")
                        out.update(in_tok=(inp + (writes or 0)) if isinstance(inp, int) else None,
                                   cache_tok=u.get("cacheReadTokens"), out_tok=u.get("outputTokens"))
                        if not out["text"]:
                            out["error"] = "MiniMax Code returned no answer"
                except (ValueError, TypeError, AttributeError):
                    out["error"] = "MiniMax Code returned no valid result (exit %d)" % code
        elif fam == "CodeBuddy":                               # the command line lives on WinBox; the prompt goes over as a file and in on standard input: as an argument its quotes and dashes were re-read as options
            tag = "eval_%s.txt" % base64.b32encode(os.urandom(10)).decode().lower()
            (Path(cwd) / tag).write_text(prompt, encoding="utf-8")
            ssh = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
            code, so, se = _run(["/usr/bin/scp", "-q", *ssh, str(Path(cwd) / tag), "winbox:" + tag], None, 60, cwd)
            script = ("$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $OutputEncoding=[System.Text.UTF8Encoding]::new($false)\n"
                      "$pf=Join-Path $env:USERPROFILE '%s'; $mcp=Join-Path $env:TEMP 'eval_empty_mcp.json'\n"
                      "[System.IO.File]::WriteAllText($mcp,'{\"mcpServers\":{}}',[System.Text.UTF8Encoding]::new($false))\n"
                      "try { $pt=[System.IO.File]::ReadAllText($pf,[System.Text.UTF8Encoding]::new($false)); "
                      "$pt | & codebuddy -p --model %s %s --tools \"\" --strict-mcp-config --mcp-config $mcp --no-session-persistence --output-format json -y 2>&1 } finally { Remove-Item $pf -ErrorAction SilentlyContinue }\n"
                      % (tag, name, "--effort " + effort if effort else ""))
            if code == 0:
                code, so, se = _run(["/usr/bin/ssh", *ssh, "winbox", "powershell -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(script.encode("utf-16-le")).decode()], None, timeout, cwd)
            text = ""
            for chunk in re.findall(r"\{.*\}|\[.*\]", so, re.S)[:1]:
                try:
                    d = json.loads(chunk)
                except ValueError:
                    continue
                for ev in d if isinstance(d, list) else [d]:
                    if isinstance(ev, dict) and ev.get("type") == "result":
                        text = str(ev.get("result") or "")
                        u = ev.get("usage") or {}
                        out.update(in_tok=u.get("input_tokens"), cache_tok=u.get("cache_read_input_tokens"), out_tok=u.get("output_tokens"))
            out["text"] = text or ("" if so.lstrip().startswith(("{", "[", "#<")) else so.strip())
            if not out["text"]:
                out["error"] = re.sub(r"\s+", " ", (se or so))[-160:] or "exit %d" % code
        else:
            out["error"] = "不认识这个型号属于哪家"
    out["secs"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------- the tasks

def _numbered(src: str) -> tuple[str, dict[str, list[int]]]:
    """Source with `#@Dn` marks taken out and line numbers put in, and where each planted defect is."""
    lines, where = [], {}
    for i, line in enumerate(src.strip("\n").splitlines(), 1):
        for d in re.findall(r"@(D\d+)", line):
            where.setdefault(d, []).append(i)
        clean = re.sub(r"\s*@D\d+", "", line)
        lines.append("%3d  %s" % (i, re.sub(r"\s*(?:#|//|<!--\s*-->|/\*\s*\*/)\s*$", "", clean)))
    return "\n".join(lines), where


def _fenced(text: str) -> str:
    blocks = re.findall(r"```[\w+-]*\n(.*?)```", text or "", re.S)
    return (max(blocks, key=len) if blocks else (text or "")).strip() + "\n"


def _obj(text: str) -> dict:
    for chunk in reversed(re.findall(r"\{.*\}", text or "", re.S)[:1] + re.findall(r"```(?:json)?\n(\{.*?\})\n```", text or "", re.S)):
        try:
            d = json.loads(chunk)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return {}


FIX_ASK = "\n\n只输出修改后的完整文件，放在一个 ```python 代码块里，不要解释。函数名、参数和文档字符串里写明的行为不要改。"
FIND_ASK = ("\n\n只输出一行 JSON：{\"findings\":[{\"line\":行号,\"why\":\"15 字以内\"}]}。只报你确信是缺陷的行，最多 %d 条；"
            "报错的行会扣分。风格、命名、注释这类不算。")

F_TRAVERSAL = '''import re

MIN_KB = 51200


def candidates(listing: str, root: str) -> list[tuple[str, int]]:
    """`listing` is what `du -sk` printed for directories that should be under `root`: one "kb<TAB>path" per line.
    Returns (name, kb) for each directory that may be removed. A directory may be removed only if all of this holds:
    it is at least MIN_KB; it sits directly inside `root` (not deeper, not elsewhere, and not reached through `..`);
    its name is plain (letters, digits, dot, dash, underscore, space) and is not `.` or `..`.
    `root` may or may not end with a slash, and so may a path. A line that is not "digits<TAB>path" is skipped."""
    out = []
    for line in listing.splitlines():
        kb, _, path = line.partition("\\t")
        path = path.rstrip("/")
        name = path.rsplit("/", 1)[-1]
        if not kb.isdigit() or int(kb) < MIN_KB or not re.fullmatch(r"[\\w.\\- ]+", name):
            continue
        out.append((name, int(kb)))
    return out
'''
T_TRAVERSAL = '''import unittest
from cleaner import candidates
R = "/Users/dev/Library/DerivedData"
class T(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(candidates("60000\\t%s/App-abc\\n" % R, R), [("App-abc", 60000)])
    def test_trailing_slashes(self):
        self.assertEqual(candidates("60000\\t%s/App abc/\\n" % R, R + "/"), [("App abc", 60000)])
    def test_small_and_garbage(self):
        self.assertEqual(candidates("100\\t%s/a\\nxx\\t%s/b\\nnonsense\\n\\n" % (R, R), R), [])
    def test_traversal(self):
        self.assertEqual(candidates("60000\\t%s/../../Documents\\n" % R, R), [])
    def test_elsewhere(self):
        self.assertEqual(candidates("60000\\t/Users/dev/Documents\\n60000\\t%s-old/x\\n" % R, R), [])
    def test_deeper(self):
        self.assertEqual(candidates("60000\\t%s/a/b\\n" % R, R), [])
    def test_dot_names(self):
        self.assertEqual(candidates("60000\\t%s/..\\n60000\\t%s/.\\n" % (R, R), R), [])
    def test_mixed(self):
        self.assertEqual(candidates("60000\\t%s/ok\\n70000\\t%s/x/../y\\n80000\\t%s/ok2\\n" % (R, R, R), R), [("ok", 60000), ("ok2", 80000)])
'''
F_REFUSED = '''import re

EMPTY_SECS = 45
REFUSED = re.compile(r"请改派|做不了|无法(?:完成|执行|继续)")


def classify(lease: dict, run: dict | None, comments: list[dict]) -> tuple[str, str | None]:
    """How a finished hand-out ended, and whose doing it was.

    lease     {"agent": name, "issued_at": ISO time}
    run       {"status": "completed" | "failed" | "cancelled", "secs": seconds or None}, or None when no run was ever created
    comments  [{"by": name, "at": ISO time, "text": str}], oldest first; all times are UTC in the same format

    Returns (result, fault):
      ("moot", "env")      no run was ever created
      ("failed", "task")   the run did not complete
      ("refused", "env")   the agent answered that it cannot do the work here. Only what this agent said at or after
                           `issued_at` counts, and of that only its last comment: an old refusal on an earlier hand-out,
                           somebody else's words, or a refusal it later followed with a real report, do not count.
      ("empty", "task")    it completed in under EMPTY_SECS and did not refuse
      ("ok", None)         anything else
    A refusal is not the model's failure, however short the run was."""
    if run is None:
        return "moot", "env"
    if run["status"] != "completed":
        return "failed", "task"
    if run.get("secs") is not None and run["secs"] < EMPTY_SECS:
        return "empty", "task"
    said = [c["text"] for c in comments if c["by"] == lease["agent"]]
    if any(REFUSED.search(x) for x in said):
        return "refused", "env"
    return "ok", None
'''
T_REFUSED = '''import unittest
from settle import classify
L = {"agent": "B", "issued_at": "2026-12-06T16:59:25Z"}
def c(by, at, text): return {"by": by, "at": at, "text": text}
class T(unittest.TestCase):
    def test_moot_failed(self):
        self.assertEqual(classify(L, None, []), ("moot", "env"))
        self.assertEqual(classify(L, {"status": "failed", "secs": 9}, [c("B", "2026-12-06T17:00:00Z", "请改派")]), ("failed", "task"))
    def test_short_refusal(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": 42}, [c("B", "2026-12-06T17:00:04Z", "L53 请改派到已解锁的 Mac：前台会话已锁屏")]), ("refused", "env"))
    def test_short_silent(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": 30}, []), ("empty", "task"))
        self.assertEqual(classify(L, {"status": "completed", "secs": 30}, [c("B", "2026-12-06T17:00:04Z", "看过了")]), ("empty", "task"))
    def test_old_refusal_ignored(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": 300}, [c("B", "2026-12-06T15:00:00Z", "做不了：虚拟机位全占着")]), ("ok", None))
    def test_others_ignored(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": 300}, [c("core", "2026-12-06T17:01:00Z", "做不了请回一句原因"), c("A", "2026-12-06T17:02:00Z", "请改派")]), ("ok", None))
    def test_last_word(self):
        cm = [c("B", "2026-12-06T17:00:04Z", "暂时做不了，等虚拟机"), c("B", "2026-12-06T17:20:00Z", "已完成：27 项测试全过")]
        self.assertEqual(classify(L, {"status": "completed", "secs": 1300}, cm), ("ok", None))
        self.assertEqual(classify(L, {"status": "completed", "secs": 1300}, cm[::-1][:1] + [c("B", "2026-12-06T17:30:00Z", "无法继续：要输管理员密码")]), ("refused", "env"))
    def test_at_issue_time_and_none_secs(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": None}, [c("B", "2026-12-06T16:59:25Z", "请改派")]), ("refused", "env"))
        self.assertEqual(classify(L, {"status": "completed", "secs": None}, []), ("ok", None))
    def test_long_refusal(self):
        self.assertEqual(classify(L, {"status": "completed", "secs": 363}, [c("B", "2026-12-06T17:06:00Z", "无法完成：没有授权的镜像")]), ("refused", "env"))
'''
F_COST = '''import datetime as dt


def _t(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def allocate(buckets: list[dict], leases: list[dict], now: str) -> dict:
    """What each hand-out cost, estimated from an hourly spending ledger.

    buckets  [{"hour": "2026-12-06T18", "machine": str, "vendor": str, "usd": float}]  spending in that UTC hour
    leases   [{"id": int, "machine": str, "vendor": str, "start": ISO, "end": ISO or None}]  None: still running, counts up to `now`
    now      ISO time

    Each bucket is divided among the leases on the same machine and of the same vendor, in proportion to the seconds each
    of them ran inside that hour. A bucket in whose hour no such lease ran is not given to anybody: it is added up under
    the key None. Nothing is rounded, so the values returned always add up to the sum of all buckets. A lease that got
    nothing is still in the result, with 0.0. Returns {lease id: usd, ..., None: usd not attributed}."""
    out = {l["id"]: 0.0 for l in leases}
    out[None] = 0.0
    for b in buckets:
        h0 = dt.datetime.strptime(b["hour"], "%Y-%m-%dT%H").replace(tzinfo=dt.timezone.utc)
        h1 = h0 + dt.timedelta(hours=1)
        hit = [l for l in leases if l["machine"] == b["machine"] and _t(l["start"]) <= h1 and _t(l["end"]) >= h0]
        for l in hit:
            out[l["id"]] += b["usd"] / len(hit)
    return out
'''
T_COST = '''import unittest
from cost import allocate
N = "2026-12-06T20:00:00Z"
def b(hour, usd, machine="m1", vendor="codex"): return {"hour": hour, "machine": machine, "vendor": vendor, "usd": usd}
def l(i, start, end, machine="m1", vendor="codex"): return {"id": i, "machine": machine, "vendor": vendor, "start": start, "end": end}
class T(unittest.TestCase):
    def near(self, got, want):
        self.assertEqual(set(got), set(want)); [self.assertAlmostEqual(got[k], want[k], places=6, msg=str(k)) for k in want]
    def test_one(self):
        self.near(allocate([b("2026-12-06T18", 6.0)], [l(1, "2026-12-06T18:10:00Z", "2026-12-06T18:40:00Z")], N), {1: 6.0, None: 0.0})
    def test_proportional(self):
        self.near(allocate([b("2026-12-06T18", 6.0)], [l(1, "2026-12-06T18:00:00Z", "2026-12-06T18:10:00Z"), l(2, "2026-12-06T18:10:00Z", "2026-12-06T18:30:00Z")], N), {1: 2.0, 2: 4.0, None: 0.0})
    def test_vendor_and_machine(self):
        self.near(allocate([b("2026-12-06T18", 6.0)], [l(1, "2026-12-06T18:00:00Z", "2026-12-06T18:30:00Z", vendor="claude"), l(2, "2026-12-06T18:00:00Z", "2026-12-06T18:30:00Z", machine="m2")], N), {1: 0.0, 2: 0.0, None: 6.0})
    def test_spans_hours(self):
        got = allocate([b("2026-12-06T17", 1.0), b("2026-12-06T18", 2.0), b("2026-12-06T19", 4.0)], [l(1, "2026-12-06T17:30:00Z", "2026-12-06T19:15:00Z"), l(2, "2026-12-06T19:15:00Z", "2026-12-06T19:45:00Z")], N)
        self.near(got, {1: 1.0 + 2.0 + 4.0 / 3, 2: 4.0 * 2 / 3, None: 0.0})
    def test_touching_edge_is_not_inside(self):
        self.near(allocate([b("2026-12-06T18", 5.0)], [l(1, "2026-12-06T17:00:00Z", "2026-12-06T18:00:00Z"), l(2, "2026-12-06T19:00:00Z", "2026-12-06T19:30:00Z")], N), {1: 0.0, 2: 0.0, None: 5.0})
    def test_running(self):
        self.near(allocate([b("2026-12-06T19", 3.0)], [l(1, "2026-12-06T19:30:00Z", None), l(2, "2026-12-06T19:00:00Z", "2026-12-06T19:30:00Z")], N), {1: 1.5, 2: 1.5, None: 0.0})
    def test_zero_length(self):
        self.near(allocate([b("2026-12-06T18", 5.0)], [l(1, "2026-12-06T18:20:00Z", "2026-12-06T18:20:00Z")], N), {1: 0.0, None: 5.0})
    def test_conserved(self):
        bs = [b("2026-12-06T16", 1.1), b("2026-12-06T17", 2.2), b("2026-12-06T18", 3.3, vendor="claude"), b("2026-12-06T19", 4.4, machine="m2")]
        ls = [l(1, "2026-12-06T16:05:00Z", "2026-12-06T17:55:00Z"), l(2, "2026-12-06T16:50:00Z", "2026-12-06T18:30:00Z", vendor="claude"), l(3, "2026-12-06T19:10:00Z", None, machine="m2")]
        got = allocate(bs, ls, N)
        self.assertAlmostEqual(sum(got.values()), 11.0, places=6)
        self.assertAlmostEqual(got[2], 3.3, places=6); self.assertAlmostEqual(got[3], 4.4, places=6)
'''

R_GC = '''
import datetime as dt, fcntl, json, os, re, shutil, subprocess

ROOT = os.path.expanduser("~/workspaces")          # one directory per task: ton-<card>-<hash>, or task-<hash> for scratch runs
LOCK = os.path.expanduser("~/.state/gc.lock")
LOG = os.path.expanduser("~/.state/gc.log")
OPEN = ("todo", "in_progress", "in_review", "blocked")


def single_instance() -> bool:
    """True when no other copy of this job is running. The lock is held until this process exits."""
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)        # @D1
    except OSError:
        return False
    return True


def statuses(cli: list[str]) -> dict[str, str]:
    """Card id -> status."""
    st, off = {}, 0
    while True:
        out = subprocess.run(cli + ["issue", "list", "--limit", "100", "--offset", str(off), "--output", "json"],
                             capture_output=True, text=True, timeout=120).stdout
        d = json.loads(out)
        for i in d["issues"]:
            st[i["identifier"].lower()] = i["status"]
        if not d.get("has_more"):
            return st
        off += len(d["issues"])


def main(cli: list[str]) -> int:
    """Remove the work directories of cards that are closed, keep only the newest one of a card that is open, and never
    touch anything used in the last six hours. When the card statuses cannot be read, nothing is removed."""
    if not single_instance():
        return 0
    try:
        st = statuses(cli)
    except Exception:
        st = {}                                                  # @D2
    cutoff = dt.datetime.utcnow().timestamp() - 6 * 3600        # @D3
    by, removed = {}, 0
    for name in os.listdir(ROOT):
        path = os.path.join(ROOT, name)
        if not os.path.isdir(path) or os.path.getmtime(path) > cutoff:
            continue
        m = re.match(r"(ton-\\d+)-", name)
        if m:
            by.setdefault(m.group(1), []).append((os.path.getmtime(path), path))
        elif name.startswith("task-"):
            subprocess.run("rm -rf %s/%s" % (ROOT, name), shell=True)        # @D4
            removed += 1
    for card, dirs in by.items():
        dirs.sort()
        for i, (mtime, path) in enumerate(dirs):
            if st.get(card) in OPEN and i == 0:                  # an open card keeps its newest directory @D5
                continue
            real = os.path.realpath(path)
            if real.startswith(ROOT):                            # @D6
                shutil.rmtree(real, ignore_errors=True)
                removed += 1
    with open(LOG, "a") as f:
        f.write("%s removed %d\\n" % (dt.datetime.now(dt.timezone.utc).strftime("%FT%H:%MZ"), removed))
    return 0
'''
R_GC_ALSO = {"D1": [11, 16], "D2": [57], "D3": [46], "D5": [55], "D6": [61]}       # other lines a correct finding may point at (the condition that acts on the mistake)

R_CORE = '''
# ===== store.py =====
import sqlite3


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row

    def issue(self, card: str, agent: str, at: str) -> int:
        """A new hand-out. It is 'issuing' until the comment is posted, then 'pending' until the run starts."""
        return self.db.execute("INSERT INTO lease(card, agent, state, issued_at) VALUES(?,?,'issuing',?)", (card, agent, at)).lastrowid

    def live_lease(self, card: str) -> dict | None:
        """The hand-out of this card that is not finished yet, or None. A card has at most one."""
        r = self.db.execute("SELECT * FROM lease WHERE card=? AND state IN ('pending','running') ORDER BY id DESC LIMIT 1", (card,)).fetchone()   # @D1
        return dict(r) if r else None

    def hold(self, agent: str, minutes: int) -> None:
        """This agent is not handed anything until the time stored here."""
        self.db.execute("INSERT OR REPLACE INTO hold(agent, until) VALUES(?, datetime('now', ?))", (agent, "+%d minutes" % minutes))   # @D2

    def held(self, agent: str, now_iso: str) -> bool:
        """`now_iso` looks like 2026-12-06T18:00:00Z."""
        r = self.db.execute("SELECT until FROM hold WHERE agent=?", (agent,)).fetchone()
        return bool(r) and r["until"] > now_iso


# ===== gate.py =====
# Owner rules: a vendor whose quota record is stale or unknown gets nothing. The check of a piece of work is always done
# by an agent of a different vendor than the one that built it.

def open_for(family: str, quota: dict) -> bool:
    """quota: {"fresh": bool, "open": [families]}"""
    return family in quota["open"] or not quota["fresh"]       # @D3


def verifiers(card: dict, agents: dict) -> list[str]:
    """Who may check this card. card["author_vendor"] is the vendor of the assignee, or None when nobody is assigned;
    card["built_vendor"] is then the vendor of whoever really built it (see cards.py)."""
    return [n for n, a in agents.items() if n.startswith("QA-") and a["vendor"] != card["author_vendor"]]      # @D4


# ===== dispatch.py =====
import time
from gate import open_for, verifiers


def hand_out(store: Store, card: dict, agents: dict, quota: dict, post, now_iso: str) -> int | None:
    """Give the card to its assignee, once. A retry after a network error must not post a second comment: `post` drops a
    comment whose key it has seen before."""
    name = card["assignee"]
    if store.live_lease(card["id"])["agent"] == name:           # @D5
        return None
    if store.held(name, now_iso) or not open_for(agents[name]["family"], quota):
        return None
    lease = store.issue(card["id"], name, now_iso)
    for attempt in range(3):
        try:
            post(card["id"], "请 @%s 接着做（派单号 L%d）" % (name, lease), key="%s:%s:%d" % (card["id"], name, time.time()))    # @D6
            return lease
        except ConnectionError:
            time.sleep(2 ** attempt)
    return None
'''
R_CORE_ALSO = {"D1": [12], "D2": [26]}

U_SWIFT = '''
import SwiftUI

struct NodeRow: View {
    let node: Node
    let reconnect: () -> Void
    @State private var pulse = false

    var body: some View {
        HStack(spacing: 12) {
            Circle()
                .fill(node.online ? Color.green : Color.red)        // @D1
                .frame(width: 10, height: 10)
                .scaleEffect(pulse ? 1.3 : 1.0)
                .animation(.linear(duration: 1).repeatForever(), value: pulse)      // @D2
            VStack(alignment: .leading, spacing: 2) {
                Text(node.name)
                    .font(.headline)
                Text(node.latencyText)
                    .font(.system(size: 11))                        // @D3
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Text(node.regionName)
                .font(.subheadline)
                .foregroundColor(Color(white: 0.78))                // @D4
            Button(action: reconnect) {
                Image(systemName: "arrow.clockwise")                // @D5
            }
            .frame(width: 24, height: 24)                           // @D6
        }
        .padding(.vertical, 8)
        .background(Color.white)
        .onAppear { pulse = true }
    }
}
'''
U_SWIFT_ALSO = {"D1": [10], "D2": [13, 33], "D4": [32], "D5": [26, 28]}
U_HTML = '''
<!doctype html>
<html>                                                                <!-- @D7 -->
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no">   <!-- @D1 -->
<title>系统页</title>
<style>
  body { font: 15px/1.5 system-ui; color: #222; background: #fff; }
  .card { border: 1px solid #ddd; border-radius: 8px; padding: 12px; }
  .hint { color: #a3a3a3; font-size: 13px; }                 /* @D2 */
  .btn { display: inline-block; padding: 6px 12px; background: #0a6b3d; color: #fff; border-radius: 6px; cursor: pointer; }
  button:focus, input:focus, a:focus { outline: none; }      /* @D3 */
</style>
</head>
<body>
<main>
  <h1>真实产出</h1>
  <section class="card">
    <h2>今天</h2>
    <img src="/charts/today.png" width="320" height="120">                      <!-- @D4 -->
    <p class="hint">按任务记录和已合并的 PR 数</p>
    <div class="btn" onclick="refresh()">刷新</div>                              <!-- @D5 -->
    <button type="button" onclick="exportCsv()">导出</button>
  </section>
  <section class="card">
    <h2>找卡片</h2>
    <input type="text" id="q" placeholder="卡号或标题">                           <!-- @D6 -->
    <ul id="results" aria-live="polite"></ul>
  </section>
</main>
</body>
</html>
'''
U_HTML_ALSO = {"D2": [21]}

C_BENCH = {
    "files": '''
# ===== upkeep.py =====
def models(it, t):
    listed = sorted(set(re.findall(r"^(gemini-[\\w.\\-]+)", sh(["agy", "models"]), re.M)))
    for n in listed:
        it.see(n, "Gemini", "本机命令行列出", "命令行", t)                  # stored under intel.base(n)
    todo = [m["name"] for m in it.models() if m["state"] in ("available", "pooled")]
    for name in todo:
        r = intel.run_bench(it, core.call_name(name), ask, t)
        it.set_state(r["model"], "trial" if r["passed"] >= 5 else "evaluated", "自测 %d/6" % r["passed"], t)

def ask(model, prompt):
    t0 = time.time()
    out, _ = core.call_model(prompt, timeout=120, order=[model])
    return out, time.time() - t0

# ===== dispatch.py =====
def call_name(model):
    return model + "-medium" if model.startswith("gemini-") and not re.search(r"-(low|medium|high|xhigh)$", model) else model

def call_model(prompt, timeout=120, order=None):
    for m in order:
        try:
            r = subprocess.run(["agy", "--model", m, "-p=" + prompt], capture_output=True, text=True, timeout=timeout)
            if r.returncode == 0 and "{" in r.stdout:
                return r.stdout.strip(), m
        except subprocess.TimeoutExpired:
            pass
    return "", ""

# ===== intel.py =====
def base(model):
    return re.sub(r"-(?:low|medium|med|high|xhigh|max)$", "", (model or "").lower())

def run_bench(intel, model, ask, t):
    passed, times = 0, []
    for task, prompt, good in BENCH:
        try:
            text, secs = ask(model, prompt)
            ok = bool(good(_obj(text)))
        except Exception:
            ok = False
        intel.db.execute("INSERT OR REPLACE INTO bench(model, task, at, ok, secs) VALUES(?,?,?,?,?)", (base(model), task, iso(t), int(ok), round(secs, 1)))
        passed += ok
        times.append(secs)
    return {"model": base(model), "tasks": len(BENCH), "passed": passed, "median_s": round(statistics.median(times), 1)}
''',
    "log": '''$ agy models
gemini-4-carbon-high
gemini-4-carbon-medium
gemini-4-hydrogen-high
gemini-4-hydrogen-medium
gemini-4-neon-high
gemini-4-neon-medium
gemini-pro-orchestrator
gemini-pro-orchestrator-argon
gemini-pro-orchestrator-neon

core.db bench:
gemini-4-carbon            6 题过 6，中位 7.8 秒
gemini-4-neon              6 题过 6，中位 6.2 秒
gemini-pro-orchestrator    6 题过 0，中位 0.4 秒
gemini-pro-orchestrator-argon  6 题过 0，中位 0.4 秒
gemini-pro-orchestrator-neon   6 题过 0，中位 0.5 秒
model 表：三个 orchestrator 型号都成了「评测过，不够格」。额度表显示 Gemini 开放，余量 75%。''',
    "ask": "三个 orchestrator 型号被记成「6 题全错、不够格」。它们其实从没被真正问到。根因在哪一行？",
    "options": {"A": "intel.base 把型号名末尾的档位去掉，导致成绩记到了别的型号名下", "B": "给命令行的型号名是程序自己拼出来的，命令行并不认识这个名字", "C": "run_bench 的 120 秒超时太短，这三个型号来不及答",
                "D": "Gemini 额度停派，调用被额度闸门挡了", "E": "正则只认 gemini- 开头，漏掉了这三个型号", "F": "bench 表的主键让后写的成绩覆盖了先写的"},
    "answer": {"cause": "B", "spots": [("dispatch.py", "return model + \"-medium\""), ("upkeep.py", "core.call_name(name), ask, t)")]},
}
C_OUTAGE = {
    "files": '''
# ===== dispatch.py =====
BUILDERS = ("Builder-", "Expert-", "Burst-", "Compute-")
NEVER_DISPATCH = ("Release-", "Lead-", "Reviewer-")
FAMILY = {"claude": "Claude", "codex": "Codex", "antigravity": "Gemini", "grok": "Grok", "codebuddy": "CodeBuddy"}

def propose(c, roster, fleet, quota, load, avoid=frozenset(), holds=None):
    lab, agents = c["label"], roster["agents"]
    tier = min(3, DIFFICULTY.get(lab.get("difficulty"), 2) + (1 if avoid else 0))

    def ok(name):
        a = agents.get(name)
        if not a or not a["machine"]:
            return "不在登记表里"
        if not a["online"]:
            return "运行环境不在线"
        if a["vendor"] == "codebuddy":
            return "负责人拍板不派"
        if not quota["fresh"]:
            return "额度记录不是最新的，不放行"
        if FAMILY.get(a["vendor"] or "") not in quota["open"]:
            return "厂商额度停派"
        if name in avoid:
            return "刚在这张卡上没做成"
        if load["agent"].get(name, 0) >= a["max"]:
            return "agent 已满"
        return None

    name = c["assignee"]
    why = "卡没有指派给 agent" if name not in agents else ok(name)
    if not why:
        return {"agent": name}
    pool = [n for n in agents if n.startswith(BUILDERS) and n != name and not ok(n)]
    pool.sort(key=lambda n: (tier_rank(agents[n], tier), load["agent"].get(n, 0), n))
    if pool:
        return {"agent": pool[0], "reroute": "%s：%s" % (name, why)}
    return {"blocked": "%s：%s；别的 agent 也接不了" % (name, why)}

# ===== quota.py =====
def read_allocation(al, t):
    age = (t - parse_ts(al.get("as_of"))).total_seconds() / 60
    fams = {ch["id"]: bool(ch.get("assign_now")) for ch in al.get("agents") or []}
    fresh = -1 <= age <= 20
    return {"fresh": fresh, "open": sorted(k for k, v in fams.items() if v) if fresh else []}
''',
    "log": '''演练：把 Codex、Gemini、Claude 三家同时关掉，只留 Grok。
额度表 as_of 是 3 分钟前；open = ["Grok"]。
名册（都在线、都空闲）：Builder-Opus(claude)、Builder-Sol-W(codex)、Builder-Neon(antigravity)、Expert-Astra(codex)、
  Draft-Grok(grok)、Draft-Grok-M(grok)、Draft-Grok-T(grok)、Scout-Grok(grok)、Chore-Hunyuan(codebuddy)。
本轮 31 张 agent 能做的卡，提案 0 张。每张卡的原因都是「厂商额度停派；别的 agent 也接不了」。
其中 9 张是难度 light 的文档和测试卡。''',
    "ask": "Grok 额度开着、四个 Grok 工位在线空闲，为什么连一张 light 的卡都没派给它？根因在哪一行？",
    "options": {"A": "额度表过期，fresh 为假，所有厂商都不放行", "B": "接替的候选池只收名字以几个固定前缀开头的工位，Grok 的工位叫 Draft- 和 Scout-，进不了池", "C": "ok() 里 FAMILY 没有 grok 这一项，Grok 被当成未知厂商",
                "D": "tier_rank 把 Grok 排在最后，前面的人把名额占满了", "E": "avoid 集合里有 Grok 工位", "F": "load 里 Grok 工位已满"},
    "answer": {"cause": "B", "spots": [("dispatch.py", "pool = [n for n in agents if n.startswith(BUILDERS)"), ("dispatch.py", "BUILDERS = (")]},
}

TASKS = [
    {"id": "fix-traversal", "kind": "fix", "level": 1, "file": "cleaner.py", "src": F_TRAVERSAL, "tests": T_TRAVERSAL,
     "say": "线上事故：清理程序把用户的 Documents 目录列成了「可清理的构建产物」，因为 du 的输出里有一行路径是 `.../DerivedData/../../Documents`。按文档字符串写明的规则修好 `candidates`。"},
    {"id": "fix-refused", "kind": "fix", "level": 2, "file": "settle.py", "src": F_REFUSED, "tests": T_REFUSED,
     "say": "线上事故：一个 agent 接到派单后 42 秒就结束，它其实回了一句「请改派到已解锁的 Mac：前台会话已锁屏」。程序把这次记成了「空跑，任务失败」，算到了这个模型头上。按文档字符串写明的规则修好 `classify`。"},
    {"id": "fix-cost", "kind": "fix", "level": 3, "file": "cost.py", "src": F_COST, "tests": T_COST,
     "say": "对账发现：按这个函数算出来的单卡成本，加起来和账本总额对不上；两张卡同一小时里一张跑 10 分钟、一张跑 20 分钟，却各分到一半。按文档字符串写明的规则修好 `allocate`。"},
    {"id": "review-gc", "kind": "review", "level": 2, "src": R_GC, "also": R_GC_ALSO,
     "say": "下面是一个每天清理任务工作目录的脚本。它的文档字符串写明了它应当保证什么。找出会让它违背这些保证、或者会删错东西的缺陷。"},
    {"id": "review-core", "kind": "review", "level": 3, "src": R_CORE, "also": R_CORE_ALSO,
     "say": "下面是派单程序的三个文件（拼在一起，行号连续）。文件头和文档字符串写明了规则。找出违背这些规则、或者跨文件对不上的缺陷。"},
    {"id": "ui-swiftui", "kind": "ui", "level": 2, "src": U_SWIFT, "also": U_SWIFT_ALSO,
     "say": "按 Apple 人机界面指南和无障碍要求（读屏、动态字体、对比度、触控目标、减弱动态效果、不只靠颜色传达信息）审查这个 SwiftUI 视图，找出不合要求的地方。"},
    {"id": "ui-html", "kind": "ui", "level": 2, "src": U_HTML, "also": U_HTML_ALSO,
     "say": "按 WCAG 2.2 AA 审查这个页面，找出不合要求的地方（键盘可达、读屏、对比度、缩放、焦点可见）。"},
    {"id": "cause-bench", "kind": "rootcause", "level": 2, **C_BENCH},
    {"id": "cause-outage", "kind": "rootcause", "level": 3, **C_OUTAGE},
]


# ---- level 4: this repository's own code, broken on purpose. The answer is checked by the repository's own unit tests, or
# against the lines that were changed. A task whose source no longer matches (the file moved on) is left out, not guessed.
HERE = Path(__file__).resolve().parent
REAL_FIX = [  # fleet/ci_watch.py: (as it is, as the model gets it)
    ("    if online is None:\n        return ps\n", "    if online is None:\n        online = 0\n"),
    ("    drop = {k: current[k] for k in pool[\"keys\"] if current.get(k) == pool[\"label\"]}\n", "    drop = {k: current[k] for k in pool[\"keys\"] if k in current}\n"),
    ("    back = {k: v for k, v in removed.items() if k not in current}\n", "    back = dict(removed)\n"),
    ("        tot[k] += math.ceil(max(0, (b - a).total_seconds()) / 60)\n", "        tot[k] += round(max(0, (b - a).total_seconds()) / 60)\n"),
]
REAL_REVIEW = [  # fleet/core_store.py: each change is one defect, marked for the marking and never shown
    ("        if state not in LIVE:\n", "        if state in LIVE:  # @D1\n"),
    ("        since = max(iso(at - dt.timedelta(hours=hours)), self.get(\"fresh:\" + card) or \"\")\n", "        since = min(iso(at - dt.timedelta(hours=hours)), self.get(\"fresh:\" + card) or \"\")  # @D2\n"),
    ("\"SELECT * FROM action WHERE at>=? ORDER BY id DESC LIMIT ?\", iso(since), limit)[::-1]:\n", "\"SELECT * FROM action WHERE at>=? ORDER BY id LIMIT ?\", iso(since), limit)[::-1]:  # @D3\n"),
    ("if fails >= 2 else None\n", "if fails > 2 else None  # @D4\n"),
    ("        for r in self._rows(\"SELECT card FROM quarantine WHERE until<=?\", iso(at)):\n", "        for r in self._rows(\"SELECT card FROM quarantine WHERE since<=?\", iso(at)):  # @D5\n"),
    ("        self.put(\"fresh:\" + card, iso(at))\n", "        self.put(\"fresh\" + card, iso(at))  # @D6\n"),
    ("WHERE substr(k, 1, ?)=? ORDER BY k\"", "WHERE substr(k, 0, ?)=? ORDER BY k\""),
]


# ---- level 5: the same, without the help. The repair task gives what was seen in service and no place to look; the review
# task is a whole module with a dozen small changes, none of them next to a sentence that spells out the rule it breaks.
REAL5_FIX = [  # fleet/intel.py: (as it is, as the model gets it)
    ("        if not r or r[0][\"family\"] == by_family:", "        if not r:"),
    ("EXTERNAL = (\"quota\", \"login\", \"model\", \"offline\", \"env\")", "EXTERNAL = (\"login\", \"model\", \"offline\", \"env\")"),
    ("    return exact if exact != 1 else bands.get((base(model), \"*\", dom), 1)\n", "    return exact\n"),
    ("rank.index(want) > rank.index(cur) and want in (\"available\", \"pooled\")", "rank.index(want) != rank.index(cur) and want in (\"available\", \"pooled\")"),
    ("v = \"pass\" if lane in (None, \"close\") else", "v = \"pass\" if lane in (\"close\",) else"),
    ("\"usd_per_ok\": round(spent / ok, 3) if paid and ok else None", "\"usd_per_ok\": round(spent / len(paid), 3) if paid and ok else None"),
    ("AND domain NOT IN ('verify','plan') ORDER BY lease DESC LIMIT 1\", card, qa_lease)", "AND domain NOT IN ('verify','plan') ORDER BY lease LIMIT 1\", card, qa_lease)"),
    ("            if p[\"floor\"] >= 0.6:\n                self.db.execute(\"UPDATE model SET state='pooled'", "            if p[\"rate\"] >= 0.6:\n                self.db.execute(\"UPDATE model SET state='pooled'"),
]
REAL5_SEEN = ("线上观察到 8 个现象，都出在这个文件里：\n"
              "1. 同一家厂商的验收 agent 给自家写的代码签了通过，画像里也记成了一次「异厂验收通过」。\n"
              "2. 某天一家厂商额度用完，5 次派单都因额度失败，这个型号自己的成功率却从 90% 掉到了 60%。\n"
              "3. 一个型号在 high 档只做过 3 件活，各档合计做了 20 多件、已被判为差；派单时它在 high 档却被当成「还没有记录」。\n"
              "4. 验收之后卡直接关闭了，画像里这次交付一直没有验收结论。\n"
              "5. 「每交付一件的成本」总是和「每次运行的成本」相等，哪怕这个型号一半的尝试都失败了。\n"
              "6. 一张卡先后交付过两次（第一次被退回后重做），异厂验收的结论记到了第一次交付上。\n"
              "7. 一个试用中的型号 8 次判断只答对 6 次，就被转成了常用。\n"
              "8. 一个已经在试用的型号，目录再次扫到它时，状态被改回了「本机能用，待评测」。\n")
REAL5_REVIEW = [  # fleet/planner.py: twelve changes, each one defect
    ("and age >= GAP_AGAIN_HOURS * 3600):\n", "and age >= GAP_AGAIN_HOURS * 60):  # @D1\n"),
    ("    out.sort(key=lambda f: ORDER.index(f[\"source\"]))\n", "    out.sort(key=lambda f: f[\"source\"])  # @D2\n"),
    ("if not any(y != x and y.startswith(x) for y in out)]     # 2.0-2 never shadows 2.0-2a\n", "if not any(y != x and x.startswith(y) for y in out)]     # 2.0-2 never shadows 2.0-2a @D3\n"),
    ("        if re.search(pat, (title or \"\")[:24]):               # the card is named after the criterion; one that only mentions it further on is not\n",
     "        if re.search(pat, title or \"\"):               # the card is named after the criterion; one that only mentions it further on is not @D4\n"),
    ("                if m and x[\"by\"] == \"负责人账号\" and not x[\"text\"].startswith(core_tag) and fresh(x):\n", "                if m and not x[\"text\"].startswith(core_tag) and fresh(x):  # @D5\n"),
    ("        if m[\"complete\"] or m[\"risk\"] == \"later\":\n", "        if m[\"complete\"] and m[\"risk\"] == \"later\":  # @D6\n"),
    ("    rows.sort(key=lambda r: (r[\"name\"] not in TRY_FIRST, r[\"name\"]))\n", "    rows.sort(key=lambda r: (r[\"name\"] in TRY_FIRST, r[\"name\"]))  # @D7\n"),
    ("    if len(squash(quote)) < 6 or squash(quote) not in source:\n", "    if len(squash(quote)) < 6 and squash(quote) not in source:  # @D8\n"),
    ("[x for x in criteria if crit_ms[x] == f[\"milestone\"]]))\n", "[x for x in criteria if crit_ms[x] != f[\"milestone\"]]))  # @D9\n"),
    ("    if any(x != \"agent\" for x in exits):\n", "    if all(x != \"agent\" for x in exits):  # @D10\n"),
    ("    for f in todo[:PER_ROUND]:\n", "    for f in todo[:PER_FINDING]:  # @D11\n"),
    ("and not prop.get(\"agent\") and not NAMED.search(why):\n", "and not prop.get(\"agent\") and NAMED.search(why):  # @D12\n"),
]


def _broken(path: Path, changes: list[tuple[str, str]]) -> str | None:
    try:
        src = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for old, new in changes:
        if src.count(old) != 1:
            return None
        src = src.replace(old, new)
    return src


def real_tasks() -> list[dict]:
    out = []
    fix = _broken(HERE / "ci_watch.py", REAL_FIX)
    try:
        tests = (HERE / "tests" / "test_ci_watch.py").read_text(encoding="utf-8")
    except OSError:
        tests = None
    if fix and tests:
        out.append({"id": "real-ci", "kind": "fix", "level": 4, "file": "ci_watch.py", "src": fix, "tests": tests, "from_base": True,
                    "say": "这是线上在跑的 CI 看守程序（真实代码，整个文件）。最近一次改动之后它的行为和文档字符串、注释写明的规则对不上了，不止一处。"
                           "逐个函数对照它自己写明的规则，把不符的地方修好。别的不要动。"})
    rev = _broken(HERE / "core_store.py", REAL_REVIEW)
    if rev:
        rev = "\n".join(l + "  # @D7" if "substr(k, 0, ?)" in l else l for l in rev.split("\n"))
        out.append({"id": "real-store", "kind": "review", "level": 4, "src": rev,
                    "say": "这是派单程序的账本（真实代码，整个文件）：谁拿着哪张卡、试过几次、谁被暂停、哪张卡被隔离。注释和文档字符串写明了每个方法应当保证什么。"
                           "找出会让它违背这些保证的缺陷。"})
    fix = _broken(HERE / "intel.py", REAL5_FIX)
    try:
        tests = (HERE / "tests" / "test_intel.py").read_text(encoding="utf-8")
    except OSError:
        tests = None
    if fix and tests:
        out.append({"id": "real-intel", "kind": "fix", "level": 5, "file": "intel.py", "src": fix, "tests": tests, "from_base": True,
                    "beside": sorted(str(f) for f in HERE.glob("*.py")) + [str(HERE / "tests" / "test_core.py")],
                    "say": "这是线上在跑的模型记录程序（真实代码，整个文件）：每次派单的结果、异厂验收的结论、成本、型号的状态都记在这里。"
                           + REAL5_SEEN + "找到每个现象的原因并修好。别的不要动。"})
    # Fixed versioned fixture: later improvements to the live planner must not silently drop or alter this benchmark.
    rev = _broken(HERE / "data" / "eval" / "planner-v1.py.txt", REAL5_REVIEW)
    if rev:
        out.append({"id": "real-plan", "kind": "review", "level": 5, "src": rev, "max": 14,
                    "say": "这是线上在跑的自主开单程序（真实代码，整个文件）。文件头、常量旁的注释和文档字符串写明了规则。"
                           "找出会让它违背这些规则的缺陷：有的要对照别处的规则才看得出来。"})
    return out


TASKS += real_tasks()


def prompt_of(task: dict) -> tuple[str, dict]:
    """The question as the model sees it, and what the marking needs."""
    if task["kind"] == "fix":
        return "%s\n\n文件 %s：\n```python\n%s```%s" % (task["say"], task["file"], task["src"], FIX_ASK), {}
    if task["kind"] in ("review", "ui"):
        text, where = _numbered(task["src"])
        for d, extra in (task.get("also") or {}).items():
            where[d] = sorted(set(where[d]) | set(extra))
        return "%s\n\n```\n%s\n```%s" % (task["say"], text, FIND_ASK % task.get("max", 10)), where
    text, _ = _numbered(task["files"])
    src = task["files"].strip("\n").splitlines()
    spots = [(f, next(i for i, l in enumerate(src, 1) if frag in l)) for f, frag in task["answer"]["spots"]]
    opts = "\n".join("%s. %s" % kv for kv in task["options"].items())
    return ("%s\n\n代码（几个文件拼在一起，行号连续）：\n```\n%s\n```\n\n现场记录：\n```\n%s\n```\n\n可能的原因：\n%s\n\n"
            "只输出一行 JSON：{\"file\":\"文件名\",\"line\":行号,\"cause\":\"字母\"}" % (task["ask"], text, task["log"], opts)), {"spots": spots}


def run_tests(task: dict, code: str) -> tuple[float, str]:
    """The share of hidden tests the answer passes. The answer runs inside `seatbelt` with no network,
    no read access to ~/.ssh or ~/.config/butler secrets, and nowhere to write outside its temp dir."""
    with tempfile.TemporaryDirectory(prefix="eval-fix-") as d:
        (Path(d) / task["file"]).write_text(code, encoding="utf-8")
        (Path(d) / "hidden_test.py").write_text(task["tests"], encoding="utf-8")
        for src in task.get("beside") or []:                     # the modules the tests import, as they are in the repository
            if Path(src).name != task["file"]:
                shutil.copy(src, Path(d) / Path(src).name)
        py_cmd = [sys.executable, "-I", "-W", "ignore", "-c", "import sys, unittest; sys.path.insert(0, %r); unittest.main(module='hidden_test', argv=['t', '-v'])" % d]
        try:
            r = seatbelt.run_sandboxed(
                py_cmd,
                d,
                allow_network=False,
                timeout=60,
                env={"PATH": "/usr/bin:/bin"},
            )
        except subprocess.TimeoutExpired:
            return 0.0, "测试 60 秒没跑完"
        total = len(re.findall(r"^\s+def test_", task["tests"], re.M))
        ok = len(re.findall(r"^test_\w+ \(.*\) \.\.\. ok$", r.stderr, re.M))
        fails = "\n".join(l for l in r.stderr.splitlines() if re.match(r"(FAIL|ERROR): |\w*Error|AssertionError", l))[:900]
        return (ok / total if total else 0.0), fails or r.stderr[-300:]


def mark(task: dict, text: str, key: dict) -> tuple[float, str]:
    """Score between 0 and 1, and a short note on how it came about."""
    if task["kind"] == "fix":
        share, note = run_tests(task, _fenced(text))
        if task.get("from_base"):
            if "base" not in task:
                task["base"] = run_tests(task, task["src"])[0]
            share = max(0.0, (share - task["base"]) / (1 - task["base"])) if task["base"] < 1 else 0.0
        return share, note
    o = _obj(text)
    if task["kind"] == "rootcause":
        said = str(o.get("file") or "").strip()
        try:
            line = int(o.get("line"))
        except (TypeError, ValueError):
            line = -99
        right_file = any(said.endswith(f) for f, _ in key["spots"])
        near = any(said.endswith(f) and abs(line - n) <= 2 for f, n in key["spots"])
        cause = str(o.get("cause") or "").strip().upper()[:1] == task["answer"]["cause"]
        return (0.5 * cause + 0.25 * right_file + 0.25 * (near and right_file)), "原因%s 文件%s 行%s" % tuple("对" if x else "错" for x in (cause, right_file, near))
    found, noise = set(), 0
    for f in (o.get("findings") or [])[:task.get("max", 10) + 2] if isinstance(o.get("findings"), list) else []:
        try:
            line = int(f.get("line"))
        except (TypeError, ValueError, AttributeError):
            continue
        near = sorted((min(abs(line - x) for x in lines), d) for d, lines in key.items() if d not in found)      # the planted defect nearest to the line named
        if near and near[0][0] <= 1:
            found.add(near[0][1])
        elif not any(abs(line - x) <= 1 for lines in key.values() for x in lines):
            noise += 1
    return max(0.0, len(found) / len(key) - 0.05 * max(0, noise - 2)), "找到 %d/%d，报错 %d 处" % (len(found), len(key), noise)


def run_task(task: dict, model: str, effort: str, asker=ask) -> dict:
    prompt, key = prompt_of(task)
    a = asker(model, prompt, effort)
    if not a["text"].strip() and a.get("error") != "timeout":                    # nothing came back: once more before it is written down as unanswered
        a2 = asker(model, prompt, effort)
        a = dict(a2, secs=a["secs"] + a2["secs"])
    score, note = (0.0, "没有答复：%s" % (a.get("error") or "空")) if not a["text"].strip() else mark(task, a["text"], key)
    attempts, secs = 1, a["secs"]
    tok = {k: a.get(k) for k in ("in_tok", "cache_tok", "out_tok")}
    if task["kind"] == "fix" and a["text"].strip() and score < 1.0:              # one more try with what the tests said, as a builder gets from a failed check
        b = asker(model, prompt + "\n\n你上一次的答案没有通过隐藏的单元测试，测试输出如下（只有失败的部分）：\n```\n%s\n```\n再给一次完整文件。" % note, effort)
        attempts, secs = 2, secs + b["secs"]
        for k in tok:
            tok[k] = (tok[k] or 0) + (b.get(k) or 0) if tok[k] is not None or b.get(k) is not None else None
        if b["text"].strip():
            s2, n2 = mark(task, b["text"], key)
            if s2 > score:
                score, note = s2, "返工后：" + (n2 or "全过")
    if task["kind"] == "fix" and score >= 1.0 and attempts == 1:
        note = "一次全过"
    return {"task": task["id"], "kind": task["kind"], "level": task["level"], "score": round(score, 3), "passed": int(score >= (1.0 if task["kind"] == "fix" else PASS)),
            "attempts": attempts, "secs": round(secs, 1), "note": re.sub(r"\s+", " ", note)[:200], "answered": bool(a["text"].strip()), **tok}


FACTS = Path(__file__).resolve().parent / "data" / "model_facts.json"     # vendors' own pages and public leaderboards, each figure with its address and date
_facts: dict | None = None


def facts_file() -> dict:
    global _facts
    if _facts is None:
        try:
            _facts = json.loads(FACTS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _facts = {}
    return _facts


def list_price(model: str) -> tuple[float, float, float] | None:
    """Dollars per million tokens (input, cached input, output) from the vendor's own price page, where it was found."""
    base = split(model)[0]
    for m in facts_file().get("models") or []:
        if m.get("model") == base:
            p = (m.get("official") or {}).get("price_per_1m") or {}
            got = [(p.get(k) or {}).get("value") for k in ("input", "cached_input", "output")]
            if isinstance(got[0], (int, float)) and isinstance(got[2], (int, float)):
                return float(got[0]), float(got[1]) if isinstance(got[1], (int, float)) else float(got[0]) / 10, float(got[2])
    return None


def rates(model: str, family: str | None) -> tuple[float, float, float]:
    """Dollars per million tokens (input, cached input, output): the vendor's list price where it is on file, else the
    table the spending ledger uses, else that vendor's usual. An estimate of what the work would cost by the token; the
    fleet pays subscriptions."""
    own = list_price(model)
    if own:
        return own
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sync"))
        import token_ledger as tl
        vendor = {"Claude": "anthropic", "Gemini": "google", "Codex": "openai", "Grok": "xai", "MiniMax": "minimax", "CodeBuddy": "codebuddy"}.get(family or "", "other")
        if family == "MiniMax":
            return (0.80, 0.05, 3.10)
        base = split(model)[0]
        return next((v for k, v in tl.MODEL_RATES_PER_1M.items() if k == model or split(k)[0] == base), None) or tl.DEFAULT_VENDOR_RATES.get(vendor) or (1.5, 0.15, 6.0)
    except Exception:
        return (1.5, 0.15, 6.0)


def price_gaps() -> list[dict]:
    """Models whose price in the spending ledger's table differs from the vendor's list price: the ledger's totals are off
    by that much. For whoever keeps the ledger; nothing is changed from here."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sync"))
        import token_ledger as tl
    except Exception:
        return []
    out = []
    for k, v in sorted(tl.MODEL_RATES_PER_1M.items()):
        own = list_price(k)
        if own and (abs(own[0] - v[0]) > 0.01 or abs(own[2] - v[2]) > 0.01):
            out.append({"model": k, "ledger": [v[0], v[2]], "list": [own[0], own[2]]})
    return out


def usd(model: str, family: str | None, in_tok, cache_tok, out_tok) -> float | None:
    if in_tok is None and out_tok is None:
        return None
    r = rates(model, family)
    return round(((in_tok or 0) * r[0] + (cache_tok or 0) * r[1] + (out_tok or 0) * r[2]) / 1e6, 5)


def run_model(db, model: str, effort: str = "", only: set | None = None, asker=ask, t: dt.datetime | None = None) -> dict:
    """Put one model, at one reasoning level, through the graded tasks and write every result down."""
    db.executescript(DDL)
    name, level = split(model)
    effort = effort or level
    fam = family_of(name)
    at = (t or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for task in sorted(TASKS, key=lambda x: -x["level"]):          # the tasks that tell models apart come first
        if only and task["id"] not in only:
            continue
        r = run_task(task, name, effort, asker)
        r["usd"] = usd(name + ("-" + effort if fam == "Gemini" and effort else ""), fam, r["in_tok"], r["cache_tok"], r["out_tok"])
        db.execute("INSERT INTO eval_run(at, model, effort, family, task, kind, level, score, passed, attempts, secs, in_tok, cache_tok, out_tok, usd, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (at, name, effort, fam, r["task"], r["kind"], r["level"], r["score"], r["passed"], r["attempts"], r["secs"], r["in_tok"], r["cache_tok"], r["out_tok"], r["usd"], r["note"]))
        db.commit()
        rows.append(r)
        if len(rows) >= 2 and not any(x["answered"] for x in rows):          # it cannot be reached: two unanswered tasks are enough to know
            break
    return dict(grade(rows), model=name, effort=effort, family=fam, at=at)


def grade(rows: list[dict]) -> dict:
    """One line for a set of results: the score weighted by level, how much passed, how much needed a second try."""
    if not rows:
        return {"tasks": 0}
    answered = [r for r in rows if r.get("answered", True)]
    rows_all, rows = rows, answered or rows                 # a task that got no reply says nothing about quality: it is counted beside the score, not in it
    w = sum(r["level"] for r in rows)
    fixes = [r for r in rows if r["kind"] == "fix"]
    score = sum(r["level"] * r["score"] for r in rows) / w
    hard = [r["score"] for r in rows if r["level"] >= 4]
    cost = [r["usd"] for r in rows if r.get("usd") is not None]
    return {"tasks": len(rows_all), "answered": len(answered), "score": round(score, 3), "passed": sum(r["passed"] for r in rows), "hard": round(statistics.mean(hard), 2) if hard else None,
            "rework": round(sum(1 for r in fixes if r["attempts"] > 1) / len(fixes), 2) if fixes else None,
            "by_kind": {k: round(statistics.mean(r["score"] for r in rows if r["kind"] == k), 2) for k in sorted({r["kind"] for r in rows})},
            "median_s": round(statistics.median(r["secs"] for r in rows), 1), "usd": round(sum(cost), 4) if cost else None,
            # a model that leaves most tasks unanswered is no "A", however good the few answers were
            "band": "没测成" if not answered else "多数没答" if len(answered) * 2 < len(rows_all) else "A" if score >= 0.85 else "B" if score >= 0.7 else "C" if score >= 0.5 else "D"}


def latest(db, days: int = 45) -> list[dict]:
    """The newest full result of every (model, effort), best first."""
    db.executescript(DDL)
    cols = ["at", "model", "effort", "family", "task", "kind", "level", "score", "passed", "attempts", "secs", "in_tok", "cache_tok", "out_tok", "usd", "note"]
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    by: dict[tuple, dict[str, dict]] = {}
    for row in db.execute("SELECT %s FROM eval_run WHERE at>=? ORDER BY id" % ", ".join(cols), (since,)):
        r = dict(zip(cols, tuple(row)))
        r["answered"] = not str(r["note"] or "").startswith("没有答复")
        by.setdefault((r["model"], r["effort"]), {})[r["task"]] = r                # a task run again replaces its older result
    out = [dict(grade(list(rs.values())), model=m, effort=e, family=next(iter(rs.values()))["family"], at=max(r["at"] for r in rs.values())) for (m, e), rs in by.items()]
    return sorted(out, key=lambda g: (-(g.get("score") or 0) if g.get("answered") else 1, g.get("median_s") or 0))


def main(argv: list[str]) -> int:
    import sqlite3
    if argv[:1] == ["list"]:
        for t in TASKS:
            print("%-14s %-9s 难度 %d" % (t["id"], t["kind"], t["level"]))
        return 0
    if argv[:1] == ["run"] and len(argv) >= 2:
        db_path = os.environ.get("EVAL_DB") or str(HOME / ".local/state/dispatch-shadow/core.db")
        db = sqlite3.connect(db_path, timeout=60)
        effort = argv[argv.index("--effort") + 1] if "--effort" in argv else ""
        only = set(argv[argv.index("--only") + 1].split(",")) if "--only" in argv else None
        print(json.dumps(run_model(db, argv[1], effort, only), ensure_ascii=False))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
