# Butler design decisions

[简体中文](./DESIGN-DECISIONS.zh-CN.md)　[Back to the overview](../README.md)

Each answer explains why Butler works this way and not another. The mechanism itself is in [Architecture](./ARCHITECTURE.md).

## Why rewrite from scratch instead of fixing the old core?

The old dispatcher sent out 178 jobs in a day, only 17 of them product work. It had 189 reasons for not dispatching, and its core was one file of more than 20,000 lines. Each new situation got another branch, and the patches bred more problems. What needed changing was how data and responsibilities were divided, which patching could not reach. The rewrite carried over only capabilities that some role in the loop actually uses, and none of the old way of writing them.

## Why keep no list of backups?

A list starts going stale the moment it is written. One day, 10 of 17 registered squads had a first choice that had already used up its quota. Refreshing the list on a timer only makes it stale more slowly. So every assignment is ranked from current scores, quota and free slots, and whoever ranks next is the backup.

## Why only six reasons for holding a task?

If reasons can be added freely, soon nobody can say why a task has not moved. With six, each tied to a definite event that clears it, waiting work is not forgotten. Adding a seventh means removing one. Not being able to read a fact does not earn a new reason either.

## Why must decisions be pure functions?

A decision that mixes in network calls, file reads and the time of day is hard to reproduce when it goes wrong. A pure function sees only the facts passed in: the same facts always give the same answer, which can be replayed from the ledger and written as a test. If the facts have not changed, the verdict cannot flip back and forth.

## Why cap the number of lines?

The old core reached more than 20,000 lines one small addition at a time. The core now stays within 3,536 lines, with no file over 500, or the change cannot be merged. The cap has been raised a few times, each time with a stated reason. The point is not to squeeze code but to make every new requirement answer who it belongs to.

## Why are the lead agents you chat with outside the loop?

These are the models the owner opens to talk with. If they dispatched, chased and monitored work, the team would depend on a chat window staying open: close it or run out of quota and everything stops. So they discuss plans and hard problems and record what they hear in the ledger, where a project lead picks it up. Discussing something with one of them is not treated as an order to the team.

## Why don't project leads patrol on a timer?

If nothing has changed, another look reaches no new conclusion, costs quota and tempts the model to open useless work to show output. So a lead is woken for new words, finished or stalled work, a new release, a new problem report and the like. Something raised but not dealt with is raised again, at growing intervals.

## Why separate a failed attempt from a lost channel?

Rate limits, expired logins and machines going offline say nothing about the task. Counting them as failures would raise the level, change the approach or even stop the task for no reason. A lost channel just moves the job to another provider; only a real failure raises the level or changes approach.

## Why can't authors review their own work?

Checking with the same understanding that produced the work tends to miss the same things. Review goes to a different agent and covers the current commit. A downgraded assignment does not relax this. Risky changes are also run for real, with proof that they can be rolled back.

## Why does code pace quota while leads judge value, and why never invent work to use it up?

Which pool is ahead, which is behind and how long until reset is arithmetic that a program can redo every round, with nobody balancing by hand. Whether something is worth doing is judgement, which arithmetic cannot supply. Keeping them apart sends a lagging pool looking for valuable work rather than any work. Work opened to burn quota also takes up review, merging and machines, slowing down what matters. If nothing is worth doing, leftover quota is fine.

## Why choose by delivery and not by reputation?

Public benchmarks are only the starting point. As the team accumulates work of one kind, its own results take over, with rework and failures counted as cost. Sending a famous model a pile of simple jobs is waste; if a cheap one can finish them, it should. Taking the first review after each delivered build from 22 to 24 December, Sonnet 5.6 passed 11 of 20 and Opus 5.6 25 of 42, close to each other. The samples behind such figures are still small, and the picture will move as more work is delivered.

---

This replaces the design notes of the 14 December version. Changes made to that version are recorded in [Five changes to Butler's backend](./FIVE-CHANGES.md).
