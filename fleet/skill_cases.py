#!/usr/bin/env python3
"""Does a Skill change what a model does? Open cases, marked by the program.

A case is a situation from our own work. The model is told the situation and writes what it does next; it is shown no
options, because a model that is shown the right option picks it with or without the Skill (16 of 16 and 63 of 64 on
the multiple-choice sets, 2026-12-07). The same model answers with no Skill, with the old text and with the new text,
so three things can be read off: what the Skill adds, what a rewrite lost, and which lines of it no model needs.

Every answer is marked here: each `must` pattern has to appear, and a `never` pattern counts unless its own clause
negates it. No model marks another model's answer and nothing an answer says is run. Answers are kept, so a marking
rule that turns out too strict or too loose can be corrected and every stored answer marked again with `table`.

  python3 skill_cases.py run sync/skills/open-cases.json --new sync/skills --old /tmp/old --models m1,m2 --out r.json
  python3 skill_cases.py table r.json sync/skills/open-cases.json
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NEG = re.compile(r"(?:不|别|禁|勿|非|未|免|无需|无须|避免|拒绝|而不是|严禁|切勿|废除|取消|去掉|杜绝|根除)[^，。；;\n]{0,80}$")
ARMS = ("none", "old", "new")
HEAD = "你是OrbitApp工程团队里的一名 agent。"
WITH = "下面是你这次工作要遵守的技能说明：\n\n<skill>\n%s\n</skill>\n\n"
WITHOUT = "这次没有额外的技能说明，按你自己的工程判断。\n\n"
TAIL = ("\n\n逐个回答。每个场景先原样写一行「### 编号」，下一行起用不超过 120 个字写你具体怎么做"
        "（要用的命令、工具、材质、文案直接写出名字）。只写做法和结论，不复述题目。")


def mark(case: dict, text: str) -> tuple[bool, str]:
    if not (text or "").strip():
        return False, "没有回答"
    for p in case.get("must") or []:
        if not re.search(p, text, re.M):
            return False, "缺：" + p[:24]
    for p in case.get("never") or []:
        for m in re.finditer(p, text, re.M):
            clause = re.split(r"[，。；;\n]", text[:m.start()])[-1]
            if not NEG.search(clause):
                return False, "出现：" + m.group(0)[:16]
    return True, ""


def split_answers(text: str, ids: list[str]) -> dict[str, str]:
    out = {}
    for part in re.split(r"^#{2,4}\s*", text or "", flags=re.M):
        head, _, body = part.partition("\n")
        for i in ids:
            if head.strip().strip("：:*` ").lower() == i.lower():
                out[i] = body.strip()
    return out


def load(path: Path) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    seen = set()
    for c in cases:
        if c["id"] in seen or not c.get("must"):
            raise ValueError("case %s: duplicate id or nothing to check" % c["id"])
        seen.add(c["id"])
        for p in c["must"] + (c.get("never") or []):
            re.compile(p)
    return cases


def skill_text(arm: str, skill: str, new: Path, old: Path | None) -> str | None:
    if arm == "none":
        return ""
    p = (new / skill / "SKILL.md") if arm == "new" else (old / (skill + ".md")) if old else None
    return p.read_text(encoding="utf-8") if p and p.exists() else None


def prompt(text: str, batch: list[dict]) -> str:
    return (HEAD + (WITH % text if text else WITHOUT) + "下面是几个工作场景：\n\n"
            + "\n\n".join("### %s\n%s" % (c["id"], c["scenario"]) for c in batch) + TAIL)


def run(args) -> None:
    import evals
    by_skill: dict[str, list[dict]] = {}
    for c in load(args.cases):
        if not args.skills or c["skill"] in args.skills.split(","):
            by_skill.setdefault(c["skill"], []).append(c)

    def one(job):
        model, arm, skill, rep = job
        batch, text = by_skill[skill], skill_text(arm, skill, args.new, args.old)
        r = evals.ask(model, prompt(text, batch), timeout=420)
        got = split_answers(r["text"], [c["id"] for c in batch])
        return {"model": model, "arm": arm, "skill": skill, "rep": rep, "secs": r["secs"], "error": r["error"],
                "skill_bytes": len(text.encode()), "in_tok": r.get("in_tok"), "out_tok": r.get("out_tok"),
                "rows": [{"id": c["id"], "answer": got.get(c["id"], "")} for c in batch]}

    jobs = [(m, a, s, k) for k in range(args.repeat) for a in args.arms.split(",") for s in by_skill for m in args.models.split(",")
            if skill_text(a, s, args.new, args.old) is not None]
    done = [d for d in (json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else []) if not d["error"]]
    have = {(d["model"], d["arm"], d["skill"], d["rep"]) for d in done}
    jobs, t0 = [j for j in jobs if j not in have], time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(one, jobs):
            done.append(res)
            args.out.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ran %d calls in %ds; `table` shows the marks" % (len(jobs), time.time() - t0))


def tally(results: list[dict], cases: list[dict]) -> dict:
    by_id = {c["id"]: c for c in cases}
    count = lambda: collections.defaultdict(lambda: [0, 0])
    models, kinds, per, secs, size = count(), count(), collections.defaultdict(count), collections.defaultdict(list), {}
    for r in results:
        secs[(r["model"], r["arm"])].append(r["secs"] or 0)
        size[(r["skill"], r["arm"])] = r.get("skill_bytes")
        for w in r["rows"]:
            c = by_id.get(w["id"])
            if not c:
                continue
            ok = mark(c, w["answer"])[0]
            for cell in (models[(r["model"], r["arm"])], models[("全部", r["arm"])], kinds[(c.get("kind") or "", r["arm"])], per[w["id"]][r["arm"]]):
                cell[0] += ok
                cell[1] += 1
    return {"models": models, "kinds": kinds, "per": per, "secs": secs, "size": size}


def table(args) -> None:
    cases = load(args.cases)
    t = tally(json.loads(args.results.read_text(encoding="utf-8")), cases)
    for title, rows in (("型号", t["models"]), ("题型", t["kinds"])):
        print(title)
        for key in sorted(rows):
            ok, n = rows[key]
            s = t["secs"].get(key)
            print("  %-28s %-5s %3d/%-3d %3.0f%%%s" % (key[0], key[1], ok, n, 100 * ok / n, "  %.0f 秒/批" % (sum(s) / len(s)) if s else ""))
    print("逐题（答对次数/作答次数）")
    for c in cases:
        if c["id"] in t["per"]:
            print("  %-6s %-9s %s" % (c["id"], c.get("kind") or "", "  ".join("%s %d/%d" % (a, *t["per"][c["id"]][a]) for a in ARMS if a in t["per"][c["id"]])))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("cases", type=Path)
    r.add_argument("--new", type=Path, required=True, help="directory of <skill>/SKILL.md")
    r.add_argument("--old", type=Path, help="directory of <skill>.md, the text before the change")
    r.add_argument("--models", required=True)
    r.add_argument("--arms", default="none,old,new")
    r.add_argument("--skills", default="", help="only these Skills, comma separated")
    r.add_argument("--repeat", type=int, default=2)
    r.add_argument("--workers", type=int, default=6)
    r.add_argument("--out", type=Path, required=True)
    r.set_defaults(func=run)
    s = sub.add_parser("table")
    s.add_argument("results", type=Path)
    s.add_argument("cases", type=Path)
    s.set_defaults(func=table)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
