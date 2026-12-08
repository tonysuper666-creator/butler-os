# 事件监听（源码归档）

Multica 上一有动静（建卡、改状态、评论、任务结束），几秒内叫醒调度核心跑一轮，不用等五分钟定时。只是提示，不是第二个派单器：派不派、派给谁全由 `fleet/dispatch_shadow.py` 决定。

| 文件 | 做什么 |
| --- | --- |
| `ai-channel-watch-events.mjs` | 常驻进程（LaunchAgent `com.tony.ai-channel-watch`）。连 Multica 的实时通道，把事件攒成一批交给下面的脚本；每 10 分钟另跑一次通道体检 |
| `ai-channel-watch` | 通道值守：各厂商登录和额度体检、写额度分配表；收到事件批次时核对后调用调度核心（`--event`） |
| `install.sh` | 把这两个文件装到 `~/.local/bin` 并重启监听，旧的留一份 `.before-时间` |

**改动流程**：只改仓库里这一份 → 提交 → 在 Studio 上跑 `fleet/listener/install.sh`。装着的版本和仓库不一致时，调度核心每轮会在系统页的「故障」里报出来。

**编号不进仓库**：工作区、项目、autopilot 的编号和工作区短名放在 Studio 本机的 `~/.config/butler/ids.json`（权限 600），两个脚本和调度核心都从那里读。换机器时把这个文件带过去。

**回滚**：`~/.local/bin/` 下的 `.before-时间` 文件改回原名，`launchctl kickstart -k gui/$(id -u)/com.tony.ai-channel-watch`。

**确认在工作**：`~/.local/state/ai-channel-watch/launchd.err.log` 里有 `workspace realtime authenticated`，之后每有事件出现一行 `dispatch hint batch=N action=core`；`~/.local/state/dispatch-shadow/core.log` 里对应出现 `core round ok (event)`。
