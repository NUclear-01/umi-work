## 1. 使用的系统/方案

- **包管理器**：仅使用 `pip`，无 `poetry`、`setuptools`、`pyproject.toml`、`Pipfile`、`uv`；`pythonocc-core` 通过 conda-forge 单独安装。
- **依赖清单**：单文件集中声明 —— 根目录的 `requirements.txt`。
- **版本约束策略**：**全部未锁版本**（例如 `fastapi`、`uvicorn`、`langgraph`、`langchain-openai`），没有生成 `.txt.lock` 或 `pip freeze` 产物；lock 由运行环境自行维护。
- **私有仓库**：未见 `--index-url` / `trusted-host` 或 `pip.conf` 配置；依赖均来自 PyPI。唯一的非 PyPI 来源是 conda-forge。
- **Vendoring**：项目内无 `vendor/` 目录，也未对第三方包做静态拷贝；所有库通过运行时 `import` 解析。

## 2. 核心文件

- `requirements.txt`（根目录）—— 全部运行时依赖的权威清单。
- `README.md` —— 给出三条安装命令，与 `requirements.txt` 一一对应（服务栈 / CAD 栈 / COM 桥）。
- `docs/09-new-task.md` —— 提到用户任务侧也可用 conda 环境（`D:/conda/envs/cad-env/python.exe`），属外部约定而非本仓库装配脚本。

## 3. 架构与设计约定

`requirements.txt` 按「必装 / 可选 / 平台相关」三段组织，并配合导入降级逻辑实现可选能力门控：

- **必装服务栈**（首行注释描述：起后端 + 任务链 + 对话 agent + 外部 agent 接入层所需的最小集）：`fastapi`、`starlette`、`uvicorn`、`pydantic`、`PyYAML`、`httpx`、`openai`、`langchain-core`、`langchain-openai`、`langgraph`、`mcp`、`typing_extensions`、`ezdxf`。
- **可选能力（按需加装）** —— 均以 `# pip install ... # 不装：... 服务照常` 形式记录：
  - `Pillow` → 图片缩略图（不装则图片输入降级）。
  - `lancedb` + `pyarrow` → 向量长期记忆（`memory_store.py` 中不可用降级为不可用）。
  - `langchain-mcp-adapters` → `mcp_tools.py` 的 chat 侧工具。
- **CAD 栈**（仅在 `zwcad_bridge.py` / OCC 几何任务用到）：要求 `pythonocc-core`，但该行明确标注 **只在 conda-forge 上可用**（PyPI 上不存在），因此以 `conda install -c conda-forge pythonocc-core` 单独安装；其余 `shapely`、`rtree`、`numpy`、`ezdxf` 仍走 pip。
- **Windows 特供**：`comtypes`（`zwcad_bridge.py` 中优先探测 `pywin32`，回退到 `comtypes`）。

这些「optional」能力在代码层并非硬依赖，而是通过 try/import 或模块可用性检查做降级（注释即契约说明），与 README 中的表格字段“服务栈 | 见 `requirements.txt`”保持一致。

## 4. 观察到的约定与规则

- **集中声明**：除 conda-forge 的 `pythonocc-core` 外，所有 Python 依赖都在 `requirements.txt` 一处声明，不再分散于各任务或 `setup.py`。
- **不锁版本**：`requirements.txt` 中无任何 `==`/`>=` 等版本片段，属于“松绑定”，依赖升级需人工审视。
- **可选能力双轨文档化**：依赖的可插拔性同时体现在两处——`requirements.txt` 中的 `#` 注释区块（安装说明）以及对应的源码降级路径（如 `memory_store.py`、`mcp_tools.py`）。
- **conda 作为补充渠道**：`pythonocc-core` 因不在 PyPI，是唯一突破 pure-pip 的方式，README 与 requirements 注释均显式提示该限制。
- **无自动化升级流水线**：仓库中未发现 CI 步骤、依赖审查脚本或自动 PR 模板；`devtools/` 下的脚本主要面向任务脚手架、前端清单与静态检查，不包含依赖升级职责。
