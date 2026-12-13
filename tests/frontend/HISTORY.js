// tests/frontend/HISTORY.js —— 由 devtools/frontend_slice.py --run HISTORY 执行。
// 断"打开一条已结束任务时怎么解释落盘数据"那几条纯规则（B4 批次⑦ 拆出来）。
// fmtNum 在 app.js 里是数字格式化器；切片环境里没有，这里给一个可预期的桩。
function fmtNum(n) { return String(Number(n) || 0); }

const __fails = [];
function eq(got, want, why) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    __fails.push(`${why}：得到 ${JSON.stringify(got)}，应为 ${JSON.stringify(want)}`);
  }
}

// ── 三态归一：认不出的终态一律按"没成功"画 ────────────────────
eq(historyOutcome("done"), "done", "完成");
eq(historyOutcome("stopped"), "stopped", "中止");
eq(historyOutcome("failed"), "failed", "失败");
eq(historyOutcome(undefined), "failed", "没写终态＝不许画成已完成");
eq(historyOutcome(""), "failed", "空串同理");
eq(historyOutcome("running"), "failed", "历史里出现 running 说明落盘不完整，按失败画");

// ── 步号钳位：落盘比步骤表新就钳到最后一格，空步骤不许占一格 ──
eq(historyStepIndex({ index: 2 }, ["a", "b", "c"]), 2, "正常落在第 3 格");
eq(historyStepIndex({ index: 9 }, ["a", "b", "c"]), 2, "越界钳到最后一格（不画空步骤）");
eq(historyStepIndex({}, ["a", "b"]), -1, "没写 index ＝还没开始");
eq(historyStepIndex({ index: 0 }, []), -1, "没有步骤表时不许占第 1 格");
eq(historyStepIndex({ index: -1 }, ["a"]), -1, "-1 保持 -1");
eq(historyStepIndex(null, ["a"]), -1, "flow 缺失也不许炸");
eq(historyStepIndex({ index: 1 }, null), -1, "steps 缺失也不许炸");

// ── 右栏条目：只认有归属的结构化条目 ──────────────────────────
eq(historyRailState([{ kind: "artifact" }, { kind: "input" }]).length, 2, "两类都收");
eq(historyRailState([{ kind: "note" }]), [], "没归属的杂条不进右栏");
eq(historyRailState([null, undefined, 3, "x", { kind: "artifact" }]).length, 1,
   "脏数据（null/数字/字符串）不许当成条目");
eq(historyRailState([]), [], "空数组还是空");
eq(historyRailState(undefined), [], "落盘里根本没有 rail 字段也不许炸");

// ── 下载记录：摊平与去重 ──────────────────────────────────────
eq(historyDownloads([{ agent_downloads: [{ filename: "a" }] }, { agent_downloads: [{ filename: "b" }] }])
     .map((d) => d.filename), ["a", "b"], "按轮次摊平");
eq(historyDownloads(null), [], "没有 turns 也不许炸");
eq(historyDownloads([{}]), [], "这轮没有下载记录");
eq(historyUniqueDownloads([{ agent_downloads: [{ filename: "a" }, { filename: "a" }] },
                           { agent_downloads: [{ filename: "a" }, { filename: "b" }] }]
  ).map((d) => d.filename), ["a", "b"], "同名文件只列一次（成果区一行一个文件）");
eq(historyUniqueDownloads([{ agent_downloads: [{ filename: "" }, { nofile: 1 }, null] }]),
   [], "没有文件名的记录不占一行");

// ── 脚注：没有 token 记录时不许拼出看着像真数的「共 0 tokens」──
const bare = historyMetaText(undefined);
eq(bare.indexOf("tokens") < 0, true, "没有 usage 就不该出现 token 字样：" + bare);
has(bare, "只读记录", "脚注第一句");
const withUsage = historyMetaText({ total: 1234, prompt: 1000, completion: 234 });
has(withUsage, "1234", "有记录才报总数");
has(withUsage, "输入 1000", "输入/输出分开报");
eq(historyMetaText({ total: 0 }), bare, "total=0 等同没有记录");

function has(s, sub, why) {
  if (String(s).indexOf(sub) < 0) __fails.push(`${why}：${JSON.stringify(s)} 里该有 ${JSON.stringify(sub)}`);
}
