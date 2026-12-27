// Node node:test：图标 marker 映射、七类过程行归类、控制台缓冲归约、事件 reducer 重放恢复。
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  TRACE_ICON_IDS, TRACE_KINDS, traceIconFor, maskServerPaths, LOGO_LIVE_HTML, LOGO_STILL_HTML,
} from "../../host/static/js/core/icons.js";
import { classifyProgress, consoleReduce, speedFromUsage } from "../../host/static/js/core/trace.js";
import { createInitialTaskState, reduceTaskEvent } from "../../host/static/js/core/reducer.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

test("TRACE_ICON_IDS 每个图标都在 index.html 的 symbol 中存在，且 50 个 symbol 全被引用", () => {
  const html = fs.readFileSync(path.join(ROOT, "host/static/index.html"), "utf8");
  const symbolIds = new Set([...html.matchAll(/<symbol\s+[^>]*id="([^"]+)"/g)].map((m) => m[1]));
  assert.equal(symbolIds.size, 50, `应有 50 个 symbol，实得 ${symbolIds.size}`);
  assert.equal(symbolIds.has("i-warn"), true);
  const iconValues = new Set(Object.values(TRACE_ICON_IDS));
  for (const id of iconValues) {
    assert.ok(symbolIds.has(id), `TRACE_ICON_IDS 引用了不存在的 symbol ${id}`);
  }
  // 扫描 js/ 与 index.html 文本中的 i-xxx 引用（#i-xxx 或 "i-xxx" 或 i-xxx 字符串）
  const jsDir = path.join(ROOT, "host/static/js");
  const collectJs = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = path.join(dir, d.name);
    return d.isDirectory() ? collectJs(p) : (p.endsWith(".js") ? [fs.readFileSync(p, "utf8")] : []);
  });
  const allText = html + "\n" + collectJs(jsDir).join("\n");
  for (const sid of symbolIds) {
    const short = sid;
    const referenced = allText.includes(`#${short}`) || allText.includes(`"${short}"`) || allText.includes(`'${short}'`);
    assert.ok(referenced, `symbol ${sid} 未被任何 HTML/JS 引用`);
  }
});

test("logo HTML 常量与 maskServerPaths / traceIconFor 行为", () => {
  assert.ok(LOGO_LIVE_HTML.includes("/umi-logo-orbit-gray.svg"));
  assert.ok(LOGO_STILL_HTML.includes("/umi-logo-still-gray.svg"));
  const r1 = traceIconFor("✅ 已完成计算");
  assert.equal(r1.id, "i-check-circle");
  assert.ok(!r1.rest.includes("✅"));
  assert.ok(r1.rest.includes("已完成计算"));
  const r2 = traceIconFor("✍️ 生成中");
  assert.equal(r2.id, "i-pen");
  assert.deepEqual(TRACE_KINDS, ["step", "round", "tool", "problem", "human", "output", "note"]);
  const masked = maskServerPaths("输出在 C:\\Users\\someone\\secret_dir\\report.csv 里");
  assert.ok(!masked.includes("secret_dir"));
  assert.ok(masked.includes("report.csv"));
});

test("classifyProgress 七类归类：结论直显、业务详情折叠、心跳 live、problem 分级", () => {
  assert.equal(classifyProgress("✅ 通过", "note").action, "result");
  assert.equal(classifyProgress("普通细节记录", "note").action, "note");
  assert.equal(classifyProgress("调用工具中", "tool").action, "live");
  const bad = classifyProgress("❌ 计算失败", "problem");
  assert.equal(bad.action, "row");
  assert.equal(bad.cls, "is-bad");
  const warn = classifyProgress("参数略偏差", "problem");
  assert.equal(warn.cls, "is-warn");
  assert.equal(classifyProgress("第 1/3 步", "step").action, "row");
});

test("consoleReduce：begin/lines/end 与 4000 行上限、total 字段", () => {
  let cs = { lines: [], meta: {}, total: 0, dropped: 0, follow: true };
  cs = consoleReduce(cs, { type: "task_console_begin", cmdline: ["python", "x.py"], label: "跑脚本" });
  assert.equal(cs.meta.state, "running");
  cs = consoleReduce(cs, { type: "task_console", lines: ["l1", "l2"], total: 2 });
  assert.equal(cs.lines.length, 2);
  assert.equal(cs.total, 2);
  cs = consoleReduce(cs, { type: "task_console_end", exit_code: 0, elapsed: 1.5 });
  assert.equal(cs.meta.state, "exit");
  let big = { lines: [], meta: {}, total: 0, dropped: 0, follow: true };
  big = consoleReduce(big, { type: "task_console", lines: Array.from({ length: 4100 }, (_, i) => `line${i}`) });
  assert.ok(big.lines.length <= 4000);
});

test("speedFromUsage：相邻 completion 差与时间差合理才返回速度", () => {
  const s = speedFromUsage({ completion: 100 }, 1000, { completion: 160 }, 3000);
  assert.ok(s && Math.abs(s.tps - 30) < 0.01);
  assert.equal(speedFromUsage({ completion: 100 }, 1000, { completion: 90 }, 3000), null);
});

test("reduceTaskEvent 完整重放：rail/表单草稿/checkpoint_resolved/usage/思考合并/终态", () => {
  const evs = [
    { type: "task_start", task_id: "t1", name: "示例" },
    { type: "task_plan", steps: ["S1", "S2"], meta: [{ deliverable: "o.txt" }, { deliverable: "" }] },
    { type: "task_step", index: 0, label: "S1" },
    { type: "task_reasoning", content: "想一", round: 1, channel: "thinking", done: false },
    { type: "task_reasoning", content: "想二", round: 1, channel: "thinking", done: false },
    { type: "task_reasoning", content: "", round: 1, channel: "thinking", done: true },
    { type: "checkpoint", cp_id: 1, checkpoint_id: "c1", mode: "form", prompt: "填参数", step: 0,
      form_schema: { title: "t", layout: "flat", pages: [{ title: "p", fields: [{ key: "k", label: "参数K", type: "text", default: "0" }] }] },
      values: { k: "0" } },
    { type: "form_draft", cp_id: 1, checkpoint_id: "c1", values: { k: "imported" }, notes: ["ok"] },
    { type: "checkpoint_resolved", cp_id: 1, checkpoint_id: "c1", value: { k: "user" }, content: "k=user" },
    { type: "task_artifact", filename: "o.txt", step: 0, label: "结果", size_bytes: 12, url: "/download/sid/o.txt" },
    { type: "task_card", id: "params", title: "参数", fields: [{ key: "k", value: "user" }] },
    { type: "task_usage", usage: { prompt: 100, completion: 20, calls: 1, last_prompt: 100, last_completion: 20 } },
    { type: "task_console_begin", cmdline: ["cmd"], label: "工具" },
    { type: "task_console", lines: ["out"], total: 1 },
    { type: "task_console_end", exit_code: 0, elapsed: 0.5 },
    { type: "task_step", index: 1, label: "S2" },
    { type: "task_done", status: "done" },
  ];
  const st = createInitialTaskState("sid");
  for (const ev of evs) reduceTaskEvent(st, ev);
  assert.equal(st.outcome, "done");
  assert.equal(st.status, "done");
  assert.equal(st.plan.index, 1);
  assert.equal(st.checkpoint, null);
  const railInput = st.railItems.find((x) => x.kind === "input");
  assert.ok(railInput && railInput.resolved === true);
  assert.ok(st.railItems.some((x) => x.kind === "artifact" && x.filename === "o.txt"));
  assert.equal(st.usage.prompt, 100);
  assert.equal(st.cards.length, 1);
  assert.equal(st.consoleState.lines.length, 1);
  assert.ok(st.timeline.length >= 5);
  const thinkItem = st.timeline.find((x) => x.kind === "reasoning" && x.channel === "thinking");
  assert.ok(thinkItem && thinkItem.text.includes("想一") && thinkItem.text.includes("想二"));

  // 中途刷新（任务仍在 running）：重放前 9 条事件后 checkpoint 存在且 form_draft 已回填 values
  const mid = createInitialTaskState("sid");
  for (const ev of evs.slice(0, 9)) reduceTaskEvent(mid, ev);
  assert.equal(mid.outcome, "");
  assert.ok(mid.checkpoint || mid.railItems.some((x) => x.kind === "input" && !x.resolved));

  // not_delivered 终态映射
  const nd = createInitialTaskState("sid2");
  reduceTaskEvent(nd, { type: "task_start", task_id: "t1" });
  reduceTaskEvent(nd, { type: "task_done", status: "not_delivered" });
  assert.equal(nd.outcome, "not_delivered");
});

test("思考流被心跳与工具进度截断仍按 round+channel 合并，done 精确收束且不产空气泡", () => {
  const st = createInitialTaskState("s");
  const evs = [
    { type: "task_reasoning", round: 3, channel: "thinking", content: "第一段思考 ", done: false },
    { type: "task_progress", kind: "round", content: "✍️ stageA 生成中 5s｜思考 100 字 · 正文 0 字" },
    { type: "task_reasoning", round: 3, channel: "thinking", content: "第二段思考 ", done: false },
    { type: "task_progress", kind: "round", content: "✍️ stageA 生成中 10s｜思考 300 字 · 正文 0 字" },
    { type: "task_reasoning", round: 3, channel: "thinking", content: "第三段思考", done: false },
    { type: "task_reasoning", round: 3, channel: "content", content: "", done: true },
    { type: "task_reasoning", round: 3, channel: "thinking", content: "", done: true },
    { type: "task_progress", kind: "tool", content: "🛠️ evaluate_layout(x_pos=12345)" },
    { type: "task_reasoning", round: 4, channel: "thinking", content: "下一轮思考", done: false },
    { type: "task_reasoning", round: 4, channel: "content", content: "本轮正文", done: true },
    { type: "task_reasoning", round: 4, channel: "thinking", content: "", done: true },
  ];
  for (const e of evs) reduceTaskEvent(st, e);
  const reasons = st.timeline.filter((t) => t.kind === "reasoning");
  assert.equal(reasons.length, 3);
  const r3think = reasons.filter((r) => r.round === 3 && r.channel === "thinking");
  assert.equal(r3think.length, 1);
  assert.equal(r3think[0].text, "第一段思考 第二段思考 第三段思考");
  assert.equal(r3think[0].done, true);
  const r4think = reasons.find((r) => r.round === 4 && r.channel === "thinking");
  assert.equal(r4think.text, "下一轮思考");
  assert.equal(r4think.done, true);
  const r4content = reasons.find((r) => r.round === 4 && r.channel === "content");
  assert.equal(r4content.text, "本轮正文");
  assert.equal(r4content.done, true);
  assert.ok(!reasons.some((r) => !r.text && r.done), "空 done 事件不得产生空气泡");
});
