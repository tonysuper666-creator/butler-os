#!/usr/bin/env node
// Butler v3 全功能自动化测试（零依赖，Node 22 node:test）
import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));

function listen(server) {
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
}

function hmacHeaders(bodyStr, secret) {
  const ts = String(Date.now());
  const sig = crypto.createHmac("sha256", secret).update(`${ts}.`).update(Buffer.from(bodyStr)).digest("hex");
  return { "x-butler-ts": ts, "x-butler-sig": sig, "content-type": "application/json" };
}

test("Butler v3 end-to-end suite", async (t) => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "butler-v3-test-"));
  const tokenFile = path.join(tmpDir, "multica-token");
  const secretFile = path.join(tmpDir, "session-secret");
  const ingestFile = path.join(tmpDir, "ingest-secret");
  const dataDir = path.join(tmpDir, "data");
  const ingestSecret = "test-ingest-secret-xyz";
  fs.writeFileSync(tokenFile, "mock-multica-token");
  fs.writeFileSync(secretFile, "test-session-secret-abc");
  fs.writeFileSync(ingestFile, ingestSecret);

  const tgCalls = [];
  const mcComments = { "issue-chat-1": [{ id: "c1", author_type: "agent", author_id: "ag-mika", content: "早上好，全部进展稳步推进。", created_at: new Date().toISOString(), attachments: [] }] };
  const mcIssues = [
    {
      id: "issue-ask-1", identifier: "TON-9901", title: "是否开启自动构建", status: "blocked",
      assignee_id: "ag-arch", updated_at: new Date().toISOString(),
      metadata: { ask: JSON.stringify({ q: "iOS 1.1.1 Build 5 是否今晚直出 TestFlight？", why: "Duo 布局已修完", options: ["今晚直出", "明早再发"], recommend: 0 }) },
    },
    {
      id: "issue-do-1", identifier: "TON-2473", title: "Duo 半开首页面板布局修复", status: "in_progress",
      assignee_id: "ag-builder", updated_at: new Date().toISOString(), metadata: { progress: "3/4 验收中" },
    },
    {
      id: "issue-queued-1", identifier: "TON-2474", title: "等待工位的任务", status: "in_progress",
      assignee_id: "ag-builder", updated_at: new Date().toISOString(), metadata: {},
    },
    {
      id: "issue-chat-1", identifier: "TON-8801", title: "今日推进同步", status: "backlog",
      project_id: "proj-chat", assignee_id: "ag-mika", updated_at: new Date().toISOString(), last_activity_at: new Date().toISOString(), metadata: { kind: "chat" },
    },
    {
      id: "issue-newmbp", identifier: "TON-2451", title: "会话卡 · newmbp", status: "in_progress",
      assignee_id: "ag-arch", updated_at: new Date().toISOString(), metadata: {},
    },
  ];
  const boardIssue = {
    id: "issue-board", identifier: "TON-740", title: "通道板", status: "backlog",
    metadata: {
      channel_board: "1",
      "channel.claude": JSON.stringify({ status: "ok" }),
      "channel.codex": JSON.stringify({ status: "ok" }),
      "channel.grok": JSON.stringify({ status: "ok" }),
      "channel.codebuddy": JSON.stringify({ status: "quota_exhausted", retry_after: "2026-12-10T00:00:00Z" }),
      "channel.antigravity": JSON.stringify({ status: "ok" }),
      // Old copy left on the channel board: only read when the quota board is unreachable.
      "channel.quota": JSON.stringify({
        as_of: "12-01 00:00",
        rows: [{ id: "grok", name: "Grok", group: "本周额度", used_pct: 99, level: "ok", detail: "旧板", reset: "12-11 08:09", login: "ok" }],
      }),
      "channel.allocation": JSON.stringify({
        agents: [{ id: "Grok", hours_left: 127.7 }],
      }),
      "coach.api-spend": JSON.stringify({ detail: "anthropic 本月已用 $0.01" }),
    },
  };

  // The quota bars live on their own machine-kept issue (12-07, the channel board hit 8KB).
  const quotaIssue = {
    id: "issue-quota", identifier: "TON-2776", title: "额度显示板（机器维护，勿派活）", status: "backlog",
    updated_at: new Date().toISOString(),
    metadata: {
      quota_board: true,
      "channel.quota": JSON.stringify({
        as_of: "12-06 00:34",
        rows: [
          { id: "grok", name: "Grok", group: "本周额度", used_pct: 8, level: "underuse", detail: "剩 127.6 小时", reset: "12-11 08:09", login: "ok" },
          { id: "codebuddy", name: "CodeBuddy", group: "每月10日", used_pct: 101.2, level: "exhausted", detail: "每月10日刷新", reset: "12-10 00:00", login: "ok" },
        ],
      }),
    },
  };
  mcIssues.push(quotaIssue);

  // Mock Telegram API
  const tgServer = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const body = JSON.parse(Buffer.concat(chunks).toString() || "{}");
    const method = req.url.split("/").pop();
    tgCalls.push({ method, body });
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true, result: { message_id: 700 + tgCalls.length } }));
  });
  const tgPort = await listen(tgServer);

  // Mock Multica API
  const mcServer = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const body = chunks.length && (req.headers["content-type"] || "").includes("json")
      ? JSON.parse(Buffer.concat(chunks).toString()) : null;
    const u = new URL(req.url, "http://127.0.0.1");
    const p = u.pathname;
    const json = (obj, code = 200) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };

    if (req.method === "GET" && p === "/api/agents") {
      return json([
        { id: "ag-mika", name: "Mika-Sol", model: "gpt-6.2-sol" },
        { id: "ag-fable", name: "Sage-Fable", model: "claude-fable-5-2" },
        { id: "ag-arch", name: "Architect-Opus", model: "claude-opus-5-5" },
        { id: "ag-builder", name: "Builder-Astra-S", model: "gpt-6.2-astra", runtime_id: "rt-studio" },
        { id: "ag-mini", name: "Editor-Carbon", model: "gemini-carbon", runtime_id: "rt-mini" },
        { id: "ag-win", name: "Builder-Sol-W", model: "gpt-6.2-sol", runtime_id: "rt-win" },
        { id: "ag-failed", name: "QA-Test", model: "gpt-6.2-sol" },
      ]);
    }
    if (req.method === "GET" && p === "/api/runtimes") return json([
      { provider: "claude", runtime_mode: "local", status: "online" },
      { id: "rt-studio", custom_name: "Studio-codex", status: "online" },
      { id: "rt-mini", custom_name: "mini-antigravity", status: "online" },
      { id: "rt-win", custom_name: "WinBox-codex", status: "online" },
    ]);
    if (req.method === "GET" && p === "/api/issues/TON-740") return json(boardIssue);
    if (req.method === "GET" && p === "/api/issues/TON-2776") return json(quotaIssue);
    if (req.method === "GET" && p === "/api/issues/TON-2210") return json({ id: "prod", metadata: {} });
    if (req.method === "GET" && p === "/api/issues/TON-2451") return json(mcIssues.find((i) => i.identifier === "TON-2451"));
    if (req.method === "GET" && p === "/api/issues") {
      const st = u.searchParams.get("status");
      const pid = u.searchParams.get("project_id");
      let list = mcIssues;
      if (st) list = list.filter((i) => i.status === st);
      if (pid) list = list.filter((i) => i.project_id === pid);
      return json({ issues: list });
    }
    let m;
    if (req.method === "GET" && (m = p.match(/^\/api\/agents\/([\w-]+)\/tasks$/))) {
      if (m[1] === "ag-failed") return json({ error: "test failure" }, 503);
      if (m[1] === "ag-mini") return json([{ id: "run-auto", agent_id: "ag-mini", status: "running", issue_id: "", kind: "autopilot", created_at: new Date().toISOString() }]);
      if (m[1] === "ag-win") return json([
        { id: "run-second", agent_id: "ag-win", status: "running", issue_id: "issue-do-1", created_at: new Date().toISOString() },
        { id: "run-unknown", agent_id: "ag-win", status: "running", issue_id: "issue-not-in-page", created_at: new Date().toISOString() },
        { id: "run-queued", agent_id: "ag-win", status: "queued", issue_id: "", created_at: new Date().toISOString() },
      ]);
      return json(m[1] === "ag-builder" ? [{ id: "t1", agent_id: "ag-builder", issue_id: "issue-do-1", status: "running", started_at: new Date(Date.now() - 600e3).toISOString(), created_at: new Date(Date.now() - 600e3).toISOString() },
        { id: "t2", agent_id: "ag-builder", issue_id: "issue-queued-1", status: "queued", created_at: new Date().toISOString() }] : []);
    }
    if (req.method === "GET" && (m = p.match(/^\/api\/issues\/([\w-]+)\/task-runs$/))) return json([]);
    if (req.method === "GET" && (m = p.match(/^\/api\/issues\/([\w-]+)\/active-task$/))) return json({ tasks: [] });
    if (req.method === "GET" && (m = p.match(/^\/api\/issues\/([\w-]+)\/comments$/))) return json(mcComments[m[1]] || []);
    if (req.method === "GET" && (m = p.match(/^\/api\/issues\/([\w-]+)$/))) {
      const found = mcIssues.find((i) => i.id === m[1] || i.identifier === m[1]);
      return found ? json(found) : json({ error: "not found" }, 404);
    }
    if (req.method === "POST" && p === "/api/issues") {
      const id = `issue-new-${mcIssues.length + 1}`;
      const it = { id, identifier: `TON-${9000 + mcIssues.length}`, ...body, updated_at: new Date().toISOString(), last_activity_at: new Date().toISOString(), metadata: {} };
      mcIssues.push(it);
      return json(it);
    }
    if (req.method === "PUT" && (m = p.match(/^\/api\/issues\/([\w-]+)\/metadata\/([^/]+)$/))) {
      const it = mcIssues.find((i) => i.id === m[1]);
      if (it) { it.metadata = it.metadata || {}; it.metadata[m[2]] = body.value; }
      return json({ ok: true });
    }
    if (req.method === "PUT" && (m = p.match(/^\/api\/issues\/([\w-]+)$/))) {
      const it = mcIssues.find((i) => i.id === m[1]);
      if (it) Object.assign(it, body);
      return json(it || {});
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/issues\/([\w-]+)\/comments$/))) {
      mcComments[m[1]] = mcComments[m[1]] || [];
      const c = { id: `cm-${Date.now()}-${Math.random()}`, author_type: "member", content: body.content, created_at: new Date().toISOString(), attachments: [] };
      mcComments[m[1]].push(c);
      return json(c);
    }
    return json({ ok: true });
  });
  const mcPort = await listen(mcServer);

  // Pick free port for Butler
  const probe = http.createServer();
  const butlerPort = await listen(probe);
  probe.close();

  const child = spawn(process.execPath, [path.join(ROOT, "server.mjs")], {
    env: {
      ...process.env,
      BUTLER_PORT: String(butlerPort),
      BUTLER_PUBLIC_URL: `http://127.0.0.1:${butlerPort}`,
      MULTICA_API: `http://127.0.0.1:${mcPort}`,
      MULTICA_TOKEN_FILE: tokenFile,
      SESSION_SECRET_FILE: secretFile,
      INGEST_SECRET_FILE: ingestFile,
      DATA_DIR: dataDir,
      CHAT_PROJECT_ID: "proj-chat",
      INSECURE_COOKIE: "1",
      NOTIFY_DRY_RUN: "1",
      TELEGRAM_API_BASE_URL: `http://127.0.0.1:${tgPort}`,
      TELEGRAM_BOT_TOKEN: "mock-tg-bot-token",
      TELEGRAM_HOME_CHANNEL: "123456",
      TELEGRAM_ALLOWED_USERS: "123456",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });

  t.after(() => {
    child.kill("SIGTERM");
    tgServer.close();
    mcServer.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  // Wait for /health
  const base = `http://127.0.0.1:${butlerPort}`;
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) break;
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }

  // 1. Unauthenticated /api/view returns 401
  const unauth = await fetch(`${base}/api/view`);
  assert.equal(unauth.status, 401);

  // 2. Push-to-Approve Login via Telegram callback_query
  const lrRes = await fetch(`${base}/api/login-requests`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json", "user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/131.0" },
    body: JSON.stringify({ hint: "5090 台式机" }),
  });
  assert.equal(lrRes.status, 200);
  const lr = await lrRes.json();
  assert.match(lr.code, /^\d{4}$/);
  assert.equal(lr.tgSent, true);
  assert.ok(lr.deviceLabel.includes("5090 台式机"));
  assert.equal(tgCalls[0].method, "sendMessage");
  assert.ok(tgCalls[0].body.reply_markup.inline_keyboard[0][0].callback_data.startsWith("butler_login:approve:"));

  // Unauthorized TG user must be blocked (403)
  const badCbBody = JSON.stringify({ callback_query: { id: "cb-bad", from: { id: 999999 }, data: `butler_login:approve:${lr.id}` } });
  const badCbRes = await fetch(`${base}/internal/tg-callback`, { method: "POST", headers: hmacHeaders(badCbBody, ingestSecret), body: badCbBody });
  assert.equal(badCbRes.status, 403);

  // Authorized TG user clicks approve
  const okCbBody = JSON.stringify({ callback_query: { id: "cb-ok", from: { id: 123456 }, data: `butler_login:approve:${lr.id}` } });
  const okCbRes = await fetch(`${base}/internal/tg-callback`, { method: "POST", headers: hmacHeaders(okCbBody, ingestSecret), body: okCbBody });
  assert.equal(okCbRes.status, 200);
  const cbData = await okCbRes.json();
  assert.equal(cbData.status, "approved");

  // Claim cookie (1st time succeeds, 2nd time fails 409)
  const claimRes = await fetch(`${base}/api/login-requests/${lr.id}/claim`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ secret: lr.claimSecret }),
  });
  assert.equal(claimRes.status, 200);
  const setCookie = claimRes.headers.get("set-cookie");
  assert.ok(setCookie && setCookie.includes("bsid="));
  const cookie = setCookie.split(";")[0];

  const claim2 = await fetch(`${base}/api/login-requests/${lr.id}/claim`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ secret: lr.claimSecret }),
  });
  assert.equal(claim2.status, 409);

  // 3. Second device requests login -> existing logged-in Butler device approves it!
  const lr2 = await (await fetch(`${base}/api/login-requests`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json", "user-agent": "Mozilla/5.0 (iPhone)" },
    body: JSON.stringify({}),
  })).json();
  const decRes = await fetch(`${base}/api/login-requests/${lr2.id}/decide`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ action: "approve" }),
  });
  assert.equal(decRes.status, 200);
  const claimDev2 = await fetch(`${base}/api/login-requests/${lr2.id}/claim`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ secret: lr2.claimSecret }),
  });
  assert.equal(claimDev2.status, 200);
  const cookie2 = claimDev2.headers.get("set-cookie").split(";")[0];

  // 4. Device management: list, rename, revoke device 2
  const devList = await (await fetch(`${base}/api/devices`, { headers: { cookie } })).json();
  assert.equal(devList.devices.length, 2);
  const other = devList.devices.find((d) => !d.current);
  const renRes = await fetch(`${base}/api/devices/${other.key}/rename`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ name: "我的 iPhone" }),
  });
  assert.equal(renRes.status, 200);
  const revRes = await fetch(`${base}/api/devices/${other.key}/revoke`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: "{}",
  });
  assert.equal(revRes.status, 200);
  assert.equal((await fetch(`${base}/api/view`, { headers: { cookie: cookie2 } })).status, 401);

  // 5. Ingest fleet + token report + sanitized local 20-turn transcript
  const ingestPayload = JSON.stringify({
    fleet: [{ id: "newmbp", name: "新 MBP", role: "主力", status: "online", note: "活跃" }],
    tokens: {
      todayTotal: 18400000, todayOutput: 1200000, todayCacheRead: 14500000, weekTotal: 112600000,
      byPlatform: [{ key: "claude", name: "Claude Opus", tokens: 9500000, sharePct: 52 }],
      byMachine: [{ name: "新 MBP", today: 11000000, week: 64000000 }],
    },
    github: { usedUsd: 21.7, budgetUsd: 50, selfHostedRuns: 14, note: "Studio 自托管就绪" },
    sharedTimeline: [
      { ts: "2026-12-05T19:00:00Z", slug: "studio-opus", who: "助手", text: "Studio 10.10.10.3 已就绪" },
    ],
    transcripts: {
      "winbox-main": { status: "online", thinking: false, model: "WinBox · Claude", lastActive: "2026-12-07T02:26:26Z", messages: [
        { id: "nq-user-1", from: "me", at: "2026-12-07T02:24:00Z", text: "继续研究" },
        { id: "nq-agent-1", from: "agent", at: "2026-12-07T02:26:26Z", who: "数据分析", text: "研究记录已更新。" },
      ] },
      "studio-brain": {
        status: "online", thinking: true, progress: "正在编辑服务端…", model: "Gemini 4 Neon XHigh", lastActive: new Date().toISOString(),
        messages: [
          { id: "n1", from: "me", at: new Date(Date.now() - 120e3).toISOString(), text: "开干吧，保持纯粹" },
          { id: "n2", from: "agent", at: new Date(Date.now() - 60e3).toISOString(), who: "Butler", text: "收到，已经开始改造 Butler v3。" },
          { id: "n3", from: "me", at: new Date(Date.now() - 30e3).toISOString(), text: "<!-- peer-talk:fable->studio-brain -->\n【跨主控直连 · 来自 Fable 5.2（非老板本人指令）】\n\n这是一条主控直连消息。" },
          { id: "n4", from: "system", at: new Date(Date.now() - 25e3).toISOString(), text: "【跨主控直连 · Sol 6.2】\n来自原生会话的消息。" },
        ],
      },
    },
  });
  const ingRes = await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(ingestPayload, ingestSecret), body: ingestPayload });
  assert.equal(ingRes.status, 200);

  // 6. Verify /api/view includes pace_pct, fleet, tokens, targets, sharedTimeline, and roles
  const view = await (await fetch(`${base}/api/view`, { headers: { cookie } })).json();
  assert.equal(view.version, 4);
  assert.equal(view.sharedTimeline.length, 1);
  assert.equal(view.asks.length, 1);
  assert.equal(view.doing[0].who.role, "Mac 工程师");
  assert.equal(view.doing[0].machine, "studio");
  assert.ok(view.doing.some((d) => d.id === "run:run-auto" && d.machine === "macmini" && d.kind === "run"));
  assert.ok(view.doing.some((d) => d.id === "run:run-second" && d.machine === "winbox" && d.identifier === "TON-2473"));
  assert.ok(view.doing.some((d) => d.id === "run:run-unknown" && d.machine === "winbox"));
  assert.ok(!view.doing.some((d) => d.id === "run:run-queued"));
  assert.equal(view.workMeta.taskCoverage.checked, 6);
  assert.equal(view.workMeta.taskCoverage.total, 7);
  assert.ok(!view.doing.some((d) => d.identifier === "TON-2474"));
  assert.ok(view.campaigns.some((c) => c.identifier === "TON-2474" && c.queued));
  assert.ok(!view.doing.some((d) => d.id === "session:studio-brain"),
    "transcript thinking alone is not a confirmed running turn");
  const grokRow = view.health.quota.rows.find((r) => r.id === "grok");
  assert.ok(grokRow.pace_pct > 20 && grokRow.pace_pct < 30, `expected Grok pace_pct ~24, got ${grokRow.pace_pct}`);
  assert.equal(grokRow.used_pct, 8, "quota bars come from the quota board, not the old copy on the channel board");
  assert.ok(!JSON.stringify(view).includes("额度显示板"), "the machine-kept quota board never shows up as work");
  assert.equal(view.tokens.todayTotal, 18400000);
  assert.equal(view.tokens.github.usedUsd, 21.7);
  assert.equal(view.targets.length, 6);
  const nqTarget = view.targets.find((t) => t.key === "market-desk");
  assert.ok(nqTarget && nqTarget.readonly && !nqTarget.primary && nqTarget.machine === "winbox" && !nqTarget.executing);
  const primaryKeys = view.targets.filter((x) => x.primary).map((x) => x.key);
  assert.deepEqual(primaryKeys, ["butler", "carbon", "oldmbp-opus", "fable", "sol-62"]);
  assert.ok(!view.targets.some((x) => x.key === "tonii-twin"), "5090 desktop target removed per owner instruction");
  const butlerSummary = view.targets.find((x) => x.key === "butler");
  assert.equal(butlerSummary.progress, "正在编辑服务端…");

  // 7. Direct send to Studio channels + /api/channels hot bundle + abort + unread sync
  for (const k of ["butler", "carbon", "sol-62"]) {
    const r = await fetch(`${base}/api/targets/${k}/messages`, {
      method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
      body: JSON.stringify({ text: `测试直发 ${k}` }),
    });
    assert.equal(r.status, 200);
    const rJson = await r.json();
    assert.ok(rJson.channel && rJson.channel.key === k);
    assert.ok(rJson.channel.messages.some((m) => m.text === `测试直发 ${k}`));
  }

  // A native Remote echo from a missing owner ledger is not a second
  // system event; keep the corresponding real message and genuine peers.
  const ownerText = "这是我发给 Fable 的话";
  const fablePost = await fetch(`${base}/api/targets/fable/messages`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ text: ownerText }),
  });
  assert.equal(fablePost.status, 200);
  const fableIssue = mcIssues.find((i) => i.metadata?.butler_target === "fable");
  assert.ok(fableIssue);
  mcComments[fableIssue.id].push({ id: "delivery-notice", author_type: "member", content: "<!-- claude-delivery:fable -->\n未确认送达，不自动重发。", created_at: new Date().toISOString() });
  await fetch(`${base}/api/targets/fable?fresh=1`, { headers: { cookie } });
  const echoAt = new Date().toISOString();
  const echoIng = JSON.stringify({ transcripts: { fable: { messages: [
    { id: "native-echo", from: "system", at: echoAt, text: ownerText,
      nativeEcho: crypto.createHash("sha256").update(ownerText).digest("hex") },
    { id: "true-peer", from: "system", at: echoAt, text: "【跨主控直连 · Carbon】\n" + ownerText },
    { id: "unproved-system", from: "system", at: echoAt, text: "真实系统通知" },
  ] } } });
  const echoIngest = await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(echoIng, ingestSecret), body: echoIng });
  assert.equal(echoIngest.status, 200);

  // Bulk /api/channels hot bundle + ETag 304 + Gzip + immutable versioned static assets
  const chBundleRes = await fetch(`${base}/api/channels`, { headers: { cookie, "accept-encoding": "gzip" } });
  assert.equal(chBundleRes.status, 200);
  assert.equal(chBundleRes.headers.get("content-encoding"), "gzip");
  const chEtag = chBundleRes.headers.get("etag");
  assert.ok(chEtag);
  const chBundle = await chBundleRes.json();
  const fableMsgs = chBundle.channels.fable.messages;
  assert.equal(fableMsgs.filter((m) => m.text === ownerText && m.from === "me").length, 1);
  assert.ok(!fableMsgs.some((m) => m.id === "native-echo"));
  assert.ok(fableMsgs.some((m) => m.id === "true-peer" && m.from === "peer"));
  assert.ok(fableMsgs.some((m) => m.id === "unproved-system" && m.from === "system"));
  assert.ok(fableMsgs.some((m) => m.id === "delivery-notice" && m.from === "system" && m.kind === "delivery"));
  assert.equal(Object.keys(chBundle.channels).length, 6);
  assert.equal(chBundle.channels["market-desk"].readonly, true);
  assert.deepEqual(chBundle.channels["market-desk"].messages.map((m) => m.from), ["me", "agent"]);
  assert.equal(chBundle.channels["market-desk"].lastActive, "2026-12-07T02:26:26Z");
  const nqWrite = await fetch(`${base}/api/targets/market-desk/messages`, { method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie }, body: JSON.stringify({ text: "只读写入测试" }) });
  assert.equal(nqWrite.status, 409);
  assert.ok(chBundle.channels.butler.messages.length >= 2);
  const directPeers = chBundle.channels.butler.messages.filter((m) => m.from === "peer");
  assert.ok(directPeers.some((m) => m.who.name === "Fable 5.2" && m.text === "这是一条主控直连消息。"));
  assert.ok(directPeers.some((m) => m.who.name === "Sol 6.2" && m.text === "来自原生会话的消息。"));
  const ch304 = await fetch(`${base}/api/channels`, { headers: { cookie, "if-none-match": chEtag } });
  assert.equal(ch304.status, 304);

  const staticVerRes = await fetch(`${base}/app.js?v=20261205-v9`, { headers: { "accept-encoding": "gzip" } });
  assert.equal(staticVerRes.status, 200);
  assert.equal(staticVerRes.headers.get("content-encoding"), "gzip");
  assert.ok((staticVerRes.headers.get("cache-control") || "").includes("immutable"));

  // The owner-facing panel keeps low-frequency tools discoverable, but collapsed.
  const panelHtml = await (await fetch(`${base}/`, { headers: { cookie } })).text();
  const moreMarkup = panelHtml.match(/<details[^>]*id="main-more"[^>]*>[\s\S]*?<\/details>/)?.[0] || "";
  for (const id of ["btn-vault", "btn-token-hub", "rail-digest-btn", "btn-arena", "btn-cmdk", "btn-slash-hint", "privacy-toggle", "btn-install-app"]) {
    assert.ok(moreMarkup.includes(`id="${id}"`), `More menu lost ${id}`);
  }
  const advancedStart = panelHtml.indexOf('id="advanced-settings"');
  const serviceEnd = panelHtml.indexOf("</section>", advancedStart);
  assert.ok(advancedStart > 0 && serviceEnd > advancedStart);
  const advancedMarkup = panelHtml.slice(advancedStart, serviceEnd);
  for (const action of ["cutover_claude_studio", "refresh_digest", "check_logins", "sync_tokens", "restart_relays"]) {
    assert.ok(advancedMarkup.includes(`data-ops="${action}"`), `Maintenance lost ${action}`);
  }
  assert.ok(!panelHtml.includes("一键远端运维与自愈甲板"));
  assert.ok(!panelHtml.includes('id="btn-digest-hint"'));

  // A relay already holding the current cursor receives the next signal without
  // needing to hammer the endpoint; the legacy immediate request stays valid.
  const sigURL = `${base}/api/relay/aborts`;
  const firstSignal = await (await fetch(sigURL, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.ok(firstSignal.cursor);
  const longURL = `${sigURL}?cursor=${encodeURIComponent(firstSignal.cursor)}&wait_ms=5000`;
  const unauthWait = await fetch(longURL);
  assert.equal(unauthWait.status, 403);
  let received = false;
  const awakened = fetch(longURL, { headers: hmacHeaders("", ingestSecret) }).then(async r => {
    received = true;
    assert.equal(r.status, 200);
    return r.json();
  });
  await new Promise(resolve => setTimeout(resolve, 120));
  assert.equal(received, false, "an unchanged cursor should wait");
  // Abort signaling: user hits Stop -> relay fetches HMAC /api/relay/aborts
  const abortRes = await fetch(`${base}/api/targets/sol-62/abort`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: "{}",
  });
  assert.equal(abortRes.status, 200);
  const pushedSignal = await awakened;
  assert.ok(pushedSignal.aborts["sol-62"] > 0);
  assert.notEqual(pushedSignal.cursor, firstSignal.cursor);
  const replay = await (await fetch(longURL, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.equal(replay.cursor, pushedSignal.cursor, "a reconnect with an old cursor sees the latest signal");
  const timedWait = await (await fetch(`${sigURL}?cursor=${encodeURIComponent(replay.cursor)}&wait_ms=30`, {
    headers: hmacHeaders("", ingestSecret)
  })).json();
  assert.equal(timedWait.cursor, replay.cursor, "idle timeout returns a usable snapshot");
  const relayAborts = await (await fetch(`${base}/api/relay/aborts`, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.equal(relayAborts.ok, true);
  assert.ok(relayAborts.aborts["sol-62"] > 0);
  assert.ok(relayAborts.wakes["studio-brain"] > 0);

  // Live streaming push (/api/relay/stream) -> exposed via GET /api/targets/butler
  const streamPush = JSON.stringify({
    target: "studio-brain",
    active: true,
    statusText: "正在执行命令 · df -h",
    draftText: "## 实时流式正文\n\n| 机器 | 状态 |\n| --- | --- |\n| Studio | 在线 |",
    steps: [{ id: "s1", kind: "cmd", title: "执行命令", detail: "df -h", status: "done", ms: 420 }],
  });
  const stRes = await fetch(`${base}/api/relay/stream`, { method: "POST", headers: hmacHeaders(streamPush, ingestSecret), body: streamPush });
  assert.equal(stRes.status, 200);
  const butlerCh = await (await fetch(`${base}/api/targets/butler`, { headers: { cookie } })).json();
  assert.equal(butlerCh.typing, true);
  assert.ok(butlerCh.liveStream && butlerCh.liveStream.draftText.includes("实时流式正文"));
  assert.equal(butlerCh.liveStream.steps.length, 1);

  const streamClose = JSON.stringify({ target: "studio-brain", active: false });
  const stCloseRes = await fetch(`${base}/api/relay/stream`, { method: "POST", headers: hmacHeaders(streamClose, ingestSecret), body: streamClose });
  assert.equal(stCloseRes.status, 200);
  const butlerChAfter = await (await fetch(`${base}/api/targets/butler`, { headers: { cookie } })).json();
  assert.equal(butlerChAfter.liveStream, null);

  const fwd = await (await fetch(`${base}/api/targets/carbon/messages`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ text: "转给主脑代办", forwardToButler: true }),
  })).json();
  assert.equal(fwd.forwarded, true);
  assert.ok(fwd.threadId);

  const readRes = await fetch(`${base}/api/read`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ key: "target:newmbp", lastId: "n2" }),
  });
  assert.equal(readRes.status, 200);

  // 8. Shared Digest v3 (two-tier memory pool + capsule + alerts) + Health Watchdog + Progress brief + answer ask
  const dgBody = JSON.stringify({
    sharedDigest: {
      version: 3,
      asOf: new Date().toISOString(),
      model: "gemini-4-hydrogen-medium (Hydrogen)",
      totalChats: 18,
      mainlineCount: 11,
      choreCount: 5,
      noiseCount: 2,
      hostsOnline: ["studio", "newmbp", "oldmbp", "winbox", "tonii", "macmini", "zenbook"],
      alerts: [{ id: "A1", severity: "high", title: "iOS 构建 5 口径冲突", detail: "opus 已传构建 5，勿重复贴旧指令", slugs: ["studio-opus", "tonii-main"], refs: ["#421"] }],
      ledger: { activeDecisions: 19, events: 42 },
      projects: ["orbitapp", "butler-fleet"],
      markdown: "# 全主控智能摘要\n\n## 一、主线全局态势\n- 全机 11 路主线已分类同步。",
      capsuleMarkdown: "# 轻装换脑胶囊\n\n- 约 1.5k Token 速览。",
      decisionsMarkdown: "# 老板拍板红线\n\n- 保留全部入口。",
      choresMarkdown: "# 二类杂活\n\n- newmbp disablesleep 1 待还原。",
    },
    sharedCoverage: {
      asOf: new Date().toISOString(),
      totalChats: 18,
      pinnedCount: 10,
      autoCount: 8,
      hostsOnline: ["studio", "newmbp", "oldmbp", "winbox", "tonii", "macmini", "zenbook"],
    },
    sharedHealth: {
      asOf: new Date().toISOString(),
      fanout: { newmbp: { ok: true, rc: 0, err: "" }, winbox: { ok: false, rc: 255, err: "timeout" } },
      digest: { asOf: new Date().toISOString(), ok: true, model: "grok-4.7-build-fast", error: "" },
    },
  });
  const dgIng = await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(dgBody, ingestSecret), body: dgBody });
  assert.equal(dgIng.status, 200);
  const dgGet = await (await fetch(`${base}/api/shared-digest`, { headers: { cookie } })).json();
  assert.equal(dgGet.digest.version, 3);
  assert.equal(dgGet.digest.mainlineCount, 11);
  assert.equal(dgGet.digest.alerts.length, 1);
  assert.ok(dgGet.digest.capsuleMarkdown.includes("轻装换脑胶囊"));
  assert.ok(dgGet.digest.choresMarkdown.includes("disablesleep"));
  assert.equal(dgGet.coverage.hostsOnline.length, 7);
  const viewWithWatchdog = await (await fetch(`${base}/api/view`, { headers: { cookie } })).json();
  assert.ok(viewWithWatchdog.health.alerts.some((a) => a.title.includes("全主控互阅分发异常")));
  assert.equal(viewWithWatchdog.sharedDigestMeta.alerts.length, 1);
  assert.equal(viewWithWatchdog.sharedDigestMeta.alerts[0].id, "A1");
  assert.equal(viewWithWatchdog.sharedDigestMeta.ledger.activeDecisions, 19);

  // Acking alert A1 removes it immediately from view and exposes ackAlerts=["A1"] on next ingest
  const ackRes = await fetch(`${base}/api/shared-digest/alerts/ack`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ id: "A1", title: "iOS 构建 5 口径冲突" }),
  });
  assert.equal(ackRes.status, 200);
  const viewAfterAck = await (await fetch(`${base}/api/view`, { headers: { cookie } })).json();
  assert.equal(viewAfterAck.sharedDigestMeta.alerts.length, 0);
  const ingAfterAck = await (await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders("{}", ingestSecret), body: "{}" })).json();
  assert.ok(ingAfterAck.ackAlerts.includes("A1"));

  const brief = await (await fetch(`${base}/api/progress-brief`, { headers: { cookie } })).json();
  assert.ok(brief.sections.length >= 3);

  // Dynamic Project Registry (行情监控 rename + StudyApp 1-click pin_top + custom project upsert) & Token Analytics Cube
  assert.ok(viewAfterAck.projects.some((p) => p.id === "market-desk" && p.name === "行情监控"));
  assert.ok(viewAfterAck.projects.some((p) => p.id === "learning-coach" && p.name === "StudyApp"));
  const pinCoachRes = await fetch(`${base}/api/projects`, {
    method: "POST",
    headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ action: "pin_top", id: "learning-coach" }),
  });
  assert.equal(pinCoachRes.status, 200);
  const pinCoachJson = await pinCoachRes.json();
  assert.equal(pinCoachJson.projects[0].id, "learning-coach");
  assert.equal(pinCoachJson.projects[0].pinned, true);

  const cubeIng = JSON.stringify({
    tokens: {
      asOf: new Date().toISOString(),
      todayTotal: 18400000,
      weekTotal: 112600000,
      allTimeTotal: 45100000000,
      allTimeDays: 65,
      firstDay: "2026-07-26",
      lastDay: "2026-12-06",
      byPlatform: [{ key: "claude", vendor: "anthropic", name: "Anthropic (Claude)", tokens: 9500000, sharePct: 52 }],
      byMachine: [{ id: "studio", name: "Mac Studio", today: 11000000, week: 64000000, allTime: 18000000000 }],
      analytics: {
        version: 1,
        dims: {
          days: ["2026-12-05", "2026-12-06"],
          vendors: ["anthropic", "google"],
          models: [{ id: "claude-opus-5-5", label: "Claude Opus 5.5", vendor: "anthropic" }],
          actors: ["Opus 5.5 主控"],
          projects: ["orbitapp"],
          machines: [{ id: "studio", name: "Mac Studio" }],
        },
        rows: [[0, 0, 0, 0, 0, 0, 12, 120000, 950000, 24000, 0, 3.45]],
        hourly72h: [["2026-12-05T22", "anthropic", 4, 40000, 300000, 8000]],
        deliverables: { byActor: { "Opus 5.5 主控": 8 }, byProject: { orbitapp: 14 } },
      },
    },
  });
  await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(cubeIng, ingestSecret), body: cubeIng });
  const tokAnRes = await (await fetch(`${base}/api/token-analytics`, { headers: { cookie } })).json();
  assert.equal(tokAnRes.summary.allTimeDays, 65);
  assert.equal(tokAnRes.analytics.rows.length, 1);
  assert.equal(tokAnRes.projects[0].id, "learning-coach");

  const ans = await fetch(`${base}/api/asks/issue-ask-1`, {
    method: "POST", headers: { "x-butler": "1", "content-type": "application/json", cookie },
    body: JSON.stringify({ choice: "今晚直出", text: "走起" }),
  });
  assert.equal(ans.status, 200);

  // 9. Anti-Duplication Regression: mid-turn liveStream suppression + 21-min queued user msg + 8-min multi-step agent turn + 1-to-1 short msg
  const carbonIssue = mcIssues.find((i) => i.metadata?.butler_target === "carbon");
  assert.ok(carbonIssue);
  const tBase = Date.parse("2026-12-05T21:18:00Z");
  mcComments[carbonIssue.id] = [
    {
      id: "mc-u-queued",
      author_type: "member",
      created_at: new Date(tBase + 7 * 60e3).toISOString(), // 21:25:00Z
      content: "而且现在会出现这种情况：两边一起出来完全一样的东西，这也得解决",
      attachments: [{ filename: "dup.png", download_url: "https://static.multica.ai/dup.png", content_type: "image/png" }],
    },
    {
      id: "mc-a-long",
      author_type: "member",
      created_at: new Date(tBase + 27 * 60e3).toISOString(), // 21:45:00Z (8 mins after local first step!)
      content: '<!-- agy-reply:carbon -->\n**已经重做完并热部署上线了！** 主控切换已压到 2ms 内。\n\n<!-- butler-trace:{"model":"Mac Studio · Gemini 4 Carbon High","durationSec":480,"steps":[{"kind":"edit","title":"修改代码","detail":"server.mjs","status":"done","ms":320}]} -->',
      attachments: [],
    },
    {
      id: "mc-short-1",
      author_type: "member",
      created_at: new Date(tBase + 30 * 60e3).toISOString(),
      content: "好的",
      attachments: [],
    },
    {
      id: "mc-short-2",
      author_type: "member",
      created_at: new Date(tBase + 35 * 60e3).toISOString(),
      content: "好的",
      attachments: [],
    },
  ];

  // Start an active liveStream at 21:56:00Z and push local transcript containing BOTH completed duplicates AND a mid-stream draft
  const liveStartIso = new Date(tBase + 38 * 60e3).toISOString();
  const carbStreamOpen = JSON.stringify({
    target: "carbon",
    active: true,
    startedAt: liveStartIso,
    statusText: "正在编辑文件 · server.mjs",
    draftText: "已通过实拍截图定位到双侧重复根因，正在执行跨源去重修复。",
    steps: [{ id: "s1", kind: "edit", title: "编辑文件", detail: "server.mjs", status: "running", ms: null }],
  });
  await fetch(`${base}/api/relay/stream`, { method: "POST", headers: hmacHeaders(carbStreamOpen, ingestSecret), body: carbStreamOpen });

  const carbIngest = JSON.stringify({
    transcripts: {
      carbon: {
        status: "online",
        thinking: true,
        startedAt: liveStartIso,
        model: "Mac Studio · Gemini 4 Carbon High",
        lastActive: new Date(tBase + 39 * 60e3).toISOString(),
        messages: [
          // Local multi-step merged agent message 6 mins BEFORE multica reply (head differs, tail matches!)
          {
            id: "agy-a-100",
            from: "agent",
            at: new Date(tBase + 21 * 60e3).toISOString(),
            who: "Gemini 4 Carbon",
            text: "已定位出慢到离谱的四大根因。\n\n---\n*[21:45]* **已经重做完并热部署上线了！** 主控切换已压到 2ms 内。",
          },
          // Queued user message written to local transcript 21 mins AFTER multica comment (+ attachment suffix)
          {
            id: "agy-u-101",
            from: "me",
            at: new Date(tBase + 28 * 60e3).toISOString(),
            text: "而且现在会出现这种情况：两边一起出来完全一样的东西，这也得解决\n\n[负责人附带的本地附件路径]\n- 图片：/Users/studio/brain-hub/uploads/dup.png",
          },
          // Two genuine short "好的" messages 5 mins apart
          { id: "agy-u-102", from: "me", at: new Date(tBase + 30 * 60e3 + 4e3).toISOString(), text: "好的" },
          { id: "agy-u-103", from: "me", at: new Date(tBase + 35 * 60e3 + 3e3).toISOString(), text: "好的" },
          // Mid-turn in-progress local agent message synced while liveStream is STILL active -> MUST BE SUPPRESSED!
          {
            id: "agy-a-midstream",
            from: "agent",
            at: new Date(tBase + 39 * 60e3).toISOString(),
            who: "Gemini 4 Carbon",
            text: "已通过实拍截图定位到双侧重复根因，正在执行跨源去重修复。",
          },
        ],
      },
    },
  });
  await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(carbIngest, ingestSecret), body: carbIngest });

  const carbChLive = await (await fetch(`${base}/api/targets/carbon?fresh=1`, { headers: { cookie } })).json();
  // 1) Mid-stream local twin bubble MUST NOT appear in messages while liveStream is active
  assert.ok(!carbChLive.messages.some((m) => m.id === "agy-a-midstream"), "mid-stream local agent bubble should be suppressed");
  // 2) Queued user msg (21m gap) MUST appear ONCE and preserve multica screenshot attachment!
  const dupUserMatches = carbChLive.messages.filter((m) => m.text.includes("两边一起出来完全一样的东西"));
  assert.equal(dupUserMatches.length, 1);
  assert.equal(dupUserMatches[0].source, "multica");
  assert.equal(dupUserMatches[0].files.length, 1);
  // 3) Multi-step 6m-gap agent reply MUST appear ONCE and preserve multica trace!
  const longAgentMatches = carbChLive.messages.filter((m) => m.text.includes("已经重做完并热部署上线了"));
  assert.equal(longAgentMatches.length, 1);
  assert.equal(longAgentMatches[0].source, "multica");
  assert.ok(longAgentMatches[0].trace && longAgentMatches[0].trace.steps.length === 1);
  // 4) Two distinct short "好的" turns MUST remain 2 bubbles (1-to-1 matching, neither 4 nor 1)
  const okMatches = carbChLive.messages.filter((m) => m.text === "好的");
  assert.equal(okMatches.length, 2);

  // 16) Artifact Vault: ingest milestone + expired temp item, verify ★ milestone survives purge while expired temp is evicted
  const msBuf = Buffer.from("%PDF-1.4 milestone proof");
  const msMeta = Buffer.from(JSON.stringify({ name: "B231927_FINAL.pdf", kind: "deliverable", project: "writing-lab", mtime: Date.now() - 60 * 86400e3 })).toString("base64");
  const vIng1 = await fetch(`${base}/api/vault/ingest`, {
    method: "POST",
    headers: { ...hmacHeaders(msBuf, ingestSecret), "content-type": "application/octet-stream", "x-vault-meta": msMeta },
    body: msBuf,
  });
  assert.equal(vIng1.status, 200);

  const tmpBuf = Buffer.from("temporary old scratch attachment");
  const tmpMeta = Buffer.from(JSON.stringify({ name: "scratch_old.txt", kind: "upload", project: "other", mtime: Date.now() - 45 * 86400e3 })).toString("base64");
  await fetch(`${base}/api/vault/ingest`, {
    method: "POST",
    headers: { ...hmacHeaders(tmpBuf, ingestSecret), "content-type": "application/octet-stream", "x-vault-meta": tmpMeta },
    body: tmpBuf,
  });

  const vPurge = await (await fetch(`${base}/api/vault`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ action: "purge_now" }),
  })).json();
  assert.equal(vPurge.ok, true);
  assert.equal(vPurge.items.length, 1, "expired unpinned item should be purged while ★ FINAL milestone survives");
  assert.equal(vPurge.items[0].name, "B231927_FINAL.pdf");
  assert.equal(vPurge.items[0].pinned, true);

  // 17) War-Room + Multi-Model Arena + 1-Click Ops roundtrip
  const wrData = await (await fetch(`${base}/api/warroom`, { headers: { cookie } })).json();
  assert.ok(Array.isArray(wrData.projects) && wrData.projects.some((p) => p.name === "行情监控"));

  const arCatalog = await (await fetch(`${base}/api/arena`, { headers: { cookie } })).json();
  assert.ok(arCatalog.catalog.some((m) => m.id === "minimax-m4"), "MiniMax M4 should be in Arena catalog");
  assert.ok(arCatalog.catalog.some((m) => m.id === "gpt-6.2-astra"), "GPT-6.2 Astra should be in Arena catalog");
  assert.equal(arCatalog.catalog.length, 11);

  const arRun = await (await fetch(`${base}/api/arena/run`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({
      targetKey: "carbon",
      anchorMsgId: "m-1",
      anchorWho: "Carbon",
      anchorText: "原方案草稿",
      prompt: "同题多版发散并收敛矩阵",
      models: ["minimax-m4", "claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-astra", "gemini-4-carbon-high", "gemini-4-neon-xhigh"],
      mode: "diverge",
      variants: 3,
      synthesize: true,
    }),
  })).json();
  assert.equal(arRun.ok, true);
  assert.equal(arRun.run.mode, "diverge");
  assert.equal(arRun.run.variants, 3);
  assert.equal(arRun.run.models.length, 6);
  assert.equal(arRun.run.director.enabled, true);
  assert.equal(arRun.run.director.modelId, "gemini-4-carbon-high");

  const opRun = await (await fetch(`${base}/api/ops/run`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ action: "check_logins" }),
  })).json();
  assert.equal(opRun.ok, true);

  const relayTasks = await (await fetch(`${base}/api/relay/tasks`, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.equal(relayTasks.arenaRuns.length, 1);
  assert.equal(relayTasks.opsReqs.length, 1);

  // 18) Verify High partial output preservation + same-effort continuation + Director synthesis update
  const partialPayload = JSON.stringify({
    runId: arRun.run.id,
    exactPrompt: "UNIFIED_PROMPT_BODY",
    modelId: "minimax-m4",
    status: "partial",
    statusText: "⏸ HIGH 未完待续",
    finalText: "## 版本 V1\n前半截已产出的高档位内容…",
    canContinue: true,
    directorUpdate: {
      status: "done",
      finalText: "## 一、主控亲自收敛\n\n| 选手模型 | V1 | V2 | V3 |\n|---|---|---|---|",
      elapsedMs: 4100,
    },
  });
  const relArenaRes = await fetch(`${base}/api/relay/arena`, {
    method: "POST",
    headers: hmacHeaders(partialPayload, ingestSecret),
    body: partialPayload,
  });
  assert.equal(relArenaRes.status, 200);

  const contRes = await (await fetch(`${base}/api/arena/continue`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ runId: arRun.run.id, modelId: "minimax-m4", action: "continue" }),
  })).json();
  assert.equal(contRes.ok, true);
  assert.equal(contRes.run.director.status, "done");
  assert.equal(contRes.run.exactPrompt, "UNIFIED_PROMPT_BODY");

  const relayTasks2 = await (await fetch(`${base}/api/relay/tasks`, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.equal(relayTasks2.arenaContinues.length, 1);
  assert.equal(relayTasks2.arenaContinues[0].modelId, "minimax-m4");
  assert.ok(relayTasks2.arenaContinues[0].run.results["minimax-m4"].finalText.includes("前半截已产出的高档位内容"));

  // 19) Verify HTML interactive preview sandbox header vs raw text/plain source fetch
  const htmlBuf = Buffer.from("<!doctype html><html><body><h1>Proto</h1><script>window.__ok=1;</script></body></html>");
  const htmlMeta = Buffer.from(JSON.stringify({ name: "demo_proto.html", kind: "deliverable", project: "orbitapp" })).toString("base64");
  const htmlIng = await (await fetch(`${base}/api/vault/ingest`, {
    method: "POST",
    headers: { ...hmacHeaders(htmlBuf, ingestSecret), "content-type": "application/octet-stream", "x-vault-meta": htmlMeta },
    body: htmlBuf,
  })).json();
  const rawHtmlRes = await fetch(`${base}/api/vault/file/${htmlIng.id}`, { headers: { cookie } });
  assert.match(rawHtmlRes.headers.get("content-type") || "", /text\/plain/);
  const prevHtmlRes = await fetch(`${base}/api/vault/file/${htmlIng.id}?preview=1`, { headers: { cookie } });
  assert.match(prevHtmlRes.headers.get("content-type") || "", /text\/html/);
  assert.match(prevHtmlRes.headers.get("content-security-policy") || "", /sandbox allow-scripts/);
  // 19) File delivery is independent of model threads. An explicit artifact
  // reference is required; an arbitrary path is never queued or guessed by basename.
  const ref = "file:///Users/studio/dev/butler-panel/public/proto/demo-artifact.html";
  const fileDigest = JSON.stringify({ sharedDigest: { version: 3, asOf: new Date().toISOString(), markdown: `[原型](${ref})` } });
  assert.equal((await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(fileDigest, ingestSecret), body: fileDigest })).status, 200);
  const uiHeaders = { cookie, "x-butler": "1", "content-type": "application/json" };
  assert.equal((await fetch(`${base}/api/files/resolve`, { method: "POST", headers: uiHeaders, body: JSON.stringify({ path: "/Users/studio/unregistered/demo-artifact.html" }) })).status, 403);
  assert.equal((await fetch(`${base}/api/relay/file-tasks`)).status, 403);
  const waiting = fetch(`${base}/api/files/resolve`, { method: "POST", headers: uiHeaders, body: JSON.stringify({ path: ref + "#L1" }) });
  let fileJobs = [];
  for (let i = 0; i < 30 && !fileJobs.length; i++) {
    await new Promise((r) => setTimeout(r, 20));
    const jobs = await (await fetch(`${base}/api/relay/tasks`, { headers: hmacHeaders("", ingestSecret) })).json();
    assert.equal(jobs.fileReqs.length, 0);
    const result = await (await fetch(`${base}/api/relay/file-tasks`, { headers: hmacHeaders("", ingestSecret) })).json();
    fileJobs = result.fileReqs;
  }
  assert.equal(fileJobs.length, 1);
  const fileBytes = fs.readFileSync(new URL("./public/demo-artifact.html", import.meta.url));
  const fileMeta = Buffer.from(JSON.stringify({ reqId: fileJobs[0].id, name: "demo-artifact.html", sourcePath: fileJobs[0].path, sourceHost: "studio", kind: "deliverable" })).toString("base64");
  assert.equal((await fetch(`${base}/api/vault/ingest`, { method: "POST", headers: { ...hmacHeaders(fileBytes, ingestSecret), "x-vault-meta": fileMeta }, body: fileBytes })).status, 200);
  const resolved = await (await waiting).json();
  assert.equal(resolved.ok, true);
  const fetched = await fetch(`${base}/api/vault/file/${resolved.item.id}?dl=1`, { headers: { cookie } });
  assert.deepEqual(Buffer.from(await fetched.arrayBuffer()), fileBytes);
  const vaultDownloadUrl = `${base}/api/vault/file/${resolved.item.id}?dl=1`;
  const vaultHead = await fetch(vaultDownloadUrl, {method:"HEAD",headers:{cookie}});
  assert.equal(vaultHead.status,200);assert.equal(Number(vaultHead.headers.get("content-length")),fileBytes.length);
  assert.match(vaultHead.headers.get("content-disposition"),/^attachment/);
  const vaultRange = await fetch(vaultDownloadUrl,{headers:{cookie,range:"bytes=0-2"}});
  assert.equal(vaultRange.status,206);assert.deepEqual(Buffer.from(await vaultRange.arrayBuffer()),fileBytes.subarray(0,3));
  assert.equal((await fetch(vaultDownloadUrl,{method:"HEAD"})).status,401);

  const cached = await (await fetch(`${base}/api/files/resolve`, { method: "POST", headers: uiHeaders, body: JSON.stringify({ path: ref }) })).json();
  assert.equal(cached.item.id, resolved.item.id);

  // 19b) Download-only staged APKs retain the session boundary, range,
  // attachment headers, and reject symlinks.
  const releaseDir = path.join(dataDir, "release-downloads");
  fs.mkdirSync(releaseDir, { recursive: true });
  const apkName = "orbitapp-android-1.5.0-10500.apk";
  const apkBytes = Buffer.from("PK\x03\x04synthetic-apk-test");
  fs.writeFileSync(path.join(releaseDir, apkName), apkBytes);
  const apkUrl = `${base}/api/release-downloads/${apkName}`;
  assert.equal((await fetch(apkUrl)).status, 401);
  const apkHead = await fetch(apkUrl, { method: "HEAD", headers: { cookie } });
  assert.equal(apkHead.status, 200);
  assert.equal(Number(apkHead.headers.get("content-length")), apkBytes.length);
  assert.match(apkHead.headers.get("content-disposition"), /^attachment/);
  const download = await fetch(apkUrl, { headers: { cookie } });
  assert.equal(download.status, 200);
  assert.deepEqual(Buffer.from(await download.arrayBuffer()), apkBytes);
  const partial = await fetch(apkUrl, { headers: { cookie, range: "bytes=0-3" } });
  assert.equal(partial.status, 206);
  assert.deepEqual(Buffer.from(await partial.arrayBuffer()), apkBytes.subarray(0, 4));
  assert.equal((await fetch(apkUrl, { headers: { cookie, range: "bytes=999-1000" } })).status, 416);
  fs.symlinkSync(path.join(tmpDir, "session-secret"), path.join(releaseDir, "orbitapp-android-1.5.1-10501.apk"));
  assert.equal((await fetch(`${base}/api/release-downloads/orbitapp-android-1.5.1-10501.apk`, { headers: { cookie } })).status, 404);

  // Windows packages can exceed the APK ceiling without widening the
  // allowed names or removing the session and attachment requirements.
  const msiName = "orbitapp-windows-1.3.1-x64.msi";
  const msiFile = path.join(releaseDir, msiName);
  fs.writeFileSync(msiFile, Buffer.from("synthetic-msi"));
  fs.truncateSync(msiFile, 145 * 1024 * 1024);
  const msiUrl = `${base}/api/release-downloads/${msiName}`;
  assert.equal((await fetch(msiUrl)).status, 401);
  const msiHead = await fetch(msiUrl, { method: "HEAD", headers: { cookie } });
  assert.equal(msiHead.status, 200);
  assert.equal(Number(msiHead.headers.get("content-length")), 145 * 1024 * 1024);
  assert.match(msiHead.headers.get("content-disposition"), /^attachment/);
  const msiPartial = await fetch(msiUrl, { headers: { cookie, range: "bytes=0-12" } });
  assert.equal(msiPartial.status, 206);
  assert.equal(await msiPartial.text(), "synthetic-msi");
  fs.symlinkSync(path.join(tmpDir, "session-secret"), path.join(releaseDir, "orbitapp-windows-1.3.1-arm64.msi"));
  assert.equal((await fetch(`${base}/api/release-downloads/orbitapp-windows-1.3.1-arm64.msi`, { headers: { cookie } })).status, 404);
  assert.equal((await fetch(`${base}/api/release-downloads/orbitapp-windows-1.3.1-unknown.msi`, { headers: { cookie } })).status, 404);

  // Direct delivery sends only metadata through the existing worker queue.
  const directReq = { release: msiName, target: "tonii", folder: "desktop" };
  assert.equal((await fetch(`${base}/api/files/deliver`, { method:"POST", headers:{"x-butler":"1","content-type":"application/json"}, body:JSON.stringify(directReq) })).status,401);
  assert.equal((await fetch(`${base}/api/files/deliver`, { method:"POST", headers:uiHeaders, body:JSON.stringify({...directReq,target:"macmini"}) })).status,400);
  assert.equal((await fetch(`${base}/api/files/deliver`, { method:"POST", headers:uiHeaders, body:JSON.stringify({path:"/Users/studio/unregistered/file.pdf",target:"studio"}) })).status,403);
  const chooser = await fetch(`${base}/api/files/choose/${msiName}`, { headers:{cookie} });
  assert.equal(chooser.status,200);assert.match(await chooser.text(),/file-delivery\.js/);
  const rr=await fetch(`${base}/api/files/deliver`, { method:"POST", headers:uiHeaders, body:JSON.stringify(directReq) });
  assert.equal(rr.status,202);const dj=await rr.json();assert.equal(dj.status,"queued");
  const duplicate=await (await fetch(`${base}/api/files/deliver`, { method:"POST", headers:uiHeaders, body:JSON.stringify(directReq) })).json();
  assert.equal(duplicate.id,dj.id);
  const claimed=await (await fetch(`${base}/api/relay/file-tasks`,{headers:hmacHeaders(Buffer.alloc(0),ingestSecret)})).json();
  assert.deepEqual(claimed.fileReqs.find(x=>x.id===dj.id),{id:dj.id,mode:"fleet-delivery",release:msiName,path:"",target:"tonii",folder:"desktop"});
  const resultBody=JSON.stringify({id:dj.id,ok:true,name:msiName,bytes:145*1024*1024,sha256:"b".repeat(64),route:"lan",source:"studio",sourceRoute:"same-host",elapsedMs:2200});
  assert.equal((await fetch(`${base}/api/relay/file-delivery-result`,{method:"POST",body:resultBody})).status,403);
  assert.equal((await fetch(`${base}/api/relay/file-delivery-result`,{method:"POST",headers:hmacHeaders(resultBody,ingestSecret),body:resultBody})).status,200);
  const dr=await (await fetch(`${base}/api/files/delivery/${dj.id}`,{headers:{cookie}})).json();
  assert.equal(dr.status,"done");assert.equal(dr.route,"lan");assert.equal(dr.download,undefined);
  const browser=await (await fetch(`${base}/api/files/deliver`,{method:"POST",headers:uiHeaders,body:JSON.stringify({...directReq,target:"browser"})})).json();
  assert.equal(browser.download,`/api/release-downloads/${msiName}`);
  assert.equal(browser.route,"vps");
  // Browser fallback for an unstaged release is queued, not silently uploaded
  // by selecting a fleet device; both endpoints share the session boundary.
  const missing=await (await fetch(`${base}/api/files/deliver`,{method:"POST",headers:uiHeaders,body:JSON.stringify({...directReq,release:"orbitapp-windows-9.9.9-x64.msi",target:"browser"})})).json();
  assert.equal(missing.status,"queued");assert.ok(missing.id);

  // 19c) One-time guest handoff does not expose credentials in GET,
  // does not accept unauthenticated writes, and consumes exactly once.
  const guestName = "androidguest12345678";
  const guestFixture = "a".repeat(48); // synthetic test credential
  const guestBody = JSON.stringify({ username: guestName, password: guestFixture });
  const guestStage = `${base}/api/relay/guest-handoff`;
  const guestPage = `${base}/api/guest-handoff/${guestName}`;
  assert.equal((await fetch(guestStage, { method: "POST", body: guestBody })).status, 403);
  assert.equal((await fetch(guestStage, { method: "POST", headers: hmacHeaders(guestBody, ingestSecret), body: guestBody })).status, 200);
  assert.equal((await fetch(guestPage)).status, 401);
  const gPageRes = await fetch(guestPage, { headers: { cookie } });
  assert.equal(gPageRes.status, 200);
  const gHtml = await gPageRes.text();
  assert(!gHtml.includes(guestFixture));
  assert.equal(gPageRes.headers.get("cache-control"), "no-store");
  assert.doesNotThrow(() => new Function(gHtml.match(/<script nonce="[^"]+">([\s\S]*?)<\/script>/)[1]));
  assert.equal((await fetch(guestPage, { method: "POST", headers: { cookie } })).status, 403);
  const claim = await fetch(guestPage, { method: "POST", headers: uiHeaders });
  assert.equal(claim.status, 200);
  assert.deepEqual(await claim.json(), { username: guestName, password: guestFixture });
  assert.equal((await fetch(guestPage, { method: "POST", headers: uiHeaders })).status, 410);
  assert.equal((await fetch(guestStage, { method: "POST", headers: hmacHeaders(guestBody, ingestSecret), body: guestBody })).status, 409);

  // 20) Steer Mode vs Queue Mode while target is actively streaming
  const activeStreamPayload = JSON.stringify({
    target: "carbon",
    active: true,
    runId: "run-busy-1",
    startedAt: new Date().toISOString(),
    model: "Gemini 4 Carbon High",
    statusText: "正在执行命令…",
    draftText: "正在按旧方案生成前半段…",
    steps: [{ id: "s1", kind: "cmd", title: "执行命令", detail: "npm test", status: "running", ms: null }],
  });
  await fetch(`${base}/api/relay/stream`, {
    method: "POST",
    headers: hmacHeaders(activeStreamPayload, ingestSecret),
    body: activeStreamPayload,
  });

  // 20a) Send in explicit "queue" mode: preserves live draftText & increments queuedCount without triggering steer
  const qSend = await (await fetch(`${base}/api/targets/carbon/messages`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ text: "跑完这轮再顺手查一下电量", deliveryMode: "queue" }),
  })).json();
  assert.equal(qSend.ok, true);
  assert.equal(qSend.delivery, "queue");
  assert.equal(qSend.queuedCount, 1);
  assert.equal(qSend.channel.liveStream.draftText, "正在按旧方案生成前半段…");

  const sigAfterQueue = await (await fetch(`${base}/api/relay/aborts`, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.ok(!sigAfterQueue.steers.carbon, "queue mode must NOT set steer signal");

  // 20b) Promote queued prompt via /steer endpoint OR send in default "steer" mode while busy
  const sSend = await (await fetch(`${base}/api/targets/carbon/messages`, {
    method: "POST",
    headers: { cookie, "x-butler": "1", "content-type": "application/json" },
    body: JSON.stringify({ text: "先别跑旧方案了，立刻切回 High 原档位续写！" }),
  })).json();
  assert.equal(sSend.ok, true);
  assert.equal(sSend.delivery, "steer");
  assert.equal(sSend.queuedCount, 0);

  const streamHeartbeat = await (await fetch(`${base}/api/relay/stream`, {
    method: "POST",
    headers: hmacHeaders(activeStreamPayload, ingestSecret),
    body: activeStreamPayload,
  })).json();
  assert.equal(streamHeartbeat.steered, true);
  assert.ok(streamHeartbeat.steerTs > 0);

  // 21) Work Snapshot HMAC + Hydrogen/Medium Work Estimates + 7-Machine Session Merging
  const badSnapRes = await fetch(`${base}/api/relay/work-snapshot`);
  assert.equal(badSnapRes.status, 403);
  const workSnap = await (await fetch(`${base}/api/relay/work-snapshot`, { headers: hmacHeaders("", ingestSecret) })).json();
  assert.equal(workSnap.ok, true);
  assert.ok(Array.isArray(workSnap.doing) && workSnap.doing.some((d) => d.identifier === "TON-2473"));

  const nowMs = Date.now();
  const estPayload = JSON.stringify({
    workEstimates: {
      asOf: new Date(nowMs).toISOString(),
      model: "gemini-4-hydrogen (Hydrogen)",
      items: {
        "TON-2473": {
          title: "Duo 半开首页面板布局修复",
          stage: "真机横竖握回归截图比对中",
          pct: 80,
          etaMinLow: 4,
          etaMinHigh: 9,
          etaLowAtMs: nowMs + 4 * 60e3,
          etaHighAtMs: nowMs + 9 * 60e3,
          evaluatedAtMs: nowMs,
          health: "running",
          activeNow: true,
        },
      },
      sessions: [
        {
          slug: "studio-sol", targetKey: "sol-62", who: "Sol", title: "已结束的 Sol 工作",
          stage: "历史摘要误判为执行", health: "running", activeNow: true,
          updatedAt: new Date(nowMs - 30e3).toISOString(), evaluatedAtMs: nowMs,
        },
        {
          slug: "studio-carbon", targetKey: "carbon", who: "Carbon", title: "Carbon 本轮工作",
          stage: "估算仍在执行", health: "running", activeNow: true,
          updatedAt: new Date(nowMs - 30e3).toISOString(), evaluatedAtMs: nowMs,
        },
        {
          key: "session:oldmbp-fable-local",
          slug: "oldmbp-fable-local",
          targetKey: "fable",
          who: "旧 MBP · Fable",
          machine: "旧 MBP",
          project: "Butler 调度",
          title: "多机派单巡检与关单规则观察",
          stage: "195 项单测通过，正观察下一轮自动派单",
          pct: 72,
          etaMinLow: 10,
          etaMinHigh: 20,
          etaLowAtMs: nowMs + 10 * 60e3,
          etaHighAtMs: nowMs + 20 * 60e3,
          evaluatedAtMs: nowMs,
          health: "active_multi_step",
          linkedIssue: "",
          activeNow: true,
          updatedAt: new Date(nowMs - 60e3).toISOString(),
        },
        {
          key: "session:winbox-main",
          slug: "winbox-main",
          targetKey: "",
          who: "WinBox · 看盘主控",
          machine: "WinBox",
          project: "行情监控",
          title: "美股盘前例行指标值守",
          stage: "整点自动巡检待命",
          pct: 50,
          etaMinLow: null,
          etaMinHigh: null,
          etaLowAtMs: null,
          etaHighAtMs: null,
          evaluatedAtMs: nowMs,
          health: "standing",
          linkedIssue: "",
          activeNow: true,
          updatedAt: new Date(nowMs - 300e3).toISOString(),
        },
        {
          key: "session:tonii-main",
          slug: "tonii-main",
          targetKey: "",
          who: "5090 · 主控",
          machine: "5090",
          project: "路线总览",
          title: "等待老板新指令",
          stage: "已回复完毕",
          pct: 95,
          health: "waiting_boss",
          activeNow: false,
          updatedAt: new Date(nowMs - 1800e3).toISOString(),
        },
      ],
    },
  });
  const estIngRes = await fetch(`${base}/api/ingest`, { method: "POST", headers: hmacHeaders(estPayload, ingestSecret), body: estPayload });
  assert.equal(estIngRes.status, 200);

  const viewAfterEst = await (await fetch(`${base}/api/view`, { headers: { cookie } })).json();
  assert.equal(viewAfterEst.workMeta.model, "gemini-4-hydrogen (Hydrogen)");
  const ton2473 = viewAfterEst.doing.find((d) => d.identifier === "TON-2473");
  assert.ok(ton2473 && ton2473.estimate && ton2473.estimate.etaMinLow === 4 && ton2473.estimate.etaMinHigh === 9);
  assert.ok(ton2473.progress.label.includes("真机横竖握回归截图比对中"));
  // A genuine relay heartbeat admits Carbon, never an estimate alone.
  assert.ok(viewAfterEst.doing.some((d) => d.id === "session:studio-carbon" && d.state === "running"));
  assert.ok(!viewAfterEst.doing.some((d) => d.id === "session:oldmbp-fable-local"));
  assert.ok(!viewAfterEst.doing.some((d) => d.id === "session:studio-sol"));
  // Standing session winbox-main goes to campaigns, waiting_boss tonii-main is excluded
  assert.ok(viewAfterEst.campaigns.some((c) => c.id === "session:winbox-main" && c.status === "standing"));
  assert.ok(!viewAfterEst.doing.some((d) => d.id === "session:tonii-main"));
  assert.ok(!viewAfterEst.campaigns.some((c) => c.id === "session:tonii-main"));

  // A finished relay turn disappears immediately even while an old model
  // estimate still claims the session is running.
  const endPayload = JSON.stringify({ target: "carbon", active: false });
  const ended = await fetch(`${base}/api/relay/stream`, { method: "POST", headers: hmacHeaders(endPayload, ingestSecret), body: endPayload });
  assert.equal(ended.status, 200);
  const viewAfterEnd = await (await fetch(`${base}/api/view`, { headers: { cookie } })).json();
  assert.ok(!viewAfterEnd.doing.some((d) => d.id === "session:studio-carbon"));
  assert.ok(viewAfterEnd.doing.every((d) => d.state === "running"));
});
