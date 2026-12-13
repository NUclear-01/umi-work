// devtools/frontend_boot.js —— 让 static/app.js 的**顶层**在 node 里真跑一遍。
// 用法：node devtools/frontend_boot.js [目标 js]     （闸在 tests/test_frontend_boots.py）
//
// 为什么要有它：`node --check` 只验语法，验不出"顶层第 429 行引用了一个不存在的名字"。
// 而 app.js 是一整份经典脚本：顶层一抛，**后面所有语句都不执行** —— 函数声明因为提升
// 还在（页面看着像活的、DOM 也渲染得出来，因为首屏是 index.html 的静态结构），
// 但 `addEventListener` 那一片全没跑 ⇒ 每个按钮都不响应。症状是"界面在、点不动"，
// 控制台之外没有任何线索。
//
// 桩故意给得宽（任何元素都返回一个 Proxy），因为这里要验的是"顶层能不能跑完"，
// 不是任何交互行为 —— 交互归切片断言（tests/frontend/<名字>.js）。
// 以后 app.js 用到新的浏览器 API 而这里没给，就在这个清单里补一条。
"use strict";
const fs = require("fs");
const vm = require("vm");

function stubEl() {
  const base = {
    style: {}, dataset: {}, children: [], listeners: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    appendChild() {}, append() {}, prepend() {}, insertAdjacentText() {}, insertAdjacentHTML() {},
    setAttribute() {}, getAttribute: () => null, hasAttribute: () => false, removeAttribute() {},
    addEventListener() {}, removeEventListener() {},
    querySelector: () => null, querySelectorAll: () => [], closest: () => null,
    focus() {}, blur() {}, click() {}, remove() {}, scrollIntoView() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }),
    textContent: "", innerHTML: "", outerHTML: "", value: "", checked: false, disabled: false,
    readOnly: false, className: "", id: "", tagName: "DIV", title: "", href: "", download: "",
    scrollTop: 0, scrollHeight: 0, clientHeight: 0, selectionStart: 0, selectionEnd: 0,
    files: [], options: [], selectedIndex: -1, parentNode: null, parentElement: null,
  };
  return new Proxy(base, {
    get: (t, k) => (k in t ? t[k] : undefined),
    set: (t, k, v) => { t[k] = v; return true; },
  });
}

const doc = {
  createElement: stubEl, createTextNode: stubEl, createDocumentFragment: stubEl,
  createElementNS: stubEl, getElementById: () => stubEl(),
  querySelector: () => stubEl(), querySelectorAll: () => [],
  addEventListener() {}, removeEventListener() {},
  body: stubEl(), head: stubEl(), documentElement: stubEl(),
  title: "", visibilityState: "visible", readyState: "complete", activeElement: null,
  execCommand: () => true, getSelection: () => ({ rangeCount: 0, removeAllRanges() {} }),
};

const ctx = {
  console, document: doc,
  location: { href: "http://127.0.0.1/", search: "", hash: "", origin: "", pathname: "/" },
  navigator: { clipboard: { writeText: () => Promise.resolve() }, userAgent: "node", platform: "" },
  history: { pushState() {}, replaceState() {} },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {}, clear() {} },
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  requestAnimationFrame: () => 0, cancelAnimationFrame() {},
  fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}), text: () => Promise.resolve("") }),
  WebSocket: function WebSocket() { this.close = () => {}; this.send = () => {}; },
  EventSource: function EventSource() { this.close = () => {}; this.addEventListener = () => {}; },
  URL, URLSearchParams, AbortController, TextEncoder, TextDecoder, Intl, JSON, Math, Date,
  Blob: function Blob() {}, File: function File() {}, FormData: function FormData() { this.append = () => {}; },
  Image: function Image() {}, ResizeObserver: function ResizeObserver() { this.observe = () => {}; this.disconnect = () => {}; },
  IntersectionObserver: function IntersectionObserver() { this.observe = () => {}; this.disconnect = () => {}; },
  MutationObserver: function MutationObserver() { this.observe = () => {}; this.disconnect = () => {}; },
  getComputedStyle: () => ({ getPropertyValue: () => "" }),
  matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
  alert() {}, confirm: () => true, prompt: () => null, scrollTo() {},
  addEventListener() {}, removeEventListener() {}, performance: { now: () => 0 },
  crypto: { randomUUID: () => "stub-uuid" },
  encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN, isFinite,
  queueMicrotask: (f) => f(), FileReader: function FileReader() { this.readAsDataURL = () => {}; },
};
ctx.window = ctx;
ctx.self = ctx;
ctx.globalThis = ctx;

vm.createContext(ctx);
const target = process.argv[2] || "static/app.js";
try {
  vm.runInContext(fs.readFileSync(target, "utf8"), ctx, { filename: target });
  console.log("OK 顶层跑完");
} catch (e) {
  const where = String(e.stack || "").split("\n").find((l) => l.includes(target)) || "";
  console.log("FAIL 顶层抛了: " + e.message + (where ? "  @ " + where.trim() : ""));
  process.exit(1);
}
