# 设置系统与 Python 槽位（settings.py + pyenv.py）

<cite>
**本文引用的文件**
- [framework/config.py](file://framework/config.py)
- [framework/paths.py](file://framework/paths.py)
- [framework/settings.py](file://framework/settings.py)
- [framework/pyenv.py](file://framework/pyenv.py)
- [llm_config.py](file://llm_config.py)
- [server.py](file://server.py)
- [agent_api.py](file://agent_api.py)
- [settings.json](file://settings.json)
- [settings.local.json.example](file://settings.local.json.example)
- [agent_tokens.json.example](file://agent_tokens.json.example)
- [tests/test_framework_settings.py](file://tests/test_framework_settings.py)
- [tests/test_agent_api.py](file://tests/test_agent_api.py)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [常见问题排查](#常见问题排查)
9. [结论](#结论)

## 简介

本系统把“机器怎么连模型、用哪个 Python 解释器、外部 agent 用哪把密钥”这三类配置，拆成模板与本机覆盖两份文件，并用一个稳定的读取入口对外暴露。这样既能让仓库包含可运行模板，又不至于把密钥或机器专属的绝对路径提交到公开版本库。

核心规则是：`framework/config.py` 提供唯一的合并与写入口径，`framework/settings.py` 提供框架侧读配置的访问点（宿主可选择注入应用层实现），`framework/pyenv.py` 则是“服务使用哪个 Python 解释器”的唯一真值来源。外部鉴权凭据走 `agent_tokens.json` 或对应环境变量，而不是直接放进被版本控制的配置文件。

## 项目结构

设置相关代码分布在两个层次：

| 模块 | 职责 |
|---|---|
| `framework/paths.py` | 定义模板与本机覆盖文件的统一路径，避免各模块各自计算相对位置 |
| `framework/config.py` | 模板与本机覆盖的深合并、分段读写、来源标注 |
| `framework/settings.py` | 框架读配置的单一入口；支持宿主注入 LLM 读取函数并回退纯 JSON |
| `framework/pyenv.py` | 解析 Python 槽位、环境包要求、可执行文件校验与解析 |
| `llm_config.py` | 主 LLM、多槽位 memory 的配置中心，封装 `settings.json > 环境变量 > 内置默认` 的三级优先级 |
| `server.py` | 启动时把应用层 LLM 读取函数注入框架；携带 `MAX_UPLOAD_BYTES`、`CAD_AGENT_USER` 等运行时配置 |
| `agent_api.py` | 装载 `agent_tokens.json` 与 `settings.json.agent_tokens` 及环境变量 token；承担 path 上传白名单校验 |
| `settings.json` | 进版本库的模板与字段说明 |
| `settings.local.json` | 真正的本机覆盖（复制自示例后填写真值） |
| `agent_tokens.json` | 外部 agent 的两把 token，同样不进版本库 |

```mermaid
graph TB
    SettingsJson["settings.json<br/>模板与占位值"]
    LocalJson["settings.local.json<br/>本机覆盖，不入版本库"]
    AgentTokens["agent_tokens.json<br/>外部 agent token，不入版本库"]
    Config["framework/config.py<br/>深合并与分段读写"]
    Paths["framework/paths.py<br/>模板与覆盖文件路径"]
    SettingsPy["framework/settings.py<br/>框架读配置的入口"]
    PyEnvPy["framework/pyenv.py<br/>Python 槽位与包探测"]
    LlmConfig["llm_config.py<br/>LLM 配置中心"]
    Server["server.py<br/>宿主与服务运行时配置"]
    AgentApi["agent_api.py<br/>token 与上传白名单"]

    SettingsJson --> Config
    LocalJson --> Config
    Config --> SettingsPy
    Config --> PyEnvPy
    Config --> LlmConfig
    Paths --> Config
    Paths --> SettingsPy
    Server --> SettingsPy
    Server --> LlmConfig
    AgentTokens --> AgentApi
    SettingsJson --> AgentApi
    Server --> AgentApi
```

**图示来源**
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/paths.py:1-29](file://framework/paths.py#L1-L29)
- [framework/settings.py:1-82](file://framework/settings.py#L1-L82)
- [framework/pyenv.py:1-40](file://framework/pyenv.py#L1-L40)
- [llm_config.py:1-40](file://llm_config.py#L1-L40)
- [server.py:85-95](file://server.py#L85-L95)
- [agent_api.py:20-60](file://agent_api.py#L20-L60)

**本节来源**
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/paths.py:1-29](file://framework/paths.py#L1-L29)
- [settings.json:1-56](file://settings.json#L1-L56)

## 核心组件

### 配置文件合并机制

模板和本机覆盖由 `framework/config.py` 的 `merged()` 统一产出。其语义如下：

1. 先读 `settings.json`。若文件不存在或 JSON 损坏，按“未配置”处理并向标准错误输出提示，而不是让后端起不来。
2. 再读 `settings.local.json`。同一条容错逻辑：损坏就输出提示，并把它当作空字典继续处理。
3. 对两个结果做深度合并。字典是递归合并，因此只补本地写出的键；列表和标量被整体替换。
4. 返回一份新字典，不修改模板文件或本机覆盖文件。

这意味着：

- **覆盖优先级**：`settings.local.json` > `settings.json`，且同一级内的子键也按同名键覆盖。
- **键覆盖策略**：`pythons`、`llm`、`memory`、`agent_tokens` 等段是字典，所以可以只覆盖其中某个键。但如果是把整个段写成列表或字符串，就会整段替换。
- **缺省回退**：真正缺少的键会从更低一级继承；而应用层如 `llm_config`、`pyenv` 还有各自的最终默认值。

写入端使用 `write_section(name, value)`，它只改本机覆盖文件。值为 `None` 表示删掉本机覆盖中的这一键，从而退回模板；否则整段替换调用方提供的字典。模板本身不会被设置界面写脏。

**本节来源**
- [framework/config.py:76-144](file://framework/config.py#L76-L144)
- [framework/paths.py:20-24](file://framework/paths.py#L20-L24)

### 框架侧设置入口

`framework/settings.py` 是框架读取设置的唯一入口，设计上刻意避免 import 应用层的 `llm_config`。它的行为由宿主在启动阶段决定：

- 没注入时，`multi_llm_raw(slot)` 从合并后的配置里取出 `multi_llm.slot`，并把缺失键统一回退为空字符串。这个实现明确“不替用户自动补主模型”。
- 没注入时，`llm_config()` 取模板中的 `llm` 段，并在没有显式 `thinking` 时读取 `CAD_LLM_THINKING` 环境变量。
- 通过 `bind_multi_llm(getter)` 和 `bind_llm(getter)` 可注入宿主实现。任何异常都会安全退回文件口径，保证框架不会因应用层崩溃而崩溃。
- `reset()` 主要用于测试，清除注入。

```mermaid
flowchart TD
    Call["调用 multi_llm_raw / llm_config"] --> HasGetter{"是否已注入宿主函数？"}
    HasGetter -->|是| TryHost["尝试调用宿主函数"]
    TryHost --> HostOk{"调用成功？"}
    HostOk -->|是| ReturnHost["返回宿主数据"]
    HostOk -->|否| ReadFile["回退到 merged()"]
    HasGetter -->|否| ReadFile
    ReadFile --> Merge["读取 settings.json 与 settings.local.json 并深合并"]
    Merge --> Normalize["补齐空键、布尔类型与空串默认值"]
    Normalize --> ReturnCfg["返回当前生效配置"]
```

**图示来源**
- [framework/settings.py:17-82](file://framework/settings.py#L17-L82)
- [framework/config.py:104-113](file://framework/config.py#L104-L113)

**本节来源**
- [framework/settings.py:1-82](file://framework/settings.py#L1-L82)
- [tests/test_framework_settings.py:24-44](file://tests/test_framework_settings.py#L24-L44)

### Python 槽位管理

`framework/pyenv.py` 回答一个关键问题：**这次执行工具链时应该用哪个 Python**。其优先级为：

1. `settings.json` 中保存的解释器路径。
2. 对应槽位的环境变量。
3. 当前服务进程自身的 Python。

默认槽位名为 `occ`，对应历史键 `python_occ`。具名槽位放在 `pythons` 下，例如 `{ "点云": ".../python.exe" }`，并要求对应的包需求写在 `python_packages["点云"]` 中。

重要语义：

- `slots()` 汇总所有可识别槽位：优先来自 `pythons` 字典，再补上遗留的 `python_occ`。
- `saved_path(name)` 返回界面上存的某槽位路径；未配置时返回空串。
- `save_path(path, name)` 只会更新 `config` 对应的那一段。写默认槽时用 `python_occ`，具名槽则在 `pythons` 下插入或删除该键。空路径表示删除本机覆盖条目，退回服务自身解释器。
- `validate_executable(path)` 要求文件存在、文件名符合 `python.exe` / `python3` 规范，失败时给出可读的错误信息。
- `required_for(name)` 对默认槽固定要求 `pythonocc`、`ezdxf`、`shapely`、`rtree`、`numpy`；具名槽则只接受 `python_packages[槽位]` 中列出的导入目标。
- 探测逻辑会启动子进程，用一段最小脚本打印解释器版本、`sys.executable` 以及每个目标包的版本，帮助判断虚拟环境或解释器是否正确。

**本节来源**
- [framework/pyenv.py:1-144](file://framework/pyenv.py#L1-L144)
- [framework/pyenv.py:146-200](file://framework/pyenv.py#L146-L200)
- [settings.json:17-23](file://settings.json#L17-L23)

### 关键字段的设置语义

下表归纳文档重点涉及的配置键及其作用范围。

| 配置项 | 所在层级 | 语义 |
|---|---|---|
| `CAD_AGENT_USER` | 服务运行时 | 服务器启动时从环境变量读取；用于划分用户历史目录。缺省为 `default` |
| `llm.base_url`、`llm.model`、`llm.api_key` | `settings.json.llm` | 主 LLM 连接信息。字段由 `llm_config.get_llm_config()` 按模板 > 环境变量 > 内置默认补齐 |
| `llm.thinking` | `settings.json.llm` | 控制是否启用思考流程。模板未配置时可被环境变量 `CAD_LLM_THINKING` 影响 |
| `multi_llm.llm1` 等 | `settings.json.multi_llm` | 三个通用槽位，每项包含 `base_url`、`model`、`api_key`。空值意味着按任务逻辑决定是否复用主模型 |
| `agent_tokens.read`、`agent_tokens.act` | `settings.json.agent_tokens` | 外挂 agent 的两把只读/动作令牌；仅作为兜底。实际有效载荷优先来自 `agent_tokens.json` 或 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN` |
| `agent_upload_roots` | `settings.json` 根 | `path` 方式上传时能搬运的服务端本机目录白名单。留空表示这条能力关闭 |
| `agent_mcp_allowed_hosts` | `settings.json` 根 | MCP 接入时的 `Host` 头白名单。留空通常只放行 localhost |
| `pythons` | `settings.json` 根 | 解释器槽位表，键为槽名，值为 python 可执行文件绝对路径 |
| `python_packages` | `settings.json` 根 | 具名槽位应安装的包需求表 |
| `task.cpu_workers` | `settings.json.task` | 任务并行进程的数；后端注释说明此类任务工具链参数需要重启服务 |
| `MAX_UPLOAD_BYTES` | 服务器模块级别常量 | 上传接口的最后防线；默认约 50 MB，超过即返回 413 |
| `MEMORY_*` 环境变量 | 进程环境 | `llm_config` 长期记忆 embedding 配置的环境回退前缀 |

**本节来源**
- [server.py:85-95](file://server.py#L85-L95)
- [server.py:2178-2192](file://server.py#L2178-L2192)
- [settings.json:1-56](file://settings.json#L1-L56)
- [llm_config.py:22-45](file://llm_config.py#L22-L45)
- [framework/pyenv.py:38-43](file://framework/pyenv.py#L38-L43)

### 外部 agent token 的装载与脱敏

token 读取遵循稳定优先级：`agent_tokens.json` → `settings.json.agent_tokens` → 环境变量。`agent_api.py` 定义了 `CAD_AGENT_READ_TOKEN` 与 `CAD_AGENT_ACT_TOKEN` 环境变量别名，并把 `agent_tokens.json` 放在模块同级目录下。

关键点：

- `agent_tokens.json` 明确只保存两把 key，建议通过 `secrets.token_hex(16)` 之类的随机方式生成，不应填明文密码或易猜串。
- 模板中 `agent_tokens.read` 与 `act` 保持为空，是为了防止 git 追踪到假凭据。
- 测试用例明确要求 `agent_tokens.json` 必须压过 `settings.json`，因为后者是受版本控制的。
- 若两处都找不到有效的 token，相关 API 会以 401 形式拒绝请求，并提示补充 token。
- 主 LLM 的 `api_key` 经过掩码处理显示给界面：真实 key 保留末尾四个字符，很短的 key 原样显示，空值与内部占位值显示为“不校验”，避免出现无法理解的遮蔽结果。

```mermaid
sequenceDiagram
    participant Client as "客户端或工具脚本"
    participant Api as "agent_api.py"
    participant TokensFile as "agent_tokens.json"
    participant Settings as "settings.json"
    participant Env as "进程环境变量"

    Client->>Api: "发起受保护请求"
    Api->>TokensFile: "尝试读取 agent_tokens.json"
    alt 找到有效 token
        Api-->>Client: "进入业务接口"
    else 模板或环境变量才有值
        Api->>Settings: "读取 agent_tokens 段"
        Settings-->>Api: "只读或动作凭证"
        Api->>Env: "再检查 CAD_AGENT_READ_TOKEN / CAD_AGENT_ACT_TOKEN"
        Env-->>Api: "可能覆盖为空"
        Api->>Api: "判空并返回 401"
    end
```

**图示来源**
- [agent_api.py:20-60](file://agent_api.py#L20-L60)
- [agent_api.py:130-200](file://agent_api.py#L130-L200)
- [agent_tokens.json.example:1-5](file://agent_tokens.json.example#L1-L5)
- [llm_config.py:120-145](file://llm_config.py#L120-L145)

**本节来源**
- [agent_api.py:20-200](file://agent_api.py#L20-L200)
- [agent_tokens.json.example:1-5](file://agent_tokens.json.example#L1-L5)
- [tests/test_agent_api.py:111-156](file://tests/test_agent_api.py#L111-L156)

### 设置变更的热更新范围与重启要求

热更新能力集中在“每次调用都重新读配置”的设计上，而非全局单例缓存。具体表现如下：

| 配置类别 | 何时生效 | 是否需要重启服务 |
|---|---|---|
| `llm`、`multi_llm`、`memory` 的连接信息 | `llm_config` 与内存配置读取发生在调用时刻；保存后下一轮调用即用 | 一般不需要 |
| `pythons`、`python_packages` | `framework/pyenv.py` 调用 `config.merged()` 解析最新内容 | 解释器解析本身不需要重启 |
| `agent_tokens` | 受保护接口每次按当前文件与配置解析 token | 写入后立即生效 |
| `agent_upload_roots`、`agent_mcp_allowed_hosts` | API 校验在请求路径中按需读取配置 | 写入后下次请求生效 |
| `task.cpu_workers` | 设置注释明确这是任务工具链运行参数 | 需要重启后端 |
| `CAD_AGENT_USER` | 服务器启动阶段赋值给 `USERNAME` 和用户历史目录 | 需要重启服务 |
| `MAX_UPLOAD_BYTES` | 模块加载时赋值的模块级常量 | 修改后需重启服务才能换上限 |

需要注意，“不需要重启服务”并不意味着“立刻改变已经运行的工作进程状态”。如果某个 worker 进程在启动时已经缓存了解释器路径或连接对象，真正完全切换还依赖服务重启或任务进程重建。此外，`framework/settings.py` 的注入在测试中被 `reset()` 清空，生产侧则由 `server.py` 在启动阶段一次性完成。

**本节来源**
- [llm_config.py:1-20](file://llm_config.py#L1-L20)
- [llm_config.py:125-186](file://llm_config.py#L125-L186)
- [server.py:85-95](file://server.py#L85-L95)
- [settings.json:11-27](file://settings.json#L11-L27)
- [framework/settings.py:25-44](file://framework/settings.py#L25-L44)

## 架构总览

设置系统在“读取方向”上形成清晰分层：

```mermaid
graph LR
    Template["settings.json"]
    Local["settings.local.json"]
    Tokens["agent_tokens.json"]
    Merged["framework/config.merged"]
    Section["read_section / write_section"]
    SettingsPy["framework.settings"]
    LlmCenter["llm_config"]
    PyEnv["framework.pyenv"]
    UploadGate["agent_api.upload path 校验"]

    Template --> Merged
    Local --> Merged
    Merged --> Section
    Section --> SettingsPy
    Section --> LlmCenter
    Section --> PyEnv
    Tokens --> UploadGate
    Template --> UploadGate
```

**图示来源**
- [framework/config.py:104-144](file://framework/config.py#L104-L144)
- [framework/settings.py:46-82](file://framework/settings.py#L46-L82)
- [llm_config.py:70-110](file://llm_config.py#L70-L110)
- [framework/pyenv.py:116-144](file://framework/pyenv.py#L116-L144)
- [agent_api.py:130-170](file://agent_api.py#L130-L170)

## 详细组件分析

### 组件一：设置合并模块

`framework/config.py` 同时承担了职责边界、迁移说明和测试约束。它对外暴露：

- `merged()`：最终生效配置。
- `read_section(name)`：返回某段字典；找不到时返回空字典。
- `local_doc()`：只返回本机覆盖原文。
- `write_section(name, value)`：向本机覆盖写单个根键。
- `drop_section(name)`：从本机覆盖删除键。
- `split_sources()`：供设置界面展示“来自模板、本机覆盖还是两者叠加”。

实现上最容易被误用的点是 `_deep_merge`：只有当“当前值”和“覆盖值”都是字典时才递归。因此不能预期 `pythons` 或 `llm` 之外的相邻段会被意外扩展——但也不能假定“局部写入会合并”；`write_section` 本身是整段替换，调用方需要先读再改。

**本节来源**
- [framework/config.py:76-144](file://framework/config.py#L76-L144)

### 组件二：Python 槽位模块

`framework/pyenv.py` 是一个偏面向环境的工具模块。它把“槽名”翻译成稳定且尽量可拼的环境变量后缀，再把绝对路径限制在配置文件写入中。

关键设计点：

- `ENV_VAR` 是 `CADAGENT_PYTHON`，默认槽。
- `KEY` 是 `python_occ`。
- `PYTHONS_KEY` 和 `PACKAGES_KEY` 分别是 `pythons` 与 `python_packages`。
- `env_var_for(name)` 默认槽返回 `CADAGENT_PYTHON`；其余槽先做 ASCII 化，空后缀再用 `hashlib.md5` 的稳定摘要加前缀，避免非 ASCII 槽名退化成相同变量。
- `looks_like_python(path)` 在 Windows 上要求 `.exe` 且以 `python` 开头；其它平台要求以 `python` 或 `python3` 开头。
- `validate_executable(path)` 是路径安全的硬校验，适合写前端与后端之间的契约校验。
- `resolve(...)` 与 `saved_path(...)`、`save_path(...)` 共同构成槽位选择的最小闭环。

```mermaid
classDiagram
    class PyenvModule {
        +ENV_VAR "CADAGENT_PYTHON"
        +KEY "python_occ"
        +PYTHONS_KEY "pythons"
        +PACKAGES_KEY "python_packages"
        +CAD_SLOT "occ"
        +REQUIRED tuple
        +slots() dict
        +env_var_for(name) str
        +required_for(name) tuple
        +saved_path(name) str
        +save_path(path, name) str
        +looks_like_python(path) bool
        +validate_executable(path) Path
        +own_python() str
        +resolve(name) dict
    }

    class SettingsConfig {
        +merged() dict
        +read_section(name) dict
        +write_section(name, value) dict
        +local_doc() dict
    }

    class RequiredPackages {
        +name
        +import_module
        +package_root
    }

    PyenvModule --> SettingsConfig : "读取 merged()"
    PyenvModule o-- RequiredPackages : "CAD 槽固定要求"
```

**图示来源**
- [framework/pyenv.py:38-144](file://framework/pyenv.py#L38-L144)
- [framework/config.py:104-144](file://framework/config.py#L104-L144)

**本节来源**
- [framework/pyenv.py:1-144](file://framework/pyenv.py#L1-L144)
- [settings.json:17-23](file://settings.json#L17-L23)

### 组件三：设置变更时序

下面展示保存 LLM 设置到 `settings.local.json` 以及下一次读取时的顺序。

```mermaid
sequenceDiagram
    participant Ui as "设置界面"
    participant Llm as "llm_config.save_llm_settings"
    participant Cfg as "framework.config.write_section"
    participant File as "settings.local.json"
    participant Reader as "get_llm_config"

    Ui->>Llm: "提交 patch"
    Llm->>Reader: "读取当前 llm 段"
    Reader->>Cfg: "write_section("llm", current)"
    Cfg->>File: "只写本机覆盖"
    File-->>Cfg: "写入完成"
    Cfg-->>Reader: "read_section("llm")"
    Reader-->>Ui: "返回新配置"
    Note over Reader,File: "后续 get_llm_config() 再次读取文件<br/>不再重启也能拿到新值"
```

**图示来源**
- [llm_config.py:125-186](file://llm_config.py#L125-L186)
- [framework/config.py:125-141](file://framework/config.py#L125-L141)
- [framework/paths.py:22-24](file://framework/paths.py#L22-L24)

**本节来源**
- [llm_config.py:125-186](file://llm_config.py#L125-L186)
- [framework/config.py:125-141](file://framework/config.py#L125-L141)

### 组件四：上传与白名单的流程

`agent_upload_roots` 是 path 模式上传的安全闸门。默认情况下它是空列表，此时 path 分支直接返回 403。允许的前提包括：

1. 配置中出现非空的 `agent_upload_roots`。
2. 请求中的 `path` 落在其中一个允许的根目录下。
3. 文件名经过安全检查。
4. 文件大小不超过 `MAX_UPLOAD_BYTES` 或上传端定义的 limit。

```mermaid
flowchart TD
    Start(["上传请求"]) --> Auth{"已通过登录校验？"}
    Auth -->|否| Deny401["返回 401"]
    Auth -->|是| CheckRoots{"agent_upload_roots 是否非空？"}
    CheckRoots -->|否| Deny403["返回 403"]
    CheckRoots -->|是| CheckPath["校验 path 是否在允许根目录下"]
    CheckPath --> InRange{"在范围内？"}
    InRange -->|否| Deny403
    InRange -->|是| SizeCheck{"文件大小是否小于上传上限？"}
    SizeCheck -->|否| Deny413["返回 413"]
    SizeCheck -->|是| Write["写入会话 uploads 目录"]
    Write --> Done(["返回上传结果"])
```

**图示来源**
- [agent_api.py:159-170](file://agent_api.py#L159-L170)
- [agent_api.py:730-751](file://agent_api.py#L730-L751)
- [server.py:2178-2192](file://server.py#L2178-L2192)

**本节来源**
- [agent_api.py:159-170](file://agent_api.py#L159-L170)
- [agent_api.py:730-751](file://agent_api.py#L730-L751)
- [tests/test_agent_api.py:556-608](file://tests/test_agent_api.py#L556-L608)

## 依赖关系分析

```mermaid
graph TD
    Files["配置文件"]
    Config["framework/config.py"]
    Paths["framework/paths.py"]
    Settings["framework/settings.py"]
    Pyenv["framework/pyenv.py"]
    Llm["llm_config.py"]
    Server["server.py"]
    Agent["agent_api.py"]
    TestSettings["tests/test_framework_settings.py"]
    TestAgent["tests/test_agent_api.py"]

    Files --> Config
    Paths --> Config
    Config --> Settings
    Config --> Pyenv
    Config --> Llm
    Server --> Settings
    Server --> Llm
    Server --> Agent
    Agent --> Config
    TestSettings --> Settings
    TestAgent --> Agent
```

**图示来源**
- [framework/config.py:1-20](file://framework/config.py#L1-L20)
- [framework/settings.py:9-15](file://framework/settings.py#L9-L15)
- [framework/pyenv.py:26-36](file://framework/pyenv.py#L26-L36)
- [llm_config.py:12-18](file://llm_config.py#L12-L18)
- [server.py:78-84](file://server.py#L78-L84)
- [agent_api.py:20-52](file://agent_api.py#L20-L52)

耦合关系总结：

- 框架模块只依赖 `framework/config.py` 与 `framework/paths.py`，不反向 import 应用层。
- 应用层通过 `server.py` 把 `llm_config` 注入 `framework.settings`，从而既能用应用层的环境变量与默认值规则，又能保持框架侧的健壮性。
- `pyenv.py` 与 `llm_config.py` 共用 `framework/config.merged()` 的合并口径，避免“模板与本机覆盖不一致导致两套真实值”的问题。
- `agent_api.py` 依赖 `framework.config` 作为兜底，但明确让 `agent_tokens.json` 优先级最高。

## 性能考量

设置读取整体是轻量操作：主要是 JSON 文件读取、字典浅拷贝或一次深度合并，以及少量环境变量查询。真正值得注意的性能点是 Python 槽位的解释器探测：它需要启动子进程、执行一小段探测脚本，并可能尝试 import 若干包。因此：

- 不要把探测逻辑放在高频循环里；应在设置页面初始化、槽位切换或服务启动时做一次可靠探测。
- `REQUIRED` 列表中五个包对默认 CAD 槽位都需要检查，缺少任一都会触发后续 ImportError。
- 上传路径不是逐行流式拷贝完整文件后再校验大小；服务器在读取块时累计字节数，超出 `MAX_UPLOAD_BYTES` 立即中断，避免一次性把大文件放进内存。
- 配置文件的磁盘 I/O 频率很低，正常情况下不会影响并发请求性能。

[本节为一般性指导，不直接分析具体源码行号]

## 常见问题排查

### 问题一：`settings.local.json` 没有被读取

常见原因：

1. 文件命名不对。路径常量是 `PROJECT_ROOT / "settings.local.json"`，因此必须是小写的 `settings.local.json`。
2. 位置不对。它与模板同级，位于仓库根目录，而不是嵌套在 `framework/`、`tasks/` 或其他子目录中。
3. JSON 语法错误。`framework/config._read_json` 会把损坏的 JSON 静默降级为空字典，但会向标准错误输出 `[config] 读 ... 失败，按未配置处理` 提示。
4. 编码问题。读取使用 `utf-8-sig`，BOM 头不会被当成非法内容；但如果手动用了非常规编码，仍可能失败。
5. 写入冲突。`write_section` 是按根键整段替换，而不是把新旧值一起追加到文件。频繁保存后，如果期望某个旧键还在，要先读出来再改。

验证方法：

- 确认 `framework/paths.py` 指向的路径确实存在。
- 在合并逻辑附近观察是否输出 `[config]` 提示。
- 通过 `framework.config.split_sources()` 查看每一段最终被认为来自模板还是本机覆盖。
- 确保覆盖键的位置正确：例如只想改主 LLM 地址，应写到 `llm.base_url`，而不是新建一个并列段。

**本节来源**
- [framework/config.py:63-74](file://framework/config.py#L63-L74)
- [framework/config.py:114-141](file://framework/config.py#L114-L141)
- [framework/paths.py:22-24](file://framework/paths.py#L22-L24)

### 问题二：Python 槽位找不到可执行文件

现象通常是保存后仍然看不到新环境，或者验证失败报“找不到 python 可执行文件”。

排查步骤：

1. 确认路径出现在 `pythons` 或历史键 `python_occ` 下，不要写成其它键名。
2. 默认槽位在保存时会写入 `python_occ`。具名槽才写进 `pythons`。
3. 绝对路径只在设置文件中出现，不应硬编进度或脚本。
4. 用 `validate_executable` 的校验语义对照检查：文件必须存在、必须是 python 可执行文件。Windows 上要求以 `python` 开头的 `.exe`；Linux/macOS 上要求以 `python` 或 `python3` 开头。
5. 路径是从他人机器拷过来的。这类路径在本机失效时会抛出“是不是别人机器上的路径”之类的可读提示。
6. 若使用了 `env_var_for`，注意非 ASCII 槽名不会直接变成变量名，而是退化成一个稳定的摘要后缀；多个中文槽名之间仍有退化为相同后缀的风险。
7. 包检测失败并不一定代表解释器路径错误。默认槽还会检查 `pythonocc`、`ezdxf`、`shapely`、`rtree`、`numpy`，因此也要确认虚拟环境中安装了这些包。

推荐做法：先把确认可执行的 python 绝对路径填入 `settings.local.json` 的 `pythons.occ` 或 `pythons.<名字>`，再通过保存接口落盘，最后运行一次槽位探测。

**本节来源**
- [framework/pyenv.py:116-144](file://framework/pyenv.py#L116-L144)
- [framework/pyenv.py:146-200](file://framework/pyenv.py#L146-L200)
- [framework/pyenv.py:1-40](file://framework/pyenv.py#L1-L40)

### 问题三：token 缺失导致外部 agent 鉴权失败

若接口返回 401 并提示补充 token，通常是因为三层都没给出有效值：

1. `agent_tokens.json` 缺失或内容是空对象。
2. `settings.json.agent_tokens` 仍是模板的空串占位。
3. 环境变量 `CAD_AGENT_READ_TOKEN` 与 `CAD_AGENT_ACT_TOKEN` 未设置或为空。

解决方式：

- 把 `agent_tokens.json.example` 复制成 `agent_tokens.json`，并用安全随机值填充 `read` 与 `act`。
- 若希望使用环境变量，可在部署层设置 `CAD_AGENT_READ_TOKEN` 或 `CAD_AGENT_ACT_TOKEN`。
- 不要把长 token 写回 `settings.json`，因为该文件可能被版本库追踪。
- 对于设置界面的 LLM 配置，检查 `api_key_masked` 输出：若显示“不校验”，说明当前被视为无 key；这本身是合法状态，不代表连接失败。

**本节来源**
- [agent_api.py:20-60](file://agent_api.py#L20-L60)
- [agent_api.py:130-200](file://agent_api.py#L130-L200)
- [agent_tokens.json.example:1-5](file://agent_tokens.json.example#L1-L5)
- [tests/test_agent_api.py:111-156](file://tests/test_agent_api.py#L111-L156)
- [llm_config.py:120-145](file://llm_config.py#L120-L145)

### 问题四：上传 path 分支返回 403

这说明服务端没有放行 path 模式的本机文件搬运。需要：

1. 在服务端真实路径中添加一个允许目录到 `agent_upload_roots`。
2. 把该目录写在 `settings.local.json` 中，不要改动模板。
3. 确认上传的是 `path` 模式，而不是 base64 模式。前者走白名单校验，后者不受这一条限制。
4. 检查文件大小是否超过 `MAX_UPLOAD_BYTES`，否则会先返回 413。
5. 确认请求能通过访问校验；上传入口先检查准许 ID。

**本节来源**
- [agent_api.py:159-170](file://agent_api.py#L159-L170)
- [agent_api.py:730-751](file://agent_api.py#L730-L751)
- [server.py:2178-2192](file://server.py#L2178-L2192)
- [tests/test_agent_api.py:556-608](file://tests/test_agent_api.py#L556-L608)

## 结论

这套设置系统的核心在于“模板、本机覆盖与运行期环境三者分离”，并由一个明确的模块负责合并与写入：

- `framework/config.py` 负责统一口径与双向写入；
- `framework/settings.py` 负责框架侧的鲁棒访问点和宿主注入回退；
- `framework/pyenv.py` 把解释器路径、环境变量与包需求收敛到一个槽位概念上；
- `agent_tokens.json` 与 `agent_upload_roots`、`agent_mcp_allowed_hosts` 分别承担外部 agent 凭据与资源访问边界；
- 大多数连接型配置支持保存后下次调用即生效，但涉及进程生命周期、路径常量或任务工具链参数的项仍需重启服务。

最小可用覆盖只需复制 `settings.local.json.example`，然后填写主模型地址、默认解释器路径，以及在确实需要 path 上传或局域网 MCP 接入时，填写 `agent_upload_roots` 与 `agent_mcp_allowed_hosts`。所有真实密钥都应放入 `agent_tokens.json`，并通过安全随机值生成。