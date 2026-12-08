# 三台 Agent 专用电脑：环境工程蓝图与试点

这不是把三台电脑塞满 Agent 软件，也不是把 Butler 复制三份。目标是 **一份控制面、三种专业工位、统一任务与产物协议、按能力和资源动态调度**。任何普通 Agent 从可复现环境开始工作，任务结束释放环境，失去一台机器不丢任务和交付物。负责人桌面、登录态、私人文件与工作环境分离。

## 1. 2026-12-07 现场事实

| 机器 | 实测硬件与可用盘 | 已找到的能力 | 设计角色 |
|---|---|---|---|
| Studio | Apple Silicon M5 Max、18 核、36 GiB；系统卷约 251 GiB 空闲，Work 约 3.36 TiB 空闲 | Xcode、Tart、ADB、agent-browser、agent-desktop、git、uv、Node；常驻 Butler 和三厂主控 | 控制面、主控会话、产物与缓存中心、轻量构建、连接的真机 |
| 旧 MBP | Apple Silicon M5 Max、18 核、48 GiB；约 777 GiB 空闲 | Xcode、Tart、git、uv、agent-browser、agent-desktop、dotnet；与 Studio 既有雷电直连 | Apple 原生重构建/模拟器/隔离 macOS 验收；承接原来挤在 Studio 的 Mac 重负载 |
| WinBox | Ryzen 7 9700X，8C/16T，31.1 GiB；C/D/E 盘空闲约 195/370/691 GiB | .NET、git、ADB、Python、uv、Node、agent-browser、agent-desktop、WSL 命令；固件虚拟化启用 | Windows 原生 x64、Android 构建、授权 Windows 桌面验收、未来经验证的 Linux 工位 |

上表「找到」不代表实际作业跑通。WinBox 的 WSL 发行版本轮未探测到可用实例；未证实 Hyper-V 管理入口可用（虚拟化固件和 HypervisorPresent 已确认，Get-VM 命令未找到）。旧 MBP 上 `team` 账户确实存在，SSH 用户对此账户的两处技能目录都不可读；SSH 用户观测不能替代执行身份验证。两端 bridge0 均 active，但地址不在同网段、oldmbp-tb 别名与当前地址不一致，本轮默认 SSH 实走 utun，直连未通。不动现有网络，后续在正常维护范围恢复直连并以实测判定。现有工位在线状态、厂商实跑、设备/VM 槽位与实际任务通过率仍是 Butler 的能力事实源。

## 2. 统一环境协议

### T0：可信工程（默认，最快路径）
- 使用 Multica 已有一任务一工作区/独立 Git worktree，保留现有工作树管理，不新造工作区管理器。每次任务绑定提交、工作区 ID、工具链锁、能力清单、预期交付物。禁止跨任务在同一可写 checkout 修改。
- 原生构建使用原生工具链；固定 Xcode/SDK、JDK/Gradle wrapper、.NET SDK、node/Python 锁文件。优先沿用各项目配置，mise/uv 只在项目级确实减少配置时间时接入，避免修改全局 shell 或 CLI 升级路径。
- 经现有签名和发版门处理生产签名，普通 Agent 的环境只拿到任务必须的权限；不把主控的登录态、钥匙串、账号文件复制进工作区。

### T1：隔离试验和验收
- macOS：复用现有 Tart 及现有 CI 镜像，管理一个经过审阅、固定镜像摘要的黄金镜像。每个任务从镜像创建临时克隆；虚拟机中无主控账号、无生产密钥、无私人目录挂载，只挂载必要的任务输入及受限产物目录。失败时保留脱敏证据，验证通过后销毁可重建克隆；不删除母版。
- WinBox：Windows 原生任务继续在原生工位运行；Linux 工具优先 WSL2（待实际发行版与资源验证），代码与 Linux 工具同在 Linux 文件系统。普通开发容器让环境一致，不把容器当作不可信代码的唯一安全隔离；需要运行未完全可信的第三方代码时用独立 VM，无宿主凭据、无管理 socket，网络限制为所需依赖。
- 不全局安装下载到的未知技能或扩展；先审核版本和许可，在隔离、无凭据的环境评测，已有浏览器/桌面/ADB 工具优先。OS 认证、屏幕锁、UAC、CAPTCHA 保持有效。

### T2：原生桌面/真实设备
- 测试工位和物理设备由 `computer.py` 现有统一入口与设备能力管理，不引入第二个控制器；已授权的测试用户会话可独立操作，不能抢主人桌面焦点，不模拟系统认证。
- Studio iPhone/OPPO 真机、WinBox 专用 Windows 桌面由明确设备租约约束；无法在授权会话操作的就标为未就绪/降级替代，不把等待主人点击当成后台任务进行中。

## 3. 数据和资源

- Studio 的 Work 卷作为共享产物/可重建缓存首选，但**不是三机共享可写代码工作树**。代码版本由 Git 管，产物以版本/提交/架构/SHA-256/签名状态登记。复用 Butler 已有受控文件分发和内网优先机制；雷电可用时 Studio↔旧 MBP 用既有自动直连 SSH，不改变网络或曝光地址。
- 大型产物走本地直连或批准的文件分发；小的元数据照常进 Butler。缓存由内容哈希和工具链版本命名；同一构建物的校验信息跟随，不基于文件名或最新时间替换。
- 初期建议的资源保护线（**未写入线上并发参数，需用实际负载校准**）：
  - Studio：主控、服务和系统优先；留 12–16 GiB 给常驻环境，重型 VM 初始仅一个、单 VM 约 8–12 GiB，在有真实空余资源时才下发。
  - 旧 MBP：建筑重工位和隔离验收优先；初期一重编译＋一受控 VM 或两个轻工位，保留约 12 GiB 给宿主，根据 Xcode/VM 内存压力实测调整，而非见空闲就塞单。
  - WinBox：原生 Windows 和 Android 优先；Linux WSL2 初始内存预算 8–12 GiB（仅验证后），大型缓存可考虑 E: 专用目录（须先核实用途），不能影响原生构建和设备验收。
- 利用实际队列、存储和资源压力动态派工。不实现新定时派单、虚拟机集群编排器或第二个数据库。未来把真实 VM 启动、编译、桌面会话、内存压力、缓存命中和磁盘水位的证据关联原工位能力。机器失联或能力不可用自然由已有替补链处理。
- 清理：现有维护清扫可重建且已结束的工作区、DerivedData 等明确范围，保留镜像母版、源码、版本产物、必要调试证据、主控会话。禁止按名称泛删或批量清空用户目录。

## 4. 实施顺序（不为了架构而架构）

1. **已实地清点并做第一次实际试点**。三台的硬件、磁盘、工具存在性、自定义技能指纹、WSL 状态写入已有 `core.db`。三台都真实创建独立合成 Git 仓库、建立 detached worktree、验证同一源文件 SHA-256 和 Python 测试、验证修改不会污染主工作树，并删除临时夹具。三台全部通过；详情见 `data/workstation_baseline.json`。这是 T0 基础流程的证据，不是实际产品编译性能或 VM 验收证据。下一步执行账户自检，不凭 SSH 路径推断。
2. **最先验证旧 MBP 的隔离工位**：选择现有低风险 Mac 测试任务、固定 Tart 母版；测冷启动、原生编译/测试通过、克隆释放、磁盘增量、断开恢复、与当前路径对照。只在无活跃运行冲突的空闲资源中执行，原 CI 槽位不重配。
3. **WinBox 的 Linux 工作环境**：确认真实 WSL2 发行版或受控 VM（没有就不登记为可用 Linux 能力）；先做小型开源依赖构建，再对照本机原生 Android/Windows 工具的资源竞争。不在系统工作期间擅自启用功能、安装系统服务或改 UAC/登录。
4. **Studio 的控制面和数据中心**：主控会话保留原生登录及自动压缩，保障 Butler、核心台账和产物通道稳定，验证共享文件传输命中直连路径及缓存收益。无需迁移稳定的服务。
5. **推广条件**：每阶段的真实任务有可复核记录才承认对应能力可用；按 p50/p95 任务耗时、冷/热启动时间、独立 QA 通过率、等待比例、人工干预次数、任务恢复成功率、缓存命中率、空间增长和控制面响应评估。未改善就回到现有路径，不持续叠加。

## 5. 研究证据与取舍

- [Tart](https://tart.run/) 基于 Apple Virtualization.framework，适合 Apple Silicon 黄金镜像及克隆；复用现有 Tart，不上新的 VM 编排系统。
- [Dev Container 开放规范](https://containers.dev/) 是可复现开发环境配方；不代表自动获得足够的安全隔离。
- [Microsoft WSL 1/2 比较](https://learn.microsoft.com/en-us/windows/wsl/compare-versions)，[WSL 配置](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)；WSL2 提供真实 Linux 内核，跨 Windows/Linux 文件系统访问有取舍。
- [Docker rootless](https://docs.docker.com/engine/security/rootless/) 和[引擎安全](https://docs.docker.com/engine/security/)；不需要宿主守护进程权限时避免暴露高权限 socket。
- [Git worktree](https://git-scm.com/docs/git-worktree) 支持共享对象库、多独立工作树；复用现有 Multica 工作区。
- [Agent Skills](https://agentskills.io/specification) 对技能规范、按需读取有价值；不把技能包声明当成权限。
