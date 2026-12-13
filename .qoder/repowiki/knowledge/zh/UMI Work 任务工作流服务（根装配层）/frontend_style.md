## 1. 采用的系统/方法

项目没有引入 CSS 框架（无 Tailwind、Bootstrap、AntD 等），也没有 SCSS/Less/Sass/Vite/CSS-in-JS。整个前端 UI 是一组**纯静态文件**，由 FastAPI 的 `static` 目录直接作为静态资源提供：
- `static/index.html` — 单页入口（含内嵌 SVG `<symbol>` 图标精灵）
- `static/style.css` — 全部 4019 行样式
- `static/app.js` / `static/markdown.js` — 运行时逻辑
- `static/icons/` — 矢量图标 sprite 源

设计决策在 `style.css` 头部注释中明确写出："CAD Agent · Web GUI 设计系统：安静的表面 + 细线骨架 + 单一强调色"。

## 2. 关键文件

| 文件 | 作用 |
|---|---|
| `static/style.css` | 设计令牌、全局重置、主题变量、布局与组件样式 |
| `static/index.html` | HTML 骨架 + 全站唯一 SVG `<symbol>` 图标来源 |
| `static/app.js` | DOM 构建、SSE 流渲染、图标查表（`TRACE_ICON_IDS`） |
| `static/markdown.js` | Markdown 到 HTML 的浏览器端渲染 |
| `devtools/frontend_inventory.py` | 静态分析生成前端资产清单（`docs/static-inventory.json` / `docs/stub-inventory.json`） |
| `tests/test_static_lint.py` | 对任务代码的静态自检门禁（CSS 未参与） |
| `tests/test_frontend_*.py` | 前端切片/心跳/库存等行为的 Python 测试 |

## 3. 架构与设计约定

### 设计令牌层（Design Tokens）
所有视觉值集中在 `:root` 自定义属性中，按语义分层分组：
- **表面** `--bg / --surface / --surface-2 / --surface-3`
- **线条** `--line / --line-2`
- **文字** `--ink / --ink-2 / --ink-3`
- **强调** `--accent / --accent-deep / --accent-soft / --accent-line`
- **任务绿** `--green / --green-deep / --green-soft / --green-line`
- **工具琥珀** `--amber / --amber-soft / --amber-line`
- **错误红** `--red / --red-soft / --red-line`
- **悬停浅色** `--green-hover / --accent-hover / --red-hover / --tint-ghost / --scrollbar*`
- **圆角/阴影/缓动** `--r-xs/sm/md/lg/xl / --shadow-1/2/3 / --ease`
- **字体** `--font` / `--mono`；**版心** `--col: 800px`

颜色语义严格约定（来自 style.css 头部注释）："冷灰画布 #f4f5f7 / 白色卡片 / 靛蓝 #4f46e5 主色；绿色只属于「任务」，琥珀只属于「工具与警告」，红色只属于「错误」"。

### 暗色模式策略
`index.html` 设置 `<meta name="color-scheme" content="light dark" />`，`style.css` 通过 `@media (prefers-color-scheme: dark)` 仅重映射语义变量；因为界面全部使用 `var(--x)` 引用，深色自动生效，无需逐条复制选择器。注释说明了原则：表面逐级提亮、文字逐级变浅、强调色在深底上需提亮一档、淡底一律换成"深底+同色微染"。

### 排版与间距约定
- 字号层级：10 / 11 / 12 / 12.5 / 13 / 14.5 / 16.5 / 19；数字一律等宽对齐
- 基础 font 定义：`body { font: 400 13.5px/1.55 var(--font); }`
- 固定版心宽度 `--col: 800px`
- 侧边栏固定宽度：`.sidebar { flex: 0 0 236px; width: 236px; }`，配合 `.main { flex: 1 1 auto; min-width: 0; }`
- 滚动条统一为 thin + 透明轨道 + 圆角滑块（见 `*::-webkit-scrollbar`）

### 图标体系
- 站点唯一的图标来源是 `<svg>` 中的 `<symbol id="i-…">` 集合（24×24 网格、stroke-width 2、`currentColor`、`round` cap/join）
- 过程行的 marker 由后端文案里的符号经 `app.js` 的 `TRACE_ICON_IDS` 查表替换为该 `<symbol>`；控件图标则通过 `<use href="#i-…">` 直接引用
- 注释规定"加一种 marker：这里加 symbol + app.js 的 TRACE_ICON_IDS 加一行；漏任何一边、或 sprite 里留了没人用的 symbol，由 tests/test_trace_icons.py 咬住"——这是被测试约束住的约定

### 类名命名
- BEM 风格小驼块级命名：`.sidebar` / `.main` / `.hidden` / `.muted` / `.access-overlay` / `.access-card` 等
- 工具类极简化：仅 `.hidden`（`display: none !important`）、`.hidden-file`、`.muted` 三类

### 动画/过渡
统一的缓动函数 `--ease: cubic-bezier(.22, .61, .36, 1)`；侧边栏折叠用 `transition: width .18s var(--ease), flex-basis .18s var(--ease), padding .18s var(--ease);`

## 4. 约定与约束

### 观察到的约定
- 色彩全部通过 `var(--accent)`, `var(--green)`, `var(--red)` 等语义变量引用，不在业务选择器里硬编码色值；`--hover` 系列专门用于散在文件里需要用语义色时替换硬编码
- 暗色切换不新增选择器，只覆写 `:root` 下的语义变量
- 图标一律走 SVG sprite + `currentColor`，界面文本中不出现 emoji
- 字号取值来自头部注释给出的 8 档固定层级

### 被测试/构建强制的规则
- `index.html` 的 `color-scheme: light dark` 元信息使浏览器原生控件自动适配明暗主题
- `tests/test_trace_icons.py` 会校验 sprite 中每个 `<symbol>` 都在 `app.js` 的 `TRACE_ICON_IDS` 中有对应项，反之亦然——添加新图标若两边不同步会断言失败
- `devtools/frontend_inventory.py` 对前端静态资产做静态清点并输出 `docs/static-inventory.json` / `docs/stub-inventory.json`，用于持续审计资源完整性
- `tests/test_static_lint.py` 对仓库的 Python 代码做 `undefined_names`、`bad_path_literals`、`bad_facade_attrs` 三重静态校验；该门禁对样式层本身不做检查，但对依赖的 JS sprite 有覆盖

### 非约定事项
- 不存在 Tailwind 配置、SCSS 编译管线、CSS Modules、Bem/BEMIT lint 规则、或任何 CSS 规范脚本；`tests/test_static_lint.py` 只针对 Python，不扫描 CSS
- 响应式层面未见媒体查询（除暗色方案外），布局以固定侧边栏 + `flex` 自适应为主
- 样式单未拆分，全部集中在 `static/style.css` 一个文件