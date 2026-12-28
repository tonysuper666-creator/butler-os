# Butler design decisions

[简体中文](./DESIGN-DECISIONS.zh-CN.md)　[Back to the overview](../README.md)

The [public dispatcher](../core/decide.py) is a **24 December 2026** snapshot. These answers also describe the system running on **28 December 2026**. See [Architecture](./ARCHITECTURE.md) for where the code in this repository ends and the surrounding services begin. The [full logic](./LOGIC.md) lists every rule.

## Why rewrite from scratch instead of fixing the old core?

The earlier dispatcher collected exceptions for every step from reading a ticket to sending work. A change to one could alter the others. Separating facts, decisions and execution lets us test a scheduling rule without starting a job.

## Why keep no list of backups?

An agent may run out of quota, lose access to a device or take another assignment. The dispatcher ranks the eligible options again each round. Two available agents on a machine with one slot left can take only one new job between them.

## Why only six reasons for holding a task?

The reference model groups waits by what can change next. The accompanying detail explains the specific obstacle.

| Hold | What to check |
|---|---|
| `BUSY` | Work in flight, a file conflict or a pending check |
| `DEPENDS` | An upstream result or other prerequisite |
| `NO_SEAT` | Required capability, eligibility, capacity or quota |
| `NEEDS_OWNER` | A decision reserved for the owner |
| `OWNER_STOPPED` | An explicit stop still in effect |
| `KEEPS_FAILING` | Repeated failures that call for reconsideration |

A free slot cannot cure missing permission. The category alone rarely tells you how long a task will wait.

## Why must decisions be pure functions?

Given the same inputs, `next_step` and `plan_round` return the same decisions. Neither reads a clock, files or the network. The [tests](../core/tests/test_decide.py) vary one fact at a time. The running system still needs a fresh check before acting because capacity or permission can change after selection.

## Why cap the number of lines?

A size limit makes a growing list of special cases visible in review. The useful question is whether two places are deciding the same thing. Checking permission when choosing a worker and again just before sending serves two different moments. Both checks matter.

## Why are the lead agents you chat with outside the loop?

A direct conversation can help the owner decide what they want. Discussing an idea does not by itself authorize execution. Once a request enters the workflow, the project lead and the ledger can carry it across sessions. Ordinary work should survive a closed chat. Whether a particular handoff succeeded depends on what the receiving side actually recorded.

## Why don't project leads patrol on a timer?

A new request, a blocked task or a release result can change the next decision. Unresolved items can also return for consideration after a delay. The program checks for those conditions so a lead need not spend a full planning turn just to find that nothing changed.

## Why separate a failed attempt from a lost channel?

A rejection provides evidence about the work. A disconnected machine may leave the outcome unknown. Counting that as bad work can trigger an unnecessary rewrite. Butler checks for an existing result before retrying. Repeated channel losses can leave the task waiting for recovery.

## Why can't authors review their own work?

A second perspective can catch an assumption the author missed. Review is tied to a specific commit and scope. Changing reviewers does not make an old vote apply to a new commit. A passing automated check cannot supply a missing independent verdict.

## Why does code pace quota while leads judge value, and why never invent work to use it up?

The program can compare remaining allowance with the time until reset. The lead judges which work would advance the goal. A pool with room to spare can make an eligible assignment more attractive. Invented work would also consume review and machine time, so unused quota is an acceptable outcome.

## Why choose by delivery and not by reputation?

An inexpensive attempt can be costly if it often needs rework. The dispatcher considers expected cost and likelihood of success for the kind of work at hand. Public benchmarks can inform the initial estimate. Independent results on comparable tasks help refine it. A few successes in one role say little about performance in another.

---

For the 14 December version, see [Five changes to Butler’s backend](./FIVE-CHANGES.md).
