"use strict";

/* ============================================================
 * 状态与工具
 * ============================================================ */
const $ = (id) => document.getElementById(id);
const APP = $("app");
const MSG = $("messages");
const LOG = $("log");
const WELCOME = $("welcome");
const PLAYER = $("player");
const LS = {
  mode: "voxdesk.mode",
  tts: "voxdesk.tts",
  web: "voxdesk.web",
  last: "voxdesk.lastChat",
};

const state = {
  ready: false,
  mode: localStorage.getItem(LS.mode) === "companion" ? "companion" : "general",
  ttsOn: localStorage.getItem(LS.tts) !== "0",
  webOn: localStorage.getItem(LS.web) !== "0",
  currentId: null,
  archived: false,
  readOnly: false,
  busy: false,
  // 当前会话在服务端 store 里的消息条数（A2 尾注信号用它算 response_index）。
  messageCount: 0,
  chats: [],
  archives: [],
  stats: { active: 0, archive: 0, limits: { active: 30, archive: 100, bytes: 1048576 } },
  emote: "default",
  dislikeCtx: null,
  // BYOK key 只活在本页 JS 内存里：不写 localStorage/sessionStorage/URL，
  // 每次 /api/chat 随 body 带上，退出演示或清除时置 null（F1）。
  byokKey: null,
};

const EMOTES = {
  default: { src: "/static/emotes/default.png", caption: "陪伴模式 · 我在" },
  happy: { src: "/static/emotes/happy.png", caption: "合作愉快！" },
  confused: { src: "/static/emotes/confused.png", caption: "？？？" },
  sorry: { src: "/static/emotes/sorry.png", caption: "对不起…" },
};

const emoteCache = new Map();
let emoteRenderSeq = 0;

function emoteFromEmotion(emotion) {
  return String(emotion || "").toLowerCase() === "negative" ? "sorry" : "happy";
}

function loadEmoteImage(src) {
  if (emoteCache.has(src)) return Promise.resolve(emoteCache.get(src));
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      emoteCache.set(src, img);
      resolve(img);
    };
    img.onerror = () => reject(new Error(`emote load failed: ${src}`));
    img.src = src;
  });
}

function themeAccent() {
  const value = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
  return value || "#4d6bfe";
}

async function drawEmotePixels(kind) {
  const seq = ++emoteRenderSeq;
  const data = EMOTES[kind] || EMOTES.default;
  try {
    const img = await loadEmoteImage(data.src);
    if (seq !== emoteRenderSeq) return;
    const canvas = $("emoteCanvas");
    if (!canvas) return;

    // 只提取 PNG 里的近白像素，再按主题色画成点阵。
    const source = document.createElement("canvas");
    source.width = img.naturalWidth;
    source.height = img.naturalHeight;
    const sctx = source.getContext("2d", { willReadFrequently: true });
    sctx.clearRect(0, 0, source.width, source.height);
    sctx.drawImage(img, 0, 0);
    const pixels = sctx.getImageData(0, 0, source.width, source.height).data;

    const scale = 4;
    canvas.width = source.width * scale;
    canvas.height = source.height * scale;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.imageSmoothingEnabled = false;
    ctx.fillStyle = themeAccent();

    for (let y = 0; y < source.height; y++) {
      for (let x = 0; x < source.width; x++) {
        const i = (y * source.width + x) * 4;
        const a = pixels[i + 3];
        if (a < 48) continue;
        const r = pixels[i];
        const g = pixels[i + 1];
        const b = pixels[i + 2];
        if (r < 180 || g < 180 || b < 180) continue;
        // 留 1px 间隙，形成可辨认的像素点阵。
        ctx.fillRect(x * scale + 1, y * scale + 1, scale - 1, scale - 1);
      }
    }
  } catch (err) {
    console.warn(err);
  }
}

function setEmote(kind) {
  const next = EMOTES[kind] ? kind : "default";
  const data = EMOTES[next];
  const canvas = $("emoteCanvas");
  const cap = $("emoteCaption");
  if (!canvas || !cap) return;
  state.emote = next;
  cap.textContent = data.caption;
  canvas.setAttribute("aria-label", data.caption);
  drawEmotePixels(next);
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderMarkdown(text) {
  let s = escapeHtml(text);
  const blocks = [];
  s = s.replace(/```([\s\S]*?)```/g, (_, code) => {
    blocks.push(`<pre><code>${code.trim()}</code></pre>`);
    return `\u0000${blocks.length - 1}\u0000`;
  });
  s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\n/g, "<br>");
  s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[Number(i)] || "");
  return s;
}

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value).slice(11, 16);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function formatBytes(n) {
  if (!n) return "0KB";
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))}KB`;
  return `${(n / 1024 / 1024).toFixed(1)}MB`;
}

function sourceLabel(s) {
  return s === "mic" ? "麦克风" : s === "desktop" ? "桌面音频" : "文字";
}

let toastTimer = null;
function toast(message, error = false) {
  const el = $("toast");
  el.textContent = String(message);
  el.classList.toggle("error", !!error);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3200);
}

/* ============================================================
 * 受控演示（F1）：口令登录 / 免费额度 / BYOK / 限流提示
 * ============================================================ */
const demo = { enabled: false, info: null };
const auth = { visible: false, promise: null, resolve: null, busy: false };
const rateLimit = { until: 0, timer: null };
const LOGIN_HINT = "这是受控演示环境，请输入部署者提供的口令。";
const BYOK_HINT = "填你自己的 DeepSeek API key 继续；key 只保存在本页面内存，用于本页之后的每次请求；"
  + "不会写入浏览器存储、URL 或日志，退出演示/刷新即清空。";
const BYOK_UNSUPPORTED_HINT = "当前模型模板不支持自带 key，请联系部署者。";
// v1 只有 deepseek 接受服务器中转 BYOK（契约 §3）。
const BYOK_TEMPLATES = ["deepseek"];
let byokPending = null;

// 登录遮罩期间页面不可交互：功能入口统一走这两个 helper（行为与旧的
// auth.visible 判断一致，只是不再散落各处）。
function canInteract() {
  return !auth.visible;
}

function requireAuth(message) {
  if (canInteract()) return true;
  if (message) toast(message, true);
  return false;
}

function apiError(message, status, data) {
  const err = new Error(message);
  err.status = status;
  err.data = data;
  return err;
}

function rateLimitLeft() {
  if (!rateLimit.until) return 0;
  return Math.max(0, Math.ceil((rateLimit.until - Date.now()) / 1000));
}

function updateSendLabel() {
  const left = rateLimitLeft();
  $("sendBtn").textContent = left > 0 ? `发送（${left}s）` : "发送";
}

// 发送按钮的统一禁用条件（含登录遮罩与 429 冷却）；setComposerEnabled 与输入
// 事件都走这里，避免倒计时期间被别的刷新重新点亮。
function sendBlocked(base) {
  return Boolean(base) || state.busy || !canInteract() || rateLimitLeft() > 0
    || !$("textInput").value.trim();
}

function retryAfterSeconds(res, data) {
  const fromBody = data ? Number(data.retry_after) : NaN;
  if (Number.isFinite(fromBody) && fromBody > 0) return Math.ceil(fromBody);
  const fromHeader = Number(res.headers.get("Retry-After"));
  if (Number.isFinite(fromHeader) && fromHeader > 0) return Math.ceil(fromHeader);
  return 30;
}

function startRateLimitCooldown(seconds) {
  const value = Number(seconds);
  const safe = Number.isFinite(value) && value > 0 ? Math.ceil(value) : 30;
  rateLimit.until = Date.now() + safe * 1000;
  if (rateLimit.timer) clearTimeout(rateLimit.timer);
  tickRateLimit();
}

function tickRateLimit() {
  const left = rateLimitLeft();
  if (left <= 0) {
    rateLimit.until = 0;
    rateLimit.timer = null;
    updateSendLabel();
    syncDialogueUI();
    return;
  }
  $("sendBtn").disabled = true;
  updateSendLabel();
  rateLimit.timer = setTimeout(tickRateLimit, 250);
}

// 额度文案的唯一拼装处：chip title 与 BYOK 弹窗共用（字段缺失落「—」）。
function quotaSummary(info) {
  const value = (key) => (info && info[key] != null ? info[key] : "—");
  return `已用 ${value("used_tokens")} / 预算 ${value("budget_tokens")} tokens`
    + ` · 剩余 ${value("remaining_tokens")} tokens · 重置 ${value("resets_at")}`;
}

// 限流窗口与 US4 计数（additive 字段）：有才拼，缺失即忽略，不补零不猜。
function usageCountSummaries(info) {
  const parts = [];
  const limit = info && info.rate_limit && typeof info.rate_limit === "object"
    ? info.rate_limit : null;
  if (limit && typeof limit.remaining === "number") {
    parts.push(`本分钟剩余 ${limit.remaining} 次`);
  }
  if (info && typeof info.rate_limited_count === "number") {
    parts.push(`今日被限流 ${info.rate_limited_count} 次`);
  }
  if (info && typeof info.byok_requests_count === "number") {
    parts.push(`BYOK ${info.byok_requests_count} 次`);
  }
  return parts;
}

function deployChipTitle(info, { byok = false } = {}) {
  const parts = [quotaSummary(info), ...usageCountSummaries(info)];
  if (byok) parts.push("当前使用你提供的 key（仅内存）");
  return `${parts.join(" · ")} · 点击刷新`;
}

function renderDeployChrome() {
  const chip = $("deployChip");
  if (!chip) return;
  const visible = demo.enabled && canInteract();
  chip.hidden = !visible;
  $("deployLogout").hidden = !visible;
  $("byokClear").hidden = !(visible && state.byokKey);
  if (!visible) return;
  const info = demo.info || {};
  if (state.byokKey) {
    chip.textContent = "演示 · 自带 key";
    chip.title = deployChipTitle(info, { byok: true });
    chip.classList.add("byok");
    return;
  }
  chip.classList.remove("byok");
  const used = typeof info.used_tokens === "number" ? info.used_tokens : null;
  const budget = typeof info.budget_tokens === "number" ? info.budget_tokens : null;
  if (used != null && budget != null && budget > 0) {
    const percent = Math.max(0, Math.min(100, Math.round((used * 100) / budget)));
    chip.textContent = `演示 · 额度已用 ${percent}%`;
  } else {
    chip.textContent = "演示模式";
  }
  chip.title = deployChipTitle(info);
}

function applyDeployStatus(info) {
  demo.enabled = Boolean(info && info.enabled === true);
  demo.info = demo.enabled ? info : null;
  renderDeployChrome();
}

// 状态查询失败（含演示关闭、网络失败）静默：不打扰用户，也不阻塞页面。
async function probeDeployStatus() {
  try {
    applyDeployStatus(await api("/api/deploy/status"));
  } catch { /* 静默 */ }
}

// 每次聊天成功后刷新一次状态（演示模式关闭时不发这个请求，保持旧行为）。
function refreshAfterChat() {
  if (demo.enabled) void probeDeployStatus();
}

function clearByokKey({ silent = false } = {}) {
  if (!state.byokKey) return;
  state.byokKey = null;
  renderDeployChrome();
  if (!silent) {
    toast("已清除自带 key，继续使用演示额度");
    if (demo.enabled) void probeDeployStatus();
  }
}

// ---------------------------------------------------------- BYOK 弹窗
function renderByokQuota(data) {
  const el = $("byokQuota");
  const used = data && typeof data.used_tokens === "number" ? data.used_tokens : null;
  const budget = data && typeof data.budget_tokens === "number" ? data.budget_tokens : null;
  if (used == null || budget == null) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.textContent = quotaSummary(data);
  el.hidden = false;
}

// 只有 deploy/status 明确说当前模板支持中转 BYOK 才给输入框；状态未知时保持
// 旧行为（不能因为状态没拉到就把入口判死）。空数组/不含 deepseek → 不支持。
function byokSupported() {
  const info = demo.info;
  if (!info || !Array.isArray(info.byok_templates)) return true;
  return info.byok_templates.some((name) => BYOK_TEMPLATES.includes(String(name)));
}

function openByokDialog(data) {
  if (byokPending) return byokPending.promise;
  const supported = byokSupported();
  renderByokQuota(data);
  const hint = $("byokHint");
  hint.textContent = supported ? BYOK_HINT : BYOK_UNSUPPORTED_HINT;
  $("byokKeyInput").value = "";
  $("byokKeyInput").hidden = !supported;
  $("byokSubmit").hidden = !supported;
  $("byokSubmit").disabled = true;
  $("byokCancel").textContent = supported ? "取消" : "关闭";
  $("byokDialog").hidden = false;
  if (supported) $("byokKeyInput").focus();
  else $("byokClose").focus();
  byokPending = {};
  byokPending.promise = new Promise((resolve) => { byokPending.resolve = resolve; });
  return byokPending.promise;
}

function closeByokDialog(key) {
  if (!byokPending) return;
  const pending = byokPending;
  byokPending = null;
  $("byokDialog").hidden = true;
  // 复位弹窗：下一次 402 无论模板是否支持都从干净状态开始。
  $("byokHint").textContent = BYOK_HINT;
  $("byokKeyInput").value = "";
  $("byokKeyInput").hidden = false;
  $("byokSubmit").hidden = false;
  $("byokSubmit").disabled = true;
  $("byokCancel").textContent = "取消";
  $("byokQuota").hidden = true;
  $("byokQuota").textContent = "";
  pending.resolve(key || null);
}

// ---------------------------------------------------------- 登录遮罩
function showLoginError(message) {
  const el = $("loginError");
  el.textContent = String(message || "");
  el.hidden = false;
}

function showLogin(hint) {
  if (auth.promise) return auth.promise;
  auth.visible = true;
  auth.busy = false;
  $("loginHint").textContent = hint || LOGIN_HINT;
  $("loginError").hidden = true;
  $("loginError").textContent = "";
  $("loginPassword").value = "";
  $("loginSubmit").disabled = false;
  $("loginSubmit").textContent = "进入演示";
  $("loginOverlay").hidden = false;
  APP.inert = true;
  setComposerEnabled(false);
  renderDeployChrome();
  $("loginPassword").focus();
  auth.promise = new Promise((resolve) => { auth.resolve = resolve; });
  return auth.promise;
}

function finishLogin() {
  const resolve = auth.resolve;
  auth.resolve = null;
  auth.promise = null;
  auth.visible = false;
  $("loginOverlay").hidden = true;
  $("loginPassword").value = "";
  APP.inert = false;
  renderDeployChrome();
  refreshHealthStrip(); // 登录成功后补拉常驻状态行（演示模式 /api/health 需要登录）
  if (state.ready) syncDialogueUI();
  if (resolve) resolve(true);
}

async function submitLogin() {
  if (auth.busy || !auth.visible) return;
  const input = $("loginPassword");
  const password = input.value;
  if (!password) {
    showLoginError("请输入演示口令");
    input.focus();
    return;
  }
  auth.busy = true;
  $("loginError").hidden = true;
  $("loginSubmit").disabled = true;
  $("loginSubmit").textContent = "登录中…";
  try {
    const res = await fetch("/api/deploy/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    let data = {};
    try { data = await res.json(); } catch { /* 非 JSON */ }
    if (!res.ok) {
      const fallback = res.status === 401 ? "演示口令不正确" : `登录失败（HTTP ${res.status}）`;
      showLoginError(data.error || fallback);
      input.value = "";
      input.focus();
      return;
    }
    const wasReady = state.ready;
    finishLogin();
    if (wasReady) void probeDeployStatus();
  } catch {
    showLoginError("网络异常，请重试");
    input.focus();
  } finally {
    auth.busy = false;
    if (auth.visible) {
      $("loginSubmit").disabled = false;
      $("loginSubmit").textContent = "进入演示";
    }
  }
}

async function logoutDemo() {
  clearByokKey({ silent: true });
  try {
    await fetch("/api/deploy/logout", { method: "POST" });
  } catch { /* 网络失败也按已退出处理 */ }
  demo.enabled = false;
  demo.info = null;
  renderDeployChrome();
  markHealthStripPending();
  showLogin("已退出演示，请重新输入演示口令。");
}

// ---------------------------------------------------------- 请求层
// 唯一挂 BYOK 的地方：value 可以是聊天 payload 对象，也可以是 api() 的 fetch
// options（401/402 后的重试路径）。语义：**有 key 才挂**；无 key、非对象、
// 非 JSON body 时原样返回同一个值（无 key 的请求逐字不变）。key 只走 POST body。
function withByokKey(value, key = state.byokKey) {
  if (!key || !value || typeof value !== "object" || Array.isArray(value)) return value;
  if (typeof value.body === "string") {
    try {
      const payload = JSON.parse(value.body);
      if (!payload || typeof payload !== "object" || Array.isArray(payload)) return value;
      return { ...value, body: JSON.stringify({ ...payload, byok_key: key }) };
    } catch {
      return value;
    }
  }
  if ("body" in value) return value;
  return { ...value, byok_key: key };
}

async function api(path, options = {}) {
  let request = options;
  let authRetried = false;
  let byokRetried = false;
  for (;;) {
    const res = await fetch(path, request);
    let data = {};
    try { data = await res.json(); } catch { /* 非 JSON */ }
    if (res.status === 401 && !authRetried) {
      authRetried = true;
      // 启动期（state.ready=false）是首次登录；会话中途才是登录过期。
      await showLogin(state.ready ? "登录已过期，请重新输入演示口令。" : LOGIN_HINT);
      continue; // 登录成功后原样重试这次请求
    }
    if (res.status === 402 && data.type === "DeployQuotaExceeded" && !byokRetried) {
      const key = await openByokDialog(data);
      if (!key) {
        throw apiError(
          data.error || "今日免费额度已用完，请填写自己的 API key 继续",
          402,
          data,
        );
      }
      state.byokKey = key;
      renderDeployChrome();
      request = withByokKey(request, key);
      byokRetried = true;
      continue; // 用 key 自动重试刚才失败的请求一次
    }
    if (res.status === 429) {
      const seconds = retryAfterSeconds(res, data);
      startRateLimitCooldown(seconds);
      const message = `请求过于频繁，请 ${seconds} 秒后再试`;
      toast(message, true);
      const err = apiError(message, 429, data);
      err.handled = true; // api() 已 toast，调用方不要重复提示
      throw err;
    }
    if (!res.ok || data.error) {
      throw apiError(data.error || `HTTP ${res.status}`, res.status, data);
    }
    return data;
  }
}

/* ============================================================
 * 尾注信号（A2）：六按钮 + 不喜欢属性纠正弹窗 + /api/signals
 * ============================================================ */
// 属性维度：key 必须与 signals.py 的 FACETS 同步（服务端校验 key，这里只管
// 展示）；顺序即弹窗里属性 chip 的展示顺序。
const SIGNAL_FACETS = [
  ["personality", "性格"],
  ["tone", "语气"],
  ["address", "称呼"],
  ["length", "长度"],
  ["format", "格式"],
  ["structure", "结构"],
  ["out_of_scope", "越界发言"],
  ["forbidden_speech", "不该说的话"],
  ["timbre", "音色"],
  ["speed", "语速"],
  ["volume", "音量"],
  ["content_error", "内容错误"],
  ["wrong_fact", "说错事实"],
];

async function postSignal(body) {
  return api("/api/signals", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// 信号请求体：conversation_id + 回答定位（response_index 优先，response_id 可选）。
function signalBody(signalType, ctx, extra = {}) {
  const conversationId = ctx.conversationId || state.currentId;
  if (!conversationId) return null;
  if (!Number.isInteger(ctx.index) && !ctx.responseId) return null;
  const body = {
    signal_type: signalType,
    conversation_id: conversationId,
    ...extra,
  };
  if (Number.isInteger(ctx.index)) body.response_index = ctx.index;
  if (ctx.responseId) body.response_id = ctx.responseId;
  return body;
}

async function recordSignal(signalType, ctx, extra = {}) {
  const body = signalBody(signalType, ctx, extra);
  if (!body) throw new Error("缺少会话或回答标识，无法记录信号");
  return postSignal(body);
}

// 额度显示：tokens 恒显（输入 / 输出 / 合计），缺失的项不显示；
// 缓存命中只在归一化字段 cache_hit_tokens 存在时显示（不占位、不补零、不猜）。
function formatUsage(usage) {
  if (!usage || typeof usage !== "object") return null;
  const parts = [];
  if (Number.isFinite(usage.prompt_tokens)) parts.push(`输入 ${usage.prompt_tokens}`);
  if (Number.isFinite(usage.completion_tokens)) parts.push(`输出 ${usage.completion_tokens}`);
  if (Number.isFinite(usage.total_tokens)) parts.push(`合计 ${usage.total_tokens}`);
  if (!parts.length) return null;
  if (Number.isFinite(usage.cache_hit_tokens)) parts.push(`缓存命中 ${usage.cache_hit_tokens}`);
  return parts.join(" · ");
}

function showUsage(usage) {
  const text = formatUsage(usage);
  if (!text) { toast("暂无额度数据"); return; }
  toast(text);
}

let dislikeDialog = null;

function ensureDislikeDialog() {
  if (dislikeDialog) return dislikeDialog;
  const backdrop = document.createElement("div");
  backdrop.className = "modal-backdrop";
  backdrop.id = "dislikeDialog";
  backdrop.hidden = true;
  const modal = document.createElement("div");
  modal.className = "modal";
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "dislikeTitle");
  const title = document.createElement("h3");
  title.id = "dislikeTitle";
  title.textContent = "这条回答哪里不对？";
  const hint = document.createElement("p");
  hint.className = "modal-hint";
  hint.textContent = "属性可多选。只写文本不选属性时先记录文本，属性由分类器稍后判断；什么都不选 = 纯负信号。";
  const grid = document.createElement("div");
  grid.className = "facet-grid";
  for (const [key, label] of SIGNAL_FACETS) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "facet-chip";
    chip.dataset.facet = key;
    chip.textContent = label;
    chip.setAttribute("aria-pressed", "false");
    chip.addEventListener("click", () => {
      const on = chip.getAttribute("aria-pressed") !== "true";
      chip.setAttribute("aria-pressed", on ? "true" : "false");
      chip.classList.toggle("on", on);
    });
    grid.appendChild(chip);
  }
  const text = document.createElement("textarea");
  text.id = "dislikeText";
  text.rows = 2;
  text.maxLength = 500;
  text.placeholder = "一句话说明哪里不对（可空）";
  const actions = document.createElement("div");
  actions.className = "modal-actions";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "ghost-btn";
  cancel.id = "dislikeCancel";
  cancel.textContent = "取消";
  cancel.addEventListener("click", closeDislikeDialog);
  const submit = document.createElement("button");
  submit.type = "button";
  submit.className = "send-btn";
  submit.id = "dislikeSubmit";
  submit.textContent = "提交";
  submit.addEventListener("click", submitDislike);
  actions.append(cancel, submit);
  modal.append(title, hint, grid, text, actions);
  backdrop.appendChild(modal);
  backdrop.addEventListener("click", (event) => {
    if (event.target === backdrop) closeDislikeDialog();
  });
  backdrop.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    closeDislikeDialog();
  });
  document.body.appendChild(backdrop);
  dislikeDialog = { backdrop, grid, text, submit };
  return dislikeDialog;
}

function openDislikeDialog(ctx) {
  const dialog = ensureDislikeDialog();
  // 快照会话 id：弹窗开着时切走会话也不会把信号写到别的会话上。
  state.dislikeCtx = { ...ctx, conversationId: ctx.conversationId || state.currentId };
  dialog.grid.querySelectorAll(".facet-chip").forEach((chip) => {
    chip.setAttribute("aria-pressed", "false");
    chip.classList.remove("on");
  });
  dialog.text.value = "";
  dialog.submit.disabled = false;
  dialog.backdrop.hidden = false;
  dialog.text.focus();
}

function closeDislikeDialog() {
  if (!dislikeDialog) return;
  dislikeDialog.backdrop.hidden = true;
  state.dislikeCtx = null;
}

async function submitDislike() {
  if (!dislikeDialog || !state.dislikeCtx) return;
  const ctx = state.dislikeCtx;
  const facets = [...dislikeDialog.grid.querySelectorAll('.facet-chip[aria-pressed="true"]')]
    .map((chip) => chip.dataset.facet);
  const text = dislikeDialog.text.value.trim();
  dislikeDialog.submit.disabled = true;
  try {
    await recordSignal("dislike", ctx, { facets, text });
    closeDislikeDialog();
    if (!facets.length && !text) toast("已记录：不喜欢（纯负信号）");
    else if (!facets.length) toast("已记录：不喜欢（文本已记录，属性待分类）");
    else toast(`已记录：不喜欢（${facets.length} 个属性）`);
  } catch (err) {
    dislikeDialog.submit.disabled = false;
    toast(`记录失败：${err.message || err}`, true);
  }
}


/* ============================================================
 * 版本与规约（F2）：当前状态 / 单条 Policy 开关 / 版本回退
 * ============================================================ */
// reason 是后端稳定枚举（promote.py 的 REASON_*），只在这里做中文展示。
const VERSION_REASON_LABELS = {
  initial: "初始版本",
  archive: "归档晋升",
  context_window: "上下文边界",
  boundary: "会话边界",
  user_toggle: "规约开关",
  user_rollback: "用户回退",
};

const PERSONA_PREVIEW_CHARS = 110;
// 面板是懒加载的：只有打开时才发 /api/current、/api/versions。
// detail 缓存 GET /api/versions/<id> 的详情：展开/收起只是显隐，不重复请求。
const versionsState = { busy: false, currentId: null, count: 0, detail: new Map() };

function versionReasonLabel(reason) {
  const key = String(reason || "");
  return VERSION_REASON_LABELS[key] || key || "未知";
}

// Persona 摘要：压平空白后截断；title 始终给全文（tooltip）。
function personaPreview(text) {
  const full = String(text || "").replace(/\s+/g, " ").trim();
  if (!full) return { short: "（未设置）", full: "" };
  const short = full.length > PERSONA_PREVIEW_CHARS
    ? `${full.slice(0, PERSONA_PREVIEW_CHARS)}…`
    : full;
  return { short, full };
}

function setVersionsEmpty(container, text) {
  container.replaceChildren();
  const empty = document.createElement("div");
  empty.className = "versions-empty";
  empty.textContent = text;
  container.appendChild(empty);
}

function renderVersionsPersona(data) {
  const list = $("personaList");
  list.replaceChildren();
  const persona = data && data.persona && typeof data.persona === "object" ? data.persona : {};
  [["general", "通用"], ["companion", "陪伴"]].forEach(([mode, labelText]) => {
    const { short, full } = personaPreview((persona[mode] || {}).text);
    const row = document.createElement("div");
    row.className = "persona-row";
    const label = document.createElement("span");
    label.className = "persona-label";
    label.textContent = labelText;
    const text = document.createElement("div");
    text.className = "persona-text";
    text.textContent = short;
    if (full) text.title = full;
    row.append(label, text);
    list.appendChild(row);
  });
}

function policyRow(policy) {
  const enabled = !!policy.enabled;
  const row = document.createElement("div");
  row.className = "policy-row";
  row.dataset.policyId = policy.id;
  const text = document.createElement("div");
  text.className = "policy-text";
  text.textContent = policy.text || policy.id || "";
  const toggle = document.createElement("label");
  toggle.className = "switch";
  toggle.title = enabled ? "停用这条规约" : "启用这条规约";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.className = "policy-toggle";
  input.checked = enabled;
  input.setAttribute("aria-label", `${enabled ? "停用" : "启用"}规约：${policy.text || policy.id}`);
  input.addEventListener("change", () => togglePolicy(policy, input));
  const track = document.createElement("span");
  track.className = "switch-track";
  const stateText = document.createElement("span");
  stateText.textContent = enabled ? "启用" : "停用";
  toggle.append(input, track, stateText);
  row.append(text, toggle);
  return row;
}

function renderVersionsPolicies(data) {
  const list = $("policyList");
  list.replaceChildren();
  const policies = data && Array.isArray(data.policies) ? data.policies : [];
  if (!policies.length) {
    setVersionsEmpty(list, "还没有 Policy（晋升后出现）");
    return;
  }
  policies.forEach((policy) => list.appendChild(policyRow(policy)));
}

// 版本详情（F2 修复 2）：GET /api/versions/<id> 的 diff/snapshot 摘要，就地展开。
const VERSION_DETAIL_MODES = [["general", "通用"], ["companion", "陪伴"]];

function versionDetailCounts(detail) {
  const diff = detail && detail.diff && typeof detail.diff === "object" ? detail.diff : {};
  const count = (key) => (Array.isArray(diff[key]) ? diff[key].length : 0);
  // 五类计数始终全给（0 也显示），避免「少了哪一类」要靠猜。
  return [
    `新增 ${count("added_policies")} 条规约`,
    `移除 ${count("removed_policies")} 条规约`,
    `变更 ${count("changed_policies")} 条规约`,
    `Persona 修订 ${count("persona_changes")} 处`,
    `跳过 ${count("skipped")} 项`,
  ];
}

function renderVersionDetail(box, version, detail) {
  box.replaceChildren();
  const reason = document.createElement("div");
  reason.className = "version-detail-reason";
  reason.textContent = `原因：${versionReasonLabel(version.reason)}`;
  box.appendChild(reason);
  const summary = document.createElement("div");
  summary.className = "version-detail-summary";
  summary.textContent = `变更：${versionDetailCounts(detail).join(" · ")}`;
  box.appendChild(summary);
  // snapshot.compiled 只有部分版本有；有才显示字数，没有就不占位、不补零。
  const compiled = detail && detail.snapshot && typeof detail.snapshot === "object"
    ? detail.snapshot.compiled : null;
  if (compiled && typeof compiled === "object") {
    const sizes = VERSION_DETAIL_MODES
      .map(([mode, labelText]) => (typeof compiled[mode] === "string"
        ? `${labelText} ${compiled[mode].length} 字` : null))
      .filter(Boolean);
    if (sizes.length) {
      const line = document.createElement("div");
      line.className = "version-detail-compiled";
      line.textContent = `编译文本：${sizes.join(" · ")}`;
      box.appendChild(line);
    }
  }
  if (detail && detail.note) {
    const note = document.createElement("div");
    note.className = "version-detail-note";
    note.textContent = `备注：${detail.note}`;
    box.appendChild(note);
  }
}

async function toggleVersionDetail(version, button, box) {
  if (!box.hidden) {
    box.hidden = true;
    button.textContent = "详情";
    return;
  }
  const cached = versionsState.detail.get(version.id);
  if (cached) {
    renderVersionDetail(box, version, cached);
    box.hidden = false;
    button.textContent = "收起";
    return;
  }
  button.disabled = true;
  try {
    const detail = await api(`/api/versions/${encodeURIComponent(version.id)}`);
    versionsState.detail.set(version.id, detail);
    renderVersionDetail(box, version, detail);
    box.hidden = false;
    button.textContent = "收起";
  } catch (err) {
    toast(`版本详情加载失败：${err.message || err}`, true);
  } finally {
    button.disabled = false;
  }
}

function versionRow(version) {
  const current = version.id === versionsState.currentId;
  const row = document.createElement("div");
  row.className = "version-row" + (current ? " current" : "");
  row.dataset.versionId = String(version.id);
  const main = document.createElement("div");
  main.className = "version-row-main";
  const title = document.createElement("div");
  title.className = "version-row-title";
  const id = document.createElement("span");
  id.className = "version-id";
  id.textContent = `#${version.id}`;
  const reason = document.createElement("span");
  reason.className = "version-reason";
  reason.textContent = versionReasonLabel(version.reason);
  const time = document.createElement("span");
  time.className = "version-time";
  time.textContent = formatTime(version.created_at);
  title.append(id, reason, time);
  if (current) {
    const badge = document.createElement("span");
    badge.className = "version-current";
    badge.textContent = "当前";
    title.appendChild(badge);
  }
  const summary = document.createElement("div");
  summary.className = "version-row-summary";
  summary.textContent = version.summary || "";
  main.append(title, summary);
  row.appendChild(main);
  const detailBox = document.createElement("div");
  detailBox.className = "version-detail";
  detailBox.hidden = true;
  const detailBtn = document.createElement("button");
  detailBtn.type = "button";
  detailBtn.className = "ghost-btn version-detail-btn";
  detailBtn.textContent = "详情";
  detailBtn.title = `查看版本 #${version.id} 的变更详情`;
  detailBtn.addEventListener("click", () => { void toggleVersionDetail(version, detailBtn, detailBox); });
  row.appendChild(detailBtn);
  if (!current) {
    const rollback = document.createElement("button");
    rollback.type = "button";
    rollback.className = "ghost-btn version-rollback";
    rollback.textContent = "回退到此版本";
    rollback.title = `回退到版本 #${version.id}`;
    rollback.addEventListener("click", () => rollbackToVersion(version.id));
    row.appendChild(rollback);
  }
  row.appendChild(detailBox);
  return row;
}

function renderVersionList(data) {
  const list = $("versionList");
  list.replaceChildren();
  const versions = data && Array.isArray(data.versions) ? data.versions : [];
  versionsState.currentId = data && data.current_version_id != null
    ? data.current_version_id : null;
  versionsState.count = versions.length;
  $("versionsCurrent").textContent = versionsState.currentId == null
    ? "当前版本：尚无版本"
    : `当前版本：#${versionsState.currentId}`;
  if (!versions.length) {
    setVersionsEmpty(list, "还没有版本（晋升后出现）");
    return;
  }
  versions.forEach((version) => list.appendChild(versionRow(version)));
}

function syncVersionsControls() {
  $("versionsRollbackLast").disabled = versionsState.busy || versionsState.currentId == null
    || versionsState.count === 0;
  document.querySelectorAll("#versionsDialog .version-rollback").forEach((btn) => {
    btn.disabled = versionsState.busy;
  });
  document.querySelectorAll("#versionsDialog .version-detail-btn").forEach((btn) => {
    btn.disabled = versionsState.busy;
  });
  document.querySelectorAll("#versionsDialog .policy-toggle").forEach((input) => {
    input.disabled = versionsState.busy;
  });
}

async function loadVersionsPanel() {
  const [current, versionList] = await Promise.all([api("/api/current"), api("/api/versions")]);
  renderVersionsPersona(current);
  renderVersionsPolicies(current);
  renderVersionList(versionList);
}

async function openVersionsDialog() {
  const dialog = $("versionsDialog");
  if (!dialog.hidden) return;
  dialog.hidden = false;
  setVersionsEmpty($("personaList"), "加载中…");
  setVersionsEmpty($("policyList"), "加载中…");
  setVersionsEmpty($("versionList"), "加载中…");
  $("versionsCurrent").textContent = "当前版本：—";
  versionsState.currentId = null;
  versionsState.count = 0;
  versionsState.busy = true;
  syncVersionsControls();
  $("versionsClose").focus();
  try {
    await loadVersionsPanel();
  } catch (err) {
    const message = `加载失败：${err.message || err}`;
    setVersionsEmpty($("personaList"), message);
    setVersionsEmpty($("policyList"), message);
    setVersionsEmpty($("versionList"), message);
    toast(err.message || String(err), true);
  } finally {
    versionsState.busy = false;
    syncVersionsControls();
  }
}

function closeVersionsDialog() {
  const dialog = $("versionsDialog");
  if (!dialog || dialog.hidden) return;
  dialog.hidden = true;
  versionsState.currentId = null;
  versionsState.count = 0;
  $("versionsBtn").focus();
}

async function togglePolicy(policy, input) {
  if (versionsState.busy) {
    input.checked = !!policy.enabled;
    return;
  }
  const enabled = !!input.checked;
  versionsState.busy = true;
  syncVersionsControls();
  try {
    const result = await api(`/api/policies/${encodeURIComponent(policy.id)}/toggle`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    toast(result.changed === false
      ? "规约状态未变化"
      : (enabled ? "已启用规约" : "已停用规约"));
    await loadVersionsPanel();
  } catch (err) {
    input.checked = !!policy.enabled; // 失败时把开关拨回去
    toast(err.message || String(err), true);
  } finally {
    versionsState.busy = false;
    syncVersionsControls();
  }
}

async function rollbackToVersion(versionId) {
  if (versionsState.busy) return;
  versionsState.busy = true;
  syncVersionsControls();
  try {
    const result = await api("/api/versions/rollback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version_id: versionId }),
    });
    const target = result && result.restored_from != null ? result.restored_from : versionId;
    toast(`已回退到版本 ${target}`);
    await loadVersionsPanel();
  } catch (err) {
    toast(err.message || String(err), true);
  } finally {
    versionsState.busy = false;
    syncVersionsControls();
  }
}


/* ============================================================
 * 服务状态面板（F3）：把 /api/health 从一次性 toast 升级为常驻面板。
 * 面板只读，打开/刷新时各 fetch 一次；按钮语义不再弹 toast。
 * ============================================================ */
const TTS_ENGINE_LABELS = { http: "GSV", sapi: "系统音色", piper: "Piper" };
// supervisor.status()["state"] 的取值（tts/src/voxdesk_tts/supervisor.py）。
// reused 只为兼容旧字段形状保留：当前实现里复用外部服务记 external。
const TTS_RUNNING_STATES = new Set(["running", "external", "reused"]);
const TTS_STATE_LABELS = {
  running: "运行中",
  external: "运行中",
  reused: "运行中",
  starting: "启动中",
  disabled: "未启用",
  failed: "启动失败",
  stopped: "已停止",
};
const HEALTH_SERVICE_FIELDS = [
  ["state", "托管状态"],
  ["pid", "进程 PID"],
  ["port", "端口"],
  ["restarts", "重启次数"],
  ["last_error", "最近错误"],
];
const healthState = { busy: false, last: null };

function ttsEngineLabel(name) {
  const key = String(name || "");
  if (!key) return "未知";
  return TTS_ENGINE_LABELS[key] || key;
}

// 三态判定顺序（票面验收）：降级标记优先，其次看托管器状态，最后看引擎是否已加载。
// 返回值 label 是面板中文态，detail 只在有原因时展示（降级/失败/未启用）。
function ttsStatus(health) {
  const service = health && health.tts_service && typeof health.tts_service === "object"
    ? health.tts_service : null;
  const state = service ? String(service.state || "") : "";
  if (health && health.tts_degraded) {
    return {
      label: "已降级",
      tone: "warn",
      detail: service && service.last_error ? String(service.last_error) : "",
    };
  }
  if (service) {
    const label = TTS_STATE_LABELS[state];
    if (label) {
      const tone = TTS_RUNNING_STATES.has(state) ? "ok"
        : state === "starting" ? "warn"
        : state === "failed" || state === "stopped" ? "bad" : "muted";
      let detail = service.last_error ? String(service.last_error) : "";
      if (!detail && state === "external") detail = "复用外部服务，非本进程托管";
      return { label, tone, detail };
    }
    return { label: "未知", tone: "muted", detail: state ? `state=${state}` : "" };
  }
  if (health && health.tts_loaded) return { label: "运行中", tone: "ok", detail: "" };
  return { label: "未启用", tone: "muted", detail: "" };
}

function setHealthTone(el, tone) {
  el.classList.remove("health-ok", "health-warn", "health-bad", "health-muted");
  el.classList.add(`health-${tone || "muted"}`);
}

// ---------------------------------------------------------- 常驻状态行
// 侧栏底部的紧凑状态（F3 修复 1）：/api/health 的 TTS 态 + ASR 加载态。
// 打开页面拉一次、点击手动刷新、登录成功后补拉；401 只落「登录后显示」，
// 其余失败落「服务状态不可用」——两者都不弹 toast（状态行是常驻旁白）。
const healthStrip = { busy: false, status: "idle", last: null, refreshQueued: false };

function healthStripTone(tts, data) {
  if (tts.tone === "ok" && !data.asr_loaded) return "warn";
  return tts.tone || "muted";
}

function setHealthStrip(text, tone, title) {
  const el = $("statusStrip");
  if (!el) return;
  $("statusStripText").textContent = text;
  const dot = el.querySelector(".status-dot");
  if (dot) dot.className = `status-dot ${tone || "muted"}`;
  el.title = title || "点击刷新服务状态";
}

function renderStatusStrip(health) {
  const data = health && typeof health === "object" ? health : {};
  const tts = ttsStatus(data);
  const asr = data.asr_loaded ? "已加载" : "未加载";
  healthStrip.status = "ok";
  setHealthStrip(
    `TTS ${tts.label} · ASR ${asr}`,
    healthStripTone(tts, data),
    `TTS：${tts.label}${tts.detail ? `（${tts.detail}）` : ""} · ASR ${asr} · 点击刷新服务状态`,
  );
}

function markHealthStripPending() {
  healthStrip.last = null;
  if (healthStrip.status === "pending") return;
  healthStrip.status = "pending";
  setHealthStrip("登录后显示服务状态", "muted", "演示模式需要登录后读取服务状态");
}

async function probeHealthStrip() {
  if (healthStrip.busy) return;
  healthStrip.busy = true;
  try {
    // 独立于 api()：状态行不能因为 401 自己弹登录框，401 只是「等登录」。
    const res = await fetch("/api/health", { headers: { Accept: "application/json" } });
    if (res.status === 401) {
      markHealthStripPending();
      return;
    }
    let data = {};
    try { data = await res.json(); } catch { /* 非 JSON */ }
    if (!res.ok || (data && data.error)) {
      throw new Error((data && data.error) || `HTTP ${res.status}`);
    }
    healthStrip.last = data;
    renderStatusStrip(data);
  } catch (err) {
    healthStrip.status = "error";
    setHealthStrip("服务状态不可用", "bad", `服务状态不可用：${err.message || err} · 点击重试`);
  } finally {
    healthStrip.busy = false;
    if (healthStrip.refreshQueued) {
      healthStrip.refreshQueued = false;
      void probeHealthStrip();
    }
  }
}

// 登录成功后补拉：请求在跑就排队，等这次结束再补，不丢「登录后必须刷新」。
function refreshHealthStrip() {
  if (healthStrip.busy) {
    healthStrip.refreshQueued = true;
    return;
  }
  void probeHealthStrip();
}

// GSV 明细：pid=null 表示本进程没有托管进程（外部服务/未启动），显示「未托管」；
// 其余空值落「—」，last_error 空值落「无」。
function healthServiceValue(field, value) {
  if (field === "pid") return value == null ? "未托管" : String(value);
  if (field === "last_error") return value ? String(value) : "无";
  return value == null || value === "" ? "—" : String(value);
}

function renderHealthService(service) {
  const box = $("healthService");
  box.replaceChildren();
  if (!service || typeof service !== "object") {
    const empty = document.createElement("div");
    empty.className = "health-empty";
    empty.textContent = "未托管";
    box.appendChild(empty);
    return;
  }
  HEALTH_SERVICE_FIELDS.forEach(([field, labelText]) => {
    const row = document.createElement("div");
    row.className = "health-row";
    row.dataset.serviceField = field;
    const label = document.createElement("span");
    label.className = "health-label";
    label.textContent = labelText;
    const value = document.createElement("span");
    value.className = "health-value";
    if (field !== "last_error") value.classList.add("health-mono");
    value.textContent = healthServiceValue(field, service[field]);
    row.append(label, value);
    box.appendChild(row);
  });
}

function healthClock() {
  const now = new Date();
  return [now.getHours(), now.getMinutes(), now.getSeconds()]
    .map((n) => String(n).padStart(2, "0")).join(":");
}

function renderHealth(health) {
  const data = health && typeof health === "object" ? health : {};
  healthState.last = data;
  renderStatusStrip(data);

  const tts = ttsStatus(data);
  $("healthAsr").textContent = data.asr_loaded ? "已加载" : "未加载";
  setHealthTone($("healthAsr"), data.asr_loaded ? "ok" : "muted");
  $("healthTtsStatus").textContent = tts.label;
  setHealthTone($("healthTtsStatus"), tts.tone);
  $("healthTtsEngine").textContent = ttsEngineLabel(data.tts_engine);
  $("healthTtsDetail").textContent = tts.detail;
  $("healthTtsDetail").hidden = !tts.detail;
  renderHealthService(data.tts_service);

  $("healthModel").textContent = data.model || data.default_model || "—";
  $("healthApiKey").textContent = data.api_key ? "已配置" : "未配置";

  const store = data.store && typeof data.store === "object" ? data.store : {};
  const limits = store.limits && typeof store.limits === "object" ? store.limits : {};
  $("healthStoreActive").textContent = `${store.active ?? 0} / ${limits.active ?? "—"}`;
  $("healthStoreArchive").textContent = `${store.archive ?? 0} / ${limits.archive ?? "—"}`;
  $("healthStoreBytes").textContent = limits.bytes ? formatBytes(limits.bytes) : "—";
  $("healthUpdated").textContent = `更新于 ${healthClock()}`;

  $("healthLoading").hidden = true;
  $("healthContent").hidden = false;
}

async function loadHealthPanel() {
  if (healthState.busy) return;
  healthState.busy = true;
  $("healthRefresh").disabled = true;
  $("healthError").hidden = true;
  try {
    renderHealth(await api("/api/health"));
  } catch (err) {
    const message = err && err.message ? err.message : String(err);
    $("healthError").textContent = `加载失败：${message}`;
    $("healthError").hidden = false;
    if (!healthState.last) $("healthLoading").hidden = true;
    toast(message, true);
  } finally {
    healthState.busy = false;
    $("healthRefresh").disabled = false;
  }
}

function openHealthDialog() {
  const dialog = $("healthDialog");
  if (!dialog || !dialog.hidden) return;
  dialog.hidden = false;
  $("healthError").hidden = true;
  if (healthState.last) {
    // 先渲染缓存再刷新：面板不会在每次打开时闪一下「加载中」。
    renderHealth(healthState.last);
  } else {
    $("healthLoading").hidden = false;
    $("healthContent").hidden = true;
  }
  $("healthClose").focus();
  loadHealthPanel();
}

function closeHealthDialog() {
  const dialog = $("healthDialog");
  if (!dialog || dialog.hidden) return;
  dialog.hidden = true;
  $("healthBtn").focus();
}

/* ============================================================
 * 侧栏 / 会话列表
 * ============================================================ */
function updateStats() {
  const limits = state.stats?.limits || { active: 30, archive: 100, bytes: 1048576 };
  $("activeCount").textContent = `${state.chats.length}/${limits.active}`;
  $("archiveCount").textContent = `${state.archives.length}/${limits.archive}`;
  const total = (state.stats.active_bytes || 0) + (state.stats.archive_bytes || 0);
  $("storageText").textContent = `活跃 ${state.chats.length}/${limits.active} · 归档 ${state.archives.length}/${limits.archive} · ${formatBytes(total)}`;
}

function chatRow(item, archived) {
  const row = document.createElement("div");
  row.className = "chat-row" + (state.currentId === item.id && state.archived === archived ? " active" : "");
  row.title = item.title || "新对话";
  const main = document.createElement("div");
  main.className = "chat-row-main";
  const title = document.createElement("div");
  title.className = "chat-row-title";
  title.textContent = item.title || "新对话";
  const meta = document.createElement("div");
  meta.className = "chat-row-meta";
  meta.textContent = `${item.mode === "companion" ? "陪伴" : "通用"} · ${formatTime(item.updated_at)} · ${formatBytes(item.bytes)}`;
  main.append(title, meta);

  const actions = document.createElement("div");
  actions.className = "chat-row-actions";
  const archiveBtn = document.createElement("button");
  archiveBtn.className = "mini-btn";
  archiveBtn.textContent = archived ? "↩" : "⇩";
  archiveBtn.title = archived ? "恢复" : "归档";
  archiveBtn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    try {
      if (archived) await restoreChat(item.id);
      else await archiveChat(item.id);
    } catch (err) { toast(err.message || String(err), true); }
  });
  const delBtn = document.createElement("button");
  delBtn.className = "mini-btn";
  delBtn.textContent = "×";
  delBtn.title = "删除";
  delBtn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    await deleteChat(item.id, archived);
  });
  actions.append(archiveBtn, delBtn);

  row.append(main, actions);
  row.addEventListener("click", () => loadChat(item.id, archived).catch((err) => toast(err.message, true)));
  return row;
}

function renderLists() {
  const active = $("chatList");
  active.innerHTML = "";
  if (!state.chats.length) {
    const empty = document.createElement("div");
    empty.className = "empty-list";
    empty.textContent = "还没有对话";
    active.appendChild(empty);
  } else {
    state.chats.forEach((item) => active.appendChild(chatRow(item, false)));
  }
  const archived = $("archiveList");
  archived.innerHTML = "";
  if (!state.archives.length) {
    const empty = document.createElement("div");
    empty.className = "empty-list";
    empty.textContent = "暂无归档";
    archived.appendChild(empty);
  } else {
    state.archives.forEach((item) => archived.appendChild(chatRow(item, true)));
  }
  updateStats();
}

async function refreshLists() {
  try {
    const [a, b] = await Promise.all([api("/api/chats"), api("/api/chats?archived=1")]);
    state.chats = a.items || [];
    state.archives = b.items || [];
    state.stats = a.stats || state.stats;
    renderLists();
  } catch (err) {
    console.warn("refresh chats failed", err);
  }
}

/* ============================================================
 * 消息渲染
 * ============================================================ */
function hideWelcome(hide) { WELCOME.hidden = !!hide; }
function scrollBottom() { MSG.scrollTop = MSG.scrollHeight; }

function addSources(container, sources) {
  if (!sources || !sources.length) return;
  const wrap = document.createElement("div");
  wrap.className = "sources";
  sources.forEach((s, i) => {
    const a = document.createElement("a");
    a.className = "source-chip";
    a.href = s.url;
    a.target = "_blank";
    a.rel = "noreferrer";
    a.title = s.title || s.url;
    const n = document.createElement("b");
    n.textContent = String(i + 1);
    a.append(n, document.createTextNode(` ${s.title || s.url}`));
    wrap.appendChild(a);
  });
  container.appendChild(wrap);
}

function addMeta(container, msg) {
  const parts = [];
  if (msg.role === "user") {
    parts.push(sourceLabel(msg.source));
    if (msg.asr_ms) parts.push(`ASR ${Math.round(msg.asr_ms)}ms`);
  } else {
    if (msg.model) parts.push(msg.model);
    if (msg.tool_rounds) parts.push(`联网 ${msg.tool_rounds} 次`);
    if (msg.llm_ms != null) parts.push(`LLM ${Math.round(msg.llm_ms)}ms`);
    if (msg.tts_ms != null) parts.push(`合成 ${Math.round(msg.tts_ms)}ms`);
  }
  parts.push(formatTime(msg.created_at));
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = parts.filter(Boolean).join(" · ");
  container.appendChild(meta);
}

// /api/chat 响应 → 渲染用的消息数据（新消息与重新生成共用）。
function assistantData(data, { question = "", index = null, created_at = null } = {}) {
  return {
    sources: data.sources || [],
    model: data.model,
    tool_rounds: data.tool_rounds,
    llm_ms: data.llm_ms,
    tts_ms: data.tts_ms,
    first_token_ms: data.first_token_ms,
    audio: data.audio || null,
    response_id: data.response_id,
    emotion: data.emotion || "neutral",
    created_at: created_at || new Date().toISOString(),
    question,
    index,
    usage: data.usage || null,
  };
}

function toolButton(label, title, onClick, { disabled = false } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "tool-btn";
  btn.textContent = label;
  if (title) btn.title = title;
  btn.disabled = !!disabled;
  btn.addEventListener("click", onClick);
  return btn;
}

// 尾注六按钮：复制、重新生成、喜欢、不喜欢、朗读、额度（分享已删除，不建）。
// 复制/朗读只作弱遥测（learning=false），喜欢/不喜欢/重新生成进学习回路。
function assistantTools(wrap, text, msg) {
  const tools = document.createElement("div");
  tools.className = "msg-tools";
  const ctx = {
    conversationId: msg.conversationId || null,
    index: Number.isInteger(msg.index) ? msg.index : null,
    responseId: msg.response_id || null,
    question: msg.question || "",
    source: msg.source || "text",
  };

  tools.appendChild(toolButton("复制", "复制回答正文", async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast("已复制");
    } catch {
      toast("复制失败", true);
    }
    recordSignal("copy", ctx).catch((err) => console.warn("copy signal failed", err));
  }));

  tools.appendChild(toolButton("重新生成", "用同一提问重新生成；旧回答不再显示", () => {
    regenerateAnswer(wrap, msg, ctx);
  }));

  tools.appendChild(toolButton("喜欢", "记录喜欢（进学习回路）", async () => {
    try {
      await recordSignal("like", ctx);
      toast("已记录：喜欢");
    } catch (err) {
      toast(`记录失败：${err.message || err}`, true);
    }
  }));

  tools.appendChild(toolButton("不喜欢", "记录不喜欢，并说明哪里不对", () => {
    openDislikeDialog(ctx);
  }));

  tools.appendChild(toolButton("朗读", msg.audio ? "重播这条回答的语音" : "这条回答没有音频", () => {
    playAudio(msg.audio);
    recordSignal("replay", ctx).catch((err) => console.warn("replay signal failed", err));
  }, { disabled: !msg.audio }));

  // 额度只是显示（design），不产生信号事件；usage 软依赖 C2 落库字段。
  tools.appendChild(toolButton("额度", "查看这条回答的 tokens 用量", () => {
    showUsage(msg.usage);
  }));

  return tools;
}

// 重新生成：负信号绑定被顶掉的旧回答（服务端写 replaces_response）；服务端
// **就地替换** store 里的旧 assistant（不追加 user），界面用同一下标替换显示，
// 刷新后不会重复（code-review 修复；design §事件与候选）。
async function regenerateAnswer(row, msg, ctx) {
  if (!requireAuth("请先完成演示登录")) return;
  if (state.readOnly) { toast("已归档的对话只读，不能重新生成", true); return; }
  if (state.busy) { toast("请等当前回答完成", true); return; }
  if (continuous.active || autoTurn.active) { toast("连续对话进行中，暂不能重新生成", true); return; }
  const conversationId = ctx.conversationId || state.currentId;
  const question = String(ctx.question || "").trim();
  if (!conversationId) { toast("会话尚未保存，无法重新生成", true); return; }
  if (!question) { toast("找不到这条回答对应的提问，无法重新生成", true); return; }
  if (!Number.isInteger(ctx.index)) { toast("找不到这条回答在会话里的位置，无法重新生成", true); return; }

  state.busy = true;
  row.classList.add("regenerating");
  // 强负信号先落库：即使重新生成失败，这条否定已经记在旧回答上。
  recordSignal("regenerate", { ...ctx, conversationId })
    .catch((err) => console.warn("regenerate signal failed", err));
  try {
    const data = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(withByokKey({
        conversation_id: conversationId,
        text: question,
        mode: state.mode,
        speak: state.ttsOn,
        web: state.webOn,
        source: ctx.source || "text",
        asr_ms: 0,
        track_playback: false,
        regenerate_index: ctx.index, // 就地替换该 assistant 消息（不追加 user）
      })),
    });
    refreshAfterChat();
    const newRow = messageElement("assistant", data.reply || "（空回复）", assistantData(data, {
      question,
      index: ctx.index,
    }));
    row.replaceWith(newRow);
    state.currentId = data.conversation_id || conversationId;
    setEmote(emoteFromEmotion(data.emotion));
    if (data.tts_error) toast(`文字已保存；朗读失败：${data.tts_error}`, true);
    else if (data.audio && state.ttsOn) playAudio(data.audio);
    await refreshLists();
    toast("已重新生成");
  } catch (err) {
    row.classList.remove("regenerating");
    if (!err.handled) toast(`重新生成失败：${err.message || err}`, true);
  } finally {
    state.busy = false;
    syncDialogueUI();
  }
}


function messageElement(role, text, msg = {}) {
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;
  if (msg.response_id) wrap.dataset.responseId = msg.response_id;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (role === "user") {
    bubble.textContent = text;
  } else {
    bubble.innerHTML = renderMarkdown(text);
    addSources(bubble, msg.sources);
  }
  wrap.appendChild(bubble);
  addMeta(wrap, { role, ...msg });
  if (msg.playback?.status === "interrupted") addInterruptedBadge(wrap);

  if (role === "assistant") wrap.appendChild(assistantTools(wrap, text, msg));
  return wrap;
}

function addInterruptedBadge(row) {
  if (row.querySelector(".interrupted-badge")) return;
  const badge = document.createElement("div");
  badge.className = "interrupted-badge";
  badge.textContent = "播报已被插话打断";
  row.appendChild(badge);
}

function addUser(text, source = "text", asrMs = 0) {
  hideWelcome(true);
  const row = messageElement("user", text, { source, asr_ms: asrMs, created_at: new Date().toISOString() });
  LOG.appendChild(row);
  scrollBottom();
  return row;
}

function addAssistant(text, data = {}) {
  hideWelcome(true);
  const row = messageElement("assistant", text, data);
  LOG.appendChild(row);
  scrollBottom();
  return row;
}

function addThinking() {
  hideWelcome(true);
  const wrap = document.createElement("div");
  wrap.className = "msg assistant";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  const think = document.createElement("span");
  think.className = "thinking";
  think.innerHTML = "<i></i><i></i><i></i><span>思考中</span>";
  bubble.appendChild(think);
  wrap.appendChild(bubble);
  LOG.appendChild(wrap);
  scrollBottom();
  return wrap;
}

function addError(text) {
  hideWelcome(true);
  const wrap = document.createElement("div");
  wrap.className = "msg assistant";
  const bubble = document.createElement("div");
  bubble.className = "error-bubble";
  bubble.textContent = `⚠ ${text}`;
  wrap.appendChild(bubble);
  LOG.appendChild(wrap);
  scrollBottom();
  return wrap;
}

function clearMessages(showWelcome = true) {
  LOG.innerHTML = "";
  hideWelcome(!showWelcome);
}

/* ============================================================
 * 会话打开/新建
 * ============================================================ */
function setComposerEnabled(enabled) {
  $("textInput").disabled = !enabled;
  $("sendBtn").disabled = sendBlocked(!enabled);
  updateSendLabel();
  $("micBtn").disabled = !enabled;
  $("desktopBtn").disabled = !enabled;
  $("composer").classList.toggle("disabled", !enabled);
}

function applyMode(mode) {
  state.mode = mode === "companion" ? "companion" : "general";
  localStorage.setItem(LS.mode, state.mode);
  APP.classList.toggle("companion", state.mode === "companion");
  document.querySelectorAll("#modeSwitch button").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.mode === state.mode);
  });
  $("modeBadge").textContent = state.mode === "companion" ? "陪伴模式" : "通用模式";
  $("welcomeSub").textContent = state.mode === "companion"
    ? "按住 F2 说话，按 F3 开始/停止桌面音频。陪伴模式只支持语音输入，对话仍会保存。"
    : "输入文字，或按住 F2 说话；按 F3 开始/停止桌面音频。回答默认朗读。";
  $("textInput").placeholder = state.mode === "companion"
    ? "陪伴模式仅支持语音输入"
    : "发消息，Enter 发送，Shift+Enter 换行…";
  if (state.mode === "companion") setEmote(state.emote || "default");
}

function newChat() {
  if (!canInteract()) return; // 登录遮罩期间页面不可操作
  continuous.stop("已切换对话，连续对话已停止");
  autoTurn.cancel("已切换对话，本轮已取消");
  closeDislikeDialog();
  state.currentId = null;
  state.messageCount = 0;
  state.archived = false;
  state.readOnly = false;
  localStorage.removeItem(LS.last);
  clearMessages(true);
  $("chatTitle").textContent = "新对话";
  $("readonlyBadge").hidden = true;
  setComposerEnabled(true);
  applyMode(state.mode);
  state.emote = "default";
  setEmote("default");
  $("sendBtn").disabled = true; // 空输入不可发送
  $("textInput").focus();
}

async function loadChat(id, archived = false) {
  continuous.stop("已切换对话，连续对话已停止");
  autoTurn.cancel("已切换对话，本轮已取消");
  const data = await api(`/api/chats/${encodeURIComponent(id)}${archived ? "?archived=1" : ""}`);
  continuous.stop("已切换对话，连续对话已停止");
  autoTurn.cancel("已切换对话，本轮已取消");
  closeDislikeDialog();
  state.currentId = data.id;
  state.messageCount = (data.messages || []).length;
  state.archived = archived;
  state.readOnly = archived;
  applyMode(data.mode || "general");
  $("chatTitle").textContent = data.title || "对话";
  $("readonlyBadge").hidden = !archived;
  clearMessages(false);
  if (archived) {
    const note = document.createElement("div");
    note.className = "readonly-note";
    note.textContent = "这条对话已归档，只读。可在左侧归档列表点 ↩ 恢复后继续。";
    LOG.appendChild(note);
  }
  // 尾注信号要能定位到 store 里的那条回答：渲染时带 messages 下标与它对应的提问。
  let question = "";
  (data.messages || []).forEach((msg, index) => {
    if (msg.role === "user") {
      question = msg.text || "";
      LOG.appendChild(messageElement("user", msg.text || "", msg));
    } else if (msg.role === "assistant") {
      LOG.appendChild(messageElement("assistant", msg.text || "", { ...msg, index, question }));
    }
  });
  setComposerEnabled(!archived);
  if (!archived) localStorage.setItem(LS.last, id);
  const lastAssistant = [...(data.messages || [])].reverse().find((m) => m.role === "assistant");
  setEmote(lastAssistant ? emoteFromEmotion(lastAssistant.emotion) : "default");
  MSG.scrollTop = MSG.scrollHeight;
}

async function archiveChat(id) {
  const res = await api(`/api/chats/${encodeURIComponent(id)}/archive`, { method: "POST" });
  if (state.currentId === id) newChat();
  await refreshLists();
  if (res.purged && res.purged.length) toast(`归档已满，自动清理了 ${res.purged.length} 条最旧归档`);
  else toast("已归档");
}

async function restoreChat(id) {
  await api(`/api/chats/${encodeURIComponent(id)}/restore`, { method: "POST" });
  await refreshLists();
  if (state.currentId === id && state.archived) {
    await loadChat(id, false);
  }
  toast("已恢复到最近对话");
}

async function deleteChat(id, archived) {
  if (!window.confirm("确定删除这条对话？删除后不可恢复。")) return;
  try {
    await api(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (state.currentId === id) newChat();
    await refreshLists();
    toast("已删除");
  } catch (err) { toast(err.message, true); }
}

/* ============================================================
 * 发送对话
 * ============================================================ */
async function submit(text, source = "text", asrMs = 0, turnId = null, context = null) {
  if (!canInteract()) return { ok: false, error: "请先完成演示登录" };
  if (autoTurn.active || (continuous.active && !context)) return { ok: false, error: "当前正在连续对话" };
  const value = String(text || "").trim();
  if (!value || state.busy || state.readOnly) return { ok: false, error: "当前无法发送，请稍后恢复" };
  if (state.mode === "companion" && source === "text") {
    toast("陪伴模式只支持语音输入", true);
    return;
  }
  state.busy = true;
  $("sendBtn").disabled = true;
  if (source !== "text") setEmote("confused");
  addUser(value, source, asrMs);
  const thinking = addThinking();
  const t0 = performance.now();
  const speakRequested = state.ttsOn;
  try {
    const data = await api("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: context ? AbortSignal.timeout(45000) : undefined,
      body: JSON.stringify(withByokKey({
        conversation_id: context ? context.conversationId : (state.currentId || ""),
        text: value,
        mode: state.mode,
        speak: speakRequested,
        web: state.webOn,
        source,
        asr_ms: asrMs || 0,
        turn_id: turnId,
        track_playback: Boolean(context?.headphone),
      })),
    });
    refreshAfterChat();
    thinking.remove();
    if (context && !context.isCurrent()) return { cancelled: true };
    state.currentId = data.conversation_id;
    localStorage.setItem(LS.last, state.currentId);
    state.archived = false;
    state.readOnly = false;
    $("readonlyBadge").hidden = true;
    setComposerEnabled(!continuous.active);
    if ($("chatTitle").textContent === "新对话") {
      $("chatTitle").textContent = value.slice(0, 24);
    }
    addAssistant(data.reply || "（空回复）", assistantData(data, {
      question: value,
      index: state.messageCount + 1,
    }));
    state.messageCount += 2; // 服务端刚追加了 user + assistant
    setEmote(emoteFromEmotion(data.emotion));
    if (data.tts_error) toast(`文字已保存；朗读失败：${data.tts_error}`, true);
    let playback = null;
    let startPlayback = null;
    if (context?.headphone) {
      if (speakRequested && state.ttsOn) {
        if (data.tts_error || !data.audio) throw new Error(data.tts_error || "本轮没有可播放的声音");
        startPlayback = () => state.ttsOn ? roundPlayback.play(data.audio, { responseId: data.response_id }) : null;
      }
    } else if (context && speakRequested && state.ttsOn) {
      if (data.tts_error || !data.audio) throw new Error(data.tts_error || "本轮没有可播放的声音，请点击恢复");
      playback = roundPlayback.play(data.audio);
    } else if (data.audio && state.ttsOn) playAudio(data.audio);
    await refreshLists();
    if (context && !context.isCurrent()) return { cancelled: true };
    const end = Math.round(performance.now() - t0);
    $("connState").textContent = `联网工具 · ${data.web ? "已用" : "关"} · 端到端 ${end}ms`;
    return { ok: true, conversationId: data.conversation_id, playback, startPlayback, responseId: data.response_id };
  } catch (err) {
    thinking.remove();
    if (context && !context.isCurrent()) return { cancelled: true };
    addError(err.message || String(err));
    setEmote("sorry");
    if (err.status === 409) toast("活跃对话已达 30 条，请先归档或删除", true);
    else if (err.status === 413) toast("单会话已达 1MB，请归档并新开", true);
    else if (!err.handled) toast(err.message || "请求失败", true);
    return { ok: false, error: err.message || "请求失败" };
  } finally {
    state.busy = false;
    syncDialogueUI();
    if (!context || context.isCurrent()) $("textInput").focus();
  }
}

/* ============================================================
 * TTS 播放
 * ============================================================ */
function playAudio(url) {
  if (!url) return;
  if (continuous.active) continuous.pause("已手动播放，连续对话暂停");
  PLAYER.src = url;
  PLAYER.play().then(() => { $("stopTTS").hidden = false; }).catch(() => {
    toast("浏览器拦截了自动播放，点一下页面再试", true);
  });
}
function stopAudio() {
  roundPlayback.stop();
  try { PLAYER.pause(); PLAYER.currentTime = 0; } catch { /* ignore */ }
  $("stopTTS").hidden = true;
}
PLAYER.addEventListener("ended", () => { if (!roundPlayback.active) $("stopTTS").hidden = true; });
PLAYER.addEventListener("pause", () => { if (!roundPlayback.active) $("stopTTS").hidden = true; });

/* ============================================================
 * 录音：麦克风 / 桌面音频
 * ============================================================ */
const recorder = {
  ctx: null, stream: null, source: null, processor: null, mute: null,
  chunks: [], kind: null, startedAt: 0, timer: null, autoStop: null, keyHeld: false,
};

function ensureAudioContext() {
  if (!recorder.ctx) {
    recorder.ctx = new (window.AudioContext || window.webkitAudioContext)();
  }
  return recorder.ctx;
}

function updateVoiceUI(kind) {
  const panel = $("voicePanel");
  const micBtn = $("micBtn");
  const desktopBtn = $("desktopBtn");
  if (kind) {
    panel.hidden = false;
    $("voiceText").textContent = kind === "mic" ? "正在听（麦克风）…" : "正在听（桌面音频）…";
    micBtn.classList.toggle("recording", kind === "mic");
    desktopBtn.classList.toggle("recording", kind === "desktop");
    micBtn.querySelector(".round-label").textContent = kind === "mic" ? "停止" : "语音";
    desktopBtn.querySelector(".round-label").textContent = kind === "desktop" ? "停止" : "桌面";
  } else {
    panel.hidden = true;
    micBtn.classList.remove("recording");
    desktopBtn.classList.remove("recording");
    micBtn.querySelector(".round-label").textContent = "语音";
    desktopBtn.querySelector(".round-label").textContent = "桌面";
  }
}

function resample16k(input, srcRate) {
  if (srcRate === 16000) return input;
  const n = Math.max(1, Math.floor(input.length * 16000 / srcRate));
  const out = new Float32Array(n);
  const ratio = srcRate / 16000;
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const f = pos - i0;
    const a = input[i0] || 0;
    const b = input[Math.min(i0 + 1, input.length - 1)] || 0;
    out[i] = a * (1 - f) + b * f;
  }
  return out;
}

function toPcm16(input) {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const v = Math.max(-1, Math.min(1, input[i]));
    out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  return out;
}

async function startRecording(kind) {
  if (continuous.active) return;
  if (continuous.engaged) continuous.stop();
  if (autoTurn.active) return;
  if (state.readOnly || state.busy) return;
  if (recorder.stream) {
    await stopRecording(true);
    return;
  }
  stopAudio();
  let stream;
  try {
    if (kind === "desktop") {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      });
      if (!stream.getAudioTracks().length) {
        stream.getTracks().forEach((t) => t.stop());
        toast("没有捕获到系统音频。共享时请勾选“分享系统音频/音频”", true);
        return;
      }
      // 保留 video track：部分浏览器一旦停止 video，会连带终止整个共享会话/音频。
    } else {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    }
  } catch (err) {
    const name = err && err.name ? err.name : "Error";
    toast(name === "NotAllowedError" ? "麦克风/屏幕共享被拒绝，请检查浏览器权限" : `无法打开音频：${name}`, true);
    return;
  }

  const ctx = ensureAudioContext();
  try { await ctx.resume(); } catch { /* ignore */ }
  const source = ctx.createMediaStreamSource(stream);
  const processor = ctx.createScriptProcessor(4096, 1, 1);
  const mute = ctx.createGain();
  mute.gain.value = 0;
  source.connect(processor);
  processor.connect(mute);
  mute.connect(ctx.destination);

  recorder.stream = stream;
  recorder.source = source;
  recorder.processor = processor;
  recorder.mute = mute;
  recorder.chunks = [];
  recorder.kind = kind;
  recorder.startedAt = performance.now();
  processor.onaudioprocess = (event) => {
    if (!recorder.stream) return;
    const data = event.inputBuffer.getChannelData(0);
    recorder.chunks.push(new Float32Array(data));
    // 最多录 30 秒
    const total = recorder.chunks.reduce((n, c) => n + c.length, 0);
    if (total > recorder.ctx.sampleRate * 30) stopRecording(true);
  };

  updateVoiceUI(kind);
  setEmote("confused");
  clearInterval(recorder.timer);
  recorder.timer = setInterval(() => {
    const sec = (performance.now() - recorder.startedAt) / 1000;
    $("voiceTimer").textContent = `${sec.toFixed(1)}s`;
  }, 100);
  recorder.autoStop = setTimeout(() => { if (recorder.stream) stopRecording(true); }, 30000);
}

async function stopRecording(send = true) {
  if (!recorder.stream) return;
  const kind = recorder.kind;
  const sampleRate = recorder.ctx.sampleRate;
  clearInterval(recorder.timer);
  clearTimeout(recorder.autoStop);
  recorder.timer = null;
  recorder.autoStop = null;

  try { recorder.processor.onaudioprocess = null; } catch { /* ignore */ }
  for (const node of [recorder.processor, recorder.source, recorder.mute]) {
    try { node && node.disconnect(); } catch { /* ignore */ }
  }
  recorder.stream.getTracks().forEach((t) => t.stop());
  const chunks = recorder.chunks;
  const started = recorder.startedAt;
  recorder.stream = null;
  recorder.source = null;
  recorder.processor = null;
  recorder.mute = null;
  recorder.chunks = [];
  recorder.kind = null;
  recorder.keyHeld = false;
  updateVoiceUI(null);

  const duration = (performance.now() - started) / 1000;
  if (!send || duration < 0.35) {
    if (send) {
      setEmote("confused");
      toast("录音太短，已忽略");
    }
    return;
  }

  let total = 0;
  for (const c of chunks) total += c.length;
  const merged = new Float32Array(total);
  let offset = 0;
  for (const c of chunks) { merged.set(c, offset); offset += c.length; }

  const pcm = toPcm16(resample16k(merged, sampleRate));
  const panel = $("voicePanel");
  panel.hidden = false;
  $("voiceText").textContent = "正在转写…";
  $("voiceTimer").textContent = "";
  try {
    const res = await fetch("/api/asr", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: pcm.buffer,
    });
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    const text = String(data.text || "").trim();
    if (!text) {
      setEmote("confused");
      toast("没有识别到文字，请再说一次", true);
      return;
    }
    await submit(text, kind, data.asr_ms || 0);
  } catch (err) {
    setEmote("sorry");
    toast(`语音识别失败：${err.message || err}`, true);
  } finally {
    panel.hidden = true;
  }
}

async function toggleRecording(kind) {
  if (recorder.stream) {
    await stopRecording(true);
  } else {
    await startRecording(kind);
  }
}

async function toggleDesktopRecording() {
  if (recorder.stream) {
    if (recorder.kind === "desktop") {
      await stopRecording(true);
      return;
    }
    // 麦克风正在录时按 F3：丢弃当前麦克风录音，切换到桌面音频
    await stopRecording(false);
  }
  await startRecording("desktop");
}

/* ============================================================
 * 设置 / 事件
 * ============================================================ */
function syncSettingsUI() {
  $("ttsToggle").checked = state.ttsOn;
  $("webToggle").checked = state.webOn;
  $("connState").textContent = `联网工具 · ${state.webOn ? "开" : "关"}`;
}

function bind() {
  $("autoTurnStart").addEventListener("click", () => {
    if (continuous.active) return;
    continuous.stop();
    autoTurn.start($("autoTurnPolicy").value);
  });
  $("autoTurnCancel").addEventListener("click", () => {
    if (continuous.active) continuous.stop(); else autoTurn.cancel();
  });
  $("continuousStart").addEventListener("click", () => continuous.start($("autoTurnPolicy").value));
  $("headphoneStart").addEventListener("click", () => continuous.start($("autoTurnPolicy").value, "headphone"));
  $("continuousResume").addEventListener("click", () => continuous.resume());
  $("continuousStop").addEventListener("click", () => continuous.stop());
  $("newChat").addEventListener("click", newChat);
  $("sendBtn").addEventListener("click", () => {
    if (!requireAuth() || rateLimitLeft() > 0) return;
    const text = $("textInput").value.trim();
    if (!text) return;
    $("textInput").value = "";
    autoGrow();
    submit(text, "text", 0);
  });
  $("textInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("sendBtn").click();
    }
  });
  $("textInput").addEventListener("input", () => {
    autoGrow();
    $("sendBtn").disabled = sendBlocked(state.readOnly);
    updateSendLabel();
  });
  $("micBtn").addEventListener("click", () => toggleRecording("mic"));
  $("desktopBtn").addEventListener("click", () => toggleRecording("desktop"));
  $("stopTTS").addEventListener("click", () => {
    if (continuous.active) continuous.pause("播报已停止，点击恢复对话"); else stopAudio();
  });
  $("healthBtn").addEventListener("click", openHealthDialog);
  $("healthClose").addEventListener("click", closeHealthDialog);
  $("healthRefresh").addEventListener("click", () => loadHealthPanel());
  $("statusStrip").addEventListener("click", () => { void probeHealthStrip(); });
  $("healthDialog").addEventListener("click", (event) => {
    if (event.target === $("healthDialog")) closeHealthDialog();
  });
  $("versionsBtn").addEventListener("click", openVersionsDialog);
  $("versionsClose").addEventListener("click", closeVersionsDialog);
  $("versionsRollbackLast").addEventListener("click", () => rollbackToVersion(null));
  $("versionsDialog").addEventListener("click", (event) => {
    if (event.target === $("versionsDialog")) closeVersionsDialog();
  });
  // 受控演示（F1）：登录表单、BYOK 弹窗、状态条与退出入口。
  $("loginForm").addEventListener("submit", (event) => {
    event.preventDefault();
    submitLogin();
  });
  $("byokSubmit").addEventListener("click", () => {
    const key = $("byokKeyInput").value.trim();
    if (!key) return;
    closeByokDialog(key);
  });
  $("byokCancel").addEventListener("click", () => closeByokDialog(null));
  $("byokClose").addEventListener("click", () => closeByokDialog(null));
  $("byokDialog").addEventListener("click", (event) => {
    if (event.target === $("byokDialog")) closeByokDialog(null);
  });
  $("byokKeyInput").addEventListener("input", () => {
    $("byokSubmit").disabled = !$("byokKeyInput").value.trim();
  });
  $("byokKeyInput").addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    const key = $("byokKeyInput").value.trim();
    if (!key) return;
    event.preventDefault();
    closeByokDialog(key);
  });
  $("deployChip").addEventListener("click", () => {
    if (demo.enabled) void probeDeployStatus();
  });
  $("byokClear").addEventListener("click", () => clearByokKey());
  $("deployLogout").addEventListener("click", () => { void logoutDemo(); });
  // Esc 关闭面板：挂在 document 上，按钮重渲染后焦点落回 body 也能关。
  // 登录遮罩故意不响应 Esc（只能提交口令）。
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("byokDialog").hidden) {
      event.stopPropagation();
      closeByokDialog(null);
      return;
    }
    if (!$("healthDialog").hidden) {
      event.stopPropagation();
      closeHealthDialog();
      return;
    }
    if (!$("versionsDialog").hidden) {
      event.stopPropagation();
      closeVersionsDialog();
    }
  });
  $("ttsToggle").addEventListener("change", (e) => {
    state.ttsOn = e.target.checked;
    localStorage.setItem(LS.tts, state.ttsOn ? "1" : "0");
    if (!state.ttsOn) { roundPlayback.skip(); stopAudio(); }
  });
  $("webToggle").addEventListener("change", (e) => {
    state.webOn = e.target.checked;
    localStorage.setItem(LS.web, state.webOn ? "1" : "0");
    syncSettingsUI();
  });
  document.querySelectorAll("#modeSwitch button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.mode === state.mode) return;
      applyMode(btn.dataset.mode);
      newChat();
      toast(btn.dataset.mode === "companion" ? "已切换到陪伴模式：只能用语音输入" : "已切换到通用模式");
    });
  });
  $("openSidebar").addEventListener("click", () => $("sidebar").classList.add("open"));
  $("closeSidebar").addEventListener("click", () => $("sidebar").classList.remove("open"));
  $("suggestions").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-text]");
    if (btn) submit(btn.dataset.text, "text", 0);
  });

  // 页面聚焦时的全局热键（浏览器无法注册系统级热键）
  // F2 = 按住说话；F3 = 按一下开始桌面录音，再按一下停止并发送。
  window.addEventListener("keydown", (e) => {
    if (!canInteract()) return; // 登录遮罩期间不响应 F2/F3 等页面热键
    if (e.key === "Escape") { continuous.stop(); autoTurn.cancel(); stopAudio(); if (recorder.stream) stopRecording(false); return; }
    if (e.key === "F3") {
      e.preventDefault();
      if (e.repeat) return;
      toggleDesktopRecording();
      return;
    }
    if (e.key !== "F2") return;
    e.preventDefault();
    if (e.repeat) return;
    if (recorder.stream) {
      if (recorder.kind === "mic") recorder.keyHeld = true;
      return;
    }
    recorder.keyHeld = true;
    startRecording("mic");
  });
  window.addEventListener("keyup", (e) => {
    if (e.key !== "F2") return;
    if (recorder.stream && recorder.keyHeld) {
      recorder.keyHeld = false;
      stopRecording(true);
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) continuous.stop("页面已隐藏，连续对话已停止");
    if (document.hidden) autoTurn.cancel("页面已隐藏，本轮已取消");
    if (document.hidden && recorder.stream) stopRecording(false);
    syncDialogueUI();
  });
  window.addEventListener("beforeunload", () => { try { continuous.stop(); autoTurn.cancel(); stopAudio(); } catch { /* ignore */ } });
}

function autoGrow() {
  const el = $("textInput");
  el.style.height = "auto";
  el.style.height = `${Math.min(180, Math.max(34, el.scrollHeight))}px`;
}

async function init() {
  syncSettingsUI();
  applyMode(state.mode);
  bind();
  autoGrow();
  // 先确认演示模式（401 → 登录遮罩并等待口令；关闭/网络失败 → 与旧版一致）。
  setComposerEnabled(false);
  // 常驻状态行先探一次：演示模式下 401 只显示「登录后显示」，登录成功后补拉。
  void probeHealthStrip();
  await probeDeployStatus();
  await refreshLists();
  const last = localStorage.getItem(LS.last);
  if (last && state.chats.some((c) => c.id === last)) {
    try { await loadChat(last, false); }
    catch { newChat(); }
  } else {
    newChat();
  }
  setComposerEnabled(!state.readOnly);
  state.ready = true;
  syncDialogueUI();
  $("textInput").focus();
}

function syncDialogueUI() {
  const active = continuous.active;
  const paused = continuous.phase === "paused";
  const available = state.ready && !state.busy && !state.readOnly && !autoTurn.active && !recorder.stream && $("voicePanel").hidden && !document.hidden;
  setComposerEnabled(!state.readOnly && !active && !autoTurn.active);
  $("autoTurnStart").disabled = !state.ready || active || autoTurn.active || state.busy || state.readOnly;
  $("autoTurnPolicy").disabled = continuous.engaged || autoTurn.active;
  $("continuousStart").hidden = active || paused;
  $("continuousStart").disabled = !available;
  $("headphoneStart").hidden = active || paused;
  $("headphoneStart").disabled = !available;
  $("continuousResume").hidden = !paused;
  $("continuousResume").disabled = !available;
  $("continuousStop").hidden = !continuous.engaged;
  $("continuousStatus").hidden = !continuous.engaged;
  $("continuousStatus").textContent = `${continuous.mode === "headphone" ? "耳机插话" : "连续对话"} · 第 ${continuous.rounds} 轮 · ${continuous.message || ""}`;
}

const roundPlayback = new RoundPlayback({ onActivity: (active) => { $("stopTTS").hidden = !active; } });
const continuous = new ContinuousDialogue({
  canStart: () => state.ready && !state.busy && !state.readOnly && !autoTurn.active && !recorder.stream && $("voicePanel").hidden && !document.hidden,
  conversationId: () => state.currentId,
  listen: (policy, options) => autoTurn.start(policy, options),
  cancelListening: () => autoTurn.cancel(),
  stopPlayback: stopAudio,
  interruptPlayback: (responseId) => roundPlayback.interrupt(responseId),
  playbackEnabled: () => state.ttsOn,
  markInterruption: async (details) => {
    const result = await api("/api/playback/interrupted", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(details), signal: AbortSignal.timeout(10000),
    });
    const row = [...LOG.children].find(node => node.dataset.responseId === result.response_id);
    if (row) addInterruptedBadge(row);
    return result;
  },
  submit: (text, turnId, context) => submit(text, "mic", 0, turnId, context),
  onState: syncDialogueUI,
});
const autoTurn = new AutoTurnCapture({
  canStart: () => state.ready && !state.busy && !state.readOnly && !recorder.stream && $("voicePanel").hidden && (!continuous.active || continuous.phase === "listening" || (continuous.mode === "headphone" && continuous.phase === "preparing")),
  onActivity: syncDialogueUI,
  onCancel: (message) => { if (continuous.active) continuous.pause(message); },
  onReady: (turnId) => continuous.inputReady(turnId),
  onSpeech: (event) => continuous.speechStarted(event),
  stopAudio,
  submit: (text, turnId) => continuous.active ? continuous.acceptTurn(text, turnId) : submit(text, "mic", 0, turnId),
});

syncDialogueUI();
init().catch((err) => {
  console.error(err);
  toast(`初始化失败：${err.message || err}`, true);
});
