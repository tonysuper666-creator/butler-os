"use strict";
const $ = (id) => document.getElementById(id);

const msg = $("msg");
const hint = $("hint");
const stageInit = $("stage-init");
const stageWait = $("stage-wait");
const reqBtn = $("req-btn");
const retryBtn = $("retry-btn");
const legacyBtn = $("legacy-btn");
const deviceInput = $("device-hint");
const waitCode = $("wait-code");
const waitDevice = $("wait-device");
const waitStatus = $("wait-status");
const waitTimer = $("wait-timer");

let activeReq = null;
let es = null;
let pollTimer = null;
let tickTimer = null;

if (new URLSearchParams(location.search).get("e") === "expired") {
  msg.textContent = "之前的登录链接已过期或已使用。直接点下面发起一键批准登录就行。";
}

function cleanup() {
  if (es) { try { es.close(); } catch {} es = null; }
  clearInterval(pollTimer); pollTimer = null;
  clearInterval(tickTimer); tickTimer = null;
}

function showState(kind, text) {
  stageWait.classList.remove("is-ok", "is-bad", "is-warn");
  if (kind) stageWait.classList.add(kind);
  waitStatus.textContent = text;
}

async function claimLogin() {
  if (!activeReq || activeReq.claiming) return;
  activeReq.claiming = true;
  cleanup();
  showState("is-ok", "已批准，正在进入 Butler…");
  try {
    const r = await fetch(`/api/login-requests/${encodeURIComponent(activeReq.id)}/claim`, {
      method: "POST",
      headers: { "x-butler": "1", "content-type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ secret: activeReq.claimSecret }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "领取登录态失败");
    location.replace("/");
  } catch (e) {
    activeReq.claiming = false;
    showState("is-bad", e.message);
    retryBtn.hidden = false;
  }
}

function handleStatus(st) {
  if (!st || !activeReq) return;
  if (st.status === "approved") {
    claimLogin();
  } else if (st.status === "rejected") {
    cleanup();
    showState("is-bad", "已在手机端拒绝本次登录");
    retryBtn.hidden = false;
  } else if (st.status === "expired") {
    cleanup();
    showState("is-warn", "登录请求已超时（5 分钟）");
    retryBtn.hidden = false;
  }
}

function startWaiting(req) {
  cleanup();
  activeReq = { ...req, claiming: false };
  stageInit.hidden = true;
  stageWait.hidden = false;
  retryBtn.hidden = true;
  hint.textContent = req.tgSent ? "" : "提示：Telegram 通道未配置或离线，请在已登录的 Butler 端点击批准。";
  waitCode.textContent = String(req.code || "----").split("").join(" ");
  waitDevice.textContent = `登录设备：${req.deviceLabel}`;
  showState("", "等待手机 Telegram 或已登录端批准…");

  const expMs = Date.parse(req.expiresAt);
  const updateClock = () => {
    const left = Math.max(0, Math.ceil((expMs - Date.now()) / 1000));
    const m = Math.floor(left / 60), s = left % 60;
    waitTimer.textContent = left > 0 ? `有效倒计时 ${m}:${String(s).padStart(2, "0")}` : "已过期";
    if (left <= 0) handleStatus({ status: "expired" });
  };
  updateClock();
  tickTimer = setInterval(updateClock, 1000);

  // SSE 实时监听 + 轮询兜底
  try {
    es = new EventSource(`/api/login-requests/${encodeURIComponent(req.id)}/stream?s=${encodeURIComponent(req.claimSecret)}`);
    es.addEventListener("status", (ev) => {
      try { handleStatus(JSON.parse(ev.data)); } catch {}
    });
  } catch { /* fallback to polling */ }

  pollTimer = setInterval(async () => {
    if (!activeReq || activeReq.claiming) return;
    try {
      const r = await fetch(`/api/login-requests/${encodeURIComponent(activeReq.id)}?s=${encodeURIComponent(activeReq.claimSecret)}`);
      if (!r.ok) return;
      const j = await r.json();
      handleStatus(j);
    } catch {}
  }, 2500);
}

async function requestPushLogin() {
  reqBtn.disabled = true;
  retryBtn.hidden = true;
  hint.textContent = "正在推送到手机 Telegram…";
  try {
    const r = await fetch("/api/login-requests", {
      method: "POST",
      headers: { "x-butler": "1", "content-type": "application/json" },
      body: JSON.stringify({ hint: deviceInput.value.trim() }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "发起登录失败");
    startWaiting(j);
  } catch (e) {
    hint.textContent = e.message;
    reqBtn.disabled = false;
  }
}

reqBtn.addEventListener("click", requestPushLogin);
deviceInput.addEventListener("keydown", (e) => { if (e.key === "Enter") requestPushLogin(); });
retryBtn.addEventListener("click", () => {
  cleanup();
  activeReq = null;
  stageWait.hidden = true;
  stageInit.hidden = false;
  reqBtn.disabled = false;
  hint.textContent = "";
});

legacyBtn.addEventListener("click", async () => {
  legacyBtn.disabled = true;
  hint.textContent = "发送备用登录链接中…";
  try {
    const r = await fetch("/api/login-link", { method: "POST", headers: { "x-butler": "1" } });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || "发送失败");
    hint.textContent = "备用登录链接已发到 Telegram。";
  } catch (e) {
    hint.textContent = e.message;
    legacyBtn.disabled = false;
  }
});
