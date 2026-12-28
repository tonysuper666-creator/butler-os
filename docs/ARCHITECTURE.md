# Butler architecture

[简体中文](./ARCHITECTURE.zh-CN.md)　[Back to the overview](../README.md)　[Full logic](./LOGIC.md)

**24 December 2026 · Public reference.** The [data model](../core/model.py), [dispatcher](../core/decide.py) and [tests](../core/tests/test_decide.py) show how Butler chooses a next step from a snapshot. You can replay that choice locally.

**28 December 2026 · Running system.** Butler also collects results, reconciles interrupted work and tracks releases. Those services are outside this snapshot. The account below distinguishes a dispatch decision from evidence that the work actually reached someone.

## Who is in the loop

The owner sets the goal. Butler records requests and replies. A project lead decides what to pursue, what to defer and when to seek a decision. Research or product work can inform that choice.

The dispatcher assigns eligible agents to build and review. Reviewers must be independent of the authors. Restricted release steps need explicit permission. A direct chat can supply context or a decision. The aim is for routine work to continue after that chat closes. Some exceptions still need human intervention.

<a id="the-new-dispatch-core"></a>

## Layout of the core

| Public file | Question it answers |
|---|---|
| [`model.py`](../core/model.py) | What do we know about the work, previous attempts, available agents and review requirements? |
| [`decide.py`](../core/decide.py) | What should one task do next (`next_step`)? Which choices fit together this round (`plan_round`)? |
| [`test_decide.py`](../core/tests/test_decide.py) | What changes if an author offers to review, the commit changes or the machine fills up? |

The running system supplies the inputs. It reads pull requests and checks, determines review requirements, checks eligibility and capacity, and records attempts. It can read several in-flight results concurrently while applying them in order.

## The ledger is the only source of truth

The local SQLite ledger holds Butler’s record of goals, work, attempts and events. External actions still need confirmation from the system that performed them.

- **Dispatch.** Reserve the work before sending. If the acknowledgement is lost, use the original request key to check for an existing run. A reservation alone cannot prove that work started.
- **Review.** Record the reviewer, scope and commit. A pass for commit A cannot approve commit B, even on the same pull request.
- **Recovery.** After a restart, compare the recorded intent with the run, merge or release evidence. A missing response leaves the outcome uncertain. A local transaction cannot make a remote operation atomic.

## How a task moves

| Stage | Evidence for the next decision |
|---|---|
| Ready | Prerequisites, expected file overlap, eligible agents, quota and shared machine capacity |
| Build | A structured result and, for code changes, a pull request and commit |
| Review | Independent verdicts for the required checks on that commit. A rejection can send the work back for changes. |
| Merge | Required verdicts and checks, the current head and confirmation of the merge |
| Release, when required | The selected build, its tests and confirmation from the intended distribution channel |
| Close | The outcome of this task. The goal may still need follow-up evidence. |

Work can wait or be withdrawn along the way. The [design decisions](./DESIGN-DECISIONS.md) explain the six hold categories and why a lost connection is handled separately from unsuccessful work.

## Project lead cards

A lead card requests planning. Each round captures the messages, evidence and work state available for that decision. The lead can open work, revise acceptance criteria, change an approach, stop work where permitted or ask the owner. The program checks the proposed actions and records their outcomes.

Timing matters. If a correction arrives after dispatch, the original assignment still contains the earlier instructions. To establish that the correction was applied, follow it to a subsequent decision and the review that covered it. Seeing it in a lead’s inbox proves only that it was presented.

## Release relay

Each platform follows its own sequence of packaging, testing, approval where required, distribution and channel checks. An unavailable approver can hold that step while independent work continues. A replacement build needs evidence that applies to that build.

A merge establishes what entered the codebase. A build identifies a candidate. A channel check can establish that users can obtain it. Notification and actual use require separate evidence.

## Compared with the 14 December version

The earlier design relied more on conversations, comments and run history to coordinate work. The new design separates collecting evidence, choosing a step and carrying it out. That makes the choice reproducible when its inputs are available, even if the external service is offline.

See [Five changes to Butler’s backend](./FIVE-CHANGES.md) for the earlier design.
