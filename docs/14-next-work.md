# 14 · 未完工作与当前读数

> 本文件的读数与 `docs/static-inventory.json`、`docs/stub-inventory.json` 对账：
> 改完代码重跑 `devtools/frontend_inventory.py --md` 与 `devtools/stub_inventory.py --md`，
> 读数跟着清单走，不手抄。

## 当前读数

- **测试**：25 个测试文件，零网络，夹具在 `tests/fixtures/`。每个文件都能单独执行
  （`<python> -X utf8 tests/test_xxx.py`，末行打印 `N failed`）。
- **桩清单**（`python devtools/stub_inventory.py --md` → `docs/stub-inventory.json`）：
  0 处待填 / 0 处被活代码调用（抽象接口 2 处、仅在文字里被提及 0 处）；
  改完重跑刷新，`--check` 会提示过期。
- **前端清单**（`python devtools/frontend_inventory.py --md` → `docs/static-inventory.json`）：
  前端实测：355 个顶层函数，0 个死函数，**0 个 >80 行函数**。
  后端发前端不接的事件 2 条（`task_data` / `task_timing`，框架能力尚无界面使用者）；
  前端等但后端不发的事件 0 条；JS 查了却不存在的 DOM id 0 个。
- **话术底数**（话术实测：78 处，18 种前缀）：framework 67 处 / tasks 11 处。
  口径 = `devtools/frontend_inventory.py` 数的**用户可见播报**（progress / console 行），
  不是源码里所有 emoji；数字由 `docs/static-inventory.json` 对账，改一处就得重跑。
  这是**正则口径**（只数文本与 `progress(` 落在同一行的；接收者不限于 `ctx`——
  `_progress(io, …)` 与 `_progress(ctx_of(io), …)` 都是真播报，写死会漏计）。

## A · 待办

| 项 | 现状 | 需要什么 |
|---|---|---|
| 示例覆盖度 | 三份示例已覆盖：`demo_hello_gate`（agent 迭代三件套、两种产物声明、`retry`、`teardown`）、`demo_budget_split`（`form.py` 宿主契约与 `multi_guide`、`checkpoint/ask_number/ask_form` 三种问法、`retry`/`default`/`optional` 各一步、`io.program`、`io.collect_products`、`resolve_python` 槽位）、`demo_panel_review`（`type: collab` 全家：`roles`/`submit`/`gate`/`stop`/`instruction`/`deliverable_role`/`max_no_improvement`，以及 `variants` 两条口径） | **没人演示**：`park` + `io.parked()`（没有常驻资源可收，示例里演不了）、`sees: all`（示例**故意不演**，见 demo_budget_split 的 flow.yaml 头）。要补就补 `park` 一条 |
| 4 个只有标记没有断言的切片 | `CARDS` / `CONSOLE` / `STEPBAR` / `THINK`，由 `tests/test_frontend_trace_slices.py` 的 `KNOWN_MISSING_SLICES` 点名 | 每个切片补 `tests/frontend/<NAME>.js` 断言，或把标记删掉 |
| chat 能力组（MCP） | 接口已留好：`agent_mcp.GROUPS` 是"组名 → 注册函数"的表，挂载时会自动发现 `agent_mcp_chat.py` 里导出的 `register(mcp) -> int`（文件不在就安静跳过，坏了只响一声、不带走 `task` 组）。鉴权在外层 ASGI，新组不许碰 | 要接 chat 的人只需回答两件事：暴露哪几样（对话、记忆检索、CAD 绑定？），以及只读 token 能看到哪些 |
| `state` 回的数据摘要是写死的键名 | `agent_api.state()` 按固定键名回一份 TaskData 摘要，而不是按任务声明 —— 写在公开接入层等于把任务的内部契约一起公布 | 泛化成"按声明回数据摘要"，或让任务自己声明哪些键对外可见 |
| 启动前的"输入说明书"只能给到一半 | `GET /api/agent/catalog/{task_id}` 已能摊开步骤构成、模型驱动步、命令行步、交付物与可选性；但**字段键与默认值**仍然读不到 —— 那一份是任务 `form.py` 现算的，框架刻意不认识表单函数名 | 若要启动前就给全：给 `form.py` 加一个**可选**约定（如 `def preview_fields(current=None) -> list[dict]`），有就调、没有就照现在这样只说"去哪读"。示例任务先支持，业务任务不改也不报错 |
| 设置界面缺解释器路由 | `framework/pyenv.py` 的 `state()` / `candidates()` / `probe()` 没有对应路由 | 在 `server.py` 加路由 + 前端面板；现在只能手改 `settings.json` |
| 工具链在缺文件目录里可能永挂 | 工程脚本在缺文件的目录里会停在半路不动，怀疑脚本在等 stdin | 给 worker 的等待加超时 + `stdin=DEVNULL`，再用故意缺文件的目录复现 |
| 过程行 marker 与协议字面量里的 emoji（**刻意保留**，不是欠账） | `TRACE_ICON_IDS` 那张表、`TRACE_*` 解析正则、以及 `addTaskProgress` / `appendTaskProcessLine` 的过程行文案里还有 marker 字符：它们渲染时被剥掉换成 sprite 图标，删掉反而会让那一行失去图标 | 要彻底清得连后端的播报文案与归档日志一起改，属于协议改动；界面层已经由 `test_no_pictograph_reaches_the_screen` 钉死，不会再长回来 |

**边界清单（schema 里刻意没有的键与行为，各有钉测试防悄悄长回来）**：

- `collab.pattern` 不是 schema 键："每个角色只发言一次"用 `rounds: 1` 表达；写了 `pattern:`
  在加载期报"不认识的键"，错误点名键名，比静默空转好查（`tests/test_flow_schema.py` 钉住）。
- `gate` 回的分数卡定型为 `framework.api.ScoreCard`（`framework/kernel/spec.py`）。
  `collab.py` 读卡走 getattr 不做 isinstance：真实任务的闸门常回更富的对象，名字对上就认。
- `roles[].system_file` 走 `refs.resolve_attr`，与 agent 步 `prompt.py:PROMPT` 同一口径：
  字符串当正文、可调用每轮调一次；解析结果既不可调用也没正文 ⇒ 加载期报错，不许静默降级。
- `type: llm` 是 `type: agent` 的同义写法（执行器只有一个，内部叫 `llm`），不是第三种步型；
  别名保留：删了会让写了 `type: llm` 的外部声明在加载期炸，而它并不误导。
- 按路径上传默认拒绝：没配 `agent_upload_roots` 时 `path` 分支一律 403，判目录先于判文件
  存在；`GET /api/agent/hello` 的 `upload_by_path` 只报开关不报目录。

## B · 前端当前状态

前端零单元测试覆盖，所以流程是"**先量 → 删证据确凿的 → 才谈拆**"。
量具 `devtools/frontend_inventory.py` 出 `docs/static-inventory.json`，
闸 `tests/test_frontend_inventory.py` 用 `--check` 防过期。

**口径**：入口 = `index.html` 内联处理器 / JS 顶层语句 / 挂到 `window`，从入口做
**可达性闭包**。同名局部变量会白送一条边，所以这个口径**只会把死的说成活，不会把活的
说成死**——报出来的"死"才敢当删除依据。两条配套：
① 模板插值 `` `${f()}` `` 里的调用算调用（把整个模板抹成空格会误杀活函数）；
② 每个"死函数"由闸换一套口径独立复核（原始文本里除声明行外必须零命中）。

**切片断言**：`devtools/frontend_slice.py` 按 `[X-BEGIN]…[X-END]` 抽段 + 极简假 DOM +
`node` 跑，末行打 `N failed`。现有 11 份：`TRACEROW` / `TASKFLOW` / `FORMFIELD` / `RAIL` /
`INPUTHINT` / `QCARD` / `HISTORY` / `SENDMSG` / `STREAM` / `GUIDE` / `HEARTBEAT`。
新增标记不写断言会红；欠账表会自清（账销了还留在表上也红）。
标记必须成对且不许嵌套（跨行的 `[X-BEGIN]` 会把后加的块整块吞掉，抽不到片段时
`--list` 会少一个名字、断言一条都不跑）。

**过程流的七类 `kind`**：`step` / `round` / `tool` / `problem` / `human` / `output` / `note`。
真值在 `framework/context.py` 的 `TRACE_KINDS`，前端 `TRACE_KINDS` 与后端必须一致；
任务侧缺省落 `note`。框架的播报全部带上 `kind`（`framework_progress_untyped == 0`），
分类由事件带，不靠文案前缀猜。

**图标（界面上一律不出现 emoji）**：这是美术口径，不是洁癖 —— 系统 emoji 随操作系统换
字形、换颜色、换字宽，混进去的那一行就是全场唯一会变样的东西，而它不报错，只觉得怪。
前端只有一套语言：`static/index.html` 顶部一份内联 sprite（50 个 `<symbol>`，
24 格、`fill="none"`、`stroke="currentColor"`），`app.js` 的 `TRACE_ICON_IDS` 把**行首**
marker 换成符号、marker 从显示文本里剥掉，文本仍走 `textContent`。
所以后端文案里的符号是"等着被换掉的键"：表里没登记的原样上屏（= 那一行露出 emoji），
句中的符号不会被换。分类靠 `kind`，不靠文案猜。任务侧的写法见 `docs/09`「播报文案」一节。
守门 `tests/test_trace_icons.py`（5 条：用到的必须有图标、表不许指向不存在的 symbol、
sprite 不许留死 symbol、风格一致、不许混外部位图）。

**品牌图标**：`static/icons/` 四个 logo 资产由 `server.py` 的四条 `/umi-logo-*` 路由发出去；
标题、侧栏、欢迎页用精修 PNG，过程行的「思考」徽章用同一图形的两帧灰度 SVG ——
进行中那帧自己在绕，定型换静止帧（CSS 只看行上的 `.running`）。

**顶层要真跑得完**：`devtools/frontend_boot.js` 在 node + 假环境里把整份 `app.js` 执行一遍，
`tests/test_frontend_boots.py` 要求它不抛，并自证有牙。
为什么不是 `node --check` 就够了：那是语法检查。app.js 是一整份经典脚本，顶层一抛，
**后面一条语句都不执行** —— 函数因提升还在、首屏又是 index.html 的静态结构，于是页面
看着正常、按钮全不响应。语法检查会全绿，只有真执行一遍才看得见。

**两条布局/噪声不变量**：

- `tests/test_css_trace_layout.py`：`.tr-flow` 必须显式 `display:block`，
  任何把 `.tr-row` 设成 flex 的规则必须排除它（思考块是"标题 + 正文"的容器，被拉成
  左右并排就会逐字竖排）；
- `buried_warnings == 0`：`⚠️` / `❌` 开头却没声明 `problem` 的行会被折叠组埋掉，
  "出事看不见"比"难看"严重。任务侧带 `kind` 的行数有棘轮（只许涨不许跌）。

**棘轮**：`LONG_FUNCTION_BASELINE = 0` —— 再写出一个 80 行以上的前端函数就会被闸咬住。
放宽要改这个数并在本文件写明理由。

## 执行约定

- 一次一块、一块一提交；改动从读数出发，新守门先故意改坏一次确认真的会红。
- 行尾全仓统一 LF，由根目录 `.gitattributes`（`* text=auto eol=lf`）钉住，`*.png` 走
  `binary`；脚本还原文件用 `write_bytes`（`write_text` 在 Windows 上会把 LF 刷成 CRLF）。
- 任何"我以为"先变成一条读数。宣布"不存在"之前必须说清**搜了哪些文件类型**；
  前端的证据要覆盖 `js/html/css/json`。
- 数值先落盘、再推断：`<会话>/timings.jsonl` 里有每次工具调用的 `args_chars` /
  `out_chars`，别再靠临时起 worker 现量。
- 服务需要重启才带上框架与接入层的进程内改动；`static/` 下的前端文件刷新浏览器即生效。
