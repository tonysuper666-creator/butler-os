# 和同类项目比

[English](./COMPARISON.md)　[返回首页](../README.zh-CN.md)

让多个 AI 一起写代码，已经有很成熟的开源项目。Butler OS 关注的是另一个问题：**从你说一句话，到问题在你手里真正消失，中间不需要有人盯着。**

2026 年 12 月 28 日，我们读了四个项目在固定提交上的代码和文档。只做静态阅读，没有安装运行。写「没有找到」的地方，表示按多组关键词检索后没有发现，不等于它一定没有。闭源产品无法核对内部逻辑，没有列入。

## 六个不同之处

| 问题 | 四个项目的做法 | Butler OS |
|:---|:---|:---|
| **怎样算完成** | 以合并为主要终点，或由工作流自行定义。没有找到把用户渠道取回的包与验过的包逐一核对的通用步骤 | 从用户更新的渠道取回安装包，核对就是验过的那一个，再确认原来的问题消失（部分） |
| **任务全部关闭以后** | 通知完成、继续轮询，或由可选的看门狗、常设目标模式接着找下一件 | 目标带着验收标准，独立于任务存在。有缺口就开下一件，标准都有证据就停，额度有剩余也停（部分） |
| **派给谁** | 由人或带队的模型指派，或按优先级和时间排队 | 先看能力是否合格，再看哪家额度富余，然后比较「成本 ÷ 做成的机会」。同样的事实得到同样的决定，公开的快照可以重算（在跑） |
| **额度** | 都读取额度或限流信息，多数在接近或达到上限时等待、停止或换账号 | 在多家供应商之间，按距离重置的时间匀速使用：超前的让出，落后的先用（在跑） |
| **验收** | 独立验收可以配置，也可以关闭 | 经过派单程序的任务都要验收，没有关闭的开关。作者被程序排除，结论绑定提交（在跑） |
| **反复失败** | 有的限次重试后交给人或带队的模型，有的持续重试或退回原来的 agent | 第一次提高能力要求，第二次停止写代码、重新规划。同一问题被退回三次就停，换做法也照样计数（在跑） |

「部分」表示每天在用、仍有缺口。Butler OS 目前还没有一件成果能证明全程没有主控代办，[没通过的项目](./ROADMAP.zh-CN.md#acceptance)也列在外面。

## 逐项出处

### Paperclip

- 完成：关联了 PR 的任务，[服务端核实已合并才算完成](https://github.com/paperclipai/paperclip/blob/338b20132403/doc/architecture/native-status-arbitration.md#L161-L164)。
- 任务停下以后：[看门狗](https://github.com/paperclipai/paperclip/blob/338b20132403/doc/TASK-WATCHDOG.md#L21-L23)会判断该不该重启，需要逐个任务开启。
- 指派：[人或上级 agent 分配](https://github.com/paperclipai/paperclip/blob/338b20132403/README.md#L131)，程序负责[排队顺序](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/heartbeat/queued-run-dispatch-order.ts#L24)。
- 额度：[读取各供应商的用量窗口](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/quota-windows.ts)，账号池可以轮换或[按用量跳过](https://github.com/paperclipai/paperclip/blob/338b20132403/packages/shared/src/ai-connection-router.ts#L25)，预算可以[到限停止](https://github.com/paperclipai/paperclip/blob/338b20132403/README.md#L312)。
- 验收：[可选阶段](https://github.com/paperclipai/paperclip/blob/338b20132403/docs/guides/execution-policy.md#L12)，会[排除执行者本人](https://github.com/paperclipai/paperclip/blob/338b20132403/docs/guides/execution-policy.md#L150)。
- 失败：[有限次重试](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/heartbeat/retries.ts#L163-L165)，验收来回[三轮后转给人](https://github.com/paperclipai/paperclip/blob/338b20132403/server/src/services/issue-execution-policy.ts#L69)。

### Gas Town

- 完成：[合并后清理并关闭任务](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/formula/formulas/mol-refinery-patrol.formula.toml#L311)，还可以[定期测试主干](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/daemon/main_branch_test_runner.go#L139)。它自带一份配套工具的发版流程，会[核对各渠道的版本号并更新本机](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/formula/formulas/beads-release.formula.toml#L236-L305)。
- 任务停下以后：一组任务全部关闭就[完成并通知](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/concepts/convoy.md#L61)。
- 指派：[由带队的模型拆分和分配](https://github.com/gastownhall/gastown/blob/c781c1204077/README.md#L768)，也有[可选的容量调度](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/design/scheduler.md#L86)。[设计文档](https://github.com/gastownhall/gastown/blob/c781c1204077/docs/design/model-aware-molecules.md#L92)写了按成本和跑分选模型的路由，但我们在这个提交里没有找到文档所指的代码文件。现有的做法是[按成本档给各角色配模型](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/config/cost_tier.go#L10-L30)。
- 额度：从会话里[识别限流和重置时间](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/quota/scan.go)，可以[轮换账号](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/quota/rotate.go)。
- 验收：合并要求 [PR 的提交与交付时一致](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/refinery/engineer.go#L809)。评审要求[默认关闭](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/config/types.go#L1468-L1473)。
- 失败：[最多重派三次](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/deacon/redispatch.go#L23)再上报，可以[配置换更强的模型](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/deacon/redispatch.go#L65-L78)。

它的 README 建议新用户改用后继项目 Gas City，我们没有核对后者。

### Agent Orchestrator

- 完成：[至少一个 PR 已合并，且没有未关闭的 PR](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/lifecycle/reactions.go#L510-L512)。
- 任务停下以后：在可选的 V2 模式下，带队的模型持有[常设目标，每做完一件就找下一件](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/pkg/orchestratorv2/objective.go#L30)，还可以[每天检查进展](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/pkg/orchestratorv2/templates.go#L10)。这个目标按设计不会结束。
- 指派：[带队的模型拆分并启动](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L42)，也可以[从任务系统自动领取](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/observe/trackerintake/observer.go)。
- 额度：[记录重置时间](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/domain/usage_limit.go)，可以[换到余量最多的账号](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/service/agentaccounts/service.go#L1947-L1949)。
- 验收：独立的评审 agent，[结论绑定提交](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/domain/review.go#L87-L88)，可以[按会话开关](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/backend/internal/autoreview/coordinator.go#L460)。
- 失败：检查失败、评审意见和冲突[退回原来的 agent](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L54)。

### Symphony

- 完成：[由工作流定义](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L43)，可以停在等待人工评审。
- 任务停下以后：按任务系统轮询，没有找到高于任务的目标。
- 指派：程序按[优先级、创建时间和编号](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L771-L775)排序。
- 额度：[记录限流信息](https://github.com/openai/symphony/blob/be10a1b79df7/elixir/lib/symphony_elixir/orchestrator.ex#L181)，没有找到据此调整派单的逻辑。
- 验收：示例流程[由人批准](https://github.com/openai/symphony/blob/be10a1b79df7/elixir/WORKFLOW.md#L249)。
- 失败：[指数退避重试](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L797-L800)，没有找到次数上限。

另外，OpenHands 的 `/goal` 会让一个评判者[给完成程度打分，并列出还缺什么](https://github.com/OpenHands/OpenHands/blob/9e2b45125477/src/types/agent-server/core/events/conversation-state-event.ts#L66-L75)。这和 Butler OS 的目标判断思路接近，作用范围是单个对话。它的执行和调度代码在另外两个仓库里，我们没有核对，所以没有放进上表。

## 它们更成熟的地方

- **Agent Orchestrator**：支持 [45 种 agent](https://github.com/OrchestratorInc/agent-orchestrator/blob/044ea5fb600d/README.md#L68)，有桌面和手机应用，处理 PR 往返很完整。
- **Paperclip**：组织架构、权限、预算和审批最完整，支持多家公司。
- **Gas Town**：有合并队列，任务状态随 git 保存，可以测量[处理器和内存压力](https://github.com/gastownhall/gastown/blob/c781c1204077/internal/daemon/pressure.go#L50)（默认关闭）。
- **Symphony**：有一份与语言无关的完整规格，程序小，行为容易预测，还能[把任务分到多台主机](https://github.com/openai/symphony/blob/be10a1b79df7/SPEC.md#L2261)。

这四个项目今天就能安装使用。Butler OS 公开的是设计和派单程序，不是可安装的产品。想马上管理一批编程 agent，应该先看它们。

如果我们理解有误，请[提 Issue](https://github.com/tonysuper666-creator/butler-os/issues) 并附上出处。
