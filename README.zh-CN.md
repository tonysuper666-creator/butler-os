<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit"><img src="./docs/images/butler-os.svg" width="100%" alt="Butler OS"></a>
</p>

<p align="center"><strong>你说一句需求，AI 团队拆任务、动手做，再换人验。</strong></p>

<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit"><strong>打开演示</strong></a> · <a href="#现在做到哪了">进展</a> · <a href="./docs/ARCHITECTURE.zh-CN.md">架构</a> · <a href="./README.md"><strong>English</strong></a>
</p>

Butler OS 把不同模型和多台电脑组织成一支开发团队。项目主管把目标拆成任务，程序找出有空、能做、有合适机器的 AI，做完交给另一位 AI 验收。关掉聊天窗口，任务和进度都还在。

**两张照片，同一个文件名。** [打开「拾光」演示](https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit)，选「保留两份」并确认。等你决定的事少了一件，团队还欠一次 Windows 实测，得证明两张原图都在。

<a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#cockpit">
  <picture>
    <source media="(max-width: 640px)" srcset="./docs/images/decision-zh.png">
    <img src="./docs/images/daybook-zh.png" width="100%" alt="打开 Butler OS 演示，选择怎样处理两张同名照片。">
  </picture>
</a>

<p align="center">
  <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#workspace">看对话</a> · <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#project-daybook">跟进项目</a> · <a href="https://tonysuper666-creator.github.io/butler-os/?lang=zh#outcomes">看成果</a>
</p>

「拾光」是虚构的相册应用。演示采用预设回复，数据只在当前页面生效，刷新即可重来。仓库公开了设计和一版能运行的派单程序，完整服务仍在内部使用。

## 现在做到哪了

**2026 年 12 月 28 日** · 派单、独立验收、发布交接已经在运行。**整夜无人干预的交付还没通过验证。** 我们要看到你随口提一个需求，关掉所有主控窗口一整晚，中间没人催单或补做，第二天就能用上成果。

我们跟踪了 **156 件工程任务**，每件从建立起观察四小时。下表逐行缩小范围。

| 核实到了哪一步 | 件数 |
|:---|---:|
| 在主干上找到了对应改动 | **96** |
| 其中，独立验收通过的正是合入的那一版 | **95** |
| 其中，四小时内也已结单 | **84** |

结单以后，用户可能还要等更新。这批任务里也有主控帮过忙的。[统计方法](./docs/UPDATES.zh-CN.md#dec-28) · [还差哪些验证](./docs/ROADMAP.zh-CN.md)

## 一圈怎么转

| 谁来做 | 要回答的问题 |
|:---|:---|
| 你 | 两张同名照片，默认怎么处理？ |
| 项目主管 | 离你要的效果还差什么？怎么证明做到了？ |
| 派单程序 | 哪个工位有合适的工具、权限、额度和机器？ |
| 开发 | 怎样让两张照片都留下，原图也不被改动？ |
| 独立验收 | 重新打开相册，两张照片还在吗？内容跟原图一致吗？ |
| 发布 | 验过的版本到指定渠道了吗？哪些操作还需要专人授权？ |

新需求、测试结果或目标缺口都可能叫醒主管。目标已经达到时，队列空着就对了。

## 为什么有空闲的 AI，还要排队

四件活都能开工。Mac 上有两个 AI，各自都能接两件，但**这台电脑总共只能再跑两件**。Windows 上的 AI 还能接一件。于是先开三件，第四件等着。即使 Mac 上另一个 AI 还空着，也不能把这台电脑的余量再算一遍。

[看这条测试](./core/tests/test_decide.py#L1016-L1023) · [看程序怎样安排一轮工作](./core/decide.py#L453)

### 额度怎么用

程序先看谁能做，再权衡一次做成的把握、成本和离额度重置还有多久。一家用完，就找其他符合条件的工位接手。渠道没连上，不能据此说模型做不了。换了人，原有的发布权限要求也不变。

<details>
<summary>展开看运行面板的总览、对话和额度页</summary>

下面是运行面板的界面，填入了虚构数据。上面的交互演示使用独立的演示界面。

![总览里能看到等你定的事、近期成果和机器余量](./docs/images/panel-overview-zh.png)
![对话旁边可以跟进当前工作](./docs/images/panel-current-work-zh.png)
![按订阅查看已用额度与重置时间](./docs/images/panel-quota-zh.png)

</details>

## 参考实现

公开的 **12 月 24 日快照**只负责算下一步。给它同一组完整事实，就会得到同样的决定，或同样的等待原因。程序做决定时不联网，不读时钟，也不需要模型账号。

[数据模型](./core/model.py) · [派单逻辑](./core/decide.py) · [119 项测试](./core/tests/test_decide.py) · [持续集成结果](https://github.com/tonysuper666-creator/butler-os/actions/workflows/ci.yml)

```sh
python3 -B -m unittest discover -s core/tests -k full_machine -v
python3 -B -m unittest discover -s core/tests
```

## 文档

[系统架构](./docs/ARCHITECTURE.zh-CN.md) · [设计取舍](./docs/DESIGN-DECISIONS.zh-CN.md) · [路线图](./docs/ROADMAP.zh-CN.md) · [更新记录](./docs/UPDATES.zh-CN.md)

如发现文档或演示有误，可用示例数据在 [GitHub Issues](https://github.com/tonysuper666-creator/butler-os/issues) 说明复现步骤。请勿上传私人日志。

[保留所有权利](./LICENSE) · 公开展示与留档。
