<div align="center">

# Butler

**管理多台开发机与多厂商 AI 工位的控制面板和后台调度脚本**

[**🇺🇸 English**](./README.md) &nbsp;·&nbsp; **🇨🇳 简体中文** &nbsp;·&nbsp; [**在线交互预览**](https://tonysuper666-creator.github.io/butler-os/?lang=zh) &nbsp;·&nbsp; [**架构说明**](./docs/ARCHITECTURE.zh-CN.md)

[![CI](https://img.shields.io/github/actions/workflow/status/tonysuper666-creator/butler-os/ci.yml?branch=main&label=CI)](https://github.com/tonysuper666-creator/butler-os/actions)
[![Runtime](https://img.shields.io/badge/依赖-Node%2022%20%2B%20Python%20标准库（零第三方包）-2ea44f)](#30-秒本地试跑)
[![License](https://img.shields.io/badge/版权-保留所有权利（仅供阅读参考）-d73a49)](./LICENSE)

</div>

---

## 为什么写这套东西

平时手头同时在几台机器（Mac、Windows 构建机、测试手机、本地虚拟机）上跑 Claude、Codex、Gemini 等几个常驻会话和四十多个自动执行工位。机器和模型一多，很快就会撞上几个很具体的麻烦：

1. **同一家模型自己写代码自己点通过**：作者和审查用同一个模型时，漏掉的边界条件验收时照样看不出来。
2. **后台测试抢电脑焦点**：自动化脚本一跑就弹窗、抢鼠标键盘，正在用的机器根本没法干活。
3. **Agent 为了让测试变绿直接删改测试**：跑不通单测就把断言放宽，或者套一层 `if False:` 把报错分支屏蔽掉。
4. **会话一多没法同时盯**：到处切终端看进度、传构建包、查各家订阅额度还剩多少，人反而成了给 AI 打杂的。

这个仓库就是我日常自用的面板和后台调度代码：用单文件 Node 22 服务端加 Python 标准库脚本把这些环节收拢到一处，**不装任何 `npm` 或 `pip` 第三方依赖**。

---

## 界面预览（支持一键切中 / 英文）

面板右上角带 `EN / 中文` 切换按钮；常用区只留需要人拍板的事、正在跑的任务、对话和各池额度，文件柜、用量明细、多模型对比和手动维护都收在「更多」与「高级设置」里。

![Butler 中文总览界面](./assets/panel-overview-zh.png)

<details>
<summary>点击查看英文界面（English UI）与「多模型对比」弹窗实拍</summary>

<br>

**英文界面（点击右上角 `EN` 或访问 `?lang=en`）**

![Butler English UI](./assets/panel-overview-en.png)

**同一问题发给多个模型独立回答 / 匿名交叉评审**

![Butler 多模型对比弹窗](./assets/panel-compare-zh.png)

</details>

---

## 核心机制

### 1. 按完整依赖图排单与异厂交叉验收（`fleet/dispatch_shadow.py`、`fleet/planner.py`）
- **开发与验收强制换厂商**：A 厂模型写出的代码或提交的 PR，调度器只会派给 B/C 厂的独立 QA 工位验收（同时核对当前指派人、历史执行记录和交付评论）。
- **整张依赖图排关键路径**：按里程碑和工单阻塞关系计算关键路径优先级，非特权任务自动退回普通工位；卡片上提报的衍生缺陷按内容指纹合并去重，不重复开单。
- **故障回避与离线回放**：某台机器缺环境或设备锁屏时临时回避，状态恢复后自动提前解除；配套 `fleet/replay_shadow.py` 可用历史快照离线回放派单结果。CI 失败时由 `fleet/ci_watch.py` 按提交哈希把工单直接退回给原开发工位重修。

### 2. 多会话直连与多模型对比 / 匿名互评（`server.mjs`、`sync/arena_ops_worker.py`）
- **原会话直连与事件唤醒**：面板直接连到后台常驻的原生 CLI 会话，中继停止与空闲信号走长轮询事件通知（`sync/relay_common.py`），兼容旧接口且不空刷请求。
- **多模型独立方案与匿名互评**：拿不准的设计可以把同一段上下文发给 3～6 个模型并行回答；复杂架构取舍支持两阶段匿名交叉评审——第一阶段各自独立出方案，第二阶段自动剥离模型身份自称并随机打乱候选顺序互相挑错（保留真实技术依赖词），最后还原模型名汇总。单模型自动续写硬性限制最多 **3 轮**，防止死循环烧干额度。

### 3. 中断接力与共享摘要脱敏（`fleet/beads.py`、`sync/butler_sync.py`、`sync/shared_chats_digest.py`）
- **绑定原租约的断点接力**：跨回合长任务把已推送的提交哈希（`CHECKPOINT_HEAD`）和结构化回执绑定在原派单租约上，中途超时或换人接手时先核对已有提交再继续，不建第二套派单状态。
- **本机前置脱敏与时效降权**：所有会话记录在离开本机前先过一层脱敏过滤（含密钥、地址、口述数字密码与短分隔符清洗）；多会话共享摘要做语义缓存，临时杂项按指数半衰期自然降权，长期规则固定保留。

### 4. 后台无焦点界面操作与本地进程沙箱（`fleet/computer.py`、`fleet/seatbelt.py`）
- **不抢焦点的多端操作路由**：统一命令行入口驱动网页、Windows 桌面程序（后台 UIA + `PrintWindow` 离屏截图，检测到桌面 180 秒内有人活动立即避让）、macOS Tart 一次性测试虚拟机、iOS 模拟器和 Android 测试真机（严格按测试包名匹配系统授权弹窗，不误点其他应用）。每次执行结果记入本地 SQLite 成功率统计。
- **零镜像本地沙箱**：不依赖 Docker 镜像，直接封装 macOS `sandbox-exec`（Seatbelt）与 Linux `bwrap`（Bubblewrap），近乎零启动开销屏蔽 `~/.ssh`、`~/.gnupg`、钥匙串和各类凭据目录，只允许写入当前授权的 Git 工作树与临时目录。

### 5. 订阅额度节奏对照与防删改测试检查（`fleet/subscription_usage.py`、`tools/verify_test_lock.py`）
- **按官方重置窗口对齐消耗进度**：只读取各通道真实的 5 小时滚动窗口和 7 天周期剩余额度，对比时间进度提示偏快或临期闲置，不靠预估数字硬拦正常任务，也不为了耗额度空造任务。
- **防删改测试与反向校验**：`tools/verify_test_lock.py` 禁止在未显式授权时删除已有测试文件、减少断言数量或套 `if False:` 假删代码；`fleet/tests/test_invariants.py` 用多随机种子性质测试配合 6 组故意写错的反向实现，确保测试真能抓出越权和脱敏漏出。

---

## 与常见开源多智能体框架的区别

| 维度 | 常见开源 Agent 框架（LangGraph / CrewAI / AutoGen 等） | Butler 的做法 |
| :--- | :--- | :--- |
| **运行时依赖** | 动辄几百 MB 的 Python / Node 第三方包树，版本升级易碎 | **零第三方依赖**：仅用 Node 22 内置模块与 Python 3.10+ 标准库 |
| **机器覆盖范围** | 基本局限于单机进程内跑提示词循环 | 跨 macOS、Windows（x64/ARM64）、Linux、Tart 虚拟机、iOS 与 Android 测试机协同 |
| **代码验收方式** | 往往由同一个模型自写自评，容易顺着同一盲区放水 | 硬性异厂交叉验收：A 厂写代码，必须由 B/C 厂工位独立复核 |
| **多模型讨论** | 多轮群聊容易互相顺杆爬或复读刷屏 | 完全同题盲测 + 剥离模型名随机乱序互评 + 单模型最多 3 轮硬上限 |
| **桌面与真机操作** | 抢前台鼠标焦点，跑测试时人没法用电脑 | 后台无焦点路由 + 180 秒真人活跃避让 + 测试虚拟机隔离点击 |
| **测试可信度** | Agent 常通过删单测、弱化断言来“修好”报错 | 测试数量与断言只增不减检查 + 随机输入性质测试 + 反向错误用例自检 |

---

## 30 秒本地试跑

只需要本机装有 **Node.js 22+**（跑完整测试门禁另需 **Python 3.10+**），无需 `npm install` 或 `pip install`：

```bash
git clone https://github.com/tonysuper666-creator/butler-os.git
cd butler-os

# 启动带完整模拟数据的本地预览服务（自动带入本地演示会话，免配置 Telegram）：
node preview_mock.mjs
```

浏览器打开 `http://127.0.0.1:18090` 即可体验中文界面（点右上角 **`EN`** 或访问 `http://127.0.0.1:18090/?lang=en` 可切换英文；启动时加 `PREVIEW_LANG=en` 还会一并切换英文示例数据）。

也可以不用克隆代码，直接点开 [**在线交互预览页**](https://tonysuper666-creator.github.io/butler-os/?lang=zh) 在浏览器里切换中英文查看界面与架构。

### 运行全套回归测试（450+ 项单测、性质测试与服务端端到端测试）

```bash
python3 tools/pre_pr_check.py
```

---

## 目录结构

| 路径 | 作用说明 |
| :--- | :--- |
| [`server.mjs`](./server.mjs) | 零依赖 Node 22 服务端：登录鉴权、SSE 实时推送、多模型对比状态、文件分发与工单桥接 |
| [`public/`](./public) | 响应式 Web / PWA 前端（`index.html`、`app.js`、`app.css`），含中英文界面切换 |
| [`preview_mock.mjs`](./preview_mock.mjs) | 开箱即用的本地模拟预览脚本，内置多会话、工单、设备与额度演示数据 |
| [`test_server.mjs`](./test_server.mjs) | 基于 `node:test` 的服务端端到端回归测试（鉴权、长轮询信号、断点下载、脱敏校验） |
| [`fleet/dispatch_shadow.py`](./fleet/dispatch_shadow.py) | 核心调度器：依赖图关键路径排序、指纹缓存、异厂 QA 匹配、机器回避与恢复 |
| [`fleet/planner.py`](./fleet/planner.py) | 结构化缺陷与后续事项自动去重开单、在途刹车控制 |
| [`fleet/replay_shadow.py`](./fleet/replay_shadow.py) | 基于历史快照的派单逻辑离线回放与回归对比工具 |
| [`fleet/computer.py`](./fleet/computer.py) | 跨平台后台无焦点界面操作路由、测试设备弹窗识别与工具成功率记录 |
| [`fleet/seatbelt.py`](./fleet/seatbelt.py) | macOS Seatbelt（`sandbox-exec`）与 Linux Bubblewrap（`bwrap`）轻量进程沙箱 |
| [`fleet/beads.py`](./fleet/beads.py) | 绑定派单租约的检查点接力、结构化回执解析与临时笔记半衰期降权 |
| [`fleet/subscription_usage.py`](./fleet/subscription_usage.py) | 5 小时 / 7 天订阅窗口真实余量读取与时间进度对照 |
| [`fleet/ci_watch.py`](./fleet/ci_watch.py) | 自托管构建机巡检与 PR CI 失败自动退回原开发工位 |
| [`fleet/tests/test_invariants.py`](./fleet/tests/test_invariants.py) | 多随机种子性质测试、匿名互评去身份测试与 6 组反向错误校验 |
| [`sync/arena_ops_worker.py`](./sync/arena_ops_worker.py) | 多模型并行调用、两阶段匿名乱序互评、结果汇总与 3 轮续写上限控制 |
| [`sync/butler_sync.py`](./sync/butler_sync.py) | 本机脱敏过滤（含口述数字与凭据清洗）及跨机状态同步 |
| [`sync/shared_chats_digest.py`](./sync/shared_chats_digest.py) | 多会话增量摘要汇总、语义缓存与跨主机待办提醒 |
| [`tools/verify_test_lock.py`](./tools/verify_test_lock.py) | 防止误删测试、弱化断言、套空分支假删及硬编码密钥外泄的提交检查 |
| [`tools/pre_pr_check.py`](./tools/pre_pr_check.py) | 本地与 GitHub Actions 共用的统一检查入口 |

更详细的模块数据流与设计取舍见 [**架构说明（中文）**](./docs/ARCHITECTURE.zh-CN.md) / [**Architecture Notes (EN)**](./docs/ARCHITECTURE.md)。

---

## 版权与参考说明

**保留所有权利（All Rights Reserved）。** 这套代码是花了不少真金白银烧 Token 一点点磨出来的自用系统，公开在 GitHub 上只是为了给自己留个干净的工程档，同时方便朋友和同行直接看代码、交流设计思路。**欢迎阅读和借鉴思路去写你自己的工具，但不授权直接复制代码、二次分发或用于任何商业用途**，详见 [LICENSE](./LICENSE)。
