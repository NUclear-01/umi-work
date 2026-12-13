// tests/frontend/STREAM.js —— 由 devtools/frontend_slice.py --run STREAM 执行。
// 事件流自愈的两条规则（B4 批次⑨ 从 attachTaskView 闭包里提出来）。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
}

// ── 退避：翻倍、封顶（服务端重启那晚每秒重连一次，日志刷满也没接上）──
eq(nextReconnectDelay(1500), 3000, "1.5s → 3s");
eq(nextReconnectDelay(3000), 6000, "3s → 6s");
eq(nextReconnectDelay(8000), 15000, "8s → 封顶 15s（不是 16s）");
eq(nextReconnectDelay(15000), 15000, "封顶之后不再涨：不许越等越久没有上限");
eq(nextReconnectDelay(0), 3000, "没记录时按起步档翻倍");
eq(nextReconnectDelay(undefined), 3000, "首次也走同一套（不许第一次就 0 秒重连）");

// ── 看门狗判死：45s 没字节算断线，但两次重发之间留 20s 冷却 ──────
const T0 = 1_700_000_000_000;      // 随便一个"现在"
eq(watchdogDecision(T0, T0 - 10_000, 0), "alive", "10 秒前刚有字节：活着");
eq(watchdogDecision(T0, T0 - 45_000, 0), "alive", "正好 45s 还不算死（>45 才判死）");
eq(watchdogDecision(T0, T0 - 46_000, 0), "reattach", "46s 没动静：判死，重新接流");
eq(watchdogDecision(T0, T0 - 46_000, T0 - 5_000), "cooldown",
   "5 秒前刚重发过：这次别再动（不然会把自己拖进重连风暴）");
eq(watchdogDecision(T0, T0 - 46_000, T0 - 20_000), "reattach",
   "冷却正好到点（20s）：可以再来一次");
eq(watchdogDecision(T0, T0 - 600_000, 0), "reattach",
   "从没重发过（lastReattachAt=0）不算「刚重发过」");
eq(watchdogDecision(T0, T0, 0), "alive", "刚 touch 过当然活着");
