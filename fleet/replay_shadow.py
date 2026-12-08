#!/usr/bin/env python3
"""Replay a DISPATCH_SHADOW.json snapshot through the ordering and the main-session release rule, before and after TON-2850.
No network, nothing is written. Usage: python3 replay_shadow.py [path/to/DISPATCH_SHADOW.json] [--top 12]"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DISPATCH_SHADOW_STATE", tempfile.mkdtemp(prefix="replay-"))
os.environ.setdefault("DISPATCH_SHADOW_OUT", os.environ["DISPATCH_SHADOW_STATE"])
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatch_shadow as core  # noqa: E402

SEATS = ("agent_build", "agent_qa")


def load(path: Path) -> list[dict]:
    snap = json.loads(path.read_text(encoding="utf-8"))
    cards = []
    for lane, rows in snap["queues"].items():
        for r in rows:
            cards.append({"id": r["id"], "title": r["title"], "status": r["status"], "desc": "", "comments": [], "active": r.get("active") or [], "runs": [],
                          "blocked_by": [], "blocking": list(r.get("blocking") or []), "metadata": {}, "milestone": r.get("milestone"),
                          "idle_min": r.get("idle_min") or 0, "label": dict(r["label"]), "proposal": r.get("proposal"), "check": r.get("check"), "queue": lane})
    return cards


def seat_order(cards: list[dict], weight) -> list[str]:
    seats = [c for c in cards if c["label"]["actor"] in SEATS]
    return [c["id"] for c in sorted(seats, key=lambda c: core.dispatch_sort_key(c)[:4] + (-weight(c), core.dispatch_sort_key(c)[5]))]


def replay(cards: list[dict]) -> dict:
    """Seat-lane order before and after. A card the release rule hands back to a seat was in no seat lane before: it has no old rank (`was` None)."""
    before = seat_order(cards, lambda c: len(c.get("blocking") or []))
    freed = core.release_unprivileged(cards)
    core.mark_unlocks(cards)
    after = seat_order(cards, core.unlock_weight)
    rows = [{"rank": i, "id": cid, "was": before.index(cid) + 1 if cid in before else None} for i, cid in enumerate(after, 1)]
    return {"before": before, "after": after, "freed": freed, "rows": rows,
            "moved_up": sum(1 for r in rows if r["was"] is not None and r["was"] - r["rank"] >= 3)}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 12
    path = Path(args[0]) if args and not args[0].isdigit() else Path.home() / "shared-chats" / "memory" / "DISPATCH_SHADOW.json"
    cards = load(path)
    res = replay(cards)
    by = {c["id"]: c for c in cards}
    print("snapshot: %s  open cards: %d  seat lanes (build/qa): %d -> %d" % (path.name, len(cards), len(res["before"]), len(res["after"])))
    print("released from main session to a seat: %s" % (", ".join(res["freed"]) or "none"))
    print("wait_dep cards: %d, cards with at least one card waiting behind them: %d" % (sum(c["label"]["actor"] == "wait_dep" for c in cards), sum(1 for c in cards if c["unlocks"])))
    print("\nseat-lane order (rank before -> after | cards waiting behind | linked blockers)")
    for r in res["rows"][:top]:
        c = by[r["id"]]
        print("  #%-2d %-9s was %-8s unlocks %-3d linked %-2d  %s" % (r["rank"], r["id"], "#%d" % r["was"] if r["was"] else "(none)", c["unlocks"], len(c["blocking"]), c["title"][:30]))
    print("\nmoved up at least 3 places: %d of %d (released cards had no earlier rank: %d)" % (res["moved_up"], len(res["after"]), sum(1 for r in res["rows"] if r["was"] is None)))
    print("\ncritical path (roots by cards waiting):")
    for r in core.critical_roots(cards, 8):
        print("  %-9s %-12s unlocks %-3d %s | %s" % (r["id"], r["lane"], r["unlocks"], r["state"], r["title"][:26]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
