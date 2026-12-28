#!/usr/bin/env python3
"""Work out the scenes on the logic page with the real scheduler in core/.

Every scene states the facts, asks core/decide.py what happens next and writes the answer to
site/showcase/logic-data.js. The page only displays those answers. Each step also names the answer its
caption describes, so a caption that no longer matches the code fails here.

    python3 -B tools/build_logic_scenes.py           # rewrite the data file
    python3 -B tools/build_logic_scenes.py --check   # fail when the file and the code disagree
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))

from decide import next_step, plan_round  # noqa: E402
from model import Attempt, Hold, Outcome, ReviewRule, Role, Seat, Stage, Work  # noqa: E402

TARGET = ROOT / "site" / "showcase" / "logic-data.js"
B, R, P, REL = Role.BUILD, Role.REVIEW, Role.PLAN, Role.RELEASE
RUNNING, DONE, NOT_DONE, LOST, PASS, FAIL = (Outcome.RUNNING, Outcome.DONE, Outcome.NOT_DONE, Outcome.LOST,
                                             Outcome.PASS, Outcome.FAIL)
ONE, TWO = ReviewRule("normal", 1, 50), ReviewRule("dual", 2, 50)

# Four fictional seats. Each belongs to a different provider, so losing one provider never loses two of them.
CREW = {
    "Otto": dict(family="west", machine="Windows", score=44, cost=0.6, success=0.5),
    "Reed": dict(family="north", machine="Mac", score=55, cost=1.0, success=0.6),
    "Vale": dict(family="east", machine="Mac", score=52, cost=2.0, success=0.6),
    "Iris": dict(family="south", machine="Windows", score=64, cost=6.0, success=0.8),
}


def seat(name, free=1, open=True, roles=(B, R)):
    facts = CREW.get(name) or dict(family="signing", machine="Mac", score=60, cost=1.0, success=0.9)
    return Seat(name, name, roles=frozenset(roles), free=free, open=open, **facts)


def crew(**free):
    """Everyone with one free slot, except where a number is given."""
    return [seat(n, free.get(n, 1)) for n in CREW]


def job(*attempts, id="DAY-27", value=500, stage=Stage.READY, kind="engineering", **kw):
    made = []
    for i, (role, who, outcome, *rest) in enumerate(attempts, 1):
        head, reason, same_as = (list(rest) + ["", "", 0])[:3] if len(rest) < 3 else rest
        family = CREW.get(who, {}).get("family", who)
        made.append(Attempt(i, role, who, family, outcome, head, reason, CREW.get(who, {}).get("score", 60), "", same_as or 0))
    kw.setdefault("pr_checks", "pass" if kw.get("pr_head") else "none")
    return Work(id, "daybook", id, kind, value, stage, attempts=tuple(made), **kw)


def one(work, seats, rule=ONE, others=()):
    return next_step(work, seats, rule, finished=set(), others=list(others))


def said(step):
    out = {"work": step.work, "do": step.do, "seat": step.seat, "hold": step.hold.name if step.hold else ""}
    if step.required_score is not None:
        out["need"], out["got"] = step.required_score, step.actual_score
    return out


def expect(step, answer):
    got = f"{step.do or step.hold.name}{' ' + step.seat if step.seat else ''}"
    if got != answer:
        raise SystemExit(f"{step.work}: the caption describes {answer!r}, core/decide.py says {got!r} ({step.why})")


def scene(id, title, lead, steps):
    out = []
    for fact, decide, answers, note in steps:
        got = decide if isinstance(decide, list) else [decide]
        answers = answers if isinstance(answers, list) else [answers]
        if len(got) != len(answers):
            raise SystemExit(f"{id}: {len(got)} decisions, {len(answers)} described")
        for step, answer in zip(got, answers):
            expect(step, answer)
        out.append({"fact": pair(fact), "steps": [said(s) for s in got], "note": pair(note)})
    return {"id": id, "title": pair(title), "lead": pair(lead), "rows": out}


def pair(text):
    return {"zh": text[0], "en": text[1]}


def round_of(works, seats, rooms, limit=9, given=1):
    return sorted(plan_round(works, {"engineering": seats}, {w.id: ONE for w in works}, finished=set(), limit=limit,
                             rooms=rooms, given=given), key=lambda s: s.work)


ROOMY = {"Mac": 9, "Windows": 9}


def scenes():
    built = (B, "Reed", DONE, "a1")
    yield scene("clean", ("正常走完一件任务", "A job that goes well"),
                ("导入两张同名照片时，两张都要留下。", "Importing two photos with the same name must keep both."), [
        (("还没人做，四个工位都有空。", "Nobody has started. All four seats are free."),
         one(job(), crew()), "start_build Otto",
         ("四个的能力分都够。Otto 每次成功的预计成本最低。", "All four score high enough. Otto has the lowest expected cost per success.")),
        (("换一件更难的，要求 50 分以上。", "The job is harder and asks for a score of 50."),
         one(job(min_score=50.0), crew()), "start_build Reed",
         ("Otto 分数不够。其余三个里 Reed 的预计成本最低。", "Otto falls short. Reed is the best value of the other three.")),
        (("Reed 正在做。", "Reed is working on it."),
         one(job((B, "Reed", RUNNING), stage=Stage.BUILD), crew()), "BUSY",
         ("一件任务同一时间只由一个工位做。", "One job has one builder at a time.")),
        (("Reed 交回提交 a1。", "Reed hands in commit a1."),
         one(job(built, stage=Stage.REVIEW, pr_head="a1", pr_checks="pending"), crew()), "start_review Vale",
         ("验收也要 50 分以上。Reed 是作者，直接排除。", "The reviewer needs a score of 50. Reed wrote it, so Reed is out.")),
        (("Vale 验过 a1，自动检查还在跑。", "Vale passes a1. Automated checks are still running."),
         one(job(built, (R, "Vale", PASS, "a1"), stage=Stage.REVIEW, pr_head="a1", pr_checks="pending"), crew()), "BUSY",
         ("验收通过还不够，自动检查也要通过。", "A verdict alone is not enough. The checks must pass too.")),
        (("检查也过了。", "The checks pass."),
         one(job(built, (R, "Vale", PASS, "a1"), stage=Stage.MERGE, pr_head="a1"), crew()), "merge",
         ("同一个提交，既有独立验收，又通过检查，才合并。", "Same commit, independently reviewed, checks green. Now it merges.")),
        (("已经合进主干。", "It is on the main branch."),
         one(job(built, (R, "Vale", PASS, "a1"), stage=Stage.MERGE, pr_head="a1", merged=True), crew()), "finish",
         ("任务关闭。目标是否达到，由项目主管另行判断。", "The job closes. Whether the goal is met is a separate question for the project lead.")),
    ])
    yield scene("review", ("由谁验收，验收哪一版", "Who reviews, and which version"),
                ("结论只对一个提交有效，作者自己的结论不算。", "A verdict covers one commit, and the author’s own never counts."), [
        (("只有作者 Reed 有空，其他工位都在忙。", "Only Reed, the author, is free."),
         one(job(built, stage=Stage.REVIEW, pr_head="a1"), crew(Vale=0, Iris=0, Otto=0)), "NO_SEAT",
         ("继续等，不让作者验收自己的改动。", "It waits rather than let an author approve their own work.")),
        (("Vale 验过 a1 以后，Reed 又交了 a2。", "After Vale passes a1, Reed hands in a2."),
         one(job(built, (R, "Vale", PASS, "a1"), (B, "Reed", DONE, "a2"), stage=Stage.REVIEW, pr_head="a2"), crew()), "start_review Vale",
         ("a1 的结论不能用于 a2，重新验收。", "A pass for a1 says nothing about a2. It is reviewed again.")),
        (("有人直接推送了 a3，没有交付记录。", "Someone pushes a3 without handing it in."),
         one(job(built, (R, "Vale", PASS, "a1"), stage=Stage.REVIEW, pr_head="a3"), crew()), "start_build Otto",
         ("来源不明的提交不验收也不合并，先派人核对。", "An unexplained commit is neither reviewed nor merged. A builder checks it first.")),
        (("任务涉及删除用户数据，需要两份独立验收，Vale 已通过。", "The job deletes user data and needs two reviewers. Vale has passed it."),
         one(job(built, (R, "Vale", PASS, "a1"), stage=Stage.REVIEW, pr_head="a1"), crew(), TWO), "start_review Iris",
         ("第二份结论要来自另一个工位，仍然不能是作者。", "The second verdict comes from someone else, and still not the author.")),
    ])
    failed = [(B, "Otto", NOT_DONE, "", "重开后第二张照片不见了"), (B, "Reed", NOT_DONE, "", "换个文件名就又丢了")]
    lead_plan = (P, "lead", DONE, "", "先给每张照片一个内部编号，再谈文件名")
    yield scene("failing", ("连续失败", "It keeps failing"),
                ("能力不够就换更强的，做法不对就重新规划。", "If ability is the problem, a stronger seat helps. If the approach is, it needs a new plan."), [
        (("Otto 没做成，写明了原因。", "Otto could not do it and says why."),
         one(job(failed[0], stage=Stage.BUILD), crew()), "start_build Reed",
         ("换一个分数更高的，并把 Otto 的失败原因一起交过去。", "A stronger builder takes over, with Otto’s reason attached.")),
        (("Reed 也没做成。", "Reed fails as well."),
         one(job(*failed, stage=Stage.BUILD), crew()), "start_plan Iris",
         ("连续两次失败，停止写代码。由最强的 Iris 重新规划：换做法或拆分。", "Two failures stop the coding. Iris, the strongest, rethinks it: another approach, or a split.")),
        (("项目主管换了做法。", "The project lead changes the approach."),
         one(job(*failed, lead_plan, stage=Stage.BUILD, replans=1), crew()), "start_build Otto",
         ("按新做法重新开始，失败次数清零，之前的原因一并带上。", "The count starts again under the new approach. The old lessons travel with it.")),
        (("新做法又失败两次。", "The new approach also fails twice."),
         one(job(*failed, lead_plan, *failed, stage=Stage.BUILD, replans=1), crew()), "KEEPS_FAILING",
         ("停止派单。继续、降低要求还是放弃，由主管决定。", "It stops. The lead decides whether to go on, settle for less or drop it.")),
        (("另一件任务，验收三次退回同一个问题。", "On another job, reviewers reject the same problem three times."),
         one(job((B, "Reed", DONE, "a1"), (R, "Vale", FAIL, "a1", "原图被改动"), (B, "Reed", DONE, "a2"),
                 (R, "Vale", FAIL, "a2", "原图还是被改动", 2), (B, "Iris", DONE, "a3"), (R, "Vale", FAIL, "a3", "原图仍被改动", 2),
                 stage=Stage.REVIEW, pr_head="a3"), crew()), "KEEPS_FAILING",
         ("同一问题退回三次就停，换过做法也照样计数。", "Three rejections for one problem stop the job, whatever the approach.")),
    ])
    gone = [(B, "Otto", LOST, "", "运行中断"), (B, "Reed", LOST, "", "登录过期"), (B, "Vale", LOST, "", "机器离线")]
    # A separate reviewer on Iris's provider keeps the example at four providers.
    reviewer = Seat("Nia", "Nia", roles=frozenset({R}), free=1, **CREW["Iris"])
    recovery = crew() + [reviewer]
    yield scene("lost", ("执行中断", "Interrupted runs"),
                ("四个开发工位之外，Nia 专做验收。她和 Iris 用同一家供应商，仍能独立验收。",
                 "Four seats build. Nia only reviews. She can check Iris’s work independently even though they use the same provider."), [
        (("Otto 做到一半，运行中断。", "Otto is cut off halfway."),
         one(job(gone[0], stage=Stage.BUILD), recovery), "start_build Reed",
         ("Reed 接手。中断不算能力不足，开发门槛不变。",
          "Reed takes over. An interruption doesn’t count against the builder or raise the skill requirement.")),
        (("Reed、Vale 也接连中断。", "Reed and Vale drop out too."),
         one(job(*gone, stage=Stage.BUILD), recovery), "start_build Iris",
         ("Iris 接第四棒，Nia 留作验收。若只剩 Iris，她不能验自己的改动。",
          "Iris takes the fourth turn, with Nia available to review. Iris alone couldn’t approve her own changes.")),
        (("Iris 也遇到限流。", "Iris hits a rate limit too."),
         one(job(*gone, (B, "Iris", LOST, "", "限流"), stage=Stage.BUILD), recovery), "NO_SEAT",
         ("四家供应商都中断过，等待渠道恢复。", "All four providers have had interruptions. The job waits for a channel to recover.")),
        (("有一家恢复了。", "One channel comes back."),
         one(job(*gone, (B, "Iris", LOST, "", "限流"), stage=Stage.BUILD, channel_back=True), recovery), "start_build Otto",
         ("自动继续，不需要人来催。", "The job resumes without anyone asking.")),
    ])
    signed = job(built, (R, "Vale", PASS, "a1"), stage=Stage.RELEASE, pr_head="a1", merged=True, ships=True)
    yield scene("quota", ("合格模型的额度用完", "The right model runs out of quota"),
                ("任务较难，要求 58 分以上，四个里只有 Iris 够。", "A hard job asks for a score of 58. Only Iris qualifies."), [
        (("Iris 有额度，但没有空位。", "Iris has quota but no free slot."),
         one(job(min_score=58.0), crew(Iris=0)), "NO_SEAT",
         ("很快会空出来，先等，不降低标准。", "A slot will open soon, so it waits instead of settling.")),
        (("Iris 的额度用完了。", "Iris runs out of quota."),
         one(job(min_score=58.0), [seat("Otto"), seat("Reed"), seat("Vale"), seat("Iris", 0, open=False)]), "start_build Reed",
         ("没有合格的可用，由其余最强的接手，并记录「降档」。团队不停工。", "Nobody qualifies, so the strongest one left steps in and the downgrade is recorded. The team keeps moving.")),
        (("额度重置了。", "The quota resets."),
         one(job(min_score=58.0), crew()), "start_build Iris",
         ("每一轮都重新排序，不保存替补名单。", "Everyone is ranked again each round. There is no standby list to go stale.")),
        (("到了签名发布这一步，签发工位没有额度，Iris 空闲。", "It is time to sign a release. The signer is out of quota and Iris is idle."),
         one(signed, [seat("Iris"), seat("Signer", 0, open=False, roles=(REL,))]), "NO_SEAT",
         ("签名从不交给替补。这一步等待，其他任务照常进行。", "Signing is never handed to a substitute. This step waits while other work continues.")),
    ])
    yield scene("machine", ("机器满载", "Idle agents, full machine"),
                ("四件任务都能开工，但 Mac 只剩两个运行位。", "Four jobs are ready. The Mac can take two more in total."), [
        (("Reed、Vale 都在 Mac 上，各能接两件。Iris 在 Windows 上，能接一件。", "Reed and Vale share the Mac and could each take two. Iris can take one on Windows."),
         round_of([job(id=f"DAY-{31 + i}", value=900 - 100 * i, min_score=50.0) for i in range(4)],
                  [seat("Reed", 2), seat("Vale", 2), seat("Iris", 1)], {"Mac": 2, "Windows": 3}),
         ["start_build Reed", "start_build Reed", "start_build Iris", "NO_SEAT"],
         ("开工三件，第四件等待。Vale 空闲，但同一台 Mac 的余量不能重复计算。", "Three start and the fourth waits. Vale is idle, but the Mac’s room cannot be counted twice.")),
    ])
    yield scene("clash", ("改动冲突", "Conflicting changes"),
                ("互不影响的并行，改同一处的排队。", "Independent work runs in parallel. Colliding work queues."), [
        (("DAY-41 正在改导入。DAY-42 也要改导入，DAY-43 改设置页。", "DAY-41 is editing the importer. DAY-42 needs it too. DAY-43 edits settings."),
         round_of([job((B, "Reed", RUNNING), id="DAY-41", value=300, stage=Stage.BUILD, touches=("import.py",)),
                   job(id="DAY-42", value=900, touches=("import.py",)), job(id="DAY-43", value=200, touches=("settings.py",))],
                  crew(Reed=0), ROOMY),
         ["BUSY", "BUSY", "start_build Otto"],
         ("DAY-42 等前一件合并，DAY-43 不受影响。", "DAY-42 waits for the merge. DAY-43 is unaffected.")),
        (("DAY-41 被退回返工。此时只剩一个名额，又来了价值 500 的 DAY-44。", "DAY-41 is sent back for rework. One slot is left, and DAY-44 arrives worth 500."),
         round_of([job((B, "Reed", DONE, "a1"), (R, "Vale", FAIL, "a1", "重名时只剩一张"), id="DAY-41", value=300, stage=Stage.REVIEW,
                       pr_head="a1", touches=("import.py",)),
                   job(id="DAY-42", value=900, touches=("import.py",)), job(id="DAY-44", value=500, touches=("share.py",))],
                  crew(), ROOMY, limit=1),
         ["start_build Reed", "BUSY", "NO_SEAT"],
         ("名额给价值 300 的 DAY-41。它挡着价值 900 的 DAY-42，所以按 900 排。", "The slot goes to DAY-41, worth 300. It blocks a 900, so it counts as a 900.")),
    ])
    yield scene("owner", ("等你决定，或由你叫停", "It needs you, or you say stop"),
                ("只有相关的那一件等你，其他照常进行。", "Only the one job waits for you."), [
        (("DAY-51 要花新钱，等你定。DAY-52 和它无关。", "DAY-51 would cost new money. DAY-52 is unrelated."),
         round_of([job(id="DAY-51", needs_owner="多买一份云存储吗", value=900), job(id="DAY-52", value=200)], crew(), ROOMY),
         ["NEEDS_OWNER", "start_build Otto"],
         ("只问一次，并写明不回答会怎样。", "You are asked once, and told what happens if you do not answer.")),
        (("你同意了。", "You say yes."),
         one(job(id="DAY-51", value=900), crew()), "start_build Otto",
         ("同一轮就开工。", "It starts in the same round.")),
        (("之后你叫停。", "Then you say stop."),
         one(job(id="DAY-51", value=900, owner_stop=True), crew()), "OWNER_STOPPED",
         ("只有你能解除，换个名字重开也不行。", "Only you can lift it. Rewording the job does not get around it.")),
    ])
    # For this test, the machine label tells us which OS each seat can test.
    test_team = [replace(s, caps=frozenset({s.machine})) for s in crew() + [reviewer]]
    windows_test = job(id="DAY-61", value=700, min_score=50.0, caps=frozenset({"Windows"}))
    yield scene("goal", ("任务都完成，目标没达到", "The jobs are done, the goal is not"),
                ("最后一件任务关闭，不等于目标达到。", "Closing the last job does not mean the goal is met."), [
        (("任务全部关闭。主管收到一条目标缺口：Windows 还没有实测。", "Every job is closed. The project lead receives a gap in the goal: Windows is untested."),
         round_of_lead(job(id="LEAD", kind="lead", wake_key="gap-windows", wake_hard=True)), "start_plan Iris",
         ("差距就是新事实，会唤醒项目主管决定下一件任务。", "The gap is a new fact. It wakes the project lead to choose the next job.")),
        (("主管新开一件 Windows 实测。", "The lead opens a Windows test."),
         round_of([windows_test], test_team, ROOMY), ["start_build Iris"],
         ("Iris 在 Windows 上接到实测任务，Nia 可以独立验收。还没有通过的证据。",
          "Iris gets the test on Windows. Nia can review it independently. There’s no evidence of a pass yet.")),
    ])


def round_of_lead(card):
    return plan_round([card], {"lead": crew()}, {card.id: ONE}, finished=set(), limit=0, rooms=ROOMY)


def render():
    data = json.dumps(list(scenes()), ensure_ascii=False, indent=1)
    return ("// Generated by tools/build_logic_scenes.py from core/decide.py. Do not edit by hand.\n"
            f"window.LOGIC_SCENES = {data};\n")


def main():
    text = render()
    if "--check" in sys.argv[1:]:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != text:
            raise SystemExit("logic-data.js is out of date: run python3 -B tools/build_logic_scenes.py")
        print("Logic scenes match core/decide.py.")
        return
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {TARGET.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
