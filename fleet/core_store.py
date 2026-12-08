#!/usr/bin/env python3
"""Durable facts of the dispatch core: leases, the audit trail, agent health, quarantined cards.

One SQLite file. Every write is its own transaction, so a round that dies half way loses nothing that was
already decided. The partial unique index on `lease` is what makes a second live dispatch of one card
impossible, whoever asks for it and however often the job is restarted.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

LIVE = ("issuing", "pending", "running")          # a lease that still holds its card
BAD = ("no_start", "failed")                      # settled without the work being done; counts as a try
DDL = """
CREATE TABLE IF NOT EXISTS lease(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  card TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT, work TEXT NOT NULL, fp TEXT,
  state TEXT NOT NULL, issued_at TEXT NOT NULL, comment_id TEXT, run_id TEXT, started_at TEXT, settled_at TEXT, secs INTEGER, reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS lease_one_live ON lease(card) WHERE state IN ('issuing','pending','running');
CREATE INDEX IF NOT EXISTS lease_card ON lease(card, id);
CREATE TABLE IF NOT EXISTS action(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL, card TEXT, agent TEXT, machine TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS action_at ON action(at);
CREATE TABLE IF NOT EXISTS agent_health(agent TEXT PRIMARY KEY, fails INTEGER NOT NULL DEFAULT 0, last_at TEXT, reason TEXT, hold_until TEXT);
CREATE TABLE IF NOT EXISTS quarantine(card TEXT PRIMARY KEY, since TEXT NOT NULL, until TEXT NOT NULL, reason TEXT, fp TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(DDL)

    def _rows(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- leases
    def issue(self, card: str, agent: str, machine: str | None, work: str, fp: str | None, at: dt.datetime) -> int | None:
        """Take the card. None when it is already held: the caller must not dispatch."""
        try:
            cur = self.db.execute("INSERT INTO lease(card, agent, machine, work, fp, state, issued_at) VALUES(?,?,?,?,?,'issuing',?)",
                                  (card, agent, machine, work, fp, iso(at)))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None

    def mark(self, lease_id: int, state: str, at: dt.datetime | None = None, **fields) -> None:
        allowed = {"comment_id", "run_id", "started_at", "secs", "reason"}
        cols = {k: v for k, v in fields.items() if k in allowed and v is not None}
        cols["state"] = state
        if state not in LIVE:
            cols["settled_at"] = iso(at or dt.datetime.now(dt.timezone.utc))
        sets = ", ".join("%s=?" % k for k in cols)
        self.db.execute("UPDATE lease SET %s WHERE id=?" % sets, (*cols.values(), lease_id))

    def live(self) -> list[dict]:
        return self._rows("SELECT * FROM lease WHERE state IN ('issuing','pending','running') ORDER BY id")

    def held(self, card: str) -> dict | None:
        r = self._rows("SELECT * FROM lease WHERE card=? AND state IN ('issuing','pending','running')", card)
        return r[0] if r else None

    def tries(self, card: str, at: dt.datetime, hours: float) -> list[dict]:
        """Settled leases of this card that still count: the last `hours`, and not before its last fresh start."""
        since = max(iso(at - dt.timedelta(hours=hours)), self.get("fresh:" + card) or "")
        return self._rows("SELECT * FROM lease WHERE card=? AND issued_at>=? AND state NOT IN ('issuing','pending','running','not_sent') ORDER BY id", card, since)

    def recent_leases(self, since: dt.datetime) -> list[dict]:
        return self._rows("SELECT * FROM lease WHERE issued_at>=? ORDER BY id", iso(since))

    def handouts(self) -> frozenset[str]:
        """The comments the program itself posted to hand a card out, by the id the platform gave each."""
        return frozenset(r["comment_id"] for r in self._rows("SELECT comment_id FROM lease WHERE comment_id IS NOT NULL AND comment_id != ''"))

    def leases_of(self, card: str) -> list[dict]:
        return self._rows("SELECT * FROM lease WHERE card=? ORDER BY id", card)

    def trail(self, card: str) -> list[dict]:
        """Everything the core did with one card, oldest first: opened, linked, handed out, started, finished, closed."""
        out = []
        for r in self._rows("SELECT * FROM action WHERE card=? ORDER BY id", card):
            d = json.loads(r.pop("detail") or "{}")
            r.pop("id")
            out.append({**r, **d})
        return out

    # ---- audit trail
    def audit(self, kind: str, at: dt.datetime, card: str | None = None, agent: str | None = None, machine: str | None = None, **detail) -> dict:
        self.db.execute("INSERT INTO action(at, kind, card, agent, machine, detail) VALUES(?,?,?,?,?,?)",
                        (iso(at), kind, card, agent, machine, json.dumps(detail, ensure_ascii=False) if detail else None))
        return {"at": iso(at), "kind": kind, "card": card, "agent": agent, "machine": machine, **detail}

    def actions(self, since: dt.datetime, limit: int = 400) -> list[dict]:
        out = []
        for r in self._rows("SELECT * FROM action WHERE at>=? ORDER BY id DESC LIMIT ?", iso(since), limit)[::-1]:
            d = json.loads(r.pop("detail") or "{}")
            r.pop("id")
            out.append({**r, **d})
        return out

    # ---- agent health: two failures in a row put an agent on hold, each further one doubles the hold
    def agent_failed(self, agent: str, reason: str, at: dt.datetime, base_min: int = 30, cap_min: int = 240) -> str | None:
        row = self._rows("SELECT fails FROM agent_health WHERE agent=?", agent)
        fails = (row[0]["fails"] if row else 0) + 1
        hold = iso(at + dt.timedelta(minutes=min(cap_min, base_min * 2 ** (fails - 2)))) if fails >= 2 else None
        self.db.execute("INSERT INTO agent_health(agent, fails, last_at, reason, hold_until) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(agent) DO UPDATE SET fails=excluded.fails, last_at=excluded.last_at, reason=excluded.reason, hold_until=excluded.hold_until",
                        (agent, fails, iso(at), reason, hold))
        return hold

    def agent_ok(self, agent: str) -> None:
        self.db.execute("DELETE FROM agent_health WHERE agent=?", (agent,))

    def agents_on_hold(self, at: dt.datetime) -> dict[str, dict]:
        return {r["agent"]: r for r in self._rows("SELECT * FROM agent_health WHERE hold_until IS NOT NULL AND hold_until>?", iso(at))}

    def agent_health(self) -> list[dict]:
        return self._rows("SELECT * FROM agent_health ORDER BY last_at DESC")

    # ---- quarantine: a card that keeps failing is set aside with its reason, and comes back by itself
    def quarantine(self, card: str, at: dt.datetime, hours: float, reason: str, fp: str | None) -> None:
        self.db.execute("INSERT INTO quarantine(card, since, until, reason, fp) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(card) DO UPDATE SET since=excluded.since, until=excluded.until, reason=excluded.reason, fp=excluded.fp",
                        (card, iso(at), iso(at + dt.timedelta(hours=hours)), reason, fp))

    def quarantined(self, at: dt.datetime) -> dict[str, dict]:
        for r in self._rows("SELECT card FROM quarantine WHERE until<=?", iso(at)):
            self.release(r["card"], at)
        return {r["card"]: r for r in self._rows("SELECT * FROM quarantine")}

    def release(self, card: str, at: dt.datetime) -> None:
        """Back in play with a clean count: what failed before the release no longer counts against the card."""
        self.put("fresh:" + card, iso(at))
        self.db.execute("DELETE FROM quarantine WHERE card=?", (card,))

    # ---- small facts that must survive a restart
    def get(self, k: str, default=None):
        r = self._rows("SELECT v FROM kv WHERE k=?", k)
        return json.loads(r[0]["v"]) if r else default

    def items(self, prefix: str) -> list[tuple[str, object]]:
        return [(r["k"], json.loads(r["v"])) for r in self._rows("SELECT k, v FROM kv WHERE substr(k, 1, ?)=? ORDER BY k", len(prefix), prefix)]

    def put(self, k: str, v) -> None:
        self.db.execute("INSERT INTO kv(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))
