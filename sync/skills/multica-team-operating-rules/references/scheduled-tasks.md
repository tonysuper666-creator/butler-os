# 定时任务（2026-12-03 的快照）

这一页是旧团队规则第 5 节的原文。**它不是现状**：现在推进卡片靠调度核心（事件驱动，定时只兜底），各机器上实际在跑的任务以该机器的 `launchctl list` / 计划任务为准。新增定时任务前先查实际在跑的，能并进现有任务就不新开；停掉或新增任务的人，当场改这一页。生产相关的任务只归主会话。

| 位置 | 任务 | 做什么 |
|---|---|---|
| autopilot | OrbitApp推进（唯一入口，事件驱动，30 分钟仅防漏兜底，允许既有通道故障切换） | 按宪法/TON-740/真实 active runs 匹配可执行任务、确认接单及异厂交接。CI 负责合并、mini 哨兵负责自愈/忘关卡，不另设抢单器 |
| autopilot | 老板代理 · Boss-Proxy（Editor-Carbon，每 6 小时） | 独立第三厂商监军（只审不写代码、不碰生产）：拆停滞并行、清待验与假阻塞、发版前对同一版本、同一组 SHA-256 签放行；把不属于两类的【等主会话】挂单退回团队、体验/洁癖一票否决 |
| autopilot | 每周全局体检（Editor-Carbon，每周日） | 架构、AI 性价比、团队与 Runtime 结构、通道水位体检并追加至 TON-2198 |
| autopilot | 每日收口复盘（Mika-Sol） | 一天一次，报告最多 10 行；模型不可用的成员切到备用模型 |
| 旧 MBP LaunchAgent | `com.tony.ai-channel-watch`、`com.dev_laptop.quota-collect` | 查各通道状态和额度，写 TON-740（12-03 名册已对齐现役成员，已撤掉归档的 Backup-Opus-G 行） |
| 旧 MBP LaunchAgent | `com.tony.multica-daemon-guard`、`multica-ws-clean`、`ws-gc`、`trash-expire` | 保证只有一个 Multica daemon；清理 |
| 旧 MBP LaunchAgent | `com.tony.coach-spend-relay` | Coach 赠额花费记账（Coach 已停开发，只记账） |
| 旧 MBP LaunchAgent | `com.tony.eod-archive`、`tbbo-fwd` | 交易研究的收盘归档和数据转发 |
| winbox 计划任务 | `WinboxWeeklyTidy`（SYSTEM，周日 05:00） | 直接删：`D:\agent\_trash` 里的东西、Temp 和 `D:\agent\logs` 7 天前的、multica-ws 7 天没动的任务目录、回收站 |
| 旧 MBP LaunchAgent | `local.uk-node.*` | 英国生产节点的虚拟机、转发、端口续期，只归主会话 |
| 旧 MBP LaunchAgent | `com.orbitapp.backup`、`com.orbitapp.expire`（每 15 分钟） | OrbitApp总控：每天一份加密快照、满 7 天自动删，发送删除日志（TON-2053），只归主会话 |
| 旧 MBP LaunchAgent | `com.orbitapp.renew-signer-cert`（每月 1 日 10:00） | OrbitApp配置签名证书续期 90 天；失败弹通知，日志在 `~/Library/Logs/orbitapp-renew.log`，只归主会话 |
| 旧 MBP LaunchAgent | `com.orbitapp.prod-alert`（每小时） | 生产告警写进 TON-2210 的 Butler：总控、节点、证书到期、备份新鲜度、各机清窗守护；每月 1 日起提醒重跑默认分流基线（TON-2153，主会话做完建当月 `.done` 自动撤下），只归主会话 |
| mini LaunchAgent | `com.orbitapp.sentinel`（原每 10 分钟） | 零额度自愈：按 TON-740 实时额度/厂商 picks 进行已运行任务的故障恢复、合并忘关卡解锁；已明确指派却零 run 的安全可执行叶卡只补一次接单回执（不规划、不抽 backlog）；跨大西洋存活探测，生产仍归原责任链 |
| 旧 MBP、Studio、mini LaunchAgent | `com.orbitapp.gui-janitor`（每 30 分钟） | 清超时的残留窗口程序，自动取消没人理的授权框；脚本开 GUI 自己要写 `trap` 兜底 |
| 主会话（旧 MBP 上的 Claude） | 不定时巡检（12-02 起，负责人找它时处理） | 处理两类【等主会话】；生产体检：加密卷、总控、三个节点、`/v1/status` 返回 200、`controller.err` 没有新错误、匿名请求被拒；看额度和两个 autopilot 的结果 |

已停用：
- 11-20 大清扫：责任链快速对账、`multica-reconcile-scan`、`deeptutor-watch`、`coach-testphone-watch`、MediaApp 推进、C2 夜间值守、工位保洁。
- 11-26：`local.coach.friend`、`local.coach.friend-watch`、`coach-friend-usage-push`。
- 12-01：Coach 推进 autopilot（Coach 11-29 起停开发）、`coach-friend-on-merge`、`load-governor`、`mac-runtime-failover`。
- 12-02：OrbitApp模拟用户试用 `31d956ff`（负责人拍板暂停，释放 Studio macOS VM 机位，改为按需手动跑）。

`~/.local/bin/ensure-tony-agents` 只恢复模板目录顶层的任务，停用的模板放在 `disabled/` 子目录里。新增定时任务前先看这张表，能用脚本做的就放本机 LaunchAgent。**这张表要和实际一致：停掉或新增任务的人，当场改这张表。**
