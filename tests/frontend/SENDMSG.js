// tests/frontend/SENDMSG.js —— 由 devtools/frontend_slice.py --run SENDMSG 执行。
// 断"发给模型的那句话怎么拼"（B4 批次⑧ 从 send() 里提出来的纯函数）。
// 前缀（CAD 选中的句柄+图层）注入进来，这样函数本身保持可测。
const __fails = [];
function eq(got, want, why) {
  if (got !== want) __fails.push(`${why}：\n  得到 ${JSON.stringify(got)}\n  应为 ${JSON.stringify(want)}`);
}
function has(s, sub, why) {
  if (String(s).indexOf(sub) < 0) __fails.push(`${why}：${JSON.stringify(s)} 里该有 ${JSON.stringify(sub)}`);
}
const P = "[selected: 1F(LAYER_A)<Polyline>] ";

// 没附件：就是"选中前缀 + 原话"，一个字都不多加
eq(agentMessageFor("把阈值改成 120", [], ""), "把阈值改成 120", "纯文本原样送");
eq(agentMessageFor("看这几根", [], P), P + "看这几根", "选中信息在最前面");

// 文本 + 附件：既留用户原话，也替他说清"还交了文件、去哪儿读"
const both = agentMessageFor("分析这张图", ["input.igs"], P);
has(both, P + "分析这张图", "原话不能被系统提示挤掉");
has(both, "uploads/input.igs", "给的是 uploads/ 下的路径，不是本机绝对路径");
has(both, "read_uploaded_image / list_uploads", "告诉模型用哪两个工具去读");
eq(both.startsWith(P), true, "前缀仍在最前");

// 只发文件（用户没打字）：得替用户向模型说明收到了什么，不能送空消息
const only = agentMessageFor("", ["a.igs", "b.png"], P);
has(only, "用户上传了文件 uploads/a.igs, uploads/b.png", "多个文件按顺序列全");
has(only, "请分析并处理", "没打字也要给一句可执行的说明");
eq(only.includes("系统提示"), false, "用户没说话，就别假装他说了话");
has(only, P, "只发文件时选中信息也不能丢");

// 边界：uploadedNames 缺失当"没有附件"；多个附件顺序保持（模型按顺序引用）
eq(agentMessageFor("x", undefined, ""), "x", "uploadedNames 缺失不炸");
eq(agentMessageFor("", [], P), P, "空文本无附件＝只剩前缀（send() 上层已拦住，这里别自己加戏）");
has(agentMessageFor("q", ["z.igs", "a.igs", "m.igs"], ""), "uploads/z.igs, uploads/a.igs, uploads/m.igs",
    "顺序不许变");
