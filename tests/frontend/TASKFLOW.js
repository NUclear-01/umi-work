// tests/frontend/TASKFLOW.js —— 由 devtools/frontend_slice.py --run TASKFLOW 执行。
// 验的是 B6-2b 改完的流式块：思考**折起来而不是删掉**、答复定型后留在流里、
// 半截话被下一轮带走、全程没有头像与「生成器 · 第N轮」标签。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}
function has(cls) {
  return __body.children.some(x => String(x.className || "").includes(cls));
}
function boxes(cls) {
  return __body.children.filter(x => String(x.className || "").includes(cls));
}

// ① 思考流式期间：一份打开的披露，标着"生成中"
appendTaskReasoning("先看", 1, false, "thinking");
appendTaskReasoning("一眼判据", 1, false, "thinking");
const tb = boxes("tr-think")[0];
eq(!!tb, true, "思考要有一份流式块");
eq(tb.open, true, "生成时看得见（open）");
eq(/生成中/.test(tb.children[0].textContent) && !/轮/.test(tb.children[0].textContent), true,
   "生成中的标题只说「生成中」，不带轮次（轮次是后端日志的坐标，不是给看流程的人的）");
eq(/tr-md/.test(tb.children[1].className), true, "思考正文走 markdown 容器");

// ② 思考收尾：折起来，**不许删掉**（旧实现是一轮结束整条 remove，历史里找不到）
appendTaskReasoning("", 1, true, "thinking");
eq(tb.open, false, "收尾后要折起来");
eq(/字/.test(tb.children[0].textContent) && !/轮/.test(tb.children[0].textContent), true,
   "折叠标题只报字数，也不带轮次");
eq(__body.children.indexOf(tb) >= 0, true, "折叠 ≠ 删除：节点必须还在流里");

// ③ 正文：未定型的半截话，会被下一轮带走；定型的答复一直留着
appendTaskReasoning("这一版", 1, false, "content");
eq(boxes("tr-answer").length, 1, "正文一块");
eq(/is-done/.test(boxes("tr-answer")[0].className), false, "没收尾不算答复");
appendTaskReasoning("把阈值压到 120", 1, true, "content");
const done1 = boxes("tr-answer")[0];
eq(/is-done/.test(done1.className), true, "流完就是给人类看的答复");
appendTaskReasoning("下一轮起手但是半截", 2, false, "content");
eq(boxes("tr-answer").length, 2, "每轮定型的答复都留着，新一轮另起一块（1 定型 + 1 半截）");
eq(__body.children.indexOf(done1) >= 0, true, "定型的答复不许被下一轮带走");
const half = boxes("tr-answer")[1];
eq(/is-done/.test(half.className), false, "新起的一块还没定型");
appendTaskReasoning("", 2, true, "content");
eq(/is-done/.test(half.className), true, "第二轮答复定型");
// 半截话（没收尾就换轮）会被带走：第 3 轮起手时，第 2 轮若未定型就该消失
appendTaskReasoning("第三轮只说了半句", 3, false, "content");
appendTaskReasoning("第四轮接着说", 4, false, "content");
eq(boxes("tr-answer").length, 3, "第 3 轮的半截被第 4 轮带走（3 定型/在列 − 1 半截 + 1 新）");

// ④ 两条通道不共用节点
eq(boxes("tr-think").length >= 1 && boxes("tr-answer").length >= 1, true, "思考与答复各自独立");
eq(boxes("tr-think")[0] === boxes("tr-answer")[0], false, "不能混成一块");

// ⑤ 形状语言：没有头像、没有角色标签（那是"什么都想展示"的旧样子）
const cls = __classes(__body);
eq(cls.some(c => c.includes("avatar")), false, "过程流里不该再有头像元素");
eq(cls.some(c => c.includes("task-process-who")), false, "不该再有「生成器 · 第N轮」标签");
eq(cls.some(c => c.includes("task-process-bubble")), false, "不该再有气泡外壳");

// ⑥ 模型开口时把心跳那条撤掉（以前靠 emoji 嗅，现在由 kind 流程保证）
eq(__clears >= 1, true, "正文开始要清掉心跳位");
