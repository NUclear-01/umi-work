/* ============ CAD Agent Web GUI — 前端逻辑 (完整版) ============ */
"use strict";

const $ = (id) => document.getElementById(id);
// Markdown 渲染入口：markdown.js 在 app.js 之前加载，把富文本渲染器挂到 window.renderMarkdown。
// 这里绝不能再用同名 `function renderMarkdown`——顶层函数声明会自动覆盖 window.renderMarkdown，
// 于是 `typeof window.renderMarkdown === "function"` 永远指向自己 → 无限递归栈溢出，正文再也渲染不出来。
// 只有当 markdown.js 没加载上时才退回"转义 + 保留换行"；绝不把未转义的原始文本直接灌进 innerHTML。
if (typeof window.renderMarkdown !== "function") {
  window.renderMarkdown = function (text) {
    return escapeHtml(String(text)).replace(/\n/g, "<br>");
  };
}
let sessionId = null;
let busy = false;
let chatAutoFollow = true;   // 用户是否贴着底部看（决定新消息要不要自动跟随）

// ---- 任务模式状态 ----
let taskMode = false;
let taskRunning = false;
let taskWaiting = false;
// 最近一次渲染的待答检查点编号：实时事件与"对账"两条路径靠它避免把同一张卡画两遍
let lastCpId = null;
// 任务侧记下的上一句人类原话（server 的 task_state.signals）。分诊判成"还没说清"时，
// 它会被回填进输入框供人改写；原样重发会被拦下，免得白跑一次模型。
let lastTaskSignal = "";
let currentTaskName = "";
let taskStreamAbort = null;
let attachedTaskSid = null;
let prevChatSid = null;
let sessionCache = [];
let lastCheckpointBox = null;
// 步骤条状态：由任务的 plan()/step() 事件驱动；outcome 在终态事件里落地。
let taskPlan = { steps: [], meta: [], index: -1, aborting: false, outcome: "", effectiveAt: "" };
// 右栏清单的条目：{kind:"artifact"|"input", step: 预设流程第几步, ...}，按到达顺序存。
// 存数据而不是直接堆 DOM，是为了"重新分节/折叠"随时可重放，也让历史视图走同一条渲染路径。
// 步骤归属一律来自后端（task_artifact / checkpoint 事件带的 step），前端不自己猜。
let railItems = [];
let railToggled = {};

// 命令行面板：硬编码程序（生成链、工具链脚本）的原始输出。
// 单独一条通道而不是塞进过程流 —— 它可能几千行，过程流会被冲掉。
let consoleState = consoleNewState();
let consoleOpen = false;

let suspendPollTimer = null;
const UNFINISHED_STATUS = { running: true, waiting: true };

let pendingAttachments = [];

// ---- 过程区状态（思考 + 工具调用）：轨迹式呈现 ----
// 每一轮对话的过程区是一个容器；工具行按到达顺序追加，
// 思考块由 reasoning 事件（或正文里的 <think> 标签）驱动，工具行由
// tool_call_start / tool_result 驱动。
// 轨迹准则：同一轮的所有 reasoning 块合并成
// 一份披露（各段以空行相接），而不是每段起一行。所以一轮只有一行「思考」：
// 工具调用把思考流截断定型后，下一段思考**续写回同一行**（重新打开为 running），
// 不再起新行。只有正文开始/本轮结束才最终定型。
const processState = {
  container: null,
  thinkingEl: null,           // 当前正在接收思考流的行；被工具截断时暂时置空
  lastThinkingRow: null,     // 本轮的思考行（定型后保留，供后续思考段续写）
  thinkingLive: false,
};

let thinkBuffer = '';    // 正文流缓冲：用来切 <think> 标签
let inThink = false;
let bubbleText = '';     // 答案的 Markdown 源码（累积，流式重渲染）
let currentBubble = null;
let currentIndicator = null;
let hasReceivedToken = false;
// 工具调用：id 自增，同一名的并行调用不互相串
const toolRows = {};     // id -> {row, summaryEl, ioCard, inputEl, outputWrap, name, args}
let toolSeq = 0;

// ==================== DOM & 格式化工具 ====================
function el(tag, cls) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  return e;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function fmtNum(n) { 
  return Number(n || 0).toLocaleString("zh-CN"); 
}

function formatTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// 聊天区是否已经贴在底部（留一点阈值，容忍亚像素误差）
function chatPinnedToBottom() {
  const box = $("chatScroll");
  if (!box) return true;
  return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}

// 把按钮钉在"对话区底边"上方：底部的附件预览/选区条/输入栏多高，它就让多高
function positionScrollBtn() {
  const btn = $("scrollBottomBtn");
  const main = document.querySelector(".main");
  const scroll = $("chatScroll");
  if (!btn || !main || !scroll) return;
  const gap = main.getBoundingClientRect().bottom - scroll.getBoundingClientRect().bottom;
  btn.style.bottom = Math.round(gap + 14) + "px";
}

// "回到最新"按钮：贴着底部时自己藏起来
function updateScrollBottomBtn() {
  const btn = $("scrollBottomBtn");
  if (!btn) return;
  positionScrollBtn();
  btn.classList.toggle("hidden", chatPinnedToBottom());
}

// force=true 用于"用户自己刚发/刚收到"这类必须跟随的场景；
// 否则只在用户本来就贴着底部时才跟随——不把正在翻历史的人拽回底部。
function scrollBottom(force) {
  const box = $("chatScroll");
  if (!box) return;
  if (force) chatAutoFollow = true;
  if (chatAutoFollow) box.scrollTop = box.scrollHeight;
  updateScrollBottomBtn();
}

// ---- 帧合并 ----
// 流式事件一帧之内能到好几次。每来一个 chunk 就全量重渲染 Markdown、再读一次
// getBoundingClientRect 写一次 scrollTop，长回复就是 O(n²) 加持续的同步布局
// （layout thrashing）。rAF 合并后：一帧最多渲染一次、定位一次。
let _scrollQueued = false;
function queueScroll(force) {
  if (force) { scrollBottom(true); return; }   // 用户主动动作（发送/贴附件）立即跟随
  if (_scrollQueued) return;
  _scrollQueued = true;
  requestAnimationFrame(() => {
    _scrollQueued = false;
    scrollBottom(false);
  });
}

let _bubbleRenderQueued = false;
function queueBubbleRender() {
  if (_bubbleRenderQueued) return;
  _bubbleRenderQueued = true;
  requestAnimationFrame(() => {
    _bubbleRenderQueued = false;
    renderBubbleMarkdown();
  });
}

// ---- Toast 通知（替换 alert()）----
// alert 是阻塞对话框：页面冻结到点"好"，长文案塞进去更难受，而且流式过程中
// 弹它会掐断视觉连续性。Toast 不打断、多条可叠加、自动消失，点一下立即收起。
function toast(msg, opts = {}) {
  let wrap = $("toastWrap");
  if (!wrap) {
    wrap = el("div", "toast-wrap");
    wrap.id = "toastWrap";
    wrap.setAttribute("aria-live", "polite");
    document.body.appendChild(wrap);
  }
  const t = el("div", "toast toast-" + (opts.kind || "info"));
  t.textContent = msg;
  let gone = false;
  const dismiss = () => {
    if (gone) return;
    gone = true;
    t.classList.add("out");
    t.addEventListener("transitionend", () => t.remove(), { once: true });
    setTimeout(() => t.remove(), 400);   // transitionend 不触发时的兜底
  };
  t.addEventListener("click", dismiss);
  wrap.appendChild(t);
  while (wrap.children.length > 5) wrap.firstElementChild.remove();   // 旧通知不无限堆积
  const ms = opts.duration != null ? opts.duration
    : (opts.kind === "error" ? 6000 : 4200);
  if (ms > 0) setTimeout(dismiss, ms);
  return dismiss;
}

// 输入框随内容长高（上限 200px），长文本不挤掉上面的对话
function autoGrowInput() {
  const input = $("msgInput");
  if (!input) return;
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 200) + "px";
  // 没内容时发送按钮不能和能发时一样亮（按下去没反应才看出来）：亮度跟着内容走，
  // 一眼就知道现在按下去会不会真发出去。
  const send = $("sendBtn");
  if (send) send.classList.toggle("idle", !String(input.value || "").trim());
}

function removeWelcome() {
  const w = $("welcomeBlock");
  if (w) w.remove();
}

// 弹层的开合收成一对：关掉必须把焦点还给打开它的元素——不然
// 键盘用户从设置里按 Esc 出来，焦点就掉回页面顶部，得重新 Tab 一遍。
const _modalReturnFocus = {};
function openModal(id, focusSel) {
  const m = $(id);
  if (!m || !m.classList.contains("hidden")) return m;
  _modalReturnFocus[id] = document.activeElement || null;
  m.classList.remove("hidden");
  const target = (focusSel && m.querySelector(focusSel)) || m.querySelector(".modal-close");
  if (target && target.focus) target.focus();
  return m;
}
function closeModal(id) {
  const m = $(id);
  if (!m || m.classList.contains("hidden")) return m;
  m.classList.add("hidden");
  const back = _modalReturnFocus[id];
  if (back && back.focus) back.focus();
  _modalReturnFocus[id] = null;
  return m;
}

// ==================== 🛠️ 核心：Token 统计（会话累计 + 本轮实时值） ====================
/**
 * 统计栏显示的是"本会话累计"token，数据来源有三种，必须互相校正而不能互相覆盖：
 *   1. llm_speed     —— 本轮逐次 LLM 调用的实时累计（后端没回传 usage 时是估算值）
 *   2. final_answer  —— 本轮整轮累计
 *   3. /api/stats    —— 服务端落盘后的会话总量（权威值）
 * 规则：0 一律表示"这条消息没带数据"，绝不清掉已显示的值；
 *       权威值到达前，用 tokenTotals + liveTurn 显示，避免中途数字掉回 0。
 */
const tokenTotals = { prompt: 0, completion: 0, estimated: false };
const liveTurn = { prompt: 0, completion: 0, estimated: false };

function paintTokenStats() {
  const p = tokenTotals.prompt + liveTurn.prompt;
  const c = tokenTotals.completion + liveTurn.completion;
  const est = tokenTotals.estimated || liveTurn.estimated;
  const prefix = est ? "≈ " : "";

  const pEl = $("statPrompt");
  const cEl = $("statCompletion");
  if (pEl) pEl.textContent = p > 0 ? prefix + fmtNum(p) : "0";
  if (cEl) cEl.textContent = c > 0 ? prefix + fmtNum(c) : "0";
}

/** 上下文窗口 = 最近一次 LLM 调用送进模型的 prompt 大小（整段上下文，不是累计）。
 *  累计总消耗是计费口径（每轮 prompt 都重复带历史，会重复统计），不能当上下文窗口看。 */
function paintContextWindow(promptTokens) {
  const el = $("statCtx");
  if (!el) return;
  const v = Number(promptTokens) || 0;
  el.textContent = v > 0 ? fmtNum(v) : "0";
  el.classList.toggle("live", v > 0);
}

/** 服务端权威总量（/api/stats、会话加载）。会清掉本轮实时累计，避免重复相加。 */
function setSessionTokens(prompt, completion, estimated) {
  const prm = Number(prompt) || 0;
  const out = Number(completion) || 0;
  // 生成过程中，服务端总量可能还是本轮落盘前的旧值；比页面已显示的还小 = 过期读取，保持不动
  if (busy && (prm < tokenTotals.prompt + liveTurn.prompt ||
               out < tokenTotals.completion + liveTurn.completion)) {
    return;
  }
  tokenTotals.prompt = prm;
  tokenTotals.completion = out;
  tokenTotals.estimated = !!estimated;
  liveTurn.prompt = 0;
  liveTurn.completion = 0;
  liveTurn.estimated = false;
  paintTokenStats();
}

/** 本轮累计值（流式过程中）。0 不覆盖已有值。 */
function updateLiveTurn(prompt, completion, estimated) {
  const prm = Number(prompt) || 0;
  const out = Number(completion) || 0;
  if (prm <= 0 && out <= 0) return;
  if (prm > 0) liveTurn.prompt = prm;
  if (out > 0) liveTurn.completion = out;
  liveTurn.estimated = !!estimated;
  paintTokenStats();
}

function resetTokenStats() {
  tokenTotals.prompt = 0;
  tokenTotals.completion = 0;
  tokenTotals.estimated = false;
  liveTurn.prompt = 0;
  liveTurn.completion = 0;
  liveTurn.estimated = false;
  paintTokenStats();
  paintContextWindow(0);
}

/** 一条消息下面的 "⏱ 3.2s · prompt … / completion … · 缓存命中 …%" */
function usageMetaText(usage, elapsedSec) {
  const u = usage || {};
  let p = Number(u.prompt) || 0;
  let c = Number(u.completion) || 0;
  let t = Number(u.total) || 0;
  if (c === 0 && t > 0 && p > 0) c = t - p;
  if (t === 0 && (p > 0 || c > 0)) t = p + c;
  if (t <= 0) return "";
  // 缓存命中 = 最后一次 LLM 调用的 cached / prompt。后端没回缓存数据就不显示，
  // 避免把"没有缓存数据"误显示成"缓存命中 0%"。
  const cached = Number(u.cached_tokens) || 0;
  const cachePrompt = Number(u.cache_prompt_tokens) || 0;
  const cachePart = cachePrompt > 0
    ? ` · 缓存命中 ${Math.round((cached / cachePrompt) * 100)}%`
    : "";
  return `${elapsedSec}s`
    + ` · ${u.estimated ? "≈ " : ""}prompt ${fmtNum(p)} / completion ${fmtNum(c)}`
    + cachePart;
}

// ==================== 速度显示 ====================
function setSpeedDisplay(tps, meta) {
  const el = $("statSpeed");
  if (!el) return;

  let finalSpeed = Number(tps) || 0;
  let isEstimated = false;

  if (meta && meta.gen_sec > 0 && meta.output_tokens > 0) {
    finalSpeed = meta.output_tokens / meta.gen_sec;
    isEstimated = !!meta.estimated;
  } else if (meta && meta.gen_sec > 0 && meta.prompt_tokens > 0 && finalSpeed > 0) {
    isEstimated = true;
  }

  // 估算出来的速度前面带一个 ≈，跟 token 统计里的「≈ prompt」是同一套写法：
  // 真值和估算值不能长得一模一样，否则没人知道该信哪一个。
  el.textContent = finalSpeed > 0
    ? (isEstimated ? "≈ " : "") + finalSpeed.toFixed(1)
    : "—";
  // 有真数才点亮强调色；空栏（"—"）不该长得像正在计数的样子
  el.classList.toggle("live", finalSpeed > 0);

  if (meta && finalSpeed > 0) {
    const parts = [];
    if (meta.prompt_estimated === false && meta.prompt_tokens > 0) {
      parts.push(`prompt ${fmtNum(meta.prompt_tokens)}`);
    } else if (meta.prompt_tokens > 0) {
      parts.push(`≈ prompt ${fmtNum(meta.prompt_tokens)}`);
    }
    el.title = (isEstimated
      ? `本次调用为字符估算：${parts.join(" · ") || "见统计栏"}`
      : `本次生成 ${meta.output_tokens} completion tokens / ${meta.gen_sec.toFixed(2)}s`)
      + (meta.turn_prompt_tokens ? ` · 本轮累计 prompt ${fmtNum(meta.turn_prompt_tokens)}` : "");
  } else {
    el.title = "";
  }
}

// ==================== 欢迎页 & 思考过程 ====================
function welcomeHTML() {
  const chip = (p, iconId = "i-pen") =>
    `<button class="welcome-chip" type="button" data-prompt="${escapeHtml(p)}">${iconHtml(iconId)} ${escapeHtml(p)}</button>`;
  return `
    <div class="welcome" id="welcomeBlock">
      <div class="welcome-badge" aria-hidden="true"><img src="/umi-logo-orbit-refined.png" width="44" height="44" alt="" /></div>
      <h2>UMI Work</h2>
      <p>通用工作助手：CAD 绘图与图纸分析、文件生成、跨会话长期记忆。</p>
      <div class="welcome-hints" role="group" aria-label="示例指令">
        ${chip("记住：我的猫叫年糕", "i-bulb")}
        ${chip("画一个纸风车，保存到output.dxf", "i-pen")}
        ${chip("写一个会跳的球的动画 HTML 页面", "i-globe")}
      </div>
    </div>`;
}

function ensureProcessContainer() {
  if (processState.container) return processState.container;
  const div = document.createElement("div");
  div.className = "process-timeline";
  $("chatInner").appendChild(div);
  processState.container = div;
  scrollBottom();
  return div;
}

function resetProcess() {
  if (processState.container) processState.container.remove();
  if (processState.summaryEl) processState.summaryEl.remove();
  processState.container = null;
  processState.summaryEl = null;
  processState.thinkingEl = null;
  processState.lastThinkingRow = null;   // 新一轮 = 新的思考披露
  processState.thinkingLive = false;
  thinkBuffer = '';
  inThink = false;
  bubbleText = '';
  currentBubble = null;
  currentIndicator = null;
  hasReceivedToken = false;
  for (const key in toolRows) delete toolRows[key];
  toolSeq = 0;
}

// ==== [THINK-BEGIN] 思考行（设计上零依赖可切片；⚠️ 但 tests/test_frontend_think.js
// 从来没写过——本机 node 可用，补切片测试见 docs/14）====
// ---- 思考行（实时 ReasoningRow）----
// 结构：[思考图标 14px] [标题「思考」] [2px 圆点] [摘要] [箭头]，行可点击展开。
// 行固定 100% 宽、左对齐：控件（图标/标题/圆点/箭头）位置恒定，不随文本撑宽/居中/跳动。
// 行默认收起；running 时摘要显示「正在输出的那一行」，从左往右随输出慢慢填满，
// 超宽时左对齐裁剪为省略号（不再用 follow-end 右缘钉住 + 向左溢出，那会把行撑宽跳动）。
// 行上有一道 300px 扫光（reasoning-row-sweep，2.6s）。定型后摘要固定为「首行」。
// 展开体是 pre-wrap 纯文本（次级灰、13/20、左缩进 22px），不是 Markdown。
// ---- 过程行徽章：思考用本 agent 的 logo，工具调用用扳手，阅读 skill 用书 ----
// 本 agent 的 logo 是 static/icons 里的图：灰度 SVG 里箭头拖着彗尾一直绕（进行中），
// 灰度静态 SVG 是同一图形停住的一帧（定型后）。要换图标只改那几个文件，不用动这里。
const LOGO_LIVE_HTML = '<img src="/umi-logo-orbit-gray.svg" width="14" height="14" alt="" />';
const LOGO_STILL_HTML = '<img src="/umi-logo-still-gray.svg" width="14" height="14" alt="" />';
// 思考徽章：静止的 logo；一直绕的那个是「正在思考」
const THINK_ICON_SVG = LOGO_STILL_HTML;
// 徽章里的「进行中」标记：这一行还 running 时显示会绕的那帧，定型后由 CSS 换回静止帧
//（切换只看行上的 .running，行的生命周期逻辑不用改；同一轮续写回思考行时会自动恢复）。
const BADGE_LIVE_HTML = '<span class="badge-live">' + LOGO_LIVE_HTML + '</span>';
const badgeHtml = (kind, stillIcon) =>
  '<span class="process-badge ' + kind + '" aria-hidden="true">' + BADGE_LIVE_HTML +
  '<span class="badge-still">' + stillIcon + '</span></span>';
const THINK_BADGE_HTML = badgeHtml("think", THINK_ICON_SVG);
// 工具调用徽章：扳手（描边 12px）
const TOOL_ICON_SVG =
  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>';
// 阅读 skill 徽章：翻开的书（描边 12px）
const SKILL_ICON_SVG =
  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>' +
  '<path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>';
// 按工具名选徽章：load_skill 是「阅读 skill」，其余是普通工具调用
function toolBadgeHtml(name) {
  const n = String(name || "").toLowerCase();
  if (n === "load_skill" || n === "阅读skill") return badgeHtml("skill", SKILL_ICON_SVG);
  return badgeHtml("tool", TOOL_ICON_SVG);
}

// 思考行的首行/最新行取法
function thinkFirstLine(text) {
  const nl = text.indexOf("\n");
  return nl === -1 ? text : text.slice(0, nl);
}
function thinkLatestLine(text) {
  const visible = text.replace(/\s+$/, "");
  const nl = visible.lastIndexOf("\n");
  return nl === -1 ? visible : visible.slice(nl + 1);
}

// 展开体文本：始终显示**完整**思考文本。
// 早期版本刻意"去掉摘要已显示的那一行"避免重复：running 去掉末行、定型去掉首行。
// 副作用是流式中展开看不到正在输出的那行（呈现断档），思考只有一行时定型后展开体为空
// （用户报"完成对话后展开窗口是空的"）。现在展开体 = 全文，摘要行只是预览，
// 重复一行首行完全可接受，换"展开必见全文、永不空窗"。

function newThinkingRow() {
  if (processState.thinkingEl) finishThinking();
  const row = document.createElement("div");
  // 默认收起：控件固定，摘要文本随输出填充；点一下才展开看全文
  row.className = "think-row running";
  row.setAttribute("data-state", "running");
  row._thinkingText = "";   // 思考文本挂在行上：定型后还能被后续思考段续写
  row.innerHTML =
    '<div class="think-row-head" role="button" tabindex="0" aria-expanded="false">' +
      THINK_BADGE_HTML +
      '<span class="think-title">思考</span>' +
      '<span class="think-sep" aria-hidden="true"></span>' +
      '<span class="think-summary"><span class="think-summary-text"></span></span>' +
      '<span class="think-chev" aria-hidden="true">' +
        '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">' +
        '<path d="M3.5 5.25 7 8.75l3.5-3.5" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/></svg>' +
      '</span>' +
    '</div>' +
    '<div class="think-body"></div>';
  ensureProcessContainer().appendChild(row);
  processState.thinkingEl = row;
  processState.lastThinkingRow = row;
  processState.thinkingLive = true;
  const head = row.querySelector(".think-row-head");
  const toggle = () => {
    const open = row.classList.toggle("open");
    head.setAttribute("aria-expanded", open ? "true" : "false");
  };
  head.addEventListener("click", toggle);
  head.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
  });
  return row;
}

function appendToThink(text) {
  if (!text) return;
  let row = processState.thinkingEl;
  if (!row) {
    // 轨迹准则：同一轮的后续思考段续写回已有的思考行（重新打开为 running），
    // 不为每段思考另起新行——工具调用截断只是暂停，不是结束。
    if (processState.lastThinkingRow) {
      row = processState.lastThinkingRow;
      row.classList.add("running");
      row.setAttribute("data-state", "running");
    } else {
      row = newThinkingRow();
    }
    processState.thinkingEl = row;
    processState.thinkingLive = true;
  }
  row._thinkingText += text;
  const t = row._thinkingText;
  const summaryText = row.querySelector(".think-summary-text");
  const body = row.querySelector(".think-body");
  // 实时：running 时摘要显示「正在输出的那一行」，从左往右随输出慢慢填满（超宽左对齐裁剪）
  summaryText.textContent = thinkLatestLine(t) || "…";
  // 展开体显示完整思考文本（含正在输出的这行），流式展开不断档
  if (body) body.textContent = t;
  queueScroll();
}

// 思考流定型：摘要固定为「首行」，去掉扫光，收回成一行摘要。
// 行本体保留（lastThinkingRow）：本轮再来的思考段会续写回它，不起新行。
function finishThinking() {
  const row = processState.thinkingEl;
  if (!row) return;
  if (!processState.thinkingLive) { processState.thinkingEl = null; return; }
  processState.thinkingLive = false;
  processState.thinkingEl = null;
  const t = row._thinkingText;
  if (!t.trim()) { row.remove(); processState.lastThinkingRow = null; return; }
  row.classList.remove("running");
  row.setAttribute("data-state", "ok");
  const summaryText = row.querySelector(".think-summary-text");
  if (summaryText) summaryText.textContent = thinkFirstLine(t) || "";
  // 展开体保留完整思考文本（摘要行只是首行预览），单行思考展开后也不再空窗
  const body = row.querySelector(".think-body");
  if (body) body.textContent = t;
  row.classList.remove("open");
  const head = row.querySelector(".think-row-head");
  if (head) head.setAttribute("aria-expanded", "false");
}
// ==== [THINK-END] ====

// ---- 工具调用行（tool-row）：状态点 + 名称 + 摘要 + 展开 IO 卡 ----
function summarizeToolArgs(args) {
  if (!args || typeof args !== "object") return "";
  const entries = Object.entries(args);
  if (!entries.length) return "";
  // 取第一个参数值做摘要（多数工具第一个参数就是目标：文件名/文档/内容）
  const [, v] = entries[0];
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > 90 ? s.slice(0, 90) + "…" : s;
}

// ---- 同批工具调用折叠：只保留最后一个显示，其余隐藏，点"展开"看全部 ----
// 分组标准：中间没有别的输出（思考/正文/读技能等）截断的连续工具调用 = 同一批。
// 用 _lastOutputType 追踪最后一次输出类型，工具调用只在"上次也是工具"时才折叠。
let _lastOutputType = "";          // "tool" | "thinking" | "reasoning" | "answer" | ""
let _consecutiveToolRows = [];     // 当前批的隐藏行（不含最后一个）
let _consecutiveExpandBtn = null;

function _markOutput(type) {
  _lastOutputType = type;
  // 非工具输出到来时，上一批定稿（展开按钮保留，行保持隐藏）
  if (type !== "tool") {
    _consecutiveToolRows = [];
    _consecutiveExpandBtn = null;
  }
}

function addToolRow(name, args) {
  const id = "tool-" + (++toolSeq);
  const row = document.createElement("div");
  // 初始收起：出现时就是收起态（IO 卡隐藏），点一下才展开看输入/输出
  row.className = "tool-row running collapsed";
  row.innerHTML = `
    <button class="tool-row-line" type="button" aria-expanded="false">
      ${toolBadgeHtml(name)}
      <span class="tool-row-title"></span>
      <span class="tool-row-sep"></span>
      <span class="tool-row-summary"></span>
      <span class="tool-row-chev">▾</span>
    </button>
    <div class="tool-row-body">
      <div class="tool-io-card">
        <div class="tool-io-section">
          <span class="tool-io-label">输入</span>
          <span class="tool-io-text"></span>
        </div>
      </div>
    </div>
  `;
  row.querySelector(".tool-row-title").textContent = name || "tool";
  row.querySelector(".tool-row-summary").textContent = summarizeToolArgs(args) || "执行中…";
  row.querySelector(".tool-io-text").textContent = args && Object.keys(args).length
    ? JSON.stringify(args, null, 2)
    : "（无参数）";

  // 同批检测：上一次输出也是工具调用（没被思考/正文等截断）→ 同一批。
  // 但 load_skill 改变上下文，视为批次截断（读技能前后的工具调用不算同批）。
  const isSkillLoad = (name || "") === "load_skill";
  const isSameBatch = !isSkillLoad && _lastOutputType === "tool";

  const container = ensureProcessContainer();
  if (isSameBatch) {
    // 把"上一个"工具行隐藏（它不再是最后一个了）
    const lastEntry = Object.values(toolRows).pop();
    if (lastEntry) {
      lastEntry.row.classList.add("tool-row-hidden");
      _consecutiveToolRows.push(lastEntry);
      // 更新/创建展开按钮（插在最后一个隐藏行之前）
      if (!_consecutiveExpandBtn) {
        _consecutiveExpandBtn = document.createElement("button");
        _consecutiveExpandBtn.className = "tool-consecutive-expand";
        _consecutiveExpandBtn.type = "button";
        _consecutiveExpandBtn.textContent = `▸ 展开 ${_consecutiveToolRows.length} 个同批调用`;
        _consecutiveExpandBtn.addEventListener("click", () => {
          const expanded = _consecutiveExpandBtn.classList.toggle("expanded");
          _consecutiveToolRows.forEach(e => e.row.classList.toggle("tool-row-hidden", !expanded));
          _consecutiveExpandBtn.textContent = expanded
            ? `▾ 收起 ${_consecutiveToolRows.length} 个同批调用`
            : `▸ 展开 ${_consecutiveToolRows.length} 个同批调用`;
        });
        lastEntry.row.parentNode.insertBefore(_consecutiveExpandBtn, lastEntry.row);
      } else {
        _consecutiveExpandBtn.textContent = `▸ 展开 ${_consecutiveToolRows.length} 个同批调用`;
      }
    }
  }
  _lastOutputType = "tool";

  container.appendChild(row);
  const line = row.querySelector(".tool-row-line");
  line.addEventListener("click", () => {
    const collapsed = row.classList.toggle("collapsed");
    line.setAttribute("aria-expanded", collapsed ? "false" : "true");
  });
  toolRows[id] = {
    id, row, name: name || "tool",
    ioCard: row.querySelector(".tool-io-card"),
  };
  scrollBottom();
  return toolRows[id];
}

function finishToolRow(entry, output, isError) {
  if (!entry) return;
  entry.row.classList.remove("running");
  entry.row.classList.add(isError ? "error" : "done");
  const summary = entry.row.querySelector(".tool-row-summary");
  if (summary && output) {
    const s = String(output).replace(/\s+/g, " ");
    summary.textContent = s.length > 90 ? s.slice(0, 90) + "…" : s;
  }
  if (output) {
    // 输出段：输入段之后加一条分隔线 + 输出段
    const card = entry.ioCard;
    const divider = document.createElement("div");
    divider.className = "tool-io-divider";
    const section = document.createElement("div");
    section.className = "tool-io-section";
    section.innerHTML = '<span class="tool-io-label">输出</span><span class="tool-io-text"></span>';
    section.querySelector(".tool-io-text").textContent = String(output).length > 4000
      ? String(output).slice(0, 4000) + "\n…（已截断）" : String(output);
    card.appendChild(divider);
    card.appendChild(section);
  }
  // 完成态默认收起，点一下可展开看输入/输出
  entry.row.classList.add("collapsed");
  entry.row.querySelector(".tool-row-line").setAttribute("aria-expanded", "false");
  scrollBottom();
}

// tool_result 事件不带名字：按调用顺序取最早的 running 行
function takeRunningToolRow() {
  for (const id in toolRows) {
    if (toolRows[id].row.classList.contains("running")) return toolRows[id];
  }
  return null;
}

// ---- 文件卡片（present 工具声明的交付物）----
// 每个文件一张卡：图标 + 文件名 + 大小 + 说明 + 「打开」（/preview 内联渲染）+「下载」（/download 强制保存）。
// 打开 HTML 时浏览器直接渲染动画页，这正是"写一个动态 HTML"要的交付方式。
function fileCardIcon(path) {
  const ext = (String(path).split(".").pop() || "").toLowerCase();
  if (ext === "html" || ext === "htm") return "i-globe";
  if (ext === "js") return "i-code";
  if (ext === "css") return "i-palette";
  if (ext === "json") return "i-receipt";
  if (["png","jpg","jpeg","gif","svg","webp"].includes(ext)) return "i-image";
  if (ext === "dxf") return "i-scale";
  if (["txt","md"].includes(ext)) return "i-doc";
  return "i-box";
}

function humanFileSize(n) {
  if (n == null) return "";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

// 把 present 的 JSON 结果渲染成文件卡片，追加到当前这条 AI 消息的 wrapper 底部
function renderPresentedFiles(content) {
  if (!content) return;
  let payload = null;
  try { payload = JSON.parse(content); } catch (_) { return; }
  const files = (payload && payload.files) || [];
  if (!files.length) return;

  const wrapper = (currentBubble && currentBubble.parentElement) || null;
  if (!wrapper) return;

  const box = document.createElement("div");
  box.className = "file-cards";
  for (const f of files) {
    const name = f.path || "";
    if (!name) continue;
    const card = document.createElement("div");
    card.className = "file-card";
    card.innerHTML = `
      <span class="file-card-icon"></span>
      <span class="file-card-main">
        <span class="file-card-name"></span>
        <span class="file-card-meta"></span>
      </span>
      <span class="file-card-actions">
        <a class="file-card-btn open" target="_blank" rel="noopener">打开</a>
        <a class="file-card-btn dl" download>下载</a>
      </span>
    `;
    card.querySelector(".file-card-icon").innerHTML = iconHtml(fileCardIcon(name), 16);
    card.querySelector(".file-card-name").textContent = name;
    const meta = [];
    if (f.size != null) meta.push(humanFileSize(f.size));
    if (f.description) meta.push(f.description);
    card.querySelector(".file-card-meta").textContent = meta.join(" · ");
    const enc = encodeURIComponent(name);
    const openA = card.querySelector(".file-card-btn.open");
    openA.href = `/preview/${encodeURIComponent(sessionId || "")}/${enc}`;
    const dlA = card.querySelector(".file-card-btn.dl");
    dlA.href = `/download/${encodeURIComponent(sessionId || "")}/${enc}`;
    box.appendChild(card);
  }
  wrapper.appendChild(box);
  scrollBottom();
}

// ---- 答案气泡：Markdown 渲染（流式重渲染） ----
function renderBubbleMarkdown() {
  if (!currentBubble) return;
  currentBubble.innerHTML = `<div class="md-content">${renderMarkdown(bubbleText)}</div>`;
}

function appendToBubble(text) {
  if (!text || !currentBubble) return;
  if (!hasReceivedToken) {
    hasReceivedToken = true;
    if (currentIndicator) currentIndicator.style.display = 'none';
    // 答案开始了：正在接收流的思考块在这里定型收起（它不会再长新字了）
    finishThinking();
    currentBubble.classList.add("streaming");   // 流式光标
  }
  bubbleText += text;
  queueBubbleRender();
  queueScroll();
}

function processThinkingChunk(chunk) {
  thinkBuffer += chunk;
  while (true) {
    if (!inThink) {
      const idx = thinkBuffer.indexOf('<think>');
      if (idx === -1) {
        if (thinkBuffer) {
          appendToBubble(thinkBuffer);
          thinkBuffer = '';
        }
        break;
      } else {
        const before = thinkBuffer.slice(0, idx);
        if (before) appendToBubble(before);
        thinkBuffer = thinkBuffer.slice(idx + 7);
        inThink = true;
      }
    } else {
      const idx = thinkBuffer.indexOf('</think>');
      if (idx === -1) {
        if (thinkBuffer) {
          appendToThink(thinkBuffer);
          thinkBuffer = '';
        }
        break;
      } else {
        const thinkPart = thinkBuffer.slice(0, idx);
        if (thinkPart) appendToThink(thinkPart);
        thinkBuffer = thinkBuffer.slice(idx + 8);
        inThink = false;
        // <think> 段结束：这块思考定型收起，后面的正文不会再长进它
        finishThinking();
      }
    }
  }
}

function collapseProcess() {
  // 本轮结束：未定型的思考块定型，工具行保留（已各自收起）
  finishThinking();
}

// ==================== 图片 & Lightbox ====================
const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"];

function getExt(filename) {
  const dot = filename.lastIndexOf(".");
  return dot >= 0 ? filename.slice(dot).toLowerCase() : "";
}

function pickImageExt(mime) {
  const map = {
    "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg",
    "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp",
  };
  return map[mime] || "png";
}

let _lightboxReturnFocus = null;

function openLightbox(viewUrl, downloadUrl, filename) {
  if (!viewUrl) return;
  const lb = $("imageLightbox");
  const img = $("lightboxImg");
  const dl = $("lightboxDownload");
  img.src = viewUrl;
  img.alt = filename ? `图片预览：${filename}` : "图片预览";   // 读屏软件也要知道这是哪张图
  dl.href = downloadUrl || viewUrl;
  dl.removeAttribute("aria-disabled");
  if (filename) dl.download = filename;
  lb.classList.remove("hidden");
  _lightboxReturnFocus = document.activeElement || null;
  const close = $("lightboxClose");
  if (close) close.focus();
}

function closeLightbox() {
  const lb = $("imageLightbox");
  if (lb.classList.contains("hidden")) return;   // 没开着就别动焦点
  lb.classList.add("hidden");
  const img = $("lightboxImg");
  img.removeAttribute("src");     // 留着空 src 等于让浏览器再去解析一次相对地址
  img.alt = "";
  const dl = $("lightboxDownload");
  dl.setAttribute("href", "#");
  dl.setAttribute("aria-disabled", "true");
  if (_lightboxReturnFocus && _lightboxReturnFocus.focus) _lightboxReturnFocus.focus();
  _lightboxReturnFocus = null;
}

// ==================== 停止按钮 & 输入锁定 ====================
// 生成中这件事同时记在 body 上：顶部那条细扫光靠它才知道"现在正在跑"，
// 不用去猜某个按钮在不在。
function showStopButton() {
  const btn = $("stopBtn");
  if (!btn) return;
  btn.classList.remove("hidden");
  btn.disabled = false;
  btn.innerHTML = iconLabel("i-stop", "停止");
  document.body.classList.add("is-generating");
}

function hideStopButton() {
  const btn = $("stopBtn");
  if (!btn) return;
  btn.classList.add("hidden");
  btn.disabled = false;
  btn.innerHTML = iconLabel("i-stop", "停止");
  document.body.classList.remove("is-generating");
}

function lockInput(placeholder) {
  const input = $("msgInput");
  const send = $("sendBtn");
  const attach = $("attachBtn");
  const bar = $("inputBar");
  input.disabled = true;
  if (placeholder) input.placeholder = placeholder;
  send.disabled = true;
  if (attach) attach.disabled = true;
  if (bar) bar.classList.add("locked");
}

function unlockInput(placeholder) {
  const input = $("msgInput");
  const send = $("sendBtn");
  const attach = $("attachBtn");
  const bar = $("inputBar");
  input.disabled = false;
  if (placeholder) input.placeholder = placeholder;
  send.disabled = false;
  if (attach) attach.disabled = false;
  if (bar) bar.classList.remove("locked", "readonly");
  showReadonlyBar(false);
  input.focus();
}

// 任务历史是只读的：输入框直接废掉（服务端 /api/chat 也挡了，见 server.py），
// 底下换一条说明栏 + 新建任务入口。
function lockInputReadonly(text) {
  lockInput(text || "任务记录为只读，不能继续对话");
  const bar = $("inputBar");
  if (bar) bar.classList.add("readonly");
  showReadonlyBar(true, text);
}

function showReadonlyBar(on, text) {
  const bar = $("readonlyBar");
  if (!bar) return;
  if (text) {
    const t = $("readonlyText");
    if (t) t.textContent = text;
  }
  bar.classList.toggle("hidden", !on);
  const btn = $("readonlyNewTaskBtn");
  if (on && btn && !btn.dataset.wired) {
    btn.dataset.wired = "1";
    btn.addEventListener("click", openTaskPicker);
  }
}

// ==================== 任务模式 ====================
function taskStateOf(s) {
  const st = s && s.task_state;
  return st && UNFINISHED_STATUS[st.status] ? st : null;
}

function suspendedTaskSession() {
  for (const s of (sessionCache || [])) {
    if (taskStateOf(s)) return s;
  }
  return null;
}

function suspendedTaskMessage(s) {
  const st = s.task_state;
  const doing = st.status === "waiting"
    ? "正挂在检查点上等你回答"
    : "还在后台执行中";
  return `已有任务未完成：「${st.task_name}」${doing}（会话 ${s.id}）。\n\n`
    + `同时只允许挂起 1 个任务。请在左侧点开那条亮红灯的会话把它做完（或进去点「中止任务」释放额度）。\n`
    + `已完成的任务、以及其它对话，随时都可以正常查看和切换。`;
}

function ensureSuspendPolling() {
  const need = !!suspendedTaskSession();
  if (need && !suspendPollTimer) {
    suspendPollTimer = setInterval(pollSessionStates, 5000);
  } else if (!need && suspendPollTimer) {
    clearInterval(suspendPollTimer);
    suspendPollTimer = null;
  }
}

function sessionsSignature(items) {
  return (items || []).map((s) => {
    const st = s.task_state || {};
    return `${s.id}|${s.title}|${s.kind}|${st.status || ""}`;
  }).join(";");
}

async function pollSessionStates() {
  // 标签页切到后台时不轮询：挂着任务去别的窗口干活，不该每 5 秒打一次网络
  if (document.hidden) return;
  try {
    const r = await fetch("/api/sessions");
    if (!r.ok) return;
    const data = await r.json();
    const items = data.sessions || [];
    const changed = sessionsSignature(items) !== sessionsSignature(sessionCache);
    sessionCache = items;
    ensureSuspendPolling();
    if (changed) renderSessionList(items, data);
  } catch { /* 轮询失败忽略 */ }
}

async function openTaskPicker() {
  if (busy) {
    toast("正在生成回复，请先停止或等它结束。", { kind: "warn" });
    return;
  }
  await loadSessionList();
  const susp = suspendedTaskSession();
  if (susp) {
    toast(suspendedTaskMessage(susp), { kind: "warn", duration: 15000 });
    return;
  }
  openModal("taskModal");
  await loadTaskList();
}

function closeTaskPicker() {
  closeModal("taskModal");
}

async function loadTaskList() {
  const container = $("taskList");
  try {
    const r = await fetch("/api/tasks");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    const tasks = data.tasks || [];
    container.innerHTML = "";
    if (!tasks.length) {
      container.innerHTML = '<div class="task-empty muted">没有可用任务</div>';
      return;
    }
    for (const t of tasks) {
      const item = document.createElement("div");
      item.className = "task-item";
      item.innerHTML = `
        <div class="task-item-name">${escapeHtml(t.name)}</div>
        <div class="task-item-desc">${escapeHtml(t.description || "")}</div>
        ${t.skill ? `<div class="task-item-skill">skill: ${escapeHtml(t.skill)}</div>` : ""}
      `;
      // 任务卡是这一屏唯一的动作：给它角色与键位，键盘也要够得着第一个任务
      item.setAttribute("role", "button");
      item.tabIndex = 0;
      item.addEventListener("click", () => startTask(t.id, t.name));
      item.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); startTask(t.id, t.name); }
      });
      container.appendChild(item);
    }
  } catch (e) {
    container.innerHTML = `<div class="task-empty muted">加载失败：${escapeHtml(e.message)}</div>`;
  }
}

function renderTaskHeader(taskName, statusText, opts) {
  opts = opts || {};
  const header = document.createElement("div");
  header.className = "task-header" + (opts.actions === false ? " readonly" : "");
  header.id = "taskHeader";
  // 「🖥 命令行」在动作区**之外**：任务跑完之后 setTaskHeaderActions(false) 会把
  // 中止按钮那一片藏掉，但输出还需要回看 —— 那个入口不能跟着一起消失。
  let actions = `
    <button class="task-header-btn console-open-btn hidden" id="taskConsoleBtn" type="button"
            title="这一步在跑外部程序：点这里看实时输出">${iconLabel("i-monitor", "命令行")}</button>`;
  if (opts.actions !== false) {
    actions += `
    <div class="task-header-actions" id="taskHeaderActions">
      <button class="task-header-btn" id="taskSuspendBtn" type="button"
              title="任务留在后台，稍后可从左侧接回">${iconLabel("i-pause", "返回对话")}</button>
      <button class="task-header-btn danger" id="taskAbortBtn" type="button"
              title="中止后已生成的产物仍可下载">${iconLabel("i-stop", "中止任务")}</button>
    </div>`;
  }
  header.innerHTML = `
    <div class="task-header-icon" aria-hidden="true">${iconHtml("i-clipboard", 18)}</div>
    <div class="task-header-text">
      <div class="task-header-name">${escapeHtml(taskName || "任务")}</div>
      <div class="task-header-status" id="taskStatus" aria-live="polite">${escapeHtml(statusText || "启动中…")}</div>
    </div>${actions}
  `;
  $("chatInner").appendChild(header);

  // 参数卡容器：参数是"当前状态"而不是"历史消息"，所以常驻在这里原地刷新。
  // 旧做法是每问一个参数往对话里刷一行，参数一多步骤条就被顶出屏幕。
  const cards = document.createElement("div");
  cards.className = "task-cards";
  cards.id = "taskCards";
  $("chatInner").appendChild(cards);

  const suspend = $("taskSuspendBtn");
  if (suspend) suspend.addEventListener("click", returnToChat);
  const abort = $("taskAbortBtn");
  if (abort) abort.addEventListener("click", abortTask);
  const consoleBtn = $("taskConsoleBtn");
  if (consoleBtn) consoleBtn.addEventListener("click", () => consoleShow(!consoleOpen));
  refreshConsoleEntry();
}

function setTaskHeaderActions(alive) {
  const box = $("taskHeaderActions");
  if (box) box.style.display = alive ? "flex" : "none";
}

async function abortTask() {
  const sid = attachedTaskSid || sessionId;
  if (!sid) return;
  if (!confirm("确定中止这个任务吗？\n中止后会释放挂起额度，已经生成的产物仍然可以下载。")) return;
  try {
    const r = await fetch(`/api/task/${encodeURIComponent(sid)}/stop`, { method: "POST" });
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${r.status}`);
    }
    addTaskProgress("⏹ 已请求中止任务…", "round");
    // 先本地落到 UI：服务端的 task_abort 事件随后会再确认一次（幂等）。
    // 只等事件的话，事件流恰好断掉时按钮还能被再点一次。
    taskPlan = Object.assign({}, taskPlan, { aborting: true });
    paintFlow();
    const btn = $("taskAbortBtn");
    if (btn) { btn.disabled = true; btn.textContent = "中止中…"; }
    setTaskStatus("中止中…");
  } catch (e) {
    toast("中止失败：" + e.message, { kind: "error" });
  }
}

async function startTask(taskId, taskName) {
  closeTaskPicker();
  await loadSessionList();
  const susp = suspendedTaskSession();
  if (susp) {
    toast(suspendedTaskMessage(susp), { kind: "warn", duration: 15000 });
    return;
  }

  const fromSid = sessionId;
  let newSid;
  try {
    const r = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "task" }),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    newSid = (await r.json()).session_id;
  } catch (e) {
    toast("创建任务会话失败：" + e.message, { kind: "error" });
    return;
  }

  const fromIsTask = (sessionCache.find((s) => s.id === fromSid) || {}).kind === "task";
  prevChatSid = (fromSid && fromSid !== newSid && !fromIsTask) ? fromSid : null;
  sessionId = newSid;
  currentTaskName = taskName;

  try {
    const r = await fetch(`/api/task/${encodeURIComponent(newSid)}/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: taskId }),
    });
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${r.status}`);
    }
  } catch (e) {
    toast("任务启动失败：" + e.message, { kind: "error" });
    sessionId = fromSid || newSid;
    await loadSessionList();
    return;
  }

  await attachTaskView(newSid, taskName);
  await loadSessionList();
  refreshStats();
}

// ==== [STREAM-BEGIN] 事件流的自愈规则（纯函数，tests/frontend/STREAM.js）====
// 这两条规则各对应一次真实故障，重构时不能丢：
//  · 退避翻倍封顶——服务端重启那一晚前端每秒重连一次，把日志刷满也没接上；
//  · 半开连接看门狗——真冻过近一小时：`reader.read()` 半开时
//    既不 resolve 也不报错也不结束，卡片还写着「需要你响应」（早答掉了），
//    服务器那边其实已经跑进第 5 步。45s（服务端每 15s 一次保活 ping，3 个周期加余量）
//    没动静就判死；再留 20s 冷却，**别把自己拖进重连风暴**。
const RECONNECT_BASE_MS = 1500;
const RECONNECT_CAP_MS = 15000;
const WATCHDOG_SILENCE_MS = 45000;
const WATCHDOG_COOLDOWN_MS = 20000;

function nextReconnectDelay(current) {
  // 本次已经等了 current，下次该等多久（翻倍，封顶）
  return Math.min((current || RECONNECT_BASE_MS) * 2, RECONNECT_CAP_MS);
}

function watchdogDecision(now, lastByteAt, lastReattachAt) {
  if (now - lastByteAt <= WATCHDOG_SILENCE_MS) return "alive";
  if (now - lastReattachAt < WATCHDOG_COOLDOWN_MS) return "cooldown";
  return "reattach";
}
// ==== [STREAM-END] ====

// 换一个任务视图时要归零的东西。刻意写成一串直线：这些"上一个会话留下的痕迹"
// 少清一样，就是新任务顶上挂着旧卡片 / 旧终端 / 旧 token 数。
function prepareTaskView(sid, taskName) {
  detachTaskStream();
  taskMode = true;
  taskRunning = true;
  taskWaiting = false;
  lastCheckpointBox = null;
  lastCpId = null;
  currentTaskName = taskName || currentTaskName || "任务";
  attachedTaskSid = sid;
  // 弹窗里要是还开着别的会话的参数表单，切过来就收起：那张表单的 cp 不属于眼前这个任务，
  // 留着只会让人以为"这一问还等着我"。（本会话的表单不动——断线重接还要接着填。）
  if (!taskFormSessionMatches($("taskInputModal"))) {
    clearTaskInputBinding();
    closeTaskInputModal();
  }

  $("chatInner").innerHTML = "";
  resetProcess();
  resetTaskArtifactLines();
  resetTaskCards();
  resetTaskOutputs();
  resetRail();
  resetTaskProcess();
  // 命令行也一样：接流是从 since=0 全量回放，不清干净会把同一段输出再追加一遍
  consoleResetState();
  consoleShow(false);          // 换了会话就别把上一个的终端留在屏幕上
  taskPlan = { steps: [], index: -1, aborting: false, outcome: "", effectiveAt: "" };
  resetTokenStats();
  setSpeedDisplay(0, null);
  showTaskRail(true, currentTaskName, true);
  renderTaskHeader(currentTaskName, "连接中…");
  // 上一条会话可能是"只读的任务历史"，先把那条状态摘干净再进这次的运行态
  unlockInput("任务执行中，请等待…");
  lockInput("任务执行中，请等待…");
}

// 断线重连：服务端 task_events 支持 ?since=事件序号（从缓冲里回放 + 续流，见 server.py），
// 所以断了不必死等：按已消费序号重连，漏掉的补回放、已发的不重复。
function createTaskReconnector(sid, connect) {
  let timer = null;
  let delay = RECONNECT_BASE_MS;
  return {
    schedule(reason) {
      if (attachedTaskSid !== sid) return;    // 用户已切走/中止
      clearTimeout(timer);
      const wait = delay;
      timer = setTimeout(() => {
        if (attachedTaskSid !== sid) return;
        addTaskProgress(`↻ 事件流断开（${reason}），${wait / 1000}s 后重连…`, "problem");
        delay = nextReconnectDelay(wait);
        connect();
      }, wait);
    },
    cancel() { clearTimeout(timer); timer = null; },
  };
}

// 半开连接的看门狗：每 5s 看一眼"多久没收到任何字节了"，判死交给 watchdogDecision。
function createStreamWatchdog(sid, onDead) {
  let lastByteAt = Date.now();
  let lastReattachAt = 0;
  let timer = null;
  const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
  return {
    touch() { lastByteAt = Date.now(); },     // 任何字节都算它还活着（含服务端保活 ping）
    stop,
    start() {
      stop();
      lastByteAt = Date.now();
      timer = setInterval(() => {
        if (attachedTaskSid !== sid) { stop(); return; }
        const verdict = watchdogDecision(Date.now(), lastByteAt, lastReattachAt);
        if (verdict !== "reattach") return;
        lastReattachAt = Date.now();
        stop();
        addTaskProgress(`↻ 事件流 ${WATCHDOG_SILENCE_MS / 1000} 秒没有任何动静（服务端每 15s 保活一次），`
                        + "判定断线：重新接流并与服务器对账…", "problem");
        onDead();       // 从头接：since=0 全量回放，状态跟着回到真相
      }, 5000);
    },
  };
}

async function attachTaskView(sid, taskName) {
  prepareTaskView(sid, taskName);
  const ctrl = new AbortController();
  taskStreamAbort = ctrl;
  let taskEventCount = 0;

  const reconnector = createTaskReconnector(sid, () => connectTaskStream());
  const watchdog = createStreamWatchdog(sid, () => attachTaskView(sid, currentTaskName));

  const connectTaskStream = async () => {
    if (taskStreamAbort !== ctrl) return;   // 已被 detach（切会话/关视图）
    let endedCleanly = false;
    try {
      const resp = await fetch(
        `/api/task/${encodeURIComponent(sid)}/events?since=${taskEventCount}`,
        { signal: ctrl.signal });
      if (resp.status === 404) {
        // 服务端已没有这个 run（多半是重启过）：内存里没这次运行了，别再装成还在跑
        addTaskProgress("⚠️ 服务端已没有这次运行的事件流（服务可能重启过），任务状态以会话列表为准。", "problem");
        setTaskStatus("事件流丢失");
        watchdog.stop();
        reconcileTaskState(sid);
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        watchdog.touch();
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const chunk = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          for (const line of chunk.split("\n")) {
            if (!line.startsWith("data: ")) continue;
            let ev;
            try { ev = JSON.parse(line.slice(6)); } catch { continue; }
            taskEventCount++;
            if (ev.type === "task_stream_end") endedCleanly = true;
            if (attachedTaskSid !== sid) return;
            handleTaskEvent(ev);
          }
        }
      }
    } catch (e) {
      if (e && e.name === "AbortError") return;
      if (attachedTaskSid !== sid) return;
      reconnector.schedule(e.message || "网络错误");
      return;
    }
    if (attachedTaskSid !== sid) return;
    if (endedCleanly) {
      // 正常收尾：统一清理
      reconnector.cancel();
      watchdog.stop();
      taskStreamAbort = null;
      attachedTaskSid = null;
      return;
    }
    // 流关了但没收到 task_stream_end：异常断开，重连
    reconnector.schedule("连接被关闭");
  };

  connectTaskStream();
  watchdog.start();
  reconcileTaskState(sid);   // 接流的同时对一次账：断线期间漏掉的步骤/检查点/token 一眼拉平
  paintZwcadSelection();
}

function detachTaskStream() {
  if (taskStreamAbort) {
    try { taskStreamAbort.abort(); } catch { /* 忽略 */ }
    taskStreamAbort = null;
  }
  attachedTaskSid = null;
}

// 与服务器对一次账（GET /api/task/{sid}/state）：断线期间跑掉的步骤、已经答掉或
// 新出现的检查点、丢掉的 token，都在这一眼里拉回真相。
// 不能只信事件流自己接回来——半开的连接永远不会报错，界面会停在"卡片写着
// 需要你响应、输入框却锁着执行中"的自相矛盾里，只有对账能拉回真相。
// ==== [INPUTHINT-BEGIN] 检查点在输入框上该给哪类提示（纯函数）====
// 同一条判断不能在"事件到达"与"断线重连后对账"两处各写一遍——措辞会慢慢长成两样
// （一处「…继续（等价于全部沿用现值）…」、另一处「…继续…」）。
// 这里只出**类别**，两处各自保留自己的话术：类别必须一致，话术要不要统一是另一件事。
function checkpointInputKind(cp) {
  const mode = (cp && cp.mode) || "text";
  const options = (cp && cp.options) || [];
  const fields = (cp && cp.fields) || [];
  if (mode === "choice" && options.length) return "free";   // 选项题也能自由写一句
  if ((mode === "form" && fields.length) || (cp && cp.guide) || (cp && cp.multi_guide))
    return "form";                                          // 有表单：填写 与「用默认值」两条路
  return "plain";
}
// ==== [INPUTHINT-END] ====

async function reconcileTaskState(sid) {
  const want = sid || attachedTaskSid;
  if (!want || !taskMode) return;
  let st;
  try {
    const r = await fetch(`/api/task/${encodeURIComponent(want)}/state`);
    if (!r.ok) return;     // 内存里没这次运行：不猜，让事件流那条 404 提示说话
    st = await r.json();
  } catch { return; }
  if (attachedTaskSid !== want) return;   // 期间切走了：别把别的会话的状态画上来

  taskUsage = st.usage || taskUsage;
  paintTaskUsage();
  paintContextWindow((taskUsage && taskUsage.last_prompt) || 0);

  const flow = st.flow || {};
  const steps = (flow.steps || []).map(String);
  if (steps.length) {
    taskPlan = { steps,
                 index: typeof flow.index === "number" ? flow.index : -1,
                 aborting: !!st.stop_requested, outcome: "",
                 effectiveAt: taskPlan.effectiveAt || "" };
    paintFlow();
  }

  if (st.status === "waiting") { applyReconcileWaiting(st); return; }

  if (st.status === "done" || st.status === "failed" || st.status === "stopped") {
    applyReconcileTerminal(st);
    return;
  }

  // running：不许把"执行中"演成"等你应答"，也不许把输入框停在答完上一条之后那副样子
  taskWaiting = false; taskRunning = true;
  closeChoiceOverlay();
  const at = (typeof flow.index === "number" && flow.index >= 0)
    ? `（第 ${flow.index + 1}/${steps.length} 步）` : "";
  setTaskStatus("执行中…" + at);
  lockInput("任务执行中，请等待…" + at);
}

// 对账看见"等你应答"：以服务器这一眼为准重建那张还欠着应答的卡。
// 断线/刷新回来时这是唯一的事实来源——事件流可能已经错过了那条 checkpoint。
function applyReconcileWaiting(st) {
  taskRunning = true; taskWaiting = true;
  clearChoiceChip();      // 对账这一眼里以服务器为准：上一问的 chip 不留
  const cp = st.checkpoint || null;
  const mode = (cp && cp.mode) || "text";
  const options = (cp && cp.options) || [];
  const fields = (cp && cp.fields) || [];
  // 选项题给自由输入：卡片在输入框上方，底部框随时能写，不必先点一项再被弹回去
  const kind = checkpointInputKind(cp);
  if (kind === "free") {
    unlockInput("也可以直接在下面写一句要求或问题，按 Enter 提交…");
  } else if (kind === "form")
    unlockInput("要细填点右栏「填写参数」；表单打不开就直接回复「用默认值」继续…");
  else unlockInput("在此输入你的回复，按 Enter 提交…");
  if (cp && cp.cp_id !== lastCpId) {
    lastCpId = cp.cp_id ?? null;
    addTaskCheckpoint(cp.prompt || "请提供输入：", cp.skill || "", mode, options, fields,
                      cp.guide || null, cp.multi_guide || null, cp.cp_id);
    pushRailInput(cp);
  }
  setTaskStatus("等你应答中…（可先离开，任务会挂在这里）");
  // 人类信号：任务侧记下的"上一句原话 + 判定的下一步动作"。刷新/重连后把这句话
  // 放回输入框，人一眼就知道这一问是在等他对哪句话的下一步（尤其分诊判成"要再问清"时）。
  const sig = st.signals || {};
  lastTaskSignal = sig.last_response ? String(sig.last_response) : "";
  if (sig.last_response && sig.next_action !== "accept") {
    const box = $("msgInput");
    if (box && !box.value) {
      box.value = String(sig.last_response);
      box.dataset.fromSignal = "1";     // 只回填、不冒认是用户这次敲的
      autoGrowInput();
    }
  }
  if (mode === "choice" && options.length) {
    // 卡片被打断过（提交失败、切走、断线）：按服务器这一眼重新画一张
    if (cp && cp.cp_id !== lastCpId) renderTaskQuestionCard(cp.prompt, options, cp.skill);
  }
}

// 对账看见终态：先把界面从"还在跑"那副样子摘下来。
// 终态的**内容**（产物清单等）以事件为最终依据，这里只负责不再演"还在跑"。
function applyReconcileTerminal(st) {
  taskWaiting = false; taskRunning = false;
  closeChoiceOverlay();
  taskPlan = Object.assign({}, taskPlan, {
    outcome: st.status === "done" ? "done" : (st.status === "stopped" ? "stopped" : "failed"),
  });
  paintFlow();
  setTaskStatus(st.status === "done" ? "已完成"
             : (st.status === "stopped" ? "已中止" : "已失败"));
  setTaskHeaderActions(false);
  lockInputReadonly("任务已结束，记录为只读；想继续改请新建任务");
}

function handleTaskEvent(ev) {
  // 查表而不是 if 链：if 链每加一种事件就往下挂一条，读的人要滚到底才
  // 知道"这一种到底有没人处理"；表在眼前，不认识的事件直接忽略
  // （后端加一种类型，不该让前端在这里炸掉）。
  const fn = TASK_EVENT_HANDLERS[ev.type];
  if (fn) fn(ev);
}

// 任务事件 → 处理函数。两种值都合法：具名函数（大分支，各自可读可改）与
// 箭头函数（就一行的那些）。**具名函数必须是真实存在的顶层函数**——名字写错一个
// 字母就是静默 no-op（事件照常来，界面永远不动），所以由
// `devtools/frontend_inventory.py` 数一遍、`tests/test_frontend_inventory.py` 盯着。
const TASK_EVENT_HANDLERS = {
  task_start: onTaskStartEvent,
  task_progress: (ev) => addTaskProgress(ev.content || "", ev.kind),
  task_reasoning: (ev) => appendTaskReasoning(ev.content || "", ev.round || 1,
                                              ev.done === true, ev.channel || "content"),
  task_artifact: (ev) => addTaskArtifactLine(ev),
  task_card: (ev) => renderTaskCard(ev),
  task_usage: onTaskUsageEvent,
  checkpoint: onCheckpointEvent,
  checkpoint_resolved: onCheckpointResolvedEvent,
  task_plan: onTaskPlanEvent,
  task_step: onTaskStepEvent,
  task_abort: onTaskAbortEvent,
  task_done: onTaskDoneEvent,
  task_error: onTaskErrorEvent,
  task_stream_end: (ev) => {
    if (taskRunning) addTaskProgress("ℹ️ 事件流已结束；如任务仍未完成，点左侧带红灯的会话可重新接上。", "problem");
  },
  task_console_begin: (ev) => consoleFeedBegin(ev),
  task_console: (ev) => consoleFeed(ev),
  task_console_end: (ev) => consoleFeedEnd(ev),
};

function onTaskStartEvent(ev) {
  // 新任务开始：把上一个任务留在中间列与右栏的东西全清掉。
  // 注意 resetTaskCards 只清 JS 映射，DOM 节点必须一起摘掉，
  // 否则已废弃的卡片会一直挂在右栏。
  try {
    resetTaskCards();
    resetTaskOutputs();
    resetTaskArtifactLines();
    resetTaskProcess();
  } catch (e) { /* 少一个函数也不该拖垮事件流 */ }
  for (const id of ["railCards", "taskCards"]) {
    const el = $(id);
    if (el) el.textContent = "";
  }
  lastCheckpointBox = null;
  thinkRef = null; answerRef = null;   // 上一条任务的流式块不许串到新任务上
  // 上一条任务留下的参数表单（连同认领关系）不许跟到新任务上：新任务永远是新的
  // 会话 id，所以只清"不是本会话"的那张。断线重接会从头回放这条 task_start，
  // 这里要是无条件清场，用户填到一半的表单会被一次重连连值一起关掉。
  if (!taskFormSessionMatches($("taskInputModal"))) {
    clearTaskInputBinding();
    closeTaskInputModal();
  }
  // 上一条任务的命令行输出不能跟着新任务走
  consoleResetState();
  setTaskStatus("执行中…");
}

function onTaskUsageEvent(ev) {
  taskUsage = ev.usage || taskUsage;
  paintTaskUsage();
  // 顶栏「上下文」= 最近一次调用送进模型的 prompt（任务模式在这里取同一个值）
  paintContextWindow((taskUsage && taskUsage.last_prompt) || 0);
  // 同步顶部统计栏：会话累计（tokenTotals）+ 本任务进行中的实时值（liveTurn）
  const p = Number(taskUsage.prompt) || 0;
  const c = Number(taskUsage.completion) || 0;
  updateLiveTurn(p, c, false);
  const now = Date.now();
  const prevC = _lastTaskUsage.completion || 0;
  const prevT = _lastTaskUsage.ts || 0;
  const dc = c - prevC;
  const dt = prevT ? (now - prevT) / 1000 : 0;
  if (dc > 0 && dt > 0.5) {
    setSpeedDisplay(dc / dt, {
      output_tokens: dc, prompt_tokens: p, gen_sec: dt,
      estimated: false, prompt_estimated: false, output_estimated: false,
    });
  }
  _lastTaskUsage = { completion: c, ts: now };
}

function onCheckpointEvent(ev) {
  taskWaiting = true;
  lastCpId = ev.cp_id ?? null;   // 与对账（reconcileTaskState）配对：同一张卡别画两遍
  clearChoiceChip();             // 上一问的「重新打开选择窗口」不能跨到这一问
  const mode = ev.mode || "text";
  const options = ev.options || [];
  const fields = ev.fields || [];
  // guide：带说明文字、配图与文件选择器的模块表单（需要一次性填很多参数的任务用）
  const guide = (mode === "guide" && ev.guide && Array.isArray(ev.guide.fields)
                 && ev.guide.fields.length) ? ev.guide : null;
  // multi_guide：多页指引表单（所有页面一次展示，翻页浏览，统一提交）
  const multiGuide = (mode === "multi_guide" && ev.multi_guide && Array.isArray(ev.multi_guide.pages))
                     ? ev.multi_guide : null;
  pushRailInput(ev);   // 右栏：这一步的参数表单入口（待填 → 填写，已答 → 只读回看）
  addTaskCheckpoint(ev.prompt || "请提供输入：", ev.skill || "", mode, options, fields,
                    guide, multiGuide, ev.cp_id);
  setTaskStatus("等你应答中…（可先离开，任务会挂在这里）");
  // 选项题**不上锁**：卡片就在输入框上方，底部输入框随时能写一句要求或问题。
  // 这里不能 lockInput + 弹窗：人只能点一项，模型一想完又会把同一个弹窗弹回来。
  // 类别与对账那条路径共用 `checkpointInputKind`（同一件事不能两条路径判成两样）
  const kind = checkpointInputKind({ mode, options, fields, guide, multi_guide: multiGuide });
  if (kind === "free")
    unlockInput("也可以直接在下面写一句要求或问题，按 Enter 提交…");
  else if (kind === "form")
    unlockInput("要细填点右栏「填写参数」；表单打不开就直接回复「用默认值」继续（等价于全部沿用现值）…");
  else unlockInput("在此输入你的回复，按 Enter 提交…");
}

function onCheckpointResolvedEvent(ev) {
  taskWaiting = false;
  closeChoiceOverlay();   // 选择类检查点答完了：弹窗与 chip 都不许再留着（刷新回放最容易露馅）
  dropTaskInputFor(ev.cp_id);   // 表单答掉了（可能在另一个标签页）：窗别再装作还在等人
  lockLastCheckpointBox(ev.value, ev.content);
  markRailInputResolved(ev.cp_id, ev.value, ev.content);
  addTaskProgress(`👤 用户：${ev.content || ""}`, "human");
  setTaskStatus("执行中…");
  lockInput("任务执行中，请等待…");
}

function onTaskPlanEvent(ev) {
  taskPlan = { steps: (ev.steps || []).map(String),
               meta: (ev.meta || []).slice(),
               index: -1,
               aborting: taskPlan.aborting, outcome: "", effectiveAt: taskPlan.effectiveAt };
  paintFlow();
  // 计划的 meta 一到，就决定"有没有命令行入口"（生成链那一步声明了 console）
  refreshConsoleEntry();
}

function onTaskStepEvent(ev) {
  _resetNotesBox();   // 换步骤：业务详情跟着分段
  // 能走到新一步，说明上一问必然已经答掉（任务在检查点上是阻塞的）：
  // 那条 resolved 事件万一在断线里丢了，这里兜底把选择弹窗/chip 收掉。
  closeChoiceOverlay();
  taskPlan = normalizeStepPlan(taskPlan, ev);
  paintFlow();
  setTaskStatus(`执行中…（第 ${taskPlan.index + 1}/${taskPlan.steps.length} 步：`
                + `${taskPlan.steps[taskPlan.index] || ""}）`);
}

function onTaskAbortEvent(ev) {
  // 走事件而不是只在点击处改 UI：刷新页面、第二个标签页、事件回放都能看到它
  taskPlan = Object.assign({}, taskPlan, {
    aborting: true, effectiveAt: ev.effective_at || "下一步", outcome: "",
  });
  paintFlow();
  setTaskStatus(`中止已请求，将在${taskPlan.effectiveAt}生效…`);
  const btn = $("taskAbortBtn");
  if (btn) { btn.disabled = true; btn.textContent = "中止中…"; }
  markChoiceModalAborting();   // 选择窗/重开 chip 不再逼人选一项
}

function onTaskDoneEvent(ev) {
  taskPlan = Object.assign({}, taskPlan, { outcome: "done" });
  paintFlow();
  addTaskProgress("🎉 任务完成", "note");
  setTaskStatus("已完成");
  taskRunning = false; taskWaiting = false;
  closeChoiceOverlay();
  closeTaskInputModal();      // 任务结束了，那张等着填的表单已经没有下一手了
  clearTaskInputBinding();
  setTaskHeaderActions(false);
  noteNoOutputs("本次任务没有生成文件");
  renderTaskFooter(false);
  // 任务一结束，这条会话就变成"只读的历史"：和重新打开它看到的是同一副样子
  lockInputReadonly("任务已完成，记录为只读；想继续改请新建任务");
  loadSessionList();
}

function onTaskErrorEvent(ev) {
  const stopped = ev.status === "stopped";
  taskPlan = Object.assign({}, taskPlan, { outcome: stopped ? "stopped" : "failed" });
  paintFlow();
  addTaskProgress(stopped ? "⏹ 任务已中止" : `❌ 任务失败：${ev.content || "未知错误"}`, "problem");
  closeChoiceOverlay();   // 收尾了还留着一枚「需要选择」＝屏幕上还有没答的问题，假
  closeTaskInputModal();  // 同理：还开着的参数表单也不能留（检查点已经死了）
  clearTaskInputBinding();
  setTaskStatus(stopped ? "已中止" : "已失败");
  taskRunning = false; taskWaiting = false;
  setTaskHeaderActions(false);
  const artifacts = ev.artifacts || [];
  // 中止/失败时终态事件带着已产出的清单：跑动中没来得及播的那几个也要能下
  for (const a of artifacts) {
    if (taskArtifactLines[a.filename]) continue;
    taskArtifactLines[a.filename] = { url: a.url };
    placeOutputRow({ filename: a.filename, url: a.url,
                     size: typeof a.size_bytes === "number"
                        ? `${(a.size_bytes / 1024).toFixed(1)} KB` : "",
                     label: a.label || "" });
  }
  noteNoOutputs(stopped ? "中止前没有产出文件" : "失败前没有产出文件");
  renderTaskFooter(!stopped);
  lockInputReadonly(stopped ? "任务已中止，记录为只读；想重来请新建任务"
                            : "任务已失败，记录为只读；想重来请新建任务");
  loadSessionList();
}

function paintFlow() {
  // 流程一变，右栏分节要重算：不然上一步的节会因为"没有新日志"而永远停在展开态，
  // 看起来就像流程没走完。步骤条不再单独画 —— 编号和状态记号已经并进每节的表头。
  renderRail();
}

function renderRail() {
  const host = taskSurface();
  if (!host) return;
  const rail = $("taskLog");
  // 用户往上翻看旧行时不要把视图拽回底部；没在滚（历史首屏）时贴底
  const stick = host !== rail || (rail.scrollHeight - rail.scrollTop - rail.clientHeight < 48);
  renderRailSteps(groupRailItems(railItems, taskPlan.steps,
                                 { current: taskPlan.index, toggled: railToggled,
                                   meta: taskPlan.meta,
                                   outcome: taskPlan.outcome }), host,
                { outcome: taskPlan.outcome, aborting: taskPlan.aborting,
                  effectiveAt: taskPlan.effectiveAt });
  if (stick) host.scrollTop = host.scrollHeight;
  queueScroll();
  refreshConsoleEntry();
}

function resetRail() {
  railItems = [];
  railToggled = {};
}

// 右栏条目里找那条参数表单：认 cp（检查点编号）。老事件不带 cp 时退到「最后一条还没
// 应答的表单」——同一时刻只可能有一个检查点在等，所以这个回退是确定的，不是猜。
function openCheckpointForm(item) {
  // 参数表单入口统一走这里：直接绑在按钮上，不依赖事件委托；失败播一行，别静默没反应
  try {
    if (!item) { addTaskProgress("⚠️ 找不到这一步的参数表单（会话可能已切换）", "problem"); return; }
    if (item.resolved) { openTaskInputReview(item); return; }
    // cp 是"这张表单属于哪一问"的钥匙：关窗不提交之后，同一个 cp 再打开要接着上次填
    const cp = item.cp == null ? null : item.cp;
    if (item.multiGuide) openTaskMultiGuideModal(item.multiGuide, cp);
    else if (item.guide) openTaskGuideModal(item.guide, cp);
    else openTaskInputModal(item.prompt || "填写参数", item.fields || [], cp);
    const modal = $("taskInputModal");
    if (modal && modal.classList.contains("hidden"))
      addTaskProgress("⚠️ 参数弹窗没打开（弹窗元素被隐藏了）", "problem");
  } catch (e) {
    addTaskProgress("⚠️ 打开参数表单失败：" + (e && e.message ? e.message : e), "problem");
  }
}

function findRailInput(cp) {
  for (let i = railItems.length - 1; i >= 0; i--) {
    const it = railItems[i];
    if (it.kind !== "input") continue;
    if (cp === null || cp === undefined || cp === "" || it.cp === cp) return it;
  }
  return null;
}

// 参数表单的 key→中文名：与后端 TaskRun._form_labels 同一套取法。
// 只读回看就靠这份清单，不去重新渲染当初那套带配图/分页的表单。
function railFieldLabels(ev) {
  const labels = {};
  const add = (specs) => {
    for (const f of (specs || [])) {
      if (f && f.key) labels[String(f.key)] = String(f.label || f.key);
    }
  };
  add(ev.guide ? ev.guide.fields : ev.fields);
  if (!Object.keys(labels).length && ev.multi_guide) {
    for (const pg of (ev.multi_guide.pages || [])) add((pg && pg.guide && pg.guide.fields) || []);
  }
  return labels;
}

// 右栏登记参数表单：等应答时是「填写参数」入口，答完换成「输入数据（只读）」入口。
// text / choice 这类一问一答不进右栏——它们在中间对话列，答完就过去了。
function pushRailInput(ev) {
  const mode = ev.mode || "text";
  if (mode !== "form" && mode !== "guide" && mode !== "multi_guide") return;
  railItems.push({
    kind: "input",
    cp: ev.cp_id,
    step: typeof ev.step === "number" ? ev.step : taskPlan.index,
    mode: mode,
    prompt: ev.prompt || "",
    fields: ev.fields || [],
    guide: ev.guide || null,
    multiGuide: ev.multi_guide || null,
    labels: railFieldLabels(ev),
    resolved: false, values: {}, content: "",
  });
  renderRail();
}

function markRailInputResolved(cp, value, content) {
  const item = findRailInput(cp);
  if (!item) return;
  item.resolved = true;
  item.content = String(content || "");
  if (value && typeof value === "object") {
    for (const k in value) item.values[String(k)] = value[k] == null ? "" : String(value[k]);
  }
  renderRail();
}

// 后端落盘的结构化条目 → 前端条目（字段名对齐；老会话没有 rail 时走 legacyRailItems）
function normalizeRailItem(r, terminal) {
  if (r.kind === "artifact") {
    return { kind: "artifact", step: typeof r.step === "number" ? r.step : -1,
             step_label: r.step_label || "", filename: String(r.filename || ""),
             url: r.url || "", label: String(r.label || ""),
             size_bytes: r.size_bytes, size: r.size || railSizeText(r.size_bytes) };
  }
  return { kind: "input", step: typeof r.step === "number" ? r.step : -1,
           cp: r.cp_id, mode: r.mode || "form", prompt: String(r.prompt || ""),
           labels: r.labels || {}, values: r.values || {},
           content: String(r.content || ""), resolved: !!r.resolved,
           dead: !!terminal && !r.resolved,      // 已结束的任务不再给「填写参数」按钮
           fields: [], guide: null, multiGuide: null };
}

function addTaskProgress(text, kind) {
  // 过程流：中间对话列的单向轨迹。`kind` 来自事件本身（后端 ctx.progress 或这里写死），
  // 前端**不再按 emoji 猜**这是什么。
  appendTaskProcessLine(text, kind);
}

// ==== 中间对话列的"任务过程"轨迹流（单列、一行一件事）====
// 这里不做 chat 式双列气泡：头像、逐行标签和"按文本嗅角色"只会让每一行邀功，
// 而角色词在本仓库的任务种类里没有词表可命中，正则天天跑也永不命中。
// 归类看 kind，长相看类名。
let taskProcessHost = null;

function ensureTaskProcessHost() {
  if (taskProcessHost && taskProcessHost.isConnected) return taskProcessHost;
  const host = document.createElement("div");
  host.className = "task-process";
  host.innerHTML = '<div class="task-process-body"></div>';
  $("chatInner").appendChild(host);
  taskProcessHost = host;
  return host;
}

let toolChip = null;      // 心跳的唯一载体：只留最新一条，答完/换阶段就销毁
let notesBox = null;      // 当前步骤的"业务详情"折叠组（换步骤就分段）
const SEL_MARK_RE = /\[selected:\s*([^\]]*)\]/gi;

function _compactSelection(markBody) {
  // "D34(LAYER_A)<LWPOLYLINE>, …" → "LAYER_A/LAYER_B/…"：句柄与类型对人没用
  const layers = (markBody || "").split(/[,，;；]+/)
    .map(x => (x.match(/\(([^)]+)\)/) || [null, ""])[1].trim()).filter(Boolean);
  return layers.length ? "已选 " + layers.length + " 个图元（" + [...new Set(layers)].join("/") + "）" : "";
}

function _flattenEchoes(text) {
  // 去掉 [selected: …] 长串，换成一句短说明；重复回声不再占三行
  let out = String(text || "");
  const notes = [];
  out = out.replace(SEL_MARK_RE, (m, body) => { const c = _compactSelection(body); if (c) notes.push(c); return ""; });
  out = out.replace(/\s{2,}/g, " ").trim();
  const joined = [...new Set(notes)].join("；");
  return { text: out, note: joined };
}

// ==== [TRACEROW-BEGIN] 过程流的通用轨迹行：一条 task_progress = 一行 ====
// 设计约束：
//   · 一行只做一件事：不再"📊 …｜用时…｜思考…字｜工具 1：…"四件塞一行；
//   · 长相只由**事件自带的 kind** 决定，不按 emoji 嗅：按文本嗅角色没有可靠的词表来源，
//     正则天天跑也永不命中；
//   · 没有头像、没有每行一个「任务」标签：那是"什么都想展示"的形状；
//   · 颜色只有三档：出事(amber/red)、和人有关(accent)、其余 muted。
// 策略（_traceDecide）是**纯函数**：喂字符串就能验，devtools/frontend_slice.py
// 抽这一段在 node 里直接断言（tests/test_frontend_trace_slices.py）。
const TRACE_KINDS = ["step", "round", "tool", "problem", "human", "output", "note"];
// 与 framework/context.py 的 TRACE_KINDS 一字不差；清单据此与后端契约对表（两条闸）。

// 业务话术里值得留在流里回看的"结果行"（其余 note 收进折叠组，默认只见这一行级信息）
const TRACE_RESULT_RE = /^\s*(结论：|✔|✅|❌|📐|🧾|🎉)/;
// 心跳：原地更新的那一行（生成中/正在执行/中止中），不堆成串
const TRACE_HEARTBEAT_RE = /^\s*(✍️|🤖\s*正在|⏹)/;
// 模型生成的那条心跳单独认出来：它不占一行，秒数并进「思考」那一行的标题
const TRACE_MODEL_BEAT_RE = /^\s*✍️\s*\S*\s*生成中/;
// 只当"没有 kind 时的粗分类"兜底（历史回放、旧宿主），不参与新事件的归类
const TRACE_LEGACY_KIND = /^\s*(🛠️|🤖\s*(正在|只读回答))/;

function _traceKind(kind, text) {
  if (TRACE_KINDS.indexOf(kind) >= 0) return kind;
  const t = String(text || "").trim();
  if (/^👤\s*用户[：:]/.test(t)) return "human";
  return TRACE_LEGACY_KIND.test(t) ? "tool" : "note";
}

function _traceDecide(kind, text) {
  // 返回 { action: live|row|result|notes, cls: 修饰类名数组 }
  const t = String(text || "").trim();
  const k = _traceKind(kind, t);
  // 模型生成的心跳不占一行：秒数并进「思考」那一行的标题（_beat / _thinkSummary）
  if (k === "round" && TRACE_MODEL_BEAT_RE.test(t)) return { action: "beat", cls: [k] };
  if (k === "tool" || (k === "round" && TRACE_HEARTBEAT_RE.test(t))) return { action: "live", cls: [k] };
  if (k === "problem") {
    // 硬失败还是警告：只看真有人发的字样（`🚨` 曾被加在这里，被嗅探残渣闸逮到——
    // 后端与前端都不会发那个字符，加了就是永远不会生效的装饰）
    return { action: "row", cls: [/^\s*(❌|Traceback|异常)/.test(t) ? "is-bad" : "is-warn"] };
  }
  if (k === "note") {
    // 结果行露出来，碎碎念收进折叠组：默认只留一行结果
    return { action: TRACE_RESULT_RE.test(t) ? "result" : "notes", cls: [] };
  }
  return { action: "row", cls: [] };
}

// ---- 行首 marker → 本地矢量图标（sprite 在 index.html 的 <symbol> 里）----
// 后端文案里的 emoji 是**线上传输的 marker**：外部查看器用正则认它、已归档的历史会话
// 里也全是它，所以这里不改文案，只在渲染时查表换图标、并把 marker 从显示文本里剥掉。
// 图标用 `<use>` 指回 sprite，颜色走 currentColor ⇒ 自动跟这一行的类别色一致。
// 加一种新前缀：index.html 加 symbol + 这张表加一行；漏一边由 tests/test_trace_icons.py 咬住。
const TRACE_ICON_IDS = {
  "⚠": "i-warn", "❗": "i-warn", "📐": "i-scale",
  "❌": "i-x", "✖": "i-x",
  "✔": "i-check", "☑": "i-check",
  "✅": "i-check-circle",
  "ℹ": "i-info",
  "⏳": "i-hourglass", "⏱": "i-hourglass", "⌛": "i-hourglass",
  "⏹": "i-stop", "⏸": "i-pause", "▶": "i-play",
  "🔁": "i-repeat", "🔂": "i-repeat", "↩": "i-undo",
  "🤖": "i-bot", "🧩": "i-layers", "⚖": "i-scale",
  "✍": "i-pen", "🏁": "i-flag", "👤": "i-user", "💡": "i-bulb",
  "📈": "i-trend", "📊": "i-chart", "🖥": "i-monitor", "🛠": "i-wrench",
  "🤔": "i-think", "🧮": "i-calc", "📦": "i-box", "🧾": "i-doc", "🎉": "i-sparkle",
  "↻": "i-repeat", "⤵": "i-import",
  "♻": "i-repeat", "🔍": "i-search", "🧠": "i-cpu",
};

function traceIconFor(text) {
  // 只认**行首** marker（认到的话从显示文本里剥掉，连同后面的变体选择符与空白）；
  // 表里没有的一律原样显示——宁可上屏一个 emoji，也不把内容吃掉。
  const raw = String(text || "");
  const lead = raw.length - raw.replace(/^\s+/, "").length;
  const body = raw.slice(lead);
  for (const mark in TRACE_ICON_IDS) {
    if (!body.startsWith(mark)) continue;
    let cut = mark.length;
    if (body.charCodeAt(cut) === 0xFE0F) cut += 1;          // 变体选择符：⚠️ 的最后一个码点
    while (cut < body.length && /\s/.test(body[cut])) cut += 1;
    return { id: TRACE_ICON_IDS[mark], rest: body.slice(cut) };
  }
  return { id: "", rest: raw };
}

// 界面图标只有一个来源：index.html 的 sprite。往按钮与标签里塞 emoji，等于让系统字体
// 替我们画图标 —— 换一台机器换一套字形，那一处还永远跟旁边的按钮对不齐。
function iconHtml(id, size) {
  const s = size || 13;
  return '<svg class="ui-ico" width="' + s + '" height="' + s + '" aria-hidden="true">'
       + '<use href="#' + id + '"></use></svg>';
}
// 图标 + 文字在同一个控件里：label 走转义，调用方可以传文件名这类外来文本。
function iconLabel(id, label, size) {
  return iconHtml(id, size) + ' ' + escapeHtml(label);
}

function traceIconSvg(id) {
  return '<svg width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" '
       + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
       + '<use href="#' + id + '"></use></svg>';
}

function _traceIconEl(id) {
  const s = document.createElement("span");
  s.className = "tr-ico";
  s.dataset.icon = id;
  s.innerHTML = traceIconSvg(id);
  return s;
}

function applyTraceIcon(row, text) {
  // 原地那条心跳（toolChip）会换文本，图标得跟着换：✍️ 心跳 → 🛠️ 工具调用
  const id = traceIconFor(text).id;
  const old = row.querySelector(".tr-ico");
  if (old && old.dataset.icon === id) return;
  if (old) old.remove();
  if (id) row.insertBefore(_traceIconEl(id), row.firstChild || null);
}

function _traceRow(kind, cls, text, mask) {
  const row = document.createElement("div");
  row.className = ["tr-row", "tr-" + kind].concat(cls || []).join(" ");
  const ico = traceIconFor(text);
  if (ico.id) row.appendChild(_traceIconEl(ico.id));
  const span = document.createElement("span");
  span.className = "tr-text";
  // 文本一律走 textContent（转义不许破），剥掉 marker 之后再遮罩服务器路径
  span.textContent = mask ? mask(ico.rest) : ico.rest;
  row.appendChild(span);
  return row;
}
// ==== [TRACEROW-END] ====

// ==== [HEARTBEAT-BEGIN] 模型心跳的读数（纯函数；tests/frontend/HEARTBEAT.js）====
// 后端每 15s 播一条心跳，可"跑多久了"每秒都在涨。收到一条就对一次表，秒数本地接着走。
// 不这么干界面每 15 秒才动一下，人分不清"在想"还是"死了"；把后端改成每秒一条也不行
// —— 过程流与会话日志会被刷满。所以按秒归前端，字数只用已经收到的那些数，不许编。
const HB_SEC_RX = /生成中\s*(\d+)\s*s/;

function hbAnchorOf(shown, atMs, running) {
  const m = HB_SEC_RX.exec(String(shown || ""));
  // 不是心跳的原地行（🛠️ 工具执行中、⏹ 中止中）→ 不走秒；
  // 历史回放（任务不在跑）→ 只显示当时那一行，不造一个从回放时刻起算的假计时器。
  if (!m || !running) return null;
  return { secs: Number(m[1]), at: atMs };
}

function hbSecs(anchor, nowMs) {
  // 时钟回拨不许显示得比后端更小，更不许出负数
  return anchor.secs + Math.floor(Math.max(0, nowMs - anchor.at) / 1000);
}

function hbThinkLabel(secs, chars) {
  // 心跳并进「思考」那一行的标题，不再单开一行
  return "思考 · 生成中 " + secs + "s｜" + chars + " 字";
}

function hbRewrite(shown, secs) {
  // 兜底那一行（连一个字都没回来时才有）：只改秒数，其余逐字保留
  return String(shown).replace(HB_SEC_RX, "生成中 " + secs + "s");
}
// ==== [HEARTBEAT-END] ====

let hbAnchor = null;
let hbTimer = null;

function _hbStop() {
  if (hbTimer) { clearInterval(hbTimer); hbTimer = null; }
  hbAnchor = null;
}

function _hbDropNotice() {
  // 兜底那一行的唯一使命是"没别处可画时说明还在跑"：思考行一出现它就该让位
  if (hbAnchor && toolChip && toolChip.isConnected) { toolChip.remove(); toolChip = null; }
}

function _hbPaint() {
  // 画在哪：① live 的思考行的标题（正常情况）② 兜底那一行（一个字都还没回来时）。
  // 答复已经在流时不再补一行——那时候文字本身就在动。
  if (thinkRef && thinkRef.box && thinkRef.box.isConnected) {
    _hbDropNotice();
    _thinkSummary(thinkRef, true, hbSecs(hbAnchor, Date.now()));
    return true;
  }
  if (answerRef && answerRef.box && answerRef.box.isConnected) return true;
  const span = toolChip && toolChip.isConnected ? toolChip.querySelector(".tr-text") : null;
  if (!span) return false;
  const next = hbRewrite(span.textContent, hbSecs(hbAnchor, Date.now()));
  if (next !== span.textContent) span.textContent = next;
  return true;
}

function _hbTick() {
  if (!taskRunning || !hbAnchor) { _hbStop(); return; }
  if (!_hbPaint()) _hbStop();
}

function _beat(text) {
  const a = hbAnchorOf(text, Date.now(), taskRunning);
  if (!a) return;
  hbAnchor = a;                                   // 重新对表；表已在走就不重开
  if (!hbTimer) hbTimer = setInterval(_hbTick, 1000);
  if (!_hbPaint()) _setNotice(text);              // 没地方可画，才单开一行兜底
}

function _setNotice(text) {
  const host = ensureTaskProcessHost();
  const body = host.querySelector(".task-process-body");
  if (!toolChip || !toolChip.isConnected) {
    toolChip = _traceRow("tool", ["tr-live"], text, maskServerPaths);
    body.appendChild(toolChip);
  } else {
    // 更新原地那一行时，marker 同样要剥、图标同样要换（否则第二帧起 emoji 又上屏）
    const ico = traceIconFor(text);
    toolChip.querySelector(".tr-text").textContent = maskServerPaths(ico.rest);
    applyTraceIcon(toolChip, text);
  }
  if (chatAutoFollow) queueScroll(false);
}

function _clearToolChip() {
  _hbStop();
  if (toolChip && toolChip.isConnected) toolChip.remove();
  toolChip = null;
}

function _notesBox() {
  // 当前步骤的"业务详情"折叠组：默认收起，展开才看碎碎念（用户定的呈现口径）
  if (notesBox && notesBox.isConnected) return notesBox;
  const host = ensureTaskProcessHost();
  const box = document.createElement("details");
  box.className = "tr-notes";
  const sum = document.createElement("summary");
  sum.textContent = "业务详情";
  const inner = document.createElement("div");
  inner.className = "tr-notes-body";
  box.appendChild(sum);
  box.appendChild(inner);
  host.querySelector(".task-process-body").appendChild(box);
  notesBox = box;
  return box;
}

function _resetNotesBox() {
  notesBox = null;      // 换步骤／换任务：折叠组跟着分段，不许跨步骤混成一坨
}

function appendTaskProcessLine(text, kind) {
  const flat = _flattenEchoes(text);
  const line = flat.text;
  if (/^👤\s*用户[：:]/.test(line.trim())) return;   // 服务端回声：自己的回复气泡已经显示过了
  const d = _traceDecide(kind, line);
  const body = ensureTaskProcessHost().querySelector(".task-process-body");
  if (d.action === "beat") {
    // 模型心跳：不单开一行，把秒数并进「思考」那一行的标题；思考行还没出现时
    // 才临时借一行兜底（连一个字都没回来的那段，最像"死了"）
    _beat(line.trim() + (flat.note ? "（" + flat.note + "）" : ""));
    return;
  }
  if (d.action === "live") {
    _setNotice(line.trim() + (flat.note ? "（" + flat.note + "）" : ""));
    return;
  }
  _clearToolChip();                        // 正式内容开始：把过程提示撤掉
  if (d.action === "notes") {
    const box = _notesBox();
    box.querySelector(".tr-notes-body").appendChild(
      _traceRow("note", [], maskServerPaths(line.trim()), null));
    const n = box.querySelectorAll(".tr-row").length;
    box.querySelector("summary").textContent = "业务详情 " + n + " 条";
    if (chatAutoFollow) queueScroll(false);
    return;
  }
  const cls = d.action === "result" ? ["tr-result-row"].concat(d.cls) : d.cls;
  body.appendChild(_traceRow(_traceKind(kind, line), cls, maskServerPaths(line.trim()), null));
  // 任务输出始终贴底：无条件把过程区拽到最新，并强制外层对话区跟随——
  // 用户要"始终看到最新输出"，不保留"往上翻历史就不跟随"的旧行为。
  body.scrollTop = body.scrollHeight;
  scrollBottom(true);
}

function resetTaskProcess() {
  _resetNotesBox();               // 上一个任务的折叠组不许串到新任务里
  if (taskProcessHost && taskProcessHost.isConnected) {
    taskProcessHost.remove();
    taskProcessHost = null;
  }
  thinkRef = null;
  answerRef = null;
  answerBoxes.length = 0;
  lastTaskSignal = "";      // 上一个任务的人类信号不许串到新任务上
}

// ==== [TASKFLOW-BEGIN] 任务流的流式块：思考折成一份披露、答复留在流里 ====
// 与 [TRACEROW] 同一套形状语言：无头像、无「生成器 · 第N轮」标签、无气泡边框。
// 口径：思考不是"用完就删"，而是**折起来**——生成时可见，一轮结束收成一行可展开的披露；
// 而答复是这一阶段报给人类的输出，收尾后一直留在流里（折叠思考 ≠ 把输出一起折走）。
let thinkRef = null;      // 当前轮思考 {box, text, round}；收尾折起来就清空
let answerRef = null;     // 当前轮正文 {box, text}
const answerBoxes = [];   // 挂着的正文框：新一轮开始时只撤"没收尾的半截话"

function _flowBox(kind) {
  // think 用 <details>：生成时 open 看得见，收尾 open=false 就地变成一份披露
  const box = document.createElement(kind === "think" ? "details" : "div");
  box.className = "tr-row tr-flow tr-" + kind;
  if (kind === "think") {
    box.open = true;
    const sum = document.createElement("summary");
    sum.className = "tr-flow-sum";
    // 行首图标 = 本 agent 的 logo：生成中那帧一直绕，定型后换回静止帧
    sum.innerHTML = '<span class="tr-flow-ico" aria-hidden="true">' + BADGE_LIVE_HTML +
      '<span class="badge-still">' + LOGO_STILL_HTML + '</span></span>' +
      '<span class="tr-flow-sum-text"></span>';
    box.appendChild(sum);
  }
  const text = document.createElement("div");
  text.className = "tr-md";
  box.appendChild(text);
  return { box, text };
}

function _thinkSummary(ref, live, secs) {
  const sum = ref.box.querySelector(".tr-flow-sum");
  if (!sum) return;
  const n = String(ref.text._raw || "").length;
  // 不带轮次：轮次是后端日志的坐标，对看流程的人没有决策价值——
  // 他只关心两件事「它在想吗」「想了多少」。
  // 心跳到了就把"生成中…"换成带秒数的读数；字数是已经收到的那些，不是估的。
  ref.box.classList.toggle("live", !!live);     // 图标跟着换帧：生成中绕、定型停
  const label = !live ? `思考 · ${n} 字`
                      : (secs === undefined ? "思考 · 生成中…" : hbThinkLabel(secs, n));
  const text = sum.querySelector(".tr-flow-sum-text");
  if (text) text.textContent = label; else sum.textContent = label;
}

function _flowAppend(ref, token) {
  // 按 markdown 增量重渲一次即可（模型爱输出表格/粗体/代码）
  ref.text._raw = (ref.text._raw || "") + (token || "");
  try {
    ref.text.innerHTML = window.renderMarkdown(ref.text._raw);
  } catch (e) {
    ref.text.textContent = ref.text._raw;
  }
  // 生成中的思考正文框在 4 行里：自己跟着最新一行滚，不然看见的永远是开头那几行。
  if (ref.box.classList.contains("live")) ref.text.scrollTop = ref.text.scrollHeight;
  // 流式块是流程里最后一个节点：把唯一滚动容器钉在底部就能看到最新一行。
  // 用户往上翻历史时（chatAutoFollow=false）不拽回去，右下角给"回到最新"按钮。
  if (chatAutoFollow) queueScroll(false);
}

// 流式追加 reasoning token。done=true 时收尾：思考折起来、答复定型。
function appendTaskReasoning(token, round, done, channel) {
  const thinking = channel === "thinking";
  if (!thinking) _clearToolChip();   // 模型开始说话：把"正在执行"那条心跳撤掉
  const body = ensureTaskProcessHost().querySelector(".task-process-body");
  let ref = thinking ? thinkRef : answerRef;
  if (!ref || !ref.text.isConnected) {
    if (!thinking) {
      // 只撤没收尾的半截话；收尾过的答复（is-done）不许被下一轮带走
      for (const old of answerBoxes) {
        if (!old.isConnected || old.classList.contains("is-done")) continue;
        old.remove();
      }
      answerBoxes.length = 0;
    }
    ref = _flowBox(thinking ? "think" : "answer");
    ref.round = round;
    body.appendChild(ref.box);
    if (thinking) { thinkRef = ref; _thinkSummary(ref, true); }
    else { answerRef = ref; answerBoxes.push(ref.box); }
  }
  _flowAppend(ref, token);
  if (!done) return;
  if (thinking) {
    _thinkSummary(ref, false);
    ref.box.open = false;             // 折起来，不是删掉
    thinkRef = null;
  } else {
    ref.box.classList.add("is-done");
    answerRef = null;
  }
}
// ==== [TASKFLOW-END] ====

const taskArtifactLines = {};
const taskArtifactSeq = {};

function resetTaskArtifactLines() {
  for (const key in taskArtifactLines) delete taskArtifactLines[key];
  for (const key in taskArtifactSeq) delete taskArtifactSeq[key];
}

function addTaskArtifactLine(a) {
  const filename = a && a.filename;
  if (!filename) return;
  const sid = attachedTaskSid || sessionId || "";
  let url = a.url || `/download/${encodeURIComponent(sid)}/${encodeURIComponent(filename)}`;
  const seen = (taskArtifactSeq[filename] || 0) + 1;
  taskArtifactSeq[filename] = seen;
  if (seen > 1) url += (url.indexOf("?") >= 0 ? "&" : "?") + "v=" + Date.now();

  const size = typeof a.size_bytes === "number" ? `${(a.size_bytes / 1024).toFixed(1)} KB` : "";
  taskArtifactLines[filename] = { url };   // 右栏日志与成果行共用的去重锚点
  // 中间列不再常驻产物卡片：历史文件右栏按步骤列着就够，对话流不被顶来顶去
  appendTaskProcessLine(`📦 已交付 ${filename}${a.label ? " · " + a.label : ""}（右栏可下载）`);
  // 右栏条目：属于哪一步由后端按预设任务流定死（a.step）；老事件才退回当前步
  railItems.push({
    kind: "artifact",
    step: typeof a.step === "number" ? a.step : taskPlan.index,
    step_label: a.step_label || "",
    filename, url, size,
    label: a.label || "",
  });
  renderRail();
}

/* ============================================================
   任务提问卡（取代弹窗，钉在输入框上方）
   ------------------------------------------------------------
   · 位置：输入框上方（composer seat），不是盖住整屏的弹窗；
   · 形态：眉题 + 标题 + 带编号的选项行，每行右边自带「输入你的答案」；
   · 交互：点选项＝立即提交；在自带的框里写点什么＋Enter＝把这句话原样交给任务
     （任务侧过语义分诊：是改要求、还是提问，由模型读）；
   · 页脚：「跳过」= 空回答（不替人选），底部主输入框始终可用，写什么都行；
   · 收起/重开：收起只是离开输入框位置，对话列里的那条状态行能把卡片带回来，
     和「工具调用行重新打开面板」同一个意思。
   ============================================================ */
// ==== [QCARD-BEGIN] 任务提问卡（node 切片测试直接验证这一段的交互）====
let questionCard = null;       // { prompt, options, skill, cpId } 当前这一问

function questionCardHost() {
  return $("taskQuestionHost");
}

function ensureQuestionCardHost() {
  let host = questionCardHost();
  if (host) return host;
  const bar = $("inputBar");
  if (!bar || !bar.parentNode) return null;
  host = document.createElement("div");
  host.id = "taskQuestionHost";
  host.className = "task-qcard-host hidden";
  bar.parentNode.insertBefore(host, bar);      // 紧贴输入框上方
  return host;
}

function questionCardRowLabel(opt) {
  // 推荐项放第一，标签末尾标「（推荐）」；这里只负责把编号排整齐
  const label = opt && opt.label != null ? String(opt.label) : String((opt || {}).value || "");
  const desc = (opt && opt.description) ? String(opt.description) : "";
  return { label, desc };
}

function renderTaskQuestionCard(prompt, options, skill) {
  const host = ensureQuestionCardHost();
  if (!host) return;
  _clearToolChip();   // 轮到人类：工具阶段结束，瞬时提示不留
  questionCard = { prompt: String(prompt || ""), options: (options || []).slice(), skill: skill || "", cpId: lastCpId };
  host.textContent = "";
  host.classList.remove("hidden", "collapsed");

  const card = document.createElement("section");
  card.className = "task-qcard";
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", "任务需要你的回答");

  card.appendChild(taskQCardHead());

  const title = document.createElement("div");
  title.className = "task-qcard-title md-content";
  title.innerHTML = renderMarkdown(questionCard.prompt);
  card.appendChild(title);

  // 选项行：编号 + 标签 + 说明。**点一项就是作答**（单选点一下即前进）
  const list = document.createElement("div");
  list.className = "task-qcard-options";
  questionCard.options.forEach((opt, i) => list.appendChild(taskQCardOptionRow(opt, i)));
  card.appendChild(list);

  const customPart = taskQCardCustomRow();
  card.appendChild(customPart.customRow);
  card.appendChild(taskQCardFoot());

  host.appendChild(card);
  // 追问在对话列留一条状态行：卡片被收起后，点它就能拿回来
  if (skill) {
    const s = document.createElement("div");
    s.className = "task-qcard-skill";
    s.textContent = "（可加载技能：" + skill + "）";
    host.appendChild(s);
  }
  // 自定义作答框在没有倒计时时自动聚焦：人一看到卡片就能直接打字回答
  try { customPart.custom.focus(); } catch (e) { /* 测试假 DOM 没有真焦点，忽略 */ }
  scrollBottom(true);
}

// 卡片头：一句"需要你的回答" + 收起按钮（问还在，对话列里点一下能拿回来）
function taskQCardHead() {
  const head = document.createElement("header");
  head.className = "task-qcard-head";
  const eyebrow = document.createElement("div");
  eyebrow.className = "task-qcard-eyebrow";
  eyebrow.textContent = "需要你的回答";
  const fold = document.createElement("button");
  fold.type = "button";
  fold.className = "task-qcard-fold";
  fold.textContent = "收起";
  fold.title = "先收起这张卡（问还在，对话列里点一下就能拿回来）";
  fold.addEventListener("click", () => collapseQuestionCard());
  head.appendChild(eyebrow);
  head.appendChild(fold);
  return head;
}

// 一个选项 = 一行按钮：编号给人对照「1」「2」，说明文字可有可无
function taskQCardOptionRow(opt, i) {
  const { label, desc } = questionCardRowLabel(opt);
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "task-qcard-option";
  btn.setAttribute("role", "radio");
  btn.setAttribute("aria-checked", "false");
  const num = document.createElement("span");
  num.className = "task-qcard-num";
  num.textContent = String(i + 1);           // 编号＝人能直接看见「1」「2」对应哪一项
  const copy = document.createElement("span");
  copy.className = "task-qcard-copy";
  const line = document.createElement("span");
  line.className = "task-qcard-line";
  const lab = document.createElement("span");
  lab.className = "task-qcard-label";
  lab.textContent = label;
  line.appendChild(lab);
  if (desc) {
    const d = document.createElement("span");
    d.className = "task-qcard-desc";
    d.textContent = desc;
    line.appendChild(d);
  }
  copy.appendChild(line);
  btn.appendChild(num);
  btn.appendChild(copy);
  btn.addEventListener("click", () => answerQuestionCard(opt.value, { option: true }));
  return btn;
}

// 自定义作答是**独立一行**（✎ + 输入你的答案），不是塞在每个选项里。
// 选项与自定义二选一：只要在这行写了东西，就按写的内容作答，不受选项影响。
function taskQCardCustomRow() {
  const customRow = document.createElement("div");
  customRow.className = "task-qcard-custom";
  const editIcon = document.createElement("span");
  editIcon.className = "task-qcard-num task-qcard-num-edit";
  editIcon.innerHTML = iconHtml("i-pen", 12);
  editIcon.setAttribute("aria-hidden", "true");
  const custom = document.createElement("input");
  custom.type = "text";
  custom.className = "task-qcard-input";
  custom.placeholder = "输入你的答案";
  custom.autocomplete = "off";
  custom.addEventListener("input", () => {
    customRow.classList.toggle("active", String(custom.value || "").trim() !== "");
  });
  custom.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      const t = String(custom.value || "").trim();
      if (t) answerQuestionCard(t, { custom: true });   // 写了什么就交什么（任务侧过语义分诊）
      else custom.focus();                              // 空回车不算回答：把人请回输入框
    }
  });
  customRow.appendChild(editIcon);
  customRow.appendChild(custom);
  return { customRow, custom };
}

// 卡片脚：跳过（空回答，不替人做主也不拒答）+ 停止运行 + 一句"还有别的路可走"的提示。
// 两个次要按钮刻意用次要样式，别抢选项的位置。
function taskQCardFoot() {
  const foot = document.createElement("footer");
  foot.className = "task-qcard-foot";
  const skip = document.createElement("button");
  skip.type = "button";
  skip.className = "task-qcard-skip";
  skip.textContent = "跳过";                   // 空回答：不替人做主，也不拒答
  skip.title = "跳过这一问（等于没回答）";
  skip.addEventListener("click", () => answerQuestionCard("", { skip: true }));
  const hint = document.createElement("span");
  hint.className = "task-qcard-hint";
  hint.textContent = "点一项直接作答；也可以在上面写一句要求或问题，或直接用下面输入框";
  const stop = document.createElement("button");
  stop.type = "button";
  stop.className = "task-qcard-skip";       // 次要按钮的样式，别抢选项的位置
  stop.innerHTML = iconLabel("i-stop", "停止这次运行");
  stop.title = "放弃这一轮（已交付的版本保持不变）";
  stop.addEventListener("click", async () => {
    if (!taskWaiting) return;
    await abortTask();
    markChoiceModalAborting();               // 中止已请求（app.js 里定义在卡片段之外）
  });
  foot.appendChild(skip);
  foot.appendChild(stop);
  foot.appendChild(hint);
  return foot;
}

function maybeShowChoiceChip() {
  // 卡片收起后，在对话列留一枚重开入口（见 showQuestionChip）。
  if (questionCard && questionCardHost() && questionCardHost().classList.contains("collapsed")) {
    showQuestionChip();
  }
}

function showQuestionChip() {
  if (!questionCard || $("questionReopen")) return;
  const chip = document.createElement("button");
  chip.type = "button";
  chip.id = "questionReopen";
  chip.className = "task-qcard-chip";
  chip.innerHTML = iconLabel("i-help", "还有一问没答：展开问题卡片");
  chip.addEventListener("click", () => expandQuestionCard());
  $("chatInner").appendChild(chip);
  scrollBottom(true);
}

function clearQuestionChip() {
  const chip = $("questionReopen");
  if (chip) chip.remove();
}

function collapseQuestionCard() {
  const host = questionCardHost();
  if (host) host.classList.add("collapsed");
  showQuestionChip();
}

function expandQuestionCard() {
  const host = questionCardHost();
  if (host) host.classList.remove("collapsed");
  clearQuestionChip();
}

// 收尾：这一问答完了（或被中止了）——卡片与重开入口都撤掉，questionCard 清空
function closeQuestionCard() {
  questionCard = null;
  clearQuestionChip();
  const host = questionCardHost();
  if (host) {
    host.classList.add("hidden", "collapsed");
    host.textContent = "";
  }
}

async function answerQuestionCard(raw, opts) {
  if (!taskWaiting) return;
  const text = String(raw == null ? "" : raw);
  const host = questionCardHost();
  if (host) {
    host.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
  }
  questionCard = null;
  clearQuestionChip();
  // 本次回答原样播到时间线：刷新后回放也能看见当时选了什么/说了什么
  if (!opts || !opts.skip) addTaskProgress(`👤 用户：${text}`, "human");
  await submitTaskResponse(text);
}
// ==== [QCARD-END] ====

function addTaskCheckpoint(prompt, skill, mode, options, fields, guide, multiGuide, cp) {
  const isForm = mode === "form" && fields && fields.length;
  const isGuide = mode === "guide" && guide && Array.isArray(guide.fields) && guide.fields.length;
  const isMultiGuide = mode === "multi_guide" && multiGuide && Array.isArray(multiGuide.pages) && multiGuide.pages.length;

  // 选项类提问（"接受这一版吗 / 复用哪次会话"）：**不弹窗**，占住输入框上方的小卡片
  // ——标题 + 带编号的选项行 + 每行自带输入框 + 页脚（跳过），底部原输入框始终能用。
  // 弹窗的毛病：它盖住整屏、主输入框还被锁着，人只能点一项，
  // 模型想一下又把同一个弹窗弹回来——多轮合作里根本说不上第二句。
  if (mode === "choice" && options && options.length) {
    renderTaskQuestionCard(prompt, options, skill);
    return;
  }

  // 表单/指引/多页指引 -> 主列临时按钮（右栏入口由 pushRailInput 登记）
  if (isForm || isGuide || isMultiGuide) {
    // 主列：临时按钮，会被后续流式输出顶出去（不常驻最下方）
    const box = document.createElement("div");
    box.className = "task-checkpoint task-checkpoint-transient";
    const label = isMultiGuide ? "需要你填写参数（共 " + multiGuide.pages.length + " 页）"
                  : isGuide ? "需要你按指引填写参数" : "需要你填写参数";
    box.innerHTML = `
      <div class="task-checkpoint-label">${iconHtml("i-pause")} ${label}</div>
      <div class="task-checkpoint-prompt md-content">${renderMarkdown(prompt)}</div>
      <button class="task-input-open-btn" type="button">${iconLabel("i-clipboard", "填写参数")}</button>
    `;
    $("chatInner").appendChild(box);
    lastCheckpointBox = box;
    // 任务过程容器应在「需要你填写参数」之下：若已存在，把它移到按钮之后
    if (taskProcessHost && taskProcessHost.isConnected) {
      box.after(taskProcessHost);
    }
    scrollBottom(true);   // 需要你填参数：强制拽到最新，保证看到
    box.querySelector(".task-input-open-btn").addEventListener("click", () => {
      // cp 一起带上：关掉弹窗再点这里，要认回**同一张**表单（接着上次填的值）
      openCheckpointForm({ cp, prompt, fields,
                           guide: isGuide ? guide : null,
                           multiGuide: isMultiGuide ? multiGuide : null });
    });
    return;
  }

  const box = document.createElement("div");
  box.className = "task-checkpoint";
  let html = `
    <div class="task-checkpoint-label">${iconHtml("i-pause")} 需要你的响应</div>
    <div class="task-checkpoint-prompt md-content">${renderMarkdown(prompt)}</div>
  `;
  if (mode === "choice" && options && options.length) {
    const buttons = options.map((opt, i) => `
      <button class="task-choice-btn" type="button"
              data-value="${escapeHtml(opt.value)}" data-idx="${i}">
        ${escapeHtml(opt.label)}
      </button>`).join("");
    html += `<div class="task-checkpoint-options">${buttons}</div>`;
  } else {
    html += `<div class="task-checkpoint-hint">请在下方输入框中输入…</div>`;
  }
  if (skill) html += `<div class="task-checkpoint-skill">（可加载技能：${escapeHtml(skill)}）</div>`;
  box.innerHTML = html;
  // 提问与表单是"交互面"，留在主列；纯过程日志才去右栏。
  $("chatInner").appendChild(box);
  lastCheckpointBox = box;
  scrollBottom(true);   // 需要你响应：强制拽到最新，保证看到

  if (mode === "choice" && options && options.length) {
    box.querySelectorAll(".task-choice-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!taskWaiting) return;
        const value = btn.dataset.value;
        box.querySelectorAll(".task-choice-btn").forEach((b) => {
          b.disabled = true;
          if (b === btn) b.classList.add("selected");
        });
        await submitTaskResponse(value);
      });
    });
  }
}

// 提问卡的收尾/收起（选项类检查点）：卡片与重开入口都不许在答完后继续留着，
// 否则按 F5 回放时看着像"还有个没答的问题在等"。
function clearChoiceChip() {
  clearQuestionChip();
}

function closeChoiceOverlay() {
  closeQuestionCard();
}

// 中止已经点过了：提问卡与重开入口都不该再逼人选一项
// （刷新页面、第二个标签页、事件回放都会走到这里）
function markChoiceModalAborting() {
  const host = questionCardHost();
  if (host && !host.classList.contains("hidden")) {
    host.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
    const hint = host.querySelector(".task-qcard-hint");
    if (hint) hint.textContent = "中止已请求：任务会在下一步停下，不用再答";
  }
  const chip = $("questionReopen");
  if (chip) {
    chip.disabled = true;
    chip.textContent = "中止中…";
  }
}

// [INPUTMODAL-BEGIN]
// ==== 任务输入弹窗 ====
// 表单不再内联进对话列，而是独立弹窗：不受主页面限制，可滚动，字段再多也不挤。
//
// 关窗 ≠ 提交：✕ 若等价于"按当前已填值提交（留空用默认）"，
// 于是点开看一眼再随手关掉，任务就带着一整套默认参数往下跑、在下一步炸掉。
// 检查点在任务侧本来就是一直阻塞等着的（ctx._checkpoint_event.wait()），界面没有理由
// 替用户作答：✕ 只收起弹窗，任务继续挂在同一个检查点上；表单留在 DOM 里，再点
// 「📋 填写参数」原样接上（填了一半的值、翻到第几页都还在）。真想用默认值有两条明路：
// 表单里的「提交参数」（留空即默认）、右栏的「⏩ 全部用默认值」。
function openTaskInputModal(prompt, fields, cp) {
  const modal = $("taskInputModal");
  if (!modal) return;
  if (resumeTaskInputModal(modal, cp)) return;   // 同一个检查点：接着上次那张表单填
  dropTaskInputChrome(modal);
  // 多页向导会把标题行改成"第 x / 8 页…"并隐藏 prompt 区：这里复位
  $("taskInputModalTitle").textContent = "填写任务参数";
  const submit0 = $("taskInputSubmitBtn"); if (submit0) submit0.style.display = "";
  const close0 = $("taskInputCloseBtn"); if (close0) close0.style.display = "";
  const promptEl = $("taskInputPrompt");
  promptEl.style.display = "";
  promptEl.innerHTML = renderMarkdown(prompt);
  const form = $("taskInputForm");
  form.innerHTML = "";
  for (const f of fields) form.appendChild(buildFormField(f));
  resetTaskInputShell(false);
  const submitBtn = $("taskInputSubmitBtn");
  submitBtn.disabled = false;
  submitBtn.textContent = "提交参数";

  const send = async () => {
    if (!taskWaiting) return;
    const ok = await submitTaskForm(modal, fields, submitBtn);
    if (!ok) return;                    // 没送出去就留在窗里，别假装答完了
    clearTaskInputBinding();
    closeTaskInputModal();
  };
  submitBtn.onclick = send;
  form.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); send(); }
  };
  // ✕ = 收起，不提交：任务继续等你，下次点「填写参数」接着填
  $("taskInputCloseBtn").onclick = dismissTaskInputModal;

  bindTaskInputForm(modal, cp);

  const first = form.querySelector(".task-form-input:not(.task-form-file-picker)");
  if (first && first.focus) first.focus();

  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
}
// [INPUTMODAL-END]

// 指引弹窗：说明文字 → 配图 → 字段，复用任务输入弹窗的骨架与提交通道。
// 配图由任务先把原图拷进会话 outputs/guide_img/，前端走 /guide_img/{sid}/{name} 引用
// （子目录不混进产物清单）；
// 图注与说明文字全部走 textContent，延续渲染路径不写 innerHTML 的注入纪律。
function openTaskGuideModal(guide, cp) {
  const modal = $("taskInputModal");
  if (!modal) return;
  if (resumeTaskInputModal(modal, cp)) return;
  dropTaskInputChrome(modal);
  const norm = normalizeGuide(guide);

  $("taskInputModalTitle").textContent = "填写任务参数";
  const promptEl = $("taskInputPrompt");
  promptEl.style.display = "";
  promptEl.innerHTML = renderMarkdown(
    (norm.title ? `## ${norm.title}\n\n` : "") + (norm.intro || ""));
  if (norm.images.length) {
    const sid = attachedTaskSid || sessionId;
    const imgHost = document.createElement("div");
    imgHost.className = "task-guide-images";
    for (const im of norm.images) {
      const fig = document.createElement("figure");
      fig.className = "task-guide-figure";
      const img = document.createElement("img");
      img.src = `/guide_img/${encodeURIComponent(sid)}/${encodeURIComponent(im.name)}`;
      img.alt = im.caption || im.name;
      fig.appendChild(img);
      if (im.caption) {
        const cap = document.createElement("figcaption");
        cap.textContent = im.caption;
        fig.appendChild(cap);
      }
      imgHost.appendChild(fig);
    }
    promptEl.appendChild(imgHost);
  }

  const form = $("taskInputForm");
  form.innerHTML = "";
  for (const f of norm.fields) form.appendChild(buildFormField(f, true));
  resetTaskInputShell(false);
  const submitBtn = $("taskInputSubmitBtn");
  submitBtn.disabled = false;
  submitBtn.textContent = "提交参数";

  const send = async () => {
    if (!taskWaiting) return;
    const ok = await submitTaskForm(modal, norm.fields, submitBtn);
    if (!ok) return;
    clearTaskInputBinding();
    closeTaskInputModal();
  };
  submitBtn.onclick = send;
  form.onkeydown = (e) => {
    if (e.key === "Enter") { e.preventDefault(); send(); }
  };
  // ✕ = 收起，不提交：任务继续等你，下次点「填写参数」接着填
  $("taskInputCloseBtn").onclick = dismissTaskInputModal;

  bindTaskInputForm(modal, cp);

  const first = form.querySelector(".task-form-input:not(.task-form-file-picker)");
  if (first && first.focus) first.focus();

  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
}

// 多页指引弹窗：所有页面字段一次渲染，用页签 + 上下页切换，统一提交
// multiGuide 结构：{ title: "...", pages: [{ title, prompt, guide }, ...] }
function openTaskMultiGuideModal(multiGuide, cp) {
  const modal = $("taskInputModal");
  if (!modal) return;
  if (resumeTaskInputModal(modal, cp)) return;
  dropTaskInputChrome(modal);

  const sid = attachedTaskSid || sessionId;
  const pages = multiGuide.pages || [];

  // form 区：所有页面的字段都渲染进去，用 data-page 标记，CSS 控制显示
  const form = $("taskInputForm");
  form.innerHTML = "";

  // 收集所有字段（按页面分组，便于提交时一次性收集）
  const allFields = [];

  for (let i = 0; i < pages.length; i++) {
    const page = pages[i];
    const guide = page.guide || {};
    const norm = normalizeGuide(guide);
    const pageFields = norm.fields || [];
    const hasImages = norm.images && norm.images.length;

    // 每个页面的容器
    const pageWrap = document.createElement("div");
    pageWrap.className = "task-guide-page";
    pageWrap.dataset.page = String(i);
    pageWrap.style.display = (i === 0) ? "" : "none";
    renderGuidePageBody(pageWrap, guide, norm, pageFields, hasImages, allFields, sid);
    form.appendChild(pageWrap);
  }

  const pager = createGuidePager(modal, form, pages);

  // 「导入 input_data.py」：手改一份文件比在 8 页里翻来覆去改快得多。
  // 文件先走既有上传通道进会话 uploads/，再由后端解析成「字段→文本」填回这张表单；
  // 表单只是导入的落点，落盘仍然走契约校验那一条道。
  mountInputDataImport(pager.nav, modal, () => pager.go(0));

  pager.go(0);     // 初始化：第 1 页
  wireGuideSubmit(modal, form, allFields);

  bindTaskInputForm(modal, cp);

  const first = form.querySelector(".task-form-input:not(.task-form-file-picker)");
  if (first && first.focus) first.focus();

  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
}

// 多页向导的翻页。所有页的字段一开始就都在 DOM 里（翻走只是 display:none），
// 填了一半的值不能因为翻页丢掉；页码信息直接占用弹窗标题行，不再单独一行。
function createGuidePager(modal, form, pages) {
  let current = 0;
  const promptEl = $("taskInputPrompt");

  function renderPrompt(pageIdx) {
    const page = pages[pageIdx];
    $("taskInputModalTitle").textContent =
      `第 ${pageIdx + 1} / ${pages.length} 页 — ${page.title || ""}`;
    promptEl.style.display = "none";
  }

  const nav = document.createElement("div");
  nav.className = "task-guide-nav task-guide-nav-title";
  const prevBtn = document.createElement("button");
  prevBtn.type = "button";
  prevBtn.className = "task-guide-nav-btn";
  prevBtn.innerHTML = iconLabel("i-chev-left", "上一页");
  const nextBtn = document.createElement("button");
  nextBtn.type = "button";
  nextBtn.className = "task-guide-nav-btn";
  nextBtn.innerHTML = iconLabel("i-chev-right", "下一页");
  nav.appendChild(prevBtn);
  nav.appendChild(nextBtn);

  // 挂进标题行：h2 与 ✕ 之间（h2 flex:1，按钮自然贴到右侧）
  const header = modal.querySelector(".modal-header");
  if (header) header.insertBefore(nav, $("taskInputCloseBtn"));

  function go(newIdx) {
    if (newIdx < 0 || newIdx >= pages.length) return;
    const oldWrap = form.querySelector(`.task-guide-page[data-page="${current}"]`);
    if (oldWrap) oldWrap.style.display = "none";
    current = newIdx;
    const newWrap = form.querySelector(`.task-guide-page[data-page="${current}"]`);
    if (newWrap) newWrap.style.display = "";
    renderPrompt(current);
    prevBtn.disabled = (current === 0);
    nextBtn.disabled = (current === pages.length - 1);
    // 焦点跟着页走：翻到新页就能直接打字
    const first = newWrap ? newWrap.querySelector(".task-form-input:not(.task-form-file-picker)") : null;
    if (first && first.focus) first.focus();
  }

  prevBtn.onclick = () => go(current - 1);
  nextBtn.onclick = () => go(current + 1);
  return { go, nav };
}

// 提交整张多页表单：Enter 直接交；✕ 只是收起（任务继续等人，下次接着填）。
function wireGuideSubmit(modal, form, allFields) {
  resetTaskInputShell(false);
  const submitBtn = $("taskInputSubmitBtn");
  submitBtn.disabled = false;
  submitBtn.textContent = "提交全部参数";

  const send = async () => {
    if (!taskWaiting) return;
    // 收集所有页面的值（allFields 包含所有页面的字段）
    const ok = await submitTaskForm(modal, allFields, submitBtn);
    if (!ok) return;
    clearTaskInputBinding();
    closeTaskInputModal();
  };
  submitBtn.onclick = send;
  form.onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  };
  // ✕ = 收起，不提交：任务继续等你，下次点「填写参数」接着填（当前页也还在）
  $("taskInputCloseBtn").onclick = dismissTaskInputModal;
}
// ==== [GUIDE-BEGIN] 多页向导的布局规则（纯函数，tests/frontend/GUIDE.js）====
// 从 openTaskMultiGuideModal 里拆出来的四条规则。它们都是
// "任务作者写在 flow 里、前端照着解释"的约定，解释错了页面不会报错，
// 只会安静地把图配错字段、把该填的字段藏起来——所以必须能断言。
function guideImageSrc(sid, image) {
  // 引导图的 URL 契约：`/guide_img/<会话 id>/<图名>`，两段都要转义
  //（会话 id 与图名都来自服务端/任务作者，不转义就可能拼出别的 routes）。
  return `/guide_img/${encodeURIComponent(sid || "")}/${encodeURIComponent(image || "")}`;
}

function guideToggleDefaults(pageFields) {
  // 带 `group_toggle` 的字段是"类型选择器"；每组未选时默认 `type1`。
  const out = {};
  for (const f of (pageFields || [])) {
    if (f && f.group_toggle) out[f.group_toggle] = f.default || "type1";
  }
  return out;
}

function groupGuideMappings(imageFieldsMap) {
  // 按 `type_group` 把映射分行：分了组的按组管理，没分组的照直渲染。
  const typeGroups = {};
  const regularMappings = [];
  const map = imageFieldsMap || [];
  for (let i = 0; i < map.length; i++) {
    const m = map[i];
    if (m && m.type_group) {
      const gn = m.type_group;
      if (!typeGroups[gn]) typeGroups[gn] = [];
      typeGroups[gn].push(i);
    } else {
      regularMappings.push(i);
    }
  }
  return { typeGroups, regularMappings };
}

function guideRowVisible(mapping, toggleValues) {
  // 一行的显隐：没分组的一直显示；分了组的只有 type_value 命中当前选择才显示。
  if (!mapping || !mapping.type_group) return true;
  const selected = (toggleValues || {})[mapping.type_group] || "type1";
  return mapping.type_value === selected;
}
// ==== [GUIDE-END] ====

// 一张引导图（含说明文字）。上下布局、左右布局、旧布局三处原本是三份一样的代码，
// 改一处漏两处的典型形状——现在只剩这一处。
function guideFigure(name, caption, src) {
  const fig = document.createElement("figure");
  fig.className = "task-guide-figure";
  const img = document.createElement("img");
  img.src = src;
  img.alt = caption || name;          // 没说明就用图名，alt 不许空着
  fig.appendChild(img);
  if (caption) {
    const cap = document.createElement("figcaption");
    cap.textContent = caption;
    fig.appendChild(cap);
  }
  return fig;
}

// 一行里的字段：按 `mapping.fields` 的键去本页字段表里找，找不到的静默跳过
//（任务作者写错键名时，宁可少画一行也不要把 undefined 塞进表单）。
function guideFieldRows(fieldKeys, panel, pageFields, usedFieldKeys) {
  for (const key of (fieldKeys || [])) {
    const def = (pageFields || []).find((f) => f.key === key);
    if (!def) continue;
    panel.appendChild(buildFormField(def, true));
    if (usedFieldKeys) usedFieldKeys.add(key);
  }
}

// 一行 = 一张图 + 它对应的字段。`sidegirder.png` 那张必须上下排（图在字段上方），
// 其余左右排。
function renderGuideImageRow(mapping, parent, sid, pageFields, usedFieldKeys) {
  const rowContainer = document.createElement("div");
  rowContainer.className = "task-guide-image-row";
  if (mapping.type_group) {
    rowContainer.dataset.typeGroup = mapping.type_group;
    rowContainer.dataset.typeValue = mapping.type_value;
  }
  const isVertical = mapping.layout === "vertical" || mapping.image === "sidegirder.png";
  const src = guideImageSrc(sid, mapping.image);

  if (isVertical) {
    rowContainer.classList.add("task-guide-row-vertical");
    const imagePanel = document.createElement("div");
    imagePanel.className = "task-guide-image-panel";
    imagePanel.appendChild(guideFigure(mapping.image, mapping.caption, src));
    rowContainer.appendChild(imagePanel);
    const fieldsPanel = document.createElement("div");
    fieldsPanel.className = "task-guide-fields-panel";
    guideFieldRows(mapping.fields, fieldsPanel, pageFields, usedFieldKeys);
    rowContainer.appendChild(fieldsPanel);
  } else {
    rowContainer.classList.add("task-guide-row-horizontal");
    const leftPanel = document.createElement("div");
    leftPanel.className = "task-guide-images";
    leftPanel.appendChild(guideFigure(mapping.image, mapping.caption, src));
    rowContainer.appendChild(leftPanel);
    const rightPanel = document.createElement("div");
    rightPanel.className = "task-guide-fields-panel";
    guideFieldRows(mapping.fields, rightPanel, pageFields, usedFieldKeys);
    rowContainer.appendChild(rightPanel);
  }
  parent.appendChild(rowContainer);
  return rowContainer;
}

// 一页向导的正文：三种布局按 `image_fields_map` → 旧 `images` → 纯字段 依次选路。
// 刻意保持"选路"这件事一眼可读，具体渲染都在上面的小函数里。
// 新布局：按 `image_fields_map` 一行一图配一组字段；带 `type_group` 的行按类型选择器显隐。
// 没有图片对应的字段最后统一补在页尾——宁可多列一行，也不让作者写的字段凭空消失。
function renderGuideMapLayout(pageWrap, imageFieldsMap, pageFields, allFields, sid) {
    // 新布局：按 image_fields_map 渲染
    const usedFieldKeys = new Set();
    const toggleSelectors = pageFields.filter((f) => f.group_toggle);
    const toggleValues = guideToggleDefaults(pageFields);   // { group_name: default_value }

    // 类型选择器放最前面
    const toggleContainer = document.createElement("div");
    toggleContainer.className = "task-guide-type-toggles";
    for (const sel of toggleSelectors) {
      toggleContainer.appendChild(buildFormField(sel, true));
      usedFieldKeys.add(sel.key);
    }
    if (toggleContainer.children.length > 0) pageWrap.appendChild(toggleContainer);

    const { typeGroups, regularMappings } = groupGuideMappings(imageFieldsMap);

    // 按 type_group 的当前值显示/隐藏对应的行
    function updateTypeGroupRows() {
      for (const [gn, indices] of Object.entries(typeGroups)) {
        for (const idx of indices) {
          const mapping = imageFieldsMap[idx];
          const rowEl = pageWrap.querySelector(
            `.task-guide-image-row[data-type-group="${gn}"][data-type-value="${mapping.type_value}"]`);
          if (rowEl) rowEl.style.display = guideRowVisible(mapping, toggleValues) ? "" : "none";
        }
      }
    }

    for (const indices of Object.values(typeGroups)) {
      for (const idx of indices) {
        renderGuideImageRow(imageFieldsMap[idx], pageWrap, sid, pageFields, usedFieldKeys);
      }
    }
    for (const idx of regularMappings) {
      renderGuideImageRow(imageFieldsMap[idx], pageWrap, sid, pageFields, usedFieldKeys);
    }
    updateTypeGroupRows();

    // 类型选择器切换时更新显隐（选择器由 buildFormField 建，50ms 后才能查到）
    for (const sel of toggleSelectors) {
      setTimeout(() => {
        const selEl = pageWrap.querySelector(`select[data-key="${sel.key}"]`);
        if (!selEl) return;
        selEl.addEventListener("change", (e) => {
          toggleValues[sel.group_toggle] = e.target.value;
          updateTypeGroupRows();
        });
      }, 50);
    }

    // 没有对应图片的字段放最后（排除类型选择器本身）
    const remainingFields = pageFields.filter((f) => !usedFieldKeys.has(f.key));
    if (remainingFields.length > 0) {
      const extraPanel = document.createElement("div");
      extraPanel.className = "task-guide-extra-fields";
      for (const f of remainingFields) extraPanel.appendChild(buildFormField(f, true));
      pageWrap.appendChild(extraPanel);
    }
    allFields.push(...pageFields);
}

function renderGuidePageBody(pageWrap, guide, norm, pageFields, hasImages, allFields, sid) {
  const imageFieldsMap = guide.image_fields_map;

  if (Array.isArray(imageFieldsMap) && imageFieldsMap.length > 0) {
    renderGuideMapLayout(pageWrap, imageFieldsMap, pageFields, allFields, sid);
  } else if (hasImages) {
    // 旧布局：有配图时用左右布局容器（向后兼容）
    const split = document.createElement("div");
    split.className = "task-guide-split";

    const leftPanel = document.createElement("div");
    leftPanel.className = "task-guide-images";
    for (const im of norm.images) {
      leftPanel.appendChild(guideFigure(im.name, im.caption, guideImageSrc(sid, im.name)));
    }
    split.appendChild(leftPanel);

    const rightPanel = document.createElement("div");
    rightPanel.className = "task-input-form";
    for (const f of pageFields) {
      rightPanel.appendChild(buildFormField(f, true));
      allFields.push(f);
    }
    split.appendChild(rightPanel);
    pageWrap.appendChild(split);
  } else {
    // 无配图时直接渲染字段
    for (const f of pageFields) {
      pageWrap.appendChild(buildFormField(f, true));
      allFields.push(f);
    }
  }
}


// 「导入 input_data.py」按钮：挂在多页表单的标题行导航里。
// 为什么不在浏览器里解析 .py：那份文件的语法（`7685 + 2100`、19 键 side_girder 字典、
// 元组表带注释）由**正在跑的那个任务自己那一套**认法解析（它 form_module 里的解析端）；
// 前端再写一套 JS 解析就是第二套真值，两边迟早分叉。
function mountInputDataImport(nav, modal, gotoFirst) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "task-guide-nav-btn task-import-btn";
  btn.innerHTML = iconLabel("i-import", "导入 input_data.py");
  btn.title = "选一份编辑好的 input_data.py：解析后实时填到各页表单上，核对后再改要改的数值，最后统一提交";
  const file = document.createElement("input");
  file.type = "file";
  file.accept = ".py";
  file.className = "task-import-file";
  file.style.display = "none";
  nav.appendChild(btn);
  nav.appendChild(file);

  btn.onclick = () => {
    if (!taskWaiting) {
      toast("任务现在不在等参数：导入只在「填参数」这一步可用", { kind: "info" });
      return;
    }
    file.click();
  };

  file.onchange = async () => {
    const f = (file.files && file.files[0]) || null;
    if (!f) return;
    const sid = attachedTaskSid || sessionId;
    btn.disabled = true;
    btn.textContent = "解析中…";
    let result = null;
    const up = await uploadFile(f, f.name, sid);
    if (up && up.filename) {
      try {
        const r = await fetch(`/api/task/${encodeURIComponent(sid)}/import_input_data`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: up.filename }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        result = data;
      } catch (e) {
        toast(`导入 ${f.name} 失败：${e.message}`, { kind: "error" });
      }
    }
    if (result && result.values) {
      // 重导一次：上一次的高亮要跟着清，否则"哪些值来自文件"就分不清了
      modal.querySelectorAll(".task-row-imported")
        .forEach((el) => el.classList.remove("task-row-imported"));
      const res = applyImportedValues(modal, result.values);
      appendTaskProcessLine(`⤵ 已导入 ${result.filename}：${res.applied.length} 个字段填进表单，核对后可提交`);
      for (const n of (result.notes || [])) appendTaskProcessLine("   " + n);
      if (res.skipped.length) {
        appendTaskProcessLine("   ⚠️ 这几栏没有回填："
          + res.skipped.map((s) => `${s.key}（${s.reason}）`).join("、"));
      }
      const note = modal.querySelector(".task-form-note");
      if (note) note.textContent = `已按 ${result.filename} 填好表单（高亮行）：核对后提交`;
      if (typeof gotoFirst === "function") gotoFirst();   // 跳回第一页，让人看见变化
      btn.innerHTML = iconLabel("i-import", `已导入 ${result.filename}`);
    } else {
      btn.innerHTML = iconLabel("i-import", "导入 input_data.py");
    }
    btn.disabled = false;
    file.value = "";          // 同一份文件再选一次也要触发（改完重导是常态）
  };
}

// [INPUTSHELL-BEGIN]
// 这张表单属于哪个检查点。关窗不提交之后，重开要能接着填，所以按「会话 + cp」认领：
// 会话 id 也进 key，是因为 cp 序号每个 run 都从 0 数起，光比 cp 会把新任务的第 0 问
// 认成上一条任务那张早该作废的表单。
function taskFormKey(cp) {
  const sid = attachedTaskSid || sessionId || "";
  return sid + "|" + (cp == null ? "" : String(cp));
}

function bindTaskInputForm(modal, cp) {
  if (!modal) return;
  // 没有 cp 就不认领（老事件/手工调用）：宁可下次重画，也别把哪一问错认成这一问
  if (cp == null) { clearTaskInputBinding(modal); return; }
  modal.dataset.taskFormKey = taskFormKey(cp);
  modal.dataset.taskFormPending = "1";
}

function clearTaskInputBinding(modal) {
  const m = modal || $("taskInputModal");
  if (!m) return;
  delete m.dataset.taskFormKey;
  delete m.dataset.taskFormPending;
}

// 窗里认领着的那张表单是不是本会话的。key 是「sid|cp」，这里只比 sid。
// 用途：task_start 在新任务时清场，但断线重接是从 0 号事件重放，同一条 task_start
// 会再放一遍——不能因为一次重连就把用户正在填的表单连值一起关掉。
function taskFormSessionMatches(modal) {
  const key = (modal && modal.dataset.taskFormKey) || "";
  const at = key.lastIndexOf("|");
  return at > 0 && key.slice(0, at) === (attachedTaskSid || sessionId || "");
}

// 底部输入框里的一句话，能不能当"整张表单用默认值"的许可。
// 表单/指引/多页指引这几类检查点在服务端只认 fields：text 会被整段丢掉、按
// "全部使用默认值"处理（server.py 的 respond_task）。所以只有明确说"默认"才放行——
// 否则一句"板厚改成 20"会变成一次静默默认运行，那正是用户报过的坑。
function textMeansUseDefaults(text) {
  return /默认|default/i.test(String(text || ""));
}

// 这一问已经答掉了（可能是在另一个标签页答的）：窗里正开着它就收起来、解除认领。
// 留着会让界面继续显示"等你填"，而任务其实已经带着那边的答案往下跑了。
function dropTaskInputFor(cp) {
  const modal = $("taskInputModal");
  if (modal && modal.dataset.taskFormKey === taskFormKey(cp)) {
    clearTaskInputBinding(modal);
    closeTaskInputModal();
  }
}

// 同一个检查点再打开：把这扇窗重新显示出来就行，不重建表单——
// 用户填了一半的值、翻到第几页、导入回填过的行都原样还在。
function resumeTaskInputModal(modal, cp) {
  if (!modal || cp == null) return false;
  if (modal.dataset.taskFormKey !== taskFormKey(cp)) return false;
  if (modal.dataset.taskFormPending !== "1") return false;
  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
  const form = $("taskInputForm");
  const first = form ? form.querySelector(".task-form-input:not(.task-form-file-picker)") : null;
  if (first && first.focus) first.focus();
  return true;
}

// 多页表单把「上一页/下一页/导入 input_data.py」挂在标题行里。那些控件属于**那一张**表单：
// 重画前必须摘掉（否则叠出第二排），关窗时不动它（关掉了还要能原样接着填）。
function dropTaskInputChrome(modal) {
  if (!modal) return;
  const nav = modal.querySelector(".task-guide-nav");
  if (nav) nav.remove();
}

// 任务输入弹窗的外壳在「填参数」与「只读回看」两种模式之间复用：
// 谁打开谁复位，别让上一次的模式残留（提交按钮消失、提示语变成只读说明）。
function resetTaskInputShell(readonly) {
  const modal = $("taskInputModal");
  const submitBtn = $("taskInputSubmitBtn");
  if (submitBtn) submitBtn.style.display = readonly ? "none" : "";
  // 「停止这次运行」只属于选择弹窗：表单里的「提交参数」才是明说的"按这些值继续"
  const stopBtn = $("taskInputStopBtn");
  if (stopBtn) { stopBtn.style.display = "none"; stopBtn.onclick = null; stopBtn.disabled = false; }
  const note = modal ? modal.querySelector(".task-form-note") : null;
  if (note) {
    note.textContent = readonly
      ? "只读回看：这是这一步当时提交过的参数"
      : "留空的字段使用默认值；关掉窗口不提交，任务继续等你填";
  }
}

// 只读回看：这一步当时提交了哪些参数。不重新渲染当初那张带配图/分页的表单，
// 只按「中文名 → 当时提交的值」列一份表：值来自落盘的条目，渲染路径不拼 HTML。
function openTaskInputReview(item) {
  const modal = $("taskInputModal");
  if (!modal || !item) return;
  $("taskInputModalTitle").textContent = "输入数据（只读）";
  const promptEl = $("taskInputPrompt");
  promptEl.style.display = "";
  promptEl.innerHTML = renderMarkdown(item.prompt || "");
  const form = $("taskInputForm");
  form.innerHTML = "";

  const labels = item.labels || {};
  const values = item.values || {};
  const keys = Object.keys(labels);
  for (const k of (keys.length ? keys : Object.keys(values))) {
    const row = document.createElement("div");
    row.className = "task-review-row";
    const lab = document.createElement("span");
    lab.className = "task-review-label";
    lab.textContent = labels[k] || k;
    const val = document.createElement("span");
    val.className = "task-review-value";
    const raw = values[k];
    const text = raw == null ? "" : String(raw).trim();
    val.textContent = text || "（留空，用默认值）";
    if (!text) val.classList.add("is-default");
    row.appendChild(lab);
    row.appendChild(val);
    form.appendChild(row);
  }
  if (!form.children.length) {
    const empty = document.createElement("div");
    empty.className = "task-review-row muted";
    empty.textContent = item.content || "这一步没有留下参数记录";
    form.appendChild(empty);
  }

  resetTaskInputShell(true);
  clearTaskInputBinding(modal);        // 只读回看不是"待填的表单"，别让重开误认领
  $("taskInputSubmitBtn").onclick = null;
  form.onkeydown = null;
  $("taskInputCloseBtn").onclick = closeTaskInputModal;   // 只读回看：没有"还在等你"这回事
  modal.classList.remove("hidden");
  document.body.classList.add("modal-open");
}

// 只收起，不提交：任务还挂在同一个检查点上等，表单 DOM 原样留着等下次打开。
// 这里不摘多页导航：关掉再开不能少「上一页/下一页」——dropTaskInputChrome
// 只在重画前清理。
function closeTaskInputModal() {
  setTimeout(maybeShowChoiceChip, 0);
  const modal = $("taskInputModal");
  if (modal) modal.classList.add("hidden");
  document.body.classList.remove("modal-open");
}

// 用户自己收起弹窗（✕ / Esc）：除了收窗，还要说一句"任务还在等你"。
// 不说这句，关掉窗口看起来就像"不做了"，而任务那边其实一直阻塞在检查点上。
function dismissTaskInputModal() {
  const modal = $("taskInputModal");
  const pending = !!(modal && modal.dataset.taskFormPending === "1");
  closeTaskInputModal();
  if (pending) toast("已收起参数窗口：任务仍在等你填写，右栏「填写参数」可重新打开");
}

async function submitTaskForm(box, fields, btn) {
  if (!taskWaiting) return false;
  const els = {};
  for (const f of fields) {
    els[f.key] = box.querySelector(`.task-form-input[data-key="${f.key}"]`);
  }
  const values = {};
  const parts = [];
  for (const f of fields) {
    const el = els[f.key];
    const v = el ? String(el.value == null ? "" : el.value).trim() : "";
    values[f.key] = v;
    if (v) parts.push(`${f.label || f.key} ${v}`);
    if (!el) continue;
    el.disabled = true;
    if (!v) el.classList.add("is-default");   // 留空 = 用默认值，就地标出来
  }
  if (btn) { btn.disabled = true; btn.textContent = "提交中…"; }
  const note = box.querySelector(".task-form-note");
  const ok = await submitTaskResponse("", values);
  if (!ok) {
    // 没送出去就把表单解冻、按钮还原：不能无论成败都写"已提交 ✓"再关窗，
    // 人以为答完了，任务其实还挂在检查点上，而重试的入口已经被收走了。
    for (const f of fields) { const el = els[f.key]; if (el) el.disabled = false; }
    if (btn) { btn.disabled = false; btn.textContent = "重试提交"; }
    if (note) note.textContent = "没提交上去：任务还挂在同一个检查点上，改完再点一次";
    return false;
  }
  if (btn) btn.textContent = "已提交";
  if (note) note.textContent = parts.length ? `已提交：${parts.join(" · ")}` : "全部字段使用默认值";
  return true;
}
// [INPUTSHELL-END]

function lockLastCheckpointBox(value, label) {
  const box = lastCheckpointBox;
  const text = label == null ? "" : String(label).trim();
  // 你提交的话回显成一行（human 类：accent 左边框），提问卡本身用完即毁
  if (text) {
    const flat = _flattenEchoes(text);
    const shown = flat.text.replace(/^用户[：:]\s*/, "") + (flat.note ? " 〔" + flat.note + "〕" : "");
    const body = ensureTaskProcessHost().querySelector(".task-process-body");
    body.appendChild(_traceRow("human", [], "你：" + shown, null));
    if (chatAutoFollow) queueScroll(false);
  }
  if (box) box.remove();      // 销毁：不在对话流里留"已应答 + 展开"的空壳
  lastCheckpointBox = null;
}

function setTaskStatus(text) {
  const el = $("taskStatus");
  if (el) el.textContent = text;
  const t = String(text || "");
  // 状态先定成有限几档，圆点和文字用同一档：不能让两处各猜各的正则，
  // 猜歪一次就会出现"圆点还在跑、文字已经说中止"。
  const kind = /等你应答|待你/.test(t) ? "wait"
    : /中止|失败|中断/.test(t) ? "bad"
    : /完成/.test(t) ? "ok"
    : t ? "run" : "idle";
  const glyph = { wait: "●", run: "▸", ok: "✓", bad: "✕", idle: "·" }[kind];
  const mirror = $("railState");
  if (mirror) {
    mirror.textContent = t ? `${glyph} ${t}` : "—";
    mirror.title = t;
  }
  const dot = $("railDot");
  if (dot) dot.className = "rail-dot " + kind;
}

// ==================== 右侧任务栏（事件流常驻 + 步骤条） ====================
// 任务模式的 token 统计。数字只来自后端（TaskContext.add_usage → task_usage 事件
// → state_dict 的 usage），前端一个都不估：估出来的数和真值混在一个栏里，
// 就再也没人知道哪一个是真的。
let taskUsage = { prompt: 0, completion: 0, calls: 0 };
let _lastTaskUsage = { completion: 0, ts: 0 };

function resetTaskUsage() {
  taskUsage = { prompt: 0, completion: 0, calls: 0 };
  paintTaskUsage();
}

function paintTaskUsage() {
  const el = $("railUsage");
  if (!el) return;
  const p = Number(taskUsage.prompt) || 0;
  const c = Number(taskUsage.completion) || 0;
  const n = Number(taskUsage.calls) || 0;
  el.textContent = "";
  if (!n) {
    el.className = "rail-usage empty";
    el.innerHTML = iconLabel("i-calc", "还没调用模型");
    return;
  }
  el.className = "rail-usage";
  const cell = (text, tag) => {
    const s = document.createElement(tag || "span");
    s.textContent = text;
    el.appendChild(s);
    return s;
  };
  // 数字格式化只有一处口径（fmtNum），别处再 toLocaleString 一次就会分叉
  cell(`输入 ${fmtNum(p)}`);
  cell(`输出 ${fmtNum(c)}`);
  cell(`调用 ${fmtNum(n)} 次`);
  cell(`合计 ${fmtNum(p + c)} tokens`, "b");
}

function showTaskRail(on, title, resetLog) {
  const rail = $("taskRail");
  if (!rail) return;
  rail.classList.toggle("hidden", !on);
  const main = document.querySelector(".main");
  if (main) main.classList.toggle("has-rail", !!on);
  if (title != null) {
    const t = $("railTitle");
    if (t) t.textContent = title;
  }
  if (on && resetLog) {
    const log = $("taskLog");
    if (log) log.textContent = "";
    resetTaskUsage();
  }
  if (!on) setTaskStatus("");
}

// 任务的事件流写进右栏；右栏没显示（例如极窄屏幕被收起）时退回主列，
// 保证任何情况下都看得见，不为了布局把日志弄丢。
function taskSurface() {
  const rail = $("taskRail");
  const log = $("taskLog");
  if (rail && log && !rail.classList.contains("hidden")) return log;
  return $("chatInner");
}

// ==== [FORMFIELD-BEGIN] 字段 → 控件形状（纯函数：喂字段出规格，零 DOM）====
// 为什么单独拆：这几条规则每条都对应一次真事故——
//   · `rows` 用单行 input 会被浏览器吃掉换行，导入回填时几行数据糊成一串数字；
//   · 指引弹窗里的 select 加了空白项，就把"用默认"和"改用别的类型"混成了一个态；
//   · `int` 不给 step=1，浏览器允许输小数、后端契约再打回来。
// 拆成纯函数之后这些才**可以被断言**（tests/frontend/FORMFIELD.js）；
// 留在 DOM 代码里就只能靠人眼回归。
function fieldWidget(f, guideMode) {
  const field = f || {};
  const t = String(field.type || "");
  const opts = Array.isArray(field.options) ? field.options : [];
  if (t === "file") return { widget: "file" };
  if (t === "rows") {
    return { widget: "rows", tag: "textarea", rows: 4, newlineMark: " ⏎ " };
  }
  if (t === "select" && opts.length) {
    return {
      widget: "select", tag: "select", blankOption: !guideMode,
      // 指引模式：默认值必须真的被选中（取 default，没有就取第一项）
      selected: guideMode ? String(field.default != null && field.default !== ""
        ? field.default : (opts[0] && opts[0].value) || "") : "",
    };
  }
  const numeric = (t === "number" || t === "int");
  return {
    widget: numeric ? "number" : "text", tag: "input",
    type: numeric ? "number" : "text",
    step: t === "int" ? "1" : "",
    inputMode: numeric ? "decimal" : "text",
  };
}
// ==== [FORMFIELD-END] ====

// ==== [CARDS-BEGIN] 参数卡与表单渲染（和步骤条一样：可切片、可断言的纯 DOM 逻辑）====
const taskCardEls = {};

function resetTaskCards() {
  for (const key in taskCardEls) delete taskCardEls[key];
}

// 已上屏的成果行（按文件名，重发同一版就地刷新，不多出一行）
const taskOutputEls = {};

function resetTaskOutputs() {
  for (const key in taskOutputEls) delete taskOutputEls[key];
}

function markLatestOutput(filename) {
  for (const key in taskOutputEls) {
    fillOutputRow(taskOutputEls[key], taskOutputEls[key]._entry, key === filename);
  }
}

function placeOutputRow(entry) {
  if (!entry || !entry.filename) return;
  const host = $("chatInner");
  let row = taskOutputEls[entry.filename];
  if (row && row.parentNode !== host) row = null;   // 上一视图遗留的节点不算
  if (!row) row = buildOutputRow(entry, false);
  row._entry = entry;
  taskOutputEls[entry.filename] = row;

  // 贴到产生这一版的那次问答（连同它下面已排好的几行）之后；还没问答可贴就排到流程末尾
  const anchor = lastCheckpointBox;
  if (anchor && anchor.parentNode) {
    let at = anchor;
    const isRow = (n) => n && n.classList && n.classList.contains("task-output-row");
    while (isRow(at.nextSibling)) at = at.nextSibling;
    at.parentNode.insertBefore(row, at.nextSibling);
  } else if (row.parentNode !== host) {
    host.appendChild(row);
  }
  markLatestOutput(entry.filename);
  scrollBottom();
}

function noteNoOutputs(text) {
  for (const key in taskOutputEls) return;            // 有成果就不必说
  $("chatInner").appendChild(buildOutputsEmpty(text));
}

function taskCardsHost() {
  let host = $("railCards");
  if (host && host.isConnected) return host;
  host = document.createElement("div");
  host.className = "rail-cards";
  host.id = "railCards";
  // 参数卡属于"随时可查的参考信息"，放右栏；中间只留扁平的对话流
  const anchor = $("railUsage");
  if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(host, anchor);
  else {
    const legacy = $("taskCards");
    if (legacy) return legacy;
    $("chatInner").appendChild(host);
  }
  return host;
}

// 参数卡：同 id 再推一次就是原地更新。值全部走 textContent，
// 模型或用户写的字符串永远不会被当成 HTML 执行。
function renderTaskCard(ev) {
  if (!ev) return;
  const host = taskCardsHost();
  const id = String(ev.id || "params");
  let card = taskCardEls[id];
  if (!card) {
    card = document.createElement("div");
    card.className = "param-card";
    card.innerHTML = '<div class="param-card-title"></div>'
                   + '<div class="param-card-grid"></div>'
                   + '<div class="param-card-note"></div>';
    host.appendChild(card);
    taskCardEls[id] = card;
  }
  card.querySelector(".param-card-title").textContent = ev.title || "当前参数";
  const grid = card.querySelector(".param-card-grid");
  grid.textContent = "";
  for (const f of (ev.fields || [])) {
    const item = document.createElement("div");
    // 状态词只认这三档：后端多给一个没听过的词，不该顺手变成一条没人写过样式的 class
    const state = (f.state === "warn" || f.state === "changed" || f.state === "asked") ? ` ${f.state}` : "";
    item.className = `param-item${state}`;
    const label = document.createElement("span");
    label.className = "param-label";
    label.textContent = f.label || f.key || "";
    const value = document.createElement("b");
    value.className = "param-value";
    value.textContent = (f.value === "" || f.value == null) ? "—" : String(f.value);
    item.appendChild(label);
    item.appendChild(value);
    if (f.hint) {
      const hint = document.createElement("i");
      hint.className = "param-hint";
      hint.textContent = f.hint;
      item.appendChild(hint);
    }
    if (f.state === "warn") item.title = "这个值被纠正过，右栏事件流里有对应的告警说明";
    else if (f.state === "changed") item.title = "这一轮刚变化";
    else if (f.state === "asked") item.title = "正在等你回答这一项";
    grid.appendChild(item);
  }
  const note = card.querySelector(".param-card-note");
  note.textContent = ev.note || "";
  note.style.display = ev.note ? "" : "none";
}

// [GUIDE-BEGIN]
// guide（指引）模式的纯逻辑：事件里来的是任务代码给的指引结构，前端只认规范化后的
// 形态。脏数据（没名字的图、没键的字段、重复键、未知类型）在这里就被丢掉，不靠
// 渲染时撞墙；文件选择器字段的提交值固定是"会话内文件名"，语义写死在这一处。
function normalizeGuide(guide) {
  const g = (guide && typeof guide === "object") ? guide : {};
  const title = typeof g.title === "string" ? g.title.trim() : "";
  const intro = typeof g.intro === "string" ? g.intro : "";
  const images = [];
  for (const im of (Array.isArray(g.images) ? g.images : [])) {
    if (im && typeof im === "object" && typeof im.name === "string" && im.name.trim()) {
      images.push({ name: im.name.trim(),
                    caption: typeof im.caption === "string" ? im.caption : "" });
    }
  }
  const fields = [];
  const seen = new Set();
  for (const f of (Array.isArray(g.fields) ? g.fields : [])) {
    if (!f || typeof f !== "object" || typeof f.key !== "string" || !f.key.trim()) continue;
    if (seen.has(f.key)) continue;        // 重复键：后到的不静默覆盖，直接丢弃
    seen.add(f.key);
    fields.push({
      key: f.key,
      label: (typeof f.label === "string" && f.label.trim()) ? f.label : f.key,
      // "rows"＝多行表（纵桁表那种）：必须留在白名单里，否则退化成单行 input，
      // 换行被浏览器吃掉、几行数据糊成一串数字（导入回填时最容易撞上）。
      type: ["number", "int", "select", "file", "rows"].includes(f.type) ? f.type : "text",
      default: f.default,
      hint: typeof f.hint === "string" ? f.hint : "",
      accept: typeof f.accept === "string" ? f.accept : "",
      options: Array.isArray(f.options) ? f.options : [],
      value: f.value,
      group_toggle: f.group_toggle || null,
    });
  }
  // 保留 image_fields_map（用于左右排版）
  const imageFieldsMap = Array.isArray(g.image_fields_map) ? g.image_fields_map : null;
  return { title, intro, images, fields, image_fields_map: imageFieldsMap };
}
// [GUIDE-END]

// [IMPORT-BEGIN]
// 「导入 input_data.py」落到表单上的纯逻辑。解析在**后端**（那份 .py 的语法只有一套
// 真值：7685+2100 这种表达式、19 键 side_girder 字典、带注释的元组表），这里只把
// 后端认好的「字段 → 文本」填进已经渲染好的控件。填不进的一律报出来，不静默跳过：
// 用户以为"导入成功了"而某一栏还是老值，是这套表单最伤的失败模式。
function applyImportedValues(root, values) {
  const applied = [];
  const skipped = [];
  for (const key of Object.keys(values || {})) {
    const text = String(values[key] == null ? "" : values[key]);
    const el = root.querySelector(`.task-form-input[data-key="${key}"]`);
    if (!el) { skipped.push({ key, reason: "表单上没有这一栏" }); continue; }
    if (el.tagName === "SELECT") {
      const hit = Array.from(el.options || []).some((o) => o.value === text);
      if (!hit) { skipped.push({ key, reason: `选项里没有「${text}」` }); continue; }
      el.value = text;
      // 程序赋值不触发 change，而 type_group 的显隐只听 change：不补发一次，
      // 导入改了「机舱前端壁类型」这类开关，页面上还停在上一档的那几行。
      if (typeof el.dispatchEvent === "function" && typeof Event === "function") {
        try { el.dispatchEvent(new Event("change", { bubbles: true })); } catch { /* 假 DOM */ }
      }
    } else if (el.type === "hidden") {
      // 文件字段：提交值＝会话内文件名。导入只改名字，文件本体还得用户在
      // 那一栏上传（后端已经查过同名文件在不在，缺的话它会给提示行）。
      el.value = text;
      const holder = el.parentElement;
      const state = holder && holder.querySelector
        ? holder.querySelector(".task-form-file-state") : null;
      if (state) state.innerHTML = iconLabel("i-import", "导入的文件名：" + text) + escapeHtml("（文件本体仍需已上传）");
    } else if (el.type === "number") {
      if (text !== "" && !Number.isFinite(Number(text))) {
        skipped.push({ key, reason: `这一栏要数字，导入的是「${text}」` });
        continue;
      }
      el.value = text;
    } else {
      el.value = text;
    }
    const row = typeof el.closest === "function" ? el.closest(".task-form-row") : null;
    if (row && row.classList) row.classList.add("task-row-imported");
    applied.push(key);
  }
  return { applied, skipped };
}
// [IMPORT-END]


// 文件字段单独一个函数：浏览器拿不到本机绝对路径，选完立刻走既有上传通道，
// 提交值 = 会话内文件名（任务用它拼出真实路径）。隐藏的值载体带 data-key，
// submitTaskForm 照旧只认 .task-form-input[data-key]，一行不用改。
function buildFileField(f) {
  const holder = document.createElement("span");
  holder.className = "task-form-file";
  const pick = document.createElement("input");
  pick.type = "file";
  pick.className = "task-form-file-picker";
  // 认得的类型写进 accept：同一个格式的两种扩展名都收（.igs 也收 .iges），别让用户挑了个 .iges
  // 再被服务端按扩展名退回来
  if (f.accept) pick.accept = f.accept;
  const state = document.createElement("i");
  state.className = "task-form-file-state";
  state.textContent = f.hint || "选择文件并上传…";
  holder.appendChild(pick);
  holder.appendChild(state);
  const input = document.createElement("input");
  input.type = "hidden";
  input.className = "task-form-input";
  input.dataset.key = f.key;
  input.value = String(f.value || "");
  pick.onchange = async () => {
    const file = (pick.files && pick.files[0]) || null;
    if (!file) return;
    state.textContent = "上传中…";
    const r = await uploadFile(file, file.name, attachedTaskSid || sessionId);
    if (r && r.filename) {
      input.value = String(r.filename);
      state.innerHTML = iconLabel("i-check", "已上传：" + String(r.filename));
    } else {
      state.textContent = "上传失败，请重试";
    }
  };
  return { holder, input };
}

function buildFormField(f, guideMode) {
  const shown = f.default_label || f.default || "";   // 给人看的默认值
  const row = document.createElement("label");
  row.className = "task-form-row";
  const name = document.createElement("span");
  name.className = "task-form-label";
  name.textContent = f.label || f.key || "";
  row.appendChild(name);

  const w = fieldWidget(f, guideMode);
  if (w.widget === "file") {
    const part = buildFileField(f);
    row.appendChild(part.holder);
    row.appendChild(part.input);
    return row;
  }

  let input = document.createElement(w.tag);
  if (w.widget === "rows") {
    // 多行表（纵桁表：一行一条）必须是 textarea，换行用 ⏎ 显示在 placeholder 里
    input.rows = w.rows;
    input.spellcheck = false;
    input.autocomplete = "off";
    input.placeholder = String(shown || "").replace(/\r?\n/g, w.newlineMark);
  } else if (w.widget === "select") {
    if (w.blankOption) {
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = shown ? `（默认 ${shown}）` : "（不选）";
      input.appendChild(blank);
    }
    for (const o of f.options) {
      const opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label || o.value;
      if (w.selected && o.value === w.selected) opt.selected = true;
      input.appendChild(opt);
    }
  } else {
    input.type = w.type;
    if (w.step) input.step = w.step;
    input.placeholder = String(shown || "");
    // 数字字段在手机上弹数字键盘；任务参数是这一轮的值，不该被浏览器记住又填回来
    input.inputMode = w.inputMode;
    input.autocomplete = "off";
  }
  input.className = "task-form-input";
  input.dataset.key = f.key;
  input.value = f.value || "";
  row.appendChild(input);

  const bits = [];
  if (f.hint) bits.push(f.hint);
  if (shown) bits.push(`默认 ${shown}`);
  if (bits.length) {
    const hint = document.createElement("i");
    hint.className = "task-form-hint";
    hint.textContent = bits.join(" · ");
    row.appendChild(hint);
  }
  return row;
}
// 成果行：一行一个文件，贴在"产生它的那次问答"下面，往下读＝越新。
// 刻意不做成常驻列表控件：版本一多，最新那版就被顶出视野；倒序排还违反"底下是新"
// 的直觉，等于把最该点的按钮藏起来。
function fillOutputRow(row, entry, isLatest) {
  row.className = "task-output-row" + (isLatest ? " latest" : "");
  row.textContent = "";
  const name = document.createElement("span");
  name.className = "task-output-name";
  name.textContent = entry.filename;              // textContent：文件名可以随便起
  const meta = document.createElement("i");
  meta.className = "task-output-meta";
  const bits = [];
  if (entry.label) bits.push(entry.label);
  if (entry.size) bits.push(entry.size);
  if (isLatest) bits.push("最新");
  meta.textContent = bits.join(" · ");
  const btn = document.createElement("a");
  btn.className = "task-output-dl";
  btn.href = entry.url || "#";
  btn.setAttribute("download", entry.filename);
  btn.target = "_blank";
  btn.rel = "noopener";
  btn.innerHTML = iconLabel("i-download", "下载");
  row.appendChild(name);
  row.appendChild(meta);
  row.appendChild(btn);
  return row;
}

function buildOutputRow(entry, isLatest) {
  return fillOutputRow(document.createElement("div"), entry, !!isLatest);
}

function buildOutputsEmpty(text) {
  const line = document.createElement("div");
  line.className = "task-output-row empty";
  line.textContent = text;
  return line;
}
// ==== [CARDS-END] ====

// ==== [RAIL-BEGIN] 右栏清单：预设步骤标题 + 本步产物（纯逻辑：只吃参数、只碰注入的 DOM）====
// 规则集中在这里，是为了让"第 2 步的产物串进第 1 步"这种最要命的错变成可断言的错，
// 而不是等肉眼在浏览器里发现。
// 条目里的 step 由后端按预设任务流（ctx.plan / ctx.step）定死，前端不推断归属：
// 实时跑、断线回放、只读历史这三条路径渲染出来的因此是同一份清单，而不是三副长相。
// 右栏只放两样东西：步骤标题 + 本步骤的产物（外加参数表单的填写/只读入口）。
// 过程日志（思考、双模型交火、⚠️）不进右栏，它们在中间对话列。
const RAIL_HEAD_LABEL = "准备阶段";

function railSizeText(sizeBytes) {
  const n = Number(sizeBytes);
  return Number.isFinite(n) && n > 0 ? `${(n / 1024).toFixed(1)} KB` : "";
}

// 右栏只有 ~300px：产物名带时间戳（input_data_20261107-144212.py）会把一行顶爆，
// 连旁边的说明文字都被挤成一列竖排。显示时截断，完整名留在 title 与 download 属性里。
// 口径只有一处：截断由这里做，CSS 的 ellipsis 只是兜底，不是主口径。
function railFileName(name, maxLen) {
  const s = String(name || "");
  const limit = typeof maxLen === "number" && maxLen >= 10 ? maxLen : 22;
  if (s.length <= limit) return s;
  const m = /\.[A-Za-z0-9]{1,5}$/.exec(s);
  const ext = m ? m[0] : "";
  const tail = Math.min(ext.length + 6, limit - 8);      // 结尾留：扩展名 + 几位（时间戳尾巴有用）
  const head = Math.max(6, limit - 1 - tail);            // 开头留：认得出是哪个文件
  return s.slice(0, head) + "…" + s.slice(s.length - tail);
}

function groupRailItems(items, steps, opts) {
  opts = opts || {};
  const current = typeof opts.current === "number" ? opts.current : -1;
  const toggled = opts.toggled || {};
  const outcome = opts.outcome || "";
  const list = (steps || []).map(String);
  // meta 由后端随 task_plan 下发（每步 kind / deliverable / console）。
  // 老任务没有 meta ⇒ 全部按 false 处理，行为与旧版一致（有产物才可展开）。
  const metas = Array.isArray(opts.meta) ? opts.meta : [];

  const head = { step: -1, state: "head", label: RAIL_HEAD_LABEL,
                 items: [], artifacts: 0, inputs: 0,
                 deliverable: false, console: false, kind: "" };
  const buckets = { "-1": head };
  list.forEach((label, i) => {
    const m = (metas[i] && typeof metas[i] === "object") ? metas[i] : {};
    buckets[String(i)] = { step: i, state: "pending", label,
                           items: [], artifacts: 0, inputs: 0,
                           deliverable: !!m.deliverable, console: !!m.console,
                           kind: String(m.kind || "") };
  });

  for (const raw of (items || [])) {
    if (!raw || typeof raw !== "object") continue;
    if (raw.kind !== "artifact" && raw.kind !== "input") continue;
    if (raw.kind === "artifact" && !raw.url) continue;     // 没有下载链接的产物不进清单
    const key = buckets[String(raw.step)] ? String(raw.step) : "-1";
    const g = buckets[key];
    g.items.push(raw);
    if (raw.kind === "artifact") g.artifacts += 1;
    else g.inputs += 1;
  }

  const out = [head].concat(list.map((label, i) => buckets[String(i)]));
  return out.filter((g) => {
    // 预设流程里的每一步都挂在清单上（还没走到的也留着，标成 pending）：
    // 这条清单就是任务流本身，不是日志流。只有「准备阶段」空着时不占位。
    if (g.step === -1) return g.items.length > 0;
    return true;
  }).map((g) => {
    const forced = Object.prototype.hasOwnProperty.call(toggled, String(g.step))
      ? !!toggled[String(g.step)] : null;
    // 【展开控件只给"有交付物"的步骤】
    // 判据：这一步声明了 deliverable，或者它真的有产物。
    // 没有交付物的步骤（纯硬编码、纯模型、纯表单）不留展开控件 —— 点开是空的，
    // 只会让人以为里面还有东西。参数表单入口不是交付物，所以它不算。
    g.expandable = (g.step >= 0 ? !!g.deliverable : false) || g.artifacts > 0;
    if (g.expandable) {
      g.open = forced !== null ? forced : (g.step === current || g.items.length > 0);
    } else {
      // 不可展开：有内容就常显（表单入口必须始终可达），没内容就整节收起
      g.open = g.items.length > 0;
    }
    if (g.step === -1) g.state = "head";
    else if (outcome === "done") g.state = "done";
    else g.state = g.step === current ? "current" : (g.step < current ? "done" : "pending");
    return g;
  });
}

function railBadge(g) {
  return g.artifacts ? `${g.artifacts} 产物` : "";
}

// ==== 纯判断四件（在切片 [RAIL] 里，断言见 tests/frontend/RAIL.js）====
// 这些规则不能埋在"建 DOM 的循环"里：终态只染当前那一节、没走到的步骤只有一个点、
// 没有交付物就不给展开控件、准备阶段那节没有步号。埋在循环里只能人眼回归，
// 拆成纯函数才写得成断言——右栏每次事件整栏重建，规则一旦被改坏是全站可见的。
function railSectionClass(g, outcome, aborting) {
  const isCur = g.state === "current";
  // 终态只染当前那一节：整栏染红会把已经走好的步骤一起说成失败
  const terminal = !isCur ? "" : (outcome === "stopped" ? " aborted"
    : outcome === "failed" ? " failed" : (aborting ? " aborting" : ""));
  return `rail-step ${g.state}${g.open ? " open" : " closed"}${terminal}`;
}

function railMarkText(g, outcome, aborting) {
  if (g.state === "done") return "✓";
  if (g.state === "current") {
    return outcome === "stopped" ? "■" : outcome === "failed" ? "✕"
      : (aborting ? "●" : "▸");
  }
  return "·";                        // 还没走到的步骤：一个点，不假装有进展
}

function railHeadSpec(g) {
  if (!g.expandable) {
    // 没有交付物：不给展开控件（不是 button、没有 aria-expanded、点不动）
    return { tag: "div", className: "rail-step-head static", ariaExpanded: null, title: g.label };
  }
  return {
    tag: "button", className: "rail-step-head",
    ariaExpanded: g.open ? "true" : "false",
    title: g.artifacts ? `本步骤 ${g.artifacts} 个产物：点击展开 / 收起` : "点击展开 / 收起这一节",
  };
}

function railStepNumText(g) {
  return g.step >= 0 ? String(g.step + 1) : "";   // 「准备阶段」那节没有步号
}

function renderRailSteps(groups, host, flow) {
  if (!host) return;
  flow = flow || {};
  const outcome = flow.outcome || "";
  const aborting = !!flow.aborting;
  // 整栏每次事件都重建，所以先记下每节自己的滚动位置：用户往上翻过就停在原地，
  // 一直贴底看的（正常跟读）才跟着最新一行走。不记就会每来一行把视图弹回顶部。
  const kept = {};
  for (const sec of (host.children || [])) {
    const key = sec.dataset ? sec.dataset.step : undefined;
    const prevBody = sec.children ? sec.children[1] : null;
    if (key !== undefined && prevBody) {
      kept[key] = { top: prevBody.scrollTop || 0, height: prevBody.scrollHeight || 0 };
    }
  }
  host.textContent = "";
  const bodies = [];
  for (const g of (groups || [])) {
    const sec = document.createElement("section");
    sec.className = railSectionClass(g, outcome, aborting);
    sec.dataset.step = String(g.step);        // 重建时要靠它找回这一节的滚动位置

    const hs = railHeadSpec(g);
    const head = document.createElement(hs.tag);
    head.className = hs.className;
    head.dataset.step = String(g.step);
    if (hs.ariaExpanded !== null) {
      head.type = "button";
      head.setAttribute("aria-expanded", hs.ariaExpanded);
    }
    head.title = hs.title;
    const mark = document.createElement("b");
    mark.className = "rail-step-mark";
    mark.textContent = railMarkText(g, outcome, aborting);
    const num = document.createElement("i");
    num.className = "rail-step-no";
    num.textContent = railStepNumText(g);
    const name = document.createElement("span");
    name.className = "rail-step-name";
    name.textContent = g.label;                    // textContent：步骤名来自任务代码
    const badge = document.createElement("i");
    badge.className = "rail-step-badge";
    badge.textContent = railBadge(g);              // 只数产物：日志条数不进右栏
    head.appendChild(mark);
    head.appendChild(name);
    head.appendChild(badge);
    head.appendChild(num);        // DOM 上排最后，靠 CSS order 站到名字前面
    sec.appendChild(head);

    const body = document.createElement("div");
    body.className = "rail-step-body";
    for (const item of g.items) {
      if (item.kind === "artifact") body.appendChild(railArtifactLine(item));
      else if (item.kind === "input") body.appendChild(railInputLine(item));
    }
    sec.appendChild(body);
    host.appendChild(sec);
    bodies.push({ step: String(g.step), body, open: !!g.open });
  }
  // 展开的节：贴底就跟到最新一行，用户翻上去过就别弹回去
  for (const b of bodies) {
    if (!b.open) continue;
    const prev = kept[b.step];
    const atBottom = !prev || prev.top >= prev.height - 40;
    b.body.scrollTop = atBottom ? b.body.scrollHeight : prev.top;
  }
  if (aborting && !outcome) {
    const note = document.createElement("div");
    note.className = "rail-abort";
    note.textContent = "中止已请求，将在" + (flow.effectiveAt || "下一步") + "生效";
    host.appendChild(note);
  }
}

// 一行产物：文件名与 url 来自服务器/用户，一律 textContent / dataset，
// 不拼 innerHTML——一个叫 `a" onclick=...` 的文件名否则就会被当成代码执行。
function railArtifactLine(item) {
  const line = document.createElement("div");
  line.className = "task-progress-line task-artifact-line";
  line.dataset.file = String(item.filename || "");
  const txt = document.createElement("span");
  txt.className = "task-artifact-line-text";
  txt.innerHTML = iconLabel("i-check-circle", item.label || "已生成产物");
  txt.title = String(item.label || "");
  const a = document.createElement("a");
  a.className = "download-btn task-artifact-line-btn";
  a.href = item.url;
  a.setAttribute("download", item.filename || "");
  a.target = "_blank";
  a.rel = "noopener";
  const size = item.size || railSizeText(item.size_bytes);
  a.title = String(item.filename || "");            // 完整文件名：悬停看全名
  a.innerHTML = iconLabel("i-download",
      `下载 ${railFileName(item.filename)}${size ? ` (${size})` : ""}`);
  line.appendChild(txt);
  line.appendChild(a);
  return line;
}

// 参数表单行：等应答时是「填写参数」入口，答完换成「输入数据（只读）」入口。
// 点击不靠闭包：按钮带 data-cp，由 #taskLog 上的委托处理器找回对应条目。
function railInputLine(item) {
  const line = document.createElement("div");
  line.className = "task-progress-line task-input-line";
  if (item.resolved || !item.dead) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "task-input-open-btn rail-input-btn"
      + (item.resolved ? " task-input-review-btn" : "");
    btn.innerHTML = iconLabel("i-clipboard", item.resolved ? "输入数据（只读）" : "填写参数");
    btn.dataset.cp = String(item.cp == null ? "" : item.cp);
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();          // 自己处理，别等委托（委托依赖 .rail-step 结构）
      openCheckpointForm(item);
    });
    line.appendChild(btn);
    if (!item.resolved) {
      // 逃生口：表单窗口打不开时也能继续——文本应答在任务侧＝"全部沿用现值"
      const dft = document.createElement("button");
      dft.type = "button";
      dft.className = "task-choice-btn rail-input-default";
      dft.innerHTML = iconLabel("i-check", "全部用默认值");
      dft.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        if (!taskWaiting) return;
        dft.disabled = true;
        await submitTaskResponse("用默认值（不细填）");
      });
      line.appendChild(dft);
    }
  } else {
    // 任务已经终态（历史视图）却还挂着没应答的检查点：只说明，不给死按钮
    const note = document.createElement("span");
    note.className = "rail-input-dead";
    note.textContent = "这个检查点当时没应答（任务已结束）";
    line.appendChild(note);
  }
  return line;
}

// 老会话（结构化归属出现之前存的）没有 rail 条目：步骤标题按「▶ 第 i/n 步」标记从
// 日志文本里复原，产物只按下载记录列进「准备阶段」，不假装知道它是哪一步产的。
// 这个格式与 server 写历史时用的是同一句文案，所以两边不会再长歪。
function entriesFromText(lines) {
  const out = [];
  let cur = -1;
  for (const raw of (lines || [])) {
    const text = String(raw || "");
    const m = /^▶ 第 (\d+)\/\d+ 步：/.exec(text);
    if (m) cur = parseInt(m[1], 10) - 1;
    out.push({ step: cur, text });
  }
  return out;
}

function stepsFromEntries(entries) {
  const names = [];
  for (const it of (entries || [])) {
    const m = /^▶ 第 (\d+)\/\d+ 步：(.*)$/.exec(String(it.text || ""));
    if (m) names[parseInt(m[1], 10) - 1] = m[2].trim();
  }
  return names.filter((s) => typeof s === "string" && s.length);
}

function legacyRailItems(downloads) {
  const out = [];
  const seen = {};
  for (const d of (downloads || [])) {
    if (!d || !d.filename || seen[d.filename]) continue;
    seen[d.filename] = true;
    out.push({ kind: "artifact", step: -1, filename: d.filename, url: d.url || "",
               label: d.label || "", size_bytes: d.size_bytes });
  }
  return out;
}
// ==== [RAIL-END] ====

// ==== [CONSOLE-BEGIN] 命令行面板：硬编码程序的实时输出（纯逻辑：只吃参数、只碰注入的 DOM）====
// 数据源是后端 kernel/console.py 推的三段事件：
//   task_console_begin {cmdline[], cwd, label, step, step_label}
//   task_console       {seq, lines[], total}
//   task_console_end   {exit_code, elapsed, total, timed_out, stopped}
// 这里只做"事件 → 状态 → DOM"。为什么单独切一片：终端最怕的是"输出到了但没显示 /
// 用户往上翻时被拽回底部 / 几千行把页面卡死"，这些都能用假 DOM 断言。
const CONSOLE_MAX_LINES = 4000;     // 前端只留这么多行（后端也有自己的上限）

function consoleNewState() {
  return { lines: [], meta: {}, total: 0, dropped: 0, follow: true };
}

function consoleIngest(state, incoming) {
  const lines = (incoming || []).map((x) => String(x == null ? "" : x));
  if (!lines.length) return state;
  state.lines = state.lines.concat(lines);
  state.total += lines.length;
  if (state.lines.length > CONSOLE_MAX_LINES) {
    const drop = state.lines.length - CONSOLE_MAX_LINES;
    state.lines = state.lines.slice(drop);
    state.dropped += drop;
  }
  return state;
}

// 命令行标题：优先说"这一步在跑什么"，命令本身截断显示
function consoleCmdText(meta) {
  meta = meta || {};
  const parts = (meta.cmdline || []).map(String).filter(Boolean);
  let cmd = "";
  if (parts.length) {
    const joined = parts.map((p) => (p.indexOf(" ") >= 0 ? `"${p}"` : p)).join(" ");
    cmd = joined.length > 80 ? joined.slice(0, 77) + "…" : joined;
  }
  const label = String(meta.label || "").trim();
  if (label && cmd) return `${label} · ${cmd}`;
  return label || cmd || "—";
}

function consoleStateLabel(meta) {
  meta = meta || {};
  const st = String(meta.state || "");
  const secs = Number(meta.elapsed);
  const time = Number.isFinite(secs) && secs > 0 ? ` · ${secs.toFixed(1)}s` : "";
  if (st === "running") return "运行中…";
  if (st === "timed_out") return "超时被终止" + time;
  if (st === "stopped") return "已中止" + time;
  if (st === "exit") {
    const code = Number(meta.exit_code);
    if (Number.isFinite(code) && code !== 0) return `退出码 ${code}（失败）` + time;
    return "已结束 · 退出码 0" + time;
  }
  return meta.total ? "有输出" : "暂无输出";
}

// 面板空着时也要说话：常驻控件最怕"点开是白的，看不出是没输出还是坏了"。
const CONSOLE_EMPTY_HINT =
  "（这一轮没有外部程序输出。\n跑硬编码程序（比如生成链）时，这里会逐行实时刷新。）";

function consoleStateClass(meta) {
  const st = String((meta || {}).state || "");
  if (st === "running") return " live";
  if (st === "timed_out" || st === "stopped") return " bad";
  if (st === "exit") return Number((meta || {}).exit_code) === 0 ? " ok" : " bad";
  return "";
}

// 把状态刷进注入的 DOM（不读全局，测试可断言）
function renderConsole(state, els) {
  els = els || {};
  const meta = state.meta || {};
  if (els.cmd) els.cmd.textContent = consoleCmdText(meta);
  if (els.state) {
    els.state.textContent = consoleStateLabel(meta);
    els.state.className = "console-state" + consoleStateClass(meta);
  }
  if (els.body) {
    // 常驻控件：空的时候给一行说明，而不是一片白
    els.body.textContent = state.lines.length
      ? state.lines.join("\n")
      : CONSOLE_EMPTY_HINT;
    if (state.follow) els.body.scrollTop = els.body.scrollHeight;
  }
  if (els.foot) {
    const bits = [`${state.total} 行`];
    if (state.dropped) bits.push(`更早的 ${state.dropped} 行已丢弃`);
    if (meta.cwd) bits.push(String(meta.cwd));
    els.foot.textContent = bits.join(" · ");
  }
  if (els.followBtn) {
    els.followBtn.setAttribute("aria-pressed", state.follow ? "true" : "false");
    els.followBtn.classList.toggle("on", !!state.follow);
  }
}
// ==== [CONSOLE-END] ====

// ---- 命令行面板的接线（DOM 在这里，纯逻辑在上面那片 [CONSOLE-*]）----
function consoleEls() {
  return {
    panel: $("taskConsole"),
    cmd: $("consoleCmd"),
    state: $("consoleState"),
    body: $("consoleBody"),
    foot: $("consoleFoot"),
    followBtn: $("consoleFollowBtn"),
  };
}

function consoleRepaint() {
  const els = consoleEls();
  if (!els.panel) return;
  renderConsole(consoleState, els);
}

// 换出 / 收回：`.main` 上的 console-on 让 CSS 把中间列换成终端。
// 不销毁对话 DOM，所以滚动位置、未读状态都还在。
function consoleShow(open) {
  const els = consoleEls();
  if (!els.panel) return;
  consoleOpen = !!open;
  els.panel.classList.toggle("hidden", !consoleOpen);
  const main = document.querySelector(".main");
  if (main) main.classList.toggle("console-on", consoleOpen);
  const btn = $("taskConsoleBtn");
  if (btn) btn.classList.toggle("active", consoleOpen);
  if (consoleOpen) {
    consoleRepaint();
    const body = els.body;
    if (body && consoleState.follow) body.scrollTop = body.scrollHeight;
    if (body) body.focus();
  }
}

// 命令行入口（任务头一个 + 右下角浮动一个）
// 【常驻】只要在任务视图里就有：跑着的任务、只读历史、延续历史成果的会话都一样。
// 不做"有没有输出 / 这一步是不是声明了 console"的显隐判断 —— 那会让用户在最需要它的
// 时刻（程序刚启动、或这一轮沿用了历史产物跳过了生成链）找不到入口，只能靠猜。
// 面板自己有话说："暂无输出" / "运行中…" / 退出码与耗时。
function refreshConsoleEntry() {
  const running = String((consoleState.meta || {}).state || "") === "running";
  const show = !!taskMode;
  const count = consoleState.total ? `（${consoleState.total} 行）` : "";
  for (const id of ["taskConsoleBtn", "consoleFab"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.classList.toggle("hidden", !show);
    btn.classList.toggle("live", running);
    btn.innerHTML = iconLabel("i-monitor", "命令行" + count);
  }
  if (!show && consoleOpen) consoleShow(false);
}

function consoleFeedBegin(ev) {
  consoleState.meta = {
    cmdline: (ev.cmdline || []).map(String),
    cwd: String(ev.cwd || ""),
    label: String(ev.label || ""),
    step: typeof ev.step === "number" ? ev.step : -1,
    step_label: String(ev.step_label || ""),
    state: "running",
    exit_code: null,
    elapsed: 0,
  };
  // 一次任务里可能跑好几个程序：中间留一条分隔，别让两段输出粘成一段
  if (consoleState.lines.length) {
    consoleIngest(consoleState, ["", `── ${consoleState.meta.label || "新程序"} ──`]);
  }
  refreshConsoleEntry();
  if (consoleOpen) consoleRepaint();
}

function consoleFeed(ev) {
  consoleIngest(consoleState, ev.lines || []);
  if (typeof ev.total === "number" && ev.total > 0) consoleState.total = ev.total;
  refreshConsoleEntry();
  if (consoleOpen) {
    const els = consoleEls();
    renderConsole(consoleState, els);
  }
}

function consoleFeedEnd(ev) {
  consoleState.meta = Object.assign({}, consoleState.meta, {
    state: ev.timed_out ? "timed_out" : (ev.stopped ? "stopped" : "exit"),
    exit_code: (typeof ev.exit_code === "number" ? ev.exit_code : null),
    elapsed: Number(ev.elapsed) || 0,
  });
  if (typeof ev.total === "number" && ev.total > 0) consoleState.total = ev.total;
  refreshConsoleEntry();
  if (consoleOpen) consoleRepaint();
}

function consoleResetState() {
  consoleState = consoleNewState();
  refreshConsoleEntry();
  if (consoleOpen) consoleRepaint();
}

function consoleCopyAll() {
  const text = consoleState.lines.join("\n");
  if (!text) { toast("还没有输出可复制"); return; }
  const done = () => toast(`已复制 ${consoleState.lines.length} 行`);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => consoleCopyFallback(text, done));
  } else {
    consoleCopyFallback(text, done);
  }
}

function consoleCopyFallback(text, done) {
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    done();
  } catch (e) {
    toast("复制失败：" + (e && e.message ? e.message : e), { kind: "error" });
  }
}

function consoleDownload() {
  const text = consoleState.lines.join("\n");
  if (!text) { toast("还没有输出可下载"); return; }
  const label = String((consoleState.meta || {}).label || "console");
  const safe = label.replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 40) || "console";
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${safe}.log`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
}

function bindConsoleUi() {
  const els = consoleEls();
  if (!els.panel) return;
  const on = (id, fn) => {
    const el = $(id);
    if (el) el.addEventListener("click", fn);
  };
  on("consoleCloseBtn", () => consoleShow(false));
  on("consoleCopyBtn", consoleCopyAll);
  on("consoleSaveBtn", consoleDownload);
  on("consoleFab", () => consoleShow(!consoleOpen));
  on("consoleFollowBtn", () => {
    consoleState.follow = !consoleState.follow;
    consoleRepaint();
    if (consoleState.follow) {
      const body = $("consoleBody");
      if (body) body.scrollTop = body.scrollHeight;
    }
  });
  if (els.body) {
    // 用户自己往上翻 = 不想被拽回底部；回到底部附近再恢复跟随
    els.body.addEventListener("scroll", () => {
      const body = els.body;
      const atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 24;
      if (atBottom !== consoleState.follow) {
        consoleState.follow = atBottom;
        renderConsole(consoleState, consoleEls());
      }
    });
  }
  refreshConsoleEntry();
}

// ==== [STEPBAR-BEGIN] 步骤条渲染（无 DOM 依赖之外的东西，node 脚本切片直接验证）====
// 把"事件 → 状态"和"状态 → DOM"分开，是为了让前端逻辑也能被断言：
// 步骤条最怕的就是"看着在推进、其实和真实流程脱钩"，那正是要测的地方。
function normalizeStepPlan(p, ev) {
  let steps = (p.steps || []).slice();
  if (!steps.length) steps = [ev.label || "步骤"];
  let idx = (typeof ev.index === "number" && isFinite(ev.index))
    ? ev.index : steps.indexOf(ev.label || "");
  if (idx >= steps.length) idx = steps.length - 1;
  // meta 必须原样带下去：每一步的 kind/deliverable/console 是右栏"给不给展开控件"
  // 与"给不给命令行入口"的唯一依据，走一步丢一次就等于退回旧行为。
  return { steps, meta: (p.meta || []).slice(), index: idx, aborting: !!p.aborting,
           outcome: "", effectiveAt: p.effectiveAt || "" };
}

// ==== [STEPBAR-END] ====

function renderTaskArtifacts(artifacts, isFailed) {
  const pending = (artifacts || []).filter((a) => !taskArtifactLines[a.filename]);
  const alreadyShown = (artifacts || []).length - pending.length;
  const box = document.createElement("div");
  box.className = "task-artifacts" + (isFailed ? " failed" : "");
  if (!pending.length) {
    if (alreadyShown > 0) return;
    box.innerHTML = `<div class="task-artifacts-title">${iconLabel("i-box", "任务产物")}</div><div class="task-artifacts-empty">本次任务没有生成文件</div>`;
  } else {
    const title = document.createElement("div");
    title.className = "task-artifacts-title";
    title.innerHTML = iconLabel("i-box", "任务产物（点击下载）");
    box.appendChild(title);
    const list = document.createElement("div");
    list.className = "task-artifacts-list";
    for (const a of pending) {
      // 逐项建节点：文件名与 url 来自服务器/用户，拼进 innerHTML 就等于把
      // "一个叫 a" onclick=... 的文件名当成代码执行。
      const item = document.createElement("a");
      item.className = "task-artifact-item";
      item.href = a.url;
      item.setAttribute("download", a.filename);
      item.target = "_blank";
      item.rel = "noopener";
      const icon = document.createElement("span");
      icon.className = "task-artifact-icon";
      icon.innerHTML = iconHtml("i-doc", 14);
      const name = document.createElement("span");
      name.className = "task-artifact-name";
      name.textContent = a.filename;
      const size = document.createElement("span");
      size.className = "task-artifact-size";
      size.textContent = typeof a.size_bytes === "number"
        ? `${(a.size_bytes / 1024).toFixed(1)} KB` : "";
      const dl = document.createElement("span");
      dl.className = "task-artifact-dl";
      dl.innerHTML = iconLabel("i-download", "下载");
      item.appendChild(icon); item.appendChild(name); item.appendChild(size); item.appendChild(dl);
      list.appendChild(item);
    }
    box.appendChild(list);
  }
  $("chatInner").appendChild(box);
  scrollBottom();
}

function renderTaskTurnHistory(t) {
  const downloads = {};
  for (const d of (t.agent_downloads || [])) {
    if (d && d.filename) downloads[d.filename] = d;
  }
  for (const raw of maskServerPaths(t.agent_text || "").split("\n")) {
    const line = raw.replace(/\s+$/, "");
    if (!line.trim()) continue;
    const m = line.match(/^📦\s*已生成产物：(\S+?)(?:（(.*?)）)?$/);
    const hit = m ? downloads[m[1]] : null;
    if (hit) {
      addTaskArtifactLine({ filename: m[1], label: m[2] || "", url: hit.url, size_bytes: hit.size_bytes });
      continue;
    }
    if (/^📋\s*任务：/.test(line)) {
      const title = document.createElement("div");
      title.className = "task-history-title";
      title.textContent = line;
      $("chatInner").appendChild(title);
      continue;
    }
    addTaskProgress(line);
  }
  renderTaskArtifacts(t.agent_downloads || [], false);
  if (t.elapsed_sec != null) addMetaLine(`${t.elapsed_sec}s`);
  scrollBottom();
}

// ==================== 任务历史（只读视图） ====================
function taskHistoryStatusText(st) {
  const sec = st && st.elapsed_sec != null ? ` · 用时 ${st.elapsed_sec}s` : "";
  const usage = st && st.usage && st.usage.total ? ` · ${fmtNum(st.usage.total)} tokens` : "";
  switch ((st || {}).status) {
    case "done": return `已完成${sec}${usage}`;
    case "stopped": return `已中止${sec}${usage}`;
    case "failed": return `已失败${sec}${usage}`;
    case "running":
    case "waiting": return "中断于执行中（服务已重启）";
    default: return "已结束";
  }
}

function taskHistoryLines(s) {
  // 优先用随事件落盘的原始过程行：里面本来就有「▶ 第 i/n 步」「⚠️ …」这些标记。
  // 没有（改动之前存的老会话）才退回历史正文按行拆。
  const st = s.task_state || {};
  if ((st.progress || []).length) return st.progress.slice();
  const lines = [];
  for (const t of (s.turns || [])) {
    for (const raw of String(t.agent_text || "").split("\n")) {
      if (raw.trim()) lines.push(raw.trim());
    }
  }
  return lines;
}

// ==== [HISTORY-BEGIN] 历史会话视图里的纯规则（切片可验，tests/frontend/HISTORY.js）====
// 打开一条已结束的任务时，"怎么解释落盘数据"的规则不能埋在长装配函数里。
// 它们全是"读的人觉得显然、改的人容易改错"的那种：状态三态归一、步号钳位、
// 右栏只收有归属的条目、下载按文件名去重。拆出来才写得成断言。
function historyOutcome(status) {
  // 三态归一：不是 done / stopped 的一律按 failed 画（异常退出、被杀、没写终态都算没成功）
  return status === "done" ? "done" : (status === "stopped" ? "stopped" : "failed");
}

function historyStepIndex(flow, steps) {
  const list = steps || [];
  let idx = (flow && typeof flow.index === "number") ? flow.index : -1;
  if (idx >= list.length) idx = list.length - 1;   // 落盘比步骤表新：钳到最后一格，不画空步骤
  return list.length ? idx : -1;
}

function historyRailState(rail) {
  // 只认有归属的结构化条目；其余（脏数据、老格式）一律丢给"从下载记录重建"那条路
  return (rail || []).filter((r) => r && typeof r === "object"
    && (r.kind === "artifact" || r.kind === "input"));
}

function historyDownloads(turns) {
  const out = [];
  for (const t of (turns || [])) {
    for (const d of (t.agent_downloads || [])) out.push(d);
  }
  return out;
}

function historyUniqueDownloads(turns) {
  // 同一个文件可能被多轮重复声明；成果区一行一个文件，按文件名去重
  const seen = {};
  return historyDownloads(turns).filter((d) => {
    if (!d || !d.filename || seen[d.filename]) return false;
    seen[d.filename] = true;
    return true;
  });
}

function historyMetaText(usage) {
  // 历史视图脚注。没有 token 记录时**不许**拼出「共 0 tokens（输入 0 / 输出 0）」
  // 那种看着像真数的空话——落盘里没有就是没有。
  const u = usage || {};
  return "只读记录 · 想继续改图请新建任务"
    + (u.total ? ` · 共 ${fmtNum(u.total)} tokens（输入 ${fmtNum(u.prompt)} / 输出 ${fmtNum(u.completion)}）` : "");
}
// ==== [HISTORY-END] ====

function renderTaskHistory(s) {
  const st = s.task_state || {};
  const name = st.task_name || currentTaskName || "任务";
  const status = historyOutcome(st.status);

  detachTaskStream();
  taskMode = true; taskRunning = false; taskWaiting = false;
  attachedTaskSid = null;
  lastCheckpointBox = null;
  // 历史视图是只读的：任何"等你填"的弹窗都不该跟着一起被翻出来
  clearTaskInputBinding();
  closeTaskInputModal();

  $("chatInner").innerHTML = "";
  $("chatInner").classList.add("bulk");   // 历史回放：不逐条放入场动画
  resetProcess();
  resetTaskArtifactLines();
  resetTaskCards();
  resetTaskOutputs();
  showTaskRail(true, name, true);

  const flow = st.flow || {};
  const steps = (flow.steps || []).map(String);
  const idx = historyStepIndex(flow, steps);
  // 历史里的步骤条不呼吸：终态一锤定音
  taskPlan = { steps, meta: (flow.meta || []).slice(), index: idx, aborting: false,
               outcome: steps.length ? status : "", effectiveAt: "" };

  restoreHistoryConsole(st);
  // 这里刻意不叫 paintFlow()：历史日志条目要到下面才填好，先渲染会先画一版空栏，
  // 末尾那行 renderRail() 才是唯一有意义的一次渲染。
  renderRail();

  renderTaskHeader(name, taskHistoryStatusText(st), { actions: false });
  for (const card of (st.cards || [])) renderTaskCard(card);

  // 历史与实时走同一条渲染路径：有结构化归属就用它，没有再从文本里复原
  resetRail();          // 上一视图的手动开合状态不能跟过来
  resetTaskProcess();   // 中间过程容器也重置
  const railState = historyRailState(st.rail);
  if (railState.length) {
    railItems = railState.map((r) => normalizeRailItem(r, true));   // 历史一律是终态
  } else {
    // 老会话没有结构化条目：产物按下载记录列进「准备阶段」，
    // 不假装知道它是哪一步产的（宁可少说，不编归属）。
    railItems = legacyRailItems(historyDownloads(s.turns));
  }
  if (!taskPlan.steps.length) {
    // 步骤标题也没有 flow 字段的老记录：从日志文本里的「▶ 第 i/n 步」复原
    const logLines = (st.log || []).map((e) => (e && typeof e === "object" && e.text) || "")
      .filter(Boolean);
    taskPlan = Object.assign({}, taskPlan, {
      steps: stepsFromEntries(entriesFromText(logLines.length ? logLines : taskHistoryLines(s))),
    });
  }
  renderRail();

  // 成果区从落盘的下载记录重建（和实时那条路径同源，不解析散文里的文件名）
  renderHistoryOutputs(s);
  noteNoOutputs("这次任务没有留下成果文件");

  // 历史视图的 token 从落盘的 task_state 还原（与跑动中那条 task_usage 同源）
  taskUsage = st.usage || { prompt: 0, completion: 0, calls: 0 };
  paintTaskUsage();

  const meta = document.createElement("div");
  meta.className = "task-history-meta muted";
  meta.textContent = historyMetaText(st.usage);
  $("chatInner").appendChild(meta);

  lockInputReadonly("任务记录为只读，想改参数请新建任务");
  setTaskStatus(taskHistoryStatusText(st));
  $("chatInner").classList.remove("bulk");
  scrollBottom();
}

// 命令行：历史会话也要能回看输出。落盘只留尾部 200 行（全文在事件流里，
// 但进程重启后事件流就没了 —— 有这 200 行总比什么都没有强）。
function restoreHistoryConsole(st) {
  consoleState = consoleNewState();
  consoleIngest(consoleState, st.console || []);
  consoleState.meta = Object.assign({}, st.console_meta || {});
  consoleShow(false);
  refreshConsoleEntry();
}

// 成果区一行一个文件（按文件名去重）；大小优先用落盘的字节数算，
// 没有就留空——不拿"未知"占位，也不编一个数。
function renderHistoryOutputs(s) {
  for (const d of historyUniqueDownloads(s.turns)) {
    placeOutputRow({ filename: d.filename, url: d.url,
                     size: typeof d.size_bytes === "number"
                        ? `${(d.size_bytes / 1024).toFixed(1)} KB` : "",
                     label: d.label || "" });
  }
}

function maskServerPaths(text) {
  if (!text) return text;
  const toName = (m) => {
    const parts = m.split(/[\\/]+/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : m;
  };
  return String(text)
    .replace(/\b[A-Za-z]:[\\/][^\s"'<>|]*/g, toName)
    .replace(/\\\\[^\s"'<>|]*/g, toName);
}

function renderTaskFooter(isFailed) {
  if ($("taskFooter")) return;
  const footer = document.createElement("div");
  footer.className = "task-footer";
  footer.id = "taskFooter";
  footer.innerHTML = `<button class="task-footer-btn task-footer-return" id="taskReturnBtn" type="button">${iconLabel("i-undo", "返回对话")}</button>`;
  $("chatInner").appendChild(footer);
  scrollBottom();
  $("taskReturnBtn").addEventListener("click", () => { returnToChat(); });
}

async function returnToChat() {
  detachTaskStream();
  consoleShow(false);
  showTaskRail(false);
  taskMode = false; taskRunning = false; taskWaiting = false; lastCheckpointBox = null;
  // 回对话视图：任务侧那张参数表单不再属于眼前这一屏
  clearTaskInputBinding();
  closeTaskInputModal();
  refreshConsoleEntry();            // 对话视图里不该留「命令行」入口
  paintZwcadSelection();
  unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
  await loadSessionList();
  let target = prevChatSid;
  prevChatSid = null;
  if (!target || !sessionCache.some((s) => s.id === target)) {
    const chat = sessionCache.find((s) => s.kind !== "task" && !taskStateOf(s));
    target = chat ? chat.id : null;
  }
  if (!target) {
    try {
      const r = await fetch("/api/session", { method: "POST" });
      if (r.ok) target = (await r.json()).session_id;
    } catch { /* 兜底 */ }
  }
  if (!target) {
    $("chatInner").innerHTML = welcomeHTML();
    await loadSessionList();
    refreshStats();
    return;
  }
  sessionId = target;
  await loadSessionContent(target);
  await loadSessionList();
  refreshStats();
}

async function submitTaskResponse(text, fields) {
  if (!taskWaiting) return false;
  const sid = attachedTaskSid || sessionId;
  const body = fields ? { text: text || "", fields } : { text: text || "" };
  try {
    const r = await fetch(`/api/task/${encodeURIComponent(sid)}/respond`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP ${r.status}`);
    }
    return true;
  } catch (e) {
    addTaskProgress(`❌ 提交失败：${e.message}`, "problem");
    // 别把输入框锁着：send() 与选项按钮在提交前 lockInput("任务执行中…")，提交没成功
    // 却把这层锁留下，用户看到的就是"卡片等你响应、输入框说执行中"，连重试的入口都没了。
    taskWaiting = true;
    unlockInput("刚才那次没提交上去——再回一次（任务还挂在同一个检查点上）…");
    reconcileTaskState(sid);
    return false;
  }
}

// ==================== 启动 & 权限 ====================
(async function boot() {
  const ok = await checkAccess();
  if (ok) enterApp();
  else showAccessOverlay();
})();

async function checkAccess() {
  try {
    const r = await fetch("/api/access/check");
    return r.ok;
  } catch { return false; }
}

function showAccessOverlay() {
  $("accessOverlay").classList.remove("hidden");
  $("accessSubmitBtn").disabled = false;
  $("accessIdInput").focus();
}

async function submitAccess() {
  const input = $("accessIdInput");
  const id = input.value.trim();
  if (!id) { input.focus(); return; }
  $("accessError").textContent = "";      // 上一次的报错要跟着这次尝试一起清掉
  try {
    const r = await fetch("/api/access", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (r.ok) {
      $("accessOverlay").classList.add("hidden");
      enterApp();
    } else {
      $("accessError").textContent = "ID 不正确，请重试";
      input.select();
    }
  } catch (e) {
    $("accessError").textContent = "网络错误：" + e.message;
  }
}

async function enterApp() {
  try {
    await loadSessionList();
    if (!sessionId) {
      const r = await fetch("/api/session", { method: "POST" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      sessionId = data.session_id;
      await loadSessionList();
    }
    refreshStats();
  } catch (err) {
    console.error("进入应用失败:", err);
    toast(`会话初始化失败（${err.message}），请刷新页面重试。`, { kind: "error", duration: 8000 });
  }
}

// ==================== 会话管理 ====================
async function loadSessionList() {
  try {
    const r = await fetch("/api/sessions");
    if (!r.ok) return;
    const data = await r.json();
    const items = data.sessions || [];
    sessionCache = items;
    ensureSuspendPolling();
    if (!sessionId && items.length) {
      sessionId = items[0].id;
      await loadSessionContent(sessionId);
    }
    renderSessionList(items, data);
    refreshManagerState().catch(() => {});   // 会话换了/刚进来：入口上的阶段标签跟着同步一次
  } catch (e) {
    console.error("加载会话列表失败:", e);
  }
}

function renderSessionList(items, meta) {
  const list = $("sessionList");
  list.innerHTML = "";
  if (!items || !items.length) {
    list.innerHTML = '<div class="session-empty muted">暂无对话</div>';
    return;
  }
  for (const s of items) {
    const row = document.createElement("div");
    row.className = "session-item" + (s.id === sessionId ? " active" : "") + (s.kind === "task" ? " is-task" : "");
    row.dataset.sid = s.id;
    row.title = `${s.title}\n创建：${formatTime(s.created_at)}\n轮数：${s.message_count}`;
    // 整行本来就是个按钮，不能只是个 div：Tab 进不来、回车也没反应，
    // 只能靠鼠标点。补上角色和键盘，键盘用户才够得着历史。
    row.setAttribute("role", "button");
    row.tabIndex = 0;
    if (s.id === sessionId) row.setAttribute("aria-current", "true");
    row.addEventListener("click", () => switchSession(s.id));
    row.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); switchSession(s.id); }
    });

    const main = document.createElement("div");
    main.className = "session-item-main";
    const title = document.createElement("div");
    title.className = "session-item-title";
    if (s.kind === "task") title.innerHTML = iconHtml("i-clipboard", 12) + " ";
    title.insertAdjacentText("beforeend", s.title || "新对话");
    main.appendChild(title);

    // 轮数别只藏在 title 里悬停才露，这一格让它常驻
    const meta = document.createElement("div");
    meta.className = "session-item-meta";
    meta.textContent = `${s.message_count} 轮`;
    main.appendChild(meta);
    row.appendChild(main);

    const st = taskStateOf(s);
    if (st) {
      const dot = document.createElement("span");
      dot.className = "session-task-dot" + (st.status === "waiting" ? " waiting" : "");
      dot.title = st.status === "waiting"
        ? `任务「${st.task_name}」挂起中：等待你应答，点这里回去继续`
        : `任务「${st.task_name}」还在执行中，点这里回去看进度`;
      row.appendChild(dot);
    }

    const actions = document.createElement("div");
    actions.className = "session-item-actions";

    const renameBtn = document.createElement("button");
    renameBtn.className = "session-item-action";
    renameBtn.type = "button";
    renameBtn.title = "重命名"; renameBtn.innerHTML = iconHtml("i-pen", 13);
    renameBtn.setAttribute("aria-label", `重命名对话「${s.title || "新对话"}」`);
    renameBtn.addEventListener("click", (e) => { e.stopPropagation(); renameSession(s.id, s.title); });
    actions.appendChild(renameBtn);

    const delBtn = document.createElement("button");
    delBtn.className = "session-item-action";
    delBtn.type = "button";
    delBtn.title = "删除"; delBtn.innerHTML = iconHtml("i-trash", 13);
    delBtn.setAttribute("aria-label", `删除对话「${s.title || "新对话"}」`);
    delBtn.addEventListener("click", (e) => { e.stopPropagation(); deleteSession(s.id); });
    actions.appendChild(delBtn);

    row.appendChild(actions);
    list.appendChild(row);
  }
}

async function switchSession(sid) {
  if (busy) { toast("正在生成回复，请先停止或等它结束。", { kind: "warn" }); return; }
  if (sid === sessionId && !taskMode) return;
  detachTaskStream();
  taskMode = false; taskRunning = false; taskWaiting = false; lastCheckpointBox = null;
  refreshConsoleEntry();
  paintZwcadSelection();
  sessionId = sid;
  await loadSessionContent(sid);
  await loadSessionList();
  refreshStats();
}

async function loadSessionContent(sid) {
  try {
    const r = await fetch(`/api/session/${encodeURIComponent(sid)}`);
    if (!r.ok) {
      sessionId = null;
      showTaskRail(false);
      setZwcadBindings([]);
      $("chatInner").innerHTML = welcomeHTML();
      return;
    }
    const s = await r.json();
    detachTaskStream();
    // 绑定关系存在服务端会话里，刷新页面后原样恢复
    setZwcadBindings(s.zwcad_bindings || [], s.zwcad_max_bind);
    paintZwcadSelection();
    if (zwcad.bindings.length || !zwcad.running) {
      zwcadProbe().then(() => {
        renderZwcadStatus();
        if (!$("zwcadModal").classList.contains("hidden")) renderZwcadDocs();
      });
    }

    const st = s.task_state;
    if (s.kind === "task" && s.task_live && st && UNFINISHED_STATUS[st.status]) {
      await attachTaskView(sid, st.task_name);
      return;
    }

    // ✅ 服务端落盘的会话总量是权威值
    let prompt = s.total_prompt_tokens || 0;
    let completion = s.total_completion_tokens || 0;
    if (completion === 0 && (s.total_tokens || 0) > 0 && prompt > 0) {
      completion = (s.total_tokens || 0) - prompt;
    }

    if (s.kind === "task") {
      // 任务历史：只读。参数、事件流、成果都在，但不再接受对话
      renderTaskHistory(s);
      setSessionTokens(prompt, completion, !!s.usage_estimated);
      return;
    }

    showTaskRail(false);
    taskMode = false; taskRunning = false; taskWaiting = false;
    unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
    renderTurns(s.turns || [], s.kind);
    setSessionTokens(prompt, completion, !!s.usage_estimated);
  } catch (e) {
    console.error("加载会话内容失败:", e);
  }
}

function renderTurns(turns, kind) {
  showTaskRail(false);   // 对话视图不挂任务栏（任务视图由 attachTaskView/renderTaskHistory 自己开）
  const inner = $("chatInner");
  inner.innerHTML = "";
  resetProcess();
  resetTaskArtifactLines();
  if (!turns || !turns.length) { inner.classList.remove("bulk"); inner.innerHTML = welcomeHTML(); return; }

  // 一次灌进几十轮历史时，逐条入场动画会同时放出去，整屏像炸开。
  // 回放历史不该带"新消息刚到"的动静，所以这一趟先把入场动画关掉。
  inner.classList.add("bulk");

  for (const t of turns) {
    const attachments = (t.user_attachments || []).map((a) => ({
      name: a.name || "image",
      url: a.data_url || "",
      downloadUrl: a.download_url || "",
      isImage: a.is_image !== undefined ? !!a.is_image : IMAGE_EXTS.includes(getExt(a.name || "")),
      canRender: !!(a.data_url || ""),
    }));

    if ((t.user_text && t.user_text.length) || attachments.length > 0) {
	  let userText = t.user_text || "";
	  // 去掉系统提示文本
	  const marker = "\n\n[系统提示：用户已上传文件";
	  const idx = userText.indexOf(marker);
	  if (idx !== -1) {
	    userText = userText.substring(0, idx);
	  }
	  addUserMsg(userText, attachments);
	}

    if (kind === "task" && t.agent_text) { renderTaskTurnHistory(t); continue; }

    if (t.agent_text) {
      addAgentBubble();
      setBubbleText(currentBubble, maskServerPaths(t.agent_text));
      if (t.agent_downloads && t.agent_downloads.length) {
        const dl = document.createElement("div");
        dl.className = "msg-downloads";
        for (const d of t.agent_downloads) {
          const a = document.createElement("a");
          a.href = d.url; a.download = d.filename; a.className = "download-btn";
          a.innerHTML = iconLabel("i-download", `下载 ${d.filename}`); a.target = "_blank"; a.rel = "noopener";
          dl.appendChild(a);
        }
        currentBubble.appendChild(dl);
      }
      if (t.elapsed_sec != null && t.usage && t.usage.total > 0) {
        const meta = usageMetaText(t.usage, t.elapsed_sec);
        if (meta) addMetaLine(meta);
      }
    }
  }
  inner.classList.remove("bulk");
  scrollBottom();
}

async function renameSession(sid, oldTitle) {
  const newTitle = prompt("重命名对话：", oldTitle || "");
  if (newTitle === null) return;
  const t = newTitle.trim();
  if (!t) return;
  try {
    const r = await fetch(`/api/session/${sid}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: t }),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    await loadSessionList();
  } catch (e) { toast("重命名失败：" + e.message, { kind: "error" }); }
}

async function deleteSession(sid) {
  const target = sessionCache.find((s) => s.id === sid);
  // 被删的可能是"正在看的那条任务会话"：它可能只是被 attach 成任务视图，
  // sessionId 还停在别的会话上（或为空）。两种情况都要当成"当前视图"复位。
  const isCurrent = sid === sessionId || sid === attachedTaskSid;
  const st = taskStateOf(target || {});
  const warn = st
    ? `这个会话的任务「${st.task_name}」还没结束。删除会一并中止该任务并释放挂起额度，且不可恢复。`
    : "删除后不可恢复。";
  if (!confirm(`确定要删除这个对话吗？${warn}`)) return;
  try {
    const r = await fetch(`/api/session/${encodeURIComponent(sid)}`, { method: "DELETE" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const info = await r.json().catch(() => ({}));
    if (attachedTaskSid === sid) detachTaskStream();
    if (prevChatSid === sid) prevChatSid = null;
    // 删的就是这条任务会话：任务视图、提问卡、重开入口、过程气泡全都要撤掉。
    // 只清 sessionId 不够——cards 与 chip 挂在"当前视图"上，会跟着 welcome 页一起留着
    // （真实故障场景：删掉对话后那张「需要你的回答」仍显示在新会话的空页上）。
    if (isCurrent) {
      taskMode = false; taskRunning = false; taskWaiting = false;
      refreshConsoleEntry();       // 任务会话被删掉：命令行入口跟着收
      resetTaskProcess();          // 过程气泡（含"要再问一次"的答案框状态）
      closeQuestionCard();         // 提问卡 + 对话列的重开入口
      closeChoiceOverlay();
      lastCheckpointBox = null;
      lastTaskSignal = "";
      showTaskRail(false);
      $("chatInner").innerHTML = welcomeHTML();
      resetTokenStats();
      setSpeedDisplay(0, null);
      _lastTaskUsage = { completion: 0, ts: 0 };
      unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
    }
    await loadSessionList();
    const r2 = await fetch("/api/sessions");
    const data = await r2.json();
    if (!data.sessions || !data.sessions.length) {
      const r3 = await fetch("/api/session", { method: "POST" });
      const d3 = await r3.json();
      sessionId = d3.session_id;
      await loadSessionList();
    }
    refreshStats();
    if (info && info.cleaned === false) {
      // 文件还被别的进程占着（Windows 上常见）：列表里已经没了，底层留成墓碑，下次启动再清
      toast("会话已从列表移除；底层文件仍被占用，稍后会自动清掉。", { kind: "warn" });
    }
  } catch (e) { toast("删除失败：" + e.message, { kind: "error" }); }
}

// ==================== 目录 & 设置 ====================
async function loadCatalogs() {
  try {
    const [skillsRes, nounsRes] = await Promise.all([fetch("/catalog/skills"), fetch("/catalog/nouns")]);
    if (skillsRes.ok) renderCatalog("skillList", await skillsRes.json());
    else $("skillList").innerHTML = '<li class="muted">加载失败</li>';
    if (nounsRes.ok) renderCatalog("nounList", await nounsRes.json());
    else $("nounList").innerHTML = '<li class="muted">加载失败</li>';
  } catch {
    $("skillList").innerHTML = '<li class="muted">网络错误</li>';
    $("nounList").innerHTML = '<li class="muted">网络错误</li>';
  }
}

function renderCatalog(listId, items) {
  const ul = $(listId);
  ul.innerHTML = "";
  if (!items || !items.length) { ul.innerHTML = '<li class="muted">（空）</li>'; return; }
  for (const it of items) {
    const li = document.createElement("li");
    li.innerHTML = `<b>${escapeHtml(it.name)}</b> — ${escapeHtml(it.description || "")}`;
    ul.appendChild(li);
  }
}

// ==================== 🛠️ 统计刷新（带保护） ====================
async function refreshStats() {
  if (!sessionId) return;
  try {
    const r = await fetch(`/api/stats/${sessionId}`);
    if (!r.ok) return;
    const s = await r.json();

    let prompt = s.total_prompt_tokens || 0;
    let completion = s.total_completion_tokens || 0;
    let total = s.total_tokens || 0;

    if (completion === 0 && total > 0 && prompt > 0) completion = total - prompt;
    if (total === 0 && (prompt > 0 || completion > 0)) total = prompt + completion;

    // ✅ 服务端总量是权威值；比页面已显示的还小则视为过期读取（内部会忽略）
    setSessionTokens(prompt, completion, !!s.usage_estimated);

    if (typeof s.current_speed_tps === "number") {
      setSpeedDisplay(s.current_speed_tps, s.last_llm || null);
    }
  } catch { /* 忽略 */ }
}

// ==================== 消息渲染 ====================
function addUserMsg(text, attachments) {
  removeWelcome();
  const row = el("div", "msg-row user");
  let bubbleHtml = "";
  if (text) bubbleHtml += escapeHtml(text).replace(/\n/g, "<br/>");

  if (attachments && attachments.length) {
    const attachDivs = attachments.map((a) => {
      if (a.isImage && a.canRender && a.url) {
        const dlHtml = a.downloadUrl
          ? `<a class="attach-download" href="${escapeHtml(a.downloadUrl)}" download="${escapeHtml(a.name)}" title="下载原图到本机">${iconLabel("i-download", "下载原图")}</a>`
          : "";
        return `<figure class="attach-figure">
            <img class="attach-img" src="${escapeHtml(a.url)}" alt="${escapeHtml(a.name)}"
                 data-view-url="${escapeHtml(a.url)}" data-download-url="${escapeHtml(a.downloadUrl || a.url)}"
                 data-filename="${escapeHtml(a.name)}" title="点击放大查看"/>
            <figcaption class="attach-caption">
              <span class="attach-label">${escapeHtml(a.name)}</span>${dlHtml}
            </figcaption>
          </figure>`;
      } else {
        return `<div class="file-chip">${iconHtml("i-doc")} <b>${escapeHtml(a.name)}</b></div>`;
      }
    }).join("");
    bubbleHtml += `<div class="attach-inline">${attachDivs}</div>`;
  }

  row.innerHTML = `<div class="avatar">你</div><div class="user-content-wrapper"><div class="bubble">${bubbleHtml || "（空消息）"}</div></div>`;
  if (text) {
    const wrapper = row.querySelector(".user-content-wrapper");
    wrapper.appendChild(buildCopyButton(() => text, "复制这条输入"));
  }
  $("chatInner").appendChild(row);
  scrollBottom(true);   // 自己刚发的话，必须让用户看到
}

// 剪贴板写入共用一条路径：局域网 http 页面不是安全上下文，没有 clipboard API，
// 退回 textarea+execCommand。
async function writeClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (_) { /* 忽略 */ }
    document.body.removeChild(ta);
  }
}

// 悬停出现的"复制"按钮：复制这条输入的全文。
// 复制源用发送时的原文（不是气泡 textContent——那会把附件的文件名/下载文案混进来）。
function buildCopyButton(getText, label) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "msg-copy-btn";
  btn.innerHTML = iconLabel("i-copy", "复制");
  btn.title = label;
  btn.addEventListener("click", async () => {
    const text = (getText() || "").trim();
    if (!text) return;
    await writeClipboard(text);
    btn.innerHTML = iconLabel("i-check", "已复制");
    btn.classList.add("copied");
    setTimeout(() => { btn.innerHTML = iconLabel("i-copy", "复制"); btn.classList.remove("copied"); }, 1400);
  });
  return btn;
}

// 每个代码块一份"复制代码"：按钮挂在该块的表头条（lang 行）里，
// 且在 <code> 元素之外——复制文本永远取 code 的 textContent，纯净代码，
// 不会把"✓ 已复制"这类按钮文案混进下一次复制。
// 流式输出每批都整段重渲染气泡，所以 setBubbleText 里重复调用本函数即可。
function decorateCodeBlocks(root) {
  root.querySelectorAll(".md-code-block").forEach((block) => {
    if (block.querySelector(".code-copy-btn")) return;
    let head = block.querySelector(".md-code-lang");
    if (!head) {
      head = document.createElement("div");
      head.className = "md-code-lang";
      block.insertBefore(head, block.firstChild);
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "code-copy-btn";
    btn.innerHTML = iconLabel("i-copy", "复制代码");
    btn.title = "复制这个代码块";
    btn.addEventListener("click", async () => {
      const code = block.querySelector("pre code") || block.querySelector("code");
      const text = ((code && code.textContent) || "").replace(/\s+$/, "");
      if (!text) return;
      await writeClipboard(text);
      btn.innerHTML = iconLabel("i-check", "已复制");
      btn.classList.add("copied");
      setTimeout(() => { btn.innerHTML = iconLabel("i-copy", "复制代码"); btn.classList.remove("copied"); }, 1400);
    });
    head.appendChild(btn);
  });
}

function addAgentBubble() {
  removeWelcome();
  const row = el("div", "msg-row agent");
  const avatar = document.createElement("div");
  avatar.className = "avatar"; avatar.textContent = "AI";
  row.appendChild(avatar);

  const wrapper = document.createElement("div");
  wrapper.className = "agent-content-wrapper";
  row.appendChild(wrapper);

  const indicator = document.createElement("div");
  indicator.className = "generating-indicator"; indicator.textContent = "正在生成回复…";
  // 这行是"正在发生的事"，不是布局的一部分：读屏软件要能听见它出现和消失
  indicator.setAttribute("role", "status");
  indicator.setAttribute("aria-live", "polite");
  wrapper.appendChild(indicator);

  const bubble = document.createElement("div");
  // md：AI 输出按 Markdown 渲染（用户气泡保持纯文本 pre-wrap）
  bubble.className = "bubble md";
  wrapper.appendChild(bubble);
  // 整条回复的复制按钮已移除：复制需求由每个代码块的"复制代码"覆盖

  $("chatInner").appendChild(row);
  scrollBottom(true);

  currentBubble = bubble;
  bubbleText = '';
  currentIndicator = indicator;
  hasReceivedToken = false;
  return currentBubble;
}

function setBubbleText(bubble, text) {
  bubbleText = text;
  hasReceivedToken = true;
  if (currentIndicator) currentIndicator.style.display = 'none';
  // AI 输出按 Markdown 渲染（纯文本错误/停止消息走 Markdown 无副作用）
  bubble.innerHTML = `<div class="md-content">${renderMarkdown(text)}</div>`;
  decorateCodeBlocks(bubble);
  scrollBottom();
}

function addMetaLine(text) {
  const div = el("div", "meta-line");
  div.textContent = text;
  $("chatInner").appendChild(div);
  scrollBottom();
}

// ==================== 附件处理 ====================
function addAttachment(file, displayName) {
  const url = URL.createObjectURL(file);
  const name = displayName || file.name || "unnamed";
  const isImage = file.type ? file.type.startsWith("image/") : IMAGE_EXTS.includes(getExt(name));
  pendingAttachments.push({ file, url, name, isImage });
}

$("attachBtn").addEventListener("click", () => $("fileInput").click());

$("fileInput").addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  for (const file of files) addAttachment(file);
  renderAttachPreview();
  e.target.value = "";
});

$("msgInput").addEventListener("paste", (e) => {
  if (taskMode) return;
  const items = (e.clipboardData && e.clipboardData.items) || [];
  const imageFiles = [];
  for (const item of items) {
    if (item.kind === "file" && typeof item.type === "string" && item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) imageFiles.push(f);
    }
  }
  if (!imageFiles.length) return;
  e.preventDefault();
  const ts = Date.now();
  imageFiles.forEach((file, i) => {
    const ext = pickImageExt(file.type);
    const autoName = `pasted-${ts}${imageFiles.length > 1 ? "-" + (i + 1) : ""}.${ext}`;
    const rawName = (file.name || "").trim();
    const name = (rawName && rawName !== "image.png" && rawName !== "blob") ? rawName : autoName;
    addAttachment(file, name);
  });
  renderAttachPreview();
});

function renderAttachPreview() {
  const container = $("attachItems");
  container.innerHTML = "";
  if (!pendingAttachments.length) { $("attachPreview").classList.add("hidden"); return; }
  $("attachPreview").classList.remove("hidden");
  pendingAttachments.forEach((att, idx) => {
    const item = el("div", "attach-item");
    let thumbHtml = att.isImage
      ? `<img src="${escapeHtml(att.url)}" alt="" class="attach-thumb" />`
      : `<span class="attach-file-icon">${iconHtml("i-doc")}</span>`;
    const sizeKB = (att.file.size / 1024).toFixed(1);
    item.innerHTML = `${thumbHtml}<span class="attach-name">${escapeHtml(att.name)} (${sizeKB} KB)</span>
      <button class="attach-remove-btn" data-idx="${idx}" title="移除">×</button>`;
    container.appendChild(item);
  });
  container.querySelectorAll(".attach-remove-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.dataset.idx, 10);
      URL.revokeObjectURL(pendingAttachments[idx].url);
      pendingAttachments.splice(idx, 1);
      renderAttachPreview();
    });
  });
}

// ==================== ZWCAD 选区状态（独立于输入框） ====================
// 语义：选区是一次性选择 + 持续引用。用户选完之后可以在接下来的
// 任何消息里用"这几根/它们/选中的这些"指代，直到用户重新选或清除。
let zwcadSelection = { handles: [], entities: [], document: "", active: false };

function paintZwcadSelection() {
  const bar = $("zwcadSelectionBar");
  const text = $("zwcadSelectionText");
  const clearBtn = $("zwcadClearSelectionBtn");
  if (!bar || !text) return;

  // 只在 chat 模式下显示（task 模式才需要，或者你想 chat 也支持就删掉这个判断）
  // bar.classList.remove("hidden");  // 若希望始终显示就用这行
  // 若只想在 task 模式显示：
  bar.classList.toggle("hidden", !taskMode);

  if (!zwcadSelection.active || !zwcadSelection.handles.length) {
    text.textContent = "未选择图元（先在 ZWCAD 里框选）";
    text.classList.remove("active");
    if (clearBtn) clearBtn.classList.add("hidden");
    return;
  }

  const preview = zwcadSelection.handles.slice(0, 3).join("、")
    + (zwcadSelection.handles.length > 3
        ? ` 等 ${zwcadSelection.handles.length} 个`
        : "");
  text.textContent = `已选 ${zwcadSelection.handles.length} 个图元：${preview}`;
  text.classList.add("active");
  if (clearBtn) clearBtn.classList.remove("hidden");
}

async function pickZwcadSelection() {
  const btn = $("zwcadPickBtn");
  const text = $("zwcadSelectionText");
  if (!btn || btn.disabled) return;

  btn.disabled = true;
  const originalText = btn.textContent;
  btn.textContent = "读取中…";
  if (text) text.textContent = "正在读取 ZWCAD 选区…";

  try {
    const r = await fetch("/api/zwcad/selection");
    const data = await r.json().catch(() => ({}));
    if (!data.ok) {
      toast("读取选区失败：" + (data.error || "未知错误"), { kind: "error" });
      zwcadSelection = { handles: [], entities: [], document: "", active: false };
     } else {
     	 if (Array.isArray(data.warnings) && data.warnings.length) {
        console.warn("[zwcad selection] 后端报告了读取警告：", data.warnings);
        // 警告不能只进 console（用户看不见），要弹出来
        toast("读取选区时的警告：" + data.warnings.join("；"), { kind: "warn", duration: 8000 });
      }
      const hasHandles = (data.handles || []).length > 0;
      zwcadSelection = {
        handles: data.handles || [],
        entities: data.entities || [],
        document: data.document || "",
        active: hasHandles,
      };
      if (!hasHandles) {
        toast("ZWCAD 里没有选中的图元。请先在 ZWCAD 里框选，然后重新点「框选图元」。", { kind: "warn" });
      }
    }
  } catch (e) {
    toast("读取选区失败：" + e.message, { kind: "error" });
    zwcadSelection = { handles: [], entities: [], document: "", active: false };
  } finally {
    btn.disabled = false;
    btn.textContent = originalText;
    paintZwcadSelection();
  }
}

function clearZwcadSelection() {
  zwcadSelection = { handles: [], entities: [], document: "", active: false };
  paintZwcadSelection();
}

function zwcadSelectionPrefix() {
  if (!zwcadSelection.active || !zwcadSelection.handles.length) return "";
  // 带上图层名：图纸是按图层分层的，图层名往往就是零件名（LAYER_A…），
  // 只给句柄的话模型只能猜"这几根"到底是哪几根。
  const ents = (zwcadSelection.entities || []).filter((e) => e && e.handle);
  const parts = ents.length
    ? ents.map((e) => `${e.handle}${e.layer ? "(" + e.layer + ")" : ""}${e.type ? "<" + e.type + ">" : ""}`)
    : (zwcadSelection.handles || []).slice();
  return `[selected: ${parts.join(", ")}] `;
}

// 事件绑定
$("zwcadPickBtn").addEventListener("click", pickZwcadSelection);
$("zwcadClearSelectionBtn").addEventListener("click", clearZwcadSelection);

// ==================== 发送消息 ====================
// ==== [SENDMSG-BEGIN] 发给模型的那句话怎么拼（纯函数，tests/frontend/SENDMSG.js）====
// send() 里的三种情形要分清楚：纯文本、文本+附件、只发文件。
// "只发文件"那句是**替用户向模型说明**的（用户没打字，但模型得知道收到了什么），
// 拼错一次就是模型对着空消息瞎猜。前缀（CAD 选中的句柄+图层）单独传进来，
// 是为了让这个函数保持纯：默认值才去读全局选中状态。
function agentMessageFor(text, uploadedNames, prefix = zwcadSelectionPrefix()) {
  const names = uploadedNames || [];
  if (!names.length) return prefix + text;
  const fileList = names.map((n) => `uploads/${n}`).join(", ");
  return text
    ? `${prefix}${text}\n\n[系统提示：用户已上传文件 ${fileList}，可用 read_uploaded_image / list_uploads 工具查看]`
    : `${prefix}用户上传了文件 ${fileList}（路径见上），请分析并处理。`;
}
// ==== [SENDMSG-END] ====

async function send() {
  if (!sessionId) { toast("未选择对话，请刷新页面或点击“＋ 新对话”。", { kind: "warn" }); return; }
  const input = $("msgInput");
  const text = input.value.trim();

  // 任务模式：应答走任务通道（submitTaskResponse），根本不碰 /api/chat
  if (await sendTaskReply(input, text)) return;
  if (busy) return;

  const attachments = pendingAttachments.slice();
  if (!text && !attachments.length) return;

  busy = true;
  $("sendBtn").disabled = true;
  $("sendBtn").classList.add("hidden");
  showStopButton();
  input.value = "";
  autoGrowInput();

  try {
    const uploadResults = await uploadPendingAttachments(attachments);
    const uploadedNames = uploadResults.filter(Boolean).map((r) => r.filename);
    const imageUrls = [];
    attachments.forEach((att, i) => {
      const r = uploadResults[i];
      if (r && att.isImage && r.path) imageUrls.push(r.path);
    });

    pendingAttachments = [];
    $("attachPreview").classList.add("hidden");

    const displayText = text || `发送了 ${uploadedNames.length ? uploadedNames.join(", ") : "文件"}`;
    const displayAttachments = attachments.map((a, i) => {
      const r = uploadResults[i];
      return {
        name: r ? r.filename : a.name,
        url: r ? r.preview_data_url : a.url,
        downloadUrl: r ? `/file/${sessionId}/${r.filename}` : a.url,
        isImage: a.isImage,
        canRender: !!(r ? r.preview_data_url : a.url),
      };
    });
    addUserMsg(displayText, displayAttachments);
    maybeSetSessionTitle(text || uploadedNames[0] || "");

    resetProcess();
    ensureProcessContainer();
    const bubble = addAgentBubble();

    try {
      const resp = await fetch(`/api/chat/${sessionId}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: agentMessageFor(text, uploadedNames), image_urls: imageUrls }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      await readSseStream(resp.body, (ev) => handleEvent(ev, bubble));
    } catch (e) {
      setBubbleText(bubble, `请求失败：${e.message}`);
      // 出错的气泡不能和正常回复长得只隔一个 ❌：太容易看漏
      if (bubble) bubble.classList.add("error");
    }
  } finally {
    busy = false;
    $("sendBtn").disabled = false;
    $("sendBtn").classList.remove("hidden");
    hideStopButton();
    refreshStats();
    loadSessionList();
  }
}

// 任务模式下这句该怎么交；返回 true 表示"这次发送已被任务通道接管"。
// 三条拦路都有实据：没在等应答、原样重发信号回填句、表单类检查点吞自由文本。
async function sendTaskReply(input, text) {
  if (!taskMode) return false;
  if (!taskWaiting) return true;
  // 分诊判成"还得再问清"时，会话里那句原话会被回填进输入框供人改写。
  // 原样再发一遍只会让分诊再问一遍，所以直接提醒改，不白跑一次模型。
  if (text && text === (lastTaskSignal || "") && input.dataset.fromSignal === "1") {
    toast("上面这句刚才已经回过、还没说清要改什么；请在它后面补上具体数值再发。", { kind: "warn" });
    return true;
  }
  // 表单/指引在等的时候，底部输入框只当"逃生口"用：服务端对这几类检查点只收 fields，
  // 这句话里的字会被整段丢掉、当成"全部用默认值"。只有明确说了默认才放行，
  // 其余把表单窗口打开——输入框里的话原样留着，让用户贴进表单再提交。
  const pendingItem = findRailInput(lastCpId);
  if (pendingItem && !pendingItem.resolved
      && (pendingItem.mode === "form" || pendingItem.mode === "guide"
          || pendingItem.mode === "multi_guide")
      && !textMeansUseDefaults(text)) {
    toast("这一问要在参数表单里填：想整张沿用现值，点右栏「全部用默认值」或回复「用默认值」。");
    openCheckpointForm(pendingItem);
    return true;
  }
  if (input.dataset.fromSignal !== "1") delete input.dataset.fromSignal;
  input.value = "";
  autoGrowInput();
  lockInput("任务执行中，请等待…");
  await submitTaskResponse(zwcadSelectionPrefix() + text);
  return true;
}

// 逐个上传待发附件；失败的位次留 null（下面按位次对齐回附件，不能塌位）
async function uploadPendingAttachments(attachments) {
  const uploadResults = [];
  for (const att of attachments) {
    // 前端先拦一道：和后端 MAX_UPLOAD_BYTES 同值，避免白等一大坨字节只换来 413
    if (att.file.size > MAX_UPLOAD_BYTES) {
      toast(`${att.name} 超过 ${MAX_UPLOAD_BYTES / (1024 * 1024)}MB 上限，已跳过（可压缩或拆分后再传）`, { kind: "error" });
      addMetaLine(`${att.name} 过大，已跳过`);
      uploadResults.push(null);
      continue;
    }
    addMetaLine(`正在上传 ${att.name}…`);
    const result = await uploadFile(att.file, att.name);
    uploadResults.push(result);
    if (result) addMetaLine(`已上传：${result.filename}（${(result.size_bytes / 1024).toFixed(1)} KB)→ uploads/${result.filename}`);
    else addMetaLine(`${att.name} 上传失败（原因见右下角提示）`);
  }
  return uploadResults;
}

// SSE 按空行切帧，一帧里可能有多行 `data: {}`；解不开的那行丢掉（继续读别帧），
// 不能因为服务端多打了一行心跳或半截 JSON 就把整轮回复打断。
async function readSseStream(body, onEvent) {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const chunk = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      for (const line of chunk.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        let ev;
        try { ev = JSON.parse(line.slice(6)); } catch { continue; }
        onEvent(ev);
      }
    }
  }
}

async function maybeSetSessionTitle(text) {
  if (!text || !sessionId) return;
  const row = document.querySelector(`.session-item[data-sid="${sessionId}"]`);
  // 任务会话的标题由任务定，不跟首句改；认行的 .is-task，不认标题里的 📋 字符
  if (row && row.classList.contains("is-task")) return;
  const currentTitle = row ? (row.querySelector(".session-item-title")?.textContent || "") : "";
  if (currentTitle && currentTitle !== "新对话") return;
  const title = text.replace(/\s+/g, " ").trim().slice(0, 20);
  if (!title) return;
  try {
    await fetch(`/api/session/${sessionId}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
  } catch { /* 忽略 */ }
}

// 与 server.py 的 MAX_UPLOAD_BYTES 保持一致
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;

async function uploadFile(file, name, sid) {
  const target = sid || sessionId;
  if (!target) return null;
  try {
    const formData = new FormData();
    formData.append("file", file, name || file.name || "unnamed");
    const r = await fetch(`/api/upload/${encodeURIComponent(target)}`, { method: "POST", body: formData });
    if (!r.ok) {
      // 不能只抛 HTTP 状态码（用户看到的就一句"上传失败"）。
      // 服务端带 reason 的（如超 50MB 上限）要原样弹出来。
      let detail = `HTTP ${r.status}`;
      try { detail = (await r.json()).detail || detail; } catch { /* 非 JSON 响应 */ }
      toast(`上传 ${name || file.name} 失败：${detail}`, { kind: "error" });
      return null;
    }
    return await r.json();
  } catch (e) {
    toast(`上传 ${name || file.name} 失败：${e.message}`, { kind: "error" });
    return null;
  }
}

// ==================== 🛠️ SSE 事件处理（核心修复区） ====================
function handleEvent(ev, bubble) {
  // 与任务侧同一套做法：查表，不写到底的 switch（见 TASK_EVENT_HANDLERS 那段说明）
  const fn = CHAT_EVENT_HANDLERS[ev.type];
  if (fn) fn(ev, bubble);
}

// 聊天（主对话）事件 → 处理函数。具名函数必须真有其人，重复键也算问题——
// 都由 devtools/frontend_inventory.py 数、tests/test_frontend_inventory.py 盯。
const CHAT_EVENT_HANDLERS = {
  turn_start: () => {},          // 明确不处理：本轮开始没有要改的 UI
  thinking: onThinkingEvent,
  reasoning: onReasoningEvent,
  llm_speed: onLlmSpeedEvent,
  tool_call_start: onToolCallStartEvent,
  tool_result: onToolResultEvent,
  final_answer: onFinalAnswerEvent,
  stopped: onStoppedEvent,
  turn_stats: () => refreshStats(),   // 服务端已把本轮写入总量，这里拉回权威值
  error: onErrorEvent,
};

function onThinkingEvent(ev, bubble) {
  // 正文流（可能夹带模型自己写的 <think> 标签，交给 processThinkingChunk 切分）
  _markOutput("thinking");   // 正文截断工具批次
  processThinkingChunk(ev.content || "");
}

function onReasoningEvent(ev, bubble) {
  // 后端单独回传的思考流（delta.reasoning_content）：这才是真正的思考过程，
  // 思考过程不能靠模型自己写 <think> 标签才看得见，所以有独立事件。
  // 每段连续的 reasoning 是一个思考块；appendToThink 会在没有 live 块时新建。
  _markOutput("reasoning");  // 思考截断工具批次
  if (ev.content) appendToThink(ev.content);
}

function onLlmSpeedEvent(ev, bubble) {
  // ✅ 上下文窗口 = 这次调用送进模型的 prompt 大小（不是累计值）
  paintContextWindow(ev.prompt_tokens);
  // ✅ 实时更新速度面板
  setSpeedDisplay(ev.tps, {
    output_tokens: ev.output_tokens,
    gen_sec: ev.gen_sec,
    prompt_tokens: ev.prompt_tokens,
    estimated: !!ev.estimated,
    prompt_estimated: !!ev.prompt_estimated,
    output_estimated: !!ev.output_estimated,
    turn_prompt_tokens: ev.turn_prompt_tokens,
  });
  // ✅ 统计栏用"本轮累计"而不是单次调用，否则会被最后一次调用覆盖
  updateLiveTurn(
    ev.turn_prompt_tokens != null ? ev.turn_prompt_tokens : ev.prompt_tokens,
    ev.turn_output_tokens != null ? ev.turn_output_tokens : ev.output_tokens,
    ev.turn_estimated != null ? !!ev.turn_estimated : !!ev.estimated);
}

function onToolCallStartEvent(ev, bubble) {
  // 工具行：名称 + 参数摘要 + 展开后的输入/输出卡。
  // 思考流在工具调用前也要定型，否则它会一直"live"着。
  finishThinking();
  addToolRow(ev.name, ev.args);
}

function onToolResultEvent(ev, bubble) {
  // 优先按名字定位工具行；后端没给名字时退回"最早的 running 行"
  finishThinking();
  let entry = null;
  if (ev.name) {
    for (const id in toolRows) if (toolRows[id].name === ev.name && toolRows[id].row.classList.contains("running")) { entry = toolRows[id]; break; }
  }
  if (!entry) entry = takeRunningToolRow();
  finishToolRow(entry, ev.content, !!ev.error);
  // present 工具：把声明的交付文件渲染成文件卡片（打开/预览 + 下载），
  // 这是"写文件交付"的呈现方式——文件是磁盘上真实存在的，卡片是入口。
  if (ev.name === "present" && !ev.error) renderPresentedFiles(ev.content);
  _markOutput("tool");   // 工具结果不截断批次（下一个工具调用仍是同批）
}

function onFinalAnswerEvent(ev, bubble) {
  _markOutput("answer");  // 答案截断工具批次
  if (thinkBuffer) processThinkingChunk(''); finishThinking();
  if (currentIndicator) currentIndicator.style.display = 'none';
  if (currentBubble && !hasReceivedToken) currentBubble.innerHTML = '';
  collapseProcess();
  // AI 输出按 Markdown 渲染（流式时已渲染过，这里是最终定稿）
  if (currentBubble) {
    if (bubbleText) currentBubble.innerHTML = `<div class="md-content">${renderMarkdown(bubbleText)}</div>`;
  }
  if (currentBubble) currentBubble.classList.remove("streaming");

  if (ev.downloads && ev.downloads.length) {
    const downloadDiv = document.createElement("div");
    downloadDiv.className = "msg-downloads";
    ev.downloads.forEach((dl) => {
      const a = document.createElement("a");
      a.href = dl.url; a.download = dl.filename; a.className = "download-btn";
      a.innerHTML = iconLabel("i-download", `下载 ${dl.filename}`); a.target = "_blank"; a.rel = "noopener";
      downloadDiv.appendChild(a);
    });
    bubble.appendChild(downloadDiv);
  }

  if (ev.elapsed_sec != null) {
    // final_answer 的 usage 已带整轮缓存命中（cached_tokens / cache_prompt_tokens，
    // 后端按所有 LLM 调用的 cache_read 求和，口径统一），直接用它算命中率
    const meta = usageMetaText(ev.usage, ev.elapsed_sec);
    if (meta) addMetaLine(meta);
    // ✅ 整轮累计值（final_answer 的 usage 已由后端按每次 LLM 调用求和）
    if (ev.usage) {
      updateLiveTurn(ev.usage.prompt, ev.usage.completion, !!ev.usage.estimated);
    }
  }
}

function onStoppedEvent(ev, bubble) {
  if (thinkBuffer) processThinkingChunk(''); finishThinking();
  if (currentIndicator) currentIndicator.style.display = 'none';
  if (currentBubble) currentBubble.classList.remove("streaming");
  if (currentBubble && !hasReceivedToken) setBubbleText(currentBubble, "已停止生成");
  else if (currentBubble) addMetaLine("已停止生成");
  // 中止前模型已经消耗的 token 也要计入统计
  if (ev.usage) {
    updateLiveTurn(ev.usage.prompt, ev.usage.completion, !!ev.usage.estimated);
  }
}

function onErrorEvent(ev, bubble) {
  setBubbleText(bubble, String(ev.content || ""));
  if (bubble) bubble.classList.add("error");
}

// ==================== ZWCAD 实时联动（发现 / 勾选 / 绑定） ====================
const zwcad = {
  docs: [],          // 后端探测到的、ZWCAD 里正开着的文档
  selected: {},      // document -> 条目：弹窗里的勾选态（未提交）
  bindings: [],      // 服务端已生效的绑定（Agent 能操作的文档）
  max: 3,
  running: false,
  probing: false,
  error: "",
  hint: "",
  link: null,
};

function zwcadLabel(d) {
  if (!d) return "(未知文档)";
  if (d.name) return d.name;
  return String(d.document || "").split(/[\\/]/).pop() || "(未命名图纸)";
}

function zwcadBadgeText() {
  const n = zwcad.bindings.length;
  if (!n) return { text: "未连接", cls: "off" };
  if (!zwcad.running && !zwcad.probing) return { text: `绑定 ${n} · ZWCAD 未开`, cls: "warn" };
  return { text: `联动 ${n}`, cls: "on" };
}

function paintZwcadBadge() {
  const badge = $("zwcadBadge");
  if (!badge) return;
  const { text, cls } = zwcadBadgeText();
  badge.textContent = text;
  badge.className = `zwcad-badge ${cls}`;
  badge.title = zwcad.bindings.length
    ? "已绑定：" + zwcad.bindings.map(zwcadLabel).join("、")
    : "点击选择要在 ZWCAD 里实时联动的文档";
}

function setZwcadBindings(bindings, max) {
  zwcad.bindings = Array.isArray(bindings) ? bindings.slice(0, zwcad.max) : [];
  if (max) zwcad.max = max;
  zwcad.selected = {};
  for (const b of zwcad.bindings) {
    if (b && b.document) zwcad.selected[b.document] = b;
  }
  paintZwcadBadge();
}

function zwcadSelectedCount() {
  return Object.keys(zwcad.selected).length;
}

async function zwcadProbe() {
  zwcad.probing = true;
  paintZwcadBadge();
  try {
    const r = await fetch("/api/zwcad/documents");
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || data.error || `HTTP ${r.status}`);
    zwcad.docs = Array.isArray(data.documents) ? data.documents : [];
    zwcad.running = !!data.running;
    zwcad.error = data.error || "";
    zwcad.hint = data.hint || "";
    zwcad.link = data.link || null;
    zwcad.max = data.max_bind || zwcad.max;
  } catch (e) {
    zwcad.docs = [];
    zwcad.running = false;
    zwcad.error = `检测失败：${e.message}`;
    zwcad.hint = "确认后端能访问 ZWCAD（需要 pywin32 + ZWCAD 已在桌面运行）。";
  } finally {
    zwcad.probing = false;
    paintZwcadBadge();
  }
}

function renderZwcadStatus() {
  const box = $("zwcadStatus");
  if (!box) return;
  const mode = zwcad.link && zwcad.link.mode ? zwcad.link.mode : "";
  const modeTag = mode ? `<span class="zwcad-mode">链路 ${escapeHtml(mode)}</span>` : "";
  if (zwcad.probing) {
    box.innerHTML = `<span class="zwcad-dot probing"></span>正在检测 ZWCAD…${modeTag}`;
    return;
  }
  // MCP 链路失败原因（zwcad.link.note）：之前没显示，导致只看到"链路 bridge"却不知道为啥
  const mcpNote = (mode === "bridge" && zwcad.link && zwcad.link.note)
    ? `<div class="zwcad-status-detail">MCP 未启用：${escapeHtml(zwcad.link.note)}</div>` : "";
  if (zwcad.running) {
    box.innerHTML = `<span class="zwcad-dot ok"></span>已连接 ZWCAD，发现 ${zwcad.docs.length} 个打开的文档`
      + `（本对话已绑定 ${zwcad.bindings.length}/${zwcad.max}）${modeTag}${mcpNote}`;
    return;
  }
  box.innerHTML = `<span class="zwcad-dot err"></span>未检测到正在运行的 ZWCAD${modeTag}`
    + mcpNote
    + `<div class="zwcad-status-detail">${escapeHtml(zwcad.error || "")}`
    + (zwcad.hint ? `<br/>${escapeHtml(zwcad.hint)}` : "") + `</div>`;
}

function renderZwcadDocs() {
  const host = $("zwcadDocs");
  if (!host) return;
  host.innerHTML = "";

  if (zwcad.probing) {
    host.innerHTML = `<div class="zwcad-empty">检测中…</div>`;
    return;
  }
  if (!zwcad.running) {
    host.innerHTML = `<div class="zwcad-empty">请先在桌面打开 ZWCAD 并加载图纸，再点“刷新列表”。<br/>`
      + `（ZWCAD 没开时，Agent 仍会用 ezdxf 正常生成 DXF 文件，互不影响。）</div>`;
  } else if (!zwcad.docs.length) {
    host.innerHTML = `<div class="zwcad-empty">ZWCAD 已启动，但还没有打开任何图纸。</div>`;
  } else {
    const full = zwcadSelectedCount() >= zwcad.max;
    for (const d of zwcad.docs) {
      const key = d.document || d.full_name || d.name;
      const checked = !!zwcad.selected[key];
      const locked = !checked && full;
      const row = document.createElement("label");
      row.className = "zwcad-doc-row" + (checked ? " checked" : "") + (locked ? " locked" : "");
      row.title = d.full_name || d.document || "";
      const tags = [];
      if (d.active) tags.push(`<span class="zwcad-tag">活动</span>`);
      if (typeof d.entity_count === "number") tags.push(`<span class="zwcad-tag">${d.entity_count} 图元</span>`);
      if (d.saved === false) tags.push(`<span class="zwcad-tag warn">未保存</span>`);
      row.innerHTML = `<input type="checkbox" ${checked ? "checked" : ""} ${locked ? "disabled" : ""}/>`
        + `<span class="zwcad-doc-main"><span class="zwcad-doc-name">${escapeHtml(zwcadLabel(d))}</span>`
        + `<span class="zwcad-doc-path">${escapeHtml(d.full_name || d.document || "")}</span></span>`
        + `<span class="zwcad-doc-tags">${tags.join("")}</span>`;
      row.querySelector("input").addEventListener("change", (ev) => {
        if (ev.target.checked) {
          if (zwcadSelectedCount() >= zwcad.max) { ev.target.checked = false; return; }
          zwcad.selected[key] = {
            document: key, name: d.name || "", full_name: d.full_name || key,
            index: d.index, active: !!d.active, entity_count: d.entity_count,
          };
        } else {
          delete zwcad.selected[key];
        }
        renderZwcadDocs();
      });
      host.appendChild(row);
    }
  }

  // 已绑定但当前没在 ZWCAD 里打开的文档：单独列出来，允许解绑
  const openKeys = new Set(zwcad.docs.map((d) => d.document || d.full_name || d.name));
  const stale = zwcad.bindings.filter((b) => b && b.document && !openKeys.has(b.document)
    && !zwcad.docs.some((d) => (d.full_name || d.document) === b.full_name));
  if (stale.length && zwcad.running) {
    const tip = document.createElement("div");
    tip.className = "zwcad-stale";
    tip.textContent = "已绑定但当前未打开：" + stale.map(zwcadLabel).join("、") + "（重新打开或刷新后自动可用）";
    host.appendChild(tip);
  }
  updateZwcadFooter();
}

function updateZwcadFooter() {
  const hint = $("zwcadHint");
  const apply = $("zwcadApplyBtn");
  const unbind = $("zwcadUnbindBtn");
  const n = zwcadSelectedCount();
  if (hint) {
    hint.textContent = zwcadSelectedCount() >= zwcad.max && zwcad.running
      ? `已达上限：最多绑定 ${zwcad.max} 个文档`
      : `已选 ${n} 个 · 最多 ${zwcad.max} 个`;
    hint.classList.toggle("limit", n >= zwcad.max);
  }
  if (apply) {
    const same = n === zwcad.bindings.length
      && zwcad.bindings.every((b) => !!zwcad.selected[b.document]);
    apply.disabled = same || zwcad.probing;
    apply.textContent = n ? `绑定所选 (${n})` : "绑定所选";
  }
  if (unbind) unbind.disabled = !zwcad.bindings.length;
}

async function applyZwcadBindings(list) {
  if (!sessionId) { toast("还没有选择对话，请先新建对话。", { kind: "warn" }); return; }
  try {
    const r = await fetch(`/api/session/${encodeURIComponent(sessionId)}/zwcad_bindings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ documents: list }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    setZwcadBindings(data.bindings || [], data.max_bind);
    renderZwcadDocs();
    return true;
  } catch (e) {
    toast("绑定失败：" + e.message, { kind: "error" });
    return false;
  }
}

// 面板打开期间每 3 秒自动重新探测：ZWCAD 里新开的图纸、链路 mode 变化都会自动出现，
// 不用再手动刷新网页。用户勾选状态在 zwcad.selected 里，重渲染不会丢。
let zwcadPollTimer = null;
async function zwcadPollTick() {
  if (document.hidden) return;   // 后台标签页不探测
  if ($("zwcadModal").classList.contains("hidden")) { stopZwcadPoll(); return; }
  if (zwcad.probing) return;                    // 上一次探测还没回来，跳过这一次
  await zwcadProbe();
  renderZwcadStatus();
  renderZwcadDocs();
}
function startZwcadPoll() {
  stopZwcadPoll();
  zwcadPollTimer = setInterval(zwcadPollTick, 3000);
}
function stopZwcadPoll() {
  if (zwcadPollTimer) { clearInterval(zwcadPollTimer); zwcadPollTimer = null; }
}

async function openZwcadModal() {
  openModal("zwcadModal");
  await zwcadProbe();
  renderZwcadStatus();
  renderZwcadDocs();
  startZwcadPoll();
}

function closeZwcadModal() {
  stopZwcadPoll();
  closeModal("zwcadModal");
}

$("zwcadBtn").addEventListener("click", openZwcadModal);
$("zwcadCloseBtn").addEventListener("click", closeZwcadModal);
$("zwcadModal").addEventListener("click", (e) => { if (e.target.id === "zwcadModal") closeZwcadModal(); });
$("zwcadRefreshBtn").addEventListener("click", async () => {
  renderZwcadStatus();
  renderZwcadDocs();
  await zwcadProbe();
  renderZwcadStatus();
  renderZwcadDocs();
});
$("zwcadApplyBtn").addEventListener("click", async () => {
  await applyZwcadBindings(Object.values(zwcad.selected));
});
$("zwcadUnbindBtn").addEventListener("click", async () => {
  zwcad.selected = {};
  if (await applyZwcadBindings([])) renderZwcadDocs();
});

// ==================== 全局事件绑定 ====================
$("sendBtn").addEventListener("click", send);
$("msgInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
});
$("msgInput").addEventListener("input", autoGrowInput);

// 打字区滚动：用户翻上去看历史时停止自动跟随，出现"回到最新"按钮
$("chatScroll").addEventListener("scroll", () => {
  chatAutoFollow = chatPinnedToBottom();
  updateScrollBottomBtn();
}, { passive: true });

$("scrollBottomBtn").addEventListener("click", () => {
  chatAutoFollow = true;
  const box = $("chatScroll");
  if (box) box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
  updateScrollBottomBtn();
});

// 标签页切回来时立即刷一次会话状态（后台期间暂停的轮询不等下一个 5s 周期）
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) pollSessionStates();
});

// 底栏（附件预览/选区条/输入栏/只读条）或窗口尺寸一变，重新给按钮定位
window.addEventListener("resize", () => { positionScrollBtn(); });
if (window.ResizeObserver) {
  const chatBox = $("chatScroll");
  if (chatBox) new ResizeObserver(() => positionScrollBtn()).observe(chatBox);
}
$("accessSubmitBtn").addEventListener("click", submitAccess);
$("accessIdInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); submitAccess(); }
});

$("stopBtn").addEventListener("click", async () => {
  if (!sessionId) return;
  const btn = $("stopBtn");
  btn.disabled = true; btn.innerHTML = iconLabel("i-stop", "停止中…");
  try {
    const r = await fetch(`/api/chat/${sessionId}/stop`, { method: "POST" });
    if (!r.ok && r.status === 401) toast("访问未授权，请刷新页面重新输入准许 ID。", { kind: "error" });
  } catch (e) { console.error("停止请求失败:", e); }
  setTimeout(() => {
    if (busy) { btn.disabled = false; btn.innerHTML = iconLabel("i-stop", "停止"); }
  }, 5000);
});

$("newSessionBtn").addEventListener("click", async () => {
  if (busy) { toast("正在生成回复，请先停止或等它结束。", { kind: "warn" }); return; }
  detachTaskStream();
  taskMode = false; taskRunning = false; taskWaiting = false; lastCheckpointBox = null;
  refreshConsoleEntry();
  try {
    const r = await fetch("/api/session", { method: "POST" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    sessionId = data.session_id;
    showTaskRail(false);
    setZwcadBindings([]);
    $("chatInner").innerHTML = welcomeHTML();
    resetTokenStats();
    setSpeedDisplay(0, null);
    unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
    await loadSessionList();
    refreshStats();
  } catch (e) { toast("创建新对话失败：" + e.message, { kind: "error" }); }
});

$("newTaskBtn").addEventListener("click", openTaskPicker);

// 右栏清单的点击：一处委托，重新渲染不用重挂监听。
// 监听挂在 document 而不是 #taskLog——右栏在极窄屏幕下会退回中间列渲染（taskSurface），
// 挂在 #taskLog 上那些按钮就点不动了。用 .rail-step 划作用域，避开中间列同名的填表按钮。
document.addEventListener("click", (e) => {
  if (!e.target || !e.target.closest) return;
  const sec = e.target.closest(".rail-step");
  if (!sec) return;
  // 参数表单入口：还等着应答就打开表单，已经答过就打开只读回看；条目靠 data-cp 找回。
  const btn = e.target.closest(".rail-input-btn");
  if (btn) {
    const item = findRailInput(btn.dataset.cp === "" ? null : btn.dataset.cp);
    if (!item) return;
    openCheckpointForm(item);   // 统一入口：cp 一并带上（关窗后再开要接着上次填）
    return;
  }
  const head = e.target.closest(".rail-step-head");
  if (!head) return;
  // 没有交付物的步骤没有展开控件：表头是静态 div，点了什么也不做
  if (head.classList.contains("static")) return;
  const key = head.dataset.step;
  const wasOpen = head.getAttribute("aria-expanded") === "true";
  railToggled[key] = !wasOpen;
  renderRail();
});
$("taskModalCloseBtn").addEventListener("click", closeTaskPicker);
$("taskModal").addEventListener("click", (e) => { if (e.target.id === "taskModal") closeTaskPicker(); });
bindConsoleUi();

$("settingsBtn").addEventListener("click", () => {
  openModal("settingsModal");
  loadCatalogs();
  loadMultiLlmSettings();
  loadMemorySettings();
  // 先读设置再自动加载模型：表单填好生效后，loadLlmModels 用的是表单值（留空退回生效配置）
  loadLlmSettings().then(loadLlmModels);
});
// 带守卫的关闭：表单有未保存改动时先确认，不确认就不关。
// 三个关闭路径（✕ 按钮 / 点背景 / Esc）全走这一个函数，别各自直调 closeModal。
function closeSettingsGuarded() {
  if ((llmDirty() || multiLlmDirty() || embDirty())
      && !confirm("设置里有未保存的改动，关闭后会丢失。确定关闭？")) return false;
  closeModal("settingsModal");
  return true;
}
$("settingsCloseBtn").addEventListener("click", closeSettingsGuarded);
$("settingsModal").addEventListener("click", (e) => { if (e.target.id === "settingsModal") closeSettingsGuarded(); });

document.querySelectorAll(".settings-nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    const tab = btn.dataset.tab;
    document.querySelectorAll(".settings-nav-item").forEach((b) => {
      b.classList.toggle("active", b === btn);
      // 选中态不能只有颜色：读屏软件要能报出"现在在第几个标签"
      b.setAttribute("aria-selected", b === btn ? "true" : "false");
    });
    document.querySelectorAll(".settings-panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== tab));
  });
  // 标签组按左右箭头换页（role="tablist" 的常规键盘走法），Tab 不必把每个标签都过一遍
  btn.addEventListener("keydown", (e) => {
    const all = Array.from(document.querySelectorAll(".settings-nav-item"));
    const i = all.indexOf(btn);
    const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!d || all.length < 2) return;
    e.preventDefault();
    const next = all[(i + d + all.length) % all.length];
    next.focus();
    next.click();
  });
});

// ==================== LLM API 设置（读取 / 保存 / 测试 / 恢复默认） ====================
let llmEffectiveCfg = {};        // 最近一次拉到的生效配置（渲染「当前生效」用）
let llmSources = {};             // 逐字段来源：settings.json / 环境变量 / 内置默认
let llmDefaults = {};            // 服务端下发的内置默认（「恢复默认」填表用，前端不硬编码）
let llmBaseline = null;          // 加载时的表单快照，用于"未保存改动"检测
let llmKeyClearPending = false;  // 用户明确点过「清空 Key」：保存时才发空串（有意清空）

function llmFormValues() {
  return {
    base_url: ($("llmBaseInput") || {}).value || "",
    model: ($("llmModelInput") || {}).value || "",
    api_key: ($("llmKeyInput") || {}).value || "",
    temperature: parseFloat(($("llmTempInput") || {}).value),
    max_tokens: parseInt(($("llmMaxTokInput") || {}).value, 10),
    timeout: parseFloat(($("llmTimeoutInput") || {}).value),
    stream_usage: ($("llmUsageCheck") || {}).checked,
    thinking: !!(($("llmThinkingCheck") || {}).checked),
  };
}

function llmSnapshot() {
  const v = llmFormValues();
  v._keyClear = llmKeyClearPending;
  return v;
}

function llmDirty() {
  if (!llmBaseline) return false;
  return JSON.stringify(llmSnapshot()) !== JSON.stringify(llmBaseline);
}

function updateLlmDirtyMark() {
  const btn = $("llmSaveBtn");
  if (btn) btn.classList.toggle("dirty", llmDirty());
}

function markLlmSaved() {
  const k = $("llmKeyInput");
  if (k) k.value = "";   // Key 已落盘，输入框清空（掩码显示在下方），不占基线
  llmKeyClearPending = false;
  llmBaseline = llmSnapshot();
  updateLlmDirtyMark();
}

async function loadLlmSettings() {
  try {
    const r = await fetch("/api/settings");
    if (!r.ok) return;
    const data = await r.json();
    const c = data.llm || {};
    llmEffectiveCfg = c;
    llmSources = data.sources || {};
    llmDefaults = data.defaults || {};
    const base = $("llmBaseInput"), model = $("llmModelInput"), key = $("llmKeyInput");
    if (base) base.value = c.base_url || "";
    if (model) model.value = c.model || "";
    if (key) key.value = "";   // 回显只给掩码，避免把真实 key 明文留在输入框
    const t = $("llmTempInput"); if (t) t.value = c.temperature != null ? c.temperature : "";
    const mt = $("llmMaxTokInput"); if (mt) mt.value = c.max_tokens != null ? c.max_tokens : "";
    const to = $("llmTimeoutInput"); if (to) to.value = c.timeout != null ? c.timeout : "";
    const u = $("llmUsageCheck"); if (u) u.checked = c.stream_usage !== false;
    const th = $("llmThinkingCheck"); if (th) th.checked = c.thinking !== false;
    llmKeyClearPending = false;
    llmBaseline = llmSnapshot();
    updateLlmDirtyMark();
    renderEffectiveLlm();
  } catch { /* 忽略 */ }
}

// 「当前生效」不能是一坨纯文本（看不出每个值来自哪一层）：
// 现在是表格 + 来源徽章：settings.json / 环境变量 / 内置默认，三级优先级直接可视化。
function effSrcBadge(src) {
  const map = { "settings.json": "src-file", "环境变量": "src-env", "内置默认": "src-default" };
  if (!map[src]) return "";
  return `<span class="eff-src ${map[src]}">${src}</span>`;
}

function renderEffectiveLlm() {
  const eff = $("llmEffective");
  if (!eff) return;
  const c = llmEffectiveCfg;
  const rows = [
    ["Base URL", c.base_url, llmSources.base_url],
    ["Model", c.model, llmSources.model],
    ["温度", c.temperature, llmSources.temperature],
    ["Max tokens", c.max_tokens === 0 ? "0（不限）" : c.max_tokens, llmSources.max_tokens],
    ["超时", c.timeout + "s", llmSources.timeout],
    ["流式 usage", c.stream_usage ? "开" : "关", llmSources.stream_usage],
    ["模型思考", c.thinking === false ? "关" : "开", llmSources.thinking],
    ["API Key", c.api_key_masked || "（不校验）", llmSources.api_key],
  ];
  eff.innerHTML = '<table class="eff-table">' + rows.map(([label, val, s]) =>
    `<tr><th>${label}</th><td>${escapeHtml(String(val))}</td><td>${effSrcBadge((s || {}).source)}</td></tr>`
  ).join("") + "</table>";
}

function llmStatus(msg, cls) {
  const el = $("llmStatus");
  if (!el) return;
  el.textContent = msg || "";
  el.className = "llm-status" + (cls ? " " + cls : "");
}

// ==================== 自动加载模型清单 ====================
// 从当前 Base URL 拉 OpenAI 兼容的 /models，填进独立的「▼ 选模型」下拉（<select>）。
// （不用 <datalist> 的原生小箭头：贴在输入框右缘又和按钮挤在一起，点不中。）
// 服务端代理（/api/settings/models），api_key 不必暴露给浏览器网络层。
// 语义：表单里填了 base_url/api_key 就用表单的，留空则服务端退回当前生效配置。
// 加载失败只报状态、清掉旧清单，绝不阻断手输模型名——本地服务常不实现 /models。
const MODEL_PICK_PLACEHOLDER = '<option value="">选模型</option>';
async function loadModelList(pickId, baseUrl, apiKey, onStatus, btn) {
  const pick = $(pickId);
  if (pick) pick.innerHTML = MODEL_PICK_PLACEHOLDER;
  const btnLabel = btn ? btn.textContent : "";
  if (btn) btn.disabled = true;
  if (btn) btn.textContent = "获取中…";
  if (onStatus) onStatus("加载模型中…", "");
  try {
    const r = await fetch("/api/settings/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: baseUrl || "", api_key: apiKey || "" }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    if (data.ok && data.models && data.models.length) {
      if (pick) pick.innerHTML = MODEL_PICK_PLACEHOLDER + data.models
        .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
      if (onStatus) onStatus(`已加载 ${data.count} 个模型（右侧「选模型」下拉选择，也可手输）`, "ok");
    } else if (data.ok) {
      if (onStatus) onStatus("服务返回了空模型清单", "err");
    } else {
      if (onStatus) onStatus(`加载失败：${data.error || "未知错误"}（仍可手输模型名）`, "err");
    }
  } catch (e) {
    if (onStatus) onStatus(`加载失败：${e.message}（仍可手输模型名）`, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = btnLabel || "获取可用模型"; }
  }
}

// 「▼ 选模型」下拉：选中即回填 Model 输入框，下拉回到占位——输入框是唯一事实源，
// 两处都显示选中值迟早让人分不清哪个会被保存。
function wireModelPick(pickId, modelInputId, onDirty) {
  $(pickId) && $(pickId).addEventListener("change", (e) => {
    if (!e.target.value) return;
    const inp = $(modelInputId);
    if (inp) inp.value = e.target.value;
    e.target.value = "";
    if (onDirty) onDirty();
  });
}
wireModelPick("llmModelList", "llmModelInput", updateLlmDirtyMark);

// 主 LLM：打开设置面板时自动加载一次（用表单当前值，留空退回生效配置）
function loadLlmModels() {
  loadModelList(
    "llmModelList",
    ($("llmBaseInput") || {}).value,
    ($("llmKeyInput") || {}).value,
    llmStatus,
    $("llmModelLoadBtn"),
  );
}

// 保存：按"与加载时基线的差异"发字段，未动过的字段一律不碰。
// 注意：不能无条件发 api_key 空串（空串在服务端 = 清空），而 Key 输入框
// 回显永远是空的——那样"改个温度点保存"会把已存的 Key 一起抹掉。
// 现在的语义：输入非空 = 更新；空 + 点过「清空」= 清空；空且没动 = 不提交该字段。
async function saveLlmSettings() {
  const v = llmFormValues();
  if (v.base_url && !/^https?:\/\//.test(v.base_url)) {
    llmStatus("Base URL 需以 http:// 或 https:// 开头", "err");
    toast("Base URL 需以 http:// 或 https:// 开头", { kind: "error" });
    return;
  }
  const base = llmBaseline || {};
  const body = {};
  if (v.base_url !== base.base_url) body.base_url = v.base_url;   // 空串 = 清空，回退环境变量/默认
  if (v.model !== base.model) body.model = v.model;
  if (v.api_key) body.api_key = v.api_key;
  else if (llmKeyClearPending) body.api_key = "";
  if (!isNaN(v.temperature) && v.temperature !== base.temperature) body.temperature = v.temperature;
  if (!isNaN(v.max_tokens) && v.max_tokens !== base.max_tokens) body.max_tokens = v.max_tokens;
  if (!isNaN(v.timeout) && v.timeout !== base.timeout) body.timeout = v.timeout;
  body.stream_usage = v.stream_usage;
  body.thinking = v.thinking;
  $("llmSaveBtn").disabled = true;
  llmStatus("保存中…");
  try {
    const r = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || data.error || `HTTP ${r.status}`);
    llmStatus("已保存，下一轮对话即生效", "ok");
    markLlmSaved();
    loadLlmSettings();   // 刷新「当前生效」（来源徽章会随之变化）
  } catch (e) {
    llmStatus(`保存失败：${e.message}`, "err");
    toast("保存 LLM 设置失败：" + e.message, { kind: "error" });
  } finally {
    $("llmSaveBtn").disabled = false;
  }
}

$("llmSaveBtn") && $("llmSaveBtn").addEventListener("click", saveLlmSettings);

// 输入框里按 Enter 不能走原生 form 提交（= 整页刷新，设置白改）：直接保存。
$("llmSettingsForm") && $("llmSettingsForm").addEventListener("submit", (e) => {
  e.preventDefault();
  saveLlmSettings();
});
// 任何输入都刷新"未保存"标记（保存按钮的琥珀圈）
$("llmSettingsForm") && $("llmSettingsForm").addEventListener("input", updateLlmDirtyMark);

// 「恢复默认」：用服务端下发的内置默认值填表（含清空 Key——内置默认本就不校验 key）。
// 只填表不保存：用户还能改两笔再统一保存。
$("llmResetBtn") && $("llmResetBtn").addEventListener("click", () => {
  const d = llmDefaults;
  if (!Object.keys(d).length) return;
  $("llmBaseInput").value = d.base_url || "";
  $("llmModelInput").value = d.model || "";
  $("llmTempInput").value = d.temperature;
  $("llmMaxTokInput").value = d.max_tokens;
  $("llmTimeoutInput").value = d.timeout;
  $("llmUsageCheck").checked = d.stream_usage;
  $("llmThinkingCheck").checked = d.thinking !== false;
  $("llmKeyInput").value = "";
  llmKeyClearPending = true;
  llmStatus("已填入默认值，点「保存」后生效", "");
  updateLlmDirtyMark();
});

$("llmTestBtn") && $("llmTestBtn").addEventListener("click", async () => {
  const v = llmFormValues();
  if (v.base_url && !/^https?:\/\//.test(v.base_url)) {
    llmStatus("Base URL 需以 http:// 或 https:// 开头", "err");
    return;
  }
  $("llmTestBtn").disabled = true;
  llmStatus("测试连接中…（发一次最小补全）");
  try {
    const r = await fetch("/api/settings/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: v.base_url, model: v.model, api_key: v.api_key, timeout: 15 }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    if (data.ok) llmStatus(`连通成功：${data.model}（${data.latency_ms} ms）`, "ok");
    else llmStatus(String(data.error || ""), "err");
  } catch (e) {
    llmStatus(`测试失败：${e.message}`, "err");
  } finally {
    $("llmTestBtn").disabled = false;
  }
});

$("llmKeyToggleBtn") && $("llmKeyToggleBtn").addEventListener("click", () => {
  const key = $("llmKeyInput");
  const btn = $("llmKeyToggleBtn");
  if (!key || !btn) return;
  // 掩码走 CSS（-webkit-text-security）而不是 type=password——后者会触发
  // Edge/Chrome 的"保存密码"弹窗，还会把旁边的模型名当"用户名"抓走
  const hidden = key.classList.toggle("masked-key");
  btn.innerHTML = iconHtml(hidden ? "i-eye" : "i-eye-off", 14);
  btn.setAttribute("aria-label", hidden ? "显示 Key" : "隐藏 Key");
});

// 「清空 Key」：只作标记 + 清空输入框，真正清空发生在保存时（可以反悔）。
// 不点这个按钮而只是输入框为空 = "不动已存的 Key"，两者必须区分开。
$("llmKeyClearBtn") && $("llmKeyClearBtn").addEventListener("click", () => {
  const key = $("llmKeyInput");
  if (!key) return;
  key.value = "";
  llmKeyClearPending = true;
  llmStatus("已标记：保存时将清空 Key（回到不校验 key）", "");
  updateLlmDirtyMark();
});

// 手动刷新模型清单（改完 Base URL/Key 后点这里重新拉，不必重开面板）
$("llmModelLoadBtn") && $("llmModelLoadBtn").addEventListener("click", loadLlmModels);

// ==================== 长期记忆（embedding）设置 ====================
let embBaseline = null;        // 加载时的表单快照，用于"未保存改动"检测
let embKeyClearPending = false; // 明确点过「清空 Key」：保存时才发空串

function embFormValues() {
  return {
    base_url: ($("embBaseInput") || {}).value || "",
    model: ($("embModelInput") || {}).value || "",
    api_key: ($("embKeyInput") || {}).value || "",
  };
}

async function loadMemorySettings() {
  try {
    const r = await fetch("/api/settings/memory");
    if (!r.ok) return;
    const data = await r.json();
    const m = data.memory || {};
    const base = $("embBaseInput"), model = $("embModelInput"), key = $("embKeyInput");
    if (base) base.value = m.base_url || "";
    if (model) model.value = m.model || "";
    if (key) key.value = "";   // 回显只给掩码，真实 key 不留输入框
    embBaseline = { base_url: m.base_url || "", model: m.model || "", api_key: "" };
    embKeyClearPending = false;
    renderEmbEffective(m);
    updateEmbDirtyMark();
  } catch (e) { /* 设置页加载失败不阻塞其它页签 */ }
}

function renderEmbEffective(m) {
  const eff = $("embEffective");
  if (!eff) return;
  const badge = (on) => on
    ? '<span class="eff-src src-file">已配置</span>'
    : '<span class="eff-src src-default">默认</span>';
  eff.innerHTML = `<table class="eff-table">
    <tr><th>Base URL</th><td>${escapeHtml(String(m.base_url || ""))}</td><td>${badge(!!m.base_url)}</td></tr>
    <tr><th>Model</th><td>${escapeHtml(String(m.model || ""))}</td><td>${badge(!!m.model)}</td></tr>
    <tr><th>API Key</th><td>${escapeHtml(String(m.api_key_masked || "（不校验）"))}</td><td>${badge(!!m.api_key)}</td></tr>
  </table>`;
}

function embDirty() {
  if (!embBaseline) return false;
  const v = embFormValues();
  return v.base_url !== embBaseline.base_url
      || v.model !== embBaseline.model
      || (v.api_key !== "" )
      || embKeyClearPending;
}

function updateEmbDirtyMark() {
  const btn = $("embSaveBtn");
  if (btn) btn.classList.toggle("dirty", embDirty());
}

function embStatus(msg, cls) {
  const el = $("embStatus");
  if (!el) return;
  el.textContent = msg || "";
  el.className = "llm-status" + (cls ? " " + cls : "");
}

async function saveMemorySettings() {
  const v = embFormValues();
  if (v.base_url && !/^https?:\/\//.test(v.base_url)) {
    embStatus("Base URL 需以 http:// 或 https:// 开头", "err");
    toast("Embedding Base URL 需以 http:// 或 https:// 开头", { kind: "error" });
    return;
  }
  const base = embBaseline || {};
  const body = {};
  if (v.base_url !== base.base_url) body.base_url = v.base_url;
  if (v.model !== base.model) body.model = v.model;
  if (v.api_key) body.api_key = v.api_key;
  else if (embKeyClearPending) body.api_key = "";
  const btn = $("embSaveBtn");
  btn.disabled = true;
  embStatus("保存中…");
  try {
    const r = await fetch("/api/settings/memory", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || data.error || `HTTP ${r.status}`);
    embStatus("已保存，立即生效（无需重启）", "ok");
    embBaseline = { base_url: v.base_url, model: v.model, api_key: "" };
    embKeyClearPending = false;
    renderEmbEffective(data.memory || {});
    updateEmbDirtyMark();
  } catch (e) {
    embStatus(`保存失败：${e.message}`, "err");
    toast("保存长期记忆设置失败：" + e.message, { kind: "error" });
  } finally {
    btn.disabled = false;
  }
}

$("embSaveBtn") && $("embSaveBtn").addEventListener("click", saveMemorySettings);
// 表单 id 是 index.html 里那个 memorySettingsForm（早前写成 emb*，两边都有 && 兜底，
// 于是「Enter 保存」和「未保存标记随输入刷新」两条绑定静默不生效，还查不出来）。
$("memorySettingsForm") && $("memorySettingsForm").addEventListener("submit", (e) => { e.preventDefault(); saveMemorySettings(); });
$("memorySettingsForm") && $("memorySettingsForm").addEventListener("input", updateEmbDirtyMark);
$("embKeyToggleBtn") && $("embKeyToggleBtn").addEventListener("click", () => {
  const key = $("embKeyInput");
  const btn = $("embKeyToggleBtn");
  if (!key || !btn) return;
  const hidden = key.classList.toggle("masked-key");
  btn.innerHTML = iconHtml(hidden ? "i-eye" : "i-eye-off", 14);
  btn.setAttribute("aria-label", hidden ? "显示 Key" : "隐藏 Key");
});
$("embKeyClearBtn") && $("embKeyClearBtn").addEventListener("click", () => {
  const key = $("embKeyInput");
  if (!key) return;
  key.value = "";
  embKeyClearPending = true;
  embStatus("已标记：保存时将清空 Key（回到不校验 key）", "");
  updateEmbDirtyMark();
});

// ==================== 多 LLM API 设置（通用槽位 llm1 / llm2 / llm3） ====================
// 槽位干什么由任务模块决定（两角色互馈：actor→LLM1、critic→LLM2）。
const MULTI_LLM_ROLES = ["llm1", "llm2", "llm3"];
const slotLabel = (role) => role.toUpperCase();

function multiLlmRoleInputs(role) {
  // DOM id 一律是小写槽位名打头（llm1BaseInput / llm2BaseInput…）。
  // 旧实现把首字母转大写再拼（Llm1BaseInput），和 HTML 的 id 对不上，
  // 结果三个角色的表单全查不到元素、界面上配什么都没保存。以 HTML 为准。
  return {
    base: $(`${role}BaseInput`),
    model: $(`${role}ModelInput`),
    key: $(`${role}KeyInput`),
  };
}

let multiLlmCfg = {};                    // 最近一次拉到的多 LLM 生效配置
let multiLlmBaseline = null;             // 加载时的多 LLM 角色表单快照（未保存检测）
const multiLlmKeyClear = {
  llm1: false, llm2: false, llm3: false,
};

async function loadMultiLlmSettings() {
  try {
    const r = await fetch("/api/multi-llm");
    if (!r.ok) return;
    const data = await r.json();
    const m = data.multi_llm || {};
    multiLlmCfg = m;
    for (const role of MULTI_LLM_ROLES) {
      const c = m[role] || {};
      const { base, model, key } = multiLlmRoleInputs(role);
      if (base) base.value = c.base_url || "";
      if (model) model.value = c.model || "";
      if (key) key.value = "";   // 回显只给掩码，避免真实 key 留在输入框
      multiLlmKeyClear[role] = false;
    }
    multiLlmBaseline = multiLlmSnapshot();
    updateMultiLlmDirtyMark();
    renderEffectiveMultiLlm();
  } catch { /* 忽略 */ }
}

function multiLlmRoleValues(role) {
  const { base, model, key } = multiLlmRoleInputs(role);
  return {
    base_url: (base || {}).value || "",
    model: (model || {}).value || "",
    api_key: (key || {}).value || "",
  };
}

function multiLlmSnapshot() {
  const out = {};
  for (const role of MULTI_LLM_ROLES) {
    out[role] = Object.assign(multiLlmRoleValues(role), { _keyClear: multiLlmKeyClear[role] });
  }
  return out;
}

function multiLlmDirty() {
  if (!multiLlmBaseline) return false;
  return JSON.stringify(multiLlmSnapshot()) !== JSON.stringify(multiLlmBaseline);
}

function updateMultiLlmDirtyMark() {
  const btn = $("multiLlmSaveBtn");
  if (btn) btn.classList.toggle("dirty", multiLlmDirty());
}

function markMultiLlmSaved() {
  for (const role of MULTI_LLM_ROLES) {
    const { key } = multiLlmRoleInputs(role);
    if (key) key.value = "";
    multiLlmKeyClear[role] = false;
  }
  multiLlmBaseline = multiLlmSnapshot();
  updateMultiLlmDirtyMark();
}

// 「当前生效」：每个角色标出哪些字段是显式配置、哪些回退主 LLM 配置
// （同模型自协同）。旧版纯文本看不出这个区别——留空的字段其实一直在偷偷用主配置。
function renderEffectiveMultiLlm() {
  const eff = $("multiLlmEffective");
  if (!eff) return;
  const row = (label, val, configured) => {
    const badge = configured
      ? '<span class="eff-src src-file">显式配置</span>'
      : '<span class="eff-src src-default">回退主配置</span>';
    return `<tr><th>${label}</th><td>${escapeHtml(String(val || ""))}</td><td>${badge}</td></tr>`;
  };
  let html = '<table class="eff-table">';
  for (const role of MULTI_LLM_ROLES) {
    const c = multiLlmCfg[role] || {};
    const conf = c.configured || {};
    html += `<tr class="eff-role-row"><th colspan="3">${slotLabel(role)}</th></tr>`;
    html += row("Base URL", c.base_url, conf.base_url);
    html += row("Model", c.model, conf.model);
    html += row("API Key", c.api_key_masked, conf.api_key);
  }
  html += "</table>";
  eff.innerHTML = html;
}

function multiLlmStatus(role, msg, cls) {
  const el = $(`${role}Status`);
  if (!el) return;
  el.textContent = msg || "";
  el.className = "llm-status" + (cls ? " " + cls : "");
}

// 保存：按角色、按字段与基线做差异比较。没动过的字段不发（尤其 Key），
// 避免"顺手保存一次"把没填 Key 的角色清空掉。空串只在该字段确实被清空时发送。
async function saveMultiLlmSettings() {
  for (const role of MULTI_LLM_ROLES) {
    const v = multiLlmRoleValues(role);
    if (v.base_url && !/^https?:\/\//.test(v.base_url)) {
      multiLlmStatus(role, "Base URL 需以 http:// 或 https:// 开头", "err");
      toast(`${slotLabel(role)} 的 Base URL 需以 http:// 或 https:// 开头`, { kind: "error" });
      return;
    }
  }
  const base = multiLlmBaseline || {};
  const body = {};
  for (const role of MULTI_LLM_ROLES) {
    const v = multiLlmRoleValues(role);
    const b = base[role] || {};
    const rbody = {};
    if (v.base_url !== b.base_url) rbody.base_url = v.base_url;   // 空串 = 清空，回退主配置
    if (v.model !== b.model) rbody.model = v.model;
    if (v.api_key) rbody.api_key = v.api_key;
    else if (multiLlmKeyClear[role]) rbody.api_key = "";
    if (Object.keys(rbody).length) body[role] = rbody;
  }
  const btn = $("multiLlmSaveBtn");
  btn.disabled = true;
  const statusEl = $("multiLlmStatus");
  if (statusEl) { statusEl.textContent = "保存中…"; statusEl.className = "llm-status"; }
  try {
    const r = await fetch("/api/multi-llm", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || data.error || `HTTP ${r.status}`);
    if (statusEl) { statusEl.textContent = "已保存，多 LLM 任务下一轮即生效"; statusEl.className = "llm-status ok"; }
    markMultiLlmSaved();
    loadMultiLlmSettings();   // 刷新「当前生效」（显式/回退徽章会随之变化）
  } catch (e) {
    if (statusEl) { statusEl.textContent = `保存失败：${e.message}`; statusEl.className = "llm-status err"; }
    toast("保存多 LLM 设置失败：" + e.message, { kind: "error" });
  } finally {
    btn.disabled = false;
  }
}

$("multiLlmSaveBtn") && $("multiLlmSaveBtn").addEventListener("click", saveMultiLlmSettings);

// Enter 触发保存，而不是整页刷新（与主 LLM 表单同样的修复）
$("multiLlmForm") && $("multiLlmForm").addEventListener("submit", (e) => {
  e.preventDefault();
  saveMultiLlmSettings();
});
$("multiLlmForm") && $("multiLlmForm").addEventListener("input", updateMultiLlmDirtyMark);

// 「回退主配置」：清空三个角色的输入（= 全部回退主 LLM，同模型自协同），填表不保存。
$("multiLlmResetBtn") && $("multiLlmResetBtn").addEventListener("click", () => {
  for (const role of MULTI_LLM_ROLES) {
    const { base, model, key } = multiLlmRoleInputs(role);
    if (base) base.value = "";
    if (model) model.value = "";
    if (key) key.value = "";
    multiLlmKeyClear[role] = true;
  }
  const statusEl = $("multiLlmStatus");
  if (statusEl) { statusEl.textContent = "已清空，点「保存」后全部回退主配置"; statusEl.className = "llm-status"; }
  updateMultiLlmDirtyMark();
});

for (const role of MULTI_LLM_ROLES) {
  // 所有 id 都用小写角色名（与 index.html 一致），别再首字母大写
  $(`${role}TestBtn`) && $(`${role}TestBtn`).addEventListener("click", async () => {
    const v = multiLlmRoleValues(role);
    if (v.base_url && !/^https?:\/\//.test(v.base_url)) {
      multiLlmStatus(role, "Base URL 需以 http:// 或 https:// 开头", "err");
      return;
    }
    $(`${role}TestBtn`).disabled = true;
    multiLlmStatus(role, "测试连接中…（发一次最小补全）");
    try {
      const r = await fetch("/api/multi-llm/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role, base_url: v.base_url, model: v.model, api_key: v.api_key, timeout: 15 }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      if (data.ok) multiLlmStatus(role, `${slotLabel(role)} 连通成功：${data.model}（${data.latency_ms} ms）`, "ok");
      else multiLlmStatus(role, String(data.error || ""), "err");
    } catch (e) {
      multiLlmStatus(role, `测试失败：${e.message}`, "err");
    } finally {
      $(`${role}TestBtn`).disabled = false;
    }
  });
  $(`${role}KeyToggleBtn`) && $(`${role}KeyToggleBtn`).addEventListener("click", () => {
    const key = $(`${role}KeyInput`);
    const btn = $(`${role}KeyToggleBtn`);
    if (!key || !btn) return;
    const hidden = key.classList.toggle("masked-key");
    btn.innerHTML = iconHtml(hidden ? "i-eye" : "i-eye-off", 14);
    btn.setAttribute("aria-label", hidden ? "显示 Key" : "隐藏 Key");
  });
  // 该角色的「清空 Key」：只作标记，保存时才真正清空（可反悔）
  $(`${role}KeyClearBtn`) && $(`${role}KeyClearBtn`).addEventListener("click", () => {
    const key = $(`${role}KeyInput`);
    if (!key) return;
    key.value = "";
    multiLlmKeyClear[role] = true;
    multiLlmStatus(role, "已标记：保存时将清空该角色的 Key（回退主配置）", "");
    updateMultiLlmDirtyMark();
  });
  // 该角色的模型清单加载：用该角色表单里的 Base URL/Key（留空退回生效配置）
  $(`${role}ModelLoadBtn`) && $(`${role}ModelLoadBtn`).addEventListener("click", () => {
    const { base, key } = multiLlmRoleInputs(role);
    loadModelList(`${role}ModelList`, (base || {}).value, (key || {}).value,
      (msg, cls) => multiLlmStatus(role, msg, cls), $(`${role}ModelLoadBtn`));
  });
  // 该角色的「▼ 选模型」下拉：选中回填该角色 Model 输入框
  wireModelPick(`${role}ModelList`, `${role}ModelInput`, updateMultiLlmDirtyMark);
}

$("chatInner").addEventListener("click", (e) => {
  // 欢迎页示例芯片：点一下填进输入框，省得手打
  const chip = e.target.closest(".welcome-chip");
  if (chip) {
    const input = $("msgInput");
    if (input && !input.disabled) {
      input.value = chip.dataset.prompt || "";
      autoGrowInput();
      input.focus();
    }
    return;
  }
  const img = e.target.closest(".attach-img");
  if (!img) return;
  e.preventDefault();
  openLightbox(img.dataset.viewUrl || img.src, img.dataset.downloadUrl || img.src, img.dataset.filename || "");
});
$("imageLightbox").addEventListener("click", (e) => { if (e.target.id === "imageLightbox") closeLightbox(); });
$("lightboxClose").addEventListener("click", closeLightbox);

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  // 一次 Esc 只该关当前开着的那一个弹层，焦点也别乱跑
  if (!$("imageLightbox").classList.contains("hidden")) { closeLightbox(); return; }
  if (!$("zwcadModal").classList.contains("hidden")) { closeModal("zwcadModal"); return; }
  if (!$("taskInputModal").classList.contains("hidden")) { dismissTaskInputModal(); return; }
  if (!$("taskModal").classList.contains("hidden")) { closeTaskPicker(); return; }
  if (!$("settingsModal").classList.contains("hidden")) { if (closeSettingsGuarded()) return; }
});

// 切回这个标签页、窗口重新拿到焦点：先与服务器对一次账。
// 断线多半发生在这一段时间里（休眠、切网络、代理掐断），回来第一眼就该是真相，
// 而不是停在睡着前最后收到的那条消息上。
window.addEventListener("focus", () => {
  if (taskMode && attachedTaskSid) reconcileTaskState(attachedTaskSid);
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && taskMode && attachedTaskSid) reconcileTaskState(attachedTaskSid);
});

// ==== 侧栏 / 右栏 收起展开 ====
(function initCollapseToggles() {
  const sidebar = $("sidebar");
  const rail = $("taskRail");
  const st = $("sidebarToggleBtn");
  const rt = $("railToggleBtn");
  if (st && sidebar) st.addEventListener("click", () => {
    const c = sidebar.classList.toggle("collapsed");
    st.innerHTML = iconHtml(c ? "i-chev-right" : "i-chev-left", 16);
    st.title = c ? "展开侧栏" : "收起侧栏";
  });
  if (rt && rail) rt.addEventListener("click", (e) => {
    e.stopPropagation();
    const c = rail.classList.toggle("collapsed");
    rt.innerHTML = iconHtml(c ? "i-chev-left" : "i-chev-right", 16);
    rt.title = c ? "展开过程栏" : "收起过程栏";
  });
})();

// ==================== Manager：流程之外的状态机，随时可问 ====================
// 独立进程入口：任务在跑、挂在检查点上、已经结束，都能打开问一句「现在到哪一步了」。
// 只读服务端的状态机快照（/api/manager/{sid}/state），不改任务、不发任务事件。
const managerUi = {
  open: false,
  sid: null,
  busy: false,
  poll: null,
  turn: null,        // 当前这一轮：{ row, status, body, text }
  relaySeq: 0,       // 信箱事件看到哪一条了（转述回执 / 作业 Agent 回应）
};

const MANAGER_PRESET_QUESTION = "现在到哪一步了？";

const MANAGER_EVENT_HANDLERS = {
  turn_start: () => {},          // 气泡在 askManager 里先建好，这里没有要改的 UI
  thinking: onManagerThinking,
  final_answer: onManagerFinalAnswer,
  error: onManagerError,
};

function handleManagerEvent(ev) {
  const fn = MANAGER_EVENT_HANDLERS[ev.type];
  if (fn) fn(ev);
}

function renderManagerState(snap) {
  const chip = $("managerPhaseChip");
  if (!chip || !snap) return;
  chip.textContent = snap.phase_label || snap.phase || "—";
  chip.className = "manager-chip " + (snap.phase || "idle");
  const relay = snap.relay || {};
  const lamp = $("managerRelayLamp");
  if (lamp) {
    lamp.classList.toggle("on", !!relay.active);
    lamp.title = relay.active ? "作业 Agent 正在迭代：可以把要转述的话告诉 Manager"
                              : "此刻不在迭代循环里，转述送不进去";
  }
  const lampText = $("managerRelayText");
  if (lampText) lampText.textContent = relay.active ? "迭代中 · 可转述" : "未在迭代";
  const input = $("managerInput");
  if (input) input.placeholder = relay.active ? "问进度，或把要转述的话告诉 Manager"
                                              : "问一句：现在到哪一步了？";
}

function managerScrollLog() {
  const log = $("managerLog");
  if (log) log.scrollTop = log.scrollHeight;
}

function clearManagerLog() {
  const log = $("managerLog");
  if (log) log.innerHTML = "";
  managerUi.turn = null;
  managerUi.relaySeq = 0;
}

function managerAppendUser(text) {
  const log = $("managerLog");
  if (!log) return;
  const row = el("div", "manager-msg user");
  row.textContent = text;
  log.appendChild(row);
  managerScrollLog();
}

function managerAppendAgent(text, cls) {
  const log = $("managerLog");
  if (!log) return;
  const row = el("div", "manager-msg agent" + (cls ? " " + cls : ""));
  const body = el("div", "md-content");
  body.innerHTML = renderMarkdown(text);
  row.appendChild(body);
  log.appendChild(row);
  managerScrollLog();
}

// 信箱里的事不靠用户问：轮询看到新事件就补进气泡（送达一行小字、回应一条气泡）。
function managerRelayEvents(relay) {
  for (const ev of ((relay || {}).events || [])) {
    if (ev.seq <= managerUi.relaySeq) continue;
    managerUi.relaySeq = ev.seq;
    if (ev.kind === "ack") managerAppendAgent("作业 Agent 回应：" + ev.text, "relay");
    else if (ev.kind === "delivered") managerAppendAgent("已注入作业 Agent 的下一轮提示词。", "relay-note");
  }
}

function managerBeginTurn() {
  const log = $("managerLog");
  const row = el("div", "manager-msg agent");
  const status = el("div", "manager-status");
  status.innerHTML = LOGO_LIVE_HTML + "<span>正在检索当前状态</span>";
  const body = el("div", "md-content");
  row.appendChild(status);
  row.appendChild(body);
  if (log) log.appendChild(row);
  managerUi.turn = { row, status, body, text: "" };
  managerScrollLog();
}

function onManagerThinking(ev) {
  const t = managerUi.turn;
  if (!t) return;
  t.text += ev.content || "";
  if (t.text) t.status.classList.add("hidden");   // 正文到了，「正在检索」就可以收了
  t.body.innerHTML = renderMarkdown(t.text);
  managerScrollLog();
}

function onManagerFinalAnswer(ev) {
  const t = managerUi.turn;
  if (!t) return;
  t.text = ev.content || t.text;
  t.body.innerHTML = renderMarkdown(t.text);
  t.status.classList.add("hidden");
  if (ev.relay) t.row.classList.add(ev.relay.ok ? "relay" : "relay-fail");
  managerScrollLog();
}

function onManagerError(ev) {
  const msg = String(ev.content || "Manager 这次没有回答");
  const t = managerUi.turn;
  if (t) {
    t.body.textContent = msg;
    t.status.classList.add("hidden");
    t.row.classList.add("error");
  } else {
    managerAppendUser(msg);
  }
}

async function refreshManagerState() {
  if (!sessionId) return;
  if (managerUi.sid !== sessionId) {      // 换了会话：旧问答不该留在新会话的面板里
    managerUi.sid = sessionId;
    clearManagerLog();
  }
  try {
    const r = await fetch(`/api/manager/${encodeURIComponent(sessionId)}/state`);
    if (!r.ok) return;
    const snap = await r.json();
    renderManagerState(snap);
    managerRelayEvents(snap.relay);
  } catch (e) { /* 咨询入口拉不到就保持上一次的样子，不打扰用户 */ }
}

function startManagerPoll() {
  if (managerUi.poll) return;
  managerUi.poll = setInterval(refreshManagerState, 1500);
}

function stopManagerPoll() {
  if (!managerUi.poll) return;
  clearInterval(managerUi.poll);
  managerUi.poll = null;
}

function openManager() {
  const panel = $("managerPanel");
  if (!panel) return;
  const fab = $("managerFab");
  if (fab) {                          // 面板贴着入口开：入口挪到哪，面板就在哪下面
    const r = fab.getBoundingClientRect();
    panel.style.right = Math.max(8, window.innerWidth - r.right) + "px";
    panel.style.top = (r.bottom + 8) + "px";
  }
  panel.classList.remove("hidden");
  managerUi.open = true;
  if (fab) fab.setAttribute("aria-expanded", "true");
  refreshManagerState();
  startManagerPoll();
  const input = $("managerInput");
  if (input) input.focus();
}

function closeManager() {
  const panel = $("managerPanel");
  if (!panel) return;
  panel.classList.add("hidden");
  managerUi.open = false;
  const fab = $("managerFab");
  if (fab) fab.setAttribute("aria-expanded", "false");
  stopManagerPoll();
}

function toggleManager() {
  if (managerUi.open) closeManager(); else openManager();
}

async function askManager() {
  const input = $("managerInput");
  if (!input || managerUi.busy || !sessionId) return;
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  managerAppendUser(text);
  managerBeginTurn();
  managerUi.busy = true;
  const btn = $("managerSendBtn");
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch(`/api/manager/${encodeURIComponent(sessionId)}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
    await readSseStream(resp.body, handleManagerEvent);
  } catch (e) {
    onManagerError({ content: `问 Manager 失败：${e.message}` });
  } finally {
    managerUi.busy = false;
    if (btn) btn.disabled = false;
    refreshManagerState();
  }
}

$("managerFab") && $("managerFab").addEventListener("click", toggleManager);
$("managerCloseBtn") && $("managerCloseBtn").addEventListener("click", closeManager);
$("managerSendBtn") && $("managerSendBtn").addEventListener("click", askManager);
$("managerInput") && $("managerInput").addEventListener("keydown", (e) => {
  const input = e.currentTarget;
  if (e.key === "Tab" && !e.shiftKey && !input.value.trim()) {
    e.preventDefault();
    input.value = MANAGER_PRESET_QUESTION;
    return;
  }
  if (e.key !== "Enter" || e.shiftKey) return;
  e.preventDefault();
  askManager();
});
