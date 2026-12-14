# Butler product roadmap

[Back to Butler](../README.md)　[简体中文](./ROADMAP.zh-CN.md)

We want one person to be able to lead an AI development team spread across several machines. Three questions guide the work. How often do you have to repeat yourself? How much of an interrupted task do you have to recover by hand? How much time and capacity does it take to deliver a build that passes review?

The sections below distinguish existing capabilities from work under evaluation and longer-term design ideas. All examples are fictional. Any resemblance to actual products is coincidental.

## Available today

You can work with agents in separate conversations, follow progress by platform and trace a result back to its task. Butler schedules work around machine capabilities and quotas. Its maintenance routines track changes to clients, skills and models. The [engineering notes](./FIVE-CHANGES.md) describe what we have verified.

## In progress

### A lead agent for the whole team

**The Butler lead conversation is in development; you can try it in the interactive demo.** The goal is one place to bring every new request. You hand over scattered ideas, the lead agent assigns each one to the right team and follows it through to a result. Each piece of work keeps its own conversation, and you can always skip the lead agent and talk to the team directly.

![Butler takes your scattered ideas and assigns them to focused work threads with handoff records. Health probes feed it verified facts about hosts, jobs, builds and quotas. You can also skip Butler and chat with any thread directly.](./images/supervisor-en.png)

The lead agent is a fixed role with a replaceable model. When the main model runs out of quota, a backup model takes over the role, and the role keeps its memory, decisions and open tasks. Background services continue to collect routine status and progress, so the more expensive model only spends effort on understanding, judgement and coordination.

| Part | What it does | Status |
|---|---|---|
| Watch | Reads the state of the whole team on a schedule and flags stalls, contradictions and promises that were never kept | Live, read-only |
| Health probes | Give the lead agent facts about machines, background jobs, builds and quota, with evidence anyone can re-check for every finding | Built, awaiting independent review |
| Conversation | Takes your ideas, assigns the work, records each handoff and reports back once there is a result | In development (preview in demo) |

#### Why health probes come first

A review of one night on watch found that a watch service reading only task cards had missed ten real problems. A machine's concurrency limit was bypassed, a background monitor kept crashing and a model family was missing from the quota allocation. None of these showed up on a card. They were only visible in machine state, logs and configuration.

Health probes are deterministic, read-only checks that do not call a model. Every finding must include the command and output needed to check it again, and a finding without evidence never reaches the report. Each root cause is reported once.

- **Verified**　In a replay of that night, the probes caught all ten problems with no false alarms and no duplicate reports. Reading cards alone, without the probes, caught none. A full round of 77 local checks takes about 0.2 seconds.
- **Still to verify**　Run for 24 hours and measure how many live alerts are correct. Every future miss gets a new probe and joins the replay set.

#### How the conversation will work

Imagine planning the next release of Daybook, the fictional photo library in the demo. Over a few minutes, you send three messages.

> Let people turn their travel photos into a printed photo book.
>
> Compare image compression formats. For now, just send me a report.
>
> One of yesterday’s scheduled backups is missing. Find out why.

The lead agent routes the photo book feature to the product team, keeps the compression question as a research task and asks a maintenance agent to investigate the missing backup. All three proceed in parallel. A follow-up saying “Start with landscape photo books only” changes the scope of the first task alone.

The main conversation shows only the decisions that need you, finished results and blockers. Work that was handed over leaves a single line such as “↗ Handed to the product team”, which opens the working conversation so you can question the agent responsible.

#### What will count as success

Acceptance uses real past events, replayed with their outcomes hidden. The lead agent must:

1. Split three to five unrelated requests sent in one message, give each to the right team, record every handoff and follow each one through to a result.
2. Notice when you changed a decision in another conversation and act on the new decision.
3. Catch a report that says “done” when the change was never merged or shipped.
4. Check the facts itself when two teams disagree, instead of picking a side.
5. Hold off when you say “let’s discuss first, don’t start yet”.
6. Report on its own when the main project has stalled longer than agreed.
7. After a model change, state the existing decisions and progress without dropping or repeating any work.

## Under evaluation

### Keeping a release moving across machines

When a machine goes offline, independent work should continue elsewhere. The next agent needs the last code revision, a record of completed steps and a list of requests whose outcomes are uncertain. Both machines should agree on the state of the task when the original machine returns.

We plan to follow a release across a day boundary, from the first build through independent review. We will check for repeated requests, results credited to the wrong package and any steps that require a person to intervene.

### Learning from accepted work

We want to compare models and reasoning settings on similar tasks, measuring the full time from assignment to acceptance. That includes rework and any usage we can attribute to the task. Missing usage stays unknown so it cannot make a model appear cheaper.

This requires comparable deliveries from real work. A basic connectivity check tells us whether a new model responds. Public benchmarks and actual review outcomes help us judge where it fits.

[Read the design decisions](./DESIGN-DECISIONS.md)　[Explore the architecture](./ARCHITECTURE.md)
