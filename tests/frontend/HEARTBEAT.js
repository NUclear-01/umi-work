// tests/frontend/HEARTBEAT.js —— 由 devtools/frontend_slice.py --run HEARTBEAT 执行。
// 心跳的口径：后端 15s 播一条，秒数由前端本地每秒补（后端改成每秒一条会把过程流与
// 会话日志刷满）；读数并进「思考」那一行的标题，不再单开一行；字数只用已经收到的数。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
}

const BEAT = "决策节点 生成中 15s｜思考 7988 字 · 正文 0 字";

// ── 哪些行值得对一次表 ──
eq(hbAnchorOf(BEAT, 1000, true).secs, 15, "锚点存的必须是后端报的那个数");
eq(hbAnchorOf(BEAT, 1000, true).at, 1000, "对表时刻用收到那一刻");
eq(hbAnchorOf("🛠️ run_tool(args=[…])", 1000, true), null,
   "工具执行那类原地行不是心跳，不许走秒");
eq(hbAnchorOf("⏹ 正在中止…", 1000, true), null, "中止中的提示条也不走秒");
eq(hbAnchorOf("📊 「决策节点」第 2 轮｜用时 50s｜思考 7988 字", 1000, true), null,
   "轮次小结成一行，不是心跳");
eq(hbAnchorOf(BEAT, 1000, false), null, "历史回放只显示当时那一行，不造从回放时刻起算的假计时器");
eq(hbAnchorOf("", 1000, true), null, "空文本不炸");
eq(hbAnchorOf(null, 1000, true), null, "null 也不炸");
eq(hbAnchorOf("决策节点 生成中 0s｜思考 0 字 · 正文 0 字", 5, true).secs, 0,
   "开局那条 0s 也要起表：连接建好但一个字没吐的那一段最像已经死了");

// ── 秒数怎么补 ──
const a = hbAnchorOf(BEAT, 1000, true);
eq(hbSecs(a, 1000), 15, "刚对表：原数");
eq(hbSecs(a, 1999), 15, "不满一秒不许先跳");
eq(hbSecs(a, 2000), 16, "满一秒走一秒");
eq(hbSecs(a, 46500), 60, "过了 45.5s 就是 15+45");
eq(hbSecs(a, 301000), 315, "三位数也加得动");
eq(hbSecs(a, 500), 15, "时钟回拨：不许比后端报的更小，更不许出负数");

// ── 读数长在哪（并进思考那一行，不是另起一行）──
eq(hbThinkLabel(8, 0), "思考 · 生成中 8s｜0 字", "带秒数与已经收到的字数");
eq(hbThinkLabel(61, 12345), "思考 · 生成中 61s｜12345 字", "想了很久也要看得清");

// ── 兜底那一行（连一个字都没回来时）只许改秒数 ──
eq(hbRewrite(BEAT, 16), "决策节点 生成中 16s｜思考 7988 字 · 正文 0 字",
   "只改秒数：名字、字数、分隔符逐字保留（字数是后端真值，前端不许自己填）");
eq(hbRewrite("决策节点 生成中 105s｜思考 9 字 · 正文 0 字", 168),
   "决策节点 生成中 168s｜思考 9 字 · 正文 0 字", "三位数也换得掉（不是只替换一位数字）");
