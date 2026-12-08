#!/usr/bin/env python3
"""CI watch: the self-hosted runner pools are watched and fallen back by a program, not by a person or a controller session.

Runs every five minutes on Studio, started by the dispatch core's own timer (dispatch_shadow.ops_tick): one timer, one
operations layer, and its findings go onto the same system page (CI_WATCH.json is read by dispatch_shadow.py).

Rules (handed over by the main session on 12-06, TON-2495 / TON-2505):
  fall back   a pool whose runners are all offline for three rounds in a row while jobs wait for it loses its keys in the
              repository variable CI_RUNNERS, so its jobs go to GitHub-hosted machines. The variable is read again right
              before the change and a key is removed only while it still points at this pool. Runs that already wait on
              the pool's label are cancelled and re-run, because a queued job keeps the label it was created with.
  restore     only keys this program removed are put back, once the pool has been online three rounds in a row.
  not offline a failed API call is not a round (it neither counts nor resets); a busy runner is online; single-use runners
              re-register between jobs, so one missing runner means nothing: only the whole pool counts.
  slot health the Studio slots log "stopped while booting" every ten seconds when the ci account has no graphical session
              (after a reboot). A sharp rise goes to the owner's list: only he can log in with Screen Sharing.
  spend       once a day the hosted minutes of the last 24 hours are counted; anything above zero is shown.
Nothing here starts, stops or reconfigures a runner, and no credential is read or written.

CI_WATCH_DRY=1 says what would be done and changes nothing. CI_WATCH_FAKE_OFFLINE=<pool> and CI_WATCH_FAKE_QUEUED=<n>
(with CI_WATCH_DRY) are for drills.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import glob
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

HOME = Path.home()
STATE_DIR = Path(os.environ.get("CI_WATCH_STATE", HOME / ".local/state/ci-watch"))
OUT_FILE = Path(os.environ.get("DISPATCH_SHADOW_OUT", HOME / ".local/state/shared-chats/digest-out/memory")) / "CI_WATCH.json"
GH = "/opt/homebrew/bin/gh"
MULTICA = [str(HOME / ".local/bin/multica"), "--profile", "desktop-api.multica.ai"]
VARIABLE = "CI_RUNNERS"
TAG = "【CI 看守】"
PACE_SECS = 270                 # rounds are five minutes apart whoever wakes the watch
ROUNDS = 3                      # rounds in a row (five minutes each) before a pool is fallen back or restored
BOOT_FAILS_PER_HOUR = 20        # a healthy slot logs a handful; a slot without a graphical session logs hundreds
MULTIPLIER = {"linux": 1, "windows": 2, "macos": 10}     # billed minutes per real minute on a private repository
POOLS = [
    {"label": "nb-ovh-linux", "keys": ["linux", "checks"], "card": "TON-2495", "name": "VPS 上的 Linux 池", "logs": None,
     "owner_fix": None},
    {"label": "nb-studio-macos", "keys": ["macos"], "card": "TON-2505", "name": "Studio 上的 macOS 池", "logs": "/Library/Logs/nbci/macos-slot-[0-9].log",
     "owner_fix": "用系统自带的屏幕共享登录 Studio 的 ci 账户（不要用悠悠远程，切换用户会断开）"},
]


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat((s or "")[:19]).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def dry() -> bool:
    return bool(os.environ.get("CI_WATCH_DRY"))


# ---------------------------------------------------------------- decisions (no I/O; this is what the tests cover)

def pool_counts(runners: list[dict], label: str) -> dict:
    mine = [r for r in runners if str(r.get("name") or "").startswith(label)]
    return {"total": len(mine), "online": sum(1 for r in mine if r.get("status") == "online"), "busy": sum(1 for r in mine if r.get("busy"))}


def step(ps: dict, online: int | None) -> dict:
    """One round for one pool. None means the question could not be asked: nothing is counted and nothing is reset."""
    ps = dict(ps)
    if online is None:
        return ps
    if online == 0:
        ps["down"], ps["up"] = int(ps.get("down") or 0) + 1, 0
    else:
        ps["down"], ps["up"] = 0, int(ps.get("up") or 0) + 1
    return ps


def plan_fallback(pool: dict, ps: dict, queued: int, current: dict | None) -> dict | None:
    """The variable without this pool's keys, when the pool has been dark long enough and somebody is waiting for it.
    Only keys that still point at this pool are touched; somebody who pointed a key elsewhere is left alone."""
    if int(ps.get("down") or 0) < ROUNDS or queued <= 0 or not isinstance(current, dict):
        return None
    drop = {k: current[k] for k in pool["keys"] if current.get(k) == pool["label"]}
    if not drop:
        return None
    return {"value": {k: v for k, v in current.items() if k not in drop}, "removed": drop}


def plan_restore(pool: dict, ps: dict, current: dict | None) -> dict | None:
    """Put back what this program took out, and only that, once the pool has been back long enough."""
    removed = ps.get("removed") or {}
    if not removed or int(ps.get("up") or 0) < ROUNDS or not isinstance(current, dict):
        return None
    back = {k: v for k, v in removed.items() if k not in current}
    return {"value": dict(current, **back), "restored": back}


def boot_rise(samples: list[list], t: dt.datetime, total: int) -> tuple[list[list], int]:
    """Keep an hour of (time, running total of failed boots) and say how many were added in that hour."""
    keep = [s for s in samples if (parse_ts(s[0]) or t) >= t - dt.timedelta(hours=1)] + [[stamp(t), total]]
    return keep, max(0, total - min(s[1] for s in keep))


def job_kind(job: dict) -> str:
    labels = " ".join(job.get("labels") or []).lower()
    if "self-hosted" in labels or str(job.get("runner_group_name") or "").lower() not in ("", "github actions"):
        return "self"
    return "macos" if "macos" in labels else "windows" if "windows" in labels else "linux"


def hosted_minutes(jobs: list[dict]) -> dict:
    """Real minutes on GitHub-hosted machines, each job rounded up, by system."""
    tot = {"linux": 0, "macos": 0, "windows": 0}
    for j in jobs:
        a, b = parse_ts(j.get("started_at")), parse_ts(j.get("completed_at"))
        k = job_kind(j)
        if not a or not b or k == "self" or j.get("conclusion") == "skipped":
            continue
        tot[k] += math.ceil(max(0, (b - a).total_seconds()) / 60)
    return tot


def waiting_on(jobs: list[dict], label: str) -> list[dict]:
    return [j for j in jobs if j.get("status") == "queued" and label in (j.get("labels") or [])]


def regressions(runs: list[dict]) -> list[dict]:
    """Workflows whose latest finished runs on the default branch failed twice or more in a row. Once can be a flake; twice
    is a regression somebody has to fix. The planner opens the card (fleet/planner.py); this only states the fact."""
    by: dict[str, list[dict]] = {}
    for r in sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True):
        if r.get("status") == "completed" and r.get("conclusion") in ("success", "failure", "timed_out") and r.get("event") in ("push", "schedule", "workflow_dispatch"):
            by.setdefault(r.get("name") or str(r.get("workflow_id")), []).append(r)
    out = []
    for name, rs in sorted(by.items()):
        streak = []
        for r in rs:
            if r["conclusion"] == "success":
                break
            streak.append(r)
        if len(streak) >= 2:
            out.append({"workflow": name, "fails": len(streak), "sha": streak[-1].get("head_sha"), "since": streak[-1].get("created_at"), "runs": [r["id"] for r in streak[:3]]})
    return out


_PR_CARD_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,6}-\d+)(?![0-9])")


def extract_pr_card(pr: dict) -> str | None:
    """Extract owning card ID (e.g. TON-2836) from a PR's branch name, title, or body."""
    branch = str(pr.get("headRefName") or (pr.get("head") or {}).get("ref") or "")
    for blob in (branch, str(pr.get("title") or ""), str(pr.get("body") or "")[:600]):
        m = _PR_CARD_RE.search(blob)
        if m:
            prefix, num = m.group(1).split("-", 1)
            if prefix.upper() not in ("UTF", "SHA", "PR", "CVE", "IOS", "MAC"):
                return f"{prefix.upper()}-{num}"
    return None


def should_return_card_to_build(card_status: str | None) -> bool:
    """Only an `in_review` card (waiting on QA for a PR whose CI just failed) is flipped back to `todo`
    so the sole dispatch core routes it back to the owning builder stage instead of sending QA to a red PR."""
    return str(card_status or "").strip().lower() == "in_review"


def pr_ci_bounces(
    runs: list[dict],
    prs: list[dict],
    seen_shas: dict[str, str] | None = None,
) -> tuple[list[dict], dict[str, str]]:
    """Match failing completed CI runs to open PRs and their owning card (absorbed from Agent-Orchestrator).

    - Deduplicates by `(pr_number, head_sha)` in `seen_shas` so each broken commit SHA bounces back
      to the owning card/builder once without spamming every 5-minute tick.
    - Clears `seen_shas[pr]` automatically once a newer commit SHA passes or has no failure,
      and re-triggers cleanly if a subsequent commit SHA introduces a new failure.
    """
    next_seen: dict[str, str] = {}
    prev_seen = dict(seen_shas or {})
    bounces: list[dict] = []

    ordered_runs = sorted(runs or [], key=lambda r: str(r.get("created_at") or ""), reverse=True)
    for pr in prs or []:
        if not isinstance(pr, dict):
            continue
        num = pr.get("number")
        sha = str(pr.get("headRefOid") or (pr.get("head") or {}).get("sha") or "").strip()
        branch = str(pr.get("headRefName") or (pr.get("head") or {}).get("ref") or "").strip()
        if not num or not sha:
            continue
        pr_key = str(num)

        # Latest completed workflow run per workflow name for this exact PR head SHA
        by_wf: dict[str, dict] = {}
        for r in ordered_runs:
            if r.get("status") != "completed" or str(r.get("head_sha") or "") != sha:
                continue
            wf_key = str(r.get("name") or r.get("workflow_id") or "CI")
            if wf_key not in by_wf:
                by_wf[wf_key] = r

        failed_wfs = [
            r for r in by_wf.values()
            if r.get("conclusion") in ("failure", "timed_out")
        ]
        if not failed_wfs:
            continue

        next_seen[pr_key] = sha
        if prev_seen.get(pr_key) == sha:
            continue  # Already bounced this exact SHA once

        primary = failed_wfs[0]
        bounces.append({
            "pr": int(num),
            "card": extract_pr_card(pr),
            "branch": branch,
            "sha": sha,
            "workflows": sorted(str(r.get("name") or r.get("workflow_id") or "CI") for r in failed_wfs),
            "run_id": primary.get("id"),
            "url": primary.get("html_url") or pr.get("url"),
        })

    return bounces, next_seen


# ---------------------------------------------------------------- I/O

def gh_json(*args: str, timeout: int = 60):
    try:
        r = subprocess.run([GH, *args], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return None


def gh_pages(path: str, key: str) -> list[dict] | None:
    """All pages of a list endpoint. --paginate prints one JSON document per page."""
    try:
        r = subprocess.run([GH, "api", "--paginate", path], capture_output=True, text=True, timeout=120)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    out, dec, i, s = [], json.JSONDecoder(), 0, r.stdout
    try:
        while i < len(s):
            while i < len(s) and s[i].isspace():
                i += 1
            if i >= len(s):
                break
            obj, i = dec.raw_decode(s, i)
            out += obj.get(key) or []
    except ValueError:
        return None
    return out


def read_variable(repo: str) -> dict | None:
    d = gh_json("api", "repos/%s/actions/variables/%s" % (repo, VARIABLE))
    try:
        v = json.loads((d or {}).get("value") or "")
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def write_variable(repo: str, value: dict) -> bool:
    r = subprocess.run([GH, "variable", "set", VARIABLE, "--repo", repo, "--body", json.dumps(value, separators=(",", ":"))], capture_output=True, text=True, timeout=60)
    return r.returncode == 0


def queued_jobs(repo: str, label: str) -> tuple[int, list[int]] | None:
    """Jobs waiting for this pool, and the runs they belong to. Jobs waiting for an approval are not waiting for a runner."""
    runs = []
    for status in ("queued", "in_progress"):
        rows = gh_json("api", "repos/%s/actions/runs?status=%s&per_page=40" % (repo, status))
        if rows is None:
            return None
        runs += rows.get("workflow_runs") or []
    n, ids = 0, []
    for r in runs[:60]:
        jobs = gh_json("api", "repos/%s/actions/runs/%s/jobs?filter=latest&per_page=100" % (repo, r["id"]))
        hit = waiting_on((jobs or {}).get("jobs") or [], label)
        if hit:
            n += len(hit)
            ids.append(r["id"])
    return n, ids


def comment(card: str, text: str, key: str) -> None:
    subprocess.run(MULTICA + ["issue", "comment", "add", card, "--content-stdin", "--idempotency-key", key, "--output", "json"],
                   input=TAG + text, capture_output=True, text=True, timeout=60, env=dict(os.environ, PATH="%s/.local/bin:/opt/homebrew/bin:/usr/bin:/bin" % HOME))


def return_card_to_build_if_in_review(card: str, env: dict | None = None) -> bool:
    """Move an `in_review` card back to `todo` when its PR CI fails so the dispatch core re-dispatches build."""
    run_env = env or dict(os.environ, PATH="%s/.local/bin:/opt/homebrew/bin:/usr/bin:/bin" % HOME)
    try:
        r = subprocess.run(MULTICA + ["issue", "get", card, "--output", "json"], capture_output=True, text=True, timeout=30, env=run_env)
        if r.returncode != 0:
            return False
        doc = json.loads(r.stdout or "{}")
        if not should_return_card_to_build(doc.get("status")):
            return False
        u = subprocess.run(MULTICA + ["issue", "status", card, "todo"], capture_output=True, text=True, timeout=30, env=run_env)
        return u.returncode == 0
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return False


def failed_boots(pattern: str) -> int | None:
    n = 0
    files = glob.glob(pattern)
    if not files:
        return None
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                n += sum(1 for line in fh if "stopped while booting" in line)
        except OSError:
            return None
    return n


def daily_spend(repo: str, t: dt.datetime) -> dict | None:
    runs = gh_pages("repos/%s/actions/runs?created=>=%s&per_page=100" % (repo, stamp(t - dt.timedelta(hours=24))), "workflow_runs")
    if runs is None:
        return None
    jobs = []
    for r in runs[:1500]:
        d = gh_json("api", "repos/%s/actions/runs/%s/jobs?per_page=100" % (repo, r["id"]))
        jobs += (d or {}).get("jobs") or []
    m = hosted_minutes(jobs)
    return {"at": stamp(t), "runs": len(runs), "hosted_minutes": m, "billed_minutes": sum(m[k] * MULTIPLIER[k] for k in m)}


def main() -> int:
    import dispatch_shadow as core
    repo, t = core.repo_slug(), now()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0                                                    # the previous round is still asking GitHub
    state = core.load_json(STATE_DIR / "state.json", {})
    last = parse_ts(state.get("at"))
    if last and (t - last).total_seconds() < PACE_SECS and not dry():
        return 0                                                    # woken by an event shortly after the last round: a round is five minutes
    pools_state = state.setdefault("pools", {})
    runners = gh_pages("repos/%s/actions/runners?per_page=100" % repo, "runners") if repo else None
    current = None
    alerts, rows, did = [], [], []
    fake_off, fake_q = os.environ.get("CI_WATCH_FAKE_OFFLINE") if dry() else None, os.environ.get("CI_WATCH_FAKE_QUEUED") if dry() else None
    for pool in POOLS:
        ps = pools_state.get(pool["label"]) or {}
        counts = pool_counts(runners, pool["label"]) if runners is not None else None
        online = None if counts is None else 0 if fake_off == pool["label"] else counts["online"]
        ps = step(ps, online)
        if fake_off == pool["label"]:
            ps["down"] = ROUNDS
        queued = None
        if int(ps.get("down") or 0) >= ROUNDS and not ps.get("removed"):
            q = (int(fake_q), []) if fake_q else queued_jobs(repo, pool["label"])
            if q is not None:
                queued, run_ids = q
                current = read_variable(repo)                       # read again right before deciding
                plan = plan_fallback(pool, ps, queued, current)
                if plan and dry():
                    did.append("演练：会从 %s 删掉 %s，并重跑 %d 个等在这个池上的运行" % (VARIABLE, "、".join(plan["removed"]), len(run_ids)))
                elif plan and write_variable(repo, plan["value"]):
                    ps.update(removed=plan["removed"], removed_at=stamp(t), up=0)
                    rerun = []
                    for rid in run_ids[:10]:                           # a queued job keeps its label: cancel and run again under the new variable
                        ok = subprocess.run([GH, "run", "cancel", str(rid), "--repo", repo], capture_output=True, timeout=60).returncode == 0
                        ok = ok and subprocess.run([GH, "run", "rerun", str(rid), "--repo", repo], capture_output=True, timeout=60).returncode == 0
                        rerun.append("%s%s" % (rid, "" if ok else "（没重跑成）"))
                    did.append("回退：%s 连续 %d 轮全部离线，%d 个作业在等，已从 %s 删掉 %s" % (pool["name"], ps["down"], queued, VARIABLE, "、".join(plan["removed"])))
                    comment(pool["card"], "回退：%s 的 runner 连续 %d 分钟全部离线，有 %d 个作业在等，已从 `%s` 删掉 %s，这些作业改走 GitHub 托管机。等在这个池上的运行已取消重跑：%s。"
                            "池子连续 %d 分钟在线后，程序自己把键加回。%s" % (pool["name"], ps["down"] * 5, queued, VARIABLE, "、".join("`%s`" % k for k in plan["removed"]),
                                                                    "、".join(rerun) or "没有", ROUNDS * 5, "需要负责人：%s。" % pool["owner_fix"] if pool["owner_fix"] else ""),
                            "ci-fallback-%s-%s" % (pool["label"], stamp(t)[:13]))
        if ps.get("removed"):
            current = read_variable(repo)
            plan = plan_restore(pool, ps, current)
            if plan and not dry() and write_variable(repo, plan["value"]):
                did.append("恢复：%s 已连续 %d 轮在线，把 %s 加回 %s" % (pool["name"], ps["up"], "、".join(plan["restored"]) or "（键已被别人加回）", VARIABLE))
                comment(pool["card"], "恢复：%s 的 runner 已连续 %d 分钟在线，%s 已加回 `%s`，作业回到自托管。" % (
                    pool["name"], ps["up"] * 5, "、".join("`%s`" % k for k in plan["restored"]) or "键已经在", VARIABLE), "ci-restore-%s-%s" % (pool["label"], stamp(t)[:13]))
                ps.pop("removed", None)
                ps.pop("removed_at", None)
            else:
                alerts.append({"level": "warn", "who": "owner" if pool["owner_fix"] else None, "card": pool["card"],
                               "text": "%s 已回退到 GitHub 托管机（%s 起），在花托管分钟%s" % (pool["name"], (ps.get("removed_at") or "")[11:16] + "Z", "；" + pool["owner_fix"] if pool["owner_fix"] else "")})
        elif int(ps.get("down") or 0) >= ROUNDS:
            alerts.append({"level": "warn", "who": "owner" if pool["owner_fix"] else None, "card": pool["card"],
                           "text": "%s 连续 %d 分钟全部离线%s%s" % (pool["name"], ps["down"] * 5, "，现在没有作业在等，先不回退" if queued == 0 else "",
                                                             "；" + pool["owner_fix"] if pool["owner_fix"] else "")})
        if pool["logs"]:
            total = failed_boots(pool["logs"])
            if total is not None:
                ps["boots"], rise = boot_rise(ps.get("boots") or [], t, total)
                ps["boot_rise"] = rise
                if rise >= BOOT_FAILS_PER_HOUR:
                    alerts.append({"level": "warn", "who": "owner", "card": pool["card"],
                                   "text": "%s 的槽位一小时内启动失败 %d 次，多半是 Studio 重启后 ci 账户没有图形登录；%s" % (pool["name"], rise, pool["owner_fix"])})
        pools_state[pool["label"]] = ps
        rows.append({"label": pool["label"], "name": pool["name"], "card": pool["card"], **(counts or {"total": None, "online": None, "busy": None}),
                     "down_rounds": ps.get("down") or 0, "up_rounds": ps.get("up") or 0, "removed": sorted(ps.get("removed") or {}), "queued": queued, "boot_fails_last_hour": ps.get("boot_rise")})
    if repo and not state.get("branch"):
        state["branch"] = (gh_json("api", "repos/%s" % repo) or {}).get("default_branch")
    done_runs = gh_json("api", "repos/%s/actions/runs?branch=%s&status=completed&per_page=100" % (repo, state["branch"])) if repo and state.get("branch") else None
    if done_runs is not None:                                       # GitHub did not answer: keep what was known, a regression does not go away by itself
        state["regressions"] = regressions(done_runs.get("workflow_runs") or [])
    pr_runs_doc = gh_json("api", "repos/%s/actions/runs?event=pull_request&status=completed&per_page=60" % repo) if repo else None
    open_prs = gh_json("api", "repos/%s/pulls?state=open&per_page=40" % repo) if repo else None
    if isinstance(pr_runs_doc, dict) and isinstance(open_prs, list):
        new_bounces, next_seen = pr_ci_bounces(pr_runs_doc.get("workflow_runs") or [], open_prs, state.get("pr_seen_shas"))
        state["pr_seen_shas"] = next_seen
        state["pr_bounces"] = new_bounces
        for b in new_bounces:
            if b.get("card") and not dry():
                reopened = return_card_to_build_if_in_review(b["card"], core.ENV)
                b["returned_to_build"] = reopened
                if reopened:
                    did.append("打回开发：%s 因 PR #%d（%s）CI 失败从 in_review 退回 todo" % (b["card"], b["pr"], b["sha"][:8]))
                comment(
                    b["card"],
                    "PR #%d（分支 `%s`，提交 `%s`）云端 CI 未通过（%s）%s，请拥有该分支的开发工序直接按失败日志修回（运行：%s）。"
                    % (
                        b["pr"],
                        b["branch"],
                        b["sha"][:8],
                        "、".join(b["workflows"]),
                        "，已从待验收退回待开发" if reopened else "",
                        b.get("url") or b.get("run_id"),
                    ),
                    "ci-pr-bounce-%d-%s" % (b["pr"], b["sha"][:12]),
                )
    spend = state.get("spend") or {}
    started = parse_ts(state.get("spend_started"))
    due = repo and (not dry() or os.environ.get("CI_WATCH_SPEND_NOW")) and not (started and (t - started).total_seconds() < 3600) and (
        not spend.get("at") or (t - (parse_ts(spend["at"]) or t)).total_seconds() >= 24 * 3600 or os.environ.get("CI_WATCH_SPEND_NOW"))
    if (spend.get("billed_minutes") or 0) > 0:
        m = spend["hosted_minutes"]
        alerts.append({"level": "info", "who": None, "card": "TON-2495",
                       "text": "最近 24 小时用了 GitHub 托管机：Linux %d、macOS %d、Windows %d 分钟（按倍率折合 %d 计费分钟，是估算）" % (m["linux"], m["macos"], m["windows"], spend["billed_minutes"])})
    if runners is None:
        alerts.append({"level": "info", "who": None, "card": None, "text": "这一轮问不到 GitHub 的 runner 列表，没有计数也没有清零"})
    if not dry():
        state["at"] = stamp(t)
        core.save_json(STATE_DIR / "state.json", state)
        core.save_json(OUT_FILE, {"schema": 1, "updated_at": stamp(t), "variable": VARIABLE, "pools": rows, "alerts": alerts, "spend": spend or None, "did": did,
                                   "regressions": state.get("regressions") or [], "pr_bounces": state.get("pr_bounces") or []})
    line = "[%s] ci watch%s: %s%s%s" % (stamp(t), " (dry)" if dry() else "", "; ".join("%s %s/%s online, down %s" % (r["label"], r["online"], r["total"], r["down_rounds"]) for r in rows),
                                      " | " + " | ".join(did) if did else "", " | alerts: %d" % len(alerts) if alerts else "")
    print(line, flush=True)
    if not dry():
        with open(STATE_DIR / "ci-watch.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    if due:                                                         # hundreds of API calls: done after the round and outside the lock, so the next rounds still count
        if not dry():
            state["spend_started"] = stamp(t)
            core.save_json(STATE_DIR / "state.json", state)
        fcntl.flock(lock, fcntl.LOCK_UN)
        s = daily_spend(repo, t)
        if s and dry():
            print("spend (dry): %s" % json.dumps(s, ensure_ascii=False), flush=True)
        elif s:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = core.load_json(STATE_DIR / "state.json", {})
            state["spend"] = s
            core.save_json(STATE_DIR / "state.json", state)
            doc = core.load_json(OUT_FILE, None)
            if isinstance(doc, dict):
                doc["spend"] = s
                core.save_json(OUT_FILE, doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
