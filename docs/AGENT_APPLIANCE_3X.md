# 三机 Agent 专用电脑与自愈底座架构规范（Agent Appliance 3X）

> 追踪工单：`TON-2717` · 适用范围：`studio`（Mac Studio）+ `oldmbp`（旧 MacBook Pro）+ `winbox`（Windows 11 专用工位机）
> 巡检与编排入口：`sync/agent_appliance.py` · 常驻守护：`~/Library/LaunchAgents/com.butler.agent-appliance-doctor.plist`（15 分钟周期）
> 实时体检状态落盘：`~/.local/state/butler-work-eta/agent-appliance-status.json`

---

## 一、设计目标与核心原则

将通用桌面电脑直接用于多路并发 AI Agent 时，通常会遭遇五大系统性故障：**睡眠/锁屏断联**、**前台鼠标焦点互抢**、**16 工位并发拉取大仓库卡死与 GitHub 限流**、**残留无头浏览器撑爆内存/句柄**、以及**隐式高档位（`xhigh` / `priority`）无感漏烧额度**。

**Agent Appliance 3X** 将 `studio`、`oldmbp`、`winbox` 三台主力设备定义为 **24/7 工业级 Agent 专用运行底座（Agent Appliance OS）**，严格遵循四条工程铁律：

1. **零焦点抢占（Zero Foreground Takeover）**：所有界面操作统一经由 `~/.butler/computer.py`（及 `/Users/Shared/butler/computer.py`）路由至无头浏览器会话、独立模拟器、专用测试真机、Tart 虚拟机或后台无障碍桥，绝不抢占物理鼠标指针与活动窗口焦点。
2. **安全边界绝对硬隔离（Hard Safety Redlines）**：绝不尝试解锁任何系统锁屏、绝不绕过 UAC/TCC 授权弹窗、绝不修改 Windows 自动登录注册表、绝不触碰个人主机（如 `tonii` 桌面/游戏/壁纸守卫）或 `macmini` 生产服务。
3. **共享只读对象池 + 写时隔离工作区（Shared Read-Only Objects, Isolated Workdirs）**：大体积 Git 对象由每台机器单份裸镜像统一保鲜；**默认检出判据**：Multica 托管检出直接复用 daemon 自带的裸缓存，不对 GitHub 地址做 `insteadOf` 改写（避免镜像最多 15 分钟滞后导致刚推的 PR 分支检出不到）；非托管克隆则显式传入 `--reference-if-able <镜像路径>` 零拷贝借用对象，工作树完全独立。
4. **可观测与幂等自愈（15-Min Idempotent Self-Healing）**：配置纠偏、裸仓保鲜、孤儿无头进程收割与 10 项硬指标校验全部收敛进单一无外部依赖的 Python 3.9+ 标准库脚本 `sync/agent_appliance.py`，每 15 分钟自动巡检落盘。

---

## 二、三机拓扑与硬件角色矩阵

```mermaid
flowchart LR
    GH["GitHub (orbitapp.git)"]
    ST["Mac Studio (studio)\n主控中枢 · Tart 双槽 macOS CI\nOPPO Pad mini 真机 QA"]
    OM["旧 MacBook Pro (oldmbp)\ndev_host + team 双账号隔离\niPhone Duo 有线真机 · Xcode 工位"]
    WB["WinBox (winbox)\nSession 0->1 UIA 桌面桥\nNVMe D: 构建盘 · 行情监控守护"]

    GH -- "HTTPS 15m fetch" --> ST
    ST -- "40Gbps Thunderbolt 5 (bridge0)\n级联裸仓同步 & 巡检" --> OM
    GH -- "HTTPS 15m fetch" --> WB
    ST -- "2.5GbE 直连交换机 (10.10.10.2)\n+ Tailscale 自动回退" --> WB
```

| 维度 | Mac Studio (`studio`) | 旧 MacBook Pro (`oldmbp`) | WinBox (`winbox`) |
| :--- | :--- | :--- | :--- |
| **核心定位** | 全舰队主控中枢 + 安卓真机与 macOS 净室 CI | 多工位 Apple 编译底座 + iOS 真机测试台 | Windows 原生构建/UIA 自动化 + NQ 期货研究台 |
| **物理互联** | 2.5GbE 交换机 (`10.10.10.3`) + TB5 网桥 (`bridge0`) | TB5 直连 Studio（断线自动回退 Tailscale） | 2.5GbE 直连 (`10.10.10.2`，自动回退 Tailscale) |
| **账号/会话模型** | `studio` 常驻 Aqua 会话 | `dev_host`（管理面）+ `team`（独立工位执行面） | `DEVUSER` 会话 + `\Butler-Desktop-Bridge` 计划任务桥 |
| **本地 Git 裸镜像** | `/Users/Shared/butler/git-mirrors/orbitapp.git` | `/Users/Shared/butler/git-mirrors/orbitapp.git` | `D:\butler\git-mirrors\orbitapp.git`（NVMe） |
| **常驻物理外设** | `OPPO Pad mini` (`OPD2515`, USB 常连解锁保活) | `iPhone Duo` (`iPhone19,4`, USB 有线配对连接) | 离屏/虚拟显示适配器 + UIA 控件树桥 |
| **净室沙箱能力** | `nb-studio-macos-1/2`（`softnet` + Tart 一次性 VM） | iOS Simulator 矩阵（Phase 2 扩展 Tart UI 母版） | Elevated Codex Sandbox（Phase 2 扩展 Hyper-V/WSB） |

---

## 三、Agent Appliance 五层架构详解

### L1：物理电源与长连会话层（Power, Thermal & Session Persistence）
- **Mac Studio (`studio`)**：系统级 `pmset sleep=0`、`disksleep=0`、`tcpkeepalive=1`、`womp=1`；常驻 LaunchAgent `com.butler.android-pad-keepalive` 每 20 秒先只读检查 `isKeyguardShowing`（若已锁屏立即跳过，绝不触碰），在未锁屏前提下维持 `svc power stayon true` 并注入零 UI 副作用的 `KEYCODE_UNKNOWN (0)` 刷新 `PowerManager` 活跃时间戳，防止满电涓流暂停导致息屏锁死。
- **OldMBP (`oldmbp`)**：`pmset sleep=0` + `displaysleep=0`，配合 `butler-headless-keepawake` 与 `caffeinate` 双保险，确保合盖/无外接键鼠状态下 24/7 满血响应 TB5 网桥与 iOS 真机调试。
- **WinBox (`winbox`)**：交流电（AC）模式下 `STANDBYIDLE = 0x00000000`、`HIBERNATEIDLE = 0x00000000`（永不睡眠、永不休眠），完全依靠标准电源策略保持会话在线，不触碰任何系统锁屏或登录注册表。

### L2：双账号 / Session 0-1 无焦点显示隔离层（Focusless Display & Account Isolation）
- **统一路由门卫 `computer.py`**：三机统一落盘至 `~/.butler/computer.py`（macOS 同步落盘至 `/Users/Shared/butler/computer.py`，权限 `0755`），由 `agent_appliance.py --provision` 校验三机 SHA-256 字节级一致。所有 Agent 执行界面动作前先经 `computer.py route` 取得后台通道，杜绝任何抢夺桌面焦点的野路子脚本。
- **OldMBP 双 UID 物理隔离**：`dev_host` 负责机器运维与设备配对；大并发 Multica 工位运行在无个人隐私数据的独立账户 `team`（通过本机回环密钥 `ssh team-local` 免 sudo 受控编排），双方仅通过 `/Users/Shared/butler`（只读工具与只读 Git 裸镜像）共享基础设施。
- **WinBox Session 0 -> Session 1 后台桥**：通过 Windows 计划任务 `\Butler-Desktop-Bridge`（`Running`/`Ready`）在用户桌面会话内提供无焦点 UIA / 窗口句柄检查能力，与 `\Claude-NQ-Watchdog` 并行运行互不干扰。

### L3：共享 Git 对象与配置防漏烧层（Zero-Contention Git Mirror & Config Guard）
- **三机本地 `orbitapp.git` 裸镜像池**：
  - `studio` 每 15 分钟从 GitHub 静默增量拉取 `+refs/heads/*:refs/heads/*` 与 `+refs/tags/*:refs/tags/*`；
  - `oldmbp` 直接通过 **40Gbps 雷电 5 网桥**从 `studio:/Users/Shared/butler/git-mirrors/orbitapp.git` 级联增量同步（毫秒级完成，将对 GitHub 的轮询流量砍半，且规避单账号 Keychain 锁死），同时开启 `core.sharedRepository = everybody`、`chmod -R a+rX` 及 `dev_host` / `team` 双账户 `safe.directory` 信任登记；
  - `winbox` 将裸镜像置于高速 NVMe `D:\butler\git-mirrors\orbitapp.git`；
  - **默认检出判据（Architect-Opus 裁定）**：
    - **托管检出**：Multica 托管工位直接复用 daemon 自带裸缓存（如 WinBox `D:\agent\multica-ws\.repos\<ws>\orbitapp-*.git`），**不对 GitHub 地址做 `insteadOf` 改写**（镜像最多滞后 15 分钟，改写会导致刚推的 PR 分支检出不到）；
    - **非托管克隆**：任意手动或独立脚本执行 `git clone --reference-if-able <mirror_path> ...` 时显式加 `--reference-if-able <镜像>` 本地借用 packfile 对象，消除多工位并发 2GB 拉取 IO 抖动与 GitHub 限流。
- **无损 `.codex/config.toml` 防漏烧与 `200k` 自动压缩守卫**：
  - `agent_appliance.py` 内置**零损 TOML 顶层语法树补丁器**（在 Python 3.11+ 下附带 `tomllib` AST 全表等价性数学校验），在不改动任何 `[plugins]`、`[mcp_servers]`、`[projects]`、`[desktop]`、`[windows]`、`notify` 字节的前提下：
    1. 将 `winbox`、`newmbp`、`tonii` 顶层隐式默认 `model_reasoning_effort = "xhigh"` 收敛为 `"high"`（`winbox` 顶层默认 `service_tier` 从 `"priority"` 收敛为 `"default"`），确保只有显式指定的尖刀任务才消耗 `xhigh`；
    2. 将全舰队（含 `oldmbp` 的 `dev_host` 与 `team` 双账户）统一升级至 `model_auto_compact_token_limit = 200000`，并注入保留五类关键事实（老板拍板、工单/PR、待办窗口、7 机锁边界、`~/shared-chats/DIGEST.md` 索引）的中文 `compact_prompt`。

### L4：真机 / 模拟器 / Tart 干净母版外设矩阵层（Device, Simulator & Ephemeral VM Matrix）
- **Studio 安卓真机 + `softnet` 双槽 Tart 净室 CI**：
  - USB 直连 `OPPO Pad mini (OPD2515)` 专供 Android 平板横竖屏与 UI 实测；
  - `/Volumes/Work/ci.noindex/tart`（3.4TB NVMe 工作盘）承载 `nb-studio-macos-1` 与 `nb-studio-macos-2` 双并发 macOS Tart 虚拟机，外层套有 `softnet` 网络围栏（硬性阻断对宿主机、RFC1918 内网、`100.64.0.0/10` Tailscale 网段及生产服务器 IP 的出站连接），每跑完一轮 CI 任务即销毁重建。
- **OldMBP Apple 真机与模拟器矩阵**：
  - USB 有线常连 `iPhone Duo (iPhone19,4)`（`xcrun devicectl` `connected` 态）及多型号 iOS/iPadOS 模拟器实例，支撑 `team` 工位（Claude Code `2.1.337+`）高频编译与真机回归。

### L5：15 分钟自愈巡检与安全僵尸收割层（15-Min Autonomous Doctor & Safe Reaper）
- **常驻医生 `com.butler.agent-appliance-doctor`**：每 900 秒在 Studio 自动运行 `sync/agent_appliance.py --provision --verify`（带 `fcntl.flock` 互斥锁防重入）。
- WinBox 恢复复用这个 900 秒作业。经主机授权并完成可回滚的实机验收后，可在原作业的 `ProgramArguments` 中加入 `--repair-winbox`。移除此参数即可停用周期性修复。默认巡检只读电源、服务和设备状态。
- **基于祖先进程树的安全僵尸收割（`--reap`）**：
  - 仅筛选存活 **超过 60 分钟（`> 3600s`）** 的无头自动化浏览器进程（`agent-browser` 守护进程或携带 `--headless` 且命中 `playwright`/`puppeteer`/`chrome-for-testing` 的无头实例）；
  - **祖先链溯源保护**：向上遍历完整 `pid -> ppid` 进程树，只要任意祖先节点包含活跃 `multica`、`claude`、`codex`、`agy`、`antigravity` 或中继进程，一律视为在途任务子进程，**严禁触碰**；
  - **硬编码禁区白名单**：无条件豁免桌面 Chrome/Edge、`butler-headless-keepawake`、`caffeinate`、`Claude Desktop`、`TradingView`、`Sunshine`、`UURemote`、`Tailscale`、`tart`、`softnet`、`Xcode`；
  - 同时自动清理三机超过 24 小时的孤儿临时截图目录（`/tmp/butler-uia-*` 与 `%TEMP%\butler-uia-*`）。

---

## 四、十项硬指标验收基准与运维速查（Runbook）

### 1. 10 项硬指标定义（`--verify`）

在 WinBox 原生 PowerShell 中，从仓库根目录运行 `python sync/agent_appliance.py --verify` 可检查本机电源、Multica 守护、`computer.py`、裸镜像与上游的一致性、桌面桥、Codex 配置和磁盘。报告标记 `scope=winbox`，默认写入 `~/.local/state/butler-work-eta/winbox-status.json`。镜像落后或无法取得上游时退出 1。Studio 继续负责每 900 秒的全舰队巡检及同步。

`python sync/agent_appliance.py --reap` 在 Windows 上只处理本机。保留 `sync/reap_winbox.ps1` 与 Python 入口在同一目录。日志包含实际扫描的进程数、确认退出的 PID 和清理的目录名。存活父进程、其他账号的进程、近期写入的文件、被进程引用的目录及含重解析点的目录均会跳过。可通过 WinBox 的 `Windows PowerShell` 日志事件 400 核对定时拉取的命令及启动时刻，并与裸镜像的 `FETCH_HEAD` 写入时刻和 `refs/heads/main` 对照。

| 编号 | 指标键名 | 验收判定标准 |
| :---: | :--- | :--- |
| 1 | `power_keepawake` | `studio` (`sleep=0` + `android-pad-keepalive` 在线)、`oldmbp` (`sleep=0` + keepawake 在线)、`winbox` (AC `STANDBYIDLE`、`HIBERNATEIDLE`、`VIDEOIDLE` 均为 0) |
| 2 | `multica_daemon` | `studio`、`oldmbp`（`dev_host` + `team` 双守护）、`winbox` 的 Multica Daemon 进程全部在线 |
| 3 | `computer_py_consistency` | `studio`、`oldmbp`（含 `/Users/Shared/butler/computer.py` 及 `team` 可执行权限）、`winbox` 的 `computer.py` SHA-256 完全一致且可执行 |
| 4 | `git_bare_mirrors` | 三机本地 `orbitapp.git` 裸镜像（含 `oldmbp` `team` 账户读取）`HEAD` 均可读且等于 GitHub `refs/heads/main` 最新提交 |
| 5 | `studio_devices_and_ci` | `OPPO Pad mini` (`OPD2515`) 在线、`Awake` 且 `isKeyguardShowing=false`；`nb-studio-macos-1/2` 双槽在线 |
| 6 | `oldmbp_devices_and_workstation` | `iPhone Duo` (`iPhone19,4` physical) 仅凭 `devicectl --json-output` 结构化字段判定：须处于 `connected` 且为有线（`wired`/`usb`）或隧道已连接（`tunnelState=connected`），`localNetwork`/`disconnected` 或缺失结构化 JSON（文本回退）一律 fail-closed 判红；`team` 账户 `claude --version >= 2.1.337` |
| 7 | `winbox_bridge_and_watchdog` | WinBox `\Butler-Desktop-Bridge` 与 `\Claude-NQ-Watchdog` 计划任务均为 `Ready` 或 `Running`，ApolloService 正在运行，指定虚拟屏在线、设备错误码为 0 且分辨率有效 |
| 8 | `codex_config_guard` | 多机 `.codex/config.toml` 无顶层隐式 `xhigh`（`winbox` 无顶层 `priority`），且 `200000` 自动压缩与中文 `compact_prompt` 生效 |
| 9 | `disk_headroom` | `studio` (`/`, `/Volumes/Work`)、`oldmbp` (`/`)、`winbox` (`C:`, `D:`, `E:`) 全部工作盘剩余空间 `> 100 GB` |
| 10 | `py39_compat` | macOS 系统自带 `/usr/bin/python3 -m py_compile sync/agent_appliance.py`（Python 3.9）零告警通过 |

### 2. 日常运维命令速查

WinBox 的 `--verify` 报告在 `probe.virtual_display` 中记录服务、设备实例、错误码和分辨率。经授权的恢复入口为 `python sync/agent_appliance.py --repair-winbox`，记录 `before`、尝试的 `actions` 和 `after`，复查失败退出 1。恢复限于交流超时、已停止的 ApolloService 和名称及实例号均匹配的故障虚拟屏。设备身份不符时保留失败状态。电源索引读数单位为秒，`powercfg /change` 的参数单位为分钟。[Powercfg](https://learn.microsoft.com/en-us/windows-hardware/design/device-experiences/powercfg-command-line-options) · [PnPUtil](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax)

```bash
# 1. 手动触发一次全量配置对齐 + 裸仓增量同步 + 孤儿无头浏览器收割 + 10 项体检
/opt/homebrew/bin/python3 /Users/studio/dev/butler-panel/sync/agent_appliance.py --provision --verify

# 2. 仅执行只读 10 项硬指标体检并刷新 JSON 报告
/opt/homebrew/bin/python3 /Users/studio/dev/butler-panel/sync/agent_appliance.py --verify

# 3. 仅执行三机孤儿无头浏览器 (>60m) 与临时 UIA 目录 (>24h) 安全收割
/opt/homebrew/bin/python3 /Users/studio/dev/butler-panel/sync/agent_appliance.py --reap

# 4. 查看最新体检报告与常驻 LaunchAgent 状态
cat ~/.local/state/butler-work-eta/agent-appliance-status.json
launchctl list | grep com.butler.agent-appliance-doctor

# 5. 非托管工位极速克隆 orbitapp（显式 --reference-if-able 借用本地裸镜像；托管检出走 daemon 自带缓存，不做 insteadOf）
# macOS (studio / oldmbp dev_host & team):
git clone --reference-if-able /Users/Shared/butler/git-mirrors/orbitapp.git https://github.com/example-org/orbitapp workdir
# Windows (winbox):
git clone --reference-if-able D:\butler\git-mirrors\orbitapp.git https://github.com/example-org/orbitapp workdir
```

---

## 五、下一阶段演进路线（Phase 2 Roadmap）

1. **OldMBP Tart 免弹窗预授权桌面 UI 母版固化**：
   - 借鉴 Studio `nb-studio-macos-1/2` 的 `softnet` + Tart 一次性克隆机制，在 OldMBP（776 GB 可用磁盘）制作已完成 TCC（Screen Recording / Accessibility / Automation）离线预授权的黄金母版 VM。每次需要 macOS 客户端真实 GUI 交互测试时，`tart clone` 秒级拉起一次性实例，在 VM 内部闭环点击与截屏，宿主机零弹窗、跑完即毁。
2. **WinBox Windows Sandbox / Hyper-V 差分盘一次性净室安装流水线**：
   - 针对 MSI 安装/卸载、Wintun/虚拟网卡驱动与网络栈接管类高危测试（如 `TON-2464`），在 WinBox `D:` 盘构建基于 Hyper-V 差分 VHDX 或 Windows Sandbox (`.wsb`) 的一次性测试净室，每次测试从干净网卡快照启动，彻底消除宿主 Windows 网络栈残留风险。
3. **跨工位只读编译缓存预热池（Shared Build Cache Warm Pool）**：
   - 在 `/Users/Shared/butler/build-caches` 与 `D:\butler\build-caches` 扩展由定时医生单写、各工位只读命中的 Go Module Cache / Gradle Cache / Xcode Swift Module 预热层，将多工位冷启动编译耗时再压缩 50% 以上。
