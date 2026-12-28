# The full logic

[简体中文](./LOGIC.zh-CN.md)　[Home](../README.md)　[Interactive version](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en)

This document sets out everything Butler OS is meant to do: who owns each step, what counts as done, what happens when it fails, and how far it works today. The public code runs a few days behind and covers only the dispatch decision.

As of 29 December 2026, each step has one of three statuses.

- **Running**: used every day.
- **Partial**: in daily use, with known gaps.
- **Planned**: a prototype, or not started.

## Contents

[Purpose](#goal) · [The loop](#loop) · [Goals and tasks](#goals) · [Roles](#roles) · [From one sentence](#words) · [Dispatch](#dispatch) · [Waiting](#waits) · [Quota](#quota) · [Models](#models) · [Review](#review) · [Failure and recovery](#recovery) · [Machines](#machines) · [Release](#release) · [When it asks you](#ask) · [Finding opportunities](#initiative) · [Rules and memory](#memory) · [Self-improvement](#improve) · [Hard limits](#limits) · [Portability](#portable) · [Proof](#proof)

<a id="goal"></a>

## 1. Purpose

You say what you want. The team turns it into something you can use, then keeps improving it until the goal is met.

- **It finishes what it is sure about.** When the problem is clear, the change can be undone and an independent review passes, the team ships the fix and then tells you.
- **It looks for what you have not thought of.** The team finds new directions worth trying, and asks before acting on them.
- **You choose how closely to take part.** Discuss a single interaction in detail, or give only the large goal. Work continues after every chat window closes.
- **It knows when to stop.** Once the goal is met, or more effort is no longer worth it, work stops, however much quota is left.

<a id="loop"></a>

## 2. The loop

| Step | Owner | Done when | If it fails | Status |
|:---|:---|:---|:---|:---|
| Capture | Butler | Your words are in the ledger and you have a reply | A broken sync raises an alarm and missed words are collected by another route | Running. Entries sometimes lag, and a long conversation once lost a message |
| Plan | Project lead | The task states its result, evidence, files, prerequisites and difficulty | Another lead takes over. You do not repeat yourself | Running. Good ideas still often come from a chat model |
| Dispatch | Program | The seat confirms it started. A reservation does not count | The reason for waiting is recorded, with what would end it | Running |
| Build | A seat | It hands back the result, commit, evidence and anything unfinished | A higher ability bar, then a new approach, then a stop | Running |
| Review | Another seat | Every requirement is checked on that commit. Anything not run is marked untested | It goes back with the failing item and steps to reproduce | Running. Some work is reviewed more than once |
| Release | Program, with named signers | The package fetched from the users' update channel is the one that was tested | It rolls back. One blocked platform does not hold up the others | Partial. A stuck release can still need a person |
| Verify | Project lead | There is evidence that the original problem is gone | Back to planning for another task | Partial. Most releases are confirmed only as far as the channel |
| Continue or stop | Project lead | Every criterion has evidence, so work stops | A gap wakes the lead to open the next task | Partial. In a replay, switching back to an older build alerted the lead again |

Merged, packaged, published, available to you and actually fixed are five separate facts. Each needs its own evidence.

<a id="goals"></a>

## 3. Goals sit above tasks

A task is only a means. Closing every task does not make the product good enough, and an open task does not mean the goal is moving. The team works on one main product at a time so that quota and attention are not spread thin. Within a product, each platform has its own goals and progress.

An active goal must always be able to answer eight questions:

1. What do we want?
2. What is actually true now?
3. What is the evidence?
4. What is the biggest gap?
5. What is most worth doing next?
6. Who owns it?
7. Why is it not moving?
8. Which decision truly needs you?

Common situations have fixed answers:

| Situation | Response |
|:---|:---|
| The goal is unmet and no task exists | The gap is a new fact. It wakes the lead to open the next task |
| A task has not moved for a long time | The specific reason is recorded. Work resumes when it clears, or returns to the lead |
| Several tasks share one cause | They become one task, and the cause is fixed first |
| One platform is blocked | Only that platform waits |
| A criterion is replaced by a newer decision | The criterion changes, and old verdicts do not carry over |
| The code is finished but nobody can use it | It is not delivered. Work continues until you can update |
| It is released, but the fix is unconfirmed | It stays "to be verified" and is never called fixed |
| The goal itself needs to change | It is revised from your new words, and the old version is kept |
| More work brings little | It stops, and the reason is recorded |

**Partial.** Following a defect with the next task works in production. Finding gaps by going through the product criteria one by one is not fully proven.

<a id="roles"></a>

## 4. Roles

A role is defined by ability, not by a particular model or chat window. At least two providers must be able to fill each one.

- **You** set the direction and make the decisions only you can make.
- **Butler** takes in what you say, replies, passes the work on and reports results. It never takes long work, so it can always accept the next request.
- **The project lead** judges value, splits work, changes the plan and decides whether to continue. There is one per product. It wakes only when facts change, thinks once and leaves. Every conclusion goes into the ledger.
- **The program** dispatches, queues, reconciles, keeps time and hands releases on.
- **A seat** is one model, set up on one machine, that can take tasks. Seats for building, reviewing, research and signing each do one job and return a structured result.
- **Chat models** are the strong models you talk to. They can offer ideas and judgement, but they sit outside the loop, which should keep running without them. They share decisions and handover notes.

| The program handles | A model handles |
|:---|:---|
| Time, quota, concurrency, conflicts, dependencies | Needs, product trade-offs, interaction |
| State changes, whether proof exists, whether it was already done | Causes of failure, choice of approach |
| Permissions, signing scope, duplicate requests | Whether something is worth doing, and whether it is good enough |

If the facts have not changed, the same question is not put to a model twice.

**Running.**

<a id="words"></a>

## 5. From one sentence

- Whoever you talk to takes it. They reply first, and only work for the team is registered.
- **A chat is not an order.** Ideas, preferences, decisions and instructions are recorded separately.
- A task created from your request should quote your words as its first acceptance criterion.
- A later message is judged as an addition, a correction, a replacement or a new matter. If a seat already started on the old wording, the team should track the correction until later work covers it.
- Each matter has its own owner, context and record, and you can open it for a closer discussion.
- The same sentence arriving by two routes should be handled once.

**Partial.** In replays, Butler kept the original review when two chat models forwarded the same request. A new condition triggered another review, but the task could still lose the exact path. [What got lost during review](./ROADMAP.md#gaps)

<a id="dispatch"></a>

## 6. How dispatch decides

Each round follows a fixed order. The same facts always give the same decision.

1. **Can it be done?** Tools, permissions, devices and ability scores must fit. An author cannot review their own change.
2. **What goes first?** The most valuable work. A task that blocks another inherits that task's value. Releases and project-lead planning come first. One slot in three goes to the started task that has waited longest, so nothing waits forever.
3. **Who does it?** Qualified seats are compared by the expected cost of finished work: cost per attempt divided by the chance of success, with rework counted. Spare quota that would expire at the reset counts as zero cost and goes first. When two are within about 20% of each other, subscription and free go before pay-as-you-go. If nobody qualifies, the strongest free seat steps in and the gap is recorded.
4. **Quota pace.** Providers with quota to spare before a reset move forward. Providers used too fast move back.
5. **One last check.** Room, permissions and commits can change between the decision and the action.

Work is divided according to its natural shape: one person, several people, competing proposals, design before code, a script, or not at all. It is never split just to fill slots. Building must stay in step with the capacity to review, merge and sign.

Two tasks that change the same place queue. When the first one stops, it gives up its place at once.

**Running.** [`core/decide.py`](../core/decide.py) is the public snapshot of this part.

<a id="waits"></a>

## 7. Six reasons to wait

| Reason | Meaning | Ends when |
|:---|:---|:---|
| `BUSY` | Being worked on, checks unfinished, or a conflict with another task | The earlier step is handed in |
| `DEPENDS` | A prerequisite is open | It is done |
| `NO_SEAT` | No qualified seat, quota or device is free | One becomes free, resets or recovers |
| `NEEDS_OWNER` | Only you can decide | You answer |
| `OWNER_STOPPED` | You stopped it | Only you can lift it |
| `KEEPS_FAILING` | Repeated failure, so it needs another approach | The lead brings a new plan or drops it |

A wait without a reason is treated as a fault.

**Running.**

<a id="quota"></a>

## 8. Quota

The aim is to get as much useful work as possible from subscriptions already paid for. Simply using up the allowance is not the aim.

1. Your own use is never limited. The team adjusts to what remains.
2. Each pool is tracked separately: remaining quota, time to reset, recent speed and short-window limits.
3. The further a pool falls behind an even pace, the earlier it is used, and the lead is woken to look for suitable work. The further ahead it runs, the more work moves to other qualified models. The adjustment grows as the reset approaches.
4. The strongest models are kept for hard work. Ordinary work goes to models that are good enough.
5. Spare quota goes into better plans, more realistic tests and useful research.
6. Dispatch stops at 95%. The rest is yours, and only you can release it.
7. If nothing is worth doing, leftover quota is fine.

When one provider runs out, another qualified one takes over. If none qualifies, the strongest available seat steps in and the shortfall is recorded.

**Running.**

<a id="models"></a>

## 9. Choosing models

- **Discover**: keep watching for new models and versions.
- **Learn**: read public benchmarks first, then other people's successes and failures on real work.
- **Try**: start with low-risk tasks, and check permission and cost.
- **Judge**: public results decide who qualifies. Our own independently reviewed results decide the order. Building and reviewing are judged apart, as are different kinds of work.
- **Keep or retire**: judge again when a version changes, and retire models that others consistently beat.

The environment counts too. The same model can perform differently with other tools, reasoning effort or channels.

**Partial.** Code from a new model has passed independent review and been merged. No single record yet runs from discovery to being chosen again on merit.

<a id="review"></a>

## 10. Review

- The reviewer is not the author and did not take part in building the change.
- A verdict covers one commit. A new commit needs a new review.
- Each requirement gets its own verdict: passed, failed or untested. An overall pass should not hide an untested item.
- Automated checks and independent review are both required. Neither replaces the other.
- Risk sets the depth. A wording change needs a look at the diff, an ordinary feature must be run, and a high-risk change must also prove it can be undone.
- Signing keys, payments and deleting user data need two non-authors who each run it and pass it. They may use the same model, but must be separate seats.

**Running.** Per-item verdicts are part of the instructions; the program itself checks only the overall one. Changes to the written rules are approved by you and do not go through this review.

<a id="recovery"></a>

## 11. Failure and recovery

Two things are kept apart: **the work failed**, and **the channel broke**.

| What happened | Response |
|:---|:---|
| First failure | The ability bar goes up one level, with the reason attached. A seat that could not do it is replaced; work sent back by a reviewer may return to its author |
| Second failure | Coding stops and planning starts again |
| The new plan also fails twice | It stops and returns to the goal: continue, settle for less or drop it |
| The same problem is rejected three times | It stops, whatever the approach |
| Interrupted, rate-limited or logged out | The interruption does not count as a failed attempt. The dispatcher prefers an eligible agent that has not been interrupted |
| Three interruptions in a row | Only providers that have not broken are used. If all have, it waits |
| No receipt after sending | Check whether it ran before sending again |
| The program restarts or is upgraded | Restore from the ledger, reconcile every item, repeat nothing that finished |
| A machine goes offline | The task moves to another suitable machine |
| A person is needed | Say it once: what to do, why, and what happens next |

A fault stops only the part it affects. When a task is half done, the missing part is tracked separately. Evidence that exists only after merge or deployment is checked by a non-author before the work counts as done.

**Partial.** Lost machines, rate-limit handovers and restarts have production records. A whole unattended night does not.

<a id="machines"></a>

## 12. Machines

- Measured memory, processor and disk decide how much a machine can run, up to a configured limit.
- Seats on one machine share its room, which is never counted twice.
- A test device serves one task at a time. Tasks that do not need it do not wait for it.
- When you use a machine, the team gives way.
- Each machine clears files it no longer needs. After eight hours without a user, software that no work needs is closed.

**Partial.** Measured room already shapes dispatch. The queue for test devices is sometimes unfair.

<a id="release"></a>

## 13. Release

Each platform has its own relay: fix the commit → build → test → approve → distribute → fetch from the users' channel and compare → confirm the problem is gone.

- A new package makes the old test invalid.
- Updates are tested the way users receive them.
- The way back is ready before release.
- Only named seats can sign. If none is available, the release waits; nobody else stands in.
- A reviewed change that can be undone ships directly, and you are told afterwards.

**Partial.** All four client platforms have shipped this way.

<a id="ask"></a>

## 14. When it asks you

Only four things need you: **new spending, something that cannot be undone, something that requires you in person, or a change of direction**.

- Each question gives the background, one or two options, a recommendation, and what happens if you do not answer.
- Only the related task waits.
- Something you stopped cannot be reopened under another name or by another chat model.
- An old restriction whose reason has expired must not block work forever.

<a id="initiative"></a>

## 15. Finding opportunities

- **Inside a goal**: a defect or improvement with evidence goes straight into the loop. Defects found in review or release, and runtime alerts, go to the project lead. Each is followed up, and raised again if it has not recovered.
- **Beyond it**: research only, with no code and no tasks. Several models think separately and then challenge each other. An idea that survives is raised once, while you are chatting.
- If you agree, it goes deeper step by step. If you do not respond, it is dropped.
- Work it starts by itself states the evidence, why now, what success looks like and when to stop.
- There is no target number. With no good idea, nothing is raised.

**Partial.** Inside a goal, there is a complete case from defect to release. Beyond it, only the first round has been done.

<a id="memory"></a>

## 16. Rules and memory

- Each rule has one authoritative text with its source, date and scope. A new rule names the one it replaces.
- Six kinds of content are kept apart: your decisions, your preferences, passing ideas, AI suggestions, verified facts and practices that have expired. An AI suggestion never becomes your decision.
- When you correct something, the first question is where to fix it: the program, the rule, the choice of model, or only this task.
- New rules are collected once a day and take written effect after you review them.
- A seat receives only what is relevant to its task.

**Partial.**

<a id="improve"></a>

## 17. Self-improvement within limits

Internal maintenance has five levels: faults that block delivery, faults that affect the whole team, efficiency gains with clear value, routine upkeep, and optional exploration. The first two come first. The rest must compete with product work.

- One root cause becomes one task. When a problem returns, the structure changes instead of gaining another patch.
- The core has a line limit. Adding a feature means simplifying first.
- Skills improve in three ways: finding new ones, following updates and strengthening the ones used most. A replacement must first win on the same tasks.

**Partial.** The mechanism is in use. There is not enough comparison data to show that it makes the system simpler or cheaper.

<a id="limits"></a>

## 18. Hard limits

- Keys, login states and personal information never enter tasks, code or public content.
- When rate-limited, it waits or changes provider. It does not evade the limit.
- It never tops up, buys quota or turns on pay-as-you-go by itself.
- There is one ledger. A task's state is never guessed from comments or wording.
- Review and checks cannot be bypassed to force a merge.
- When the ledger disagrees with an outside system, the outside result counts. Reconcile first, then act.
- A blocked action is not attempted another way.

**Running.**

<a id="portable"></a>

## 19. Portability

The final form does not depend on one model, one computer or one task platform. It should work with a few ordinary models and use stronger ones where they matter most.

**Planned.** So far the full loop has run on one machine with simulated seats.

<a id="proof"></a>

## 20. Proof

Independent review of 27 items on 29 December 2026 at 02:24 Beijing time. **15 passed, 1 failed, 11 lack evidence**. 6 of the 15 passed only in isolation or in replays. [All 27 results](./ROADMAP.md#acceptance) · [What got lost during review](./ROADMAP.md#gaps) · [Two fixes verified in replay](./ROADMAP.md#rechecked)

Three proofs matter most, and none is complete:

1. A casual sentence becomes something you can use, with no chat model doing any of the work.
2. The team recovers by itself from lost dispatches, expired logins, failed checks and full machines.
3. Every chat window stays closed for a whole night, and there are real results in the morning.
