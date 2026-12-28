# Butler OS roadmap

[简体中文](./ROADMAP.zh-CN.md)　[Back to the overview](../README.md)

**Updated 28 December** · The new core handles dispatch. The biggest test is whether the team can take a real request all the way to something the user can use after every direct chat window closes. **That end-to-end test is still open.**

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
