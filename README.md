<h1 align="center">Butler</h1>

<p align="center"><strong>An AI development team that keeps itself running</strong></p>

<p align="center">
  <a href="#one-trip-round-the-loop">How it works</a>　<a href="#spending-quota">Quota</a>　<a href="#where-it-stands">Status</a>　<a href="./README.zh-CN.md">简体中文</a>
</p>

Butler turns models from several providers, a few development machines and test devices into one team. The owner sets the goals; the team breaks them down, builds, verifies and ships on its own. The owner can dive into any detail that looks interesting, and the team keeps moving when they would rather not.

It has three promises to keep:

- Say something, and it is picked up right away.
- Say nothing, and the team still knows what to do next.
- Close any chat window, and the team carries on.

![The new overview page: one sentence on how things stand, then what is waiting on you, what got done, quota and machines. The interface is in Chinese.](./docs/images/panel-overview-zh.png)

*The panel is currently available in Chinese only. All data in the screenshot is made up; Daybook is a fictional photo album app.*

## Why we rewrote it from scratch

On 22 December we measured a day of the old dispatcher:

- It sent out 178 jobs in 24 hours. Only 17 were product work.
- Of 134 cards that agents should have been working on, 5 had been picked up.
- It had collected 189 different reasons for “not this one yet”, and its core was a single file of more than 20,000 lines.
- The median time from activity on a card to an agent starting was 27 minutes. Picking up the job took 11 seconds of that; the program accounted for the rest.

We decided that day to start over, and the next day the new core took over all dispatching. The rewrite rests on one idea: **dispatching is only a means; what matters is how far the product still is from its goal.**

## One trip round the loop

![One trip round the loop: you say something, Butler records it, a project lead turns it into tasks, the program dispatches, one agent builds, another reviews, the program merges and ships, and the lead checks the gap to the goal. Lead agents you chat with sit outside the loop.](./docs/images/loop-en.svg)

| Role | Its one job |
|---|---|
| Butler | The owner's conversation. Records the words in the ledger and replies at once. Does no long-running work, so it can always take the next sentence. |
| Project lead | One per major goal; the backend counts as a goal too. Turns words into clearly written tasks, finds the next step while the goal is unmet, changes approach when something keeps failing and stops what is not worth doing. Sleeps until facts change. |
| Program (dispatch core) | Facts and procedure only: quota, free slots, dispatch, reconciliation, merging, packaging, resuming after interruptions. No value judgements. |
| Builders and reviewers | Among qualified agents, registered post first, then the lowest total cost. Nobody reviews their own work. |
| Release signers | Signing a release needs keys, so it goes down a fixed list of three signers. |
| Direct chats | The models the owner opens to discuss plans or crack hard problems. **They are outside the loop.** One acceptance test of the new core is that with every one of those windows closed overnight there is still a new release the next day, or a note in the ledger explaining why none was worth shipping. That test has not been passed yet. |

Two rules keep the loop from breaking:

- **A role is defined by its duty, not by a model.** There is no stored list of backups. A list starts going stale the moment it is written: one day, 10 of 17 registered squads had a first choice that had already used up its quota. Every assignment is ranked afresh from current scores, quota and free slots, and whoever ranks next is the backup.
- **Step down rather than stop.** When no qualified agent has quota left, the highest-scoring one that does takes the job and the downgrade is recorded. Once qualified agents return, that work is looked at first. Release signing is the one thing that never steps down.

A project lead is woken only when facts change. There are no timed patrols:

- the owner has said something new;
- the goal is unmet, yet the work in hand is finished or stalled;
- a task still fails after a change of approach;
- a new version has shipped, feedback has arrived or someone has filed a lead on a problem;
- the goal is met and there is spare quota, so it can look for something nobody asked for but worth doing.

Each wake-up runs one round. All state is in the ledger, so whichever model takes the lead's seat can carry on.

## Dispatch is a pure function

`core/decide.py` takes the facts and returns the next step, or the reason for not dispatching. It does not use the network, read files or look at the clock, so the same facts always give the same answer. Every decision can be replayed from the ledger and written as a test.

![There are only six reasons to hold a task: already running or touching the same code, unfinished prerequisite, no seat or quota, needs approval, stopped by the owner, repeated failure. The old scheduler had 189.](./docs/images/holds-en.svg)

These six are the only reasons. Adding a seventh means removing one. Every wait names its cause and the event that will trigger a new decision.

**Who gets the job.** First, who can do it at all: missing any required capability (platform, tool, trusted channel) rules an agent out. The score line depends on the kind of work and its matching benchmark (engineering reads Terminal-Bench, for example), and it rises a notch after a failed attempt. Among those who can, the pick is the **lowest total cost**: cost per run divided by the chance of getting it right the first time. That chance starts from public benchmarks and shifts to the team's own record as it accumulates. After 20 tasks of one kind, a good enough first-pass rate also lets an agent count as one level higher. For now there is one more layer before cost: agents registered for that post are ranked first, and cost decides within each layer; a change that drops this layer and ranks on cost alone is queued.

**A failed attempt and a lost channel are counted separately.** An agent saying it could not do the job, a hand-in that is still malformed after one retry, or 90 minutes without a new message is a failure: raise the level or change approach. A job that never started, rate limiting or an expired login is a lost channel: the level stays, another provider gets the job and the one that just dropped goes to the back.

**Four hard limits are written as tests, and a change that breaks one cannot be merged:** only six hold reasons; only one ledger; decisions are pure functions; the core stays within 3,536 lines, with no file over 500. The last one keeps it from growing back to 20,000 lines.

## How work is verified

| Risk | What changed | Who reviews |
|---|---|---|
| Low | Docs, tests or wording only | One agent |
| Normal | Everything else | One agent; anything that goes live on merge is also run for real |
| High | Database schema, sign-in and permissions, update channels, production deploys, merge gates | One agent above the hard-task line; run for real and prove it can be rolled back |
| Double | Signing keys, payments, deleting user data | Two agents |

A review ticket counts only if it is for the same commit, from someone other than the author, and passed. Cross-platform changes are reviewed in platform groups: each group needs a passing ticket on the current commit, and a new commit means reviewing all of them again.

## Spending quota

The subscriptions are flat-rate. The aim is to waste nothing while putting what has been paid for into results that matter. The split is: **code sets the pace, project leads judge what is worth doing**, with no manual balancing.

![Each quota pool is compared with an even-pace line. A pool running ahead is priced higher so work moves elsewhere; a pool running behind costs zero and goes first within its layer, and the project lead is woken if there is no suitable work.](./docs/images/quota-en.svg)

- Every quota pool is tracked on its own: how much is left, time to reset and short limits such as 5-hour windows. Recent burn rate is computed only for a few main pools so far.
- A pool running ahead would run out early at this rate, so its cost is multiplied by the projected overshoot (at most 3x) and work drifts to others.
- A pool running behind: the share that would expire at reset costs zero and goes first among agents in the same layer, more so as the reset nears. Expensive models are excluded; their leftover subscription quota is not treated as free.
- Behind, with no suitable work: wake the project lead to pick better designs, user experience, real-world verification or research from known gaps and leads. If nothing is worth doing, nothing is opened, and leftover quota is fine. No work is invented to burn it. (Queued in the backend, not live yet.)
- Finally, judge each subscription by the useful work it delivered for the team, counting rework, waiting, review and coordination. (The weekly report is queued in the backend, not live yet.)

![The quota page: how much each provider has used, where the current rate leads and when it resets. The interface is in Chinese and the data is made up.](./docs/images/panel-quota-zh.png)

## Machines, models and skills

- **Machines.** Each one is registered with what it can do and how many jobs it takes at once. A machine that is offline, cannot open its disk, or looks online but starts nothing is rested as a whole and released automatically when it recovers. Approved machines are periodically cleared of leftover processes, Apple build machines of build output, and spent throwaway simulators have just been added to the clean-up. Slot counts are hand-set for now; adjusting them from measured load is queued.
- **Models.** Butler checks every day for newly released models and records them as candidates; the path from trial to regular duty is still being wired up. Picks rest on benchmark tables and on the team's own delivery record. Take the first review after each delivered build, 22 to 24 December: Sonnet 5.6 passed 11 of 20 and Opus 5.6 25 of 42, close to each other and both ahead of two other low-cost models, so the seat table made Sonnet a main developer. The samples are small and task difficulty is not matched, so this says "comparable", nothing more. Delivery decides, not reputation.
- **Skills.** A candidate skill goes through a side-by-side trial first, and review results on real tasks decide whether to recommend it. A new upstream release never overwrites the version the team is using.

## Where it stands

As of 24 December. The new core started taking work on 22 December. In a little over two days it opened 284 tasks and merged 105, across 1,185 agent attempts. 77 agent seats picked up work in the last day.

**Running**

- The new dispatch core handles all dispatching. The old one was switched off on 23 December, and going back takes one command.
- The backend and the panel each have their own project lead, woken by facts.
- Release relay: packaging, channel checks and where to restart after an interruption all follow a step table run by the program.
- New panel: the overview says in one sentence how things stand, and the quota page shows which pools are ahead or behind.

**Queued, not started**

- Machine slots based on measured load.
- Finding work for pools that are behind; separate records for building and reviewing; leads marking how hard a task is; dropping the "registered post first" layer from the pick.

**Not started:** a general version, independent of the current task platform, that anyone can install.

## Where it is headed

A general loop that installs on many machines and works with many kinds of model, without growing into bloated commercial software. It should not be picky about its user either: it has to run with only a few weak models, and spend the good ones where they count when they are there. Installing it on someone else's computer is not required yet, but the groundwork should be laid.

## Reference implementation

- [`core/`](./core/): the decision part of the new dispatch core (`decide.py`), the data model (`model.py`) and 119 tests, using only the Python standard library.

  ```sh
  python3 -B -m unittest discover -s core/tests
  ```

- The 14 December implementation has been removed from the repository. The [online demo](https://tonysuper666-creator.github.io/butler-os/?lang=en) still shows that interface, on scripted data.

## Documents

[Architecture](./docs/ARCHITECTURE.md) · [Design decisions](./docs/DESIGN-DECISIONS.md) · [Roadmap](./docs/ROADMAP.md) · [Updates](./docs/UPDATES.md)

If something here is wrong, please open a [GitHub issue](https://github.com/tonysuper666-creator/butler-os/issues) with the page and steps to reproduce it. Use sample data and leave out private logs.

**All rights reserved.** You may read the code on GitHub and independently implement your own ideas. Copying, redistribution, derivative works, commercial use and internal company use require prior written permission. See the [license](./LICENSE).
