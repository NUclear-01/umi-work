## 1. 当前使用的构建体系

本仓库**没有** Makefile、`Dockerfile`、Shell 构建脚本、`.github/workflows`、`setup.py`、`pyproject.toml`。整个项目的编译 / 打包 / 分发由以下方式构成：

- **依赖声明**：根目录 `requirements.txt`。
- **运行装配**：直接用 Python 解释器 + 标准库启动，通过 `server.py`（FastAPI）和框架层的 `framework/api.py` 门面加载任务与工作流；无需编译期产物。
- **测试**：pytest 风格脚本，按文件名直接由 Python 执行（见 `README.md` 说明的 `<python> -X utf8 tests/test_xxx.py` 模式）。
- **制品清单生成**：位于 `devtools/` 的一组只读分析脚本（如 `stub_inventory.py`、`make_handoff.py`、`frontend_inventory.py`），产出文档 / JSON 清单。
- **环境区分**：靠 `settings.json`（模板）+ `settings.local.json`（本地覆盖，不入库）以及 `.env` 文件划分配置，不做环境变量注入式 CI 构建。

结论：**这是一个「零构建」项目**——源码即制品，安装即部署，没有发布流水线或容器化步骤。

## 2. 关键文件

| 文件 | 作用 |
|---|---|
| `requirements.txt` | 声明服务栈必需包（fastapi、starlette、uvicorn、pydantic、PyYAML、httpx、openai、langchain-core、langchain-openai、langgraph、mcp、typing_extensions、ezdxf）及可选能力（Pillow、lancedb/pyarrow、langchain-mcp-adapters）、CAD 栈（pythonocc-core via conda-forge、shapely、rtree、numpy）、ZWCAD COM 桥（comtypes / pywin32）。注释中以“不装则降级，服务照常”的形式给出按需扩展说明。 |
| `README.md` | 唯一入口级说明，包含依赖表（服务栈 / CAD 栈 / COM 桥三行）、测试命令、任务注册契约、配置方式、子进程作业对象行为等“运行时约定”。 |
| `.gitignore` | 列出所有忽略规则：`__pycache__`、`*.egg-info`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache`、`.*_work/`、`outputs/*`、`uploads/*`、`user_history/*`、`params_*.json`、`work/trials.json`、日志 / 临时文件，以及本地配置 `settings.local.json`、`agent_tokens.json`、`.env` 系列，还有由 `devtools/make_handoff.py` 生成的 `HANDOFF.local.md`。 |
| `settings.json` | 模板配置（进库），含 `python_occ` 解释器槽位。 |
| `settings.local.json.example` / `agent_tokens.json.example` | 本地覆盖件模板（不进库）。 |
| `docs/stub-inventory.json`、`docs/static-inventory.json` | 由 `devtools/` 静态分析生成的清单，明确标注“不要手改”。 |
| `devtools/make_handoff.py` | 从 `AGENT_HANDOFF.md` 模板生成含凭据的交接文件 `HANDOFF.local.md`（已 gitignore）。 |
| `devtools/frontend_inventory.py`、`devtools/frontend_slice.py`、`devtools/verify_task.py`、`devtools/lint_names.py` | 前端资产检查、任务自检与命名 lint。 |
| `framework/pyenv.py` | 决定 CAD 用哪个 Python 解释器，优先级：`settings.json.python_occ` → 环境变量 `CADAGENT_PYTHON` → 服务自身解释器。worker 与工具链命令行面板都走它解析出的路径。 |
| `tests/` | 25 个可独立执行的测试脚本（pytest 样式但可直接以 `-X utf8` 单跑）。 |

## 3. 架构与约定

### 依赖分层（requirements.txt 内部结构即约束）
- **必装段**：首段 13 个包是后端 + 任务链 + 对话 agent + 外部 agent 接入层的最小集合。
- **可选段**：以注释块组织，每个能力一个功能点，均写明“不装则降级，服务照常”——这是该仓库对“可选依赖”的唯一表达形式，而非通过 `[extras]` 或构建时切分支。
- **平台专属段**：CAD 栈要求 conda-forge 源（PyPI 无 pythonocc-core）；COM 桥仅 Windows 可用（只有 `zwcad_bridge.py` 用到，探测优先 pywin32 后回退 comtypes）。

### 版本与发布策略
- **版本号不在仓库内管理**：没有 `setup.cfg`、`pyproject.toml`、CHANGELOG，也没有打 tag/release 的描述性流程。
- **工件形态**：源码包即交付物。安装方式是 `pip install -r requirements.txt`，运行方式是执行 `server.py` 或单个测试文件。
- **生成品一律忽略**：`output/**`、`*_work/`、`params_*.json`、`work/trials.json`、所有 `*.log` / `*.tmp` / `*.bak` / `*.orig` / `*.rej` 都在 `.gitignore` 中；需要进库的清单放在 `docs/` 下（`stub-inventory.json`、`static-inventory.json`），且被明确标记为自动生成。

### 配置与密钥分离
- 模板（`settings.json`、`settings.local.json.example`、`agent_tokens.json.example`、`AGENT_HANDOFF.md`）进库。
- 实际值（`settings.local.json`、`agent_tokens.json`、`.env*`、`HANDOFF.local.md`）**永不入库**，由 `.gitignore` 强制。
- 外部 agent 的两把 token 属机密，缺省关闭整层接入；主服务仍可启动。

### 测试约定
- 每个 `tests/test_*.py` 都可独立执行（`<python> -X utf8 tests/test_xxx.py`），末行打印 `N failed`。
- 测试要求“零网络”，夹具在 `tests/fixtures/`；无 langchain 系时相关测试会跳过。
- `tests/` 本身不被忽略，但 `_support.py`、`_tmp/` 等辅助内容受 `.gitignore` 控制。

### 任务发现与注册契约
- 唯一的注册约定：`framework/registry.py::discover()` 扫描 `tasks/` 下一级目录，找到 `task.yaml` 就注册；`__` 前缀跳过（模板不落列表）；单个包加载失败只记录到 `registry.LOAD_ERRORS`，不影响其余任务。
- `skills/` 下 `drawing.md`、`task_mcp.md` 作为技能提示；`nouns/Geometry.md` 提供名词表。

### 环境解析（pyenv 机制）
`framework/pyenv.py` 维护解释器候选集合与 `state()` / `candidates()` / `probe()` 接口，由 worker 启动、toolchain CLI 面板消费。服务侧未暴露这些接口的 HTTP 路由（README 中明确列为未完成项），因此换解释器需手动编辑 `settings.json`。

## 4. 约束与规则（来源均为仓库内的代码/文档/gitignore）

1. **不允许新增构建系统类型**：仓库中不存在 Makefile / Dockerfile / shell 构建脚本 / GitHub Actions / setup.py / pyproject.toml；新增依赖只应追加到 `requirements.txt`，并以注释标明是否可选。
2. **可选项必须采用“默认禁用 + 导入时降级”的模式**：README 与 requirements.txt 中每一项可选能力都写明“不装则降级，服务照常”，实现上通过 try/except 或能力探测（如 `memory_store` 降级为不可用、图片缩略图输入降级）保证服务可启动。
3. **敏感文件禁止入库**：`.gitignore` 显式列出 `settings.local.json`、`agent_tokens.json`、`.env`、`.env.*`、`HANDOFF.local.md`；README 也重复强调 agent token 为活凭绝不可进版仓。
4. **生成品不得手工维护**：`docs/stub-inventory.json`、`docs/static-inventory.json` 均标注“由 `devtools/stub_inventory.py` 重生成，不要手改”。
5. **任务注册只能遵循 discovered-by-task.yaml 约定**：README 明确指出 `task.yaml` 是任务注册的“唯一契约”，新建任务只需放置对应目录并在 `flow/<n>_x/` 中写步骤；新增 `task.yaml` 后即被自动注册。
6. **依赖方向硬约束**：`tasks/` 与 `framework/` 物理分离，依赖只允许 `tasks → framework`；框架不引用具体任务名。
7. **CAD 解释器选择固定三段优先级**：`settings.json.python_occ` > 环境变量 `CADAGENT_PYTHON` > 服务自身解释器，worker 与 toolchain 命令行统一使用它。
8. **测试粒度**：单测按文件独立运行，`-X utf8` 参数为 README 推荐的调用方式；没有统一的 `test` / `build` / `deploy` 脚本入口。

## 5. 小结

UMI Work 的构建系统在仓库层面可以概括为：**requirements.txt + Python 解释器 + 运行时自发现**。项目刻意保持“零构建脚本”的极简形态，所有“构建期行为”都退化为一次性 Python 脚本（`devtools/*`）与 pytest，所有环境差异通过 `settings.json` / `.env` / 环境变量三个维度解决，并通过 `.gitignore` 将运行时产物流入与本地密钥隔离开。这个设计使项目在 Windows 机器上能直接 `pip install -r requirements.txt && python server.py` 即可运行，代价是不存在跨平台自动化发布、Docker 镜像或 CI 触发流水线。