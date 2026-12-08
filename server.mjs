#!/usr/bin/env node
// Butler v3 —— 单文件服务端，零外部依赖（Node 22+）。
// 架构：Multica 单一真相源 + 本机脱敏遥测接入 + Telegram 原生按钮一键批准登录 + 1s SSE 多端同步。
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import zlib from "node:zlib";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const env = (k, d) => (process.env[k] ?? d);

export const CFG = {
  host: env("BUTLER_HOST", "127.0.0.1"),
  port: Number(env("BUTLER_PORT", 8090)),
  publicUrl: env("BUTLER_PUBLIC_URL", "https://butler.example.com").replace(/\/+$/, ""),
  api: env("MULTICA_API", "https://api.multica.ai").replace(/\/+$/, ""),
  workspace: env("MULTICA_WORKSPACE_ID", "00000000-0000-4000-8000-000000000057"),
  tokenFile: env("MULTICA_TOKEN_FILE", "/etc/butler-v2/multica-token"),
  secretFile: env("SESSION_SECRET_FILE", "/etc/butler-v2/session-secret"),
  ingestSecretFile: env("INGEST_SECRET_FILE", "/etc/butler-v2/ingest-secret"),
  orbitcoreEnvFile: env("ORBITCORE_ENV_FILE", "/home/ubuntu/.orbitcore/.env"),
  dataDir: env("DATA_DIR", "/var/lib/butler-v2"),
  chatProject: env("CHAT_PROJECT_ID", "00000000-0000-4000-8000-000000000058"),
  board: env("CHANNEL_BOARD", "TON-740"),
  prodAlert: env("PROD_ALERT_ISSUE", "TON-2210"),
  // The quota bars live on their own issue (12-07): the channel board holds 8KB of metadata in all, and the dispatch gates
  // on it must always have room. TON-740 is still read as a fallback while an older writer may put the bars there.
  quotaBoard: env("QUOTA_BOARD", "TON-2776"),
  enableAtlasHealth: env("ENABLE_SABLE_HEALTH", "") === "1",
  atlasHealth: env("ATLAS_HEALTH_URL", "http://127.0.0.1:4110/api/health"),
  notifyCmd: env("NOTIFY_CMD", "/home/ubuntu/.local/bin/orbitcore"),
  notifyTarget: env("NOTIFY_TARGET", "telegram"),
  dryNotify: env("NOTIFY_DRY_RUN", "") === "1",
  insecureCookie: env("INSECURE_COOKIE", "") === "1",
  newmbpCard: env("NEWMBP_SESSION_CARD", "TON-2451"),
  tgApiBaseOverride: env("TELEGRAM_API_BASE_URL", ""),
  tgBotTokenOverride: env("TELEGRAM_BOT_TOKEN", ""),
  tgChatIdOverride: env("TELEGRAM_HOME_CHANNEL", ""),
  tgAllowedOverride: env("TELEGRAM_ALLOWED_USERS", ""),
};

const TOKEN = fs.readFileSync(CFG.tokenFile, "utf8").trim();
const SECRET = fs.readFileSync(CFG.secretFile, "utf8").trim();
const INGEST_SECRET = (() => {
  try {
    const s = fs.readFileSync(CFG.ingestSecretFile, "utf8").trim();
    if (s) return s;
  } catch { /* fallback to derived key in dev/test */ }
  return crypto.createHmac("sha256", SECRET).update("butler-ingest-v3").digest("hex");
})();

fs.mkdirSync(CFG.dataDir, { recursive: true, mode: 0o700 });
const log = (...a) => console.log(new Date().toISOString(), ...a);

// ---------- 读取 Telegram 配置（绝不打印原始密钥） ----------
function loadDotEnv(filePath) {
  const out = {};
  try {
    const txt = fs.readFileSync(filePath, "utf8");
    for (const raw of txt.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      const idx = line.indexOf("=");
      if (idx <= 0) continue;
      const k = line.slice(0, idx).trim();
      let v = line.slice(idx + 1).trim();
      if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1, -1);
      out[k] = v;
    }
  } catch { /* optional in local dev */ }
  return out;
}

function getTelegramConfig() {
  const envMap = loadDotEnv(CFG.orbitcoreEnvFile);
  const token = CFG.tgBotTokenOverride || envMap.TELEGRAM_BOT_TOKEN || "";
  const chatId = CFG.tgChatIdOverride || envMap.TELEGRAM_HOME_CHANNEL || "";
  const allowedRaw = CFG.tgAllowedOverride || envMap.TELEGRAM_ALLOWED_USERS || chatId || "";
  const allowed = new Set(String(allowedRaw).split(/[,\s]+/).map((s) => s.trim()).filter(Boolean));
  const apiBase = (CFG.tgApiBaseOverride || envMap.TELEGRAM_API_BASE_URL || "https://api.telegram.org").replace(/\/+$/, "");
  return { token, chatId, allowed, apiBase };
}

async function tgApi(method, params) {
  const tg = getTelegramConfig();
  if (!tg.token) return { ok: false, skipped: true, reason: "no_token" };
  if (CFG.dryNotify && !CFG.tgApiBaseOverride) {
    log("[tg dry-run]", method, JSON.stringify({ ...params, text: params?.text ? String(params.text).slice(0, 80) : undefined }));
    return { ok: true, dryRun: true, result: { message_id: Date.now() % 100000 } };
  }
  const res = await fetch(`${tg.apiBase}/bot${tg.token}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(params),
    signal: AbortSignal.timeout(15000),
  });
  const data = await res.json().catch(() => ({ ok: false, description: `HTTP ${res.status}` }));
  if (!data.ok) throw new Error(`TG ${method}: ${data.description || res.status}`);
  return data;
}

// ---------- 小型原子持久化 ----------
function loadJson(name, fallback) {
  try { return JSON.parse(fs.readFileSync(path.join(CFG.dataDir, name), "utf8")); } catch { return fallback; }
}
function saveJson(name, value) {
  const p = path.join(CFG.dataDir, name), tmp = `${p}.${process.pid}.${Math.random().toString(36).slice(2, 6)}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value), { mode: 0o600 });
  fs.renameSync(tmp, p);
}

const DEFAULT_PROJECTS = [
  { id: "orbitapp", name: "OrbitApp", desc: "OrbitApp / OrbitCore 多端发版与节点", color: "#3D7DB8", pinned: true, archived: false, order: 1, keywords: ["orbitapp", "orbitcore", "softnet", "atlas", "ovh"] },
  { id: "butler-fleet", name: "Butler 底座", desc: "Butler 工作台、Multica 编排与 7 机底座", color: "#D7B68A", pinned: true, archived: false, order: 2, keywords: ["butler-panel", "butler-v2", "brain-hub", "shared-chats"] },
  { id: "market-desk", name: "行情监控", desc: "market-desk 盘面数据与前向研究", color: "#2E9164", pinned: true, archived: false, order: 3, keywords: ["market-desk", "ttfm", "tradingview", "数据分析"] },
  { id: "learning-coach", name: "StudyApp", desc: "AI 学习教练（回归时一键置顶为主战项目）", color: "#E07A5F", pinned: false, archived: false, order: 4, keywords: ["learning-coach", "coach", "学习教练"] },
  { id: "writing-lab", name: "写作实验室", desc: "学术论文交付与架构图谱", color: "#C87B4A", pinned: false, archived: false, order: 5, keywords: ["writing-lab", "hist10473", "b231927"] },
  { id: "investing", name: "投研分析", desc: "个股与资产基本面深度研究", color: "#8B6BB8", pinned: false, archived: false, order: 6, keywords: ["301528", "多浦乐", "投研"] },
];

const store = {
  sessions: loadJson("sessions.json", {}),      // id -> {created, last, ua, name?, approvedBy?}
  logins: loadJson("logins.json", {}),          // sha256(token) -> expiresAt
  notify: loadJson("notify.json", { asks: {}, replies: {}, alertSig: "", lastOwnerSeen: 0 }),
  read: loadJson("read.json", {}),              // channelOrThreadKey -> lastIdOrTs
  projects: loadJson("projects.json", null),    // 动态项目注册表（支持新增、改名、置顶 StudyApp、归档）
  vault: loadJson("vault_index.json", []),      // 跨机统一产物柜索引（支持 ★ 里程碑永久保留 + 定期定量自动清理）
  vaultPolicy: loadJson("vault_policy.json", { maxAgeDays: 30, maxSizeMb: 500, autoPurge: true }),
  telemetry: loadJson("telemetry.json", { fleet: null, tokens: null, github: null, warroom: null, transcripts: {}, sessionCards: {}, updatedAt: null }),
};

// ---------- 跨机产物柜（Artifact Vault）与淘汰引擎 + 多模型并发台状态 ----------
const VAULT_DIR = path.join(CFG.dataDir, "vault");
try { fs.mkdirSync(VAULT_DIR, { recursive: true, mode: 0o700 }); } catch {}

function guessVaultMime(name = "", fallback = "application/octet-stream") {
  const ext = path.extname(String(name)).toLowerCase();
  const map = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".js": "text/plain; charset=utf-8",
    ".mjs": "text/plain; charset=utf-8",
    ".ts": "text/plain; charset=utf-8",
    ".tsx": "text/plain; charset=utf-8",
    ".jsx": "text/plain; charset=utf-8",
    ".css": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    ".rs": "text/plain; charset=utf-8",
    ".go": "text/plain; charset=utf-8",
    ".swift": "text/plain; charset=utf-8",
    ".kt": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
  };
  return map[ext] || fallback || "application/octet-stream";
}

function getVaultStats() {
  const list = Array.isArray(store.vault) ? store.vault : [];
  let totalBytes = 0, pinnedBytes = 0, unpinnedBytes = 0, pinnedCount = 0;
  for (const it of list) {
    const sz = Number(it.sizeBytes || 0);
    totalBytes += sz;
    if (it.pinned) { pinnedBytes += sz; pinnedCount++; }
    else unpinnedBytes += sz;
  }
  return { count: list.length, pinnedCount, totalBytes, pinnedBytes, unpinnedBytes };
}

function runVaultJanitor(force = false) {
  const pol = store.vaultPolicy || { maxAgeDays: 30, maxSizeMb: 500, autoPurge: true };
  if (!force && pol.autoPurge === false) return { removedCount: 0, freedBytes: 0 };
  const maxAgeMs = Math.max(1, Number(pol.maxAgeDays || 30)) * 86400e3;
  const maxBytes = Math.max(20, Number(pol.maxSizeMb || 500)) * 1024 * 1024;
  const now = Date.now();
  const list = Array.isArray(store.vault) ? [...store.vault] : [];

  const pinned = [];
  const unpinned = [];
  for (const it of list) {
    if (it.pinned) pinned.push(it);
    else unpinned.push(it);
  }
  // Sort unpinned newest first so oldest get evicted first
  unpinned.sort((a, b) => Date.parse(b.createdAt || 0) - Date.parse(a.createdAt || 0));

  const keptUnpinned = [];
  const evicted = [];
  let runningBytes = 0;
  for (const it of unpinned) {
    const age = now - (Date.parse(it.createdAt || 0) || now);
    const sz = Number(it.sizeBytes || 0);
    if (age > maxAgeMs || (runningBytes + sz > maxBytes)) {
      evicted.push(it);
    } else {
      runningBytes += sz;
      keptUnpinned.push(it);
    }
  }

  let freedBytes = 0;
  for (const it of evicted) {
    freedBytes += Number(it.sizeBytes || 0);
    if (it.storedFile) {
      try { fs.unlinkSync(path.join(VAULT_DIR, path.basename(it.storedFile))); } catch {}
    }
  }
  if (evicted.length) {
    store.vault = [...pinned, ...keptUnpinned].sort((a, b) => Date.parse(b.createdAt || 0) - Date.parse(a.createdAt || 0));
    saveJson("vault_index.json", store.vault);
  }
  return { removedCount: evicted.length, freedBytes };
}

function saveToVault(buf, meta = {}) {
  if (!Buffer.isBuffer(buf) || !buf.length || buf.length > 20 * 1024 * 1024) return null;
  try { fs.mkdirSync(VAULT_DIR, { recursive: true, mode: 0o700 }); } catch {}
  const sha = crypto.createHash("sha1").update(buf).digest("hex");
  store.vault = Array.isArray(store.vault) ? store.vault : [];
  const existing = store.vault.find((x) => x.sha1 === sha);
  if (existing) {
    let dirty = false;
    if (meta.project && existing.project === "other") {
      existing.project = clean(meta.project, 36);
      dirty = true;
    }
    if (meta.sourcePath && !existing.sourcePath) {
      existing.sourcePath = clean(meta.sourcePath, 600);
      dirty = true;
    }
    if (dirty) saveJson("vault_index.json", store.vault);
    return existing;
  }
  const rawName = clean(meta.name || "artifact.bin", 120).replace(/[\\/]/g, "_") || "artifact.bin";
  const safeSuffix = rawName.replace(/[^A-Za-z0-9._\u4e00-\u9fa5-]+/g, "_").slice(-80);
  const id = `v_${Date.now().toString(36)}_${sha.slice(0, 8)}`;
  const storedFile = `${id}_${safeSuffix}`;
  fs.writeFileSync(path.join(VAULT_DIR, storedFile), buf, { mode: 0o600 });
  const item = {
    id,
    sha1: sha,
    name: rawName,
    sourcePath: clean(meta.sourcePath || "", 600),
    storedFile,
    mime: guessVaultMime(rawName, meta.mime),
    sizeBytes: buf.length,
    kind: meta.kind === "deliverable" ? "deliverable" : "upload",
    project: clean(meta.project || "other", 36),
    sourceHost: clean(meta.sourceHost || "web", 24),
    pinned: Boolean(meta.pinned) || /FINAL|里程碑|终稿|certificate/i.test(rawName),
    createdAt: meta.mtime ? new Date(Number(meta.mtime)).toISOString() : new Date().toISOString(),
  };
  store.vault.unshift(item);
  saveJson("vault_index.json", store.vault);
  runVaultJanitor(false);
  return item;
}

const ARENA_CATALOG = [
  { id: "minimax-m4", label: "MiniMax M4 High", vendor: "minimax", tag: "审美灵动 · 创意破界" },
  { id: "claude-opus-5-5", label: "Claude Opus 5.5", vendor: "anthropic", tag: "复杂架构 · 深度攻坚" },
  { id: "claude-fable-5-2", label: "Claude Fable 5.2", vendor: "anthropic", tag: "品味机制 · 严密审校" },
  { id: "gpt-6.2-astra", label: "GPT-6.2 Astra XHigh", vendor: "openai", tag: "最新全能 · 空间发散" },
  { id: "gpt-6.2-sol", label: "GPT-6.2 Sol XHigh", vendor: "openai", tag: "异厂红队 · 严密数理" },
  { id: "gemini-4-neon-xhigh", label: "Gemini 4 Neon XHigh", vendor: "google", tag: "全局统筹 · 发散整合" },
  { id: "gemini-4-carbon-high", label: "Gemini 4 Carbon High", vendor: "google", tag: "工程全栈 · 主力高产" },
  { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", vendor: "anthropic", tag: "敏捷编码 · 快速均衡" },
  { id: "gpt-6.1-terra", label: "GPT-6.1 Terra", vendor: "openai", tag: "快速对照 · 稳健推理" },
  { id: "gemini-4-hydrogen-high", label: "Gemini 4 Hydrogen High", vendor: "google", tag: "极速轻量 · 高性价比" },
  { id: "grok-4.7-build-fast", label: "Grok 4.7 Fast", vendor: "xai", tag: "另类视角 · 直觉突围" },
];
const DIRECTOR_BY_TARGET = {
  butler: { modelId: "gemini-4-neon-xhigh", label: "Butler · Neon 主控" },
  carbon: { modelId: "gemini-4-carbon-high", label: "Carbon 主控" },
  "oldmbp-opus": { modelId: "claude-opus-5-5", label: "Opus 5.5 主控" },
  fable: { modelId: "claude-fable-5-2", label: "Fable 5.2 主控" },
  "sol-62": { modelId: "gpt-6.2-sol", label: "Sol 6.2 主控" },
};
const arenaRuns = new Map();       // runId -> runObj
for (const savedRun of loadJson("arena_runs.json", [])) {
  if (savedRun?.id) arenaRuns.set(savedRun.id, savedRun);
}
function persistArenaRuns() {
  try {
    const arr = [...arenaRuns.values()].slice(-30);
    saveJson("arena_runs.json", arr);
  } catch {}
}
const arenaContinueQueue = new Map(); // jobId -> { dispatched, req }
const recommendQueue = new Map();   // recId -> { req, resolve, timer }
const fileResolveQueue = new Map(); // reqId -> { req, resolve, timer }
// File bytes stay on the fleet unless the authenticated user explicitly asks
// for a browser download. The existing Studio file worker owns both queues.
const deliveryJobs = new Map();
const deliveryHosts = new Set(["studio", "oldmbp", "newmbp", "winbox", "tonii", "zenbook"]);
const releaseNameRe = /^orbitapp-(?:android-[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-[0-9]{1,12}\.apk|windows-[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-(?:x64|arm64)\.msi)$/;
const DELIVERY_TTL = 60 * 60 * 1000;
let lastDeliveryCleanup = 0;
const deliveryDir = () => path.join(CFG.dataDir, "release-downloads");
function deliveryView(j) {
  const { id, status, target, folder, name, bytes, sha256, route, source, sourceRoute, error, elapsedMs, download, createdAt, finishedAt } = j;
  return { id, status, target, folder, name, bytes, sha256, route, source, sourceRoute, error, elapsedMs, download, createdAt, finishedAt };
}
function pruneDeliveries() {
  const now = Date.now();
  for (const j of deliveryJobs.values()) {
    if (["queued", "running"].includes(j.status) && now - j.createdAt > 10 * 60 * 1000) {
      j.status = "failed"; j.error = "传输超时；可安全重试，不会覆盖现有文件"; j.finishedAt = now;
    }
    if (j.finishedAt && now - j.finishedAt > DELIVERY_TTL) deliveryJobs.delete(j.id);
  }
  // No filesystem scan in the worker's hot poll path.
  if (now - lastDeliveryCleanup < 10 * 60 * 1000) return;
  lastDeliveryCleanup = now;
  // Only the fixed temporary fallback namespace; never touch APK/MSI or vault files.
  try {
    for (const name of fs.readdirSync(deliveryDir())) {
      if (!/^artifact-fl_[a-z0-9]+_[a-f0-9]+\.bin$/.test(name)) continue;
      const fp = path.join(deliveryDir(), name), st = fs.lstatSync(fp);
      if (st.isFile() && now - st.mtimeMs > DELIVERY_TTL && !deliveryJobs.has(name.slice(9, -4))) fs.unlinkSync(fp);
    }
  } catch {}
}
setInterval(pruneDeliveries, 10 * 60 * 1000).unref();

// Only controller-generated Android guest credentials, in RAM for one
// authenticated reveal. Never persisted in telemetry, vault, or chats.
const guestHandoffs = new Map();
const guestNamePattern = /^androidguest[0-9]{8,14}$/;
const guestPasswordPattern = /^[a-f0-9]{48}$/;
const GUEST_HANDOFF_MS = 15 * 60 * 1000;

const opsJobs = new Map();          // opsId -> jobObj

function smartHeuristicRecommend(prompt = "", quota = null) {
  const p = String(prompt || "").toLowerCase();
  const usedByVendor = { google: 20, anthropic: 50, openai: 30, xai: 15, minimax: null, codebuddy: 60 };
  for (const r of (quota?.rows || [])) {
    const qid = String(r.id || "").toLowerCase();
    const u = Number(r.used_pct ?? 40);
    if (qid.includes("claude")) usedByVendor.anthropic = u;
    else if (qid.includes("agy") || qid.includes("gemini")) usedByVendor.google = u;
    else if (qid.includes("codex") || qid.includes("openai")) usedByVendor.openai = u;
    else if (qid.includes("grok")) usedByVendor.xai = u;
    else if (qid.includes("minimax")) usedByVendor.minimax = u;
    else if (qid.includes("codebuddy")) usedByVendor.codebuddy = u;
  }
  const claudeTight = usedByVendor.anthropic >= 88;
  const mmUsed = usedByVendor.minimax != null ? usedByVendor.minimax : usedByVendor.codebuddy;
  const cbOk = mmUsed < 98.5;
  if (/审美|视觉|动画|交互|设计|界面|ui|ux|原型|发散|头脑风暴|灵感|按钮|地图/.test(p)) {
    const models = [
      ...(cbOk ? ["minimax-m4"] : []),
      ...(claudeTight ? [] : ["claude-opus-5-5", "claude-fable-5-2"]),
      "gpt-6.2-astra",
      "gemini-4-carbon-high",
      "gemini-4-neon-xhigh",
    ].slice(0, 6);
    return {
      models,
      mode: "diverge",
      variants: 3,
      reason: "识别为审美/交互发散命题，集结 MiniMax M4 + Opus + Fable + Astra + Carbon/Neon 同题各出 3 版并由主控收敛矩阵",
      usedModel: "Quota-Aware Smart Router",
    };
  }
  if (/审查|红队|挑刺|漏洞|review|bug|风险/.test(p)) {
    const models = claudeTight
      ? ["gemini-4-carbon-high", "gpt-6.2-sol", "grok-4.7-build-fast"]
      : ["claude-opus-5-5", "gpt-6.2-sol", "gemini-4-carbon-high"];
    return {
      models,
      mode: "redteam",
      variants: 1,
      reason: claudeTight
        ? `识别为红队挑刺任务，Claude 池已用 ${Math.round(usedByVendor.anthropic)}% 偏紧，推荐 Carbon 主笔 + Sol 与 Grok 异厂挑错`
        : "识别为架构/代码红队审查，推荐 Opus 5.5 主笔 + 异厂 Sol 6.2 与 Carbon 独立挑刺并收敛结论",
      usedModel: "Quota-Aware Smart Router",
    };
  }
  if (/架构|选型|收敛|方案|机制|重构|设计模式|路线/.test(p)) {
    const models = claudeTight
      ? ["gemini-4-neon-xhigh", "gpt-6.2-sol", "gpt-6.2-astra", "gemini-4-carbon-high"]
      : ["claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-sol", "gemini-4-neon-xhigh"];
    return {
      models,
      mode: "diverge",
      variants: 3,
      reason: "识别为架构与机制方案推演，推荐四路主力同题梯度发散 + 当前主控亲自收敛矩阵",
      usedModel: "Quota-Aware Smart Router",
    };
  }
  if (/论文|润色|段落|英文|essay|学术|文案|摘要/.test(p)) {
    const models = claudeTight
      ? ["gemini-4-carbon-high", "gpt-6.2-astra"]
      : ["claude-fable-5-2", "gemini-4-carbon-high", ...(cbOk ? ["minimax-m4"] : ["gpt-6.1-terra"])];
    return {
      models,
      mode: "parallel",
      variants: 1,
      reason: "识别为文本品味与结构打磨，推荐 Fable 5.2 + Carbon + MiniMax M4 并排比选并收敛",
      usedModel: "Quota-Aware Smart Router",
    };
  }
  if (/回测|nq|ttfm|期货|统计|概率|数学|sql|算法/.test(p)) {
    return {
      models: claudeTight ? ["gpt-6.2-sol", "gemini-4-neon-xhigh"] : ["gpt-6.2-sol", "gemini-4-neon-xhigh", "claude-opus-5-5"],
      mode: "parallel",
      variants: 1,
      reason: "识别为数理统计与量化推导，优先勾选数理最严密的 GPT-6.2 Sol XHigh 与 Neon XHigh 独立验算",
      usedModel: "Quota-Aware Smart Router",
    };
  }
  const models = claudeTight
    ? ["gemini-4-neon-xhigh", "gpt-6.2-astra", "gpt-6.2-sol", ...(cbOk ? ["minimax-m4"] : ["grok-4.7-build-fast"])]
    : ["claude-opus-5-5", "gpt-6.2-astra", "gemini-4-neon-xhigh", ...(cbOk ? ["minimax-m4"] : ["claude-fable-5-2"])];
  return {
    models,
    mode: "diverge",
    variants: 3,
    reason: "多厂家旗舰发散阵容，同题独立产出并由当前主控自动汇总收敛矩阵",
    usedModel: "Quota-Aware Smart Router",
  };
}

function getOrderedProjects(includeArchived = false) {
  const list = Array.isArray(store.projects) && store.projects.length ? store.projects : DEFAULT_PROJECTS;
  const byId = new Map();
  for (const p of DEFAULT_PROJECTS) byId.set(p.id, { ...p });
  for (const p of list) {
    if (!p?.id) continue;
    const prev = byId.get(p.id) || {};
    const migratedName = (p.id === "market-desk" && (p.name === "NQ量化" || !p.name)) ? "行情监控" : (p.name || prev.name || p.id);
    byId.set(p.id, { ...prev, ...p, name: migratedName });
  }
  const merged = [...byId.values()].filter((p) => includeArchived || !p.archived);
  return merged.sort((a, b) => (Number(Boolean(b.pinned)) - Number(Boolean(a.pinned))) || ((a.order ?? 99) - (b.order ?? 99)) || String(a.name).localeCompare(String(b.name)));
}

// ---------- Multica 客户端 ----------
async function mc(method, p, body) {
  const headers = { Authorization: `Bearer ${TOKEN}`, "X-Workspace-ID": CFG.workspace };
  let payload;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) { headers["content-type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(CFG.api + p, { method, headers, body: payload, signal: AbortSignal.timeout(25000) });
  if (!res.ok) throw new Error(`multica ${method} ${p} -> ${res.status} ${(await res.text()).slice(0, 200)}`);
  return res.status === 204 ? null : res.json();
}

// ---------- 展示辅助（升级至 37 Agent 岗位-模型命名） ----------
const EXACT_ROLE = {
  Mika: "Butler", "Mika-X": "Butler（备）", "Mika-Sol": "Butler", "Mika-Opus": "Butler",
  Sage: "顾问", "Sage-Fable": "顾问 Fable",
  Architect: "架构师", "Architect-Opus": "架构师",
  Expert: "专家", "Expert-Astra": "专家",
  Builder: "工程师", "Builder-C": "前端工程师", "Builder-Opus": "主力工程师",
  "Builder-Astra": "工程师", "Builder-Astra-S": "Mac 工程师", "Builder-Astra-M": "Mac Studio 工程师",
  "Builder-Terra": "工程师", "Builder-Sol-W": "Win 工程师", "Builder-Sonnet-W": "Win 工程师",
  "Builder-Neon": "工程师", "Builder-Neon-W": "Win 工程师",
  QA: "验收", "QA-C": "验收", "QA-Astra": "验收", "QA-Sonnet": "验收",
  "QA-Neon-S": "Mac 验收", "QA-Neon-W": "Win 验收", "QA-Sol-S": "Mac 验收", "QA-Sol-M": "Studio 验收",
  "Runner-Hydrogen": "真机执行", "Release-Opus": "发版官", "Editor-Carbon": "文档与文案",
  "Scout-Grok": "研究员", "Draft-Grok": "方案起草", "Coder-DeepSeek": "开发（国产）",
  "Reviewer-Kimi": "代码评审", "Chore-Hunyuan": "日常助理",
  Patrol: "巡检", Clerk: "助理", Scout: "研究员", Draft: "设计",
  "CB-GLM": "工程师（国产）", "CB-Flash": "助理（国产）",
};

export function roleForName(name) {
  if (!name) return "";
  if (EXACT_ROLE[name]) return EXACT_ROLE[name];
  const prefix = String(name).split("-")[0];
  const map = {
    Mika: "Butler", Sage: "顾问", Architect: "架构师", Expert: "专家",
    Builder: "工程师", QA: "验收", Runner: "真机执行", Release: "发版官",
    Editor: "文档", Scout: "研究员", Draft: "方案", Coder: "开发",
    Reviewer: "评审", Chore: "助理", Patrol: "巡检",
  };
  return map[prefix] || name;
}

export function modelName(id) {
  if (!id) return "";
  const s = String(id).split("/").pop();
  const fixed = {
    "glm-5.3": "GLM-5.3", "glm-5.3-flash": "GLM-5.3 Flash",
    "deepseek-v4.1-flash": "DeepSeek V4.1", "kimi-k3.1-pro": "Kimi K3.1",
    hy4free: "混元",
  };
  if (fixed[s]) return fixed[s];
  let m;
  if ((m = s.match(/^claude-([a-z]+)-(\d+)-(\d+)$/))) return `Claude ${cap(m[1])} ${m[2]}.${m[3]}`;
  if ((m = s.match(/^gpt-([\d.]+)-([a-z]+)$/))) return `GPT-${m[1]} ${cap(m[2])}`;
  if ((m = s.match(/^gemini-([\d.]+)-([a-z]+)(?:-(high|medium|low))?$/))) return `Gemini ${m[1]} ${cap(m[2])}`;
  if ((m = s.match(/^grok-([\d.]+)(.*)$/))) return `Grok ${m[1]}${m[2] ? " " + m[2].replace(/-/g, " ").trim() : ""}`;
  return s;
}
const cap = (w) => (w ? w[0].toUpperCase() + w.slice(1) : "");

function plainTitle(issue) {
  const b = issue?.metadata?.brief;
  if (typeof b === "string" && b.trim()) return b.trim();
  return String(issue?.title || "")
    .replace(/^\s*\[?TON-\d+\]?\s*[:：·\-]?\s*/i, "")
    .replace(/\s*[（(][^（）()]*(?:Closes|Fixes|#\d|TON-\d|串行|P\d\b)[^（）()]*[）)]\s*/gi, " ")
    .replace(/\s+/g, " ").trim();
}

function parseJsonish(v) {
  if (v && typeof v === "object") return v;
  if (typeof v !== "string") return null;
  try { return JSON.parse(v); } catch { return { q: v }; }
}

function agentLabel(agents, id) {
  const a = agents.get(id);
  if (!a) return { name: "", role: "", model: "" };
  return { name: a.name, role: roleForName(a.name), model: modelName(a.model) };
}

export function detectDeviceLabel(ua = "", hint = "") {
  const u = String(ua || "");
  const h = clean(hint, 36);
  let device = "浏览器";
  if (/Surface Duo/i.test(u)) device = "Surface Duo";
  else if (/SM-F9|Galaxy.*Fold|Fold/i.test(u)) device = "Galaxy Fold";
  else if (/GRL-|Mate\s*XT|HUAWEI|HarmonyOS|HMSCore/i.test(u)) device = "华为三折叠";
  else if (/iPhone/i.test(u)) device = "iPhone";
  else if (/iPad/i.test(u)) device = "iPad";
  else if (/Android/i.test(u)) device = "Android 手机";
  else if (/Windows NT/i.test(u)) device = "Windows 电脑";
  else if (/Macintosh|Mac OS X/i.test(u)) device = "Mac";
  else if (/Linux/i.test(u)) device = "Linux";

  let browser = "";
  if (/Edg\//i.test(u)) browser = "Edge";
  else if (/CriOS|Chrome\//i.test(u)) browser = "Chrome";
  else if (/Firefox\//i.test(u)) browser = "Firefox";
  else if (/Safari\//i.test(u) && !/Chrome/i.test(u)) browser = "Safari";

  const base = browser ? `${device} · ${browser}` : device;
  if (!h) return base;
  if (device.includes(h) || h.includes(device)) return browser ? `${h} · ${browser}` : h;
  return `${h} · ${base}`;
}

function sessionPubKey(sid) {
  return crypto.createHash("sha256").update(sid + ":" + SECRET).digest("hex").slice(0, 12);
}

// ---------- 额度匀速基准线计算 ----------
function parseHoursLeft(detail = "") {
  const m = String(detail).match(/剩\s*([\d.]+)\s*小时/);
  if (m) return Number(m[1]);
  const m2 = String(detail).match(/([\d.]+)\s*小时后重置/);
  if (m2) return Number(m2[1]);
  return null;
}

function parseResetHoursLeft(resetStr = "") {
  const m = String(resetStr).match(/^(\d{2})-(\d{2})\s+(\d{2}):(\d{2})$/);
  if (!m) return null;
  const now = new Date();
  // TON-740 timestamps are UTC+8 (Asia/Shanghai)
  const year = now.getUTCFullYear();
  const buildMs = (y) => Date.UTC(y, Number(m[1]) - 1, Number(m[2]), Number(m[3]) - 8, Number(m[4]));
  let target = buildMs(year);
  if (target < Date.now() - 12 * 3600e3) target = buildMs(year + 1);
  const diffH = (target - Date.now()) / 3600e3;
  if (diffH < -24 || diffH > 800) return null;
  return Math.max(0, diffH);
}

export function computePacePct(row, allocMap = new Map()) {
  const id = String(row.id || row.name || "").toLowerCase();
  const group = String(row.group || "");
  let windowH = null;
  if (row.window === "5h" || group.includes("5 小时") || group.includes("5小时")) windowH = 5;
  else if (row.window === "weekly" || group.includes("周") || group.includes("7 日") || group.includes("7日")) windowH = 168;
  else if (group.includes("每月") || id === "codebuddy") windowH = 30 * 24;

  let hoursLeft = null;
  const allocKey = id.includes("grok") ? "grok"
    : id.includes("codex") ? "codex"
    : id.includes("claude") ? "claude"
    : id.includes("agy") || id.includes("gemini") ? "gemini"
    : id.includes("codebuddy") ? "codebuddy" : "";
  if (allocKey && allocMap.has(allocKey) && windowH !== 5) {
    const a = allocMap.get(allocKey);
    if (typeof a.hours_left === "number" && isFinite(a.hours_left)) hoursLeft = a.hours_left;
  }
  if (hoursLeft == null) hoursLeft = parseHoursLeft(row.detail);
  if (hoursLeft == null && row.reset && row.reset !== "01-01 08:00") hoursLeft = parseResetHoursLeft(row.reset);

  if (windowH == null || hoursLeft == null) return null;
  const elapsed = Math.max(0, Math.min(windowH, windowH - hoursLeft));
  return Math.round((elapsed / windowH) * 1000) / 10;
}

function enrichQuota(quotaRaw, allocRaw) {
  if (!quotaRaw || !Array.isArray(quotaRaw.rows)) return null;
  const allocMap = new Map();
  if (allocRaw && Array.isArray(allocRaw.agents)) {
    for (const a of allocRaw.agents) allocMap.set(String(a.id || "").toLowerCase(), a);
  }
  const enrichRow = (r) => {
    const pacePct = computePacePct(r, allocMap);
    const items = Array.isArray(r.items) ? r.items.map((it) => ({ ...it, pace_pct: computePacePct(it, allocMap) })) : undefined;
    return { ...r, pace_pct: pacePct, ...(items ? { items } : {}) };
  };
  return {
    asOf: quotaRaw.as_of || null,
    policy: allocRaw?.detail || null,
    rows: quotaRaw.rows.map(enrichRow),
  };
}

// ---------- 提取交付截图（仅白名单 https://static.multica.ai 或相对 /api/） ----------
const imgCache = new Map(); // issueId -> { updatedAt, images }
const IMG_RE = /!\[([^\]]*)\]\((https:\/\/static\.multica\.ai\/[^)\s]+)\)/g;
function extractImagesFromText(txt = "") {
  const out = [];
  for (const m of String(txt).matchAll(IMG_RE)) out.push({ alt: m[1] || "截图", url: m[2] });
  return out;
}
async function getIssueImages(issue) {
  if (!issue?.id) return [];
  const cached = imgCache.get(issue.id);
  if (cached && cached.updatedAt === issue.updated_at) return cached.images;
  const seen = new Set();
  const images = [];
  let lastComment = "";
  const add = (url, alt) => {
    if (!url || seen.has(url) || !/^https:\/\/static\.multica\.ai\//.test(url)) return;
    seen.add(url);
    images.push({ url, alt: clean(alt || "截图", 60) });
  };
  for (const im of extractImagesFromText(issue.description || "")) add(im.url, im.alt);
  try {
    const cs = await mc("GET", `/api/issues/${issue.id}/comments`);
    const arr = Array.isArray(cs) ? cs : [];
    for (const c of arr.slice(-10)) {
      for (const im of extractImagesFromText(c.content || "")) add(im.url, im.alt);
      for (const f of (c.attachments || [])) {
        if (/^image\//.test(f.content_type || "")) add(f.download_url || f.url, f.filename);
      }
    }
    if (arr.length) {
      lastComment = stripMd(arr[arr.length - 1]?.content || "").slice(0, 260);
    }
  } catch { /* ignore */ }
  const trimmed = images.slice(0, 6);
  imgCache.set(issue.id, { updatedAt: issue.updated_at, images: trimmed, lastComment });
  return trimmed;
}

function buildIssueRecentContext(issue) {
  if (!issue) return "";
  const lastComment = imgCache.get(issue.id)?.lastComment || "";
  return [
    issue.metadata?.progress ? `进度:${issue.metadata.progress}` : "",
    issue.metadata?.brief ? `摘要:${issue.metadata.brief}` : "",
    lastComment ? `最新进展:${lastComment}` : "",
    stripMd(issue.description || "").slice(0, 220),
  ].filter(Boolean).join(" | ").slice(0, 480);
}

// ---------- 7+1 核心常驻基础设施骨架（砍掉临时插拔平板噪音） ----------
const DEFAULT_FLEET = [
  { id: "studio", name: "Mac Studio", role: "主脑总控 · 5 主控常驻", os: "macOS", status: "unknown", note: "等待同步" },
  { id: "ovh-sgp", name: "OVH 新加坡云", role: "8C 22G · 6 槽 Linux CI", os: "Linux", status: "unknown", note: "等待同步" },
  { id: "newmbp", name: "新 MBP", role: "主力开发 · 随身端", os: "macOS", status: "unknown", note: "等待同步" },
  { id: "oldmbp", name: "旧 MBP", role: "48G 弹性算力翼", os: "macOS", status: "unknown", note: "等待同步" },
  { id: "winbox", name: "WinBox", role: "Win 构建 · 行情监控", os: "Windows", status: "unknown", note: "等待同步" },
  { id: "tonii", name: "5090 台式机", role: "高算力 · x64 验收", os: "Windows", status: "unknown", note: "等待同步" },
  { id: "zenbook", name: "骁龙本", role: "ARM64 真机", os: "Windows", status: "unknown", note: "等待同步" },
  { id: "macmini", name: "美区 Mac mini", role: "生产控制台", os: "macOS", status: "unknown", note: "等待同步" },
];

// ---------- 五大主通道（全部 100% 收口至 Mac Studio 24/7 常驻直连，移除 5090 桌面冗余入口） ----------
//   - butler      : 我本人（00f35f9d 常驻 Mac Studio，Gemini 4 Neon XHigh）
//   - carbon      : Carbon 主控（cec26941 常驻 Mac Studio，Gemini 4 Carbon High）
//   - oldmbp-opus : Opus 5.5 主控（c8965948 收口 Mac Studio，claude --resume）
//   - fable       : Fable 5.2 主控（7dbbd2a8 收口 Mac Studio，claude --resume）
//   - sol-62      : Sol 6.2 XHigh（Mac Studio Codex CLI，共享全员对话记录与 7 机权限）
export const CHAT_TARGETS = [
  { key: "butler", name: "Butler（我 · Mac Studio）", short: "Butler（我）", desc: "Mac Studio 24/7 · Gemini 4 Neon XHigh", mode: "agy_relay", cardTarget: "studio-brain", machine: "studio", primary: true, readonly: false },
  { key: "carbon", name: "Carbon（Mac Studio）", short: "Carbon", desc: "Mac Studio 24/7 · Gemini 4 Carbon High", mode: "agy_relay", cardTarget: "carbon", machine: "studio", primary: true, readonly: false },
  { key: "oldmbp-opus", name: "Opus 主控（Mac Studio）", short: "Opus", desc: "Mac Studio · 原生 Claude Desktop Remote · 同一原会话", mode: "claude_remote", cardTarget: "oldmbp-opus", machine: "studio", primary: true, readonly: false },
  { key: "fable", name: "Fable（Mac Studio）", short: "Fable", desc: "Mac Studio · 原生 Claude Desktop Remote · 同一原会话", mode: "claude_remote", cardTarget: "fable", machine: "studio", primary: true, readonly: false },
  { key: "sol-62", name: "Sol 6.2（Mac Studio）", short: "Sol 6.2", desc: "Mac Studio 24/7 · GPT-6.2 Sol XHigh", mode: "codex_relay", cardTarget: "sol-62", machine: "studio", primary: true, readonly: false },
  { key: "market-desk", name: "数据分析（WinBox）", short: "数据分析", desc: "WinBox 原 Claude 对话 · 只读历史同步", mode: "readonly", cardTarget: "winbox-main", machine: "winbox", primary: false, readonly: true },
];

// ---------- 实时执行中止信号表、实时引导转向表（Steer）、极速唤醒表、内存级真流式状态与频道秒切热池 ----------
const abortMap = new Map();
const steerMap = new Map();
const wakeMap = new Map();
// One version for the existing in-memory signal maps. Older relays still get an
// immediate snapshot; newer clients may wait for a change on the same endpoint.
const relaySignalBoot = crypto.randomUUID();
let relaySignalVersion = 0;
const relaySignalWaiters = new Set();
function relaySignalCursor() { return `${relaySignalBoot}:${relaySignalVersion}`; }
function setRelaySignal(map, key, ts) {
  map.set(key, ts);
  relaySignalVersion++;
  // Respond after the current synchronous set of mutations (e.g. steer + wake).
  queueMicrotask(() => {
    for (const finish of relaySignalWaiters) finish();
  });
}
function clearRelaySignal(map, key) {
  if (!map.delete(key)) return;
  relaySignalVersion++;
  queueMicrotask(() => {
    for (const finish of relaySignalWaiters) finish();
  });
}
function relaySignalSnapshot() {
  return { ok: true, cursor: relaySignalCursor(), aborts: getActiveAborts(),
    steers: getActiveSteers(), wakes: getActiveWakes() };
}
async function waitRelaySignal(res, cursor, requestedWait) {
  const wait = Math.min(25_000, Math.max(0, Number(requestedWait) || 0));
  if (!wait || cursor !== relaySignalCursor() || relaySignalWaiters.size >= 64 || res.destroyed) return;
  // No await between the comparison above and registration below, so no lost wake.
  await new Promise(resolve => {
    let timer;
    const finish = () => {
      clearTimeout(timer);
      relaySignalWaiters.delete(finish);
      res.removeListener("close", finish);
      resolve();
    };
    relaySignalWaiters.add(finish);
    res.once("close", finish);
    timer = setTimeout(finish, wait);
  });
}
const liveStreams = new Map(); // canonical target.key -> { active, runId, startedAt, updatedAt, model, statusText, thinkingText, draftText, steps, usage, queuedCount }
let cachedAgentsMap = new Map();       // agentId -> agentObj
const targetCardCache = new Map();     // tag -> { issue: obj|null, resolvedAt: ms }
const cardCommentsCache = new Map();   // cardId -> { comments: [], typing: false, fetchedAt: ms }
const cardRefreshInFlight = new Map(); // tag -> Promise

function getActiveAborts() {
  const cutoff = Date.now() - 5 * 60e3;
  const out = {};
  for (const [k, ts] of abortMap) {
    if (ts < cutoff) abortMap.delete(k);
    else out[k] = ts;
  }
  return out;
}

function getActiveSteers() {
  const cutoff = Date.now() - 5 * 60e3;
  const out = {};
  for (const [k, ts] of steerMap) {
    if (ts < cutoff) steerMap.delete(k);
    else out[k] = ts;
  }
  return out;
}

function getActiveWakes() {
  const cutoff = Date.now() - 3 * 60e3;
  const out = {};
  for (const [k, ts] of wakeMap) {
    if (ts < cutoff) wakeMap.delete(k);
    else out[k] = ts;
  }
  return out;
}

function sanitizeSteps(steps) {
  if (!Array.isArray(steps)) return [];
  return steps.slice(-40).map((s, idx) => ({
    id: clean(s?.id || `s-${idx}`, 48),
    kind: clean(s?.kind || "tool", 24),
    title: clean(s?.title || "执行步骤", 120),
    detail: clean(s?.detail || "", 260),
    status: s?.status === "done" || s?.status === "err" ? s.status : "running",
    ms: Number.isFinite(Number(s?.ms)) ? Math.max(0, Math.round(Number(s.ms))) : null,
  }));
}

function extractButlerTrace(raw) {
  const s = String(raw || "");
  const m = s.match(/\n*<!--\s*butler-trace:([\s\S]*?)-->\s*$/);
  if (!m) return { text: s, trace: null };
  try {
    const parsed = JSON.parse(m[1].trim());
    return { text: s.slice(0, m.index).trim(), trace: parsed && typeof parsed === "object" ? parsed : null };
  } catch {
    return { text: s.slice(0, m.index).trim(), trace: null };
  }
}

// ---------- SSE 客户端广播 ----------
const sseClients = new Set(); // { res, sessionId }
function sseWrite(res, event, data) {
  try {
    res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
  } catch { /* broken pipe handled on close */ }
}
function broadcast(event, data) {
  for (const c of sseClients) sseWrite(c.res, event, data);
}
setInterval(() => {
  for (const c of sseClients) {
    try { c.res.write(": ping\n\n"); } catch { sseClients.delete(c); }
  }
}, 25000).unref();

// ---------- 跨设备 Telegram 批准登录 ----------
const loginReqs = new Map(); // id -> reqObj
const loginStreams = new Map(); // id -> Set(res)
let reqTimes = [];
const LOGIN_REQ_TTL_MS = 5 * 60e3;

function pruneLoginReqs() {
  const now = Date.now();
  let changed = false;
  for (const [id, r] of loginReqs) {
    if (r.status === "pending" && r.expiresAt <= now) {
      r.status = "expired";
      changed = true;
      notifyLoginWaiters(id, r);
      updateTgLoginMessage(r, `⌛ 登录请求已过期\n\n设备：${r.deviceLabel}\n核对码：${r.code}`).catch(() => {});
    }
    if (now - r.createdAt > 30 * 60e3) {
      loginReqs.delete(id);
      loginStreams.delete(id);
    }
  }
  if (changed) broadcast("pending_login", getPendingLoginList());
}
setInterval(pruneLoginReqs, 10000).unref();

function getPendingLoginList() {
  const now = Date.now();
  const out = [];
  for (const r of loginReqs.values()) {
    if (r.status === "pending" && r.expiresAt > now) {
      out.push({ id: r.id, code: r.code, deviceLabel: r.deviceLabel, createdAt: new Date(r.createdAt).toISOString(), expiresAt: new Date(r.expiresAt).toISOString() });
    }
  }
  return out.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
}

function notifyLoginWaiters(id, r) {
  const set = loginStreams.get(id);
  if (!set) return;
  const payload = { id: r.id, status: r.status, decidedBy: r.decidedBy || null, expiresAt: new Date(r.expiresAt).toISOString() };
  for (const res of set) sseWrite(res, "status", payload);
}

async function updateTgLoginMessage(r, text) {
  if (!r.tgChatId || !r.tgMessageId) return;
  await tgApi("editMessageText", {
    chat_id: r.tgChatId,
    message_id: r.tgMessageId,
    text,
    reply_markup: { inline_keyboard: [] },
  }).catch((e) => log("tg editMessageText err", e.message));
}

async function createLoginRequest(req, body = {}) {
  pruneLoginReqs();
  reqTimes = reqTimes.filter((t) => Date.now() - t < 3600e3);
  if (reqTimes.length >= 12) throw Object.assign(new Error("一小时内登录请求太频繁，请稍后再试"), { status: 429 });
  reqTimes.push(Date.now());

  const id = crypto.randomBytes(12).toString("base64url");
  const claimSecret = crypto.randomBytes(24).toString("base64url");
  const code = String(crypto.randomInt(1000, 10000));
  const ua = clean(req.headers["user-agent"], 180);
  const deviceLabel = detectDeviceLabel(ua, body.hint || "");
  const now = Date.now();
  const r = {
    id, code, claimSecret, ua, deviceLabel,
    createdAt: now, expiresAt: now + LOGIN_REQ_TTL_MS,
    status: "pending", tgChatId: null, tgMessageId: null, decidedBy: null, decidedAt: null,
  };
  loginReqs.set(id, r);

  // 发送带原生 Inline 按钮的 Telegram 消息（无外跳、无链接）
  const tg = getTelegramConfig();
  let tgSent = false;
  if (tg.token && tg.chatId) {
    try {
      const sent = await tgApi("sendMessage", {
        chat_id: tg.chatId,
        text: `🔐 Butler 新设备登录请求\n\n设备：${deviceLabel}\n核对码：${code}\n有效期：5 分钟\n\n确认是你本人在登录吗？`,
        reply_markup: {
          inline_keyboard: [[
            { text: `✅ 批准登录 (${code})`, callback_data: `butler_login:approve:${id}` },
            { text: "❌ 拒绝", callback_data: `butler_login:reject:${id}` },
          ]],
        },
      });
      r.tgChatId = tg.chatId;
      r.tgMessageId = sent?.result?.message_id || null;
      tgSent = true;
    } catch (e) {
      log("tg push login failed", e.message);
    }
  }
  // 同时广播给所有已登录的 Butler 端（手机/电脑已开着就能直接点批准）
  broadcast("pending_login", getPendingLoginList());
  return { id, code, deviceLabel, claimSecret, expiresAt: new Date(r.expiresAt).toISOString(), tgSent };
}

async function decideLoginRequest(id, action, decidedBy) {
  pruneLoginReqs();
  const r = loginReqs.get(id);
  if (!r) return { ok: false, reason: "not_found", text: "请求不存在或已过期" };
  if (r.status !== "pending") return { ok: false, reason: "already_decided", status: r.status, text: r.status === "approved" || r.status === "claimed" ? "这条请求之前已经批准过了" : "这条请求已失效" };
  if (r.expiresAt <= Date.now()) {
    r.status = "expired";
    notifyLoginWaiters(id, r);
    broadcast("pending_login", getPendingLoginList());
    return { ok: false, reason: "expired", text: "这条登录请求已过期，请重新发起" };
  }
  r.status = action === "approve" ? "approved" : "rejected";
  r.decidedBy = decidedBy;
  r.decidedAt = Date.now();
  notifyLoginWaiters(id, r);
  broadcast("pending_login", getPendingLoginList());
  const msgText = action === "approve"
    ? `✅ 已批准登录\n\n设备：${r.deviceLabel}\n核对码：${r.code}\n批准方式：${decidedBy}`
    : `❌ 已拒绝登录\n\n设备：${r.deviceLabel}\n核对码：${r.code}\n处理方式：${decidedBy}`;
  await updateTgLoginMessage(r, msgText);
  return { ok: true, status: r.status, text: action === "approve" ? `已批准 ${r.deviceLabel} 登录` : `已拒绝 ${r.deviceLabel}` };
}

// ---------- 快照构建 ----------
const OPEN = ["todo", "in_progress", "in_review", "blocked", "backlog"];
let snap = { view: null, body: "", etag: "", at: 0, multicaAt: 0, baseAlerts: [], baseDoing: [], baseCampaigns: [], runtimes: [], error: null };
let refreshing = null;

function buildSharedWatchdogAlerts() {
  const out = [];
  const sh = store.telemetry?.sharedHealth;
  if (!sh) return out;
  const corePeers = ["newmbp", "oldmbp", "macmini", "winbox", "tonii"];
  const badPeers = corePeers.filter((h) => sh.fanout?.[h] && !sh.fanout[h].ok);
  if (badPeers.length) {
    out.push({
      level: "warn",
      quiet: true,
      title: `全主控互阅分发异常（${badPeers.join("、")}）`,
      body: badPeers.map((h) => `· ${h}: ${sh.fanout[h]?.err || `rc=${sh.fanout[h]?.rc}`}`).join("\n"),
    });
  }
  const dgErr = sh.digest?.ok === false && sh.digest?.error;
  const dgAgeMin = sh.digest?.asOf ? (Date.now() - Date.parse(sh.digest.asOf)) / 60e3 : 0;
  if (dgErr) {
    out.push({ level: "warn", quiet: true, title: "后台定时记忆摘要引擎异常", body: sh.digest.error });
  } else if (sh.digest?.asOf && isFinite(dgAgeMin) && dgAgeMin > 35) {
    out.push({ level: "warn", quiet: true, title: `记忆摘要已 ${Math.round(dgAgeMin)} 分钟未心跳`, body: "请检查 Mac Studio 的 com.butler.shared-chats-digest。" });
  }
  return out;
}

// 跨主控预警「知道了」解除队列（面板点一次 -> 全端立即隐藏 + 下次 Mac Studio butler-sync 拉取回写 shared-chats-digest --ack）
const pendingAlertAcks = new Map(); // alertId -> ackedAtMs
const ackedAlertTitles = new Map(); // alertTitle -> ackedAtMs
function pruneAlertAcks() {
  const now = Date.now();
  for (const [k, ts] of pendingAlertAcks) if (now - ts > 30 * 60e3) pendingAlertAcks.delete(k);
  for (const [k, ts] of ackedAlertTitles) if (now - ts > 12 * 3600e3) ackedAlertTitles.delete(k);
}
function isAlertAcked(a) {
  pruneAlertAcks();
  const id = String(a?.id || "").trim().toUpperCase();
  const ttl = String(a?.title || "").trim();
  return (id && pendingAlertAcks.has(id)) || (ttl && ackedAlertTitles.has(ttl));
}

function buildSharedDigestMeta() {
  const dg = store.telemetry?.sharedDigest;
  if (!dg) return null;
  const openAlerts = Array.isArray(dg.alerts) ? dg.alerts.filter((a) => !isAlertAcked(a)).slice(0, 6) : [];
  return {
    version: dg.version || 2,
    asOf: dg.asOf || null,
    model: dg.model || "",
    totalChats: dg.totalChats || 0,
    mainlineCount: dg.mainlineCount || 0,
    archivedCount: dg.archivedCount || 0,
    ledger: dg.ledger || null,
    choreCount: dg.choreCount || 0,
    noiseCount: dg.noiseCount || 0,
    hostsOnline: dg.hostsOnline || [],
    alerts: openAlerts,
    hasMarkdown: Boolean(dg.markdown),
    hasCapsule: Boolean(dg.capsuleMarkdown),
  };
}

// Only relay heartbeats (not optimistic send/queued state) prove a live turn.
function relayExecuting(stream, now = Date.now()) {
  const last = Date.parse(stream?.relayUpdatedAt || "");
  return Boolean(stream?.active) && Number.isFinite(last) && now - last >= 0 && now - last < 45e3;
}

function buildTargetsSummary(allChatIssues = null, byId = null, typingSet = null, runningSet = null) {
  const transcripts = store.telemetry?.transcripts || {};
  return CHAT_TARGETS.map((t) => {
    const trKey = t.cardTarget || t.key;
    const tr = transcripts[trKey] || transcripts[t.key] || null;
    const trMsgs = Array.isArray(tr?.messages) ? tr.messages : [];
    const lastTr = trMsgs.length ? trMsgs[trMsgs.length - 1] : null;
    const cardTag = t.cardTarget || t.key;
    let targetCard = null;
    if (allChatIssues) {
      targetCard = allChatIssues.find((i) => i.metadata?.butler_target === cardTag)
        || (t.defaultCard && byId ? [...byId.values()].find((i) => i.identifier === t.defaultCard) : null);
      if (!t.readonly) {
        targetCardCache.set(cardTag, { issue: targetCard || null, resolvedAt: Date.now() });
      }
    } else {
      targetCard = targetCardCache.get(cardTag)?.issue || null;
    }
    const cardCached = targetCard ? cardCommentsCache.get(targetCard.id) : null;
    const cardTyping = typingSet ? (targetCard ? typingSet.has(targetCard.id) : false) : Boolean(cardCached?.typing);
    const cardRunning = runningSet ? Boolean(targetCard && runningSet.has(targetCard.id))
      : Boolean(cardCached?.running && Date.now() - (cardCached.runningAt || 0) < 45e3);
    const status = tr?.status || (!t.readonly ? "online" : "offline");
    const ls = liveStreams.get(t.key) || null;
    const isTyping = Boolean(ls?.active) || Boolean(tr?.thinking) || cardTyping;
    return {
      key: t.key, name: t.name, short: t.short, desc: t.desc,
      mode: t.mode, primary: Boolean(t.primary), readonly: Boolean(t.readonly),
      status, machine: t.machine,
      model: ls?.model || tr?.model || "",
      typing: isTyping,
      executing: relayExecuting(ls) || (t.mode === "multica" && cardRunning),
      progress: isTyping ? (ls?.statusText || tr?.progress || "") : "",
      startedAt: isTyping ? (ls?.startedAt || tr?.startedAt || null) : null,
      stepCount: isTyping && Array.isArray(ls?.steps) ? ls.steps.length : 0,
      lastId: lastTr?.id || targetCard?.last_activity_at || null,
      lastFrom: lastTr?.from || null,
      lastAt: ls?.updatedAt || tr?.lastActive || lastTr?.at || targetCard?.updated_at || null,
      preview: lastTr ? stripMd(lastTr.text).slice(0, 70) : (t.readonly ? "每分钟自动同步只读记录" : "可直接发消息并自动回复"),
      count: trMsgs.length,
    };
  });
}

const TARGET_TO_SLUG = {
  butler: "studio-brain",
  carbon: "studio-carbon",
  "sol-62": "studio-sol",
  "oldmbp-opus": "oldmbp-opus",
  fable: "fable",
};

function cleanPromptTitle(raw) {
  if (!raw) return "";
  return String(raw)
    .replace(/\n*\[负责人附带的本地附件路径\][\s\S]*$/g, "")
    .replace(/^\*\*【来自 Butler 面板[^】]*】\*\*\s*/g, "")
    .replace(/^\[⚡[^\]]*\]\s*/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 44);
}

function stripContextField(item) {
  if (!item || typeof item !== "object" || !("recentContext" in item)) return item;
  const copy = { ...item };
  delete copy.recentContext;
  return copy;
}

function mergeWorkWithEstimates(baseDoing = [], baseCampaigns = [], targets = [], taskCoverage = null) {
  const we = store.telemetry?.workEstimates || null;
  const weAgeMs = we?.asOf ? (Date.now() - Date.parse(we.asOf)) : Infinity;
  const weFresh = isFinite(weAgeMs) && weAgeMs < 45 * 60e3;
  const estItems = (weFresh && we?.items && typeof we.items === "object") ? we.items : {};
  const estSessions = (weFresh && Array.isArray(we?.sessions)) ? we.sessions : [];

  const doing = [];
  const doingIds = new Set();
  const doingIdents = new Set();

  // 1. Multica active tasks first (keeps existing issue cards at head of doing)
  for (const rawD of baseDoing) {
    const d = stripContextField(rawD);
    if (d.state !== "running") continue;
    const est = estItems[d.identifier] || estItems[d.id] || null;
    const exact = Boolean(d.progress?.exact);
    const pct = exact ? d.progress.pct : (est?.pct ?? d.progress?.pct ?? 15);
    const label = exact
      ? (est?.stage ? `${d.progress.label} · ${est.stage}` : d.progress.label)
      : (est?.stage || d.progress?.label || "正在执行");
    doing.push({
      ...d,
      kind: d.kind || "issue",
      progress: { pct, label, exact },
      estimate: est ? {
        stage: est.stage || "",
        etaMinLow: est.etaMinLow ?? null,
        etaMinHigh: est.etaMinHigh ?? null,
        etaLowAtMs: est.etaLowAtMs ?? null,
        etaHighAtMs: est.etaHighAtMs ?? null,
        evaluatedAtMs: est.evaluatedAtMs ?? null,
        health: est.health || "running",
      } : null,
    });
    doingIds.add(d.id);
    if (d.identifier) doingIdents.add(d.identifier);
  }

  // 2. Only real execution signals admit a session. Estimates annotate, never
  // promote a transcript / digest / recently finished turn to running.
  const sessBySlug = new Map();
  for (const s of estSessions) {
    if (s?.slug) sessBySlug.set(s.slug, s);
  }
  const seenSlugs = new Set();
  const standingSessions = [];

  for (const t of targets) {
    if (!t?.executing) continue;
    const slug = TARGET_TO_SLUG[t.key] || t.key;
    seenSlugs.add(slug);
    const s = sessBySlug.get(slug) || estSessions.find((x) => x.targetKey === t.key) || null;
    if (s?.linkedIssue && doingIdents.has(s.linkedIssue)) {
      const hit = doing.find((x) => x.identifier === s.linkedIssue);
      if (hit && !hit.targetKey) hit.targetKey = t.key;
      continue;
    }
    const trKey = CHAT_TARGETS.find((ct) => ct.key === t.key)?.cardTarget || t.key;
    const trMsgs = store.telemetry?.transcripts?.[trKey]?.messages || [];
    const lastMe = [...trMsgs].reverse().find((m) => m.from === "me");
    const startedMs = Date.parse(t.startedAt || "") || Date.now();
    const estMatchesTurn = Boolean(s && s.evaluatedAtMs && s.evaluatedAtMs >= startedMs - 30e3);
    const title = (estMatchesTurn && s?.title) ? s.title : (cleanPromptTitle(lastMe?.text) || s?.title || `${t.short} 正在执行任务`);
    const stage = t.progress || (estMatchesTurn ? s?.stage : "") || "正在思考执行…";
    const pct = estMatchesTurn ? (s?.pct || 35) : Math.min(75, 15 + (t.stepCount || 0) * 6);
    const id = `session:${slug}`;
    if (s?.linkedIssue) doingIdents.add(s.linkedIssue);
    doingIds.add(id);
    doing.push({
      id,
      kind: "session",
      slug,
      targetKey: t.key,
      machine: t.machine || "",
      machineName: DEFAULT_FLEET.find((m) => m.id === t.machine)?.name || "",
      identifier: s?.linkedIssue || "",
      title,
      state: "running",
      since: t.startedAt || new Date().toISOString(),
      who: { name: t.short, role: t.key === "butler" ? "Butler 主脑" : `${t.short} 主控`, model: t.model || "" },
      progress: { pct, label: stage, exact: false },
      estimate: estMatchesTurn ? {
        stage: s.stage || stage,
        etaMinLow: s.etaMinLow ?? null,
        etaMinHigh: s.etaMinHigh ?? null,
        etaLowAtMs: s.etaLowAtMs ?? null,
        etaHighAtMs: s.etaHighAtMs ?? null,
        evaluatedAtMs: s.evaluatedAtMs ?? null,
        health: "running",
      } : null,
      parent: null,
    });
  }

  for (const s of estSessions) {
    if (!s?.slug || seenSlugs.has(s.slug)) continue;
    seenSlugs.add(s.slug);
    if (!s.activeNow || s.health === "waiting_boss") continue;
    if (s.health === "standing") {
      standingSessions.push(s);
    } else if (s.linkedIssue && doingIdents.has(s.linkedIssue)) {
      const hit = doing.find((x) => x.identifier === s.linkedIssue);
      if (hit) {
        if (!hit.targetKey && s.targetKey) hit.targetKey = s.targetKey;
        if (!hit.estimate && s.stage) {
          hit.estimate = {
            stage: s.stage,
            etaMinLow: s.etaMinLow ?? null,
            etaMinHigh: s.etaMinHigh ?? null,
            etaLowAtMs: s.etaLowAtMs ?? null,
            etaHighAtMs: s.etaHighAtMs ?? null,
            evaluatedAtMs: s.evaluatedAtMs ?? null,
            health: s.health || "active_multi_step",
          };
          if (!hit.progress?.exact) hit.progress = { pct: s.pct || hit.progress?.pct || 40, label: s.stage, exact: false };
        }
      }
    }
  }

  // 3. Enrich & deduplicate campaigns (+ standing patrol sessions)
  const campaigns = [];
  for (const rawC of baseCampaigns) {
    const c = stripContextField(rawC);
    if (doingIds.has(c.id) || (c.identifier && doingIdents.has(c.identifier))) continue;
    const est = estItems[c.identifier] || estItems[c.id] || null;
    const exact = Boolean(c.progress?.exact);
    const pct = exact ? c.progress.pct : (est?.pct ?? c.progress?.pct ?? (c.status === "in_review" ? 90 : 35));
    const label = exact
      ? c.progress.label
      : (est?.stage || c.progress?.label || (c.status === "in_review" ? "验收中" : "推进中"));
    campaigns.push({
      ...c,
      kind: "campaign",
      progress: { pct, label, exact },
      estimate: est ? {
        stage: est.stage || "",
        etaMinLow: est.etaMinLow ?? null,
        etaMinHigh: est.etaMinHigh ?? null,
        etaLowAtMs: est.etaLowAtMs ?? null,
        etaHighAtMs: est.etaHighAtMs ?? null,
        evaluatedAtMs: est.evaluatedAtMs ?? null,
        health: est.health || (c.status === "in_review" ? "in_review" : "active_multi_step"),
      } : null,
    });
  }
  for (const s of standingSessions) {
    if (s.linkedIssue && (doingIdents.has(s.linkedIssue) || campaigns.some((c) => c.identifier === s.linkedIssue))) continue;
    campaigns.push({
      id: `session:${s.slug}`,
      kind: "session_standing",
      slug: s.slug,
      targetKey: s.targetKey || "",
      identifier: s.linkedIssue || "",
      title: s.title || s.project || s.slug,
      status: "standing",
      updatedAt: s.updatedAt || we?.asOf || new Date().toISOString(),
      who: { name: s.who || s.slug, role: s.who || s.slug, model: "" },
      active: false,
      progress: { pct: s.pct || 50, label: s.stage || "定时值守待命", exact: false },
      estimate: { stage: s.stage || "", health: "standing", etaMinLow: null, etaMinHigh: null, etaLowAtMs: null, etaHighAtMs: null },
      images: [],
    });
  }

  const workMeta = {
    ...(weFresh && we ? { asOf: we.asOf || null, model: we.model || "" } : {}),
    taskCoverage,
  };

  return { doing, campaigns, workMeta };
}

function patchSnapFromTelemetry(broadcastIfChanged = true) {
  if (!snap.view) return false;
  const prevEtag = snap.etag;
  const nextAlerts = [...(snap.baseAlerts || []), ...buildSharedWatchdogAlerts()];
  const channels = snap.view.health?.channels || [];
  const down = channels.filter((c) => !["ok", "unknown"].includes(c.status)).length;
  const nextTargets = buildTargetsSummary();
  const mergedWork = mergeWorkWithEstimates(snap.baseDoing || [], snap.baseCampaigns || [], nextTargets, snap.taskCoverage);
  const nextView = {
    ...snap.view,
    at: new Date().toISOString(),
    doing: mergedWork.doing,
    campaigns: mergedWork.campaigns,
    workMeta: mergedWork.workMeta,
    targets: nextTargets,
    fleet: mergeFleet(snap.runtimes || []),
    tokens: {
      ...buildTokenReport(null),
      apiSpend: snap.view.tokens?.apiSpend ?? null,
    },
    sharedTimeline: Array.isArray(store.telemetry?.sharedTimeline) ? store.telemetry.sharedTimeline.slice(-60) : [],
    sharedDigestMeta: buildSharedDigestMeta(),
    sharedCoverage: store.telemetry?.sharedCoverage || null,
    sharedHealth: store.telemetry?.sharedHealth || null,
    sessionWeights: store.telemetry?.warroom?.sessionWeights || {},
    vaultStats: getVaultStats(),
    projects: getOrderedProjects(false),
    health: {
      ...snap.view.health,
      alerts: nextAlerts,
      level: nextAlerts.some((a) => a.level === "act") ? "act" : down ? "warn" : "ok",
    },
    read: store.read,
    pendingLogins: getPendingLoginList(),
  };
  const body = JSON.stringify(nextView);
  const etag = crypto.createHash("sha1").update(body.replace(/"at":"[^"]+",/, "")).digest("hex").slice(0, 16);
  snap.view = nextView;
  snap.body = body;
  snap.etag = etag;
  snap.at = Date.now();
  if (broadcastIfChanged && prevEtag && etag !== prevEtag) {
    broadcast("view", { etag, view: nextView });
  }
  return etag !== prevEtag;
}

function mergeFleet(runtimes) {
  const tel = store.telemetry;
  const telFresh = tel?.updatedAt && (Date.now() - Date.parse(tel.updatedAt) < 15 * 60e3);
  if (Array.isArray(tel?.fleet) && tel.fleet.length) {
    return {
      asOf: tel.updatedAt,
      stale: !telFresh,
      machines: tel.fleet,
    };
  }
  // 降级：保留 7 机骨架，结合 Multica runtime 状态标注
  const onlineRt = runtimes.filter((r) => r.status === "online").length;
  return {
    asOf: tel?.updatedAt || null,
    stale: true,
    machines: DEFAULT_FLEET.map((m) => m.id === "studio" && onlineRt > 0 ? { ...m, status: "online", note: `Multica ${onlineRt} 通道在线` } : m),
  };
}

function buildTokenReport(board) {
  const tel = store.telemetry || {};
  const apiSpend = parseJsonish(board?.metadata?.["coach.api-spend"]);
  const t = tel.tokens || null;
  const gh = tel.github || null;
  return {
    asOf: t?.asOf || tel.updatedAt || null,
    todayTotal: t?.todayTotal ?? null,
    todayInput: t?.todayInput ?? null,
    todayCacheRead: t?.todayCacheRead ?? null,
    todayOutput: t?.todayOutput ?? null,
    todayEstUsd: t?.todayEstUsd ?? null,
    weekTotal: t?.weekTotal ?? null,
    weekOutput: t?.weekOutput ?? null,
    weekEstUsd: t?.weekEstUsd ?? null,
    allTimeTotal: t?.allTimeTotal ?? null,
    allTimeOutput: t?.allTimeOutput ?? null,
    allTimeCalls: t?.allTimeCalls ?? null,
    allTimeDays: t?.allTimeDays ?? null,
    firstDay: t?.firstDay || null,
    lastDay: t?.lastDay || null,
    allTimeEstUsd: t?.allTimeEstUsd ?? null,
    hasAnalytics: Boolean(t?.analytics?.rows?.length),
    byPlatform: Array.isArray(t?.byPlatform) ? t.byPlatform : [],
    byMachine: Array.isArray(t?.byMachine) ? t.byMachine : [],
    note: t?.note || "等待本机日志同步（含各端输入、缓存与输出估算）",
    apiSpend: apiSpend?.detail || null,
    github: gh || null,
  };
}

async function buildView() {
  const [agentsArr, runtimes, doneRes, boardIssue, prodIssue, quotaIssue, ...openRes] = await Promise.all([
    mc("GET", "/api/agents"),
    mc("GET", "/api/runtimes"),
    mc("GET", "/api/issues?status=done&limit=120"),
    mc("GET", `/api/issues/${encodeURIComponent(CFG.board)}`).catch(() => null),
    mc("GET", `/api/issues/${encodeURIComponent(CFG.prodAlert)}`).catch(() => null),
    mc("GET", `/api/issues/${encodeURIComponent(CFG.quotaBoard)}`).catch(() => null),
    ...OPEN.map((s) => mc("GET", `/api/issues?status=${s}&limit=200`)),
  ]);

  const agents = new Map(agentsArr.filter((a) => !a.archived_at).map((a) => [a.id, a]));
  cachedAgentsMap = agents;
  const open = openRes.flatMap((r) => r.issues || []);
  const byId = new Map(open.map((i) => [i.id, i]));
  for (const i of doneRes.issues || []) byId.set(i.id, i);

  // Query EVERY registered agent, not just the Studio or issue-bound runs.
  const taskLists = await Promise.all([...agents.keys()].map(async (id) => {
    try {
      const tasks = await mc("GET", `/api/agents/${id}/tasks?limit=25`);
      return Array.isArray(tasks) ? { tasks } : { tasks: [], failed: true };
    } catch { return { tasks: [], failed: true }; }
  }));
  const active = taskLists.flatMap((r) => r.tasks).filter((t) => ["queued", "running", "dispatched"].includes(t.status));
  const typing = new Set(active.filter((t) => t.issue_id).map((t) => t.issue_id));
  const running = new Set(active.filter((t) => t.status === "running" && t.issue_id).map((t) => t.issue_id));
  const taskCoverage = { checked: taskLists.filter((r) => !r.failed).length, total: agents.size, asOf: new Date().toISOString() };
  const runtimeById = new Map(runtimes.map((r) => [r.id, r]));
  // Runtime aliases are explicitly registered by the fleet; do not guess from duplicate hostnames.
  const machineFor = (t) => {
    const r = runtimeById.get(t.runtime_id || agents.get(t.agent_id)?.runtime_id);
    const prefix = String(r?.custom_name || "").split("-")[0];
    const id = ({ Studio: "studio", "旧MBP": "oldmbp", "新MBP": "newmbp", WinBox: "winbox", "5090": "tonii", "骁龙本": "zenbook", mini: "macmini" })[prefix];
    return { machine: id || "", machineName: DEFAULT_FLEET.find((m) => m.id === id)?.name || "机器未登记" };
  };

  const isChat = (i) => i.project_id === CFG.chatProject;
  const isBoard = (i) => Boolean(i.metadata?.channel_board || i.metadata?.quota_board);   // machine-kept boards, never work

  const kids = new Map();
  for (const i of byId.values()) if (i.parent_issue_id && i.status !== "cancelled" && !isChat(i)) {
    if (!kids.has(i.parent_issue_id)) kids.set(i.parent_issue_id, []);
    kids.get(i.parent_issue_id).push(i);
  }
  const W = { done: 1, in_review: 0.8, in_progress: 0.4 };
  const childProgress = (id) => {
    const c = kids.get(id);
    if (!c || c.length < 2) return null;
    const n = c.filter((i) => i.status === "done").length;
    return { pct: Math.min(95, Math.round(100 * c.reduce((a, i) => a + (W[i.status] || 0), 0) / c.length)), label: `${n}/${c.length} 项完成`, exact: true };
  };
  const progressOf = (issue, task) => {
    const p = String(issue.metadata?.progress || "").trim();
    let m = p.match(/^(\d+)\s*\/\s*(\d+)\s*(.*)$/);
    if (m && +m[2] > 0) return { pct: Math.min(99, Math.round(100 * m[1] / m[2])), label: `第 ${m[1]}/${m[2]} 步${m[3] ? ` · ${m[3]}` : ""}`, exact: true };
    m = p.match(/^(\d{1,3})\s*%?\s*(.*)$/);
    if (m) return { pct: Math.min(99, +m[1]), label: m[2] || "", exact: true };
    const cp = childProgress(issue.id);
    if (cp) return cp;
    const boxes = [...String(issue.description || "").matchAll(/^\s*[-*] \[( |x|X)\]/gm)];
    if (boxes.length >= 3) {
      const n = boxes.filter((b) => b[1] !== " ").length;
      return { pct: Math.round(100 * n / boxes.length), label: `清单 ${n}/${boxes.length}`, exact: true };
    }
    if (issue.status === "in_review") return { pct: 90, label: "验收中", exact: false };
    if (!task) return { pct: 25, label: "推进中", exact: false };
    if (task.status !== "running") return { pct: 5, label: "排队中", exact: false };
    return { pct: 20, label: "正在执行 · 待读取进度", exact: false };
  };

  const baseDoing = [];
  const doingIssueObjs = [];
  const seenRuns = new Set();
  const seenIssues = new Set();
  for (const t of active.filter((t) => t.status === "running").sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)))) {
    if (!t.id || seenRuns.has(t.id)) continue;
    seenRuns.add(t.id);
    const issue = byId.get(t.issue_id) || null;
    const firstIssueRun = issue && !seenIssues.has(issue.id);
    if (issue) seenIssues.add(issue.id);
    doingIssueObjs.push(issue);
    const par = issue?.parent_issue_id && byId.get(issue.parent_issue_id);
    const cp = par && childProgress(par.id);
    baseDoing.push({
      id: firstIssueRun ? issue.id : `run:${t.id}`,
      issueId: issue?.id || null,
      kind: issue ? "issue" : "run",
      identifier: issue?.identifier || "",
      title: issue ? plainTitle(issue) : t.kind === "autopilot" ? "后台自动任务（未关联工单）" : t.issue_id ? "正在执行的工单（详情待同步）" : "独立执行任务（未关联工单）",
      state: "running",
      since: t.started_at || t.created_at, who: agentLabel(agents, t.agent_id),
      ...machineFor(t),
      progress: issue ? progressOf(issue, t) : { pct: 20, label: "正在执行 · 暂无进度详情", exact: false },
      parent: par ? { id: par.id, identifier: par.identifier || "", title: plainTitle(par), ...(cp || { pct: null, label: "" }) } : null,
    });
  }

  await Promise.all([
    ...doingIssueObjs.filter(Boolean).slice(0, 6).map((i) => getIssueImages(i).catch(() => [])),
    ...baseDoing.filter((d) => d.issueId).map(async (d) => {
      const runs = await mc("GET", `/api/issues/${d.issueId}/task-runs`).catch(() => null);
      if (!Array.isArray(runs)) return;
      let ms = 0, first = null;
      for (const r of runs) {
        if (!r.started_at) continue;
        const st = Date.parse(r.started_at), en = r.completed_at ? Date.parse(r.completed_at) : (r.status === "running" ? Date.now() : st);
        if (en > st) ms += en - st;
        if (!first || st < first) first = st;
      }
      d.total = { ms, rounds: runs.filter((r) => r.started_at).length, first: first ? new Date(first).toISOString() : null };
    }),
  ]);
  for (let idx = 0; idx < baseDoing.length; idx++) {
    baseDoing[idx].recentContext = buildIssueRecentContext(doingIssueObjs[idx]);
  }

  // 进行中的重点任务（当前 in_progress / in_review 的核心工作卡，排除会话卡与纯噪音；保留前 24 项供左栏展开）
  const NOISE = /^(冒烟测试|\[面板|\[探针|探针|smoke|会话卡)/i;
  const campaignRaw = open.filter((i) => !isChat(i) && !isBoard(i) && !i.metadata?.hide_on_panel
    && (i.status === "in_progress" || i.status === "in_review") && !NOISE.test(String(i.title || "")))
    .sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)))
    .slice(0, 24);
  const campaignImgs = await Promise.all(campaignRaw.slice(0, 8).map((i) => getIssueImages(i)));
  const baseCampaigns = campaignRaw.map((i, idx) => {
    const p = progressOf(i, active.find((t) => t.issue_id === i.id) || null);
    return {
      id: i.id, identifier: i.identifier || "", title: plainTitle(i),
      status: i.status, updatedAt: i.updated_at,
      queued: typing.has(i.id) && !running.has(i.id),
      who: agentLabel(agents, i.assignee_id),
      active: typing.has(i.id),
      progress: p,
      exactProgress: p.exact ? p.label : null,
      recentContext: buildIssueRecentContext(i),
      images: campaignImgs[idx] || [],
    };
  });

  // 要你决定（支持 metadata.ask 和 metadata.bossask）
  const asks = open.filter((i) => (i.metadata?.ask || i.metadata?.bossask) && !i.metadata?.ask_answer).map((i) => {
    const a = parseJsonish(i.metadata.ask || i.metadata.bossask) || {};
    return {
      id: i.id, identifier: i.identifier || "",
      q: String(a.q || a.question || a.title || plainTitle(i)),
      why: String(a.why || a.body || a.context || ""),
      options: Array.isArray(a.options) ? a.options.map((o) => typeof o === "string" ? o : (o?.label || o?.text || String(o))).slice(0, 6) : [],
      recommend: Number.isInteger(a.recommend) ? a.recommend : -1,
      since: i.metadata.ask_since || i.updated_at,
      who: agentLabel(agents, i.assignee_id),
    };
  }).sort((a, b) => String(a.since).localeCompare(String(b.since)));

  // 最近做完（48 小时，附带最新交付截图）
  const cutoff = Date.now() - 48 * 3600e3;
  const doneRaw = (doneRes.issues || []).filter((i) => !isChat(i) && Date.parse(i.updated_at) > cutoff
    && !isBoard(i) && !i.metadata?.hide_on_panel && !NOISE.test(plainTitle(i)))
    .sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)))
    .slice(0, 20);
  const doneImgs = await Promise.all(doneRaw.slice(0, 8).map((i) => getIssueImages(i)));
  const done = doneRaw.map((i, idx) => ({
    id: i.id, identifier: i.identifier || "", title: plainTitle(i), at: i.updated_at,
    who: agentLabel(agents, i.assignee_id),
    images: doneImgs[idx] || [],
  }));

  const work = open.filter((i) => !isChat(i) && !isBoard(i) && !NOISE.test(String(i.title || "")));
  const counts = {
    todo: work.filter((i) => i.status === "todo").length,
    review: work.filter((i) => i.status === "in_review").length,
    blocked: work.filter((i) => i.status === "blocked" && !i.metadata?.ask && !i.metadata?.bossask).length,
    backlog: work.filter((i) => i.status === "backlog").length,
  };

  // 对话话题列表（Butler 主线话题，排除专用 target 中继卡）
  const allChatIssues = [...byId.values()].filter(isChat)
    .sort((a, b) => String(b.last_activity_at || b.updated_at).localeCompare(String(a.last_activity_at || a.updated_at)));
  const butlerChatIssues = allChatIssues.filter((i) => !i.metadata?.butler_target).slice(0, 20);
  const previews = await Promise.all(butlerChatIssues.slice(0, 8).map((i) =>
    mc("GET", `/api/issues/${i.id}/comments`).catch(() => [])));
  const chats = butlerChatIssues.map((i, n) => {
    const cs = previews[n] || null;
    const last = cs && cs.length ? cs[cs.length - 1] : null;
    return {
      id: i.id, title: plainTitle(i), at: i.last_activity_at || i.updated_at, closed: i.status === "done",
      typing: typing.has(i.id), who: agentLabel(agents, i.assignee_id),
      last: last ? { from: last.author_type === "member" ? "me" : "agent", text: stripMd(last.content).slice(0, 90), id: last.id, at: last.created_at } : null,
    };
  });

  // 多对象切换摘要（含在线状态、主次分组、实时执行进度与服务端未读判定基准）+ 预热直连会话卡评论缓存
  const targets = buildTargetsSummary(allChatIssues, byId, typing, running);
  await Promise.all(CHAT_TARGETS.filter((t) => !t.readonly).map(async (t) => {
    const tag = t.cardTarget || t.key;
    const card = targetCardCache.get(tag)?.issue || null;
    if (!card?.id) return;
    const prev = cardCommentsCache.get(card.id);
    if (prev && Date.now() - prev.fetchedAt < 8e3) {
      prev.typing = typing.has(card.id);
      prev.running = running.has(card.id);
      prev.runningAt = Date.now();
      return;
    }
    try {
      const comments = await mc("GET", `/api/issues/${card.id}/comments`);
      cardCommentsCache.set(card.id, { comments: Array.isArray(comments) ? comments.slice(-60) : [], typing: typing.has(card.id), running: running.has(card.id), runningAt: Date.now(), fetchedAt: Date.now() });
    } catch { /* keep previous cache */ }
  }));

  // 系统与通道状态
  const board = (boardIssue && boardIssue.metadata) ? boardIssue
    : open.find((i) => i.identifier === CFG.board || i.metadata?.channel_board);
  const chNames = {
    claude: "Claude", "antigravity-claude": "Claude-G", codex: "Codex",
    grok: "Grok", minimax: "MiniMax", codebuddy: "CodeBuddy", antigravity: "Antigravity",
  };
  const RELOGIN = {
    claude: "claude auth login", "antigravity-claude": "在桌面端重新登录 Antigravity", codex: "codex login",
    grok: "grok login", minimax: "检查 MiniMax / mcode 密钥配置",
    codebuddy: "codebuddy（进入后输入 /login）", antigravity: "在桌面端重新登录 Antigravity",
  };
  const providerToChannel = {
    mcode: "minimax", minimax: "minimax",
    antigravity_claude: "antigravity-claude", antigravity_gpt: "antigravity-claude",
  };
  const rtByProvider = {};
  for (const r of runtimes) {
    if (r.runtime_mode !== "local") continue;
    const chKey = providerToChannel[r.provider] || r.provider;
    const prev = rtByProvider[chKey];
    if (r.status === "online" || !prev) rtByProvider[chKey] = r.status;
  }
  const channels = Object.entries(chNames).map(([k, name]) => {
    const c = parseJsonish(board?.metadata?.[`channel.${k}`]) || {};
    let status = c.status || (rtByProvider[k] === "online" ? "ok" : "unknown");
    if (rtByProvider[k] === "offline" && status === "ok") status = "offline";
    return { key: k, name, status, since: c.since || null, retryAfter: c.retry_after || null, relogin: RELOGIN[k] };
  });

  const alerts = [];
  for (const c of channels) {
    if (c.status === "login_expired") alerts.push({ level: "act", title: `${c.name} 需要重新登录`, body: "相关助手的活已自动转交给其他通道。", command: c.relogin });
    else if (c.status === "cli_missing") alerts.push({ level: "act", title: `${c.name} 命令行工具缺失`, body: "告知 Butler 安排修复即可。" });
  }
  const prod = parseJsonish(prodIssue?.metadata?.prod_alert);
  if (prod && Array.isArray(prod.items) && prod.items.length) {
    alerts.push({
      level: "act", quiet: true,
      title: `OrbitApp生产告警（${prod.items.length} 项）`,
      body: prod.items.map((i) => `· ${i.title}`).join("\n"),
    });
  }
  let atlas = null;
  if (CFG.enableAtlasHealth) {
    atlas = { ok: false, text: "检查失败" };
    try {
      const r = await fetch(CFG.atlasHealth, { signal: AbortSignal.timeout(5000) });
      const j = await r.json().catch(() => ({}));
      atlas = { ok: r.ok && j.ok !== false, text: r.ok ? "正常" : `异常（${r.status}）` };
    } catch { /* ignore */ }
    if (!atlas.ok) alerts.push({ level: "warn", title: "Atlas 线上服务检查未通过", body: "已在后台记录。" });
  }

  const baseAlerts = [...alerts];
  alerts.push(...buildSharedWatchdogAlerts());

  const down = channels.filter((c) => !["ok", "unknown"].includes(c.status)).length;
  const quotaRaw = parseJsonish(quotaIssue?.metadata?.["channel.quota"]) || parseJsonish(board?.metadata?.["channel.quota"]);
  const allocRaw = parseJsonish(board?.metadata?.["channel.allocation"]);
  const quota = enrichQuota(quotaRaw, allocRaw);
  const health = {
    level: alerts.some((a) => a.level === "act") ? "act" : down ? "warn" : "ok",
    channels, atlas, alerts, quota,
  };

  const { doing, campaigns, workMeta } = mergeWorkWithEstimates(baseDoing, baseCampaigns, targets, taskCoverage);

  return {
    view: {
      at: new Date().toISOString(),
      version: 4,
      asks, doing, campaigns, workMeta, done, counts, chats, targets,
      fleet: mergeFleet(runtimes),
      tokens: buildTokenReport(board),
      sharedTimeline: Array.isArray(store.telemetry?.sharedTimeline) ? store.telemetry.sharedTimeline.slice(-60) : [],
      sharedDigestMeta: buildSharedDigestMeta(),
      sharedCoverage: store.telemetry?.sharedCoverage || null,
      sharedHealth: store.telemetry?.sharedHealth || null,
      sessionWeights: store.telemetry?.warroom?.sessionWeights || {},
      vaultStats: getVaultStats(),
      projects: getOrderedProjects(false),
      health,
      read: store.read,
      pendingLogins: getPendingLoginList(),
    },
    baseAlerts,
    baseDoing,
    baseCampaigns,
    taskCoverage,
    runtimes,
  };
}

function stripMd(s) {
  return String(s || "").replace(/\[@([^\]]+)\]\(mention:\/\/[^)]+\)/g, "@$1")
    .replace(/!\[[^\]]*\]\([^)]+\)/g, "[图片]")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/[*_`>#]/g, "").replace(/\s+/g, " ").trim();
}

async function refresh(forceBroadcast = false) {
  if (refreshing) return refreshing;
  refreshing = (async () => {
    try {
      const prevEtag = snap.etag;
      const built = await buildView();
      const view = built.view;
      const body = JSON.stringify(view);
      const etag = crypto.createHash("sha1").update(body.replace(/"at":"[^"]+",/, "")).digest("hex").slice(0, 16);
      const nowMs = Date.now();
      snap = {
        view, body, etag, at: nowMs, multicaAt: nowMs,
        baseAlerts: built.baseAlerts, baseDoing: built.baseDoing, baseCampaigns: built.baseCampaigns,
        runtimes: built.runtimes, taskCoverage: built.taskCoverage, error: null,
      };
      if (forceBroadcast || (prevEtag && etag !== prevEtag)) {
        broadcast("view", { etag, view });
      }
      await notifyFromView(view).catch((e) => log("notify error", e.message));
    } catch (e) {
      snap.error = e.message;
      log("refresh failed", e.message);
    } finally { refreshing = null; }
  })();
  return refreshing;
}

let lastActive = 0;
function scheduleLoop() {
  const busy = sseClients.size > 0 || (Date.now() - lastActive < 5 * 60e3);
  setTimeout(async () => { await refresh(); scheduleLoop(); }, busy ? 12e3 : 90e3).unref();
}

// ---------- Telegram 业务通知 ----------
async function sendTelegram(text) {
  if (CFG.dryNotify && !CFG.tgApiBaseOverride) {
    log("[notify dry-run]", text.replace(/\n/g, " | "));
    return;
  }
  const tg = getTelegramConfig();
  if (tg.token && tg.chatId) {
    try {
      await tgApi("sendMessage", { chat_id: tg.chatId, text });
      return;
    } catch (e) { log("tg bot api send failed, fallback orbitcore", e.message); }
  }
  return new Promise((resolve) => execFile(CFG.notifyCmd, ["send", "--to", CFG.notifyTarget, "--quiet", text],
    { timeout: 60000 }, (err) => { if (err) log("telegram send failed", err.message); resolve(); }));
}

async function notifyFromView(view) {
  const n = store.notify; let dirty = false;
  const first = !n.initialized;
  for (const a of view.asks) {
    if (n.asks[a.id]) continue;
    n.asks[a.id] = Date.now(); dirty = true;
    if (!first) await sendTelegram(`🙋 有件事要你决定\n${a.q}\n\n打开面板：${CFG.publicUrl}/#ask-${a.id}`);
  }
  const ownerAway = Date.now() - (n.lastOwnerSeen || 0) > 3 * 60e3;
  for (const c of view.chats) {
    if (!c.last || c.last.from !== "agent" || n.replies[c.id] === c.last.id) continue;
    n.replies[c.id] = c.last.id; dirty = true;
    if (!first && ownerAway) await sendTelegram(`💬 ${c.who.name || "Butler"} 回复了「${c.title.slice(0, 30)}」\n${c.last.text}\n\n${CFG.publicUrl}/#chat-${c.id}`);
  }
  const sig = view.health.alerts.filter((a) => a.level === "act" && !a.quiet).map((a) => a.title).sort().join("|");
  if (sig !== n.alertSig) {
    if (sig) await sendTelegram(`⚠️ ${view.health.alerts.filter((a) => a.level === "act" && !a.quiet).map((a) => a.title + (a.command ? `：${a.command}` : "")).join("\n")}`);
    else if (n.alertSig) await sendTelegram("✅ AI 通道已全部恢复正常");
    n.alertSig = sig; dirty = true;
  }
  if (first) { n.initialized = true; dirty = true; }
  if (dirty) saveJson("notify.json", n);
}

// ---------- 会话与传统链接登录（兼容保留） ----------
const COOKIE = "bsid";
const SESSION_DAYS = 180;
const sign = (v) => crypto.createHmac("sha256", SECRET).update(v).digest("base64url");
function safeEq(a, b) {
  const ba = Buffer.from(String(a || "")), bb = Buffer.from(String(b || ""));
  return ba.length > 0 && ba.length === bb.length && crypto.timingSafeEqual(ba, bb);
}
function cookieFor(id) {
  const secure = CFG.insecureCookie ? "" : "; Secure";
  return `${COOKIE}=${id}.${sign(id)}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${SESSION_DAYS * 86400}${secure}`;
}
function sessionOf(req) {
  const m = (req.headers.cookie || "").match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]+)`));
  if (!m) return null;
  const [id, sig] = m[1].split(".");
  if (!id || !sig || !safeEq(sig, sign(id))) return null;
  const s = store.sessions[id];
  if (!s || Date.now() - s.last > SESSION_DAYS * 86400e3) return null;
  if (Date.now() - s.last > 3600e3) { s.last = Date.now(); saveJson("sessions.json", store.sessions); }
  return { id, ...s };
}
const hashTok = (t) => crypto.createHash("sha256").update(t).digest("hex");
let linkTimes = [];
async function issueLoginLink(reason) {
  linkTimes = linkTimes.filter((t) => Date.now() - t < 3600e3);
  if (linkTimes.length >= 5) throw Object.assign(new Error("一小时内已发送 5 次，请稍后再试"), { status: 429 });
  linkTimes.push(Date.now());
  await sendTelegram(`🔑 Butler 备用登录链接（15 分钟有效，单次使用）${reason ? `\n${reason}` : ""}\n${newLoginUrl()}`);
}
function newLoginUrl() {
  const t = crypto.randomBytes(24).toString("base64url");
  for (const [k, exp] of Object.entries(store.logins)) if (exp < Date.now()) delete store.logins[k];
  store.logins[hashTok(t)] = Date.now() + 15 * 60e3;
  saveJson("logins.json", store.logins);
  return `${CFG.publicUrl}/login?t=${t}`;
}
function loginConfirmPage(t) {
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex"><title>登录 · Butler</title><link rel="icon" href="/icon.svg" type="image/svg+xml"><link rel="stylesheet" href="/app.css"></head>
<body class="login-page"><main class="login-card"><img class="logo big" src="/icon.svg" alt=""><h1>Butler</h1>
<p>点下面的按钮完成登录，这台设备会保持登录 180 天。</p>
<form method="post" action="/login"><input type="hidden" name="t" value="${t}"><button class="primary wide" type="submit">确认登录</button></form>
</main></body></html>`;
}

// ---------- Multica Agent 选择与多对象目标读写 ----------
async function pickAgentFor(mode) {
  const board = snap.view?.health?.channels || [];
  const claude = board.find((c) => c.key === "claude");
  const claudeOk = !claude || claude.status === "ok" || (claude.retryAfter && Date.parse(claude.retryAfter) < Date.now());
  const agents = await mc("GET", "/api/agents");
  const pick = (n) => agents.find((a) => a.name === n && !a.archived_at)?.id;
  if (mode === "multica_fable") return pick("Sage-Fable") || pick("Sage") || pick("Mika-Sol") || pick("Architect-Opus");
  return (claudeOk ? (pick("Mika-Opus") || pick("Mika") || pick("Mika-Sol")) : pick("Mika-Sol"))
    || pick("Mika-Sol") || pick("Mika") || pick("Mika-X") || pick("Architect-Opus");
}

async function resolveTargetCard(target, createIfMissing = false, force = false) {
  const tag = target.cardTarget || target.key;
  if (!createIfMissing && !force && targetCardCache.has(tag)) {
    const hit = targetCardCache.get(tag);
    const ttl = hit.issue ? 5 * 60e3 : 25e3;
    if (Date.now() - hit.resolvedAt < ttl) return hit.issue;
  }
  const customCard = store.telemetry?.sessionCards?.[tag] || store.telemetry?.sessionCards?.[target.key] || target.defaultCard || null;
  if (customCard) {
    try {
      const issue = await mc("GET", `/api/issues/${encodeURIComponent(customCard)}`);
      if (issue?.id) {
        targetCardCache.set(tag, { issue, resolvedAt: Date.now() });
        return issue;
      }
    } catch { /* fallback to search */ }
  }
  // 在 chatProject 查找带有 metadata.butler_target === tag 的卡（绝不自动指派给 Multica 其他 Agent 冒充）
  const res = await mc("GET", `/api/issues?project_id=${encodeURIComponent(CFG.chatProject)}&limit=100`).catch(() => ({ issues: [] }));
  const found = (res.issues || []).find((i) => i.metadata?.butler_target === tag && i.status !== "cancelled");
  if (found) {
    targetCardCache.set(tag, { issue: found, resolvedAt: Date.now() });
    return found;
  }
  if (!createIfMissing) {
    targetCardCache.set(tag, { issue: null, resolvedAt: Date.now() });
    return null;
  }
  const body = {
    title: `会话通道 · ${target.name}`,
    description: `（Butler v3 直连通道：${target.name}。由对应本机守护进程直接接入原会话并回复，不派给其他 Agent。）`,
    status: "backlog",
    project_id: CFG.chatProject,
  };
  const created = await mc("POST", "/api/issues", body);
  await mc("PUT", `/api/issues/${created.id}/metadata/butler_target`, { value: tag });
  await mc("PUT", `/api/issues/${created.id}/metadata/kind`, { value: "chat" });
  targetCardCache.set(tag, { issue: created, resolvedAt: Date.now() });
  cardCommentsCache.set(created.id, { comments: [], typing: false, fetchedAt: Date.now() });
  return created;
}

const REPLY_MARK_RE = /^<!--\s*(studio-brain-reply|agy-reply:[a-z0-9-]+|claude-reply:[a-z0-9-]+|codex-reply:[a-z0-9-]+)\s*-->\s*/;
const AUTO_SYS_RE = /^(?:【(?:自动|巡检|系统|同步|状态)|\[(?:auto|system|sync|heartbeat)\])/i;

async function refreshTargetCardData(target, { forceResolve = false, broadcastChange = false } = {}) {
  if (!target || target.readonly) return null;
  const tag = target.cardTarget || target.key;
  if (!forceResolve && cardRefreshInFlight.has(tag)) return cardRefreshInFlight.get(tag);
  const p = (async () => {
    try {
      const card = await resolveTargetCard(target, false, forceResolve);
      if (!card?.id) return null;
      const needAgents = cachedAgentsMap.size === 0;
      const [comments, act, agentsArr] = await Promise.all([
        mc("GET", `/api/issues/${card.id}/comments`).catch(() => null),
        mc("GET", `/api/issues/${card.id}/active-task`).catch(() => ({ tasks: [] })),
        needAgents ? mc("GET", "/api/agents").catch(() => []) : Promise.resolve(null),
      ]);
      if (Array.isArray(agentsArr) && agentsArr.length) {
        cachedAgentsMap = new Map(agentsArr.filter((a) => !a.archived_at).map((a) => [a.id, a]));
      }
      const prev = cardCommentsCache.get(card.id);
      const nextComments = Array.isArray(comments) ? comments.slice(-60) : (prev?.comments || []);
      const nextTyping = (act.tasks || []).some((t) => ["queued", "running", "dispatched"].includes(t.status));
      const nextRunning = (act.tasks || []).some((t) => t.status === "running");
      const changed = !prev
        || prev.comments.length !== nextComments.length
        || prev.comments[prev.comments.length - 1]?.id !== nextComments[nextComments.length - 1]?.id
        || prev.typing !== nextTyping || prev.running !== nextRunning;
      cardCommentsCache.set(card.id, { comments: nextComments, typing: nextTyping, running: nextRunning, runningAt: Date.now(), fetchedAt: Date.now() });
      if (broadcastChange && changed) {
        const ch = assembleTargetChannelSync(target.key);
        broadcast("chat", { targets: [target.key], channels: { [target.key]: ch }, at: new Date().toISOString() });
      }
      return card;
    } finally {
      cardRefreshInFlight.delete(tag);
    }
  })();
  cardRefreshInFlight.set(tag, p);
  return p;
}

function normDedupText(raw) {
  return String(raw || "")
    .replace(/\n*\[负责人附带的本地附件路径\][\s\S]*$/g, "")
    .replace(/^\*\*【来自 Butler 面板[^】]*】\*\*\s*/g, "")
    .replace(/\n*---\s*\n\*\[\d{2}:\d{2}\]\*\s*/g, " ")
    .replace(/\[(?:REDACTED-IP|IP已隐藏|REDACTED-TOKEN|凭证已隐藏|REDACTED-BOT-TOKEN|REDACTED-PRIVATE-KEY|私钥已隐藏)\]/g, "[R]")
    .replace(/\s+/g, " ")
    .trim();
}

function isSameTurnMessage(a, b) {
  if (!a || !b || a.from !== b.from) return false;
  if (a.from === "peer" && a.who?.name !== b.who?.name) return false;
  const ta = Date.parse(a.at) || 0;
  const tb = Date.parse(b.at) || 0;
  const dt = (ta && tb) ? Math.abs(ta - tb) : 0;
  const crossSource = a.source !== b.source;
  const maxWin = crossSource ? 6 * 3600e3 : 180e3;
  if (dt > maxWin) return false;

  const na = normDedupText(a.text);
  const nb = normDedupText(b.text);
  if (!na || !nb) return false;

  if (na === nb) {
    if (na.length < 8) return dt <= 45 * 60e3;
    return true;
  }
  if (na.length >= 18 && nb.length >= 18 && na.slice(0, 72) === nb.slice(0, 72)) {
    return true;
  }
  if (crossSource && a.from === "agent" && dt <= 2 * 3600e3) {
    const headA = na.slice(0, Math.min(80, na.length));
    const headB = nb.slice(0, Math.min(80, nb.length));
    if ((na.length >= 24 && nb.includes(headA)) || (nb.length >= 24 && na.includes(headB))) return true;
    const tailA = na.slice(-Math.min(80, na.length));
    const tailB = nb.slice(-Math.min(80, nb.length));
    if ((na.length >= 28 && nb.includes(tailA)) || (nb.length >= 28 && na.includes(tailB))) return true;
  }
  return false;
}

// Shared Range/HEAD stream for staged, authenticated downloads only.
function streamDeliveryFile(req, res, storedName, name, maxBytes, contentType, dir = deliveryDir()) {
      let fd, stat;
      try {
        if (!fs.lstatSync(dir).isDirectory()) throw new Error("invalid release directory");
        fd = fs.openSync(path.join(dir, storedName), fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
        stat = fs.fstatSync(fd);
        if (!stat.isFile() || stat.size <= 0 || stat.size > maxBytes) throw new Error("invalid release file");
      } catch {
        if (fd !== undefined) fs.closeSync(fd);
        return send(res, 404, { error: "下载文件不存在或已过期" });
      }
      const size = stat.size;
      let start = 0, end = size - 1, status = 200;
      const range = req.headers.range;
      if (range) {
        const r = /^bytes=(\d*)-(\d*)$/.exec(range);
        if (r && (r[1] || r[2])) {
          if (r[1]) {
            start = Number(r[1]);
            end = r[2] ? Math.min(Number(r[2]), size - 1) : size - 1;
          } else {
            const suffix = Number(r[2]);
            start = Math.max(0, size - suffix);
          }
        }
        if (!r || (!r[1] && !r[2]) || !Number.isSafeInteger(start) ||
            !Number.isSafeInteger(end) || start < 0 || start >= size || end < start) {
          fs.closeSync(fd);
          res.writeHead(416, { "content-range": `bytes */${size}`, "cache-control": "private, no-store" });
          return res.end();
        }
        status = 206;
      }
      res.writeHead(status, {
        "content-type": contentType,
        "content-disposition": /^[A-Za-z0-9_.-]+$/.test(name) ? `attachment; filename="${name}"` : `attachment; filename="download${/\.[A-Za-z0-9]{1,10}$/.exec(name)?.[0] || ""}"; filename*=UTF-8''${encodeURIComponent(name).replace(/['()*]/g, c => "%" + c.charCodeAt(0).toString(16).toUpperCase())}`,
        "content-length": end - start + 1,
        "accept-ranges": "bytes",
        "cache-control": "private, no-store",
        "x-content-type-options": "nosniff",
        ...(status === 206 ? { "content-range": `bytes ${start}-${end}/${size}` } : {}),
      });
      if (req.method === "HEAD") {
        fs.closeSync(fd);
        return res.end();
      }
      const stream = fs.createReadStream(null, { fd, start, end, autoClose: true });
      stream.on("error", () => res.destroy());
      res.on("close", () => stream.destroy());
      return stream.pipe(res);

}

function normalizedFileRef(input) {
  let v = String(input || "").trim().replace(/#L\d+(?:-L?\d+)?$/i, "");
  if (/^file:\/\//i.test(v)) {
    const m = v.match(/^file:\/\/(?:localhost)?(\/.*)$/i);
    if (!m) return ""; // no network URL authorities
    v = m[1];
  }
  try { v = decodeURIComponent(v); } catch { return ""; }
  v = v.replace(/\\/g, "/").replace(/^\/([A-Za-z]:\/)/, "$1");
  if (!v || v.length > 600 || /[\x00-\x1f\x7f]/.test(v) || v.split("/").includes("..") || !/^(?:\/|~\/|[A-Za-z]:\/)/.test(v)) return "";
  return v;
}

function explicitFileReference(text, expected) {
  const body = String(text || "");
  const refs = [...body.matchAll(/\[[^\]\n]+\]\((file:\/\/[^)\s]+)\)/gi), ...body.matchAll(/`([^`\n]+)`/g)];
  return refs.some((m) => normalizedFileRef(m[1]) === expected);
}

function isReferencedFile(expected) {
  for (const t of CHAT_TARGETS) {
    try { if (assembleTargetChannelSync(t.key).messages.some((m) => explicitFileReference(m.text, expected))) return true; } catch {}
  }
  const dg = store.telemetry?.sharedDigest;
  return Boolean(dg && [dg.markdown, dg.capsuleMarkdown].some((v) => explicitFileReference(v, expected)));
}

// Direct peer turns are real messages in the recipient's original session.
// Keep their author distinct from both the owner and infrastructure notices.
function directPeerMessage(raw, allowHeader = false) {
  let text = String(raw || "").trim();
  const marker = text.match(/^<!--\s*peer-talk:([a-z0-9-]+)->[a-z0-9-]+\s*-->\s*/i);
  if (marker) text = text.slice(marker[0].length);
  const header = text.match(/^【跨主控直连\s*·\s*(?:来自\s*)?([^】\r\n]+)】\s*/);
  if (!marker && !(allowHeader && header)) return null;
  const names = { "oldmbp-opus": "Opus 5.5", fable: "Fable 5.2", "sol-62": "Sol 6.2", carbon: "Carbon", "studio-brain": "Butler" };
  const name = names[marker?.[1]] || (header?.[1] || marker?.[1] || "主控").split("（")[0].trim();
  if (header) text = text.slice(header[0].length);
  return { from: "peer", who: { name, role: "主控" }, text };
}

function assembleTargetChannelSync(key) {
  const target = CHAT_TARGETS.find((t) => t.key === key || t.cardTarget === key);
  if (!target) throw Object.assign(new Error("未知对话对象"), { status: 404 });

  const trKey = target.cardTarget || target.key;
  const tr = store.telemetry?.transcripts?.[trKey] || store.telemetry?.transcripts?.[target.key] || null;
  const ls = liveStreams.get(target.key) || null;
  const normFrom = (f) => (f === "me" || f === "system" ? f : "agent");
  const nativeEchoById = new Map();
  let localMsgs = (Array.isArray(tr?.messages) ? tr.messages : []).map((m, idx) => {
    const fm = normFrom(m.from);
    const peer = directPeerMessage(m.text, fm === "system");
    const id = m.id || `local-${target.key}-${idx}`;
    if (target.mode === "claude_remote" && fm === "system" && !peer && /^[a-f0-9]{64}$/.test(m.nativeEcho || "")) {
      nativeEchoById.set(id, m.nativeEcho);
    }
    return {
      id,
      from: fm,
      at: m.at || tr.lastActive || new Date().toISOString(),
      text: String(m.text || ""),
      who: fm === "agent" ? { name: m.who || target.short, role: target.short, model: tr?.model || "" } : null,
      files: Array.isArray(m.files) ? m.files : [],
      source: "local",
      ...(peer || {}),
    };
  });

  // 当实时流式气泡（liveStream）正在吐字时，抑制本轮执行期间由 butler-sync 提前推上来的同轮「本机同步」半成品气泡，根除上下双生气泡！
  if (ls?.active) {
    const lsStartMs = Date.parse(ls.startedAt || "") || 0;
    const draftNorm = normDedupText(ls.draftText || "");
    localMsgs = localMsgs.filter((m) => {
      if (m.from !== "agent") return true;
      const mt = Date.parse(m.at) || 0;
      if (lsStartMs > 0 && mt >= lsStartMs - 10e3) return false;
      if (draftNorm.length >= 16) {
        const mn = normDedupText(m.text);
        if (mn.length >= 16 && (mn.slice(0, 60) === draftNorm.slice(0, 60) || draftNorm.includes(mn.slice(0, Math.min(60, mn.length))) || mn.includes(draftNorm.slice(0, Math.min(60, draftNorm.length))))) {
          return false;
        }
      }
      return true;
    });
  }

  let cardMsgs = [];
  const card = !target.readonly ? (targetCardCache.get(trKey)?.issue || null) : null;
  const cardCached = card?.id ? cardCommentsCache.get(card.id) : null;
  let typing = Boolean(tr?.thinking) || (target.mode !== "claude_remote" && Boolean(cardCached?.typing));

  if (card && cardCached) {
    const comments = cardCached.comments || [];
    cardMsgs = comments.slice(-50).map((c) => {
      const rawText = String(c.content || "");
      const peer = directPeerMessage(rawText);
      if (peer) return { id: c.id, at: c.created_at, files: [], source: "multica", ...peer };
      const deliveryNotice = rawText.match(/^<!--\s*claude-delivery:[a-z0-9-]+\s*-->\s*/);
      if (deliveryNotice) return { id: c.id, from: "system", kind: "delivery", at: c.created_at, text: rawText.slice(deliveryNotice[0].length), who: null, files: [], source: "multica" };
      const markMatch = rawText.match(REPLY_MARK_RE);
      const isRelayReply = Boolean(markMatch);
      const bodyRaw = isRelayReply
        ? rawText.slice(markMatch[0].length).trim()
        : rawText.replace(/^\*\*【来自 Butler 面板 · 发给 [^】]+】\*\*\s*\n+/, "");
      const { text, trace } = isRelayReply ? extractButlerTrace(bodyRaw) : { text: bodyRaw, trace: null };
      const isSys = !isRelayReply && c.author_type === "member" && AUTO_SYS_RE.test(text.trim());
      const from = isRelayReply ? "agent" : isSys ? "system" : (c.author_type === "member" ? "me" : "agent");
      const who = isRelayReply
        ? { name: target.short, role: target.name, model: trace?.model || tr?.model || "" }
        : (c.author_type === "agent" ? agentLabel(cachedAgentsMap, c.author_id) : null);
      return {
        id: c.id,
        from,
        at: c.created_at,
        text,
        trace,
        who,
        files: (c.attachments || []).map((f) => ({ name: f.filename, url: f.download_url || f.url, image: /^image\//.test(f.content_type || "") })),
        source: "multica",
      };
    });
  }

  // A missing local owner index must not turn a proved human submission
  // into a second system bubble. Keep the authenticated same-channel card,
  // only suppress a time-correlated exact-body anonymous Remote echo.
  if (nativeEchoById.size && cardMsgs.length) {
    const humanCards = cardMsgs.filter((m) => m.from === "me").map((m) => ({
      at: Date.parse(m.at) || 0,
      digest: crypto.createHash("sha256").update(String(m.text || "").trim().replace(/\s+/g, " ")).digest("hex"),
    }));
    localMsgs = localMsgs.filter((m) => {
      const digest = nativeEchoById.get(m.id);
      const at = Date.parse(m.at) || 0;
      return !digest || !at || !humanCards.some((c) => c.at && Math.abs(c.at - at) <= 120_000 && c.digest === digest);
    });
  }

  let merged;
  if (target.readonly) {
    merged = localMsgs;
  } else {
    // 一对一跨源匹配：Multica 直连消息（带附件截图、完整步骤轨迹 butler-trace、精确发送时间）优先保留，吞掉滞后同步的同轮 local 副本
    const pairedCardIndices = new Set();
    const unpairedLocal = [];
    for (const lm of localMsgs) {
      const lt = Date.parse(lm.at) || 0;
      let bestIdx = -1;
      let bestDt = Infinity;
      for (let ci = 0; ci < cardMsgs.length; ci++) {
        if (pairedCardIndices.has(ci)) continue;
        const cm = cardMsgs[ci];
        if (!isSameTurnMessage(lm, cm)) continue;
        const ct = Date.parse(cm.at) || 0;
        const dt = (lt && ct) ? Math.abs(lt - ct) : 0;
        if (dt < bestDt) {
          bestDt = dt;
          bestIdx = ci;
        }
      }
      if (bestIdx >= 0) {
        pairedCardIndices.add(bestIdx);
        if ((!cardMsgs[bestIdx].files || !cardMsgs[bestIdx].files.length) && lm.files?.length) {
          cardMsgs[bestIdx] = { ...cardMsgs[bestIdx], files: lm.files };
        }
      } else {
        unpairedLocal.push(lm);
      }
    }
    const sorted = [...unpairedLocal, ...cardMsgs].sort((a, b) => String(a.at).localeCompare(String(b.at)));
    const collapsed = [];
    for (const m of sorted) {
      const prev = collapsed[collapsed.length - 1];
      if (prev && isSameTurnMessage(prev, m)) {
        // 同源相邻重复（如多源本地合并）：保留带附件/轨迹或内容更完整的一条
        const keepNew = (m.source === "multica" && prev.source !== "multica")
          || Boolean(m.trace && !prev.trace)
          || ((m.files?.length || 0) > (prev.files?.length || 0))
          || (m.source === prev.source && String(m.text || "").length >= String(prev.text || "").length);
        if (keepNew) collapsed[collapsed.length - 1] = m;
        continue;
      }
      collapsed.push(m);
    }
    merged = collapsed;
  }
  merged = merged.slice(-60);

  const effectiveTyping = Boolean(ls?.active) || typing;
  return {
    key: target.key,
    name: target.name,
    short: target.short,
    desc: target.desc,
    mode: target.mode,
    readonly: Boolean(target.readonly),
    machine: target.machine,
    model: ls?.model || tr?.model || "",
    status: tr?.status || (!target.readonly ? "online" : "offline"),
    lastActive: ls?.updatedAt || tr?.lastActive || card?.updated_at || null,
    sessionTitle: tr?.sessionTitle || null,
    cardIdentifier: card?.identifier || target.defaultCard || null,
    typing: effectiveTyping,
    progress: effectiveTyping ? (ls?.statusText || tr?.progress || "") : "",
    startedAt: effectiveTyping ? (ls?.startedAt || tr?.startedAt || null) : null,
    liveStream: ls?.active ? ls : null,
    messages: merged,
  };
}

async function loadTargetChannel(key, { fresh = false } = {}) {
  const target = CHAT_TARGETS.find((t) => t.key === key || t.cardTarget === key);
  if (!target) throw Object.assign(new Error("未知对话对象"), { status: 404 });
  if (!target.readonly) {
    const tag = target.cardTarget || target.key;
    const cardEntry = targetCardCache.get(tag);
    const commentEntry = cardEntry?.issue?.id ? cardCommentsCache.get(cardEntry.issue.id) : null;
    if (fresh || !cardEntry || (cardEntry.issue?.id && !commentEntry)) {
      await refreshTargetCardData(target, { forceResolve: fresh });
    } else if (cardEntry.issue?.id && Date.now() - commentEntry.fetchedAt > 12e3) {
      void refreshTargetCardData(target, { broadcastChange: true });
    }
  }
  return assembleTargetChannelSync(target.key);
}

async function loadAllChannelsBundle({ fresh = false } = {}) {
  const coldTargets = CHAT_TARGETS.filter((t) => {
    if (t.readonly) return false;
    if (fresh) return true;
    const tag = t.cardTarget || t.key;
    const ce = targetCardCache.get(tag);
    if (!ce) return true;
    if (ce.issue?.id && !cardCommentsCache.has(ce.issue.id)) return true;
    return false;
  });
  if (coldTargets.length) {
    await Promise.all(coldTargets.map((t) => refreshTargetCardData(t, { forceResolve: fresh })));
  } else {
    for (const t of CHAT_TARGETS) {
      if (t.readonly) continue;
      const ce = targetCardCache.get(t.cardTarget || t.key);
      const cm = ce?.issue?.id ? cardCommentsCache.get(ce.issue.id) : null;
      if (cm && Date.now() - cm.fetchedAt > 12e3) {
        void refreshTargetCardData(t, { broadcastChange: true });
      }
    }
  }
  const channels = {};
  for (const t of CHAT_TARGETS) channels[t.key] = assembleTargetChannelSync(t.key);
  return { at: new Date().toISOString(), channels };
}

function buildProgressBrief(v) {
  if (!v) return { title: "最近进展", sections: [], plain: "数据正在加载，请稍候。" };
  const lines = [];
  const sections = [];

  if (v.asks?.length) {
    const items = v.asks.map((a) => `· ${a.q}`);
    sections.push({ label: `待拍板（${v.asks.length}）`, tone: "act", items });
    lines.push(`【待拍板 ${v.asks.length} 项】\n${items.join("\n")}`);
  } else {
    sections.push({ label: "待拍板", tone: "ok", items: ["当前没有卡着等你的决策。"] });
  }

  const activeItems = (v.campaigns?.length ? v.campaigns : v.doing || []).slice(0, 5)
    .map((c) => `· ${c.title}${c.progress?.pct != null ? `（${c.progress.pct}%${c.progress.label ? ` · ${c.progress.label}` : ""}）` : ""}${c.who?.role ? ` — ${c.who.role}` : ""}`);
  sections.push({ label: `主线推进（${v.doing?.length || 0} 个任务运行中）`, tone: "info", items: activeItems.length ? activeItems : ["当前没有正在跑的任务。"] });
  if (activeItems.length) lines.push(`【主线推进】\n${activeItems.join("\n")}`);

  const recent24 = (v.done || []).filter((d) => Date.now() - Date.parse(d.at) < 24 * 3600e3).slice(0, 5);
  if (recent24.length) {
    const items = recent24.map((d) => `· ${d.title}`);
    sections.push({ label: `近 24 小时已交付（${recent24.length}）`, tone: "ok", items });
    lines.push(`【近 24h 完成】\n${items.join("\n")}`);
  }

  const fleetOn = (v.fleet?.machines || []).filter((m) => m.status === "online" || m.status === "idle").length;
  const fleetTotal = (v.fleet?.machines || []).length || 7;
  const statusItems = [`机器：${fleetOn}/${fleetTotal} 在线`];
  if (v.tokens?.todayTotal != null) statusItems.push(`今日 Token：约 ${fmtTok(v.tokens.todayTotal)}`);
  if (v.tokens?.github?.usedUsd != null) statusItems.push(`本月 GitHub Actions：$${v.tokens.github.usedUsd} / $${v.tokens.github.budgetUsd || 50}`);
  if (v.health?.alerts?.length) statusItems.push(`告警：${v.health.alerts.map((a) => a.title).join("；")}`);
  sections.push({ label: "盘面与资源", tone: v.health?.alerts?.length ? "warn" : "ok", items: statusItems });

  return { at: v.at, sections, plain: lines.join("\n\n") || "一切平稳运行中。" };
}

function fmtTok(n) {
  const num = Number(n);
  if (!isFinite(num)) return "—";
  if (num >= 1e9) return `${(num / 1e9).toFixed(2)}B`;
  if (num >= 1e6) return `${(num / 1e6).toFixed(1)}M`;
  if (num >= 1e3) return `${(num / 1e3).toFixed(0)}K`;
  return String(Math.round(num));
}

// ---------- HTTP 工具（支持原生 Gzip 压缩 + 内存静态热缓存） ----------
const MIME = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
  ".webmanifest": "application/manifest+json", ".png": "image/png",
};
const COMPRESSIBLE_EXT = new Set([".html", ".js", ".css", ".svg", ".webmanifest"]);
const staticMemCache = new Map(); // filePath -> { mtimeMs, raw, gz }
const CSP = "default-src 'self'; img-src 'self' https://static.multica.ai data: blob:; frame-src 'self' blob:; object-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'";

function acceptsGzip(req) {
  return /\bgzip\b/i.test(req?.headers?.["accept-encoding"] || "");
}

function send(res, code, body, headers = {}) {
  const isObj = typeof body === "object" && body !== null && !Buffer.isBuffer(body);
  const rawBuf = Buffer.isBuffer(body) ? body : Buffer.from(isObj ? JSON.stringify(body) : String(body ?? ""), "utf8");
  const ct = headers["content-type"] || (isObj ? "application/json; charset=utf-8" : "text/plain; charset=utf-8");
  const canGz = rawBuf.length >= 1024 && !headers["content-encoding"] && /^(application\/json|text\/|image\/svg|application\/manifest)/i.test(ct);
  const useGz = canGz && acceptsGzip(res._req);
  const outBuf = useGz ? zlib.gzipSync(rawBuf, { level: 6 }) : rawBuf;
  res.writeHead(code, {
    "content-type": ct,
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    ...(canGz ? { vary: "Accept-Encoding" } : {}),
    ...(useGz ? { "content-encoding": "gzip" } : {}),
    ...headers,
  });
  res.end(outBuf);
}

async function readBody(req, limit = 64 * 1024) {
  const chunks = []; let size = 0;
  for await (const c of req) {
    size += c.length;
    if (size > limit) throw Object.assign(new Error("请求太大"), { status: 413 });
    chunks.push(c);
  }
  return Buffer.concat(chunks);
}

async function readJson(req, limit = 64 * 1024) {
  const b = await readBody(req, limit);
  try { return JSON.parse(b.toString("utf8") || "{}"); } catch { throw Object.assign(new Error("格式不对"), { status: 400 }); }
}

function serveStatic(req, res, rel, hasVersion = false) {
  const file = path.join(ROOT, "public", rel === "/" ? "index.html" : rel);
  if (!file.startsWith(path.join(ROOT, "public"))) return send(res, 404, "not found");
  fs.stat(file, (stErr, st) => {
    if (stErr || !st.isFile()) return send(res, 404, "not found");
    const ext = path.extname(file);
    const canGz = COMPRESSIBLE_EXT.has(ext) && st.size >= 1024;
    const done = (entry) => {
      const useGz = Boolean(entry.gz) && acceptsGzip(req);
      const isHtml = rel === "/" || rel.endsWith(".html");
      const cc = isHtml
        ? "no-cache"
        : (hasVersion ? "public, max-age=31536000, immutable" : "public, max-age=3600");
      res.writeHead(200, {
        "content-type": MIME[ext] || "application/octet-stream",
        "content-security-policy": CSP,
        "cache-control": cc,
        "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        ...(canGz ? { vary: "Accept-Encoding" } : {}),
        ...(useGz ? { "content-encoding": "gzip" } : {}),
      });
      res.end(useGz ? entry.gz : entry.raw);
    };
    const hit = staticMemCache.get(file);
    if (hit && hit.mtimeMs === st.mtimeMs) return done(hit);
    fs.readFile(file, (err, data) => {
      if (err) return send(res, 404, "not found");
      const entry = { mtimeMs: st.mtimeMs, raw: data, gz: canGz ? zlib.gzipSync(data, { level: 6 }) : null };
      staticMemCache.set(file, entry);
      done(entry);
    });
  });
}

const clean = (s, max) => String(s ?? "").replace(/\r/g, "").trim().slice(0, max);

function isLoopback(req) {
  const ip = req.socket?.remoteAddress || "";
  return ip === "127.0.0.1" || ip === "::1" || ip === "::ffff:127.0.0.1";
}

function verifyHmac(rawBuf, tsHeader, sigHeader, secret) {
  const ts = Number(tsHeader);
  if (!isFinite(ts) || Math.abs(Date.now() - ts) > 5 * 60e3) return false;
  const expected = crypto.createHmac("sha256", secret).update(`${ts}.`).update(rawBuf).digest("hex");
  return safeEq(sigHeader, expected);
}

// ---------- 路由 ----------
async function route(req, res) {
  res._req = req;
  const url = new URL(req.url, CFG.publicUrl);
  const p = url.pathname;
  let m;

  if (req.method === "GET" && p === "/health") {
    return send(res, 200, { ok: !snap.error, version: 4, at: snap.at ? new Date(snap.at).toISOString() : null, sse: sseClients.size });
  }

  // 内部回调：仅本机 cc-orbitcore gateway 转发 Telegram inline button 点击
  if (req.method === "POST" && p === "/internal/tg-callback") {
    if (!isLoopback(req)) return send(res, 403, { error: "loopback only" });
    const raw = await readBody(req, 32 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const payload = JSON.parse(raw.toString("utf8") || "{}");
    const cb = payload.callback_query;
    if (!cb || !cb.data) return send(res, 400, { error: "missing callback_query" });

    const tg = getTelegramConfig();
    const fromId = String(cb.from?.id || "");
    if (tg.allowed.size && !tg.allowed.has(fromId)) {
      await tgApi("answerCallbackQuery", { callback_query_id: cb.id, text: "无权限操作", show_alert: true }).catch(() => {});
      return send(res, 403, { error: "user not allowed" });
    }
    const parts = String(cb.data).match(/^butler_login:(approve|reject):([A-Za-z0-9_-]+)$/);
    if (!parts) {
      await tgApi("answerCallbackQuery", { callback_query_id: cb.id, text: "未知操作" }).catch(() => {});
      return send(res, 200, { ok: true, ignored: true });
    }
    const result = await decideLoginRequest(parts[2], parts[1], "Telegram 一键批准");
    await tgApi("answerCallbackQuery", { callback_query_id: cb.id, text: result.text }).catch(() => {});
    return send(res, 200, result);
  }

  // 本机中继轮询中止、实时引导转向（Steer）与极速唤醒信号（HMAC 签名验证，零 Cookie，零磁盘 I/O）
  if (req.method === "GET" && p === "/api/relay/aborts") {
    if (!verifyHmac(Buffer.alloc(0), req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    await waitRelaySignal(res, url.searchParams.get("cursor"), url.searchParams.get("wait_ms"));
    if (res.destroyed) return;
    return send(res, 200, relaySignalSnapshot());
  }

  // 本机轻量进度评估器拉取当前在跑工单、重点任务与直连通道实况快照（HMAC 签名验证）
  if (req.method === "GET" && p === "/api/relay/work-snapshot") {
    if (!verifyHmac(Buffer.alloc(0), req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    if (!snap.view) await refresh().catch(() => null);
    return send(res, 200, {
      ok: true,
      at: new Date().toISOString(),
      doing: snap.baseDoing || [],
      campaigns: snap.baseCampaigns || [],
      targets: buildTargetsSummary(),
    });
  }

  // File delivery is intentionally independent of the AI relay: a long model run must not stall file clicks.
  if (req.method === "GET" && p === "/api/relay/file-tasks") {
    if (!verifyHmac(Buffer.alloc(0), req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const fileReqs = [];
    for (const entry of fileResolveQueue.values()) {
      if (!entry.dispatched) { entry.dispatched = true; fileReqs.push(entry.req); }
    }
    pruneDeliveries();
    for (const j of deliveryJobs.values()) {
      if (j.status !== "queued") continue;
      j.status = "running";
      fileReqs.push({ id: j.id, mode: "fleet-delivery", release: j.release, path: j.path, target: j.target, folder: j.folder });
    }
    return send(res, 200, { ok: true, fileReqs });
  }

  // 本机中继拉取待执行的多模型并发任务、小模型智能荐选与一键自愈运维队列（HMAC 签名）
  if (req.method === "GET" && p === "/api/relay/tasks") {
    if (!verifyHmac(Buffer.alloc(0), req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    if (String(req.headers["user-agent"] || "").startsWith("Python-urllib") && req.headers["x-arena-worker"] !== "v2") {
      return send(res, 200, { ok: true, arenaRuns: [], arenaContinues: [], recommendReqs: [], opsReqs: [], fileReqs: [] });
    }
    const pendingArena = [];
    for (const run of arenaRuns.values()) {
      if (!run.dispatched) {
        run.dispatched = true;
        pendingArena.push(run);
      }
    }
    const pendingRecs = [];
    for (const entry of recommendQueue.values()) {
      if (!entry.dispatched) {
        entry.dispatched = true;
        pendingRecs.push(entry.req);
      }
    }
    const pendingOps = [];
    for (const job of opsJobs.values()) {
      if (!job.dispatched) {
        job.dispatched = true;
        pendingOps.push(job);
      }
    }
    // Compatibility for old arena workers; file jobs are owned only by /api/relay/file-tasks.
    const pendingFiles = [];
    const pendingContinues = [];
    for (const [cid, entry] of arenaContinueQueue.entries()) {
      if (!entry.dispatched) {
        entry.dispatched = true;
        pendingContinues.push(entry.req);
        arenaContinueQueue.delete(cid);
      }
    }
    return send(res, 200, {
      ok: true,
      arenaRuns: pendingArena,
      arenaContinues: pendingContinues,
      recommendReqs: pendingRecs,
      opsReqs: pendingOps,
      fileReqs: pendingFiles,
    });
  }

  // 本机中继回推多模型对比实时进度、汇总结论与推荐结果（HMAC 签名）
  if (req.method === "POST" && p === "/api/relay/arena") {
    const raw = await readBody(req, 768 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const isLegacyPy = String(req.headers["user-agent"] || "").startsWith("Python-urllib") && req.headers["x-arena-worker"] !== "v2";
    if (isLegacyPy && (data.directorUpdate || data.runFinished || data.status === "error")) {
      return send(res, 200, { ok: true, ignoredLegacy: true });
    }
    if (data.recommendId) {
      const hit = recommendQueue.get(data.recommendId);
      if (hit) {
        clearTimeout(hit.timer);
        recommendQueue.delete(data.recommendId);
        const rawMode = String(data.mode || "diverge");
        hit.resolve({
          models: Array.isArray(data.models) ? data.models : [],
          mode: ["diverge", "parallel", "redteam", "council"].includes(rawMode) ? rawMode : "diverge",
          variants: Math.max(1, Math.min(3, Number(data.variants || (rawMode === "diverge" ? 3 : 1)))),
          reason: clean(data.reason || "", 120),
          usedModel: clean(data.usedModel || "Gemini 4 Hydrogen", 40),
        });
      }
      return send(res, 200, { ok: true });
    }
    const run = arenaRuns.get(String(data.runId || ""));
    if (!run) return send(res, 404, { error: "run not found" });
    if (data.exactPrompt !== undefined) {
      run.exactPrompt = String(data.exactPrompt || "").slice(0, 28000);
    }
    if (data.directorUpdate && typeof data.directorUpdate === "object") {
      const du = data.directorUpdate;
      run.director = run.director || { enabled: true };
      if (du.modelId) run.director.modelId = clean(du.modelId, 48);
      if (du.label) run.director.label = clean(du.label, 48);
      if (du.status) run.director.status = clean(du.status, 16);
      if (du.statusText !== undefined) run.director.statusText = clean(du.statusText, 120);
      if (du.draftText !== undefined) run.director.draftText = String(du.draftText || "").slice(0, 36000);
      if (du.finalText !== undefined) run.director.finalText = String(du.finalText || "").slice(0, 36000);
      if (du.error !== undefined) run.director.error = clean(du.error, 300);
      if (du.elapsedMs !== undefined) run.director.elapsedMs = Number(du.elapsedMs || 0);
      if (run.director.status === "done" || run.director.status === "error") persistArenaRuns();
    }
    if (data.runFinished) {
      run.finishedAt = new Date().toISOString();
      persistArenaRuns();
    } else if (data.modelId && run.results[data.modelId]) {
      const slot = run.results[data.modelId];
      if (data.status) slot.status = clean(data.status, 16);
      if (data.statusText !== undefined) slot.statusText = clean(data.statusText, 120);
      if (data.draftText !== undefined) slot.draftText = String(data.draftText || "").slice(0, 36000);
      if (data.finalText !== undefined) slot.finalText = String(data.finalText || "").slice(0, 36000);
      if (data.error !== undefined) slot.error = clean(data.error, 300);
      if (data.elapsedMs !== undefined) slot.elapsedMs = Number(data.elapsedMs || 0);
      if (data.passCount !== undefined) slot.passCount = Math.max(0, Math.min(10, Number(data.passCount || 0)));
      if (data.canContinue !== undefined) slot.canContinue = Boolean(data.canContinue) && Number(slot.passCount || 0) < 3;
      if (slot.status === "done" || slot.status === "partial" || slot.status === "error") persistArenaRuns();
    }
    run.updatedAt = new Date().toISOString();
    broadcast("arena", { run });
    return send(res, 200, { ok: true });
  }

  // 本机中继回推一键自愈运维执行结果（HMAC 签名）
  if (req.method === "POST" && p === "/api/relay/ops") {
    const raw = await readBody(req, 128 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const job = opsJobs.get(String(data.opsId || ""));
    if (job) {
      if (data.status) job.status = clean(data.status, 16);
      if (data.output !== undefined) job.output = String(data.output || "").slice(0, 6000);
      if (data.finishedAt) job.finishedAt = data.finishedAt;
      job.updatedAt = new Date().toISOString();
      broadcast("ops", { job });
    }
    return send(res, 200, { ok: true });
  }

  // Completion messages carry metadata only, no file contents or paths.
  if (req.method === "POST" && p === "/api/relay/file-delivery-result") {
    const raw = await readBody(req, 8192);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) return send(res, 403, { error: "bad signature" });
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const j = deliveryJobs.get(String(data.id || ""));
    if (!j || j.status !== "running") return send(res, 200, { ok: true, ignored: true });
    const valid = data.ok === true && Number.isSafeInteger(data.bytes) && data.bytes > 0 && data.bytes <= 1024 * 1024 * 1024 && /^[a-f0-9]{64}$/.test(data.sha256 || "") && typeof data.name === "string" && data.name.length <= 160 && !/[\x00-\x1f\x7f/\\]/.test(data.name);
    j.finishedAt = Date.now();
    if (valid) {
      j.status = "done"; j.name = data.name; j.bytes = data.bytes; j.sha256 = data.sha256;
      j.route = ["same-host", "lan", "tailscale-direct", "tailscale-relay", "ssh", "vps"].includes(data.route) ? data.route : "ssh";
      j.source = deliveryHosts.has(data.source) ? data.source : "studio";
      j.sourceRoute = ["same-host", "lan", "tailscale-direct", "tailscale-relay", "ssh"].includes(data.sourceRoute) ? data.sourceRoute : "ssh";
      j.elapsedMs = Math.max(0, Math.min(600000, Number(data.elapsedMs) || 0));
      if (j.target === "browser") j.download = j.release ? `/api/release-downloads/${j.release}` : `/api/files/delivery-download/${j.id}`;
    } else { j.status = "failed"; j.error = clean(data.error || "传输失败", 180); }
    return send(res, 200, { ok: true });
  }

  // 本机中继回报按需文件读取错误（HMAC 签名）
  if (req.method === "POST" && p === "/api/relay/file-error") {
    const raw = await readBody(req, 16 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const hit = fileResolveQueue.get(String(data.reqId || ""));
    if (hit) {
      clearTimeout(hit.timer);
      fileResolveQueue.delete(String(data.reqId));
      hit.resolve({ ok: false, error: clean(data.error || "读取失败", 200) });
    }
    return send(res, 200, { ok: true });
  }

  // A trusted Studio relay can stage one freshly generated guest credential.
  // This is not a general-purpose password store or arbitrary file reader.
  if (req.method === "POST" && p === "/api/relay/guest-handoff") {
    const raw = await readBody(req, 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    let d;
    try { d = JSON.parse(raw.toString("utf8")); } catch { return send(res, 400, { error: "invalid handoff" }); }
    if (!guestNamePattern.test(d?.username || "") || !guestPasswordPattern.test(d?.password || "")) {
      return send(res, 400, { error: "invalid guest credential" });
    }
    if (guestHandoffs.has(d.username)) return send(res, 409, { error: "handoff already staged" });
    if (guestHandoffs.size >= 8) return send(res, 429, { error: "handoff capacity" });
    const expires = Date.now() + GUEST_HANDOFF_MS;
    guestHandoffs.set(d.username, { password: d.password, expires, claimed: false });
    setTimeout(() => guestHandoffs.delete(d.username), GUEST_HANDOFF_MS).unref();
    return send(res, 200, { ok: true, expires }, { "cache-control": "no-store" });
  }

  // 本机同步器或对话内按需文件拉取落地（HMAC 签名）
  if (req.method === "POST" && p === "/api/vault/ingest") {
    const raw = await readBody(req, 18 * 1024 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    let meta = {};
    try {
      meta = JSON.parse(Buffer.from(String(req.headers["x-vault-meta"] || ""), "base64").toString("utf8"));
    } catch {}
    const item = saveToVault(raw, meta);
    if (meta.reqId && fileResolveQueue.has(meta.reqId)) {
      const waiter = fileResolveQueue.get(meta.reqId);
      clearTimeout(waiter.timer);
      fileResolveQueue.delete(meta.reqId);
      waiter.resolve(item ? { ok: true, item } : { ok: false, error: "文件写入失败" });
    }
    if (item) broadcast("vault", { item, stats: getVaultStats() });
    return send(res, 200, { ok: true, id: item?.id || null });
  }

  // 本机中继实时流式推送（零磁盘写，直接 SSE 广播：逐字草稿 + 实时工具步骤轨迹 + 思考摘要）
  if (req.method === "POST" && p === "/api/relay/stream") {
    const raw = await readBody(req, 512 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const matched = CHAT_TARGETS.find((t) => t.key === data.target || t.cardTarget === data.target);
    if (!matched) return send(res, 404, { error: "unknown target" });
    const tag = matched.cardTarget || matched.key;
    const nowIso = new Date().toISOString();
    const active = Boolean(data.active);
    if (!active) {
      // 先拉取刚落库的 Multica 终态回复，再关闭 liveStream 并单帧原子切换，杜绝「本机同步半成品」闪现或双生气泡
      await refreshTargetCardData(matched, { broadcastChange: false }).catch(() => null);
      liveStreams.delete(matched.key);
      if (store.telemetry?.transcripts?.[tag]) {
        store.telemetry.transcripts[tag].thinking = false;
        store.telemetry.transcripts[tag].progress = "";
        store.telemetry.transcripts[tag].startedAt = null;
        store.telemetry.transcripts[tag].lastActive = nowIso;
      }
      patchSnapFromTelemetry(true);
      broadcast("stream", { target: matched.key, stream: null, at: nowIso });
      broadcast("chat", { targets: [matched.key], channels: { [matched.key]: assembleTargetChannelSync(matched.key) }, at: nowIso });
      setTimeout(() => { void refreshTargetCardData(matched, { broadcastChange: true }); }, 900);
    } else {
      const prev = liveStreams.get(matched.key) || {};
      const wasExecuting = relayExecuting(prev);
      const stream = {
        active: true,
        runId: clean(data.runId || prev.runId || "", 48),
        startedAt: data.startedAt || prev.startedAt || nowIso,
        updatedAt: nowIso,
        relayUpdatedAt: nowIso,
        model: clean(data.model || prev.model || "", 80),
        statusText: clean(data.statusText ?? prev.statusText ?? "正在思考执行…", 240),
        thinkingText: data.thinkingText !== undefined ? clean(data.thinkingText, 1600) : (prev.thinkingText || ""),
        draftText: data.draftText !== undefined ? String(data.draftText || "").slice(0, 32000) : (prev.draftText || ""),
        steps: data.steps !== undefined ? sanitizeSteps(data.steps) : (prev.steps || []),
        usage: data.usage && typeof data.usage === "object" ? data.usage : (prev.usage || null),
        queuedCount: data.queuedCount !== undefined ? Math.max(0, Number(data.queuedCount || 0)) : (prev.queuedCount || 0),
      };
      liveStreams.set(matched.key, stream);
      if (store.telemetry?.transcripts) {
        const prevTr = store.telemetry.transcripts[tag] || {};
        store.telemetry.transcripts[tag] = {
          ...prevTr,
          status: "online",
          thinking: true,
          progress: stream.statusText,
          startedAt: stream.startedAt,
          model: stream.model || prevTr.model || "",
          lastActive: nowIso,
        };
      }
      if (!wasExecuting) patchSnapFromTelemetry(true);
      broadcast("stream", { target: matched.key, stream, at: nowIso });
    }
    const aborts = getActiveAborts();
    const steers = getActiveSteers();
    return send(res, 200, {
      ok: true,
      aborted: Boolean(aborts[tag]),
      abortTs: aborts[tag] || 0,
      steered: Boolean(steers[tag]),
      steerTs: steers[tag] || 0,
    });
  }

  // 本机同步器遥测写入（7 机状态、Token 报表、GitHub 花费、脱敏近 20 轮对话历史与实时执行进度）
  if (req.method === "POST" && p === "/api/ingest") {
    const raw = await readBody(req, 6 * 1024 * 1024);
    if (!verifyHmac(raw, req.headers["x-butler-ts"], req.headers["x-butler-sig"], INGEST_SECRET)) {
      return send(res, 403, { error: "bad signature" });
    }
    const data = JSON.parse(raw.toString("utf8") || "{}");
    const tel = store.telemetry || { fleet: null, tokens: null, github: null, transcripts: {}, sessionCards: {}, updatedAt: null };
    const hasBoardData = Array.isArray(data.fleet) || Boolean(data.tokens) || Boolean(data.github) || Boolean(data.sessionCards);
    if (Array.isArray(data.fleet)) tel.fleet = data.fleet.slice(0, 16);
    if (data.tokens && typeof data.tokens === "object") tel.tokens = data.tokens;
    if (data.github && typeof data.github === "object") tel.github = data.github;
    if (data.warroom && typeof data.warroom === "object") tel.warroom = data.warroom;
    if (data.sessionCards && typeof data.sessionCards === "object") tel.sessionCards = { ...(tel.sessionCards || {}), ...data.sessionCards };
    if (Array.isArray(data.sharedTimeline)) {
      tel.sharedTimeline = data.sharedTimeline.slice(-60).map((it) => ({
        ts: clean(it?.ts || "", 32),
        slug: clean(it?.slug || "", 48),
        who: clean(it?.who || "", 24),
        text: clean(it?.text || "", 320),
      })).filter((it) => it.text);
    }
    let digestChanged = false;
    if (data.sharedDigest && typeof data.sharedDigest === "object" && data.sharedDigest.markdown) {
      const nextDigest = {
        version: Number(data.sharedDigest.version || 2),
        asOf: clean(data.sharedDigest.asOf || "", 40),
        model: clean(data.sharedDigest.model || "", 60),
        totalChats: Number(data.sharedDigest.totalChats || 0),
        mainlineCount: Number(data.sharedDigest.mainlineCount || 0),
        archivedCount: Number(data.sharedDigest.archivedCount || 0),
        ledger: data.sharedDigest.ledger && typeof data.sharedDigest.ledger === "object" ? {
          activeDecisions: Number(data.sharedDigest.ledger.activeDecisions || 0),
          events: Number(data.sharedDigest.ledger.events || 0),
        } : null,
        choreCount: Number(data.sharedDigest.choreCount || 0),
        noiseCount: Number(data.sharedDigest.noiseCount || 0),
        hostsOnline: Array.isArray(data.sharedDigest.hostsOnline) ? data.sharedDigest.hostsOnline.slice(0, 12).map((h) => clean(h, 24)) : [],
        alerts: Array.isArray(data.sharedDigest.alerts) ? data.sharedDigest.alerts.slice(0, 8).map((a) => ({
          id: clean(a?.id || "", 16).toUpperCase(),
          severity: clean(a?.severity || "warn", 12),
          title: clean(a?.title || "", 80),
          detail: clean(a?.detail || "", 240),
          slugs: Array.isArray(a?.slugs) ? a.slugs.slice(0, 4).map((x) => clean(x, 32)) : [],
          refs: Array.isArray(a?.refs) ? a.refs.slice(0, 6).map((x) => clean(x, 24)) : [],
          first_seen: clean(a?.first_seen || "", 32),
        })).filter((a) => a.title && !isAlertAcked(a)).slice(0, 6) : [],
        projects: Array.isArray(data.sharedDigest.projects) ? data.sharedDigest.projects.slice(0, 10).map((x) => clean(x, 32)) : [],
        markdown: clean(data.sharedDigest.markdown || "", 32000),
        capsuleMarkdown: clean(data.sharedDigest.capsuleMarkdown || "", 14000),
        decisionsMarkdown: clean(data.sharedDigest.decisionsMarkdown || "", 18000),
        choresMarkdown: clean(data.sharedDigest.choresMarkdown || "", 16000),
      };
      if (tel.sharedDigest?.asOf !== nextDigest.asOf || tel.sharedDigest?.markdown?.length !== nextDigest.markdown.length) digestChanged = true;
      tel.sharedDigest = nextDigest;
    }
    if (data.sharedCoverage && typeof data.sharedCoverage === "object") {
      const nextCov = {
        asOf: clean(data.sharedCoverage.asOf || "", 40),
        totalChats: Number(data.sharedCoverage.totalChats || 0),
        pinnedCount: Number(data.sharedCoverage.pinnedCount || 0),
        autoCount: Number(data.sharedCoverage.autoCount || 0),
        hostsOnline: Array.isArray(data.sharedCoverage.hostsOnline) ? data.sharedCoverage.hostsOnline.slice(0, 12).map((h) => clean(h, 24)) : [],
      };
      if (tel.sharedCoverage?.totalChats !== nextCov.totalChats) digestChanged = true;
      tel.sharedCoverage = nextCov;
    }
    if (data.sharedHealth && typeof data.sharedHealth === "object") {
      tel.sharedHealth = data.sharedHealth;
    }
    let workEstChanged = false;
    if (data.workEstimates && typeof data.workEstimates === "object") {
      const rawWe = data.workEstimates;
      const cleanEstEntry = (e) => ({
        title: clean(e?.title || "", 90),
        stage: clean(e?.stage || "", 120),
        pct: Math.max(0, Math.min(99, Math.round(Number(e?.pct ?? 35)))),
        etaMinLow: typeof e?.etaMinLow === "number" && e.etaMinLow > 0 ? Math.round(e.etaMinLow) : null,
        etaMinHigh: typeof e?.etaMinHigh === "number" && e.etaMinHigh > 0 ? Math.round(e.etaMinHigh) : null,
        etaLowAtMs: typeof e?.etaLowAtMs === "number" && e.etaLowAtMs > 0 ? Math.round(e.etaLowAtMs) : null,
        etaHighAtMs: typeof e?.etaHighAtMs === "number" && e.etaHighAtMs > 0 ? Math.round(e.etaHighAtMs) : null,
        evaluatedAtMs: typeof e?.evaluatedAtMs === "number" && e.evaluatedAtMs > 0 ? Math.round(e.evaluatedAtMs) : Date.now(),
        health: clean(e?.health || "running", 28),
        linkedIssue: clean(e?.linkedIssue || "", 24),
        activeNow: Boolean(e?.activeNow ?? true),
      });
      const nextItems = {};
      if (rawWe.items && typeof rawWe.items === "object") {
        for (const [ik, iv] of Object.entries(rawWe.items).slice(0, 60)) {
          if (iv && typeof iv === "object") nextItems[clean(ik, 64)] = cleanEstEntry(iv);
        }
      }
      const nextSessions = Array.isArray(rawWe.sessions) ? rawWe.sessions.slice(0, 24).map((s) => ({
        key: clean(s?.key || "", 64),
        slug: clean(s?.slug || "", 48),
        targetKey: clean(s?.targetKey || "", 32),
        who: clean(s?.who || "", 40),
        machine: clean(s?.machine || "", 28),
        project: clean(s?.project || "", 40),
        isTyping: Boolean(s?.isTyping),
        updatedAt: clean(s?.updatedAt || "", 40),
        ...cleanEstEntry(s),
      })).filter((s) => s.slug) : [];
      const nextWe = {
        asOf: clean(rawWe.asOf || new Date().toISOString(), 40),
        model: clean(rawWe.model || "", 64),
        items: nextItems,
        sessions: nextSessions,
      };
      if (JSON.stringify(tel.workEstimates?.items) !== JSON.stringify(nextWe.items)
        || JSON.stringify(tel.workEstimates?.sessions) !== JSON.stringify(nextWe.sessions)) {
        workEstChanged = true;
      }
      tel.workEstimates = nextWe;
    }
    const updatedTargets = [];
    let shouldRefreshView = hasBoardData || digestChanged || workEstChanged;
    if (data.transcripts && typeof data.transcripts === "object") {
      tel.transcripts = tel.transcripts || {};
      for (const [k, v] of Object.entries(data.transcripts)) {
        const matched = CHAT_TARGETS.find((t) => t.key === k || t.cardTarget === k);
        if (matched && v && typeof v === "object") {
          const storeKey = matched.cardTarget || matched.key;
          const prev = tel.transcripts[storeKey] || tel.transcripts[k] || {};
          const nextThinking = v.thinking !== undefined ? Boolean(v.thinking) : Boolean(prev.thinking);
          const nextProgress = v.progress !== undefined
            ? clean(v.progress, 240)
            : (!nextThinking ? "" : (prev.progress || ""));
          const nextStartedAt = v.startedAt !== undefined
            ? v.startedAt
            : (!nextThinking ? null : (prev.startedAt || new Date().toISOString()));
          if (Boolean(prev.thinking) !== nextThinking || Array.isArray(v.messages)) shouldRefreshView = true;
          tel.transcripts[storeKey] = {
            status: clean(v.status || prev.status || "online", 20),
            thinking: nextThinking,
            progress: nextProgress,
            startedAt: nextStartedAt,
            model: clean(v.model !== undefined ? v.model : (prev.model || ""), 60),
            sessionTitle: clean(v.sessionTitle !== undefined ? v.sessionTitle : (prev.sessionTitle || ""), 120),
            lastActive: v.lastActive || prev.lastActive || new Date().toISOString(),
            messages: Array.isArray(v.messages) ? v.messages.slice(-60).map((msg, i) => ({
              id: clean(msg.id || `${storeKey}-${i}`, 80),
              from: msg.from === "me" || msg.from === "system" ? msg.from : "agent",
              at: msg.at || new Date().toISOString(),
              who: clean(msg.who || "", 60),
              text: clean(msg.text || "", 16000),
              ...(/^[a-f0-9]{64}$/.test(msg.nativeEcho || "") ? { nativeEcho: msg.nativeEcho } : {}),
            })) : (Array.isArray(prev.messages) ? prev.messages : []),
          };
          updatedTargets.push(matched.key);
        }
      }
    }
    tel.updatedAt = new Date().toISOString();
    store.telemetry = tel;
    saveJson("telemetry.json", tel);
    if (updatedTargets.length) {
      const pushedChannels = {};
      for (const k of updatedTargets) {
        const tgt = CHAT_TARGETS.find((t) => t.key === k);
        const tag = tgt?.cardTarget || k;
        if (tgt && !tgt.readonly && !targetCardCache.has(tag)) {
          void refreshTargetCardData(tgt, { broadcastChange: true });
        }
        pushedChannels[k] = assembleTargetChannelSync(k);
      }
      broadcast("chat", { targets: updatedTargets, channels: pushedChannels, at: tel.updatedAt });
    }
    if (shouldRefreshView) {
      patchSnapFromTelemetry(true);
      if (!snap.view || Date.now() - (snap.multicaAt || 0) > 15e3) {
        void refresh(false);
      }
    }
    pruneAlertAcks();
    const ackAlerts = [...pendingAlertAcks.keys()];
    return send(res, 200, {
      ok: true,
      updatedAt: tel.updatedAt,
      targets: updatedTargets,
      aborts: getActiveAborts(),
      ackAlerts,
      projectsRegistry: getOrderedProjects(true),
    });
  }

  // 传统一次性链接登录（保留兼容）
  if (p === "/login" && (req.method === "GET" || req.method === "POST")) {
    const t = req.method === "GET" ? url.searchParams.get("t") || ""
      : new URLSearchParams((await readBody(req, 4096)).toString()).get("t") || "";
    const h = hashTok(t);
    store.logins = loadJson("logins.json", {});
    if (!/^[A-Za-z0-9_-]{20,64}$/.test(t) || !store.logins[h] || store.logins[h] < Date.now()) {
      return send(res, 302, "", { location: "/login.html?e=expired" });
    }
    if (req.method === "GET") {
      return send(res, 200, loginConfirmPage(t), { "content-type": "text/html; charset=utf-8", "content-security-policy": CSP, "x-robots-tag": "noindex" });
    }
    delete store.logins[h]; saveJson("logins.json", store.logins);
    const id = crypto.randomBytes(18).toString("base64url");
    const ua = clean(req.headers["user-agent"], 180);
    store.sessions[id] = { created: Date.now(), last: Date.now(), ua, name: detectDeviceLabel(ua), approvedBy: "一次性链接" };
    saveJson("sessions.json", store.sessions);
    log("login ok (link)", store.sessions[id].name);
    return send(res, 303, "", { location: "/", "set-cookie": cookieFor(id) });
  }

  if (p.startsWith("/api/")) {
    if (req.method === "POST") {
      const origin = req.headers.origin;
      if (req.headers["x-butler"] !== "1" || (origin && origin !== "null" && origin !== CFG.publicUrl && !CFG.insecureCookie)) {
        return send(res, 403, { error: "forbidden" });
      }
    }

    // 公开登录接口：1. 发起跨设备批准请求
    if (req.method === "POST" && p === "/api/login-requests") {
      const body = await readJson(req, 8192);
      const r = await createLoginRequest(req, body);
      return send(res, 200, r);
    }
    // 公开登录接口：2. 等待批准 SSE 流
    if (req.method === "GET" && (m = p.match(/^\/api\/login-requests\/([A-Za-z0-9_-]+)\/stream$/))) {
      const r = loginReqs.get(m[1]);
      const sec = url.searchParams.get("s") || "";
      if (!r || !safeEq(sec, r.claimSecret)) return send(res, 404, { error: "not found" });
      pruneLoginReqs();
      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store",
        "x-accel-buffering": "no",
        connection: "keep-alive",
      });
      res.write(": connected\n\n");
      sseWrite(res, "status", { id: r.id, status: r.status, decidedBy: r.decidedBy || null, expiresAt: new Date(r.expiresAt).toISOString() });
      if (!loginStreams.has(r.id)) loginStreams.set(r.id, new Set());
      loginStreams.get(r.id).add(res);
      const hb = setInterval(() => { try { res.write(": ping\n\n"); } catch { clearInterval(hb); } }, 18000);
      req.on("close", () => {
        clearInterval(hb);
        loginStreams.get(r.id)?.delete(res);
      });
      return;
    }
    // 公开登录接口：3. 轮询降级
    if (req.method === "GET" && (m = p.match(/^\/api\/login-requests\/([A-Za-z0-9_-]+)$/))) {
      if (m[1] !== "pending") {
        const r = loginReqs.get(m[1]);
        const sec = url.searchParams.get("s") || "";
        if (!r || !safeEq(sec, r.claimSecret)) return send(res, 404, { error: "not found" });
        pruneLoginReqs();
        return send(res, 200, { id: r.id, status: r.status, decidedBy: r.decidedBy || null, expiresAt: new Date(r.expiresAt).toISOString() });
      }
    }
    // 公开登录接口：4. 领取 180 天 Cookie（仅批准后单次有效）
    if (req.method === "POST" && (m = p.match(/^\/api\/login-requests\/([A-Za-z0-9_-]+)\/claim$/))) {
      pruneLoginReqs();
      const { secret } = await readJson(req, 4096);
      const r = loginReqs.get(m[1]);
      if (!r || !safeEq(secret, r.claimSecret)) return send(res, 403, { error: "无效请求" });
      if (r.status !== "approved") return send(res, 409, { error: r.status === "claimed" ? "已领取" : "尚未批准" });
      r.status = "claimed";
      const sid = crypto.randomBytes(18).toString("base64url");
      store.sessions[sid] = { created: Date.now(), last: Date.now(), ua: r.ua, name: r.deviceLabel, approvedBy: r.decidedBy || "Telegram" };
      saveJson("sessions.json", store.sessions);
      log("login ok (push-approve)", r.deviceLabel, "by", r.decidedBy);
      broadcast("devices", { at: Date.now() });
      return send(res, 200, { ok: true, device: r.deviceLabel }, { "set-cookie": cookieFor(sid) });
    }
    // 传统备用发链接
    if (req.method === "POST" && p === "/api/login-link") {
      await issueLoginLink(req.headers["user-agent"] ? `请求来自：${detectDeviceLabel(req.headers["user-agent"])}` : "");
      return send(res, 200, { ok: true });
    }

    // ---- 以下接口需要已登录会话 ----
    const s = sessionOf(req);
    if (!s) return send(res, 401, { error: "login" });
    lastActive = Date.now();
    store.notify.lastOwnerSeen = Date.now();

    // 实时 SSE 事件流
    if (req.method === "GET" && p === "/api/events") {
      res.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store",
        "x-accel-buffering": "no",
        connection: "keep-alive",
      });
      res.write(": connected\n\n");
      const client = { res, sessionId: s.id };
      sseClients.add(client);
      sseWrite(res, "hello", { at: Date.now(), pendingLogins: getPendingLoginList(), read: store.read });
      req.on("close", () => sseClients.delete(client));
      return;
    }

    if (req.method === "GET" && p === "/api/view") {
      if (!snap.view) await refresh();
      else if (Date.now() - (snap.multicaAt || snap.at) > 15e3) void refresh(false);
      if (!snap.view) return send(res, 503, { error: snap.error || "数据还没准备好" });
      // 始终带入最新 pendingLogins 与 read（零延迟 Stale-While-Revalidate + Gzip）
      const freshView = { ...snap.view, read: store.read, pendingLogins: getPendingLoginList() };
      const bodyStr = JSON.stringify(freshView);
      const etag = crypto.createHash("sha1").update(bodyStr.replace(/"at":"[^"]+",/, "")).digest("hex").slice(0, 16);
      if (req.headers["if-none-match"] === etag) { res.writeHead(304, { etag }); return res.end(); }
      return send(res, 200, Buffer.from(bodyStr, "utf8"), { "content-type": "application/json; charset=utf-8", etag, "cache-control": "no-cache" });
    }

    // 全通道一键热池打包（前端启动一次拉满 6 路会话并缓存，主控秒切零网络等待）
    if (req.method === "GET" && p === "/api/channels") {
      const fresh = url.searchParams.get("fresh") === "1";
      const bundle = await loadAllChannelsBundle({ fresh });
      const bodyStr = JSON.stringify(bundle);
      const etag = crypto.createHash("sha1").update(bodyStr.replace(/"at":"[^"]+",/, "")).digest("hex").slice(0, 16);
      if (!fresh && req.headers["if-none-match"] === etag) { res.writeHead(304, { etag }); return res.end(); }
      return send(res, 200, Buffer.from(bodyStr, "utf8"), { "content-type": "application/json; charset=utf-8", etag, "cache-control": "no-cache" });
    }

    // 跨主控时间线（~/shared-chats/RECENT_TIMELINE.md）与全局智能摘要（~/shared-chats/DIGEST.md）
    if (req.method === "GET" && p === "/api/shared-timeline") {
      return send(res, 200, { items: Array.isArray(store.telemetry?.sharedTimeline) ? store.telemetry.sharedTimeline : [], updatedAt: store.telemetry?.updatedAt || null });
    }
    if (req.method === "GET" && p === "/api/shared-digest") {
      const dg = store.telemetry?.sharedDigest || null;
      const cov = store.telemetry?.sharedCoverage || null;
      const hl = store.telemetry?.sharedHealth || null;
      return send(res, 200, { digest: dg, coverage: cov, health: hl, updatedAt: store.telemetry?.updatedAt || null });
    }

    // 跨设备 Token 用量与任务统计数据包（含时间序列、实时配额、项目列表与已完成任务）
    if (req.method === "GET" && p === "/api/token-analytics") {
      const t = store.telemetry?.tokens || null;
      const doneItems = snap.view?.done || [];
      const doneByAgent = {};
      for (const item of doneItems) {
        const nm = item?.who?.name || "";
        if (nm) doneByAgent[nm] = (doneByAgent[nm] || 0) + 1;
      }
      return send(res, 200, {
        summary: buildTokenReport(null),
        analytics: t?.analytics || null,
        quota: snap.view?.health?.quota || null,
        projects: getOrderedProjects(true),
        multicaRoi: {
          recentDoneTotal: doneItems.length,
          doneByAgent,
          doingCount: (snap.view?.doing || []).length,
        },
      });
    }

    // 动态项目注册表管理（新增项目、重命名如 行情监控、一键置顶 StudyApp、归档/恢复）
    if (req.method === "GET" && p === "/api/projects") {
      return send(res, 200, { projects: getOrderedProjects(true) });
    }
    if (req.method === "POST" && p === "/api/projects") {
      const body = await readJson(req, 16384);
      const action = String(body?.action || "upsert");
      let list = getOrderedProjects(true);
      if (action === "upsert") {
        const rawName = clean(body?.name || "", 40);
        if (!rawName) return send(res, 400, { error: "项目名称不能为空" });
        const rawId = clean(body?.id || "", 36).toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "")
          || `proj-${Date.now().toString(36)}`;
        const desc = clean(body?.desc || "", 120);
        const color = /^#[0-9a-fA-F]{6}$/.test(String(body?.color || "")) ? body.color : "#3D7DB8";
        const kws = Array.isArray(body?.keywords)
          ? body.keywords.slice(0, 10).map((x) => clean(x, 32).toLowerCase()).filter(Boolean)
          : String(body?.keywords || "").split(/[,，\s]+/).map((x) => clean(x, 32).toLowerCase()).filter(Boolean).slice(0, 10);
        const existingIdx = list.findIndex((x) => x.id === rawId);
        if (existingIdx >= 0) {
          list[existingIdx] = {
            ...list[existingIdx],
            name: rawName,
            desc: desc || list[existingIdx].desc || "",
            color: body?.color ? color : (list[existingIdx].color || color),
            pinned: body?.pinned !== undefined ? Boolean(body.pinned) : Boolean(list[existingIdx].pinned),
            archived: body?.archived !== undefined ? Boolean(body.archived) : Boolean(list[existingIdx].archived),
            keywords: kws.length ? kws : (list[existingIdx].keywords || [rawName.toLowerCase()]),
          };
        } else {
          list.push({
            id: rawId,
            name: rawName,
            desc,
            color,
            pinned: body?.pinned !== undefined ? Boolean(body.pinned) : true,
            archived: false,
            order: list.length + 1,
            keywords: kws.length ? kws : [rawName.toLowerCase(), rawId],
          });
        }
      } else if (action === "pin_top") {
        const pid = clean(body?.id || "", 36);
        const idx = list.findIndex((x) => x.id === pid);
        if (idx < 0) return send(res, 404, { error: "项目不存在" });
        list[idx] = { ...list[idx], pinned: true, archived: false, order: 0 };
        list = list.sort((a, b) => (a.id === pid ? -1 : b.id === pid ? 1 : (a.order ?? 99) - (b.order ?? 99)))
          .map((x, i) => ({ ...x, order: i + 1 }));
      } else if (action === "toggle_pin") {
        const pid = clean(body?.id || "", 36);
        const idx = list.findIndex((x) => x.id === pid);
        if (idx < 0) return send(res, 404, { error: "项目不存在" });
        list[idx] = { ...list[idx], pinned: !list[idx].pinned };
      } else if (action === "toggle_archive") {
        const pid = clean(body?.id || "", 36);
        const idx = list.findIndex((x) => x.id === pid);
        if (idx < 0) return send(res, 404, { error: "项目不存在" });
        list[idx] = { ...list[idx], archived: !list[idx].archived, pinned: list[idx].archived ? list[idx].pinned : false };
      } else {
        return send(res, 400, { error: "未知操作" });
      }
      store.projects = list;
      saveJson("projects.json", store.projects);
      patchSnapFromTelemetry(true);
      return send(res, 200, { ok: true, projects: getOrderedProjects(true) });
    }

    // 老板在面板标记跨主控预警「知道了」（0ms 全端消除，并通过 butler-sync 回传给 Mac Studio 的 shared-chats-digest --ack）
    if (req.method === "POST" && p === "/api/shared-digest/alerts/ack") {
      const body = await readJson(req, 4096);
      const id = clean(body?.id || "", 16).toUpperCase();
      const title = clean(body?.title || "", 80);
      if (!id && !title) return send(res, 400, { error: "缺少预警标识" });
      const now = Date.now();
      if (id) pendingAlertAcks.set(id, now);
      if (title) ackedAlertTitles.set(title, now);
      if (store.telemetry?.sharedDigest?.alerts) {
        store.telemetry.sharedDigest.alerts = store.telemetry.sharedDigest.alerts.filter((a) => !isAlertAcked(a));
        saveJson("telemetry.json", store.telemetry);
      }
      patchSnapFromTelemetry(true);
      return send(res, 200, { ok: true, id, title });
    }

    // 「查看最近进展」一键速报
    if (req.method === "GET" && p === "/api/progress-brief") {
      if (!snap.view) await refresh();
      return send(res, 200, buildProgressBrief(snap.view));
    }

    // ---------- 项目进度汇总接口（项目文档 + 决策记录 + GitHub PR/CI + Multica 任务 + 归档文件） ----------
    if (req.method === "GET" && p === "/api/warroom") {
      if (!snap.view) await refresh();
      return send(res, 200, {
        projects: getOrderedProjects(false),
        allProjects: getOrderedProjects(true),
        warroom: store.telemetry?.warroom || null,
        doing: snap.view?.doing || [],
        campaigns: snap.view?.campaigns || [],
        done: (snap.view?.done || []).slice(0, 24),
        targets: snap.view?.targets || [],
        vaultItems: (Array.isArray(store.vault) ? store.vault : []).slice(0, 60),
      });
    }

    // Separate, session-protected, user-initiated one-time display. The
    // GET page contains no secret; POST consumes the in-memory handoff.
    if (["GET", "POST"].includes(req.method) &&
        (m = p.match(/^\/api\/guest-handoff\/(androidguest[0-9]{8,14})$/))) {
      const name = m[1], h = guestHandoffs.get(name);
      const safeHeaders = { "cache-control": "no-store", "referrer-policy": "no-referrer",
        "x-robots-tag": "noindex", "x-content-type-options": "nosniff" };
      if (!h || h.claimed || h.expires <= Date.now()) return send(res, 410, { error: "凭据已领取或过期" }, safeHeaders);
      if (req.method === "POST") {
        const password = h.password;
        h.password = ""; h.claimed = true;
        return send(res, 200, { username: name, password }, safeHeaders);
      }
      const nonce = crypto.randomBytes(18).toString("base64url");
      const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>临时账号 · 私密领取</title><style>body{font:18px system-ui,sans-serif;max-width:600px;margin:48px auto;padding:0 20px;color:#202020}button,textarea{font:inherit}button{padding:12px 18px}textarea{width:100%;min-height:110px;box-sizing:border-box}small{color:#555}</style>
<h2>临时账号 · 私密领取</h2><p>凭据只显示一次，15 分钟内有效。请复制后直接转发给朋友，不要截图或发回对话。</p>
<button id="reveal">查看临时用户名和密码</button><p id="msg" role="status"></p><textarea id="out" readonly hidden></textarea><p><button id="copy" hidden>复制凭据</button></p>
<script nonce="${nonce}">const b=document.getElementById('reveal'),m=document.getElementById('msg'),o=document.getElementById('out'),c=document.getElementById('copy');
b.onclick=async()=>{b.disabled=true;try{const r=await fetch(location.pathname,{method:'POST',headers:{'x-butler':'1'},cache:'no-store'});const j=await r.json();if(!r.ok)throw new Error(j.error||'领取失败');o.value='用户名：'+j.username+String.fromCharCode(10)+'密码：'+j.password;o.hidden=false;c.hidden=false;m.textContent='已领取，请复制保存。';}catch(e){m.textContent=e.message;}};
c.onclick=async()=>{try{await navigator.clipboard.writeText(o.value);m.textContent='已复制。';}catch{o.focus();o.select();m.textContent='请手动复制。';}};</script></html>`;
      return send(res, 200, html, { ...safeHeaders, "content-type": "text/html; charset=utf-8",
        "content-security-policy": `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'` });
    }

    // Stable legacy links remain available, but new links open the chooser.
    if (["GET", "HEAD"].includes(req.method) && p.startsWith("/api/release-downloads/")) {
      const name = p.slice("/api/release-downloads/".length);
      if (!releaseNameRe.test(name)) return send(res, 404, { error: "安装包不存在" });
      return streamDeliveryFile(req, res, name, name, (name.endsWith(".msi") ? 256 : 128) * 1024 * 1024, name.endsWith(".msi") ? "application/octet-stream" : "application/vnd.android.package-archive");
    }

    if (req.method === "GET" && p.startsWith("/api/files/choose/")) {
      const name = p.slice("/api/files/choose/".length);
      if (!releaseNameRe.test(name)) return send(res, 404, { error: "安装包不存在" });
      const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>文件分发 · Butler</title><link rel="stylesheet" href="/file-delivery.css?v=2"><body class="delivery-page" data-release="${name}"><h1>Butler · 文件分发</h1><p>优先直接传至你的设备；需要发给外部朋友时再使用浏览器下载。</p><script src="/file-delivery.js?v=2" defer></script></body></html>`;
      return send(res, 200, html, { "content-type": "text/html; charset=utf-8", "content-security-policy": CSP, "cache-control": "no-store", "x-robots-tag": "noindex" });
    }
    if (req.method === "POST" && p === "/api/files/deliver") {
      pruneDeliveries();
      const b = await readJson(req, 8192);
      const target = String(b?.target || ""), folder = String(b?.folder || "desktop");
      const release = String(b?.release || ""), rawPath = String(b?.path || "").trim();
      if ((!deliveryHosts.has(target) && target !== "browser") || !["desktop", "downloads"].includes(folder) || Boolean(release) === Boolean(rawPath)) return send(res, 400, { error: "请选择明确的文件与目标设备" });
      if (release && !releaseNameRe.test(release)) return send(res, 400, { error: "未知发布包" });
      const normalized = rawPath ? normalizedFileRef(rawPath) : "";
      const knownVault = normalized && (Array.isArray(store.vault) ? store.vault : []).find(x => x.sourcePath && normalizedFileRef(x.sourcePath) === normalized && x.storedFile && fs.existsSync(path.join(VAULT_DIR, path.basename(x.storedFile))));
      if (rawPath && (!normalized || (!knownVault && !isReferencedFile(normalized)))) return send(res, 403, { error: "仅支持对话或产物柜中明确引用的项目产物" });
      if (target === "browser" && release) {
        try { const f = fs.lstatSync(path.join(deliveryDir(), release)); if (f.isFile() && f.size > 0) return send(res, 200, { status: "done", route: "vps", name: release, bytes: f.size, download: `/api/release-downloads/${release}` }); } catch {}
      }
      if (target === "browser" && rawPath) {
        const exact = knownVault;
        if (exact) return send(res, 200, { status: "done", route: "vps", name: exact.name, download: `/api/vault/file/${encodeURIComponent(exact.id)}?dl=1` });
      }
      const same = [...deliveryJobs.values()].find(j => j.sessionId === s.id && ["queued", "running"].includes(j.status) && j.target === target && j.folder === folder && j.release === release && j.path === rawPath);
      if (same) return send(res, 200, deliveryView(same));
      if ([...deliveryJobs.values()].filter(j => ["queued", "running"].includes(j.status)).length >= 12) return send(res, 429, { error: "文件队列已满，请稍后重试" });
      const id = `fl_${Date.now().toString(36)}_${crypto.randomBytes(8).toString("hex")}`;
      const j = { id, sessionId: s.id, target, folder, release, path: rawPath, status: "queued", createdAt: Date.now() };
      deliveryJobs.set(id, j);
      return send(res, 202, deliveryView(j));
    }
    if (req.method === "GET" && (m = p.match(/^\/api\/files\/delivery\/(fl_[a-z0-9]+_[a-f0-9]+)$/))) {
      pruneDeliveries(); const j = deliveryJobs.get(m[1]);
      if (!j || j.sessionId !== s.id) return send(res, 404, { error: "任务不存在或已过期" });
      return send(res, 200, deliveryView(j), { "cache-control": "no-store" });
    }
    if (["GET", "HEAD"].includes(req.method) && (m = p.match(/^\/api\/files\/delivery-download\/(fl_[a-z0-9]+_[a-f0-9]+)$/))) {
      pruneDeliveries(); const j = deliveryJobs.get(m[1]);
      if (!j || j.sessionId !== s.id || j.status !== "done" || j.target !== "browser" || j.release) return send(res, 404, { error: "下载已过期" });
      return streamDeliveryFile(req, res, `artifact-${j.id}.bin`, j.name, 256 * 1024 * 1024, "application/octet-stream");
    }

    // ---------- 跨机产物柜（Artifact Vault：支持 ★ 里程碑永久保留 + 定期定量自动清理 + 在线原生预览/下载） ----------
    if (req.method === "GET" && p === "/api/vault") {
      return send(res, 200, {
        items: Array.isArray(store.vault) ? store.vault : [],
        policy: store.vaultPolicy || { maxAgeDays: 30, maxSizeMb: 500, autoPurge: true },
        stats: getVaultStats(),
        projects: getOrderedProjects(false),
      });
    }
    if (["GET", "HEAD"].includes(req.method) && (m = p.match(/^\/api\/vault\/file\/([A-Za-z0-9_-]+)$/))) {
      const it = (Array.isArray(store.vault) ? store.vault : []).find((x) => x.id === m[1]);
      if (!it || !it.storedFile) return send(res, 404, { error: "文件不存在或已按策略清理" });
      const fp = path.join(VAULT_DIR, path.basename(it.storedFile));
      if (!fs.existsSync(fp)) return send(res, 404, { error: "物理文件已不存在" });
      const dl = url.searchParams.get("dl") === "1";
      if (dl) return streamDeliveryFile(req, res, path.basename(it.storedFile), it.name || "file", 18 * 1024 * 1024, "application/octet-stream", VAULT_DIR);
      if (req.method === "HEAD") return send(res, 405, "预览不支持 HEAD");
      const buf = fs.readFileSync(fp);
      const previewHtml = url.searchParams.get("preview") === "1";
      const isHtml = /\.html?$/i.test(it.name || "");
      const ct = isHtml
        ? (dl ? "text/html; charset=utf-8" : previewHtml ? "text/html; charset=utf-8" : "text/plain; charset=utf-8")
        : (it.mime || guessVaultMime(it.name));
      const disp = `${dl ? "attachment" : "inline"}; filename*=UTF-8''${encodeURIComponent(it.name || "file")}`;
      const extraHeaders = (isHtml && previewHtml && !dl)
        ? {
            "content-security-policy": "sandbox allow-scripts; default-src 'none'; img-src data: https:; style-src 'unsafe-inline' https:; script-src 'unsafe-inline'; font-src data: https:; frame-ancestors 'self'",
          }
        : {};
      res.writeHead(200, {
        "content-type": ct,
        "content-length": buf.length,
        "content-disposition": disp,
        "cache-control": "private, max-age=3600",
        "x-content-type-options": "nosniff",
        ...extraHeaders,
      });
      return res.end(buf);
    }
    if (req.method === "POST" && p === "/api/vault") {
      const body = await readJson(req, 16384);
      const act = String(body?.action || "");
      store.vault = Array.isArray(store.vault) ? store.vault : [];
      if (act === "toggle_pin") {
        const it = store.vault.find((x) => x.id === body?.id);
        if (!it) return send(res, 404, { error: "产物不存在" });
        it.pinned = !it.pinned;
        saveJson("vault_index.json", store.vault);
      } else if (act === "set_project") {
        const it = store.vault.find((x) => x.id === body?.id);
        if (!it) return send(res, 404, { error: "产物不存在" });
        it.project = clean(body?.project || "other", 36);
        saveJson("vault_index.json", store.vault);
      } else if (act === "delete") {
        const idx = store.vault.findIndex((x) => x.id === body?.id);
        if (idx < 0) return send(res, 404, { error: "产物不存在" });
        const [removed] = store.vault.splice(idx, 1);
        if (removed?.storedFile) {
          try { fs.unlinkSync(path.join(VAULT_DIR, path.basename(removed.storedFile))); } catch {}
        }
        saveJson("vault_index.json", store.vault);
      } else if (act === "update_policy") {
        const maxAgeDays = Math.max(1, Math.min(365, Number(body?.maxAgeDays || 30)));
        const maxSizeMb = Math.max(20, Math.min(10240, Number(body?.maxSizeMb || 500)));
        const autoPurge = body?.autoPurge !== undefined ? Boolean(body.autoPurge) : true;
        store.vaultPolicy = { maxAgeDays, maxSizeMb, autoPurge };
        saveJson("vault_policy.json", store.vaultPolicy);
        const resJan = runVaultJanitor(false);
        return send(res, 200, { ok: true, policy: store.vaultPolicy, janitor: resJan, items: store.vault, stats: getVaultStats() });
      } else if (act === "purge_now") {
        const resJan = runVaultJanitor(true);
        return send(res, 200, { ok: true, janitor: resJan, items: store.vault, stats: getVaultStats() });
      } else {
        return send(res, 400, { error: "未知产物柜操作" });
      }
      return send(res, 200, { ok: true, items: store.vault, policy: store.vaultPolicy, stats: getVaultStats() });
    }

    // ---------- 对话流内点击文件即时解析预览 / 下载（像 Claude / Antigravity / Codex 桌面端一样点开即看） ----------
    if (req.method === "POST" && p === "/api/files/resolve") {
      const body = await readJson(req, 8192);
      const rawPath = String(body?.path || "").trim().slice(0, 600);
      if (!rawPath) return send(res, 400, { error: "缺少文件路径" });
      const cleanNoLine = normalizedFileRef(rawPath);
      if (!cleanNoLine) return send(res, 400, { error: "仅支持对话中的本地文件链接" });

      const vaultList = Array.isArray(store.vault) ? store.vault : [];
      const exactHit = vaultList.find((x) => x.sourcePath && normalizedFileRef(x.sourcePath) === cleanNoLine);
      if (exactHit && exactHit.storedFile && fs.existsSync(path.join(VAULT_DIR, path.basename(exactHit.storedFile)))) {
        return send(res, 200, { ok: true, item: exactHit });
      }

      if (!isReferencedFile(cleanNoLine)) return send(res, 403, { error: "请从对话中明确引用的文件链接打开" });
      const reqId = `fl_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
      const resolved = await new Promise((resolve) => {
        const timer = setTimeout(() => {
          fileResolveQueue.delete(reqId);
          resolve({ ok: false, error: "文件中转未及时完成，请稍后重试" });
        }, 22000);
        fileResolveQueue.set(reqId, {
          dispatched: false,
          req: { id: reqId, path: rawPath },
          resolve,
          timer,
        });
        setRelaySignal(wakeMap, "__ops__", Date.now());
      });
      if (!resolved.ok) return send(res, 404, { error: resolved.error || "无法读取该文件" });
      return send(res, 200, { ok: true, item: resolved.item });
    }

    // ---------- 绑定至单条 AI 回复的多模型并发与异厂复议台 ----------
    if (req.method === "GET" && p === "/api/arena") {
      const targetFilter = url.searchParams.get("target") || "";
      const allRuns = [...arenaRuns.values()];
      const filtered = targetFilter ? allRuns.filter((r) => r.targetKey === targetFilter) : allRuns;
      return send(res, 200, {
        catalog: ARENA_CATALOG,
        runs: filtered.slice(-24).reverse(),
        quota: snap.view?.health?.quota || null,
      });
    }
    if (req.method === "POST" && p === "/api/arena/recommend") {
      const body = await readJson(req, 16384);
      const prompt = clean(body?.prompt || "", 2000);
      const quota = snap.view?.health?.quota || null;
      const quotaSummary = (quota?.rows || []).map((r) => `${r.name}:${Math.round(r.used_pct ?? 0)}%`).join(", ");
      const fallback = smartHeuristicRecommend(prompt, quota);

      const recId = `rec_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
      const result = await new Promise((resolve) => {
        const timer = setTimeout(() => {
          recommendQueue.delete(recId);
          resolve(fallback);
        }, 5200);
        recommendQueue.set(recId, {
          dispatched: false,
          req: { id: recId, prompt, quotaSummary },
          resolve,
          timer,
        });
        setRelaySignal(wakeMap, "__arena__", Date.now());
      });
      return send(res, 200, result);
    }
    if (req.method === "POST" && p === "/api/arena/run") {
      const body = await readJson(req, 65536);
      const prompt = clean(body?.prompt || "", 6000);
      const anchorText = String(body?.anchorText || "").slice(0, 8000);
      const anchorMsgId = clean(body?.anchorMsgId || "", 100);
      const anchorWho = clean(body?.anchorWho || "", 60);
      const targetKey = clean(body?.targetKey || "", 40);
      const contextTurns = Array.isArray(body?.contextTurns)
        ? body.contextTurns.slice(-8).map((t) => ({
            from: t?.from === "me" ? "me" : "agent",
            who: clean(t?.who || "", 40),
            text: String(t?.text || "").slice(0, 1600),
          }))
        : [];
      const validIds = new Set(ARENA_CATALOG.map((c) => c.id));
      const models = (Array.isArray(body?.models) ? body.models : []).filter((x) => validIds.has(x)).slice(0, 8);
      if (!prompt && !anchorText) return send(res, 400, { error: "请先选一条回复或输入要对比的问题" });
      if (models.length < 1) return send(res, 400, { error: "请至少选择 1 个模型（建议选 3～6 个）" });
      const rawMode = String(body?.mode || "diverge");
      const mode = (rawMode === "redteam" || rawMode === "council") && models.length >= 2
        ? rawMode
        : rawMode === "parallel"
        ? "parallel"
        : "diverge";
      const variants = mode === "diverge"
        ? Math.max(1, Math.min(3, Number(body?.variants || 3)))
        : 1;
      const includeCapsule = body?.includeCapsule !== false;
      const synthesize = body?.synthesize !== false && models.length >= 2;
      const dirDef = DIRECTOR_BY_TARGET[targetKey] || DIRECTOR_BY_TARGET.butler;
      const directorModelId = validIds.has(body?.directorModel) ? body.directorModel : dirDef.modelId;
      const directorLabel = body?.directorModel && validIds.has(body.directorModel)
        ? `${ARENA_CATALOG.find((c) => c.id === body.directorModel)?.label || body.directorModel} 主控`
        : dirDef.label;

      const runId = `ar_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
      const results = {};
      for (const mId of models) {
        const meta = ARENA_CATALOG.find((c) => c.id === mId);
        results[mId] = {
          modelId: mId,
          label: meta?.label || mId,
          vendor: meta?.vendor || "other",
          status: "queued",
          statusText: "已派发至 Mac Studio…",
          draftText: "",
          finalText: "",
          elapsedMs: null,
          error: null,
          canContinue: false,
        };
      }
      const run = {
        id: runId,
        targetKey,
        anchorMsgId,
        anchorWho,
        anchorText,
        contextTurns,
        prompt,
        exactPrompt: "",
        mode,
        variants,
        synthesize,
        director: {
          enabled: synthesize,
          modelId: directorModelId,
          label: directorLabel,
          status: synthesize ? "waiting" : "disabled",
          statusText: synthesize ? `等待 ${models.length} 家交卷后由 ${directorLabel} 收敛矩阵…` : "",
          draftText: "",
          finalText: "",
          elapsedMs: null,
          error: null,
        },
        includeCapsule,
        models,
        results,
        dispatched: false,
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        finishedAt: null,
      };
      arenaRuns.set(runId, run);
      while (arenaRuns.size > 30) arenaRuns.delete(arenaRuns.keys().next().value);
      persistArenaRuns();
      setRelaySignal(wakeMap, "__arena__", Date.now());
      broadcast("arena", { run });
      return send(res, 200, { ok: true, run });
    }
    if (req.method === "POST" && p === "/api/arena/continue") {
      const body = await readJson(req, 16384);
      const runId = clean(body?.runId || "", 60);
      const action = body?.action === "resynthesize" ? "resynthesize" : "continue";
      const modelId = clean(body?.modelId || "", 48);
      const run = arenaRuns.get(runId);
      if (!run) return send(res, 404, { error: "未找到这条对比记录" });
      if (action === "continue") {
        const slot = run.results?.[modelId];
        if (!slot) return send(res, 404, { error: "未找到该参赛模型" });
        const curPasses = Number(slot.passCount || 0);
        const hasExisting = Boolean(String(slot.finalText || slot.draftText || "").trim());
        if (hasExisting && curPasses >= 3) {
          slot.canContinue = false;
          return send(res, 400, { error: "已达 3 轮物理封顶熔断（防烧干高档位订阅额度），请直接让主控收敛或另开新题" });
        }
        slot.status = "running";
        slot.statusText = "保持原 High 档位无缝断点续写中…";
        slot.canContinue = false;
      } else {
        const dirDef = DIRECTOR_BY_TARGET[run.targetKey] || DIRECTOR_BY_TARGET.butler;
        run.director = {
          ...(run.director || {}),
          enabled: true,
          modelId: run.director?.modelId || dirDef.modelId,
          label: run.director?.label || dirDef.label,
          status: "running",
          statusText: `正在由 ${run.director?.label || dirDef.label} 重新汇总…`,
          draftText: "",
          error: null,
        };
      }
      const jobId = `ac_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
      arenaContinueQueue.set(jobId, {
        dispatched: false,
        req: {
          id: jobId,
          action,
          modelId,
          reSynthesize: body?.reSynthesize !== false,
          run,
        },
      });
      run.updatedAt = new Date().toISOString();
      persistArenaRuns();
      setRelaySignal(wakeMap, "__arena__", Date.now());
      broadcast("arena", { run });
      return send(res, 200, { ok: true, run });
    }

    // ---------- 远端手动维护动作接口 ----------
    if (req.method === "GET" && p === "/api/ops") {
      return send(res, 200, { jobs: [...opsJobs.values()].slice(-8).reverse() });
    }
    if (req.method === "POST" && p === "/api/ops/run") {
      const body = await readJson(req, 4096);
      const allowed = new Set(["refresh_digest", "sync_tokens", "check_logins", "cutover_claude_studio", "restart_relays"]);
      const action = String(body?.action || "");
      if (!allowed.has(action)) return send(res, 400, { error: "不支持的运维动作" });
      const opsId = `op_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
      const job = {
        id: opsId,
        action,
        status: "queued",
        output: "已下发至 Mac Studio，等待执行返回…",
        dispatched: false,
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        finishedAt: null,
      };
      opsJobs.set(opsId, job);
      while (opsJobs.size > 16) opsJobs.delete(opsJobs.keys().next().value);
      setRelaySignal(wakeMap, "__ops__", Date.now());
      broadcast("ops", { job });
      return send(res, 200, { ok: true, job });
    }

    // 已登录设备直接批准/拒绝另一台设备的登录请求
    if (req.method === "GET" && p === "/api/login-requests/pending") {
      pruneLoginReqs();
      return send(res, 200, { items: getPendingLoginList() });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/login-requests\/([A-Za-z0-9_-]+)\/decide$/))) {
      const { action } = await readJson(req, 4096);
      if (action !== "approve" && action !== "reject") return send(res, 400, { error: "无效动作" });
      const by = s.name || detectDeviceLabel(s.ua);
      const r = await decideLoginRequest(m[1], action, `已登录设备 (${by})`);
      return send(res, r.ok ? 200 : 409, r);
    }

    // 跨设备统一未读同步
    if (req.method === "POST" && p === "/api/read") {
      const { key, lastId } = await readJson(req, 4096);
      const k = clean(key, 80), v = clean(lastId, 120);
      if (!k || !v) return send(res, 400, { error: "参数不完整" });
      if (store.read[k] !== v) {
        store.read[k] = v;
        saveJson("read.json", store.read);
        broadcast("read", store.read);
      }
      return send(res, 200, { ok: true, read: store.read });
    }

    // 已登录设备管理
    if (req.method === "GET" && p === "/api/devices") {
      const list = Object.entries(store.sessions).map(([sid, info]) => ({
        key: sessionPubKey(sid),
        name: info.name || detectDeviceLabel(info.ua),
        ua: info.ua || "",
        created: info.created,
        last: info.last,
        approvedBy: info.approvedBy || "",
        current: sid === s.id,
      })).sort((a, b) => (b.current ? 1 : 0) - (a.current ? 1 : 0) || b.last - a.last);
      return send(res, 200, { devices: list });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/devices\/([a-f0-9]{12})\/rename$/))) {
      const { name } = await readJson(req, 4096);
      const nm = clean(name, 40);
      if (!nm) return send(res, 400, { error: "名字不能为空" });
      const entry = Object.entries(store.sessions).find(([sid]) => sessionPubKey(sid) === m[1]);
      if (!entry) return send(res, 404, { error: "设备不存在" });
      entry[1].name = nm;
      saveJson("sessions.json", store.sessions);
      broadcast("devices", { at: Date.now() });
      return send(res, 200, { ok: true });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/devices\/([a-f0-9]{12})\/revoke$/))) {
      const entry = Object.entries(store.sessions).find(([sid]) => sessionPubKey(sid) === m[1]);
      if (!entry) return send(res, 404, { error: "设备不存在" });
      const [sid] = entry;
      delete store.sessions[sid];
      saveJson("sessions.json", store.sessions);
      for (const c of sseClients) if (c.sessionId === sid) { try { c.res.end(); } catch {} sseClients.delete(c); }
      broadcast("devices", { at: Date.now() });
      const headers = sid === s.id ? { "set-cookie": `${COOKIE}=; Path=/; Max-Age=0` } : {};
      return send(res, 200, { ok: true, self: sid === s.id }, headers);
    }

    if (req.method === "POST" && p === "/api/logout") {
      delete store.sessions[s.id]; saveJson("sessions.json", store.sessions);
      return send(res, 200, { ok: true }, { "set-cookie": `${COOKIE}=; Path=/; Max-Age=0` });
    }

    // 回答「要你决定」
    if (req.method === "POST" && (m = p.match(/^\/api\/asks\/([\w-]+)$/))) {
      const { choice, text } = await readJson(req);
      const c = clean(choice, 200), t = clean(text, 4000);
      if (!c && !t) return send(res, 400, { error: "请选一个选项或写几句话" });
      const issue = await mc("GET", `/api/issues/${m[1]}`);
      if (!issue.metadata?.ask && !issue.metadata?.bossask) return send(res, 409, { error: "这件事已经不需要你决定了" });
      if (issue.metadata?.ask_answer) return send(res, 409, { error: "这件事你已经回答过了" });
      const body = `**负责人的决定：**${c || "（见下方说明）"}${t ? `\n\n${t}` : ""}\n\n（来自 Butler 面板）`;
      const comment = await mc("POST", `/api/issues/${issue.id}/comments`, { content: body });
      await mc("PUT", `/api/issues/${issue.id}/metadata/ask_answer`, { value: JSON.stringify({ choice: c, text: t, at: new Date().toISOString(), comment_id: comment.id }) });
      snap.at = 0;
      refresh(true);
      return send(res, 200, { ok: true });
    }

    // 多对象直连通道（五大 Mac Studio 24/7 主通道 + 停止当前执行）
    if (req.method === "GET" && (m = p.match(/^\/api\/targets\/([a-z0-9-]+)$/))) {
      const fresh = url.searchParams.get("fresh") === "1";
      const ch = await loadTargetChannel(m[1], { fresh });
      return send(res, 200, ch);
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/targets\/([a-z0-9-]+)\/abort$/))) {
      const target = CHAT_TARGETS.find((t) => t.key === m[1] || t.cardTarget === m[1]);
      if (!target) return send(res, 404, { error: "目标不存在" });
      if (target.readonly || target.mode === "claude_remote") return send(res, 409, { error: "请在原生 Claude Remote 中停止，本通道不模拟中止" });
      const tag = target.cardTarget || target.key;
      const nowMs = Date.now();
      setRelaySignal(abortMap, tag, nowMs);
      const nowIso = new Date().toISOString();
      const prevLs = liveStreams.get(target.key);
      if (prevLs && prevLs.active) {
        prevLs.statusText = "已请求停止，正在安全中止…";
        prevLs.updatedAt = nowIso;
        broadcast("stream", { target: target.key, stream: prevLs, at: nowIso });
      }
      store.telemetry = store.telemetry || { fleet: null, tokens: null, github: null, transcripts: {}, sessionCards: {}, updatedAt: null };
      store.telemetry.transcripts = store.telemetry.transcripts || {};
      const prev = store.telemetry.transcripts[tag] || {};
      store.telemetry.transcripts[tag] = {
        ...prev,
        status: prev.status || "online",
        thinking: Boolean(prev.thinking),
        progress: "已请求停止，正在安全中止…",
        lastActive: nowIso,
      };
      broadcast("chat", { targets: [target.key], at: nowIso });
      return send(res, 200, { ok: true, target: target.key, abortedAt: nowMs });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/targets\/([a-z0-9-]+)\/steer$/))) {
      const target = CHAT_TARGETS.find((t) => t.key === m[1] || t.cardTarget === m[1]);
      if (!target) return send(res, 404, { error: "目标不存在" });
      if (target.readonly || target.mode === "claude_remote") return send(res, 409, { error: "原生 Claude Remote 接收后续消息，本通道不模拟实时引导" });
      const tag = target.cardTarget || target.key;
      const nowMs = Date.now();
      const nowIso = new Date().toISOString();
      clearRelaySignal(abortMap, tag);
      setRelaySignal(steerMap, tag, nowMs);
      setRelaySignal(wakeMap, tag, nowMs);
      const prevLs = liveStreams.get(target.key);
      if (prevLs && prevLs.active) {
        prevLs.statusText = "⚡ 已将排队指令升级为实时引导，正在立即转向…";
        prevLs.queuedCount = 0;
        prevLs.updatedAt = nowIso;
        broadcast("stream", { target: target.key, stream: prevLs, at: nowIso });
      }
      return send(res, 200, { ok: true, target: target.key, steeredAt: nowMs });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/targets\/([a-z0-9-]+)\/messages$/))) {
      const target = CHAT_TARGETS.find((t) => t.key === m[1] || t.cardTarget === m[1]);
      if (!target) return send(res, 404, { error: "目标不存在" });
      const { text, files, forwardToButler, deliveryMode } = await readJson(req);
      const t = clean(text, 8000);
      if (target.mode === "claude_remote" && /^\/fresh(?:\s|$)/i.test(t.trim())) {
        return send(res, 409, { error: "原会话使用 Claude 原生自动压缩，不执行 Butler 换代" });
      }
      if (!t && !files?.length) return send(res, 400, { error: "说点什么吧" });

      if (forwardToButler) {
        const butlerTarget = CHAT_TARGETS.find((x) => x.key === "butler");
        const card = await resolveTargetCard(butlerTarget, true);
        const posted = await mc("POST", `/api/issues/${card.id}/comments`, {
          content: `（转自「${target.name}」上下文）\n\n${t || "（见附件）"}`,
          ...(files?.length ? { attachment_ids: files.slice(0, 6) } : {}),
        });
        if (posted?.id) {
          const prevC = cardCommentsCache.get(card.id)?.comments || [];
          cardCommentsCache.set(card.id, { comments: [...prevC, posted].slice(-60), typing: true, fetchedAt: Date.now() });
        }
        const nowIso = new Date().toISOString();
        broadcast("chat", { targets: ["butler", target.key], channels: { butler: assembleTargetChannelSync("butler") }, at: nowIso });
        void refresh(true);
        return send(res, 200, { ok: true, forwarded: true, threadId: card.id });
      }

      if (target.readonly) {
        return send(res, 409, { error: `「${target.name}」当前为本机同步只读窗口，请切到 Butler 或对应本机窗口对话` });
      }

      const tag = target.cardTarget || target.key;
      const prevLs = liveStreams.get(target.key);
      const prevTr = store.telemetry?.transcripts?.[tag] || {};
      const isCurrentlyRunning = Boolean((prevLs && prevLs.active) || prevTr.thinking);
      // When channel is actively running, default to "steer" (实时引导插话) unless caller explicitly asked to "queue" (排队)
      const effectiveDelivery = isCurrentlyRunning
        ? (deliveryMode === "queue" ? "queue" : "steer")
        : "direct";

      const card = await resolveTargetCard(target, true);
      if (card.assignee_id) {
        await mc("PUT", `/api/issues/${card.id}`, { assignee_type: null, assignee_id: null }).catch(() => {});
        card.assignee_id = null;
      }
      const posted = await mc("POST", `/api/issues/${card.id}/comments`, {
        content: t || "（见附件）",
        ...(files?.length ? { attachment_ids: files.slice(0, 6) } : {}),
      });
      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      targetCardCache.set(tag, { issue: card, resolvedAt: nowMs });
      if (posted?.id) {
        const prevC = cardCommentsCache.get(card.id)?.comments || [];
        cardCommentsCache.set(card.id, { comments: [...prevC, posted].slice(-60), typing: true, fetchedAt: nowMs });
      }
      clearRelaySignal(abortMap, tag);
      setRelaySignal(wakeMap, tag, nowMs);

      if (target.mode === "claude_remote") {
        // Native Desktop owns execution. A queued comment isn't proof of a live turn.
        liveStreams.delete(target.key);
        const nextCh = assembleTargetChannelSync(target.key);
        broadcast("chat", { targets: [target.key], channels: { [target.key]: nextCh }, at: nowIso });
        void refresh(true);
        return send(res, 200, { ok: true, delivery: "remote", mode: target.mode, channel: nextCh });
      }

      let activeStream;
      if (effectiveDelivery === "queue" && prevLs && prevLs.active) {
        // Queue mode: keep running turn untouched, preserve live draft & steps, increment queuedCount
        activeStream = {
          ...prevLs,
          updatedAt: nowIso,
          queuedCount: Math.max(0, Number(prevLs.queuedCount || 0)) + 1,
        };
      } else if (effectiveDelivery === "steer") {
        // Steer mode: signal running relay to immediately interrupt & pivot onto this new instruction while keeping progress!
        setRelaySignal(steerMap, tag, nowMs);
        activeStream = prevLs && prevLs.active
          ? {
              ...prevLs,
              updatedAt: nowIso,
              statusText: "⚡ 已收到你的实时引导，正在保留进展并立即转向…",
              queuedCount: 0,
            }
          : {
              active: true,
              runId: `steer-${nowMs}`,
              startedAt: nowIso,
              updatedAt: nowIso,
              model: prevTr.model || target.desc,
              statusText: "⚡ 已收到实时引导，正在转向执行…",
              thinkingText: "",
              draftText: "",
              steps: [{ id: "steer", kind: "system", title: "⚡ 实时引导已送达 Mac Studio", detail: target.short, status: "running", ms: null }],
              usage: null,
              queuedCount: 0,
            };
      } else {
        activeStream = {
          active: true,
          runId: `opt-${nowMs}`,
          startedAt: nowIso,
          updatedAt: nowIso,
          model: prevTr.model || target.desc,
          statusText: "已直达 Mac Studio，正在唤醒原会话…",
          thinkingText: "",
          draftText: "",
          steps: [{ id: "wake", kind: "system", title: "消息已送达 Mac Studio", detail: target.short, status: "running", ms: null }],
          usage: null,
          queuedCount: 0,
        };
      }
      liveStreams.set(target.key, activeStream);
      store.telemetry = store.telemetry || { fleet: null, tokens: null, github: null, transcripts: {}, sessionCards: {}, updatedAt: null };
      store.telemetry.transcripts = store.telemetry.transcripts || {};
      store.telemetry.transcripts[tag] = {
        ...prevTr,
        status: "online",
        thinking: true,
        progress: activeStream.statusText,
        startedAt: activeStream.startedAt || nowIso,
        lastActive: nowIso,
      };
      patchSnapFromTelemetry(false);
      const nextCh = assembleTargetChannelSync(target.key);
      broadcast("stream", { target: target.key, stream: activeStream, at: nowIso });
      broadcast("chat", { targets: [target.key], channels: { [target.key]: nextCh }, at: nowIso });
      void refresh(true);
      return send(res, 200, {
        ok: true,
        delivery: effectiveDelivery,
        queuedCount: activeStream.queuedCount || 0,
        cardIdentifier: card.identifier || null,
        mode: target.mode,
        channel: nextCh,
      });
    }

    // Butler 话题对话（完全兼容 v2 API）
    if (req.method === "GET" && (m = p.match(/^\/api\/chats\/([\w-]+)$/))) {
      const [issue, comments, act, agents] = await Promise.all([
        mc("GET", `/api/issues/${m[1]}`), mc("GET", `/api/issues/${m[1]}/comments`),
        mc("GET", `/api/issues/${m[1]}/active-task`).catch(() => ({ tasks: [] })), mc("GET", "/api/agents"),
      ]);
      if (issue.project_id !== CFG.chatProject) return send(res, 404, { error: "not a chat" });
      const amap = new Map(agents.map((a) => [a.id, a]));
      const msgs = comments.sort((a, b) => String(a.created_at).localeCompare(String(b.created_at))).map((c) => ({
        id: c.id, from: c.author_type === "member" ? "me" : "agent", at: c.created_at, text: c.content,
        who: c.author_type === "agent" ? agentLabel(amap, c.author_id) : null,
        files: (c.attachments || []).map((f) => ({ name: f.filename, url: f.download_url || f.url, image: /^image\//.test(f.content_type || "") })),
      }));
      return send(res, 200, {
        id: issue.id, title: plainTitle(issue), closed: issue.status === "done",
        typing: (act.tasks || []).some((t) => ["queued", "running", "dispatched"].includes(t.status)),
        who: agentLabel(amap, issue.assignee_id), messages: msgs,
      });
    }
    if (req.method === "POST" && p === "/api/chats") {
      const { text, files } = await readJson(req);
      const t = clean(text, 8000);
      if (!t && !files?.length) return send(res, 400, { error: "说点什么吧" });
      const assignee = await pickAgentFor("multica_butler");
      const firstLine = (t || "图片消息").split("\n")[0];
      const title = firstLine.slice(0, 40) + (firstLine.length > 40 ? "…" : "");
      const issue = await mc("POST", "/api/issues", {
        title, description: "（Butler 面板对话。负责人的消息在评论里，请在该评论下回复。）",
        status: "backlog", project_id: CFG.chatProject,
        ...(assignee ? { assignee_type: "agent", assignee_id: assignee } : {}),
      });
      await mc("PUT", `/api/issues/${issue.id}/metadata/kind`, { value: "chat" });
      await mc("POST", `/api/issues/${issue.id}/comments`, { content: t || "（见附件）", ...(files?.length ? { attachment_ids: files.slice(0, 6) } : {}) });
      broadcast("chat", { targets: ["butler"], threadId: issue.id, at: new Date().toISOString() });
      snap.at = 0;
      refresh(true);
      return send(res, 200, { id: issue.id });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/chats\/([\w-]+)\/messages$/))) {
      const { text, files } = await readJson(req);
      const t = clean(text, 8000);
      if (!t && !files?.length) return send(res, 400, { error: "说点什么吧" });
      const issue = await mc("GET", `/api/issues/${m[1]}`);
      if (issue.project_id !== CFG.chatProject) return send(res, 404, { error: "not a chat" });
      const assignee = await pickAgentFor("multica_butler");
      const patch = {};
      if (assignee && assignee !== issue.assignee_id) Object.assign(patch, { assignee_type: "agent", assignee_id: assignee });
      if (issue.status === "done" || issue.status === "cancelled") patch.status = "backlog";
      if (Object.keys(patch).length) await mc("PUT", `/api/issues/${issue.id}`, patch);
      await mc("POST", `/api/issues/${issue.id}/comments`, { content: t || "（见附件）", ...(files?.length ? { attachment_ids: files.slice(0, 6) } : {}) });
      broadcast("chat", { targets: ["butler"], threadId: issue.id, at: new Date().toISOString() });
      snap.at = 0;
      refresh(true);
      return send(res, 200, { ok: true });
    }
    if (req.method === "POST" && (m = p.match(/^\/api\/chats\/([\w-]+)\/close$/))) {
      const issue = await mc("GET", `/api/issues/${m[1]}`);
      if (issue.project_id !== CFG.chatProject) return send(res, 404, { error: "not a chat" });
      await mc("PUT", `/api/issues/${issue.id}`, { status: "done" });
      snap.at = 0;
      refresh(true);
      return send(res, 200, { ok: true });
    }

    // 上传图片/文件（支持粘贴截图与拖拽）
    if (req.method === "POST" && p === "/api/upload") {
      const buf = await readBody(req, 15 * 1024 * 1024);
      const name = clean(decodeURIComponent(req.headers["x-filename"] || "image.png"), 120).replace(/[\\/]/g, "_") || "file";
      const type = clean(req.headers["content-type"] || "application/octet-stream", 100);
      const fd = new FormData();
      fd.append("file", new Blob([buf], { type }), name);
      const up = await mc("POST", "/api/upload-file", fd);
      const vaultItem = saveToVault(buf, {
        name: up.filename || name,
        mime: up.content_type || type,
        kind: "upload",
        project: clean(req.headers["x-project"] || "other", 36),
        sourceHost: "web",
      });
      return send(res, 200, {
        id: up.id,
        name: up.filename,
        url: up.download_url || up.url,
        vaultId: vaultItem?.id || null,
        image: /^image\//.test(up.content_type || type),
      });
    }

    return send(res, 404, { error: "not found" });
  }

  if (req.method === "GET") {
    if (p !== "/login.html" && !p.match(/\.(css|js|svg|webmanifest|png)$/) && !sessionOf(req)) {
      return send(res, 302, "", { location: "/login.html" });
    }
    return serveStatic(req, res, p, url.searchParams.has("v"));
  }
  return send(res, 405, "method not allowed");
}

// ---------- CLI 与启动 ----------
const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  if (process.argv[2] === "login-url") {
    console.log(newLoginUrl());
    process.exit(0);
  }
  if (process.argv[2] === "send-login-link") {
    await issueLoginLink("（服务器手动发送）");
    console.log("sent");
    process.exit(0);
  }
  if (env("BUTLER_NO_LISTEN", "") !== "1") {
    http.createServer((req, res) => {
      route(req, res).catch((e) => {
        log("error", req.method, req.url, e.message);
        if (!res.headersSent) send(res, e.status || 502, { error: e.status ? e.message : "暂时连不上团队系统，请稍后再试" });
      });
    }).listen(CFG.port, CFG.host, () => {
      log(`butler v3 listening on ${CFG.host}:${CFG.port}`);
      runVaultJanitor(false);
      setInterval(() => { try { runVaultJanitor(false); } catch {} }, 3600e3).unref?.();
      refresh().then(scheduleLoop);
    });
  }
}
