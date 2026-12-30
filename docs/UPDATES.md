# Updates

[简体中文](UPDATES.zh-CN.md)　[Back to the overview](../README.md)

Updates from the private Butler service distinguish operating records, isolated replays and estimates awaiting measurement.

<a id="dec-30"></a>

## 30 December 2026

<a id="starts"></a>

### What happened to the 38 delayed tasks after 24 hours?

**15 closed, 18 were still open and 5 were withdrawn.** We verified start times for 10 of the closed tasks. Confirming delivery still requires a check of the running version or a delivery receipt.

We traced [40 decisions that went unconfirmed for four hours](#follow-up) to 38 new tasks. Two decisions added work to existing tasks. Each clock starts at confirmed registration and keeps running through updates. A run ID confirms acceptance. A verified start also needs a matching timestamp.

| Start by hour 4 | Age | Run ID | Verified start | Closed | Open | Withdrawn |
|:---|---:|---:|---:|---:|---:|---:|
| [All 38](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#timing) | 4 h | 16 | 16 | 6 | 29 | 3 |
|  | 8 h | 16 | 16 | 7 | 27 | 4 |
|  | 12 h | 21 | 18 | 8 | 26 | 4 |
|  | 16 h | 21 | 18 | 11 | 22 | 5 |
|  | 20 h | 22 | 18 | 12 | 21 | 5 |
|  | 24 h | 26 | 18 | 15 | 18 | 5 |

**Late records changed the 12-hour count.** Our first tally at 18:16 UTC on 29 December showed 21 tasks with run IDs and 16 verified starts. We had already seen IDs for the other five by 17:01. By 04:14 UTC on 30 December, two of those five had matching start times within their first 12 hours. That brings the count to 18 verified starts, including all eight tasks that closed by hour 12.

**The original groups stay fixed.** Of the 16 tasks with verified starts by hour 4, 8 closed. Among the other 22, we could later verify 2 starts and 7 closures. Select a group name to see its chart.

**How many closed tasks had help from a lead?** Of the 15 that closed, 10 cited material from a lead session when created or updated. Seven of those included a proposed code branch. Across all 38 tasks, at least 19 cited lead input and 15 of those included a branch. Citations alone cannot tell us which code the team used. Intervention records for the other tasks are incomplete, so this sample cannot establish autonomous delivery.

**Why check again after a merge?** We found merge records for 21 tasks within their first day. Three passed review before the merge and failed a later check on the same commit. None of the three closed on the first day.

<details>
<summary>Compare both groups at four-hour intervals</summary>

| Start by hour 4 | Age | Run ID | Verified start | Closed | Open | Withdrawn |
|:---|---:|---:|---:|---:|---:|---:|
| [Recorded 16](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en&group=verified#timing) | 4 h | 16 | 16 | 6 | 9 | 1 |
|  | 8 h | 16 | 16 | 7 | 8 | 1 |
|  | 12 h | 16 | 16 | 7 | 8 | 1 |
|  | 16 h | 16 | 16 | 8 | 6 | 2 |
|  | 20 h | 16 | 16 | 8 | 6 | 2 |
|  | 24 h | 16 | 16 | 8 | 6 | 2 |
| [Missing 22](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en&group=unknown#timing) | 4 h | 0 | 0 | 0 | 20 | 2 |
|  | 8 h | 0 | 0 | 0 | 19 | 3 |
|  | 12 h | 5 | 2 | 1 | 18 | 3 |
|  | 16 h | 5 | 2 | 3 | 16 | 3 |
|  | 20 h | 6 | 2 | 4 | 15 | 3 |
|  | 24 h | 10 | 2 | 7 | 12 | 3 |

</details>

All 12 tasks registered before 05:00 UTC on 29 December had verified starts within four hours. Of the 26 registered from 05:00 onward, only four did. These records do not explain the gap.

![Tasks with recorded starts out of all tasks registered in each UTC hour. 01:00 3/3, 02:00 3/3, 03:00 5/5, 04:00 1/1, 05:00 3/17, 06:00 1/9](./images/task-starts.svg)

All times are UTC. We first counted the results for hours 4, 8 and 12 at 10:15, 14:15 and 18:16 on 29 December. The tables use records available at 06:15 on 30 December. The groups still reflect the original four-hour tally.

[简体中文](./UPDATES.zh-CN.md#starts) · [View charts](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en#timing) · [Acceptance progress](../README.md#status)

<a id="dec-29"></a>

## 29 December 2026

<a id="two-days"></a>

### Half as many tasks passed independent review, merged and closed in four hours

**New engineering tasks fell from 156 to 74.** Starting the clock when a ticket exists leaves out work that stalled before it got one.

| Engineering tasks | Day 1 | Day 2 |
|:---|---:|---:|
| Confirmed new tasks | 156 | 74 |
| Of those, merged into the main branch | 96 | 45 |
| Of those, approved before merge by a non-author on the same revision | 95 | 45 |
| Of those, also closed | **84** | **42** |
| Share of the new engineering tasks above | 53.8% | 56.8% |

We followed each new backend, dashboard and machine management task for four hours from confirmed creation. One merge on day 1 lacked a verifiable review record. Among tasks that met all three conditions, 46 of 84 on day 1 and 20 of 42 on day 2 directly cited material from a chat model. Others may also have involved help. Verifying delivery still requires checking the running version or the user's update channel.

#### What happened before a ticket existed?

We widened the scope to all work across two products and followed each lead's decision for four hours. This table counts decisions. Several can add work to the same task.

| Decisions to open or extend a task | Day 1 | Day 2 |
|:---|---:|---:|
| Total | 315 | 220 |
| Opened a new task | 273 | 145 |
| Added to an existing task | 41 | 35 |
| Withdrawn | 1 | 0 |
| No confirmed outcome within four hours | **0** | **40** |

Of those 40 decisions, 35 had a recorded platform rate limit. The volume and mix of work changed across the two days. These figures alone cannot tell us whether the team got faster or how much of the decline came from rate limits.

We grouped decisions by when the lead made them. The two 24-hour windows began at 21:31 UTC on 26 and 27 December 2026. Both tables use records through 01:31 UTC on 29 December.

<a id="follow-up"></a>

#### What happened to the 40 unconfirmed decisions?

**All 40 eventually had a matching task. The median time from decision to confirmation was about 12 hours and 42 minutes.** We traced each decision by its original ID. The team opened 38 tasks and added the other two requests to two of those tasks. The last confirmation arrived at 06:15 UTC on 29 December. The table above keeps the original four-hour results.

At 06:33 UTC that day, 24 of the 38 tasks still awaited their first assignment. The other 14 had run IDs. Five had closed, one was withdrawn and eight were in development, review or merge. A run ID can refer to queued work. To verify delivery, we still need to check the running version or the update channel for each product.

[Follow the 38 tasks from registration to closure](#starts)

### Recheck at 02:24 Beijing time

A rollback alerted the lead again. When two chat models forwarded an identical request while the task was open, the team kept the original review. We verified both fixes in isolation on the running version. [Replay results and limits](./ROADMAP.md#rechecked)

A path added during review can still disappear from the assignment. A candidate fix preserves the wording. We have yet to verify that the team acts on it. [All 27 results](./ROADMAP.md#acceptance)

<a id="dec-28"></a>

## 28 December 2026

### Acceptance update at 23:42 Beijing time

We changed the result for preserving requests from “Passed in isolation or replay only” to “Failed”. The earlier checks covered the initial request. A new replay showed that a path added during review could reach the ledger but miss both the developer and reviewer. The tally at that point was **13 passed, 3 failed, 11 lack evidence**. 4 of the 13 passed only in isolation or in replays. [See what still fails](./ROADMAP.md#gaps)

### The full logic, in public

- New: the [full logic](./LOGIC.md), twenty sections that say who owns each step, what counts as done, what happens when it fails and where it stands today.
- New: an [interactive page](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=en). The public dispatch program computed the decisions in its nine scenes, and CI checks them again whenever the code changes.
- New: a [comparison with similar projects](./COMPARISON.md). Each statement links to a source at a fixed commit, and it says where those projects are more mature.
- The [roadmap](./ROADMAP.md#acceptance) lists the result of all 27 acceptance items.
- The home page and demo use a more restrained palette, and the decorative header image is gone.

### One decision you can follow

In the [interactive demo](https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit), two different pictures have the same filename. Choose how Daybook should handle them, then follow the decision into the project. Your answer resolves the question. The Windows test remains open. The demo uses fictional data throughout.

### How far did the work get?

We took all 156 engineering tasks created across the backend, dashboard and machine management from 26 December at 21:31 to 27 December at 21:31 UTC. Each task got the same four hours of observation from its own creation time. This window lets us compare tasks of the same age.

- **96** had a matching change on the main branch.
- Of those, **95** had a passing review from someone other than the author on the exact revision. For one older record we could not verify that match.
- Of those 95, **84** also closed in the same window. **46 of the 84** directly referenced material from a main chat, including test cases, advice and work already started. Missing references do not establish that a task ran unaided.

These counts describe one group of tasks. They cannot tell us how many updates reached users. To answer that question we need to follow each change to the service or release channel that actually uses it.

### What changed behind the scenes

- Machine load now affects how much work the scheduler sends. Sharing one machine or test device can still make an otherwise eligible agent wait.
- Butler can collect results from several jobs in parallel, then record them in order. A reservation alone does not prove a job started.
- A new model has contributed code that passed independent review and reached the main branch. We still need to trace a model all the way from discovery to a repeat assignment without manual help.

The [public scheduler](../core/) remains the 24 December snapshot. The [previous overview and diagrams](https://github.com/tonysuper666-creator/butler-os/blob/eae26919a690711e6e2d42374d32eaa05b1bfc82/README.md) document that version. See the [roadmap](./ROADMAP.md) for the next tests.

## 24 December 2026, evening

### Documentation rewritten for the new design

- The overview, [Architecture](ARCHITECTURE.md), [Design decisions](DESIGN-DECISIONS.md) and [Roadmap](ROADMAP.md) were rewritten to describe how things work now. [Five changes to Butler's backend](FIVE-CHANGES.md) is kept as history.

### How quota is spent

Code sets the pace; project leads judge what is worth doing.

- **Live**　Each quota pool is paced on its own reset time and burn rate. A pool running ahead is priced higher; the share of a lagging pool that would expire costs zero and goes first within its layer, except for expensive models. Registered posts still rank ahead of cost for now; a change that drops that layer is queued.
- **Queued**　Waking a project lead when a lagging pool has no suitable work, separate records for building and reviewing, leads marking how hard a task is, and no longer ranking registered roles above price.
- **Queued**　A weekly view of the useful work each subscription delivered.

### Seat table revised on actual delivery

- Taking the first review after each delivered build from 22 to 24 December, Sonnet 5.6 passed 11 of 20 and Opus 5.6 25 of 42, close to each other and ahead of two other low-cost models, so the seat table made it a main developer. The samples are still small, and it will keep being adjusted on delivery.

## 24 December 2026

This section covers 14 to 24 December. Each item is marked **Live**, **In progress**, **Queued** or **Planned**.

### The dispatch core was rewritten from scratch

- **Live**　The new core has replaced the old one, which was switched off on 23 December. The old core's main file ran to more than 20,000 lines. The new one has 11 modules and about 3,500 lines in total. A test caps it at 3,536 lines, with no file over 500, and a change that breaks either limit cannot be merged.
- **Live**　There are only six reasons for not dispatching a task. A pure function decides the next step: no network, no file reads, no clock, so the same facts always give the same answer. [Architecture](ARCHITECTURE.md#the-new-dispatch-core) shows how a task moves.
- **In progress**　Modules left over from the old core, and other old backend code, are being removed piece by piece.

The rewrite followed a measurement of the old core. In 24 hours it dispatched 178 jobs, only 17 of them product work. It had 189 distinct reasons for not dispatching. The median time from activity on a task to an agent starting it was 27 minutes, of which picking up the job took 11 seconds.

### One project lead per product

- **Live**　Each product line, and the backend, has its own project lead. The lead turns the owner's words into a clearly written task, works out the next step while the goal is unmet and changes approach when something keeps failing. It is woken when facts change, such as a new message from the owner, work that finished or stalled, a new release or a new problem report. It does not patrol on a timer.
- **Live**　Roles are filled by capability, with no stored list of backups. Every assignment is ranked afresh from current scores, quota and free slots. If no qualified model has quota left, the work goes to the strongest one that does, and the downgrade is recorded. Authors still cannot review their own work, and release signing only passes between three designated signers.
- **In progress**　These roles have only just been connected and are being tuned on real work. The target: the owner says one sentence and, with no lead agent stepping in by hand, the task is written up, built, reviewed and delivered.

### Every word from the owner is recorded, and chat is not an order

- **Live**　What the owner says in designated conversations goes into the ledger verbatim, long messages included.
- **Live**　Talking to one agent counts as talking to that agent. A project lead picks it up only if the message clearly asks the team to act, or nobody has replied within an hour. Before this, a remark in chat could turn straight into a task, and on one occasion even “don't start yet” failed to stop it.

### Releases are relayed platform by platform

- **Live**　Each platform has a recipe: build, test the whole package, a second review when the risk is high, release notes and their review, signing, upload and a check of the release channel. A passed step hands over to the next, and an interrupted release resumes where it stopped.
- **Live**　Signers are tried in a fixed order, and the first one able to sign takes the release.
- **Not yet measured**　The second and third signers have not yet taken over a real release under the new core.

### Machine register and slots

- **Live**　Every machine is registered with what it can do and how many jobs it takes at once. Dispatch pauses for a machine that is offline, leaves jobs unstarted or cannot open its work drive.
- **Live**　Slot numbers have been tuned from real running, but they are still set by hand.
- **Planned**　Slots will rise and fall with measured processor, memory and disk load, with the hand-set number as the ceiling.

### Spending quota evenly

- **Live**　Subscriptions from several model providers are used at an even pace toward their reset times. Among qualified agents, dispatch ranks registered posts first and, within each layer, picks the lowest total cost per accepted result, uses subscription quota that would otherwise expire first and warns when 10% remains. The quota page now leads with whether there is enough, one line per provider.

### New models: discovery, trial, regular duty

- **Live**　A daily check records new model names from the command-line tools and from vendors' model pages.
- **In progress**　For a new model that has joined the pool and has a working channel, the system creates a trial seat by itself, at most one a day. The code is written but has not yet run in the new core.
- **In progress**　The path from trial results to regular duty is not yet complete. We plan to weigh what others have actually built with a model alongside its public benchmark scores.
- **In progress**　The daily search for new skills has stopped; a research seat looks things up when needed. Installed tools and skills are still inventoried every day. Connecting discovery, side-by-side trials and adoption to the new core is not finished.

### Panel redesign

- **Live**　The overview and quota pages have been redesigned. The “waiting on you” loop is closed: a question appears, you answer, the answer is recorded in your words and the team carries on. The panel deploys with one command and rolls back if it comes up unhealthy.
- **In progress**　Search and landing behaviour, smoother conversations, the files and settings pages, usage statistics and the iOS app.

### Long-term goal

- **Planned**　Moving to other machines and models should be a configuration change. Weaker models alone should be able to finish the work, with stronger ones saved for the hard parts. Eventually Butler should no longer depend on the issue tracker it uses today. This work has not started; the [roadmap](https://github.com/tonysuper666-creator/butler-os/blob/eae26919a690711e6e2d42374d32eaa05b1bfc82/docs/ROADMAP.md#whats-next) lists the steps.

## 14 December 2026

### Work begins on the lead agent

The lead agent gives you one place to bring every request, then assigns the work and follows it through. It is being built in three parts.

| Part | Status |
|---|---|
| Watch: reads the state of the whole team on a schedule | Live, read-only |
| Health probes: facts about machines, background jobs, builds and quota | Built, awaiting independent review |
| Conversation: takes ideas, assigns work, follows through to results | In design |

Probes come first because a review of one night on watch showed that reading task cards alone misses problems that never appear on a card. In a replay of that night, the probes caught all ten real problems without a false alarm. Reading cards alone caught none. The [14 December roadmap](https://github.com/tonysuper666-creator/butler-os/blob/492a9f6edd8fc03b3e104ccd1d037c69b1b1e771/docs/ROADMAP.md#a-lead-agent-for-the-whole-team) describes the parts, the replay method and the acceptance criteria.

### Build capacity up by half

Every change the team submits must pass a set of Linux checks. During the previous night's 11-hour peak, 2,271 check jobs waited a median of 38 minutes in the queue, and the longest wait was almost four hours. We added a pool of single-use build machines on a second host. It shares the queue with the existing pool.

- Each job runs in a fresh container that is deleted when the job ends.
- Containers can reach the public internet but not the internal network or their host.
- The build machines hold no long-lived credentials. Each job comes with a registration that works only once.

- **Verified**　The pre-launch self-test passed. The first live jobs all succeeded and ran as fast as on the existing pool or slightly faster: unit tests took 3.9 minutes against a median of 4.9 minutes there.
- **Not yet measured**　Replaying the previous night's jobs suggests the median peak wait could fall to about a minute, with the new pool taking about a third of the jobs. The model behind this estimate is optimistic. Records from the next peak will settle it, and this section will be updated.

### Scheduling fixes

- **Quota allocation covers a new model family**　The allocation table had left out a recently added model family, so dispatch held back its members at the quota check. It is now included, and the restriction lifts by itself once quota data recovers. Live.
- **Sign-in expiry alerts work again**　A loop variable in the health check overwrote the check result, so every round failed and sign-in expiry alerts were neither raised nor cleared. The fix is live with a regression test that reproduces the original error when the fix is removed.
- **End-of-task acceptance respects machine limits**　Dispatch for end-of-task acceptance did not check a machine's concurrency limit, so work could still go to a machine that had stopped taking jobs. A fix has been submitted for review.
