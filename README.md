<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit"><img src="./docs/images/butler-os.svg" width="100%" alt="Butler OS"></a>
</p>

<p align="center"><strong>An AI development team that picks up where the chat left off.</strong></p>

<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit"><strong>Try the demo ↗</strong></a>　·　<a href="#where-it-stands">Progress</a>　·　<a href="./docs/ARCHITECTURE.md">Architecture</a>　·　<a href="./README.zh-CN.md"><strong>简体中文</strong></a>
</p>

Butler OS coordinates AI agents across models and machines. A project lead turns a goal into tasks. The scheduler finds an available agent and a machine that can actually run the job. A different agent checks the result. The work record survives the chat that started it.

**Try a decision.** Two different photos are both named `IMG_001.jpg`. [Open the Daybook demo](https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit), choose **Keep both** and confirm. The question disappears from your queue. The team still owes you a Windows test showing that both originals survived.

[![Butler OS demo. Two photos with the same name await a decision. An interrupted import is being tested alongside it.](./docs/images/daybook-en.png)](https://tonysuper666-creator.github.io/butler-os/?lang=en#cockpit)

<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#workspace">Chat</a>　·　<a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#project-daybook">Project</a>　·　<a href="https://tonysuper666-creator.github.io/butler-os/?lang=en#outcomes">Outcomes</a>
</p>

Daybook is a fictional photo app. The demo uses preset replies and local sample data. Reload to reset it. This repository shares the design and a working snapshot of the scheduler. The full service runs privately.

## Where it stands

**28 December 2026** · Dispatch, independent review and release handoffs are running. **Overnight delivery without intervention is still unproven.** The test starts with a real request. All main chat windows close, nobody nudges the team, and the result must be usable by morning.

We followed **156 engineering tasks** for four hours each. Each row narrows the same group.

| What we could verify | Tasks |
|:---|---:|
| A matching change reached the main branch | **96** |
| An independent reviewer also passed that exact revision | **95** |
| The task also closed within the window | **84** |

A closed task can still be waiting for rollout. Some also had help from a lead in chat. [How we counted](./docs/UPDATES.md#dec-28) · [What remains to prove](./docs/ROADMAP.md)

## One trip round the loop

| Who | Decision |
|:---|:---|
| You | What should happen when two photos share a name? |
| Project lead | Which behavior is still missing, and what would prove it works? |
| Scheduler | Which agent has the tools, access, quota and machine capacity to do the work? |
| Builder | Can the import keep both photos without changing the original? |
| Independent reviewer | Do the files still match the originals after the library is reopened? |
| Release team | Did the checked build reach the intended channel? Which risks still need an authorized decision? |

A new request, a test result or a gap in the goal can wake the project lead. If the goal is met, an empty queue is the correct outcome.

## Why an idle agent might wait

Four jobs are ready. Two agents on the same Mac each report room for two jobs, but the **Mac can run only two in total**. A Windows agent can take one more. Butler starts three jobs and holds the fourth. Assigning it to the other Mac agent would count the same capacity twice.

[Read the test](./core/tests/test_decide.py#L1016-L1023) · [See how a round is planned](./core/decide.py#L453)

### Spending quota

The scheduler checks eligibility first, then weighs likely success, cost and time to quota reset. When a provider runs out of quota, another eligible agent can take over. An unavailable channel says nothing about whether the builder could solve the problem. Release permissions still apply.

<details>
<summary>See the operating panel with sample data</summary>

The operating panel is in Chinese. These images use fictional data and show a different interface from the interactive demo.

![Overview with decisions, recent outcomes and machine availability](./docs/images/panel-overview-zh.png)
![Conversation alongside work in progress](./docs/images/panel-current-work-zh.png)
![Quota usage against time remaining in the subscription period](./docs/images/panel-quota-zh.png)

</details>

## Reference implementation

The **24 December snapshot** takes the facts for a round and returns the next action or a reason to wait. The same inputs yield the same decisions. No network access, clock or model account is involved in choosing an action.

[Data model](./core/model.py) · [Decision logic](./core/decide.py) · [119 tests](./core/tests/test_decide.py) · [CI results](https://github.com/tonysuper666-creator/butler-os/actions/workflows/ci.yml)

```sh
python3 -B -m unittest discover -s core/tests -k full_machine -v
python3 -B -m unittest discover -s core/tests
```

## Documents

[Architecture](./docs/ARCHITECTURE.md) · [Design decisions](./docs/DESIGN-DECISIONS.md) · [Roadmap](./docs/ROADMAP.md) · [Updates](./docs/UPDATES.md)

[Report a documentation or demo issue](https://github.com/tonysuper666-creator/butler-os/issues) using sample data. Please keep private logs out of public reports.

[All rights reserved](./LICENSE) · Public reference archive.
