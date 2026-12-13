# 06 · 设计约束与取舍

> 本文件记当前生效的设计约束：每条都能回答"为什么这样做"与"代价是什么"。
> 改动前先看这里，别把定过的事再翻一遍。实现细节看 `docs/11`，声明面看 `docs/09`。

## 一、分层与依赖

**四层边界**：`flow/`（顺序与交付）、`flow/<step>/tool/`（本步动作）、
`domain/`（判据与决策，纯）、`runtime/`（机制）。工程脚本 `toolchain/` 单独一类，
自足、不 import 项目内模块。理由：改动影响面可静态圈定。

**框架与任务物理分离**：机制全部在 `framework/`，任务包只放 `tasks/<id>/`。
依赖只允许 `tasks → framework`，反向由 `tests/test_layering.py` 钉住。
宿主配置由 `server.py` 启动时注入（`framework/settings.py`），框架不 import
`llm_config` 这类应用层模块。

**注册契约只有一份**：`tasks/<id>/task.yaml`。框架扫到它就注册，
`id` 必须等于目录名。任务不自己装配 Workflow（`entry:` 会被拒绝），
要挂运行期对象就写 `env: env.py:build_env`。

**声明式优先**：凡是能声明的都写进 `flow.yaml`；Python 只用于动态拼装。
未接线的键不许出现在文档里——写了不生效比报错更难查，所以键是白名单，
未知键加载期报错。

**框架不做的事**：条件分支、并行步、子流程复用、步骤级错误策略（回滚/补偿）、
运行时重规划。工业生产里"流程可审计"比"流程会自己变"更值钱。
失败策略只有 `retry` / `default` / `optional`。

## 二、数据与契约

**`needs` 与 `sees` 解耦**：`needs` 是数据依赖，`sees` 是模型可见范围。
把 `needs` 写胖能"碰巧让模型看见"，但会污染数据契约。

**`delivers` 与 `deliverables` 各写各的**：数据键进 `TaskData`，文件名进 `outputs/`。
非 `optional` 的产物是承诺，缺了整步失败；`optional` 的产物要代码自己 `io.deliver()`，
框架不自动登记（否则上一版还躺在 `outputs/` 里时会被记成"这一步又产出了一版"）。

**产物名单只有一个来源**：`flow.yaml` 的 `deliverables`，代码里用
`declared_products(io)` 取。加一张图只改 yaml。

**几何走薄端口**：`domain/ports.py` 只是一组窄接口（装载 / 初始几何 / 造形 /
几种量测……），函数名由任务自己定、框架不认识它们。判据只吃 `domain.model`
里的纯数据。

**`Layout` 不做 dataclass 化**：`layout` 是 `dict[str, dict]`，形状沿用上游，
契约写在 `domain/model.py` 的注释里。改形状会连带改出图与归档。

**`input_data.py` 只 `ast.parse` 不 `exec`**：上传件来自用户，exec 等于在服务器上
跑陌生代码。表达式支持有限（字面量、四则、变量引用、容器），读不懂的行必须进
notes 播报，不许静默。

**回写只守恒三条**：可 import、键名键序、值 + 语义约定。文本形态（空格、小数点、`+`）
不影响任何消费者，所以不要求逐字节相同。

**字段语义与约束分两处**：`domain/upstream.py` 定义"字段是什么"，
`domain/constraints.py` 一张一字段一行的表定义"允许什么值"（单位 / 范围 / 别名）。
两者变更频率差一个数量级，混在一起改范围要翻 77 个构造调用。
越界只提示、不夹取值。

## 三、模型与迭代

**迭代是框架的一等范式**：除 `episodes` / `refresh` / `stop_when` 外，
还声明 `heartbeat`（生成期间的心跳）、`episode_timeout` / `deadline`（单轮 / 整步时间
预算）、`progress`（哪些工具算"提交了新事实"）、`nudge_after`（连着几轮只读就提醒）。
理由：这些东西每个任务自己写一遍必然写成五套。

**主刹车是时间，不是次数**：思考型端点砍 `max_tokens` 会让思考没吐完就截断，
触发"重问 + 翻倍预算"，反而更慢。要控时长用 `episode_timeout` / `deadline` / 少
`max_rounds`。

**轮次预算用尽不是失败**：`exhausted` 单独出口，刷新事实后进下一个 episode；
最后一个 episode 用尽才带已有结论收束交人。步与步之间"预算用尽"和"办砸了"是两种结局。

**事实按 `refresh_every: round` 刷，不按 episode 刷**：一个 episode 内是 `max_rounds`
次"请求→工具"往返，而 `refresh` 过去只在 episode 之间跑 —— 于是模型提交的那几批校核
只写进了运行态，它在同一个 episode 的后半段**看不见**自己前半段测出来的结论，只能凭
那条早已掉出注意范围的草稿回忆。实测就是"重新规划"过成了"重新想一遍"：连着几轮产出
九千到一万六千字的规划，却没有一批新候选。
为什么不干脆每轮重发指令：那是几万字的 system 重发。所以插一条只说差异的"事实卡"
（`refresh.py:note` 定措辞，一个字没变就不插），默认口径仍是 `episode` —— 这条能力
出现之前的行为一字不变。空转（只读不交卷）仍然归 `nudge_after` 管：卡住闸门现在只在
"真的又交了一版、判据却没改善"时累加，两件事不再互相顶包。

**超时不判死整步**：迭代型任务的常识是"能改多少算多少"。

**"读过资料"不算进展**：进展必须由任务声明（`progress:`），框架不猜。
空转提醒要出现在**发生空转的那个 episode 内**，文案只有一份。

**工具的参数表由契约生成**：`ToolDecl` 的 `description` 只说"能干什么"，
`properties` 才是模型能看见的用法。参数表从 `domain/fields.py:tool_schema()` 生成，
`domain/tools.py` 只引用。声明与实现双向对照（实现读的键必须声明、声明的键必须被读、
无参工具不许挂参数表、每个参数要有 description）。

**不许有名不副实的工具**：声明承诺而实现做不到的工具会把模型引向错方向。
拆掉一个名不副实的工具时，提示词与手册也要一起改——它们同样是承诺。

## 四、运行期

**子进程与后端共生**：每建一个 worker 就登记进 Windows 作业对象
（`KILL_ON_JOB_CLOSE`）。`p.kill()` 杀父不杀子，`taskkill /T` 依赖权限，
后端被强杀时也来不及调用。只在 Windows 有效。

**worker 的请求处理路径里不许出现"第一次 import 重扩展"**：
`worker_main._warm_extensions()` 在起 `_read_stdin` 线程之前预热
`numpy` / `ezdxf` / `OCC.Core.*` / `shapely` / `rtree`；新增重依赖要加进那个名单。
预热必须写到真 `LoadLibrary` 那一层（`import OCC` 是空壳）。

**worker 的 `sys.path` 不许有会话工作目录**：否则 `input_data.py` 遮蔽同名模块。

**CAD 用哪个解释器由 `framework/pyenv.py` 一处决定**：
`settings.json` 的 `python_occ` → `CADAGENT_PYTHON` → 服务自身解释器。
存了但路径漂掉时要直接播警告，不许让用户对着"脚本失败"猜环境。
绝对路径只进 `settings.json`，不许写进代码。

**第二条工具链用具名槽，不再新增硬编码路径**：`settings.json` 的 `pythons: {槽位: 路径}`
＋ `tool_python("槽位")`（＝`resolve("槽位")["path"]`），环境变量按槽位派生
（`CADAGENT_PYTHON_<槽位>`，中文名走稳定散列后缀，不允许两个槽位共用一个变量）。
`python_occ` 就是默认槽（别名 `cad_python()`），老配置一字不改照样生效。
每个槽位的"缺包"清单各说各话：CAD 那五个包只贴在默认槽上（`python_packages: {槽位: […]}`
给别的槽位另写），别的槽位没写就没有要求 —— 一条永远成立的警告看多了，真缺的那条也没人看。

**长跑三件套**：`console: true` + 显式 `timeout`（全断面校核几十秒是正常值）、
问人之前收掉 worker（worker 的 cwd 开在会话目录里，人一停半小时目录就删不掉）。
收与起**成对**由框架保证：步骤声明 `park: 文件:函数`，问人处 `with io.parked() as stay:`，
人不让继续时 `stay(False)`（`StepIO.parked`）。以前每个人在环步骤各写一遍 `work.pause(env)`，
漏掉起回来那半截的症状是"下一步工具全回 worker 未启动"，看不出原因在这儿。

**计时在框架里**：任务侧一行计时都不写；`<会话>/timings.jsonl` 一行一条，
工具条目带 `args_chars` / `out_chars`，重跑覆盖。落点是会话目录——一 run 一份，
与 `session.json` 并排。

**工具链是资产**：数据文件与 `.py` 同等进指纹、必须被 git 跟踪、降级必须响。
按路径读的资产永远不会被 import，所以"没人 import 就不需要"这条豁免理由不成立。
判断一条 `.gitignore` 是否越界，问一句"新克隆之后这一步还跑得起来吗"。

## 五、人在环与外部接入

**人在环保留四处**：复用/跳过、底图确认、卡住闸门、交付确认。都是"程序不该替人决定"的点。

**只有最后一步的 accept 算成功**，其余一律 `NotDelivered`；坏版本不许覆盖好版本。

**外部 agent 接入独立成层**（`/api/agent/*`，另有同进程的 `/mcp`）：
GUI 的 `/api/*` 是给人的（cookie 鉴权、闸门应答里的表单归一化、可续接的 SSE），
让别的 agent 直接用它就得在接入层再抄一份闸门语义，必然与 GUI 漂移。

**写操作回环调用服务自己的 `/api/*`**：不复制闸门语义。MCP 层的工具直接调用 HTTP 层
的处理函数，不写第二套实现。

**没配 token 整层 503**；两把 token 分级（`agent_tokens.read` / `.act`，
`settings.json` 或 `CAD_AGENT_*_TOKEN`，按 mtime 热读）；**代答先留痕再转发**
（播 `🤖 外部 agent 代答闸门：…`）。

**`state` 有活 run 以 `run.state_dict()` 为准**，缓存里没有 `status` 就回读磁盘。
否则外部 agent 跑完立刻读到 `status=None`，最典型的反应是重跑一遍。

## 六、清单与文档

**桩清单是生成的**：`docs/stub-inventory.json`（`devtools/stub_inventory.py`，
`--check` 查过期、`--md` 出表）。文档里写"几处待填 / 几处被活代码调用"的地方必须
等于清单。每条桩必须写清真身在哪，裸 `TODO(fill)` 不许多。

**前端改动先量**：`app.js` 零测试覆盖，"看着像死代码"不足以动手。
`devtools/frontend_inventory.py` 出 `docs/static-inventory.json`，
从入口做可达性闭包（口径偏保守：只会把死的说成活），每条"死函数"再由闸换一套口径复核。
量具不引 Node 工具链。

**不做第二套字段/工具配置**：表单字段与交卷参数都出自 `domain/fields.py`。
再套一层 yaml 只会新增一处可漂的地方。

**待办先量再做**：量完发现不成立而收手，比照着做完的更省下次维护。
