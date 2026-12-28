# Butler OS roadmap

[简体中文](./ROADMAP.zh-CN.md)　[Back to the overview](../README.md)

**Updated 29 December.** The [full logic](./LOGIC.md) describes what we want. This page lists what is still missing.

The biggest test is whether the team can turn one real request into something the user can use after every chat window has closed. **That end-to-end test is still open.**

[27 acceptance items](#acceptance) · [What got lost during review](#gaps) · [Two fixes verified in replay](#rechecked) · [Six long-term priorities](#whats-next) · [Where this leads](#a-lead-agent-for-the-whole-team)

<a id="acceptance"></a>

## 27 acceptance items, one by one

Independent review of 27 items on 29 December 2026 at 02:24 Beijing time. **15 passed, 1 failed, 11 lack evidence**. 6 of the 15 passed only in isolation or in replays. These 6 still need confirmation in daily use.

### Do results improve?

| Item | What it tests | Result |
|:---|:---|:---|
| R01 | How much more useful work is delivered in the same time | No proof yet |
| R02 | How long it takes from a request to something usable | No proof yet |
| R03 | Whether you chase, relay and correct less often | No proof yet |
| R04 | Whether work continues when a chat model stops, quota runs out or a machine fails | No proof yet |
| R05 | Whether it finds worthwhile work while the product is unfinished | Passed |
| R06 | Whether it produces the next version worth trying on its own initiative | Passed |
| R07 | Whether pointless upkeep, repeated judgement and repeated review go down | No proof yet |
| R08 | Whether expensive models waste less at the same quality | No proof yet |
| R09 | Whether each subscription is used for what it does well | No proof yet |
| R10 | Whether new features make the system simpler and more reliable | No proof yet |
| R11 | Whether you can share an idea at any time without managing the team | No proof yet |
| R12 | Whether the ability lasts after every conversation has ended | No proof yet |

### Does it behave when things go wrong?

| Item | What it tests | Result |
|:---|:---|:---|
| S01 | Every task is closed but the goal still has a gap | Passed in isolation or replay only |
| S02 | Many tasks are open and nobody is on them | Passed in isolation or replay only |
| S03 | Paths, punctuation and jargon reach the team intact, including additions during review | **Failed** |
| S04 | The chat model suddenly runs out of quota | No proof yet |
| S05 | A model keeps returning unusable results | Passed in isolation or replay only |
| S06 | Different agents keep finding the same problem | Passed |
| S07 | A machine disappears | Passed |
| S08 | One platform waits for approval while the others carry on | Passed |
| S09 | A new decision replaces an old rule | Passed |
| S10 | Work is built but nobody reviews or merges it | Passed in isolation or replay only |
| S11 | Two chat models pick up the same request | Passed in isolation or replay only |
| S12 | Work is partly done with failed items | Passed |
| S13 | Quota is left over and nothing is worth doing | Passed in isolation or replay only |
| S14 | An upgrade or restart happens mid-run | Passed |
| S15 | An improvement the team found becomes something you can use | Passed |

**Scope of the passes.** R05 and S15 show that the team can spot defects during planned product tests. R06 involved extra guidance from a chat model, so these results leave open whether the team can find a new direction or deliver without help.

<a id="gaps"></a>

### What got lost during review

**S03 · Butler saved an extra condition but left the path out of the assignment.** Imagine asking to export photos, then adding “Also try exporting to `My Photos/`” during review. We replayed three ways of forwarding that message on the running version. Each time Butler withdrew the previous approval. Neither the developer nor the independent reviewer received the new path in the revised task. Both requests could still appear complete.

A candidate fix put the full wording in the task description for both people in all three replays. We still need to verify that they actually implement and test the added path. These simulations do not establish that a real request was missed.

<a id="rechecked"></a>

### Two fixes verified in replay

We replayed both cases in isolation using the version currently running.

**S01 · All tasks close, then a rollback brings a problem back.** We reported builds A, A, B, B, A. The lead received alerts on reports 1, 3 and 5. Repeats stayed quiet. The previous version missed the last alert.

We still need to see the lead resolve a problem after a real rollback. Conflicting reports require separate reconciliation.

**S11 · Two chat models forward the same request.** While the task was open, the team kept the original review in all 4 replays where only the source changed. Both messages led back to one receipt. In 6 cases with changed requirements, the team reviewed the work again.

Delivery of the receipt to a real user remains unverified. Changing only priority still triggered rework in 2 cases. Repeating the request after closure may also start another task.

<a id="whats-next"></a>

## Six long-term priorities

### 1. Deliver without someone chasing the work

Project leads break requests into tasks. The program assigns work and handles handoffs. Someone other than the author reviews the result. In an offline replay, queued work resumed on its own when agents became available again.

**Next test** · Follow a real request through delivery. Record who supplied a missing solution, chased progress or took over a step. When the last task closes, check that the team picks up any remaining gap and stops once the goal is met, even with quota to spare.

### 2. Make progress easy to read

The panel shows running jobs, remaining quota and decisions waiting for you. Reserving a slot and then releasing it before dispatch no longer resets the overview’s idle clock. Some failed sends can still make a long wait look like recent progress.

**Next test** · Follow one task through a failed send, queueing, execution and delivery. Compare the panel with the records at each step. Can you tell what’s blocking the task, how long it’s been waiting and who acts next?

### 3. Schedule around real machine load

Measured load now determines how much new work a machine can take, up to its configured limit. A machine can have capacity while a particular test device is busy.

**Next test** · Queue two tasks that need the same device and a third that can run without it. Check that only one task holds the device at a time, the third can proceed and the next waiting task starts when the device is free.

### 4. Give new models a fair trial

Butler discovers candidate models and can put them on trial. Code from a new model has passed independent review and been merged. We still lack a continuous record linking discovery, research, trial, promotion and selection for another job.

**Next test** · Follow one model version. Show how external successes and failures informed its first trial, then trace how the model, provider channel, reasoning effort and independent review on that run influenced the next assignment. Leave unreported effort unknown.

### 5. Find skills worth adopting

The team can investigate a skill when a need arises and pin a version for comparison. Upstream updates leave the active version in place. An installation record establishes only that the skill was available.

**Next test** · Compare real tasks under matched conditions with and without the skill. Have an independent reviewer check which version was used, what was missed and how much rework followed before recommending wider use.

### 6. Improve existing skills and prompts

The team has replayed past misses with different instructions. Some versions caught more issues in a small sample. A consistent improvement on everyday work remains unproven.

**Next test** · Remove stale or repeated instructions and run a blind comparison on fresh tasks. Check review outcomes, rework and measured usage together to see whether the team can save quota without sacrificing quality.

<a id="a-lead-agent-for-the-whole-team"></a>

## Where this leads

The team should keep working when machines, models or task platforms change. Use models that fit the work, save the strongest ones for hard problems and leave decisions requiring personal authorization with the owner.

[Architecture](./ARCHITECTURE.md) · [Updates](./UPDATES.md)
