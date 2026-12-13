<h1 align="center">Butler</h1>

<p align="center">Coordinate AI coding agents across machines and track each build from assignment to review.</p>

<p align="center">
  <strong><a href="https://tonysuper666-creator.github.io/butler-os/?lang=en">Try the demo ↗</a></strong> &nbsp; · &nbsp; <a href="./docs/FIVE-CHANGES.md">Backend updates</a> &nbsp; · &nbsp; <a href="./docs/ARCHITECTURE.md">Architecture</a> &nbsp; · &nbsp; <a href="./docs/DESIGN-DECISIONS.md">Design decisions</a> &nbsp; · &nbsp; <a href="./README.zh-CN.md">简体中文</a>
</p>

![Butler showing Aurora’s recovery tests and a Windows decision in the Daybook demo](./docs/images/butler-hero-en.png)

*Daybook is a fictional product shown for illustration. Any resemblance to actual products is coincidental.*

**Backend highlights**　[Offline development](#what-happens-if-the-test-machine-goes-offline) · [Replay a handoff](#trace-a-handoff-in-the-public-code) · [Usage per accepted change](./docs/FIVE-CHANGES.md#04-resource-allocation)

## Two photos, one filename

In the demo, four agents are preparing Daybook 2.0, a photo library for four platforms. Two cameras have saved different photos as `IMG_001.jpg`. Vale asks whether Windows should keep both by default or ask every time. You choose **Keep both**. Has the Windows build passed?

The team now knows the rule. It still has to import the two photos and check that neither original changed.

1. Open the [demo](https://tonysuper666-creator.github.io/butler-os/?lang=en). Under **Current work → Needs your decision**, find Vale’s question about duplicate filenames on Windows. Expand **Evidence** to see DAY-27. Click **Review decision**, choose **Keep both**, then click **Confirm · Keep both**.
2. In the same tab, open **Projects → Windows**. Windows still needs evidence. The release stays at **5 of 9 checks**.
3. Read Aurora’s report in **Chat**. Renaming and reimporting 120 photos added zero copies. That covers the reverse case, where the **same photo has different names**.

The demo uses sample data and scripted replies. It runs in your browser without calling models or assigning work to machines. Reload to start over.

![Daybook 2.0 with separate checks for iOS, Android, macOS and Windows](./docs/images/butler-project-en.png)

## What’s holding up 2.0?

The [project view](https://tonysuper666-creator.github.io/butler-os/?lang=en#warroom) shows why each platform is at a different point.

| Platform | What the team knows |
| --- | --- |
| iOS | Live Photos still play after the library reopens. |
| Android | Offline import passed. The battery saver log ends when the screen locks. |
| macOS | Three recovery trials resumed at photo 61. The last trial interrupts a write. |
| Windows | The team still needs to test the rule with two different originals. |

For **DAY-28**, Iris will compare the groups of duplicates found by each app. Two libraries can both contain 120 photos and still disagree about which ones to keep. This shared check counts once toward the release.

**What would clear Windows?** Import the pair, open both saved files and compare each with its original. Repeat the import. Both originals should still be there, with no extra copies. A reviewer can then mark this check as passed for that Windows build. Android, macOS and the shared comparison still need evidence.

## Following a build from a phone

On the mobile website you can read a test result, check another platform and open the report.

<img src="./docs/images/butler-mobile-en.png" width="100%" alt="Chat, project checks and files on the mobile web">

## What happens if the test machine goes offline?

Imagine the export screen cuts off a filename on a phone. A developer can fix the layout while the phone is unavailable, provided the task allows offline work. The reviewer still needs the phone to check the fix. If the team replaces the build, the earlier test result stays with the file the reviewer actually opened.

![Daybook example. Build 42 passed a phone test. Build 43 has a different package and needs a fresh test.](./docs/images/build-handoff-en.svg)

[Read the handoff notes](./docs/FIVE-CHANGES.md) to see what the next agent inherits and why an eight-hour report counts assignments, completed runs and accepted work separately.

## Trace a handoff in the public code

Suppose a machine drops offline just after an agent posts a result. Before assigning the work again, I want to know whether that result belongs to the latest attempt. These are the three places I’d start in the public code.

- [Assignment records](./fleet/core_store.py) track who holds a task. The [scheduler tests](./fleet/tests/test_core.py) check that restarting the scheduler can’t give the same task two active assignments.
- [Matching a reply to a run](./fleet/beads.py) happens in `bound_receipts`. It checks the task, the message that started the run, the agent and the time of the reply. An earlier run’s success can’t fill a gap in a later report.
- [Choosing a reviewer](./fleet/dispatch_shadow.py) starts with `qa_author_vendors`. This public snapshot checks which providers contributed to the change before choosing another provider to verify it.

**Try the handoff locally.** Authorized maintainers can run the [checkpoint tests](./fleet/tests/test_beads.py) from the repository root with Python 3.12. They use an in-memory database and need no model access.

```sh
python -B -m unittest discover -s fleet/tests -p test_beads.py
```

Look for `OK`. The handoff test first refuses a second agent while the original assignment is active. Once it expires, the new agent recovers the saved revision and next step. The other test checks that standing decisions retain their priority as routine notes age.

See [Design decisions](./docs/DESIGN-DECISIONS.md) for follow-ups and changes of direction, and [Five backend changes](./docs/FIVE-CHANGES.md) for how to compare reasoning settings using actual review outcomes, time and usage.

## What’s in this repository

This is a public reference implementation. It includes the [web interface](./public/), [Node.js server](./server.mjs), [session relay](./sync/relay_common.py) and [scheduling code](./fleet/dispatch_shadow.py). The [interactive demo](./site/showcase/) uses the newer interface. Its [preflight check](./scripts/check-showcase.mjs) limits the Pages build to five static files. The design notes also cover parts of my private installation that aren’t included here. The repository doesn’t include the live conversations, machine access or running services behind that installation.

### Local preview for authorized maintainers

With written permission and a local checkout, run the following from the repository root with Node.js 22. The [local preview](./preview_mock.mjs) uses built-in modules and its own sample data, so it differs from the Daybook demo.

```sh
PREVIEW_LANG=en node preview_mock.mjs
```

In PowerShell, set `$env:PREVIEW_LANG = "en"` before running `node preview_mock.mjs`. Open [the local panel](http://127.0.0.1:18090/?lang=en). For verification, see the [check script](./tools/pre_pr_check.py) and [CI workflow](./.github/workflows/ci.yml).

[Report a demo or documentation issue](https://github.com/tonysuper666-creator/butler-os/issues) with the language, page and steps to reproduce it. Please use sample data and omit private logs and credentials.

**All rights reserved.** You may read the code on GitHub and independently implement your own ideas. Copying, redistribution, derivative works, commercial use and internal company use require prior written permission. See the [license](./LICENSE).
