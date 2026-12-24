<h1 align="center">Butler</h1>

<p align="center"><strong>Your AI coding team in one browser tab</strong></p>

<p align="center">
  <strong><a href="https://tonysuper666-creator.github.io/butler-os/?lang=en">Try the demo ↗</a></strong>　<a href="#how-the-team-works">How it works</a>　<a href="./README.zh-CN.md">简体中文</a>
</p>

Open Butler and you land in a conversation with **Butler**, the lead agent for the workspace. Send scattered ideas, scope changes or issues to investigate; Butler splits the work, assigns each item to the right lead, leaves a handoff record and follows it through to a result. The role stays fixed even when the underlying model changes, so decisions, memory and open tasks stay with the seat.

Each piece of work keeps its own **lead and working conversation**, and you can skip Butler at any time to talk to any lead directly. Butler is a self-hosted browser workspace that brings coding agents from different providers together with the computers and test devices they use: independent builds and tests run in parallel, dependent tasks follow order, and background checks keep machines, skills and quotas in line.

![Butler opens on the pinned Butler lead conversation alongside separate agent sessions, an inline test report and Current work.](./docs/images/butler-hero-en.png)

*The demo uses sample data. This repository contains selected parts of the implementation. Daybook is a fictional photo library. Any resemblance to actual products is coincidental.*

## How the team works

### From the lead conversation to focused work threads

Send several unrelated requests to Butler and each one moves into its own conversation, while the main thread keeps handoff records, summaries and decisions waiting on you. You can open one lead's conversation to discuss a desktop design while another agent investigates a crash on a phone. Shared summaries carry settled decisions across threads. When a decision needs your input, Current work shows the options and the reasoning behind them; for a difficult design choice, you can ask several models for independent proposals and have them review the options anonymously.

A Mac can build the iOS app while a Windows PC tests the installer. While a test phone is offline, a developer can fix a layout issue in the simulator. The device check stays open until a reviewer can test the fix on the phone.

### See what stands between a build and a release

The Projects view puts the release goal alongside the checks for iOS, Android, macOS and Windows. Open a check to see the tasks and test records behind it. A requirement that spans platforms counts once toward the release.

Take Daybook 2.0. People should be able to import photos on a phone and then on a computer without losing an original or creating duplicates. A successful first import leaves several questions open. What survives a locked screen? What if a drive disconnects mid-write? What if two cameras use the same filename?

![The Daybook 2.0 roadmap with separate progress and outstanding checks for each platform.](./docs/images/butler-project-en.png)

### Inspect the work from anywhere

When one agent submits a change, another can check it independently. Butler connects each result to the agent, the code revision and the run that produced it. If work moves to another machine, you can still tell which version the reviewer tested and what remains open.

Read a report in the conversation, or open Outcomes to find a design, an installer or the underlying data. If you get a message on your phone that the import test passed, open the attached report to see which platforms and sample files the team tested.

<img src="./docs/images/butler-mobile-en.png" width="100%" alt="Conversations, release checks and project files in the Butler mobile website.">

## How Butler keeps the workspace running

Keeping a development environment healthy takes work, especially when the machines run different tools. Butler schedules routine maintenance alongside project tasks and keeps a record of what changed.

- **Development environments.** Each machine is registered with what it can do and how many jobs it takes at once, and dispatch pauses when it drops offline or misbehaves. Butler checks machine availability, disk space and client versions. It waits for active jobs to finish before updating an approved client. Agents on other machines can keep working.
- **Skills and tools.** Butler looks for new tools, tracks upstream changes and inventories installed skills. Candidates go through side-by-side trials and review on real tasks. A new revision stays separate from the version the team already relies on. Connecting this path to the new dispatch core is still in progress.
- **Models and quotas.** Butler looks for newly released models every day and can create a trial seat for one it can call; the path from trial to regular duty is still being completed. The scheduler uses public benchmarks and its own records to pick the qualified agent with the lowest total cost. Subscriptions from several providers are paced to their reset times, and work moves to the next provider when one runs out. The Overview shows usage and machine status.

## Make a decision in the demo

Two cameras have each saved a different photo as `IMG_001.jpg`. Daybook can already recognize the same photo after someone renames it. Vale, the desktop developer, has a different question.

> When two different photos have the same name, should Windows keep both by default or ask every time?

Open [the interactive demo](https://tonysuper666-creator.github.io/butler-os/?lang=en) and find the question in **Current work**. Select **Review decision**, choose **Keep both** and confirm. Your choice appears in Vale’s conversation. Now open **Projects** in the same tab. The release is still at **5 of 9 checks**.

The [sample verification report in Outcomes](https://tonysuper666-creator.github.io/butler-os/?lang=en#outcomes) explains why. All four apps preserved all 120 originals on the first import. The team still needs to try the filename collision on Windows, open both photos and import them again. Your answer defines what the test should prove. The release count changes when the team has that result.

<details>
<summary><strong>See the checks for all four platforms</strong></summary>

| Platform | Daybook 2.0 progress |
| --- | --- |
| iOS | Live Photos still play after the album reopens. This check passed. |
| Android | Offline import passed. The battery saver log ends when the screen locks, leaving background import unverified. |
| macOS | Three recovery trials resumed at photo 61. One trial remains, disconnecting the drive during a write. |
| Windows | Both originals must survive the filename collision. Importing them again should add no copies. |

Iris will also compare the groups of duplicates across platforms. Two libraries can each contain 120 photos and still disagree about which photos to keep. This comparison counts once toward the release.

[Open the demo project](https://tonysuper666-creator.github.io/butler-os/?lang=en#project-daybook)

</details>

The demo uses sample data and scripted replies. It runs in your browser without signing in, calling a model or assigning work to real devices. Reload to start over.

## Roadmap and engineering notes

The [product roadmap](./docs/ROADMAP.md) explains where Butler is headed and how we plan to judge the results. The [design notes](./docs/DESIGN-DECISIONS.md) explain the trade-offs behind the product. [Architecture](./docs/ARCHITECTURE.md) shows how the web interface, session relays and scheduler fit together.

**Latest: a dispatch core rewritten from scratch has replaced the old one, each product has its own project lead, and the panel has new overview and quota pages.** See the [updates](./docs/UPDATES.md).

Our [latest engineering report](./docs/FIVE-CHANGES.md) covers handoffs, release tracking, recovery, model quotas and memory. It distinguishes observations from live work, results from isolated tests and questions that still need field testing.

<details>
<summary><strong>Why does a replacement build need a fresh review?</strong></summary>

Suppose a long filename gets cut off on Daybook’s export screen. Build 42 fixes the layout and a reviewer confirms it on a phone. Then the team produces build 43. The earlier report still tells you what happened on build 42. To clear build 43, the reviewer needs to check the new package and record a separate result.

![Build 42 passed a phone test. Build 43 has a different package and needs its own test.](./docs/images/build-handoff-en.svg)

</details>

## About this repository

This public reference archive includes the [web interface](./public/), [Node.js server](./server.mjs), [session relay](./sync/relay_common.py) and [scheduler](./fleet/dispatch_shadow.py). The [interactive demo](./site/showcase/) uses a newer interface with its own sample data. The archive omits the full private deployment, live conversations and access to machines.

<details>
<summary><strong>Explore the scheduler and local examples</strong></summary>

### Trace a handoff in the public code

If a machine drops offline just after an agent posts a result, the next agent needs to know which run that result belongs to. Three parts of the public code handle this handoff.

- [Assignment records](./fleet/core_store.py) track who holds a task. The [scheduler tests](./fleet/tests/test_core.py) check that restarting the scheduler can’t give the same task two active assignments.
- [Matching a reply to a run](./fleet/beads.py) happens in `bound_receipts`. It checks the task, the message that started the run, the agent and the time of the reply. An earlier run’s success can’t fill a gap in a later report.
- [Choosing a reviewer](./fleet/dispatch_shadow.py) starts with `qa_author_vendors`. This public snapshot checks which providers contributed to the change before choosing another provider to verify it.

**Try the handoff locally.** Authorized maintainers can run the [checkpoint tests](./fleet/tests/test_beads.py) from the repository root with Python 3.12. They use an in-memory database and need no model access.

```sh
python -B -m unittest discover -s fleet/tests -p test_beads.py
```

Look for `OK`. The handoff test first refuses a second agent while the original assignment is active. Once it expires, the new agent recovers the saved revision and next step. The other test checks that standing decisions retain their priority as routine notes age.

### Local preview for authorized maintainers

With written permission and a local checkout, run the following from the repository root with Node.js 22. The [local preview](./preview_mock.mjs) uses built-in modules and its own sample data, so it differs from the Daybook demo.

```sh
PREVIEW_LANG=en node preview_mock.mjs
```

In PowerShell, set `$env:PREVIEW_LANG = "en"` before running `node preview_mock.mjs`. Open [the local panel](http://127.0.0.1:18090/?lang=en). For verification, see the [check script](./tools/pre_pr_check.py) and [CI workflow](./.github/workflows/ci.yml).

</details>

[Report a demo or documentation issue](https://github.com/tonysuper666-creator/butler-os/issues) with the language, page and steps to reproduce it. Please use sample data and omit private logs and credentials.

**All rights reserved.** You may read the code on GitHub and independently implement your own ideas. Copying, redistribution, derivative works, commercial use and internal company use require prior written permission. See the [license](./LICENSE).
