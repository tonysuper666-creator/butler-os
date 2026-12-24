# Butler architecture

[简体中文](./ARCHITECTURE.zh-CN.md)　[Back to the overview](../README.md)

This describes the current design. The public `core/` directory holds only the decision logic and the data model; the other modules mentioned below are not in the repository.

## Who is in the loop

The whole system is one loop:

`the owner's words → Butler picks them up → a project lead thinks them through → the program dispatches → an agent builds → another agent reviews → the program merges, packages and ships → the lead checks what still separates the product from its goal → the next task`

Each stretch has a role responsible for it. A role is defined by its duty, not by a model or a chat window, and it is filled afresh each time from current scores, quota and free slots. Whatever can be a program is a program; a role exists only where judgement is needed.

| Role | Its one job |
|---|---|
| Owner | Sets the major goals and joins in on whatever they like |
| Butler | The conversation. Records the words in the ledger, replies at once, does no long jobs |
| Project lead | One per major goal. Turns words into clear tasks, finds the next step, changes approach, drops what is not worth doing |
| Research and product follow-up | Called when a lead needs them: how others do it, how far the goal still is |
| Program | Quota, free slots, dispatch, reconciliation, merging, packaging, resuming. No value judgements |
| Build, research, docs | Do the work |
| Review | Verifies. Authors cannot review their own work |
| Release signers | Sign, publish and roll back by the runbook; three fixed signers, tried in order |
| Direct chats | Models the owner opens to discuss plans or hard problems. Outside the loop |

<a id="the-new-dispatch-core"></a>

## Layout of the core

Each file in the dispatch core does one thing:

| File | Its one job |
|---|---|
| `ledger.py` | The ledger: goals, tasks, attempts, events; a lease table claims work before it is sent |
| `decide.py` | From the facts, the next step or one of six reasons for holding |
| `seats.py` | Who qualifies, who is free and at what total cost |
| `launcher.py` | Three actions only: start, check the result, stop |
| `facts.py` | Fetches facts from GitHub and run results in batches |
| `recheck.py` | Reruns a failed check once; closes and reopens a PR whose checks never registered; says which test failed and how when sending work back |
| `verify.py` | Sets the risk from the changed files and decides who reviews and what must run |
| `loop.py` | The loop: fetch facts, decide, act, record |
| `goals.py` | Goals: what is wanted, where it stands, evidence, gaps, next step |

There are also `model.py` (plain data types) and `lead.py` (wake-ups and state for project lead cards). Tests cap the core at 3,536 lines in total and 500 per file.

`decide.py` is a pure function: no network, no file reads, no clock. Fetching facts, sending jobs and recording happen elsewhere. Any decision can therefore be replayed from the facts in the ledger and written as a test.

## The ledger is the only source of truth

The ledger is a local SQLite database, and there is just one. State is never guessed from comments, titles or phrasing. Work advances only on facts: a finished run, the head commit of a PR, a review verdict, a merge commit, a build artifact.

That lets the process restart at any point:

- **Sending a job:** claim a lease, check once more for a stop order, then send. If it is unclear whether the job went out, look it up on the task platform by its ID and resend only if it is not there.
- **Merging:** only the reviewed head commit is merged, after checking again that the PR is open, the commit is unchanged and the checks passed. Wherever it is interrupted, the next round either sees the merge and moves on or merges again.
- **Checking before acting:** claiming, merging and closing each verify ownership, PR, commit and authorisation inside the same transaction that writes the ledger. If anything differs from what the decision saw, nothing happens.
- **Facts that cannot be read:** where review still backs things up, work continues and an event is logged. Releases, spending and data deletion stop and retry instead of guessing.

## How a task moves

`to do → in progress → in review → awaiting merge → awaiting release → done`

Only work that ships to users passes through “awaiting release”.

| Stage | What happens | When it goes wrong |
|---|---|---|
| To do | Waits for an agent. A task that cannot be sent carries one of six reasons | Reconsidered when conditions change |
| In progress | An agent works and hands back a PR with a receipt in a fixed format | A malformed receipt gets one retry; the PR is checked to exist and to belong to this task |
| In review | An agent other than the author reviews the current head commit | A failure sends it back; a new commit is reviewed again |
| Awaiting merge | Checks pass and the review tickets are complete, so the program merges | A failed check is rerun once; a merge that keeps failing sends the work back |
| Awaiting release | A per-platform step table: package, test, sign, upload, check the channel | Resumes from the step where it stopped |
| Done | Recorded in the ledger | Finishing a task is not meeting a goal; goals are judged against their own acceptance criteria |

The six hold reasons, and how failed attempts differ from lost channels, are described in the [overview](../README.md#dispatch-is-a-pure-function).

## Project lead cards

Every goal has a fixed lead card in the ledger. A lead card only ever dispatches planning, never building, review, merging or release, and it does not count as product work. It draws on the same agents and slots as engineering tasks, and free slots go to release cards and leads first.

A lead is woken when facts change: the owner said something new; the work in hand finished or stalled; a task still failed after a change of approach; a version shipped, or feedback or a problem report arrived; or the goal is met and quota is spare. One wake-up runs one round. Several messages from the owner in quick succession are combined. Something raised but not handled is raised again at growing intervals.

A lead can hand back only these, which the program records directly:

- **Open a task:** what it improves, which words or evidence it rests on, why now, what good looks like, when to stop and what it will touch.
- **Revise the goal:** complete or change the acceptance criteria; earlier revisions are kept.
- **Change approach:** give a stalled task a new plan, at most twice per task.
- **Stop:** the goal is met, or more effort is not worth it.
- **Ask the owner:** only for new spending, irreversible steps, things needing the owner's identity or a major change of direction. One complete question, while other work continues.

Everything a lead is woken about has to be settled: whatever it leaves out comes back next round.

## Release relay

Each platform has a step table: package, test the whole package, a second review when the risk is high, release notes and their review, signing, upload and a channel check. A passed step hands over to the next, and the ledger records how far it has got.

- A failed step wakes the project lead to open a fix; the same release card then runs again.
- If only documentation that is not part of the package changed, the commit and build number stay and only the affected steps rerun. A change to packaged content counts as a new plan.
- There are three fixed signers, and the first one able to sign takes it. If none can, the release waits while other work continues.
- After upload the channel is still checked. A mismatch, or a package that cannot be confirmed for a long time, counts as a failed release.

## Compared with the 14 December version

The 14 December version was a Butler conversation plus several lead agents. Its code has been removed from the repository; the [online demo](https://tonysuper666-creator.github.io/butler-os/?lang=en) still shows that interface.

| | 14 December | Now |
|---|---|---|
| What drives the work | The Butler conversation and several lead agents, who often did the work themselves | Facts in the ledger wake project leads and a program dispatches; direct chats are outside the loop |
| Where state comes from | Tickets, comments and run history, with programs inferring from text | The core's own ledger |
| Reasons for holding | The old dispatcher had collected 189 | Six |
| How problems surface | Timed patrols and health probes | Changed facts wake a lead; problem reports are filed in the ledger |
| Reproducing a decision | Depended on the text and model judgement of the moment | A pure function that can be replayed and tested |
| Size | A dispatch core of more than 20,000 lines in one file | Capped at 3,536 lines |

The five changes made to that version are recorded [here](./FIVE-CHANGES.md).
