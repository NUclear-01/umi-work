# Handoff 文档生成

<cite>
**本文档引用的文件**
- [make_handoff.py](file://devtools/make_handoff.py)
- [AGENT_HANDOFF.md](file://AGENT_HANDOFF.md)
- [task_mcp.md](file://skills/task_mcp.md)
- [agent_probe.py](file://devtools/agent_probe.py)
- [agent_tokens.json.example](file://agent_tokens.json.example)
- [.gitignore](file://.gitignore)
</cite>

## 目录
1. [设计动机：为什么是一篇文档](#设计动机为什么是一篇文档)
2. [命令接口](#命令接口)
3. [凭据查找顺序与 BOM 容错](#凭据查找顺序与-bom-容错)
4. [关键实现细节](#关键实现细节)
5. [使用流程：给第三方 agent 发手稿](#使用流程给第三方-agent-发手稿)
6. [依赖关系分析](#依赖关系分析)
7. [常见问题排查](#常见问题排查)
8. [小结](#小结)

## 设计动机：为什么是一篇文档

交接物必须是一份文档，不是多份拼凑的信息。外部接入方拿到一份 `HANDOFF.local.md`，就应该能从头到尾跑完一条"可读 + 可写"的动线，而不用再去仓库里翻 JSON、再自己手工拼接地址。

但把活的 token 写进版本库里的文档更糟。于是方案是：**仓库只存模板**（`AGENT_HANDOFF.md`，只有 `{{…}}` 占位），**交付时由脚本生成这一份**。生成的文档标题下会盖一行出生信息——记录了它由哪份模板在什么时间、对着哪个服务地址生成；正文里不再出现 `<!-- TEMPLATE-ONLY-BEGIN / END -->` 那一段对仓库读者的解释说明。

之所以强调"生成而不是手抄"，是因为手抄的第二份必然漂，而漂得最狠的一定是地址和两串凭据这两行。脚本负责保证两者一致，人只负责决定"这次发给谁"。

本节是概念性说明，不直接分析具体代码文件，故不附章节来源。

## 命令接口

`python devtools/make_handoff.py` 只有一个入口函数 `main()`，其参数通过 `argparse` 声明：

| 参数 | 默认值 | 含义 | 返回值语义 |
|---|---|---|---|
| （无） | — | 默认 `--base http://127.0.0.1:8321`，写入默认输出 `HANDOFF.local.md` | 校验失败返回 `1`，成功返回 `0` |
| `--base` | `http://127.0.0.1:8321` | 写进文档的服务地址（末尾斜杠会被剥离） | 同上 |
| `--tokens` | 工作区根下的 `agent_tokens.json` | 凭据文件路径 | 同上 |
| `--out` | 工作区根下的 `HANDOFF.local.md` | 生成件路径 | 同上 |
| `--check` | 否 | 纯校验：检查模板与凭据是否齐备，**不写文件** | 校验通过返回 `0`；否则 `1` |

调用约定统一以退出码表达成败：

- **返回码 0**：模板可用、`read` 与 `act` 都非空；`--check` 模式直接打印"模板可生成…"并退出；正常模式则写出文件后继续做在线探测并给出最终提示。
- **返回码 1**：找不到模板、模板缺少某个 `{{X}}` 占位、任一 token 为空、仍有未替换占位残留、或模板专属段没剥干净。

注意：`--check` 是"前置检查开关"。在未命中上述错误分支的前提下进入生成阶段后，脚本仍会追加"未替换占位"和"模板专属段残留"两条检查——这两条的失败同样回退为退出码 1。

本节来源
- [make_handoff.py:89-149](file://devtools/make_handoff.py#L89-L149)

## 凭据查找顺序与 BOM 容错

`_tokens(path)` 按固定优先级拼装最终的 `{"read": "...", "act": "..."}`：

1. 先尝试读取 `--tokens` 指向的文件（默认 `agent_tokens.json`）。若文件存在，用 `json.loads(..., encoding="utf-8-sig")` 解析——`utf-8-sig` 会自动吞掉 Windows 记事本等编辑器产出的 UTF-8 with BOM 头，避免 `json.JSONDecodeError`。从结果中取 `d.get("read")` 与 `d.get("act")`，空值落空字符串。
2. 再分别用环境变量 `CAD_AGENT_READ_TOKEN` 与 `CAD_AGENT_ACT_TOKEN` 覆盖空字段（`or` 短路，即文件有效时会优先文件）。
3. 读取失败（例如文件语法损坏）会打印形如"读 `agent_tokens.json` 失败：JSONDecodeError: …"的诊断到标准错误，然后继续走环境变量兜底。

`agent_tokens.json.example` 给出了该文件的结构示例，其中 `_说明` 字段明确了两把 token 的职责划分（`read` 只观测、`act` 才能建会话/启动/代答），以及随机值生成方式与环境变量替代方案。

```mermaid
flowchart TD
    Start(["_tokens() 被调用"]) --> FileCheck{"文件存在?"}
    FileCheck -->|否| UseEnv["用环境变量填空"]
    FileCheck -->|是| Load["utf-8-sig 解码 JSON"]
    Load --> LoadOK{"解析成功?"}
    LoadOK -->|否| Warn["stderr 打印失败原因"] --> UseEnv
    LoadOK -->|是| ReadKeys["取出 read / act"] --> Merge["env 覆盖空字段"] --> Done(["返回 {read, act}"])
    UseEnv --> Done
```

**图表来源**
- [make_handoff.py:56-68](file://devtools/make_handoff.py#L56-L68)
- [agent_tokens.json.example:1-5](file://agent_tokens.json.example#L1-L5)

本节来源
- [make_handoff.py:56-68](file://devtools/make_handoff.py#L56-L68)
- [agent_tokens.json.example:1-5](file://agent_tokens.json.example#L1-L5)

## 关键实现细节

### 模板专属段剔除：`_strip_template_only`

模板中所有给仓库读者看的元说明都被包裹在 `<!-- TEMPLATE-ONLY-BEGIN … -->` 与 `<!-- TEMPLATE-ONLY-END -->` 之间。生成时这两个标记之间的**整段内容连同标记一起被切除**，而不是保留一份"这只是模板"的解释。如果起始或结束标记缺失，或者结束标记出现在起始标记之前，就原样返回原文——此时后面会有专门的残留检查来报错，避免静默产出半成品。

### 出生信息注入：`_stamp`

`_stamp(text, base)` 在正文第一个空行之上插入一行出生记录，格式为：

```
> 由 `AGENT_HANDOFF.md` 于 <YYYY-MM-DD HH:MM> 生成（`python devtools/make_handoff.py`）｜服务地址 <base>
> 这份含密钥与凭据：只发给接入方，别提交进仓库、别贴公共日志。
```

随后用正则把连续三个及以上换行压缩成两个换行，消除"剥掉模板段"留下的空白空洞。若全文没有空行，则直接在文末追加。

### 存活探测：`_alive`

`_alive(base)` 向 `<base>/api/agent/hello` 发起一个 HTTP GET（超时 6 秒）。这个端点**不需要任何 token**，只返回端点清单与 MCP 挂载信息；因此它可以作为"服务真活着"的最小探针。返回 200 即为在线，其他情况（连接失败、非 200、异常）一律视为 False。

### 控制台编码修复：`_utf8_stdout`

Windows 上 GBK 控制台的 stdout/stderr 无法打印 `⚠` 等特殊字符。`_utf8_stdout()` 在 `main()` 入口处就把两个流重设为 `encoding="utf-8", errors="replace"`。这样即便服务连不上、提示符里有 Unicode 字符也不会崩溃——而且这段提示偏偏是**最需要看清的那一句**。对于被重定向到文件或以不支持的环境运行的情形，方法抛异常时被整体吞掉。

### 生成主流程

`main()` 的执行次序是：

1. 参数解析 + `_utf8_stdout()`。
2. 模板校验：不存在 → 打印"找不到模板：…"并 `return 1`。
3. 文本载入（UTF-8），扫描三个占位符，缺任何一个 → 打印"模板里少了这些占位…"并 `return 1`。
4. 查 token：任一为空 → 打印"缺 token：…配好 … 或设环境变量 … 再来"并 `return 1`。
5. `--check` 命中 → 打印"模板可生成：3 个占位都在、两把 token 齐备"并 `return 0`（**不写文件**）。
6. 三次字符串替换：`{{BASE_URL}}` ← 已去尾 `/` 的 `--base`，`{{READ_TOKEN}}` ← `read`，`{{ACT_TOKEN}}` ← `act`。
7. 执行 `_strip_template_only`，再套 `_stamp`。
8. 二次校验：正则 `r"\{\{[^}]*\}\}"` 再次搜索剩余占位；或文本中仍存在 `TEMPLATE-ONLY` 片段 → 分别打印"还有没被替换的占位，不写出" / "模板专属段没剥干净，不写出"并 `return 1`。
9. 写出 UTF-8 文件，打印"写了 …（N 字）｜地址 …｜read …XXXXXX｜act …XXXXXX"。
10. 调用 `_alive` 做在线探测，打印"服务在线：这份交接件现在就能用。" 或带 ⚠ 的"… 现在连不上 —— 先起服务……否则对方拿到的是打不开的地址。"
11. 最后打印安全提醒："这份含密钥，已在 .gitignore 里；只发给接入方，别提交、别贴公共日志。"

```mermaid
flowchart TD
    S(["main()"]) --> P["解析参数 + _utf8_stdout"]
    P --> T0{"模板存在?"}
    T0 -->|否| E1["打印找不到模板，返回 1"]
    T0 -->|是| P0["读 UTF-8 文本"]
    P0 --> P1["扫描 {{BASE_URL}}/{{READ_TOKEN}}/{{ACT_TOKEN}}"]
    P1 --> M{"全有?"}
    M -->|否| E2["打印模板里少了这些占位，返回 1"]
    M -->|是| Tok["_tokens() 加载凭据"]
    Tok --> E3{"read+act 全非空?"}
    E3 -->|否| E3b["打印缺 token，返回 1"]
    E3 -->|是| C{"--check?"}
    C -->|是| OK["打印模板可生成，返回 0"]
    C -->|否| R["替换三个占位"]
    R --> Strip["_strip_template_only"]
    Strip --> Stamp["_stamp 注入出生信息"]
    Stamp --> Q1{"还有未替换占位?"}
    Q1 -->|是| E4["打印还有没被替换的占位，返回 1"]
    Q1 -->|否| Q2{"残留 TEMPLATE-ONLY?"}
    Q2 -->|是| E5["打印模板专属段没剥干净，返回 1"]
    Q2 -->|否| W["写出 HANDOFF.local.md"]
    W --> A{"_alive(base)?"}
    A -->|True| OK2["打印服务在线，返回 0"]
    A -->|False| W2["打印连不上提醒，返回 0"]
```

**图表来源**
- [make_handoff.py:89-149](file://devtools/make_handoff.py#L89-L149)

本节来源
- [make_handoff.py:22-88](file://devtools/make_handoff.py#L22-L88)
- [make_handoff.py:89-149](file://devtools/make_handoff.py#L89-L149)

## 使用流程：给第三方 agent 发手稿

完整链路如下：

1. **准备凭据**：把 `agent_tokens.json.example` 复制为 `agent_tokens.json`，填写 `read` / `act` 真实值（也可改用 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN` 环境变量）。该文件已被 `.gitignore` 忽略，确保不落库。
2. **预检**：执行 `python devtools/make_handoff.py --check`，确认"3 个占位都在、两把 token 齐备"且退出码为 0。这一步不会写任何文件，可以反复跑。
3. **确认服务在线**：确保本机任务服务正在监听 `--base` 指定地址；`_alive()` 会探测 `GET /api/agent/hello` 是否 200。
4. **生成**：执行 `python devtools/make_handoff.py [--base URL] [--tokens PATH] [--out FILE]`，得到 `HANDOFF.local.md`。
5. **分发**：只把 `HANDOFF.local.md` 单独发给接入方。**严禁提交进仓库**——`.gitignore` 中已有对应规则，生成器输出末行也会显式重申这一点。

接入方的执行侧可参考同仓工具链：`skills/task_mcp.md` 中的 MCP 客户端七步动线（`list_catalog` → `create_session` → 上传输入 → `start_task` → 轮询事件 → 闸门应答 → 拉取产物），以及 `devtools/agent_probe.py` 给出的"只读自检"脚本——只用标准库与 GET、绝不启动任务、绝不回答闸门，卡在哪一步一目了然。

```mermaid
sequenceDiagram
    participant Dev as "开发机"
    participant Gen as "make_handoff.py"
    participant API as "UMI Work 任务服务"
    participant Client as "第三方 Agent"
    Note over Dev: 1. 准备 agent_tokens.json
    Dev->>Gen: python make_handoff.py --check
    Gen->>API: GET /api/agent/hello (仅生成阶段不调)
    Gen-->>Dev: 退出码 0 + "模板可生成…"
    Note over Dev: 2. 确认服务在线
    Dev->>API: GET /api/agent/hello (预期 200)
    Note over Dev: 3. 生成手稿
    Dev->>Gen: python make_handoff.py --base ...
    Gen->>Gen: 替换占位 + 剥模板段 + 盖出生信息
    Gen->>API: GET /api/agent/hello (存活探测)
    Gen-->>Dev: 写出 HANDOFF.local.md
    Note over Dev: 4. 只发给接入方，不入库
    Dev->>Client: 发送 HANDOFF.local.md
    Client->>API: 按手稿中的地址与凭据调 /api/agent/*
```

**图表来源**
- [make_handoff.py:89-149](file://devtools/make_handoff.py#L89-L149)
- [task_mcp.md:1-20](file://skills/task_mcp.md#L1-L20)
- [.gitignore:57-64](file://.gitignore#L57-L64)

本节来源
- [task_mcp.md:1-20](file://skills/task_mcp.md#L1-L20)
- [.gitignore:57-64](file://.gitignore#L57-L64)

## 依赖关系分析

`devtools/make_handoff.py` 自身只依赖 Python 标准库：

- `argparse`：命令行参数
- `json`：解析 `agent_tokens.json`
- `pathlib`：模板/输出路径解析
- `re`：占位残留检测与多余换行清洗
- `sys`：退出码与 stderr 输出
- `urllib.request`：存活探测

它与外部系统的耦合点只有两处：

1. **文件层**：`AGENT_HANDOFF.md`（模板）、`agent_tokens.json`（凭据）、`HANDOFF.local.md`（生成件）。
2. **网络层**：目标服务的 `/api/agent/hello` 端点。

```mermaid
graph TB
    Script["make_handoff.py<br/>main / _tokens / _stamp<br/>_strip_template_only / _alive"]
    Template["AGENT_HANDOFF.md<br/>{{BASE_URL}}/{{READ_TOKEN}}/{{ACT_TOKEN}}<br/>TEMPLATE-ONLY 段"]
    Tokens["agent_tokens.json<br/>read / act"]
    Out["HANDOFF.local.md<br/>含密钥"]
    API["/api/agent/hello<br/>返回 200 即在线"]
    Ignore[".gitignore<br/>忽略 agent_tokens.json 与 HANDOFF.local.md"]
    Script --> Template
    Script --> Tokens
    Script --> Out
    Script --> API
    Out -.->|不应入库| Ignore
    Tokens -.->|不应入库| Ignore
```

**图表来源**
- [make_handoff.py:17-30](file://devtools/make_handoff.py#L17-L30)
- [.gitignore:57-64](file://.gitignore#L57-L64)

本节来源
- [make_handoff.py:17-30](file://devtools/make_handoff.py#L17-L30)
- [.gitignore:57-64](file://.gitignore#L57-L64)

## 常见问题排查

下表列出最常见的故障现象、脚本输出的**准确文案**与修复方式。

| 症状 | 触发原因 | 脚本输出（stderr） | 修复方式 |
|---|---|---|---|
| 脚本报 `找不到模板：...` | 工作区根下没有 `AGENT_HANDOFF.md` | `找不到模板：{TEMPLATE}` | 把模板文件放到仓库根目录，或用 `cd` 到仓库根再执行 |
| 模板里缺少占位 | 模板被改过，少了某个 `{{X}}` | `模板里少了这些占位（模板被改过？生成件会缺信息）：['{{...}}', ...]` | 在模板中补齐对应 `{{BASE_URL}}` / `{{READ_TOKEN}}` / `{{ACT_TOKEN}}` |
| 缺 token | `agent_tokens.json` 不存在，或文件中 key 为空，且未设置环境变量 | `缺 token：['read'/'act'/'read','act']。配好 {args.tokens} 或设环境变量 CAD_AGENT_READ_TOKEN / CAD_AGENT_ACT_TOKEN 再来。` | 填写 `agent_tokens.json` 的 `read`/`act`，或导出 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN` 环境变量 |
| 模板专属段没剥干净 | 模板中 `TEMPLATE-ONLY-END -->` 写法不对或位置异常，导致 `_strip_template_only` 跳过替换 | `模板专属段没剥干净，不写出` | 确保 `<!-- TEMPLATE-ONLY-END -->` 与 `BEGIN` 严格匹配且结束标记在起始之后 |
| 还有没被替换的占位 | 模板中有形如 `{{XXX}}` 但不在 `PLACEHOLDERS` 白名单内的占位 | `还有没被替换的占位，不写出：['{{...}}', ...]` | 要么把这个新占位加入 `PLACEHOLDERS`，要么把它改写成模板内说明而非待替换键 |
| `--check` 通过了，但生成件地址打不开 | 服务实际监听的端口或主机与 `--base` 不一致；`--base` 末尾 `/` 会被剥离，导致拼接出 `//mcp` 之类的怪地址 | 生成阶段不报错，但末行打印：`⚠ {base} 现在连不上 —— 先起服务（或在 qwen 环境 uvicorn 起 8321），否则对方拿到的是打不开的地址。` | 用 `--base` 显式传入正确的地址；让对方先用 `GET /api/agent/hello` 核对，而不盲信文档里的地址快照 |
| 在 GBK 控制台运行时报 `UnicodeEncodeError` | 控制台编码不是 UTF-8，提示符里的特殊字符打不出来 | 终端异常退出，无稳定文案 | 无需改脚本；`_utf8_stdout()` 已在入口处 `reconfigure(encoding="utf-8", errors="replace")` 兜底。若仍异常，请确认 Python 版本支持 `reconfigure`，或把输出重定向到 UTF-8 终端 |
| `agent_tokens.json` 是 `utf-8-sig` 却仍报 `JSONDecodeError` | 文件被破坏或不是合法 JSON | `读 agent_tokens.json 失败：JSONDecodeError: ...`（后续继续走环境变量兜底） | 修正文件格式；或改用环境变量配置 token |

排查建议的顺序是：**先看退出码 → 再看 stderr 原文 → 最后在 `GET /api/agent/hello` 验证地址本身**。`skills/task_mcp.md` 提供的诊断表也指出：若服务端没配 token 会直接回 `503` 并提示 `agent_tokens`，这表示**整层关闭而非鉴权失败**，需要先让服务端补上 `read`/`act` 或启用相应环境变量。

本节来源
- [make_handoff.py:32-55](file://devtools/make_handoff.py#L32-L55)
- [make_handoff.py:89-149](file://devtools/make_handoff.py#L89-L149)
- [task_mcp.md:14-20](file://skills/task_mcp.md#L14-L20)

## 小结

`devtools/make_handoff.py` + `AGENT_HANDOFF.md` 构成了一套"**模板入库、凭据隔离**"的最小可行交接物流水线：

- 模板只含 `{{BASE_URL}}` / `{{READ_TOKEN}}` / `{{ACT_TOKEN}}` 三处占位与一段 `TEMPLATE-ONLY` 元说明。
- 生成时用 `_tokens` 按"文件 → 环境变量"优先级取值，并用 `utf-8-sig` 兼容 Windows BOM。
- 用 `_strip_template_only` 整段删除模板专属段，用 `_stamp` 注入带时间戳与服务地址的出生信息块。
- 用 `_alive` 探测 `GET /api/agent/hello` 回 200，给出"现在就能用"或"连不上"的二分结论。
- 所有分支都以明确的退出码和 stderr 文案报告成败，`--check` 提供零副作用的预检能力。

配合 `skills/task_mcp.md` 的七步 MCP 动线与 `devtools/agent_probe.py` 的只读自检脚本，即可完成一次完整的"拿到手稿 → 跑通自述 → 拉取任务 → 拉取产物"的端到端接入。

[本节为总结性内容，不直接分析具体代码文件，故不附章节来源。]