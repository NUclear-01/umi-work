## 整体方案

本仓库采用 **两级文件合并 + 环境变量回退 + 内置默认值** 的三层配置机制，并通过一个集中式的「模板/本机覆盖」JSON 文件体系管理全部运行时参数（LLM、multi_llm、memory、task、pythons、agent_tokens、agent_upload_roots、agent_mcp_allowed_hosts）。对外只暴露 `framework.config` 与 `framework.settings` 两个入口。

### 两级文件：模板 ⊕ 本机覆盖

- 模板文件 `settings.json`（进版本库）：只放字段说明 `_说明` 与安全占位值。由 `framework/paths.py` 定义路径常量 `SETTINGS_FILE`。
- 本机覆盖文件 `settings.local.json`（已加入 `.gitignore`，另有 `settings.local.json.example` 作为克隆副本样板）：实际地址、密钥、本机绝对路径。**写永远写进此文件**，模板不会被设置界面写脏。
- 合并规则由 `framework/config.py::_deep_merge` 实现：
  - 字典递归深合并；列表与标量整体替换；
  - 生效口径 = `merged()` = `_read_json(TEMPLATE_FILE)` 被 `_read_json(SETTINGS_LOCAL_FILE)` 覆盖。
- `split_sources()` 按段标注来源（`"模板" | "本机覆盖" | "模板+本机覆盖"`），用于设置界面显示来源说明。
- `.gitignore` 中显式排除 `settings.local.json`，并在 README.md / `skills/task_mcp.md` 中声明该约定。

### 配置文件结构

`settings.json` 的顶层段见上表，各段读取入口如下：

| 段 | 读取入口 | 备注 |
|---|---|---|
| `llm` | `llm_config.get_llm_config()` / `effective_config_masked()` / `effective_config_with_sources()` | 三级优先级（见下文） |
| `multi_llm` | `framework/settings.multi_llm_raw(slot)` | slot 为 llm1/llm2/llm3，未填则不回退主模型，返回 `{base_url,model,api_key}` |
| `memory` | `llm_config.get_memory_config()` | embedding 服务，优先级同主 LLM |
| `task` | 直接读 `config.read_section('task')` | cpu_workers 等任务工具链参数 |
| `python_packages` | `framework/pyenv.required_for(name)` | 按槽位指定依赖包名 |
| `pythons` | `framework/pyenv.slots()` | 解释器槽位映射（历史单键 `python_occ` 也受支持） |
| `agent_tokens` | `agent_api.py` 中的 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN` 环境变量或 `agent_tokens.json` 文件 |
| `agent_upload_roots` | `server.py` / `agent_api.py` 白名单校验 | 为空表示关闭 path 上传 |
| `agent_mcp_allowed_hosts` | MCP 层 Host 头校验 | 留空仅放行 localhost |

### 环境变量回退（二级优先级）

每个配置段在 JSON 缺失时依次回退到环境变量：

- 主 LLM：`CAD_LLM_BASE_URL` → `OPENAI_BASE_URL`，`CAD_LLM_MODEL` → `OPENAI_MODEL` → `OPENAI_MODEL_NAME`，`CAD_LLM_API_KEY` → `OPENAI_API_KEY`，`CAD_LLM_THINKING`。
- embedding：`MEMORY_EMBED_BASE_URL` / `MEMORY_EMBED_MODEL` / `MEMORY_EMBED_API_KEY` / `MEMORY_EMBED_TIMEOUT`。
- Python 槽位：默认槽用 `CADAGENT_PYTHON`；具名槽用 `CADAGENT_PYTHON_<大写化槽名>`，非 ASCII 槽位回退到基于 `hashlib.md5` 的稳定摘要后缀（`env_var_for` 实现）。
- Agent token：`CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN`；用户标识：`CAD_AGENT_USER`（默认 `default`）。

布尔类型通过 `llm_config._as_bool` 统一解析：`0/false/no/off/n/否/关` → False，`1/true/yes/on/y/是/开` → True。

### 内置默认值（三级优先级）

`llm_config.py::DEFAULTS` 定义主模型的完整默认集合（`base_url`、`model`、`api_key`、`temperature=0.6`、`max_tokens=0`、`timeout=300`、`stream_usage=True`、`thinking=True`），`MEMORY_DEFAULTS` 定义 embedding 默认值。缺失字段的数值会做 `float/int/bool` 兜底转换，坏值不会让调用链路崩溃（`try/except TypeError, ValueError`），`api_key` 缺省时填充为 `not-needed`，再通过 `_mask_key` 掩码后显示为 `（不校验）`。

### 写入口与热更新

- `framework.config.write_section(name, value)` / `drop_section(name)` 写 `settings.local.json`，并逐段保护其他段不被抹掉。
- `llm_config.save_llm_settings(patch)` 以 `DEFAULTS` 为白名单清洗 patch，内部加 `_lock` 串行写盘；写的是 `llm` 段在本机覆盖中的最新快照，因此不会覆盖 `multi_llm` / `memory`。
- 所有读入口都在**调用时**重新读取（而非 import 期缓存），`save_llm_settings` 之后下一轮即生效，无需重启后端。

### 框架与应用层的解耦

`framework/settings.py` 通过 `bind_multi_llm(getter)` / `bind_llm(getter)` / `reset()` 允许宿主在服务启动时注入自定义 getter；未注入时回退到直接读 JSON 文件。这样框架本身不 import 应用层 `llm_config`，保证 `tests/test_layering.py::test_tasks_does_not_import_the_app_layer` 所强制的依赖方向成立。

### 约束与规则

1. **模板与本机构造不可互换**：`framework/config.py` 的模块 docstring 明确规定 `write_section` / `drop_section` 只碰 `LOCAL_FILE`；测试门 `tests/test_layering.py` 校验 `tasks` 不导入应用层。
2. **`.gitignore` 强制排除本机覆盖**：第 54–55 行把 `settings.local.json` 加入 ignore，README 与之对齐。
3. **数字字段必须可转 float/int/bool**：`get_llm_config` 内对 `temperature`/`max_tokens`/`timeout` 的 try/except 兜底，`_as_bool` 对字符串多形态兼容。
4. **agent_upload_roots 留空 = 路断**：`server.py` / `agent_api.py` 对 path 上传按白名单拒接，`skills/task_mcp.md` 把这条行为记入文档。
5. **Agent token 留空 = 整层关闭**：`agent_api.py` 在未配置 token 时返回 503，`skills/task_mcp.md` 明确记载此语义。
6. **Python 槽位环境变量的名称生成规则稳定**：`env_var_for` 使用 `hashlib.md5` 而非 `hash()`，避免两个进程间 hash seed 不一致导致的变量名冲突。

### 关键文件

- `framework/config.py` — 唯一读写入口、深合并、source 标注
- `framework/settings.py` — 框架读配置的注入式门面
- `framework/paths.py` — 项目根与文件路径常量
- `llm_config.py` — 主 LLM / embedding 配置中心（三级优先级、掩码、保存）
- `framework/pyenv.py` — Python 解释器槽位 + 依赖探测（`slots()` / `required_for()` / `save_path()` / `resolve()`）
- `settings.json` — 配置模板（进版本库）
- `settings.local.json.example` — 本机覆盖样板
- `agent_tokens.json.example` / `agent_api.py` — agent token 配置与环境变量回退
