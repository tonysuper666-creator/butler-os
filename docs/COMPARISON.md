# Compared with similar projects

[简体中文](./COMPARISON.zh-CN.md)　[Home](../README.md)

There are already mature open-source projects for running many coding agents together. Butler OS works on a different stretch of the road: **from one sentence you say to the problem being gone in your hands, with nobody watching in between.**

On 28 December 2026 we read the code and documentation of four projects at fixed commits. This was static reading. We did not install or run them. "Not found" means that several keyword searches turned up nothing, which does not prove absence. Closed products are left out because their internal logic cannot be checked.

## Six differences

| Question | The four projects | Butler OS |
|:---|:---|:---|
| **What counts as done** | Mostly a merge, or whatever the workflow defines. We found no general step that matches the package fetched from the users' channel against the one tested | The package is fetched from the channel users update from and matched to the one tested. Then the original problem is confirmed gone (partial) |
| **After every task closes** | A completion notice, more polling, or an optional watchdog or standing-objective mode that looks for more work | The goal carries its own acceptance criteria and exists apart from its tasks. A gap opens the next task. Once every criterion has evidence, work stops, even with quota left (partial) |
| **Who gets the work** | A person or a lead model assigns it, or it queues by priority and age | Ability decides who qualifies, then spare quota, then cost ÷ chance of success. The same facts give the same decision, and the public snapshot can recompute it (running) |
| **Quota** | All read quota or rate-limit data. Most wait, stop or change account near or at the limit | Spread use evenly across providers over the time left to each reset: those ahead give way, those behind go first (running) |
| **Review** | Independent review can be configured, and can be off | Every task that goes through the dispatch program is reviewed, and there is no switch to turn that off. The program excludes the author and binds the verdict to a commit (running) |
| **Repeated failure** | Some cap retries and escalate to a person or lead model. Others keep retrying or return the work to the same agent | First the ability bar goes up. After a second failure, coding stops and planning starts again. The same problem rejected three times stops the task, whatever the approach (running) |

"Partial" means in daily use with known gaps. Butler OS cannot yet show one delivery completed with no lead model stepping in, and the [items it fails](./ROADMAP.md#acceptance) are public too.

## Sources for each project

### Paperclip

- Done: for tasks linked to a PR, [the server verifies the merge before accepting Done](https://github.com/paperclipai/paperclip/blob/338b20132403/doc/architecture/native-status-arbitration.md#L161-L164).
- After work stops: a [watchdog](https://github.com/paperclipai/paperclip/blob/338b20132403/doc/TASK-WATCHDOG.md#L21-L23) judges whether to restart it. It is enabled per task.
- Assignment: [people or managing agents delegate](https://github.com/paperclipai/paperclip/blob/338b20132403/README.md#L131), and code sets the [queue order](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/heartbeat/queued-run-dispatch-order.ts#L24).
- Quota: it [reads usage windows from each provider](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/quota-windows.ts), account pools can rotate or [skip by usage](https://github.com/paperclipai/paperclip/blob/338b20132403/packages/shared/src/ai-connection-router.ts#L25), and budgets can be [hard stops](https://github.com/paperclipai/paperclip/blob/338b20132403/README.md#L312).
- Review: [an optional stage](https://github.com/paperclipai/paperclip/blob/338b20132403/docs/guides/execution-policy.md#L12) that [excludes the original executor](https://github.com/paperclipai/paperclip/blob/338b20132403/docs/guides/execution-policy.md#L150).
- Failure: [bounded retries](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/heartbeat/retries.ts#L163-L165), and review loops [go to a person after three rounds](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/issue-execution-policy.ts#L69).

### Gas Town

- Done: [merge, clean up and close](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/formula/formulas/mol-refinery-patrol.formula.toml#L311), with an optional [recurring test of the main branch](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/daemon/main_branch_test_runner.go#L139). It ships a release procedure for a companion tool that [checks published versions and updates the local install](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/formula/formulas/beads-release.formula.toml#L236-L305).
- After work stops: when a group of tasks closes, it [lands and notifies you](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/concepts/convoy.md#L61).
- Assignment: [a lead model splits and assigns](https://github.com/gastownhall/gastown/blob/c781c1204077/README.md#L768), with an [optional capacity scheduler](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/design/scheduler.md#L86). A [design document](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/design/model-aware-molecules.md#L92) describes routing by cost and benchmark, but we did not find the code file it names at this commit. Today, [cost tiers set the model for each role](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/config/cost_tier.go#L10-L30).
- Quota: it [detects rate limits and reset times](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/quota/scan.go) from sessions and can [rotate accounts](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/quota/rotate.go).
- Review: merging requires [the PR commit to match what was handed in](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/refinery/engineer.go#L809). The review requirement is [off by default](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/config/types.go#L1468-L1473).
- Failure: [up to three re-dispatches](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/deacon/redispatch.go#L23) before escalation, with [configurable promotion to a stronger model](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/deacon/redispatch.go#L65-L78).

Its README points new users to a successor, Gas City, which we did not examine.

### Agent Orchestrator

- Done: [at least one PR merged and none open](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/lifecycle/reactions.go#L510-L512).
- After work stops: in the optional V2 mode the lead model holds a [standing objective and looks for the next work after each piece](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/pkg/orchestratorv2/objective.go#L30). It can also [check progress daily](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/pkg/orchestratorv2/templates.go#L10). By design this objective is never finished.
- Assignment: [a lead model plans and starts workers](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L42), or they start from [optional tracker intake](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/observe/trackerintake/observer.go).
- Quota: it [keeps reset times](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/domain/usage_limit.go) and can [move to the account with the most room](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/service/agentaccounts/service.go#L1947-L1949).
- Review: a separate reviewer agent, [bound to a commit](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/domain/review.go#L87-L88), which can be [switched per session](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/autoreview/coordinator.go#L460).
- Failure: failed checks, comments and conflicts [return to the same worker](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L54).

### Symphony

- Done: [defined by the workflow](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L43), which may end at human review.
- After work stops: it polls the tracker. We found no goal above tickets.
- Assignment: code sorts by [priority, age and identifier](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L771-L775).
- Quota: it [records rate-limit data](https://github.com/openai/symphony/blob/be10a1b79df7/elixir/lib/symphony_elixir/orchestrator.ex#L181). We found no dispatch logic based on it.
- Review: in the sample workflow, [a person approves](https://github.com/openai/symphony/blob/be10a1b79df7/elixir/WORKFLOW.md#L249).
- Failure: [retries with exponential backoff](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L797-L800). We found no limit on the number.

OpenHands also deserves a mention. Its `/goal` has a judge [score completion and list what is missing](https://github.com/OpenHands/OpenHands/blob/9e2b45125477/src/types/agent-server/core/events/conversation-state-event.ts#L66-L75), which is close to how Butler OS judges goals, within a single conversation. Its execution and scheduling code lives in two other repositories that we did not check, so it is not in the table.

## Where they are more mature

- **Agent Orchestrator** supports [45 agents](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L68), has desktop and mobile apps, and handles the PR loop thoroughly.
- **Paperclip** has the most complete organisation model, permissions, budgets and approvals, and supports several companies.
- **Gas Town** has a merge queue, keeps task state in git, and can measure [processor and memory pressure](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/daemon/pressure.go#L50) (off by default).
- **Symphony** has a complete, language-neutral specification and a small, predictable program that can also [spread work over several hosts](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L2261).

You can install and use these four today. Butler OS publishes a design and its dispatch program, not an installable product. If you want to manage a group of coding agents right now, look at them first.

If we have misread something, please [open an issue](https://github.com/tonysuper666-creator/butler-os/issues) with a source.
