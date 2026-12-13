// tests/frontend/RAIL.js —— 由 devtools/frontend_slice.py --run RAIL 执行。
// 断的是右栏那几条"人眼看得出、代码改坏没人知道"的规则（B4 批次② 拆出来的纯函数）。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}
function has(s, sub, why) {
  if (String(s).indexOf(sub) < 0) __fails.push(`${why}：${JSON.stringify(s)} 里该有 ${JSON.stringify(sub)}`);
}
function hasnt(s, sub, why) {
  if (String(s).indexOf(sub) >= 0) __fails.push(`${why}：${JSON.stringify(s)} 里不该有 ${JSON.stringify(sub)}`);
}

// ── 整栏类名：终态只染「当前那一节」───────────────────────────────
eq(railSectionClass({ state: "done", open: true }, "", false), "rail-step done open",
   "已完成且展开");
eq(railSectionClass({ state: "done", open: false }, "", false), "rail-step done closed",
   "已完成且收起");
eq(railSectionClass({ state: "current", open: true }, "failed", false), "rail-step current open failed",
   "失败要染当前那一节");
// 整栏染红会把已经走好的步骤一起说成失败——这条是护栏
hasnt(railSectionClass({ state: "done", open: true }, "failed", false), "failed",
      "已完成的那节不许跟着染红");
hasnt(railSectionClass({ state: "pending", open: false }, "failed", false), "failed",
      "还没走到的那节不许跟着染红");
eq(railSectionClass({ state: "current", open: true }, "stopped", false), "rail-step current open aborted",
   "stopped → aborted 态");
eq(railSectionClass({ state: "current", open: true }, "", true), "rail-step current open aborting",
   "中止中（还没出终态）");
eq(railSectionClass({ state: "current", open: true }, "failed", true), "rail-step current open failed",
   "已有终态时终态优先，不再显示 aborting");

// ── 记号：done ✓ / current ▸ / 未走到只有一个点 ──────────────────
// 这套记号是单色的（与右栏状态镜 ● ▸ ✓ ✕ · 同一套）：界面上不出现 emoji 字形。
eq(railMarkText({ state: "done" }, "", false), "✓", "完成是 ✓");
eq(railMarkText({ state: "current" }, "", false), "▸", "当前在走是 ▸");
eq(railMarkText({ state: "current" }, "stopped", false), "■", "停止");
eq(railMarkText({ state: "current" }, "failed", false), "✕", "失败");
eq(railMarkText({ state: "current" }, "", true), "●", "中止请求中（还没停）");
eq(railMarkText({ state: "pending" }, "", false), "·", "没走到的只是一个点");
eq(railMarkText({ state: "pending" }, "failed", false), "·",
   "失败也不给没走到的步骤一个 ✕（它没失败，是没跑到）");
eq(railMarkText({ state: "done" }, "failed", false), "✓",
   "走完成的那节失败时仍是 ✓：失败的是当前那一节");

// ── 头部控件形状：没有交付物就不给展开控件 ───────────────────────
const plain = railHeadSpec({ expandable: false, label: "读入" });
eq(plain.tag, "div", "不可展开时不是 button");
has(plain.className, "static", "静态头带 static 类");
eq(plain.ariaExpanded, null, "不可展开就没有 aria-expanded（读屏不该听说它能展开）");
eq(plain.title, "读入", "静态头的 title 就是步骤名");
const open = railHeadSpec({ expandable: true, open: true, artifacts: 2, label: "出图" });
eq(open.tag, "button", "可展开是 button");
eq(open.ariaExpanded, "true", "展开态 aria-expanded=true");
has(open.title, "2 个产物", "有产物时说清几个产物");
const closed = railHeadSpec({ expandable: true, open: false });
eq(closed.ariaExpanded, "false", "收起态 aria-expanded=false");
has(closed.title, "点击展开", "没产物但可展开时给通用提示");

// ── 步号：第 1 节显示「1」（DOM 里 0 基），准备阶段没有号 ─────────
eq(railStepNumText({ step: 0 }), "1", "0 基步号给人看成 1 基");
eq(railStepNumText({ step: 6 }), "7", "第 7 步");
eq(railStepNumText({ step: -1 }), "", "「准备阶段」那节没有步号");
