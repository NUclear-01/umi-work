// tests/frontend/QCARD.js —— 由 devtools/frontend_slice.py --run QCARD 执行。
// 断提问卡那几条"看得见但容易改坏"的约定（B4 批次⑥ 拆出来的四个构造器）。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
}
function has(root, cls, why) {
  if (!(root._all ? root._all() : []).some((x) => String(x.className || "").split(/\s+/).includes(cls)))
    __fails.push(`${why}：${cls} 没出现在子树里`);
}
function find(root, cls) {
  return (root._all ? root._all() : []).find((x) => String(x.className || "").split(/\s+/).includes(cls));
}

// ── 卡头 ──────────────────────────────────────────────────────
const head = taskQCardHead();
eq(head.tagName, "HEADER", "卡头是 header");
eq(find(head, "task-qcard-eyebrow").textContent, "需要你的回答", "明说这是等人回答");
const fold = find(head, "task-qcard-fold");
eq(fold.textContent, "收起", "收起按钮写「收起」");
eq(fold.type, "button", "button 要有 type，否则在 form 里会提交表单");
eq((fold.listeners.click || []).length, 1, "收起得真的挂了点击");

// ── 选项行：点一项就是作答，编号给人对照 ─────────────────────
const r0 = taskQCardOptionRow({ value: "a", label: "用默认", description: "沿用现值" }, 0);
eq(r0.className, "task-qcard-option", "选项行类名");
eq(r0.attrs.role, "radio", "单选要用 radio（读屏才知道是一组里选一）");
eq(r0.attrs["aria-checked"], "false", "默认未选中");
eq(find(r0, "task-qcard-num").textContent, "1", "第 0 项给人看成 1");
eq(find(r0, "task-qcard-label").textContent, "用默认", "标签");
eq(find(r0, "task-qcard-desc").textContent, "沿用现值", "说明文字");
eq((r0.listeners.click || []).length, 1, "点选项要挂点击（点一下即前进）");
eq(find(taskQCardOptionRow({ value: "b", label: "第二项" }, 2), "task-qcard-num").textContent,
   "3", "编号按位置走");
eq(find(taskQCardOptionRow({ value: "c", label: "没说明" }, 0), "task-qcard-desc"),
   undefined, "没说明就别多一个空行");
// 字段名契约：说明读的是 `description`（不是 desc / hint），写错了就静默没有说明行
eq(find(taskQCardOptionRow({ value: "d", label: "L", desc: "这不是说明字段" }, 0),
       "task-qcard-desc"), undefined, "desc 不是说明字段（真字段叫 description）");
eq(find(taskQCardOptionRow({ value: "" , description: "只有说明" }, 0),
       "task-qcard-label").textContent, "", "没 label 时退回 value，都没有就是空串");

// ── 自定义作答：独立一行，占位话术固定 ─────────────────
const part = taskQCardCustomRow();
eq(part.customRow.className, "task-qcard-custom", "自定义是独立一行");
eq(part.custom.type, "text", "是文本框");
eq(part.custom.placeholder, "输入你的答案", "占位话术只有一份");
eq(part.custom.autocomplete, "off", "答案不该被浏览器记住又填回来");
has(part.customRow, "task-qcard-input", "输入框在这行里");
eq((part.custom.listeners.keydown || []).length, 1, "回车要能直接交答案");
eq((part.custom.listeners.input || []).length, 1, "写了字这行要亮起来");

// ── 卡脚：跳过 / 停止 是次要按钮，别抢选项位置 ────────────────
const foot = taskQCardFoot();
const btns = foot._all().filter((x) => x.tagName === "BUTTON");
eq(btns.length, 2, "卡脚两个按钮");
eq(foot._all().filter((x) => String(x.className) === "task-qcard-skip").length, 2,
   "跳过与停止都用次要样式类（不抢选项的视觉位置）");
// 按钮上的图标走 innerHTML（sprite 的 <use>），读文案时把标记撕掉再比
const texts = btns.map((b) => b.textContent || String(b.innerHTML || "").replace(/<[^>]*>/g, "").trim());
eq(texts.includes("跳过"), true, "得能跳过（空回答，不替人做主也不拒答）");
eq(texts.some((t) => t.includes("停止这次运行")), true, "得能从卡片上直接停这次运行");
eq(!!find(foot, "task-qcard-hint"), true, "要留一句「还有别的路可走」的提示");
