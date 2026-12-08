#!/usr/bin/env python3
"""Atomic crash-recovery work checkpoints ("Beads") & time-decay memory compactor.

Architecture & Authority Boundary (per cross-director convergence contract):
- `dispatch_shadow` leases and Multica runs remain the **sole dispatch & assignment authority**.
  `BeadStore` NEVER acts as a second scheduler; its checkpoints attach directly to existing
  `(card_id, lease_id, run_id)` records so a seat resuming after context rollover, timeout,
  or machine failover inherits the exact `branch`, `head_sha`, `step_done`, and `next_step`.
- `parse_structured_receipt_shadow(text)` extracts structured card-comment receipts in
  **shadow-read mode only** (never replacing `last_check` or cross-vendor QA hard gates).
- `decay_rank_memories(...)` applies exponential half-life decay exclusively to transient
  operational/chore notes (`sync/shared_chats_digest.py`), while permanent owner decisions
  and redlines are pinned at weight `>= 1.0` and never decay.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

BEAD_DDL = """
CREATE TABLE IF NOT EXISTS bead_checkpoint (
    card_id TEXT PRIMARY KEY,
    agent TEXT NOT NULL,
    state TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    head_sha TEXT NOT NULL DEFAULT '',
    step_done TEXT NOT NULL DEFAULT '',
    next_step TEXT NOT NULL DEFAULT '',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    claimed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    lease_until TEXT NOT NULL,
    epoch INTEGER NOT NULL DEFAULT 1,
    lease_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS bead_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL,
    at TEXT NOT NULL,
    agent TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bead_event_card_idx ON bead_event(card_id, id);
"""

PERMANENT_MEMORY_KINDS = frozenset({"redline", "decision", "rule"})


def _utc_now(t: dt.datetime | None = None) -> dt.datetime:
    if t is None:
        return dt.datetime.now(dt.timezone.utc)
    return t.astimezone(dt.timezone.utc) if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return _utc_now(t).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
        return d.astimezone(dt.timezone.utc) if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


class BeadStore:
    """SQLite-backed atomic checkpoint & optimistic lease ledger for multi-agent handoffs."""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.path, isolation_level=None)
        if self.path != ":memory:":
            self.con.execute("PRAGMA journal_mode=WAL")
            self.con.execute("PRAGMA busy_timeout=5000")
        self.con.executescript(BEAD_DDL)
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(bead_checkpoint)").fetchall()}
        for col in ("lease_id", "run_id"):
            if col not in cols:
                self.con.execute(f"ALTER TABLE bead_checkpoint ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        self.con.close()

    def _row_to_dict(self, row: tuple | None) -> dict[str, Any] | None:
        if not row:
            return None
        return {
            "card_id": row[0],
            "agent": row[1],
            "state": row[2],
            "branch": row[3],
            "head_sha": row[4],
            "step_done": row[5],
            "next_step": row[6],
            "blockers": json.loads(row[7] or "[]"),
            "artifacts": json.loads(row[8] or "[]"),
            "claimed_at": row[9],
            "updated_at": row[10],
            "lease_until": row[11],
            "epoch": int(row[12]),
            "lease_id": row[13] if len(row) > 13 else "",
            "run_id": row[14] if len(row) > 14 else "",
        }

    def get(self, card_id: str) -> dict[str, Any] | None:
        row = self.con.execute(
            "SELECT card_id, agent, state, branch, head_sha, step_done, next_step, "
            "blockers_json, artifacts_json, claimed_at, updated_at, lease_until, epoch, "
            "lease_id, run_id FROM bead_checkpoint WHERE card_id=?",
            (card_id,),
        ).fetchone()
        return self._row_to_dict(row)

    def claim(
        self,
        card_id: str,
        agent: str,
        *,
        ttl_sec: int = 1800,
        branch: str = "",
        head_sha: str = "",
        lease_id: str = "",
        run_id: str = "",
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Claim or take over an expired/completed bead atomically.

        Returns `{"ok": True, "resumed": bool, "previous_agent": ..., "bead": ...}` or
        `{"ok": False, "conflict_agent": ..., "lease_until": ...}` when another seat's lease is active.
        """
        t = _utc_now(now)
        now_s = _iso(t)
        until_s = _iso(t + dt.timedelta(seconds=max(30, int(ttl_sec))))

        self.con.execute("BEGIN IMMEDIATE")
        try:
            cur = self.get(card_id)
            if cur is not None:
                cur_until = _parse_iso(cur["lease_until"])
                lease_active = bool(
                    cur["state"] == "in_progress"
                    and cur_until is not None
                    and cur_until > t
                )
                if lease_active and cur["agent"] != agent:
                    self.con.execute("ROLLBACK")
                    return {
                        "ok": False,
                        "conflict_agent": cur["agent"],
                        "lease_until": cur["lease_until"],
                        "bead": cur,
                    }

                new_epoch = cur["epoch"] + (0 if cur["agent"] == agent and lease_active else 1)
                resumed = bool(cur["step_done"] or cur["next_step"] or cur["head_sha"])
                prev_agent = cur["agent"]
                self.con.execute(
                    "UPDATE bead_checkpoint SET agent=?, state='in_progress', "
                    "branch=COALESCE(NULLIF(?, ''), branch), "
                    "head_sha=COALESCE(NULLIF(?, ''), head_sha), "
                    "lease_id=COALESCE(NULLIF(?, ''), lease_id), "
                    "run_id=COALESCE(NULLIF(?, ''), run_id), "
                    "updated_at=?, lease_until=?, epoch=? WHERE card_id=?",
                    (agent, branch, head_sha, lease_id, run_id, now_s, until_s, new_epoch, card_id),
                )
                self.con.execute(
                    "INSERT INTO bead_event(card_id, at, agent, kind, payload_json) VALUES(?,?,?,?,?)",
                    (
                        card_id,
                        now_s,
                        agent,
                        "reclaim" if prev_agent != agent else "renew",
                        json.dumps({"previous_agent": prev_agent, "epoch": new_epoch}, ensure_ascii=False),
                    ),
                )
                self.con.execute("COMMIT")
                return {
                    "ok": True,
                    "resumed": resumed,
                    "previous_agent": prev_agent,
                    "bead": self.get(card_id),
                }

            self.con.execute(
                "INSERT INTO bead_checkpoint("
                "card_id, agent, state, branch, head_sha, step_done, next_step, "
                "blockers_json, artifacts_json, claimed_at, updated_at, lease_until, epoch, lease_id, run_id"
                ") VALUES(?,?,'in_progress',?,?,'','','[]','[]',?,?,?,1,?,?)",
                (card_id, agent, branch, head_sha, now_s, now_s, until_s, lease_id, run_id),
            )
            self.con.execute(
                "INSERT INTO bead_event(card_id, at, agent, kind, payload_json) VALUES(?,?,?,?,?)",
                (card_id, now_s, agent, "claim", json.dumps({"branch": branch, "head_sha": head_sha}, ensure_ascii=False)),
            )
            self.con.execute("COMMIT")
            return {"ok": True, "resumed": False, "previous_agent": None, "bead": self.get(card_id)}
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def checkpoint(
        self,
        card_id: str,
        agent: str,
        *,
        step_done: str,
        next_step: str,
        branch: str = "",
        head_sha: str = "",
        blockers: list[str] | tuple[str, ...] = (),
        artifacts: list[str] | tuple[str, ...] = (),
        ttl_sec: int = 1800,
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Record a mid-task checkpoint and extend the active lease."""
        t = _utc_now(now)
        now_s = _iso(t)
        until_s = _iso(t + dt.timedelta(seconds=max(30, int(ttl_sec))))
        cur = self.get(card_id)
        if cur is None:
            self.claim(card_id, agent, ttl_sec=ttl_sec, branch=branch, head_sha=head_sha, now=t)
            cur = self.get(card_id)
        assert cur is not None
        if cur["state"] == "in_progress" and cur["agent"] != agent:
            cur_until = _parse_iso(cur["lease_until"])
            if cur_until and cur_until > t:
                raise PermissionError(f"{card_id} is currently leased by {cur['agent']} until {cur['lease_until']}")

        merged_artifacts = list(dict.fromkeys([*(cur.get("artifacts") or []), *artifacts]))
        self.con.execute("BEGIN IMMEDIATE")
        try:
            self.con.execute(
                "UPDATE bead_checkpoint SET agent=?, state='in_progress', "
                "branch=COALESCE(NULLIF(?, ''), branch), "
                "head_sha=COALESCE(NULLIF(?, ''), head_sha), "
                "step_done=?, next_step=?, blockers_json=?, artifacts_json=?, "
                "updated_at=?, lease_until=? WHERE card_id=?",
                (
                    agent,
                    branch,
                    head_sha,
                    step_done.strip(),
                    next_step.strip(),
                    json.dumps(list(blockers), ensure_ascii=False),
                    json.dumps(merged_artifacts, ensure_ascii=False),
                    now_s,
                    until_s,
                    card_id,
                ),
            )
            self.con.execute(
                "INSERT INTO bead_event(card_id, at, agent, kind, payload_json) VALUES(?,?,?,?,?)",
                (
                    card_id,
                    now_s,
                    agent,
                    "checkpoint",
                    json.dumps(
                        {"step_done": step_done.strip(), "next_step": next_step.strip(), "head_sha": head_sha},
                        ensure_ascii=False,
                    ),
                ),
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        out = self.get(card_id)
        assert out is not None
        return out

    def complete(self, card_id: str, agent: str, *, summary: str = "", head_sha: str = "", now: dt.datetime | None = None) -> dict[str, Any] | None:
        t = _utc_now(now)
        now_s = _iso(t)
        cur = self.get(card_id)
        if cur is None:
            return None
        self.con.execute("BEGIN IMMEDIATE")
        try:
            self.con.execute(
                "UPDATE bead_checkpoint SET agent=?, state='completed', "
                "head_sha=COALESCE(NULLIF(?, ''), head_sha), "
                "step_done=COALESCE(NULLIF(?, ''), step_done), next_step='', blockers_json='[]', "
                "updated_at=?, lease_until=? WHERE card_id=?",
                (agent, head_sha, summary.strip(), now_s, now_s, card_id),
            )
            self.con.execute(
                "INSERT INTO bead_event(card_id, at, agent, kind, payload_json) VALUES(?,?,?,?,?)",
                (card_id, now_s, agent, "complete", json.dumps({"summary": summary.strip(), "head_sha": head_sha}, ensure_ascii=False)),
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return self.get(card_id)

    def handoff_capsule(self, card_id: str) -> str:
        """Render a compact crash-recovery brief for an incoming agent picking up `card_id`."""
        b = self.get(card_id)
        if not b or (not b["step_done"] and not b["next_step"] and not b["branch"]):
            return ""
        parts = [f"【Bead 断点续接 · {b['card_id']}（前序工位 {b['agent']} · 第 {b['epoch']} 棒）】"]
        if b["branch"] or b["head_sha"]:
            parts.append(f"- 分支/提交：`{b['branch'] or 'main'}` @ `{b['head_sha'] or 'HEAD'}`")
        if b["step_done"]:
            parts.append(f"- 已完成：{b['step_done']}")
        if b["next_step"]:
            parts.append(f"- 紧接下一步：{b['next_step']}（严禁推翻重做已完成步骤）")
        if b["blockers"]:
            parts.append(f"- 已知阻塞：{'；'.join(b['blockers'])}")
        if b["artifacts"]:
            parts.append(f"- 产物路径：{'、'.join(b['artifacts'][:6])}")
        return "\n".join(parts)

    def events(self, card_id: str) -> list[dict[str, Any]]:
        rows = self.con.execute(
            "SELECT id, at, agent, kind, payload_json FROM bead_event WHERE card_id=? ORDER BY id ASC",
            (card_id,),
        ).fetchall()
        return [
            {"id": r[0], "at": r[1], "agent": r[2], "kind": r[3], "payload": json.loads(r[4] or "{}")}
            for r in rows
        ]


def _norm_mem_fingerprint(text: str) -> str:
    cleaned = re.sub(r"\s+", "", (text or "").lower())
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]


def decay_rank_memories(
    entries: list[dict[str, Any]],
    now: dt.datetime | None = None,
    *,
    half_life_hours: float = 72.0,
    active_cards: set[str] | frozenset[str] = frozenset(),
    limit: int = 40,
    min_score: float = 0.08,
) -> list[dict[str, Any]]:
    """Consolidate shared memory entries using exponential half-life decay.

    - Owner rulings (`kind in {'redline', 'decision', 'rule'}`) NEVER decay (pinned score >= 1.0).
    - Transient notes decay smoothly via `2 ** (-age_hours / half_life_hours)`, receiving a 1.35x
      relevance boost if they reference an active open card ID in `active_cards`.
    - Exact/whitespace-equivalent duplicates keep only the freshest entry.
    """
    t = _utc_now(now)
    hl = max(1.0, float(half_life_hours))

    dedup: dict[str, dict[str, Any]] = {}
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        kind = str(raw.get("kind") or "note").lower().strip()
        at_dt = _parse_iso(raw.get("at")) or t
        fp = _norm_mem_fingerprint(f"{kind}:{text}")
        prev = dedup.get(fp)
        if prev is None or (_parse_iso(prev.get("at")) or at_dt) <= at_dt:
            dedup[fp] = {**raw, "text": text, "kind": kind, "at": _iso(at_dt)}

    scored: list[dict[str, Any]] = []
    for item in dedup.values():
        kind = item["kind"]
        at_dt = _parse_iso(item["at"]) or t
        age_hours = max(0.0, (t - at_dt).total_seconds() / 3600.0)
        if kind in PERMANENT_MEMORY_KINDS:
            score = 1.0 + (0.05 if kind == "redline" else 0.0)
        else:
            base = math.pow(2.0, -age_hours / hl)
            mentions_active = any(cid in item["text"] for cid in active_cards) if active_cards else False
            score = round(min(0.99, base * (1.35 if mentions_active else 1.0)), 4)
            if score < min_score:
                continue
        scored.append({**item, "retention_score": round(score, 4), "age_hours": round(age_hours, 2)})

    scored.sort(key=lambda x: (x["retention_score"], x["at"]), reverse=True)
    return scored[: max(1, int(limit))]


_RECEIPT_OUTCOME_RE = re.compile(r"(?im)^\s*RUN_OUTCOME\s*:\s*([A-Z_]+)\b")
_CHECKPOINT_RE = re.compile(r"(?im)^\s*CHECKPOINT_HEAD\s*:\s*([0-9a-f]{7,40})[ \t]*$")
_RECEIPT_PREPR_RE = re.compile(r"(?im)^\s*PRE-PR-CHECK\s*:\s*(PASS|FAIL)\b")
_RECEIPT_PR_RE = re.compile(r"(?:\bPR\s*#(\d{1,10})\b|/pull/(\d{1,10})\b)", re.I)
_RECEIPT_SHA_RE = re.compile(r"(?i)\b(?:head|commit|sha)\s*[`=:：]?\s*`?([0-9a-f]{7,40})`?")


def parse_structured_receipt_shadow(comment_text: str) -> dict[str, Any] | None:
    """Shadow-only parser extracting structured delivery/QA receipts from card comments.

    Used strictly for shadow comparison & checkpoint hydration — never overrides live
    `last_check` or cross-vendor QA run verification until shadow unsafe-pass rate == 0.
    """
    txt = str(comment_text or "").strip()
    if not txt:
        return None
    m_out = _RECEIPT_OUTCOME_RE.search(txt)
    m_pre = _RECEIPT_PREPR_RE.search(txt)
    m_pr = _RECEIPT_PR_RE.search(txt)
    m_sha = _RECEIPT_SHA_RE.search(txt)
    if not (m_out or m_pre):
        return None
    pr_num = int(m_pr.group(1) or m_pr.group(2)) if m_pr else None
    return {
        "shadow_only": True,
        "run_outcome": m_out.group(1).upper() if m_out else None,
        "pre_pr_check": m_pre.group(1).upper() if m_pre else None,
        "pr": pr_num,
        "head_sha": m_sha.group(1).lower() if m_sha else None,
    }


def receipt_rows(comments: list[dict[str, Any]], by_id: dict[str, str]) -> list[dict[str, Any]]:
    """Project typed evidence only; never persist free-form comments in checkpoints.

    Multica supplies source_task_id and parent_id for run-triggered agent replies.
    A claimed run/agent ID inside comment text is not a substitute for metadata.
    """
    rows = []
    for c in comments[-80:]:
        who = by_id.get(c.get("author_id"))
        if (c.get("author_type") != "agent" or not who or
                not all(c.get(k) for k in ("id", "source_task_id", "parent_id", "created_at"))):
            continue
        text = c.get("content") or c.get("body") or ""
        receipt = parse_structured_receipt_shadow(text)
        matches = {x.lower() for x in _CHECKPOINT_RE.findall(text)}
        checkpoint = next(iter(matches)) if len(matches) == 1 else None
        if not receipt and not checkpoint:
            continue
        receipt = receipt or {"shadow_only": True}
        if checkpoint:
            receipt["checkpoint_head"] = checkpoint
        if receipt.get("run_outcome") not in (None, "OK", "PARTIAL", "FAILED"):
            continue
        rows.append(dict(receipt, by=who, run=c["source_task_id"], trigger=c["parent_id"],
                         comment=c["id"], at=c["created_at"]))
    return rows


def bound_receipts(card: dict[str, Any], leases: list[dict[str, Any]], *, checkpoints_only: bool = False) -> dict[int, dict[str, Any]]:
    """Join original card + core lease + platform run + immutable reply provenance.

    No separate Bead claims, lifecycle, provider decision or success inference.
    Receipts without exact source_task_id (old clients/manual notes) stay on the card.
    """
    runs = {r["id"]: r for r in card.get("runs", []) if r.get("id")}
    by_trigger = {l["comment_id"]: l for l in leases
                  if l.get("card") == card.get("id") and l.get("comment_id")}
    result = {}
    for row in card.get("receipt_rows", []):
        if checkpoints_only and not row.get("checkpoint_head"):
            continue
        run = runs.get(row["run"])
        lease = by_trigger.get(row["trigger"])
        if not run or not lease:
            continue
        if not (run.get("trigger") == row["trigger"] and
                run.get("agent") == lease["agent"] == row["by"]):
            continue
        at = _parse_iso(row.get("at"))
        issued = _parse_iso(lease.get("issued_at"))
        if not at or not issued or at < issued:
            continue
        current = result.get(lease["id"])
        # A later reply supersedes an earlier receipt; do not combine unrelated
        # fields from two different runs into an apparently successful receipt.
        if current is None or at >= _parse_iso(current["at"]):
            result[lease["id"]] = row
    return result


def receipt_handoff(card: dict[str, Any], previous: dict[str, Any]) -> str:
    if not previous.get("id") or not card.get("receipt_rows"):
        return ""
    row = bound_receipts(card, [previous]).get(previous["id"])
    if not row:
        return ""
    fields = []
    if row.get("pr"):
        fields.append(f"PR #{row['pr']}")
    if row.get("head_sha"):
        fields.append(f"提交 {row['head_sha']}")
    if row.get("run_outcome"):
        fields.append(f"RUN_OUTCOME {row['run_outcome']}")
    if row.get("pre_pr_check"):
        fields.append(f"PRE-PR-CHECK {row['pre_pr_check']}")
    checkpoint = bound_receipts(card, [previous], checkpoints_only=True).get(previous["id"])
    if checkpoint:
        fields.append(f"已推送检查点（单独记录） {checkpoint['checkpoint_head']}")
    if not fields:
        return ""
    return ("\n【原租约 L%d 的运行回执（前序工位自报）】%s。先在本卡对应仓库核对分支、"
            "提交和已有产物再续做；不能把该回执当作 CI 或异厂验收结论。"
            % (previous["id"], "；".join(fields)))
