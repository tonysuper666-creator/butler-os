# Butler OS

**Describe a problem once.** Butler OS coordinates AI agents across models and machines. The goal is for the team to plan, build, independently review, ship and verify the fix, even after you close every chat window.

[How it works](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en) · [How it differs](#compare) · [Acceptance progress](#status) · [Interface demo](https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit) · [简体中文](./README.zh-CN.md)

**Run report · 29 Dec** · [Of 38 tasks at hour 12, 21 had run IDs, 16 had verified starts and 8 had closed](./docs/UPDATES.md#starts) · [Compare hours 4, 8 and 12](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#timing)

**Simulations** · [All tasks closed, problem unresolved. Should the team stop?](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#goal) · [Who takes over after three interruptions?](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#lost)

<a id="loop"></a>

## The loop

<picture>
  <source media="(max-width: 900px)" srcset="./docs/images/loop-mobile-en.svg">
  <img src="./docs/images/loop-en.svg" alt="Capture, plan, dispatch, build, review, release, verify, then continue or stop. An unmet goal returns to planning.">
</picture>

| What counts as done | If it fails |
|:---|:---|
| **[Capture](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-capture)**<br>Your words are in the ledger and you have a reply | A broken sync raises an alarm, and missed words are collected by another route |
| **[Plan](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-plan)**<br>The task states its result, evidence, files, prerequisites and difficulty | Another lead takes over. You do not repeat yourself |
| **[Dispatch](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-dispatch)**<br>The seat confirms it started. A reservation does not count | The reason for waiting is recorded with what would end it |
| **[Build](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-build)**<br>It hands back the result, commit, evidence and anything unfinished | First a higher ability bar, then another approach, then a stop |
| **[Review](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-review)**<br>Another seat checks every requirement on that commit. Anything not run is marked untested | It goes back with the failing item and steps to reproduce |
| **[Release](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-release)**<br>The package fetched from the users' update channel is the one that was tested | It rolls back. One blocked platform does not hold up the others |
| **[Verify](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-verify)**<br>There is evidence that the original problem is gone | Back to planning for another task |
| **[Continue or stop](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#step-continue)**<br>Once every criterion has evidence, work stops, even with quota left | A gap in the goal wakes the lead to open the next task |

Merged, packaged, published, available to users and actually fixed are five different facts. Each needs its own evidence.

## The rules behind it

| Rule | In short |
|:---|:---|
| [Goals above tasks](./docs/LOGIC.md#goals) | Closing every task does not mean the goal is met. A goal can always answer: what we want, what is true, the evidence, the gap, the next step, the owner, why it is not moving and what needs you |
| [Roles](./docs/LOGIC.md#roles) | The program handles time, quota, conflicts and proof. Models handle understanding, trade-offs and approach. A role is defined by ability, not by a particular model or window |
| [Your words](./docs/LOGIC.md#words) | Casual conversation doesn’t trigger work. A new task should quote your request as its first acceptance criterion |
| [Dispatch](./docs/LOGIC.md#dispatch) | Ability decides who qualifies, then spare quota, then cost ÷ chance of success. The same facts give the same decision |
| [Waiting](./docs/LOGIC.md#waits) | There are only six reasons. A wait nobody can explain is treated as a fault |
| [Quota](./docs/LOGIC.md#quota) | Use is spread over the time to each reset, and the strongest models are kept for hard work. If nothing is worth doing, leftover quota is fine |
| [Choosing models](./docs/LOGIC.md#models) | Public results decide who qualifies. Our own reviewed results decide the order |
| [Independent review](./docs/LOGIC.md#review) | There is no switch to turn it off, and authors cannot review themselves. Keys, payments and deleting user data need two non-authors, each running it |
| [Failure and recovery](./docs/LOGIC.md#recovery) | Two failed attempts prompt a new plan. Interruptions don’t count against the agent. A qualified agent takes over when available |
| [Machines](./docs/LOGIC.md#machines) | Measured load decides how much runs. When you use a machine, the team gives way |
| [Release](./docs/LOGIC.md#release) | Updates are tested the way users receive them. A new package is tested again, and the way back is ready first |
| [When it asks you](./docs/LOGIC.md#ask) | Four cases only: new spending, no way back, you in person, or a change of direction |
| [Finding opportunities](./docs/LOGIC.md#initiative) | Inside a goal it fixes and ships. Beyond it, it only investigates and asks you first |
| [Rules and memory](./docs/LOGIC.md#memory) | Each rule has one authoritative text. An AI suggestion never turns into your decision |
| [Self-improvement](./docs/LOGIC.md#improve) | If a problem returns, the structure changes. Internal upkeep has to compete with product work |
| [Limits](./docs/LOGIC.md#limits) and [portability](./docs/LOGIC.md#portable) | It does not evade limits or skip review. In the end it should not depend on one model, one computer or one task platform |

[The full logic](./docs/LOGIC.md) explains each rule and its current status. The public code computes all 40 dispatch decisions across [nine fictional scenarios](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#clean).

<a id="compare"></a>

## How it differs from similar projects

We read the code and documentation of Paperclip, Gas Town, Agent Orchestrator and Symphony at fixed commits. This was static reading; nothing was installed or run. Brackets give the current state of Butler OS.

| Question | The four projects | Butler OS |
|:---|:---|:---|
| **What counts as done** | Mostly a merge, or whatever the workflow defines | Fetched from the users' update channel and matched to what was tested, then the original problem confirmed gone (partial) |
| **After every task closes** | A completion notice, more polling, or an optional watchdog or standing-objective mode that looks for more work | The goal carries its own criteria, apart from its tasks. A gap opens the next one. Full evidence stops the work (partial) |
| **Who gets the work** | A person or lead model assigns it, or it queues by priority and age | Ability decides who qualifies, then spare quota, then cost ÷ chance of success. The same facts give the same decision (running) |
| **How quota is used** | All read quota or rate-limit data. Most wait, stop or change account near or at the limit | Spread evenly across providers. Those ahead give way, those behind go first (running) |
| **Independent review** | It can be configured, and can be off | Required for every task that goes through dispatch, with no switch to turn it off. Authors are excluded and a verdict covers one commit (running) |
| **Repeated failure** | Some cap retries and escalate. Others keep retrying or return the work to the same agent | Two failures bring a new plan. The same problem rejected three times stops the task, whatever the approach (running) |

They are more mature in other ways. You can install them today, they support more agents, and their desktop, mobile, permission and merge-queue features are more complete. [Sources for each point, and their strengths](./docs/COMPARISON.md)

<a id="status"></a>

## Acceptance progress

Independent review of 27 items on 29 December 2026 at 02:24 Beijing time. **15 passed, 1 failed, 11 lack evidence**. 6 of the 15 passed only in isolation or in replays. [All 27 results](./docs/ROADMAP.md#acceptance) · [What got lost during review](./docs/ROADMAP.md#gaps) · [Two fixes verified in replay](./docs/ROADMAP.md#rechecked)

Two chat models forward the same request. How many times does the team do the work? In a replay, one developer and one reviewer handled it once. Both messages led back to the same receipt.

Now change the second message. During review you add “Also try exporting to `My Photos/`.” In a simulation, Butler recorded the request but left the path out when it sent the task back.

The three most important proofs are still missing:

1. You say one sentence and it reaches a usable result with no chat model stepping in.
2. The team recovers by itself from lost dispatches, expired logins, failed checks and full machines.
3. Every chat window stays closed for a whole night, and real results are there in the morning.

"Running" means used every day. "Partial" means in daily use with known gaps.

The share of engineering tasks independently approved, merged and closed within four hours rose from 53.8% to 56.8%. The count fell from **84 to 42**. [Compare the two days](./docs/UPDATES.md#two-days)

We followed [40 decisions still unconfirmed after four hours](./docs/UPDATES.md#follow-up) across two products. They led to 38 new tasks and two updates. **16 of the 38 had a recorded start within four hours of registration.** Six of those closed in that window. Delivery to users still needs verification. [See starts by registration hour](./docs/UPDATES.md#starts)

## Interface demo

Daybook is a fictional photo app. Two photos share a filename and you decide what happens. Choose **Keep both** and confirm: your decision leaves the queue, but the team still owes a Windows test. Replies are preset. Reload to start again.

<a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit">
  <picture>
    <source media="(max-width: 640px)" srcset="./docs/images/decision-en.png">
    <img src="./docs/images/daybook-en.png" width="100%" alt="Open the Butler OS demo to choose how to handle two photos with the same filename.">
  </picture>
</a>

<details>
<summary>The operating panel, in Chinese, with fictional data</summary>

![Overview with decisions, recent outcomes and machine availability](./docs/images/panel-overview-zh.png)
![Conversation alongside work in progress](./docs/images/panel-current-work-zh.png)
![Quota used against time elapsed for each subscription](./docs/images/panel-quota-zh.png)

</details>

## Reference implementation

The public dispatcher is a snapshot from 24 December 2026. The latest acceptance review was on 29 December. The full service runs privately. This repository has no installer.

The dispatch program only works out the next step. The same facts give the same decision, or the same reason to wait. It uses no network, clock or model account to decide.

[Data model](./core/model.py) · [Dispatch logic](./core/decide.py) · [119 tests](./core/tests/test_decide.py) · [Scene generator and check](./tools/build_logic_scenes.py) · [CI results](https://github.com/tonysuper666-creator/butler-os/actions/workflows/ci.yml)

```sh
python3 -B -m unittest discover -s core/tests
python3 -B tools/build_logic_scenes.py --check
```

## Documents

[Full logic](./docs/LOGIC.md) · [Comparison](./docs/COMPARISON.md) · [Architecture](./docs/ARCHITECTURE.md) · [Design decisions](./docs/DESIGN-DECISIONS.md) · [Roadmap](./docs/ROADMAP.md) · [Updates](./docs/UPDATES.md)

[Report an error](https://github.com/tonysuper666-creator/butler-os/issues) using sample data. Please keep private logs out of public reports.

[All rights reserved](./LICENSE) · Public reference archive.
