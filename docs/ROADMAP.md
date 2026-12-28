# Butler OS roadmap

[简体中文](./ROADMAP.zh-CN.md)　[Back to the overview](../README.md)

**Updated 28 December.** The [full logic](./LOGIC.md) describes what we want. This page lists what is still missing.

The biggest test is whether the team can turn one real request into something the user can use after every chat window has closed. **That end-to-end test is still open.**

[27 acceptance items](#acceptance) · [Why 3 failed](#gaps) · [Six long-term priorities](#whats-next) · [Where this leads](#a-lead-agent-for-the-whole-team)

<a id="acceptance"></a>

## 27 acceptance items, one by one

Independent review of 27 items on 28 December 2026 at 23:42 Beijing time. **13 passed, 3 failed, 11 lack evidence**. 4 of the 13 passed only in isolation or in replays. Those 4 still need confirmation in daily use.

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
| S01 | Every task is closed but the goal still has a gap | **Failed** |
| S02 | Many tasks are open and nobody is on them | Passed in isolation or replay only |
| S03 | Paths, punctuation and jargon reach the team intact, including additions during review | **Failed** |
| S04 | The chat model suddenly runs out of quota | No proof yet |
| S05 | A model keeps returning unusable results | Passed in isolation or replay only |
| S06 | Different agents keep finding the same problem | Passed |
| S07 | A machine disappears | Passed |
| S08 | One platform waits for approval while the others carry on | Passed |
| S09 | A new decision replaces an old rule | Passed |
| S10 | Work is built but nobody reviews or merges it | Passed in isolation or replay only |
| S11 | Two chat models pick up the same request | **Failed** |
| S12 | Work is partly done with failed items | Passed |
| S13 | Quota is left over and nothing is worth doing | Passed in isolation or replay only |
| S14 | An upgrade or restart happens mid-run | Passed |
| S15 | An improvement the team found becomes something you can use | Passed |

**Scope of the passes.** R05 and S15 show that the team can spot defects during planned product tests. R06 involved extra guidance from a chat model, so these results leave open whether the team can find a new direction or deliver without help.

<a id="gaps"></a>

### Why 3 failed

**S01 · A rollback goes unnoticed.** A product went from build A to B and back to A in a replay. Butler recognized A but failed to alert the lead when the gap returned. A proposed fix passed 15 isolated checks. Independent review and live verification are still pending.

**S03 · An extra condition gets lost during review.** All 6 goals checked earlier reached planning intact, as did 2 instructions sent together. Timing mattered. Imagine asking to export photos, then adding “Also try exporting to `My Photos/`” during review. In a simulation the ledger kept the message, yet neither the developer nor the independent reviewer received the path. Both requests could still show as complete. We have no evidence that a real user’s request was missed.

**S11 · The same request causes repeat work.** The team received the same request in 2 messages on a single task. The old version triggered rework in all 4 replays. A proposed fix kept the original review in those 4 cases and still requested review in 6 cases where requirements changed. We still need to confirm that both channels receive a receipt after a real delivery.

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
