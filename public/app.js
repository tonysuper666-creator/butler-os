"use strict";
const $ = (id) => document.getElementById(id);

const CACHE_KEY = "butler_v4_snapshot";
const CHANNELS_CACHE_KEY = "butler_v4_channels";
const DIGEST_CACHE_KEY = "butler_v4_digest";
const TOKEN_ANALYTICS_CACHE_KEY = "butler_v4_tok_analytics";
const LAYOUT_KEY = "butler_v4_layout";
const SEND_MODE_KEY = "butler_v4_send_mode";
const TAB_KEY = "butler_v4_mobile_tab";
const IS_TOUCH = Boolean(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);
const IS_STANDALONE = Boolean((window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone);

const SLASH_COMMANDS = [
  { cmd: "/fresh", desc: "归档旧对话并开始新对话", template: "/fresh " },
  { cmd: "/sync", desc: "先读两级记忆池主线总览（DIGEST.md）与项目活文档，再同步进展", template: "请先读取 ~/shared-chats/DIGEST.md（两级记忆池主线简报），需要具体项目细节再读 ~/shared-chats/memory/projects/*.md，完整对齐全局最新有效事实后再回答：\n" },
  { cmd: "/capsule", desc: "查看交接摘要", action: "capsule" },
  { cmd: "/digest", desc: "查看共享摘要", action: "digest" },
  { cmd: "/status", desc: "实地核查 7 机负载、Multica 队列、告警与额度现状", template: "请实地核查当前 7 台机器状态、正在运行的任务、生产告警和 5 池额度，用简洁表格给我一份实况汇报。" },
  { cmd: "/plan", desc: "先出完整方案 + 一键审批卡片，批准后再动手", template: "先不要直接改动线上环境。请先调研现状，给出完整执行方案，并在末尾附一张 butler-action 审批卡片等我点确认：\n" },
  { cmd: "/review", desc: "对最新代码改动或 PR 做独立红队审查", template: "请做一次严格的独立红队审查（查潜在 Bug、边界条件、安全泄露与回归风险），按严重级别列出结论：\n" },
  { cmd: "/handoff", desc: "把当前对话关键结论打包转交给另一位主控接力", action: "handoff_last" },
  { cmd: "/arena", desc: "选择模型并比较方案", action: "arena" },
  { cmd: "/vault", desc: "查看和下载文件", action: "vault" },
  { cmd: "/warroom", desc: "查看项目进度", action: "warroom" },
  { cmd: "/tokens", desc: "查看用量统计", action: "tokens" },
  { cmd: "/brief", desc: "立即弹出全盘「最近进展」速报卡片", action: "brief" },
];

const state = {
  view: null,
  etag: "",
  layout: "workspace",
  sendOnEnter: !IS_TOUCH,
  activeTarget: "butler",
  legacyThreadId: null,
  showLegacyTopics: false,
  channelData: null,
  channels: {},           // targetKey -> channelObj (全主控内存热池)
  channelsEtag: "",
  channelsLoadedAt: 0,
  legacyCache: {},        // legacyThreadId -> channelObj
  paneSigs: {},           // paneKey -> 已渲染 DOM 签名（未变零重绘）
  scrollMap: {},          // paneKey -> { top, nearBottom }（切换主控保留各自滚动位置）
  sharedDigestCache: null,
  sharedDigestFetchedAt: 0,
  digestHtmlCache: { asOf: "", tabs: {} },
  secSigs: {},            // 各板块脏检查签名
  deferredDashboardDirty: false,
  idlePrewarmTimer: null,
  saveChTimer: null,
  deferredInstallPrompt: null,
  channelTimer: null,
  liveStreams: {},        // canonical target.key -> liveStream obj
  liveTickTimer: null,
  busyDefaultMode: "steer", // 运行中按 Enter 默认行为："steer"（立即引导插话）| "queue"（跑完再排）
  forcedDeliveryMode: "",
  files: [],
  quote: null,
  briefCard: null,
  showAllCampaigns: false,
  showAllDone: false,
  timelineExpanded: false,
  openQuota: {},
  devices: null,
  lightbox: { items: [], idx: 0 },
  artifact: null,         // { title, kicker, raw, canAct, memoryPool?, memoryTab? }
  handoff: null,          // { raw, fromName }
  search: { open: false, q: "", hits: [], idx: -1 },
  slash: { open: false, items: [], idx: 0 },
  cmdk: { open: false, items: [], idx: 0 },
  tokHub: {
    open: false,
    payload: null,
    fetchedAt: 0,
    range: "30d",
    gran: "day",
    metric: "total",
    stack: "vendor",
    tab: "roi",
    from: "",
    to: "",
    vendor: "",
    project: "",
    machine: "",
    bucket: "",
    projMgrOpen: false,
  },
  warroom: {
    activeProject: "system",
    sysAllWaits: false,
    data: null,
    fetchedAt: 0,
  },
  vault: {
    open: false,
    data: null,
    filter: "all",
    project: "",
  },
  arena: {
    open: false,
    catalog: [],
    selected: ["minimax-m4", "claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-astra", "gemini-4-neon-xhigh"],
    mode: "diverge",
    variants: 3,
    synthesize: true,
    tabByRun: {},
    runs: [],
    activeRun: null,
    anchor: null, // { targetKey, msgId, who, text, contextTurns }
    recReason: "",
    quota: null,
  },
  ops: {
    lastJob: null,
  },
  es: null,
  privacy: false,
  lastRenderedSig: "",
};

// ---------- DOM 与格式工具 ----------
function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), 3000);
}
function ago(iso) {
  const d = (Date.now() - Date.parse(iso)) / 1000;
  if (!isFinite(d)) return "";
  if (d < 60) return "刚刚";
  if (d < 3600) return `${Math.floor(d / 60)} 分钟前`;
  if (d < 86400) return `${Math.floor(d / 3600)} 小时前`;
  return `${Math.floor(d / 86400)} 天前`;
}
function dur(ms) {
  const m = Math.round(ms / 60e3);
  if (m < 1) return "不到 1 分钟";
  if (m < 60) return `${m} 分钟`;
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `${h} 小时 ${r} 分` : `${h} 小时`;
}
function fmtMs(ms) {
  if (ms == null || !isFinite(ms)) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  return `${Math.floor(s / 60)}m${Math.round(s % 60)}s`;
}
function timeText(d) {
  if (d.state === "active_session") return d.since ? `活跃于 ${ago(d.since)}` : "多步推进中";
  const cur = d.state === "running" ? Date.now() - Date.parse(d.since) : 0;
  const t = d.total;
  if (!t || t.rounds <= 1) return d.state === "running" ? `已跑 ${dur(cur)}` : `排队 ${ago(d.since).replace("前", "")}`;
  const head = `累计 ${dur(t.ms)}（${t.rounds} 轮）`;
  return d.state === "running" ? `${head} · 本轮 ${dur(cur)}` : `${head} · 排队中`;
}
function clock(iso) {
  const t = new Date(iso); if (isNaN(t)) return "";
  const today = new Date().toDateString() === t.toDateString();
  const hm = t.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  return today ? hm : `${t.getMonth() + 1}月${t.getDate()}日 ${hm}`;
}
function dayLabel(iso) {
  const t = new Date(iso), now = new Date();
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (t.toDateString() === now.toDateString()) return "今天";
  if (t.toDateString() === y.toDateString()) return "昨天";
  return `${t.getMonth() + 1}月${t.getDate()}日`;
}
function fmtTok(n) {
  const num = Number(n);
  if (n == null || !isFinite(num)) return "—";
  if (num >= 1e9) return `${(num / 1e9).toFixed(2)}B`;
  if (num >= 1e6) return `${(num / 1e6).toFixed(1)}M`;
  if (num >= 1e3) return `${(num / 1e3).toFixed(0)}K`;
  return String(Math.round(num));
}
function fmtElapsedSec(iso) {
  if (!iso) return "";
  const sec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
  if (!isFinite(sec)) return "";
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60), s = sec % 60;
  return `${m}分${String(s).padStart(2, "0")}秒`;
}
const whoText = (w) => (w && w.role ? `${w.role}${w.model ? " · " + w.model : ""}` : "");

async function copyText(str, okMsg = "已复制") {
  try {
    await navigator.clipboard.writeText(str);
    toast(okMsg);
  } catch {
    const ta = el("textarea", { value: str });
    ta.value = str;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(okMsg);
  }
}

async function api(path, opts = {}) {
  const headers = { "x-butler": "1", ...(opts.headers || {}) };
  let body = opts.body;
  if (body && !(body instanceof Blob) && typeof body !== "string") {
    body = JSON.stringify(body);
    headers["content-type"] = "application/json";
  }
  const r = await fetch(path, { method: opts.method || (body ? "POST" : "GET"), headers, body, credentials: "same-origin" });
  if (r.status === 401) { location.href = "/login.html"; throw new Error("请先登录"); }
  if (r.status === 304) return null;
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `出错了（${r.status}）`);
  return { data: j, etag: r.headers.get("etag") };
}

// ---------- 提取对话内原生交互卡片（```butler-action ... ```） ----------
function extractActionCards(rawText) {
  const cards = [];
  const text = String(rawText || "").replace(/```butler-action\s*\n([\s\S]*?)```/g, (full, body) => {
    try {
      const obj = JSON.parse(body.trim());
      if (obj && typeof obj === "object" && Array.isArray(obj.options) && obj.options.length) {
        cards.push(obj);
        return "";
      }
    } catch { /* fallback */ }
    return full;
  });
  return { text: text.trim(), cards };
}

// ---------- 重型安全 GFM Markdown 渲染引擎（表格/代码头+复制/Diff/引用/Callout/任务清单 + 原生文件胶囊） ----------
const LOCAL_FILE_PATH_RE = /^(?:file:\/\/\/?|~\/|\/Users\/|\/Volumes\/|\/opt\/|[A-Za-z]:[\\/])[^\s`"'<>|]+?\.[A-Za-z0-9]{1,8}(?:#L\d+(?:-L?\d+)?)?$/;

function fileIconFor(nameOrPath = "") {
  const low = String(nameOrPath).replace(/#L\d+.*$/, "").toLowerCase();
  if (low.endsWith(".pdf")) return "📕";
  if (/\.(png|jpe?g|webp|gif|svg)$/.test(low)) return "🖼";
  if (/\.(py|js|mjs|ts|tsx|jsx|rs|go|swift|kt|cs|sh|sql|css|html)$/.test(low)) return "📄";
  if (/\.(csv|xlsx|xls|json)$/.test(low)) return "📊";
  return "📄";
}

function inlineMd(escaped) {
  let s = escaped;
  const codeSpans = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => {
    const rawC = c.replace(/&amp;/g, "&").trim();
    if (LOCAL_FILE_PATH_RE.test(rawC)) {
      const base = rawC.replace(/#L\d+.*$/, "").replace(/\\/g, "/").split("/").pop() || c;
      codeSpans.push(`<button type="button" class="inline-file-chip" data-file-path="${esc(rawC)}" title="点击预览或下载：${esc(rawC)}">${fileIconFor(rawC)} ${esc(base)}</button>`);
    } else {
      codeSpans.push(`<code>${c}</code>`);
    }
    return `\u0001${codeSpans.length - 1}\u0001`;
  });
  s = s.replace(/\[@([^\]]+)\]\(mention:\/\/[^)]+\)/g, "@$1");
  s = s.replace(/\[([^\]]+)\]\(mention:\/\/[^)]+\)/g, "$1");
  s = s.replace(/!\[([^\]]*)\]\((https:\/\/[^)\s]+)\)/g, '<img class="md-img" alt="$1" src="$2" loading="lazy">');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  s = s.replace(/\[([^\]]+)\]\((file:\/\/[^)\s]+)\)/g, (_, lbl, fp) => {
    const rawFp = fp.replace(/&amp;/g, "&");
    return `<button type="button" class="inline-file-chip" data-file-path="${esc(rawFp)}" title="点击预览或下载：${esc(rawFp)}">${fileIconFor(rawFp)} ${lbl}</button>`;
  });
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  s = s.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  return s.replace(/\u0001(\d+)\u0001/g, (_, i) => codeSpans[i]);
}

function renderCodeBox(lang, rawCode) {
  const cleanLang = (lang || "").trim().slice(0, 24) || "text";
  const trimmed = rawCode.replace(/\n$/, "");
  let bodyHtml;
  if (cleanLang.toLowerCase() === "diff") {
    bodyHtml = trimmed.split("\n").map((ln) => {
      const e = esc(ln);
      if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="diff-add">${e}</span>`;
      if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="diff-del">${e}</span>`;
      return e;
    }).join("\n");
  } else {
    bodyHtml = esc(trimmed);
  }
  return `<div class="code-box"><div class="code-head"><span class="code-lang">${esc(cleanLang)}</span><button class="code-copy" type="button">复制</button></div><pre><code>${bodyHtml}</code></pre></div>`;
}

function splitTableRow(line) {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((c) => c.trim());
}
function isTableSep(line) {
  return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line);
}

function md(src) {
  let s = String(src || "").replace(/\r/g, "");
  const blocks = [];
  s = s.replace(/```([A-Za-z0-9_+#.-]*)[ \t]*\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(renderCodeBox(lang, code));
    return `\n\u0000${blocks.length - 1}\u0000\n`;
  });

  const lines = s.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) { i++; continue; }

    // 代码块占位符
    const ph = trimmed.match(/^\u0000(\d+)\u0000$/);
    if (ph) { out.push(blocks[Number(ph[1])]); i++; continue; }

    // 分隔线
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push("<hr>");
      i++; continue;
    }

    // 标题 h1-h4
    const hm = line.match(/^(#{1,4})\s+(.+)$/);
    if (hm) {
      const lvl = hm[1].length;
      out.push(`<h${lvl}>${inlineMd(esc(hm[2].trim()))}</h${lvl}>`);
      i++; continue;
    }

    // GFM 表格
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const headers = splitTableRow(line);
      const sepCells = splitTableRow(lines[i + 1]);
      const aligns = sepCells.map((c) => (c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : "left"));
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      const ths = headers.map((h, idx) => `<th class="ta-${aligns[idx] || "left"}">${inlineMd(esc(h))}</th>`).join("");
      const trs = rows.map((r) => `<tr>${headers.map((_, idx) => `<td class="ta-${aligns[idx] || "left"}">${inlineMd(esc(r[idx] || ""))}</td>`).join("")}</tr>`).join("");
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
      continue;
    }

    // 引用块 / GitHub Alert
    if (/^\s*>\s?/.test(line)) {
      const qLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        qLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      const alertM = qLines[0].match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i);
      if (alertM) {
        const kind = alertM[1].toLowerCase();
        const labels = { note: "说明", tip: "建议", important: "重点", warning: "注意", caution: "警示" };
        const bodyLines = [alertM[2], ...qLines.slice(1)].filter((x) => x.trim() !== "");
        out.push(`<div class="md-alert ${kind}"><div class="md-alert-head">${labels[kind] || alertM[1]}</div><div>${bodyLines.map((x) => inlineMd(esc(x))).join("<br>")}</div></div>`);
      } else {
        out.push(`<blockquote>${qLines.map((x) => inlineMd(esc(x))).join("<br>")}</blockquote>`);
      }
      continue;
    }

    // 任务清单
    if (/^\s*[-*]\s+\[( |x|X)\]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+\[( |x|X)\]\s+/.test(lines[i])) {
        const m = lines[i].match(/^\s*[-*]\s+\[( |x|X)\]\s+(.*)$/);
        const done = m[1].toLowerCase() === "x";
        items.push(`<li class="task-item"><span class="task-box ${done ? "done" : ""}">${done ? "☑" : "☐"}</span><span>${inlineMd(esc(m[2]))}</span></li>`);
        i++;
      }
      out.push(`<ul class="md-tasks">${items.join("")}</ul>`);
      continue;
    }

    // 无序列表
    if (/^\s*[-*•]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        items.push(`<li>${inlineMd(esc(lines[i].replace(/^\s*[-*•]\s+/, "")))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // 有序列表
    if (/^\s*\d+[.、)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.、)]\s+/.test(lines[i])) {
        items.push(`<li>${inlineMd(esc(lines[i].replace(/^\s*\d+[.、)]\s+/, "")))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // 普通段落
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\u0000\d+\u0000$/.test(lines[i].trim()) &&
      !/^(#{1,4}\s+|[-*•]\s+|\d+[.、)]\s+|>\s?|-{3,}$|\*{3,}$)/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
    ) {
      pLines.push(inlineMd(esc(lines[i])));
      i++;
    }
    if (pLines.length) out.push(`<p>${pLines.join("<br>")}</p>`);
  }

  return out.join("").replace(/\u0000(\d+)\u0000/g, (_, idx) => blocks[Number(idx)]);
}

// 绑定代码块复制与图片灯箱事件（零 inline script，100% CSP 合规）
function wireRichContent(container) {
  if (!container) return;
  container.querySelectorAll("img.md-img").forEach((img) => {
    img.addEventListener("click", () => openLightbox([{ url: img.src, alt: img.alt || "图片" }], 0));
  });
  container.querySelectorAll(".code-copy").forEach((btn) => {
    btn.addEventListener("click", () => {
      const code = btn.closest(".code-box")?.querySelector("pre code")?.textContent || "";
      copyText(code, "代码已复制");
      btn.textContent = "已复制";
      setTimeout(() => { btn.textContent = "复制"; }, 1400);
    });
  });
  container.querySelectorAll(".inline-file-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const fp = chip.getAttribute("data-file-path") || "";
      if (fp) void openInlineFileByPath(fp, chip.textContent.trim());
    });
  });
  container.querySelectorAll('a[href*="/proto/"]').forEach((link) => {
    link.addEventListener("click", (ev) => {
      if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      try {
        const u = new URL(link.href, location.origin);
        if (u.pathname.startsWith("/proto/") && /\.html?$/i.test(u.pathname)) {
          ev.preventDefault();
          void openProtoUrlInDrawer(u.pathname + u.search + u.hash, u.pathname.split("/").pop() || "交互原型");
        }
      } catch {}
    });
  });
}

// ---------- 执行步骤轨迹渲染（实时流 + 历史完成共用） ----------
const STEP_KIND_ICON = { cmd: "⌘", read: "📄", edit: "✏️", search: "🔍", web: "🌐", agent: "🤖", system: "⚡", tool: "⚙" };

function renderTraceBox(steps, { live = false, durationSec = null, usage = null, statusText = "", thinkingText = "", openDefault = false } = {}) {
  const list = Array.isArray(steps) ? steps : [];
  if (!live && !list.length && !usage && !durationSec) return null;

  const details = el("details", { class: `trace-box ${live ? "is-live" : ""}` });
  if (openDefault) details.open = true;

  const doneN = list.filter((s) => s.status === "done").length;
  const errN = list.filter((s) => s.status === "err").length;
  let headTitle;
  if (live) {
    headTitle = statusText || (list.length ? `正在执行第 ${list.length} 步…` : "正在思考分析…");
  } else {
    const parts = [];
    if (list.length) parts.push(`已执行 ${list.length} 步${errN ? `（${errN} 异常）` : ""}`);
    else parts.push("执行完成");
    if (durationSec != null) parts.push(`耗时 ${durationSec}s`);
    headTitle = parts.join(" · ");
  }

  const metaParts = [];
  if (!live && usage?.total) metaParts.push(`${fmtTok(usage.total)} tok`);
  else if (!live && usage?.output) metaParts.push(`输出 ${fmtTok(usage.output)}`);
  if (live && list.length) metaParts.push(`${doneN}/${list.length} 步`);

  details.append(el("summary", { class: "trace-summary" },
    live ? el("span", { class: "live-run-dot" }) : el("span", {}, "⚡"),
    el("span", { class: "live-run-txt" }, headTitle),
    metaParts.length ? el("span", { class: "trace-meta" }, metaParts.join(" · ")) : null));

  const body = el("div", { class: "trace-list" });
  for (const s of list) {
    const ic = s.status === "done" ? "✓" : s.status === "err" ? "✕" : "●";
    const kindIc = STEP_KIND_ICON[s.kind] || "•";
    body.append(el("div", { class: "trace-step" },
      el("span", { class: `trace-ic ${s.status || "running"}` }, ic),
      el("span", { class: "trace-title" }, `${kindIc} ${s.title}`),
      s.detail ? el("span", { class: "trace-detail", title: s.detail }, s.detail) : null,
      s.ms != null ? el("span", { class: "trace-ms" }, fmtMs(s.ms)) : null));
  }
  if (thinkingText) {
    body.append(el("div", { class: "trace-thinking" }, thinkingText));
  }
  if (list.length || thinkingText) details.append(body);
  return details;
}

// ---------- Artifact 长文档大屏阅读抽屉 ----------
function guessDocTitle(raw, fallback) {
  const m = String(raw || "").match(/^#{1,3}\s+(.+)$/m);
  return m ? m[1].replace(/[*`]/g, "").trim().slice(0, 60) : (fallback || "文档审阅");
}

function openArtifact(rawText, kicker = "文档审阅", canAct = true, prebuiltHtml = null) {
  const title = guessDocTitle(rawText, kicker);
  state.artifact = { title, kicker, raw: rawText, canAct };
  $("artifact-kicker").textContent = kicker;
  $("artifact-title").textContent = title;
  const body = $("artifact-body");
  body.className = "artifact-body md-body priv-mask";
  body.innerHTML = prebuiltHtml != null ? prebuiltHtml : md(rawText);
  wireRichContent(body);

  // 自动提取目录跳转
  const toc = $("artifact-toc");
  toc.replaceChildren();
  const headings = [...body.querySelectorAll("h1, h2, h3")];
  if (headings.length >= 2) {
    headings.forEach((h, idx) => {
      h.id = `art-h-${idx}`;
      toc.append(el("button", {
        class: "toc-chip", type: "button",
        onclick: () => h.scrollIntoView({ behavior: "smooth", block: "start" }),
      }, h.textContent.slice(0, 26)));
    });
    toc.hidden = false;
  } else {
    toc.hidden = true;
  }

  if ($("artifact-tabs")) $("artifact-tabs").hidden = !state.artifact?.memoryPool;
  if ($("artifact-download")) $("artifact-download").hidden = true;
  if ($("artifact-pin")) $("artifact-pin").hidden = true;
  $("artifact-foot").hidden = !canAct || Boolean(state.channelData?.readonly);
  $("artifact-drawer").hidden = false;
  document.body.classList.add("has-artifact");
}

function closeArtifact() {
  state.artifact = null;
  if ($("artifact-tabs")) { $("artifact-tabs").hidden = true; $("artifact-tabs").replaceChildren(); }
  if ($("artifact-download")) $("artifact-download").hidden = true;
  if ($("artifact-pin")) $("artifact-pin").hidden = true;
  $("artifact-drawer").hidden = true;
  document.body.classList.remove("has-artifact");
}

async function refreshSharedDigestSilently(force = false) {
  if (!force && state.sharedDigestCache && Date.now() - state.sharedDigestFetchedAt < 25000) {
    return state.sharedDigestCache;
  }
  try {
    const r = await api("/api/shared-digest");
    if (r?.data?.digest) {
      state.sharedDigestCache = r.data;
      state.sharedDigestFetchedAt = Date.now();
      const asOf = r.data.digest.asOf || r.data.updatedAt || "";
      if (state.digestHtmlCache.asOf !== asOf) {
        state.digestHtmlCache = { asOf, tabs: {} };
      }
      try { localStorage.setItem(DIGEST_CACHE_KEY, JSON.stringify(r.data)); } catch {}
    }
    return state.sharedDigestCache;
  } catch {
    return state.sharedDigestCache;
  }
}

// Cross-brain alerts coordinate agents, not the owner. Do not acknowledge or delete them.
function ownerVisibleDigestMarkdown(raw) {
  let internal = false;
  return String(raw || "").split(/\r?\n/).filter((line) => {
    if (/^##\s+/.test(line)) {
      internal = /^##\s+(?:二、跨主控冲突与截止期预警|2\.\s*必须立刻避开的冲突与死线)\s*$/.test(line);
    }
    return !internal;
  }).join("\n");
}

async function openSharedDigest(initialTab = "digest") {
  const targetTab = typeof initialTab === "string" ? initialTab : "digest";
  let payload = state.sharedDigestCache;
  if (!payload?.digest?.markdown) {
    payload = await refreshSharedDigestSilently(true);
  } else if (Date.now() - state.sharedDigestFetchedAt > 25000) {
    void refreshSharedDigestSilently(true);
  }
  const dg = payload?.digest;
  const cov = payload?.coverage;
  if (!dg || !dg.markdown) {
    toast("正在生成摘要，请稍后重试");
    return;
  }
  const asOf = dg.asOf || payload?.updatedAt || "";
  if (state.digestHtmlCache.asOf !== asOf) {
    state.digestHtmlCache = { asOf, tabs: {} };
  }
  const hostsN = (dg.hostsOnline || cov?.hostsOnline || []).length;
  const mN = dg.mainlineCount || 0;
  const cN = dg.choreCount || 0;
  const chatsN = dg.totalChats || cov?.totalChats || 0;
  const kicker = [
    "共享摘要",
    mN ? `主线 ${mN} · 杂活 ${cN}` : (chatsN ? `${chatsN} 路活跃会话` : ""),
    dg.ledger?.activeDecisions ? `账本 ${dg.ledger.activeDecisions} 拍板` : "",
    hostsN ? `${hostsN} 机` : "",
    dg.model || "",
    dg.asOf ? ago(dg.asOf) : "",
  ].filter(Boolean).join(" · ");

  const views = [
    { key: "digest", label: "主线总览", title: "全主控主线总览（DIGEST）", raw: dg.markdown || "" },
    { key: "capsule", label: "交接摘要", title: "新对话交接摘要", raw: dg.capsuleMarkdown || dg.markdown || "" },
    { key: "decisions", label: "决定与偏好", title: "已确认的决定与偏好", raw: dg.decisionsMarkdown || "暂无拍板记录。" },
    { key: "chores", label: "其他事项", title: "近 7 天其他事项", raw: dg.choresMarkdown || "当前无待收尾杂活。" },
  ];
  const renderMemTab = (tabKey) => {
    const cur = views.find((x) => x.key === tabKey) || views[0];
    if (!state.digestHtmlCache.tabs[cur.key]) {
      state.digestHtmlCache.tabs[cur.key] = md(["digest", "capsule"].includes(cur.key) ? ownerVisibleDigestMarkdown(cur.raw) : cur.raw);
    }
    openArtifact(cur.raw, kicker, false, state.digestHtmlCache.tabs[cur.key]);
    state.artifact.memoryPool = true;
    state.artifact.memoryTab = cur.key;
    $("artifact-title").textContent = cur.title;
    const tabsEl = $("artifact-tabs");
    if (tabsEl) {
      tabsEl.replaceChildren();
      for (const item of views) {
        tabsEl.append(el("button", {
          class: `artifact-tab ${item.key === cur.key ? "active" : ""}`,
          type: "button",
          role: "tab",
          "aria-selected": String(item.key === cur.key),
          onclick: () => renderMemTab(item.key),
        }, item.label));
      }
      tabsEl.hidden = false;
    }
    if (cur.key === "capsule" && !state.channelData?.readonly) {
      $("artifact-foot").hidden = false;
      $("artifact-comment").textContent = "引用摘要";
      $("artifact-approve").textContent = "复制摘要";
    } else {
      $("artifact-comment").textContent = "引用并提意见";
      $("artifact-approve").textContent = "✓ 认可方案，直接执行";
      $("artifact-foot").hidden = true;
    }
  };
  renderMemTab(targetTab);
}

// ---------- 跨主控一键转交 ----------
function openHandoff(rawText, fromName) {
  state.handoff = { raw: rawText, fromName: fromName || state.channelData?.short || "当前对话" };
  $("handoff-preview").textContent = `来源「${state.handoff.fromName}」：${String(rawText || "").replace(/\s+/g, " ").slice(0, 120)}…`;
  $("handoff-note").value = "";
  const box = $("handoff-targets");
  box.replaceChildren();
  const liveTargets = (state.view?.targets || []).filter((t) => !t.readonly);
  for (const t of liveTargets) {
    const isCur = t.key === state.activeTarget;
    box.append(el("button", {
      class: `action-btn ${!isCur && t.key === "butler" ? "is-primary" : ""}`,
      type: "button",
      onclick: async () => {
        const note = $("handoff-note").value.trim();
        const snippet = String(state.handoff.raw || "").slice(0, 3500);
        const msg = `【跨主控转交 · 来自「${state.handoff.fromName}」】\n${note ? `老板指示：${note}\n\n` : ""}${snippet}`;
        closeHandoff();
        try {
          await api(`/api/targets/${encodeURIComponent(t.key)}/messages`, { body: { text: msg, files: [] } });
          toast(`已转交给「${t.short}」处理`);
          switchTarget(t.key);
        } catch (e) { toast(e.message); }
      },
    }, `${t.short}${isCur ? "（当前）" : ""}`));
  }
  $("handoff-modal").hidden = false;
  setTimeout(() => $("handoff-note").focus(), 40);
}
function closeHandoff() { $("handoff-modal").hidden = true; state.handoff = null; }

// ---------- 审批 / 选项原生交互卡片 ----------
async function sendDirectReply(text, deliveryMode = "auto") {
  const targetKey = state.activeTarget;
  if (!text || !targetKey) return;
  if (targetKey === "butler" && state.legacyThreadId) {
    await api(`/api/chats/${state.legacyThreadId}/messages`, { body: { text, files: [] } });
    await loadActiveChannel(true);
  } else {
    const res = await api(`/api/targets/${encodeURIComponent(targetKey)}/messages`, {
      body: { text, files: [], ...(deliveryMode && deliveryMode !== "auto" ? { deliveryMode } : {}) },
    });
    if (res?.data?.channel) {
      state.channels[targetKey] = res.data.channel;
      if (res.data.channel.liveStream?.active) state.liveStreams[targetKey] = res.data.channel.liveStream;
      saveChannelsCache();
      if (state.activeTarget === targetKey && !state.legacyThreadId) {
        state.channelData = res.data.channel;
        state.paneSigs[activePaneKey()] = "";
        renderChatHeader();
        renderMessages(true);
      }
    } else {
      await loadActiveChannel(true, true);
    }
  }
  void loadView();
}

function renderActionCard(card, isPast, isReadonly) {
  const wrap = el("div", { class: `action-card ${isPast ? "is-past" : ""}` });
  const statusEl = el("div", { class: "action-done", hidden: true });
  let noteInput = null;

  wrap.append(el("div", { class: "action-head" },
    el("span", { class: "action-title" }, card.title || "待确认操作"),
    el("span", { class: "action-badge" }, isPast ? "已处理" : (card.badge || "需确认"))));

  if (card.desc || card.summary) {
    wrap.append(el("p", { class: "action-desc" }, card.desc || card.summary));
  }
  if (card.detail || card.plan) {
    const detBody = el("div", { class: "action-detail-body md-body", html: md(card.detail || card.plan) });
    wireRichContent(detBody);
    wrap.append(el("details", { class: "action-detail" },
      el("summary", {}, card.detailLabel || "展开查看详细计划 / 变更说明"),
      detBody));
  }
  if (card.allowNote && !isPast && !isReadonly) {
    noteInput = el("input", { class: "action-note", type: "text", placeholder: card.notePlaceholder || "补充说明（可选）…", maxlength: 500 });
    wrap.append(noteInput);
  }

  const btnsWrap = el("div", { class: "action-btns" });
  const btns = [];
  for (const opt of (card.options || []).slice(0, 6)) {
    const label = typeof opt === "string" ? opt : (opt.label || opt.reply || "确定");
    const replyVal = typeof opt === "string" ? opt : (opt.reply || opt.label || label);
    const cls = ["action-btn", opt.primary ? "is-primary" : "", opt.danger ? "is-danger" : ""].filter(Boolean).join(" ");
    const b = el("button", { class: cls, type: "button", disabled: isPast || isReadonly }, label);
    b.onclick = async () => {
      btns.forEach((x) => { x.disabled = true; });
      if (noteInput) noteInput.disabled = true;
      const extra = noteInput?.value?.trim() || "";
      const finalReply = extra ? `${replyVal}\n补充说明：${extra}` : replyVal;
      try {
        await sendDirectReply(finalReply);
        statusEl.textContent = `✓ 已发送：${label}`;
        statusEl.hidden = false;
        toast(`已点击「${label}」`);
      } catch (e) {
        toast(e.message);
        btns.forEach((x) => { x.disabled = false; });
        if (noteInput) noteInput.disabled = false;
      }
    };
    btns.push(b);
    btnsWrap.append(b);
  }
  wrap.append(btnsWrap, statusEl);
  return wrap;
}

// ---------- 灯箱 ----------
function openLightbox(items, idx = 0) {
  if (!items || !items.length) return;
  state.lightbox = { items, idx: Math.max(0, Math.min(idx, items.length - 1)) };
  renderLightbox();
  $("lightbox").hidden = false;
}
function renderLightbox() {
  const { items, idx } = state.lightbox;
  const cur = items[idx]; if (!cur) return;
  $("lb-img").src = cur.url;
  $("lb-img").alt = cur.alt || "";
  $("lb-cap").textContent = items.length > 1 ? `${cur.alt || "截图"}（${idx + 1} / ${items.length}）` : (cur.alt || "");
  $("lb-prev").hidden = items.length <= 1;
  $("lb-next").hidden = items.length <= 1;
}
function closeLightbox() { $("lightbox").hidden = true; }

// ---------- 布局模式、导航与防窥 ----------
function isDashboardVisible() {
  if (window.innerWidth >= 1060) return state.layout === "cockpit";
  if (window.innerWidth >= 760) return true;
  const tab = document.body.dataset.tab || "chat";
  return tab !== "chat";
}

function flushDeferredDashboard() {
  if (!state.deferredDashboardDirty || !state.view) return;
  state.deferredDashboardDirty = false;
  renderDashboardPanels(state.view);
}

function setLayout(mode) {
  const next = mode === "cockpit" ? "cockpit" : mode === "warroom" ? "warroom" : "workspace";
  const changed = state.layout !== next || document.body.dataset.layout !== next;
  state.layout = next;
  if (next === "cockpit") flushDeferredDashboard();
  document.body.dataset.layout = state.layout;
  const wrStage = $("warroom-stage");
  if (wrStage) wrStage.hidden = next !== "warroom";
  document.querySelectorAll("[data-layout-btn]").forEach((b) => b.classList.toggle("active", b.dataset.layoutBtn === state.layout));
  try { localStorage.setItem(LAYOUT_KEY, state.layout); } catch {}
  if (next === "warroom") {
    void loadAndRenderWarRoom();
  } else if (changed && next === "workspace") {
    requestAnimationFrame(() => restorePaneScroll(activePaneKey(), false));
  }
}
function setMobileTab(tab) {
  if (tab !== "chat") flushDeferredDashboard();
  document.body.dataset.tab = tab;
  document.querySelectorAll("[data-tab-btn]").forEach((b) => b.classList.toggle("active", b.dataset.tabBtn === tab));
  try { localStorage.setItem(TAB_KEY, tab); } catch {}
  if (tab === "chat") requestAnimationFrame(() => restorePaneScroll(activePaneKey(), false));
}
function setMidTab(tab) {
  if (tab !== "chat") flushDeferredDashboard();
  document.body.dataset.mid = tab;
  document.querySelectorAll("[data-mid-tab]").forEach((b) => b.classList.toggle("active", b.dataset.midTab === tab));
  if (tab === "chat") requestAnimationFrame(() => restorePaneScroll(activePaneKey(), false));
}
function setPrivacy(on) {
  state.privacy = Boolean(on);
  document.body.classList.toggle("privacy", state.privacy);
  $("privacy-toggle").setAttribute("aria-pressed", String(state.privacy));
  try { sessionStorage.setItem("butler_privacy", state.privacy ? "1" : "0"); } catch {}
}
function setSendOnEnter(on) {
  state.sendOnEnter = Boolean(on);
  const btn = $("send-mode-toggle");
  if (btn) btn.textContent = state.sendOnEnter ? "Enter 发送 · Shift+Enter 换行" : "⌘↵ 发送 · Enter 换行";
  try { localStorage.setItem(SEND_MODE_KEY, state.sendOnEnter ? "enter" : "meta"); } catch {}
}

// ---------- 服务端同步未读 ----------
function readMap() { return state.view?.read || {}; }
function isUnread(key, lastId, lastFrom) {
  if (!lastId || lastFrom !== "agent") return false;
  return readMap()[key] !== lastId;
}
function markReadServer(key, lastId) {
  if (!key || !lastId) return;
  if (state.view && state.view.read && state.view.read[key] === lastId) return;
  if (state.view) { state.view.read = state.view.read || {}; state.view.read[key] = lastId; }
  updateTargetSelectionUI();
  renderTopicStrip();
  updateBadges();
  api("/api/read", { body: { key, lastId } }).catch(() => {});
}
function markActiveTargetRead() {
  const d = state.channelData;
  if (!d || !Array.isArray(d.messages) || !d.messages.length) return;
  const last = d.messages[d.messages.length - 1];
  if (!last || last.from !== "agent") return;
  if (state.activeTarget === "butler" && state.legacyThreadId) {
    markReadServer(`chat:${state.legacyThreadId}`, last.id);
  } else {
    markReadServer(`target:${state.activeTarget}`, last.id);
  }
}

// ---------- 引用上下文追问 ----------
function askInChat(title, contextLine) {
  state.quote = { title, text: contextLine || title };
  $("quote-txt").textContent = `引用：${title}`;
  $("quote-chip").hidden = false;
  setMobileTab("chat");
  setMidTab("chat");
  $("chat-text").focus();
}
function clearQuote() {
  state.quote = null;
  $("quote-chip").hidden = true;
}

// ---------- 实时 SSE 与视图拉取 ----------
function setLiveState(cls, txt) {
  const p = $("live-pill");
  p.className = `live-pill ${cls}`;
  $("live-text").textContent = txt;
}

function connectSSE() {
  if (state.es) { try { state.es.close(); } catch {} }
  const es = new EventSource("/api/events");
  state.es = es;
  es.onopen = () => setLiveState("on", "实时");
  es.onerror = () => setLiveState("err", "重连中");
  es.addEventListener("hello", (ev) => {
    setLiveState("on", "实时");
    try {
      const d = JSON.parse(ev.data);
      if (state.view) {
        if (d.pendingLogins) state.view.pendingLogins = d.pendingLogins;
        if (d.read) state.view.read = d.read;
        renderPendingLogins(state.view.pendingLogins);
        renderTargetBar();
        renderWorkspaceRail();
        renderTopicStrip();
        updateBadges();
      }
    } catch {}
  });
  es.addEventListener("view", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (d.view) {
        state.view = d.view;
        state.etag = d.etag || "";
        saveCache(d.view);
        render();
      }
    } catch { loadView(); }
  });
  es.addEventListener("pending_login", (ev) => {
    try {
      const list = JSON.parse(ev.data);
      if (state.view) state.view.pendingLogins = list;
      renderPendingLogins(list);
      if (list.length) toast(`新设备请求登录：${list[0].deviceLabel}（核对码 ${list[0].code}）`);
    } catch {}
  });
  es.addEventListener("read", (ev) => {
    try {
      const r = JSON.parse(ev.data);
      if (state.view) state.view.read = r;
      renderTargetBar();
      renderWorkspaceRail();
      renderTopicStrip();
      updateBadges();
    } catch {}
  });
  // v4 内存级真流式事件（<50ms 延迟逐字推送 + 实时工具步骤）
  es.addEventListener("stream", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (!d || !d.target) return;
      if (d.stream && d.stream.active) {
        state.liveStreams[d.target] = d.stream;
        if (state.channels[d.target]) {
          state.channels[d.target].liveStream = d.stream;
          state.channels[d.target].typing = true;
          state.channels[d.target].progress = d.stream.statusText || "";
          state.channels[d.target].startedAt = d.stream.startedAt || null;
        }
      } else {
        delete state.liveStreams[d.target];
        if (state.channels[d.target]) {
          state.channels[d.target].liveStream = null;
          state.channels[d.target].typing = false;
          state.channels[d.target].progress = "";
        }
      }
      state.secSigs.rail = "";
      renderWorkspaceRail();
      if (d.target === state.activeTarget && !(state.activeTarget === "butler" && state.legacyThreadId)) {
        if (state.channelData) {
          state.channelData.liveStream = d.stream && d.stream.active ? d.stream : null;
          state.channelData.typing = Boolean(d.stream && d.stream.active);
          state.channelData.progress = d.stream?.statusText || "";
          state.channelData.startedAt = d.stream?.startedAt || null;
        }
        renderChatHeader();
        updateLiveStreamSlot();
        if (!d.stream) {
          setTimeout(() => loadActiveChannel(false, true), 220);
        }
      }
    } catch {}
  });
  es.addEventListener("chat", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (d && d.channels && typeof d.channels === "object") {
        for (const [k, ch] of Object.entries(d.channels)) {
          if (!ch || typeof ch !== "object") continue;
          state.channels[k] = ch;
          if (ch.liveStream && ch.liveStream.active) state.liveStreams[k] = ch.liveStream;
          else if (!ch.typing) delete state.liveStreams[k];
        }
        state.channelsLoadedAt = Date.now();
        saveChannelsCache();
        if (!(state.activeTarget === "butler" && state.legacyThreadId) && d.channels[state.activeTarget]) {
          state.channelData = state.channels[state.activeTarget];
          markActiveTargetRead();
          renderChatHeader();
          renderMessages(false);
        }
        state.secSigs.rail = "";
        renderWorkspaceRail();
        scheduleIdlePanePrewarm();
        return;
      }
      if (!d.targets || d.targets.includes(state.activeTarget)) loadActiveChannel(false);
    } catch { loadActiveChannel(false); }
  });
  es.addEventListener("devices", () => {
    if ($("devices-box").open) loadDevices();
  });
  es.addEventListener("arena", (ev) => {
    try {
      const d = JSON.parse(ev.data || "{}");
      if (d?.run) handleArenaSseUpdate(d.run);
    } catch {}
  });
  es.addEventListener("ops", (ev) => {
    try {
      const d = JSON.parse(ev.data || "{}");
      if (d?.job) renderOpsJobOutput(d.job);
    } catch {}
  });
  es.addEventListener("vault", () => {
    if (state.vault.open) void loadAndRenderVault(false);
  });
}

function saveCache(view) { try { localStorage.setItem(CACHE_KEY, JSON.stringify(view)); } catch {} }
function saveChannelsCache() {
  clearTimeout(state.saveChTimer);
  state.saveChTimer = setTimeout(() => {
    try {
      const slim = {};
      for (const [k, ch] of Object.entries(state.channels)) {
        if (!ch || typeof ch !== "object") continue;
        slim[k] = { ...ch, liveStream: null, messages: Array.isArray(ch.messages) ? ch.messages.slice(-45) : [] };
      }
      localStorage.setItem(CHANNELS_CACHE_KEY, JSON.stringify(slim));
    } catch {}
  }, 350);
}

function synthesizeFallbackChannel(key) {
  const t = (state.view?.targets || []).find((x) => x.key === key);
  const ls = state.liveStreams[key] || null;
  if (!t) {
    return { key, name: key, short: key, desc: "", mode: "agy_relay", readonly: false, model: "", status: "online", lastActive: null, typing: Boolean(ls?.active), progress: ls?.statusText || "", startedAt: ls?.startedAt || null, liveStream: ls, messages: [] };
  }
  return {
    key: t.key, name: t.name, short: t.short, desc: t.desc, mode: t.mode,
    readonly: Boolean(t.readonly), machine: t.machine, model: ls?.model || t.model || "",
    status: t.status || "online", lastActive: t.lastAt || null,
    typing: Boolean(ls?.active || t.typing), progress: ls?.statusText || t.progress || "",
    startedAt: ls?.startedAt || t.startedAt || null, liveStream: ls, messages: [],
  };
}

function loadCache() {
  try {
    const rawCh = localStorage.getItem(CHANNELS_CACHE_KEY);
    if (rawCh) {
      const parsedCh = JSON.parse(rawCh);
      if (parsedCh && typeof parsedCh === "object") state.channels = parsedCh;
    }
  } catch {}
  try {
    const rawDg = localStorage.getItem(DIGEST_CACHE_KEY);
    if (rawDg) {
      const parsedDg = JSON.parse(rawDg);
      if (parsedDg?.digest) state.sharedDigestCache = parsedDg;
    }
  } catch {}
  try {
    const rawTk = localStorage.getItem(TOKEN_ANALYTICS_CACHE_KEY);
    if (rawTk) {
      const parsedTk = JSON.parse(rawTk);
      if (parsedTk?.analytics) state.tokHub.payload = parsedTk;
    }
  } catch {}
  try {
    const raw = localStorage.getItem(CACHE_KEY);
    if (raw) {
      const v = JSON.parse(raw);
      if (v && v.health) { state.view = v; render(); }
    }
  } catch {}
  if (state.channels[state.activeTarget] || state.view) {
    state.channelData = state.channels[state.activeTarget] || synthesizeFallbackChannel(state.activeTarget);
    renderChatHeader();
    renderMessages(true);
    scheduleIdlePanePrewarm();
  }
}

async function loadView() {
  try {
    const r = await api("/api/view", { headers: state.etag ? { "if-none-match": state.etag } : {} });
    if (r) {
      state.view = r.data;
      state.etag = r.etag || "";
      saveCache(r.data);
      render();
      if (r.data?.sharedDigestMeta?.asOf && r.data.sharedDigestMeta.asOf !== state.sharedDigestCache?.digest?.asOf) {
        void refreshSharedDigestSilently(true);
      }
    }
  } catch {
    if (!state.view) $("status").querySelector(".txt").textContent = "连不上";
  }
}

async function loadAllChannels(fresh = false) {
  try {
    const url = fresh ? "/api/channels?fresh=1" : "/api/channels";
    const headers = !fresh && state.channelsEtag ? { "if-none-match": state.channelsEtag } : {};
    const r = await api(url, { headers });
    if (!r || !r.data?.channels) return;
    state.channelsEtag = r.etag || "";
    state.channelsLoadedAt = Date.now();
    for (const [k, ch] of Object.entries(r.data.channels)) {
      state.channels[k] = ch;
      if (ch.liveStream && ch.liveStream.active) state.liveStreams[k] = ch.liveStream;
      else if (!ch.typing) delete state.liveStreams[k];
    }
    saveChannelsCache();
    if (!(state.activeTarget === "butler" && state.legacyThreadId) && state.channels[state.activeTarget]) {
      const hadData = Boolean(state.channelData?.messages?.length);
      state.channelData = state.channels[state.activeTarget];
      markActiveTargetRead();
      renderChatHeader();
      renderMessages(!hadData);
    }
    state.secSigs.rail = "";
    renderWorkspaceRail();
    scheduleIdlePanePrewarm();
  } catch {}
}

// 空闲帧后台逐个预渲染全部主控面板 DOM，做到首次点击也是 0ms 原生秒切！
function scheduleIdlePanePrewarm() {
  clearTimeout(state.idlePrewarmTimer);
  const keys = Object.keys(state.channels).filter((k) => k !== state.activeTarget);
  let idx = 0;
  const step = () => {
    if (idx >= keys.length) return;
    const k = keys[idx++];
    const ch = state.channels[k];
    if (ch && Array.isArray(ch.messages)) {
      renderPaneDom(k, ch);
    }
    state.idlePrewarmTimer = setTimeout(step, 24);
  };
  state.idlePrewarmTimer = setTimeout(step, 60);
}

// ---------- 渲染主视图（脏签名门控 + 隐藏栏位空闲帧预热） ----------
function renderDashboardPanels(v) {
  const sigAlerts = JSON.stringify(v.health?.alerts || []);
  if (state.secSigs.alerts !== sigAlerts) { state.secSigs.alerts = sigAlerts; renderAlerts(v.health.alerts || []); }

  const sigAsks = JSON.stringify(v.asks || []);
  if (state.secSigs.asks !== sigAsks) { state.secSigs.asks = sigAsks; renderAsks(v.asks || []); }

  const sigDoing = `${state.showAllCampaigns}:${Math.floor(Date.now() / 30000)}:${JSON.stringify([v.doing, v.campaigns, v.counts, v.workMeta])}`;
  if (state.secSigs.doing !== sigDoing) { state.secSigs.doing = sigDoing; renderDoingAndCampaigns(v.doing || [], v.campaigns || [], v.counts || {}, v.workMeta || null); }

  const sigDone = `${state.showAllDone}:${JSON.stringify(v.done || [])}`;
  if (state.secSigs.done !== sigDone) { state.secSigs.done = sigDone; renderDone(v.done || []); }

  const sigFleet = JSON.stringify(v.fleet || null);
  if (state.secSigs.fleet !== sigFleet) { state.secSigs.fleet = sigFleet; renderFleet(v.fleet); }

  const sigQuota = JSON.stringify(v.health?.quota || null);
  if (state.secSigs.quota !== sigQuota) {
    state.secSigs.quota = sigQuota;
    if (v.health?.quota) state.arena.quota = v.health.quota;
    renderQuota(v.health.quota);
    if (state.arena.open) renderArenaModal();
  }

  const sigTokens = JSON.stringify(v.tokens || null);
  if (state.secSigs.tokens !== sigTokens) { state.secSigs.tokens = sigTokens; renderTokenReport(v.tokens); }

  const sigHealth = `${v.at || ""}:${JSON.stringify(v.health?.channels || [])}`;
  if (state.secSigs.health !== sigHealth) { state.secSigs.health = sigHealth; renderHealth(v.health, v.at); }
}

function render() {
  const v = state.view; if (!v) return;
  const lv = v.health.level;
  $("status").querySelector(".dot").className = `dot ${lv}`;
  $("status").querySelector(".txt").textContent = lv === "ok" ? "一切正常" : lv === "act" ? "需要处理" : "有提醒";

  renderPendingLogins(v.pendingLogins || []);
  if (isDashboardVisible()) {
    state.deferredDashboardDirty = false;
    renderDashboardPanels(v);
  } else {
    state.deferredDashboardDirty = true;
    const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 180));
    idle(() => { if (state.deferredDashboardDirty && state.view) flushDeferredDashboard(); });
  }

  renderTargetBar();
  renderWorkspaceRail();
  renderTopicStrip();
  updateBadges();

  if (!state.channelData) {
    state.channelData = state.channels[state.activeTarget] || synthesizeFallbackChannel(state.activeTarget);
    renderChatHeader();
    renderMessages(true);
  }
}

function updateBadges() {
  const v = state.view; if (!v) return;
  const askN = (v.asks || []).length;
  const bw = $("badge-work");
  bw.hidden = !askN; bw.textContent = askN > 9 ? "9+" : String(askN);

  const unreadTargets = (v.targets || []).filter((t) => isUnread(`target:${t.key}`, t.lastId, t.lastFrom)).length;
  const unreadButler = (v.chats || []).filter((c) => c.last && isUnread(`chat:${c.id}`, c.last.id, c.last.from)).length;
  const chatN = Math.max(unreadTargets, unreadButler);
  const bc = $("badge-chat");
  bc.hidden = !chatN; bc.textContent = chatN > 9 ? "9+" : String(chatN);

  const actN = (v.health.alerts || []).filter((a) => a.level === "act").length;
  const bs = $("badge-status");
  bs.hidden = !actN; bs.textContent = String(actN);
}

// ---------- 专注工作台左侧 Rail ----------
function updateTargetSelectionUI() {
  const cur = !state.legacyThreadId ? state.activeTarget : "";
  document.querySelectorAll("#rail-targets .rail-item").forEach((btn) => {
    const k = btn.dataset.targetKey;
    btn.classList.toggle("active", k === cur);
    const t = (state.view?.targets || []).find((x) => x.key === k);
    const dot = btn.querySelector(".unread-dot");
    if (t && dot && !isUnread(`target:${k}`, t.lastId, t.lastFrom)) dot.remove();
  });
  document.querySelectorAll("#target-bar .target-pill").forEach((btn) => {
    const k = btn.dataset.targetKey;
    btn.classList.toggle("active", k === cur);
    const t = (state.view?.targets || []).find((x) => x.key === k);
    const dot = btn.querySelector(".unread-dot");
    if (t && dot && !isUnread(`target:${k}`, t.lastId, t.lastFrom)) dot.remove();
  });
  const sel = document.querySelector("#target-bar .target-more");
  if (sel) {
    const isExtra = [...sel.options].some((o) => o.value && o.value === cur);
    sel.classList.toggle("active", isExtra);
    sel.value = isExtra ? cur : "";
  }
}

function renderWorkspaceRail() {
  const v = state.view; if (!v) return;
  const listEl = $("rail-targets");
  if (!listEl) return;

  const railSig = JSON.stringify([
    state.activeTarget, state.legacyThreadId, state.timelineExpanded,
    v.read, v.targets, Object.keys(state.liveStreams).map((k) => [k, state.liveStreams[k]?.statusText, state.liveStreams[k]?.active]),
    v.sharedDigestMeta, v.sharedCoverage, (v.sharedTimeline || []).length, (v.sharedTimeline || []).slice(-1)[0]?.ts,
    (v.asks || []).length, v.fleet?.machines?.map((m) => m.status), v.tokens?.todayTotal,
  ]);
  if (state.secSigs.rail === railSig) return;
  state.secSigs.rail = railSig;

  listEl.replaceChildren();
  let pIdx = 0;
  for (const t of (v.targets || [])) {
    const ls = state.liveStreams[t.key];
    const isLive = Boolean(ls?.active || t.typing);
    const unread = isUnread(`target:${t.key}`, t.lastId, t.lastFrom);
    const active = state.activeTarget === t.key && !state.legacyThreadId;
    const prevTxt = isLive
      ? `● ${ls?.statusText || t.progress || "正在执行…"}`
      : (t.preview || (t.readonly ? "本机只读同步" : "在线待命"));
    const kbdIdx = t.primary !== false && pIdx < 5 ? ++pIdx : 0;

    listEl.append(el("button", {
      class: `rail-item ${active ? "active" : ""}`,
      "data-target-key": t.key,
      type: "button",
      title: kbdIdx ? `${t.name}（快捷键 Alt+${kbdIdx}）` : t.name,
      onclick: () => switchTarget(t.key),
    },
      el("div", { class: "rail-item-top" },
        el("span", { class: `dot ${isLive ? "online" : (t.status || "offline")}` }),
        el("span", { class: "rail-item-name" }, t.short || t.name),
        unread ? el("span", { class: "unread-dot" }) : null,
        kbdIdx ? el("span", { class: "rail-item-kbd" }, `⌥${kbdIdx}`) : null,
        el("span", { class: "rail-item-time" }, isLive ? "运行中" : (t.lastAt ? ago(t.lastAt) : ""))),
      el("div", { class: "rail-item-model" }, t.model || t.desc || ""),
      el("div", { class: `rail-item-prev ${isLive ? "is-live" : ""}` }, prevTxt)));
  }

  // 全主控智能摘要元信息与动态覆盖数
  const cov = v.sharedCoverage || {};
  const dgm = v.sharedDigestMeta || {};
  const chatCnt = cov.totalChats || dgm.totalChats || 0;
  const tlTitle = $("rail-timeline-title");
  if (tlTitle) {
    tlTitle.textContent = chatCnt ? `会话动态（${chatCnt} 路）` : "会话动态";
  }
  // 跨主控时间线（来自 ~/shared-chats/RECENT_TIMELINE.md）
  const tlBox = $("rail-timeline");
  tlBox.replaceChildren();
  tlBox.classList.toggle("is-expanded", state.timelineExpanded);
  const items = (v.sharedTimeline || []).slice().reverse();
  const shown = state.timelineExpanded ? items.slice(0, 24) : items.slice(0, 6);
  if (!shown.length) {
    tlBox.append(el("p", { class: "empty" }, "等待会话动态同步…"));
  } else {
    for (const it of shown) {
      tlBox.append(el("button", {
        class: "tl-item", type: "button",
        title: "点击引用这条跨主控动态到输入框",
        onclick: () => askInChat(`[${it.slug}] ${it.who}`, `同步自全主控时间线 [${it.slug} · ${clock(it.ts)} · ${it.who}]：${it.text}`),
      },
        el("div", { class: "tl-meta" },
          el("span", { class: "tl-slug" }, `${it.slug} · ${it.who}`),
          el("span", {}, clock(it.ts))),
        el("div", { class: "tl-txt" }, it.text)));
    }
  }
  $("rail-timeline-toggle").textContent = state.timelineExpanded ? "显示较少" : `查看更多 (${items.length})`;

  // 底部迷你盘面摘要
  $("rail-asks-n").textContent = String((v.asks || []).length);
  const machines = v.fleet?.machines || [];
  const onN = machines.filter((m) => m.status === "online" || m.status === "idle").length;
  $("rail-fleet-n").textContent = machines.length ? `${onN}/${machines.length}` : "—";
  $("rail-tok-n").textContent = v.tokens?.todayTotal != null ? `今日 ${fmtTok(v.tokens.todayTotal)}` : "";
}

function renderPendingLogins(list) {
  const box = $("pending-logins");
  box.replaceChildren();
  box.hidden = !list || !list.length;
  for (const item of (list || [])) {
    const approveBtn = el("button", { class: "primary", type: "button" }, "✓ 批准登录");
    const rejectBtn = el("button", { class: "ghost", type: "button" }, "拒绝");
    const decide = async (action) => {
      approveBtn.disabled = true; rejectBtn.disabled = true;
      try {
        const r = await api(`/api/login-requests/${encodeURIComponent(item.id)}/decide`, { body: { action } });
        toast(r.data.text || (action === "approve" ? "已批准" : "已拒绝"));
        loadView();
      } catch (e) { toast(e.message); approveBtn.disabled = false; rejectBtn.disabled = false; }
    };
    approveBtn.onclick = () => decide("approve");
    rejectBtn.onclick = () => decide("reject");
    box.append(el("div", { class: "pending-item" },
      el("div", { class: "pending-info" },
        el("span", {}, "🔐 新设备请求登录："),
        el("strong", {}, item.deviceLabel),
        el("span", { class: "pending-code" }, item.code)),
      el("div", { class: "pending-btns" }, rejectBtn, approveBtn)));
  }
}

function renderAlerts(alerts) {
  const al = $("alerts");
  al.replaceChildren();
  al.hidden = !alerts.length;
  for (const a of alerts) {
    al.append(el("div", { class: `alert ${a.level}` },
      el("h3", {}, a.title),
      el("p", {}, a.body),
      a.command ? el("div", { class: "cmd" },
        el("code", {}, a.command),
        el("button", { class: "ghost", type: "button", onclick: () => copyText(a.command, "命令已复制") }, "复制")) : null));
  }
}

function renderAsks(asks) {
  $("asks-count").textContent = asks.length || "";
  const box = $("asks");
  const keep = new Set(asks.map((a) => a.id));
  for (const n of [...box.children]) if (!keep.has(n.dataset.id) || !n.classList.contains("busy")) n.remove();
  if (!asks.length) { box.replaceChildren(el("p", { class: "empty" }, "现在没有要你拍板的事。")); return; }
  [...box.querySelectorAll(".empty")].forEach((n) => n.remove());
  for (const a of asks) {
    if (box.querySelector(`[data-id="${a.id}"]`)) continue;
    box.append(askCard(a));
  }
  const want = location.hash.match(/^#ask-(.+)$/);
  if (want) {
    const n = box.querySelector(`[data-id="${want[1]}"]`);
    if (n) { n.scrollIntoView({ block: "center" }); n.classList.add("flash"); history.replaceState(null, "", "/"); }
  }
}

function askCard(a) {
  const card = el("article", { class: "ask", "data-id": a.id, id: `ask-${a.id}` });
  const confirm = el("div", { class: "confirm", hidden: true });
  const note = el("textarea", { rows: 2, placeholder: "补充说明（可不写）", maxlength: 4000 });
  let choice = "";
  const go = el("button", { class: "primary", type: "button" }, "确定");
  const cancel = el("button", { class: "ghost", type: "button" }, "取消");
  const reset = () => { choice = ""; confirm.hidden = true; card.classList.remove("busy"); card.querySelectorAll(".opt").forEach((o) => o.classList.remove("chosen")); };
  cancel.onclick = reset;
  go.onclick = async () => {
    go.disabled = true;
    try {
      await api(`/api/asks/${a.id}`, { body: { choice, text: note.value } });
      card.replaceChildren(el("p", { class: "q" }, "已转达"), el("p", { class: "why" }, `你选了「${choice || "见补充说明"}」，团队会接着推进。`));
      setTimeout(loadView, 1200);
    } catch (e) { toast(e.message); go.disabled = false; }
  };
  const pick = (opt, btn) => {
    choice = opt; card.classList.add("busy");
    card.querySelectorAll(".opt").forEach((o) => o.classList.remove("chosen")); btn?.classList.add("chosen");
    confirm.hidden = false; go.textContent = opt ? `确定：${opt}` : "发送";
    note.placeholder = opt ? "想补充的话（可不写）" : "说说你的想法";
    if (!opt) note.focus();
  };
  const opts = el("div", { class: "options" });
  a.options.forEach((o, i) => {
    const b = el("button", { class: "opt", type: "button" }, el("span", {}, o), i === a.recommend ? el("span", { class: "tag" }, "推荐") : null);
    b.onclick = () => pick(o, b);
    opts.append(b);
  });
  const other = el("button", { class: "opt", type: "button" }, el("span", {}, a.options.length ? "我有别的想法…" : "写下你的决定…"));
  other.onclick = () => pick("", other);
  opts.append(other);
  confirm.append(note, el("div", { class: "row" }, cancel, go));
  card.append(
    el("p", { class: "q" }, a.q),
    a.why ? el("p", { class: "why" }, a.why) : null,
    el("div", { class: "ask-foot" },
      el("p", { class: "meta" }, `${whoText(a.who)}${a.who.role ? " · " : ""}${ago(a.since)}提出`),
      el("button", { class: "mini-btn", type: "button", onclick: () => askInChat(a.q, `关于待拍板项「${a.q}」${a.identifier ? `（${a.identifier}）` : ""}：`) }, "追问")),
    opts, confirm);
  return card;
}

function renderThumbStrip(images) {
  if (!images || !images.length) return null;
  const strip = el("div", { class: "thumbs" });
  images.forEach((im, idx) => {
    strip.append(el("button", { class: "thumb", type: "button", title: im.alt || "查看大图", onclick: () => openLightbox(images, idx) },
      el("img", { src: im.url, alt: im.alt || "截图", loading: "lazy" })));
  });
  return strip;
}

function formatWorkEstimate(est) {
  if (!est) return { text: "", badge: "", badgeTone: "" };
  const h = est.health || "running";
  if (h === "waiting_boss") return { text: "", badge: "等你确认", badgeTone: "warn" };
  if (h === "standing") return { text: "", badge: "定时值守", badgeTone: "" };
  if (h === "stalled") return { text: "", badge: "疑似卡住", badgeTone: "bad" };

  let rangeTxt = "";
  const now = Date.now();
  if (est.etaHighAtMs && isFinite(est.etaHighAtMs)) {
    const remHigh = Math.round((est.etaHighAtMs - now) / 60e3);
    const remLow = est.etaLowAtMs && isFinite(est.etaLowAtMs) ? Math.max(1, Math.round((est.etaLowAtMs - now) / 60e3)) : null;
    if (remHigh <= 1) {
      rangeTxt = "即将收尾";
    } else if (remLow && remLow < remHigh) {
      rangeTxt = `预计还需 ${remLow}–${remHigh} 分钟`;
    } else {
      rangeTxt = `预计还需约 ${Math.max(2, remHigh)} 分钟`;
    }
  } else if (est.etaMinHigh) {
    rangeTxt = est.etaMinLow && est.etaMinLow < est.etaMinHigh
      ? `预计还需 ${est.etaMinLow}–${est.etaMinHigh} 分钟`
      : `预计还需约 ${est.etaMinHigh} 分钟`;
  }

  if (h === "waiting_external") return { text: rangeTxt, badge: "等外部/锁", badgeTone: "warn" };
  if (h === "in_review") return { text: rangeTxt, badge: "待验收", badgeTone: "info" };
  return { text: rangeTxt, badge: "", badgeTone: "" };
}

function shortEstimatorModel(rawModel) {
  const s = String(rawModel || "");
  if (!s) return "";
  if (/hydrogen/i.test(s)) return "Hydrogen";
  if (/medium|codex/i.test(s)) return "Medium";
  return s.split(/\s+/)[0].slice(0, 18);
}

function renderDoingAndCampaigns(doing, campaigns, counts, workMeta = null) {
  doing = doing.filter((d) => d.state === "running");
  const doingIds = new Set(doing.map((d) => d.id));
  const doingIdents = new Set(doing.map((d) => d.identifier).filter(Boolean));
  const extra = campaigns.filter((c) => !doingIds.has(c.id) && !(c.identifier && doingIdents.has(c.identifier)));
  $("doing-count").textContent = String(doing.length);

  const metaEl = $("doing-meta");
  if (metaEl) {
    const cov = workMeta?.taskCoverage;
    const parts = [];
    if (cov) parts.push(`${cov.checked}/${cov.total} 工位${cov.checked < cov.total ? " · 数据不全" : "已核对"}`);
    if (workMeta?.asOf) parts.push(`${shortEstimatorModel(workMeta.model) || "轻量模型"} 预估`);
    metaEl.textContent = parts.join(" · ");
    metaEl.title = cov ? `Multica 全工位查询：${ago(cov.asOf)}；仅统计真实运行，排队不计。` : "";

  }

  const ul = $("doing"); ul.replaceChildren();
  if (!doing.length) ul.append(el("li", { class: "empty" }, "当前没有正在执行的实时任务。"));
  for (const d of doing) {
    const p = d.progress || { pct: 0, label: "" };
    const estInfo = formatWorkEstimate(d.estimate);
    const fill = el("i"); fill.style.width = `${Math.max(4, p.pct)}%`;
    const stateTitle = "实时执行中";
    const onAsk = () => {
      if (d.targetKey) switchTarget(d.targetKey);
      askInChat(d.title, `关于正在做的「${d.title}」${d.identifier ? `（${d.identifier}）` : ""}：`);
    };
    ul.append(el("li", {},
      el("span", { class: `state ${d.state}`, title: stateTitle }),
      el("div", { class: "work-ttl-wrap" },
        el("span", { class: "ttl" }, d.title),
        estInfo.badge ? el("span", { class: `work-badge ${estInfo.badgeTone}` }, estInfo.badge) : null),
      el("button", { class: "mini-btn", type: "button", onclick: onAsk }, "追问"),
      el("div", { class: "prog", title: p.exact ? "按实际完成项计算" : (d.estimate ? "轻量模型按实时进展估算" : "按当前阶段估算") },
        el("div", { class: "bar" }, fill),
        el("span", { class: "pct" }, `${p.exact ? "" : "约 "}${p.pct}%`)),
      el("span", { class: "by" }, [d.machineName, p.label, estInfo.text, whoText(d.who), timeText(d)].filter(Boolean).join(" · ")),
      d.parent && d.parent.pct != null ? el("span", { class: "by" }, `所属主线「${d.parent.title}」· ${d.parent.pct}%（${d.parent.label}）`) : null));
  }

  const cbox = $("campaigns"); cbox.replaceChildren();
  const campTitle = $("campaigns-title");
  if (campTitle) {
    campTitle.hidden = !extra.length;
    campTitle.textContent = `主线与待办 · ${extra.length} 项（未计入正在做）`;
  }
  const CAMP_LIMIT = 8;
  const allCamp = Boolean(state.showAllCampaigns);
  const visibleCamps = allCamp ? extra : extra.slice(0, CAMP_LIMIT);
  for (const c of visibleCamps) {
    const estInfo = c.queued ? { text: "", badge: "", badgeTone: "" } : formatWorkEstimate(c.estimate);
    const stText = c.queued ? "排队中" : c.status === "in_review" ? "待验收" : c.status === "standing" ? "定时值守" : (estInfo.badge || "待推进");
    const stCls = c.queued ? "standing" : c.status === "standing" ? "standing" : (estInfo.badgeTone ? `tone-${estInfo.badgeTone}` : "standing");
    const onCampAsk = () => {
      if (c.targetKey) switchTarget(c.targetKey);
      askInChat(c.title, `关于主线「${c.title}」${c.identifier ? `（${c.identifier}）` : ""}：`);
    };
    cbox.append(el("div", { class: "camp-card" },
      el("div", { class: "camp-top" },
        el("span", { class: "camp-ttl" }, c.title),
        el("span", { class: `camp-tag ${stCls}` }, stText)),
      el("div", { class: "row" },
        el("span", { class: "note" }, [whoText(c.who), c.progress?.exact ? c.progress.label : "", ago(c.updatedAt)].filter(Boolean).join(" · ")),
        el("button", { class: "mini-btn", type: "button", onclick: onCampAsk }, "追问")),
      renderThumbStrip(c.images)));
  }
  if (extra.length > CAMP_LIMIT) {
    cbox.append(el("button", {
      class: "link",
      type: "button",
      onclick: () => {
        state.showAllCampaigns = !allCamp;
        state.secSigs.doing = "";
        renderDoingAndCampaigns(doing, campaigns, counts, workMeta);
      },
    }, allCamp ? "收起" : `展开全部 ${extra.length} 项推进主线`));
  }

  const parts = [];
  if (counts.todo) parts.push(`${counts.todo} 项待开始`);
  if (counts.review) parts.push(`${counts.review} 项验收中`);
  if (counts.blocked) parts.push(`${counts.blocked} 项等外部条件`);
  if (counts.backlog) parts.push(`${counts.backlog} 项暂缓`);
  $("queue-note").textContent = parts.length ? `队列概览：${parts.join(" · ")}` : "";
}

function renderDone(done) {
  $("done-count").textContent = done.length || "";
  const dn = $("done"); dn.replaceChildren();
  if (!done.length) { dn.append(el("p", { class: "empty" }, "最近 48 小时暂无新完成项。")); return; }
  let last = "", list = null;
  const LIMIT = 6, all = state.showAllDone;
  for (const d of (all ? done : done.slice(0, LIMIT))) {
    const lab = dayLabel(d.at);
    if (lab !== last) { dn.append(el("div", { class: "day" }, lab)); list = el("ul", { class: "list done" }); dn.append(list); last = lab; }
    list.append(el("li", {},
      el("span", { class: "state" }),
      el("span", { class: "ttl" }, d.title),
      el("button", { class: "mini-btn", type: "button", onclick: () => askInChat(d.title, `关于刚完成的「${d.title}」：`) }, "追问"),
      el("span", { class: "by" }, `${d.who.role || ""}${d.who.role ? " · " : ""}${clock(d.at)}`),
      renderThumbStrip(d.images)));
  }
  if (done.length > LIMIT) {
    dn.append(el("button", { class: "link", type: "button", onclick: () => { state.showAllDone = !all; state.secSigs.done = ""; renderDone(done); } },
      all ? "收起" : `展开全部 ${done.length} 件`));
  }
}

// ---------- 7 机全家桶 / 额度 / Token / 通道与设备 ----------
function renderFleet(fleet) {
  const box = $("fleet"); box.replaceChildren();
  const list = fleet?.machines || [];
  const onlineN = list.filter((m) => m.status === "online" || m.status === "idle").length;
  $("fleet-count").textContent = list.length ? `${onlineN}/${list.length}` : "";
  $("fleet-asof").textContent = fleet?.asOf ? ago(fleet.asOf) : "等待本机同步";
  for (const m of list) {
    const st = m.status || "unknown";
    box.append(el("div", { class: `fleet-tile ${st}`, title: `${m.name} · ${m.role || ""}\n${m.note || ""}` },
      el("div", { class: "fleet-top" },
        el("span", { class: `dot ${st}` }),
        el("span", { class: "fleet-name" }, m.name)),
      el("div", { class: "fleet-meta" }, m.role || m.os || ""),
      el("div", { class: "fleet-note" }, m.note || (st === "online" ? "在线" : st === "offline" ? "离线" : "等待同步"))));
  }
}

function quotaTone(ch) {
  if (ch.level === "exhausted" || ch.level === "error" || ch.level === "gate") return "exhausted";
  if (ch.level === "fast" || ch.level === "overspeed") return "fast";
  if (ch.level === "underuse") return "underuse";
  return "ok";
}
function loginLabel(login) {
  if (login === "desktop") return ["桌面版已登录", "desktop"];
  if (login === "blocked" || login === "signed_out") return ["要重新登录", "blocked"];
  if (login === "ok") return ["已登录", "ok"];
  return null;
}
function buildTrack(usedPct, tone, pacePct) {
  const fill = el("i", { class: `qfill ${tone}` });
  fill.style.width = `${Math.max(0, Math.min(100, usedPct))}%`;
  let pace = null;
  if (pacePct != null && isFinite(pacePct) && pacePct > 0 && pacePct < 100) {
    pace = el("span", { class: "qpace", title: `当前周期已过约 ${Math.round(pacePct)}%` });
    pace.style.left = `${Math.max(1, Math.min(99, pacePct))}%`;
  }
  return el("div", { class: "qtrack" }, fill, pace);
}
function bindQuotaDetails(node, key) {
  node.dataset.key = key;
  if (state.openQuota[key]) node.open = true;
  node.addEventListener("toggle", () => { state.openQuota[key] = node.open; });
}
function quotaRow(ch) {
  const used = ch.used_pct;
  const login = loginLabel(ch.login);
  const detail = ch.detail || "";
  const reset = ch.reset && !detail.includes("重置")
    ? (String(ch.group || "").includes("每月") ? ` · 下次 ${ch.reset}` : ` · 重置 ${ch.reset}`)
    : "";
  const paceTxt = ch.pace_pct != null ? ` / 进度 ${Math.round(ch.pace_pct)}%` : "";
  const row = el("div", { class: "qrow" },
    el("div", { class: "qtop" },
      el("div", { class: "qname" }, ch.name,
        ch.group ? el("span", { class: "qsub" }, ` · ${ch.group}`) : null,
        login ? el("span", { class: `login ${login[1]}` }, login[0]) : null),
      el("div", { class: "qpct" }, used == null ? "—" : `${Math.round(used)}%`)),
    used == null ? null : buildTrack(used, quotaTone(ch), ch.pace_pct),
    detail || reset || paceTxt ? el("div", { class: "qsub" }, `${detail}${reset}${paceTxt && !detail.includes("周期过去") ? ` · 时间${paceTxt.slice(3)}` : ""}`) : null);
  if (Array.isArray(ch.items) && ch.items.length) {
    const box = el("div");
    for (const item of ch.items) box.append(quotaRow(item));
    const details = el("details", { class: "qitems" }, el("summary", {}, "各池详情"), box);
    row.append(details);
    bindQuotaDetails(details, `${ch.id || ch.name}-items`);
  }
  return row;
}
function poolHours(item) { return item.window === "weekly" ? 168 : item.window === "5h" ? 5 : null; }
function weightedUsed(items) {
  let num = 0, den = 0;
  for (const it of items) { const h = poolHours(it); if (h == null || it.used_pct == null) continue; num += Number(it.used_pct) * h; den += h; }
  return den ? num / den : null;
}
function agyQuota(ch) {
  const items = Array.isArray(ch.items) ? ch.items : [];
  const byName = new Map();
  for (const it of items) { const k = it.name || "额度"; if (!byName.has(k)) byName.set(k, []); byName.get(k).push(it); }
  const families = [];
  for (const [name, group] of byName) {
    const used = weightedUsed(group);
    if (used == null) return quotaRow(ch);
    const weeklyItem = group.find((g) => g.window === "weekly");
    families.push({ name, used, pace: weeklyItem?.pace_pct ?? null });
  }
  if (!families.length) return quotaRow(ch);
  const login = loginLabel(ch.login);
  const row = el("div", { class: "qrow" },
    el("div", { class: "qtop" },
      el("div", { class: "qname" }, ch.name, el("span", { class: "qsub" }, " · 按窗口加权"),
        login ? el("span", { class: `login ${login[1]}` }, login[0]) : null)));
  for (const fam of families) {
    const tone = fam.used >= 100 ? "exhausted" : fam.used >= 95 ? "fast" : "ok";
    row.append(el("div", { class: "qfamily" },
      el("div", { class: "qtop" }, el("div", { class: "qname" }, fam.name), el("div", { class: "qpct" }, `${Math.round(fam.used)}%`)),
      buildTrack(fam.used, tone, fam.pace)));
  }
  const box = el("div");
  for (const it of items) box.append(quotaRow(it));
  const details = el("details", { class: "qitems" }, el("summary", {}, "各池详情"), box);
  row.append(details);
  bindQuotaDetails(details, ch.id || "agy");
  return row;
}
function renderQuota(quota) {
  const box = $("quota"); box.replaceChildren();
  if (!quota || !quota.rows || !quota.rows.length) {
    box.append(el("p", { class: "empty" }, "暂未收到额度数据。"));
    $("quota-asof").textContent = "";
    return;
  }
  for (const ch of quota.rows) box.append(ch.id === "agy" ? agyQuota(ch) : quotaRow(ch));
  $("quota-asof").textContent = quota.asOf ? `更新于 ${quota.asOf}` : "";
}

function renderTokenReport(tok) {
  const box = $("token-report"); box.replaceChildren();
  if (!tok) { box.append(el("p", { class: "empty" }, "等待本机汇总同步…")); return; }
  $("token-asof").textContent = tok.asOf ? ago(tok.asOf) : "";
  const gh = tok.github || {};
  const ghVal = gh.usedUsd != null ? `$${gh.usedUsd} / $${gh.budgetUsd || 50}` : "—";
  const ghSub = gh.note || (gh.selfHostedRuns != null ? `Studio 自托管 ${gh.selfHostedRuns} 次` : "GitHub Actions 本月");
  const todaySub = tok.todayOutput != null ? `输出 ${fmtTok(tok.todayOutput)} · 缓存 ${fmtTok(tok.todayCacheRead)}` : "各端实时汇总";

  box.append(el("div", { class: "tok-stats" },
    el("div", { class: "tok-stat" },
      el("div", { class: "tok-stat-lbl" }, "今日消耗"),
      el("div", { class: "tok-stat-val" }, fmtTok(tok.todayTotal)),
      el("div", { class: "tok-stat-sub" }, todaySub)),
    el("div", { class: "tok-stat" },
      el("div", { class: "tok-stat-lbl" }, "近 7 天"),
      el("div", { class: "tok-stat-val" }, fmtTok(tok.weekTotal)),
      el("div", { class: "tok-stat-sub" }, "按本机日志估算")),
    el("div", { class: "tok-stat" },
      el("div", { class: "tok-stat-lbl" }, "Actions 本月"),
      el("div", { class: "tok-stat-val" }, ghVal),
      el("div", { class: "tok-stat-sub" }, ghSub))));

  if (tok.byPlatform && tok.byPlatform.length) {
    const maxVal = Math.max(...tok.byPlatform.map((p) => Number(p.tokens || 0)), 1);
    const bars = el("div", { class: "tok-bars" });
    for (const p of tok.byPlatform.slice(0, 5)) {
      const pct = Math.max(3, Math.round((Number(p.tokens || 0) / maxVal) * 100));
      const fill = el("i", { class: `tok-fill ${String(p.key || "").toLowerCase()}` });
      fill.style.width = `${pct}%`;
      bars.append(el("div", { class: "tok-row" },
        el("div", { class: "tok-row-top" },
          el("span", { class: "tok-row-name" }, p.name),
          el("span", { class: "tok-row-num" }, `${fmtTok(p.tokens)}${p.sharePct != null ? ` (${p.sharePct}%)` : ""}`)),
        el("div", { class: "tok-track" }, fill)));
    }
    box.append(bars);
  }

  const hasMore = (tok.byMachine && tok.byMachine.length) || tok.apiSpend;
  if (hasMore) {
    const ul = el("ul", { class: "tok-machine-list" });
    for (const m of (tok.byMachine || [])) {
      ul.append(el("li", {}, el("span", {}, m.name), el("strong", {}, `今日 ${fmtTok(m.today)} · 7日 ${fmtTok(m.week)}`)));
    }
    box.append(el("details", { class: "tok-more" },
      el("summary", {}, "按机器与 API 花费明细"),
      tok.byMachine?.length ? ul : null,
      tok.apiSpend ? el("p", { class: "note" }, tok.apiSpend) : null));
  }
  if (tok.note) box.append(el("p", { class: "note" }, tok.note));
  const spanHint = tok.allTimeTotal ? `（全历史 ${tok.allTimeDays || "—"} 天累计 ${fmtTok(tok.allTimeTotal)}）` : "";
  box.append(el("button", {
    class: "tok-open-btn",
    type: "button",
    onclick: () => openTokenHub(),
  }, `查看用量明细${spanHint}`));
}

// ---------- 用量统计弹层 + 项目管理 ----------
const VENDOR_PALETTE = {
  google: { name: "Google (Gemini)", color: "#3D7DB8" },
  anthropic: { name: "Anthropic (Claude)", color: "#C87B4A" },
  openai: { name: "OpenAI (Codex/GPT)", color: "#2E9164" },
  xai: { name: "xAI (Grok)", color: "#8B6BB8" },
  minimax: { name: "MiniMax (M4)", color: "#D9822B" },
  codebuddy: { name: "CodeBuddy / 国产", color: "#D49B35" },
  other: { name: "其他模型", color: "#7B7A75" },
};

function fmtUsd(n) {
  const v = Number(n || 0);
  if (!isFinite(v) || v <= 0) return "$0";
  if (v >= 1000) return "$" + v.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (v >= 10) return "$" + v.toFixed(1);
  return "$" + v.toFixed(2);
}

function getProjectMetaMap() {
  const list = state.tokHub.payload?.projects || state.view?.projects || [];
  const mp = new Map();
  const fallback = [
    ["orbitapp", "OrbitApp", "#3D7DB8", true],
    ["butler-fleet", "Butler 底座", "#D7B68A", true],
    ["data-desk", "数据分析", "#2E9164", true],
    ["learning-coach", "StudyApp", "#E07A5F", false],
    ["writing-lab", "写作实验室", "#C87B4A", false],
    ["investing", "投研分析", "#8B6BB8", false],
    ["other", "早期归档与通用", "#7B7A75", false],
  ];
  for (const [id, name, color, pinned] of fallback) mp.set(id, { id, name, color, pinned, archived: false });
  for (const p of list) {
    if (p?.id) mp.set(p.id, { ...mp.get(p.id), ...p });
  }
  return mp;
}

async function refreshTokenAnalyticsSilently(force = false) {
  if (!force && state.tokHub.payload?.analytics && Date.now() - state.tokHub.fetchedAt < 35000) {
    return state.tokHub.payload;
  }
  try {
    const r = await api("/api/token-analytics");
    if (r?.data) {
      state.tokHub.payload = r.data;
      state.tokHub.fetchedAt = Date.now();
      try { localStorage.setItem(TOKEN_ANALYTICS_CACHE_KEY, JSON.stringify(r.data)); } catch {}
      if (state.tokHub.open) renderTokenHub();
    }
    return state.tokHub.payload;
  } catch {
    return state.tokHub.payload;
  }
}

async function openTokenHub(initialTab = null) {
  if (typeof initialTab === "string") state.tokHub.tab = initialTab;
  state.tokHub.open = true;
  $("token-modal").hidden = false;
  if (state.tokHub.payload?.analytics) {
    renderTokenHub();
    if (Date.now() - state.tokHub.fetchedAt > 25000) void refreshTokenAnalyticsSilently(true);
  } else {
    $("tok-detail-body").replaceChildren(el("p", { class: "empty" }, "正在加载全历史时序账本…"));
    await refreshTokenAnalyticsSilently(true);
    renderTokenHub();
  }
}

function closeTokenHub() {
  state.tokHub.open = false;
  $("token-modal").hidden = true;
}

function isoWeekBucket(dayStr) {
  const dt = new Date(dayStr + "T00:00:00Z");
  if (isNaN(dt)) return dayStr;
  const dow = (dt.getUTCDay() + 6) % 7; // Mon=0..Sun=6
  dt.setUTCDate(dt.getUTCDate() - dow);
  return dt.toISOString().slice(0, 10);
}

function bucketOfDay(dayStr, gran) {
  if (gran === "month") return dayStr.slice(0, 7);
  if (gran === "week") return isoWeekBucket(dayStr);
  return dayStr;
}

function computeDateWindow(daysList) {
  const th = state.tokHub;
  const maxDay = daysList[daysList.length - 1] || new Date().toISOString().slice(0, 10);
  const minDay = daysList[0] || maxDay;
  if (th.range === "custom" && (th.from || th.to)) {
    return { start: th.from || minDay, end: th.to || maxDay };
  }
  if (th.range === "all") return { start: minDay, end: maxDay };
  const spanMap = { "72h": 3, "7d": 6, "30d": 29, "90d": 89 };
  const nDays = spanMap[th.range] ?? 29;
  const endDt = new Date(maxDay + "T00:00:00Z");
  endDt.setUTCDate(endDt.getUTCDate() - nDays);
  const start = endDt.toISOString().slice(0, 10);
  return { start: start < minDay ? minDay : start, end: maxDay };
}

function renderProjectManager() {
  const box = $("tok-proj-mgr");
  if (!box) return;
  box.hidden = !state.tokHub.projMgrOpen;
  if (!state.tokHub.projMgrOpen) return;
  box.replaceChildren();

  const list = state.tokHub.payload?.projects || state.view?.projects || [...getProjectMetaMap().values()];
  const rowWrap = el("div", { class: "tok-proj-list" });
  for (const p of list) {
    const pinBtn = el("button", {
      class: "mini-btn",
      type: "button",
      title: "置顶项目",
      onclick: async () => {
        try {
          const r = await api("/api/projects", { body: { action: "pin_top", id: p.id } });
          if (state.tokHub.payload) state.tokHub.payload.projects = r.data.projects;
          if (state.view) state.view.projects = r.data.projects.filter((x) => !x.archived);
          toast(`已将「${p.name}」置顶`);
          renderTokenHub();
        } catch (e) { toast(e.message); }
      },
    }, p.pinned ? "★ 已置顶" : "☆ 置顶");

    const renBtn = el("button", {
      class: "mini-btn",
      type: "button",
      onclick: async () => {
        const next = prompt("修改项目显示名称：", p.name);
        if (!next || !next.trim()) return;
        try {
          const r = await api("/api/projects", { body: { action: "upsert", id: p.id, name: next.trim() } });
          if (state.tokHub.payload) state.tokHub.payload.projects = r.data.projects;
          if (state.view) state.view.projects = r.data.projects.filter((x) => !x.archived);
          toast(`已更名为「${next.trim()}」`);
          renderTokenHub();
        } catch (e) { toast(e.message); }
      },
    }, "改名");

    const archBtn = el("button", {
      class: "mini-btn",
      type: "button",
      onclick: async () => {
        try {
          const r = await api("/api/projects", { body: { action: "toggle_archive", id: p.id } });
          if (state.tokHub.payload) state.tokHub.payload.projects = r.data.projects;
          if (state.view) state.view.projects = r.data.projects.filter((x) => !x.archived);
          toast(p.archived ? `已恢复「${p.name}」` : `已归档「${p.name}」`);
          renderTokenHub();
        } catch (e) { toast(e.message); }
      },
    }, p.archived ? "恢复" : "归档");

    const dot = el("span", { class: "tok-proj-dot" });
    dot.style.background = p.color || "#3D7DB8";
    rowWrap.append(el("div", { class: `tok-proj-item ${p.pinned ? "is-pinned" : ""} ${p.archived ? "is-archived" : ""}` },
      dot, el("strong", {}, p.name), pinBtn, renBtn, archBtn));
  }

  const nameIn = el("input", { type: "text", placeholder: "新项目名称（如 StudyApp 2.0）", maxlength: 36 });
  const kwIn = el("input", { type: "text", placeholder: "识别关键词（逗号分隔，如 coach, 单词）", maxlength: 100 });
  const colIn = el("input", { type: "color", value: "#E07A5F", title: "选择项目代表色" });
  const addBtn = el("button", {
    class: "primary",
    type: "button",
    onclick: async () => {
      const nm = nameIn.value.trim();
      if (!nm) { toast("请输入项目名称"); return; }
      try {
        const r = await api("/api/projects", { body: { action: "upsert", name: nm, keywords: kwIn.value, color: colIn.value, pinned: true } });
        if (state.tokHub.payload) state.tokHub.payload.projects = r.data.projects;
        if (state.view) state.view.projects = r.data.projects.filter((x) => !x.archived);
        nameIn.value = ""; kwIn.value = "";
        toast(`已新增并置顶主线项目「${nm}」`);
        renderTokenHub();
      } catch (e) { toast(e.message); }
    },
  }, "+ 新增主线项目");

  box.append(
    el("div", { class: "tok-card-sub" }, "管理项目，修改后自动同步。"),
    rowWrap,
    el("div", { class: "tok-proj-add" }, colIn, nameIn, kwIn, addBtn));
}

function renderTokenHub() {
  if (!state.tokHub.open) return;
  const payload = state.tokHub.payload;
  const an = payload?.analytics;
  const summary = payload?.summary || state.view?.tokens || {};
  if (!an || !an.dims || !Array.isArray(an.rows)) {
    $("tok-detail-body").replaceChildren(el("p", { class: "empty" }, "暂未收到持久化账本明细，请等待本机下一分钟同步。"));
    return;
  }

  renderProjectManager();

  const th = state.tokHub;
  const dims = an.dims;
  const projMap = getProjectMetaMap();
  const { start, end } = computeDateWindow(dims.days || []);

  // 同步顶部按钮激活态
  document.querySelectorAll("#tok-range-seg .tok-seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.range === th.range));
  document.querySelectorAll("#tok-gran-seg .tok-seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.gran === th.gran));
  document.querySelectorAll("#tok-metric-seg .tok-seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.metric === (th.metric || "total")));
  document.querySelectorAll("#tok-stack-seg .tok-seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.stack === th.stack));
  document.querySelectorAll("#tok-detail-tabs .tok-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === th.tab));
  $("tok-date-from").value = start;
  $("tok-date-to").value = end;

  $("tok-modal-kicker").textContent = [
    `全历史 ${summary.firstDay || start} ~ ${summary.lastDay || end}（${summary.allTimeDays || dims.days.length} 个活跃日）`,
    `总计 ${fmtTok(summary.allTimeTotal || 0)}`,
    `跨 7 机同会话自动去重`,
  ].join(" · ");

  // 渲染激活筛选胶囊条
  const fBar = $("tok-filters-bar");
  fBar.replaceChildren();
  const chips = [];
  if (th.vendor) chips.push({ label: `厂家：${VENDOR_PALETTE[th.vendor]?.name || th.vendor}`, clear: () => { th.vendor = ""; renderTokenHub(); } });
  if (th.project) chips.push({ label: `项目：${projMap.get(th.project)?.name || th.project}`, clear: () => { th.project = ""; renderTokenHub(); } });
  if (th.machine) {
    const mName = (dims.machines || []).find((x) => x.id === th.machine)?.name || th.machine;
    chips.push({ label: `设备：${mName}`, clear: () => { th.machine = ""; renderTokenHub(); } });
  }
  if (th.bucket) chips.push({ label: `锁定区间：${th.bucket}`, clear: () => { th.bucket = ""; renderTokenHub(); } });
  if (chips.length) {
    fBar.append(el("span", { class: "tok-card-sub" }, "当前下钻过滤："));
    for (const c of chips) fBar.append(el("button", { class: "tok-filter-chip", type: "button", onclick: c.clear }, c.label, " ×"));
    fBar.append(el("button", {
      class: "mini-btn",
      type: "button",
      onclick: () => { th.vendor = ""; th.project = ""; th.machine = ""; th.bucket = ""; renderTokenHub(); },
    }, "清除全部"));
    fBar.hidden = false;
  } else {
    fBar.hidden = true;
  }

  // 过滤立方体行（两组：一组不含 bucket 过滤供时序图高亮，一组含全部过滤供 KPI/饼图/排行榜）
  const baseRows = [];
  const fullRows = [];
  for (const r of an.rows) {
    const day = dims.days[r[0]];
    if (!day || day < start || day > end) continue;
    const vendor = dims.vendors[r[1]];
    const proj = dims.projects[r[4]];
    const mach = dims.machines[r[5]]?.id || "";
    if (th.vendor && vendor !== th.vendor) continue;
    if (th.project && proj !== th.project) continue;
    if (th.machine && mach !== th.machine) continue;
    baseRows.push(r);
    if (th.bucket && bucketOfDay(day, th.gran) !== th.bucket) continue;
    fullRows.push(r);
  }

  // 聚合总览 KPI
  let totCalls = 0, totIn = 0, totCache = 0, totOut = 0, totReas = 0, totUsd = 0;
  const activeDaysSet = new Set();
  for (const r of fullRows) {
    activeDaysSet.add(dims.days[r[0]]);
    totCalls += r[6]; totIn += r[7]; totCache += r[8]; totOut += r[9]; totReas += r[10]; totUsd += (r[11] || 0);
  }
  const totAll = totIn + totCache + totOut;
  const dayCnt = Math.max(1, activeDaysSet.size);
  const cacheHitPct = (totIn + totCache) > 0 ? ((totCache / (totIn + totCache)) * 100).toFixed(1) : "0.0";
  const outSharePct = totAll > 0 ? ((totOut / totAll) * 100).toFixed(2) : "0.00";
  const gh = summary.github || {};

  const kpiBox = $("tok-kpis");
  kpiBox.replaceChildren(
    el("div", { class: "tok-kpi" },
      el("div", { class: "tok-kpi-lbl" }, "会话账本吞吐 Token", el("span", {}, `${dayCnt} 活跃日 · 含历史估算`)),
      el("div", { class: "tok-kpi-val" }, fmtTok(totAll)),
      el("div", { class: "tok-kpi-sub" }, `日均 ${fmtTok(Math.round(totAll / dayCnt))} · 共 ${totCalls.toLocaleString()} 次调用`)),
    el("div", { class: "tok-kpi" },
      el("div", { class: "tok-kpi-lbl" }, "记录的输出（含推理）", el("span", {}, `占比 ${outSharePct}%`)),
      el("div", { class: "tok-kpi-val ok" }, fmtTok(totOut)),
      el("div", { class: "tok-kpi-sub" }, `单次均输出 ${fmtTok(totCalls ? Math.round(totOut / totCalls) : 0)}${totReas ? ` · 含推理 ${fmtTok(totReas)}` : ""}`)),
    el("div", { class: "tok-kpi" },
      el("div", { class: "tok-kpi-lbl" }, "上下文缓存复用率", el("span", {}, "不是额度折算率")),
      el("div", { class: "tok-kpi-val accent" }, `${cacheHitPct}%`),
      el("div", { class: "tok-kpi-sub" }, `读缓存 ${fmtTok(totCache)} · 新输入 ${fmtTok(totIn)}`)),
    el("div", { class: "tok-kpi" },
      el("div", { class: "tok-kpi-lbl" }, "API 牌价参考（估算）", el("span", {}, "非订阅消耗")),
      el("div", { class: "tok-kpi-val" }, fmtUsd(totUsd)),
      el("div", { class: "tok-kpi-sub" }, `按各模型官方 API 牌价折算${gh.usedUsd != null ? ` · Actions $${gh.usedUsd}` : ""}`)));

  renderTokenTimeSeriesSVG(baseRows, an, projMap);
  renderTokenVendorDonut(fullRows, an, payload?.quota);
  renderTokenDetailSection(fullRows, an, projMap, payload);
}

function renderTokenTimeSeriesSVG(baseRows, an, projMap) {
  const th = state.tokHub;
  const metric = th.metric || "total";
  const dims = an.dims;
  const svgWrap = $("tok-ts-svg");
  const legWrap = $("tok-ts-legend");
  const readout = $("tok-hover-readout");
  svgWrap.replaceChildren();
  legWrap.replaceChildren();

  const tsTitle = $("tok-ts-title");
  if (tsTitle) {
    tsTitle.textContent = metric === "output"
      ? "输出 Token 趋势（不含缓存）"
      : metric === "usd"
      ? "API 牌价参考走势（历史估算，非订阅花费）"
      : "时序消耗与净产出趋势";
  }

  // 按粒度（hour / day / week / month）聚合
  const bucketMap = new Map(); // bucketKey -> { val, total, out, cache, inp, usd, parts: Map(seriesKey -> val) }
  const seriesTotals = new Map();
  const estHrUsd = (v, inp, ca, out) => {
    const r = v === "anthropic" ? [6, 0.6, 30] : v === "openai" ? [3, 0.3, 12] : v === "google" ? [1.8, 0.18, 10] : [1.5, 0.15, 6];
    return (inp * r[0] + ca * r[1] + out * r[2]) / 1e6;
  };

  if (th.gran === "hour") {
    for (const hr of (an.hourly72h || [])) {
      const [hb, vendor, , inp, ca, out] = hr;
      if (th.vendor && vendor !== th.vendor) continue;
      const tot = inp + ca + out;
      const usd = estHrUsd(vendor, inp, ca, out);
      const mVal = metric === "output" ? out : metric === "usd" ? usd : tot;
      if (!bucketMap.has(hb)) bucketMap.set(hb, { val: 0, total: 0, out: 0, cache: 0, inp: 0, usd: 0, parts: new Map() });
      const b = bucketMap.get(hb);
      b.val += mVal; b.total += tot; b.out += out; b.cache += ca; b.inp += inp; b.usd += usd;
      if (th.stack === "io" && metric === "total") {
        b.parts.set("out", (b.parts.get("out") || 0) + out);
        b.parts.set("inp", (b.parts.get("inp") || 0) + inp);
        b.parts.set("cache", (b.parts.get("cache") || 0) + ca);
      } else {
        b.parts.set(vendor, (b.parts.get(vendor) || 0) + mVal);
        seriesTotals.set(vendor, (seriesTotals.get(vendor) || 0) + mVal);
      }
    }
  } else {
    for (const r of baseRows) {
      const day = dims.days[r[0]];
      const bk = bucketOfDay(day, th.gran);
      const vendor = dims.vendors[r[1]];
      const proj = dims.projects[r[4]];
      const inp = r[7], ca = r[8], out = r[9], usd = r[11] || 0;
      const tot = inp + ca + out;
      const mVal = metric === "output" ? out : metric === "usd" ? usd : tot;
      if (!bucketMap.has(bk)) bucketMap.set(bk, { val: 0, total: 0, out: 0, cache: 0, inp: 0, usd: 0, parts: new Map() });
      const b = bucketMap.get(bk);
      b.val += mVal; b.total += tot; b.out += out; b.cache += ca; b.inp += inp; b.usd += usd;
      if (th.stack === "io" && metric === "total") {
        b.parts.set("out", (b.parts.get("out") || 0) + out);
        b.parts.set("inp", (b.parts.get("inp") || 0) + inp);
        b.parts.set("cache", (b.parts.get("cache") || 0) + ca);
      } else {
        const sk = th.stack === "project" ? proj : vendor;
        b.parts.set(sk, (b.parts.get(sk) || 0) + mVal);
        seriesTotals.set(sk, (seriesTotals.get(sk) || 0) + mVal);
      }
    }
  }

  const keys = [...bucketMap.keys()].sort();
  if (!keys.length) {
    svgWrap.append(el("p", { class: "empty" }, "所选筛选区间内暂无算力记录。"));
    readout.textContent = "暂无数据";
    return;
  }

  const isIoStack = th.stack === "io" && metric === "total";
  const seriesMeta = (sk) => {
    if (isIoStack) {
      if (sk === "out") return { label: "净输出 (Output)", color: "#42B883" };
      if (sk === "inp") return { label: "新输入 (Input)", color: "#3D7DB8" };
      return { label: "缓存复用 (Cache)", color: "#8B6841" };
    }
    if (th.stack === "project") {
      const pm = projMap.get(sk);
      return { label: pm?.name || sk, color: pm?.color || "#7B7A75" };
    }
    const vm = VENDOR_PALETTE[sk] || VENDOR_PALETTE.other;
    return { label: vm.name, color: vm.color };
  };

  const orderedSeries = isIoStack
    ? ["cache", "inp", "out"]
    : [...seriesTotals.entries()].sort((a, b) => b[1] - a[1]).map((x) => x[0]);

  const W = 760, H = 236, padL = 50, padR = 14, padT = 14, padB = 28;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const maxVal = Math.max(...keys.map((k) => bucketMap.get(k).val), metric === "usd" ? 0.01 : 1);
  const maxOut = Math.max(...keys.map((k) => bucketMap.get(k).out), 1);
  const fmtAxis = (v) => metric === "usd" ? fmtUsd(v) : fmtTok(Math.round(v));

  const stepW = plotW / keys.length;
  const barW = Math.max(3, Math.min(34, stepW * 0.68));
  const labelEvery = Math.max(1, Math.ceil(keys.length / 8));

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((f) => {
    const y = (padT + plotH * (1 - f)).toFixed(1);
    const val = f === 0 ? "0" : fmtAxis(maxVal * f);
    return `<line class="tok-grid-line" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/><text class="tok-axis-txt" x="${padL - 6}" y="${Number(y) + 3.5}" text-anchor="end">${esc(val)}</text>`;
  }).join("");

  const outPoints = [];
  const barsSvg = keys.map((bk, idx) => {
    const b = bucketMap.get(bk);
    const cx = padL + stepW * idx + stepW / 2;
    const x = cx - barW / 2;
    let curY = padT + plotH;
    const rects = [];
    for (const sk of orderedSeries) {
      const v = b.parts.get(sk) || 0;
      if (v <= 0) continue;
      const h = Math.max(1.2, (v / maxVal) * plotH);
      curY -= h;
      const col = seriesMeta(sk).color;
      rects.push(`<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${barW > 7 ? 2.5 : 1}" fill="${col}" opacity="${th.bucket && th.bucket !== bk ? 0.32 : 0.9}"/>`);
    }
    const oy = padT + plotH - (b.out / maxOut) * (plotH * 0.86);
    outPoints.push([cx, oy]);
    const shortLbl = th.gran === "hour" ? bk.slice(5, 13).replace("T", " ") + "h"
      : th.gran === "month" ? bk
      : bk.slice(5);
    const showTick = labelEvery === 1 || idx === keys.length - 1 || (idx % labelEvery === 0 && (keys.length - 1 - idx) >= Math.max(2, Math.floor(labelEvery * 0.65)));
    const axisLbl = showTick
      ? `<text class="tok-axis-txt" x="${cx.toFixed(1)}" y="${H - 7}" text-anchor="middle">${esc(shortLbl)}</text>`
      : "";
    return `<g class="tok-bar-group" data-bk="${esc(bk)}"><rect class="tok-bar-hit" x="${(padL + stepW * idx).toFixed(1)}" y="${padT}" width="${stepW.toFixed(1)}" height="${plotH}"/>${rects.join("")}${axisLbl}</g>`;
  }).join("");

  const showOverlayLine = metric !== "output";
  const polyPts = showOverlayLine ? outPoints.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" ") : "";
  const dotsSvg = showOverlayLine && keys.length <= 45
    ? outPoints.map(([px, py]) => `<circle class="tok-out-dot" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="2.6"/>`).join("")
    : "";
  const lineSvg = showOverlayLine ? `<polyline class="tok-out-line" points="${polyPts}"/>${dotsSvg}` : "";

  svgWrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${gridLines}${barsSvg}${lineSvg}</svg>`;

  const showBucketReadout = (bk) => {
    const b = bucketMap.get(bk);
    if (!b) return;
    const hit = (b.inp + b.cache) > 0 ? Math.round((b.cache / (b.inp + b.cache)) * 100) : 0;
    readout.textContent = `${bk} · 纯净输出 ${fmtTok(b.out)} · 总吞吐 ${fmtTok(b.total)} · 缓存 ${hit}%${b.usd ? ` · 折 ${fmtUsd(b.usd)}` : ""}`;
  };
  showBucketReadout(th.bucket && bucketMap.has(th.bucket) ? th.bucket : keys[keys.length - 1]);

  svgWrap.querySelectorAll(".tok-bar-group").forEach((g) => {
    const bk = g.getAttribute("data-bk");
    g.addEventListener("mouseenter", () => showBucketReadout(bk));
    g.addEventListener("click", () => {
      if (th.gran === "hour") return;
      th.bucket = th.bucket === bk ? "" : bk;
      renderTokenHub();
    });
  });

  // 渲染底部图例
  for (const sk of orderedSeries.slice().reverse()) {
    const meta = seriesMeta(sk);
    const sw = el("span", { class: "tok-leg-sw" });
    sw.style.background = meta.color;
    legWrap.append(el("span", {
      class: "tok-leg-item",
      onclick: () => {
        if (th.stack === "vendor") { th.vendor = th.vendor === sk ? "" : sk; renderTokenHub(); }
        else if (th.stack === "project") { th.project = th.project === sk ? "" : sk; renderTokenHub(); }
      },
    }, sw, meta.label));
  }
  if (showOverlayLine) {
    const lineSw = el("span", { class: "tok-leg-sw" });
    lineSw.style.background = "var(--accent-bright)";
    lineSw.style.height = "3px";
    legWrap.append(el("span", { class: "tok-leg-item" }, lineSw, "金色折线：净输出趋势（独立刻度）"));
  }
}

function renderTokenVendorDonut(fullRows, an, quota) {
  const stage = $("tok-donut-stage");
  stage.replaceChildren();
  const metric = state.tokHub.metric || "total";
  const dims = an.dims;
  const vMap = new Map();
  for (const r of fullRows) {
    const v = dims.vendors[r[1]];
    const tot = r[7] + r[8] + r[9];
    const cur = vMap.get(v) || { tot: 0, out: 0, usd: 0, calls: 0 };
    cur.tot += tot; cur.out += r[9]; cur.usd += (r[11] || 0); cur.calls += r[6];
    vMap.set(v, cur);
  }
  const valOf = (st) => metric === "output" ? st.out : metric === "usd" ? st.usd : st.tot;
  const fmtVal = (v) => metric === "usd" ? fmtUsd(v) : fmtTok(v);
  let grand = 0;
  for (const st of vMap.values()) grand += valOf(st);
  if (!grand) {
    stage.append(el("p", { class: "empty" }, "暂无厂家占比数据"));
    return;
  }

  const ordered = [...vMap.entries()].filter(([, st]) => valOf(st) > 0).sort((a, b) => valOf(b[1]) - valOf(a[1]));
  const polar = (cx, cy, r, deg) => {
    const rad = ((deg - 90) * Math.PI) / 180;
    return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
  };
  const donutSlicePath = (cx, cy, rOut, rIn, a0, a1) => {
    if (a1 - a0 >= 359.6) {
      return [
        `M ${cx} ${cy - rOut}`,
        `A ${rOut} ${rOut} 0 1 1 ${cx} ${cy + rOut}`,
        `A ${rOut} ${rOut} 0 1 1 ${cx} ${cy - rOut}`,
        `M ${cx} ${cy - rIn}`,
        `A ${rIn} ${rIn} 0 1 0 ${cx} ${cy + rIn}`,
        `A ${rIn} ${rIn} 0 1 0 ${cx} ${cy - rIn} Z`,
      ].join(" ");
    }
    const [x1, y1] = polar(cx, cy, rOut, a0);
    const [x2, y2] = polar(cx, cy, rOut, a1);
    const [x3, y3] = polar(cx, cy, rIn, a1);
    const [x4, y4] = polar(cx, cy, rIn, a0);
    const large = a1 - a0 > 180 ? 1 : 0;
    return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${rOut} ${rOut} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} L ${x3.toFixed(2)} ${y3.toFixed(2)} A ${rIn} ${rIn} 0 ${large} 0 ${x4.toFixed(2)} ${y4.toFixed(2)} Z`;
  };

  let curDeg = 0;
  const gapDeg = ordered.length > 1 ? 1.8 : 0;
  const segs = ordered.map(([vk, st]) => {
    const sweep = (valOf(st) / grand) * 360;
    const a0 = curDeg + gapDeg / 2;
    const a1 = curDeg + Math.max(gapDeg + 0.8, sweep) - gapDeg / 2;
    curDeg += sweep;
    const col = (VENDOR_PALETTE[vk] || VENDOR_PALETTE.other).color;
    const dPath = donutSlicePath(80, 80, 70, 48, a0, Math.min(359.9, a1));
    return `<path class="tok-donut-seg" data-vk="${esc(vk)}" d="${dPath}" fill="${col}" fill-rule="evenodd"/>`;
  }).join("");

  const centerSub = metric === "output" ? "输出 Token 合计" : metric === "usd" ? "API 牌价参考" : `${ordered.length} 家总吞吐`;
  const donutBox = el("div", {
    class: "tok-donut-svg-box",
    html: `<svg viewBox="0 0 160 160">${segs}<text x="80" y="77" text-anchor="middle" fill="var(--ink)" font-size="15.5" font-weight="750">${esc(fmtVal(grand))}</text><text x="80" y="95" text-anchor="middle" fill="var(--muted)" font-size="10.5">${esc(centerSub)}</text></svg>`,
  });
  donutBox.querySelectorAll(".tok-donut-seg").forEach((c) => {
    c.addEventListener("click", () => {
      const vk = c.getAttribute("data-vk");
      state.tokHub.vendor = state.tokHub.vendor === vk ? "" : vk;
      renderTokenHub();
    });
  });

  // 关联实时订阅额度池水位
  const quotaLookup = new Map();
  for (const qr of (quota?.rows || [])) {
    const qid = String(qr.id || "").toLowerCase();
    if (qid.includes("claude")) quotaLookup.set("anthropic", qr.used_pct);
    else if (qid.includes("agy") || qid.includes("gemini")) quotaLookup.set("google", qr.used_pct);
    else if (qid.includes("codex") || qid.includes("openai")) quotaLookup.set("openai", qr.used_pct);
    else if (qid.includes("grok")) quotaLookup.set("xai", qr.used_pct);
    else if (qid.includes("minimax")) quotaLookup.set("minimax", qr.used_pct);
    else if (qid.includes("codebuddy")) quotaLookup.set("codebuddy", qr.used_pct);
  }

  const list = el("div", { class: "tok-donut-list" });
  for (const [vk, st] of ordered) {
    const meta = VENDOR_PALETTE[vk] || VENDOR_PALETTE.other;
    const pct = ((valOf(st) / grand) * 100).toFixed(1);
    const qPct = quotaLookup.get(vk);
    const sw = el("span", { class: "tok-leg-sw" });
    sw.style.background = meta.color;
    list.append(el("div", {
      class: `tok-vrow ${state.tokHub.vendor === vk ? "active" : ""}`,
      onclick: () => { state.tokHub.vendor = state.tokHub.vendor === vk ? "" : vk; renderTokenHub(); },
    },
      el("div", { class: "tok-vrow-top" },
        el("span", { class: "tok-vrow-name" }, sw, meta.name),
        el("span", { class: "tok-vrow-val" }, `${fmtVal(valOf(st))} (${pct}%)`)),
      el("div", { class: "tok-vrow-sub" },
        el("span", {}, metric === "output" ? `总吞吐 ${fmtTok(st.tot)} · 折 ${fmtUsd(st.usd)}` : `净输出 ${fmtTok(st.out)} · 折 ${fmtUsd(st.usd)}`),
        qPct != null ? el("span", {}, `当前池已用 ${Math.round(qPct)}%`) : el("span", {}, `${st.calls.toLocaleString()} 次`))));
  }

  stage.append(donutBox, list);
}

function renderTokenDetailSection(fullRows, an, projMap, payload) {
  const body = $("tok-detail-body");
  body.replaceChildren();
  const tab = state.tokHub.tab;
  const dims = an.dims;
  const delivActor = an.deliverables?.byActor || {};
  const delivProj = an.deliverables?.byProject || {};

  if (tab === "roi") {
    $("tok-detail-sub").textContent = "投入产出实证：结合真实净输出量、单轮平均缓存负重与记忆池账本核实交付事件，客观评估各主控/Agent 性价比";
    const byActor = new Map();
    for (const r of fullRows) {
      const act = dims.actors[r[3]] || "未命名会话";
      const vendor = dims.vendors[r[1]];
      const cur = byActor.get(act) || { calls: 0, inp: 0, cache: 0, out: 0, usd: 0, vendors: new Set() };
      cur.calls += r[6]; cur.inp += r[7]; cur.cache += r[8]; cur.out += r[9]; cur.usd += (r[11] || 0);
      cur.vendors.add(vendor);
      byActor.set(act, cur);
    }
    const list = [...byActor.entries()].map(([name, s]) => ({ name, ...s, tot: s.inp + s.cache + s.out }))
      .sort((a, b) => b.out - a.out || b.tot - a.tot);
    const maxTot = Math.max(...list.map((x) => x.tot), 1);
    const maxOut = Math.max(...list.map((x) => x.out), 1);
    const table = el("div", { class: "tok-table" });

    for (const it of list) {
      const avgCtx = it.calls ? Math.round((it.inp + it.cache) / it.calls) : 0;
      const evCount = delivActor[it.name] || 0;
      const firstV = [...it.vendors][0] || "other";
      const col = (VENDOR_PALETTE[firstV] || VENDOR_PALETTE.other).color;

      let badgeCls = "info", badgeTxt = "主力攻坚";
      if (it.name.includes("摘要引擎") || it.name.includes("巡检")) {
        badgeCls = "good"; badgeTxt = "⚡ 极轻守护";
      } else if (avgCtx > 1_200_000 && (it.out / Math.max(1, it.tot)) < 0.0025) {
        badgeCls = "warn"; badgeTxt = "会话偏重 · 可换新脑";
      } else if (evCount >= 5 || (it.out / Math.max(1, it.calls)) >= 1200) {
        badgeCls = "good"; badgeTxt = "高产精炼";
      }

      const barTot = el("i", { class: "tok-bar-tot" });
      barTot.style.width = `${Math.max(4, (it.tot / maxTot) * 100).toFixed(1)}%`;
      barTot.style.background = col;
      const barOut = el("i", { class: "tok-bar-out" });
      barOut.style.width = `${Math.max(2, (it.out / maxOut) * 100).toFixed(1)}%`;
      barOut.style.background = col;

      table.append(el("div", { class: "tok-rank-row" },
        el("div", {},
          el("div", { class: "tok-rk-title" }, it.name, el("span", { class: `tok-roi-pill ${badgeCls}` }, badgeTxt)),
          el("div", { class: "tok-rk-sub" }, `${it.calls.toLocaleString()} 次调用 · 单轮均上下文 ${fmtTok(avgCtx)}${evCount ? ` · 账本核实产出 ${evCount} 项` : ""}`)),
        el("div", { class: "tok-dual-bar", title: `净输出 ${fmtTok(it.out)} / 总吞吐 ${fmtTok(it.tot)}` }, barTot, barOut),
        el("div", { class: "tok-rk-metrics" },
          el("span", {}, el("strong", {}, `净输出 ${fmtTok(it.out)}`)),
          el("span", { class: "muted" }, `总 ${fmtTok(it.tot)}`),
          el("span", { class: "muted" }, fmtUsd(it.usd)))));
    }
    body.append(table);
    return;
  }

  if (tab === "model") {
    $("tok-detail-sub").textContent = "型号级会话记录（含历史估算，不能用于订阅额度归因）";
    const byMod = new Map();
    for (const r of fullRows) {
      const mObj = dims.models[r[2]] || { id: "unknown", label: "未知模型", vendor: dims.vendors[r[1]] };
      const cur = byMod.get(mObj.id) || { label: mObj.label, vendor: mObj.vendor, calls: 0, inp: 0, cache: 0, out: 0, usd: 0 };
      cur.calls += r[6]; cur.inp += r[7]; cur.cache += r[8]; cur.out += r[9]; cur.usd += (r[11] || 0);
      byMod.set(mObj.id, cur);
    }
    const metric = state.tokHub.metric || "total";
    const list = [...byMod.values()].map((s) => ({ ...s, tot: s.inp + s.cache + s.out }))
      .sort((a, b) => metric === "output" ? (b.out - a.out) : metric === "usd" ? (b.usd - a.usd) : (b.tot - a.tot));
    const maxTot = Math.max(...list.map((x) => x.tot), 1);
    const maxOut = Math.max(...list.map((x) => x.out), 1);
    const table = el("div", { class: "tok-table" });

    for (const it of list) {
      const vMeta = VENDOR_PALETTE[it.vendor] || VENDOR_PALETTE.other;
      const cachePct = (it.inp + it.cache) > 0 ? Math.round((it.cache / (it.inp + it.cache)) * 100) : 0;
      const barTot = el("i", { class: "tok-bar-tot" });
      barTot.style.width = `${Math.max(4, (it.tot / maxTot) * 100).toFixed(1)}%`;
      barTot.style.background = vMeta.color;
      const barOut = el("i", { class: "tok-bar-out" });
      barOut.style.width = `${Math.max(2, (it.out / maxOut) * 100).toFixed(1)}%`;
      barOut.style.background = vMeta.color;

      const sw = el("span", { class: "tok-leg-sw" });
      sw.style.background = vMeta.color;
      table.append(el("div", { class: "tok-rank-row" },
        el("div", {},
          el("div", { class: "tok-rk-title" }, sw, it.label),
          el("div", { class: "tok-rk-sub" }, `${vMeta.name} · ${it.calls.toLocaleString()} 次 · 单次净输出 ${fmtTok(it.calls ? Math.round(it.out / it.calls) : 0)} · 缓存 ${cachePct}%`)),
        el("div", { class: "tok-dual-bar" }, barTot, barOut),
        el("div", { class: "tok-rk-metrics" },
          el("span", {}, el("strong", {}, `输出 ${fmtTok(it.out)}`)),
          el("span", { class: "muted" }, `总 ${fmtTok(it.tot)}`),
          el("span", { class: "muted" }, fmtUsd(it.usd)))));
    }
    body.append(table);
    return;
  }

  if (tab === "project") {
    $("tok-detail-sub").textContent = "点击任意项目即可联动上方全部图表下钻（右上角「⚙ 动态项目配置」可随时新增项目或置顶 StudyApp）";
    const byProj = new Map();
    for (const [pid, pm] of projMap.entries()) {
      if (!pm.archived) byProj.set(pid, { id: pid, name: pm.name, color: pm.color, pinned: pm.pinned, calls: 0, inp: 0, cache: 0, out: 0, usd: 0 });
    }
    for (const r of fullRows) {
      const pid = dims.projects[r[4]] || "other";
      const pm = projMap.get(pid) || { id: pid, name: pid, color: "#7B7A75", pinned: false };
      const cur = byProj.get(pid) || { id: pid, name: pm.name, color: pm.color, pinned: pm.pinned, calls: 0, inp: 0, cache: 0, out: 0, usd: 0 };
      cur.calls += r[6]; cur.inp += r[7]; cur.cache += r[8]; cur.out += r[9]; cur.usd += (r[11] || 0);
      byProj.set(pid, cur);
    }
    const metric = state.tokHub.metric || "total";
    const list = [...byProj.values()].map((s) => ({ ...s, tot: s.inp + s.cache + s.out }))
      .filter((s) => s.tot > 0 || s.pinned || s.id === "learning-coach")
      .sort((a, b) => {
        const diff = metric === "output" ? (b.out - a.out) : metric === "usd" ? (b.usd - a.usd) : (b.tot - a.tot);
        return diff || Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
      });
    const maxTot = Math.max(...list.map((x) => x.tot), 1);
    const maxOut = Math.max(...list.map((x) => x.out), 1);
    const table = el("div", { class: "tok-table" });

    for (const it of list) {
      const evN = delivProj[it.id] || 0;
      const barTot = el("i", { class: "tok-bar-tot" });
      barTot.style.width = `${it.tot ? Math.max(4, (it.tot / maxTot) * 100).toFixed(1) : 0}%`;
      barTot.style.background = it.color;
      const barOut = el("i", { class: "tok-bar-out" });
      barOut.style.width = `${it.out ? Math.max(2, (it.out / maxOut) * 100).toFixed(1) : 0}%`;
      barOut.style.background = it.color;
      const dot = el("span", { class: "tok-proj-dot" });
      dot.style.background = it.color;

      table.append(el("div", {
        class: "tok-rank-row is-clickable",
        onclick: () => { state.tokHub.project = state.tokHub.project === it.id ? "" : it.id; renderTokenHub(); },
      },
        el("div", {},
          el("div", { class: "tok-rk-title" }, dot, it.name,
            it.pinned ? el("span", { class: "tok-roi-pill info" }, "★ 置顶") : null,
            it.tot === 0 ? el("span", { class: "tok-roi-pill good" }, "待命槽位") : null),
          el("div", { class: "tok-rk-sub" }, `${it.calls.toLocaleString()} 次调用${evN ? ` · 账本核实事件/拍板 ${evN} 条` : ""}`)),
        el("div", { class: "tok-dual-bar" }, barTot, barOut),
        el("div", { class: "tok-rk-metrics" },
          el("span", {}, el("strong", {}, `输出 ${fmtTok(it.out)}`)),
          el("span", { class: "muted" }, `总 ${fmtTok(it.tot)}`),
          el("span", { class: "muted" }, fmtUsd(it.usd)))));
    }
    body.append(table);
    return;
  }

  // tab === "machine"
  $("tok-detail-sub").textContent = "点击任意主机可筛选查看该机器上跑过的模型、项目与日度曲线";
  const byMach = new Map();
  for (const r of fullRows) {
    const mObj = dims.machines[r[5]] || { id: "unknown", name: "未知设备" };
    const cur = byMach.get(mObj.id) || { id: mObj.id, name: mObj.name, calls: 0, inp: 0, cache: 0, out: 0, usd: 0 };
    cur.calls += r[6]; cur.inp += r[7]; cur.cache += r[8]; cur.out += r[9]; cur.usd += (r[11] || 0);
    byMach.set(mObj.id, cur);
  }
  const metric = state.tokHub.metric || "total";
  const list = [...byMach.values()].map((s) => ({ ...s, tot: s.inp + s.cache + s.out }))
    .sort((a, b) => metric === "output" ? (b.out - a.out) : metric === "usd" ? (b.usd - a.usd) : (b.tot - a.tot));
  const maxTot = Math.max(...list.map((x) => x.tot), 1);
  const maxOut = Math.max(...list.map((x) => x.out), 1);
  const table = el("div", { class: "tok-table" });

  for (const it of list) {
    const barTot = el("i", { class: "tok-bar-tot" });
    barTot.style.width = `${Math.max(4, (it.tot / maxTot) * 100).toFixed(1)}%`;
    barTot.style.background = "#3D7DB8";
    const barOut = el("i", { class: "tok-bar-out" });
    barOut.style.width = `${Math.max(2, (it.out / maxOut) * 100).toFixed(1)}%`;
    barOut.style.background = "#2E9164";
    table.append(el("div", {
      class: "tok-rank-row is-clickable",
      onclick: () => { state.tokHub.machine = state.tokHub.machine === it.id ? "" : it.id; renderTokenHub(); },
    },
      el("div", {},
        el("div", { class: "tok-rk-title" }, it.name),
        el("div", { class: "tok-rk-sub" }, `${it.calls.toLocaleString()} 次模型调用`)),
      el("div", { class: "tok-dual-bar" }, barTot, barOut),
      el("div", { class: "tok-rk-metrics" },
        el("span", {}, el("strong", {}, `输出 ${fmtTok(it.out)}`)),
        el("span", { class: "muted" }, `总 ${fmtTok(it.tot)}`),
        el("span", { class: "muted" }, fmtUsd(it.usd)))));
  }
  body.append(table);
}

function renderHealth(health, at) {
  const hl = $("health"); hl.replaceChildren();
  const label = { ok: "正常", quota_exhausted: "额度用完", login_expired: "要重登", offline: "离线", call_failed: "调用失败", timeout: "超时", cli_missing: "缺失", unknown: "未知" };
  for (const ch of (health.channels || [])) {
    const cls = ch.status === "ok" ? "ok" : ch.status === "login_expired" || ch.status === "cli_missing" ? "act" : "warn";
    let s = label[ch.status] || ch.status;
    if (ch.status === "quota_exhausted" && ch.retryAfter) s += ` · ${clock(ch.retryAfter)}`;
    hl.append(el("li", {}, el("span", { class: `dot ${cls}` }), ch.name, el("span", { class: "s" }, s)));
  }
  $("updated").textContent = at ? `更新于 ${clock(at)}` : "";
}

async function loadDevices() {
  try {
    const r = await api("/api/devices");
    state.devices = r.data.devices || [];
    $("devices-count").textContent = state.devices.length || "";
    const box = $("devices-list"); box.replaceChildren();
    for (const d of state.devices) {
      const renameBtn = el("button", { class: "mini-btn", type: "button", onclick: async () => {
        const next = prompt("给这台设备起个名字（如 5090 / Fold 8 / 新 MBP）：", d.name);
        if (!next || !next.trim()) return;
        try { await api(`/api/devices/${d.key}/rename`, { body: { name: next.trim() } }); toast("已改名"); loadDevices(); }
        catch (e) { toast(e.message); }
      } }, "改名");
      const revokeBtn = el("button", { class: "mini-btn danger", type: "button", onclick: async () => {
        if (!confirm(`确定让「${d.name}」退出登录？`)) return;
        try {
          const res = await api(`/api/devices/${d.key}/revoke`, { body: {} });
          if (res.data.self) location.href = "/login.html";
          else { toast("已踢下线"); loadDevices(); }
        } catch (e) { toast(e.message); }
      } }, d.current ? "退出" : "踢下线");
      box.append(el("div", { class: "dev-row" },
        el("div", { class: "dev-info" },
          el("div", { class: "dev-name" }, d.name, d.current ? el("span", { class: "dev-cur" }, "本机") : null),
          el("div", { class: "dev-meta" }, `最近活跃 ${ago(new Date(d.last).toISOString())}${d.approvedBy ? ` · ${d.approvedBy}` : ""}`)),
        el("div", { class: "dev-acts" }, renameBtn, revokeBtn)));
    }
  } catch (e) { toast(e.message); }
}

// ---------- 对话对象秒切与常驻多面板栈 ----------
function activePaneKey() {
  return state.activeTarget === "butler" && state.legacyThreadId
    ? `legacy:${state.legacyThreadId}`
    : state.activeTarget;
}

function getActivePaneEl() {
  return $("messages").querySelector(`.msg-pane[data-pane="${CSS.escape(activePaneKey())}"]`);
}

function ensurePaneEl(paneKey) {
  const box = $("messages");
  let pane = box.querySelector(`.msg-pane[data-pane="${CSS.escape(paneKey)}"]`);
  if (!pane) {
    pane = el("div", { class: "msg-pane", "data-pane": paneKey, hidden: true });
    box.append(pane);
  }
  return pane;
}

function saveCurrentPaneScroll(paneKey) {
  if (!paneKey) return;
  const box = $("messages");
  const pane = box.querySelector(`.msg-pane[data-pane="${CSS.escape(paneKey)}"]`);
  if (!pane || pane.hidden) return;
  state.scrollMap[paneKey] = { top: box.scrollTop, nearBottom: isNearBottom() };
}

function restorePaneScroll(paneKey, forceBottom = false) {
  const box = $("messages");
  const saved = state.scrollMap[paneKey];
  if (forceBottom || !saved || saved.nearBottom) {
    box.scrollTop = box.scrollHeight;
    $("jump-bottom").hidden = true;
  } else {
    box.scrollTop = saved.top;
    $("jump-bottom").hidden = isNearBottom();
  }
}

function renderTargetBar() {
  const bar = $("target-bar");
  const targets = state.view?.targets || [];
  bar.replaceChildren();
  const primary = targets.filter((t) => t.primary !== false);
  const extra = targets.filter((t) => t.primary === false);

  for (const t of primary) {
    const unread = isUnread(`target:${t.key}`, t.lastId, t.lastFrom);
    const live = Boolean(state.liveStreams[t.key]?.active || t.typing);
    bar.append(el("button", {
      class: `target-pill ${state.activeTarget === t.key && !state.legacyThreadId ? "active" : ""}`,
      "data-target-key": t.key,
      type: "button",
      title: t.desc || t.name,
      onclick: () => switchTarget(t.key),
    },
      el("span", { class: `dot ${live ? "online" : (t.status || "offline")}` }),
      t.short || t.name,
      unread ? el("span", { class: "unread-dot", "aria-label": "有未读" }) : null));
  }

  // Keep the original research conversation visible, outside the five main-control shortcuts.
  const nq = extra.find((t) => t.key === "data-desk");
  if (nq) {
    bar.append(el("button", {
      class: `target-pill ${state.activeTarget === nq.key && !state.legacyThreadId ? "active" : ""}`,
      "data-target-key": nq.key, type: "button", title: nq.desc,
      onclick: () => switchTarget(nq.key),
    }, nq.short, isUnread(`target:${nq.key}`, nq.lastId, nq.lastFrom) ? el("span", { class: "unread-dot", "aria-label": "有未读" }) : null));
  }
  const otherExtra = extra.filter((t) => t.key !== "data-desk");
  if (otherExtra.length) {
    const isExtraActive = otherExtra.some((t) => t.key === state.activeTarget);
    const sel = el("select", {
      class: `target-more ${isExtraActive ? "active" : ""}`,
      "aria-label": "更多本机同步记录",
      onchange: (e) => { if (e.target.value) switchTarget(e.target.value); },
    },
      el("option", { value: "" }, isExtraActive ? "更多记录" : "更多 ▾"),
      ...otherExtra.map((t) => el("option", { value: t.key, selected: state.activeTarget === t.key }, `${t.short}（只读同步）`)));
    bar.append(sel);
  }
}

function renderTopicStrip() {
  const strip = $("topic-strip");
  if (state.activeTarget !== "butler" || !state.showLegacyTopics) { strip.hidden = true; return; }
  const chats = state.view?.chats || [];
  strip.hidden = false;
  strip.replaceChildren();
  strip.append(el("button", {
    class: `topic-chip new-topic ${!state.legacyThreadId ? "active" : ""}`,
    type: "button",
    onclick: () => switchTarget("butler"),
  }, "← 回到主脑"));
  for (const c of chats.slice(0, 10)) {
    strip.append(el("button", {
      class: `topic-chip ${state.legacyThreadId === c.id ? "active" : ""}`,
      type: "button",
      title: c.title,
      onclick: () => {
        saveCurrentPaneScroll(activePaneKey());
        state.legacyThreadId = c.id;
        state.briefCard = null;
        renderTopicStrip();
        if (state.legacyCache[c.id]) {
          state.channelData = state.legacyCache[c.id];
          renderChatHeader();
          renderMessages(false, true);
        }
        void loadActiveChannel(false);
      },
    }, c.title));
  }
}

function switchTarget(key) {
  if (!key) return;
  const prevPane = activePaneKey();
  saveCurrentPaneScroll(prevPane);

  state.activeTarget = key;
  state.legacyThreadId = null;
  state.showLegacyTopics = false;
  state.briefCard = null;
  if (state.search.open) closeChatSearch();
  $("forward-butler").checked = false;

  // 1. 0ms 纯内存秒切：直接切换常驻 DOM 面板，绝不等跨国网络请求！
  state.channelData = state.channels[key] || synthesizeFallbackChannel(key);
  markActiveTargetRead();
  updateTargetSelectionUI();
  renderTopicStrip();
  renderChatHeader();
  renderMessages(false, true);

  // 2. 后台非阻塞静默保鲜
  clearTimeout(state.channelTimer);
  const needRevalidate = !state.channels[key] || (Date.now() - state.channelsLoadedAt > 18000);
  if (needRevalidate) {
    void loadActiveChannel(false, false);
  } else {
    state.channelTimer = setTimeout(() => loadActiveChannel(false, false), state.channelData?.typing ? 4000 : 18000);
  }
}

async function loadActiveChannel(force = false, freshServer = false) {
  clearTimeout(state.channelTimer);
  const key = state.activeTarget;
  try {
    if (key === "butler" && state.legacyThreadId) {
      const tid = state.legacyThreadId;
      const r = await api(`/api/chats/${tid}`);
      state.legacyCache[tid] = { mode: "legacy_multica", readonly: false, ...r.data };
      if (state.activeTarget !== "butler" || state.legacyThreadId !== tid) return;
      state.channelData = state.legacyCache[tid];
      markActiveTargetRead();
      renderChatHeader();
      renderMessages(force);
      state.channelTimer = setTimeout(() => loadActiveChannel(false), r.data.typing ? 3500 : 18000);
      return;
    }
    const q = freshServer ? "?fresh=1" : "";
    const r = await api(`/api/targets/${encodeURIComponent(key)}${q}`);
    state.channels[key] = r.data;
    saveChannelsCache();
    if (r.data.liveStream && r.data.liveStream.active) {
      state.liveStreams[key] = r.data.liveStream;
    } else if (!r.data.typing) {
      delete state.liveStreams[key];
    }
    if (state.activeTarget !== key || state.legacyThreadId) {
      renderPaneDom(key, r.data);
      return;
    }
    state.channelData = r.data;
    markActiveTargetRead();
    renderChatHeader();
    renderMessages(force);
    state.secSigs.rail = "";
    renderWorkspaceRail();
    state.channelTimer = setTimeout(() => loadActiveChannel(false, false), r.data.typing ? 4000 : 18000);
  } catch (e) {
    if (force && freshServer) toast(e.message);
    state.channelTimer = setTimeout(() => loadActiveChannel(false, false), 18000);
  }
}

async function abortActiveTarget() {
  const d = state.channelData;
  if (!d || d.readonly) return;
  const stopBtn = $("chat-stop");
  stopBtn.disabled = true;
  stopBtn.textContent = "停止中…";
  try {
    await api(`/api/targets/${encodeURIComponent(state.activeTarget)}/abort`, { body: {} });
    toast(`已向 ${d.short || d.name} 发送停止指令`);
  } catch (e) {
    toast(e.message);
    stopBtn.disabled = false;
    stopBtn.textContent = "■ 停止";
  }
}

async function promoteQueueToSteer(targetKey = state.activeTarget) {
  const d = state.channels[targetKey] || state.channelData;
  if (!d || d.readonly) return;
  try {
    await api(`/api/targets/${encodeURIComponent(targetKey)}/steer`, { body: {} });
    if (state.liveStreams[targetKey]) {
      state.liveStreams[targetKey].queuedCount = 0;
      state.liveStreams[targetKey].statusText = "⚡ 已将排队指令升级为实时引导，正在立即转向…";
    }
    renderChatHeader();
    updateLiveStreamSlot();
    toast("⚡ 已将排队消息切为实时引导，正在保留当前进展立即转向");
  } catch (e) {
    toast(e.message);
  }
}

function setBusyDefaultMode(mode) {
  state.busyDefaultMode = mode === "queue" ? "queue" : "steer";
  try { localStorage.setItem("butler_busy_mode", state.busyDefaultMode); } catch {}
  renderChatHeader();
}

function renderChatHeader() {
  const d = state.channelData;
  const acts = $("chat-sub-actions"); acts.replaceChildren();
  const relayBar = $("relay-bar");
  const roBar = $("readonly-bar");
  const form = $("chat-form");
  const stopBtn = $("chat-stop");
  const queueBtn = $("chat-queue-btn");
  const sendBtn = $("chat-send");
  const busyToggle = $("busy-mode-toggle");
  const modelPill = $("chat-model-pill");
  relayBar.hidden = true;
  if (!d) return;

  const isRo = Boolean(d.readonly);
  const isLegacy = Boolean(state.activeTarget === "butler" && state.legacyThreadId);
  const ls = state.liveStreams[state.activeTarget] || d.liveStream || null;
  const isRunning = Boolean(ls?.active || d.typing);
  const isNativeRemote = d.mode === "claude_remote";
  const canSteer = !isRo && !isLegacy && !isNativeRemote && isRunning;

  roBar.hidden = !isRo;
  form.hidden = isRo;
  stopBtn.hidden = !canSteer;
  if (!stopBtn.hidden && stopBtn.textContent !== "停止中…") {
    stopBtn.disabled = false;
    stopBtn.textContent = "■ 停止";
  }

  if (queueBtn && sendBtn) {
    if (canSteer) {
      const defSteer = state.busyDefaultMode !== "queue";
      queueBtn.hidden = false;
      queueBtn.textContent = defSteer ? "排队" : "⚡ 引导";
      queueBtn.title = defSteer
        ? "不打断当前执行，排队等本轮结束后再处理（Alt+Enter）"
        : "保留当前已完成进展，立即插话引导 AI 转向（Alt+Enter）";
      sendBtn.textContent = defSteer ? "⚡ 引导" : "⏳ 排队";
      sendBtn.classList.toggle("is-steer", defSteer);
      sendBtn.title = defSteer
        ? "立即插话纠偏/引导当前执行方向，不丢前序进展（Enter）"
        : "排队等本轮跑完再执行（Enter）";
    } else {
      queueBtn.hidden = true;
      sendBtn.textContent = "发送";
      sendBtn.classList.remove("is-steer");
      sendBtn.title = "";
    }
  }
  if (busyToggle) {
    busyToggle.hidden = !canSteer;
    if (canSteer) {
      const defSteer = state.busyDefaultMode !== "queue";
      busyToggle.textContent = defSteer
        ? "⚡ 运行中 Enter：引导插话（Alt+Enter 排队）"
        : "⏳ 运行中 Enter：排队等待（Alt+Enter 引导）";
    }
  }

  const metaEl = $("chat-sub-meta");
  metaEl.replaceChildren();
  if (state.activeTarget === "butler" && state.legacyThreadId) {
    $("chat-sub-title").textContent = `旧话题：${d.title || ""}`;
    modelPill.hidden = true;
    metaEl.append(el("span", { class: "cap-tag sync" }, "旧版 Multica 话题"), whoText(d.who) || "历史记录");
    acts.append(el("button", { class: "mini-btn", type: "button", onclick: () => switchTarget("butler") }, "返回 Butler"));
    $("chat-text").placeholder = "继续回复这条旧话题…";
    return;
  }

  $("chat-sub-title").textContent = d.short || d.name || "Butler";
  const sw = state.view?.sessionWeights?.[state.activeTarget] || null;
  const mLabel = ls?.model || d.model || "";
  if (mLabel) {
    modelPill.textContent = mLabel.replace(/^Mac Studio\s*·\s*/, "");
    modelPill.title = isNativeRemote ? "Claude 原生自动压缩 · 原会话不换代" : sw ? `第 ${sw.generation || 1} 代会话 · 当前上下文日志约 ${sw.sizeMb} MB（发送 /fresh 可归档开启新一代）` : "";
    modelPill.hidden = false;
  } else {
    modelPill.hidden = true;
  }

  const capBadge = isRo
    ? el("span", { class: "cap-tag sync" }, "只读同步")
    : el("span", { class: "cap-tag live" }, isNativeRemote ? (isRunning ? "原生 Claude 执行中" : "原生 Remote 直连") : isRunning ? "流式执行中" : "24/7 原会话直连");
  const elapsed = isRunning ? fmtElapsedSec(ls?.startedAt || d.startedAt) : "";
  const liveTxt = isRunning
    ? `${ls?.statusText || d.progress || "正在思考执行…"}${elapsed ? ` · ${elapsed}` : ""}`
    : [d.desc, d.lastActive ? `活跃于 ${ago(d.lastActive)}` : ""].filter(Boolean).join(" · ");

  metaEl.append(...[capBadge, liveTxt].filter(Boolean));

  acts.append(el("button", { class: "mini-btn", type: "button", title: "搜索本对话（⌘F）", onclick: () => openChatSearch() }, "搜索"));
  if (state.activeTarget === "butler" && (state.view?.chats || []).length) {
    acts.append(el("button", {
      class: "mini-btn", type: "button",
      onclick: () => { state.showLegacyTopics = !state.showLegacyTopics; renderTopicStrip(); },
    }, state.showLegacyTopics ? "收起旧话题" : "旧话题"));
  }
  acts.append(el("button", { class: "mini-btn", type: "button", onclick: () => loadActiveChannel(true, true) }, "刷新"));

  if (isRo) {
    $("readonly-txt").textContent = d.key === "data-desk" ? "WinBox 原 Claude 对话的只读同步记录；直接聊天请使用 WinBox 的原会话。" : `「${d.short}」为本机只读同步记录（每 1 分钟更新），如需直接下指令请切到 Butler。`;
  } else if (canSteer) {
    $("chat-text").placeholder = state.busyDefaultMode !== "queue"
      ? `⚡ 输入新指示按 Enter 实时引导「${d.short}」立即转向，或点「排队」等本轮跑完…`
      : `⏳ 输入后续指示按 Enter 排队，或点「⚡ 引导」立即插话纠偏…`;
  } else {
    $("chat-text").placeholder = `发给「${d.short}」…`;
  }
}

function isNearBottom() {
  const box = $("messages");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 110;
}
function scrollMessagesBottom() {
  const box = $("messages");
  box.scrollTop = box.scrollHeight;
  $("jump-bottom").hidden = true;
}

function normClientDedup(raw) {
  return String(raw || "")
    .replace(/\n*\[负责人附带的本地附件路径\][\s\S]*$/g, "")
    .replace(/^\*\*【来自 Butler 面板[^】]*】\*\*\s*/g, "")
    .replace(/\n*---\s*\n\*\[\d{2}:\d{2}\]\*\s*/g, " ")
    .replace(/\[(?:REDACTED-IP|IP已隐藏|REDACTED-TOKEN|凭证已隐藏|REDACTED-BOT-TOKEN|REDACTED-PRIVATE-KEY|私钥已隐藏)\]/g, "[R]")
    .replace(/\s+/g, " ")
    .trim();
}

function isClientSameTurn(a, b) {
  if (!a || !b || a.from !== b.from) return false;
  if (a.from === "peer" && a.who?.name !== b.who?.name) return false;
  const ta = Date.parse(a.at) || 0;
  const tb = Date.parse(b.at) || 0;
  const dt = (ta && tb) ? Math.abs(ta - tb) : 0;
  const cross = a.source !== b.source;
  if (dt > (cross ? 6 * 3600e3 : 180e3)) return false;
  const na = normClientDedup(a.text);
  const nb = normClientDedup(b.text);
  if (!na || !nb) return false;
  if (na === nb) return na.length < 8 ? dt <= 45 * 60e3 : true;
  if (na.length >= 18 && nb.length >= 18 && na.slice(0, 72) === nb.slice(0, 72)) return true;
  if (cross && a.from === "agent" && dt <= 2 * 3600e3) {
    const ha = na.slice(0, Math.min(80, na.length)), hb = nb.slice(0, Math.min(80, nb.length));
    if ((na.length >= 24 && nb.includes(ha)) || (nb.length >= 24 && na.includes(hb))) return true;
    const tla = na.slice(-Math.min(80, na.length)), tlb = nb.slice(-Math.min(80, nb.length));
    if ((na.length >= 28 && nb.includes(tla)) || (nb.length >= 28 && na.includes(tlb))) return true;
  }
  return false;
}

function dedupeClientMessages(rawMsgs, ls) {
  const arr = Array.isArray(rawMsgs) ? rawMsgs : [];
  if (!arr.length) return [];
  const lsActive = Boolean(ls?.active);
  const lsStartMs = lsActive ? (Date.parse(ls.startedAt || "") || 0) : 0;
  const draftNorm = lsActive ? normClientDedup(ls.draftText || "") : "";

  // 1. 流式期间抑制本轮提前同步上来的 local 半成品 agent 气泡
  const filtered = lsActive ? arr.filter((m) => {
    if (m.from !== "agent" || m.source !== "local") return true;
    const mt = Date.parse(m.at) || 0;
    if (lsStartMs > 0 && mt >= lsStartMs - 10e3) return false;
    if (draftNorm.length >= 16) {
      const mn = normClientDedup(m.text);
      if (mn.length >= 16 && (mn.slice(0, 60) === draftNorm.slice(0, 60) || draftNorm.includes(mn.slice(0, Math.min(60, mn.length))) || mn.includes(draftNorm.slice(0, Math.min(60, draftNorm.length))))) return false;
    }
    return true;
  }) : arr;

  // 2. 跨源一对一去重（multica > local > optimistic），顺手清洗浏览器旧缓存中的重复气泡
  const prio = (m) => (m.source === "multica" ? 3 : m.source === "local" ? 2 : 1);
  const hi = filtered.filter((m) => m.source === "multica");
  const lo = filtered.filter((m) => m.source !== "multica");
  const pairedHi = new Set();
  const keptLo = [];
  for (const lm of lo) {
    const lt = Date.parse(lm.at) || 0;
    let best = -1, bestDt = Infinity;
    for (let i = 0; i < hi.length; i++) {
      if (pairedHi.has(i) || !isClientSameTurn(lm, hi[i])) continue;
      const dt = Math.abs(lt - (Date.parse(hi[i].at) || 0));
      if (dt < bestDt) { bestDt = dt; best = i; }
    }
    if (best >= 0) pairedHi.add(best);
    else keptLo.push(lm);
  }
  const merged = [...keptLo, ...hi].sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
  const out = [];
  for (const m of merged) {
    const prev = out[out.length - 1];
    if (prev && isClientSameTurn(prev, m)) {
      if (prio(m) > prio(prev) || (prio(m) === prio(prev) && String(m.text || "").length >= String(prev.text || "").length)) out[out.length - 1] = m;
      continue;
    }
    out.push(m);
  }
  return out;
}

// 单独刷新当前面板底部的真流式吐字气泡（零历史重绘闪烁！）
function updateLiveStreamSlotForPane(pane, targetKey, d, autoScroll = true) {
  if (!pane) return;
  let slot = pane.querySelector(".live-stream-slot");
  const isLegacy = targetKey === "butler" && pane.dataset.pane?.startsWith("legacy:");
  const ls = (!isLegacy && state.liveStreams[targetKey]) || d?.liveStream || null;
  const active = Boolean(!isLegacy && (ls?.active || d?.typing));

  // 双保险：若流式激活前 DOM 中已存在本轮刚同步上来的「本机同步」半成品气泡，实时隐藏，流式结束后按去重结果恢复/替换
  const lsStartMs = active ? (Date.parse(ls?.startedAt || d?.startedAt || "") || 0) : 0;
  const draftNorm = active ? normClientDedup(ls?.draftText || "") : "";
  pane.querySelectorAll('.msg.agent[data-source="local"]').forEach((node) => {
    if (!active) { node.hidden = false; return; }
    const nat = Date.parse(node.dataset.at || "") || 0;
    const nraw = normClientDedup(node.dataset.raw || "");
    const isMidTurnDup = (lsStartMs > 0 && nat >= lsStartMs - 10e3)
      || (draftNorm.length >= 16 && nraw.length >= 16 && (nraw.slice(0, 60) === draftNorm.slice(0, 60) || draftNorm.includes(nraw.slice(0, Math.min(60, nraw.length)))));
    node.hidden = isMidTurnDup;
  });

  if (!active) {
    if (slot) slot.remove();
    return;
  }

  const shouldScroll = autoScroll && !pane.hidden && isNearBottom();
  if (!slot) {
    slot = el("div", { class: "msg agent is-streaming live-stream-slot" });
    pane.append(slot);
  }
  slot.replaceChildren();

  const elapsed = fmtElapsedSec(ls?.startedAt || d?.startedAt);
  const qCnt = Number(ls?.queuedCount || 0);
  const queuePill = qCnt > 0 ? el("span", { class: "live-queue-pill" },
    `⏳ ${qCnt} 条排队中`,
    el("button", {
      type: "button",
      title: "不等当前轮跑完，立即将排队指令切为实时引导转向",
      onclick: () => void promoteQueueToSteer(targetKey),
    }, "⚡ 立即引导")) : null;
  slot.append(el("div", { class: "who" },
    d?.short || "AI",
    ls?.model ? el("span", { class: "src-tag" }, ls.model.replace(/^Mac Studio\s*·\s*/, "")) : null,
    elapsed ? el("span", { class: "src-tag" }, elapsed) : null,
    queuePill));

  const traceNode = renderTraceBox(ls?.steps || [], {
    live: true,
    statusText: ls?.statusText || d?.progress || "正在思考执行…",
    thinkingText: ls?.thinkingText || "",
    openDefault: !(ls?.draftText && ls.draftText.length > 60),
  });
  if (traceNode) slot.append(traceNode);

  if (ls?.draftText) {
    const bodyEl = el("div", { class: "md-body", html: md(ls.draftText) + '<span class="stream-cursor"></span>' });
    wireRichContent(bodyEl);
    slot.append(bodyEl);
  } else {
    slot.append(el("div", { class: "bubble-typing" }, "正在实时推演并组织回复 ", el("span", {}, "·"), el("span", {}, "·"), el("span", {}, "·")));
  }

  if (shouldScroll) scrollMessagesBottom();
}

function updateLiveStreamSlot() {
  const pane = getActivePaneEl();
  updateLiveStreamSlotForPane(pane, state.activeTarget, state.channelData, true);
}

function renderPaneDom(paneKey, d) {
  const pane = ensurePaneEl(paneKey);
  const targetKey = paneKey.startsWith("legacy:") ? "butler" : paneKey;
  const isLegacy = paneKey.startsWith("legacy:");
  const ls = (!isLegacy && state.liveStreams[targetKey]) || d?.liveStream || null;
  const msgs = dedupeClientMessages(d?.messages || [], ls);
  const lastMsg = msgs[msgs.length - 1];
  const isActive = paneKey === activePaneKey();
  const briefSig = isActive && state.briefCard ? state.briefCard.at : "";
  const chRuns = (state.arena.runs || []).filter((r) => r.targetKey === targetKey);
  const raceSig = chRuns.map((r) => `${r.id}:${r.updatedAt || ""}:${state.arena.tabByRun[r.id] || ""}`).join(",");
  const sig = `${paneKey}:${d?.id || ""}:${msgs.length}:${lastMsg?.id || ""}:${lastMsg?.text?.length || 0}:${lastMsg?.at || ""}:${Boolean(d?.readonly)}:${briefSig}:${raceSig}`;

  if (state.paneSigs[paneKey] === sig) {
    updateLiveStreamSlotForPane(pane, targetKey, d, false);
    return false;
  }
  state.paneSigs[paneKey] = sig;
  pane.replaceChildren();

  if (!msgs.length && !(isActive && state.briefCard)) {
    pane.append(el("p", { class: "empty" }, targetKey === "butler"
      ? "直接输入任何安排、问题、输入 / 用快捷指令，或粘贴截图发给 Butler。"
      : "还没有拉取到这个会话的近期聊天记录，直接发一条消息即可唤醒原会话。"));
  }

  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.from === "system") {
      const badge = m.kind === "delivery" ? "送达状态" : "协同事件";
      const flat = String(m.text || "").replace(/\s+/g, " ").trim();
      const short = flat.length > 96 ? flat.slice(0, 96) + "…" : flat;
      if (flat.length > 96) {
        const sBody = el("div", { class: "sys-body md-body", html: md(m.text) });
        wireRichContent(sBody);
        pane.append(el("details", { class: "msg system", "data-idx": String(i) },
          el("summary", {}, el("span", { class: "sys-badge" }, badge), short, el("span", { class: "sys-time" }, clock(m.at))),
          sBody));
      } else {
        pane.append(el("div", { class: "msg system", "data-idx": String(i) },
          el("span", { class: "sys-badge" }, badge), short, el("span", { class: "sys-time" }, clock(m.at))));
      }
      continue;
    }

    const imgFiles = (m.files || []).filter((f) => f.image).map((f) => ({ url: f.url, alt: f.name || "图片" }));
    const fileNodes = (m.files || []).map((f) => f.image
      ? el("img", { src: f.url, alt: f.name, loading: "lazy", onclick: () => openLightbox(imgFiles, imgFiles.findIndex((x) => x.url === f.url)) })
      : renderAttachmentCardNode(f));

    const parsed = m.from === "agent" ? extractActionCards(m.text) : { text: m.text, cards: [] };
    const bodyEl = parsed.text ? el("div", { class: "md-body", html: md(parsed.text) }) : null;
    wireRichContent(bodyEl);
    const deliverableStrip = m.from === "agent" ? renderMessageFileCards(parsed.text || "") : null;

    const hasNewerHumanReply = msgs.slice(i + 1).some((x) => x.from === "me");
    const actionNodes = parsed.cards.map((c) => renderActionCard(c, hasNewerHumanReply, Boolean(d?.readonly)));

    const whoNode = (m.from === "agent" || m.from === "peer") && m.who
      ? el("div", { class: "who" }, m.who.name || m.who.role || "AI",
        m.from === "peer" ? el("span", { class: "src-tag" }, "直连") : null,
        m.source === "local" ? el("span", { class: "src-tag" }, "本机同步") : null)
      : null;

    const traceNode = (m.from === "agent" && m.trace)
      ? renderTraceBox(m.trace.steps || [], {
          live: false,
          durationSec: m.trace.durationSec,
          usage: m.trace.usage,
          openDefault: false,
        })
      : null;

    const isLongDoc = m.from === "agent" && (String(parsed.text || "").length >= 650 || /\n##\s+/.test(parsed.text || "") || /\n\|.+\|\n\|[-:| ]+\|/.test(parsed.text || ""));
    const acts = el("div", { class: "msg-acts" },
      el("button", { class: "msg-act-btn", type: "button", onclick: () => copyText(m.text || "", "已复制原文") }, "复制"),
      !d?.readonly ? el("button", {
        class: "msg-act-btn", type: "button",
        onclick: () => askInChat(String(parsed.text || m.text || "").replace(/\s+/g, " ").slice(0, 42), String(parsed.text || m.text || "").slice(0, 600)),
      }, "引用") : null,
      el("details", { class: "msg-more" },
        el("summary", { class: "msg-act-btn", "aria-label": "更多消息操作" }, "更多"),
        el("div", { class: "msg-more-items" },
          el("button", {
            class: "msg-act-btn", type: "button",
            onclick: () => openHandoff(parsed.text || m.text || "", m.who?.name || d?.short || "对话"),
          }, "转交"),
          m.from === "agent" ? el("button", {
            class: "msg-act-btn", type: "button",
            onclick: () => openArenaForMessage(targetKey, msgs, i, d?.short || "当前主控"),
          }, "多模型对比") : null)),
      isLongDoc ? el("button", {
        class: "msg-act-btn is-doc", type: "button",
        onclick: () => openArtifact(parsed.text || m.text || "", `${m.who?.name || d?.short || "AI"} · ${clock(m.at)}`, !d?.readonly),
      }, "阅读") : null);

    const raceNodes = m.from === "agent" ? renderAnchoredRacesForMsg(targetKey, m, i) : null;
    const foot = el("div", { class: "msg-foot" }, acts, el("div", { class: "when" }, clock(m.at)));
    pane.append(el("div", {
      class: `msg ${m.from}${m.source === "optimistic" ? " is-optimistic" : ""}`,
      "data-idx": String(i),
      "data-msg-id": m.id || "",
      "data-source": m.source || "",
      "data-at": m.at || "",
      "data-raw": (m.text || "").slice(0, 3000),
    },
      whoNode, traceNode, bodyEl, deliverableStrip, actionNodes, fileNodes, raceNodes, foot));
  }

  if (isActive && state.briefCard) {
    const b = state.briefCard;
    const card = el("div", { class: "brief-card" },
      el("div", { class: "brief-head" },
        el("strong", {}, "最近进展速报"),
        el("span", { class: "head-meta" }, clock(b.at))),
      ...(b.sections || []).map((sec) => el("div", { class: `brief-sec ${sec.tone || ""}` },
        el("div", { class: "brief-sec-title" }, sec.label),
        ...(sec.items || []).map((line) => el("p", {}, line)))),
      el("div", { class: "brief-actions" },
        el("button", { class: "ghost", type: "button", onclick: () => { state.briefCard = null; state.paneSigs[paneKey] = ""; renderMessages(false); } }, "收起"),
        el("button", { class: "primary", type: "button", onclick: () => {
          state.briefCard = null;
          state.paneSigs[paneKey] = "";
          switchTarget("butler");
          $("chat-text").value = "请帮我详细核对一遍刚才几条主线的最新卡点和预计交付时间。";
          autoGrow($("chat-text"));
          $("chat-text").focus();
        } }, "让 Butler 深查")));
    pane.append(card);
  }

  updateLiveStreamSlotForPane(pane, targetKey, d, false);
  return true;
}

function renderMessages(forceScroll = false, switched = false) {
  const box = $("messages");
  const paneKey = activePaneKey();
  const d = state.channelData;
  const wasNearBottom = forceScroll || (!switched && isNearBottom());

  renderPaneDom(paneKey, d);

  for (const child of box.children) {
    if (child.classList?.contains("msg-pane")) {
      child.hidden = child.dataset.pane !== paneKey;
    }
  }

  if (switched) {
    restorePaneScroll(paneKey, forceScroll);
  } else if (wasNearBottom) {
    scrollMessagesBottom();
  }
  if (state.search.open && state.search.q) applyChatSearch();
}

// ---------- 对话内搜索（严格限定在当前激活面板内） ----------
function openChatSearch() {
  state.search.open = true;
  $("chat-search-bar").hidden = false;
  $("chat-search-input").focus();
  $("chat-search-input").select();
}
function closeChatSearch() {
  state.search.open = false;
  state.search.q = "";
  state.search.hits = [];
  state.search.idx = -1;
  $("chat-search-bar").hidden = true;
  $("chat-search-input").value = "";
  $("chat-search-count").textContent = "";
  $("messages").querySelectorAll(".search-hit, .search-cur").forEach((n) => n.classList.remove("search-hit", "search-cur"));
}
function applyChatSearch() {
  const q = $("chat-search-input").value.trim().toLowerCase();
  state.search.q = q;
  const activePane = getActivePaneEl();
  const nodes = activePane ? [...activePane.querySelectorAll(".msg")] : [];
  nodes.forEach((n) => n.classList.remove("search-hit", "search-cur"));
  if (!q) { state.search.hits = []; state.search.idx = -1; $("chat-search-count").textContent = ""; return; }
  const hits = nodes.filter((n) => (n.textContent || "").toLowerCase().includes(q));
  hits.forEach((n) => n.classList.add("search-hit"));
  state.search.hits = hits;
  state.search.idx = hits.length ? hits.length - 1 : -1;
  focusSearchHit();
}
function focusSearchHit() {
  const { hits, idx } = state.search;
  $("messages").querySelectorAll(".search-cur").forEach((n) => n.classList.remove("search-cur"));
  if (!hits.length || idx < 0) { $("chat-search-count").textContent = state.search.q ? "0 条" : ""; return; }
  const cur = hits[idx];
  cur.classList.add("search-cur");
  cur.scrollIntoView({ behavior: "smooth", block: "center" });
  $("chat-search-count").textContent = `${idx + 1} / ${hits.length}`;
}

// ---------- 斜杠指令菜单 ----------
function updateSlashMenu() {
  const ta = $("chat-text");
  const val = ta.value;
  const menu = $("slash-menu");
  if (!val.startsWith("/") || val.includes("\n") || val.includes(" ")) {
    state.slash.open = false;
    menu.hidden = true;
    return;
  }
  const kw = val.toLowerCase();
  const items = SLASH_COMMANDS.filter((c) => c.cmd.startsWith(kw) || c.desc.includes(kw.slice(1)));
  if (!items.length) { state.slash.open = false; menu.hidden = true; return; }
  state.slash = { open: true, items, idx: Math.min(state.slash.idx, items.length - 1) };
  renderSlashMenu();
}
function renderSlashMenu() {
  const menu = $("slash-menu");
  menu.replaceChildren();
  state.slash.items.forEach((c, idx) => {
    menu.append(el("button", {
      class: `slash-opt ${idx === state.slash.idx ? "active" : ""}`,
      type: "button",
      onclick: () => applySlashCommand(c),
    }, el("span", { class: "slash-cmd" }, c.cmd), el("span", { class: "slash-desc" }, c.desc)));
  });
  menu.hidden = false;
}
function applySlashCommand(c) {
  const ta = $("chat-text");
  state.slash.open = false;
  $("slash-menu").hidden = true;
  if (c.action === "digest") {
    ta.value = ""; autoGrow(ta);
    openSharedDigest("digest");
    return;
  }
  if (c.action === "capsule") {
    ta.value = ""; autoGrow(ta);
    openSharedDigest("capsule");
    return;
  }
  if (c.action === "brief") {
    ta.value = ""; autoGrow(ta);
    $("btn-progress").click();
    return;
  }
  if (c.action === "tokens") {
    ta.value = ""; autoGrow(ta);
    openTokenHub();
    return;
  }
  if (c.action === "arena") {
    const draft = ta.value.startsWith("/arena") ? "" : ta.value.trim();
    ta.value = ""; autoGrow(ta);
    openArenaModal(draft);
    return;
  }
  if (c.action === "vault") {
    ta.value = ""; autoGrow(ta);
    openVaultModal();
    return;
  }
  if (c.action === "warroom") {
    ta.value = ""; autoGrow(ta);
    setLayout("warroom");
    return;
  }
  if (c.action === "handoff_last") {
    ta.value = ""; autoGrow(ta);
    const msgs = state.channelData?.messages || [];
    const lastAgent = [...msgs].reverse().find((m) => m.from === "agent") || msgs[msgs.length - 1];
    if (!lastAgent) { toast("当前对话暂无可转交内容"); return; }
    openHandoff(lastAgent.text || "", state.channelData?.short || "对话");
    return;
  }
  ta.value = c.template || "";
  autoGrow(ta);
  ta.focus();
}

// ---------- Cmd+K 快捷命令面板与独立桌面/手机 App 安装 ----------
async function triggerProgressBrief() {
  try {
    const r = await api("/api/progress-brief");
    state.briefCard = r.data;
    setLayout("workspace");
    setMobileTab("chat");
    setMidTab("chat");
    state.paneSigs[activePaneKey()] = "";
    renderMessages(true);
  } catch (e) { toast(e.message); }
}

async function triggerInstallApp() {
  if (state.deferredInstallPrompt) {
    try {
      state.deferredInstallPrompt.prompt();
      const choice = await state.deferredInstallPrompt.userChoice;
      if (choice?.outcome === "accepted") {
        state.deferredInstallPrompt = null;
        if ($("btn-install-app")) $("btn-install-app").hidden = true;
        toast("Butler 独立应用已安装！");
      }
      return;
    } catch {}
  }
  if (IS_STANDALONE) {
    toast("当前已在 Butler 独立应用窗口中运行");
    return;
  }
  const ua = navigator.userAgent || "";
  if (/Safari/i.test(ua) && !/Chrome|Edg/i.test(ua)) {
    toast("Mac Safari：点菜单栏「文件 → 添加到程序坞」；iPhone：点分享 →「添加到主屏幕」");
  } else {
    toast("Chrome / Edge：点地址栏右侧「安装 Butler」图标即可生成独立桌面应用");
  }
}

function openCmdk() {
  state.cmdk.open = true;
  $("cmdk-input").value = "";
  $("cmdk-modal").hidden = false;
  renderCmdkList("");
  setTimeout(() => $("cmdk-input").focus(), 30);
}
function closeCmdk() { state.cmdk.open = false; $("cmdk-modal").hidden = true; }
function buildCmdkEntries() {
  const entries = [];
  let pIdx = 0;
  for (const t of (state.view?.targets || [])) {
    const kbd = t.primary !== false && pIdx < 5 ? `⌥${++pIdx}` : (t.readonly ? "只读同步" : "24/7 直聊");
    entries.push({
      label: `切到 ${t.short}`,
      sub: kbd,
      kw: `${t.key} ${t.short} ${t.name} ${t.desc}`,
      run: () => { switchTarget(t.key); setMobileTab("chat"); setMidTab("chat"); },
    });
  }
  entries.push(
    { label: "多模型对比", sub: "", kw: "arena compare redteam multi model 多模型 对比 审查 并发 推荐", run: () => openArenaModal() },
    { label: "项目进度", sub: "", kw: "warroom project 数据分析 StudyApp OrbitApp 项目页 项目", run: () => setLayout("warroom") },
    { label: "文件", sub: "", kw: "vault artifact pdf file 产物柜 文件 下载 里程碑 清理", run: () => openVaultModal() },
    { label: "用量统计", sub: "", kw: "token cost usage model vendor 用量 统计 图表 看板", run: () => openTokenHub() },
    { label: "开始新对话（/fresh）", sub: "/fresh", kw: "fresh rollover reset 新开 换代 换脑 清空", run: () => { if (state.channelData?.readonly) { toast("当前对话为只读"); return; } setLayout("workspace"); setMobileTab("chat"); setMidTab("chat"); const ta = $("chat-text"); ta.value = "/fresh"; autoGrow(ta); ta.focus(); } },
    { label: "共享摘要", sub: "全局", kw: "digest summary memory pool 摘要 简报 记忆池 全主控", run: () => openSharedDigest("digest") },
    { label: "新对话交接摘要", sub: "1.5k tok", kw: "summary claude handoff 摘要 交接", run: () => openSharedDigest("capsule") },
    { label: "返回对话", sub: "⌘\\", kw: "workspace focus chat 专注 工作台", run: () => setLayout("workspace") },
    { label: "总览", sub: "⌘\\", kw: "cockpit dashboard overview 总览 三栏", run: () => setLayout("cockpit") },
    { label: "搜索当前对话记录", sub: "⌘F", kw: "search find 搜索", run: () => openChatSearch() },
    { label: "查看最近进展速报", sub: "全局", kw: "progress brief 进展 速报", run: () => triggerProgressBrief() },
    { label: "安装 Butler 为独立桌面 / 手机应用", sub: "PWA", kw: "install app desktop pwa 安装 应用 客户端 桌面", run: () => triggerInstallApp() },
    { label: "切换防窥模糊模式", sub: "Alt+P", kw: "privacy 防窥 隐私", run: () => setPrivacy(!state.privacy) },
  );
  return entries;
}
function renderCmdkList(q) {
  const kw = q.trim().toLowerCase();
  const all = buildCmdkEntries();
  const filtered = kw ? all.filter((e) => (e.label + " " + e.sub + " " + e.kw).toLowerCase().includes(kw)) : all;
  state.cmdk.items = filtered;
  state.cmdk.idx = 0;
  const box = $("cmdk-list");
  box.replaceChildren();
  filtered.forEach((it, idx) => {
    box.append(el("button", {
      class: `cmdk-item ${idx === state.cmdk.idx ? "active" : ""}`,
      type: "button",
      onclick: () => { closeCmdk(); it.run(); },
    }, el("span", { class: "cmdk-item-l" }, it.label), el("span", { class: "cmdk-item-r" }, it.sub)));
  });
}

// ---------- 文件上传 ----------
async function uploadFiles(fileList) {
  const holder = $("chat-files");
  for (const f of [...fileList].slice(0, 6)) {
    if (f.size > 15 * 1024 * 1024) { toast(`${f.name || "文件"} 超过 15MB 上限`); continue; }
    const fname = f.name || `screenshot-${Date.now()}.png`;
    const chip = el("span", { class: "chip" }, `${fname}（上传中…）`);
    holder.append(chip);
    try {
      const r = await api("/api/upload", {
        body: f,
        headers: { "content-type": f.type || "application/octet-stream", "x-filename": encodeURIComponent(fname) },
      });
      state.files.push(r.data.id);
      chip.replaceChildren(fname, el("button", {
        type: "button", "aria-label": "移除",
        onclick: () => { state.files = state.files.filter((x) => x !== r.data.id); chip.remove(); },
      }, "×"));
    } catch (e) { chip.remove(); toast(e.message); }
  }
}

function autoGrow(t) { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 180) + "px"; }

// ---------- 事件绑定 ----------
function bind() {
  // 初始化布局与发送偏好
  try {
    const savedLayout = localStorage.getItem(LAYOUT_KEY);
    setLayout(savedLayout || "workspace");
    const savedTab = localStorage.getItem(TAB_KEY);
    setMobileTab(savedTab || "chat");
    const savedSend = localStorage.getItem(SEND_MODE_KEY);
    setSendOnEnter(savedSend ? savedSend === "enter" : !IS_TOUCH);
    const savedBusyMode = localStorage.getItem("butler_busy_mode");
    if (savedBusyMode === "queue" || savedBusyMode === "steer") state.busyDefaultMode = savedBusyMode;
  } catch {
    setLayout("workspace");
    setSendOnEnter(!IS_TOUCH);
  }

  document.addEventListener("click", (e) => {
    for (const menu of document.querySelectorAll(".compact-menu[open], .msg-more[open]")) {
      if (!menu.contains(e.target) || e.target.closest("button")) menu.open = false;
    }
  });

  document.querySelectorAll("[data-layout-btn]").forEach((b) => { b.onclick = () => setLayout(b.dataset.layoutBtn); });
  $("rail-open-cockpit").onclick = () => setLayout("cockpit");
  $("rail-timeline-toggle").onclick = () => { state.timelineExpanded = !state.timelineExpanded; state.secSigs.rail = ""; renderWorkspaceRail(); };
  if ($("rail-digest-btn")) $("rail-digest-btn").onclick = () => openSharedDigest("digest");
  if ($("btn-token-hub")) $("btn-token-hub").onclick = () => openTokenHub();
  if ($("rail-tok-n")) $("rail-tok-n").onclick = () => openTokenHub();
  if ($("btn-arena")) $("btn-arena").onclick = () => openArenaModal($("chat-text")?.value?.trim() || "");
  if ($("btn-arena-hint")) $("btn-arena-hint").onclick = () => openArenaModal($("chat-text")?.value?.trim() || "");
  if ($("btn-vault")) $("btn-vault").onclick = () => openVaultModal();
  if ($("btn-vault-hint")) $("btn-vault-hint").onclick = () => openVaultModal();
  if ($("btn-install-app")) $("btn-install-app").onclick = triggerInstallApp;

  bindWarRoomVaultArenaAndOps();

  if ($("token-modal")) {
    $("token-modal").addEventListener("click", (e) => { if (e.target.id === "token-modal") closeTokenHub(); });
    $("tok-close-btn").onclick = closeTokenHub;
    $("tok-refresh-btn").onclick = async () => {
      $("tok-refresh-btn").disabled = true;
      await refreshTokenAnalyticsSilently(true);
      $("tok-refresh-btn").disabled = false;
      toast("用量已刷新");
    };
    $("tok-proj-mgr-btn").onclick = () => {
      state.tokHub.projMgrOpen = !state.tokHub.projMgrOpen;
      renderProjectManager();
    };
    document.querySelectorAll("#tok-range-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => {
        state.tokHub.range = b.dataset.range;
        state.tokHub.bucket = "";
        if (b.dataset.range === "72h") state.tokHub.gran = "hour";
        else if (state.tokHub.gran === "hour") state.tokHub.gran = "day";
        renderTokenHub();
      };
    });
    document.querySelectorAll("#tok-gran-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => {
        state.tokHub.gran = b.dataset.gran;
        state.tokHub.bucket = "";
        if (b.dataset.gran === "hour" && state.tokHub.range !== "72h") state.tokHub.range = "72h";
        else if (b.dataset.gran !== "hour" && state.tokHub.range === "72h") state.tokHub.range = "30d";
        renderTokenHub();
      };
    });
    document.querySelectorAll("#tok-metric-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => { state.tokHub.metric = b.dataset.metric; renderTokenHub(); };
    });
    document.querySelectorAll("#tok-stack-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => { state.tokHub.stack = b.dataset.stack; renderTokenHub(); };
    });
    document.querySelectorAll("#tok-detail-tabs .tok-tab").forEach((b) => {
      b.onclick = () => { state.tokHub.tab = b.dataset.tab; renderTokenHub(); };
    });
    const onDatePick = () => {
      state.tokHub.range = "custom";
      state.tokHub.from = $("tok-date-from").value;
      state.tokHub.to = $("tok-date-to").value;
      if (state.tokHub.gran === "hour") state.tokHub.gran = "day";
      state.tokHub.bucket = "";
      renderTokenHub();
    };
    $("tok-date-from").addEventListener("change", onDatePick);
    $("tok-date-to").addEventListener("change", onDatePick);
  }

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    state.deferredInstallPrompt = e;
    if ($("btn-install-app") && !IS_STANDALONE) $("btn-install-app").hidden = false;
  });
  window.addEventListener("appinstalled", () => {
    state.deferredInstallPrompt = null;
    if ($("btn-install-app")) $("btn-install-app").hidden = true;
  });

  // 独立窗口覆盖标题栏（Window Controls Overlay）动态几何同步：自动避让右上角/左上角系统最小化·最大化·关闭按钮
  if (navigator.windowControlsOverlay) {
    const syncWco = () => {
      const wco = navigator.windowControlsOverlay;
      const vis = Boolean(wco?.visible);
      document.body.classList.toggle("is-wco", vis);
      if (vis && typeof wco.getTitlebarAreaRect === "function") {
        const r = wco.getTitlebarAreaRect();
        const rightInset = Math.max(0, Math.round(window.innerWidth - r.x - r.width));
        document.documentElement.style.setProperty("--wco-left", `${Math.max(0, Math.round(r.x))}px`);
        document.documentElement.style.setProperty("--wco-right", `${rightInset}px`);
        document.documentElement.style.setProperty("--wco-height", `${Math.max(32, Math.round(r.height))}px`);
      }
    };
    syncWco();
    navigator.windowControlsOverlay.addEventListener("geometrychange", syncWco);
    window.addEventListener("resize", syncWco);
  }

  $("btn-cmdk").onclick = openCmdk;
  $("cmdk-modal").addEventListener("click", (e) => { if (e.target.id === "cmdk-modal") closeCmdk(); });
  $("cmdk-input").addEventListener("input", (e) => renderCmdkList(e.target.value));
  $("cmdk-input").addEventListener("keydown", (e) => {
    const list = state.cmdk.items;
    if (e.key === "ArrowDown" && list.length) {
      e.preventDefault(); state.cmdk.idx = (state.cmdk.idx + 1) % list.length;
      [...$("cmdk-list").children].forEach((n, i) => n.classList.toggle("active", i === state.cmdk.idx));
    } else if (e.key === "ArrowUp" && list.length) {
      e.preventDefault(); state.cmdk.idx = (state.cmdk.idx - 1 + list.length) % list.length;
      [...$("cmdk-list").children].forEach((n, i) => n.classList.toggle("active", i === state.cmdk.idx));
    } else if (e.key === "Enter" && list[state.cmdk.idx]) {
      e.preventDefault(); const fn = list[state.cmdk.idx].run; closeCmdk(); fn();
    } else if (e.key === "Escape") { e.preventDefault(); closeCmdk(); }
  });

  $("handoff-close").onclick = closeHandoff;
  $("handoff-modal").addEventListener("click", (e) => { if (e.target.id === "handoff-modal") closeHandoff(); });

  $("artifact-close").onclick = closeArtifact;
  $("artifact-copy").onclick = () => { if (state.artifact) copyText(state.artifact.raw, "Markdown 已复制"); };
  $("artifact-comment").onclick = () => {
    if (!state.artifact) return;
    if (state.artifact.memoryPool && state.artifact.memoryTab === "capsule") {
      const ta = $("chat-text");
      ta.value = "请先阅读 ~/shared-chats/memory/CAPSULE.md（近期交接摘要，约 1.5k Token）了解当前进展与注意事项，然后回答我的问题：\n";
      autoGrow(ta);
      ta.focus();
      toast("已引用摘要");
      if (window.innerWidth < 1060) closeArtifact();
      return;
    }
    askInChat(state.artifact.title, `关于文档「${state.artifact.title}」的修改意见：`);
    if (window.innerWidth < 1060) closeArtifact();
  };
  $("artifact-approve").onclick = async () => {
    if (!state.artifact) return;
    if (state.artifact.memoryPool && state.artifact.memoryTab === "capsule") {
      copyText(state.artifact.raw, "已复制摘要");
      return;
    }
    const ttl = state.artifact.title;
    try {
      await sendDirectReply(`我已审阅「${ttl}」，认可方案，请直接执行并回报实测结果。`);
      toast("已发送批准指令");
      if (window.innerWidth < 1060) closeArtifact();
    } catch (e) { toast(e.message); }
  };

  if ($("btn-progress")) $("btn-progress").onclick = triggerProgressBrief;

  try { if (sessionStorage.getItem("butler_privacy") === "1") setPrivacy(true); } catch {}
  $("privacy-toggle").onclick = () => setPrivacy(!state.privacy);

  $("status").onclick = () => {
    if (window.innerWidth < 760) { if (state.layout === "warroom") setLayout("workspace"); setMobileTab("status"); }
    else if (window.innerWidth < 1060) { if (state.layout === "warroom") setLayout("workspace"); setMidTab("status"); }
    else if (state.layout !== "cockpit") { setLayout("cockpit"); setTimeout(() => $("fleet-block").scrollIntoView({ behavior: "smooth" }), 60); }
    else $("fleet-block").scrollIntoView({ behavior: "smooth" });
  };

  document.querySelectorAll("[data-tab-btn]").forEach((b) => { b.onclick = () => { if (state.layout === "warroom") setLayout("workspace"); setMobileTab(b.dataset.tabBtn); }; });
  document.querySelectorAll("[data-mid-tab]").forEach((b) => { b.onclick = () => setMidTab(b.dataset.midTab); });

  $("readonly-to-butler").onclick = () => { switchTarget("butler"); setTimeout(() => $("chat-text").focus(), 100); };
  $("quote-clear").onclick = clearQuote;
  $("chat-stop").onclick = abortActiveTarget;
  $("send-mode-toggle").onclick = () => setSendOnEnter(!state.sendOnEnter);
  if ($("busy-mode-toggle")) {
    $("busy-mode-toggle").onclick = () => setBusyDefaultMode(state.busyDefaultMode === "queue" ? "steer" : "queue");
  }
  if ($("chat-queue-btn")) {
    $("chat-queue-btn").onclick = () => {
      state.forcedDeliveryMode = state.busyDefaultMode === "queue" ? "steer" : "queue";
      $("chat-form").requestSubmit();
    };
  }

  $("btn-slash-hint").onclick = () => {
    if (state.channelData?.readonly) { toast("当前对话为只读"); return; }
    setLayout("workspace"); setMobileTab("chat"); setMidTab("chat");
    const ta = $("chat-text");
    if (!ta.value.startsWith("/")) ta.value = "/";
    ta.focus();
    updateSlashMenu();
  };
  if ($("btn-sync-hint")) $("btn-sync-hint").onclick = () => applySlashCommand(SLASH_COMMANDS[0]);
  if ($("btn-digest-hint")) $("btn-digest-hint").onclick = () => openSharedDigest("digest");
  if ($("btn-plan-hint")) $("btn-plan-hint").onclick = () => applySlashCommand(SLASH_COMMANDS.find((c) => c.cmd === "/plan") || SLASH_COMMANDS[3]);

  // 搜索栏绑定
  $("chat-search-input").addEventListener("input", applyChatSearch);
  $("chat-search-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && state.search.hits.length) {
      e.preventDefault();
      state.search.idx = (state.search.idx + (e.shiftKey ? -1 : 1) + state.search.hits.length) % state.search.hits.length;
      focusSearchHit();
    } else if (e.key === "Escape") { e.preventDefault(); closeChatSearch(); }
  });
  $("chat-search-prev").onclick = () => { if (state.search.hits.length) { state.search.idx = (state.search.idx - 1 + state.search.hits.length) % state.search.hits.length; focusSearchHit(); } };
  $("chat-search-next").onclick = () => { if (state.search.hits.length) { state.search.idx = (state.search.idx + 1) % state.search.hits.length; focusSearchHit(); } };
  $("chat-search-close").onclick = closeChatSearch;

  // 滚动监听显示回底按钮
  $("messages").addEventListener("scroll", () => {
    $("jump-bottom").hidden = isNearBottom();
  });
  $("jump-bottom").onclick = scrollMessagesBottom;

  // 发送消息（支持运行中「⚡ 引导插话 Steer」与「⏳ 排队等待 Queue」双模式 + 0ms 乐观上屏）
  $("chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const forcedMode = state.forcedDeliveryMode || "";
    state.forcedDeliveryMode = "";
    const raw = $("chat-text").value.trim();
    if (!raw && !state.files.length) return;
    if (raw.startsWith("/")) {
      const exact = SLASH_COMMANDS.find((c) => c.cmd === raw.toLowerCase());
      if (exact && exact.action) { applySlashCommand(exact); return; }
    }
    const text = state.quote ? `> ${state.quote.text}\n\n${raw}` : raw;
    const sendTarget = state.activeTarget;
    const sendLegacy = state.legacyThreadId;
    const sendFiles = [...state.files];
    const forwardToButler = Boolean($("forward-butler")?.checked);

    const prevLs = state.liveStreams[sendTarget] || state.channelData?.liveStream || null;
    const wasRunning = Boolean(!sendLegacy && !forwardToButler && (prevLs?.active || state.channelData?.typing));
    const isNativeRemote = state.channelData?.mode === "claude_remote";
    const deliveryMode = wasRunning && !isNativeRemote
      ? (forcedMode || (state.busyDefaultMode === "queue" ? "queue" : "steer"))
      : "direct";

    // 立即清空输入框并乐观渲染（零网络等待）
    $("chat-text").value = ""; autoGrow($("chat-text"));
    $("chat-files").replaceChildren(); state.files = [];
    clearQuote();
    state.slash.open = false; $("slash-menu").hidden = true;

    const nowIso = new Date().toISOString();
    const optId = `opt-me-${Date.now()}`;
    if (!sendLegacy && !forwardToButler && state.channelData && !state.channelData.readonly) {
      const optMsg = { id: optId, from: "me", at: nowIso, text: text || "（见附件）", files: [], source: "optimistic" };
      const nextMsgs = [...(state.channelData.messages || []), optMsg];
      let optStream;
      if (deliveryMode === "queue" && prevLs) {
        optStream = {
          ...prevLs,
          active: true,
          queuedCount: Number(prevLs.queuedCount || 0) + 1,
        };
      } else if (deliveryMode === "steer" && prevLs) {
        optStream = {
          ...prevLs,
          active: true,
          statusText: "⚡ 已发送实时引导，正在保留当前进展并立即转向…",
          queuedCount: 0,
        };
      } else {
        optStream = {
          active: true,
          startedAt: nowIso,
          model: state.channelData.model || "",
          statusText: "正在送达 Mac Studio…",
          draftText: "",
          steps: [],
          queuedCount: 0,
        };
      }
      if (!isNativeRemote) state.liveStreams[sendTarget] = optStream;
      state.channelData = isNativeRemote
        ? { ...state.channelData, messages: nextMsgs }
        : { ...state.channelData, typing: true, progress: optStream.statusText, startedAt: optStream.startedAt || nowIso, liveStream: optStream, messages: nextMsgs };
      state.channels[sendTarget] = state.channelData;
      renderChatHeader();
      renderMessages(true);
    }

    const btn = $("chat-send"); btn.disabled = true;
    if ($("chat-queue-btn")) $("chat-queue-btn").disabled = true;
    try {
      if (sendTarget === "butler" && sendLegacy) {
        await api(`/api/chats/${sendLegacy}/messages`, { body: { text, files: sendFiles } });
        await loadActiveChannel(true);
      } else {
        const res = await api(`/api/targets/${encodeURIComponent(sendTarget)}/messages`, {
          body: { text, files: sendFiles, forwardToButler, deliveryMode },
        });
        if (res?.data?.delivery === "remote") {
          toast("已提交至原生 Claude 通道，回复从原会话同步");
          delete state.liveStreams[sendTarget];
        } else if (res?.data?.delivery === "steer") {
          toast("⚡ 已实时引导当前会话立即转向");
        } else if (res?.data?.delivery === "queue") {
          toast(`⏳ 已加入队列（第 ${res.data.queuedCount || 1} 条，本轮跑完自动接续）`);
        }
        if (res?.data?.channel) {
          state.channels[sendTarget] = res.data.channel;
          if (res.data.channel.liveStream?.active) state.liveStreams[sendTarget] = res.data.channel.liveStream;
          saveChannelsCache();
          if (state.activeTarget === sendTarget && !state.legacyThreadId) {
            state.channelData = res.data.channel;
            renderChatHeader();
            renderMessages(true);
          }
        } else {
          await loadActiveChannel(true, true);
        }
      }
      void loadView();
    } catch (err) {
      toast(err.message);
      if (state.channels[sendTarget]?.messages) {
        state.channels[sendTarget].messages = state.channels[sendTarget].messages.filter((m) => m.id !== optId);
        if (!wasRunning) delete state.liveStreams[sendTarget];
        if (state.activeTarget === sendTarget) {
          state.channelData = state.channels[sendTarget];
          renderChatHeader();
          renderMessages(false);
        }
      }
      if (!$("chat-text").value) { $("chat-text").value = raw; autoGrow($("chat-text")); }
    } finally {
      btn.disabled = false;
      if ($("chat-queue-btn")) $("chat-queue-btn").disabled = false;
    }
  });

  const ta = $("chat-text");
  ta.addEventListener("input", () => { autoGrow(ta); updateSlashMenu(); });
  ta.addEventListener("keydown", (e) => {
    if (state.slash.open) {
      if (e.key === "ArrowDown") { e.preventDefault(); state.slash.idx = (state.slash.idx + 1) % state.slash.items.length; renderSlashMenu(); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); state.slash.idx = (state.slash.idx - 1 + state.slash.items.length) % state.slash.items.length; renderSlashMenu(); return; }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); applySlashCommand(state.slash.items[state.slash.idx]); return; }
      if (e.key === "Escape") { e.preventDefault(); state.slash.open = false; $("slash-menu").hidden = true; return; }
    }
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter" && e.altKey && !e.shiftKey) {
      e.preventDefault();
      state.forcedDeliveryMode = state.busyDefaultMode === "queue" ? "steer" : "queue";
      $("chat-form").requestSubmit();
      return;
    }
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); $("chat-form").requestSubmit(); return; }
    if (e.key === "Enter" && state.sendOnEnter && !e.shiftKey) { e.preventDefault(); $("chat-form").requestSubmit(); }
  });

  ta.addEventListener("paste", (e) => {
    const items = [...(e.clipboardData?.items || [])];
    const imgs = items.filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
    if (imgs.length) { e.preventDefault(); uploadFiles(imgs); }
  });
  $("chat-file").addEventListener("change", (e) => { uploadFiles(e.target.files); e.target.value = ""; });

  const shell = $("chat-shell");
  let dragDepth = 0;
  shell.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { dragDepth++; $("drop-overlay").hidden = false; } });
  shell.addEventListener("dragover", (e) => { if (e.dataTransfer?.types?.includes("Files")) e.preventDefault(); });
  shell.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("drop-overlay").hidden = true; });
  shell.addEventListener("drop", (e) => {
    e.preventDefault(); dragDepth = 0; $("drop-overlay").hidden = true;
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });

  $("devices-box").addEventListener("toggle", () => { if ($("devices-box").open) loadDevices(); });
  $("logout").onclick = async () => {
    if (!confirm("退出当前设备登录？")) return;
    await api("/api/logout", { body: {} }).catch(() => {});
    location.href = "/login.html";
  };

  $("lb-close").onclick = closeLightbox;
  $("lightbox").addEventListener("click", (e) => { if (e.target.id === "lightbox") closeLightbox(); });
  $("lb-prev").onclick = () => { state.lightbox.idx = (state.lightbox.idx - 1 + state.lightbox.items.length) % state.lightbox.items.length; renderLightbox(); };
  $("lb-next").onclick = () => { state.lightbox.idx = (state.lightbox.idx + 1) % state.lightbox.items.length; renderLightbox(); };

  // 全局快捷键：Alt+1~5 秒切五大主控、⌘K 快切、⌘\ 切布局、Alt+P 防窥、Esc 关浮层
  document.addEventListener("keydown", (e) => {
    if ((e.altKey || (IS_STANDALONE && (e.metaKey || e.ctrlKey))) && !e.shiftKey && /^[1-5]$/.test(e.key)) {
      const primary = (state.view?.targets || []).filter((t) => t.primary !== false);
      const picked = primary[Number(e.key) - 1];
      if (picked) {
        e.preventDefault();
        switchTarget(picked.key);
        setMobileTab("chat");
        setMidTab("chat");
        return;
      }
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault(); state.cmdk.open ? closeCmdk() : openCmdk(); return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "\\") {
      e.preventDefault(); setLayout(state.layout === "workspace" ? "cockpit" : "workspace"); return;
    }
    if (e.altKey && e.key.toLowerCase() === "p") {
      e.preventDefault(); setPrivacy(!state.privacy); return;
    }
    if (e.key === "Escape") {
      const menu = document.querySelector(".compact-menu[open], .msg-more[open]");
      if (menu) { menu.open = false; menu.querySelector("summary")?.focus(); e.preventDefault(); return; }
      if (!$("lightbox").hidden) { closeLightbox(); return; }
      if (state.cmdk.open) { closeCmdk(); return; }
      if (!$("handoff-modal").hidden) { closeHandoff(); return; }
      if (state.arena.open) { closeArenaModal(); return; }
      if (state.vault.open) { closeVaultModal(); return; }
      if (state.tokHub.open) { closeTokenHub(); return; }
      if (state.search.open) { closeChatSearch(); return; }
      if (state.artifact) { closeArtifact(); return; }
    }
    if (!$("lightbox").hidden) {
      if (e.key === "ArrowLeft") $("lb-prev").click();
      else if (e.key === "ArrowRight") $("lb-next").click();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { void loadView(); void loadAllChannels(false); }
  });

  // 实时计时器每秒刷新运行耗时（仅在当前频道运行中轻刷新）
  state.liveTickTimer = setInterval(() => {
    const ls = state.liveStreams[state.activeTarget] || state.channelData?.liveStream;
    if (ls?.active || state.channelData?.typing) {
      renderChatHeader();
      updateLiveStreamSlot();
    }
  }, 1500);
}

// ---------- 项目进度页 + 文件柜 + 多模型对比 + 手动维护 ----------
function fmtBytes(n) {
  const v = Number(n || 0);
  if (!isFinite(v) || v <= 0) return "0 B";
  if (v >= 1024 ** 3) return (v / 1024 ** 3).toFixed(2) + " GB";
  if (v >= 1024 ** 2) return (v / 1024 ** 2).toFixed(1) + " MB";
  if (v >= 1024) return Math.round(v / 1024) + " KB";
  return v + " B";
}

const PROJECT_CONTROLLERS = {
  "orbitapp": [
    { key: "oldmbp-opus", label: "切入 Opus 5.5 主控" },
    { key: "sol-62", label: "切入 Sol 6.2 主控" },
  ],
  "butler-fleet": [
    { key: "butler", label: "切入 Butler 主脑" },
    { key: "carbon", label: "切入 Carbon 主控" },
    { key: "fable", label: "切入 Fable 主控" },
  ],
  "data-desk": [
    { key: "data-desk", label: "打开 WinBox 原 数据分析对话" },
  ],
  "learning-coach": [
    { key: "butler", label: "切入 Butler 主脑统筹" },
    { key: "oldmbp-opus", label: "切入 Opus 主控攻坚" },
  ],
  "writing-lab": [
    { key: "carbon", label: "切入 Carbon 写作与审校" },
    { key: "fable", label: "切入 Fable 深度润色" },
  ],
  "investing": [
    { key: "butler", label: "切入 Butler 投研跟踪" },
  ],
};

// ---------- 项目页 · 系统视图 ----------
// 数据是调度程序每轮写下的运行记录（fleet/dispatch_shadow.py → BUTLER_SYSTEM.json，随项目进度数据一起上报）。
// 这里只显示，不推断：「正在做」只算任务状态是 running 的卡。
const SYS_RISK = { done: "已完成", on_track: "正常", at_risk: "有风险", late: "已超期", later: "还没轮到" };
const SYS_LANE = { ready: "可以派", main: "等主会话", owner: "等负责人或真机", dep: "等别的卡或 PR", closing: "该关单", unclear: "看不出下一步", held: "按指示暂停" };

function sysCard(title, meta, ...kids) {
  return el("section", { class: "block wr-card" },
    el("div", { class: "wr-card-head" }, el("h3", {}, title), meta ? el("span", { class: "head-meta" }, meta) : null),
    ...kids);
}
function sysItem(top, right, sub) {
  return el("div", { class: "wr-item" },
    el("div", { class: "wr-item-top" }, el("span", {}, top), right ? el("span", { class: "head-meta" }, right) : null),
    sub ? el("div", { class: "tok-card-sub" }, sub) : null);
}
function sysClock(iso) {
  const t = new Date(iso);
  return Number.isNaN(t.getTime()) ? "" : t.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function renderSystemRoom(sys, grid) {
  if (!sys || !sys.updated_at) {
    grid.replaceChildren(el("p", { class: "empty" }, "调度核心还没有上报数据。"));
    return;
  }
  const ends = Object.values(sys.ends || {});
  const sum = (k) => ends.reduce((n, e) => n + (k === "running" ? (e.running || []).length : (e[k] || 0)), 0);
  const staleMin = Math.max(0, Math.round((Date.now() - Date.parse(sys.updated_at)) / 60000));
  const live = sys.live || {};
  const mode = live.dispatch ? (live.close ? (live.plan ? "程序自己开单、派单、关单" : "程序自己派单、关单") : "程序自己派单") : "只出清单，不派单";
  const kpi = (lbl, val, sub, cls) => el("div", { class: "tok-kpi" },
    el("div", { class: "tok-kpi-lbl" }, lbl),
    el("div", { class: `tok-kpi-val ${cls || ""}` }, String(val)),
    el("div", { class: "tok-kpi-sub" }, sub));
  const top = el("div", { style: "grid-column:1/-1;display:grid;gap:8px" },
    el("div", { class: "tok-kpi-grid" },
      kpi("正在做", sum("running"), "有任务真的在跑的卡", "ok"),
      kpi("可以派", sum("ready"), "agent 现在就能接"),
      kpi("等主会话", sum("main"), "生产、签名、发版"),
      kpi("等负责人", sum("owner"), "到场、真机或拍板")),
    el("div", { class: "head-meta" },
      `${mode} · 未完成 ${sys.total_open} 张 · ${staleMin <= 1 ? "刚刚更新" : `${staleMin} 分钟前更新`}${staleMin > 15 ? "（调度核心可能停了）" : ""}`));

  // 真实产出：只数真的开工和交付，不数评论
  const out = sys.output || {};
  const outBox = el("div", { class: "wr-pr-list" });
  for (const [k, lbl] of [["h1", "近 1 小时"], ["h6", "近 6 小时"], ["h24", "近 24 小时"]]) {
    const o = out[k];
    if (!o) continue;
    outBox.append(sysItem(lbl, `开工 ${o.started} · 做完 ${o.finished}`,
      `派出 ${o.dispatched} · 空跑或失败 ${o.empty_or_failed} · 关单 ${o.closed} · 合并 PR ${o.pr_merged ?? "—"} · 达标指标 ${o.criteria_met} · 干活 ${o.work_minutes} 分钟`));
    // 在线不等于在干活：这一行只用运行记录算。工位闲着是因为没有合格的活，还是有活没派，看最后一项
    if (o.avg_working != null) outBox.append(el("div", { class: "tok-card-sub" },
      `平均同时在干 ${o.avg_working} 个工位` +
      (o.wait_min_median != null ? ` · 卡有变动到派出：中位 ${o.wait_min_median} 分钟，九成在 ${o.wait_min_p90} 分钟内` : "") +
      (o.rounds ? ` · 程序每轮中位 ${o.round_secs_median} 秒 · ${o.rounds} 轮里有 ${o.rounds_work_left} 轮结束时还剩能派没派的卡` : "")));
  }
  if ((sys.idle || []).length) outBox.append(el("div", { class: "tok-card-sub" }, "没在做的卡，按谁动一下就能往前走分："));
  for (const g of sys.idle || []) outBox.append(sysItem(g.why, `${g.n} 张`, (g.cards || []).join("、")));
  if (!outBox.children.length) outBox.append(el("p", { class: "empty" }, "调度核心还没有上报产出数据。"));
  const outCard = sysCard("真实产出", out.hours_since_start != null ? `上次开工在 ${out.hours_since_start} 小时前` : "还没有开工记录", outBox,
    el("div", { class: "tok-card-sub" }, `${out.online ?? "—"}/${out.agents ?? "—"} 个 agent 在线，${(out.working_now || []).length} 个正在干活。数字来自派单记录和任务运行记录。`));

  // 路线图
  const road = sys.roadmap || {};
  const roadBox = el("div", { class: "wr-pr-list" });
  for (const m of road.milestones || []) {
    roadBox.append(sysItem(
      m.name,
      m.due ? `截止 ${m.due.slice(5)}` : "没有截止日",
      `${SYS_RISK[m.risk] || m.risk}：${m.why} · 完成 ${m.done}/${m.total}${m.criteria.length ? ` · 验收指标 ${m.criteria_met}/${m.criteria.length}` : ""}`));
    // 没达标的指标现在卡在谁手里：只有「只等你」和「只等生产窗口」两类需要人动，其余程序自己在推
    const gapWord = { agent: "agent 还在做", owner: "只等你本人或真机", main: "只等生产窗口或签发", dep: "等前置卡", evidence: "卡做完了但没有达标证据（每天派异厂复核）", nocard: "没人承接" };
    const gp = Object.entries(m.gaps || {}).map(([k, ids]) => `${gapWord[k] || k} ${ids.length} 条${k === "agent" || k === "dep" ? "" : `（${ids.join("、")}）`}`);
    if (gp.length) roadBox.append(el("div", { class: "tok-card-sub" }, `没达标的 ${m.criteria.length - m.criteria_met} 条指标卡在谁手里：${gp.join(" · ")}`));
  }
  const cur = (road.milestones || []).find((m) => m.key === road.current);
  if (cur && cur.critical.length) {
    roadBox.append(el("div", { class: "tok-card-sub" }, `主线在「${cur.name}」，关键路径：`));
    for (const c of cur.critical.slice(0, 6)) {
      roadBox.append(sysItem(`${c.id} ${c.title}`, `闲置 ${c.idle_hours ?? "—"} 小时`,
        `${{ agent_qa: "等验收", agent_build: "agent 在做或可做", main_session: "等主会话", owner: "等负责人或真机", wait_dep: "等别的卡或 PR", close: "该关单", parent: "总卡" }[c.lane] || "还没判断"}${c.blocks ? ` · 挡着 ${c.blocks} 张` : ""}`));
    }
    for (const st of ["没有工单承接", "工单做完了，还没有达标证据"]) {
      const gaps = cur.criteria.filter((x) => x.state === st);
      if (gaps.length) roadBox.append(el("div", { class: "tok-card-sub" }, `${st}的验收指标（${gaps.length} 条）：${gaps.map((x) => x.text).join("；")}`));
    }
  }
  for (const dv of road.directives || []) {
    roadBox.append(sysItem(`现行指示 ${dv.id}：${dv.text}`, (dv.at || "").slice(5, 10), dv.until ? `到 ${dv.until}` : ""));
  }
  if (!roadBox.children.length) roadBox.append(el("p", { class: "empty" }, "路线卡上还没有路线数据。"));
  const roadCard = sysCard("路线图", road.orphans?.length ? `${road.orphans.length} 张卡没有归属` : "", roadBox,
    el("div", { class: "tok-card-sub" }, "要调整：在路线卡 TON-2295 上评论「路线指示：……」，下一轮生效。"));

  // 规划和开单：指标有没有卡承接、程序为什么开了哪张卡、还有什么依据在等
  const pl = sys.planning || {};
  const planBox = el("div", { class: "wr-pr-list" });
  for (const m of pl.coverage || []) {
    if (!m.criteria) continue;
    planBox.append(sysItem(m.name, `指标 ${m.met}/${m.criteria} 达成`,
      `有卡在做 ${m.carried} · 做完还没证据 ${m.unproven} · 没人承接 ${m.uncovered}${(m.parallel || []).length ? ` · 现在能并行派 ${m.parallel.length} 张` : ""}`));
  }
  if ((pl.waiting || []).length) planBox.append(el("div", { class: "tok-card-sub" }, "在等开单的依据："));
  for (const w of pl.waiting || []) planBox.append(sysItem(w.evidence, w.source, w.state));
  if ((pl.decisions || []).length) planBox.append(el("div", { class: "tok-card-sub" }, "最近的开单决定："));
  for (const d of (pl.decisions || []).slice(-8).reverse()) {
    planBox.append(sysItem(`${d.what} ${d.card || ""} ${d.title || ""}`.trim(), sysClock(d.at), [d.source, d.note].filter(Boolean).join(" · ")));
  }
  for (const x of pl.stranded || []) planBox.append(sysItem(`${x.card} 开出后没有着落`, "", x.why));
  const sup = Object.entries(pl.support || {}).map(([k, n]) => `${k} ${n} 张`).join(" · ");
  if (sup) planBox.append(el("div", { class: "tok-card-sub" }, `支持性工作（不算进产品版本）：${sup}`));
  if (!planBox.children.length) planBox.append(el("p", { class: "empty" }, "调度核心还没有上报规划数据。"));
  const planCard = sysCard("规划和开单", pl.live === false ? "开关没开，只列依据" : `24 小时开了 ${pl.created_24h ?? 0} 张 · 并入已有的卡 ${pl.linked_24h ?? 0} 次`, planBox,
    el("div", { class: "tok-card-sub" }, "提新需求：在路线卡 TON-2295 上评论「新需求：……」。卡由程序校验后开，模型只提建议；同一件事不会开第二张。"));

  // 四端
  const endBox = el("div", { class: "wr-pr-list" });
  for (const e of ends) {
    const waiting = [["可以派", e.ready], ["排队没开工", e.queued], ["等主会话", e.main], ["等负责人", e.owner], ["等依赖", e.dep], ["按指示暂停", e.held], ["该关单", e.closing]]
      .filter(([, n]) => n).map(([k, n]) => `${k} ${n}`).join(" · ");
    if (!e.running.length && !waiting) continue;
    const item = sysItem(e.name, e.running.length ? `在做 ${e.running.length}` : "没有在做的", waiting || "没有在等的");
    for (const r of e.running) item.append(el("div", { class: "tok-card-sub" }, `${r.card} ${r.title}（${r.agents.join("、")}）`));
    endBox.append(item);
  }
  if (!endBox.children.length) endBox.append(el("p", { class: "empty" }, "现在没有未完成的卡。"));

  // 只有负责人、只有主会话能做的，按一次能做完的分组
  const batchCard = (title, groups, emptyText, foot) => {
    const box = el("div", { class: "wr-pr-list" });
    let n = 0;
    for (const g of groups || []) {
      n += g.cards.length;
      const item = sysItem(g.title, `${g.cards.length} 张`, "");
      for (const c of g.cards) item.append(el("div", { class: "tok-card-sub" }, `${c.card} ${c.title}：${c.next}`));
      box.append(item);
    }
    if (!n) box.append(el("p", { class: "empty" }, emptyText));
    return sysCard(title, n ? `${n} 张` : "", box, foot ? el("div", { class: "tok-card-sub" }, foot) : null);
  };
  const ownerCard = batchCard("要你本人的", (sys.batches || {}).owner, "现在没有要你本人处理的。",
    sys.owner_card ? `逐项清单和怎么答复都在 ${sys.owner_card}，在那张卡上回一句就行。` : "");
  const mainCard = batchCard("等主会话的", (sys.batches || {}).main_session, "现在没有等主会话的。");

  // 卡为什么在等（要你本人的、等主会话的已经列在上面两张里）
  const waits = (sys.waits || []).filter((w) => !sys.batches || (w.lane !== "owner" && w.lane !== "main")).sort((a, b) => (a.lane === "ready" ? 0 : 1) - (b.lane === "ready" ? 0 : 1));
  const waitBox = el("div", { class: "wr-pr-list" });
  const showAll = state.warroom.sysAllWaits;
  for (const w of waits.slice(0, showAll ? 200 : 12)) {
    waitBox.append(sysItem(`${w.card} ${w.title}`, `闲置 ${w.idle_hours ?? "—"} 小时`, `${w.why}。接下来：${w.next}`));
  }
  if (!waits.length) waitBox.append(el("p", { class: "empty" }, "没有在等的卡。"));
  if (waits.length > 12) {
    waitBox.append(el("button", { class: "mini-btn", type: "button", onclick: () => { state.warroom.sysAllWaits = !showAll; renderWarRoom(); } },
      showAll ? "只看前 12 张" : `看全部 ${waits.length} 张`));
  }

  // 七台机器
  const macBox = el("div", { class: "wr-pr-list" });
  for (const m of sys.machines || []) {
    const item = sysItem(`${m.name} · ${m.role}`, `在跑 ${m.working.length} / 上限 ${m.wip}`,
      `${m.online}/${m.agents} 个 agent 在线 · ${(m.vendors || []).join("、") || "没有 agent"}${(m.busy || []).includes("tart-vm") ? " · 虚拟机机位已满" : ""}`);
    for (const w of m.working) item.append(el("div", { class: "tok-card-sub" }, `${w.agent}：${w.card} ${w.title}`));
    // 在线只说明守护进程连着；这一行说的是这台机器上这个厂商 7 天内有没有真做完过活
    const vn = { antigravity: "Gemini", claude: "Claude", codex: "Codex", grok: "Grok", codebuddy: "CodeBuddy" };
    const pv = (m.proven || []).map((x) => ({ ...x, vendor: vn[x.vendor] || x.vendor }));
    const pick = (st) => pv.filter((x) => x.state === st);
    const pvLine = [
      pick("ok").length ? `7 天内真做完过活：${pick("ok").map((x) => `${x.vendor} ${x.n} 件`).join("、")}` : (pv.length ? "7 天内没有哪个厂商在这台机器上做完过活" : ""),
      pick("fault").length ? `上一次没跑成：${pick("fault").map((x) => `${x.vendor}（${x.why}，${sysClock(x.at)}）`).join("、")}` : "",
      pick("unproven").length ? `在线但没证实能调用：${pick("unproven").map((x) => x.vendor).join("、")}` : "",
      pick("stopped").length ? `按你的指示停用：${pick("stopped").map((x) => x.vendor).join("、")}` : ""].filter(Boolean).join(" · ");
    if (pvLine) item.append(el("div", { class: "tok-card-sub" }, pvLine));
    macBox.append(item);
  }

  // 额度
  const q = sys.quota || {};
  const quotaBox = el("div", { class: "wr-pr-list" });
  for (const [fam, v] of Object.entries(q.families || {})) {
    quotaBox.append(sysItem(fam, `${v.assign_now && q.fresh ? "可以派" : "停派"}${v.used_pct != null ? ` · 已用 ${Math.round(v.used_pct)}%` : ""}`, v.why || ""));
  }
  if (!quotaBox.children.length) quotaBox.append(el("p", { class: "empty" }, "读不到额度分配表，本轮一单都不放行。"));

  // 调度决定
  const decBox = el("div", { class: "wr-pr-list" });
  for (const dn of (sys.decisions || []).slice(-14).reverse()) {
    decBox.append(sysItem(`${dn.what} ${dn.card || ""}${dn.agent ? ` → ${dn.agent}` : ""}`, sysClock(dn.at), [dn.machine, dn.note].filter(Boolean).join(" · ")));
  }
  if (!decBox.children.length) decBox.append(el("p", { class: "empty" }, "最近 24 小时程序没有动过卡。"));

  // 故障
  const f = sys.faults || {};
  const faultBox = el("div", { class: "wr-pr-list" });
  for (const p of f.problems || []) faultBox.append(sysItem(p, "", ""));
  const ci = sys.ci || {};
  if (ci.missing) faultBox.append(sysItem("CI 看守还没有上报", "", "自托管机器池的在线和回退情况现在看不到"));
  for (const a of ci.alerts || []) if (a.level === "warn") faultBox.append(sysItem(`CI：${a.text}`, a.card || "", ""));
  for (const d of ci.did || []) faultBox.append(sysItem(`CI 看守：${d}`, sysClock(ci.updated_at), ""));
  for (const h of f.agent_holds || []) faultBox.append(sysItem(`${h.agent} 暂停派单`, `到 ${sysClock(h.hold_until)}`, h.reason || ""));
  for (const x of f.quarantine || []) faultBox.append(sysItem(`${x.card} 已隔离`, `到 ${sysClock(x.until)} 自动放回`, x.reason || ""));
  for (const l of f.pending || []) faultBox.append(sysItem(`${l.card} 已派给 ${l.agent}，还没开工`, sysClock(l.issued_at), "三分钟内没有任务记录会自动改派"));
  if (!faultBox.children.length) faultBox.append(el("p", { class: "empty" }, "现在没有故障。"));

  // 模型实测：分级真题、真实派单的成本、新型号去留、三厂全停时的备用
  const it = sys.intel || {};
  const itBox = el("div", { class: "wr-pr-list" });
  for (const h of it.holds || []) faultBox.append(sysItem(`${h.what.replace("vendor:", "厂商 ").replace("model:", "型号 ").replace("runtime:", "登录 ")} 暂停派单`, `到 ${sysClock(h.until)} 自动恢复`, `${h.kind}${h.why ? "：" + h.why : ""}`));
  if (faultBox.querySelector(".wr-item") && faultBox.querySelector("p.empty")) faultBox.querySelector("p.empty").remove();
  const pct = v => (v == null ? "未知" : `${Math.round(v * 100)}%`);
  const lvl = (m, e) => (e ? `${m} · ${e}` : m);
  // the two hardest levels are what tells models apart: those measured there first, by that score
  const grades = (it.grades || []).slice().sort((a, b) => (b.hard ?? -1) - (a.hard ?? -1) || (b.score || 0) - (a.score || 0) || (a.median_s || 0) - (b.median_s || 0));
  const hardOnes = grades.filter(g => g.hard != null).map(g => g.hard);
  if (grades.length) itBox.append(el("div", { class: "tok-card-sub" }, `分级真题（同一套 13 道，先按最难两级的分排）：${hardOnes.length} 组测到了最难两级，分数从 ${Math.round(Math.max(...hardOnes, 0) * 100)} 到 ${Math.round(Math.min(...hardOnes, 1) * 100)}；${grades.length - hardOnes.length} 组还没测到。`));
  for (const g of grades.slice(0, 32)) {
    itBox.append(sysItem(lvl(g.model, g.effort), !g.answered ? "没测成" : g.band === "多数没答" ? `多数没答上（${g.answered}/${g.tasks}）` : `${g.band} 档 · ${Math.round((g.score || 0) * 100)} 分`,
      [g.hard != null ? `最难两级 ${Math.round(g.hard * 100)} 分` : "最难两级还没测", `答了 ${g.answered}/${g.tasks} 题`, g.rework != null ? `返工 ${pct(g.rework)}` : "", g.median_s != null ? `中位 ${g.median_s} 秒` : "",
        ""].filter(Boolean).join(" · ")));
  }
  const usage = it.subscription || {};
  if (usage.pools?.length) {
    itBox.append(el("div", { class: "tok-card-sub" }, "厂商订阅额度 · 各周期独立记账"));
    for (const p of usage.pools) {
      itBox.append(sysItem(p.pool, p.fresh ? `已用 ${p.used_pct}% · 剩余 ${Number((100-p.used_pct).toFixed(4))}%` : "读数过期或周期未知",
        [p.at ? `实读 ${sysClock(p.at)}` : "", p.reset ? `重置 ${sysClock(p.reset)}` : "",
         p.delta_pp != null ? `较上次 +${p.delta_pp} 个百分点` : "",
         p.delta_units != null ? `官方单位 +${p.delta_units.toLocaleString()}` : "",
         p.coobserved?.contained_runs ? `同期观测 ${p.coobserved.contained_runs} 次终止运行（非额度归因）` : "",
         p.official_units ? `官方额度单位 ${p.official_units.used.toLocaleString()}/${p.official_units.total.toLocaleString()}` : ""].filter(Boolean).join(" · ")));
    }
  }
  if (usage.families?.length) {
    itBox.append(el("div", { class: "tok-card-sub" }, "近 24 小时 · Multica 已观测终止运行（含失败重试，与会话账本不相加）"));
    for (const r of usage.families) {
      itBox.append(sysItem(r.family, `完整上报 ${r.complete}/${r.runs} 次`,
        [`新输入 ${fmtTok(r.input_tokens)}`, `缓存写 ${fmtTok(r.cache_write_tokens)}`, `缓存读 ${fmtTok(r.cache_read_tokens)}`, `输出 ${fmtTok(r.output_tokens)}`,
         r.complete < r.runs ? "只汇总已知字段，非全账户总量" : "",
         r.native_offpeak_candidates ? `原生 Code 整段位于优惠窗口 ${r.native_offpeak_candidates} 次（不等于已证实享受折扣）` : ""].filter(Boolean).join(" · ")));
    }
    if (usage.models?.length) {
      const modelDetails = el("details", {});
      modelDetails.append(el("summary", {class:"tok-card-sub"}, "分型号 Token 明细"));
      for (const r of usage.models) modelDetails.append(sysItem(
        `${r.family || "通道未识别"} · ${r.model || "型号未上报"}`, `完整字段 ${r.complete_records}/${r.records}`,
        `新输入 ${fmtTok(r.input_tokens)} · 缓存写 ${fmtTok(r.cache_write_tokens)} · 缓存读 ${fmtTok(r.cache_read_tokens)} · 输出 ${fmtTok(r.output_tokens)}`));
      itBox.append(modelDetails);
    }
  }
  const profs = (it.profiles || []).slice().sort((x, y) => y.n - x.n).slice(0, 6);
  if (profs.length) itBox.append(el("div", { class: "tok-card-sub" }, "真实派单的交付记录："));
  for (const p of profs) {
    itBox.append(sysItem(`${lvl(p.model, p.effort === "*" ? "" : p.effort)} · ${(it.domains || {})[p.domain] || p.domain}`, `交付 ${p.ok}/${p.n}`,
      [p.median_min != null ? `中位 ${p.median_min} 分钟` : "", p.checked ? `异厂验收通过 ${p.passed} 退回 ${p.returned}` : "", p.outside_faults ? `外部原因失败 ${p.outside_faults} 次不计` : "", p.trust].filter(Boolean).join(" · ")));
  }
  const fresh = (it.models || []).filter(m => !["pooled", "discovered"].includes(m.state));
  if (fresh.length) itBox.append(el("div", { class: "tok-card-sub" }, "新型号的去留："));
  for (const m of fresh.slice(0, 10)) itBox.append(sysItem(m.name, m.state_text, m.note || (m.bench ? `自测 ${m.bench.passed}/${m.bench.tasks}` : "")));
  const sb = it.standby || {};
  if (sb.rule) {
    const seats = sb.seats || [];
    itBox.append(sysItem("三家主力厂商同时停派时", seats.some(x => x.passed) ? `备用工位 ${seats.filter(x => x.passed).length}/${seats.length} 个过线` : "备用工位的型号还没过线，不派",
      [seats.map(x => `${x.name}（${x.model || "型号未知"}，${x.passed ? "过线" : "没过线"}）`).join("、"), sb.last_drill ? `上次演练 ${new Date(sb.last_drill).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false })}` : "还没有演练过",
        (sb.handed_30d || []).length ? `30 天内交给备用工位 ${sb.handed_30d.length} 张：${sb.handed_30d.map(x => `${x.card}→${x.to}`).join("、")}` : "", "只提 PR 不合并，别家厂商验收后才关"].filter(Boolean).join(" · ")));
  }
  const seen = (it.models || []).filter(m => m.state === "discovered").length;
  if (!itBox.children.length) itBox.append(el("p", { class: "empty" }, "模型记录还没有数据。"));
  const ck = it.checked || {};
  const itCard = sysCard("模型实测", `在用 ${(it.models || []).filter(m => m.state === "pooled").length} 个 · 真题 ${grades.length} 组 · 异厂验收通过 ${ck.passed ?? 0} 退回 ${ck.returned ?? 0}`, itBox,
    el("div", { class: "tok-card-sub" }, [`排序只看我们自己的派单、验收和自测记录。`,
      "派单按官方订阅额度门禁和独立验收、完成时间选模型；不把 Token 或 API 价格换算成订阅额度。",
      `厂商页上另有 ${seen} 个型号本机还用不了。程序自己问模型的顺序：${(it.judge_order || []).join(" → ") || "本轮没有放行的厂商"}`].filter(Boolean).join("")));

  // 工具、磁盘和淘汰
  const up = sys.upkeep || {};
  const upBox = el("div", { class: "wr-pr-list" });
  const ruleWord = { "xcode-derived": "Xcode 构建产物", "agent-runs": "旧工作区里已结束的运行目录" };
  for (const d of up.disks || []) {
    if (!d.reached) { upBox.append(sysItem(d.machine, "连不上", "")); continue; }
    const vols = (d.volumes || []).map(v => `${v.mount} 剩 ${v.free_gb}/${v.total_gb} GB${v.gb_per_day != null ? `（每天${v.gb_per_day > 0 ? "少" : "多"} ${Math.abs(v.gb_per_day)}）` : ""}`);
    upBox.append(sysItem(d.machine, d.short ? "低于水位" : `${(d.volumes || []).length || 1} 块盘`,
      [vols.join("；") || `剩 ${d.free_gb} / ${d.total_gb} GB`, (d.top || []).slice(0, 4).map(x => `${x.what} ${x.gb} GB`).join("、")].filter(Boolean).join(" · 占用最多：")));
  }
  // 各家命令行客户端：落后的写明是哪台、为什么；只看不动的账户不算落后
  const cl = up.clients || {};
  for (const c of cl.lines || []) {
    const late = (c.machines || []).filter(m => m.late && m.ours !== false);
    const seenOnly = (c.machines || []).filter(m => m.late && m.ours === false);
    const vers = [...new Set((c.machines || []).map(m => m.version).filter(Boolean))];
    upBox.append(sysItem(`客户端：${c.name}`, late.length ? `${late.length} 台落后` : c.client === "multica" ? "只看不更新" : "都已是最新",
      [late.map(m => `${m.machine} ${m.version || "不应答"}：${m.why || ""}`).join("；"), late.length ? "" : vers.join(" / "),
       seenOnly.map(m => `${m.machine} ${m.version}（只看不动）`).join("；")].filter(Boolean).join(" · ")));
  }
  for (const u of (cl.updated || []).slice(-6)) upBox.append(sysItem(`已更新：${u.machine} 的 ${u.name}`, `${u.from} → ${u.to}`, `${String(u.at || "").slice(5, 16).replace("T", " ")} UTC`));
  if ((cl.unreached || []).length) upBox.append(sysItem("读不到客户端版本", cl.unreached.join("、"), "连不上，下一轮再读"));
  const heard = (cl.said || []).filter(x => x.late);
  if (heard.length) upBox.append(sysItem("读不到的账户", "Multica 上报的版本偏旧", heard.map(x => `${x.machine} ${x.name} ${x.versions.join("/")}`).join("；") + "（守护进程启动时读的，可能比实际旧）"));
  if (cl.lines && cl.live === false) upBox.append(sysItem("客户端更新", "开关关着", "现在只读版本，不更新"));
  for (const c of up.cleaned_by_rule || []) upBox.append(sysItem(`已清理：${ruleWord[c.rule] || c.rule}`, `${c.n} 处 · ${c.gb} GB`, [c.machine, c.why, c.undo ? `恢复：${c.undo}` : ""].filter(Boolean).join(" · ")));
  const keptWhy = Object.entries(up.kept_why || {});
  if (keptWhy.length) upBox.append(sysItem("没有清的运行目录", `${keptWhy.reduce((n, [, v]) => n + v, 0)} 个`, keptWhy.map(([k, v]) => `${k} ${v} 个`).join("、")));
  for (const m of up.desks || []) {
    const passes = (m.passes || []).map(p => `${p.target} ${p.ok === true ? "通过" : p.ok === false ? "没过" : "止步"}`).join("、");
    upBox.append(sysItem(`${m.machine} 的屏幕`, !m.reached ? "连不上" : m.locked ? "锁着屏，不碰" : m.leave_alone ? "后台够不到桌面" : "可以后台操作", [passes, m.leave_alone || ""].filter(Boolean).join(" · ")));
  }
  for (const j of up.joint || []) upBox.append(sysItem(`${lvl(j.model, j.effort)} 用 ${j.tool}`, `成功 ${j.worked}/${j.runs}${j.stood_down ? ` · 止步 ${j.stood_down}` : ""}`, j.target));
  const tools = up.tools || [];
  if (tools.length) upBox.append(el("div", { class: "tok-card-sub" }, `电脑操作工具对比（${tools.length} 个，读文档得出，没有实测的不写成实测）：`));
  for (const x of tools) upBox.append(sysItem(x.name, `${x.verdict}${x.risk ? ` · 风险${x.risk}` : ""}`, [(x.platforms || []).join("/"), x.how, x.takes_focus ? `抢不抢焦点：${String(x.takes_focus).slice(0, 40)}` : "", x.why].filter(Boolean).join(" · ")));
  for (const dp of (up.dependencies || []).filter(x => (x.breaking || []).length)) upBox.append(sysItem(`${dp.repo} ${dp.latest || ""}`, dp.date || "", dp.breaking[0]));
  const cands = up.candidates || [];
  if (cands.length) upBox.append(sysItem("开源候选", `${cands.length} 个已写评估`, Object.entries(cands.reduce((a, c) => (a[c.vertical] = (a[c.vertical] || 0) + 1, a), {})).map(([k, n]) => `${k} ${n}`).join("、")));
  for (const r of up.retiring || []) upBox.append(sysItem(`停用：${r.what}`, r.word || r.stage, [(r.deps || []).join("；"), (r.check || {}).what, (r.leftover || []).length ? `留下的旧文件：${r.leftover.join("；")}` : "", r.restore ? `恢复：${r.restore}` : ""].filter(Boolean).join(" · ")));
  for (const n of up.newer || []) upBox.append(sysItem(`${n.name} 有新版`, `${n.have} → ${n.latest}`, n.published || ""));
  for (const p of (up.projects || []).filter(p => ["试用", "受限"].includes(p.state)).slice(0, 6)) upBox.append(sysItem(p.name, p.state, p.note || ""));
  for (const x of (up.stale || []).filter(x => x.state === "待替换").slice(0, 6)) upBox.append(sysItem(x.what, x.state, x.why || ""));
  for (const c of up.thin_chains || []) upBox.append(sysItem(`自动任务「${c.title}」的替补名单只剩 ${c.families.length ? c.families.join("、") : "空"}`, "", "一家厂商停了就没人接"));
  if (!upBox.children.length) upBox.append(el("p", { class: "empty" }, "周期维护还没有上报。"));
  const st = up.asset_states || {};
  const upCard = sysCard("工具、磁盘和淘汰", (up.late || []).length ? `${up.late.length} 项维护没按时跑` : `7 天清了 ${up.cleaned_7d?.n ?? 0} 处 · ${up.cleaned_7d?.gb ?? 0} GB`, upBox,
    el("div", { class: "tok-card-sub" }, `资产 ${Object.entries(st).map(([k, n]) => `${k} ${n}`).join(" · ") || "还没清点"}。只按写明的规则清：${(up.rules || []).map(r => r.rule).join("、") || "Xcode 构建产物"}；其余只量不删。`));

  // 负责人看的只有：现在的状态和成果、路线、要他本人的、挡在生产窗口的、机器。
  // 其余是主控和 agent 排查用的（同一份数据在 BUTLER_SYSTEM.json 里，agent 直接读），默认收起，不往他眼前推。
  const tech = el("details", { style: "grid-column:1/-1" },
    el("summary", { class: "head-meta", style: "cursor:pointer;padding:6px 2px" },
      "内部明细"),
    el("div", { class: "wr-grid" },
      el("div", { class: "wr-col" },
        planCard,
        sysCard("卡为什么在等", `${waits.length} 张`, waitBox),
        sysCard("程序最近做了什么", "24 小时", decBox),
        sysCard("故障和隔离", "", faultBox)),
      el("div", { class: "wr-col" },
        sysCard("厂商额度", q.age_min != null ? `${q.age_min} 分钟前的记录${q.fresh ? "" : "，已过期"}` : "", quotaBox),
        itCard,
        upCard)));
  tech.open = !!grid.querySelector("details")?.open;          // 每 20 秒重画一次，展开着的不收回去
  grid.replaceChildren(
    top,
    el("div", { class: "wr-col" },
      outCard,
      roadCard,
      sysCard("四端进度", "", endBox)),
    el("div", { class: "wr-col" },
      ownerCard,
      mainCard,
      sysCard("七台机器", "", macBox)),
    tech,
  );
}

async function loadAndRenderWarRoom(force = false) {
  const grid = $("wr-grid");
  if (!grid) return;
  if (!force && state.warroom.data && Date.now() - state.warroom.fetchedAt < 20000) {
    renderWarRoom();
    return;
  }
  if (!state.warroom.data) {
    grid.replaceChildren(el("p", { class: "empty" }, "正在加载项目…"));
  }
  try {
    const r = await api("/api/warroom");
    if (r?.data) {
      state.warroom.data = r.data;
      state.warroom.fetchedAt = Date.now();
      const projs = r.data.projects || [];
      if (state.warroom.activeProject !== "system" && projs.length && !projs.some((p) => p.id === state.warroom.activeProject)) {
        state.warroom.activeProject = projs[0].id;
      }
      renderWarRoom();
    }
  } catch (e) {
    toast(e.message);
  }
}

function renderWarRoom() {
  const d = state.warroom.data;
  const tabsBox = $("wr-proj-tabs");
  const grid = $("wr-grid");
  if (!d || !tabsBox || !grid) return;

  const projects = d.projects?.length ? d.projects : [...getProjectMetaMap().values()].filter((p) => p.id !== "other" && !p.archived);
  const pid = state.warroom.activeProject || projects[0]?.id || "orbitapp";
  const curProj = projects.find((p) => p.id === pid) || projects[0] || { id: pid, name: pid, color: "#3D7DB8", keywords: [] };

  tabsBox.replaceChildren(el("button", {
    class: `wr-proj-tab ${pid === "system" ? "active" : ""}`,
    type: "button",
    onclick: () => { state.warroom.activeProject = "system"; renderWarRoom(); },
  }, "系统"));
  for (const p of projects) {
    const dot = el("span", { class: "tok-proj-dot" });
    dot.style.background = p.color || "#3D7DB8";
    tabsBox.append(el("button", {
      class: `wr-proj-tab ${p.id === pid ? "active" : ""}`,
      type: "button",
      onclick: () => { state.warroom.activeProject = p.id; renderWarRoom(); },
    }, dot, `${p.pinned ? "★ " : ""}${p.name}`));
  }

  const wr = d.warroom || {};
  if (pid === "system") {
    renderSystemRoom(wr.system, grid);
    return;
  }
  const docObj = wr.projectDocs?.[pid] || null;
  const ledgerObj = wr.projectLedger?.[pid] || { decisions: [], events: [] };
  const ghObj = wr.githubRadar?.[pid] || null;
  const kws = (curProj.keywords || [curProj.name, pid]).map((x) => String(x || "").toLowerCase()).filter(Boolean);

  // 左列：1. 项目活文档真相  2. 该项目有效拍板红线与核实交付事件
  const docCard = el("section", { class: "block wr-card" },
    el("div", { class: "wr-card-head" },
      el("h3", {}, `📘 「${curProj.name}」两级记忆池活文档`),
      el("span", { class: "head-meta" }, docObj?.updatedAt ? `刷新于 ${ago(docObj.updatedAt)}` : "待生成")),
    docObj?.markdown
      ? el("div", { class: "wr-doc-body md-body priv-mask", html: md(docObj.markdown) })
      : el("p", { class: "empty" }, `当前暂无「${curProj.name}」独立活文档。一旦主控围绕该项目展开新对话，5 分钟增量摘要会自动沉淀专属活文档。`));

  const ledList = el("div", { class: "wr-ledger-list priv-mask" });
  for (const dec of (ledgerObj.decisions || []).slice(0, 6)) {
    ledList.append(el("div", { class: "wr-item" },
      el("div", { class: "wr-item-top" },
        el("span", {}, `📌 [${dec.id}] ${dec.rule}`),
        el("span", { class: "head-meta" }, dec.ts || "")),
      dec.quote ? el("div", { class: "tok-card-sub" }, `原话：「${dec.quote}」`) : null));
  }
  for (const ev of (ledgerObj.events || []).slice(0, 5)) {
    ledList.append(el("div", { class: "wr-item" },
      el("div", { class: "wr-item-top" },
        el("span", {}, `✅ [${ev.id}] ${ev.summary}`),
        el("span", { class: "head-meta" }, `${ev.slug || ""} · ${ev.ts || ""}`))));
  }
  if (!ledList.children.length) ledList.append(el("p", { class: "empty" }, "该项目暂无账本拍板或近期核实事件。"));

  const ledgerCard = el("section", { class: "block wr-card" },
    el("div", { class: "wr-card-head" },
      el("h3", {}, "⚖️ 本项目拍板红线与核实事件（只增不删账本）"),
      el("button", { class: "mini-btn", type: "button", onclick: () => openTokenHub("project") }, "看项目算力投入")),
    ledList);

  // 右列：1. GitHub PR 与自托管 CI 绿灯槽位  2. 负责主控直达与 Multica 任务  3. 本项目里程碑产物
  const rightCards = [];
  if (ghObj) {
    const prList = el("div", { class: "wr-pr-list" });
    if (Array.isArray(ghObj.runners) && ghObj.runners.length) {
      const rBar = el("div", { class: "wr-runner-bar" });
      for (const rn of ghObj.runners) {
        rBar.append(el("span", { class: `wr-runner-chip ${rn.busy ? "busy" : ""}` },
          `${rn.status === "online" ? "🟢" : "⚪"} ${rn.name}${rn.busy ? " · 构建中" : ""}`));
      }
      prList.append(rBar);
    }
    for (const pr of (ghObj.openPrs || [])) {
      prList.append(el("div", { class: "wr-item" },
        el("div", { class: "wr-item-top" },
          el("span", {}, `🟣 Open #${pr.number} · ${pr.title}`),
          el("span", { class: "tok-roi-pill warn" }, pr.isDraft ? "Draft" : "待合并")),
        el("div", { class: "tok-card-sub" }, `分支 ${pr.headRefName || ""} · 更新于 ${ago(pr.updatedAt)}`)));
    }
    for (const pr of (ghObj.mergedPrs || []).slice(0, 3)) {
      prList.append(el("div", { class: "wr-item" },
        el("div", { class: "wr-item-top" },
          el("span", {}, `✅ Merged #${pr.number} · ${pr.title}`),
          el("span", { class: "head-meta" }, pr.mergedAt ? ago(pr.mergedAt) : "已合并"))));
    }
    for (const run of (ghObj.runs || []).slice(0, 4)) {
      const icon = run.status !== "completed" ? "⏳" : run.conclusion === "success" ? "🟢" : "🔴";
      prList.append(el("div", { class: "wr-item" },
        el("div", { class: "wr-item-top" },
          el("span", {}, `${icon} CI · ${run.workflowName || "Workflow"}：${run.displayTitle || ""}`),
          el("span", { class: "head-meta" }, run.status !== "completed" ? "运行中" : (run.conclusion || "")))));
    }
    if (!prList.children.length) prList.append(el("p", { class: "empty" }, "当前仓库暂无未合 PR 或近期 CI 记录。"));
    rightCards.push(el("section", { class: "block wr-card" },
      el("div", { class: "wr-card-head" },
        el("h3", {}, `🔀 GitHub PR 合并状态与自托管 CI（${ghObj.repo.split("/")[1]}）`),
        el("span", { class: "head-meta" }, wr.asOf ? ago(wr.asOf) : "")),
      prList));
  }

  // 主控切入 + Multica 实时任务过滤
  const ctrls = PROJECT_CONTROLLERS[pid] || [{ key: "butler", label: "切入 Butler 主脑统筹" }];
  const ctrlRow = el("div", { class: "ops-btns" });
  for (const c of ctrls) {
    ctrlRow.append(el("button", {
      class: "primary",
      type: "button",
      style: "padding:6px 13px;font-size:12.5px",
      onclick: () => { setLayout("workspace"); switchTarget(c.key); },
    }, `💬 ${c.label}`));
  }
  ctrlRow.append(el("button", {
    class: "mini-btn",
    type: "button",
    onclick: () => openArenaModal(`围绕项目「${curProj.name}」的下一步推进建议与风险排查：`),
  }, "多模型讨论"));

  const matchProj = (txt) => {
    const low = String(txt || "").toLowerCase();
    if (pid === "orbitapp") return /orbitapp|orbitcore|ovh|安卓|ios|duo|win|地图|ota|ton-2\d{3}/.test(low);
    if (pid === "butler-fleet") return /butler|digest|记忆池|7机|骁龙|屏保|token|ton-2470/.test(low);
    return kws.some((k) => k && low.includes(k));
  };
  const relDoing = (d.doing || []).filter((x) => matchProj(`${x.title} ${x.identifier || ""} ${x.parent?.title || ""}`));
  const taskBox = el("div", { class: "wr-pr-list" });
  for (const t of relDoing.slice(0, 6)) {
    taskBox.append(el("div", { class: "wr-item" },
      el("div", { class: "wr-item-top" },
        el("span", {}, `⚡ ${t.identifier ? `[${t.identifier}] ` : ""}${t.title}`),
        el("span", { class: "tok-roi-pill info" }, `${t.progress?.pct ?? 0}%`)),
      el("div", { class: "tok-card-sub" }, [whoText(t.who), t.progress?.label].filter(Boolean).join(" · "))));
  }
  if (!taskBox.children.length) {
    taskBox.append(el("p", { class: "empty" }, "当前 Multica 队列无该项目运行中工单，可直接切入上方主控下达指令。"));
  }
  rightCards.push(el("section", { class: "block wr-card" },
    el("div", { class: "wr-card-head" }, el("h3", {}, "🎯 关联主控直连与 Multica 进行中队列")),
    ctrlRow,
    taskBox));

  // 本项目产物与里程碑直达
  const vItems = (d.vaultItems || []).filter((x) => x.project === pid || (x.pinned && pid === "butler-fleet")).slice(0, 6);
  const vBox = el("div", { class: "wr-pr-list" });
  for (const v of vItems) {
    vBox.append(el("div", { class: "wr-item" },
      el("div", { class: "wr-item-top" },
        el("span", {}, `${v.pinned ? "★ " : "📄 "}${v.name}`),
        el("div", { class: "vault-acts" },
          el("button", { class: "mini-btn", type: "button", onclick: () => previewVaultItem(v) }, "预览"),
          el("a", { class: "mini-btn", href: `/api/vault/file/${encodeURIComponent(v.id)}?dl=1`, download: v.name, onclick: e => chooseVaultDelivery(e, v) }, "下载"))),
      el("div", { class: "tok-card-sub" }, `${fmtBytes(v.sizeBytes)} · ${ago(v.createdAt)}`)));
  }
  if (!vBox.children.length) vBox.append(el("p", { class: "empty" }, "暂无归属该项目的产物记录，上传或新交付的 PDF/图表会自动挂载。"));
  rightCards.push(el("section", { class: "block wr-card" },
    el("div", { class: "wr-card-head" },
      el("h3", {}, "📦 本项目关键产物与里程碑证据"),
      el("button", { class: "mini-btn", type: "button", onclick: () => openVaultModal(pid) }, "查看全部文件")),
    vBox));

  grid.replaceChildren(
    el("div", { class: "wr-col" }, docCard, ledgerCard),
    el("div", { class: "wr-col" }, ...rightCards),
  );
}

// ---------- 跨机统一产物柜（Artifact Vault） ----------
async function openVaultModal(initialProj = "") {
  if (typeof initialProj === "string") state.vault.project = initialProj;
  state.vault.open = true;
  $("vault-modal").hidden = false;
  await loadAndRenderVault(true);
}
function closeVaultModal() {
  state.vault.open = false;
  $("vault-modal").hidden = true;
}

async function loadAndRenderVault(showLoading = false) {
  const body = $("vault-body");
  if (showLoading && !state.vault.data) {
    body.replaceChildren(el("p", { class: "empty" }, "正在读取文件…"));
  }
  try {
    const r = await api("/api/vault");
    if (r?.data) {
      state.vault.data = r.data;
      renderVaultModal();
    }
  } catch (e) {
    toast(e.message);
  }
}

function renderVaultModal() {
  if (!state.vault.open || !state.vault.data) return;
  const { items = [], policy = {}, stats = {} } = state.vault.data;
  const projMap = getProjectMetaMap();

  document.querySelectorAll("#vault-filter-seg .tok-seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.vfilter === state.vault.filter);
  });

  const pSel = $("vault-proj-select");
  pSel.replaceChildren(el("option", { value: "" }, "全部项目"));
  for (const [pid, pm] of projMap.entries()) {
    pSel.append(el("option", { value: pid, selected: state.vault.project === pid }, pm.name));
  }
  $("vault-ttl-select").value = String(policy.maxAgeDays || 30);
  $("vault-cap-select").value = String(policy.maxSizeMb || 500);

  const filtered = items.filter((it) => {
    if (state.vault.filter === "pinned" && !it.pinned) return false;
    if (state.vault.filter === "deliverable" && it.kind !== "deliverable") return false;
    if (state.vault.filter === "upload" && it.kind !== "upload") return false;
    if (state.vault.project && it.project !== state.vault.project) return false;
    return true;
  });

  const body = $("vault-body");
  body.replaceChildren();

  body.append(el("div", { class: "vault-stats-strip" },
    el("span", {}, `共 ${stats.count || 0} 份产物 · 总占用 ${fmtBytes(stats.totalBytes || 0)}`),
    el("span", {}, `★ 关键证据 / 里程碑永久保留：${stats.pinnedCount || 0} 份（${fmtBytes(stats.pinnedBytes || 0)}，永不自动清理）`),
    el("span", { class: "tok-card-sub" }, `未标星临时项：${fmtBytes(stats.unpinnedBytes || 0)} / 上限 ${policy.maxSizeMb || 500} MB（超 ${policy.maxAgeDays || 30} 天自动滚动清理）`)));

  if (!filtered.length) {
    body.append(el("p", { class: "empty" }, "当前筛选条件下暂无产物。你在聊天上传的文件与 Studio 产出的 PDF/架构图/报告会自动收录至此。"));
    return;
  }

  const grid = el("div", { class: "vault-grid" });
  for (const it of filtered) {
    const ext = (it.name.split(".").pop() || "FILE").slice(0, 6);
    const pm = projMap.get(it.project) || { name: it.project || "通用" };
    const pinBtn = el("button", {
      class: `mini-btn vault-pin-btn ${it.pinned ? "active" : ""}`,
      type: "button",
      title: it.pinned ? "已锁定为关键证据/里程碑，永久豁免自动清理（点击可取消）" : "标记为关键证据/里程碑，永久保留不被定期清理",
      onclick: async () => {
        try {
          const r = await api("/api/vault", { body: { action: "toggle_pin", id: it.id } });
          state.vault.data = { ...state.vault.data, ...r.data };
          toast(it.pinned ? `已取消里程碑锁定：${it.name}` : `★ 已设为永久保留里程碑：${it.name}`);
          renderVaultModal();
        } catch (e) { toast(e.message); }
      },
    }, it.pinned ? "★ 里程碑永久保留" : "☆ 设为里程碑");

    const prevBtn = el("button", {
      class: "mini-btn",
      type: "button",
      onclick: () => { closeVaultModal(); previewVaultItem(it); },
    }, "在线预览");

    const dlLink = el("a", {
      class: "mini-btn",
      href: `/api/vault/file/${encodeURIComponent(it.id)}?dl=1`,
      download: it.name,
      onclick: e => chooseVaultDelivery(e, it),
    }, "⬇ 下载");

    const delBtn = el("button", {
      class: "mini-btn danger",
      type: "button",
      onclick: async () => {
        if (!confirm(`确定从产物柜删除「${it.name}」？`)) return;
        try {
          const r = await api("/api/vault", { body: { action: "delete", id: it.id } });
          state.vault.data = { ...state.vault.data, ...r.data };
          toast("已删除");
          renderVaultModal();
        } catch (e) { toast(e.message); }
      },
    }, "删除");

    grid.append(el("div", { class: `vault-card ${it.pinned ? "is-pinned" : ""}` },
      el("div", { class: "vault-card-top" },
        el("div", { class: "vault-name" }, it.name),
        el("span", { class: "vault-ext" }, ext)),
      el("div", { class: "vault-meta" },
        el("span", {}, pm.name),
        el("span", {}, "·"),
        el("span", {}, it.kind === "deliverable" ? "AI 交付" : "上传附件"),
        el("span", {}, "·"),
        el("span", {}, fmtBytes(it.sizeBytes)),
        el("span", {}, "·"),
        el("span", {}, ago(it.createdAt))),
      el("div", { class: "vault-acts" }, pinBtn, prevBtn, dlLink, delBtn)));
  }
  body.append(grid);
}

function chooseVaultDelivery(event, item) {
  if (item?.sourcePath && window.openFileDelivery) {
    event.preventDefault(); window.openFileDelivery({path:item.sourcePath,name:item.name,download:`/api/vault/file/${encodeURIComponent(item.id)}?dl=1`});
  }
}

function bindDrawerFileActions(it) {
  const dlEl = $("artifact-download");
  const pinEl = $("artifact-pin");
  if (dlEl && it?.id) {
    dlEl.href = `/api/vault/file/${encodeURIComponent(it.id)}?dl=1`;
    dlEl.setAttribute("download", it.name || "file");
    dlEl.onclick = e => chooseVaultDelivery(e, it);
    dlEl.hidden = false;
  }
  if (pinEl && it?.id) {
    pinEl.hidden = false;
    pinEl.textContent = it.pinned ? "★ 已留存" : "☆ 留存";
    pinEl.onclick = async () => {
      try {
        const r = await api("/api/vault", { body: { action: "toggle_pin", id: it.id } });
        it.pinned = !it.pinned;
        if (state.vault.data && r?.data) state.vault.data = { ...state.vault.data, ...r.data };
        pinEl.textContent = it.pinned ? "★ 已留存" : "☆ 留存";
        toast(it.pinned ? "★ 已标为永久留存（不受定期清理影响）" : "已恢复为普通临时文件");
      } catch (e) { toast(e.message); }
    };
  }
}

async function openProtoUrlInDrawer(protoUrl, title = "交互原型预览", sourceCode = null, vaultItem = null, sandboxed = false) {
  let rawSrc = sourceCode;
  const renderTab = async (tabKey) => {
    if (tabKey === "source" && rawSrc == null) {
      try {
        const fetchUrl = vaultItem?.id ? `/api/vault/file/${encodeURIComponent(vaultItem.id)}` : protoUrl;
        const r = await fetch(fetchUrl, { credentials: "same-origin" });
        rawSrc = await r.text();
      } catch {
        rawSrc = "（无法读取源码文本）";
      }
    }
    const iframeHtml = sandboxed
      ? `<iframe class="artifact-html-frame" sandbox="allow-scripts" src="${esc(protoUrl)}" title="${esc(title)}"></iframe>`
      : `<iframe class="artifact-html-frame" src="${esc(protoUrl)}" title="${esc(title)}"></iframe>`;
    const bodyHtml = tabKey === "source"
      ? renderCodeBox("html", String(rawSrc || "").slice(0, 90000))
      : iframeHtml;
    const kicker = vaultItem
      ? `${fmtBytes(vaultItem.sizeBytes)} · ${vaultItem.pinned ? "★ 永久留存" : "可交互 HTML 预览"}`
      : "对话流内可交互原型 · 支持直接点击体验动效";
    openArtifact(rawSrc || protoUrl, kicker, false, bodyHtml);
    $("artifact-title").textContent = title;
    $("artifact-toc").hidden = true;
    if (vaultItem) bindDrawerFileActions(vaultItem);
    const tabsEl = $("artifact-tabs");
    if (tabsEl) {
      tabsEl.replaceChildren(
        el("button", {
          class: `artifact-tab ${tabKey === "play" ? "active" : ""}`,
          type: "button",
          onclick: () => void renderTab("play"),
        }, "✦ 交互把玩"),
        el("button", {
          class: `artifact-tab ${tabKey === "source" ? "active" : ""}`,
          type: "button",
          onclick: () => void renderTab("source"),
        }, "源码审阅"),
        el("button", {
          class: "artifact-tab",
          type: "button",
          onclick: () => window.open(protoUrl, "_blank", "noopener"),
        }, "↗ 全屏窗口"));
      tabsEl.hidden = false;
    }
  };
  await renderTab("play");
}

async function previewVaultItem(it) {
  const url = `/api/vault/file/${encodeURIComponent(it.id)}`;
  const mime = String(it.mime || "").toLowerCase();
  const name = it.name || "文件预览";
  const kicker = `${fmtBytes(it.sizeBytes)} · ${it.pinned ? "★ 永久留存" : "自动生命周期缓存"}`;

  if (/\.html?$/i.test(name) || mime.includes("text/html")) {
    const sp = String(it.sourcePath || "").replace(/\\/g, "/");
    const protoMatch = sp.match(/\/public\/(proto\/[A-Za-z0-9._-]+\.html?)$/i);
    if (protoMatch) {
      await openProtoUrlInDrawer(`/${protoMatch[1]}`, name, null, it, false);
    } else {
      await openProtoUrlInDrawer(`${url}?preview=1`, name, null, it, true);
    }
    return;
  }
  if (mime.includes("pdf") || /\.pdf$/i.test(name)) {
    openArtifact(url, kicker, false, `<iframe class="artifact-pdf-frame" src="${esc(url)}" title="${esc(name)}"></iframe>`);
    $("artifact-title").textContent = name;
    $("artifact-toc").hidden = true;
    bindDrawerFileActions(it);
    return;
  }
  if (mime.startsWith("image/") || /\.(png|jpe?g|webp|gif|svg)$/i.test(name)) {
    openArtifact(url, kicker, false, `<div style="text-align:center"><img src="${esc(url)}" alt="${esc(name)}" style="max-width:100%;border-radius:10px"></div>`);
    $("artifact-title").textContent = name;
    $("artifact-toc").hidden = true;
    bindDrawerFileActions(it);
    return;
  }
  try {
    const resp = await fetch(url, { credentials: "same-origin" });
    const txt = await resp.text();
    const ext = (name.split(".").pop() || "").toLowerCase();
    const htmlBody = ext === "md"
      ? md(txt)
      : renderCodeBox(ext || "text", txt.slice(0, 80000));
    openArtifact(txt, kicker, false, htmlBody);
    $("artifact-title").textContent = name;
    bindDrawerFileActions(it);
  } catch (e) {
    toast("无法在线预览，请直接点下载：" + e.message);
  }
}

async function resolveRemoteOrVaultFile(rawPath) {
  const r = await api("/api/files/resolve", { body: { path: rawPath } });
  return r?.data?.item || null;
}

async function openInlineFileByPath(rawPath, displayName = "") {
  toast(`正在打开 ${displayName || "文件"}…`);
  try {
    const item = await resolveRemoteOrVaultFile(rawPath);
    if (!item) { toast("未找到该文件"); return; }
    await previewVaultItem(item);
  } catch (e) {
    toast(e.message || "无法打开文件");
  }
}

async function downloadInlineFileByPath(rawPath, displayName = "") {
  if (window.openFileDelivery) return window.openFileDelivery({path:rawPath,name:displayName});
  try {
    const item = await resolveRemoteOrVaultFile(rawPath);
    if (!item) { toast("未找到该文件"); return; }
    // Older/cached UI can still render a real native download action.
    await previewVaultItem(item);
    toast("文件已就绪，请点文件抽屉中的下载");
  } catch (e) {
    toast(e.message || "下载失败");
  }
}

function renderAttachmentCardNode(f) {
  const card = el("div", { class: "msg-file-card" });
  const openBtn = el("button", {
    class: "msg-file-open",
    type: "button",
    onclick: () => window.open(f.url, "_blank", "noopener"),
  }, el("span", { class: "vault-ext" }, (f.name?.split(".").pop() || "FILE").slice(0, 5)), el("span", { class: "fname" }, f.name || "附件"));
  let href = f.url, sameOrigin = false;
  try {
    const u = new URL(f.url, location.href); sameOrigin = u.origin === location.origin;
    if (sameOrigin && /^\/api\/vault\/file\/[A-Za-z0-9_-]+$/.test(u.pathname)) { u.searchParams.set("dl", "1"); href = u.href; }
  } catch {}
  // Same-origin files must download in the current app window, not open a
  // second PWA tab. Third-party links cannot be given a forced download by JS.
  const dlLink = el("a", { class: "msg-file-dl", href, ...(sameOrigin ? { download: f.name || "" } : { target: "_blank", rel: "noopener" }) }, "⬇ 下载");
  card.append(openBtn, dlLink);
  return card;
}

function extractDeliverableFilesFromText(rawText) {
  const s = String(rawText || "");
  const seen = new Set();
  const out = [];
  const deliverableExtRe = /\.(pdf|png|jpe?g|webp|svg|html|csv|docx?|xlsx?|pptx?|zip)$/i;

  // 1. Explicit [label](file:///path) links (prioritize deliverables; cap code links to avoid noise)
  const linkRe = /\[([^\]]+)\]\((file:\/\/[^)\s]+)\)/g;
  let m;
  while ((m = linkRe.exec(s)) !== null) {
    const rawP = m[2].replace(/#L\d+.*$/, "");
    if (seen.has(rawP)) continue;
    seen.add(rawP);
    const name = rawP.replace(/\\/g, "/").split("/").pop() || m[1];
    out.push({ path: rawP, name, isDeliverable: deliverableExtRe.test(name) });
  }
  // 2. Backtick deliverable paths (PDF / image / HTML / CSV / Office / ZIP)
  const btRe = /`((?:~\/|\/Users\/|\/Volumes\/|[A-Za-z]:[\\/])[^`\n]+?\.(?:pdf|png|jpe?g|webp|svg|html|csv|docx?|xlsx?|pptx?|zip))`/gi;
  while ((m = btRe.exec(s)) !== null) {
    const rawP = m[1].trim();
    if (seen.has(rawP)) continue;
    seen.add(rawP);
    const name = rawP.replace(/\\/g, "/").split("/").pop() || rawP;
    out.push({ path: rawP, name, isDeliverable: true });
  }
  // 3. Direct /proto/*.html interactive prototype URLs mentioned in chat
  const protoUrlRe = /(?:https?:\/\/[^\s/)]+)?(\/proto\/[A-Za-z0-9._-]+\.html?)/gi;
  while ((m = protoUrlRe.exec(s)) !== null) {
    const pUrl = m[1];
    if (seen.has(pUrl)) continue;
    seen.add(pUrl);
    const name = pUrl.split("/").pop() || "prototype.html";
    out.push({ path: pUrl, name, isDeliverable: true, isProtoUrl: true });
  }
  // Keep deliverables first; only show bottom card strip for real deliverables or <=3 linked files (inline chips already cover prose code links!)
  const delivs = out.filter((x) => x.isDeliverable);
  const chosen = delivs.length ? delivs : (out.length <= 3 ? out : []);
  return chosen.slice(0, 6);
}

function renderMessageFileCards(rawText) {
  const files = extractDeliverableFilesFromText(rawText);
  if (!files.length) return null;
  const strip = el("div", { class: "msg-file-strip" });
  for (const f of files) {
    const ext = (f.name.split(".").pop() || "FILE").slice(0, 5);
    if (f.isProtoUrl) {
      const openBtn = el("button", {
        class: "msg-file-open",
        type: "button",
        title: `在右侧抽屉直接交互把玩：${f.path}`,
        onclick: () => void openProtoUrlInDrawer(f.path, f.name),
      }, el("span", { class: "vault-ext" }, ext), el("span", { class: "fname" }, f.name));
      const newWin = el("a", {
        class: "msg-file-dl",
        href: f.path,
        target: "_blank",
        rel: "noopener",
        title: "新窗口全屏打开",
      }, "↗ 全屏");
      strip.append(el("div", { class: "msg-file-card" }, openBtn, newWin));
      continue;
    }
    const openBtn = el("button", {
      class: "msg-file-open",
      type: "button",
      title: `点击直接预览：${f.path}`,
      onclick: () => void openInlineFileByPath(f.path, f.name),
    }, el("span", { class: "vault-ext" }, ext), el("span", { class: "fname" }, f.name));
    const dlBtn = el("button", {
      class: "msg-file-dl",
      type: "button",
      title: `直接下载 ${f.name}`,
      onclick: () => void downloadInlineFileByPath(f.path, f.name),
    }, "⬇ 下载");
    strip.append(el("div", { class: "msg-file-card" }, openBtn, dlBtn));
  }
  return strip;
}

// ---------- 绑定单条回复的多模型对比与结果汇总 ----------
const ARENA_PRESETS = {
  aesthetic6: {
    models: ["minimax-m4", "claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-astra", "gemini-4-carbon-high", "gemini-4-neon-xhigh"],
    mode: "diverge",
    variants: 3,
    synthesize: true,
    reason: "界面与交互 · 6 个模型各给 3 套备选方案并汇总对比",
  },
  arch4: {
    models: ["claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-sol", "gemini-4-neon-xhigh"],
    mode: "diverge",
    variants: 3,
    synthesize: true,
    reason: "架构与实现 · 4 个模型各给 3 套方案并汇总结论",
  },
  duel3: {
    models: ["claude-opus-5-5", "gpt-6.2-sol", "gemini-4-neon-xhigh"],
    mode: "parallel",
    variants: 1,
    synthesize: true,
    reason: "3 家主力模型各自给出一份方案并汇总对比",
  },
  redteam3: {
    models: ["claude-opus-5-5", "gpt-6.2-sol", "gemini-4-carbon-high"],
    mode: "redteam",
    variants: 1,
    synthesize: true,
    reason: "1 个模型主写方案 + 2 个异厂模型独立挑错并汇总",
  },
  delusional4: {
    models: ["claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-sol", "gemini-4-neon-xhigh"],
    mode: "parallel",
    variants: 1,
    synthesize: true,
    promptTemplate:
      "请跳出局部打补丁的习惯，从整体简化角度审视当前问题（最多 3 轮）：\n1) 系统里哪两处代码或机制其实在做重复的事？如果删掉其中一处，确认哪些地方不再引用；\n2) 给出能真正减少代码和状态分支的做法（不要只套空条件分支屏蔽旧代码）；\n3) 给出最容易让该方案出错的边界反例，以及一条自动化回归测试断言。",
    reason: "深度简化 · 4 个模型排查重复逻辑、精简状态分支与边界反例（最多 3 轮）",
  },
  council4: {
    models: ["claude-opus-5-5", "claude-fable-5-2", "gpt-6.2-sol", "gemini-4-neon-xhigh"],
    mode: "council",
    variants: 1,
    synthesize: true,
    reason: "匿名交叉评审 · 4 个模型先独立出方案，再隐去模型名乱序互评，最后汇总",
  },
};

async function refreshArenaRunsSilently() {
  try {
    const r = await api("/api/arena");
    if (r?.data) {
      state.arena.catalog = r.data.catalog || [];
      state.arena.runs = r.data.runs || [];
      state.arena.quota = r.data.quota || null;
      state.paneSigs[activePaneKey()] = "";
      renderMessages(false);
    }
  } catch {}
}

function openArenaForMessage(targetKey, msgs, idx, fallbackWho = "AI") {
  const m = msgs[idx];
  if (!m) return;
  const parsed = extractActionCards(m.text || "");
  const who = m.who?.name || m.who?.role || fallbackWho;
  const contextTurns = msgs.slice(Math.max(0, idx - 6), idx).map((x) => ({
    from: x.from === "me" ? "me" : "agent",
    who: x.from === "me" ? "负责人" : (x.who?.name || fallbackWho),
    text: String(x.text || "").slice(0, 1500),
  }));
  state.arena.anchor = {
    targetKey,
    msgId: m.id || `idx-${idx}`,
    who,
    text: parsed.text || m.text || "",
    contextTurns,
  };
  void openArenaModal("", state.arena.mode || "diverge");
}

async function openArenaModal(prefillPrompt = "", prefillMode = "") {
  state.arena.open = true;
  if (["diverge", "parallel", "redteam", "council"].includes(prefillMode)) state.arena.mode = prefillMode;
  if (state.view?.health?.quota?.rows?.length) {
    state.arena.quota = state.view.health.quota;
  }
  $("arena-modal").hidden = false;
  $("arena-prompt").value = prefillPrompt || "";
  renderArenaModal();
  setTimeout(() => $("arena-prompt")?.focus(), 40);
  try {
    const r = await api("/api/arena");
    if (r?.data) {
      state.arena.catalog = r.data.catalog || state.arena.catalog || [];
      state.arena.runs = r.data.runs || state.arena.runs || [];
      if (r.data.quota?.rows?.length) {
        state.arena.quota = r.data.quota;
        if (state.view?.health) {
          state.view.health.quota = r.data.quota;
          const sigQuota = JSON.stringify(r.data.quota);
          if (state.secSigs.quota !== sigQuota) {
            state.secSigs.quota = sigQuota;
            renderQuota(r.data.quota);
          }
        }
      }
      renderArenaModal();
    }
  } catch {}
}

function closeArenaModal() {
  state.arena.open = false;
  $("arena-modal").hidden = true;
}

function renderArenaModal() {
  if (!state.arena.open) return;
  const grid = $("arena-models-grid");
  const banner = $("arena-rec-banner");
  const anchorBox = $("arena-anchor-box");
  const varSel = $("arena-variants-select");
  const synthCb = $("arena-synthesize");
  grid.replaceChildren();

  const anc = state.arena.anchor;
  if (anchorBox) {
    if (anc?.text) {
      anchorBox.hidden = false;
      const ctxNote = anc.contextTurns?.length ? `（已自动关联前序 ${anc.contextTurns.length} 轮上下文）` : "";
      anchorBox.replaceChildren(
        el("div", {}, el("strong", {}, `锚定 ${anc.who} 的回复`), el("span", {}, ` ${ctxNote}：`)),
        el("div", { style: "margin-top:3px" }, String(anc.text).replace(/\s+/g, " ").slice(0, 220) + (anc.text.length > 220 ? "…" : "")));
      $("arena-modal-title").textContent = `针对「${anc.who}」的多模型对比`;
    } else {
      anchorBox.hidden = true;
      $("arena-modal-title").textContent = "多模型对比";
    }
  }

  document.querySelectorAll("#arena-mode-seg .tok-seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.amode === state.arena.mode);
  });
  if (varSel) {
    varSel.hidden = state.arena.mode !== "diverge";
    varSel.value = String(state.arena.variants || 3);
  }
  if (synthCb) {
    synthCb.checked = state.arena.synthesize !== false;
  }

  if (state.arena.recReason) {
    banner.hidden = false;
    banner.textContent = `⚡ 阵容说明：${state.arena.recReason}`;
  } else {
    banner.hidden = true;
  }

  const liveQuota = state.view?.health?.quota?.rows?.length
    ? state.view.health.quota
    : state.arena.quota;
  const qAsOfEl = $("arena-quota-asof");
  if (qAsOfEl) {
    qAsOfEl.textContent = liveQuota?.asOf ? `实时额度 · 更新于 ${liveQuota.asOf}` : "";
  }
  const quotaByVendor = new Map();
  let fableScopedPct = null;
  let gemini5hPct = null;
  for (const qr of (liveQuota?.rows || [])) {
    const qid = String(qr.id || "").toLowerCase();
    if (qid.includes("claude")) {
      quotaByVendor.set("anthropic", qr.used_pct);
      const fm = String(qr.detail || "").match(/Fable\s*专项已用\s*([\d.]+)%/i);
      if (fm) fableScopedPct = Number(fm[1]);
    } else if (qid.includes("agy") || qid.includes("gemini")) {
      quotaByVendor.set("google", qr.used_pct);
      const g5 = (qr.items || []).find((it) => String(it.name || "").includes("Gemini") && it.window === "5h");
      if (g5 && g5.used_pct != null) gemini5hPct = Number(g5.used_pct);
    } else if (qid.includes("codex") || qid.includes("openai")) {
      quotaByVendor.set("openai", qr.used_pct);
    } else if (qid.includes("grok")) {
      quotaByVendor.set("xai", qr.used_pct);
    } else if (qid.includes("minimax")) {
      quotaByVendor.set("minimax", qr.used_pct);
    } else if (qid.includes("codebuddy")) {
      quotaByVendor.set("codebuddy", qr.used_pct);
    }
  }
  if (!quotaByVendor.has("minimax") && quotaByVendor.has("codebuddy")) {
    quotaByVendor.set("minimax", quotaByVendor.get("codebuddy"));
  }

  for (const m of (state.arena.catalog || [])) {
    const checked = state.arena.selected.includes(m.id);
    const vMeta = VENDOR_PALETTE[m.vendor] || VENDOR_PALETTE.other;
    const usedPct = quotaByVendor.get(m.vendor);
    let quotaBadge = usedPct != null ? `池已用 ${Math.round(usedPct)}%` : "";
    if (m.id === "claude-fable-5-2" && fableScopedPct != null && usedPct != null) {
      quotaBadge = `周 ${Math.round(usedPct)}% · 专项 ${Math.round(fableScopedPct)}%`;
    } else if (m.vendor === "google" && gemini5hPct != null && usedPct != null) {
      quotaBadge = `5h ${Math.round(gemini5hPct)}% · 周 ${Math.round(usedPct)}%`;
    }
    const sw = el("span", { class: "tok-leg-sw" });
    sw.style.background = vMeta.color;
    const cb = el("input", { type: "checkbox", checked });
    const card = el("label", { class: `arena-mcard ${checked ? "checked" : ""}` },
      cb,
      el("div", { class: "arena-mcard-info" },
        el("div", { class: "arena-mcard-name" }, sw, m.label),
        el("div", { class: "arena-mcard-sub" },
          el("span", {}, m.tag || ""),
          quotaBadge ? el("span", {}, quotaBadge) : null)));
    cb.addEventListener("change", () => {
      if (cb.checked) {
        if (state.arena.selected.length >= 8) {
          cb.checked = false;
          toast("最多选择 8 个模型");
          return;
        }
        state.arena.selected.push(m.id);
      } else {
        state.arena.selected = state.arena.selected.filter((x) => x !== m.id);
      }
      renderArenaModal();
    });
    grid.append(card);
  }
}

async function triggerArenaContinue(runId, modelId = "", action = "continue") {
  try {
    const r = await api("/api/arena/continue", {
      body: { runId, modelId, action, reSynthesize: true },
    });
    if (r?.data?.run) handleArenaSseUpdate(r.data.run);
    toast(action === "resynthesize" ? "正在重新汇总对比结果…" : "正在继续往下生成…");
  } catch (e) {
    toast(e.message || "请求失败");
  }
}

function shortArenaName(label = "") {
  return String(label)
    .replace(/^Claude\s+/i, "")
    .replace(/^Gemini\s+4\s+/i, "")
    .replace(/^GPT-6\.[12]\s+/i, "")
    .replace(/\s+(?:XHigh|High|Fast)$/i, "")
    .trim() || label;
}

function defaultTabForArenaRun(run) {
  const saved = state.arena.tabByRun[run.id];
  if (saved) return saved;
  const dir = run.director;
  if (dir?.enabled && (dir.status === "running" || dir.status === "done" || dir.finalText || dir.draftText)) {
    return "__director__";
  }
  return "__grid__";
}

function openArenaRunInDrawer(run, initialTab = "") {
  const dir = run.director || {};
  const tabList = [];
  if (dir.enabled) {
    tabList.push({
      key: "__director__",
      label: `✦ ${dir.label || "汇总结论"}`,
      title: `${dir.label || "当前会话"} · 汇总结论与方案对比`,
      raw: dir.finalText || dir.draftText || `_${dir.statusText || "正在等待各模型完成后汇总结论…"}_`,
    });
  }
  for (const mId of (run.models || [])) {
    const slot = run.results?.[mId] || { label: mId };
    const txt = slot.finalText || slot.draftText || (slot.error ? `异常：${slot.error}` : "_正在推演中…_");
    tabList.push({
      key: mId,
      label: shortArenaName(slot.label),
      title: `${slot.label} · 100% 逐字无删改原文`,
      raw: txt,
      slot,
    });
  }
  if (run.exactPrompt) {
    tabList.push({
      key: "__prompt__",
      label: "一致原始 Prompt",
      title: "所有参赛模型收到的 100% 一致原始 Prompt",
      raw: "```markdown\n" + run.exactPrompt + "\n```",
    });
  }

  const renderDrawerTab = (tKey) => {
    const cur = tabList.find((x) => x.key === tKey) || tabList[0];
    if (!cur) return;
    const modeDesc = run.mode === "diverge"
      ? `同题 ${run.variants || 3} 版发散`
      : run.mode === "council"
      ? "盲评"
      : run.mode === "redteam"
      ? "主写 + 异厂红队"
      : "独立方案";
    const kicker = `${modeDesc} · ${(run.models || []).length} 模型参战 · High/XHigh 锁定`;
    openArtifact(cur.raw, kicker, !state.channelData?.readonly, md(cur.raw));
    $("artifact-title").textContent = cur.title;
    const tabsEl = $("artifact-tabs");
    if (tabsEl) {
      tabsEl.replaceChildren(...tabList.map((item) => el("button", {
        class: `artifact-tab ${item.key === cur.key ? "active" : ""}`,
        type: "button",
        onclick: () => renderDrawerTab(item.key),
      }, item.label)));
      tabsEl.hidden = false;
    }
    if (!state.channelData?.readonly) {
      $("artifact-foot").hidden = false;
      $("artifact-comment").textContent = "引用带入输入框";
      $("artifact-approve").textContent = cur.key === "__director__" ? "✓ 按汇总结论继续推进" : `✓ 按 ${cur.label} 方案继续推进`;
    }
  };
  renderDrawerTab(initialTab || (dir.enabled && (dir.finalText || dir.draftText) ? "__director__" : (run.models?.[0] || "__director__")));
}

function renderAnchoredRacesForMsg(targetKey, msg, idx) {
  const mid = msg.id || `idx-${idx}`;
  const matched = (state.arena.runs || []).filter((r) => r.targetKey === targetKey && r.anchorMsgId === mid);
  if (!matched.length) return null;

  const wrap = el("div", {});
  for (const run of matched) {
    const totalN = (run.models || []).length;
    const doneCnt = (run.models || []).filter((k) => ["done", "partial"].includes(run.results?.[k]?.status)).length;
    const partialCnt = (run.models || []).filter((k) => run.results?.[k]?.status === "partial").length;
    const dir = run.director || {};
    const modeLabel = run.mode === "diverge"
      ? `各出 ${run.variants || 3} 份方案`
      : run.mode === "council"
      ? "交叉评审"
      : run.mode === "redteam"
      ? "撰写与审查"
      : "独立方案";
    const headRight = dir.enabled
      ? (dir.status === "done"
          ? `✓ ${dir.label || "当前会话"}已汇总`
          : dir.status === "running"
          ? `${dir.label || "当前会话"}汇总中…`
          : doneCnt === totalN
          ? "已完成"
          : `生成中（${doneCnt}/${totalN}）…`)
      : (doneCnt === totalN ? "全部完成" : `生成中（${doneCnt}/${totalN}）…`);

    const details = el("details", { class: "msg-race-box", open: true });
    details.append(el("summary", {},
      el("span", {}, `多模型对比（${doneCnt}/${totalN} 完成${partialCnt ? ` · ${partialCnt} 待续写` : ""} · ${modeLabel}）`),
      el("span", { class: "head-meta" }, headRight)));

    if (run.prompt) {
      details.append(el("div", { class: "msg-race-insight" }, `命题与见解：${run.prompt}`));
    }

    const activeTab = defaultTabForArenaRun(run);
    const setTab = (nextKey) => {
      state.arena.tabByRun[run.id] = nextKey;
      state.paneSigs[activePaneKey()] = "";
      renderMessages(false);
    };

    const tabsBar = el("div", { class: "msg-race-tabs" });
    if (dir.enabled) {
      const dirBadge = dir.status === "done" ? "✓" : dir.status === "running" ? "⚡" : dir.status === "error" ? "⚠" : "⏳";
      tabsBar.append(el("button", {
        class: `msg-race-tab is-director ${activeTab === "__director__" ? "active" : ""}`,
        type: "button",
        onclick: () => setTab("__director__"),
      }, `✦ ${dir.label || "主控收敛矩阵"}`, el("span", { class: "msg-race-tab-meta" }, dirBadge)));
    }

    for (const mId of (run.models || [])) {
      const slot = run.results?.[mId] || { label: mId, status: "queued" };
      const vMeta = VENDOR_PALETTE[slot.vendor] || VENDOR_PALETTE.other;
      const sw = el("span", { class: "tok-leg-sw" });
      sw.style.background = vMeta.color;
      const metaTxt = slot.status === "done"
        ? (slot.elapsedMs ? `${Math.round(slot.elapsedMs / 1000)}s` : "✓")
        : slot.status === "partial"
        ? "⏸未完"
        : slot.status === "error"
        ? "⚠"
        : slot.draftText
        ? `${slot.draftText.length}字`
        : "…";
      tabsBar.append(el("button", {
        class: `msg-race-tab ${activeTab === mId ? "active" : ""}`,
        type: "button",
        onclick: () => setTab(mId),
      }, sw, shortArenaName(slot.label), el("span", { class: "msg-race-tab-meta" }, metaTxt)));
    }

    tabsBar.append(el("button", {
      class: `msg-race-tab ${activeTab === "__grid__" ? "active" : ""}`,
      type: "button",
      onclick: () => setTab("__grid__"),
    }, "并排速览"));

    if (run.exactPrompt) {
      tabsBar.append(el("button", {
        class: `msg-race-tab ${activeTab === "__prompt__" ? "active" : ""}`,
        type: "button",
        onclick: () => setTab("__prompt__"),
      }, "一致 Prompt"));
    }

    tabsBar.append(el("button", {
      class: "mini-btn",
      type: "button",
      style: "margin-left:auto",
      onclick: () => openArenaRunInDrawer(run, activeTab === "__grid__" ? "" : activeTab),
    }, "↗ 抽屉大屏细读"));
    details.append(tabsBar);

    if (activeTab === "__grid__") {
      const grid = el("div", { class: "msg-race-grid" });
      for (const mId of (run.models || [])) {
        const slot = run.results?.[mId] || { label: mId, status: "queued" };
        const vMeta = VENDOR_PALETTE[slot.vendor] || VENDOR_PALETTE.other;
        const sw = el("span", { class: "tok-leg-sw" });
        sw.style.background = vMeta.color;
        const stTxt = slot.status === "done"
          ? `${slot.elapsedMs ? (slot.elapsedMs / 1000).toFixed(1) + "s" : "完成"}`
          : slot.status === "partial"
          ? "⏸ High 未完待续"
          : slot.status === "error"
          ? "异常"
          : (slot.statusText || "High 推演中…");
        const rawBody = slot.finalText || slot.draftText || (slot.error ? `异常：${slot.error}` : "正在高档位独立推演…");
        const bodyNode = el("div", { class: "msg-race-col-body md-body", html: md(rawBody) });
        wireRichContent(bodyNode);

        const colActs = el("div", { style: "display:flex;justify-content:flex-end;gap:6px;flex-wrap:wrap" });
        if (slot.status === "partial" || slot.canContinue || slot.status === "error") {
          colActs.append(el("button", {
            class: "mini-btn",
            type: "button",
            onclick: () => void triggerArenaContinue(run.id, mId, "continue"),
          }, slot.status === "error" && !slot.finalText && !slot.draftText ? "↻ 重新跑该模型" : "⚡ 保持 High 接着写完"));
        }
        colActs.append(el("button", {
          class: "mini-btn",
          type: "button",
          onclick: () => setTab(mId),
        }, "逐字全文"));

        grid.append(el("div", { class: "msg-race-col" },
          el("div", { class: "msg-race-col-head" },
            el("strong", { style: "display:flex;align-items:center;gap:5px" }, sw, slot.label),
            el("span", { class: "head-meta" }, stTxt)),
          bodyNode,
          colActs));
      }
      details.append(grid);
    } else if (activeTab === "__director__") {
      const stage = el("div", { class: "msg-race-stage" });
      const dirTxt = dir.finalText || dir.draftText || "";
      const stageActs = el("div", { class: "msg-race-stage-acts" });
      if ((doneCnt >= 2 || (doneCnt >= 1 && dir.status === "error")) && dir.status !== "running") {
        stageActs.append(el("button", {
          class: "mini-btn",
          type: "button",
          onclick: () => void triggerArenaContinue(run.id, "", "resynthesize"),
        }, "↻ 重新汇总"));
      }
      if (dirTxt && !state.channelData?.readonly) {
        stageActs.append(el("button", {
          class: "mini-btn",
          type: "button",
          onclick: async () => {
            const replyMsg = `【按 ${dir.label || "当前会话"} 汇总的方案继续推进】\n${run.prompt ? `问题：${run.prompt}\n\n` : ""}${dirTxt.slice(0, 5000)}`;
            try {
              await sendDirectReply(replyMsg);
              toast("已将汇总方案发入当前对话");
            } catch (e) { toast(e.message); }
          },
        }, "✓ 按汇总方案继续聊"));
      }
      stage.append(el("div", { class: "msg-race-stage-head" },
        el("strong", {}, `${dir.label || "当前会话"} · 汇总结论与对比`),
        el("div", { class: "msg-race-stage-acts" },
          el("span", { class: "head-meta" }, dir.statusText || (dir.elapsedMs ? `${(dir.elapsedMs / 1000).toFixed(1)}s` : "")),
          stageActs)));
      const dirFallback = dir.status === "error" && dir.error
        ? `异常：${dir.error}`
        : `_${dir.statusText || "正在等待各模型完成回答，完成后自动汇总结论…"}_`;
      const bodyEl = el("div", {
        class: "msg-race-stage-body md-body",
        html: md(dirTxt || dirFallback),
      });
      wireRichContent(bodyEl);
      stage.append(bodyEl);
      details.append(stage);
    } else if (activeTab === "__prompt__") {
      const stage = el("div", { class: "msg-race-stage" });
      stage.append(
        el("div", { class: "msg-race-stage-head" },
          el("strong", {}, "100% 一致原始盲测 Prompt（全员无剧透独立输入校验）"),
          el("button", { class: "mini-btn", type: "button", onclick: () => copyText(run.exactPrompt || "", "已复制原始 Prompt") }, "复制 Prompt")),
        el("div", { class: "msg-race-stage-body md-body", html: renderCodeBox("markdown", run.exactPrompt || "") }));
      details.append(stage);
    } else {
      const slot = run.results?.[activeTab] || { label: activeTab, status: "queued" };
      const rawTxt = slot.finalText || slot.draftText || (slot.error ? `异常：${slot.error}` : "正在高档位独立推演…");
      const stage = el("div", { class: "msg-race-stage" });
      const stageActs = el("div", { class: "msg-race-stage-acts" },
        el("button", { class: "mini-btn", type: "button", onclick: () => copyText(rawTxt, "已复制该模型逐字原文") }, "复制全文"));
      if (rawTxt && !state.channelData?.readonly) {
        stageActs.append(el("button", {
          class: "mini-btn",
          type: "button",
          onclick: async () => {
            const replyMsg = `【参考 ${slot.label} 的方案继续推进】\n${run.prompt ? `我的关注点：${run.prompt}\n\n` : ""}${rawTxt.slice(0, 4800)}`;
            try {
              await sendDirectReply(replyMsg);
              toast(`已将「${slot.label}」方案发入当前对话`);
            } catch (e) { toast(e.message); }
          },
        }, "参考此方案继续聊"));
      }
      stage.append(el("div", { class: "msg-race-stage-head" },
        el("strong", {}, `${slot.label} · 原始回答（${rawTxt.length} 字）`),
        stageActs));
      if (slot.status === "partial" || slot.canContinue || slot.status === "error") {
        const isErrRetry = slot.status === "error" && !slot.finalText && !slot.draftText;
        stage.append(el("div", { class: "msg-race-partial-bar" },
          el("span", {}, isErrRetry ? `⚠ 该模型本轮调用异常，可一键按原高档位重新执行` : `⏸ 该模型在 High 高档位下输出达单轮时长上限，已 100% 保留前 ${rawTxt.length} 字（绝不降档为 Medium）`),
          el("button", {
            class: "primary mini-btn",
            type: "button",
            onclick: () => void triggerArenaContinue(run.id, activeTab, "continue"),
          }, isErrRetry ? "↻ 按原高档位重新跑" : "⚡ 保持 High 原档位接着写完")));
      }
      const bodyEl = el("div", { class: "msg-race-stage-body md-body", html: md(rawTxt) });
      wireRichContent(bodyEl);
      stage.append(bodyEl);
      details.append(stage);
    }

    wrap.append(details);
  }
  return wrap;
}

function handleArenaSseUpdate(run) {
  state.arena.activeRun = run;
  const idx = state.arena.runs.findIndex((x) => x.id === run.id);
  if (idx >= 0) state.arena.runs[idx] = run;
  else state.arena.runs.unshift(run);
  if (run.targetKey) {
    state.paneSigs[run.targetKey] = "";
    if (state.activeTarget === run.targetKey) renderMessages(false);
  }
}

// ---------- 7+1 舰队一键远端运维 ----------
async function triggerOpsAction(action, btnEl) {
  if (btnEl) btnEl.disabled = true;
  const outEl = $("ops-output");
  if (outEl) {
    outEl.hidden = false;
    outEl.textContent = "⏳ 已下发指令至 Mac Studio，正在执行…";
  }
  try {
    const r = await api("/api/ops/run", { body: { action } });
    if (r?.data?.job) renderOpsJobOutput(r.data.job);
  } catch (e) {
    if (outEl) outEl.textContent = "执行请求失败：" + e.message;
    toast(e.message);
  } finally {
    if (btnEl) setTimeout(() => { btnEl.disabled = false; }, 1500);
  }
}

function renderOpsJobOutput(job) {
  state.ops.lastJob = job;
  const deck = $("ops-deck");
  const outEl = $("ops-output");
  if (!outEl) return;
  if (deck && !deck.open) deck.open = true;
  outEl.hidden = false;
  const icon = job.status === "done" ? "✅" : job.status === "error" ? "⚠️" : "⏳";
  outEl.textContent = `${icon} [${job.action}] ${job.status === "done" ? "执行完毕" : job.status === "error" ? "执行异常" : "执行中"}\n${job.output || ""}`;
  if (job.status === "done") {
    toast("维护操作已完成");
    void loadView();
  }
}

function bindWarRoomVaultArenaAndOps() {
  if ($("wr-manage-proj-btn")) {
    $("wr-manage-proj-btn").onclick = () => {
      state.tokHub.projMgrOpen = true;
      openTokenHub("project");
    };
  }
  if ($("wr-open-vault-btn")) $("wr-open-vault-btn").onclick = () => openVaultModal(state.warroom.activeProject === "system" ? "" : state.warroom.activeProject);
  if ($("wr-refresh-btn")) $("wr-refresh-btn").onclick = () => loadAndRenderWarRoom(true);

  if ($("vault-modal")) {
    $("vault-modal").addEventListener("click", (e) => { if (e.target.id === "vault-modal") closeVaultModal(); });
    $("vault-close-btn").onclick = closeVaultModal;
    $("vault-refresh-btn").onclick = () => loadAndRenderVault(true);
    document.querySelectorAll("#vault-filter-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => { state.vault.filter = b.dataset.vfilter; renderVaultModal(); };
    });
    $("vault-proj-select").onchange = (e) => { state.vault.project = e.target.value; renderVaultModal(); };
    const onPolicyChange = async () => {
      try {
        const r = await api("/api/vault", {
          body: {
            action: "update_policy",
            maxAgeDays: Number($("vault-ttl-select").value || 30),
            maxSizeMb: Number($("vault-cap-select").value || 500),
          },
        });
        state.vault.data = { ...state.vault.data, ...r.data };
        toast("自动淘汰策略已生效");
        renderVaultModal();
      } catch (e) { toast(e.message); }
    };
    $("vault-ttl-select").onchange = onPolicyChange;
    $("vault-cap-select").onchange = onPolicyChange;
    $("vault-purge-btn").onclick = async () => {
      try {
        const r = await api("/api/vault", { body: { action: "purge_now" } });
        state.vault.data = { ...state.vault.data, ...r.data };
        const rm = r.data?.janitor?.removedCount || 0;
        const fb = fmtBytes(r.data?.janitor?.freedBytes || 0);
        toast(rm ? `已清理 ${rm} 份过期临时文件，释放 ${fb}（★ 留存项完好保留）` : "当前无过期临时文件需清理");
        renderVaultModal();
      } catch (e) { toast(e.message); }
    };
  }

  if ($("arena-modal")) {
    $("arena-modal").addEventListener("click", (e) => { if (e.target.id === "arena-modal") closeArenaModal(); });
    $("arena-close-btn").onclick = closeArenaModal;
    document.querySelectorAll("#arena-mode-seg .tok-seg-btn").forEach((b) => {
      b.onclick = () => {
        state.arena.mode = b.dataset.amode;
        if (state.arena.mode === "diverge" && (!state.arena.variants || state.arena.variants < 2)) state.arena.variants = 3;
        renderArenaModal();
      };
    });
    if ($("arena-variants-select")) {
      $("arena-variants-select").onchange = (e) => {
        state.arena.variants = Number(e.target.value || 3);
      };
    }
    if ($("arena-synthesize")) {
      $("arena-synthesize").onchange = (e) => {
        state.arena.synthesize = Boolean(e.target.checked);
      };
    }
    document.querySelectorAll("#arena-presets-row [data-preset]").forEach((btn) => {
      btn.onclick = () => {
        const pr = ARENA_PRESETS[btn.dataset.preset];
        if (!pr) return;
        const validSet = new Set((state.arena.catalog || []).map((c) => c.id));
        state.arena.selected = validSet.size ? pr.models.filter((x) => validSet.has(x)) : [...pr.models];
        state.arena.mode = pr.mode;
        state.arena.variants = pr.variants;
        state.arena.synthesize = pr.synthesize;
        state.arena.recReason = pr.reason;
        const promptEl = $("arena-prompt");
        if (pr.promptTemplate && promptEl) {
          const curVal = promptEl.value.trim();
          const isOtherPreset = Object.values(ARENA_PRESETS).some((p) => p.promptTemplate && p.promptTemplate.trim() === curVal);
          if (!curVal || isOtherPreset) {
            promptEl.value = pr.promptTemplate;
          }
        }
        renderArenaModal();
      };
    });
    $("arena-recommend-btn").onclick = async () => {
      const btn = $("arena-recommend-btn");
      btn.disabled = true;
      btn.textContent = "⚡ 分析中…";
      try {
        const ancTxt = state.arena.anchor?.text ? state.arena.anchor.text.slice(0, 600) : "";
        const q = `${$("arena-prompt").value.trim()} ${ancTxt}`.trim();
        const r = await api("/api/arena/recommend", { body: { prompt: q } });
        if (r?.data?.models?.length) {
          state.arena.selected = r.data.models;
          if (r.data.mode) state.arena.mode = r.data.mode;
          if (r.data.variants) state.arena.variants = r.data.variants;
          state.arena.recReason = `${r.data.reason}（${r.data.usedModel || "小模型"}）`;
          renderArenaModal();
          toast("已自动预勾推荐阵容与收敛模式");
        }
      } catch (e) { toast(e.message); }
      finally {
        btn.disabled = false;
        btn.textContent = "⚡ 智能推荐";
      }
    };
    $("arena-run-btn").onclick = async () => {
      const prompt = $("arena-prompt").value.trim();
      const anc = state.arena.anchor;
      if (!prompt && !anc?.text) { toast("请输入你的命题/见解或从回复的「更多」中发起对比"); $("arena-prompt").focus(); return; }
      if (!state.arena.selected.length) { toast("请至少勾选 1 个模型"); return; }
      const btn = $("arena-run-btn");
      btn.disabled = true;
      try {
        const r = await api("/api/arena/run", {
          body: {
            targetKey: anc?.targetKey || state.activeTarget,
            anchorMsgId: anc?.msgId || "",
            anchorWho: anc?.who || "",
            anchorText: anc?.text || "",
            contextTurns: anc?.contextTurns || [],
            prompt,
            models: state.arena.selected,
            mode: state.arena.mode,
            variants: state.arena.mode === "diverge" ? Number($("arena-variants-select")?.value || state.arena.variants || 3) : 1,
            synthesize: $("arena-synthesize") ? $("arena-synthesize").checked : true,
            includeCapsule: $("arena-inc-capsule").checked,
          },
        });
        if (r?.data?.run) {
          handleArenaSseUpdate(r.data.run);
          closeArenaModal();
          setLayout("workspace");
          const synthNote = r.data.run.director?.enabled ? `，完成后由 ${r.data.run.director.label} 汇总结论` : "";
          toast(`已在回复下方启动 ${r.data.run.models.length} 个模型对比${synthNote}`);
        }
      } catch (e) { toast(e.message); }
      finally { btn.disabled = false; }
    };
  }

  document.querySelectorAll("#ops-btns [data-ops]").forEach((btn) => {
    btn.onclick = () => triggerOpsAction(btn.dataset.ops, btn);
  });

  const langBtn = $("lang-toggle");
  if (langBtn) {
    langBtn.onclick = () => {
      const next = (document.documentElement.dataset.uiLang || "zh") === "zh" ? "en" : "zh";
      applyUiLang(next, true);
    };
  }
}

// ---------- 中英文界面切换（默认中文，支持 ?lang=en|zh 与本地记忆） ----------
const UI_TEXT_MAP = [
  [".layout-switch [data-layout-btn='workspace']", "对话", "Chat"],
  [".layout-switch [data-layout-btn='warroom']", "项目", "Projects"],
  [".layout-switch [data-layout-btn='cockpit']", "总览", "Overview"],
  ["#main-more .more-label", "更多", "More"],
  ["#warroom-stage .more-label", "更多", "More"],
  ["#main-more .menu-mobile-only[data-layout-btn='workspace']", "对话", "Chat"],
  ["#main-more .menu-mobile-only[data-layout-btn='warroom']", "项目", "Projects"],
  ["#main-more .menu-mobile-only[data-layout-btn='cockpit']", "总览", "Overview"],
  ["#btn-vault", "文件", "Files"],
  ["#btn-token-hub", "用量统计", "Usage"],
  ["#rail-digest-btn", "共享摘要", "Shared Digest"],
  ["#btn-arena", "多模型对比", "Compare Models"],
  ["#privacy-toggle", "防窥模式", "Privacy Blur"],
  ["#btn-install-app", "安装应用", "Install App"],
  ["#wr-open-vault-btn", "项目文件", "Project Files"],
  ["#wr-manage-proj-btn", "管理项目", "Manage Projects"],
  ["#wr-refresh-btn", "刷新", "Refresh"],
  ["#workspace-rail .rail-head h2", "对话", "Sessions"],
  ["#rail-timeline-title", "会话动态", "Recent Activity"],
  ["#rail-timeline-toggle", "查看更多", "Show more"],
  ["#rail-open-cockpit", "总览", "Overview"],
  [".mid-switch [data-mid-tab='chat']", "对话", "Chat"],
  [".mid-switch [data-mid-tab='status']", "状态", "Status"],
  ["#chat-send", "发送", "Send"],
  ["#chat-queue-btn", "排队", "Queue"],
  ["#chat-stop", "■ 停止", "■ Stop"],
  ["#quota-block .block-head h2", "订阅额度", "Subscription Quotas"],
  ["#token-block .block-head h2", "用量", "Token Usage"],
  ["#health-block .block-head h2", "服务状态", "Services"],
  ["#advanced-settings > summary", "高级设置", "Advanced"],
  ["#ops-deck > summary", "手动维护", "Maintenance"],
  ["#logout", "退出当前设备", "Sign out this device"],
  ["#tabbar [data-tab-btn='work'] span", "拍板", "Decide"],
  ["#tabbar [data-tab-btn='chat'] span", "对话", "Chat"],
  ["#tabbar [data-tab-btn='status'] span", "状态", "Status"],
  ["#tabbar [data-tab-btn='done'] span", "已交付", "Done"],
  ["#arena-modal-title", "多模型对比", "Compare Models"],
  ["#arena-recommend-btn", "推荐模型", "Suggest"],
  ["#arena-close-btn", "取消 ESC", "Close ESC"],
  ["#arena-run-btn", "开始对比", "Run Compare"],
  ["#arena-mode-seg [data-amode='diverge']", "多份方案", "Variants"],
  ["#arena-mode-seg [data-amode='council']", "交叉评审", "Peer Review"],
  ["#arena-mode-seg [data-amode='parallel']", "独立方案", "Parallel"],
  ["#arena-mode-seg [data-amode='redteam']", "撰写与审查", "Draft + Review"],
];

const UI_HEADING_PREFIX_MAP = [
  ["#asks-block .block-head h2", "要你决定 ", "Needs Decision "],
  ["#doing-block .block-head h2", "正在做 ", "In Progress "],
  ["#done-block .block-head h2", "最近做完 ", "Recently Done "],
  ["#fleet-block .block-head h2", "设备 ", "Machines "],
];

const UI_DYNAMIC_EXACT = {
  "实时": "Live",
  "连接中": "Connecting",
  "重连中": "Reconnecting",
  "一切正常": "Healthy",
  "有提醒": "Notice",
  "需要处理": "Action Needed",
  "读取中…": "Loading…",
  "搜索": "Search",
  "刷新": "Refresh",
  "旧话题": "Topics",
  "新话题": "New Topic",
  "追问": "Follow up",
  "推荐": "Recommended",
  "我有别的想法…": "Other response…",
  "已登录": "Signed in",
  "桌面版已登录": "Desktop signed in",
  "24/7 原会话直连": "24/7 Direct Session",
  "发送": "Send",
  "刚刚": "just now",
  "Enter 发送 · Shift+Enter 换行": "Enter to send · Shift+Enter for newline",
  "⌘Enter 发送 · Enter 换行": "⌘Enter to send · Enter for newline",
};
const UI_DYNAMIC_REV = Object.fromEntries(Object.entries(UI_DYNAMIC_EXACT).map(([k, v]) => [v, k]));
let _applyingUiLang = false;

function translateDynamicChrome(target) {
  const dict = target === "en" ? UI_DYNAMIC_EXACT : UI_DYNAMIC_REV;
  const sels = "#live-text, #status .txt, #chat-sub-actions button, .ask-card button, .ask-card .rec-tag, .doing-row button, .quota-login, .mode-badge, #send-mode-toggle, #chat-send, #fleet-asof";
  document.querySelectorAll(sels).forEach((el) => {
    if (el.children.length === 0) {
      const cur = (el.textContent || "").trim();
      if (dict[cur]) el.textContent = dict[cur];
    }
  });
  const chatTa = $("chat-text");
  if (chatTa) {
    const ph = chatTa.getAttribute("placeholder") || "";
    if (target === "en" && ph.startsWith("发给「")) {
      const who = ph.replace(/^发给「/, "").replace(/」.*$/, "").replace("（我）", "").replace("(我)", "").trim();
      chatTa.setAttribute("placeholder", `Message ${who || "session"}…`);
    } else if (target === "zh" && ph.startsWith("Message ")) {
      const who = ph.replace(/^Message\s+/, "").replace(/…$/, "").trim();
      chatTa.setAttribute("placeholder", `发给「${who}」…`);
    }
  }
}

function applyUiLang(lang, notify = false) {
  if (_applyingUiLang) return;
  _applyingUiLang = true;
  try {
    const target = lang === "en" ? "en" : "zh";
    document.documentElement.lang = target === "en" ? "en" : "zh-CN";
    document.documentElement.dataset.uiLang = target;
    try { localStorage.setItem("butler_lang", target); } catch {}
    const btn = $("lang-toggle");
    if (btn) btn.textContent = target === "en" ? "中文" : "EN";
    document.title = target === "en" ? "Butler · Workspace" : "Butler · 工作台";

    for (const [sel, zhTxt, enTxt] of UI_TEXT_MAP) {
      document.querySelectorAll(sel).forEach((node) => {
        node.textContent = target === "en" ? enTxt : zhTxt;
      });
    }
    const cmdkMenuBtn = $("btn-cmdk");
    if (cmdkMenuBtn && cmdkMenuBtn.firstChild && cmdkMenuBtn.firstChild.nodeType === Node.TEXT_NODE) {
      cmdkMenuBtn.firstChild.nodeValue = target === "en" ? "Commands " : "快捷指令 ";
    }
    const slashMenuBtn = $("btn-slash-hint");
    if (slashMenuBtn && slashMenuBtn.firstChild && slashMenuBtn.firstChild.nodeType === Node.TEXT_NODE) {
      slashMenuBtn.firstChild.nodeValue = target === "en" ? "Slash Menu " : "对话指令 ";
    }
    for (const [sel, zhPre, enPre] of UI_HEADING_PREFIX_MAP) {
      const node = document.querySelector(sel);
      if (node && node.firstChild && node.firstChild.nodeType === Node.TEXT_NODE) {
        node.firstChild.nodeValue = target === "en" ? enPre : zhPre;
      }
    }
    const rows = document.querySelectorAll("#rail-summary .rail-mini-lbl");
    if (rows[0]) rows[0].textContent = target === "en" ? "Pending" : "待拍板";
    if (rows[1]) rows[1].textContent = target === "en" ? "Machines" : "在线设备";

    const arenaTa = $("arena-prompt");
    if (arenaTa) {
      arenaTa.placeholder = target === "en"
        ? "Describe the question or design trade-off to compare across models…"
        : "输入要对比的问题、设计想法或审查要求（勾选的模型会收到同一份背景，跑完可自动汇总结论）…";
    }
    const qLegend = document.querySelector("#quota-block .quota-legend");
    if (qLegend) {
      qLegend.textContent = target === "en"
        ? "Vertical tick marks elapsed window time: left of tick = under pace, right = ahead of pace."
        : "竖线为当前时间进度基准线：实条在左偏闲，超右偏快。";
    }
    translateDynamicChrome(target);
    if (typeof window.__onButlerLangChange === "function") {
      try { window.__onButlerLangChange(target); } catch {}
    }
    if (notify) toast(target === "en" ? "Switched UI to English" : "界面已切换为中文");
  } finally {
    _applyingUiLang = false;
  }
}

function initUiLang() {
  let initial = "zh";
  try {
    const qLang = new URLSearchParams(location.search).get("lang");
    if (qLang === "en" || qLang === "zh") initial = qLang;
    else {
      const saved = localStorage.getItem("butler_lang");
      if (saved === "en" || saved === "zh") initial = saved;
    }
  } catch {}
  applyUiLang(initial);
  let rafId = 0;
  const obs = new MutationObserver(() => {
    if (_applyingUiLang || (document.documentElement.dataset.uiLang || "zh") !== "en") return;
    if (rafId) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      _applyingUiLang = true;
      try { translateDynamicChrome("en"); } finally { _applyingUiLang = false; }
    });
  });
  obs.observe(document.body, { childList: true, subtree: true, characterData: true });
}

// ---------- 启动 ----------
bind();
initUiLang();
if (location.hash === "#cockpit") setLayout("cockpit");
else if (location.hash === "#warroom") setLayout("warroom");
else if (location.hash === "#workspace") setLayout("workspace");
loadCache();
connectSSE();
void loadAllChannels(false);
void refreshSharedDigestSilently(false);
void refreshTokenAnalyticsSilently(false);
void refreshArenaRunsSilently();
loadView().then(() => {
  const m = location.hash.match(/^#chat-(.+)$/);
  if (m) {
    state.activeTarget = "butler";
    state.legacyThreadId = m[1];
    state.showLegacyTopics = true;
    setMobileTab("chat");
    setMidTab("chat");
    renderTopicStrip();
    void loadActiveChannel(true);
  }
});
setInterval(() => { if (!document.hidden) { void loadView(); void loadAllChannels(false); } }, 30000);
