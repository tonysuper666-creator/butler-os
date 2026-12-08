#!/usr/bin/env python3
"""Skill/tool lifecycle inside Butler's existing upkeep and planner. No package installation or execution.

The portable probe reads only explicitly scoped skill packages; only bounded fingerprints and
metadata leave a workstation. A trial report is an assertion, not proof of execution: an independent
vendor must review the referenced artifacts before a candidate can enter a limited canary.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOTS = (".claude/skills", ".codex/skills", ".agents/skills")
NAMES = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
ID = re.compile(r"[\w.-]+/[\w.-]+(?:#[\w.-]+)?", re.ASCII)
SHA = re.compile(r"[a-f0-9]{64}")
REV = re.compile(r"[a-f0-9]{40,64}")
SECRET = re.compile(r"(^|[._-])(secret|credential|token|password|cookie|keychain|private[-_]?key)([._-]|$)|\.(pem|p12|pfx|key|kdbx)$", re.I)
LIMIT_FILES = 256
LIMIT_BYTES = 8 * 1024 * 1024
HOSTS = ("studio", "oldmbp", "winbox")
DDL = """
CREATE TABLE IF NOT EXISTS skill_copy(
  machine TEXT, engine TEXT, location TEXT, name TEXT, digest TEXT, state TEXT,
  files INTEGER, bytes INTEGER, flags TEXT, observed_at TEXT,
  PRIMARY KEY(machine,engine,location));
CREATE TABLE IF NOT EXISTS skill_revision(
  machine TEXT, engine TEXT, location TEXT, digest TEXT, observed_at TEXT,
  PRIMARY KEY(machine,engine,location,digest));
CREATE TABLE IF NOT EXISTS skill_upstream(
  candidate TEXT PRIMARY KEY, revision TEXT, checked_at TEXT);
CREATE TABLE IF NOT EXISTS skill_canary(
  candidate TEXT, card TEXT, revision TEXT, package_sha256 TEXT, report_hash TEXT,
  outcome TEXT, author TEXT, reviewer TEXT, quality REAL, seconds REAL, tokens INTEGER, observed_at TEXT,
  PRIMARY KEY(candidate,card));
CREATE TABLE IF NOT EXISTS workstation_observation(
  machine TEXT PRIMARY KEY, observed_at TEXT, doc TEXT);
CREATE TABLE IF NOT EXISTS skill_trial(
  candidate TEXT, report_hash TEXT, author TEXT, card TEXT, verdict TEXT,
  reviewer TEXT, doc TEXT, observed_at TEXT, PRIMARY KEY(candidate,report_hash));
"""


def within(path, roots):
    return any(path == root or root in path.parents for root in roots)


def fingerprint(pkg, roots):
    files, size, flags = 0, 0, set()
    h = hashlib.sha256()
    if not within(pkg.resolve(), roots):
        return None, 0, 0, ["outside-scope"]
    try:
        md = pkg / "SKILL.md"
        if md.is_symlink() or md.stat().st_size > 256 * 1024:
            return None, 0, 0, ["manifest-unverified"]
        manifest = md.read_text(encoding="utf-8")
        header = re.match(r"^---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)", manifest, re.S)
        if not header or not re.search(r"(?m)^name:\s*\S", header[1]) or not re.search(r"(?m)^description:\s*\S", header[1]):
            flags.add("manifest-review")
        if header and re.search(r"(?m)^allowed-tools:", header[1]):
            flags.add("tool-request")
        for parent, dirs, names in os.walk(pkg, followlinks=False):
            pd = Path(parent)
            for d in list(dirs):
                if d.startswith(".") or SECRET.search(d) or (pd / d).is_symlink() or not within((pd / d).resolve(), roots):
                    dirs.remove(d)
                    if d != ".git":
                        flags.add("excluded-content")
            dirs.sort()
            for n in sorted(names):
                p = pd / n
                if n.startswith(".") or SECRET.search(n) or p.is_symlink() or not within(p.resolve(), roots) or not p.is_file():
                    flags.add("excluded-content")
                    continue
                if files >= LIMIT_FILES or size + p.stat().st_size > LIMIT_BYTES:
                    return None, files, size, sorted(flags | {"bounded"})
                data = p.read_bytes()
                if size + len(data) > LIMIT_BYTES:
                    return None, files, size, sorted(flags | {"bounded"})
                rel = p.relative_to(pkg).as_posix()
                if rel.startswith("scripts/") or p.suffix.lower() in {".sh", ".command", ".py", ".ps1", ".exe", ".js", ".bat", ".cmd", ".dll"}:
                    flags.add("executable-content")
                h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
                files += 1
                size += len(data)
    except (OSError, ValueError, UnicodeError):
        return None, files, size, sorted(flags | {"read-incomplete"})
    # A partial fingerprint cannot be advertised as a verified whole package.
    if "excluded-content" in flags or "manifest-review" in flags:
        return None, files, size, sorted(flags)
    return h.hexdigest(), files, size, sorted(flags)


def scan(home=None):
    home = Path(home or Path.home())
    roots = [(home / rel).resolve() for rel in ROOTS if (home / rel).is_dir() and within((home / rel).resolve(), [home.resolve()])]
    found, scanned = [], []
    for rel in ROOTS:
        root = home / rel
        if not root.is_dir() or root.resolve() not in roots:
            continue
        engine = rel.split("/")[0][1:]
        try:
            packages = []
            for p in sorted(root.iterdir()):
                if not NAMES.fullmatch(p.name) or not p.is_dir():
                    continue
                if not within(p.resolve(), roots):
                    packages.append(p)
                    continue
                if (p / "SKILL.md").is_file():
                    packages.append(p)
                else:
                    packages.extend(q for q in sorted(p.iterdir()) if NAMES.fullmatch(q.name) and q.is_dir() and
                                    within(q.resolve(), roots) and (q / "SKILL.md").is_file())
            if len(packages) > 512:
                continue
            for p in packages:
                digest, count, size, flags = fingerprint(p, roots)
                found.append(dict(engine=engine, location=p.relative_to(root).as_posix(), name=p.name,
                                  digest=digest, files=count, bytes=size, flags=flags))
            scanned.append(engine)
        except OSError:
            continue
    return dict(scanned=scanned, copies=found, workstation=workstation())


def read_cmd(args, timeout=8):
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        if p.returncode == 0:
            return p.stdout
    except (OSError, subprocess.TimeoutExpired):
        pass
    return b""


def workstation():
    """Availability facts, not a claim that a VM, build or desktop task actually succeeded."""
    system = platform.system()
    paths = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", os.environ.get("PATH", "")]
    tools = ("git", "python", "python3", "node", "uv", "mise", "agent-browser", "agent-desktop", "xcodebuild",
             "tart", "adb", "dotnet", "wsl", "docker", "devcontainer")
    out = {"os": system, "architecture": platform.machine(), "logical_cpu": os.cpu_count(),
           "commands_found": [x for x in tools if shutil.which(x, path=os.pathsep.join(paths))], "volumes": {}}
    mounts = ("/System/Volumes/Data", "/Volumes/Work") if system == "Darwin" else ("C:\\", "D:\\", "E:\\")
    for p in mounts:
        try:
            d = shutil.disk_usage(p)
            out["volumes"][p] = {"total_gib": round(d.total/2**30, 1), "free_gib": round(d.free/2**30, 1)}
        except OSError:
            pass
    if system == "Darwin":
        raw = read_cmd(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip()
        if raw.isdigit():
            out["ram_gib"] = round(int(raw)/2**30, 1)
        out["wsl"] = None
    elif system == "Windows":
        try:
            import ctypes
            class Memory(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(f"v{i}", ctypes.c_ulonglong) for i in range(7)]
            m = Memory()
            m.length = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                out["ram_gib"] = round(m.v0/2**30, 1)
        except Exception:
            pass
        raw = read_cmd(["wsl.exe", "--list", "--verbose"], 12)
        txt = raw.decode("utf-16-le" if b"\x00" in raw[:50] else "utf-8", errors="replace")
        versions = [int(x) for x in re.findall(r"(?m)[ \t]+([12])\s*$", txt)]
        out["wsl"] = {"reported_distros": len(versions), "wsl2_distros": versions.count(2), "query_ok": bool(raw)}
    return out


def run_host(alias, windows, mode="--probe"):
    if mode not in ("--probe", "--pilot"):
        return None
    # Our fixed, reviewable stdlib probe, not an incoming skill's scripts.
    code = Path(__file__).read_text(encoding="utf-8")
    if windows:
        # Windows command lines are bounded: transmit the program via stdin instead.
        ps = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);$env:PYTHONIOENCODING='utf-8';python - " + mode
        cmd = "powershell -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(ps.encode("utf-16-le")).decode()
    else:
        cmd = "/usr/bin/python3 - " + mode
    try:
        r = subprocess.run(["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias, cmd],
                           input=code.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        if r.returncode == 0:
            return json.loads(r.stdout.decode("utf-8-sig"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def observe(db, machine, result, at):
    if not isinstance(result, dict) or not isinstance(result.get("copies"), list) or not isinstance(result.get("scanned"), list):
        return {"machine": machine, "reached": False}
    copies = result["copies"]
    scanned = set(result["scanned"]) & {"claude", "codex", "agents"}
    changes, count, gaps = [], 0, 0
    for x in copies[:1536]:
        engine, location, name = x.get("engine"), x.get("location"), x.get("name")
        if engine not in scanned or not isinstance(location, str) or not all(NAMES.fullmatch(p) for p in location.split("/")) or len(location.split("/")) > 2 or name != location.split("/")[-1]:
            continue
        digest = x.get("digest")
        if not isinstance(digest, str) or not SHA.fullmatch(digest):
            digest = None
        old = db.execute("SELECT digest,state FROM skill_copy WHERE machine=? AND engine=? AND location=?", (machine, engine, location)).fetchone()
        if old and old[0] and digest and old[0] != digest:
            changes.append(engine + "/" + location)
        count += 1
        gaps += not bool(digest)
        flags = [v for v in x.get("flags", []) if v in {"outside-scope", "manifest-unverified", "manifest-review", "tool-request", "excluded-content", "bounded", "read-incomplete", "executable-content"}]
        db.execute("INSERT OR REPLACE INTO skill_copy VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (machine, engine, location, name, digest, "已观察" if digest else "待核对", int(x["files"]), int(x["bytes"]), json.dumps(flags), at))
        if digest:
            db.execute("INSERT OR IGNORE INTO skill_revision VALUES(?,?,?,?,?)", (machine, engine, location, digest, at))
    # Only a successful scan of a specific root can mark a copy absent; no deletion, and offline hosts retain records.
    for engine in scanned:
        db.execute("UPDATE skill_copy SET state='未发现' WHERE machine=? AND engine=? AND observed_at<>?", (machine, engine, at))
    return dict(machine=machine, reached=True, scanned=sorted(scanned), copies=count, incomplete=gaps, changed=changes)


def report(db, t, put, gh_json=None):
    db.executescript(DDL)
    at = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    results = []
    for mid in HOSTS:
        data = scan() if mid == "studio" else run_host(mid, mid == "winbox")
        results.append(observe(db, mid, data, at))
        if data and isinstance(data.get("workstation"), dict):
            db.execute("INSERT OR REPLACE INTO workstation_observation VALUES(?,?,?)", (mid, at, json.dumps(data["workstation"])))
    seed(db, t, put)
    # Legacy file-presence records are inventory, not proof of benefit.
    db.execute("UPDATE asset SET state='已清点',note='仅证明技能目录存在；不代表收益或安全性。' WHERE kind='技能' AND state='稳定'")
    if gh_json:
        update_sources(db, at, gh_json)
    drift = []
    for name, count in db.execute("SELECT name,count(DISTINCT digest) FROM skill_copy WHERE state='已观察' GROUP BY name HAVING count(DISTINCT digest)>1"):
        drift.append(dict(name=name, variants=count))
    trials = dict(db.execute("SELECT verdict,count(*) FROM skill_trial GROUP BY verdict"))
    db.commit()
    return dict(machines=results, drift=drift, candidate_states=dict(db.execute("SELECT state,count(*) FROM asset WHERE key LIKE 'lab:%' GROUP BY state")), trials=trials, maintenance=maintenance(db, at),
                workstations=workstation_reports(db),
                policy="只读观察；版本差异不是删除建议。待评估→同条件对照→异厂复核→限量试用；未验证不自动执行或安装。")


def workstation_reports(db):
    data=Path(__file__).with_name("data")
    profiles=json.loads((data/"agent_workstations.json").read_text(encoding="utf-8"))["machines"]
    baseline=json.loads((data/"workstation_baseline.json").read_text(encoding="utf-8"))
    pilots={x["machine"]:dict(x,observed_at=baseline["observed_at"]) for x in baseline["results"]}
    out=[]
    for r in db.execute("SELECT * FROM workstation_observation ORDER BY machine"):
        out.append(dict(machine=r[0],observed_at=r[1],**json.loads(r[2]),profile=profiles.get(r[0],{}),
                        synthetic_worktree=pilots.get(r[0],{})))
    return out


def catalog():
    return json.loads(Path(__file__).with_name("data").joinpath("skill_candidates.json").read_text(encoding="utf-8"))


def priorities():
    return {i["id"]: i["priority"] for i in catalog()}


def update_sources(db, at, gh_json):
    # Only fixed catalog repositories, no instruction fetching. Path-specific revision avoids unrelated churn.
    for i in catalog():
        cid = i["id"]
        repo, _, skill = cid.partition("#")
        if not db.execute("SELECT 1 FROM asset WHERE key=?", ("lab:" + cid,)).fetchone():
            continue
        args = ["api", f"repos/{repo}/commits", "-f", "per_page=1", "--method", "GET"]
        if skill:
            args += ["-f", "path=skills/" + skill]
        data = gh_json(*args)
        rev = data[0].get("sha") if isinstance(data, list) and data and isinstance(data[0], dict) else None
        if isinstance(rev, str) and REV.fullmatch(rev):
            db.execute("INSERT OR REPLACE INTO skill_upstream VALUES(?,?,?)", (cid, rev, at))


def parse_trial_key(key):
    if not isinstance(key,str) or not key.startswith("tech:"):
        return "",None
    value = re.sub(r"#\d+$","",key[5:])
    candidate,sep,revision = value.partition("@")
    if not ID.fullmatch(candidate) or (sep and not REV.fullmatch(revision)):
        return "",None
    return candidate, revision or None


def renewals(db):
    """A newly published revision is another trial, not permission to overwrite the accepted one."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_upstream'").fetchone():
        return []
    out=[]
    for r in db.execute("SELECT asset.key,asset.name,asset.licence,asset.latest,asset.note,u.revision,u.candidate FROM skill_upstream u JOIN asset ON asset.key='lab:'||u.candidate WHERE asset.state IN ('试用','稳定','待替换')"):
        trials=[json.loads(x[0]) for x in db.execute("SELECT doc FROM skill_trial WHERE candidate=?",(r[6],))]
        if trials and all(x["revision"]!=r[5] for x in trials):
            out.append(dict(key=r[0],name=r[1],licence=r[2],latest=r[3],note=r[4],id=r[6],renewal=r[5]))
    return out


def maintenance(db, at):
    out = []
    for a in db.execute("SELECT key,state,first_seen FROM asset WHERE key LIKE 'lab:%'"):
        cid = a[0][4:]
        rev = db.execute("SELECT revision,checked_at FROM skill_upstream WHERE candidate=?", (cid,)).fetchone()
        trial = db.execute("SELECT doc,observed_at FROM skill_trial WHERE candidate=? AND verdict='接入' ORDER BY observed_at DESC LIMIT 1", (cid,)).fetchone()
        canary = db.execute("SELECT count(*),sum(outcome='pass'),sum(outcome='regression') FROM skill_canary WHERE candidate=?", (cid,)).fetchone()
        why = []
        if trial and rev and json.loads(trial[0])["revision"] != rev[0]:
            why.append("上游有新修订；保留已验证旧版本，更新需重新对照")
        if a[1] in ("试用", "稳定", "待替换"):
            if canary[2]:
                why.append("有异厂确认的真实工作回退，暂停推广并复查")
            elif not canary[0]:
                why.append("尚无经复核的实际使用记录；不能判定闲置或清理")
        if a[1] == "已归档":
            why.append("不再自动推荐；不删除现有依赖或文件")
        if why:
            out.append({"candidate":cid, "state":a[1], "reasons":why, "reviewed_uses":canary[0]})
    return out


def seed(db, t, put):
    for item in catalog():
        candidate = item["id"]
        assert ID.fullmatch(candidate)
        # Same underlying repository is not opened twice for generic tools already in the existing catalog.
        if "#" not in candidate and db.execute("SELECT 1 FROM asset WHERE key=?", ("repo:" + candidate,)).fetchone():
            continue
        key = "lab:" + candidate
        if not db.execute("SELECT 1 FROM asset WHERE key=?", (key,)).fetchone():
            put(db, key, "技能候选", candidate, t, source=item["source"], licence=item["licence"], note=item["why"])
        db.execute("INSERT OR REPLACE INTO asset_review VALUES(?,?,?,?)", (key, t.strftime("%Y-%m-%d"), "技能与工具实测候选", json.dumps(item, ensure_ascii=False)))


def canonical(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


BASE_CHECKS = ("provenance", "license", "isolated", "same_conditions", "no_regression")


def _valid_token_count(val):
    return type(val) in (float, int) and 1 <= val <= 10000000


def assess(doc):
    """Return an evidence-based *recommendation*, not a verification of the claimed measurements."""
    try:
        if not ID.fullmatch(doc["candidate"]) or not REV.fullmatch(doc["revision"]) or not SHA.fullmatch(doc["package_sha256"]) or not SHA.fullmatch(doc["artifact_sha256"]):
            return None
        if not isinstance(doc["environment"], str) or not SHA.fullmatch(doc["environment"]):
            return None
        checks = doc["checks"]
        if not isinstance(checks, dict) or any(checks.get(k) is not True for k in BASE_CHECKS):
            return None
        if "non_llm_cli" in checks and checks["non_llm_cli"] is not True:
            return None
        non_llm = checks.get("non_llm_cli") is True
        pairs = doc["pairs"]
        if not 3 <= len(pairs) <= 12 or len({p["fixture"] for p in pairs}) != len(pairs):
            return None
        time_gains, token_gains, q, regression = [], [], [], False
        for p in pairs:
            if not SHA.fullmatch(p["fixture"]):
                return None
            b, c = p["baseline"], p["candidate"]
            for r in (b, c):
                for k, low, high in (("quality", 0, 100), ("seconds", 0.001, 86400)):
                    if type(r[k]) not in (float, int) or not low <= r[k] <= high:
                        return None
                if "tokens" not in r:
                    return None
                if non_llm:
                    if r["tokens"] is not None:
                        return None
                elif not _valid_token_count(r["tokens"]):
                    return None
            regression |= c["quality"] < b["quality"]
            q.append(c["quality"] - b["quality"])
            time_gains.append(1 - c["seconds"] / b["seconds"])
            if not non_llm:
                token_gains.append(1 - c["tokens"] / b["tokens"])
        if regression:
            return "不接入"
        time_gain = statistics.median(time_gains)
        if non_llm:
            if time_gain >= -.25 and (time_gain >= .15 or statistics.median(q) >= 10):
                return "接入"
            return "再观察"
        token_gain = statistics.median(token_gains)
        if min(time_gain, token_gain) >= -.25 and (max(time_gain, token_gain) >= .15 or statistics.median(q) >= 10):
            return "接入"
        return "再观察"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def extract(text, tag):
    for line in text.splitlines():
        if line.startswith(tag) and len(line) <= 16000:
            try:
                d = json.loads(line[len(tag):].strip())
                if isinstance(d, dict):
                    yield d
            except ValueError:
                pass


def clean_doc(tag, d):
    """Keep only the protocol's bounded fields. Arbitrary text and unknown fields never enter the ledger."""
    if tag == "【试验】":
        if not assess(d):
            return None
        out = {k:d[k] for k in ("candidate","revision","package_sha256","artifact_sha256","environment")}
        out["checks"] = {k:True for k in BASE_CHECKS}
        if d["checks"].get("non_llm_cli") is True:
            out["checks"]["non_llm_cli"] = True
        out["pairs"] = [{"fixture":p["fixture"], **{k:{m:p[k][m] for m in ("quality","seconds","tokens")} for k in ("baseline","candidate")}} for p in d["pairs"]]
        return out
    if tag in ("【复核】","【技能成果复核】"):
        if any(not isinstance(d.get(k), str) or not SHA.fullmatch(d[k]) for k in ("report_sha256","artifact_sha256")) or d.get("artifacts_checked") is not True:
            return None
        out = {k:d[k] for k in ("report_sha256","artifact_sha256","artifacts_checked")}
        if tag == "【复核】" and d.get("reproduced") is True and d.get("verdict") in ("接入","不接入","再观察"):
            return dict(out,reproduced=True,verdict=d["verdict"])
        if tag == "【技能成果复核】" and d.get("outcome") in ("pass","regression"):
            return dict(out,outcome=d["outcome"])
    if tag == "【技能成果】":
        if not isinstance(d.get("candidate"),str) or not ID.fullmatch(d["candidate"]) or d.get("outcome") not in ("pass","regression"):
            return None
        if any(not isinstance(d.get(k),str) or not regex.fullmatch(d[k]) for k,regex in (("revision",REV),("package_sha256",SHA),("artifact_sha256",SHA))):
            return None
        if any(type(d.get(k)) not in (float,int) or not lo <= d[k] <= hi for k,lo,hi in (("quality",0,100),("seconds",.001,86400))):
            return None
        if "tokens" not in d or (d["tokens"] is not None and not _valid_token_count(d["tokens"])):
            return None
        return {k:d[k] for k in ("candidate","revision","package_sha256","artifact_sha256","outcome","quality","seconds","tokens")}
    return None


TAGS = ("【试验】","【复核】","【技能成果】","【技能成果复核】")


def capture(text):
    out = []
    if not isinstance(text,str) or not any(tag in text for tag in TAGS):
        return out
    for tag in TAGS:
        for raw in extract(text,tag):
            d = clean_doc(tag,raw)
            if d:
                out.append(tag + json.dumps(d,ensure_ascii=False,separators=(",",":")))
    return out[:4]


def skill_messages(c):
    # Existing synthetic test cards and raw read-only callers may have only comments.
    return c.get("skill_comments", c.get("comments", []))


def reviewer_ok(c, roster, author, original_vendor):
    return (str(author).startswith("QA-") and vendor(roster,author) not in ("",original_vendor)
            and any(r.get("agent")==author and r.get("status")=="completed" for r in c.get("runs",[])))



def vendor(roster, author):
    return str((roster.get("agents", {}).get(author) or {}).get("vendor") or "").lower()


def verdicts(cards, roster, store, t):
    """Only comments on the matching trial card, independently reviewed by another vendor.
    The reviewer must independently check the actual artifacts rather than simply repeat the claims.
    A supported positive decision is *canary*, not stable or automatic install.
    """
    events = []
    if not store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset'").fetchone():
        return events
    store.db.executescript(DDL)
    for c in cards:
        meta = c.get("metadata") or {}
        try:
            plan = meta.get("plan") or {}
            plan = json.loads(plan) if isinstance(plan, str) else plan
        except ValueError:
            continue
        if not isinstance(plan, dict):
            continue
        candidate, renewal = parse_trial_key(plan.get("key"))
        if not candidate:
            continue
        for msg in skill_messages(c):
            author = msg.get("by")
            v = vendor(roster, author)
            if not v or not any(r.get("agent")==author and r.get("status")=="completed" for r in c.get("runs",[])):
                continue
            for doc in extract(msg.get("text", ""), "【试验】"):
                if doc.get("candidate") != candidate:
                    continue
                doc = clean_doc("【试验】",doc)
                outcome = assess(doc)
                if not outcome or (renewal and doc["revision"] != renewal):
                    continue
                digest = canonical(doc)
                # Store only the bounded decision data, never arbitrary comments or embedded external instructions.
                safe = {k: doc[k] for k in ("candidate", "revision", "package_sha256", "artifact_sha256", "environment")}
                safe["pairs"] = [{"fixture": p["fixture"], **{k: {m: p[k][m] for m in ("quality", "seconds", "tokens")} for k in ("baseline", "candidate")}} for p in doc["pairs"]]
                reviewers = [r["by"] for r in skill_messages(c) if reviewer_ok(c, roster, r.get("by"), v)
                             and any(a.get("report_sha256") == digest and a.get("artifact_sha256") == doc["artifact_sha256"] and a.get("artifacts_checked") is True and a.get("reproduced") is True and a.get("verdict") == outcome
                                     for a in extract(r.get("text", ""), "【复核】"))]
                if not reviewers:
                    continue
                if store.db.execute("SELECT 1 FROM skill_trial WHERE candidate=? AND report_hash=?", (candidate, digest)).fetchone():
                    continue
                asset = store.db.execute("SELECT key,state FROM asset WHERE key IN (?,?) ORDER BY CASE WHEN key LIKE 'lab:%' THEN 0 ELSE 1 END", ("lab:"+candidate,"repo:"+candidate)).fetchone()
                if not asset or (asset[1] != "待评估" and not (renewal and asset[1] in ("试用","稳定","待替换"))):
                    continue
                at = t.strftime("%Y-%m-%dT%H:%M:%SZ")
                reviewer = reviewers[0]
                store.db.execute("INSERT INTO skill_trial VALUES(?,?,?,?,?,?,?,?)", (candidate, digest, author, c["id"], outcome, reviewer, json.dumps(safe), at))
                state = {"接入":"试用", "不接入":"已归档", "再观察":"受限"}[outcome]
                if renewal and outcome != "接入":
                    # The previously tested revision stays in place; the newer rejected revision is recorded separately.
                    state = asset[1]
                store.db.execute("UPDATE asset SET state=?, note=?, checked_at=? WHERE key=?", (state, "同条件对照，异厂实物复核；不自动安装。证据 "+digest[:12], at, asset[0]))
                events.append(store.audit("skill_trial", t, c["id"], author, candidate=candidate, verdict=outcome, reviewer=reviewer, evidence=digest))
    return events


def canary_verdicts(cards, roster, store, t):
    if not store.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_trial'").fetchone():
        return []
    events = []
    for c in cards:
        if (c.get("metadata") or {}).get("core.hold"):
            continue
        for m in skill_messages(c):
            author = m.get("by")
            v = vendor(roster, author)
            if not v or not any(r.get("agent")==author and r.get("status")=="completed" for r in c.get("runs",[])):
                continue
            for doc in extract(m.get("text", ""), "【技能成果】"):
                doc = clean_doc("【技能成果】",doc)
                if not doc:
                    continue
                cid = doc.get("candidate", "")
                if not isinstance(cid, str) or not ID.fullmatch(cid) or doc.get("outcome") not in ("pass", "regression"):
                    continue
                if any(not isinstance(doc.get(k), str) or not pattern.fullmatch(doc[k])
                       for k, pattern in (("revision", REV), ("package_sha256", SHA), ("artifact_sha256", SHA))):
                    continue
                if any(type(doc.get(k)) not in (float, int) or not lo <= doc[k] <= hi
                       for k, lo, hi in (("quality", 0, 100), ("seconds", 0.001, 86400))):
                    continue
                trial = store.db.execute("SELECT doc,card FROM skill_trial WHERE candidate=? AND verdict='接入' ORDER BY observed_at DESC LIMIT 1", (cid,)).fetchone()
                if not trial or trial[1] == c["id"]:
                    continue
                prev = json.loads(trial[0])
                if any(doc[k] != prev[k] for k in ("revision", "package_sha256")):
                    continue
                trial_non_llm = all(p["baseline"]["tokens"] is None and p["candidate"]["tokens"] is None for p in prev["pairs"])
                if trial_non_llm:
                    if doc["tokens"] is not None:
                        continue
                elif not _valid_token_count(doc["tokens"]):
                    continue
                digest = canonical(doc)
                reviewers = [r["by"] for r in skill_messages(c) if reviewer_ok(c, roster, r.get("by"), v)
                             and any(a.get("report_sha256") == digest and a.get("artifact_sha256") == doc["artifact_sha256"] and a.get("artifacts_checked") is True and a.get("outcome") == doc["outcome"] for a in extract(r.get("text", ""), "【技能成果复核】"))]
                if not reviewers:
                    continue
                asset = store.db.execute("SELECT key,state FROM asset WHERE key IN (?,?)", ("lab:"+cid,"repo:"+cid)).fetchone()
                if not asset or asset[1] not in ("试用","稳定","待替换"):
                    continue
                at = t.strftime("%Y-%m-%dT%H:%M:%SZ")
                cur = store.db.execute("INSERT INTO skill_canary VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(candidate,card) DO UPDATE SET report_hash=excluded.report_hash,outcome='regression',author=excluded.author,reviewer=excluded.reviewer,quality=excluded.quality,seconds=excluded.seconds,tokens=excluded.tokens,observed_at=excluded.observed_at WHERE skill_canary.outcome='pass' AND excluded.outcome='regression' AND skill_canary.revision=excluded.revision AND skill_canary.package_sha256=excluded.package_sha256",
                    (cid,c["id"],doc["revision"],doc["package_sha256"],digest,doc["outcome"],author,reviewers[0],doc["quality"],doc["seconds"],doc["tokens"],at))
                if not cur.rowcount:
                    continue
                successes = store.db.execute("SELECT count(*),count(DISTINCT author),count(DISTINCT reviewer) FROM skill_canary WHERE candidate=? AND revision=? AND package_sha256=? AND outcome='pass'", (cid,doc["revision"],doc["package_sha256"])).fetchone()
                regressions = store.db.execute("SELECT count(*) FROM skill_canary WHERE candidate=? AND revision=? AND package_sha256=? AND outcome='regression'", (cid,doc["revision"],doc["package_sha256"])).fetchone()[0]
                state = "待替换" if regressions else "稳定" if successes[0]>=5 and min(successes[1],successes[2])>=2 else asset[1]
                if state != asset[1]:
                    store.db.execute("UPDATE asset SET state=?,note=?,checked_at=? WHERE key=?", (state,
                        "真实工作异厂复核 %d 次通过、%d 次回退；仅为已验证修订的登记状态，不自动安装或删除。" % (successes[0],regressions),at,asset[0]))
                events.append(store.audit("skill_canary",t,c["id"],author,candidate=cid,reviewer=reviewers[0],outcome=doc["outcome"],state=state,evidence=digest))
    return events


def worktree_pilot():
    """Disposable synthetic repository only. No user repository, auth, downloads or external changes."""
    t0 = time.monotonic()
    git = shutil.which("git")
    if not git:
        return {"passed":False,"stage":"git unavailable"}
    stage = "temp"
    try:
        with tempfile.TemporaryDirectory(prefix="butler-agent-env-") as tmp:
            root = Path(tmp); repo = root / "repo"; repo.mkdir()
            def invoke(*args,cwd=repo):
                env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                           GIT_AUTHOR_NAME="Butler Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                           GIT_COMMITTER_NAME="Butler Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
                for k in ("GIT_DIR","GIT_WORK_TREE","GIT_INDEX_FILE","GIT_OBJECT_DIRECTORY","GIT_ALTERNATE_OBJECT_DIRECTORIES"):
                    env.pop(k,None)
                r = subprocess.run([git,"-c","core.autocrlf=false","-c","commit.gpgsign=false","-c","core.hooksPath="+os.devnull,*args],
                                   cwd=cwd,env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=15)
                if r.returncode:
                    raise RuntimeError
                return r.stdout
            fixture = b"def twice(x):\n    return x * 2\n"
            stage="init"; invoke("init","-q")
            (repo/"fixture.py").write_bytes(fixture)
            invoke("add","fixture.py"); invoke("commit","-qm","synthetic fixture")
            stage="worktree"; tree=root/"isolated"; invoke("worktree","add","--detach",str(tree),"HEAD")
            expected=hashlib.sha256(fixture).hexdigest()
            actual=hashlib.sha256((tree/"fixture.py").read_bytes()).hexdigest()
            stage="isolated build"
            # Execute only the known, fixed synthetic fixture, not a third-party package.
            p=subprocess.run([sys.executable,"-I","-B","-c","from pathlib import Path; ns={}; exec(compile(Path('fixture.py').read_bytes(),'fixture','exec'),ns); assert ns['twice'](21)==42"],cwd=tree,stdin=subprocess.DEVNULL,capture_output=True,timeout=10)
            if p.returncode or expected!=actual:
                raise RuntimeError
            (tree/"fixture.py").write_bytes(fixture+b"# isolated change\n")
            if (repo/"fixture.py").read_bytes()!=fixture or invoke("status","--porcelain").strip():
                raise RuntimeError
            stage="release";invoke("worktree","remove","--force",str(tree))
            if tree.exists():
                raise RuntimeError
        return {"passed":True,"fixture_sha256":expected,"seconds":round(time.monotonic()-t0,3),"cleanup":True}
    except (OSError,RuntimeError,subprocess.TimeoutExpired):
        return {"passed":False,"stage":stage}


if __name__ == "__main__":
    if "--probe" in sys.argv:
        print(json.dumps(scan(), ensure_ascii=True))
    elif "--pilot" in sys.argv:
        print(json.dumps(worktree_pilot(), ensure_ascii=True))
