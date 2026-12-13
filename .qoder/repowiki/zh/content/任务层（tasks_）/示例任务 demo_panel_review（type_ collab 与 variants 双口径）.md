# 示例任务 demo_panel_review（type: collab 与 variants 双口径）

<cite>
**本文档引用的文件**   
- [task.yaml](file://tasks/demo_panel_review/task.yaml)
- [flow/1_draft/step.py](file://tasks/demo_panel_review/flow/1_draft/step.py)
- [flow/2_panel/gate.py](file://tasks/demo_panel_review/flow/2_panel/gate.py)
- [flow/3_publish/step.py](file://tasks/demo_panel_review/flow/3_publish/step.py)
- [flow/_shared/plan.py](file://tasks/demo_panel_review/flow/_shared/plan.py)
- [panel_strict/rule.py](file://tasks/demo_panel_review/panel_strict/rule.py)
- [panel_loose/rule.py](file://tasks/demo_panel_review/panel_loose/rule.py)
- [test_example_panel_review.py](file://tests/test_example_panel_review.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构与执行入口](#项目结构与执行入口)
3. [variants 两条执行口径](#variants-两条执行口径)
4. [collab 协作流程与角色职责](#collab-协作流程与角色职责)
5. [收敛语义：stop、max_no_improvement、到顶与哑火](#收敛语义stopmax_no_improvement到顶与哑火)
6. [两份 rule 的对比说明](#两份-rule-的对比说明)
7. [gate 闸门逻辑](#gate-闸门逻辑)
8. [共享逻辑与 plan.py](#共享逻辑与-planpy)
9. [两条口径的运行结果对比](#两条口径的运行结果对比)
10. [常见失败原因与调试手段](#常见失败原因与调试手段)
11. [结论](#结论)

## 引言

`demo_panel_review` 是演示 `type: collab` 协作步与 `task.yaml` 中 `variants:` 两条主线的示例任务。它用同一份流程，同时展示三种机制：

- **多角色互馈**：主笔负责给出方案，两位评审提供意见，最终由确定性闸门打分排序并决定是否继续或停机。
- **确定性收敛**：由代码算质量分与硬约束，而不是由模型决定“有没有变好”。
- **一套流程、两套口径**：严口径要求全过且门槛更高，松口径允许带问题放行但报告里仍列出不合规项；同一个评审结果在两个口径下可以得出不同结论。

任务本身不是真实生产用例，而是“行为契约”的示范：只有测试断言它能产生约定行为时，这些设计才有意义。

**本节来源**
- [task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)
- [test_example_panel_review.py:1-40](file://tests/test_example_panel_review.py#L1-L40)

## 项目结构与执行入口

任务包位于 `tasks/demo_panel_review/`，核心结构分为四类：

| 目录或文件 | 职责 |
|---|---|
| `task.yaml` | 声明任务元信息、`flow:`、`workdir:` 和 `variants:` 两项族键 |
| `flow/1_draft/step.py` | code 步，产出初始巡检顺序初稿 |
| `flow/2_panel/gate.py` | 闸门与停机钩子，把每轮产出换算为 `ScoreCard` 并判断能否早停 |
| `flow/3_publish/step.py` | code 步，按 `env.tool_dir` 加载当前口径的 rule 并写评审报告 |
| `flow/_shared/plan.py` | 代价、站名、硬约束的唯一真值 |
| `panel_strict/rule.py` | 严口径放行判据 |
| `panel_loose/rule.py` | 松口径放行判据 |

```mermaid
flowchart LR
    Task["task.yaml<br/>id / flow / workdir / variants"] --> Draft["1 出初稿"]
    Draft --> Panel["2 评审团<br/>collab.gate + stop"]
    Panel --> Publish["3 按口径放行"]
    Plan["_shared/plan.py"] --> Draft
    Plan --> Panel
    RuleStrict["panel_strict/rule.py"] --> Publish
    RuleLoose["panel_loose/rule.py"] --> Publish
```

**图表来源**
- [task.yaml:19-36](file://tasks/demo_panel_review/task.yaml#L19-L36)
- [flow/1_draft/step.py:1-23](file://tasks/demo_panel_review/flow/1_draft/step.py#L1-L23)
- [flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)
- [flow/3_publish/step.py:1-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L1-L88)
- [flow/_shared/plan.py:1-53](file://tasks/demo_panel_review/flow/_shared/plan.py#L1-L53)
- [panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loose/rule.py#L1-L13)

整体控制流如下：

```mermaid
sequenceDiagram
    participant Registry as "任务注册表"
    participant Flow as "flow YAML"
    participant Step1 as "第 1 步 出初稿"
    participant Collab as "collab 协作步"
    participant Gate as "2_panel/gate.py"
    participant Step3 as "第 3 步 按口径放行"
    participant Rule as "rule.py"
    participant FS as "outputs/review.md"

    Registry->>Flow: 载入 task.yaml
    Flow->>Step1: run(io, env)
    Step1-->>Flow: draft
    Flow->>Collab: 执行评审团
    Collab->>Gate: score(每轮提交)
    Gate-->>Collab: ScoreCard
    Collab-->>Flow: panel 状态
    Flow->>Step3: run(io, env)
    Step3->>Rule: 读取 PUBLISH
    Step3->>FS: 写入 review.md
    Step3-->>Flow: publish ok / rule / reasons
```

**图表来源**
- [flow/1_draft/step.py:19-23](file://tasks/demo_panel_review/flow/1_draft/step.py#L19-L23)
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)
- [flow/3_publish/step.py:27-78](file://tasks/demo_panel_review/flow/3_publish/step.py#L27-L78)
- [task.yaml:19-36](file://tasks/demo_panel_review/task.yaml#L19-L36)

**本节来源**
- [task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)
- [flow/1_draft/step.py:1-23](file://tasks/demo_panel_review/flow/1_draft/step.py#L1-L23)

## variants 两条执行口径

### task.yaml 中 variants 的结构

`task.yaml` 中定义了两种变体：`strict` 与 `loose`。每个条目都可以覆盖默认派生关系：

| 键 | 含义 | strict 取值 | loose 取值 |
|---|---|---|---|
| `label` | 前端与报告中显示的名称 | 严口径 | 松口径 |
| `tool_dir` | 相对任务包的口径目录 | `panel_strict` | `panel_loose` |
| `description` | 额外说明 | 硬约束必须全过、质量分门槛更高 | 允许带 NG 放行，用于看同一份方案的两个结论 |

`task.yaml` 明确说明了三个默认派生规则：

1. 变体条目 id 默认形如“本体 id + 下划线 + 键名”，所以 `task.yaml` 里的 `strict` 会生成 `demo_panel_review_strict`。
2. `workdir` 默认形如“本体 id + `_work`”，严格变体对应 `demo_panel_review_strict_work`，松口径对应 `demo_panel_review_loose_work`。
3. `tool_dir` 是相对任务包目录的口径目录，运行时由框架绑定到 `env.tool_dir`。

也就是说，一条流程会产生三张可见注册条目：**本体** `demo_panel_review`、**严口径** `demo_panel_review_strict`、**松口径** `demo_panel_review_loose`。

**本节来源**
- [task.yaml:19-36](file://tasks/demo_panel_review/task.yaml#L19-L36)
- [test_example_panel_review.py:85-101](file://tests/test_example_panel_review.py#L85-L101)

### workdir 差异如何影响 outputs 落盘位置

变体的 `workdir` 决定这个口径的数据与工作目录。第 3 步写入输出的路径来自 `io.outputs_dir()`，再由框架放入当前工作目录下的 `outputs`；因此：

- 本体口径落在本体 `workdir` 的 `outputs/review.md`。
- `demo_panel_review_strict_work` 中的运行产出一份独立的 `review.md`。
- `demo_panel_review_loose_work` 中的运行产出另一份独立报告。

这意味着同一份评审数据可以并行落到不同 `workdir` 下，不会互相覆盖，这也是“同一次运行、两个结论”可观察的基础。

**本节来源**
- [task.yaml:29-36](file://tasks/demo_panel_review/task.yaml#L29-L36)
- [flow/3_publish/step.py:54-68](file://tasks/demo_panel_review/flow/3_publish/step.py#L54-L68)
- [test_example_panel_review.py:85-101](file://tests/test_example_panel_review.py#L85-L101)

## collab 协作流程与角色职责

### roles 与 producer 角色

协作者通过 `collab.roles[]` 声明。本任务的三个角色分别是：

| 角色 | 职责 |
|---|---|
| 主笔 | 负责修改并最终提交新版本顺序；其提交构成 `payloads`，参与排名并可能进入下一轮输入 |
| 安全评审 | 关注站点重复、漏站、不认识的站点等安全性与完整性问题 |
| 成本评审 | 关注换乘代价、远路等问题 |

其中 `deliverable_role` 指向“主笔”。这决定了框架只把主笔的提交作为下一轮的方案主体，而其他角色的“通过/不过 + 意见”进 transcript，供主笔参考但不直接参与排名。

**本节来源**
- [test_example_panel_review.py:71-83](file://tests/test_example_panel_review.py#L71-L83)
- [test_example_panel_review.py:112-139](file://tests/test_example_panel_review.py#L112-L139)

### 三方消息流转

```mermaid
sequenceDiagram
    participant Env as "环境"
    participant Writer as "主笔"
    participant Safety as "安全评审"
    participant Cost as "成本评审"
    participant Gate as "gate.py"

    Env->>Writer: 第 1 轮目标
    Writer-->>Env: 版本 A
    Env->>Safety: 安全评审
    Env->>Cost: 成本评审
    Safety-->>Env: 通过或不过 + 意见
    Cost-->>Env: 通过或不过 + 意见
    Env->>Gate: score(版本 A)
    Gate-->>Env: hard_ok / quality / violations
    Env->>Writer: 第 2 轮目标（含前一轮反馈）
    Writer-->>Env: 版本 B
    Gate->>Gate: 比较版本 A 与版本 B
    Gate-->>Env: 是否继续或停机
```

**图表来源**
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)
- [test_example_panel_review.py:112-181](file://tests/test_example_panel_review.py#L112-L181)

### 提交工具的角色分工

- **submit 工具**：由框架根据角色生成，例如“主笔”的提交工具名为“主笔_submit”。
- **主笔**：每轮开头触发一轮完整回合，并提交新版本顺序。
- **评审角色**：他们的提交不参与排名，只记录在 transcript 中，成为下一轮的主笔提示材料。
- **评分者**：不是模型角色，而是 `gate.score`；这是把“收敛”交给代码的关键设计。

**本节来源**
- [test_example_panel_review.py:79-83](file://tests/test_example_panel_review.py#L79-L83)
- [test_example_panel_review.py:112-139](file://tests/test_example_panel_review.py#L112-L139)

## 收敛语义：stop、max_no_improvement、到顶与哑火

### score、stop 与 gate 的三个用途

`gate.score(payload)` 返回 `ScoreCard`，框架用它做三件事：

1. **排名**：以 `(hard_ok, quality, -违规条数)` 比较，选出最佳版本。
2. **改进检测**：与上一版比较，累计连续无改进轮数。
3. **反馈**：将卡片喂给下一轮，让模型按事实改。

`gate.stop(state)` 是可选钩子。如果返回非空字符串，则框架立即停机并把该字符串记入 `panel["stop_reason"]`；返回空串表示按常规停止条件继续。

**本节来源**
- [flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)

### stop 与 max_no_improvement 的区别

| 维度 | `stop` 钩子 | `max_no_improvement` |
|---|---|---|
| 触发依据 | 达到业务认为“足够好”的状态 | 连续若干轮没有任何版本进步 |
| 触发方向 | “到顶”式早停 | “没进展”式耗尽 |
| 典型理由 | `good_enough` | `rounds_exhausted` 或 `no_improvement(N)` |
| 是否能提前结束 | 能提前结束，不必用完 `rounds` | 不能提前，只在累积到阈值时才停 |

`stop` 表达的是“已经够好了”，而 `max_no_improvement` 表达的是“还在原地转圈”。两者并不互斥：先到“够好”就早停；否则用 `max_no_improvement` 防止一直转下去。

**本节来源**
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)
- [test_example_panel_review.py:103-139](file://tests/test_example_panel_review.py#L103-L139)

### “到顶”与“哑火”如何区分

两类停机的关键区别在 `best_card.hard_ok` 与 `stop_reason` 的语义组合：

- **到顶**：主笔交出了 `hard_ok=True` 且 `quality >= GOOD_ENOUGH` 的版本，`stop("good_enough")` 提前结束。
- **哑火**：多个轮次提交的方案没有更优版本，框架记录 `no_improvement(N)`，并且 `best_card.hard_ok` 很可能为 `False`。

测试中明确要求：当两轮都只提交相同的漏站方案时，`stop_reason` 必须以 `no_improvement` 开头，而不能被误记为已收敛。

**本节来源**
- [test_example_panel_review.py:141-181](file://tests/test_example_panel_review.py#L141-L181)
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)

### 多角色互馈的消息流转

第 1 轮主笔先提交一个合规但非最优的方案。随后两个评审分别评价：

- 安全评审检查站点是否重复、是否漏站、是否存在未识别站点。
- 成本评审检查换乘代价和远路。
- 两方的“通过/不过 + 意见”进入 transcript。
- 下一轮主笔基于前一轮 transcript 重新提交，再次进入闸门评分。

测试中模拟了这种“第 1 轮退、第 2 轮到位”的路径，并断言第 2 轮即触发 `good_enough`。

**本节来源**
- [test_example_panel_review.py:112-139](file://tests/test_example_panel_review.py#L112-L139)
- [flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)

## 两份 rule 的对比说明

### rule.py 的契约

两个目录下的 rule 都导出同名字典 `PUBLISH`。第 3 步通过 `_load_rule(env)` 按 `env.tool_dir` 动态导入，并读取其中的两个字段：

| 字段 | 含义 | strict 取值 | loose 取值 |
|---|---|---|---|
| `label` | 报告与输出中标注的口径名称 | 严口径 | 松口径 |
| `min_quality` | 最低质量分门槛 | 85 | 55 |
| `require_all_hard` | 是否需要全部硬约束通过 | True | False |

**本节来源**
- [flow/3_publish/step.py:60-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L60-L88)
- [panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loace/rule.py#L1-L13)

### 同一份流程为何能产出不同结论

第 3 步不比较原始评审内容，也不比较历史 transcript，而是基于三份输入判定：

1. 来自 `panel["best_card"]` 的 `quality` 与 `hard_ok`。
2. 从 `panel["best"]["顺序"]` 重新计算代价与硬约束。
3. 当前口径 `PUBLISH` 中的放行规则。

判定过程是：

```mermaid
flowchart TD
    Start(["开始"]) --> Load["读取 panel 与 best_card"]
    Load --> Calc["重算顺序代价与硬约束"]
    Calc --> Rule["从 tool_dir 加载 rule.PUBLISH"]
    Rule --> HardCheck{"require_all_hard 且存在硬约束?"}
    HardCheck -->|是| AddHard["加入硬约束违规原因"]
    HardCheck -->|否| QualityCheck
    AddHard --> QualityCheck{"quality < min_quality ?"}
    QualityCheck -->|是| AddQuality["加入质量分不足原因"]
    QualityCheck -->|否| Decide{"有任一原因?"}
    AddQuality --> Decide
    Decide -->|是| Reject["不放行"]
    Decide -->|否| Accept["放行"]
    Accept --> Write["写入 review.md"]
    Reject --> Write
```

**图表来源**
- [flow/3_publish/step.py:33-78](file://tasks/demo_panel_review/flow/3_publish/step.py#L33-L78)

### 为什么 rule 不在 flow.yaml 里

文档风格很明确：`flow/` 放流程和协作协议，`panel_strict/` 与 `panel_loose/` 只放放行阈值。这样两份变体之间唯一的差异就是 `tool_dir` 指向的两行数字，而不是复制两份几乎相同的任务包。

真实场景上，“方案评审通道”通常对应严口径，“应急放行通道”通常对应松口径，同一份审查结果可以同时走两条通道。

**本节来源**
- [panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loose/rule.py#L1-L13)
- [flow/3_publish/step.py:1-26](file://tasks/demo_panel_review/flow/3_publish/step.py#L1-L26)

## gate 闸门逻辑

### 分数卡的组成

`gate.score` 只接受当前轮次的 payload，然后：

1. 提取顺序。
2. 调用 `_shared/plan.hard_problems` 得到硬约束违规。
3. 调用 `_shared/plan.trip_cost` 得到换乘总代价。
4. 计算质量分为 `max(0, 100 - cost)`。
5. 构建 `ScoreCard(hard_ok=not bad, quality=..., hard_violations=bad, metrics=...)`。

注意：评测者的“通过/不过 + 意见”不进这里，只有顺序这一客观结构才计算分数。

**本节来源**
- [flow/2_panel/gate.py:24-41](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L41)
- [flow/_shared/plan.py:1-53](file://tasks/demo_panel_review/flow/_shared/plan.py#L1-L53)

### 收敛判据的分层

```mermaid
flowchart TD
    Entry(["score(payload)"]) --> Extract["提取 order"]
    Extract --> Problems["hard_problems(order)"]
    Problems --> Cost["trip_cost(order)"]
    Cost --> Quality["quality = 100 - cost"]
    Quality --> Card["构造 ScoreCard"]
    Card --> NextRound["交给 collab 框架参与排名和比较"]

    Frame(["collab 每轮结束"]) --> CheckStop{"stop(state) 返回非空?"}
    CheckStop -->|是| StopEarly["record stop_reason 并结束"]
    CheckStop -->|否| Compare["比较本轮最佳与上一轮"]
    Compare --> Improved{"有改进?"}
    Improved -->|是| ClearCounter["清零 no_improvement 计数"]
    Improved -->|否| IncCounter["增加 no_improvement 计数"]
    ClearCounter --> Exhausted{"到达 rounds 上限或 max_no_improvement ?"}
    IncCounter --> Exhausted
    Exhausted -->|是| Done(["完成"])
    Exhausted -->|否| NextRound
```

**图表来源**
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)

### 到顶与无改进的统一视图

`gate.py` 中 `GOOD_ENOUGH` 是 85 分。对于“码头→泵站→变电”这条初稿路线，代价来自计划函数计算的数值；而“泵站→变电→码头”是穷举得到的最优顺序，质量分更高。因此测试路径中：

- 第 1 轮：主笔交初稿，质量不够，也不满足早停。
- 第 2 轮：主笔交最优顺序，硬约束全过且质量分达到门槛，`stop("good_enough")`。
- 若始终无法修复漏站或重复问题，则累计无改进轮数后停下，并用 `no_improvement` 前缀说明。

**本节来源**
- [flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)
- [flow/_shared/plan.py:36-53](file://tasks/demo_panel_review/flow/_shared/plan.py#L36-L53)

## 共享逻辑与 plan.py

`plan.py` 是任务中唯一真值。它定义：

- 站点集合：泵站、变电、码头。
- 对称换乘代价表，且故意让“泵站↔码头”代价很高，使顺序有意义。
- 缺失路段使用惩罚代价，避免静默给出假高分。
- `leg(a, b)` 支持双向查找。
- `trip_cost(order)` 计算整条顺序的总代价。
- `hard_problems(order)` 返回不能放行的理由列表。
- `best_order()` 用穷举找出理论最优顺序。

`1_draft/step.py`、`2_panel/gate.py`、`3_publish/step.py` 都通过 `load_sibling(__file__, "../_shared/plan.py")` 加载同一模块，而不是各自实现代价或站名。

**本节来源**
- [flow/_shared/plan.py:1-53](file://tasks/demo_panel_review/flow/_shared/plan.py#L1-L53)
- [flow/1_draft/step.py:19-23](file://tasks/demo_panel_review/flow/1_draft/step.py#L19-L23)
- [flow/2_panel/gate.py:21-23](file://tasks/demo_panel_review/flow/2_panel/gate.py#L21-L23)
- [flow/3_publish/step.py:25-27](file://tasks/demo_panel_review/flow/3_publish/step.py#L25-L27)

### load_sibling 在不同口径间的作用

需要区分两个层面的“共享”：

| 层面 | 共享方式 | 效果 |
|---|---|---|
| 流程内部 | `load_sibling("../_shared/plan.py")` | 初稿、闸门、发布三者用同一份站名与代价定义 |
| 变体之间 | `tool_dir` + `importlib.util.spec_from_file_location` | 两个变体复用 `_publish_step.run`，仅替换 `PUBLISH` |

特别注意：rule 没有被 `plan.py` 引入；它是被运行时按 `env.tool_dir` 动态发现。因此“共享逻辑”在这里更接近“同一份步骤代码 + 不同配置模块”的模式。

**本节来源**
- [flow/3_publish/step.py:60-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L60-L88)
- [flow/_shared/plan.py:1-53](file://tasks/demo_panel_review/flow/_shared/plan.py#L1-L53)

## 两条口径的运行结果对比

### 共同部分

| 项目 | 表现 |
|---|---|
| 初稿 | 都是“码头→泵站→变电”，代价高但没有违反硬约束 |
| 评审团 | 都按同一份闸门规则打分，最多按 `rounds` 或 `max_no_improvement` 停止 |
| `panel.payloads` | 只包含主笔各轮提交 |
| `panel.transcript` | 包含所有角色各轮发言 |
| `review.md` | 两个变体会写出各自的报告 |

**本节来源**
- [test_example_panel_review.py:103-139](file://tests/test_example_panel_review.py#L103-L139)
- [flow/3_publish/step.py:27-68](file://tasks/demo_panel_review/flow/3_publish/step.py#L27-L68)

### 差异部分

| 口径 | 标签 | `min_quality` | `require_all_hard` | 典型结论 |
|---|---|---|---|---|
| 严口径 | 严口径 | 85 | 全过 | 高质量且硬约束全过时放行；否则不放行，原因包含质量分不足或硬约束违规 |
| 松口径 | 松口径 | 55 | 可放行 | 低门槛或允许带 NG 放行；不放行时仍逐条列出问题 |
| 本体 | 默认口径 | 70 | 全过 | 未指定变体时的后备策略 |

测试验证了最关键的差异语义：同一份评审结果，严口径不放行、松口径放行。

**本节来源**
- [panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loose/rule.py#L1-L13)
- [test_example_panel_review.py:183-200](file://tests/test_example_panel_review.py#L183-L200)

### 报告内容的关键读数

`review.md` 应能回答以下问题：

| 问题 | 数据来源 |
|---|---|
| 这次用的是哪口？ | `rule["label"]` 和 `variant` |
| 最终顺序是什么？ | `best["顺序"]` |
| 代价和质量分是多少？ | 重新计算并写回 report |
| 硬约束是否全过？ | `hard_ok` 与 `best_card.hard_violations` |
| 为什么停了？ | `panel["stop_reason"]` |
| 每轮谁说了什么？ | `panel["transcript"]` |
| 不放行原因是什么？ | `publish.reasons` |

**本节来源**
- [flow/3_publish/step.py:47-78](file://tasks/demo_panel_review/flow/3_publish/step.py#L47-L78)

## 常见失败原因与调试手段

### 故障一：角色 system 为空

**现象**

- 每个角色的 instruction 缺少目标描述。
- 评审只说空话或不提具体改动点。
- 测试中会断言 instruction 是否真的给出了角色目标。

**排查思路**

1. 确认 `collab.instruction` 钩子是否被解析为可调对象。
2. 确认 `collab.producer()` 正确返回“主笔”作为交付角色。
3. 检查自定义 instruction 是否在 `collab` 配置中被接入。
4. 在 `run_node` 替身中打印指令是否含有目标关键词，因为测试正是通过这些关键词判断角色是否拿到任务目标。

**本节来源**
- [test_example_panel_review.py:71-83](file://tests/test_example_panel_review.py#L71-L83)
- [test_example_panel_review.py:112-139](file://tests/test_example_panel_review.py#L112-L139)

### 故障二：tools 未解析

**现象**

- 角色提交工具不存在。
- “主笔_submit”这类名字找不到。
- 角色无法正常提交新版顺序。

**排查思路**

1. 框架会根据 `collab.roles` 生成提交工具。
2. 第一个角色的提交工具应为“主笔_submit”。
3. 可通过 `collab._submit_tool(roles[0])` 定位生成名称，再用 `assert` 断言工具名是否符合约定。
4. 如果覆盖了 `submit_name`，必须确保命名约定仍然一致。

**本节来源**
- [test_example_panel_review.py:79-83](file://tests/test_example_panel_review.py#L79-L83)

### 故障三：convergence 一直不满足

**现象**

- 一直在循环。
- 或者停在“哑火”而非“到顶”。
- `stop_reason` 与预期不一致。

**排查思路**

| 情况 | 原因 | 解决方式 |
|---|---|---|
| 始终 `no_improvement` | 主笔反复提交相同或更差的顺序 | 调整主笔指令、检查 transcript 是否真正传递评审意见 |
| 从未触发 `good_enough` | 质量分或 `hard_ok` 达不到 `stop` 条件 | 检查 `GOOD_ENOUGH`、`min_quality` 与代价表是否一致 |
| `best_card` 的 `hard_ok` 与 `stop_reason` 冲突 | 把“到顶”和“哑火”混在一起判断 | 先读 `best_card.hard_ok`，再读 `stop_reason` |
| 变量作用域污染 | 多次复用同一个 `panel` 或 `best_card` | 使用测试中提供的 sandbox 与 `FakeCtx`，保证输出目录隔离 |

**本节来源**
- [flow/2_panel/gate.py:24-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L24-L48)
- [test_example_panel_review.py:141-181](file://tests/test_example_panel_review.py#L141-L181)

### 故障四：variants 没有生效

**现象**

- `registry` 中没有 `demo_panel_review_strict` 或 `demo_panel_review_loose`。
- `variant` 为空。
- `tool_dir` 没指向 `panel_strict` 或 `panel_loose`。

**排查思路**

1. 确保调用了 `registry.discover()`。
2. 断言可见 id 包含本体与两个变体。
3. 检查 `strict["variant"]`、`strict["variant_of"]` 是否正确。
4. 确认两个变体的 `workdir` 不同。
5. 确认 `tool_dir` 末尾确实是 `panel_strict` 或 `panel_loose`。

**本节来源**
- [test_example_panel_review.py:85-101](file://tests/test_example_panel_review.py#L85-L101)

### 故障五：rule 缺失导致静默降级

**现象**

- 选了严口径，实际却按默认口径运行。
- 报告中的质量分不符合预期。
- 错误没有出现在容易搜索的位置。

**设计意图与排查重点**

`_load_rule` 显式要求：如果 `variants.tool_dir` 指向的目录里没有 `rule.py`，就抛出可读的错误，而不是静默回落到默认口径。调试时应优先检查：

1. `task.yaml` 中 `tool_dir` 是否拼对。
2. `tool_dir` 是否确实指向一个文件夹。
3. 该目录下是否有 `rule.py`。
4. 该 module 是否导出了 `PUBLISH`。
5. 报告中 `variant=` 字段是否与预期变体一致。

**本节来源**
- [flow/3_publish/step.py:60-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L60-L88)
- [test_example_panel_review.py:183-200](file://tests/test_example_panel_review.py#L183-L200)

### 建议的调试清单

1. 先跑单测，再手动运行；单测是“收敛契约”的第一道防线。
2. 打印 `panel["stop_reason"]`，把它当作“到顶还是哑火”的首要信号。
3. 打印 `panel["best_card"].hard_ok`、`.quality`、`.hard_violations`。
4. 打印 `publish.rule`、`publish.variant`、`publish.ok` 和 `reasons`。
5. 打开 `outputs/review.md`，用它的“每轮提交”反查交互链。
6. 如果怀疑变体错配，先看 `tool_dir` 是否指向预期目录，再看 `rule.PUBLISH["label"]`。
7. 如果怀疑 collab 配置，先看 `collab.roles`、`collab.producer()`、`collab.writes` 和 `collab.gate`、`collab.stop` 是否为可调用对象。

**本节来源**
- [test_example_panel_review.py:103-200](file://tests/test_example_panel_review.py#L103-L200)
- [flow/3_publish/step.py:27-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L27-L88)

## 结论

`demo_panel_review` 的价值在于把四条容易“认识 schema 但跑起来没反应”的设计放到一起验证：

- `variants:` 把“流程一份、规则多条”变成可注册的可见任务。
- `collab.roles`、`producer`、`writes`、`gives` 把“谁是交付者”和“输出键名”变成显式契约。
- `gate.score` 与 `gate.stop` 把“怎么算好”和“什么时候停”拆开。
- `panel_strict/rule.py` 与 `panel_loose/rule.py` 把“评审流程”与“放行门槛”解耦。

最需要注意的语义有三处：

1. 只有 `deliverable_role` 的提交进入 `payloads`，其他角色进入 transcript。
2. `stop("good_enough")` 是“到顶早停”，`no_improvement(N)` 是“哑火耗尽”，两者必须由 `best_card.hard_ok` 与 `stop_reason` 一起判断。
3. `variants` 如果只改 name 而不改结论，就等于装饰；本示例要求同一份评审结果在严口径与松口径下产生不同放行结论。

**本节来源**
- [task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)
- [flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)
- [flow/3_publish/step.py:1-88](file://tasks/demo_panel_review/flow/3_publish/step.py#L1-L88)
- [test_example_panel_review.py:1-200](file://tests/test_example_panel_review.py#L1-L200)