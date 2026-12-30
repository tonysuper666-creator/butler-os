"use strict";
// Renders the logic page. The decisions come from logic-data.js, which core/decide.py produced.
(() => {
  const params = new URLSearchParams(location.search);
  const asked = params.get("lang");
  const zh = asked ? asked === "zh" : /^zh\b/i.test(navigator.language || "");
  const t = pair => pair[zh ? 0 : 1];
  const $ = id => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  };
  const STATE = {
    run: ["在跑", "Running"],
    part: ["部分", "Partial"],
    plan: ["计划", "Planned"],
  };
  const state = kind => el("span", "state " + kind, t(STATE[kind]));

  // Checked against both ROADMAP tables before publication. Replay is a subset of passes.
  const PROOF = { "ok": 15, "no": 1, "open": 11, "replay": 6 };

  const STATIONS = [
    { id: "step-capture", name: ["接收", "Capture"], who: ["管家", "Butler"], state: "run",
      done: ["原话写进账本，你当场收到回应。", "Your words are in the ledger and you have a reply."],
      fail: ["同步中断时报警，从其他入口补收。", "A broken sync raises an alarm, and missed words are collected by another route."],
      now: ["偶有延迟，也发现过长对话漏收。", "Entries sometimes lag, and a long conversation once lost a message."] },
    { id: "step-plan", name: ["规划", "Plan"], who: ["项目主管", "Project lead"], state: "run",
      done: ["写成任务：结果、证据、文件范围、前置条件、难度。", "The task states its result, evidence, files, prerequisites and difficulty."],
      fail: ["换另一位主管接着想，原话不用重说。", "Another lead takes over. You do not repeat yourself."],
      now: ["每天在用。好主意仍常来自和你聊天的主控。", "In daily use. Good ideas still often come from a chat model."] },
    { id: "step-dispatch", name: ["派单", "Dispatch"], who: ["程序", "Program"], state: "run",
      done: ["工位确认开工。只占位不算。", "The seat confirms it started. A reservation does not count."],
      fail: ["写明等待原因和解除条件，原因只有六种。", "The reason for waiting is recorded with what would end it. There are only six."],
      now: ["每天在用。", "In daily use."] },
    { id: "step-build", name: ["开发", "Build"], who: ["工位", "A seat"], state: "run",
      done: ["交回结果、提交、证据和未完成的部分。", "It hands back the result, commit, evidence and anything unfinished."],
      fail: ["第一次提高能力要求，第二次重新规划，再不成就停。", "First a higher ability bar, then a new plan, then a stop."],
      now: ["每天在用。", "In daily use."] },
    { id: "step-review", name: ["验收", "Review"], who: ["另一个工位", "Another seat"], state: "run",
      done: ["对同一提交逐条核对。没跑过的标「未验」。", "Every requirement is checked on that commit. Anything not run is marked untested."],
      fail: ["退回，写明哪一条、怎样复现。", "It goes back with the failing item and steps to reproduce."],
      now: ["每天在用。偶有重复验收，程序也还不逐条校验结论。", "In daily use. Some work is reviewed twice, and the program does not yet check each verdict separately."] },
    { id: "step-release", name: ["发布", "Release"], who: ["程序，指定签名人", "Program, named signers"], state: "part",
      done: ["从用户更新的渠道取回安装包，核对就是验过的那一个。", "The package fetched from the users’ update channel is the one that was tested."],
      fail: ["退回上一版。一个平台停住，其他平台继续。", "It rolls back. One blocked platform does not hold up the others."],
      now: ["四个平台都走通过。卡住时还可能要人接手。", "All four platforms have shipped this way. A stuck release can still need a person."] },
    { id: "step-verify", name: ["复核", "Verify"], who: ["项目主管", "Project lead"], state: "part",
      done: ["有证据说明原来的问题消失。", "There is evidence that the original problem is gone."],
      fail: ["回到规划，开下一件任务。", "Back to planning for another task."],
      now: ["多数只确认到渠道，还缺实际使用的证据。", "Most releases are confirmed only as far as the channel."] },
    { id: "step-continue", name: ["继续或停止", "Continue or stop"], who: ["项目主管", "Project lead"], state: "part",
      done: ["每条标准都有证据就停，即使还有额度。", "Once every criterion has evidence, work stops, even with quota left."],
      fail: ["任务都关闭、目标没达到，会唤醒主管开下一件。", "If every task is closed but the goal is unmet, the lead is woken to open the next one."],
      now: ["发现缺陷后能接着开任务。回放中，退回旧版本后主管能再次收到提醒。", "A defect can trigger the next task. In a replay, switching back to an older build alerted the lead again."] },
  ];

  // Condensed from docs/COMPARISON, where every statement about another project links to its source.
  const COMPARE = [
    { state: "part", q: ["怎样算完成", "What counts as done"],
      them: ["以合并为主要终点，或由工作流自行定义。", "Mostly a merge, or whatever the workflow defines."],
      us: ["从用户更新的渠道取回，核对就是验过的那一个，再确认原来的问题消失。", "Fetched from the channel users update from, matched to what was tested, and the original problem confirmed gone."] },
    { state: "part", q: ["任务全部关闭以后", "After every task closes"],
      them: ["通知完成、继续轮询，或由可选的看门狗、常设目标模式接着找下一件。", "A completion notice, more polling, or an optional watchdog or standing-objective mode that looks for more work."],
      us: ["目标带着验收标准，独立于任务。有缺口就开下一件，标准都有证据就停。", "The goal carries its own criteria, apart from its tasks. A gap opens the next one. Full evidence stops the work."] },
    { state: "run", q: ["派给谁", "Who gets the work"],
      them: ["由人或带队的模型指派，或按优先级和时间排队。", "A person or lead model assigns it, or it queues by priority and age."],
      us: ["先看是否合格，再看哪家额度富余，然后比较成本 ÷ 做成的机会。同样的事实，得到同样的决定。", "Ability decides who qualifies, then spare quota, then cost ÷ chance of success. The same facts give the same decision."] },
    { state: "run", q: ["额度怎样用", "How quota is used"],
      them: ["都读取额度或限流信息，多数在接近或达到上限时等待、停止或换账号。", "All read quota or rate-limit data. Most wait, stop or change account near or at the limit."],
      us: ["在多家供应商之间，按距重置的时间匀速使用。超前的让出，落后的先用。", "Use is spread evenly across providers over the time to each reset. Those ahead give way, those behind go first."] },
    { state: "run", q: ["独立验收", "Independent review"],
      them: ["可以配置，也可以关闭。", "It can be configured, and can be off."],
      us: ["经过派单程序的任务都要，没有关闭的开关。作者被排除，结论绑定提交。", "Required for every task that goes through dispatch, with no switch to turn it off. Authors are excluded and a verdict covers one commit."] },
    { state: "run", q: ["反复失败", "Repeated failure"],
      them: ["有的限次重试后上交，有的持续重试或退回原来的 agent。", "Some cap retries and escalate. Others keep retrying or return the work to the same agent."],
      us: ["两次失败就重新规划。同一问题被退回三次就停，换做法也照样计数。", "Two failures bring a new plan. The same problem rejected three times stops the task, whatever the approach."] },
  ];

  const RULES = [
    { state: "part", name: ["目标在任务之上", "Goals above tasks"], lines: [
      ["每个目标随时能回答八个问题：想要什么、做到哪里、凭什么、最大差距、下一步、谁负责、为什么没动、哪件事要你定。", "A goal can always answer eight questions: what we want, what is true, the evidence, the biggest gap, the next step, the owner, why it is not moving and what needs you."],
      ["事实变化才唤醒主管：你说了新话，任务完成或停住，版本发布，有人交来线索。", "Only new facts wake the lead: your words, a finished or stuck task, a release or a reported finding."],
      ["继续投入不值得，也是停止的理由。", "Diminishing returns are a reason to stop."]] },
    { state: "run", name: ["额度", "Quota"], lines: [
      ["每个额度池单独计算：剩余、重置时间、近期速度、短周期限制。", "Each pool is tracked separately: remaining quota, reset time, recent speed and short-window limits."],
      ["最强的模型留给困难任务，普通任务交给够用的模型。", "The strongest models are kept for hard work. Ordinary work goes to models that are good enough."],
      ["用到 95% 停止派单，余下的留给你。没有值得做的事，剩下也可以。", "Dispatch stops at 95% and the rest is yours. If nothing is worth doing, leftover quota is fine."]] },
    { state: "part", name: ["机器", "Machines"], lines: [
      ["能跑几件由实测的内存、处理器和磁盘决定，配置值只作上限。", "Measured memory, processor and disk decide how much runs, up to a configured limit."],
      ["测试设备一次给一件任务，不需要它的任务不跟着等。", "A test device serves one task at a time. Tasks that do not need it do not wait."],
      ["你使用机器时，团队让出资源。", "When you use a machine, the team gives way."]] },
    { state: "part", name: ["你的话", "Your words"], lines: [
      ["和谁说就由谁接。聊天不等于派活。", "Whoever you talk to takes it. A chat is not an order."],
      ["建任务时，应把你的原话列为第一条验收标准。", "When the team creates a task, it should list your exact words as the first acceptance criterion."],
      ["只有四种事问你：花新的钱、不能撤回、必须本人出面、改变大方向。", "Four things need you: new spending, no way back, you in person, or a change of direction."]] },
    { state: "part", name: ["规则与记忆", "Rules and memory"], lines: [
      ["每条规则只有一份正文。新规则注明取代了哪一条。", "Each rule has one authoritative text. A new rule names the one it replaces."],
      ["决定、偏好、随口的想法、AI 建议、已验证的事实分开保存。", "Decisions, preferences, passing ideas, AI suggestions and verified facts are kept apart."],
      ["你纠正一次，先判断该改程序、规则、模型选择，还是这件任务。", "One correction leads to one question: fix the program, the rule, the choice of model or only this task?"]] },
    { state: "part", name: ["主动发现机会", "Finding opportunities"], lines: [
      ["目标之内：有把握、独立验收通过，就修好发布，再告诉你。", "Inside a goal: sure and independently reviewed, it ships the fix and then tells you."],
      ["目标之外：只做调查。几个模型各自思考、互相反驳，值得的才问你一句。", "Beyond it: research only. Several models think apart and challenge each other, and only a good idea becomes a question."],
      ["你没有回应就放下，不设数量指标。", "No reply means it is dropped. There is no target number."]] },
    { state: "part", name: ["选择模型和技能", "Choosing models and skills"], lines: [
      ["新模型先看公开测试和真实案例，再从低风险任务试起。", "New models start from public benchmarks and real cases, then low-risk tasks."],
      ["公开成绩决定是否合格，自己的独立验收结果决定先后。", "Public results decide who qualifies. Our own reviewed results decide the order."],
      ["新技能要在相同任务上胜出，才替换旧的。", "A new skill replaces an old one only after winning on the same tasks."]] },
    { state: "part", name: ["自我改进的限度", "Limits on self-improvement"], lines: [
      ["阻断交付的故障优先，可有可无的探索最后。", "Faults that block delivery come first. Optional exploration comes last."],
      ["同一根因合成一件。同样的问题再次出现，就改结构。", "One root cause becomes one task. If a problem returns, the structure changes."],
      ["核心代码有行数上限，要加功能先简化。", "The core has a line limit. Adding a feature means simplifying first."]] },
    { state: "run", name: ["程序与模型分工", "Program and model"], lines: [
      ["程序负责时间、额度、冲突、凭据和是否已做过。", "The program handles time, quota, conflicts, proof and whether it was already done."],
      ["模型负责需求、取舍、方案和失败原因。", "Models handle needs, trade-offs, approaches and causes of failure."],
      ["事实没有变化，同一个问题不问第二遍。", "If no fact has changed, the same question is not asked twice."]] },
    { state: "part", name: ["发布", "Release"], lines: [
      ["合并、打包、上渠道、能更新、问题解决，各要各的证据。", "Merged, packaged, published, available and fixed each need their own evidence."],
      ["用户怎样更新，就怎样测试更新。", "Updates are tested the way users receive them."],
      ["换包就重验。发布前先准备好退回的办法。", "A new package is tested again. The way back is ready before release."]] },
    { state: "run", name: ["不可越过的边界", "Hard limits"], lines: [
      ["签名密钥、付费、删除用户数据，由两位非作者分别实测。", "Signing keys, payments and deleting user data need two non-authors, each running it."],
      ["被限流时等待或换供应商，不绕过限制。", "When rate-limited, it waits or changes provider. It does not evade the limit."],
      ["你叫停的事，换名字也不能重开。", "Something you stopped cannot be reopened under another name."]] },
    { state: "plan", name: ["可移植", "Portability"], lines: [
      ["不依赖某一家模型、某一台电脑或某一个任务平台。", "It does not depend on one model, one computer or one task platform."],
      ["只有几个普通模型也能运转，有更强的就用在关键处。", "It should work with a few ordinary models and use stronger ones where they matter most."],
      ["目前在一台机器上用模拟工位走通过整个流程。", "So far the full loop has run on one machine with simulated seats."]] },
  ];

  const DO = {
    start_build: ["派给 {seat} 开发", "{seat} builds it"], start_review: ["派给 {seat} 验收", "{seat} reviews it"],
    start_plan: ["由 {seat} 重新规划", "{seat} plans the next step"], release: ["{seat} 发布", "{seat} releases it"],
    merge: ["合并", "Merge"], finish: ["关闭任务", "Close the task"],
  };
  const HOLD = {
    BUSY: ["等待：前一步未完成", "Wait: something is in progress"], DEPENDS: ["等待：前置条件未完成", "Wait: a prerequisite is open"],
    NO_SEAT: ["等待：没有合适的空位", "Wait: no suitable seat is free"], NEEDS_OWNER: ["等待：由你决定", "Wait: your decision"],
    OWNER_STOPPED: ["停止：你已叫停", "Stopped by you"], KEEPS_FAILING: ["停止：交回主管", "Stopped: back to the lead"],
  };

  document.documentElement.lang = zh ? "zh-CN" : "en";
  document.title = t(["Butler OS · 完整逻辑", "Butler OS · The full logic"]);
  $("title").textContent = t(["从一句话，到问题真正解决", "From one sentence to a problem solved"]);
  $("intro").textContent = t(["Butler OS 的完整逻辑：每一步由谁负责，怎样算完成，没成怎么办，今天做到了哪里。",
    "The full logic of Butler OS: who owns each step, what counts as done, what happens when it fails, and how far it works today."]);
  $("loop-title").textContent = t(["完整流程", "The loop"]);
  $("trouble-title").textContent = t(["出问题时怎样处理", "When something goes wrong"]);
  $("trouble-lead").textContent = t(["场景是虚构的，决定由仓库里公开的派单程序实际算出。每次改代码都会重新核对。",
    "The scenes are fictional. The decisions were computed by the public dispatch program in this repository, and every code change checks them again."]);
  $("rules-title").textContent = t(["支撑流程的规则", "The rules behind it"]);
  $("rules-lead").textContent = t(["在跑：每天在用。部分：每天在用，仍有缺口。计划：只做过样品，或还没有动工。",
    "Running: used every day. Partial: in daily use, with known gaps. Planned: a prototype, or not started."]);
  $("note").textContent = t(["场景中的工位和任务均为虚构。状态截至 2026 年 12 月 29 日。", "The seats and jobs in the scenes are fictional. Status as of 29 December 2026."]);
  $("home").href = "index.html?lang=" + (zh ? "zh" : "en");

  const routes = new Map();
  for (const [hash, question] of [
    ["#goal", ["任务做完了，目标还差什么？", "All tasks done. What’s still missing?"]],
    ["#lost", ["连续三次中断，谁来接手？", "Who takes over after three interruptions?"]],
  ]) {
    const link = el("a", "", t(question));
    link.href = hash;
    // Following the current fragment again does not fire hashchange.
    link.addEventListener("click", event => {
      if (location.hash === hash && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        follow();
      }
    });
    $("examples").append(link);
  }
  for (const [href, label, inner] of [["#loop", ["流程", "Loop"], 1], ["#timing", ["实测", "Report"], 1], ["#compare", ["对比", "Compared"], 1], ["#trouble", ["异常", "Faults"], 1], ["#rules", ["规则", "Rules"], 1],
    [$("home").href, ["界面演示", "Demo"]]]) {
    const link = el("a", inner ? "inner" : "", t(label));
    if (inner) routes.set(href, null);
    link.href = href;
    $("nav").append(link);
  }

  const language = el("a", "", t(["English", "中文"]));
  $("nav").append(language);
  const viewPath = (lang, group, hash) => {
    const filter = group && group !== "all" ? "&group=" + group : "";
    return "logic.html?lang=" + lang + filter + (routes.has(hash) ? hash : "");
  };
  const syncLanguage = () => {
    const active = $("cohorts").querySelector('[aria-pressed="true"]')?.value;
    language.href = viewPath(zh ? "en" : "zh", active, location.hash);
  };

  // Groups stay fixed at hour four. Each row counts tasks [closed, withdrawn, with a run ID, verified starts].
  const WINDOWS = {"hours":[4,8,12,16,20,24],"verified":{"size":16,"rows":[[6,1,16,16],[7,1,16,16],[7,1,16,16],[8,2,16,16],[8,2,16,16],[8,2,16,16]]},"unknown":{"size":22,"rows":[[0,2,0,0],[0,3,0,0],[1,3,5,2],[3,3,5,2],[4,3,6,2],[7,3,10,2]]}};
  const groups = [WINDOWS.verified, WINDOWS.unknown];
  const groupSize = selected => selected.reduce((sum, group) => sum + group.size, 0);
  $("timing-date").textContent = t(["运行记录 · 2026 年 12 月 30 日", "Run report · 30 December 2026"]);
  $("cohort-label").textContent = t(["前 4 小时的开工记录", "Start records in the first 4 hours"]);
  $("timing-note").textContent = t([
    "每格一张卡，每行按状态重排。运行号说明平台接了单，核实开工还得对上开始时间。结单后仍要确认用户收到成果。",
    "Each mark is one task. Rows group tasks by status. A run ID confirms acceptance. A verified start needs a matching timestamp. Delivery requires separate evidence."
  ]);
  $("timing-question").textContent = t(["为什么第 12 小时的开工数变了？", "Why did the count for hour 12 change?"]);
  $("timing-answer").textContent = t([
    "12 月 29 日 17:01 UTC，5 张卡已经有运行号，18:16 汇总时仍缺开工时间。次日 04:14 复查，其中两张补回了开工记录，都在各自建单后 12 小时内。整批能核实开工的从 16 张增至 18 张，分组保持不变。",
    "Five tasks had run IDs at 17:01 UTC on 29 December but still lacked start times at 18:16. By 04:14 the next day, two had records showing they started within 12 hours of registration. That raised the total from 16 to 18. The groups stayed the same."
  ]);
  const filters = $("cohorts");
  function showGroup(button, selected) {
    for (const item of filters.children) item.setAttribute("aria-pressed", String(item === button));
    syncLanguage();
    const size = groupSize(selected);
    const counts = WINDOWS.hours.map((hour, i) => {
      const total = col => selected.reduce((sum, group) => sum + group.rows[i][col], 0);
      return { hour, closed: total(0), withdrawn: total(1), numbered: total(2), started: total(3) };
    });
    const last = counts.at(-1);
    $("timing-title").textContent = t([
      `满 ${last.hour} 小时，${size} 张中有 ${last.closed} 张结单`,
      `${last.closed} of ${size} tasks closed by hour ${last.hour}`
    ]);
    $("timing-lead").textContent = t({
      all: [
        "38 张卡在建单时都遇到了延迟。每张从确认建单起算。前 4 小时，16 张有开工记录，22 张缺记录。",
        "These 38 tasks faced registration delays. Each clock starts at confirmed registration. By hour 4, 16 had a recorded start and 22 lacked one."
      ],
      verified: [
        "这 16 张卡在确认建单后的 4 小时内有开工记录。每张都能对上任务、运行号和开始时间。",
        "Of the 38 tasks delayed at registration, these 16 had a verified start within 4 hours of registration. Each record includes a matching task, run ID and start time."
      ],
      unknown: [
        "这 22 张卡在确认建单后的 4 小时内缺开工记录。后来补到开始时间的卡仍留在这里。",
        "Of the 38 tasks delayed at registration, these 22 lacked a start record at hour 4. They stay in this group even if a start time arrives later."
      ]
    }[button.value]);
    const unconfirmed = last.numbered - last.started;
    if (unconfirmed) {
      const detail = document.createElement("strong");
      detail.textContent = t([
        `到第 ${last.hour} 小时，有 ${unconfirmed} 张拿到了运行号，但还缺可核实的开工时间。`,
        `At hour ${last.hour}, ${unconfirmed} ${unconfirmed === 1 ? "task had a run ID" : "tasks had run IDs"} without a verified start time.`
      ]);
      $("timing-lead").append(" ", detail);
    }
    const rows = counts.map(({ hour, closed, withdrawn, numbered, started }) => {
      const row = el("div", "observation");
      const heading = el("h3", "", t([`满 ${hour} 小时`, `After ${hour} hours`]));
      const receipts = el("p", "receipts", t([
        `有运行号 ${numbered} · 核实开工 ${started}`,
        `${numbered} with run IDs · ${started} verified starts`,
      ]));
      const marks = el("div", "marks"), breakdown = el("ul");
      marks.setAttribute("aria-hidden", "true");
      for (const [state, count, label] of [
        ["closed", closed, ["结单", "closed"]],
        ["unfinished", size - closed - withdrawn, ["未结", "open"]],
        ["withdrawn", withdrawn, ["撤下", "withdrawn"]],
      ]) {
        for (let j = 0; j < count; j++) marks.append(el("i", state));
        breakdown.append(el("li", state, t([`${label[0]} ${count}`, `${count} ${label[1]}`])));
      }
      row.append(heading, receipts, marks, breakdown);
      return row;
    });
    $("windows").replaceChildren(...rows);
  }
  const views = [
    ["all", ["全部", "All"], groups],
    ["verified", ["有记录", "Recorded"], [groups[0]]],
    ["unknown", ["缺记录", "Missing"], [groups[1]]],
  ];
  for (const [key, label, selected] of views) {
    const button = el("button", "", t(label) + " " + groupSize(selected));
    button.value = key;
    button.type = "button";
    button.setAttribute("aria-controls", "windows");
    button.addEventListener("click", () => {
      if (location.host) {
        history.replaceState(history.state, "", viewPath(zh ? "zh" : "en", key, "#timing"));
      }
      showGroup(button, selected);
    });
    filters.append(button);
  }
  function restoreGroup() {
    const group = new URLSearchParams(location.search).get("group");
    const index = Math.max(0, views.findIndex(([key]) => key === group));
    const button = filters.children[index];
    if (button.getAttribute("aria-pressed") !== "true") showGroup(button, views[index][2]);
  }
  restoreGroup();
  addEventListener("popstate", restoreGroup);

  const proof = $("proof");
  const total = PROOF.ok + PROOF.no + PROOF.open;
  proof.append(el("strong", "", t([`${total} 项独立验收`, `${total} independent checks`])),
    el("p", "", t(["2026 年 12 月 29 日 02:24（北京时间）", "29 December 2026 · 02:24 Beijing time"])));
  const gauge = el("div", "gauge");
  gauge.setAttribute("aria-hidden", "true");
  for (const [cls, n] of [["ok", PROOF.ok - PROOF.replay], ["ok replay", PROOF.replay], ["no", PROOF.no], ["", PROOF.open]]) {
    for (let i = 0; i < n; i++) gauge.append(el("i", cls));
  }
  const counts = el("dl");
  for (const [label, n] of [[["通过", "Passed"], PROOF.ok], [["没过", "Failed"], PROOF.no], [["缺证据", "No proof yet"], PROOF.open]]) {
    const item = el("div");
    item.append(el("dt", "", t(label)), el("dd", "", String(n)));
    counts.append(item);
  }
  const rechecks = el("details");
  rechecks.append(
    el("summary", "", t(["哪两项刚通过复验？", "Which two fixes passed the recheck?"])),
    el("p", "", t(["S01 · 依次上报 A、A、B、B、A，主管在第 1、3、5 次收到提醒，退回旧版时也没漏。",
      "S01 · We reported builds A, A, B, B, A. The lead received alerts on reports 1, 3 and 5, including the rollback."])),
    el("p", "", t(["S11 · 在办任务只补充消息来源，4 次都保留了原验收结果。另 6 次改了要求，团队都重新验收。",
      "S11 · Adding a source to an open task kept the review in all 4 replays. Changing the request triggered a new review in all 6 cases."])));
  proof.append(gauge, counts, el("p", "", t([
    `通过的 ${PROOF.ok} 项中，斜纹标出的 ${PROOF.replay} 项只在隔离环境或回放中验证。尚无全程无人代办的交付证据。`,
    `${PROOF.replay} of the ${PROOF.ok} passes (striped) rely on isolated tests or replays alone. Fully autonomous delivery remains unproven.`])), rechecks,
    el("p", "failure", t(["S03 没过。模拟中，验收时追加的路径没有传给开发者和独立验收者。",
      "S03 failed. In a simulation, a path added during review reached neither the developer nor the independent reviewer."])));
  $("gaps").textContent = t(["查看漏掉的条件和复验记录", "See the missing condition and replay results"]);

  // A tab click keeps the page in place. Only following a deep link jumps to its section.
  const tabs = (box, panel, items, label, show) => {
    const section = box.closest("section");
    box.setAttribute("aria-labelledby", section.getAttribute("aria-labelledby"));
    let selected = -1;
    const buttons = items.map((item, i) => {
      const button = el("button");
      button.type = "button";
      button.id = "tab-" + item.id;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", panel.id);
      label(button, item, i);
      button.addEventListener("click", () => select(i));
      routes.set("#" + item.id, () => {
        pick(i);
        button.focus({ preventScroll: true });
        section.scrollIntoView();
      });
      box.append(button);
      return button;
    });
    const reveal = () => {
      if (box.scrollWidth <= box.clientWidth) return;
      const bounds = box.getBoundingClientRect(), tab = buttons[selected].getBoundingClientRect();
      if (tab.left < bounds.left) box.scrollLeft += tab.left - bounds.left;
      else if (tab.right > bounds.right) box.scrollLeft += tab.right - bounds.right;
    };
    const pick = i => {
      const tab = buttons[i];
      if (selected !== i) {
        selected = i;
        buttons.forEach((b, n) => {
          b.setAttribute("aria-selected", String(n === i));
          b.tabIndex = n === i ? 0 : -1;
        });
        panel.setAttribute("aria-labelledby", tab.id);
        show(items[i], i);
      }
      if (box.contains(document.activeElement)) tab.focus({ preventScroll: true });
      reveal();
    };
    const select = i => {
      pick(i);
      history.replaceState(null, "", "#" + items[i].id);
      syncLanguage();
    };
    box.addEventListener("keydown", event => {
      const n = buttons.length;
      const prev = (selected + n - 1) % n, next = (selected + 1) % n;
      const index = { Home: 0, End: n - 1, ArrowRight: next, ArrowDown: next,
        ArrowLeft: prev, ArrowUp: prev }[event.key];
      if (!Number.isInteger(index)) return;
      event.preventDefault();
      select(index);
      buttons[index].scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    });
    if (!items.some(item => "#" + item.id === location.hash)) pick(0);
    return reveal;
  };

  tabs($("track"), $("station"), STATIONS, (button, s) => {
    button.dataset.state = s.state;
    button.append(el("b", "", t(s.name)), el("small", "", t(s.who)));
  }, (s, i) => {
    const list = el("dl");
    for (const [head, body] of [[["谁负责", "Owner"], s.who], [["怎样算完成", "Counts as done"], s.done], [["没成怎么办", "If it fails"], s.fail], [["现在做到哪", "Today"], s.now]]) {
      const item = el("div"), text = el("dd");
      if (body === s.now) text.append(state(s.state));
      text.append(t(body));
      item.append(el("dt", "", t(head)), text);
      list.append(item);
    }
    const back = el("p", "back");
    back.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.6-5.9M20 3v5h-5"/></svg>';
    back.append(i < 7 ? t(["岗位要求的是能力，不是某个模型或聊天窗口。每个岗位至少有两家能胜任。", "A role is defined by ability, not by a particular model or chat window. At least two providers can fill each one."])
      : t(["目标没有达到，就从规划再走一遍。", "While the goal is unmet, the loop starts again from planning."]));
    $("station").replaceChildren(list, back);
  });

  $("compare-title").textContent = t(["和同类项目比，不同在哪里", "How it differs from similar projects"]);
  $("compare-lead").textContent = t(["对照 Paperclip、Gas Town、Agent Orchestrator 和 Symphony 在固定提交上的代码与文档。只做静态阅读，没有安装运行。",
    "Compared with the code and documentation of Paperclip, Gas Town, Agent Orchestrator and Symphony at fixed commits. Static reading only; nothing was installed or run."]);
  const table = $("compare-table"), headRow = el("tr");
  for (const label of [["问题", "Question"], ["四个同类项目", "The four projects"], ["Butler OS", "Butler OS"]]) {
    const cell = el("th", "", t(label));
    cell.scope = "col";
    headRow.append(cell);
  }
  table.append(el("thead"), el("tbody"));
  table.tHead.append(headRow);
  for (const row of COMPARE) {
    const line = el("tr"), name = el("th", "", t(row.q)), mine = el("td", "", t(row.us));
    name.scope = "row";
    mine.append(" ", state(row.state));
    line.append(name, el("td", "", t(row.them)), mine);
    for (const cell of line.querySelectorAll("td")) {
      const label = el("span", "column-label", headRow.cells[cell.cellIndex].textContent);
      label.setAttribute("aria-hidden", "true");
      cell.prepend(label);
    }
    table.tBodies[0].append(line);
  }
  $("sources").textContent = t(["对比依据与各项目的长处", "Sources and strengths of each project"]);
  $("starts").textContent = t(["查看统计表和计时方法 ↗", "See the tables and timing method ↗"]);
  if (zh) {
    for (const id of ["gaps", "sources", "starts"]) $(id).href = $(id).href.replace(".md", ".zh-CN.md");
  }

  const scenes = window.LOGIC_SCENES, say = pair => pair[zh ? "zh" : "en"];
  const narrow = matchMedia("(max-width: 1020px)");
  const orient = () => $("picks").setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
  orient();

  const revealScene = tabs($("picks"), $("play"), scenes, (button, s) => { button.textContent = say(s.title); }, s => {
    const list = el("ol"), heads = el("div", "heads");
    heads.append(el("span", "", t(["事实", "Facts"])), el("span", "", t(["程序的决定", "The program decides"])));
    for (const row of s.rows) {
      const item = el("li"), decide = el("div", "decide");
      for (const step of row.steps) {
        const line = el("div", "row");
        if (row.steps.length > 1) line.append(el("span", "job", step.work));
        const kind = step.hold ? (/STOPPED|FAILING/.test(step.hold) ? "stop" : "wait") : /merge|finish/.test(step.do) ? "done" : "";
        line.append(el("span", "do " + kind, t(step.hold ? HOLD[step.hold] : DO[step.do]).replace("{seat}", step.seat)));
        if (step.need) line.append(el("span", "fall", t(["降档：要 {n} 分，只有 {g} 分", "Downgrade: {n} needed, {g} found"]).replace("{n}", step.need).replace("{g}", step.got)));
        decide.append(line);
      }
      if (!row.steps.length) decide.append(el("span", "do done", t(["不派单", "Nothing to assign"])));
      decide.append(el("p", "", say(row.note)));
      item.append(el("p", "fact", say(row.fact)), decide);
      list.append(item);
    }
    $("play").replaceChildren(el("h3", "", say(s.title)), el("p", "", say(s.lead)), heads, list);
  });

  narrow.addEventListener("change", () => {
    orient();
    revealScene();
  });

  for (const rule of RULES) {
    const card = el("article"), head = el("h3", "", t(rule.name)), list = el("ul");
    head.append(state(rule.state));
    for (const line of rule.lines) list.append(el("li", "", t(line)));
    card.append(head, list);
    $("rule-list").append(card);
  }
  const follow = () => {
    syncLanguage();
    routes.get(location.hash)?.();
  };
  addEventListener("hashchange", follow);
  follow();
})();
