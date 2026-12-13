// tests/frontend/INPUTHINT.js —— 由 devtools/frontend_slice.py --run INPUTHINT 执行。
// 断的是"同一件事在两条路径上判得一样"：事件到达时与断线重连后对账时，
// 输入框该给哪类提示，必须由同一个判断给出（话术可以不同，类别不许不同）。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
}

eq(checkpointInputKind({ mode: "choice", options: [{ value: "a" }] }), "free",
   "选项题也能直接写一句（不能只许点一项）");
eq(checkpointInputKind({ mode: "choice", options: [] }), "plain",
   "挂着 choice 却一个选项都没有：别谎称有选项可点");
eq(checkpointInputKind({ mode: "form", fields: [{ key: "x" }] }), "form", "有字段就给表单入口");
eq(checkpointInputKind({ mode: "form", fields: [] }), "plain", "form 但没字段＝没什么可填");
eq(checkpointInputKind({ mode: "guide", guide: { fields: [{ key: "x" }] } }), "form",
   "模块表单（带说明与配图）走表单入口");
eq(checkpointInputKind({ mode: "multi_guide", multi_guide: { pages: [] } }), "form",
   "多页指引也走表单入口");
eq(checkpointInputKind({ mode: "text" }), "plain", "纯文本问答就是 plain");
eq(checkpointInputKind({}), "plain", "没写 mode 默认 text");
eq(checkpointInputKind(null), "plain", "服务器没给检查点也不许炸");
eq(checkpointInputKind(undefined), "plain", "同上");
eq(checkpointInputKind({ mode: "choice", options: null }), "plain", "options 是 null 也不炸");
eq(checkpointInputKind({ mode: "guide", guide: null, multi_guide: null, fields: [] }), "plain",
   "mode 说要表单但啥都没带：不给一个点开是空的入口");
