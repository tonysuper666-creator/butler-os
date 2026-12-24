"""Given the facts, the next step for every piece of work. See DESIGN.md. Pure: no network, files or clock.

What callers must keep true: only open work, `attempts` in starting order, all facts about one piece of work read at the
same moment. A PLAN attempt that is DONE is a change of approach: failures are counted from there. `pr_checks` only speaks for
the current commit, so failed checks are kept in `attempts` too, as a FAIL review by "ci" (family "merge" when it is GitHub
that would not merge it). A LOST attempt is never a failure.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from itertools import takewhile
from math import floor, inf, isfinite, log
import re

from model import SEATED, Attempt, Hold, Outcome, ReviewRule, Role, Seat, Stage, Step, Work

CODE = (35.0, 50.0, 58.0, 64.0)
LEAD = (CODE[1], CODE[2])      # what a goal lead has to score: to tell whose a message is, and to find a cause or the next thing
# Score lines per kind of work. Every kind reads its own test (placement.THRESHOLDS), so never mix them.
LINES = {"engineering": CODE, "ops": CODE, "research": (35.0, 40.0, 50.0), "docs": (28.0, 36.0, 48.0),
         "lookup": (28.0, 33.0, 40.0)}
NAMES = {Role.BUILD: "开发", Role.REVIEW: "验收", Role.PLAN: "规划", Role.RELEASE: "发布"}
DOWNGRADE = "没有够格的，降档派给"
RED = "合并前的检查没过"
UNVOUCHED = "合进去的提交没有有效的开发回执"
CONFLICT = "和主干有冲突，先把最新 main 合进分支解开冲突再推送"
MISSES = 3          # a review, plan or release that itself breaks down this often in a row stops the work
CROWDED = "够分的都在忙，等空位"
TURN = 3            # every third slot finishes what was started, whatever it is worth
OUT = Attempt(0, Role.BUILD, "", "", Outcome.RUNNING)     # handed out this round
SIGNER = "等签发："   # no release seat can take the step: said as such, and sent by itself once one can
LOSSES = 3          # lost this often in a row, whatever the step: only a family that has not broken yet, or wait for the channels
SAME = 3            # sent back this often for one and the same problem, over all approaches: no more builds for this work
IN_FLIGHT = (Stage.BUILD, Stage.REVIEW, Stage.MERGE)
REWORK = "lead"     # 规划尝试记在这个保留工位名下，就是目标层换的做法


def _parked(work: Work, finished: set[str]) -> Step | None:
    """Waiting for the owner or for other work, whatever state the work itself is in."""
    if work.owner_stop: return Step(work.id, hold=Hold.OWNER_STOPPED, why="负责人喊停了，他解除后再走")
    if work.needs_owner: return Step(work.id, hold=Hold.NEEDS_OWNER, why=f"等负责人答复后再走：{work.needs_owner}")
    if missing := [d for d in work.depends if d not in finished]:
        return Step(work.id, hold=Hold.DEPENDS, why=f"等前置完成或作废：{'、'.join(missing)}")
    return None


def _running(work: Work) -> bool:
    return any(a.outcome is Outcome.RUNNING for a in work.attempts)


def _place(work: Work) -> tuple:
    """Who goes first when two pieces of work in flight share a file. A strict order, so they never wait for each other. Smallest first; plan_round goes by the same order."""
    stage = IN_FLIGHT.index(work.stage) if work.stage in IN_FLIGHT else -1
    return not _running(work), -stage, -work.value, work.id


def _own(work: Work) -> set[str]:
    """The files this work is about: what the lead named, else what its PR changes. No documents or tests: two edits of one merge easily."""
    own = {p for p in work.touches or work.changed if not re.search(r"\.md$|(^|/)tests?[/_]", p)}
    return {p for p in own if not p.endswith("/") or all(q.endswith("/") for q in own) or any(q.startswith(p) for q in own - {p})}    # a name like core/ beside files counts only with one under it


def _in_the_way(work: Work, others: list[Work], finished: set[str]) -> list[Work]:
    """The unmerged work ahead of this one that is about the same files; git merges those it only brushes past nearly always. With a
    branch of its own it waits only for one that is merging now, or its turn in a named queue such as core/. Parked work reserves nothing."""
    mine = set() if work.merged else _own(work)
    def ahead(o: Work) -> bool:
        same = set() if o.merged or _parked(o, finished) and not _running(o) else mine & _own(o)
        rework = work.pr_head and not any(p.endswith("/") for p in same)
        return bool(same) and (o.stage is Stage.MERGE if rework else _running(o) or o.stage in IN_FLIGHT) and (work.stage not in IN_FLIGHT or _place(o) < _place(work))
    return sorted(filter(ahead, others), key=_place)


def _last_plan(work: Work) -> int:
    """Index just after the last finished replan, 0 when there was none."""
    return max((i + 1 for i, a in enumerate(work.attempts) if a.role is Role.PLAN and a.outcome is Outcome.DONE), default=0)


def reworks(work: Work) -> int:
    """How many times the goal layer itself rewrote this work's approach."""
    return sum(a.role is Role.PLAN and a.outcome is Outcome.DONE and a.seat == REWORK for a in work.attempts)


def _rework_failures(work: Work) -> tuple[str, ...]:
    """Failure or step-miss reasons from before the latest lead rework, handed to the next build with the new approach."""
    end = _last_plan(work) - 1
    if end < 0 or work.attempts[end].seat != REWORK: return ()
    before = replace(work, attempts=work.attempts[:end])
    answered = [a for a in reversed(before.attempts) if a.outcome is not Outcome.LOST]
    misses = ()
    if answered and answered[0].outcome is Outcome.NOT_DONE:
        role = answered[0].role
        misses = tuple(a.reason or "没有结果" for a in takewhile(lambda a: a.role is role and a.outcome is Outcome.NOT_DONE, answered))
    return misses if len(misses) >= MISSES else tuple(_failures(before))


def _delivered(work: Work, a: Attempt) -> bool:
    """Engineering delivers a commit; documents, research and operations may deliver without one."""
    return a.role is Role.BUILD and a.outcome is Outcome.DONE and bool(a.head or work.kind != "engineering")


def _verdicts(attempts: tuple[Attempt, ...], head: str) -> list[Attempt]:
    """Verdicts on `head`; without a PR, on whatever was reviewed last."""
    given = [a for a in attempts if a.role is Role.REVIEW and a.outcome in (Outcome.PASS, Outcome.FAIL)]
    head = head or (given[-1].head if given else "")
    return [a for a in given if a.head == head]


def _lost(work: Work) -> tuple[Attempt, ...]:
    """The attempts lost since anything last came back, latest first."""
    return tuple(takewhile(lambda a: a.outcome is Outcome.LOST, reversed(work.attempts)))


def _failures(work: Work) -> list[str]:
    """Why each failed round since the last replan failed. A round is one build and the reviews that followed it,
    so two reviewers rejecting the same commit is one failure. A lost build is no round."""
    since, found = _last_plan(work), []
    builds = [i for i, a in enumerate(work.attempts) if a.role is Role.BUILD and a.outcome is not Outcome.LOST]
    red = None          # the round that made the commit whose checks failed
    if work.pr_head and work.pr_checks == "fail":
        red = next((i for i in builds if i >= since and work.attempts[i].head == work.pr_head), max(builds, default=None))
    for n, i in enumerate(builds):
        if i < since: continue
        build, last = work.attempts[i], n + 1 == len(builds)
        reviews = work.attempts[i + 1:] if last else work.attempts[i + 1:builds[n + 1]]
        why = [v.reason or "验收没通过" for v in _verdicts(reviews, work.pr_head if last else "") if v.outcome is Outcome.FAIL]
        if i == red and not any(w.startswith(RED) for w in why):        # sent back with the details already
            why.append(RED)
        if not _delivered(work, build):
            why.insert(0, build.reason or "没交出可验收的结果")
        elif not why and build.head and any(_delivered(work, b) and b.head == build.head for b in (work.attempts[j] for j in builds[:n])):
            why.append("交回的还是上次那个提交，没有新改动")
        if why: found.append("；".join(dict.fromkeys(why)))
    return found


def _same_problem(work: Work) -> tuple[str, ...]:
    """Why reviewers sent the work back for the one problem they sent it back for most often. A new approach does not
    start this count again. Two reviewers on the same commit count once; a rejection that names no earlier one is a new problem."""
    first, found = {}, {}
    for a in work.attempts:
        if a.role is Role.REVIEW and a.outcome is Outcome.FAIL:
            first[a.id] = first.get(a.same_as, a.id)
            found.setdefault(first[a.id], {})[a.head or a.id] = a.reason or "验收没通过"
    return tuple(max(found.values(), key=len, default={}).values())


def _need(work: Work, failed: bool = False, beat: float = 0.0) -> float:
    """The score this work asks for, never under the lowest line of its kind; one line up after a failure. `beat` is the
    score of a seat that could not do it: the line has to be above that one too, as far as there is one."""
    need = max(work.min_score, (lines := LINES.get(work.kind, CODE))[0])
    return next((t for t in lines if t > max(need, beat)), max(need, lines[-1])) if failed else need


def _plan_need(work: Work, hard: bool = False) -> float:
    """Ordinary planning uses the normal line; a work that has failed twice in a row uses the hard line."""
    lines = LINES.get(work.kind, CODE)
    return max(work.min_score, lines[min(2 if hard else 1, len(lines) - 1)])


def _passes(verdicts, barred, *tags):
    return {v.seat: v.id for v in verdicts if v.outcome is Outcome.PASS and v.seat and v.seat == v.seat.strip() and v.seat not in barred and (None in tags or getattr(v, "group", "") in tags)}


def review_votes(kind, rule, barred, verdicts):
    """The rung for the next review, and each group's PASS votes on this commit (one per non-author seat).
    Multi-group rules count only votes tagged for that group or for the all-groups ticket; untagged old votes
    still count when there is one group."""
    lines = LINES.get(kind, CODE)
    rung = sum(line <= rule.min_score for line in CODE)
    need = rule.min_score if lines is CODE else lines[min(max(rung, 1), len(lines)) - 1]
    groups = rule.groups
    if not groups: return need, ((None, _passes(verdicts, barred, None)),)
    multi, covers = len(groups) > 1, rule.combined.key if len(groups) > 1 and rule.combined else ""
    return need, tuple((g, _passes(verdicts, barred, *((g.key, covers) if multi and covers else (g.key, "") if not multi else (g.key,)))) for g in groups)


def _review_split(work, seats, rule, counts, need, barred, families):
    why = "等验收：" + "，".join(f"{g.label} {len(p)}/{rule.reviewers}" for g, p in counts)
    passed_all = {k: v for _, p in counts for k, v in p.items()}
    unfinished = [(g, p) for g, p in counts if len(p) < rule.reviewers]
    comb = rule.combined if rule.combined and len(unfinished) > 1 else None
    tries = ([("", comb.key, comb.caps, passed_all)] if comb else []) + [(g.label, g.key, g.caps, p) for g, p in unfinished]
    downgraded, waits, machines = [], {}, [s.caps for s in seats if _able(s, Role.REVIEW)]
    fits = lambda caps: any(caps <= has for has in machines)        # noqa: E731
    for label, key, caps, passed in tries:
        # What the card asks for binds only the ends that can use it: no seat has it together with this end's own, but one has with another's.
        elsewhere = {c for c in work.caps - {"trusted"} if label and not fits(caps | {c}) and any(fits(g.caps | {c}) for g, _ in counts)}
        step = _support(work, seats, Role.REVIEW, "start_review", need, why, caps=work.caps - elsewhere | caps, barred=barred | passed.keys(), families=families)
        if step.hold is Hold.KEEPS_FAILING:
            return replace(step, group=key, why=f"{label}：{step.why}" if label else step.why)
        if step.do:
            step = replace(step, group=key)
            if step.actual_score is None and step.required_score is None: return step
            downgraded.append(step)
        elif label:
            waits[key] = f"{label}：{step.why}"
    end = next((s for s in downgraded if s.group != (comb.key if comb else None)), None)
    if end or downgraded: return end or downgraded[0]
    return Step(work.id, hold=Hold.NO_SEAT, why="；".join(waits.get(g.key, "") for g, _ in unfinished))


def _able(seat: Seat, role: Role) -> bool:
    """Release seats only release; other seats can build, review or plan. `seat.roles` keeps its registered post."""
    if role is Role.RELEASE: return role in seat.roles
    return role in seat.roles or (Role.RELEASE not in seat.roles and bool(seat.roles))


def _pick(seats: list[Seat], role: Role, score: float, *, caps: frozenset[str] = frozenset(),
          barred: set[str] = frozenset(), families: set[str] = frozenset(), missed: tuple[str, ...] = (),
          spare: tuple[str, ...] = (), first: tuple[str, ...] = ()) -> Seat | None:
    """The cheapest seat per piece of work done. Among about equally cheap ones (a price band 20% wide, as comparing two by two
    could go round in circles; `idle` quota costs 0): subscription and free before cash, for a review another family than the
    authors', the most idle quota per hour to its reset, then the surest. `missed` seats and families broke down on this work and go
    last; a review tries every other seat first, registered for it or not. `first` seats go before price, `spare` ones only when no
    other fits, both in the order given. Build and review try registered seats first. Busy qualified seats (`open`) wait for a slot;
    only when none has a usable channel does the highest score with a free slot take it, never for release or past `caps`, `barred`."""
    order, ahead = ({name: i for i, name in enumerate(names)} for names in (spare, first))

    def rank(s: Seat) -> tuple:
        cost, at = s.cost / max(s.success, 0.05), order.get(s.name, order.get(s.id, -1))
        band = floor(log(cost, 1.2))
        return (at >= 0, at, missed.count(s.id), missed.count(s.family), ahead.get(s.name, ahead.get(s.id, len(ahead))),
                band if s.idle is None else -inf, s.cash, s.family in families, -(s.idle or 0), band, -s.success, cost, s.id)

    def down(s: Seat) -> tuple:
        at = order.get(s.name, order.get(s.id, -1))
        return at >= 0, at, missed.count(s.id), missed.count(s.family), -s.score, role is not Role.PLAN and role not in s.roles, rank(s)

    def able(s: Seat, floor: bool = True) -> bool:
        return (_able(s, role) and isfinite(s.score) and (not floor or s.score >= score) and caps <= s.caps
                and s.id and s.id == s.id.strip() and s.id not in barred)

    def fit(s: Seat, floor: bool = True) -> bool:
        return able(s, floor) and s.open and s.free > 0

    if role is Role.RELEASE: return min([s for s in seats if fit(s)], default=None, key=rank)
    groups = [seats] if role is Role.PLAN else [[s for s in seats if role in s.roles], [s for s in seats if role not in s.roles]]
    if role is Role.REVIEW:
        groups = [[s for s in g if s.id not in missed] for g in groups] + groups
    for group in groups:
        if found := [s for s in group if fit(s)]: return min(found, key=rank)
    if any(able(s) and s.open for s in seats): return None
    return min([s for s in seats if fit(s, False)], default=None, key=down)


def _no_seat(work: Work, seats: list[Seat], role: Role, score: float, caps: frozenset[str], *,
             barred: set[str] = frozenset()) -> Step:
    """`seats` includes the busy ones: a capability nobody has is not a matter of waiting for a slot."""
    able, name, wants = [s for s in seats if _able(s, role)], NAMES[role], "、".join(sorted(caps))
    if able and not any(caps <= s.caps for s in able):
        nowhere = "、".join(sorted(caps.difference(*(s.caps for s in able))))
        why = f"做这类活的{name}工位都不具备 {nowhere}" if nowhere else f"做这类活的{name}工位没有一个同时具备 {wants}"
        return Step(work.id, hold=Hold.NO_SEAT, why=why + "，有工位具备后再派")
    usable = [s for s in able if caps <= s.caps and isfinite(s.score) and s.id and s.id == s.id.strip() and s.id not in barred]
    qualified = [s for s in usable if s.score >= score]
    having = f"、具备 {wants} " if caps else ""
    if any(s.open for s in qualified):
        return Step(work.id, hold=Hold.NO_SEAT, why=f"{CROWDED}；有空位{having}的{name}工位空出来后再派")
    if qualified: return Step(work.id, hold=Hold.NO_SEAT, why=f"够分的{name}工位没额度或不在线，等恢复；额度恢复或上线后再派")
    return Step(work.id, hold=Hold.NO_SEAT, why=f"没有够格（{score:g} 分以上）、有额度且在线{having}的{name}工位，有空位或额度重置后再派")


def _send(work: Work, seats: list[Seat], role: Role, do: str, score: float, why: str, *, carry: tuple[str, ...] = (),
          caps: frozenset[str] = frozenset(), missed: tuple[str, ...] = (), **fit) -> Step:
    """Hand the work to the best seat, those that just lost it last. Once it was lost often enough only a family that has not
    lost it yet gets it; when every one that could take it has, wait for the channels."""
    lost, barred = _lost(work), fit.pop("barred", None) or frozenset()
    gone = {a.family for a in lost} if len(lost) >= LOSSES else set()
    caps |= work.caps & {"trusted"}  # Replanning also sees the failure reports, but needs no build host.
    fit |= dict(caps=caps, missed=missed + tuple(x for a in lost for x in (a.seat, a.family)))
    seat = _pick(seats, role, score, barred=barred | {s.id for s in seats if s.family in gone}, **fit)
    if gone and not (seat and seat.score >= score):         # a broken family that is good enough still comes before a downgrade
        seat = _pick(seats, role, score, barred=barred, **fit)
    # Nobody free, and every family good enough has broken: it is the channels that are awaited, not a slot or quota.
    fit_for = {s.family for s in seats if _able(s, role) and s.score >= score and caps <= s.caps and s.id not in barred}
    if gone and not work.channel_back and (seat.family in gone if seat else fit_for and fit_for <= gone):
        return Step(work.id, hold=Hold.NO_SEAT,
                    why=f"渠道连续出错，等恢复：连着断了 {len(lost)} 次，能接的几家都断过，最近一次是{lost[0].reason or '没有回音'}")
    if not seat: return _no_seat(work, seats, role, score, caps, barred=barred)
    if seat.score < score:
        note = f"{DOWNGRADE}{seat.name}（要 {score:g} 分，差 {score - seat.score:g} 分）"
        why = f"{note}；{why}" if why else note
        return Step(work.id, do=do, seat=seat.id, why=why, carry=carry, required_score=score, actual_score=seat.score)
    return Step(work.id, do=do, seat=seat.id, why=why, carry=carry)


def _build(work: Work, seats: list[Seat], why: str = "") -> Step:
    """Start or restart the work: one tier up after a failure, a new plan after two, stop after two more. One problem that
    keeps coming back stops it whatever the approach."""
    if len(same := _same_problem(work)) >= SAME:
        return Step(work.id, hold=Hold.KEEPS_FAILING, why=f"同一个问题打回 {len(same)} 次还没修好，不再重派，等目标层拆成新活或撤下：{same[-1]}",
                    carry=same, cause="same_problem")
    failures = _failures(work)
    if len(failures) >= 2:
        if work.replans or _last_plan(work):
            return Step(work.id, hold=Hold.KEEPS_FAILING, why=f"换过做法又两次没成，等目标层再换做法：{failures[-1]}",
                        carry=tuple(failures), cause="build_failures")
        return _support(work, seats, Role.PLAN, "start_plan", _plan_need(work, len(failures) >= 2),
                        "两次没做成，换个做法或拆开", carry=tuple(failures))
    if work.pr_mergeable is False and work.pr_head and not work.merged:     # only when the work is otherwise going to build
        why = CONFLICT if not why or why == CONFLICT else f"{why}；{CONFLICT}"
    last = next((a for a in reversed(work.attempts) if a.role is Role.BUILD and a.outcome is not Outcome.LOST), None)
    # The seat itself could not do it: somebody better. Sent back by a reviewer or the checks: whoever wrote it may well be the one to fix it.
    beaten = last if failures and last and last.outcome is Outcome.NOT_DONE else None
    need, rework = _need(work, bool(failures), beaten.score if beaten else 0.0), _rework_failures(work)
    why = why or ("按新做法重做" if rework and not failures else "上次没做成，提高一档再做" if beaten else "按打回的意见返工" if failures else "上次断在渠道上，不算没做成，重派" if _lost(work) else "可以开工")
    return _send(work, seats, Role.BUILD, "start_build", need, why, carry=(rework + tuple(failures)) if rework else tuple(failures), caps=work.caps,
                 missed=(beaten.seat,) if beaten else ())


def _support(work: Work, seats: list[Seat], role: Role, do: str, score: float, why: str, **rest) -> Step:
    """Review, plan or release. Breaking down here is not the work's failure: try another seat, but not forever. A seat that
    once said it cannot do this step stays last for this work, also after the next build."""
    answered = [a for a in reversed(work.attempts) if a.outcome is not Outcome.LOST]
    misses = tuple(takewhile(lambda a: a.role is role and a.outcome is Outcome.NOT_DONE, answered))
    if len(misses) >= MISSES:
        return Step(work.id, hold=Hold.KEEPS_FAILING,
                    why=f"这一步连续 {len(misses)} 次没跑成，等目标层换做法：{misses[0].reason or '没有结果'}",
                    carry=tuple(a.reason or "没有结果" for a in misses), cause="step_failures")
    unfit = tuple(a.seat for a in work.attempts if a.role is role and a.outcome is Outcome.NOT_DONE)
    return _send(work, seats, role, do, score, why, missed=unfit, **rest)


def _review(work: Work, seats: list[Seat], rule: ReviewRule, verdicts: list[Attempt]) -> Step | None:
    """The next review still owed on the current commit, or None when every group has enough."""
    authors = [a for a in work.attempts if a.role is Role.BUILD]
    barred = {a.seat.strip() for a in authors}
    need, counts = review_votes(work.kind, rule, barred, verdicts)
    if all(len(passed) >= rule.reviewers for _, passed in counts):
        return None
    families = {a.family for a in authors}
    if not rule.groups:
        return _support(work, seats, Role.REVIEW, "start_review", need, f"等验收，已通过 {len(counts[0][1])}/{rule.reviewers}",
                        caps=work.caps | rule.caps, barred=barred | counts[0][1].keys(), families=families)
    if len(rule.groups) > 1:
        return _review_split(work, seats, rule, counts, need, barred, families)
    group, passed = counts[0]
    step = _support(work, seats, Role.REVIEW, "start_review", need, f"等验收，已通过 {len(passed)}/{rule.reviewers}",
                    caps=work.caps | group.caps, barred=barred | passed.keys(), families=families)
    return replace(step, group=group.key)


def _after_merge(work: Work, seats: list[Seat]) -> Step:
    if not work.ships or work.released:
        return Step(work.id, do="finish", why="已合并，没有剩下的步骤" if not work.ships else "已发布")
    if work.release_wait or any(a.role is Role.RELEASE and a.outcome is Outcome.DONE for a in work.attempts):
        return Step(work.id, hold=Hold.DEPENDS, why=work.release_wait or "需核对上次发布的运行和渠道结果，不重复发布")
    return _support(work, seats, Role.RELEASE, "release", _need(work), "已合并，可以发布", caps=work.caps)


def _relay(work: Work, seats: list[Seat]) -> Step:
    """A release handed on step by step. The ledger keeps every step as a release attempt; the recipe says who may do it."""
    relay = work.relay
    if work.released:
        return Step(work.id, do="finish", why="已发布")
    if relay.hold:
        return Step(work.id, hold=Hold.DEPENDS, why=relay.hold, cause="release_hold")
    # Whoever did the step before completes it, unless they are no longer fit or have no room now.
    back = any(s.id == relay.prefer and _able(s, relay.role) and s.score >= relay.score
               and relay.caps <= s.caps and s.free > 0 for s in seats)
    one = relay.only or (relay.prefer if back else "")
    barred = {s.id for s in seats if s.id in relay.barred or s.name in relay.barred or (one and s.id != one)}
    # Failures count against this step's role, and only from the current round.
    attempts = tuple(replace(a, role=relay.role) for a in work.attempts if a.id > relay.since)
    step = _support(replace(work, attempts=attempts), seats, relay.role, "release", relay.score, relay.text,
                    caps=relay.caps, barred=barred, spare=relay.spare, first=relay.first)
    return replace(step, why=f"{SIGNER}{step.why}") if step.hold is Hold.NO_SEAT and relay.role is Role.RELEASE else step


def _forgive_rerun(work: Work) -> Work:
    """Checks that were red and pass now on the same commit were the machine's fault, not the work's: forget the red run,
    and the round right after it if that only ran them again. A reviewer's rejection, an older commit, or a round that
    came back empty-handed stays a failure. So does a commit GitHub would not merge,
    green or not, until it is merged after all."""
    commit, tried = work.pr_head, work.attempts
    forget = {i for i, a in enumerate(tried) if a.seat == "ci" and a.head == commit and (work.merged or a.family != "merge")}
    if work.pr_checks != "pass" or not forget:
        return work
    red = min(forget)
    rejected = any(a.role is Role.REVIEW and a.outcome is Outcome.FAIL and a.head == commit for a in tried[:red])
    again = next((i for i, a in enumerate(tried) if i > red and a.outcome is not Outcome.LOST), None)
    if again is not None and not rejected and _delivered(work, tried[again]) and tried[again].head == commit:
        forget.add(again)
    return replace(work, attempts=tuple(a for i, a in enumerate(tried) if i not in forget))


def next_step(work: Work, seats: list[Seat], rule: ReviewRule, *, finished: set[str], others: list[Work]) -> Step:
    """`seats` as they are for this kind of work, the busy ones too, with `free` at 0. Only a build changes files, so only a
    build waits for the work ahead of it on the same files."""
    step = _next(work, seats, rule, finished)
    if step.do == "start_build" and (ahead := _in_the_way(work, others, finished)):
        return Step(work.id, hold=Hold.BUSY, why=f"和 {ahead[0].id} 改到同一处，它合并或停下后再走")
    return step


def _next(work: Work, seats: list[Seat], rule: ReviewRule, finished: set[str]) -> Step:
    if parked := _parked(work, finished):
        return parked
    if _running(work):
        return Step(work.id, hold=Hold.BUSY, why="已有工位在做，它交回结果后再走")
    if work.kind == "lead":
        if not work.wake_key:
            return Step(work.id, hold=Hold.DEPENDS, why="没有待处理的叫醒，先歇着")
        return _support(work, seats, Role.PLAN, "start_plan", max(work.min_score, LEAD[work.wake_hard]),
                        "疑难叫醒，想一次下一步" if work.wake_hard else "有新的叫醒，想一次下一步")
    # Merging needs a build that answered for this very commit; who pushed it is never guessed.
    vouched = not work.pr_head or any(_delivered(work, a) and a.head == work.pr_head for a in work.attempts)
    work = _forgive_rerun(work)
    start = _last_plan(work)
    delivered = [i for i, a in enumerate(work.attempts) if i >= start and _delivered(work, a)]
    votes = _verdicts(work.attempts if work.pr_head or not delivered else work.attempts[delivered[-1]:], work.pr_head)
    failed = any(v.outcome is Outcome.FAIL for v in votes)
    if work.merged:
        if work.relay:
            return _relay(work, seats)
        # A replan may say the code is fine as it is, so a delivery from before it still vouches for what was merged.
        known = work.pr_head and any(_delivered(work, a) and a.head == work.pr_head for a in work.attempts)
        rerunning = work.pr_checks in ("pending", "rerun") and all(v.seat == "ci" for v in votes if v.outcome is Outcome.FAIL)
        # Nobody builds on a merged commit any more, so a missing or voided build receipt never comes: that is for the goal layer too.
        orphan = work.pr_head and not known and work.pr_checks not in ("pending", "rerun")
        if failed and not rerunning or work.pr_checks == "fail" or orphan:      # it is in main already: building on this commit again cannot help
            bad = tuple(dict.fromkeys(v.reason or "验收没通过" for v in votes if v.outcome is Outcome.FAIL)) or (RED if work.pr_checks == "fail" else UNVOUCHED,)
            return Step(work.id, hold=Hold.KEEPS_FAILING, why=f"已合进主干，但还不能算完成：{bad[0]}；等目标层另开修复或撤下",
                        carry=bad, cause="merged_unclean")
        if not known or work.pr_checks != "pass":
            return Step(work.id, hold=Hold.DEPENDS, why="已合并，先核对同一提交的作者和检查")
        return _review(work, seats, rule, votes) or _after_merge(work, seats)
    if not delivered or failed:
        return _build(work, seats)
    checks = work.pr_checks if work.pr_head else "pass"
    if checks == "fail":
        return _build(work, seats, why=f"{RED}，照报错改")
    # This comes before the review: solving it makes a new commit, which needs a new review.
    if work.pr_mergeable is False:
        return _build(work, seats)
    if checks == "rerun":
        return Step(work.id, hold=Hold.BUSY, why="检查没过，在等重跑的结果，过了再验收、合并")
    if not vouched:         # before the review: this build is owed anyway, and it may well push another commit
        return _build(work, seats, why="PR 现在的提交没有开发回执，重新派开发核对后交活")
    if owed := _review(work, seats, rule, votes):
        return owed
    if checks != "pass":
        return Step(work.id, hold=Hold.BUSY, why=f"验收够了，检查还{'没登记，久等不来会自动关开 PR 催一次' if checks == 'none' else '在跑'}，跑完再合并")
    if work.pr_head:
        return Step(work.id, do="merge", why="验收够了，可以合并")
    if work.kind == "engineering":
        return Step(work.id, hold=Hold.DEPENDS, why="验收过了，等查到它的 PR 再合并")
    return Step(work.id, do="finish", why="验收过了，没有要合并的代码")


def plan_round(works: list[Work], seats: dict[str, list[Seat]], rules: dict[str, ReviewRule], *,
               finished: set[str], limit: int, rooms: dict[str, int], given: int = 0) -> list[Step]:
    """One step for every piece of work. Releases and leads go first, then the most valuable, started or not; work that others wait for
    counts as much as the most valuable of them. Every TURN-th slot goes to the started work handed out longest ago, so all of it gets
    finished. `seats` is keyed by kind of work; a seat (same id) has the same slots in every list, so one taken is gone in all.
    `rooms` is how many more pieces of work each machine can take, over all its seats; a machine not in it takes none.
    `given` is how many slots were ever handed out: one more each time, so the turns come round whatever is finished meanwhile."""
    works, taken, rooms, steps, gave = [w for w in works if w.kind != "lead" or w.wake_key], Counter(), dict(rooms), [], []

    def ask(work: Work, others) -> Step:
        mine = [replace(s, free=s.free - taken[s.id] if rooms.get(s.machine, 0) > 0 else 0) for s in seats.get(work.kind, ())]
        return next_step(work, mine, rules[work.id], finished=finished, others=[o for o in others if o.id != work.id])
    alone, worth = {w.id: ask(w, ()) for w in works}, {w.id: w.value for w in works}
    now = {w.id: w for w in works if alone[w.id].hold is not Hold.KEEPS_FAILING}        # stopped until the goal layer decides: nobody is on its files
    waits = [(i, w.id) for w in works if not w.owner_stop and not w.needs_owner for i in (*w.depends, *(o.id for o in _in_the_way(w, [o for o in now.values() if o.id != w.id], finished)))]
    while more := {i: worth[w] for i, w in waits if i in worth and worth[w] > worth[i]}:        # all the way down: what one waits for may itself wait
        worth |= more
    rest = sorted(works, key=lambda w: (w.relay is None and w.kind != "lead", -worth[w.id], _place(w)[1:]))
    last = {w.id: max((a.id for a in w.attempts if a.seat not in ("ci", REWORK)), default=0) for w in works}        # a red check is no turn
    while rest:
        due = [w for w in rest if w.stage in IN_FLIGHT and alone[w.id].do in SEATED and (given + len(gave)) % TURN == 0]
        work = min(due, key=lambda w: (last[w.id], w.id)) if due and rest[0].relay is None and rest[0].kind != "lead" else rest[0]
        rest.remove(work)
        step = ask(work, now.values())
        if limit <= 0 and work.kind != "lead" and (step.do in SEATED or step.hold is Hold.NO_SEAT):
            step = Step(work.id, hold=Hold.NO_SEAT, why="同时在外面的单到上限了，有单交回就接着派")
        elif step.do in SEATED:
            limit -= work.kind != "lead"            # a lead only thinks for a few minutes; full hands must not stop it from being asked
            gave.append((work.id, step.seat, at := next(s.machine for s in seats[work.kind] if s.id == step.seat)))
            taken[step.seat], rooms[at] = taken[step.seat] + 1, rooms[at] - 1
            now[work.id] = replace(work, stage=work.stage if work.stage in IN_FLIGHT else Stage.BUILD, attempts=(*work.attempts, OUT))
        elif CROWDED in step.why:                   # who got the slots it could have had, or which machines are full although a seat is free
            full = sorted({s.machine for s in seats[work.kind] if s.open and s.free > taken[s.id] and rooms.get(s.machine, 0) <= 0})
            lost = [i for i, seat, at in gave if seat == alone[work.id].seat or at in full]
            step = replace(step, why=f"{step.why}。{'这一轮的空位给了 ' + '、'.join(lost) if lost else '机器名额满了：' + '、'.join(full) if full else '工位都占着'}")
        if work.stage not in IN_FLIGHT and not work.pr_head and work.id in now and (step.hold is Hold.BUSY or CROWDED in step.why):
            now[work.id] = replace(work, stage=Stage.BUILD)     # its files are taken, or it is next for them: nothing worth less slips in
        steps.append(step)
    return steps
