# 公开门面与导入约束（framework/api.py）

<cite>
**本文引用的文件**
- [framework/api.py](file://framework/api.py)
- [tests/test_layering.py](file://tests/test_layering.py)
- [framework/kernel/facade.py](file://framework/kernel/facade.py)
- [framework/__init__.py](file://framework/__init__.py)
- [framework/contract.py](file://framework/contract.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [framework/kernel/env.py](file://framework/kernel/env.py)
- [framework/kernel/refs.py](file://framework/kernel/refs.py)
- [framework/kernel/spec.py](file://framework/kernel/spec.py)
- [framework/llm_node.py](file://framework/llm_node.py)
- [framework/pyenv.py](file://framework/pyenv.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与可维护性考量](#性能与可维护性考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言
`framework/api.py` 是任务作者 `tasks/<id>/` 访问框架能力的**唯一白名单式公开入口**。它的职责非常克制：只做 re-export，不写业务。真实实现保留在 `framework/contract`、`framework/kernel/*`、`framework/llm_node`、`framework/pyenv` 等模块中；任务侧通过 `from framework.api import ...` 使用这些能力。

文档聚焦三件事：
1. `api.py` 中所有被重新导出的符号、分组及职责。
2. `tests/test_layering.py` 如何通过 AST/import 扫描拦截对受保护路径的直接导入，以及失败时的错误信息。
3. 正确的依赖方式、新增公开 API 的强制检查流程，以及违反约束的常见症状。

## 项目结构
从“谁可以被谁 import”的角度，仓库的关键子目录可以简化为三层：

- **应用层**：`server.py`、`action_agent.py`、`tools.py`、`zwcad_mcp_server.py` 等宿主模块。它们不应被框架和任务直接静态 import。
- **框架层**：`framework/`，包含内核引擎、契约、LLM 节点治理、环境解析、注册表等机制实现。
- **任务层**：`tasks/<id>/`，由任务作者编写；只能依赖 `framework.api.*`。

```mermaid
graph TB
    TaskLayer["任务层<br/>tasks/<id>/"]
    ApiWhiteList["公开白名单门面<br/>framework/api.py"]
    InternalImpl["框架内部实现<br/>framework/contract / llm_node / pyenv / kernel/*"]
    FacadeHelper["内部取值门面<br/>framework/kernel/facade.py"]
    Engine["执行引擎<br/>framework/kernel/engine.py"]

    TaskLayer --> ApiWhiteList
    ApiWhiteList --> InternalImpl
    InternalImpl --> Engine
    TaskLayer -. "只许读公开面" .-> FacadeHelper
    FacadeHelper -. "测试替身容错" .-> Engine
```

**图表来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/kernel/facade.py:1-36](file://framework/kernel/facade.py#L1-L36)

**本节来源**
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

## 核心组件
### framework/api.py：唯一公开 re-export 清单
该文件承担以下职责：

- 声明“哪些符号对外可见”。列表保存在 `__all__`，阅读者可以直接把它当作公开 API 契约。
- 把不同归属的实现按用途集中暴露：契约字段、模型、步骤对象、失败语义、Python 工具链加载器、同步骤兄弟模块装载器。
- 用纯 re-export 维持单一真源，避免“任务包各自抄 loader”的历史问题。

| 导出分组 | 导出名 | 来源模块 | 职责说明 |
|---|---|---|---|
| 契约与输出字段 | `Record`、`Field`、`Number`、`Integer`、`Choice`、`KEEP`、`ContractViolation` | `framework.contract` | 描述输出结构与值类型，用于声明任务产物的形状和校验违规信息。 |
| LLM 模型调用 | `NodeSpec`、`ToolSpec`、`openai_tool_schema`、`LLMUnavailable` | `framework.llm_node` | 声明一次模型调用的输入、工具列表、OpenAI 兼容工具 schema，以及模型不可用语义。 |
| 步骤运行时模型 | `StepIO`、`StepDecl`、`Workflow`、`EnvBase` | `framework.kernel.engine`、`framework.kernel.spec`、`framework.kernel.env` | 步骤运行上下文和声明的顶层抽象；类型标注使用较多，运行时数据由框架注入。 |
| 协作评分 | `ScoreCard` | `framework.kernel.spec` | 协作步 `gate(payload)` 返回的结构化打分结果。 |
| 失败语义 | `KernelError`、`StepFailed`、`StepInputMissing` | `framework.kernel.spec` | 内核级异常、步骤失败和必需输入缺失的领域异常。 |
| Python 工具链解析 | `cad_python`、`resolve_python`、`tool_python` | `framework.pyenv` | 按名字取解释器槽位；`cad_python()` 是默认槽位的别名。 |
| 步骤模块装载 | `load_sibling` | `framework.kernel.refs` | 按 `1_input/`、`_shared/` 这类非合法包名的物理路径加载模块，替代每个任务重复实现 loader。 |

需要注意两点实现细节：
1. `_imports` 基于 `ast.walk` 收集 `Import` 与 `ImportFrom`，因此白名单中的导入会进入静态扫描。
2. `__all__` 必须与显式 `from X import Y` 的列表保持一致。新符号若只放在 `__all__` 而未导入，或只导入未列入 `__all__`，都会削弱这份清单作为“唯一公开接口”的可读性。

**本节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

## 架构总览
下图展示任务代码、公开白名单、内部实现与测试守卫之间的方向关系：

```mermaid
flowchart TD
    UserTask["任务代码<br/>tasks/<id>/*.py"]
    ImportStmt["import / from … import"]
    ApiModule["framework/api.py<br/>re-export 白名单"]
    Contract["framework.contract"]
    LlmNode["framework.llm_node"]
    PyEnv["framework.pyenv"]
    KernelEngine["framework.kernel.engine"]
    KernelSpec["framework.kernel.spec"]
    KernelEnv["framework.kernel.env"]
    KernelRefs["framework.kernel.refs"]
    LayerTest["tests/test_layering.py"]

    UserTask --> ImportStmt
    ImportStmt --> ApiModule
    ApiModule --> Contract
    ApiModule --> LlmNode
    ApiModule --> PyEnv
    ApiModule --> KernelEngine
    ApiModule --> KernelSpec
    ApiModule --> KernelEnv
    ApiModule --> KernelRefs
    LayerTest --> UserTask
    LayerTest --> ApiModule
```

**图表来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)

## 详细组件分析

### framework/api.py 的职责边界
- **只 re-export，不实现业务**。真实逻辑仍留在原模块；这样“公开面永远是一份可读清单”，而不是靠散落的 import 推断。
- **集中承载“非包名路径”问题**。例如 `1_input/`、`2_rates/` 不是合法 Python 包名，`load_sibling` 统一解决这种装载需求。
- **明确禁止的方向写入 docstring**。文件中列出了允许与禁止的导入写法，使新贡献者不必猜测策略。

**本节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

### tests/test_layering.py：分层守门器
这个测试的核心目标是把架构约束变成可执行的断言，且它**零依赖被测模块**，只在启动时读源码树，便于 CI 最早失败。

#### 关键扫描逻辑
- `_py_files(base)`：递归找 `*.py`，排除 `__pycache__` 和 `_LEGACY` 目录。
- `_imports(tree)`：用 AST 收集所有普通 `import` 与 `from ... import`，并记录完整模块名。

#### 主要断言及其行为
| 测试函数 | 扫描范围 | 判定规则 | 违规消息格式 |
|---|---|---|---|
| `test_runtime_has_no_domain_words` | `tasks/*/runtime` | 去除端口方法后，检查是否残留领域词 | `... : 出现领域名词 'X'` |
| `test_domain_is_pure` | `tasks/*/domain` | 不允许 `ezdxf`、`OCC`、`shapely`、`numpy`、`scipy`、`subprocess`，也不允许 `framework/contract`、`framework/llm_node`、`framework/kernel` 等 | `... : 非法 import X`、`... : 非法调用 X()` |
| `test_domain_has_no_mutable_module_state` | `tasks/*/domain/*.py` | 模块级赋值必须是 `Final` 或 `TypeAlias`；不允许裸 dict/list/set | `... : 模块级可变状态（未标 Final）`、`... : 模块级常量缺少 Final 标注` |
| `test_only_worker_main_executes_domain_logic` | `tasks/*/runtime` | 只有 `worker_main.py` 可执行领域逻辑；其余仅能读取白名单中的声明字段 | `... : 只允许 worker_main 执行 domain.X`、`... : 未登记的 domain 子模块 domain.X` |
| `test_flow_steps_do_not_touch_cad_or_process` | `tasks/*/flow` | step 不允许直接 `ezdxf`、`OCC`、`shapely`、`subprocess` | `... : step 不许直接 X` |
| `test_tool_is_self_contained` | `tasks/*/flow/toolchain` | 工具链脚本不允许 `tasks` 或其子包 | `... : 工具链不许 import 项目模块（X）` |
| `test_framework_does_not_import_tasks` | `framework/**/*.py` | 框架层不得 import `tasks` 或任何 `tasks.X` | `...: 框架不许 import 任务侧（X）` |
| `test_tasks_does_not_import_the_app_layer` | `tasks/**` 与 `framework/**` | 不允许 import server/action_agent/tools/mcp_tools/zwcad_mcp/app_main 等宿主层 | `...: 不许 import 宿主层（X）` |

`APP_LAYER` 中的根模块名一旦出现在任何被扫描文件的导入树上，就会触发失败；`CONFIG_EXCEPTIONS` 当前为空，表示框架对配置耦合没有任何例外。

值得注意的是：`test_task_packages_are_discovered` 明确要求至少发现一个任务包，否则断言失败——这防止了“测试全空却假绿”的问题。

```mermaid
sequenceDiagram
    participant CI as "CI 或 pytest"
    participant Test as "tests/test_layering.py"
    participant FS as "文件系统"
    participant Parser as "Python AST"

    CI->>Test: 执行 test_* 函数
    Test->>FS: 遍历 tasks 与 framework 下 *.py
    Test->>Parser: 解析 import / from ... import
    Parser-->>Test: 收集的模块名集合
    Test->>Test: 与 FORBIDDEN_IMPORTS / APP_LAYER 对比
    alt 未发现导入违规
        Test-->>CI: PASS
    else 发现受保护路径导入
        Test-->>CI: AssertionError + 具体文件与行号
    end
```

**图表来源**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)

**本节来源**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)

### framework/kernel/facade.py：内部取值门面
这个模块与 `framework/api.py` 分工不同：

- `facade.py` 的注释明确表示：**任务代码不许 import 本模块**。它是框架内部使用、并服务于测试替身的辅助层。
- 它提供 `ctx_of(io)`、`data_of(io)`、`step_of(io)`、`workflow_of(io)` 四个取值函数，内部通过 `_part` 优先取私有属性，再回退到同名公开属性。
- 回退策略是为了兼容 `framework/testing.py` 中 `fake_io()` 构造的测试替身：测试对象可能只实现门面方法，而内部属性名称与生产对象不一致。

因此选择原则是：
- **任务侧**：走 `framework.api.*`。
- **框架内部需要稳定读取 `StepIO` 的子部件时**：通过 `kernel/facade.py`，以便在单测中对不同 `StepIO` 形态做容错。

```mermaid
classDiagram
    class StepIO {
        +context
        +data
        +step
        +workflow
        -_ctx
        -_data
        -_step
        -_workflow
    }

    class KernelFacade {
        +ctx_of(io)
        +data_of(io)
        +step_of(io)
        +workflow_of(io)
        -_part(io, name)
    }

    class TestingFakeIO {
        +context
        +data
        +step
        +workflow
    }

    KernelFacade --> StepIO : "安全读取私有或公开子部件"
    KernelFacade --> TestingFakeIO : "测试替身容错"
```

**图表来源**
- [framework/kernel/facade.py:1-36](file://framework/kernel/facade.py#L1-L36)

**本节来源**
- [framework/kernel/facade.py:1-36](file://framework/kernel/facade.py#L1-L36)

### 依赖方向与“允许导入 vs 禁止导入”
正确的做法是让 `tasks/<id>` 只依赖 `framework.api`，再由 `framework/api.py` 转发到实现；同时确保框架不反向依赖任务与宿主层。

#### 允许导入的任务侧示例
- 从白名单获取契约与步骤对象：
  - `from framework.api import Record, Field, Number`
  - `from framework.api import StepIO, Workflow`
- 获取 LLM 工具与异常语义：
  - `from framework.api import ToolSpec, openai_tool_schema, LLMUnavailable`
- 获取步骤内兄弟模块装载与 Python 解释器槽位：
  - `from framework.api import load_sibling`
  - `from framework.api import tool_python, cad_python, resolve_python`

#### 被禁止的导入
- 直接从框架内部实现导入，例如：
  - `from framework.contract import Record`
  - `from framework.llm_node import run_node`
  - `from framework.kernel.engine import StepIO`
  - `from framework.kernel import engine`
- 让框架或任务静态 import 宿主层：
  - `server`、`action_agent`、`tools`、`mcp_tools`、`zwcad_mcp`、`app_main`
- 在 `tasks/*/domain` 中引入第三方 CAD/几何库或直接使用高危内置调用。

#### 违反约束的典型症状
1. **静态层直接导入引发 `ImportError` 或运行时命名错误**  
   如果任务代码绕开 `framework.api` 直接 `from framework.kernel.engine import StepIO`，虽然 Python 能解析该路径，但会破坏白名单契约。此时：
   - 后续重构内部路径时，`framework/api.py` 不会同步更新；
   - `test_layering` 的断言重点落在“是否 import `framework/kernel` 等 forbidden imports”，任务 side 若违反 `FORBIDDEN_IMPORTS`，会立刻报出类似 `... : 非法 import framework/kernel.engine` 的失败信息。
2. **`test_layering` 报告受保护路径导入**  
   当任务的 `domain` 中出现 `framework/kernel`、`framework/contract`、`framework/llm_node` 等根模块或字符串匹配项时，测试会给出 `... : 非法 import <mod>`。
3. **任务代码间接 import 宿主层**  
   若 `tasks/**` 或 `framework/**` 出现了 `server`、`tools` 等宿主模块根名，`test_tasks_does_not_import_the_app_layer` 会失败并打印 `...: 不许 import 宿主层（X）`。
4. **新增 API 忘记更新 `__all__`**  
   白名单将不再是“公开接口的唯一真源”。新增 re-export 时必须同时写入 `__all__`，否则会削弱该文件的契约价值；虽然不一定立刻抛错，但会破坏“框架内聚”的可验证性。

**本节来源**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

## 依赖关系分析
下图以导入方向为中心，给出受保护路径的关系图。注意“允许”路径全部汇聚到 `framework/api.py`，而“禁止”路径被测试拦截。

```mermaid
flowchart LR
    ForbiddenA["禁止：from framework.kernel.engine import ..."]
    ForbiddenB["禁止：from framework.kernel.env import ..."]
    ForbiddenC["禁止：from framework.kernel.refs import ..."]
    ForbiddenD["禁止：from framework.kernel.spec import ..."]
    ForbiddenE["禁止：直接 import framework.kernel"]
    ForbiddenF["禁止：import tasks 或 tasks.X"]
    Allowed["允许：from framework.api import *"]
    WhiteList["framework/api.py"]

    ForbiddenA -->|会被 test_layering 检测| Allowed
    ForbiddenB -->|会被 test_layering 检测| Allowed
    ForbiddenC -->|会被 test_layering 检测| Allowed
    ForbiddenD -->|会被 test_layering 检测| Allowed
    ForbiddenE -->|会被 test_layering 检测| Allowed
    ForbiddenF -->|会被 test_layering 检测| Allowed
    Allowed --> WhiteList
```

**图表来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)

### 组件耦合与风险点
- **`framework/api.py → framework.kernel.*`**：这是公开的桥，但属于**受保护的桥**。新增内核 API 时不能只改内核，还要同步更新 `api.py`。
- **`framework/api.py → framework.contract`、`framework.llm_node`、`framework.pyenv`**：这些模块同样属于“实现不在 api.py”，需保持 re-export 同步。
- **测试守卫依赖源码扫描**：`_imports` 只看模块名；相对导入、`importlib.import_module` 不会进入导入集，因此动态发现机制（如 `framework/registry.py`）不会被误判，符合设计。
- **潜在循环风险**：由于白名单是单向 re-export，只要框架不再 static import `tasks`，就不会引入任务包到框架依赖图中。

**本节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)

## 性能与可维护性考量
- **AST 扫描发生在测试阶段而非运行时**，对正常流程性能没有影响。
- **白名单采用重导出而非封装类**，优点是公开接口即清单、零开销转发；缺点是每次新增 API 都需要人工维护两处导入与 `__all__`。
- **`test_layering` 要求至少发现一个任务包**，可以避免测试套件在不覆盖任何实际任务时“假绿”。
- **`facade.py` 的属性回退策略**会增加少量 getattr 成本，但其目的是服务测试替身兼容性；生产端应当尽量提供稳定的 `StepIO` 形态以降低容错负担。

[本节属于一般性指导，不包含对具体源码行的逐行分析]

## 故障排查指南
| 症状 | 可能原因 | 定位与修复建议 |
|---|---|---|
| `ImportError: cannot import name 'X' from 'framework.api'` | 使用了尚未加入 `framework/api.py` 的能力 | 先在 `framework/api.py` 添加 re-export 与 `__all__`，然后运行测试确认没有破坏层守门。 |
| `AssertionError: ... : 非法 import framework/kernel.engine` | 任务侧直接导入了 `framework/kernel/*` 或其他 forbidden 模块 | 改为 `from framework.api import <名称>`。 |
| `AssertionError: ... : 框架不许 import 任务侧（tasks.X）` | 框架代码中出现了任务包引用 | 移除静态 import；必要时只保留 `framework/registry.py` 中的动态 discovery。 |
| `AssertionError: ... : 不许 import 宿主层（X）` | 任务或框架引入了 `server`、`tools`、`mcp_tools` 等宿主模块根名 | 通过 `framework/settings` 读取配置，并把应用层注入逻辑留在宿主启动阶段。 |
| `AssertionError: ... : 出现领域名词 '预算'` | `tasks/*/runtime` 中残留领域词汇 | 清理 runtime，把领域表达放到 `domain` 并使用白名单端口方法。 |
| `AssertionError: ... : 未登记的 domain 子模块 domain.X` | `runtime` 中从 `domain` 读取了未在 `DOMAIN_DECL_OK` 中登记的子模块 | 先在 `test_layering.py` 登记该声明，或在 `domain` 中调整模块划分。 |
| 新增 API 后测试仍然 pass，但白名单不完整 | 只修改了 `__all__` 或只增加了导入 | 同时检查 `__all__`、显式 `from X import Y`，并确认没有绕过 `framework.api` 的新导入。 |

**本节来源**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [tests/test_layering.py:200-244](file://tests/test_layering.py#L200-L244)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

## 结论
`framework/api.py` 的价值不在于实现了多少功能，而在于它把“任务侧可以使用什么”固化成一份集中、可扫描、可审计的公开清单。配合 `tests/test_layering.py` 的 AST 扫描，框架可以持续保障：
- 任务只能通过 `framework.api.*` 访问框架能力；
- 框架不能静态依赖任务和宿主层；
- 内部受保护能力通过 `kernel/facade.py` 被测试友好地消费。

新增公开 API 时应遵循的流程是：**实现真实逻辑 → 在 `framework/api.py` 增加 re-export → 加入 `__all__` → 确保 `test_layering` 与新用例均通过**。只有在这样的闭环下，“公开接口”才始终与“实际可用接口”保持一致，从而维护框架的内聚与演进安全。