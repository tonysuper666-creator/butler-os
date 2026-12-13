<h1 align="center">Butler</h1>

<p align="center">让不同机器上的 AI 一起开发软件。谁在做、哪一版测过、离发布还差什么，都能在这里查到。</p>

<p align="center">
  <strong><a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh">打开演示 ↗</a></strong>　 · 　<a href="./docs/FIVE-CHANGES.zh-CN.md">后端新进展</a>　 · 　<a href="./docs/ARCHITECTURE.zh-CN.md">架构</a>　 · 　<a href="./docs/DESIGN-DECISIONS.zh-CN.md">设计取舍</a>　 · 　<a href="./README.md">English</a>
</p>

![Butler 里 Aurora 的断盘恢复报告和等待决定的 Windows 同名照片问题](./docs/images/butler-hero-zh.png)

*拾光为虚构产品，仅作演示。如有雷同，纯属巧合。*

**这次更新**　[手机离线时怎么接着做](#测试机离线了哪些工作还能继续) · [复现一次交接](#在公开代码里追踪一次交接) · [按实际交付看模型用量](./docs/FIVE-CHANGES.zh-CN.md#04-额度与资源调度)

## 两张照片，一个文件名

演示里，四个 AI 正在为相册应用「拾光」准备 2.0 版。两台相机拍了不同的照片，文件名恰好都叫 `IMG_001.jpg`。Vale 问你，Windows 端默认保留两份，还是每次手动选择？你选了「保留两份」。**这项验收能打勾了吗？**

规则定下来了。还得把两张照片都导进去，逐一核对，确认哪张原图都没被覆盖。

1. 打开[在线演示](https://tonysuper666-creator.github.io/butler-os/?lang=zh)，在「当前工作」的「待我决定」里找到 Vale 提出的 Windows 同名照片问题。展开「状态依据」可以看到工单号 DAY-27。点「查看并决定」，选「保留两份」，再点「确定：保留两份」。
2. 留在当前标签页，打开「项目」里的 Windows。这一端仍然待补证据，整版进度停在 **5/9**。
3. 回「对话」读 Aurora 的测试记录。120 张照片全部改名再导入，新增了 0 张。这里测的恰好是相反的情况，**同一张照片用了不同的名字**。

演示数据和回复均为预设，操作只在当前页面生效，不会调用模型或向真实机器派单。刷新页面即可重来。

![拾光 2.0 项目页分别列出 iOS、Android、macOS 和 Windows 的验收进度](./docs/images/butler-project-zh.png)

## 2.0 还差什么

在[项目页](https://tonysuper666-creator.github.io/butler-os/?lang=zh#warroom)切换平台，可以查到每一端已经测过什么、还缺什么。

| 平台 | 目前的结果 |
| --- | --- |
| iOS | 重新打开相册，实况照片仍能正常播放。 |
| Android | 离线导入已通过。省电模式的日志到锁屏就断了，还不知道后台导入有没有继续。 |
| macOS | 前三轮都在第 60 张存好后拔盘，接回去从第 61 张继续。最后一轮要在写到一半时断开。 |
| Windows | 还要拿两张同名照片试一遍，确认两份原图都在。 |

两个图库各有 120 张照片，留下来的却可能是不同的照片。因此，Iris 在 **DAY-28** 里还得逐组核对四端把哪些照片判成了重复。这项检查在整个版本里只计一次。

**Windows 这一项怎样才算通过？** 先导入这两张照片，分别打开，逐一比对原图。再导入一次，两张原图都应该还在，也没有多出副本。确认无误后，验收人才能给这版 Windows 安装包记上「通过」。Android、macOS 和四端对照还缺各自的证据。

## 在手机上跟进一次构建

用手机浏览器打开 Butler，就能从对话里读到测试结果，去项目页看其他端的进度，再打开报告查细节。

<img src="./docs/images/butler-mobile-zh.png" width="100%" alt="在手机浏览器里看对话、分端验收进度和项目文件">

## 测试机离线了，哪些工作还能继续？

假设手机上的导出页面把文件名截掉了。任务明确允许离线开发时，开发者可以先修布局。等手机可用，验收人还要在真机上检查。如果中途换了安装包，之前的测试结果只对当时测过的文件有效。

![拾光示例。构建 42 已通过真机验收，构建 43 更换了安装包，仍待复测。](./docs/images/build-handoff-zh.svg)

[继续看交接过程](./docs/FIVE-CHANGES.zh-CN.md)，了解下一个 AI 能拿到哪些记录，以及为什么一份八小时报告要分开统计派单、执行结束和验收通过。

## 在公开代码里追踪一次交接

假设一个 AI 刚交了测试结果，所在的机器就离线了。重新派人之前，我会先查清楚这份结果对应哪一次执行。读公开代码时，可以从这三处入手。

- **谁还在做这件事？** [派单记录](./fleet/core_store.py)保存任务的执行者。[调度测试](./fleet/tests/test_core.py)会检查调度器重启后，能否拦住对同一任务的重复派单。
- **这条回复属于哪一次执行？** [回执核对](./fleet/beads.py)中的 `bound_receipts` 会比对工单、触发执行的消息、回复人和时间。新一轮缺的结果，不能拿上一次的通过记录来补。
- **谁来复核？** 在这个公开版本中，[调度器](./fleet/dispatch_shadow.py)的 `qa_author_vendors` 先查参与开发的模型来自哪些厂商，再选另一家厂商的模型复核。

**在本地复现交接。** 已获授权的维护者可以在仓库根目录用 Python 3.12 运行[交接测试](./fleet/tests/test_beads.py)。测试使用内存数据库，无需调用模型。

```sh
python -B -m unittest discover -s fleet/tests -p test_beads.py
```

运行成功会显示 `OK`。交接测试先确认原任务仍在执行期限内时，第二个 AI 不能抢占。期限届满后，接手者可以读到已保存的代码版本和下一步。另一项测试检查普通笔记随时间降低优先级时，长期决定能否保留原有优先级。

[设计问答](./docs/DESIGN-DECISIONS.zh-CN.md)讲了怎样处理追问和临时改主意的情况。[五项后端改造](./docs/FIVE-CHANGES.zh-CN.md)还介绍了如何根据实际验收结果、耗时和用量比较推理档位。

## 公开仓库里有什么

这里公开了 Butler 的部分参考实现，包括[网页界面](./public/)、[Node.js 服务端](./server.mjs)、[会话中继](./sync/relay_common.py)和[调度模块](./fleet/dispatch_shadow.py)。[在线演示](./site/showcase/)使用新版界面。[发布前检查](./scripts/check-showcase.mjs)将 Pages 的发布范围限定为五个静态文件。设计文档还涉及我在私有环境里运行的部分功能，公开代码没有全部收录。仓库不含实际对话、主机访问权限或线上运行中的服务。

### 供已获授权的维护者本地预览

取得书面许可并已有本地代码后，可在仓库根目录用 Node.js 22 运行以下命令。[本地预览](./preview_mock.mjs)只用内置模块，自带另一套示例数据，与在线的拾光演示有所不同。

```sh
node preview_mock.mjs
```

打开[本地中文面板](http://127.0.0.1:18090/?lang=zh)。需要英文示例时，在启动前设置环境变量 `PREVIEW_LANG=en`。验证方法见[检查脚本](./tools/pre_pr_check.py)和[持续集成流程](./.github/workflows/ci.yml)。

发现演示或文档有误，欢迎在 [GitHub Issues](https://github.com/tonysuper666-creator/butler-os/issues) 写明页面、语言和复现步骤。请使用示例数据，避免贴出私人日志或凭据。

**保留所有权利。** 可以在 GitHub 上阅读代码、参考思路独立设计自己的工具。复制、再分发、制作衍生作品、商用或公司内部使用均须事先取得书面许可。详见[许可声明](./LICENSE)。
