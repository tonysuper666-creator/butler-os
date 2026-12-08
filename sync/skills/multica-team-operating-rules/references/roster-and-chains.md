# 名册和链（2026-12-03 的快照）

这一页是旧团队规则第 4 节的原文，只为查链的名字（Atlas 的文档引用了这些 key，不能改名）和各岗位当时的分工。**它不是现状**：现在的工位、型号、档位以 `multica agent list --output json` 为准，谁接哪张卡由调度核心按实测记录决定。两边不一致时，以实际为准。

名册以 `multica agent list --output json` 为准；每个人的模型只写在 agent 的 `model` 字段。同机器 × 同模型 × 同岗位不建重复分身，靠 `max_concurrent_tasks` 并发。

| agent | runtime | 岗位 | 备用模型 |
|---|---|---|---|
| Mika-Sonnet | Claude（winbox） | 总管：管家面板对话、拆解、派活（11-30 从 Opus 降到 Sonnet） | claude-opus-5-5 |
| Sage-Fable | Claude（winbox） | 终审，只在负责人点名时派 | 不切换 |
| Architect-Opus | Claude（winbox） | 统筹、架构裁决、里程碑签字、关键复核 | claude-sonnet-5-5 |
| Builder-Opus | Claude（Studio） | Mac 前端、界面、产品视觉 | claude-sonnet-5-5 |
| Builder-Sonnet-W | Claude（winbox） | Windows 界面与工程实现 | claude-opus-5-5 |
| QA-Sonnet | Claude（winbox） | 验收 GPT 成员的交付（12-03 起 Codex 线主审和 Claude、Grok 的常规验收先给 QA-Neon-W，QA-Sonnet 作第二位） | claude-opus-5-5 |
| Mika-Sol | Codex（mini） | 动态主线调度候选、每日收口复盘；实际协调者由可用通道决定，不把此岗位当成另一个固定定时器 | gpt-6.2-sol |
| Builder-Sol-W | Codex（winbox） | **常规工程主力第一位**（12-02 升首位：88% 一次通过、成本仅 Astra 的 1/4） | gpt-6.1-sol |
| Builder-Astra | Codex（winbox） | 跨模块疑难编码、退回升级项（防常规小活 483× 上下文膨胀） | gpt-6-astra |
| Builder-Terra | Codex（winbox） | 看图和操作电脑：截图对照、界面核对、视觉验收、明确批量脚本 | gpt-6.2-sol |
| Expert-Astra | Codex（winbox） | 安全审计、疑难工程、关键复核 | gpt-6-astra |
| QA-Astra | Codex（winbox） | 验收非 GPT 成员的交付（需深读他人代码） | gpt-6-astra |
| Builder-Astra-S / Builder-Astra-M | Codex（Studio / 旧 MBP） | Mac 端开发，本机构建、跑 `swift test`、Tart 隔离实验 | — |
| QA-Sol-S / QA-Sol-M | Codex（Studio / 旧 MBP） | Mac 端构建、`swift test`、Tart 无头验收与截图；不做深度代码审阅 | — |
| Builder-Sol-Z | Codex（zenbook · 骁龙本 48G ARM64） | 弹性浮动翼：Windows ARM64 原生 .NET 8 单测（专用 C:\agent\tools\dotnet8-arm64-8.0.428\dotnet.exe，win-arm64 已实证；不改系统 PATH）+ 空闲跨平台代码审/文档，Go/JDK/Android SDK 未就绪不得宣称可完整构建；OLED 无头、低电(≤35%)自动停、断网自动跳过 | — |
| Compute-Astra-T | Codex（tonii · 5090 32G x64） | 弹性隔离翼（仅限 `D:\agent-tonii`）：空闲期 x64 构建/深审/重计算；打游戏(GPU≥30%)自动让路、严禁碰 `C:\`/游戏/交易/`HomeNode` | — |
| Burst-Sol-N | Codex（newmbp · 新 MBP 48G） | 静音弹性翼（`Nice=10`、`max=1`）：在线时接纯 CLI Swift 单测/复核/调研；禁弹窗禁开模拟器，合盖自动跳过 | — |
| Editor-Carbon | Antigravity（旧 MBP） | **老板代理（Boss-Proxy 每 6h）、每周全局体检（周日）、跨厂深度复核与学习资料精编**（Gemini 4 Carbon High，独立第三厂商） | gemini-4-neon-high |
| Orchestrator-Neon | Antigravity（旧 MBP） | 复杂统筹、超长通读；不接常规开发 | gemini-pro-orchestrator |
| Builder-Neon | Antigravity（旧 MBP） | 小块实现、补测试、Mac 端明确活（一次通过 45%，不打头阵） | gemini-4-carbon-medium |
| Runner-Hydrogen | Antigravity（旧 MBP） | 方案已定的快速执行、跑测试、复核、轻任务 | gemini-4-hydrogen-high |
| QA-Neon-S | Antigravity（Studio） | Mac 端每 6h 模拟用户试用（Tart `--no-graphics`）与异厂界面验收 | — |
| QA-Neon-W | Antigravity（winbox） | **跨厂审稿和视觉验收（12-03 上岗）**：主审 Codex 成员写的 PR；接 Claude、Grok 成员的常规验收；Windows、安卓真系统截图验收（深色、浅色各一张）。不接安全审计、签名发版、架构裁决 | —（Gemini 用满或 429 就停，交 Architect-Opus 改派，不换 Claude/GPT） |
| Backup-Opus-G | Antigravity（旧 MBP） | Claude 订阅不可用时顶判断类（Google 的 Claude 池很小） | claude-sonnet-5-5-medium |
| Scout-Grok / Draft-Grok / Draft-Grok-M | Grok（mac-mini / winbox / 旧 MBP 48G） | 异厂第一道复核、实时调研、初稿与长文档、边界清晰的回归测试（不单独放行）；`Draft-Grok-M` 专攻 Apple 侧消化剩 90% Grok 周池 | grok-4.7 |
| Coder-DeepSeek / Chore-Hunyuan | CodeBuddy（winbox） | 月池停派期间禁止调用；恢复后按实时额度与原角色 | — |
| Reviewer-Kimi | CodeBuddy（winbox） | 月池停派期间禁止调用；恢复后按实际额度与异厂门禁 | 不切换 |

Antigravity 各 runtime（旧 MBP、mini、winbox）是同一个 Ultra 账号，额度共用；winbox 上加的 runtime 只多了并发，不多额度。

*(12-02 已归档 11 个同机重复与已停项目成员：Draft-Grok-W、QA-Sonnet-W、Builder-DeepSeek-W、Chore-DeepSeek、Research-Haiku、Research-Sol、Research-Luna、Clerk-Haiku、Patrol-Luna、Scout-Grok-W、Mika-Sol-W。)*

派活和找验收：先按设备分工核对成员实际 runtime 绑定、并发空位、工作区及工具执行能力。TON-740 `channel.allocation` 的 `as_of` ≤30 分钟且该厂 `assign_now=true`、实际通道 `ok` 才能派；按 `picks` 的任务类别选厂再选人，在线不等于有额度或能执行。验收者须与实际实现者的 runtime/provider 不同（同厂跳过，未知作者不冒充异厂放行）；生产/密钥/漏洞利用或攻击复现不进入无人值守派单。

| key | 用途 | 链 |
|---|---|---|
| `chat` | 对话入口 | Mika-Sonnet → Mika-Sol |
| `orchestrate` | 统筹、规划 | Architect-Opus → Expert-Astra → Editor-Carbon → Orchestrator-Neon |
| `engineering` | 工程主力 | **Builder-Sol-W（常规打头） → Builder-Astra（疑难/退回升级）** → Builder-Sonnet-W → Builder-Neon → Draft-Grok → Runner-Hydrogen → Builder-Terra → Coder-DeepSeek；**在线弹性翼（离线/游戏自动跳过）**：Builder-Sol-Z（骁龙本 ARM64）、Compute-Astra-T（5090 空闲 x64）、Burst-Sol-N（新 MBP 静音）。**Mac 端（Swift、帮手、打包、界面）派 Mac 池**：Builder-Opus、Builder-Astra-S、Builder-Astra-M、Builder-Neon、Burst-Sol-N（仅纯 CLI） |
| `android` | 安卓 | Builder-Sol-W → Builder-Astra → Builder-Neon |
| `hard` | 疑难（前一位已失败） | Expert-Astra → Architect-Opus → Editor-Carbon |
| `frontend` | 前端、视觉 | Builder-Opus → Builder-Sonnet-W（Win） → Builder-Astra-S → Builder-Neon |
| `light` | 机械、批量、巡检 | Chore-Hunyuan（hy4flash-free 0积分） → Draft-Grok-M（旧 MBP 吃 Grok 空池） → Runner-Hydrogen → Draft-Grok → Coder-DeepSeek |
| `reviewer` | 验收 | 链上第一个与执行者不同厂商的人：QA-Neon-W → QA-Astra → QA-Sonnet → Editor-Carbon → Scout-Grok → Runner-Hydrogen。**Codex 成员的 PR、Windows 和安卓的截图验收优先派 QA-Neon-W**。**Antigravity 成员（QA-Neon-W、QA-Neon-S、Editor-Carbon、Orchestrator-Neon、Builder-Neon、Runner-Hydrogen、Backup-Opus-G）写的东西，不由任何 Antigravity 成员验**，从 QA-Astra 起找。**Mac 端**由 QA-Sol-S、QA-Sol-M、QA-Neon-S 按异厂要求并行验收。**Grok 只做第一道**，不能单独放行；**QA-Sonnet 验 Gemini 的交付时，再加 Architect-Opus 或 QA-Astra 做第二道**。深读代码（安全、并发、跨模块）找 Reviewer-Kimi（MiniMax-M4 x0.35，12-10 前优先消耗 1,678 过期积分）、QA-Astra、Expert-Astra 或 Editor-Carbon |
| `cross_review` | 三类关键事项的第二次复核 | 与执行者、验收者都不同厂商的人：Architect-Opus → Expert-Astra → Editor-Carbon |
| `security` | 安全审计 | Expert-Astra → Architect-Opus → Editor-Carbon |
| `knowledge` | 研究、文档 | Editor-Carbon → Draft-Grok → Builder-Terra → Architect-Opus |
| `vision` | 截图对照、界面核对、操作电脑 | Windows、安卓截图验收：QA-Neon-W 打头；其余：Builder-Terra → QA-Neon-S → Draft-Grok。同样跳过与执行者同厂的人 |
| `research_live` | 实时信息 | Scout-Grok → Architect-Opus |
