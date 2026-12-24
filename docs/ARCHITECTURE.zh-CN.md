<div align="center">

# Butler 架构与模块说明

[**🇺🇸 English**](./ARCHITECTURE.md) &nbsp;·&nbsp; **🇨🇳 简体中文** &nbsp;·&nbsp; [**返回首页**](../README.zh-CN.md)

</div>

---

## 整体数据流

系统不自己额外存一套业务数据库：任务、评论、运行记录以工单系统为唯一事实源，面板只负责把需要人看和拍板的部分读出来，后台脚本在一台常驻机器上按分钟级与事件触发运转。

```mermaid
flowchart TB
  subgraph Web["Web / PWA 控制面板（server.mjs + public/ · Node 22 零依赖）"]
    UI["对话 · 待拍板事项 · 正在做 · 设备与额度 · 中英文切换"]
    Compare["多模型对比弹窗（独立方案 / 匿名交叉评审 / 自动汇总）"]
    Vault["跨机器文件预览与断点续传下载"]
  end

  subgraph Hub["常驻协调机（sync/ + fleet/ · Python 标准库）"]
    Relays["原会话中继与事件长轮询（claude / codex / studio_brain / relay_common.py）"]
    Scheduler["调度核心（dispatch_shadow.py + planner.py + replay_shadow.py）"]
    Worker["多模型对比与文件拉取进程（arena_ops_worker.py）"]
    Digest["会话脱敏同步与增量摘要（butler_sync.py + shared_chats_digest.py）"]
  end

  subgraph Hosts["多台执行机与测试环境（macOS · Windows x64/ARM64 · Tart 虚拟机 · iOS/Android）"]
    CU["无焦点界面操作入口（fleet/computer.py）"]
    Sandbox["进程目录隔离（fleet/seatbelt.py · sandbox-exec / bwrap）"]
    Check["提交前回归与测试防删改检查（tools/pre_pr_check.py + verify_test_lock.py）"]
  end

  UI <-->|SSE + HMAC| Relays
  Compare <-->|HMAC| Worker
  Vault <-->|按需流式拉取| Worker
  Digest -->|脱敏后上报状态| Web
  Scheduler --> Hosts
  Hosts --> CU
  Hosts --> Sandbox
  Hosts --> Check
```

### 新派单核心

上图和后面的设计细节描述公开快照。私有环境现在改用重写后的派单核心，状态记在它自己的账本里，不再靠评论和标题去猜。

一件活按下面的顺序走，只有要交付给用户的活才经过「待发布」：

`待做 → 在做 → 在验 → 待合并 → 待发布 → 完成`

往前走只看事实：运行结束、代码提交、验收结论、合并记录、构建产物。验收结论只对当时那个提交有效，提交一变就重验。活做完发布了，也不代表目标达到了，目标另外按验收标准判断。

暂时派不出去时，理由只能是下面六种之一，并写明什么发生后重新算：

| 理由 | 解除条件 |
|---|---|
| 正在做，或会改到同一处代码 | 前一件结束 |
| 前置没完成 | 前置完成或作废 |
| 没有工位或额度 | 有空位、额度重置或渠道恢复 |
| 要负责人授权 | 负责人给出答复 |
| 负责人喊停 | 负责人解除 |
| 连续失败 | 项目主管换了做法 |

决定下一步的部分是纯函数：给它同样的事实，永远得到同样的结果，不联网、不读文件、不看时钟。因此每个决定都能用测试复现。联网取事实、发单和记账放在别的模块里。

---

## 六个关键设计细节

公开仓库里的代码是 12 月 14 日的快照，新派单核心不包含在内。下面六点描述的是快照里的代码。

### 1. 为什么坚持零第三方依赖
多台开发机跨 macOS、Windows（x64 和 ARM64）和 Linux 虚拟机运行时，`node_modules` 或 Python C 扩展包只要在某台机器上版本漂移，守护进程就会悄悄挂掉。全部服务端逻辑控制在 Node 22 内置模块（`node:http`、`node:crypto`、`node:test`）和 Python 3.10+ 标准库（`sqlite3`、`urllib`、`unittest`）之内后，任何新机器拉下仓库直接就能跑，CI 从检出代码到跑完 450+ 项测试只需二十多秒。

### 2. 依赖图关键路径调度与异厂验收（`fleet/dispatch_shadow.py`）
每轮调度分成四步：
1. **程序收集客观事实**：读取未完结工单、最近评论、真实 PR 与 CI 状态、阻塞依赖关系以及各机器当前接入的真机/虚拟机状态。
2. **指纹增量标注**：只有内容或依赖状态发生变化的卡片才会重新请求轻量模型判断下一步归属，并且要求模型必须引用卡片内真实存在的原文片段做依据。
3. **规则匹配与异厂约束**：按整张依赖图计算关键路径顺序；如果是验收环节，程序会核对当前指派、历史执行记录与提交评论里的作者厂商，强制挑出另一家厂商且额度充裕的在线工位。遇到缺工具或设备锁屏退单时临时回避该机器，并在设备状态恢复后自动提前解除。
4. **发单前复核与离线回放**：发单前做一次轻量复核；改动调度规则时可以用 `fleet/replay_shadow.py` 喂入历史状态快照做离线对比。

### 3. 两阶段匿名乱序互评与 3 轮上限（`sync/arena_ops_worker.py`）
多模型同时回答同一个问题时，如果直接把带署名的答案互相展示，模型很容易出现品牌偏见（偏向自己家族的写法）或位置偏见（默认排第一的最好）。`council` 模式做了两层处理：
- **去身份但留技术词**：第二阶段正则剥离 `我是 Claude Opus` 等作者自称，替换成 `候选方案 A / B / C`，但完整保留命令、系统依赖名等真实技术细节，并为每位评审模型单独随机打乱候选顺序（`seed = run_id:reviewer_id`）。
- **硬性轮次上限**：高推理档位输出超长被截断时支持同档位续写，但底层计数器硬性限制单模型最多调用 3 次 CLI（`MAX_ARENA_PASSES = 3`），第 4 次直接拒绝生成，避免异常循环耗干订阅池。

### 4. 绑定原租约的断点接力与口述密码脱敏（`fleet/beads.py`、`sync/butler_sync.py`）
- **不另建第二套派单状态**：跨回合任务只有在真正完成一步并把代码推上远端分支后，才在原工单线程记录 `CHECKPOINT_HEAD: <sha>`；`beads.py` 把检查点与结构化回执严格绑定在现有的派单租约（lease）与运行记录上，接手者先校验提交哈希再接着做。
- **本机脱敏前置**：`butler_sync.py` 在任何对话文本写进共享目录或发往面板之前，先在本地清洗 API Key、私钥、内网/节点地址以及中文口述数字密码（如连续报出的数字串、夹杂短拉丁片段或分号斜杠分隔的口述验证码）。

### 5. 不抢焦点的界面测试与零镜像沙箱（`fleet/computer.py`、`fleet/seatbelt.py`）
- **分级后台驱动**：网页默认走独立 `--session` 的无头浏览器；macOS 桌面与安装弹窗放进 `--no-graphics` 的一次性 Tart 虚拟机里测；Windows 测试机通过后台 UIA 树操作配合 `PrintWindow` 离屏截图，并在检测到桌面空闲不足 180 秒时主动退让；Android 测试机按包名精确识别自家测试包的系统 VPN / 安装确认框，绝不误点其他应用弹窗。
- **内核级目录隔离**：`seatbelt.py` 在 macOS 上自动生成 `sandbox-exec` 规则、在 Linux 上生成 `bwrap` 参数，直接从操作系统层面拒绝读写 `~/.ssh`、`~/.aws`、`~/.gnupg`、钥匙串与令牌文件，且禁止向工作树以外的 `$HOME` 目录写文件。

### 6. 防删改测试与反向错误校验（`tools/verify_test_lock.py`、`fleet/tests/test_invariants.py`）
为了防止自动工位“靠删测试修好报错”，`pre_pr_check.py` 每次都会先跑 `verify_test_lock.py`：对比基准分支，任何受保护测试文件被删、测试函数或断言数量减少、或者新增 `if False:` 空分支都会直接拦截失败。`test_invariants.py` 则用固定随机种子跑几百组随机输入，并用 6 组故意埋入漏洞的反向实现（如同厂放行、漏脱敏、第 4 轮未熔断、身份词未剥离）反证测试套件确实能抓出问题。
