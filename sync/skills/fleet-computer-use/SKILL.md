---
name: fleet-computer-use
description: "需要对授权测试环境实际操作、截图或验收 web、Windows/macOS 应用、VM、iOS/Android 真机或模拟器时使用。通过 computer.py 无焦点路由、记账、验证与恢复；纯读代码/查 API/SSH 状态无需加载。拒绝锁屏与个人应用操作；按 D1956 允许自家测试包与隔离 VM 内自动化授权。"
---

# 七机后台无焦点 Computer Use 统一入口实战规范（`computer.py`）

全队任何工位需要驱动浏览器、桌面客户端、移动模拟器、真机或虚拟机界面时，**统一通过 `computer.py` 后台无焦点入口执行**。绝不抢夺真实鼠标指针、绝不抢前台窗口焦点、绝不向真人当前窗口盲打按键；后台方式做不了就当场止步把原因写回工单，**严禁升级为接管宿主机前台桌面**。

## 一、先确认目标，再 route → run → 核验 → 收尾

- 只选择本卡授权的测试设备、应用与构建，先确认设备/会话标识，避免命中他人的进程；能用现有 API/命令行直接验证的非 UI 任务，不强行打开界面。
- 根据 `route` 实际返回判断可用工具，不先假设某台机器永远在线或解锁。系统权限/隐私拒绝是明确边界，不换工具尝试绕过；普通环境不可用才选择符合本卡要求的隔离替代环境。
- `run` 返回后检查**被测行为**是否达到预期（新截图、UI 树、应用状态或业务响应）。包装命令成功只说明命令成功，不代表产品验收通过。若工具失效，先记录真实原因，再选一种合规替代；不要机械重试。
- 收尾即使失败也执行：只关闭本任务创建的 browser session、VM、模拟器/应用；仅恢复本次更改且仍属本任务的设置，不能停止别人的任务或重置设备。

### 各机入口与运行命令

- **入口路径**：
  - Mac Studio：`/Users/studio/dev/butler-panel/fleet/computer.py`
  - 其余 Mac（`oldmbp` / `newmbp`）：`~/.butler/computer.py`（`oldmbp` 多账号共享路径 `/Users/Shared/butler/computer.py`）
  - Windows（`winbox` / `tonii` / `zenbook`）：`python %USERPROFILE%\.butler\computer.py`

### 第 1 步：必先 `route` 探路
```bash
python3 computer.py route --target <web|ios-simulator|ios-device|android|mac-vm|mac-app|windows-app> [--app <被测应用名>]
```
- 自动检查本机后台工具可用性、近 45 天成功率排序、宿主机锁屏与真人键鼠空闲时间（`idle_s`）、真机连接与解锁状态。
- 若返回 `{"refuse": "..."}`，说明当前不满足后台安全执行条件（如真人在用 `<180s`、设备锁屏或命中禁区），**立即按返回原因如实记录并止步，或改走不碰宿主桌面的 `mac-vm` / `ios-simulator`**。

### 第 2 步：统一用 `run` 包装执行（自动落账计入成功率）
```bash
python3 computer.py run --target <对象> --card TON-xxxx --agent <工位名> [--app <应用名>] [--timeout 600] -- <具体后台命令...>
```
- 每次调用自动写入 Studio `core.db` 的 `tool_run` 账本（远端机器写入 `~/.butler/tool_run.jsonl` 或 `/Users/Shared/butler/runs/tool_run.<uid>.jsonl` 由 Studio `upkeep.py` 增量回收），真实统计各工具在各机上的成功率与耗时。
- 常用巡检与状态子命令：
  - `python3 computer.py desk`：只读查询本机锁屏状态与距离上次真人动键鼠的秒数（**若屏保在跑但未锁屏，机器视为空闲照常后台干活，严禁为了关屏保去晃鼠标键盘**）。
  - `python3 computer.py rotate --to landscape|portrait|restore --card TON-xxxx --agent <工位名>`：通过 `adb` 自动旋转安卓测试设备并校验截图宽高。
  - `python3 computer.py grant-test-auth --pkg com.orbitapp.android.lab [--serial <设备序列号>] --card TON-xxxx --agent <工位名>`：按 **D1956** 为自家测试包（严格校验 `com.orbitapp.android*`）自动下发 `appops ACTIVATE_VPN allow` 或在设备已解锁前提下通过 `uiautomator` 点击 `VpnDialogs` / 通知权限 / ColorOS `"继续安装"` 确认框。
  - `python3 computer.py stats`：查看近 45 天各机各目标工具实测成功率。

---

## 二、七大目标端硬核专属用法

### 1. `web`（全机通用无头浏览器自动化）
- 底层固定使用 `vercel-labs/agent-browser`，**每次任务必须创建独立 `--session <id>`**，严禁使用默认无名会话误抢他人页面；读页面优先 `snapshot -i` 取 `@eN` 引用操作，**用完必 `close` 释放内存**：
```bash
SESSION="ton2716-qa-$$"
python3 computer.py run --target web --card TON-2716 --agent QA-Neon-S -- \
  agent-browser --session "$SESSION" open http://127.0.0.1:8787
python3 computer.py run --target web --card TON-2716 --agent QA-Neon-S -- \
  agent-browser --session "$SESSION" snapshot -i
python3 computer.py run --target web --card TON-2716 --agent QA-Neon-S -- \
  agent-browser --session "$SESSION" screenshot /tmp/ton2716-check.png
# 收尾必关（包括失败时）
agent-browser --session "$SESSION" close
```

### 2. `windows-app`（WinBox 主力 Windows 客户端无焦点验证）
- **跨会话桥接机制（Session 0 -> Session 1 `Butler-Desktop-Bridge`）**：
  - SSH 会话与后台服务跑在 Windows Session 0，无法直接触达桌面窗口或读取 `GetLastInputInfo`。
  - `python %USERPROFILE%\.butler\computer.py run --target windows-app ...` 会自动通过本机 `127.0.0.1` 鉴权环回桥（`~/.butler/desk_bridge.json`），唤醒并调用运行在已登录控制台 Session 1 内的计划任务 **`Butler-Desktop-Bridge`**（`/IT` 交互模式）代为后台执行。
- **真人保护红线（`<180s` 立即止步）**：
  - Session 1 桥接器实时检查 `GetLastInputInfo` 与 `OpenInputDesktop`：一旦发现屏幕锁定、处于 UAC 安全桌面，或**真人 `< 180` 秒内动过鼠标键盘**，立即返回 `refused`（退出码 `3`），绝不干扰真人。
- **离屏截图与 UIA 控件树驱动（绝不抢前台焦点）**：
  - 控件读写与点击一律走 **Windows UI Automation Pattern 调用**（`InvokePattern.Invoke()`、`TogglePattern.Toggle()`、`ValuePattern.SetValue()`、读取 `AutomationElement` 控件树），**严禁发送 `SendInput` / `mouse_event` / `keybd_event` 真实键鼠事件**；
  - 自启测试窗口必须保持后台无焦点（如 `ShowActivated = $false`，绝不调 `SetForegroundWindow`）；
  - 窗口画面取证一律采用 Win32 **`PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` 离屏渲染截图**，无需把窗口置顶即可完整抓取 WinUI 3 / DirectComposition 图层。

### 3. `ios-device`（旧 MBP 有线连接 `iPhone Duo` 真机）
- 在 `oldmbp` 上自动匹配有线优先、已配对且已解锁（`passcodeRequired == false` 且 `unlockedSinceBoot == true`）的物理真机 `iPhone Duo`。
- **标准操作**：用 `xcrun devicectl` 装包、启停被测应用、查询 `displays` / `ddiServices`；UI 交互与性能采样用 `xcodebuild test -destination "id=<udid>"` 或 `xcrun xctrace` 后台跑，全程不碰宿主机桌面。
- **真机硬禁令（`guard()` 代码级拦截）**：**严禁执行任何含 `reboot`、`restart`、`erase`、`reset`、`unpair`、`credentials`、`hid` 的指令**！若真机锁屏或弹出系统信任/密码框，当场止步写回工单，绝不尝试解锁或绕过。

### 4. `ios-simulator`（Studio / 旧 MBP 模拟器）
- 走 `xcrun simctl` 后台 `boot`、`install`、`launch`、`ui <udid> appearance light|dark`、`io <udid> screenshot <path>`（双屏折叠模拟器按提示传 `--display=<id>`），无需打开 Simulator 前台 GUI 窗口；UI 交互写成 `XCUITest` 走 `xcodebuild test`。
- 每台 Mac 宿主同时 `Booted` 的模拟器不超过 2 台；测试完成后恢复本任务修改的外观；只关闭本任务启动且未被其他任务占用的模拟器。

### 5. `android`（Studio 常驻保活解锁的 `OPPO Pad mini` / `Fold8` 及模拟器）
- 在 Studio 上通过 `adb -s <serial>` 直接下发 `shell uiautomator dump`、`exec-out screencap -p`、`install -r`、`shell am start` 等后台指令，不碰宿主机键鼠。
- **D1956 自家测试包授权自动化**：遇到 `com.orbitapp.android*`（如 `.lab`）的首次 VPN 连接确认框（`VpnDialogs`）、通知权限框或 ColorOS `"继续安装"` 提示框，直接执行 `python3 computer.py grant-test-auth --pkg com.orbitapp.android.lab --serial <serial> --card TON-xxxx --agent <工位>` 自动放行，无需阻塞找负责人手点。
- 若 `dumpsys window` 检测到锁屏（`isKeyguardShowing=true`），立即止步，**严禁发 `KEYCODE_POWER / MENU / WAKEUP / swipe / locksettings / wm dismiss-keyguard` 动锁屏**（均被 `guard()` 拦截）。
- **横屏测试与必还原铁律**：
  - 需要测平板横屏布局时，用 `python3 computer.py rotate --to landscape --card TON-xxxx --agent <工位>` 自动记忆原方向并按实截宽高比确认转屏（不用找人手掰平板）；
  - **测试一结束，必须在收尾步骤执行 `python3 computer.py rotate --to restore --card TON-xxxx --agent <工位>` 将 `OPPO Pad mini` 还原回初始方向！**

### 6. `mac-vm`（旧 MBP / Studio 一次性干净 `Tart` 虚拟机）
- 凡涉及 macOS `.pkg` / `.dmg` 首次安装验收、管理员权限安装、LaunchAgents/LaunchDaemons 验证或需要纯净环境的实验，一律在 **一次性 `Tart` 干净虚拟机**内完成（每台宿主最多并发 2 台 VM，不碰宿主机环境）。
- 来宾内管理员安装与命令执行直接走 `tart exec <vm-name> sudo installer -pkg /path/to/OrbitApp.pkg -target /` 及来宾内截图/状态核验；按 **D1956**，隔离 Tart 来宾内部的本地网络、VPN 配置、`sudo` 与安装确认均允许在来宾内自动化完成（绝不触碰宿主机 `SecurityAgent`）。只清理本次创建的临时 VM；不销毁共享母版或其他任务使用的实例。

### 7. `mac-app`（Mac 本机后台无障碍验证）
- 仅当本机未锁屏、处于本地桌面会话（非纯远端 SSH 环境）且 `HIDIdleTime >= 180s` 时可运行。
- 使用 `agent-desktop` 无障碍命令（`launch`、`snapshot --app <App> -i`、`find`、`click @App:eN`、`set-value`、`toggle`），**严禁传 `--headed` 或任何 `mouse-* / hover / drag / double-click / key-*` 前台物理参数**。
- **只准操作本次任务自己启动的开发/测试构建应用**，严禁触碰机主或他人已打开的现成窗口，测完负责关闭自己启动的被测进程。

---

## 三、L3 代码级绝对禁区（任何情况永不触碰）

`computer.py` 内置 `NEVER_APP`、`PHYSICAL`、`UNLOCK`、`IOS_FORBID` 与 PowerShell `-EncodedCommand` 递归解码审查，以下红线严禁试探或绕过：
1. **严禁触碰聊天与社交软件**：微信（WeChat）、Discord、Telegram、Slack、Messages（信息）、WhatsApp、QQ、钉钉、飞书（Lark）。
2. **严禁触碰个人隐私、金融与凭证应用**：邮件（Mail / Outlook）、密码管理器与钥匙串（Keychain / 1Password / Bitwarden）、网银/券商/交易软件/支付宝/PayPal。
3. **严禁触碰宿主机系统设置与宿主机安全弹窗**：宿主机 `System Settings`（系统设置）、任何设备锁屏（`loginwindow` / `Keyguard`）、宿主机 `SecurityAgent`（macOS TCC 框）、宿主机 `consent.exe`（Windows UAC）、CAPTCHA 验证码、系统密码或真人个人账号密码框一律禁碰。（例外：**D1956** 明确批准对自家测试构建 `com.orbitapp.android*` 使用 `computer.py grant-test-auth` 自动处理测试机 VPN/通知/继续安装弹窗，以及在隔离 Tart 来宾 VM / 模拟器内部自动化处理测试授权。）
4. **唯一合规登录场景**：在模拟器、Tart 虚拟机或测试构建内，使用代码仓库提供的**专用测试账号**登录**我们自己开发的被测应用**，属常规自动化测试。
