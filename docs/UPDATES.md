# Updates

[简体中文](UPDATES.zh-CN.md)　[Back to the overview](../README.md)

Recent improvements to Butler's private environment, newest first. Figures come from operating records. Anything marked “not yet measured” is an estimate that still needs live data.

## 14 December 2026

### Work begins on the lead agent

The lead agent gives you one place to bring every request, then assigns the work and follows it through. It is being built in three parts.

| Part | Status |
|---|---|
| Watch: reads the state of the whole team on a schedule | Live, read-only |
| Health probes: facts about machines, background jobs, builds and quota | Built, awaiting independent review |
| Conversation: takes ideas, assigns work, follows through to results | In design |

Probes come first because a review of one night on watch showed that reading task cards alone misses problems that never appear on a card. In a replay of that night, the probes caught all ten real problems without a false alarm. Reading cards alone caught none. The [roadmap](ROADMAP.md#a-lead-agent-for-the-whole-team) describes the parts, the replay method and the acceptance criteria.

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
