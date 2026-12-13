## 1. 采用的方式
仓库没有引入 pydantic、pydantic-ai 等框架级的异常库，也没有统一的 `errors/` 包。错误处理靠**自建 Python 异常类 + FastAPI `HTTPException`** 两条通道：

- **内核层（framework/kernel）**：定义 `KernelError` 基类及其语义化子类，作为工作流执行期所有“可预期失败”的统一根。
- **应用层 / API 边界（agent_api.py、server.py）**：通过显式 `raise HTTPException(status_code, detail)` 将内部状态转换为 HTTP 响应；调用方用 `except HTTPException as e:` 读取 `e.status_code` / `e.detail`。
- **外部 Agent 侧**：单独定义领域异常，用于跨进程 / MCP 传递结构化错误结果。

## 2. 关键文件与类型

| 文件 | 内容 |
|---|---|
| `framework/kernel/spec.py` | 定义 `KernelError`、`StepInputMissing`、`StepFailed`、`SkillNotFound`、`VariantError`（见 `spec.py:54~70`） |
| `framework/kernel/engine.py` | 步骤执行中心；把底层报错包装为 `StepFailed`，对 `optional` / `default` 做降级分支（见 `engine.py:360~440`） |
| `framework/kernel/flow_yaml.py` | flow.yaml 校验阶段集中 `raise KernelError(...)`（约 20 处） |
| `framework/kernel/flow_schema.py` | Schema 校验阶段集中 `raise KernelError(...)`（约 30 处） |
| `framework/kernel/context.py` | io 登记阶段的产物品名校验 `raise KernelError(...)` |
| `framework/kernel/refs.py` | 引用解析失败统一 `raise KernelError(...)` |
| `framework/kernel/skills.py` | `SkillNotFound(KernelError)` 抛出点 |
| `action_agent.py` | `UserStopException(Exception)` 表示用户主动终止生成 |
| `zwcad_bridge.py` | `ZwcadError(Exception(message, code="error", hint))` + `to_result()` 序列化策略 |
| `agent_api.py` | 对外暴露的 REST/SSE 门面；捕获上游异常并转为 `HTTPException`（`502/409/413/415/403/401/404` 等） |
| `server.py` | FastAPI 主服务入口；大量参数校验直接 `raise HTTPException`，是认证码 `请先输入准许 ID` 的主要来源 |
| `framework/api.py` | framework 对外公开接口入口（测试中引用） |

## 3. 架构与设计约定

### 3.1 三层错误分层
1. **内核层 `KernelError` 体系**（`framework/kernel/spec.py` 中注释明确说明：“内核层的所有可预期错误都从这里派生，消息必须是人话（能直接播给用户看）”）。
   - `StepInputMissing`：某一步声明的输入没拿到，消息需点名缺哪个键。
   - `StepFailed`：步骤执行失败且策略为 raise；消息带原始异常类型。
   - `SkillNotFound`：技能文件找不到，需列出搜索过的路径。
   - `VariantError`：变体声明不合法（重名、缺 workdir、id 撞车）。
2. **执行引擎兜底**（`framework/kernel/engine.py`）：当某个 step 抛出 `StepFailed` 时，先检查 `step.default` → `step.optional` → 再向上抛出，因此上层只需捕获 `StepFailed` 即可判断“业务步骤失败了”。同时 `_register_deliverables` / `_require_declared` 会把产物缺失也包装成 `StepFailed`（`engine.py:410~440`），让“声明即契约”成为不变量。
3. **API 边界转码**：`agent_api.py` 中的回环调用封装对 `urllib.error.HTTPError` 和任意 `Exception` 分别给出 `502 "上游拒绝" / 502 `type(e).__name__` 两类响应；上传、下载、任务查询、会话管理等接口则针对每个具体场景 `raise HTTPException(4xx|4xx, ...)`。`server.py` 里大量的 `请先输入准许 ID` 也是这种就地构造的 HTTP 错误。

### 3.2 领域特化异常
- `UserStopException`（`action_agent.py:73`）：用户中止生成流程时使用，调用方 catch 后返回“已停止”，不影响正常错误归类。
- `ZwcadError`（`zwcad_bridge.py:63`）：ZWCAD COM/DXF 操作的专用异常，携带 `code` 与 `hint`，并通过 `to_result()` 输出 `{status:"error", code, message[, hint]}` 字典，供前端/Agent 读懂并做降级。

### 3.3 传播路径总结
```text
flow.yaml 校验 ─→ KernelError ─┐
spec.validate ─→ KernelError    ├─ 被 framework 调用方吞掉或透传
io/ref/skill 加载 ─→ KernelError ┘
step.run() 抛错          ─→ engine 包装为 StepFailed ─→ 上层根据 optional/default 决定继续/抛出
上游 HTTP 失败           ─→ agent_api 转 HTTPException 502
参数校验 / 认证失败     ─→ server.py / agent_api.py 抛 HTTPException 4xx
用户请求停止            ─→ UserStopException
ZWCAD 侧失败            ─→ ZwcadError.to_result()
```

## 4. 观察到的约定与约束

- **内核异常消息即人话**：`KernelError` 类的 docstring 明确要求消息是“能直接播给用户看的自然语言”，禁止只写“没有”这类空信息（`spec.py:54-58`）。
- **`StepFailed` 是唯一需要关注的业务失败信号**：引擎在 `step.default` 有值时落兜底值、`step.optional` 时仅打日志继续流水线，否则才 `raise StepFailed`（`engine.py:410~430`）。调用方应优先 catch `StepFailed` 而不是裸 `except Exception`。
- **API 层统一使用 FastAPI `HTTPException`**：仓库中没有自定义全局 `exception_handler` 注册；错误到 HTTP 的转换是**散落在各 endpoint 内部的 `raise HTTPException(...)`**，由 FastAPI 自身完成。所有 HTTP 错误响应体都是字符串 `detail`，客户端需按 `e.status_code` 判断语义。
- **上游/外部失败一律收敛为 HTTP**：`agent_api.py` 中对上游服务的调用采用 `try/except urllib.error.HTTPError` + 兜底 `except Exception`，并把异常类型名字拼入响应体（`502 "回环调用 ... 失败: {type(e).__name__}: {e}"`）。
- **ZWCAD 侧错误走结构化结果**：`ZwcadError` 提供 `code` + `hint` + `to_result()` 三件套，供非 HTTP 通道（子进程 MCP、桥接）传递错误上下文，避免把堆栈文本到处串。
- **停止信号独立于错误**：`UserStopException` 专门表达“用户取消”，与业务错误严格区分，调用方单独 catch。
- **广泛使用 `except Exception: pass` 的防御性写法**：在清单解析、配置读取、文件 IO 等处常见 `# noqa: BLE001 except Exception:` 配合 `pass`，意图是单个失败不阻塞整体流程（例如清单、配置损坏时视为“未配置”或“无条目”）。这属于设计上的**静默降级**，不是遗漏，而是明确取舍——详见 `agent_api.py` 多处注释“配置坏了就退回下一级来源/读不动就当没有”。