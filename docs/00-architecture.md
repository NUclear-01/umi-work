# 00 · 架构与守则

> 目标不是"目录好看"，是**改动影响面可静态圈定**。
> 每一条规则都必须能被一条零依赖测试机械执行；执行不了的规则一律不写进本文件。

> 落地后的真实状态（目录、声明面、运行期机制）看
> `docs/11-alpha-architecture.md`。本文只写规则。
> **规则写在这里，路径与测试名不要抄第二遍。**

---

## 1 四条边界

| 层 | 目录 | 只写什么 | 谁能改 | 变更频率 |
|---|---|---|---|---|
| **F** 流程 | `flow/`（`flow.yaml` + `N_x/step.py`） | 顺序、每步的输入输出、问人的时机与话术 | 任务作者 | 高 |
| **A** 动作 | `flow/N_x/tool/` | 本步怎么做：解析、校验、调工程脚本、出图 | 脚本工程师 | 中高 |
| **D** 领域 | `domain/` | 什么算合格（判据）、候选怎么排（决策）、口径数值、字段语义 | 领域专家 + 架构师 | 中 |
| **R** 机制 | `runtime/` | 子进程、管道、JSON、文件落盘、日志、会话句柄 | 平台工程师 | 低 |
| — 工程脚本 | `toolchain/` | 几何与图纸，**自足**，只在 worker 子进程里按 cwd 跑 | CAD 脚本工程师 | 中 |

---

## 2 依赖方向（单向，不许回头）

```
flow/step.py ──► domain/（纯函数）
      │
      ├───────► runtime/（动作：跑脚本、落盘、播报）
      │
      └───────► kernel/（框架：Step/Workflow/ask/progress）

runtime/ ──► domain.model（只允许数据类型，不允许调用判据/决策）
runtime/worker_main.py ──► domain + toolchain（**唯一的跨层组装点**）

domain/    ──► 标准库，仅此而已
toolchain/ ──► 不 import 项目内任何模块
```

**为什么必须单向**：领域层一旦能 `import runtime`，就可以偷懒去读文件、起子进程，
"可单测"立刻失效；机制层一旦能 `import domain.judges`，领域名词就会渗进机制，
分层名存实亡。

### 组装点例外（只许有一个）

`runtime/worker_main.py` 是**唯一**允许同时 import `domain` 与 `toolchain` 的文件。
它只做三件事：读一行 JSON 命令 → 调 domain/toolchain → 回一行 JSON。
它里面不允许有 `if` 判断业务条件（那是 domain 的事）。

---

## 3 三个接口约定

### 3.1 `Step.sees`：模型上下文与数据依赖解耦

`needs` 的语义是"阶段之间的数据契约"，框架不能拿它当"给模型看什么"的过滤器：
在 `flow.yaml` 里写 `needs: [target]`（完全合理）会让模型看不到刚刷出来的得分。

```yaml
- name: 模型找数
  type: agent
  folder: 2_agent
  needs:  [target]                     # 数据依赖：这一步要读哪些键
  sees:   [target, verdict, checks]    # 模型上下文：模型要看见哪些键
  delivers: [decision, verdict]
```

规则（由 `framework/kernel/flow_schema.py` 在加载期校验）：
- `sees` 缺省 = `needs`；
- `sees ⊇ needs`：模型可见范围不能小于数据依赖；**本步自己 `delivers` 的键除外**
  （它还没算出来，不必给模型看）；
- `sees: all` 表示"递全部（逐值截断）"，用于排障，不许进生产；它不能和别的键混写。

### 3.2 `domain.model`：几何与判据之间的唯一数据形状

判据不许直接吃 CAD 对象（否则永远测不了）。`runtime/geometry.py` 负责把
CAD 采成 `domain/model.py` 里的 **dataclass**（纯数据），判据只吃这些。

```
geometry.py  ──构造──►  domain.model.Facts  ──喂──►  domain.judges / domain.decide
（唯一 import CAD 的地方）      （纯数据，可 dump 成 JSON）        （纯函数）
```

好处：只要有一份 `facts.json`（真实会话导出、脱敏后可以进仓库），
判据与决策就能在**没有 CAD、没有服务器**的机器上回归。

### 3.3 `runtime/worker_main.py`：唯一组装点

见 §2。附带一条硬约束：**worker 的 `sys.path` 里绝不能有会话工作目录**——
否则 `toolchain/` 里的 `input_data.py` 会遮蔽同名模块。

---

## 4 每层"不许出现的东西"（可用 grep 断言）

| 层 | 禁止 | 断言方式 |
|---|---|---|
| `runtime/` | 领域名词（任务自己的判据 / 决策用语） | 词表 grep，命中即失败 |
| `domain/` | `ezdxf / OCC / shapely / numpy / subprocess / open( / os.environ` | AST import + 调用扫描 |
| `domain/` | 模块级**可变**状态（`_SESS = {...}`、`CACHE = []`） | AST：模块级赋值只许 `Final` 常量 |
| `flow/**/step.py` | 直接 `subprocess` / 直接读写几何文件 | AST 扫描 |
| `flow/**/toolchain/*.py` | `import tasks.*` / `from tasks import *` | AST import 扫描 |
| `kernel/` | 任何具体任务名、任何领域名词 | grep 词表 + `test_layering.py::test_framework_does_not_import_tasks` |

---

## 5 五条可测指标（每次提 PR 都要能回答）

| # | 问题 | 合格线 | 现在谁在守 |
|---|---|---|---|
| 1 | 改一个判据阈值，动几个文件？ | 1（`domain/tables.py`；约束表 `constraints.py`） | 无自动守门 |
| 2 | 改一次步骤顺序或产物名，动几个文件？ | 1（`flow.yaml`） | `test_flow_yaml_lint.py`（语法 + 必填键）、`devtools/verify_task.py`（`needs/delivers` 闭合）；**步骤级未知键不守** |
| 3 | 换模型 / 改提示词措辞，要不要碰工具？ | 不要 | `tests/test_flow_schema.py`（声明面白名单） |
| 4 | 新人 10 分钟能否说出"几步、每步谁做、产什么"？ | 能 | 直接读 `flow.yaml` |
| 5 | 一次 LLM 步的完整输入能否在不跑 CAD 的前提下被断言？ | 能 | 部分：`tests/test_flow_schema.py`（`sees ⊇ needs` 的校验）；**golden 快照未落地** |

第 5 条是这套骨架存在的理由：**核心资产是"专家知识 → 模型稳定执行"，它唯一
可回归的界面就是那次请求。** 没有这条测试，"模型看见了什么"就没有下界，
退化会一路溜到线上。

---

## 6 目录树

**以 [`docs/11-alpha-architecture.md`](11-alpha-architecture.md) §1 为准**
（那份跟着落地更新；这里再画一遍就是第二份真值，最先漂的就是它）。

本文件只管四层的**规则**：`flow/`（顺序与交付）、`flow/<step>/tool/`（给模型的动作）、
`domain/`（判据与决策，纯）、`runtime/`（机制，无领域）。

---

## 7 三条硬规则

1. **`needs` 不兼职模型上下文** —— 用 `sees`（§3.1）。
2. **失败必须抛 `StepFailed`**，由框架收口；step 不许 `return False` 表示失败
   （框架会把"返回假"记成"任务完成"）。
3. **自足性检查要同时扫 `.py` / `.yaml` / `.md` / `.json`**：耦合会写在非 Python
   文件里。
