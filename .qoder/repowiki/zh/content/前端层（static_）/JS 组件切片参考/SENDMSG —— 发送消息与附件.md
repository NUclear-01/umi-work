# SENDMSG —— 发送消息与附件

<cite>
**本文档引用的文件**
- [static/app.js](file://static/app.js)
- [tests/frontend/SENDMSG.js](file://tests/frontend/SENDMSG.js)
- [README.md](file://README.md)
- [server.py](file://server.py)
- [agent_api.py](file://agent_api.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件：agentMessageFor()](#核心组件agentmessagefor)
4. [拼接规则详解（六条分支）](#拼接规则详解六条分支)
5. [架构总览：消息如何从输入框走到模型](#架构总览消息如何从输入框走到模型)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

在「umi-work」前端中，用户点击“发送”或按下 Enter 后，真正传给模型的文本并不等于用户在输入框里敲的字。`agentMessageFor(text, uploadedNames, prefix)` 是这条链路的**最终出口**——它负责把三块素材拼成一句让模型能看懂的话：

- `text`：用户在输入框中打的字；
- `uploadedNames`：本轮随消息一并上传的文件名列表；
- `prefix`：CAD 选区信息前缀，形如 `[selected: 1F(LAYER_A)<Polyline>] `。

这个函数的意义在于：**它是唯一决定“发给模型的那句话是什么”的地方**。函数被刻意写成纯函数（default argument 才去读全局选区），因此可以被单元测试隔离验证。对应的测试位于 `tests/frontend/SENDMSG.js`，覆盖了六种边界情况。

## 项目结构定位

`agentMessageFor()` 与它的调用方 `send()` 集中在前端主脚本的“发送消息”段落（`[SENDMSG-BEGIN]` 至 `[SENDMSG-END]` 注释块）。`send()` 负责状态管理、附件上传、UI 交互；`agentMessageFor()` 只做一次不可变拼接。

```mermaid
graph TB
    subgraph "用户输入"
        Input["msgInput 文本输入框"]
        AttachBtn["attachBtn 附加按钮"]
        FileInput["fileInput 隐藏文件选择器"]
    end

    subgraph "静态/app.js 发送链路"
        Send["send() 发送入口"]
        UploadPending["uploadPendingAttachments() 逐个上传"]
        AgentMsg["agentMessageFor(text, uploadedNames, prefix) 纯函数"]
        ZwcadPrefix["zwcadSelectionPrefix() 读取选区"]
    end

    subgraph "后端 /api/chat"
        SSE["SSE 流式响应"]
    end

    subgraph "uploads/"
        UplaDir["会话级 uploads/ 目录"]
    end

    Input --> Send
    AttachBtn --> FileInput
    FileInput --> Send
    Send --> UploadPending
    UploadPending --> AgentMsg
    Send --> AgentMsg
    AgentMsg --> ZwcadPrefix
    AgentMsg -->|POST message+image_urls| SSE
    UploadPending --> UplaDir
```

**图表来源**
- [static/app.js:5420-5520](file://static/app.js#L5420-L5520)
- [static/app.js:5558-5574](file://static/app.js#L5558-L5574)

**章节来源**
- [README.md:1-156](file://README.md#L1-L156)
- [static/app.js:5444-5453](file://static/app.js#L5444-L5453)

## 核心组件：agentMessageFor()

### 函数签名与职责

`agentMessageFor(text, uploadedNames, prefix = zwcadSelectionPrefix())` 有三个参数：

| 参数 | 类型 | 是否必填 | 默认值 | 作用 |
| --- | --- | --- | --- | --- |
| `text` | string | 否 | — | 用户输入的正文，经 `trim()` 后传入 |
| `uploadedNames` | string[] \| undefined | 否 | `undefined` → `[]` | 已上传成功的文件名列表 |
| `prefix` | string | 否 | `zwcadSelectionPrefix()` | CAD 选区前缀 |

函数体内先做容错赋值 `const names = uploadedNames || [];`，确保即便上层传了 `undefined` 也不会抛错。随后按是否有附件走两条完全不同的分支：无附件时直接返回 `prefix + text`；有附件时再生成 `uploads/<filename>` 形式的相对路径列表，并附带明确的工具提示或可执行说明。

### 代码片段路径

- 函数定义与三条分支逻辑：[static/app.js:5444-5453](file://static/app.js#L5444-L5453)
- 调用点（包裹进 `body.message`）：[static/app.js:5507](file://static/app.js#L5507)
- 测试用例（全部边界断言）：[tests/frontend/SENDMSG.js:1-35](file://tests/frontend/SENDMSG.js#L1-L35)

**章节来源**
- [static/app.js:5444-5453](file://static/app.js#L5444-L5453)

## 拼接规则详解（六条分支）

### 规则一：无前缀、无附件 —— 原样返回用户原文

当 `names` 为空数组时，直接返回 `prefix + text`。若 `prefix` 也是空字符串（未启用 CAD 选区），则原话一个字都不改，不做任何系统注入。

测试依据见 `eq(agentMessageFor("把阈值改成 120", [], ""), "把阈值改成 120")`，断语为"纯文本原样送"。

### 规则二：有前缀 —— 前缀必须出现在最前，后面再接用户原文

前缀来自 `zwcadSelectionPrefix()`，其格式由选中实体拼装：句柄 + `(` + 图层名 + `)` + `<` + 类型 + `>`，并用逗号连接，外层包上 `[selected: ...] `，末尾自带一个空格。若无句柄则退化为原始 handle 列表。

关键约束：**前缀永远在字符串第一个字符的位置**，即无论是否附带附件，`result.startsWith(prefix)` 都必须为真。

测试依据见：
- `eq(agentMessageFor("看这几根", [], P), P + "看这几根")` —— 选中信息在最前面；
- `eq(both.startsWith(P), true)` —— 附件分支同样保证前缀在最前。

### 规则三：文本 + 附件 —— 保留原话，附加相对路径并显式写出工具名

当既有人工写的 `text`，又有非空的 `uploadedNames` 时，函数生成两行：第一行是 `prefix + text`，第二行以 `[系统提示：用户已上传文件 <fileList>，可用 read_uploaded_image / list_uploads 工具查看]` 的形式告诉模型**去哪里读、用什么工具读**。

其中 `fileList` 是 `[...names].map(n => \`uploads/${n}\`).join(", ")` 的结果，即所有文件名统一加上 `uploads/` 前缀后用逗号加空格连接。这是**绝对不输出本机绝对路径**的保证点：路径前缀写死为 `uploads/`。

为什么必须同时给出 `read_uploaded_image` 和 `list_uploads`？因为附件可能是图片（用前者直接解析）也可能是其他二进制（用后者列出目录下所有文件再逐一判断）。

测试依据见 `has(both, "uploads/input.igs")` 与 `has(both, "read_uploaded_image / list_uploads")`。

### 规则四：只发文件 —— 用户没打字也要有可执行说明

当 `text` 为空字符串且 `uploadedNames` 非空时，函数返回 `${prefix}用户上传了文件 ${fileList}（路径见上），请分析并处理。`。这里的关键设计意图是：**绝对不能把空消息发给模型**，否则模型会对着空白瞎猜。于是系统替用户补充了一句自然语言声明 + 一个明确的可执行动词“请分析并处理”。

注意此时**不会出现** `[系统提示：...]` 标记——那行属于“用户还说了话”的场景，语义不应被误用。断言 `eq(only.includes("系统提示"), false)` 正是校验这一点。同时 `P`（选区前缀）也必须存在，即“只发文件时选中信息也不能丢”。

### 规则五：多个附件的顺序必须严格保持

附件顺序由 `uploadedNames` 的插入顺序决定，而该数组由 `uploadPendingAttachments()` 依次遍历 `attachments` 并 push 结果构造而成。每个失败位次留 `null`，再由 `filter(Boolean).map(...)` 去除失败项——**顺序不变**。测试覆盖了三文件场景：`agentMessageFor("q", ["z.igs", "a.igs", "m.igs"], "")` 的输出必须包含 `uploads/z.igs, uploads/a.igs, uploads/m.igs`，断语为“顺序不许变”。

这保证了下游模型按从左到右的顺序引用文件，避免因 JSON 对象属性枚举无序（此处是数组所以有序）导致的歧义。

### 规则六：空文本 + 空附件等价于只剩前缀

当两者都为空时，回到规则一的分支，结果是纯 `prefix`。由于外层 `send()` 有 `if (!text && !attachments.length) return;` 提前拦截，这个分支实际上只在单元测试中被触发。注释明确写着：“`send()` 上层已拦住，这里别自己加戏”，即**绝不在这里额外补任何文案**。

### 健壮性：`uploadedNames` 为 undefined 不抛错

第 `names = uploadedNames || []` 一行完成了 nullish 保护。`eq(agentMessageFor("x", undefined, ""), "x")` 断语“`uploadedNames` 缺失不炸”即为契约验收点。此后 `names.length` 安全为 `0`，走第一条分支，返回 `"x"`。

### 拼接规则总表

| 输入条件 | `names.length` | 输出形态 | 是否含工具名 |
| --- | --- | --- | --- |
| 无附件、无前缀 | 0 | `text` | 否 |
| 无附件、有前缀 | 0 | `prefix + text` | 否 |
| 有文本 + 有附件 | >0 | `prefix + text\n[系统提示：...] 可用 read_uploaded_image / list_uploads` | 是 |
| 只有附件（text 为空） | >0 | `prefix + 用户上传了文件 uploads/x, ..., 请分析并处理` | 否 |
| `uploadedNames` 为 `undefined` | 按 `[]` 处理 | `text`（或 `prefix + text`） | 否 |
| 空文本 + 空附件 | 0 | 仅 `prefix` | 否 |

**章节来源**
- [static/app.js:5444-5453](file://static/app.js#L5444-L5453)
- [static/app.js:5507](file://static/app.js#L5507)
- [tests/frontend/SENDMSG.js:1-35](file://tests/frontend/SENDMSG.js#L1-L35)

## 架构总览：消息如何从输入框走到模型

下图展示从用户输入到模型收到完整消息的完整时序。`send()` 是先决条件编排者，`agentMessageFor()` 是纯装配器，`uploadFile()` 负责持久化到服务端 `uploads/`。

```mermaid
sequenceDiagram
    participant User as "用户"
    participant UI as "send()"
    participant Uploader as "uploadPendingAttachments()"
    participant Server as "/api/upload/{sid}"
    participant Model as "/api/chat/{sid} (SSE)"
    participant FS as "会话 uploads/"

    User->>UI: 点击发送 / 回车
    UI->>UI: trim() 取 text，复制 pendingAttachments
    UI->>UI: if(!text && !attachments) return 拦截
    UI->>UI: busy=true；禁用 sendBtn；清空输入框
    UI->>Uploader: 提交附件列表
    loop 每个附件
        Uploader->>Uploader: size > MAX_UPLOAD_BYTES ? toast 跳过
        Uploader->>Server: POST FormData(file,name)
        alt 成功
            Server-->>Uploader: {filename,size_bytes,path,...}
            Uploader->>FS: 写入会话 uploads/
        else 失败
            Uploader-->>Uploader: uploadResults 留 null
        end
    end
    Uploader-->>UI: uploadResults（失败位= null）
    UI->>UI: uploadedNames = results.filter(Boolean).map(r=>r.filename)
    UI->>UI: image_urls = 同步按位回填图片预览 path
    UI->>UI: addUserMsg(displayText)
    UI->>UI: agentMessageFor(text, uploadedNames) 生成 model 消息
    UI->>Model: POST { message, image_urls }
    Model-->>UI: SSE 事件流 -> handleEvent -> addAgentBubble
    UI->>UI: finally: busy=false 恢复 sendBtn
```

**图表来源**
- [static/app.js:5454-5520](file://static/app.js#L5454-L5520)
- [static/app.js:5558-5574](file://static/app.js#L5558-L5574)
- [static/app.js:5621-5630](file://static/app.js#L5621-L5630)

### 发送流程的状态机

`send()` 通过一个布尔标志 `busy` 与 DOM 属性配合，形成“已锁定—处理中—完成”的状态转换：

```mermaid
stateDiagram-v2
    [*] --> 空闲
    空闲 --> 锁定 : "send() 开始：busy=true，sendBtn.disabled=true，showStopButton()"
    锁定 --> 上传中 : "await uploadPendingAttachments()"
    上传中 --> 联网 : "fetch /api/chat （SSE 流式消费）"
    联网 --> 空闲 : "finally 释放 lock（disabled=false，hideStopButton，refreshStats）"
    联网 --> 出错 : "catch：bubble.classList.add('error')"
    出错 --> 空闲 : "finally 同上"
```

**图表来源**
- [static/app.js:5468-5520](file://static/app.js#L5468-L5520)

### 三个禁用态及其 DOM 表现

| 原因 | 设置入口 | DOM 变化 |
| --- | --- | --- |
| 正在发送（`busy === true`） | `send()` 首行 `if (busy) return;` 短路 | `sendBtn.disabled = true`；`sendBtn.classList.add("hidden")`，显示停止按钮 |
| 尚未完成检查点校验（任务模式应答） | `lockInput("任务执行中，请等待…")` | `msgInput.disabled = true`；`attachBtn.disabled = true`；`inputBar.classList.add("locked")` |
| 网络断开 / SSE 解析失败 | `catch(e)` 分支 | 气泡追加 `error` class，提示“请求失败：{e.message}” |

此外还有两类“半永久”禁用：`lockInputReadonly()` 会在 `inputBar` 加 `readonly` 并显示只读提示栏 + “新建任务”按钮，用于**任务已结束**（`taskStateOf(s.status)` 非未完结状态）或服务端 `/api/chat` 对只读会话直接拒绝的情况。对应 `unlockInput()` 会把 `readonly` / `locked` 都移除、重新启用所有控件并把焦点放回输入框。

**章节来源**
- [static/app.js:886-925](file://static/app.js#L886-L925)
- [static/app.js:1225-1432](file://static/app.js#L1225-L1432)
- [static/app.js:4625-4684](file://static/app.js#L4625-L4684)
- [static/app.js:5552-5559](file://static/app.js#L5552-L5559)

## 依赖关系分析

`agentMessageFor()` 对外部环境只有**一个**隐式依赖：`zwcadSelectionPrefix()`。这正是它把 `prefix` 作为参数传入的原因——如果函数自己去读全局变量 `zwcadSelection`，就无法在不启动真实 ZWCAD COM 桥的情况下进行单元测试。

```mermaid
classDiagram
    class agentMessageFor {
        +string text
        +string[] uploadedNames
        +string prefix
        +拼接并返回 字符串
    }

    class zwcadSelectionPrefix {
        +bool active
        +handles[]
        +entities[]
        +返回值 "[selected: ...] "
    }

    class send {
        +sessionId
        +busy
        +pendingAttachments
        +调用 agentMessageFor()
    }

    class uploadPendingAttachments {
        +attachments[]
        +返回值 uploadResults[]
        +MAX_UPLOAD_BYTES
    }

    class server {
        +"/api/upload/{sid}"
        +"uploads/ 目录"
        +MAX_UPLOAD_BYTES
    }

    send --> agentMessageFor : "传递 text 与 uploadedNames"
    agentMessageFor --> zwcadSelectionPrefix : "默认参数求值"
    send --> uploadPendingAttachments : "批量上传"
    uploadPendingAttachments --> server : "POST FormData"
```

**图表来源**
- [static/app.js:5424-5453](file://static/app.js#L5424-L5453)
- [static/app.js:5454-5520](file://static/app.js#L5454-L5520)
- [server.py:2011](file://server.py#L2011)

### 与上传区域的协作关系

| 关注点 | 归属模块 | 实现位置 |
| --- | --- | --- |
| 添加附件（按钮 / 粘贴图片） | 静态资源 `app.js` 附件段 | [static/app.js:5280-5340](file://static/app.js#L5280-L5340) |
| 附件预览渲染与删除 | 静态资源 `app.js` | [static/app.js:5322-5340](file://static/app.js#L5322-L5340) |
| 单个文件大小上限拦截（50 MB） | 静态资源 `app.js` | [static/app.js:5558-5574](file://static/app.js#L5558-L5574) |
| 实际写入后端 `uploads/` | 服务端路由 | [server.py:2011](file://server.py#L2011)、[agent_api.py:729](file://agent_api.py#L729) |
| 上游拦截：无任何内容直接放弃 | `send()` 前置判断 | [static/app.js:5465-5467](file://static/app.js#L5465-L5467) |

注意 `agentMessageFor()` 接收的 `uploadedNames` 已经过 `uploadResults.filter(Boolean)` 过滤——这意味着**即使某个附件上传失败（对应 `null` 位），也只会导致该文件不出现在提示词里，不会造成错位**。不过由于 `filter(Boolean)` 本身会压缩掉 `null`，`sendMessage` 之前用 `slice()` 拷贝的 `attachments` 索引与 `uploadedNames` 长度不再一对一，所以 `image_urls` 的构建必须通过 `attachments.forEach((att, i) => ... uploadResults[i])` 这种按索引回查的方式，而不是直接按同一数组下标访问。

**章节来源**
- [static/app.js:5558-5574](file://static/app.js#L5558-L5574)
- [static/app.js:5473-5488](file://static/app.js#L5473-L5488)

## 性能考量

`agentMessageFor()` 本身是 O(n)，n 为附件数量。在当前设计中附件数极少（通常是 1~2 张图片），成本可忽略不计。值得注意的两个开销点：

1. **字符串拼接发生在每次发送时**：`send()` 在每轮请求开头都调用一次 `agentMessageFor()`，没有缓存，但代价极低。
2. **上传阶段可能阻塞 UI**：`uploadPendingAttachments()` 使用 `for...of` + `await` 逐个串行上传，意味着大文件或慢网络会让整个界面停留在“锁定”状态（`busy` 期间输入框禁用、显示停止按钮）。若将来支持批量并发上传，需要把 `sendTaskReply` 中的 `lockInput("任务执行中，请等待…")` 与当前 `send()` 的锁定语义对齐，避免任务模式下的重复锁定冲突。

另外，`MAX_UPLOAD_BYTES`（50MB）在前端与后端两处各有一份常量副本（`static/app.js` 注释明确指出要与 `server.py` 保持一致），前端先行拦截可以大幅减少无效的网络往返，降低 413 错误率。

## 故障排查指南

### 问题一：发给模型的是空消息

**现象**：日志看到 `/api/chat` 的 `message` 字段为空。
**排查路径**：确认外层 `send()` 的 `if (!text && !attachments.length) return;` 是否被绕过；其次检查 `uploadPendingAttachments()` 是否把所有附件都打回了 `null`（例如全部超过 50MB），导致 `uploadedNames` 为空从而走了“纯前缀”分支，而前缀恰也为空。参考 `sendTaskReply()` 的检查点分流逻辑，任务模式下自由文本可能被吞掉——它会 toast 提示“这一问要在参数表单里填”，然后返回 `true` 接管发送，**根本不经过** `/api/chat`。

### 问题二：附件顺序乱了

**现象**：模型按错误的文件顺序读取，例如本该先读 `a.igs` 却读到 `b.png`。
**排查路径**：确认 `uploadedNames` 不是通过 `Object.keys(uploadResults)` 之类无序 API 取的——应使用 `uploadResults.filter(Boolean).map(...)`；并且不要对 `pendingAttachments` 重新排序。

### 问题三：消息里出现了本地绝对路径

**现象**：提示词里出现磁盘盘符或 `/mnt/...` 之类路径。
**排查路径**：绝对不该发生，因为 `agentMessageFor()` 只用反引号模板硬编码 `` `uploads/${n}` ``。若出现，说明另有拼接路径，应搜索 `message:` 相关的 `JSON.stringify` 调用，而非修改本函数。

### 问题四：`uploadedNames` 缺失报错

**现象**：`TypeError: Cannot read properties of undefined (reading 'length')`。
**排查路径**：函数第 `const names = uploadedNames || [];` 已兜底，若仍抛出，说明调用方不是经过 `agentMessageFor` 而是直接操作了 `uploadedNames`。核对调用点 [static/app.js:5507](file://static/app.js#L5507)。

### 问题五：发送过程中无法再次点击

**现象**：点击发送后按钮消失，只能等结束。
**行为说明**：这是预期状态。`send()` 设置 `busy = true`、隐藏发送按钮并显示停止按钮；`finally` 块保证无论成功、异常都会释放。若 `finally` 未执行（页面关闭/崩溃），需刷新重试。

**章节来源**
- [static/app.js:5465-5520](file://static/app.js#L5465-L5520)
- [static/app.js:5552-5559](file://static/app.js#L5552-L5559)

## 结论

`agentMessageFor()` 是一个极简但关键的路由桩：它以一条 `names.length` 判断把“纯文本”、“文本+附件”、“只发文件”三种情形彻底分开，并通过固定模板保证三点硬性约束——前缀恒在最前、附件路径恒为 `uploads/` 相对路径、`undefined` 视作无附件。配合 `send()` 的前置拦截、`uploadPendingAttachments()` 的逐位填充以及 `tests/frontend/SENDMSG.js` 的七条断言，整个“发消息 + 带附件”链路形成了清晰的契约与完备的回溯能力。

对于使用者而言，只需记住一句话：只要你在输入框打了字并点了发送，无论你是否拖入了附件，模型收到的都会是一句**语义完整的指令**，而不是“用户原话 + 一堆静默文件”。