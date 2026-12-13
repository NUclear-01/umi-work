# 示例任务 demo_budget_split（表单、multi_guide、三种 checkpoint 与容错三件套）

<cite>
**本文引用的文件**   
- [form.py](file://tasks/demo_budget_split/form.py)
- [env.py](file://tasks/demo_budget_split/env.py)
- [flow.yaml](file://tasks/demo_budget_split/flow/flow.yaml)
- [1_input/step.py](file://tasks/demo_budget_split/flow/1_input/step.py)
- [2_rates/step.py](file://tasks/demo_budget_split/flow/2_rates/step.py)
- [3_allocate/script/allocate.py](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py)
- [_shared/rule.py](file://tasks/demo_budget_split/flow/_shared/rule.py)
- [4_adjust/contract.py](file://tasks/demo_budget_split/flow/4_adjust/contract.py)
- [4_adjust/instruction.py](file://tasks/demo_budget_split/flow/4_adjust/instruction.py)
- [4_adjust/prompt.py](file://tasks/demo_budget_split/flow/4_adjust/prompt.py)
- [4_adjust/tool/tools.py](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py)
- [4_adjust/tool/stop.py](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py)
- [5_publish/step.py](file://tasks/demo_budget_split/flow/5_publish/step.py)
- [6_archive/step.py](file://tasks/demo_budget_split/flow/6_archive/step.py)
- [test_example_budget_split.py](file://tests/test_example_budget_split.py)
- [flow_yaml_features/flow.yaml](file://tests/fixtures/flow_yaml_features/flow.yaml)
- [15-task-abi.md](file://docs/15-task-abi.md)
</cite>

## 目录

1. [示例定位与运行概览](#示例定位与运行概览)
2. [项目结构](#项目结构)
3. [宿主契约：form.py](#宿主契约-formpy)
4. [多页引导：multi_guide 的挂起与填写流程](#多页引导multiguuide-的挂起与填写流程)
5. [三种 checkpoint 问法](#三种-checkpoint-问法)
6. [容错三件套与 schema 校验](#容错三件套与-schema-校验)
7. [运行期环境 env.py](#运行期环境-envpy)
8. [控制台面板与流式输出](#控制台面板与流式输出)
9. [产物流水线](#产物流水线)
10. [完整运行流程](#完整运行流程)
11. [依赖关系分析](#依赖关系分析)
12. [常见问题排查](#常见问题排查)
13. [结论](#结论)

## 示例定位与运行概览

`demo_budget_split` 是一个纯代码示例任务，目的是集中演示一批\"框架认识、但还没有真实使用者\"的能力：表单宿主契约、`multi_guide` 多页引导、`choice / ask_number / ask_form` 三种人在环问法、`optional / default / require` 三类容错语义、`io.console / io.program` 两条命令行入口、`io.collect_products` 产物发布，以及 `build_env(base)` 注入运行期字段。

它的业务目标是把一笔总额按权重分成若干份，并在人参与后再次核对加总和每份下限；达标直接出交付，未达标同时写出草稿供人再调。

| 阶段 | 步骤 | 关键能力 |
|---|---|---|
| ① | 收输入 | 多页表单、表单值落盘可下载导入 |
| ② | 读换算表（可选） | `default: {rates: {}}` 兜底空表 |
| ③ | 算分配 | `console: true` + 外部脚本 + `retry: 1` |
| ④ | 听人的意见 | agent 步 + 三种问法 + `stop_when` |
| ⑤ | 出交付 | `collect_products` + 必出/`optional` 产物 |
| ⑥ | 归档（可能失败） | `optional: true` 且不写入运行态 |

**本节来源**
- [flow.yaml:1-86](file://tasks/demo_budget_split/flow/flow.yaml#L1-L86)

## 项目结构

示例任务的顶层只有三个对外可见点：

| 路径 | 角色 |
|---|---|
| `tasks/demo_budget_split/form.py` | 表单宿主要约 |
| `tasks/demo_budget_split/env.py` | 运行时环境构造 |
| `tasks/demo_budget_split/flow/flow.yaml` | 六步声明、`needs/sees/delivers`、容错、`deliverables`、`model:` |
| `flow/*/step.py` | code 步实现 |
| `flow/4_adjust/{contract,instruction,prompt,tool/*}` | agent 步的输出契约、指令、静态提示词与工具 |

```mermaid
graph TB
    Form["tasks/demo_budget_split/form.py<br/>collect_values / parse_input_data<br/>serialize_input_data / sync_session_files"]
    Env["tasks/demo_budget_split/env.py<br/>build_env"]
    FlowYaml["tasks/demo_budget_split/flow/flow.yaml<br/>六步声明"]
    Input["flow/1_input/step.py"]
    Rates["flow/2_rates/step.py"]
    AllocateScript["flow/3_allocate/script/allocate.py"]
    SharedRule["flow/_shared/rule.py"]
    AdjustContract["flow/4_adjust/contract.py"]
    AdjustPrompt["flow/4_adjust/prompt.py"]
    AdjustTools["flow/4_adjust/tool/tools.py"]
    AdjustStop["flow/4_adjust/tool/stop.py"]
    Publish["flow/5_publish/step.py"]
    Archive["flow/6_archive/step.py"]

    Form --> Input
    Form --> Runtime["会话工作目录"]
    Env --> FlowYaml
    FlowYaml --> Input
    FlowYaml --> Rates
    FlowYaml --> AllocateScript
    FlowYaml --> AdjustTools
    FlowYaml --> Publish
    FlowYaml --> Archive
    Input --> Runtime
    Input --> OutputDir["outputs 目录"]
    Rates --> OutputDir
    AllocateScript --> OutputDir
    SharedRule --> AllocateScript
    SharedRule --> Publish
    AdjustContract --> AdjustTools
    AdjustPrompt --> AdjustTools
    AdjustTools --> AdjustStop
    Publish --> OutputDir
    Archive --> ExternalDest["BUDGET_ARCHIVE_DIR"]
```

**图表来源**
- [form.py:1-184](file://tasks/demo_budget_split/form.py#L1-L184)
- [env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)
- [flow.yaml:1-86](file://tasks/demo_budget_split/flow/flow.yaml#L1-L86)
- [1_input/step.py:1-41](file://tasks/demo_budget_split/flow/1_input/step.py#L1-L41)
- [2_rates/step.py:1-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L1-L43)
- [3_allocate/script/allocate.py:1-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L1-L77)
- [5_publish/step.py:1-108](file://tasks/demo_budget_split/flow/5_publish/step.py#L1-L108)
- [6_archive/step.py:1-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L1-L42)

**本节来源**
- [flow.yaml:1-86](file://tasks/demo_budget_split/flow/flow.yaml#L1-L86)

## 宿主契约：form.py

### 为什么必须这么写

宿主不 import 表单模块时仍能探测任务，所以需要一组**按名字查找**的最小函数。`docs/15-task-abi.md` 第 1 节把这些名字钉死为接口面：`load_base()`、`parse_input_data(text, name)`、`import_report(parsed, base)`、`collect_values(io, ...)`、`serialize_input_data(values)`，加上额外要求的 `sync_session_files(io, wd, values)`。

测试也显式检查这六个名字是否存在：缺少任何一项都会让前端无法点选表单。因此不要把签名改成只接受关键字参数、不要改名、也不要只在被调用时才定义。

**本节来源**
- [form.py:1-30](file://tasks/demo_budget_split/form.py#L1-L30)
- [test_example_budget_split.py:48-74](file://tests/test_example_budget_split.py#L48-L74)
- [15-task-abi.md:12-44](file://docs/15-task-abi.md#L12-L44)

### 入口签名与职责分工

| 名称 | 典型签名 | 何时由谁调用 | 输入契约 | 输出契约 |
|---|---|---|---|---|
| `load_base(path=None)` | 无参也能工作 | 宿主探测基底、第 1 步读取上一轮 | 文件路径或 `None` | 包含默认值的字典 |
| `parse_input_data(text, name)` | 对任意文本安全解析 | 宿主导入用户文件、`load_base(path=...)` | 文本 + 文件名 | `(值字典, 说明列表)` |
| `import_report(parsed, base)` | 只做合并与范围校验 | 宿主合并导入件与基底 | 已解析字典、基底字典 | `(合并后的字典, notes)` |
| `collect_values(io, *, base, tool_dir, workdir)` | 真正弹表单 | 第 1 步 `run` | `StepIO`、基底、可选路径 | `(values, serialize_input_data(values))` |
| `serialize_input_data(v)` | 值 → 文本 | 每次表单返回后落盘 | 当前值 | 可读可导入的文本 |
| `sync_session_files(io, wd, values, need_igs)` | 同步上传件 | 第 1 步 `run` | `StepIO`、工作目录、值 | 缺项列表 |

`collect_values` 是唯一真正的交互入口，它承担了三项不能破的语义。

**本节来源**
- [form.py:31-39](file://tasks/demo_budget_split/form.py#L31-L39)
- [form.py:78-138](file://tasks/demo_budget_split/form.py#L78-L138)
- [1_input/step.py:22-41](file://tasks/demo_budget_split/flow/1_input/step.py#L22-L41)

### empty value = continue 的 patch 机制

表单提交后，`collect_values` 用字符串形式的空值做过滤：

```python
patch = {k: v for k, v in resp.items() if str(v).strip()}
```

这是"留空就是没意见"的实现点。它意味着：

1. 用户没填的字段不会出现在 `patch` 里；
2. `merged.update(patch)` 只覆盖用户真的给了值的键；
3. 下一轮的 `disk_base` 来自 `load_base(wd / CONFIG_NAME)`，也就是上一轮生成的文本文件；
4. 如果全部留空，日志会走"沿用现有值"分支而不是报缺失。

需要特别注意 `total`、`min_share` 都是先走 `int(float(...))` 转换，所以前端传来的空串会落到 `int(float(0 or 0))` 即 `0`，再由 `import_report` 的总额判据决定是否恢复为默认值。而 `round_mode` 属于"只切显隐"的开关，已经主动从 `patch` 中剔除。

**本节来源**
- [form.py:105-138](file://tasks/demo_budget_split/form.py#L105-L138)

### pending_import 与 pending_import_name

第三步“导入 input_data.py”在界面层由宿主暂存到 `io.pending_import` 与 `io.pending_import_name`，表单代码只负责消费，不再保留它们：

```python
imported = getattr(io, "pending_import", None)
if imported:
    name = getattr(io, "pending_import_name", "") or CONFIG_NAME
    try:
        io.pending_import, io.pending_import_name = None, ""
    except Exception:
        pass
    disk_base.update(imported)
```

这段有三重含义：

| 关注点 | 含义 |
|---|---|
| 导入优先 | 刚提交的导入值直接 `update(disk_base)`，早于表单的 `patch`，因此表单能覆盖导入值 |
| 门面不可写就只读一次 | `pending_import` 未必可写，异常只吞掉而不中断流程 |
| 下次不会重复生效 | 读过后尝试清空，避免同一上传件污染后续刷新 |

**本节来源**
- [form.py:105-117](file://tasks/demo_budget_split/form.py#L105-L117)
- [15-task-abi.md:45-64](file://docs/15-task-abi.md#L45-L64)

### 字段口径与 _PAGES

`_PAGES` 是表单渲染的权威描述，两个页面共四个字段：

| 页面标题 | 字段 | 类型 | 默认值来源 | 语义 |
|---|---|---|---|---|
| ① 定盘子 | `total` | `number` | `DEFAULTS["total"]` | 可分总额 |
| ① 定盘子 | `min_share` | `number` | `DEFAULTS["min_share"]` | 低于这个数不参与硬凑 |
| ② 谁分多少 | `weights` | `text` | `"甲=3,乙=2,丙=1"` | 人名加权 |
| ② 谁分多少 | `round_mode` | `select` | `DEFAULTS["round_mode"]` | 只影响显示和落盘，不进入最终计算 |

字段结构中的 `key`、`label`、`type`、`default`、`hint`、`options` 会被前端的 `guide` / `multi_guide` 直接使用；任务不需要自己建前端控件，只需保证 `key` 与产出字典键保持一致。

**本节来源**
- [form.py:41-77](file://tasks/demo_budget_split/form.py#L41-L77)

### import_report 与 _parse_weights

`import_report` 完成两件事：

1. 合并 `parsed` 与 `base`，其中 `weights` 若为字符串则统一转成 `dict`；
2. 对 `total <= 0` 这种情况只加说明并把值重置成 `DEFAULTS["total"]`，不抛异常。

因此表单既可以用 `import_report` 做导入前置校验，也可以用 `collect_values` 自己的归一化逻辑；两者不必强求结果完全一致，因为测试只对 `serialize` → `parse` 做往返断言，没有断言 `collect_values` 内部细节。

`_parse_weights` 支持 Python 字典与 `甲=3,乙=2` 两种形态，中文逗号也会被归一化；格式错误的片段只是静默跳过，留给上层播报或下游校验。

**本节来源**
- [form.py:93-104](file://tasks/demo_budget_split/form.py#L93-L104)
- [form.py:160-177](file://tasks/demo_budget_split/form.py#L160-L177)
- [1_input/step.py:33-41](file://tasks/demo_budget_split/flow/1_input/step.py#L33-L41)

## 多页引导 multi_guide 的挂起与填写流程

### collect_values 如何交给前端

`collect_values` 没有直接拼 UI HTML，而是通过 `io.checkpoint(mode="multi_guide", multi_guide={...})` 交给上层：

- `checkpoint` 的第一个参数是整条引导的总文案；
- `mode="multi_guide"` 表示这是一组分页表单；
- `multi_guide.pages` 每个元素对应一个页面，再嵌套一份 `guide.title`、`guide.intro`、`guide.fields`；
- 字段使用 `_PAGE` 里的原始描述，因此"前端表现"和"表单口径"只有一份来源。

这一步本质上是**在步骤里挂起控制流**：`run` 回到宿主之前，状态保存在 `ev` 中；宿主收到 `value` 后继续执行，把它赋回给表单所在的 `values`。由于 `collect_values` 直接返回 `(values, text)`，第 1 步的 `run` 可以直接用它，不需要在 step 里重新拼表单。

### 与 checkpoint 的关系

`checkpoint` 本身是通用能力，在本仓库里承担两种用途：

| 用法 | 位置 | 返回值形状 |
|---|---|---|
| `mode="multi_guide"` | `form.py` | `{...}` 且 `value` 是字段字典，失败或取消时可能是非字典 |
| `mode="choice"` | 工具层 `ask_human` | `{value: "..."} 或裸值` |
| `mode="ask_number"` / `ask_form` | 底层门面 | 各自结构的值 |

`collect_values` 用 `isinstance(ev, dict)` 和 `ev.get("value")` 做兼容处理，因此即使前端走的是旧实现或测试替身，只要返回的是带 `value` 的字典就能取到字段。这也是为什么表单代码不能假设 `resp` 一定是字典：注释和分支都显式兜回了 `{}`。

**本节来源**
- [form.py:118-138](file://tasks/demo_budget_split/form.py#L118-L138)

### 多页引导时序

```mermaid
sequenceDiagram
    participant Step as "第 1 步 run"
    participant Form as "collect_values"
    participant Front as "前端 multi_guide"
    participant Io as "StepIO 门面"

    Step->>Form: collect_values(io, base=上一轮配置)
    Form->>Io: 读取 pending_import、pending_import_name
    Form->>Front: checkpoint mode=multi_guide，附 pages 与 guide
    Front-->>Form: ev，含 value 字典或未提交
    Form->>Form: 过滤空串、剔除 round_mode
    Form->>Form: 合并 disk_base 与 patch
    Form->>Form: 归一化 weights、total、min_share
    Form->>Step: (values, 可导入文本)
    Note over Form,Front: 每一步在此挂起直到前端提交
```

**图表来源**
- [form.py:105-138](file://tasks/demo_budget_split/form.py#L105-L138)
- [1_input/step.py:22-41](file://tasks/demo_budget_split/flow/1_input/step.py#L22-L41)

**本节来源**
- [form.py:105-138](file://tasks/demo_budget_split/form.py#L105-L138)
- [1_input/step.py:22-41](file://tasks/demo_budget_split/flow/1_input/step.py#L22-L41)

## 三种 checkpoint 问法

### 差异总览

| 问法 | 典型门面 | 适合场景 | 数据结构 | 前端表现 |
|---|---|---|---|---|
| `mode="choice"` | `io.checkpoint` | 已知有限走向，例如"接受 / 要改 / 停下" | `{value: "选项字面值"}` 或裸值 | 单选列表 |
| `mode="ask_number"` | `io.ask_number` | 只缺一个数值 | 数字或 `None` | 数字输入框 |
| `mode="ask_form"` | `io.ask_form` | 一组相关字段，一次问齐 | `{value: {字段…}}` 或字段字典 | 多字段表单 |

关键区别不在"能不能填空"，而在**模型下一步该做什么**。

### choice：有明确走向时用

`ask_human` 用 `mode="choice"`，选项字面值是 `"1"`、`"2"`、`"3"`，标签才是人类语言。这样做有两个好处：

1. 选项内容可以翻译或本地化，而 `value` 作为程序分支的稳定锚点；
2. 模型输出稳定，方便 `submit` / `abort` 做分支判断。

如果改用 `ask_form` 来表达这三个选择，就会引入不必要的文本键，并让"接受这一版"这种语义变成自由文本，容易漂移。

**本节来源**
- [4_adjust/tool/tools.py:73-93](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L73-L93)

### ask_number：只缺一个数

`ask_amount` 用 `io.ask_number(..., is_int=True)`，默认值为 `0`，并传入 `which` 说明是哪一条记录。它的意图很明确：这里不需要契约校验，只需要"一个整数"，因此用最小的门面。

注意工具层的 `_pick` 对响应做了统一：`{value}` 或裸值都认。这意味着 `io.ask_number` 在不同实现下返回的形状可以不同，但工具函数不关心这个细节。

**本节来源**
- [4_adjust/tool/tools.py:95-101](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L95-L101)

### ask_form：一次收多个关联值

`ask_change` 传的是 `RECORD.form_fields()`，来自 `4_adjust/contract.py` 中的 `Integer("which", ..., minimum=0, maximum=99)` 与 `Integer("amount", ..., maximum=10_000_000)`。

这里体现了一个重要的设计取舍：**契约只规定形状和取值范围，不管这份改动是否合理**。`which=0`、`which=99`、`amount=0` 在契约层面都可能合法，而"单位不存在""改了之后超总额""跌破下限"在第 5 步才判。契约和判据分离的好处是：agent 层不需要知道业务口径，也不需要维护两套数据。

**本节来源**
- [4_adjust/contract.py:1-20](file://tasks/demo_budget_split/flow/4_adjust/contract.py#L1-L20)
- [4_adjust/tool/tools.py:103-108](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L103-L108)
- [4_adjust/instruction.py:1-21](file://tasks/demo_budget_split/flow/4_adjust/instruction.py#L21-L21)

### 三种问法的实际到达顺序

验收测试不是端到端跑的——因为 `fake_llm` 不走真实工具，测试需要直接调用 `make_tools` 暴露出来的工具函数，才能分别命中三种门面：

1. `ask_human` 触发 `mode="choice"`；
2. `ask_amount` 触发 `is_int=True` 的数字询问；
3. `ask_change` 触发 `Record.form_fields()` 的结构表单。

随后用 `ctx.asked` 断言确实出现 `"choice"`、`"form"`、`"text"`。这说明"三种问法"既是契约问题，也是必须被测到的行为。

**本节来源**
- [test_example_budget_split.py:122-171](file://tests/test_example_budget_split.py#L122-L171)

## 容错三件套与 schema 校验

### 三条语句放在 flow.yaml 上

| 声明 | 所在步骤 | 失败语义 | 写入运行态 |
|---|---|---|---|
| `default: {rates: {}}` | 第 2 步 | 播一条 ⚠️，继续往下跑 | 写进本步的 `delivers` |
| `optional: true` | 第 6 步 | 播一条 ⚠️，继续往下跑 | 不写任何值 |
| `requires` / `sees ⊇ needs` | 加载期 | 不满足时在装载阶段报错 | 不适用 |

这两者最容易被混为一谈，所以示例用两条清晰的对照来区分：

- `default` 回答的是"**没有可选输入时还要不要用假数据续命**"；
- `optional` 回答的是"**这一步失败时下游还能不能跑**"。

第 6 步的文档明确给出理由：归档成功与否不应该改变交付内容。归档系统不通时，应该让人看见"这次没归档上"，而不是伪造一份"归档完成"的值。

**本节来源**
- [flow.yaml:25-33](file://tasks/demo_budget_split/flow/flow.yaml#L25-L33)
- [flow.yaml:76-85](file://tasks/demo_budget_split/flow/flow.yaml#L76-L85)
- [6_archive/step.py:1-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L1-L42)

### optional 的具体实现

第 6 步的 `run` 在找不到归档目标时抛出 `RuntimeError`，而不是优雅返回。真正决定"不影响交付"的是 yaml 上的 `optional: true`：框架捕获失败、记录告警，并且不把 `"archived"` 放进本次运行态。

测试对这一点有明确断言：`"archived" not in data`，否则就说明框架把 optional 当成了普通步骤，或者步骤自己错误地写了运行态。

**本节来源**
- [6_archive/step.py:27-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L27-L42)
- [test_example_budget_split.py:93-121](file://tests/test_example_budget_split.py#L93-L121)

### default 的具体实现

第 2 步在找不到 `sessions/uploads/rates.csv` 时抛 `FileNotFoundError`，错误消息里还写了人该怎么放文件。这样做的效果是：

1. 用户能在控制台看到具体原因；
2. 框架拿到这个异常后应用 `default`；
3. 下游拿到的是 `{"rates": {}}`，可以继续按权重分钱；
4. 整条流程不会因为"可选换算表没找到"而整体失败。

对比第 3 步的 `main`，它会**故意返回 0**：脚本已经把结果 JSON 写出来了，方案只是不合格。失败（exit code 非 0）会触发 `default` / `retry` 语义，而不合格应该交给第 5 步的判据和第 4 步的人来判断。这个细节很重要，因为它展示了"返回码"和"业务结论"是两条独立通道。

**本节来源**
- [2_rates/step.py:1-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L1-L43)
- [3_allocate/script/allocate.py:52-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L52-L77)

### require / needs / sees 的配合

"require 强制依赖"在这里不是靠某个叫 `require` 的新键实现的，而是由 `needs` 和 `sees` 的加载期约束承担：

| 规则 | 违反时的表现 |
|---|---|
| `needs` 列出上游输出的键名 | 上游未 deliver 则本步拿不到数据 |
| `sees ⊇ needs` | 加载期即报错 |
| `sees: all` | 仅加载期支持，会把所有可用键注入 |
| 未列出的键 | 不会出现在步骤的 `data` |

`flow.yaml` 的头部特别标注了示例故意不用 `sees: all`，因为全量注入会淹没重点信息。第 4 步用 `sees: [alloc, total, min_share]`，第 5 步用 `sees: [alloc, change, total, rates]`，第 6 步用 `sees: [final, delivered]`。

`sees` 和 `needs` 的差别在于：`needs` 是**流水线依赖**，上游没产出就不能开始；`sees` 是**提示词投影**，告诉框架"这一轮该让模型看哪些键"。二者共同构成 schema 层的校验面。

**本节来源**
- [flow.yaml:18-74](file://tasks/demo_budget_split/flow/flow.yaml#L18-L74)
- [15-task-abi.md:65-83](file://docs/15-task-abi.md#L65-L83)

### 容错决策流程图

```mermaid
flowchart TD
    Start(["步骤开始"]) --> CheckDep{"上游 delivers 齐全？"}
    CheckDep -->|否| FailLoad["加载期依赖校验失败"]
    CheckDep -->|是| RunStep["执行 step.py::run"]
    RunStep --> Throw{"是否抛异常？"}
    Throw -->|否| Deliver["写入 delivers 并继续"]
    Throw -->|是| HasOptional{"yaml 声明 optional?"}
    HasOptional -->|是| WarnOnly["播 ⚠️ 但不写运行态"]
    HasOptional -->|否| HasDefault{"yaml 声明 default?"}
    HasDefault -->|是| UseFallback["应用默认值并继续"]
    HasDefault -->|否| StopFlow["整条流程失败"]
    WarnOnly --> NextStep["继续后续步骤"]
    Deliver --> NextStep
    UseFallback --> NextStep
```

**图表来源**
- [flow.yaml:25-85](file://tasks/demo_budget_split/flow/flow.yaml#L25-L85)
- [2_rates/step.py:27-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L27-L43)
- [6_archive/step.py:27-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L27-L42)

**本节来源**
- [flow.yaml:18-85](file://tasks/demo_budget_split/flow/flow.yaml#L18-L85)
- [test_example_budget_split.py:76-92](file://tests/test_example_budget_split.py#L76-L92)

## 运行期环境 env.py

### build_env 的职责边界

`build_env(base)` 接收框架构建好的底座对象，并原样交给每个生命周期钩子。框架不负责理解其中的字段，也不提供 `worker`、`last_verdict`、`submitted` 等字段的默认值。

`EnvBase` 是只读的，因此不能在步骤里通过 `env.xxx = ...` 跨步共享可变状态。`env.py` 给出的解决方案是：**任务自定义 dataclass，把活的对象包进去**。

| 字段 | 类型 | 默认值 | 作用 |
|---|---|---|---|
| `base` | 任意底座对象 | 由框架传入 | 访问 `task_id`、`session_dir`、`workdir` 等只读事实 |
| `submitted` | `bool` | `False` | 人通过工具 `submit` 后置位 |
| `note` | `str` | `""` | 人最后那句结论 |

**本节来源**
- [env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)

### 为什么要绕一圈：frozen 底座 vs 运行时标记

`submit` 工具同时做两件完全不同的事：

1. 把 `which`、`amount`、`note` 写进 `state`；
2. 把 `env.submitted = True` 和 `env.note = note`。

框架在每轮模型调用前后调用 `stop_when(env)`，它只看 `submitted` 是否为真。这样模型在下一轮开始前就知道"人已经交卷了"，不再继续追问。

如果把这个标记挂到 `io` 上，会在多轮或多 agent 场景里串状态；如果只放在 `state` 里，`stop_when` 又拿不到（它只看到 `io` 和 `env`）。这正是把可变状态放进 `build_env` 的充分条件。

**本节来源**
- [4_adjust/tool/tools.py:110-124](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L110-L124)
- [4_adjust/tool/stop.py:1-14](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py#L1-L14)

### submit 与 stop_when 的协作

```mermaid
sequenceDiagram
    participant Agent as "模型"
    participant Tool as "tools.py::submit"
    participant Env as "env.Env"
    participant Stop as "stop_when submitted"
    participant Frame as "框架 agent 循环"

    Agent->>Tool: submit(which, amount, note)
    Tool->>Env: submitted = True
    Tool->>Tool: state["which"], state["amount"] = ...
    Tool-->>Agent: ok=True
    Frame->>Stop: submitted(io, env)
    Stop->>Env: 读取 submitted
    Stop-->>Frame: True
    Frame->>Frame: 结束本轮 agent 循环
```

**图表来源**
- [4_adjust/tool/tools.py:110-124](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L110-L124)
- [4_adjust/tool/stop.py:1-14](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py#L1-L14)
- [env.py:13-30](file://tasks/demo_budget_split/env.py#L13-L30)

**本节来源**
- [env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)
- [4_adjust/tool/stop.py:1-14](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py#L1-L14)

## 控制台面板与流式输出

### console: true 与 io.program 的组合

第 3 步的 YAML 同时声明：

- `console: true`；
- `retry: 1`；
- `note` 提示这一步会跑外部程序；
- `folder: 3_allocate`。

步骤侧并不直接调 `io.program`，而是由 `3_allocate/step.py` 负责装配并运行脚本。脚本通过逐行 `print` 输出进度，这些行由框架投递到命令行列，成为界面中"这一步正在干什么"的主要信息来源。

测试在直接运行外部脚本时还手动补了 `PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8`，因为解释器按槽位命名时，框架的 `kernel/console.py` 会在正常执行路径里补齐这两个变量。

**本节来源**
- [flow.yaml:35-44](file://tasks/demo_budget_split/flow/flow.yaml#L35-L44)
- [3_allocate/script/allocate.py:1-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L1-L77)
- [test_example_budget_split.py:173-189](file://tests/test_example_budget_split.py#L173-L189)

### io.console(label, cmdline=...) 与 io.program(argv, ...) 的差异

两种方式都落在框架的 `kernel/console.py` 事件协议之下，但面向的用户不同：

| 维度 | `io.console(label, cmdline=...)` | `io.program(argv, **kw)` |
|---|---|---|
| 典型调用方 | 步骤自身想展示一段可直接复制的命令 | 要执行并等待外部程序 |
| 返回值 | 立即返回 `Console` 对象 | 返回程序执行结果 |
| 输出方式 | 任务写 `Console.write(line)` 流式喂行 | 框架接管标准输出与退出码 |
| 生命周期 | 任务必须调用 `Console.close()` | 框架在进程结束后关闭 |
| 事件 | `task_console_begin` / `task_console` / `task_console_end` | 同一协议，由框架组装 |
| 编码 | 框架负责补 UTF-8 环境变量 | 框架负责补 UTF-8 环境变量 |

两者的共同点是：都不允许任务手工拼装 `task_console*` 事件字符串，也不许往界面上丢 emoji marker。正确的做法是把文案写到 `write` 的每一行，由 `framework/kernel/console.py` 分发。

**本节来源**
- [15-task-abi.md:45-64](file://docs/15-task-abi.md#L45-L64)

### Console 写行时序

```mermaid
sequenceDiagram
    participant Step as "步骤"
    participant Console as "Console 流"
    participant Frame as "console.py"
    participant Front as "命令行面板"

    Step->>Frame: io.console(label, cmdline=...)
    Frame-->>Step: Console
    Step->>Console: write("第一步")
    Frame->>Front: task_console_begin
    Frame->>Front: task_console with row
    Step->>Console: write("第二步")
    Frame->>Front: task_console with row
    Step->>Console: close()
    Frame->>Front: task_console_end
```

**图表来源**
- [15-task-abi.md:45-64](file://docs/15-task-abi.md#L45-L64)

**本节来源**
- [15-task-abi.md:45-64](file://docs/15-task-abi.md#L45-L64)

## 产物流水线

### 步骤与 delivers 的映射

| 步骤 | `needs` | `delivers` | `deliverables` | `optional / default` |
|---|---|---|---|---|
| 收输入 | — | `total`、`weights`、`min_share` | `budget_config.py` | — |
| 读换算表（可选） | `total` | `rates` | — | `default: {rates: {}}` |
| 算分配 | `total`、`weights`、`min_share` | `alloc` | — | `retry: 1` |
| 听人的意见 | `alloc`、`total` | `change` | — | `episodes: 1` |
| 出交付 | `alloc`、`change`、`total`、`rates` | `delivered`、`final` | `alloc.csv`、`report.md`、`draft.csv` | `draft.csv` 为 `optional: true` |
| 归档（可能失败） | `final`、`delivered` | `archived` | — | `optional: true` |

注意第 5 步的 `delivers` 不是业务结果本身，而是 `{"delivered": [...], "final": {...}}` 这个容器。这是刻意的设计：`delivered` 是"框架按 `deliverables` 搬过来的文件名单"，`final` 是"人可以阅读和继续处理的最终分配结论"。第 6 步 `needs: [final, delivered]` 正好接住这两个键。

**本节来源**
- [flow.yaml:18-85](file://tasks/demo_budget_split/flow/flow.yaml#L18-L85)
- [5_publish/step.py:26-68](file://tasks/demo_budget_split/flow/5_publish/step.py#L26-L68)

### 输入侧：表单 → 文件 → session outputs

第 1 步的流程是：

1. 以 `session/data` 下的 `budget_config.py` 作为 `base`；
2. 调 `form.collect_values` 收集表单并提交；
3. 调 `form.sync_session_files` 同步上传件；
4. 写 `outputs/budget_config.py`；
5. 调 `io.deliver(form.CONFIG_NAME)`；
6. 返回 `total`、`weights`、`min_share`。

由于表单文件是 UTF-8 文本，用户可以下载它、改数字、重新"导入 input_data.py"。`load_base(path=...)` 与 `parse_input_data` 形成完整的读写闭环，测试也断言自己生成的文件能被自己读回来。

**本节来源**
- [1_input/step.py:15-41](file://tasks/demo_budget_split/flow/1_input/step.py#L15-L41)
- [form.py:55-92](file://tasks/demo_budget_split/form.py#L55-L92)

### 计算侧：脚本与唯一真值

第 3 步的 `allocate.py` 是独立可执行的：只吃命令行参数，只写一个 JSON，不 import 项目内模块。它之所以要在 `3_allocate/script/allocate.py` 里**抄一份**和 `_shared/rule.py` 相同的口径，是因为它在另一个解释器上下文中运行，可能不在 `sys.path` 中。

为了补偿这种重复带来的漂移风险，测试用同一个参数集同时调用脚本和 `_shared/rule.py.allocate`，并断言结果相等。

这条约束比"能用就行"更有价值：它证明 `_shared/rule.py` 确实是唯一真值，脚本只是它的等价复现。

**本节来源**
- [3_allocate/script/allocate.py:1-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L1-L77)
- [_shared/rule.py:1-53](file://tasks/demo_budget_split/flow/_shared/rule.py#L1-L53)
- [test_example_budget_split.py:173-189](file://tests/test_example_budget_split.py#L173-L189)

### 人机协同调整：契约、工具和指令

第 4 步没有 `step.py`，只有：

- `contract.py`：输出形列为 `which` 与 `amount`；
- `instruction.py`：每轮重建人话摘要；
- `prompt.py`：静态任务书，规定工具的正确使用顺序；
- `tool/tools.py`：六种工具的工厂；
- `tool/stop.py`：停止判据。

`instruction.py.build(data)` 会从 `data.alloc.rows` 生成带序号的行表，并附上程序判定的 `reasons`。如果 `clean` 为假，就直接告诉模型"程序认为不合格"。这个提示链是"人在环"的关键：模型拿到的是**已有事实**，不是让它自己猜数字。

`prompt.py` 强制要求：

1. 必须先 `show_plan` / `ask_human`；
2. 不能自己四舍五入；
3. 没说清数额就继续问；
4. 不改就 `submit(which=0)`；
5. 停就 `abort(reason=原话)`；
6. 最多一处改动。

**本节来源**
- [4_adjust/instruction.py:1-21](file://tasks/demo_budget_split/flow/4_adjust/instruction.py#L1-L21)
- [4_adjust/prompt.py:1-25](file://tasks/demo_budget_split/flow/4_adjust/prompt.py#L1-L25)
- [4_adjust/tool/tools.py:1-130](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L1-L130)
- [flow.yaml:45-63](file://tasks/demo_budget_split/flow/flow.yaml#L45-L63)

### 发布侧：collect_products 与 optional draft

第 5 步是产出物声明的唯一真实来源。`5_publish/step.py` 不写文件名常量，只做四件事：

1. 按人的选择修改一行；
2. 如有换算表则乘以汇率；
3. 按 `_rebalance` 把剩余金额按权重分完；
4. 用 `_rule.check_total` 判断加总，并按 `min_share` 补充失败原因。

随后：

| 文件 | 是否一定写 | 目的 |
|---|---:|---|
| `alloc.csv` | 是 | 可导入 Excel 的终表 |
| `report.md` | 是 | 交付说明、NG 明细、人的一句话结论 |
| `draft.csv` | 未达标时才写 | 给人再调的草稿 |

最后只写一句 `io.collect_products(wd)`，让框架按 `flow.yaml` 里 `deliverables` 的逐项检查：

- 存在 → 拷贝进 `outputs/` 并登记 `label`；
- 不存在 → 播 ⚠️；
- `optional: true` 的文件不存在 → 不构成失败，但也不会凭空变出来。

因此"未达标草稿"这一行虽然加了 `optional: true`，仍然必须由 `5_publish/step.py` 主动写磁盘才会被收集。**schema 的 `optional` 只做容错声明，不做产生物理动作。**

**本节来源**
- [5_publish/step.py:1-108](file://tasks/demo_budget_split/flow/5_publish/step.py#L1-L108)

### 归档侧：optional 的真正示范

第 6 步读取 `BUDGET_ARCHIVE_DIR`：

- 未设置 → `raise RuntimeError`；
- 目录不存在 → `raise RuntimeError`；
- 成功 → 写 `<dir>/budget-<时间戳>.json` 并返回 `"archived": 路径`；
- 失败 → 因 `optional: true` 只播一条告警，不写运行态。

验收测试在无归档目录的场景中同时断言三件事：

1. 输出里没有 `archived`；
2. 控制台提示中包含"归档目标"；
3. 框架按 `optional` 收口，流程没有停在第 6 步。

**本节来源**
- [6_archive/step.py:1-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L1-L42)
- [test_example_budget_split.py:76-121](file://tests/test_example_budget_split.py#L76-L121)

### 数据流水全景

```mermaid
flowchart LR
    S1["1_input<br/>delivers total / weights / min_share"]
    S2["2_rates<br/>default {rates: {}}"]
    S3["3_allocate<br/>重试外部脚本"]
    S4["4_adjust<br/>agent 人在环"]
    S5["5_publish<br/>collect_products"]
    S6["6_archive<br/>optional"]

    S1 -->|"total, weights, min_share"| S3
    S1 -->|"budget_config.py"| S2
    S2 -->|"rates"| S5
    S3 -->|"alloc"| S4
    S3 -->|"alloc"| S5
    S4 -->|"change"| S5
    S5 -->|"final, delivered"| S6
    S5 -->|"alloc.csv, report.md"<br/>draft.csv if NG"| S5
```

**图表来源**
- [flow.yaml:18-85](file://tasks/demo_budget_split/flow/flow.yaml#L18-L85)
- [1_input/step.py:33-41](file://tasks/demo_budget_split/flow/1_input/step.py#L33-L41)
- [2_rates/step.py:27-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L27-L43)
- [5_publish/step.py:26-68](file://tasks/demo_budget_split/flow/5_publish/step.py#L26-L68)
- [6_archive/step.py:27-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L27-L42)

**本节来源**
- [flow.yaml:18-85](file://tasks/demo_budget_split/flow/flow.yaml#L18-L85)

## 完整运行流程

### 首次运行

| 序号 | 阶段 | 发生的事 |
|---|---|---|
| 1 | 初始化 | 创建工作目录，执行 `build_env(base)` |
| 2 | 第 1 步 | 弹出多页表单；默认值来自 `DEFAULTS` |
| 3 | 表单提交 | 合并导入值与表单，空值沿用 |
| 4 | 第 1 步收尾 | 写出 `budget_config.py` 并 `deliver` |
| 5 | 第 2 步 | 找不到 `rates.csv`，抛异常应用 `default` |
| 6 | 第 3 步 | 执行 `allocate.py`，stdout 进入命令行面板 |
| 7 | 第 4 步 | `show_plan` → `ask_human` → `ask_change` → `submit` |
| 8 | 第 5 步 | 按权重重新平衡、写 `alloc.csv`、`report.md`，未达标再写 `draft.csv` |
| 9 | 第 6 步 | 若未设置 `BUDGET_ARCHIVE_DIR`，只播告警，不阻断 |

### 重新运行

由于第 1 步先从 `workflow/data/budget_config.py` 读基底，用户可以：

1. 导出上一轮输入文本；
2. 改几个数字；
3. 重新导入；
4. 直接跳到第 3 步之后的状态。

表单的空值沿用机制使得"只想改一个人"的成本很低，而 `round_mode` 不参与最终判据，使它可以单独用于调整报告样式或落盘格式。

**本节来源**
- [1_input/step.py:22-41](file://tasks/demo_budget_split/flow/1_input/step.py#L22-L41)
- [form.py:105-138](file://tasks/demo_budget_split/form.py#L105-L138)

## 依赖关系分析

```mermaid
graph LR
    Abi["docs/15-task-abi.md<br/>任务 ABI 面"]
    Test["tests/test_example_budget_split.py"]
    Form["form.py"]
    EnvMod["env.py"]
    Yaml["flow.yaml"]
    Rule["_shared/rule.py"]
    Tools["4_adjust/tool/tools.py"]
    Contract["4_adjust/contract.py"]
    Stop["4_adjust/tool/stop.py"]
    Publish["5_publish/step.py"]
    Script["3_allocate/script/allocate.py"]

    Abi --> Test
    Abi --> Yaml
    Abi --> Form
    Test --> Form
    Test --> Yaml
    Test --> Tools
    Test --> EnvMod
    Yaml --> EnvMod
    Yaml --> Rule
    Yaml --> Tools
    Yaml --> Publish
    Yaml --> Script
    Tools --> Contract
    Tools --> Stop
    Publish --> Rule
    Script --> Rule
```

**图表来源**
- [15-task-abi.md:1-153](file://docs/15-task-abi.md#L1-L153)
- [test_example_budget_split.py:1-191](file://tests/test_example_budget_split.py#L1-L191)
- [form.py:1-184](file://tasks/demo_budget_split/form.py#L1-L184)
- [env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)
- [flow.yaml:1-86](file://tasks/demo_budget_split/flow/flow.yaml#L1-L86)
- [_shared/rule.py:1-53](file://tasks/demo_budget_split/flow/_shared/rule.py#L1-L53)
- [4_adjust/tool/tools.py:1-130](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L1-L130)
- [4_adjust/contract.py:1-20](file://tasks/demo_budget_split/flow/4_adjust/contract.py#L1-L20)
- [4_adjust/tool/stop.py:1-14](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py#L1-L14)
- [5_publish/step.py:1-108](file://tasks/demo_budget_split/flow/5_publish/step.py#L1-L108)
- [3_allocate/script/allocate.py:1-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L1-L77)

### 依赖特性小结

| 特性 | 是否有 | 证据 |
|---|---:|---|
| 没有 `teardown` | 是 | 测试断言 `wf.teardown is None` |
| 没有 agent 步 `step.py` | 是 | 测试断言该文件不存在 |
| 有 `contract` 与 `stop_when` | 是 | 第 4 步配置 |
| 有可选产物 | 是 | `draft.csv.optional` |
| 有可选步骤 | 是 | 第 2、6 步 |
| 有命令行面板 | 是 | 第 3 步 `console: true` |
| 有脚本唯一定义与对齐测试 | 是 | `_shared/rule.py` 与 `allocate.py` |

**本节来源**
- [test_example_budget_split.py:29-92](file://tests/test_example_budget_split.py#L29-L92)

## 常见问题排查

### 表单提交后 step 报 KeyError

最常见原因是 `collect_values` 之外的步骤直接按 key 取值，但 key 不在当前运行的数据里。

排查顺序：

1. 确认 `flow.yaml` 中上游确实列出了该键；
2. 确认 `needs` 已写在该步下，而不是只在提示词里提过；
3. 检查 `sees` 是否覆盖了 `needs`；
4. 如果是 `multi_guide` 页面，确认字段的 `key` 和 `return` 中的键一致；
5. 确认 `merge` 的是 `disk_base` 与 `patch`，而不是直接复用用户提交的原始字典。

最容易踩坑的是 `round_mode`：它存在于前端表单，但已经被主动从 `patch` 移除。如果下游把它当成业务字段，会收到意外结果。

**本节来源**
- [form.py:118-138](file://tasks/demo_budget_split/form.py#L118-L138)
- [flow.yaml:18-74](file://tasks/demo_budget_split/flow/flow.yaml#L18-L74)

### checkpoint 没有中断

如果前端没出现问答卡，通常不是后端线程问题，而是调用方式不符合门面约定：

1. `io.checkpoint` 的第一个参数是必填文案，为空会导致前端不知道显示什么；
2. `mode="multi_guide"` 必须配套有效的 `multi_guide` 字典，尤其是 `pages`；
3. 每个 `page.guide.fields` 都要是列表；
4. 如果 `ev` 是 `None` 或非 `dict`，必须退化为空字典，否则会向上抛；
5. `io.check_stop()` 只有在真正进入人机流程时才应调用，工具层已放在 `io is not None` 保护内。

测试中还有一种特殊情况：工具被直接调用时不经过真实上下文，所以返回值会被 `_pick` 转为裸值；如果任务假设返回值一定是字典，就会在这里出错。正确做法是按 `_form_values` 的写法同时兼容两种形状。

**本节来源**
- [form.py:118-138](file://tasks/demo_budget_split/form.py#L118-L138)
- [4_adjust/tool/tools.py:60-110](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L60-L110)
- [test_example_budget_split.py:122-171](file://tests/test_example_budget_split.py#L122-L171)

### console 无输出

命令行面板没有内容，一般不是前端坏了，而是数据源断了：

1. 检查步骤是否写了 `console: true`；
2. 外部脚本必须把关键进度打到标准输出；
3. stdout 和 stderr 用途不同：`3_allocate/script/allocate.py` 把 NG 明细打印到 stderr，把正文打印到 stdout；
4. 脚本 `main` 必须返回 0，否则 `retry` 会认为整步失败，而不是继续做业务判定；
5. 字符编码必须配合，框架会在正常路径补 `PYTHONUTF8=1` 和 `PYTHONIOENCODING=utf-8`，手动拉起时必须同样设置；
6. `io.console` 创建的 `Console` 必须 `close()`，否则事件序列不完整。

**本节来源**
- [3_allocate/script/allocate.py:52-77](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L52-L77)
- [test_example_budget_split.py:173-189](file://tests/test_example_budget_split.py#L173-L189)
- [15-task-abi.md:45-64](file://docs/15-task-abi.md#L45-L64)

### optional 产物被当成必填

症状是"文件确实没产生，但任务却失败了"。检查清单：

1. `flow.yaml` 里该 `deliverables` 项确实写了 `optional: true`；
2. `step.py` 只在确定要产出时才写磁盘；
3. 不要以为加了这个 flag，`collect_products` 就会自动生成文件；
4. 不要假装文件已经产出后再去 `io.deliver`，这会掩盖真实失败；
5. 如果期望"失败后仍能看到一份兜底数据"，应该用 `default` 而不是 `optional`。

第 6 步就是反面教材的典型位置：如果归档失败却被当作正常交付，说明 `optional: true` 没有被解析，或者 `step.py` 里写了别的路径覆盖运行态。

**本节来源**
- [5_publish/step.py:43-68](file://tasks/demo_budget_split/flow/5_publish/step.py#L43-L68)
- [6_archive/step.py:27-42](file://tasks/demo_budget_split/flow/6_archive/step.py#L27-L42)
- [flow_yaml_features/flow.yaml:46-62](file://tests/fixtures/flow_yaml_features/flow.yaml#L46-L62)

### 人在环没有终止

如果模型一直在重复提问，通常是 `stop_when` 没被读到：

1. 确认 `stop_when` 指向 `4_adjust/tool/stop.py:submitted`；
2. 确认 `submit` 同时写了 `state` 和 `env.submitted`；
3. 确认标记是放在 `env` 而不是 `io` 上；
4. 确认 `episodes` 是 1，因此 `submitted` 需要在第一次工具调用后生效；
5. 确认 `abort` 真的抛 `RuntimeError`，它不能被包装成成功结果。

测试覆盖了 `env.submitted is True` 与 `abort` 抛异常的分支，这两条是判断"人在环契约是否正确落地"最快的指标。

**本节来源**
- [4_adjust/tool/tools.py:110-124](file://tasks/demo_budget_split/flow/4_adjust/tool/tools.py#L110-L124)
- [4_adjust/tool/stop.py:1-14](file://tasks/demo_budget_split/flow/4_adjust/tool/stop.py#L1-L14)
- [test_example_budget_split.py:122-171](file://tests/test_example_budget_split.py#L122-L171)

### 脚本和业务口径不一致

如果出现两份不同的分配结果，最直接的原因是 `3_allocate/script/allocate.py` 和 `_shared/rule.py` 的算法发生了分歧。示例的做法是用同样的输入同时调用两边，断言输出相等。

常见原因包括：

1. 一个版本用了截断，另一个用了四舍五入；
2. 余数补齐的顺序变了；
3. 权重排序变了；
4. 某处改成了浮点除法；
5. `min_share` 判定的阈值写法不同。

修复方式是先确定哪一个是**新实现**，然后把另一份改为等价写法，再跑一遍对齐测试。

**本节来源**
- [3_allocate/script/allocate.py:17-48](file://tasks/demo_budget_split/flow/3_allocate/script/allocate.py#L17-L48)
- [_shared/rule.py:12-53](file://tasks/demo_budget_split/flow/_shared/rule.py#L12-L53)
- [test_example_budget_split.py:173-189](file://tests/test_example_budget_split.py#L173-L189)

### 默认值没有生效

如果第 2 步报错导致整条任务失败，可能的原因是：

1. 抛出的异常不是框架能识别的步骤异常，而是被外层捕获；
2. `default` 没有在**这一行步骤**上声明；
3. `default` 的类型和 `rates` 不匹配；
4. `default` 在测试夹具中的解析形式与实际运行不一致。

测试里专门有一条断言 `by["读换算表（可选）"].default == {"rates": {}}`，正是为了保证 YAML 中的字典没有退化成字符串或其他结构。

**本节来源**
- [test_example_budget_split.py:29-46](file://tests/test_example_budget_split.py#L29-L46)
- [2_rates/step.py:27-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L27-L43)
- [flow.yaml:25-33](file://tasks/demo_budget_split/flow/flow.yaml#L25-L33)

## 结论

`demo_budget_split` 的价值不在于业务复杂度，而在于它把六种容易"只写在 schema 里"的能力集中在一个可运行的任务中：

1. **表单宿主契约**给出了前端不变的前向入口，`collect_values` 是唯一交互入口；`pending_import` 实现了导入值优先，empty value 实现了"留空即沿用"。
2. **`multi_guide`** 用 `io.checkpoint` 挂起步骤、把页面声明送向前端，再用 `value` 把人的反馈原样拉回。
3. **三种问法**各有清晰边界：确定性选项用 `choice`，单数值用 `ask_number`，一组相关字段用 `ask_form`，并都通过 `state` + `env` 把结果和停止信号分开存放。
4. **容错三件套**用三条最小声明表达三种语义：`requires` / `needs` / `sees` 负责加载期约束，`default` 负责失败续命，`optional` 负责失败不留痕。
5. **`build_env`** 解决了 `EnvBase` 只读的问题，是 `stop_when`、常驻资源、轮次间状态的合适挂载点。
6. **控制台面板**由 `kernel/console.py` 统一事件，任务只负责 `write` 逐行喂内容，`program` 与 `console` 的分工体现在生命周期和返回值上。
7. **产物流水线**通过 `flow.yaml` 的 `needs/sees/delivers/deliverables` 串联数据，`collect_products` 让产物声明成为唯一真值。

如果要在此基础上扩展，建议遵循示例已有的分工：

- 新增表单字段先改 `_PAGES`，不要再在 step 里拼字段；
- 新增人交互只加工具，不直接操作 `io`；
- 新增产物只加 `deliverables`，不在 `step.py` 里抄文件名单；
- 新增可选加工优先考虑 `default`，只有确认失败不应影响主流程时才用 `optional`；
- 新增外部脚本只读 CLI 参数，并把核心算法放到 `_shared` 或 `domain`，用测试保持两侧一致。