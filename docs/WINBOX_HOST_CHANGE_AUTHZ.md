# WinBox 宿主变更授权包（TON-2809）

本包只做**授权准备**：前态快照、只读预检、逐项实施/回滚命令对照、故障注入时序与停止条件。
变更本体由负责人在 TON-2810 确认窗口后，在有宿主维护权限的工位执行；本卡不执行变更。

- 目标宿主：`example-org`（Windows 11 Pro，PowerShell 5.1，Python 3.12.10）
- 采集时间：2026-12-08T01:24:20Z（UTC），采集工具全部为**已合入版本**
- 驱动脚本：`sync/winbox_host_change.ps1`（本 PR 新增），回归夹具 `sync/test_winbox_host_change.ps1`
- 红线：不重启宿主、不改系统网络/防火墙、不模拟键鼠注入、不代点 UAC、不碰交易窗口

## 1. 前态快照（用已合入版本采集）

| 项 | 采集命令 | 前态值 |
| --- | --- | --- |
| AC 熄屏 VIDEOIDLE | `powercfg /query SCHEME_CURRENT SUB_VIDEO VIDEOIDLE` | AC `0x00000258`（600 s）／DC `0x000000b4`（180 s） |
| AC 睡眠 STANDBYIDLE | `powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE` | AC `0x00000000`／DC `0x00000258` |
| AC 休眠 HIBERNATEIDLE | `powercfg /query SCHEME_CURRENT SUB_SLEEP HIBERNATEIDLE` | AC `0x00000000`／DC `0x00000000` |
| 定时修复任务 | `Get-ScheduledTask -TaskName 'OrbitApp-WinBox-Repair'` | 不存在（`exists=false, state=Missing`） |
| Apollo 服务 | `Get-CimInstance Win32_Service -Filter "Name='ApolloService'"` | Running／StartMode Auto／LocalSystem／`E:\Apollo\tools\sunshinesvc.exe` |
| 虚拟显示 | `Get-CimInstance Win32_PnPEntity -Filter "Name='SudoMaker Virtual Display Adapter' AND PNPClass='Display'"` | `ROOT\DISPLAY\0001`，Present=True，ConfigManagerErrorCode=0 |
| 虚拟显示分辨率 | `Get-CimInstance Win32_VideoController -Filter "Name='SudoMaker Virtual Display Adapter'"` | 5120×2160，Status OK |
| 已合入只读审计 | `sync/winbox_recovery.ps1` | exit 0，`ok=false`（唯一原因：熄屏仍为 600 s） |
| 已合入十项体检 | `sync/agent_appliance.py --verify` | exit 1，`overall_pass=false`，仅 `power_keepawake=false`；virtual_display／multica_daemon／computer_py／mirror_matches_upstream／desktop_bridge／codex_config／disk_headroom 均为 true |

前态基线文件（回滚比对基准，勿删）：
`%LOCALAPPDATA%\OrbitApp\winbox-host-baseline.json`，采集命令
`powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_host_change.ps1 -Mode Baseline` → exit 0。

基线 JSON（实测）：

```json
{"host":"example-org","captured_at":"2026-12-08T01:24:20.8443567Z","ac_standby_hex":"0x00000000","ac_hibernate_hex":"0x00000000","ac_video_hex":"0x00000258","repair_task":{"name":"OrbitApp-WinBox-Repair","exists":false,"state":"Missing","enabled":false,"period_seconds":0,"last_run":null,"last_result":null},"virtual_display":{"service":"Running","instance":"ROOT\\DISPLAY\\0001","code":0,"present":true,"width":5120,"height":2160,"ok":true}}
```

## 2. 只读预检命令与实际输出

| 模式 | 命令 | 实测结果 |
| --- | --- | --- |
| 采集前态 | `powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_host_change.ps1 -Mode Baseline -BaselinePath <基线路径>` | exit 0，输出上表 JSON |
| 变更前预检 | `powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_host_change.ps1 -Mode Precheck -BaselinePath <基线路径>` | exit 0，5 项全 OK |
| 只读审计 | `powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_recovery.ps1` | exit 0，`ok=false`（熄屏未归零） |
| 十项体检 | `python sync/agent_appliance.py --verify` | exit 1，`overall_pass=false`（仅 power_keepawake） |

预检实测输出：

```
OK ac_standby_hex: baseline=0x00000000 live=0x00000000
OK ac_hibernate_hex: baseline=0x00000000 live=0x00000000
OK ac_video_hex: baseline=0x00000258 live=0x00000258
OK repair_task: baseline=Missing/enabled=False/period=0 live=Missing/enabled=False/period=0
OK virtual_display: baseline=service=Running/instance=ROOT\DISPLAY\0001/code=0/ok=True live=service=Running/instance=ROOT\DISPLAY\0001/code=0/ok=True
Precheck found no difference against the baseline.
```

预检判定口径：任一项非 `OK`（`DRIFT`／`EXTRA`／`MISSING`）→ 预检 exit 1，**先归零再变更**，不得带着差异实施。
基线缺失时预检直接报错退出（exit 2），必须先跑 Baseline。

## 3. 逐项实施命令 ↔ 回滚命令

实施与回滚都由 `sync/winbox_host_change.ps1` 驱动（缺 `-ApprovedBy` 或 `-ApprovalRef` 时 exit 2 且不写任何东西；非 `example-org` 宿主同样拒绝）。
下列是该脚本内部逐项执行的原始命令与对应的回读口径。

| 变更项 | 实施命令 | 回滚命令 | 回读/验收口径 |
| --- | --- | --- | --- |
| AC 熄屏 600 s → 0 | `powercfg /change monitor-timeout-ac 0` | `powercfg /change monitor-timeout-ac 10` | `powercfg /query SCHEME_CURRENT SUB_VIDEO VIDEOIDLE` 的 AC 值 = `0x00000000` |
| AC 睡眠（基线已 0） | 实施时跳过（基线为 `0x00000000` 不重复写） | 回滚时跳过 | AC = `0x00000000` |
| AC 休眠（基线已 0） | 实施时跳过 | 回滚时跳过 | AC = `0x00000000` |
| 定时修复任务（基线不存在） | `Register-ScheduledTask -TaskName 'OrbitApp-WinBox-Repair'`，动作 `cmd.exe /c ""<python>" "<仓库根>\sync\agent_appliance.py" --repair-winbox >> "D:\agent\logs\winbox-host-repair.log" 2>&1"`，触发器重复间隔 300 s，主体 `DEVUSER` / S4U / RunLevel Highest | 基线不存在 → `Unregister-ScheduledTask -TaskName 'OrbitApp-WinBox-Repair'`；基线存在但禁用态不同 → `Enable-ScheduledTask` / `Disable-ScheduledTask`；仅周期不同 → 重新 `Register-ScheduledTask` | `Get-ScheduledTask -TaskName 'OrbitApp-WinBox-Repair'` 与 `Get-ScheduledTaskInfo`；周期读数 300 s |
| 基线文件 | 写入 `%LOCALAPPDATA%\OrbitApp\winbox-host-baseline.json` | **保留**，是回滚后的比对基准 | `-Mode Precheck` 全 OK |

驱动命令：

```powershell
# 实施
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_host_change.ps1   -Mode Apply -Change all -ApprovedBy <负责人> -ApprovalRef <确认编号>   -RepairTaskPeriodSeconds 300 -RepoRoot <仓库根>

# 回滚
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File sync/winbox_host_change.ps1   -Mode Rollback -Change all -ApprovedBy <负责人> -ApprovalRef <确认编号> -RepoRoot <仓库根>
```

要点：

- `powercfg /change` 的参数单位是**分钟**，而 `/query` 读数是**秒**；基线 600 s 对应恢复命令 `monitor-timeout-ac 10`。基线若不是整分钟，脚本会打印告警并按取整分钟恢复（无法精确还原）。
- 修复周期取 **300 s** 而非 900 s：验收口径是「15 分钟内自愈」，900 s 触发周期会让该口径无法达成；300 s 留出余量（最坏 300 s 等待 + 单次执行上限 5 min = 600 s < 900 s）。
- 修复任务与已合入的 `\Multica-Daemon-Boot` 同身份（`DEVUSER` / S4U / Highest），与已合入 `sync/agent_appliance.py --repair-winbox` 同一入口，自愈逻辑只有一处实现。

## 4. 两处故障注入：时序参数与停止条件

前置：修复任务已注册且 enabled（周期 300 s），熄屏已归零，两项注入都要在负责人批准窗口内、且不在 NQ 交易窗口。

### FI-1 虚拟显示掉线

| 参数 | 值 |
| --- | --- |
| 注入命令 | `pnputil /disable-device "ROOT\DISPLAY\0001"`（本机 pnputil 支持 `/disable-device`、`/enable-device`、`/restart-device`、`/remove-device`） |
| 注入时刻 | t0 |
| 采样间隔 | 60 s |
| 判定上限 | 900 s（15 min，验收口径） |
| 恢复判据 | `Get-CimInstance Win32_VideoController -Filter "Name='SudoMaker Virtual Display Adapter'"` 回到 5120×2160 且 `ConfigManagerErrorCode=0`；或只读 `sync/winbox_recovery.ps1` 的 `ok=true` |
| 回滚命令 | `pnputil /enable-device "ROOT\DISPLAY\0001"`，必要时 `pnputil /restart-device "ROOT\DISPLAY\0001"` |

### FI-2 熄屏超时被改回非 0

| 参数 | 值 |
| --- | --- |
| 注入命令 | `powercfg /change monitor-timeout-ac 10`（故意把 AC 熄屏改回 600 s） |
| 注入时刻 | t0 |
| 采样间隔 | 60 s |
| 判定上限 | 900 s |
| 恢复判据 | `powercfg /query SCHEME_CURRENT SUB_VIDEO VIDEOIDLE` 的 AC 值回到 `0x00000000`，且只读 `sync/winbox_recovery.ps1` 的 `actions` 非空（证明是修复任务改回的，不是人工） |
| 回滚命令 | 见 §3 的 `powercfg /change monitor-timeout-ac 10`（此处即恢复原值） |

### 停止条件（任一命中即停，不绕过）

1. 出现 UAC 或凭据提示、需要解锁屏幕 → **停下并在卡上写明**，不代点、不绕过。
2. 修复任务连续 3 次 `LastTaskResult != 0` → 停止，保留日志 `D:\agent\logs\winbox-host-repair.log` 上报。
3. 出现非基线实例（如 `ROOT\DISPLAY\0002`）→ 停止，**禁止** `pnputil /remove-device`。
4. 宿主不是 `example-org` → 停止。
5. NQ 交易窗口活跃（`\NQ-LiveWatch` 为 Running，或交易桌面在前台）→ 停止并按 §3 回滚；**不碰交易窗口**。
6. 超过 900 s 仍未恢复 → 停止，执行回滚命令恢复前态并上报。
7. 需要重启宿主才能恢复的故障 → 停止上报，**不重启宿主**。

执行顺序与时长预算：FI-1 → 观察至恢复 → FI-2 → 观察至恢复 → 整体回滚演练（熄屏改回 600 s、注销修复任务）→ `-Mode Precheck` 必须全 OK。全程 ≤ 30 min，不长时间占用机器。

## 5. 前置条件与依赖

- 负责人确认：实施与回滚均需 `-ApprovedBy` 与 `-ApprovalRef`（TON-2810 的范围与窗口确认），缺任一则脚本 exit 2 且不写任何东西。
- **WinBox 上还没有 butler-panel 的长期检出**：实测 `D:\butler\butler-panel` 不存在，而注册任务的执行路径依赖它。需先建立长期检出，或用 `-RepoRoot` 指向已有长期路径。【后续】
- **Studio 侧 900 s doctor 任务的接线未验证**：`docs/AGENT_APPLIANCE_3X.md` 描述的 `com.butler.agent-appliance-doctor` LaunchAgent 需要追加 `--repair-winbox`，但该 plist 在 WinBox 上读不到也改不了（`ssh studio` 主机名不可解析）。本包的定时修复因此自洽地落在 WinBox 的计划任务上，Studio 侧接线作为依赖项留待可访问该机器的工位处理。【后续】
- 现有 `\NQ-LiveWatch` 为 Running：注入演练必须避开 NQ 交易窗口。

## 6. 验收口径（异厂执行）

必跑序列，每步记录命令与退出码：

1. `-Mode Baseline` → exit 0
2. `-Mode Precheck` → exit 0，5 项全 OK
3. `-Mode Apply -Change all -ApprovedBy <负责人> -ApprovalRef <编号>` → exit 0
4. `-Mode Precheck` → exit 1，熄屏项 `DRIFT`、任务项 `EXTRA`（证明变更确实生效）
5. FI-1 / FI-2 按 §4 注入并观察自愈，各自 ≤ 900 s 恢复
6. `-Mode Rollback -Change all ...` → exit 0
7. `-Mode Precheck` → exit 0，5 项全 OK（与 §1 基线一致）

回归证据：`sync/test_winbox_recovery.ps1`（已合入，7 场景）与 `sync/test_winbox_host_change.ps1`（本 PR，10 场景）均须 exit 0 且末行为 PASS。
本仓库无 CI，本 PR 附 `tools/pre_pr_check.py` 作为等价本地门禁：末行 `PRE-PR-CHECK: PASS`。
