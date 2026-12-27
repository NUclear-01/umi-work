# UMI Work V3 测试说明与唯一测试清单

> **本文档是全部自动化测试的唯一清单真值**（框架与任务文档只链接到这里，不另抄清单）。
> `tests/app/test_docs_sync.py` 会自动核对磁盘上的测试文件与本文登记的路径完全一致，并检查文档引用的模块文件真实存在。
> 设计理念与红线依据见 [`01-design-philosophy.md`](01-design-philosophy.md) §10 与 [`../task/docs/01-framework-architecture.md`](../task/docs/01-framework-architecture.md)。

---

## 1. 测试栈与运行方法

- **Python**：只用标准库 `unittest`（不需要 pytest），测试统一放在仓库根 `tests/` 下。
- **前端纯逻辑**：Node 内置测试运行器 `node --test`（`tests/frontend/*.test.mjs`），**零 npm 依赖、不装任何 node_modules**。
- **解释器**：Windows 下本仓库全依赖环境用 conda `qwen` 环境的 Python（例如 `C:\Users\<用户名>\miniconda3\envs\qwen\python.exe`；PATH 里的裸 `python` 若是商店占位符会报错退出）。所有 Python 进程启动加 `-X utf8`。
- 启动测试时的 `sys.path` 由 `tests/support.py:ensure_repo_path()` 或测试文件顶部代码引导：仓库根 `R` 在前，`R/task` 也在其中（使 `host.*`、`chat.*`、`tests.*`、`framework` 都能导入）。

一键运行（在仓库根目录执行）：
```bash
# 跑全部（Python unittest discover + Node --test）
python -X utf8 tools/run_tests.py

# 只跑 Python / 只跑前端
python -X utf8 tools/run_tests.py py
python -X utf8 tools/run_tests.py js

# 也可直接用标准库 discover
python -X utf8 -m unittest discover -s tests -t . -v

# 每个 Python 测试文件也可独立直接执行（文件底部均有 unittest.main()）
python -X utf8 tests/app/test_auth_sessions_handoff.py

# 前端纯逻辑测试单独运行
node --test tests/frontend/forms_and_workflow.test.mjs tests/frontend/trace_reducer.test.mjs
```

## 2. 测试安全与验收边界原则

- **不碰用户真实配置与运行数据**：凡涉及配置读写的测试一律用临时 JSON 路径或注入 `config_provider/config_writer`（`AuthManager`、`config_store` 测试前后核对真实 `settings.local.json` 字节不变）；会话根目录一律注入临时 `SessionStore`。
- **不调真实 LLM**：所有任务/Manager 模型交互用 `tests/support.py:ScriptedLLM`（实现 OpenAI 兼容 `chat.completions.create` 接口，支持流式/非流式、工具调用与请求消息记录）按剧本回答。临时任务包放在系统 `tempfile` 临时目录，测完自动清理。
- **MCP 真连接测试用真实网络栈**：`test_mcp_live.py` 在 `127.0.0.1` 的临时空闲端口真实启动 `uvicorn.Server`，用官方 MCP Python 客户端 `streamablehttp_client`（或新版别名）与 `ClientSession` 走 HTTP 协议实测连接，不是 mock。
- **实机边界**：自动化测试覆盖离线逻辑、声明契约、权限与持久化、MCP 协议连通；**涉及 ZWCAD 真实联动、真实大模型表现、真实长算例的最终实机验收由用户手动完成**（手动验收清单见 [`03-project-status.md`](03-project-status.md) §5）。

## 3. 公共测试设施（非测试文件，不直接跑）

- `tests/support.py`：`ensure_repo_path()`、`temp_dir()` 临时目录上下文管理器、`ScriptedLLM` 脚本化假模型（`push` 追加剧本、`factory()` 作为 `Ports.client_factory` 或返回 OpenAI 兼容客户端对象注入 `manager_client`，`requests` 记录每次模型收到的完整 messages 供 harness 断言）。
- `tests/framework/_util.py`：`write_task_pkg(...)` 在临时目录写出最小合法 `task.yaml` + `flow/steps.yaml` + 步骤文件夹与文件，返回带 `pkg_dir/flow_dir/form_path` 的 `entry` 字典（显式传给 `build_workflow`，不依赖全局注册表状态）。

---

## 4. Python 测试清单（`unittest`）

### A. 三层架构与文档/静态守门（`tests/app/`）

#### `tests/app/test_architecture_boundaries.py`
**旨在守住的底线**：设计者两条核心思想（chat/task 双路分离、task 应用/框架/任务三层解耦与单向依赖）不被后续修改悄悄破坏。全部用 AST 静态扫描与公开导出检查，不 import 任务模块、不触发任务执行。

- `FrameworkBoundaryTests.test_framework_directory_clean`：框架目录不再残留 `config.py`/`settings.py`/`pyenv.py`/`paths.py`/`testing.py`/`ports/` 包/`authoring/`/`store/`/`runtime/relay.py`，且必备契约文件（`api.py`、`ports.py`、五范式文件、`runtime/forms.py`、`spec/load.py`）齐全。
- `FrameworkBoundaryTests.test_framework_imports_and_vocabulary_clean`：框架 AST 中零 `host`/`chat`/`tasks` 静态 import；字符串常量不含 `settings.json`/`settings.local.json`/`zwcad`/`cad_python`/`sessions_root`/`occ.core`；无 `TaskContext` 类定义或 `pending_import` 标识符。
- `FrameworkBoundaryTests.test_framework_public_api_complete_and_stepio_whitelist`：`framework.api.__all__` 覆盖全部契约导出符号且不含 `TaskContext`/`RunContext`/`cad_python`；`StepIO` 公开非下划线属性集合与 21 项白名单严格相等（不多不少）。
- `TaskBoundaryTests.test_task_packages_exist`：`task/tasks/` 下恰好是约定的 3 个示例任务包目录（无多出来的未声明目录）。
- `TaskBoundaryTests.test_task_root_layout_only_contract_and_flow`：每个任务包根目录只有 `task.yaml`、声明的 `form.py`/`env.py`、`flow/`（或 README/`__pycache__`），不允许顶层 `domain/`、`runtime/` 等目录死灰复燃。
- `TaskBoundaryTests.test_task_imports_and_private_access`：任务代码只 import `framework.api`（禁 `framework.runtime` 等内部子模块），不 import `host`/`chat`/其它任务包，不访问 `io._xxx` 私有件；`step.py`/`form.py` 不调用 `exec`/`eval`/`exec_module` 执行上传代码。
- `ChatAndHostBoundaryTests.test_chat_does_not_import_framework_or_tasks`：`chat/` 零 `framework`/`tasks` import，且所有 chat 内部模块引用都用 `chat.xxx` 或相对导入（无裸 `import tools` 式导入）。
- `ChatAndHostBoundaryTests.test_host_does_not_directly_import_task_packages`：应用层后端 `host/` 不直接 `import tasks.<id>` 加载任务代码（必须经 `framework.api` 装载）。
- `ChatAndHostBoundaryTests.test_legacy_files_removed`：旧 `task/tests`、`task/devtools`、旧版宿主内嵌 agent API 模块、旧版 chat skill 说明书、旧清单 `*-inventory.json` 已彻底删除。

#### `tests/app/test_auth_sessions_handoff.py`
**旨在测什么**：应用层基座模块的安全与正确性——密码哈希与角色守卫、配置原子写且不污染真实 local 文件、会话分根与 owner 隔离、事件日志合并落盘、RelayQueue 状态机互斥、分段交接拷贝与防穿越、路径工具安全、产物播报脱敏不伤 URL。

- `AuthTests.test_hash_format_and_verify`：PBKDF2 哈希格式不含明文、同密码两次哈希盐不同、正误密码校验与非法哈希容错正确。
- `AuthTests.test_bootstrap_creates_admin_once_via_writer`：首次无用户时经注入 writer 写入 admin 哈希并返回一次初始密码，第二次幂等不再重置。
- `AuthTests.test_login_logout_and_admin_guard`：正确密码登录、登出后 token 失效、普通用户过 `require_user` 但访问 `require_admin` 抛 403、未登录抛 401、错误密码拒绝。
- `AuthTests.test_bearer_token_and_legacy_access_id`：Bearer token 头与旧 `cad_agent_access` cookie 兼容通道可识别，错误 Access ID 拒绝。
- `ConfigStoreIsolationTests.test_local_override_atomic_and_no_real_file_touch`：在临时模板/local 路径下测试覆盖合并、分段更新、删除与 `.tmp` 清理，真实 `settings.local.json` 字节不变。
- `SessionStoreAndEventLogTests.test_kind_separation_and_owner_filter_and_relative_paths`：chat/task 落在不同根目录，`session.json` 字段各自专属（task 无 `zwcad_bindings`/`messages`），owner 过滤与 `include_all` 正确，拒绝 `..` sid 越界。
- `SessionStoreAndEventLogTests.test_event_log_merges_streaming_reasoning_and_persists`：`TaskEventLog` 对同 channel/round 连续未完成的 `task_reasoning` 合并落盘， flush 后磁盘完整，重开实例 `read_all()` 还原完整思考文本。
- `RelayQueueTests.test_propose_dedupe_cancel_drain_state_machine`：同 target 同文案重复 propose 幂等去重、queued 可 cancel 且 drain 为空、drain 后再 cancel 返回 `already_delivered` 绝不谎报、导出导入状态保持。
- `RelayQueueTests.test_empty_relay_rejected`：空文本或空目标会话不允许入队。
- `HandoffTests.test_match_copy_lineage_and_security`：按上游产物目录匹配 `files`/`patterns`，缺项记入 `missing`；交接原子拷入目标 `uploads/`、记录 `lineage` 与 `handoff_files`、不污染目标 workdir；拒绝跨 kind、自交接与 `../` 文件名。
- `HandoffTests.test_strip_timestamp_canonicalizes_and_picks_latest`：当 `inputs.strip_timestamp=true` 时，带时间戳的上游产物匹配并还原为原名拷入 `uploads/`、同名多份取时间戳最新一份、不匹配无关下游产物且 `missing` 为空。
- `HandoffTests.test_presets_select_files_cleanup_stale_and_record_choice`：声明 `inputs.presets` 后按指定继承档位只拷该档文件、写入 `uploads/.handoff_choice.json`；切换到更小档位时清掉上次 handoff 拷入但不再需要的文件且不碰用户手动上传文件；未知 preset id 抛 ValueError；候选接口按每个来源会话分别计算 `preset_match`（各档位 ok/missing 与整体可用性）。
- `PathsSecurityTests.test_safe_rel_path_and_inside_task_package`：`safe_rel_path`/`resolve_under` 拒绝绝对路径与 `..` 逃逸，`inside_task_package` 拒绝含路径分隔符的非法 `task_id`。
- `PathsSecurityTests.test_task_run_mask_keeps_urls_and_hides_drive_paths`：`TaskRun.mask` 的盘符脱敏只命中真正的 Windows 路径，`http(s)://`、`s3://` 等 URL 原样保留（修复前 `https://example.com/api/v1` 会被撕成 `httpv1`，并随事件永久写进 `events.jsonl`）。

#### `tests/app/test_interpreters.py`
**旨在测什么**：应用层解释器槽位解析规则（`Ports.resolve_python` 注入值的来源）正确且只在应用层读配置。
- `InterpreterSlotTests.test_configured_slots_resolve_and_unknown_raises`：按 `default_python_slot` 与 `pythons` 表解析槽位路径，空槽回退默认，未配置的具名槽抛带已配槽位提示的 `ValueError`。
- `InterpreterSlotTests.test_configured_missing_file_for_named_slot_raises`：具名槽配置了不存在的 exe 路径时明确报错而非悄悄用错解释器。
- `InterpreterSlotTests.test_env_var_overrides_slot`：槽位对应环境变量指向已存在的解释器文件时优先于配置文件路径。

#### `tests/app/test_frontend_static.py`
**旨在测什么**：前端三条红线中的静态资产红线与 ESM 工程质量（logo/sprite 不动、无旧单文件残留、模块语法和相对 import 路径都能真实解析）。
- `FrontendStaticTests.test_symbols_and_logos_preserved`：`index.html` 内恰好有 50 个约定的 `<symbol>` id，sprite 内无 `<image>`/`.png`，4 个 logo 文件存在且 HTML 引用 logo。
- `FrontendStaticTests.test_no_inline_handlers_and_esm_entry`：无 `onclick=` 等内联事件属性，引用 `/js/main.js` 模块入口、无 `/app.js` 引用，旧 `app.js` 文件已删除。
- `FrontendStaticTests.test_esm_syntax_and_relative_imports_resolve`：用 `node --input-type=module --check` 逐个检查 `host/static/js/` 下全部 ES 模块语法零错误，且所有相对 `import` 路径在磁盘上真实存在。
- `FrontendStaticTests.test_form_explanations_live_in_help_popovers_not_surface`：表单说明文字（hint/intro/草稿恢复提示）收进蓝色 `?` 弹层，不平铺在表单表面；表单分组配图走 `image` 图片渲染而非“配图：路径”文字。
- `FrontendStaticTests.test_user_account_controls_inside_settings_not_sidebar`：账号徽标与退出按钮移入设置弹窗内部，主侧栏底部不再常驻显示。

#### `tests/app/test_docs_sync.py`
**旨在测什么**：文档、测试清单与代码路径不漂移（用户要求文档写清每个 test 测什么、不能残留假路径）。
- `DocsSyncTests.test_required_docs_exist_and_non_trivial`：7 份核心文档与根 `README.md` 存在且有实质内容。
- `DocsSyncTests.test_testing_doc_lists_exactly_disk_tests`：磁盘上 `tests/**/test_*.py` 与 `tests/frontend/*.test.mjs` 集合与本文档反引号登记集合双向完全相等（多一个少一个都报错）。
- `DocsSyncTests.test_docs_reference_real_module_files`：`docs/` 与 `task/docs/` 反引号里出现的 `host/...py`、`chat/...py`、`task/framework/...py` 路径全部在磁盘真实存在（杜绝引用已删或拼错的文件）。
- `DocsSyncTests.test_no_stale_architecture_paths_in_docs`：文档不含已废弃的旧框架子目录前缀、旧脚手架脚本文件名等历史幽灵路径。
- `DocsSyncTests.test_all_task_yamls_valid_keys_and_declared_files`：3 个示例任务包的 `task.yaml` 只用白名单键、`id` 与目录名一致，声明的 `form`/`env`/`status` 文件都存在。

### B. 后端集成与真实 MCP 客户端（`tests/app/`）

#### `tests/app/test_backend_api.py`
**旨在测什么**：应用层 HTTP 全链路——认证与角色权限、会话归属隔离、分段接续接口、任务真实 `RunHandle` 跑通表单导入与应答并持久化，以及**后端重启后从磁盘恢复完整历史事件**（用户 Q5 痛点）。
- `BackendApiTests.test_auth_roles_owner_isolation_and_settings_guard`：未登录 401；普通用户改/读管理员设置 403；跨用户读会话被拒；`/api/sessions` 只列自己会话；兼容 Access ID 登录获得 admin 设置权限。
- `BackendApiTests.test_env_notify_becomes_task_progress_in_real_start`：走真实 `AppServices.start_task`（HTTP `/start`）跑带 `env` 槽位的纯 `code` 夹具任务，断言预建期 `build_env` 内 `base.notify`（缓冲后在 `task_start` 后补发、未知 kind 兜底为 `note`）、步骤运行中 `env.notify` 与 `env.close()` 内 `notify` 均落盘为 `events.jsonl` 的 `task_progress`（`close` 通知在 `task_done` 前），且 `env.close` 只调用一次。
- `BackendApiTests.test_main_gui_app_has_no_mcp_or_agent_routes_and_static_files`：主 GUI 端口上 `/mcp` 与 `/api/agent/hello` 不存在（404），首页与 logo 正常返回。
- `BackendApiTests.test_handoff_http_routes_copy_and_lineage`：通过 HTTP 拉 handoff 候选、执行交接后文件出现在目标 `uploads/` 且 `session.json` 记录 `lineage`。
- `BackendApiTests.test_handoff_into_parked_step1_auto_restarts_step1`：任务已停在第 1 步表单检查点时执行分段交接（含时间戳归一化），后端返回 `restarted=true`、交接文件落 `uploads/` 原名文件，并自动中止旧等待原地重跑第 1 步产生新的表单检查点，最后可正常中止收尾。
- `BackendApiTests.test_task_full_cycle_form_import_respond_and_restart_replay`：用临时注册的夹具任务真跑 `RunHandle`：表单检查点 → 上传并导入 `input_data.py`（AST 默认回退）→ 提交屏幕值覆盖导入值且 extras 保留 → 产物交付可下载 → `session.json` 无 chat `messages`；随后**新建一套全新 `AppServices`/`create_app` 模拟后端重启**，验证 `GET /api/session/{sid}` 从 `events.jsonl` 返回完整事件列表（含 `task_start`/`checkpoint`/`form_draft`/`checkpoint_resolved`/`task_done`）且与重启前内存事件数一致，SSE 回放也能正常收到事件并收尾。

#### `tests/app/test_chat_persistence_refresh.py`
**旨在测什么**：chat 对话轮次由后台 worker 拥有持久化而非依附浏览器 SSE 连接——用户 Ctrl+F5 刷新或断流后对话不丢、重连可续流；Manager 历史持久化并随 `/state` 返回；多实例并发原子写不丢更新不留 `.tmp`。
- `ChatPersistenceRefreshTests.test_mid_turn_refresh_and_sse_disconnect_still_persist_full_turn`：模拟流式中途关闭 SSE（Ctrl+F5）后 `session.json` 已有 `inflight_turn` 与标题、`events.jsonl` 有已吐内容且 `chat_running=true`；随后经 `GET /api/chat/{sid}/events` 续流收到剩余事件与收尾；轮次结束后即使客户端早已断开，worker 仍在 `finally` 写入完整 `turns` 与 `messages` 并清空 `inflight_turn`；全新 `AppServices`（模拟重启）读取结果一致。
- `ChatPersistenceRefreshTests.test_present_files_persist_and_backfill_history`：`present` 工具交付文件去重更新后随 `presented_files` 落盘到 `session.json` 并经 `/api/session/{sid}` 返回；模拟旧会话缺 `presented_files` 字段时仍能从 `events.jsonl` 的 `present` 结果回填，保证刷新/重启后交付卡片不消失。
- `ChatPersistenceRefreshTests.test_manager_history_survives_reload_and_in_state`：问一次 Manager 后 `/api/manager/{sid}/state` 返回该用户的历史对话，换新 `AppServices` 实例（从 `manager_state.json` 重载）仍能拿到完整问答。
- `SessionStoreConcurrencyTests.test_multi_instance_atomic_update_no_lost_update_no_orphan_tmp`：两个独立 `SessionStore` 实例并发多线程 `update_meta` 写同一 `session.json`，结束后计数与字段有效且不残留任何 `.tmp` 临时文件。

- `ToolArgsStreamTests.test_callback_emits_tool_args_stream_immediately_and_throttled`：模型流式只吐 `tool_call_chunks`（写 HTML 参数阶段）时立即发一次 `tool_args_stream`（含工具名与参数字符数），0.6s 节流窗口内不刷屏、窗口过后累加字符数更新且沿用工具名。
- `ToolArgsStreamTests.test_event_log_merges_tool_args_stream_by_index`：同 `index` 的连续 `tool_args_stream` 在 `events.jsonl` 里合并为最新一条，`tool_call_start` 完整参数事件仍按顺序保留。
- `ToolArgsStreamTests.test_write_and_present_in_toolnode_pool_use_session_outputs_dir`：在真实 `ToolNode` 线程池执行路径里调用 `write` 与 `present`，验证会话目录绑定通过 ContextVar 跨线程生效，产物写进该会话 `outputs/` 且 `present` 能在该目录找到文件（防串到全局 `data/outputs`）。

#### `tests/app/test_mcp_live.py`
**旨在测什么**：用户点名硬性验收项——“你测过 MCP 能连上就行”。证明外部 agent 在独立端口能用官方 MCP 客户端真实连上、读懂自包含说明、按 token 权限安全调用。
- `McpLiveConnectionTests.test_real_mcp_client_connects_and_enforces_scopes`：在随机空闲端口真实启动独立 `uvicorn` 跑 `create_agent_app`；验证 `/guide` 与 `/hello` 免 token 可访问；官方 `streamablehttp_client` + `ClientSession` 带 read token 完成 `initialize`（`instructions` 作战手册非空）和 `list_tools`（12 个工具名全部出现在 `/guide` 文本中），成功调用 `get_catalog` 与 `list_sessions`（且 `list_sessions` 只列 task 会话不泄露 chat sid）；read token 调写工具 `create_task_session` 被拒且不创建会话；不带 token 连接被 401 拒；act token 连接正常。

### C. 框架契约与运行时（`tests/framework/`）

#### `tests/framework/test_declaration_templates.py`
**旨在测什么**：`steps.yaml` v2 声明封闭性、键×范式作用域、五种文件夹模板规则，以及最关键的“加载/注册/manifest 绝不执行任何任务 Python 代码”。
- `StepSchemaTests.test_spec_version_and_paradigm_closed_set`：拒绝 `spec: 1/3` 与非整数版本；`paradigm` 拒绝 `llm` 别名及其它非五范式字符串。
- `StepSchemaTests.test_key_whitelist_and_key_scope`：拒绝 v1 `type` 键；`confirm` 禁 `budget`、`code` 禁 `sees`、无判别器 `agent` 禁写 `refresh_every` 相关的校验（此处测 `verifier` 在无 verifier 文件时的模板拒绝）。
- `StepSchemaTests.test_duplicate_id_and_folder_validation`：拒绝重复步骤 `id`，拒绝 `_shared`/`../escape`/`a/b` 作为步骤 `folder`。
- `FolderTemplateTests.test_code_template_files`：`code` 必需 `step.py` 含 `run`，禁 `prompt.md` 等模型文件。
- `FolderTemplateTests.test_agent_template_files`：`agent` 要求 `prompt.py`/`prompt.md` 二选一，`tools.py` 必须含 `make_tools` 或 `TOOLS`，禁 `step.py` 与旧 `tool/` 目录。
- `FolderTemplateTests.test_confirm_template_files`：`confirm` 必需 `confirm.py` 含 `build_view`，禁 `tools.py` 等模型/代码槽位文件。
- `FolderTemplateTests.test_gated_loop_template_files`：`gated-loop` 必需 `prompt`/`verifier.py(verify)`/`stop.py(stop)`，要求 `budget.episodes >= 2`。
- `FolderTemplateTests.test_collab_template_and_orphan_folder`：`collab` 声明与 `gate.py` 模板可通过 `load_flow`，而 `flow/` 下未声明的非 `_shared` 目录会被判为孤儿目录。
- `NoExecDeclarationTests.test_discover_manifest_and_load_flow_never_exec_modules`：夹具任务的 `form.py`/`prompt.py`/`tools.py`/`contract.py`/`step.py` 顶层放 `raise RuntimeError`，同时保留合法 AST 函数定义；验证 `discover_tasks`、`manifest_for_dir`、`build_workflow` 全程不抛错（证明确实没 exec 它们）。
- `TaskYamlRegistryTests.test_registry_rejects_entry_unknown_key_bad_inputs`：`task.yaml` 拒绝旧 `entry:` 键、`inputs.files` 带 `../` 路径的文件名、`id` 与目录名不一致的包，并把原因记入 `LOAD_ERRORS`。

#### `tests/framework/test_paradigms_runtime.py`
**旨在测什么**：五种范式真实调度语义、预算与迭代、终态优先级（`NotDelivered`/`TaskStopped` 不被吞）、生命周期 `park/resume/close` 配对、`Ports` 轮间信箱、判据异常必须播报、契约步并账边界、交付门报错的两条路径与人环问答轮的单次模型调用。
- `CodeAndRuntimeControlTests.test_code_deliver_program_python_slot_and_lifecycle`：`code` 步 `io.program(..., python_slot="calc_py")` 确实用注入的 `resolve_python` 替换 `argv[0]`（脚本 argv[0] 写成假名仍能跑通并打印 42），声明产物 `io.deliver` 发出 `task_artifact`，`env.close` 恰好一次，`RunHandle` 不自发终态事件。
- `CodeAndRuntimeControlTests.test_checkpoint_ask_park_resume_pairing_and_request_stop`：检查点挂起时 `park` 被调用，请求停止后任务以 `status="stopped"` 收束，`resume` 与 `park` 成对、`close` 一次。
- `ConfirmParadigmTests.test_confirm_approve_delivers_and_continues`：`confirm` 不调 LLM，approve 写 `delivers[0]=True` 并合并 `on_approve` 返回字段，下游 `needs` 满足继续执行。
- `ConfirmParadigmTests.test_confirm_revise_feedback_loops_then_approve`：revise 调 `on_feedback` 把反馈写入总线并重新发起确认（出现 2 次不同检查点），再 approve 后完成。
- `ConfirmParadigmTests.test_confirm_abort_is_not_delivered_not_swallowed_by_retry_or_default`：即使步骤声明了 `retry: 2`，`abort` 仍只问一次且直接以 `status="not_delivered"` 结束（不是 `failed`），不执行后续步、不留下 `confirmed` 脏数据。
- `ConfirmParadigmTests.test_confirm_numeric_reply_selects_numbered_label`：选项 label 带编号（「3 中止，不交付」）时回编号即选中该项——回「3」直接 `not_delivered`、不走 `on_feedback` 再问一轮；回「1」仍是通过。
- `AgentAndLoopTests.test_agent_delivers_via_tools_then_json`：`agent` 模型经工具往返后交卷写入数据总线，`task_usage` 事件与 `usage.calls` 累计正确。
- `AgentAndLoopTests.test_agent_round_inbox_injects_once_and_acks`：`Ports.inbox` 提供的外部补充被拼进模型后续请求消息中，且只投递一次并触发一次 `on_inbox_delivered` 回执；框架内无全局 `_RELAYS` 字典。
- `AgentAndLoopTests.test_gated_loop_verifier_refreshes_and_stop_terminates`：`gated-loop` 的 `verifier` 在边界刷新事实写回总线，`stop` 判据满足后及时收束不再空转模型。
- `AgentAndLoopTests.test_gated_loop_human_disabled_skips_checkpoint`：`human: false` 与 `human: {enabled: false, skip: true}` 均归一化为跳过人在环（`AgentSpec.human` 为 None），迭代全程不弹检查点、自动收束完成。
- `AgentAndLoopTests.test_gated_loop_human_accept_direct_zero_llm`：`human` 开启且 `ready` 满足时框架直接调 `deliver` 槽位构造交付并弹窗（提示词含交付编号），人回 `"1"` 直接走 `on_accept` 收束，`deliver` 全程只执行一次（范式收尾不重复交付），`llm.requests` 为 0（接受路径零模型调用）。
- `AgentAndLoopTests.test_gated_loop_human_feedback_wakes_model_then_reasks`：人首次弹窗输入自然语言意见时模型才被唤醒（意见原话进入模型 user 消息并调用工具改状态），本轮结束后自动重新交付并弹出下一次检查点，再回 `"1"` 正常定稿收束。
- `AgentAndLoopTests.test_gated_loop_human_feedback_text_reply_costs_one_llm_call`：人给自然语言意见后，模型纯正文作答只调一次模型（不被 `NO_TOOL_NUDGE` 催到 3 次），答复原话跟着下一次检查点提问展示给人，接受路径不再调模型。
- `AgentAndLoopTests.test_gated_loop_human_deliver_error_reaches_model_and_gate_retries`：人环门 `deliver` 返回 `{"error"}` 时，错误原话进入本轮模型指令、该轮不被已为真的 `stop` 当场收束（修复前 0 次模型调用直接结束），模型补齐后下一轮门重新交付并问人。
- `AgentAndLoopTests.test_gated_loop_clean_deliver_error_fails_instead_of_merging`：无人环门的干净收束路径下 `deliver` 报错 → 步骤 `failed` 且错误文案带原因；error dict 绝不并进数据总线。
- `AgentAndLoopTests.test_agent_contract_step_keeps_sees_values_intact_on_bus`：带契约的 agent 步并账只带契约字段，`sees` 里的 dict/list/长串在总线上保持原值（防 `sanitize_state` 的截断/字符串化副本回流改写总线）。
- `AgentAndLoopTests.test_stop_criterion_exception_is_announced_not_silent`：`stop` / `human.ready` 判据抛异常时按未满足处理但必须播 `problem` 行，且不空转问人、不误报“判据已满足”。
- `AgentAndLoopTests.test_gated_loop_human_invalid_config_rejected`：非法 `human.when`、未知子键、跳出本步骤目录的 `../` 槽位引用、不存在的槽位文件均在 `load_flow` 加载期抛 `KernelError` 拒绝。
- `AgentAndLoopTests.test_collab_roles_submit_via_tools`：`collab` 角色通过各自的提交工具交结果，闸门打分与收敛后写出 `writes` 键。

#### `tests/framework/test_form_draft_ports.py`
**旨在测什么**：表单 Schema 校验（含 `custom` 类型）、AST 字面量解析安全性、`FormDraft` 导入合并时序（extras 保留/屏幕值优先/非法提交不崩 worker/不同 `checkpoint_id` 草稿隔离）与宿主表单辅助接口。
- `FormSchemaValidationTests.test_all_ten_types_accepted_and_custom_requires_widget`：10 种字段类型合法通过；`custom` 缺 `widget`、非法 `type="int"`、错误 `visible_when` 格式、重复 `key`、缺 `pages`、未知顶层键全部报错。
- `FormSchemaValidationTests.test_validate_form_values_required_and_hidden`：可见字段必填与数值上下限生效，条件隐藏的字段不强制提交（豁免 `only_b`）。
- `LiteralAstSecurityTests.test_literal_assignments_and_malicious_rejected`：`parse_literal_assignments` 解析字符串/算术/变量引用/列表字典/布尔 None 字面量，拒绝 `__import__('os').system(...)` 与 lambda 执行（验证副作用文件未生成且记入 `notes`）。
- `FormDraftIntegrationTests.test_import_merge_user_priority_extras_and_invalid_keeps_open`：跨线程真实跑 `run_form`：导入后广播 `form_draft` 更新草稿字段；提交超范围值返回 `False` 且检查点保持挂起并收到带 `errors` 的 `form_draft`；随后提交合法屏幕值后完成，返回结果满足“屏幕 `n=7` 覆盖草稿 `n=5`、导入 extras 保留、默认值补齐”。
- `FormDraftIntegrationTests.test_draft_isolated_per_checkpoint_and_host_form_helpers`：连续两次 `run_form` 各自 `checkpoint_id` 草稿独立（第一次导入的 `extra_one` 不串到第二次提交）；`fw.load_form_schema` 与 `fw.parse_task_form_import` 默认 AST 回退正常工作。

#### `tests/framework/test_scaffold_and_tracker.py`
**旨在测什么**：脚手架工具产出的不是摆设而是真能过框架契约与自检的代码；Tracker 协议（`feed`/`brief`）可重放、纯计算且确定。
- `ScaffoldAndTrackerTests.test_new_task_scaffold_passes_verifier_and_load_flow`：用 `tools/new_task.py` 在临时目录生成五范式全齐的任务包（带 `form.py` 与 `status`），其自检退出码为 0，`load_flow`、`load_form_schema`、`parse_task_form_import` 与自定义 `Tracker` 均工作。
- `ScaffoldAndTrackerTests.test_default_tracker_replay_deterministic_and_brief_shape`：默认 `DefaultTracker` 对同一事件序列喂两次产出完全相同的 `brief()`，证明纯计算可重放，重启后可通过重放恢复 Manager 摘要。

### D. Manager 双路与原子中继（`tests/manager/`）

#### `tests/manager/test_manager.py`
**旨在测什么**：Manager 是应用层旁路助手的设计契约（Q4）——澄清不建中继、结构化工具提议、原子撤销、已投递绝不谎报（即使模型说错话）、上下文 harness 长度上限、按会话与用户隔离历史，以及 chat 忙/闲两种接入口。
- `RelayIsolationTests.test_import_target_cross_session_id_collision_does_not_overwrite`：两个会话各自持久化的中继条目 id 都叫 `r1` 时，导入共享 `RelayQueue` 后互不覆盖文本、各自 drain 正确，同 target 重复 import 不产生重复投递。
- `TaskManagerTests.test_vague_or_legacy_marker_text_never_creates_relay`：用户表述含糊、模型直接追问澄清时 `relay.items` 为空；即便模型输出旧版 `【转述】...` 文本暗号也不会生成中继（只有结构化 `propose_relay` 工具才建条目）。
- `TaskManagerTests.test_propose_queued_then_cancel_atomic_and_drain_empty`：明确指示经 `propose_relay` 进入 `queued`（带确定性排队回执），随后 cancel 成功且 drain 为空、状态变 `cancelled`。
- `TaskManagerTests.test_cancel_after_delivered_truthful_receipt_overrides_model_lie`：条目已被作业取走后，`cancel_relay` 返回 `already_delivered`；即便模型第二轮谎称“已经撤回了”，运行时确定性回执也会把“无法撤回/可补充纠正”写进最终答复。
- `TaskManagerTests.test_checkpoint_blocked_task_guides_user_not_relay`：任务正阻塞在检查点（`waiting` 且有未解决 checkpoint）时，即便模型尝试调用 `propose_relay` 代交选项，后端也硬拒绝入队（relay 队列保持 0 条）、brief 提供可选项给 Manager 解释、确定性回执明确“未投递中继、请到主进程直接作答”，且直接调 `propose_relay` 同样被拒。
- `TaskManagerTests.test_harness_context_is_bounded_and_no_raw_huge_log_dump`：灌入 80 条每条数百字的长日志和 12 条长中继后，Manager 首次模型请求的 system 消息与总 messages 字符数仍在预算上限内，原始大段文本不直接灌入模型上下文。
- `TaskManagerTests.test_histories_isolated_by_session_and_user`：同一 task 会话下不同用户（alice/admin）以及不同 task 会话之间的 Manager 历史互不串线。
- `ChatManagerIntegrationTests.test_chat_busy_queues_then_inbox_hook_drains_and_idle_immediate_turn`：chat 正忙时 Manager 中继在队列中保持 `queued`，模型边界调用 chat 信箱钩子取出并标投递；chat 空闲时中继立即触发新一轮对话（用假 `_run_chat_turn` 验证携带中继文本且不重复排队）。
- `ChatManagerIntegrationTests.test_agent_runner_exposes_inbox_hook_interface`：`chat` 的 `AgentRunner` 提供 `inbox_hook` 参数与 `set_inbox_hook` 接口供宿主注入轮间补充源。

### E. 示例任务包契约与离线端到端（`tests/tasks/`）

#### `tests/tasks/test_task_packages_contract.py`
**旨在测什么**：3 个示例任务包的整体健康度（注册零错误、声明可投影、表单字段与配图不丢、代码无跨会话扫描/自读 settings）。
- `DemoTaskPackagesTests.test_all_demos_discovered_without_load_errors`：默认任务目录全量发现时 `LOAD_ERRORS` 为空，3 个示例任务全部注册成功，且注册表里没有混入任何非 `demo_` 任务。
- `DemoTaskPackagesTests.test_task_code_no_cross_session_scan_or_settings_read`：所有任务 `.py` 源码不含 `sessions_root` 跨会话扫描痕迹，也不含 `settings.json`/`settings.local.json` 自读配置字符串。
- `DemoTaskPackagesTests.test_manifest_pure_projection`：3 个示例任务的 `task_manifest` 均返回 id 一致的非空步骤投影（纯声明投影、不执行任务代码）。
- `DemoTaskPackagesTests.test_form_schemas_valid_and_images_exist`：`demo_budget_split` 的 `form.py` schema 过框架校验；所有字段 type 属于 10 种核心类型、`custom` 带 `widget`、`select` 有 `options`、页面/字段配图文件在任务包内真实存在。
- `DemoTaskPackagesTests.test_panel_review_variants_tool_dir_inside_flow`：`demo_panel_review` 的 `strict`/`loose` 两个变体都能展开，`tool_dir` 指向 `flow/` 内真实存在目录且 `build_workflow` 通过。

#### `tests/tasks/test_demo_offline_runs.py`
**旨在测什么**：声明与槽位不只是“能加载”，而是真能在新框架 `RunHandle` 下跑完交付（长期回归保护，防任务 YAML 与槽位契约脱节）。
- `DemoOfflineRunTests.test_demo_hello_gate_end_to_end_done`：用 `ScriptedLLM` 调 `try_x(x=7)` 试算，经程序判据 `verifier` 实测达标与 `stop` 收束，在临时会话目录跑到 `status == "done"` 并交付 `report`；同时断言 `env.close()` 执行一次且通过 `prepare_environment` 传入的 `notify` 回调收到「示例会话收尾」`note` 通知。
- `DemoOfflineRunTests.test_demo_budget_split_end_to_end_done`：覆盖表单收集（`run_form`）、外部子进程计算、模型步调用 `submit` 工具交卷与后续发布归档步骤，自动应答过程检查点直至整链 `status == "done"`。

---

## 5. 前端 Node 测试清单（`node --test`）

### `tests/frontend/forms_and_workflow.test.mjs`
**旨在测什么**：纯表单逻辑与右侧 workflow 分组核心（三条红线的纯函数部分，不依赖浏览器 DOM）。
- `iterFields 覆盖 pages 内 fields 与 sections.fields，fieldLabels 正确`：跨页与跨 section 字段提取完整、顺序正确、标签映射可用（供右栏 input 标签与提交收集）。
- `fieldVisible 支持 equals 与 in，缺省恒真`：单条件显隐规则两种操作符与无 `visible_when` 默认显示均正确。
- `validateClientForm：可见字段必填/范围/选项校验，隐藏必填豁免`：前端本地预检拦截超范围数值、空必填与非法选项，同时豁免被 `visible_when` 隐藏的必填字段（与后端 `validate_form_values` 规则一致）。
- `defaultValues 与 mergeDraftValues：默认值合并、导入草稿与用户屏幕值优先`：初始值计算正确，导入草稿合并时用户已在屏幕上改过的值优先保留、未填值由草稿补齐。
- `historyOutcome 与 normalizeRailItem 覆盖 done/stopped/not_delivered/failed`：任务终态（含 V3 新增的 `not_delivered`）映射正确，rail input 能从 `form_schema` 提取 `labels`。
- `groupRailItems：准备阶段组、expandable/open 规则与 outcome=done 全完成`：验证右栏准备阶段头部组、有 deliverable 或有产物才可展开的 `expandable` 规则、不可展开但有 input 时的 open 行为、各步 pending/current/done 状态与 `outcome="done"` 全部完成（守红线二）。

### `tests/frontend/trace_reducer.test.mjs`
**旨在测什么**：图标 marker 映射、七类过程流归类、命令行缓冲，以及用**同一个 `reduceTaskEvent` 重放事件流恢复完整视图状态**（Q5 刷新不丢历史的前端另一半）。
- `TRACE_ICON_IDS 每个图标都在 index.html 的 symbol 中存在，且 50 个 symbol 全被引用`：跨模块静态核对 `TRACE_ICON_IDS` 映射目标都在 50 个 sprite symbol 中，且 50 个 symbol 无一死图标（守红线一）。
- `logo HTML 常量与 maskServerPaths / traceIconFor 行为`：运行/静止 logo HTML 引用正确 logo 文件，emoji marker 剥离（含 `✅` 与带变体符 `✍️`）后映射到正确 SVG id，Windows 绝对路径脱敏为文件名。
- `classifyProgress 七类归类：结论直显、业务详情折叠、心跳 live、problem 分级`：结论类 `note` 直显、普通 `note` 进折叠组、`tool` 行原地心跳、`problem` 分 `is-bad`/`is-warn`（守红线三）。
- `consoleReduce：begin/lines/end 与 4000 行上限、total 字段`：命令行面板状态机在 begin/增量 lines（含 `total`）/end（exit 状态）流转正确，超长缓冲限制在 4000 行内不撑爆内存。
- `speedFromUsage：相邻 completion 差与时间差合理才返回速度`：顶栏速度统计只在 completion 正增长且时间差足够时计算，回退值不误算成负速度。
- `reduceTaskEvent 完整重放：rail/表单草稿/checkpoint_resolved/usage/思考合并/终态`：对一串覆盖主要事件类型的序列从头重放，断言 rail input 与 artifact、参数卡、usage、命令行、合并后的思考块与 `done` 终态全部还原；再模拟中途刷新只重放到未应答检查点时状态保留 `checkpoint` 或未完成 rail input；并验证 `task_done(status="not_delivered")` 把 `outcome` 标为 `not_delivered`。

---

## 6. 若新增或修改测试时的约定
1. 新增测试文件一律放 `tests/<子域>/test_<主题>.py`（Python）或 `tests/frontend/<主题>.test.mjs`（Node），文件可独立运行且不读写真实 `data/` 与 `settings.local.json`。
2. 同步在本文对应分组里按第 4、5 节同款反引号格式补上完整相对路径行与逐测试方法说明；删除测试时也同步删条目。跑 `python -X utf8 -m unittest tests.app.test_docs_sync -v` 可立刻确认清单对齐。
  - 另测「思考流被心跳与工具进度截断」：同一 `round` 的 `thinking` 中间隔 `task_progress` 心跳与工具状态行时仍合并为同一个思考块，`done:true` 精确关闭对应轮次气泡（不留永远“生成中”的旧段），空 `done` 标记不制造空气泡。
