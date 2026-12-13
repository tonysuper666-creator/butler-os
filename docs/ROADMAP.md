# Butler product roadmap

[Back to Butler](../README.md)　[简体中文](./ROADMAP.zh-CN.md)

We want one person to be able to lead an AI development team spread across several machines. Three questions guide the work. How often do you have to repeat yourself? How much of an interrupted task do you have to recover by hand? How much time and capacity does it take to deliver a build that passes review?

The sections below distinguish existing capabilities from work under evaluation and longer-term design ideas. All examples are fictional. Any resemblance to actual products is coincidental.

## Available today

You can work with agents in separate conversations, follow progress by platform and trace a result back to its task. Butler schedules work around machine capabilities and quotas. Its maintenance routines track changes to clients, skills and models. The [engineering notes](./FIVE-CHANGES.md) describe what we have verified.

## Under evaluation

### Keeping a release moving across machines

When a machine goes offline, independent work should continue elsewhere. The next agent needs the last code revision, a record of completed steps and a list of requests whose outcomes are uncertain. Both machines should agree on the state of the task when the original machine returns.

We plan to follow a release across a day boundary, from the first build through independent review. We will check for repeated requests, results credited to the wrong package and any steps that require a person to intervene.

### Learning from accepted work

We want to compare models and reasoning settings on similar tasks, measuring the full time from assignment to acceptance. That includes rework and any usage we can attribute to the task. Missing usage stays unknown so it cannot make a model appear cheaper.

This requires comparable deliveries from real work. A basic connectivity check tells us whether a new model responds. Public benchmarks and actual review outcomes help us judge where it fits.

## Design concept

### A lead agent for the whole team

**This is a proposal. It is not available in the demo.** The idea is to give you one place to bring new requests while keeping a separate conversation for each piece of work.

Imagine planning the next release of Daybook, the fictional photo library in the demo. Over a few minutes, you send three messages.

> Let people turn their travel photos into a printed album.
>
> Compare image compression formats. For now, just send me a report.
>
> One of yesterday’s scheduled backups is missing. Find out why.

The lead agent would route the album feature to the product team, keep the compression question as a research task and ask a maintenance agent to investigate the missing backup. All three could proceed in parallel. A follow-up saying “Start with landscape albums only” should change the scope of the first task alone.

The main conversation would surface decisions, results and blockers. Each update would link to the working conversation so you could speak directly to the agent responsible. Background services would continue to collect routine status and progress data.

**What would count as success?** You could switch the model in the lead role without explaining the three requests again. The team would retain the latest decisions, respect the boundary between research and execution, and avoid repeating completed actions. You could trace every claim in the summary back to the work behind it.

[Read the design decisions](./DESIGN-DECISIONS.md)　[Explore the architecture](./ARCHITECTURE.md)
