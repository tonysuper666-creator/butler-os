#!/usr/bin/env node
// 本地视觉预览启动脚本（加载真实感 Mock 数据，供四视口 agent-browser 自查）
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PREVIEW_PORT || 18090);
const HOST = process.env.PREVIEW_HOST || "127.0.0.1";
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "butler-v3-preview-"));
const tokenFile = path.join(tmpDir, "multica-token");
const secretFile = path.join(tmpDir, "session-secret");
const ingestFile = path.join(tmpDir, "ingest-secret");
const dataDir = path.join(tmpDir, "data");
const secret = "preview-session-secret";
const ingestSecret = "preview-ingest-secret";
fs.writeFileSync(tokenFile, "preview-token");
fs.writeFileSync(secretFile, secret);
fs.writeFileSync(ingestFile, ingestSecret);
fs.mkdirSync(dataDir, { recursive: true });

// 预置 2 台已登录设备，方便直接带 Cookie 进首页，同时保留 /login.html 独立验收
const sid1 = "preview-sid-main-001";
const sid2 = "preview-sid-fold-002";
fs.writeFileSync(path.join(dataDir, "sessions.json"), JSON.stringify({
  [sid1]: { created: Date.now() - 86400e3, last: Date.now(), ua: "Macintosh Chrome", name: "MacBook Pro · Chrome", approvedBy: "Telegram 登录确认" },
  [sid2]: { created: Date.now() - 172800e3, last: Date.now() - 600e3, ua: "Mobile Safari", name: "手机浏览器", approvedBy: "已登录设备" },
}));

const EN_MODE = process.env.PREVIEW_LANG === "en";
const now = Date.now();
const iso = (minAgo) => new Date(now - minAgo * 60e3).toISOString();

const mockIssues = [
  {
    id: "ask-1", identifier: "TASK-412",
    title: EN_MODE ? "2.0 Release Candidate Rollout Channel" : "桌面与移动端 2.0 候选包发布方式确认",
    status: "blocked",
    assignee_id: "ag-release", updated_at: iso(14),
    metadata: {
      ask: JSON.stringify(EN_MODE ? {
        q: "All 4 platforms passed integration tests and cross-vendor QA. Publish to the main update manifest tonight, or push to internal beta first?",
        why: "PR #412 is merged and artifact SHA-256 hashes match across build hosts.",
        options: ["Publish release update now", "Internal beta group first", "Roll out tomorrow morning"],
        recommend: 0,
      } : {
        q: "四端回归测试和异厂 QA 已经全部通过，今晚是直接发正式更新清单，还是先推内部测试组？",
        why: "PR #412 合并后构建产物 SHA-256 已核对一致，随时可以推送。",
        options: ["直接发正式更新", "先推内部测试组", "明早统一发"],
        recommend: 0,
      }),
    },
  },
  {
    id: "do-1", identifier: "TASK-397",
    title: EN_MODE ? "Self-hosted macOS runner end-to-end sandbox suite" : "本地自托管构建机端到端集成测试回归",
    status: "in_progress",
    assignee_id: "ag-astram", updated_at: iso(5),
    metadata: { progress: EN_MODE ? "4/5 Seatbelt sandbox checks" : "4/5 验证沙箱隔离" },
  },
  {
    id: "do-2", identifier: "TASK-470",
    title: EN_MODE ? "Windows ARM64 background UIA regression (no focus steal)" : "Windows ARM64 测试机后台无焦点界面回归",
    status: "in_progress",
    assignee_id: "ag-grok", updated_at: iso(9),
    metadata: { progress: EN_MODE ? "65% offscreen PrintWindow diff" : "65% UIA 离屏截图核对中" },
  },
  {
    id: "camp-1", identifier: "TASK-233",
    title: EN_MODE ? "Windows x64 & ARM64 in-place MSI upgrade verification" : "Windows x64 与 ARM64 安装包原地升级验证",
    status: "in_review",
    assignee_id: "ag-sonnetw", updated_at: iso(22),
    metadata: { progress: EN_MODE ? "90% PR #414 cross-vendor QA" : "90% PR #414 异厂 QA 验收中" },
  },
  {
    id: "done-1", identifier: "TASK-473",
    title: EN_MODE ? "Fix narrow-viewport status bar text wrapping" : "修复窄屏分栏下状态栏文字折行挤压问题",
    status: "done",
    assignee_id: "ag-astras", updated_at: iso(40), metadata: {},
  },
  {
    id: "done-2", identifier: "TASK-331",
    title: EN_MODE ? "Linux Tart VM base image build & cache warm-up (54s)" : "Linux 测试虚拟机基础镜像构建与缓存预热（54 秒）",
    status: "done",
    assignee_id: "ag-arch", updated_at: iso(110), metadata: {},
  },
  {
    id: "done-3", identifier: "TASK-464",
    title: EN_MODE ? "Critical-path dependency graph scheduler (PR #27)" : "调度脚本按完整依赖图排关键路径（PR #27）",
    status: "done",
    assignee_id: "ag-qaw", updated_at: iso(240), metadata: {},
  },
  {
    id: "chat-1", identifier: "CHAT-101", title: EN_MODE ? "Tonight's 2.0 release & local CI cutover" : "今晚发版进度与自托管构建切换", status: "backlog",
    project_id: "proj-chat", assignee_id: "ag-mika", updated_at: iso(3), last_activity_at: iso(3), metadata: { kind: "chat" },
  },
  {
    id: "chat-2", identifier: "CHAT-102", title: EN_MODE ? "Reconnect timeout edge-case review" : "网络断开重连边界条件复核", status: "backlog",
    project_id: "proj-chat", assignee_id: "ag-mika", updated_at: iso(45), last_activity_at: iso(45), metadata: { kind: "chat" },
  },
  {
    id: "card-2451", identifier: "TON-2451", title: "会话卡 · newmbp", status: "in_progress",
    assignee_id: "ag-arch", updated_at: iso(2), metadata: {},
  },
];

const mockComments = {
  "chat-1": [
    { id: "m1", author_type: "member", content: "今天几条主线有没有卡着等我的？", created_at: iso(18), attachments: [] },
    { id: "m2", author_type: "agent", author_id: "ag-mika", content: "目前只有 **1 件事** 需要你确认：2.0 候选包今晚直接发正式更新还是先推内部测试组。\n\n另外两条线都在自动跑：\n- **本地构建机**：`PR #413` 9/9 测试全过，正在跑沙箱回归\n- **Windows 双架构**：x64 和 ARM64 两台测试机均已跑通，`PR #414` 正在异厂验收", created_at: iso(16), attachments: [] },
    { id: "m3", author_type: "member", content: "好，顺便把本月 GitHub Actions 用量盯一下，常规构建尽量放本地机器跑。", created_at: iso(6), attachments: [] },
    { id: "m4", author_type: "agent", author_id: "ag-mika", content: "明白。本月云端构建目前用了 **$21.7 / $50**，今晚切流完成后日常单测和打包都会落到本地机器执行。", created_at: iso(3), attachments: [] },
  ],
  "chat-2": [
    { id: "m21", author_type: "agent", author_id: "ag-mika", content: "`Builder-Sonnet-W` 已提交 PR #414 修复超时回退边界，已派给不同厂商的 QA 工位复核。", created_at: iso(45), attachments: [] },
  ],
};

const boardIssue = {
  id: "board", identifier: "TON-740", title: "通道板", status: "backlog",
  metadata: {
    channel_board: "1",
    "channel.claude": JSON.stringify({ status: "ok" }),
    "channel.codex": JSON.stringify({ status: "ok" }),
    "channel.grok": JSON.stringify({ status: "ok" }),
    "channel.antigravity": JSON.stringify({ status: "ok" }),
    "channel.codebuddy": JSON.stringify({ status: "quota_exhausted", retry_after: "2026-12-10T00:00:00Z" }),
    "channel.quota": JSON.stringify({
      as_of: "12-06 00:34",
      rows: [
        { id: "grok", name: "Grok", group: "本周额度", used_pct: 8.0, level: "underuse", detail: "GrokBuild 7%、GrokBot 1% · 剩 127.6 小时", reset: "12-11 08:09", login: "ok" },
        { id: "claude-7d", name: "Claude Code", group: "7 日", used_pct: 22.0, level: "ok", detail: "Max 20x · 剩 146 小时", reset: "12-12 02:59", login: "ok" },
        { id: "codex", name: "Codex", group: "周额度", used_pct: 56.0, level: "ok", detail: "剩 111 小时", reset: "12-10 15:57", login: "ok" },
        {
          id: "agy", name: "Antigravity", group: "Gemini 每周", used_pct: 60.6, level: "ok", login: "ok",
          items: [
            { name: "Gemini", group: "每周", window: "weekly", used_pct: 60.6, level: "ok", detail: "剩 39% · 62 小时后重置", reset: "12-08 14:07" },
            { name: "Gemini", group: "5 小时", window: "5h", used_pct: 10.9, level: "ok", detail: "剩 89% · 1.2 小时后重置", reset: "12-06 01:45" },
            { name: "Claude / GPT", group: "每周", window: "weekly", used_pct: 0.0, level: "ok", detail: "剩 100%", reset: "01-01 08:00" },
          ],
        },
        { id: "codebuddy", name: "CodeBuddy", group: "每月10日", used_pct: 101.2, level: "exhausted", detail: "已用 50581 / 50000", reset: "12-10 00:00", login: "ok" },
      ],
    }),
    "channel.allocation": JSON.stringify({
      agents: [
        { id: "Grok", hours_left: 127.7 },
        { id: "Claude", hours_left: 146.6 },
        { id: "Codex", hours_left: 111.5 },
        { id: "Gemini", hours_left: 61.7 },
      ],
    }),
    "coach.api-spend": JSON.stringify({ detail: "Anthropic API 本月已用 $0.01（赠额保护 $200）；OpenAI $0.00（$500）" }),
  },
};

const mcServer = http.createServer(async (req, res) => {
  const u = new URL(req.url, "http://127.0.0.1");
  const p = u.pathname;
  const json = (o) => { res.writeHead(200, { "content-type": "application/json" }); res.end(JSON.stringify(o)); };
  if (p === "/api/agents") {
    return json([
      { id: "ag-mika", name: "Mika-Sol", model: "gpt-6.2-sol" },
      { id: "ag-fable", name: "Sage-Fable", model: "claude-fable-5-2" },
      { id: "ag-arch", name: "Architect-Opus", model: "claude-opus-5-5" },
      { id: "ag-release", name: "Release-Opus", model: "claude-opus-5-5" },
      { id: "ag-astram", name: "Builder-Astra-M", model: "gpt-6.2-astra" },
      { id: "ag-astras", name: "Builder-Astra-S", model: "gpt-6.2-astra" },
      { id: "ag-sonnetw", name: "Builder-Sonnet-W", model: "claude-sonnet-5-5" },
      { id: "ag-grok", name: "Draft-Grok", model: "grok-4.7" },
      { id: "ag-qaw", name: "QA-Neon-W", model: "gemini-4-neon-high" },
    ]);
  }
  if (p === "/api/runtimes") return json([{ provider: "claude", runtime_mode: "local", status: "online" }, { provider: "codex", runtime_mode: "local", status: "online" }]);
  if (p === "/api/issues/TON-740") return json(boardIssue);
  if (p === "/api/issues/TON-2776") return json({ id: "quota", identifier: "TON-2776", title: "额度显示板", status: "backlog",
    metadata: { quota_board: true, "channel.quota": boardIssue.metadata["channel.quota"] } });
  if (p === "/api/issues/TON-2210") return json({ id: "prod", metadata: {} });
  if (p === "/api/issues/TON-2451") return json(mockIssues.find((i) => i.identifier === "TON-2451"));
  if (p === "/api/issues") {
    const st = u.searchParams.get("status");
    const pid = u.searchParams.get("project_id");
    let list = mockIssues;
    if (st) list = list.filter((i) => i.status === st);
    if (pid) list = list.filter((i) => i.project_id === pid);
    return json({ issues: list });
  }
  let m;
  if ((m = p.match(/^\/api\/agents\/([\w-]+)\/tasks$/))) {
    if (m[1] === "ag-astram") return json([{ id: "t1", agent_id: "ag-astram", issue_id: "do-1", status: "running", started_at: iso(11), created_at: iso(12) }]);
    if (m[1] === "ag-grok") return json([{ id: "t2", agent_id: "ag-grok", issue_id: "do-2", status: "running", started_at: iso(7), created_at: iso(8) }]);
    return json([]);
  }
  if (p.endsWith("/task-runs")) return json([]);
  if (p.endsWith("/active-task")) return json({ tasks: [] });
  if ((m = p.match(/^\/api\/issues\/([\w-]+)\/comments$/))) return json(mockComments[m[1]] || []);
  if ((m = p.match(/^\/api\/issues\/([\w-]+)$/))) return json(mockIssues.find((i) => i.id === m[1] || i.identifier === m[1]) || {});
  return json({ ok: true });
});

mcServer.listen(0, "127.0.0.1", async () => {
  const mcPort = mcServer.address().port;
  const cookieSig = crypto.createHmac("sha256", secret).update(sid1).digest("base64url");
  const demoCookie = `bsid=${sid1}.${cookieSig}`;

  // Grab an ephemeral backend port for server.mjs; expose PORT with automatic mock session cookie injection
  const probe = http.createServer();
  await new Promise((r) => probe.listen(0, "127.0.0.1", r));
  const backendPort = probe.address().port;
  await new Promise((r) => probe.close(r));

  const child = spawn(process.execPath, [path.join(ROOT, "server.mjs")], {
    env: {
      ...process.env,
      BUTLER_HOST: "127.0.0.1",
      BUTLER_PORT: String(backendPort),
      BUTLER_PUBLIC_URL: `http://${HOST}:${PORT}`,
      MULTICA_API: `http://127.0.0.1:${mcPort}`,
      MULTICA_TOKEN_FILE: tokenFile,
      SESSION_SECRET_FILE: secretFile,
      INGEST_SECRET_FILE: ingestFile,
      DATA_DIR: dataDir,
      CHAT_PROJECT_ID: "proj-chat",
      INSECURE_COOKIE: "1",
      NOTIFY_DRY_RUN: "1",
    },
    stdio: "inherit",
  });

  const backendBase = `http://127.0.0.1:${backendPort}`;
  for (let i = 0; i < 40; i++) {
    try { if ((await fetch(`${backendBase}/health`)).ok) break; } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }

  const proxy = http.createServer((req, res) => {
    const headers = { ...req.headers, host: `${HOST}:${PORT}` };
    if (!String(headers.cookie || "").includes("bsid=") && !String(req.url || "").startsWith("/login")) {
      headers.cookie = headers.cookie ? `${headers.cookie}; ${demoCookie}` : demoCookie;
    }
    const up = http.request({ host: "127.0.0.1", port: backendPort, method: req.method, path: req.url, headers }, (upRes) => {
      const outHeaders = { ...upRes.headers };
      if (!String(req.headers.cookie || "").includes("bsid=") && !String(req.url || "").startsWith("/login")) {
        outHeaders["set-cookie"] = [`${demoCookie}; Path=/; HttpOnly; SameSite=Lax`];
      }
      res.writeHead(upRes.statusCode || 200, outHeaders);
      upRes.pipe(res);
    });
    up.on("error", () => { if (!res.headersSent) res.writeHead(502); res.end("Bad Gateway"); });
    req.pipe(up);
  });
  await new Promise((r) => proxy.listen(PORT, HOST, r));
  const base = `http://${HOST}:${PORT}`;

  // 推送完整的设备状态、用量报表、脱敏会话记录
  const payload = JSON.stringify({
    fleet: EN_MODE ? [
      { id: "newmbp", name: "MacBook Pro", role: "Daily Dev", status: "online", note: "Active · 412 GB free" },
      { id: "oldmbp", name: "Test MacBook", role: "iOS Build & QA", status: "online", note: "Load 1.4 · Healthy" },
      { id: "studio", name: "Mac Studio", role: "24/7 Coordinator & CI", status: "online", note: "Runner ready · 54s" },
      { id: "winbox", name: "Windows Builder", role: "Win x64 UIA Host", status: "online", note: "LAN connected" },
      { id: "tonii", name: "Desktop Workstation", role: "x64 Baseline", status: "online", note: "2.5GbE · Idle" },
      { id: "zenbook", name: "ARM64 Laptop", role: "Win ARM64 Device", status: "idle", note: "Awake · Standby" },
      { id: "macmini", name: "Remote Server", role: "Edge Node", status: "online", note: "Healthy" },
    ] : [
      { id: "newmbp", name: "MacBook Pro", role: "日常开发", status: "online", note: "活跃 · 剩余 412 GB" },
      { id: "oldmbp", name: "测试 MacBook", role: "iOS 构建与验收", status: "online", note: "负载 1.4 · 正常" },
      { id: "studio", name: "Mac Studio", role: "常驻调度与 CI", status: "online", note: "本地构建就绪 · 54s" },
      { id: "winbox", name: "Windows 构建机", role: "Win x64 测试", status: "online", note: "局域网直连 · 在线" },
      { id: "tonii", name: "台式工作站", role: "x64 性能基线", status: "online", note: "2.5GbE · 正常" },
      { id: "zenbook", name: "ARM64 笔记本", role: "Win ARM64 真机", status: "idle", note: "已唤醒 · 待命" },
      { id: "macmini", name: "远端服务器", role: "服务节点", status: "online", note: "运行正常" },
    ],
    tokens: {
      asOf: new Date().toISOString(),
      todayTotal: 24600000, todayInput: 3800000, todayCacheRead: 19200000, todayOutput: 1600000,
      weekTotal: 168400000,
      byPlatform: [
        { key: "claude", name: "Claude Opus / Sonnet", tokens: 12800000, sharePct: 52 },
        { key: "gemini", name: "Gemini / Antigravity", tokens: 7100000, sharePct: 29 },
        { key: "codex", name: "Codex / GPT", tokens: 3900000, sharePct: 16 },
        { key: "grok", name: "Grok", tokens: 800000, sharePct: 3 },
      ],
      byMachine: [
        { name: "MacBook Pro", today: 11200000, week: 68400000 },
        { name: EN_MODE ? "Test MacBook" : "测试 MacBook", today: 8900000, week: 62100000 },
        { name: "Mac Studio", today: 3200000, week: 28900000 },
        { name: EN_MODE ? "Windows Builder" : "Windows 构建机", today: 1300000, week: 9000000 },
      ],
      note: EN_MODE ? "Aggregated incrementally every minute from local session logs." : "基于各机器本地会话日志每分钟增量统计（含缓存读取）。",
    },
    github: { usedUsd: 21.7, budgetUsd: 50, selfHostedRuns: 18, note: EN_MODE ? "Local runner primary" : "优先走本地构建机" },
    transcripts: {
      butler: {
        status: "online", model: "Gemini 4 · Mac Studio 24/7", lastActive: iso(1),
        messages: EN_MODE ? [
          { id: "b1", from: "me", at: iso(12), text: "Anything blocked waiting on me right now?" },
          { id: "b2", from: "agent", at: iso(11), who: "Butler", text: "Only **1 item** needs your call on the left: whether to publish the 2.0 release manifest tonight or push to internal beta first.\n\nEverything else is running automatically:\n- **Cross-vendor QA**: `PR #414` (built by Sonnet on Windows Builder) was routed to an independent Gemini QA seat — 0 human intervention needed.\n- **Sandbox & CI**: Seatbelt confinement + 450+ invariant checks passed in 22s." },
          { id: "b3", from: "me", at: iso(4), text: "Keep low-frequency tools tucked away and pace the weekly Codex & Gemini pools evenly." },
          { id: "b4", from: "agent", at: iso(1), who: "Butler", text: "Done. Files, Usage, and Multi-Model Compare stay inside **More**, and the scheduler is pacing remaining weekly quota against each pool's reset window." },
        ] : [
          { id: "b1", from: "me", at: iso(12), text: "现在几条线有没有卡着等我处理的？" },
          { id: "b2", from: "agent", at: iso(11), who: "Butler", text: "目前只有左栏 **1 件事** 需要你点一下：2.0 候选包今晚直接发正式更新还是先推内部测试组。\n\n其余都在自动推进：\n- **异厂交叉验收**：`PR #414`（由 Windows 构建机上的 Sonnet 提交）已自动分派给另一家厂商的 Gemini 工位独立复核。\n- **本地沙箱与门禁**：Seatbelt 目录隔离和 450+ 项回归测试 22 秒全过。" },
          { id: "b3", from: "me", at: iso(4), text: "低频按钮收好别堆在外面，另外盯着点本周各家订阅额度的消耗节奏。" },
          { id: "b4", from: "agent", at: iso(1), who: "Butler", text: "已经处理好了：文件、用量、多模型对比都收进了右上角「更多」，右侧额度条按各池重置时间标了进度基准线，快过期的余量会优先派给后台回归测试。" },
        ],
      },
      newmbp: {
        status: "online", model: "Gemini · Carbon", lastActive: iso(2),
        messages: [
          { id: "nm1", from: "me", at: iso(15), text: EN_MODE ? "Keep the top bar clean." : "界面别堆太多没用的按钮，常用的留外面就行。" },
          { id: "nm2", from: "agent", at: iso(14), who: "Carbon", text: EN_MODE ? "Top bar now holds only Chat, Projects, Overview, and EN/ZH toggle." : "顶栏现在只留对话、项目、总览和中英文切换，其余全部收进「更多」里。" },
        ],
      },
      fable: {
        status: "online", model: "Claude Fable", lastActive: iso(25),
        messages: [
          { id: "fb1", from: "agent", at: iso(25), who: "Fable", text: EN_MODE ? "Queue verified; builders and reviewers are strictly cross-vendor." : "调度队列核对完毕，代码提交和验收已经按不同厂商自动分派。" },
        ],
      },
      "oldmbp-opus": {
        status: "online", model: "Claude Opus", lastActive: iso(12),
        messages: [
          { id: "op1", from: "agent", at: iso(12), who: "Opus", text: EN_MODE ? "Release candidate and local runner checks passed." : "候选包构建和自托管 CI 脚本已跑通，等待异厂 QA 复核。" },
        ],
      },
      "tonii-twin": { status: "offline", model: "Desktop Session", lastActive: iso(180), messages: [] },
      "newmbp-twin": { status: "idle", model: "Laptop Session", lastActive: iso(40), messages: [] },
    },
  });
  const ts = String(Date.now());
  const sig = crypto.createHmac("sha256", ingestSecret).update(`${ts}.`).update(Buffer.from(payload)).digest("hex");
  await fetch(`${backendBase}/api/ingest`, { method: "POST", headers: { "x-butler-ts": ts, "x-butler-sig": sig, "content-type": "application/json" }, body: payload });

  console.log(`PREVIEW_READY url=${base} (en: ${base}/?lang=en) cookie=${demoCookie}`);

  const shutdown = () => { proxy.close(); child.kill("SIGTERM"); mcServer.close(); fs.rmSync(tmpDir, { recursive: true, force: true }); process.exit(0); };
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
});
