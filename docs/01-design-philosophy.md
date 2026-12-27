# UMI Work 设计理念（总纲）

> **本文档的地位**：本文是 UMI Work 的最高设计约束，记录项目设计者（用户）明确拍板的理念、边界与取舍。
>
> **给后续所有阅读本文的 agent 的约定（重要）**：
> 1. **先对齐、再动手**：任何改动 `host/`、`chat/`、`task/framework/`、`task/tasks/` 或前端结构之前，先通读本文，检查你的方案是否落在下述「修改权矩阵」与「硬边界」之内。不要用通用框架的经验（例如“后端渲染 JSON Schema 就不许前端写定制代码”“状态机应该放进框架层”）推翻本文已经定下的结论。
> 2. **区分「用户已确认原则」与「agent 补充实现细节」**：
>    - 第 1～10 节是**用户逐条确认过的原则**。除非用户本人明确提出修改，否则**不得删改这些原则的方向**，只能在代码演进后为它们补充更准确的落地位置说明。
>    - 各节末尾或第 11 节的「agent 补充记录」区域，留给后续 agent 记录实现中发现的坑、对原则的具体化解释、以及待用户确认的建议。**agent 自己提出的新主张必须标注 `[待用户确认]` 或写明理由，严禁伪装成用户已拍板的决定。**
> 3. **修改本文必须与代码、测试同步**：如果你修改了目录布局、公开接口、事件名或范式契约，必须同步更新本文相关段落、`task/docs/`、`docs/04-testing.md` 以及对应守门测试。在 commit 或交付说明里写清楚“为什么改、依据是什么”。
> 4. **冲突处理**：当旧代码、旧注释、旧测试与本文冲突时，以本文为准修改代码与测试；当本文没写清楚、存在多种解释时，向用户问清楚再改，不要擅自替用户做架构转向。

---

## 1. 一句话总纲与三层职责

UMI Work 是一个**任务工作台 + 自由对话助手**双路并行的系统（当前版本 **V3**）。

设计者最看重的两条原始思想（后续所有细化都从这里生长出来）：

- **对用户而言**：chat 与 task 双路清晰分开。会话目录、持久化文件、运行时状态、链路口径各自独立；除前端工作台与宿主接入层把两条路摆在同一个界面里之外，链路内部不出现耦合依赖。
- **对架构师而言**：task 模块拆成**应用层 / 框架层 / 任务层**，做到**文件夹级别的解耦**：
  - **应用层**只管基础应用功能与使用体验；
  - **框架层**只管各个任务中「单节点功能的定义、信息交换范式、流程调度」；
  - **任务层**只管自己任务相关的程序、skill、流程声明。

### 1.1 修改权矩阵（三层权力边界的核心）

设计者明确强调：**前端包含在应用层内**。后期针对特定任务想加前端或展示功能时，修改应用层（包括为它写专属路由、专属展示、专属控件）是**架构师的合法权力**，不算破坏解耦。

| 层 | 包含范围（物理位置） | 拥有什么权力 | 绝对不能做什么 |
| --- | --- | --- | --- |
| **应用层** | 前端（`host/static/`）+ 后端宿主（`host/`）+ 对话链路（`chat/`）+ 配置与密钥存储（`settings.json` / `settings.local.json`）+ 外部 agent 接入端口 + **Manager** | ① 针对特定任务定制路由、提示、表单控件、展示逻辑；② 在平台运行时**主动向 task 框架提供状态接口/端口**（注入回调与能力实现）；③ 驱动任务生命周期、持久化历史、管理用户与权限、跑 Manager。 | 不允许框架层反向改动它（见框架层禁区）；本身内部 chat 与 task 两条链路保持清晰分离。 |
| **task 框架层** | `task/framework/` | ① 定义单节点五种范式及其信息交换方式；② 流程调度、预算、停机、容错、生命周期；③ 定义事件协议、表单草稿合并规则、槽位契约与文件夹模板契约；④ 通过注入的 `Ports` 调用应用层提供的状态/配置接口。 | ① **不可 import、不可直接改动应用层对象**（禁 import `host`/`chat`）；② **不可直接读写应用层配置文件**（如 `settings.json`、`settings.local.json`），一切外部状态经 `Ports` 进来；③ 不可在加载/manifest 阶段 `exec` 任务代码；④ 不可在运行期原地篡改共享的 `Step`/任务声明对象；⑤ 不认识 ZWCAD、`cad_python`、具体任务名或某个任务专属字段。 |
| **task 任务层** | `task/tasks/<task_id>/` | ① 在 `task.yaml` 中基于框架约定的范式**选择性激活**框架已有功能（写槽位、写参数）；② 在框架模板允许的槽位文件里实现本任务的程序、提示词、校验器、表单定制、Tracker 状态机、共享 worker 与 skill。 | ① **不可直接修改 task 框架**（不能改 `framework/` 文件，不能 monkey-patch 框架对象，不能摸框架私有属性）；② **只 import `framework.api` 公开门面**，不 import `framework` 内部子模块；③ 不 import `host`/`chat`，也不 import 其它任务包；④ 不跨步骤引用文件路径、不扫描别的会话目录；⑤ 任务包文件夹保持独立自包含。 |

### 1.2 依赖方向一句话

```
应用层 (host / chat / 前端 / Manager)
    │  注入 Ports（LLM 配置解析、解释器解析、客户端工厂、轮间信箱…）与事件汇
    ▼
框架层 (task/framework，只暴露 framework.api)
    ▲  声明 task.yaml + flow/，运行期惰性解析槽位
任务层 (task/tasks/<id>，只 import framework.api)
```

框架层不知道应用层是谁；任务层只在声明里“点菜”，不改动厨房（框架）的锅。

---

## 2. 双路隔离、用户认证与配置权限（Q1）

### 2.1 用户已确认原则

1. **部署愿景**：UMI Work 将来跑在服务器上，用户通过轻量客户端、前端网址或自己的 agent 助手间接调用。当下出于 AI 应用急迫性先实现功能、再完善互通；当前阶段的隔离方式采用**会话文件夹复制 + 相对路径**（`history` 文件夹拷走即可迁移）。
2. **chat 与 task 会话物理分开**：
   - chat 会话根目录：`data/chat_sessions/<sid>/`；task 会话根目录：`data/task_sessions/<sid>/`。
   - 两者的 `session.json` 结构不同、**不共享 runner、不共享会话状态**：chat 存对话 `messages`/`turns`/ZWCAD 绑定；task 存 `task_id`/`variant`/`lineage`/`task_state`/`handoff_files`。
   - 持久化到 JSON 里的路径一律用**相对路径**（相对会话目录或仓库根），代码内部运行时临时解析成绝对路径，避免文件夹复制迁移后路径失效。会话 id 全局可定位，chat 接口拒绝 task sid，task 启动不会把 chat 会话改写成 task。
3. **认证方式**：采用用户习惯的**用户名 + 密码**登录（密码存 PBKDF2 哈希，不存明文；登录态用 HttpOnly session cookie）。同时过渡期保留原 Access ID 作为管理员兼容通道，方便手动测试。
4. **权限分级**：
   - **管理员（admin）**拥有高权限设置端口的修改权：例如 LLM API 配置、多 LLM 配置、Python 解释器路径/默认槽位配置等。
   - **普通用户（user）不能修改这些全局配置**，后端接口必须强制拦截（403），不能只靠前端把按钮藏起来。
   - 会话带 `owner` 归属：普通用户只能看到/打开/操作自己的会话，管理员可管理全部。
5. **外部接入凭证**：外部 agent 走独立服务端口与分级 token（见第 7 节），不混用浏览器登录 cookie。

---

## 3. 表单定制：统一 `form` 模式 + 前端控件注册表 + FormDraft（Q2）

### 3.1 用户已确认原则

设计者要求：customizer 要尽量**灵活且简单**地定义前端表单的展现方式，同时保持任务层的独立性。

1. **对外只保留一种表单模式 `mode: "form"`**（不再让 `guide` / `form` / `multi_guide` 三套协议并存）。多页表单就是 `form` 的 `pages` 数组，单页只是 `pages` 长度为 1 的特例。选项题 `choice`、纯文本 `text` 作为轻量问答保留。
2. **任务侧 `form.py` 契约简单直白**：导出 `schema(base) -> dict`（可选 `parse_import(text, filename)`）。
   - `schema` 返回声明式字典：顶层含 `title`、`layout`（`wizard` 分页向导 / `flat` 平铺）、`pages`（非空列表，每页放 `fields` 或 `sections`，可带 `intro`、`intro_image`、`columns`），以及可选 `import`（`{"accept": [".py"], "label": "..."}`）、`submit_label`；字段宽度用 `span`（或字段内 `columns`）、单条件显隐用 `visible_when: {"key": "其它字段key", "equals": 值}` 或 `{"key": ..., "in": [...]}`。
   - 字段类型固定为框架校验器认可的 **10 种核心 type**：`text`、`number`、`textarea`、`select`、`multi_select`、`checkbox`、`file`、`table`、`info`、`custom`（整型数值用 `number` 配 `step: 1` 或在 `props` 声明；多行文本用 `textarea`）。其中 **`custom` 是灵活性的出口**，必须带 `widget` 名称字符串与可选 `props` dict。
   - **表单说明的呈现深度（用户 2026-12-26 明确确认）**：表单表面只放干净的标签、输入控件与必要的参考配图，**不要把 hint、页 intro、默认文件解释、草稿恢复提示等细枝末节平铺在表面**（也不把默认值再拼进 hint 文字重复一遍，默认值已在输入框里）。必要说明通过**增加前端深度**展示：在标签/页签/分组标题旁放一个**蓝色问号 `?` 控件**，点击弹出临时说明框（popover，点外部或 Esc 关闭）。`section` 级参考配图用 `image` 键交给框架透传渲染成图片，绝不把图片路径当文字拼进 `intro`；任务的内部开发备注（遗留编号、内部文档代号等）不混进给用户的 `hint`。
3. **`custom` 控件走前端注册表，不 eval 字符串**：
   - 框架与后端不认识任何具体 widget 名字，只透传 `{"type": "custom", "widget": "...", ...}`。
   - 前端维护 `CUSTOM_WIDGETS` 注册表（因为前端属于应用层，架构师完全可以针对特定任务写一个漂亮的专业控件注册进去）。**前端禁止 `eval` 任务传来的 JS 字符串**。
4. **导入与草稿：用框架管的 `FormDraft`（绑定 `checkpoint_id`）替代时序赌博**：
   - 旧问题：导入 `input_data.py` 靠往 `io.pending_import` 塞值赌时序，容易丢值或与屏幕上的值打架。
   - V3 规则：导入发生在某个具体表单检查点（`checkpoint_id`）上，框架维护该检查点的 `FormDraft`。导入解析出的值**合并**进草稿（**表单声明之外的 extras 自动保留在草稿/提交值里**），而用户在屏幕上已经填写的表单值优先；合并后的结果通过 `form_draft` 事件实时刷新前端控件。
   - 任务侧解析 `.py` 参数文件**绝不 `exec`** 用户上传代码，只用 AST 字面量解析（框架提供 `parse_literal_assignments`）。
5. **任务配图走通用安全资产路由**（如 `/api/task-assets/{task_id}/{relpath}`，限图片扩展名、限任务包目录内），不再写死某个任务专属的 `/guide_img` 目录。

---

## 4. 解释器配置与本地/远程程序执行（Q3）

### 4.1 用户已确认原则

1. **配置文件读写全部在应用层**：框架层绝不自己打开 `settings.json` / `settings.local.json`。
2. **解释器槽位模型**：架构师在配置里写：
   - `default_python_slot`：默认解释器槽位名；
   - `pythons: {"槽位名": "python.exe 路径"}`：自定义解释器表。
   应用层解析这些配置，并把 `resolve_python(slot)` 作为端口注入框架 `Ports`。
3. **框架公开接口保持通用**：
   - `framework.api.tool_python(slot)`（已删除带 CAD 色彩的 `cad_python`）；
   - `io.program(..., python_slot=...)`：框架把 argv[0] 换成 `Ports.resolve_python(slot)` 解析出的解释器路径。
4. **关于“云端 agent 驱动用户本地程序”**：
   - **本期（V3）的实际执行接缝**：代码未单独定义 `ExecutorPort` 类型；外部程序统一走 `io.program(...)` → `console.run_program`（本机 `subprocess.Popen`），解释器路径经 `Ports.resolve_python(slot)` 注入。可替换的 **Executor Port** 抽象（`LocalSubprocessExecutor` / `RemoteRunnerExecutor`）为第二期规划，尚未在 V3 实现。
   - **第二期做本地 runner**：设计者已认可把“本地 runner 主动出站连接云端”写入文档作为第二期路线（详见 `docs/03-project-status.md`）。不为了远端执行提前把框架复杂度拉高。

---

## 5. Manager：应用层的特色旁路助手，双路接入口 + harness（Q4）

### 5.1 用户已确认原则

Manager 是**应用层的东西、是特色功能**，**chat 和 task 两条链路都要提供接入口**。它是一个独立于作业进程之外的 agent，职责有四件：

1. **即时答疑**：在作业 agent 干活时，回答用户“现在做到哪一步了”“正在做什么”等疑问，**不打断作业主流程**。
2. **信息中继**：用户对当前工作进程有新指示或提案、但不想打断当前进程时，提供一个窗口把话带给作业 agent。
3. **澄清追问**：用户表述不清楚时，Manager **立即向用户追问、要求补充说明，不生成中继条目**（绝不把一句模糊的话直接塞给作业 agent）。
4. **即时撤销（用户反悔）**：
   - 只要中继消息还处于 `queued`（排队未投递）状态，用户反悔可以**原子撤销**。
   - 如果作业 agent 已经把消息取走（`delivered`），Manager 必须**如实告知“对方已取走、无法撤回”**，并建议发一条纠正补充，**绝不谎报撤回成功**。

**Manager 中继的硬边界——检查点/选项步（用户拍板）**：flow 的选项步/表单检查点是主进程**阻塞等待用户本人直接作答**的步骤，此状态下进程无法接受中继消息。Manager 只能给**运行中的进程**传递补充信息，**绝不代收用户的选项再尝试转交给阻塞的检查点**（即便模型误调 `propose_relay`，应用层也直接拒绝入队，确定性回执写明未投递）。遇到此类提问/选项回答时，Manager 必须在 brief 可选项的帮助下**引导用户去主进程的检查点卡片或输入框直接选择**（前端同时提供“去主进程直接选择”跳转按钮，收起 Manager 面板并定位到检查点）。

### 5.2 用户拍板的可靠性与质量约束

1. **结构化工具替代文本暗号**：用 `propose_relay` / `cancel_relay` 这类结构化工具调用代替脆弱的 `【转述】` 文本标记。底层是带锁的状态机队列：`queued → delivered / cancelled`，`drain`（投递）与 `cancel`（撤销）在锁内互斥。重复投递同一条排队消息幂等去重。
2. **task 侧要有自己的状态机与说明，Manager 看到和回答都要 harness**：
   - 设计者原话要点：针对 task，任务层要维护一个**状态机（Tracker）与说明**——任务层自己也需要它；Manager 看到的东西和回答都需要 **harness（约束与精简）**，不能像旧版业务任务那样回答效率差、效果差。
   - **Tracker 属于任务层**：在 `task.yaml` 用 `status` 槽位声明（例如 `flow/_shared/status.py:Tracker`）。它实现 `feed(event, data_snapshot)` 和 `brief() -> dict`。它只做纯计算与状态归纳，不做副作用 I/O，框架在缺省时提供通用 `DefaultTracker`。
   - **任务层要写状态说明**：说明阶段划分、关键业务数据键含义、Manager 该如何解读当前状态。
   - **Manager harness（应用层负责）**：喂给 Manager 模型的上下文必须是精简结构化的（Tracker 的 `brief`：`phase / headline / progress_text / metrics / manager_hints` + 少量受限的活动摘要行 + 按需查询工具），**限制上下文长度，绝不把原始大日志整段灌给 Manager**；回复保持简短有据。
   - **确定性回执**：中继投递后的回执由运行时用确定性文案生成，不再额外烧一次 LLM 去说客套话。
3. **chat 侧接入口**：直接接应用层 `RelayQueue`。chat 正忙时，在下一轮模型请求前注入排队的用户补充；chat 空闲时默认立即开启新对话轮次。
4. **Manager 持久化与会话隔离**：中继队列状态持久化到对应会话目录，重启后仍能查询/撤销未投递项；不同会话、不同用户的 Manager 对话上下文互不串线（加锁隔离）。

---

## 6. `io` / `env` / `RunContext` 职责划分与任务历史持久化（Q5）

### 6.1 用户已确认原则

1. **废除公开的胖 `TaskContext`（`ctx`）和宿主引用**：任务函数不再拿到一个什么都能改的 `ctx`，也不持有宿主的 runner 引用。框架内部只保留**私有 `RunContext`**。
2. **宿主不直接改运行内部字段**：宿主拿到的是框架公开的 **`RunHandle`**，通过 `run()`、`request_stop()`、`answer_checkpoint()`、`pending_checkpoint()`、`apply_form_import()`、`data_snapshot()`、`state_snapshot()` 等公开方法驱动任务。
3. **任务槽位签名统一为 `(io, env)`**：
   - `io` 是框架给任务的白名单数据总线/交互门面（任务只能调公开白名单方法，下划线私有件禁碰）；
   - `env` 是任务自己的活对象（例如常驻 worker 进程句柄等，由任务的 `env.py` 构建，`close()` 负责清理）。
   - `EnvBase` 只保留只读路径与 `notify` 等基础能力，**删除 `zwcad_bindings`、`sessions_root`**。
4. **跨会话历史复用不由任务自己去扫目录**：任务只看自己的 `uploads/`、`outputs/` 和自己的工作目录；要用上游任务的产物，走应用层的显式交接机制（见第 8 节）。任务的 `step.py` 和输入工具里不允许再出现 `sessions_root` 扫描。
5. **刷新/重启后已完成任务的历史记录不能丢**：
   - 设计者明确指出旧版痛点：“现在前端刷新后已完成任务的历史记录会清，任务进程后端应该有自己维护的历史而不是交给浏览器缓存。”
   - V3 实现原则：任务进程后端自己持久化完整历史——**`events.jsonl`（完整事件日志，流式思考合并后落盘）+ `session.json` 的 `task_state`（状态快照）**。前端打开或刷新会话时拉取完整 `events` 列表，用与实时 SSE **完全相同的事件处理函数**重放，恢复详细过程流、思考块、命令行、步骤条、产物列表。任务终态包含 `done`、`stopped`（主动停止）、`not_delivered`（确认步不交付收束）与 `failed`（异常）。

---

## 7. 任务包目录、五种范式与专属模板、外部 Agent 端口与前端红线（Q6 / Q7）

### 7.1 任务包目录：框架契约部分 + `flow/` 自包含

设计者原话要点：“除了框架契约的固定部分，task 其余的东西就是按 flow 分好文件夹来的，但现在节点不是有五类吗，每一类一个模板就行了，类型间不用统一。”以及“`flow/_shared/` 保存共享的工具”。

1. **任务包根目录只允许出现框架契约固定项**：
   - `task.yaml`（流程声明）；
   - 声明中用到的契约文件，如 `form.py`（表单 schema/导入）、`env.py`（环境对象）；
   - `flow/` 目录。
   - **不允许**顶层再冒出 `domain/`、`runtime/`、`internal_lib/`、`panel_lib/`、`res/` 之类的目录——这些全部收进 `flow/` 内部（跨步共享的放 `flow/_shared/`，属于某一步的放该步骤文件夹内）。
2. **`flow/` 布局**：
   - `flow/steps.yaml`：步骤声明列表（v2 格式）；
   - `flow/<序号>_<名字>/`：每个步骤一个文件夹，按所属范式的专属模板组织；
   - `flow/_shared/`：保留共享目录，放共享工具、跨步代码、共享 worker 子进程程序等。**下划线 `_` 开头的目录永远不是步骤**，框架跳过步骤扫描；不允许孤儿步骤目录。
   - 槽位引用（`slot.py:func` 或 `slot.py`）的文件必须落在**本步骤文件夹内**（或按契约允许的共享 ref 形式，以框架校验规则为准——核心原则：不许跨步骤目录乱指文件路径）。
3. **五种范式（封闭集合）**：只认 `code`、`agent`、`confirm`、`gated-loop`、`collab` 五种。删除 `llm` 等别名。类型之间的内部文件结构**不要求统一**，各有一套清晰模板：
   - **`code`**：必须有 `step.py`（导出 `run(io, env)`）；禁止放 `prompt.md`/`prompt.py`/`contract`/`verifier` 等模型类文件。
   - **`agent`**：提示词 `prompt.py` 或 `prompt.md`（二选一），可选 `tools.py`（导出 `make_tools` 或工具列表，统一入口，**不再自动扫描 `tool/` 子目录**）、`stop.py`（`stop`）、`system.py`、`instruction.py`、`contract.py` 及步骤内 `skill/` 目录。工具/钩子槽位文件放步骤文件夹根部，支持 `tools.py:make_tools` 这类 `文件名:函数名` 的显式 ref（ref 文件须在本步骤文件夹内）。
   - **`confirm`**（确定性人在环确认，见 7.2）：`confirm.py` 导出 `build_view(io, env)`，可选 `on_feedback(io, env, feedback)`。`task.yaml`/`steps.yaml` 不写 `budget`/`with`/`sees` 等模型参数。
   - **`gated-loop`**（Loop 复合步范式，本质是 code+agent 组合迭代）：模板含 `prompt.py`（或 `prompt.md`）、`verifier.py`（导出 `verify`）、`stop.py`（导出 `stop`）。
   - **`collab`**：多角色协作复合步，按契约声明各角色槽位与模板文件（精确模板以 `task/framework/spec/` 与 `task/docs/02-task-authoring.md` 为准）。
4. **加载与 manifest 绝不 `exec` 任务 Python 模块**：框架用 AST 检查文件里是否定义了要求的函数名；真正的模块 import 推迟到运行期执行该步骤时惰性发生。`registry.discover` 与 `task_manifest` 是纯 YAML/静态投影（测试会放一个顶层直接 `raise RuntimeError` 的任务来验证 discover/manifest 不执行它）。

### 7.2 `confirm` 与 Loop 步内人环严格区分（C1）

设计者拍板 **C1 方案一**，并特别强调：**不要把 Loop 步里的人在环跟 `confirm` 节点搞混**。

- **`confirm` 节点**：**确定性的人在环确认，不依赖 LLM**。
  - `confirm.py` 导出 `build_view(io, env)`（构造展示内容/选项/预览），可选 `on_feedback(io, env, feedback)`（用户提修改意见时先调用它处理反馈）。
  - 用户 **approve** → 把声明的 `delivers` 写入数据总线，进入下一步。
  - 用户 **abort（不交付/放弃本方案）** → 抛框架级异常 `NotDelivered`，任务以 **`not_delivered`** 状态优雅收束（**不是 `failed`**，不覆盖好版本产物；`NotDelivered` 不被 retry/default/optional 吸收，但 `env.close()` 仍会执行）。
  - 用户 **revise（带反馈修改）** → 有 `on_feedback` 就先调用它再重新提问确认；无 `on_feedback` 则把反馈写入结果供后续步骤使用。
- **Loop 步（`gated-loop`）内部的人环**：Loop 是**一个常用的复合步范式**（用 `code` + `agent` 硬拼其实也能拼出来），它内部的 `verifier` 或工具里调用 `io.ask` / `io.checkpoint` 是该 Loop 节点**内部迭代机制**的一部分，跟独立的 `confirm` 节点是两回事，不得混为一谈。

### 7.3 常驻 worker 与子进程协议程序的归属（Q6 答疑记录）

设计者问：“业务任务的常驻 worker 与子进程协议程序是什么东西？”
答：业务任务自带的父子进程工程组件——父进程客户端句柄拉起长驻 Python 子进程，用 stdin/stdout 一行 JSON 发命令与收结果（进度行走 `op=line`），子进程常驻内存保住几何内核等大对象避免每步冷启动重载，Windows Job Object 保证后端退出时子进程树随之回收。它属于**任务层自己的程序**，框架不定义它，迁移后放在该任务的 `flow/_shared/` 下。

### 7.4 外部 Agent 接入：专属端口、MCP + 两个 HTTP 页面（Q7）

设计者原话要点：“MCP 反而是最自由的部分，我只希望外部 agent 能接入就行了，最好是专门准备一个给外部 agent 的服务端口，里面有专供 agent 阅读的使用说明和接口，这样连 skill 都不需要了。”以及“我倾向只做 MCP + 说明书/自述两个 HTTP 页面”。

1. **独立端口**：外部 agent 服务跑在**独立 HTTP 端口**（同进程内第二个 uvicorn server，默认 `8322`，GUI 主端口默认 `8321`）。
   - 主 GUI 端口**不再挂载 `/mcp` 或 `/api/agent/*`**；删除旧的 `chat/skills/task_mcp.md`（外部 agent 不再需要装 skill）。
2. **独立端口只提供三样东西**：
   - `POST /mcp`（MCP streamable-http 服务）；
   - `GET /guide`：**专供外部 agent 阅读的 Markdown 使用说明书**（动态生成，含连接方式、工具清单与约束、分段工作流建议，工具名与 MCP 实际注册工具一致）；
   - `GET /hello`：**JSON 自述**（服务名、版本、MCP 地址、guide 地址、健康状态）。
   除了静态资源或 MCP 协议自身的必要端点外，不额外开网页接口。
3. **自包含手册写进协议本身**：MCP `instructions` 写一份**自包含作战手册**（外部 agent 连上 MCP 就能直接读懂怎么用），每个工具的 `description` 写清参数、约束与典型错误。接入方不需要任何预装 skill。
4. **鉴权与安全**：
   - token 鉴权放在最外层中间件；分 **`read`（只读）** 与 **`act`（可写/可执行任务）** 两级权限。`/guide` 和 `/hello` 免 token 以便 agent 先读说明。未配置 token 时拒绝服务（503）而非裸奔。
   - 只列 **task 会话**（外部 agent 不应看到用户的私人 chat 对话）；产物下载禁止读 `session.json`、`events.jsonl`、`.task.lock` 等内部文件。
5. **进程内直接调共享应用服务**：MCP 工具直接调用应用层共享服务（`AppServices`），**禁止 HTTP 回环调自己的 `/api/*` 或伪造 cookie**。用上下文变量把当前 token 的 scope 传进工具函数，read token 调写工具必须被拒绝。

### 7.5 前端：原生 ESM、治理 `app.js`，但守三条红线（Q7）

设计者原话要点：“目前的 logo 和 task 右侧的 work flow 行为请保持，保留详细的上下文显示和监测机能，其余的我觉得你可以自由的修改，我也很想治理 app.js 臃肿的问题。”

1. **技术路线**：前端拆成**原生 ES Modules**（`host/static/js/` 下多文件，`index.html` 用 `<script type="module">` 引入），**不引入 npm/打包链**。
2. **三条不可逾越的红线**：
   - **红线一：logo 与内联 SVG sprite 图标不动**。4 个 logo 文件与 URL、`index.html` 里 50 个 `<symbol>`（及其图标引用关系）原样保留；过程行 `TRACE_ICON_IDS` marker 映射保持与后端文案兼容。
   - **红线二：task 右侧 workflow 行为保持**。步骤分节 rail（准备阶段 + 各步的展开/收起、deliverable/产物计数、`填写参数`/`输入数据（只读）`入口、默认展开规则）、参数卡 `#railCards`、`#railUsage`、步骤状态标记与颜色类、命令行面板入口与折叠行为保持原有体验。
   - **红线三：详细上下文显示与监测机能保留**。顶栏四项统计（输入 `statPrompt`、输出 `statCompletion`、上下文 `statCtx` 即单次调用 prompt 规模、速度 `statSpeed`）、任务 `usage` 与 `last_prompt`、思考流块（`task_reasoning` thinking/answer）、工具行与参数/结果展示、七类 `task_progress` 归类渲染（含结论直显与业务详情折叠、心跳行）、计时与生成秒数心跳、检查点交互全部保留，并在 state 接口里提供后端已有的上下文峰值（`context_stats`）信息供查看。
3. **治理 `app.js`**：把状态归约（reducer）、表单逻辑、workflow 分组纯逻辑、事件流读取、图标/marker 工具、Manager、设置、认证等拆成独立 ES 模块。纯函数模块必须能被 Node 直接 import 做单测（无 DOM 依赖），入口 `main.js` 负责组装 DOM 事件。

---

## 8. 超长工作流的分段开发（设计理念之一，必须主动支持）

设计者原话要点：“长链上的前后两个业务任务本身就是一个长链任务的不同模块，我希望这个工作台能更主动的支持超长工作流的分段开发，这也是我的设计理念之一，但这不代表 task 文件夹下的独立性可以妥协。”

1. **问题背景**：真实工程链非常长（业务算例建模 → 构件布置 → 复核检查……）。开发或调试后半段时，工程师不可能每次都从头把前几个小时的算例重跑一遍。因此工作台要**在应用层主动支持把长链拆成若干可独立运行、独立调试的任务段**。
2. **两条不可妥协的底线**：
   - **分段开发 ≠ 任务包互相耦合**：任务包文件夹独立性绝不可妥协——下游任务包绝不 import 上游任务包代码、绝不扫上游会话目录、绝不靠共享内存字典传文件。
   - **跨会话交接只能由应用层显式执行**：交接动作发生在宿主服务层，有明确记录、可追溯。
3. **机制（V3 落地）**：
   - 下游任务在 `task.yaml` 声明可选 `inputs`：
     ```yaml
     inputs:
       files: [input_data.py, shared_params.py, frame_list.py]
       patterns: ["model_*.pkl"]
       description: "上游任务的参数与几何模型产物"
     ```
   - 应用层 `HandoffService`（`host/handoff.py`）根据 `inputs` 去匹配候选上游 task 会话（在源会话的 `outputs/`、`uploads/`、声明的 workdir 及 `*_work` 目录里找文件），按匹配度排序给前端推荐。`inputs.strip_timestamp: true` 会把宿主交付时加上的 `_YYYYMMDD-HHMMSS` 时间戳后缀剥掉还原原名，同名多份取时间戳最新一份，避免目标 `uploads/` 收到无法被任务识别的改名文件。**继承程度必须在交接时由用户选定**（`inputs.presets` 声明各继承档位的 `id/label/description/files/patterns`，前端弹窗先选档位再交接）：每个档位只交接该档需要的文件、把档位选择持久化到 `uploads/.handoff_choice.json`，第 1 步读取后直接按该档位执行而不再重复弹“跳过哪些阶段”选项；选“重画/重跑”就必须真实执行对应脚本（`skip` 优先于 `force`），并在进度与命令行如实区分“已实际执行”与“沿用未重跑”，绝不把缓存跳冒充重新生成。
   - 用户在前端「分段接续」入口选定来源会话（也可指定文件子集）后，应用层把匹配文件**原子拷贝进下游会话的 `uploads/`**（先写 `.tmp` 再 `os.replace`），并在下游 `session.json` 记录 **`lineage`（血缘：来自哪个会话、哪个任务、哪些文件、时间）** 和 `handoff_files` 汇总。源会话与下游工作目录不被污染。
   - 下游任务启动时从自己的 `uploads/`（含 handoff 进来的文件）正常读取并铺进工作目录，对它而言跟“用户手动上传了这些文件”完全一样。若交接时下游第 1 步已停在待应答检查点，应用层在拷完文件后自动中止该检查点等待并原地重跑第 1 步（返回 `restarted=true`），让任务立即消费交接产物；只有任务未在运行时前端才给出“现在启动任务”按钮。界面只如实汇报交接与缺失项，不提前写“产物已就绪”。
4. **文档与测试要求**：框架与任务文档写明 `inputs` 声明方法；Handoff 的匹配、拷贝、`lineage` 记录、路径穿越防护都要有自动化测试覆盖。

---

## 9. 流程声明与静态契约的关键细则（补充自用户对齐与实现契约）

以下为配合上述理念落地、经用户确认方向一致的工程规则（精确白名单见 `task/framework/spec/`）：

- `task.yaml` 键白名单：`id, name, description, flow, workdir, form, tags, env, variants, inputs, status`。拒绝 v1 的 `entry:` 等旧写法。
  - `status` 为可选 Tracker 槽位 ref（如 `"flow/_shared/status.py:Tracker"`）。
  - `inputs` 为可选分段接续声明（见第 8 节）。
  - `form` 声明表单定制模块路径（如 `form.py`）。
- `steps.yaml` 为 `spec: 2`（或框架规定的 v2 标识），每个 step 的 `kind`/`type` 只能是五种范式之一；每个范式允许的配置键不同（`_KEY_SCOPE`），例如 `confirm` 不允许 `budget`/`with`/`sees`；数据依赖满足 `sees ⊇ needs` 之类的静态约束以框架 spec 模块为准。
- 框架 `framework/api.py` 是任务与宿主访问框架的**唯一公开大门**（`__all__` 明确导出）。任务代码出现 `from framework.runtime...` / `import framework.runtime...` 均视为违反门面规则（守门测试用 AST 检查）。
- 框架公开接口与内部目录里不得再出现 `ports/` 旧包（`Ports` 是 `ports.py` 单文件 dataclass）、`config.py`（读写 settings）、`pyenv.py`（解释器探测属于应用层）、`testing.py`、`authoring/`、`runtime/relay.py`（中继属于应用层 Manager）。

---

## 10. 测试、文档与交付节奏的理念

1. **清空历史包袱**：旧 `task/tests/` 与旧 `task/devtools/`、旧文档清单全部清掉重写，不让为旧结构量身定做的测试把新架构拉回旧样子。
2. **零额外依赖测试栈**（C4，用户授权选择）：
   - Python 用标准库 `unittest`，测试放仓库根 `tests/`；每个测试文件既能被 `unittest` 发现，也能单独 `python -X utf8 tests/.../test_x.py` 执行。
   - 前端纯逻辑用 Node 内置 `node:test`（`node --test tests/frontend/*.test.mjs`），不装任何 npm 包。
3. **测试清单单一真值**：`docs/04-testing.md` 是唯一测试清单文档，逐个测试文件写清“这个 test 旨在测什么、防的是什么退化”。`tests/app/test_docs_sync.py` 自动核对磁盘上的测试文件与文档清单完全一致，防止测试和文档各写各的。
4. **文档分层布局**（C3）：
   - 仓库根 `docs/`：放顶层设计理念（本文）、应用层架构（`02-application-architecture.md`）、当前项目状态与路线（`03-project-status.md`）、测试说明（`04-testing.md`）。
   - `task/docs/`：专属 task 的文档目录，只存框架与任务编写文档（`01-framework-architecture.md`、`02-task-authoring.md`）。测试清单链接根目录，不复制第二份。
5. **Git 与本地配置安全**（C5）：本地 git 提交由助手代劳；有意义的工程资产（如几何建模脚本、参考图纸）入库；`settings.local.json`、`agent_tokens.json` 等含密钥文件**永不入库**；二进制/字节敏感文件（`.dxf`、`.pkl`）按原始字节存储避免换行规范化破坏 sha256。
6. **验收边界**：助手负责跑通所有离线自动化测试，并**用真实 MCP 客户端实测连上独立 agent 端口**完成 MCP 工具发现与调用验证；最终真实工程软件的实机验收（如 ZWCAD、完整业务算例真跑）**由用户本人手动测试**。文档与交付说明中必须如实区分“已自动验证”与“待用户实机验收”，不许夸大验证结论。

---

## 11. 演进记录与后续补充区（供后续 agent 维护）

### 11.1 已确认的演进时间线
- **V1 / V2 早期**：`host` 混杂 chat 与 task、框架层带配置读写与 CAD 专属概念、前端单文件 `app.js` 超 7000 行、表单有 `form/guide/multi_guide` 三套、导入靠 `pending_import` 赌时序、外部接入挂在主 GUI 端口且依赖 `task_mcp.md` skill、任务刷新丢详细历史。
- **V3（当前版本）**：确立本文的三层修改权矩阵、五种范式与 `flow/` 专属模板、统一 `form` + FormDraft、`Ports` 依赖注入、`RunHandle` + `StepIO` 门面、`NotDelivered`/`not_delivered` 终态、任务侧 Tracker + Manager harness + 原子 RelayQueue、双根目录会话隔离与用户名密码认证、`events.jsonl` 历史重放、Handoff 超长工作流分段接续、独立 agent 端口（MCP + `/guide` + `/hello`）、前端原生 ESM。

### 11.2 第二期路线预告（已获用户认可方向）
- **本地 runner（Executor Port 远端实现）**：解决“云端 agent 驱动用户本地程序”。基本形态：用户本地跑一个轻量常驻 runner 守护进程，**主动出站**通过 WebSocket（或长轮询）连到云端 UMI Work 服务器，登记自己机器上的 Executor 能力与解释器槽位；应用层 Executor Port 的实现把框架发来的子进程/工具执行请求路由到对应用户的本地 runner，流式回传 stdout/stderr 与退出码。安全上需做 token 鉴权、用户与 runner 绑定、命令白名单/工作目录沙箱、断线重连与取消指令透传。**V3 不实现 runner 本体，只留接口缝。**

### 11.3 后续 agent 补充记录（新增条目请写在这里，注明日期与依据）
> 格式示例：
> `- [YYYY-MM-DD] [agent 补充 / 待用户确认] 具体发现或建议……`
- [2026-12-27] [agent 补充] 依据多模型交叉评议修复六处与 §5/§7「不静默降级」相悖的行为，每条配守门测试（见 `docs/04-testing.md`）：① `confirm` 回编号「3」命中 abort（此前只特判「1」，想中止会被当成修改意见）；② `TaskRun.mask` 不再把 `http(s)://` 当盘符路径撕碎；③ `with.human` 意见轮模型纯正文作答即为应答，不再被催工具烧成 3 次调用；④ `deliver` 返回 `{"error"}` 不再被并账：门内把错误原话拼进该轮指令并抑制当轮 `stop` 收束，补齐后门重试；⑤ 带契约的 agent 步并账只取契约字段，`sees` 的截断副本不回流改写总线；⑥ `stop`/`ready` 判据抛异常按未满足处理但必播 `problem` 行。
- [2026-12-27] [待用户确认] 上条 ④ 的无门干净收束路径：`deliver` 报错时步骤直接 `failed`，而不是带着已有事实过关。理由：交付门明确报“前提未齐”属契约失败，与“声明产物缺失即 `StepFailed`”同级；若设计者倾向软收敛，改成一条 `problem` 播报放行即可（`gated_loop.py` 一处分支）。
