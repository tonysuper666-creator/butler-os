# Butler OS

**你说一句需求，AI 团队接着做。** Butler OS 协调不同模型和多台电脑。目标是让团队自己规划、开发、独立验收、发布，再确认问题真的解决。即使关掉所有聊天窗口，工作也应该继续。

[工作流程](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh) · [和同类项目比](#compare) · [验收进展](#status) · [界面演示](https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit) · [English](./README.md)

**12 月 29 日运行记录**　[38 张新单满 12 小时，21 张有运行号，16 张能核实开工，8 张已结单](./docs/UPDATES.zh-CN.md#starts) · [对照第 4、8、12 小时](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#timing)

**模拟场景**　[任务做完了，问题还在，团队该停吗？](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#goal) · [连续三次中断，谁接手、谁来验？](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#lost)

<a id="loop"></a>

## 完整流程

<p align="center">
  <picture>
    <source media="(max-width: 767px)" srcset="./docs/images/loop-mobile-zh.svg">
    <img src="./docs/images/loop-zh.svg" alt="接收、规划、派单、开发、验收、发布、复核、继续或停止。目标没达到，回到规划。">
  </picture>
</p>

| 怎样算完成 | 没成怎么办 |
|:---|:---|
| **[接收](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-capture)**<br>原话写进账本，你当场收到回应 | 同步中断时报警，从其他入口补收 |
| **[规划](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-plan)**<br>写成任务：结果、证据、文件范围、前置条件、难度 | 换另一位主管接着想，原话不用重说 |
| **[派单](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-dispatch)**<br>工位确认开工。只占位不算 | 写明等待原因和解除条件 |
| **[开发](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-build)**<br>交回结果、提交、证据和未完成的部分 | 先提高能力要求，再换做法，再停 |
| **[验收](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-review)**<br>另一个工位对同一提交逐条核对，没跑过的标「未验」 | 退回，写明哪一条、怎样复现 |
| **[发布](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-release)**<br>从用户更新的渠道取回安装包，核对就是验过的那一个 | 退回上一版。一个平台停住，其他平台继续 |
| **[复核](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-verify)**<br>有证据说明原来的问题消失 | 回到规划，开下一件任务 |
| **[继续或停止](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#step-continue)**<br>每条标准都有证据就停，即使还有额度 | 目标有缺口就唤醒主管，开下一件 |

合并、打包、上渠道、用户能更新、问题真正解决，是五件不同的事，各要各的证据。

## 支撑流程的规则

| 规则 | 要点 |
|:---|:---|
| [目标在任务之上](./docs/LOGIC.zh-CN.md#goals) | 任务全部关闭，不代表目标达到。每个目标随时能回答：想要什么、做到哪里、凭什么、差距、下一步、谁负责、为什么没动、哪件事要你定 |
| [角色与分工](./docs/LOGIC.zh-CN.md#roles) | 程序负责时间、额度、冲突和凭据，模型负责理解、取舍和方案。岗位认能力，不认某个模型或窗口 |
| [你的话](./docs/LOGIC.zh-CN.md#words) | 闲聊不会派活。建任务时，应把你的原话列为第一条验收标准 |
| [派单](./docs/LOGIC.zh-CN.md#dispatch) | 先看谁合格，再看哪家额度富余，然后比较成本 ÷ 做成的机会。同样的事实得到同样的决定 |
| [等待](./docs/LOGIC.zh-CN.md#waits) | 只有六种理由。说不出原因的等待按故障处理 |
| [额度](./docs/LOGIC.zh-CN.md#quota) | 按距重置的时间匀速使用，最强的模型留给困难任务。没有值得做的事，剩下也可以 |
| [选择模型](./docs/LOGIC.zh-CN.md#models) | 公开成绩决定是否合格，自己的独立验收结果决定先后 |
| [独立验收](./docs/LOGIC.zh-CN.md#review) | 没有关闭的开关，作者不能验自己。密钥、付费、删除用户数据要两位非作者分别实测 |
| [失败与恢复](./docs/LOGIC.zh-CN.md#recovery) | 两次没做成就重新规划。渠道中断不算能力失败，由合格工位接续或等待恢复 |
| [机器](./docs/LOGIC.zh-CN.md#machines) | 能跑几件由实测负载决定。你在用时，团队让出资源 |
| [发布](./docs/LOGIC.zh-CN.md#release) | 用户怎样更新，就怎样测试更新。换包就重验，发布前先备好退回的办法 |
| [什么时候问你](./docs/LOGIC.zh-CN.md#ask) | 只有四种：花新的钱、不能撤回、必须本人出面、改变大方向 |
| [主动发现机会](./docs/LOGIC.zh-CN.md#initiative) | 目标之内直接修好发布，目标之外只调查、先问你 |
| [规则与记忆](./docs/LOGIC.zh-CN.md#memory) | 每条规则只有一份正文。AI 的建议不会变成你的决定 |
| [自我改进](./docs/LOGIC.zh-CN.md#improve) | 同样的问题再次出现就改结构。内部维护要和产品工作比较价值 |
| [边界](./docs/LOGIC.zh-CN.md#limits)与[可移植](./docs/LOGIC.zh-CN.md#portable) | 不绕过限制和验收。最终不依赖某一家模型、某一台电脑或某一个任务平台 |

[完整逻辑](./docs/LOGIC.zh-CN.md)逐条说明规则和现状。[九个互动场景](https://tonysuper666-creator.github.io/butler-os/logic.html?lang=zh#clean)采用虚构任务，40 个派单决定都由公开代码算出。

<a id="compare"></a>

## 和同类项目比，不同在哪里

我们读了 Paperclip、Gas Town、Agent Orchestrator 和 Symphony 在固定提交上的代码与文档。只做静态阅读，没有安装运行。括号里是 Butler OS 的现状。

| 同类项目 | Butler OS |
|:---|:---|
| **怎样算完成**<br>以合并为主要终点，或由工作流自行定义 | 从用户更新的渠道取回，核对就是验过的那一个，再确认原来的问题消失（部分） |
| **全部结单后**<br>通知完成、继续轮询，或由可选的看门狗、常设目标模式接着找下一件 | 目标带着验收标准，独立于任务。有缺口就开下一件，标准都有证据就停（部分） |
| **派给谁**<br>由人或带队的模型指派，或按优先级和时间排队 | 先看是否合格，再看哪家额度富余，然后比较成本 ÷ 做成的机会。同样的事实，得到同样的决定（在跑） |
| **额度怎样用**<br>都读取额度或限流信息，多数在接近或达到上限时等待、停止或换账号 | 多家供应商之间匀速使用，超前的让出，落后的先用（在跑） |
| **独立验收**<br>可以配置，也可以关闭 | 经过派单程序的任务都要，没有关闭的开关。作者被排除，结论绑定提交（在跑） |
| **反复失败**<br>有的限次重试后上交，有的持续重试或退回原来的 agent | 两次失败就重新规划。同一问题被退回三次就停，换做法也照样计数（在跑） |

它们也有更成熟的地方：今天就能安装，支持的 agent 更多，桌面、手机、组织权限和合并队列更完整。[逐项出处和它们的长处](./docs/COMPARISON.zh-CN.md)

<a id="status"></a>

## 验收进展

2026 年 12 月 29 日 02:24（北京时间），独立核对 27 项验收结果。**15 项通过，1 项没过，11 项缺证据**。通过的 15 项中，6 项只在隔离环境或历史回放中验证。[逐项结果](./docs/ROADMAP.zh-CN.md#acceptance) · [验收时漏掉了什么](./docs/ROADMAP.zh-CN.md#gaps) · [两项通过复验](./docs/ROADMAP.zh-CN.md#rechecked)

两位主控分头转达同一要求，团队要做几次？在回放中，团队只开发一次、验收一次，两条消息都能查到同一份回执。

如果第二条消息加了条件，结果就不同了。比如验收时补一句「也试试导出到 `My Photos/`」。管家记住了这句话，重新派工时却漏掉了路径。

三项最重要的证明仍然欠缺：

1. 你随口说一句话，它自己走到你能用，全程没有主控代办。
2. 派单丢失、登录失效、检查失败、机器满载时，团队自己恢复。
3. 关掉所有主控窗口一整夜，第二天有真实成果。

「在跑」是每天在用，「部分」是每天在用、仍有缺口。

四小时内通过独立验收、合入并结单的工程任务占比从 53.8% 升到 56.8%，件数却从 **84 降到 42**。[两日对照](./docs/UPDATES.zh-CN.md#two-days)

我们跟踪了两个产品中[超过四小时才确认的 40 条交办](./docs/UPDATES.zh-CN.md#follow-up)。其中 38 条新建任务，2 条追加到原单。**38 张新单中，16 张在建单后四小时内有开工记录**，其中 6 张同期结单。用户能否用上还需另行核实。[按建单时间看开工数](./docs/UPDATES.zh-CN.md#starts)

## 界面演示

「拾光」是虚构的相册应用。两张照片同名，由你决定怎样处理。选「保留两份」并确认，等你决定的事少了一件，团队还欠一次 Windows 实测。演示采用预设回复，刷新即可重来。

<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit">
    <picture>
      <source media="(max-width: 767px)" srcset="./docs/images/decision-zh.png">
      <img src="./docs/images/daybook-zh.png" alt="打开 Butler OS 演示，选择怎样处理两张同名照片。">
    </picture>
  </a>
</p>

<details>
<summary>运行面板的总览、对话和额度页（虚构数据）</summary>

![总览里能看到等你定的事、近期成果和机器余量](./docs/images/panel-overview-zh.png)
![对话旁边可以跟进当前工作](./docs/images/panel-current-work-zh.png)
![每家订阅的已用额度和时间进度](./docs/images/panel-quota-zh.png)

</details>

## 参考实现

公开派单代码是 2026 年 12 月 24 日的快照。最近一次验收更新于 12 月 29 日。完整服务在内部运行，仓库暂未提供安装包。

派单程序只负责算下一步：给它同一组事实，就得到同样的决定，或同样的等待理由。它做决定时不联网、不读时钟，也不需要模型账号。

[数据模型](./core/model.py) · [派单逻辑](./core/decide.py) · [119 项测试](./core/tests/test_decide.py) · [场景生成与核对](./tools/build_logic_scenes.py) · [持续集成结果](https://github.com/tonysuper666-creator/butler-os/actions/workflows/ci.yml)

```sh
python3 -B -m unittest discover -s core/tests
python3 -B tools/build_logic_scenes.py --check
```

## 文档

[完整逻辑](./docs/LOGIC.zh-CN.md) · [同类对比](./docs/COMPARISON.zh-CN.md) · [系统架构](./docs/ARCHITECTURE.zh-CN.md) · [设计取舍](./docs/DESIGN-DECISIONS.zh-CN.md) · [路线图](./docs/ROADMAP.zh-CN.md) · [更新记录](./docs/UPDATES.zh-CN.md)

发现错误，请在 [GitHub Issues](https://github.com/tonysuper666-creator/butler-os/issues) 用示例数据说明。请勿上传私人日志。

[保留所有权利](./LICENSE) · 公开展示与留档。
