// tests/frontend/TRACEROW.js —— 由 devtools/frontend_slice.py --run TRACEROW 执行。
// 断言里的文案取自真机话术的**形状**（行首 marker + 关键字），业务名词与数值已脱敏。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}

// 7 类必须与 framework/context.py 的 TRACE_KINDS 一字不差（Python 侧另有一条闸比对两处）
eq(TRACE_KINDS.join(","), "step,round,tool,problem,human,output,note", "7 类契约");

// 轮次值得回看 → 成行；心跳只留最新一条 → 原地更新，不许堆一串
eq(_traceDecide("round", "📊 「决策节点」第 5 轮｜用时 28s｜思考 3176 字").action, "row",
   "轮次要成行");
eq(_traceDecide("round", "🧩 「迭代求解」交出：param_x、alpha").action, "row",
   "交出要成行");
eq(_traceDecide("round", "✍️ 决策节点 生成中 12s").action, "beat",
   "模型心跳不占一行：并进「思考」那一行的标题");
eq(_traceDecide("round", "⏹ 已请求中止任务…").action, "live", "中止中还是原地一行");
eq(_traceDecide("tool", "🛠️ run_tool({trials: 6, offset: 120})").action, "live",
   "工具行走心跳位");

// 出事分两档：警告描边、硬失败换色（颜色只有三档，别的类不许有颜色）
eq(_traceDecide("problem", "⚠️ 「决策节点」这轮没跑通：ReadTimeout").cls[0], "is-warn",
   "警告走 amber");
eq(_traceDecide("problem", "❌ 归档失败：PermissionError").cls[0], "is-bad", "硬失败走 red");

// 业务话术（kind=note）：碎碎念收进折叠组，结果行必须露出来——用户定的"默认只留一行结果"
eq(_traceDecide("note", "已收到 3 个字段的输入").action, "notes", "碎碎念进折叠组");
eq(_traceDecide("note", "ℹ️ 这 12 个字段没给值，用了缺省值：field_x…").action, "notes",
   "缺省值清单进折叠组");
eq(_traceDecide("note", "结论：通过｜余量 12.5 / 8.4｜最短段 120").action,
   "result", "结论行必须露出");
eq(_traceDecide("note", "📐 已出图归档：SYN001-L01（第 29 轮，复建偏差 0.001）").action,
   "result", "归档结果必须露出");
eq(_traceDecide("note", "🎉 任务完成").action, "result", "完成行必须露出");

// 步骤说明与人在环：普通一行，不描边不上色
eq(_traceDecide("step", "ℹ️ 这一步会出两张 DXF").action, "row", "步骤说明成行");
eq(_traceDecide("human", "👤 用户：1").action, "row", "人在环成行");
eq(_traceDecide("human", "🤖 外部 agent 代答：接受当前版本").cls.length, 0, "人在环不描边");

// 不认识的一律降级为 note（宁可少归类，不可瞎归类）
eq(_traceKind("verdict", "契约外的类型"), "note", "契约外的 kind 降级");
eq(_traceKind(undefined, "🛠️ 旧事件没带 kind"), "tool", "没带 kind 的旧工具事件仍认得");
eq(_traceKind(undefined, "随便一句业务话").action === undefined, true,
   "_traceKind 只分类，不决定动作");

// 行的形状：文本走 textContent（杜绝注入）；行首 marker 换成矢量图标并从文本里剥掉
const r = _traceRow("problem", ["is-bad"], "❌ 归档失败：PermissionError", null);
eq(r.className, "tr-row tr-problem is-bad", "行的 class 组成");
eq(r.children.length, 2, "图标 + 文本 两个子节点");
eq(r.children[0].className, "tr-ico", "行首是图标");
eq(/#i-x"/.test(r.children[0].innerHTML || ""), true, "图标指向 sprite 里的 i-x");
eq(r.children[0].dataset.icon, "i-x", "图标 id 记在 dataset（原地心跳换文本时靠它比对）");
eq(r.children[1].className, "tr-text", "文本节点类名");
eq(r.children[1].textContent, "归档失败：PermissionError", "marker 不上屏：从显示文本里剥掉");
eq(r._usedInnerHTML, undefined, "整行不许用 innerHTML 塞文本（只有图标用）");

// ── B8：marker → 矢量图标 ─────────────────────────────────────
eq(traceIconFor("⚠️ 「决策节点」这轮没跑通：ReadTimeout").id, "i-warn", "警告有图标");
eq(traceIconFor("⚠️ 「决策节点」这轮没跑通：ReadTimeout").rest, "「决策节点」这轮没跑通：ReadTimeout",
   "变体选择符与 marker 后的空格一起吃掉，不许留个空格");
eq(traceIconFor("  ✔ 行首有缩进").id, "i-check", "行首空白不算偏移");
eq(traceIconFor("结论：通过").id, "", "没 marker 就不许凭空出图标");
eq(traceIconFor("已收到 👤 的回答").id, "", "只认行首：句中的 emoji 不许被吃掉");
eq(traceIconFor("已收到 👤 的回答").rest, "已收到 👤 的回答", "句中内容原样保留");
eq(traceIconFor("🚀 表里没登记的前缀").id, "", "没登记的前缀不认");
eq(traceIconFor("🚀 表里没登记的前缀").rest, "🚀 表里没登记的前缀",
   "没登记的原样上屏——宁可露出 emoji 也不许把内容吃掉");
eq(traceIconFor(null).id, "", "null 不许炸");
eq(/stroke="currentColor"/.test(traceIconSvg("i-warn")), true,
   "图标颜色走 currentColor，跟着这一行的类别色变");

// 原地心跳换文本时，图标必须跟着换（✍️ 心跳 → 🛠️ 工具调用 → 无 marker）
const chip = _traceRow("tool", ["tr-live"], "✍️ 决策节点 生成中 12s", null);
eq(chip.children[0].dataset.icon, "i-pen", "心跳起手是笔");
applyTraceIcon(chip, "🛠️ run_tool({trials: 6})");
eq(chip.children.length, 2, "换图标不许多出第二个图标节点");
eq(chip.children[0].dataset.icon, "i-wrench", "换成工具图标");
applyTraceIcon(chip, "🛠️ run_tool({trials: 7})");
eq(chip.children.length, 2, "同一类反复刷新不许每帧加一个节点");
applyTraceIcon(chip, "没有 marker 的一句话");
eq(chip.children.some((c) => c.className === "tr-ico"), false, "marker 没了，图标也要撤掉");
