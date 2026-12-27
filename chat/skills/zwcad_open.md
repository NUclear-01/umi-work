---
name: ZWCAD实时联动规范
description: 需要操作用户已在 ZWCAD 中打开的图纸（实时画图/删改图元/聚焦/导回 DXF）时加载；含不可用时的降级策略
---

# ZWCAD 实时联动规范

## 0. 什么时候加载本技能
**绑定了 ZWCAD 文档时**（系统提示词里列出了 `document=...`），画图/改图请求
先 `load_skill("zwcad_open")`，再决定调哪些工具。
用户提到 **ZWCAD / 中望CAD / 我打开的这张图 / 实时 / 在我屏幕上画 / 直接改图纸 / 导出当前图**
等任一意图时，同样先加载本技能。

**渐进式披露**：绑定时 ezdxf 的 `draw_line` / `create_circle` / `draw_arc` 会从工具列表
里**消失**（被 `zwcad_add_line` / `zwcad_add_circle` / `zwcad_add_arc` 取代），你只能看到
ZWCAD 工具来画线/圆/圆弧——这是系统设计，不是工具坏了，不要以为 ezdxf 不可用而报错。
ezdxf 的 `draw_regular_polygon` / `draw_regular_star` / `draw_pinwheel` / `save_drawing`
仍然可用（ZWCAD 没有等价工具），用于生成正多边形/星形/风车，生成后 `zwcad_open_document`
打开进 ZWCAD。没绑定文档时，ezdxf 画图工具全部恢复可见。

## 1. 两套工具的分工（铁律）
| 场景 | 用什么 | 说明 |
|---|---|---|
| 从零生成图纸文件 | `init_drawing` / `draw_regular_polygon` / `draw_regular_star` / `draw_pinwheel` / `create_circle` / `save_drawing`（ezdxf） | 与 ZWCAD 是否运行无关，几何精度由代码保证 |
| 实时改用户打开的图纸 | `zwcad_*` 系列 | 只能操作**本会话已绑定**的文档 |
| 把生成的图放进 ZWCAD 给用户看 | `save_drawing` → `zwcad_open_document(path)` | path 必须是会话产物目录里的绝对路径 |
| 把 ZWCAD 现状拿回来分析 | `zwcad_export_document` → `load_drawing` / `analyze_drawing` | 默认快照模式，不动用户原文档 |

绝不用 `zwcad_*` 工具画需要手算顶点的规则图形（正多边形、星形、风车）：
你的三角函数不可靠，ZWCAD 侧也没有这些专用工具。**正确做法**是用 ezdxf 的专用
工具生成 DXF，再用 `zwcad_open_document` 打开它。

## 2. 前置条件与检查顺序
1. 侧边栏“ZWCAD 链接”里必须已勾选文档（最多 **3** 个），系统提示词中会列出
   形如 `document='D:\\demo.dwg'` 的可用标识。
2. **每一次** `zwcad_*` 调用都要显式传 `document`，且只能从提示词列出的那几个里选。
   服务端是无状态的，没有"当前文档"这种隐式概念。
3. 没绑定却调 `zwcad_*` → 返回 `code=not_bound`；此时告诉用户去点“ZWCAD 链接”，
   不要连续重试。

## 3. 标准流程

### 3.1 在 ZWCAD 里实时画简单图形（用户给了坐标 / 线段、折线、圆、圆弧、标注）
```
zwcad_add_line(document, start_x, start_y, end_x, end_y, layer)               # 直线
zwcad_add_lwpolyline(document, points, closed, layer)                         # 折线/闭合轮廓
zwcad_add_circle(document, center_x, center_y, radius, layer)                 # 圆
zwcad_add_arc(document, center_x, center_y, radius, start_angle, end_angle, layer)  # 圆弧（度）
zwcad_add_linear_dimension(document, start_x, start_y, end_x, end_y, dim_offset, mode)  # 对齐/线性标注
```
新增的图元都能后续**改样式**（handle 来自新增工具的返回值或 `zwcad_get_entity_info`）：
```
zwcad_set_entity_color(document, handle, color)                 # 改颜色（ACI 1-255 或 #RRGGBB）
zwcad_set_entity_line_weight(document, handle, weight)          # 改线宽（1/100 mm，50=0.5mm）
```
所有 add / set 工具**自带收尾**：操作完强制重生成显示，add 工具还会把视口聚焦到新图元，
所以单次绘制**不需要**再调 `zwcad_regen` / `zwcad_zoom_extents`。
批量画多个图元时，给每条 add 传 `focus=false`，全部画完再调一次
`zwcad_zoom_extents(document)`（或对最后一个图元调 `zwcad_zoom_to_entity`），避免视角反复跳。
`points` 传 JSON 数组字符串：`"[[0,0],[80,0],[80,50]]"`。

### 3.2 在 ZWCAD 里实时看规则图形（推荐路径）
```
load_skill("drawing")
init_drawing(filename="star.dxf")
draw_regular_star(center_x=100, center_y=100, radius=80, num_points=5)
save_drawing()
zwcad_open_document(path="<会话产物目录>/star.dxf", activate=true)
zwcad_zoom_extents(document)      # document 用刚打开返回的那个
```
打开后若需要继续加东西，用返回的 `document.document` 作为后续 `document` 参数
（前提：它仍在提示词的绑定清单里；不在则说明用户没勾选它，只能提示用户去绑定）。

### 3.3 查看 / 核对 / 删除现状
```
zwcad_get_entity_info(document)                 # handle + type + layer + 几何
zwcad_zoom_to_entity(document, handle)          # 聚焦到某个图元
zwcad_delete_entity(document, handle)           # 删掉它（自动刷新显示，不聚焦）
```
删除前先 `zwcad_get_entity_info` 确认 handle 与类型，**不要凭记忆猜 handle**。
删完想重新看全图，再手动调一次 `zwcad_zoom_extents(document)`。

### 3.4 把 ZWCAD 现状导回 DXF 分析
```
zwcad_export_document(document)                 # 默认 mode=snapshot，无副作用
load_drawing(filepath=<返回的 path>)
analyze_drawing()
```
只有明确接受"该文档的保存路径会被改成 DXF"时才用 `mode="native"`。

### 3.5 多图对照
用户在 ZWCAD 里开了多张图纸（最多绑定 3 个）时：
- 每一条 `zwcad_*` 调用都要显式传对应的 `document`
- 如果需要"先把某张图切到前台再动手"：
  zwcad_activate_document(document)
  zwcad_add_line(document, ...)
- 不要试图用 zwcad_open_document 切换已打开的文档——那是"打开新文件"，
  不是"切换焦点"。切换用 zwcad_activate_document。

## 4. 失败降级（必须照做）
| 返回 code | 含义 | 你该怎么做 |
|---|---|---|
| `dependency` | 服务端没装 pywin32/mcp | 告知用户装依赖的命令，改走 ezdxf 链路交付文件 |
| `not_running` | ZWCAD 没开 | 用 ezdxf 工具把图画成 DXF 交付，并提示"打开 ZWCAD 后我可实时联动" |
| `no_document` | ZWCAD 开着但没打开图纸 | 同上；或建议用户新建/打开图纸后重新绑定 |
| `not_bound` | 该文档没绑定到本次对话 | 停止调用，提示用户在“ZWCAD 链接”里勾选 |
| `not_found_document` / `ambiguous_document` | 文档被关或有重名 | 让用户刷新列表后重新勾选 |
| `timeout` | ZWCAD 卡在命令/对话框 | 提醒用户回到 ZWCAD 处理，别自动重试 |
| `starting` | ZWCAD 刚启动，COM 还没就绪 | 告诉用户等主界面完全出来后再刷新，**别立刻重试**（硬试会让 COM 另起一个 ZWCAD 实例） |
| `connecting` | 上一次附着还没回来 | 间隔几秒只试一次，不要连环重试 |
| `attach_failed` | 进程在但附着失败 | 确认 ZWCAD 没弹窗、命令已结束；持续失败就改走 ezdxf 交付 |
| `path_not_allowed` | 想打开会话目录外的文件 | 先用 ezdxf 保存到会话产物目录 |

原则：**ZWCAD 联动失败绝不能让任务整体失败**。图先在内存里用 ezdxf 画好并
`save_drawing` 交付，再补一句联动为什么没成。

## 5. 排查与自愈
- 连不上时先在服务端项目目录跑 `python zwcad_bridge.py status`，再跑
  `python zwcad_bridge.py documents`：这两条命令绕开前端和 MCP，能直接区分
  "ZWCAD 没开" / "没装 pywin32" / "附着不上"。
- 链路自带自愈：COM 线程被卡死后会自动换一条新线程，所以 `timeout`
  之后再试一次通常就能成，不用重启 Web 服务。
- ZWCAD 不向系统 ROT 注册：别的程序找不到它时不代表没运行，确认任务栏
  里确实有 `ZWCAD.exe`；只有一个实例时链路最稳定。

## 6. 汇报口径
- 向用户说结果时报**文档名**（如 `demo.dwg`）与图元数量、handle，
  不要念服务器绝对路径。
- 每完成一组改动，说清"画了什么、在哪个文档、图层、数量"。显示刷新与视口聚焦
  由增删工具自动完成，不必为了"让用户看到"再补 `zwcad_regen`。
  
## 消息里的 [selected: ...] 前缀

当用户消息以 `[selected: handle1, handle2, ...]` 开头时，括号里是用户在 ZWCAD
中**当前选中的图元 handle 列表**（用户点 📌 时在 ZWCAD 里框选的结果）。

### 前缀的作用

用户在消息正文里说"这几根 / 它们 / 选中的这些 / 刚才那几个"时，**指代的
就是前缀里列的 handle**。把指代词映射到这组 handle 上。

### 处理流程

1. 从正文里识别出用户想做什么（"往上平移 10"、"缩短三分之一"、"加圆角"）
2. 如果 task 的参数契约里没有能表达该修改的字段 → 明确告诉用户做不到，
   而不是硬凑
3. 如果修改是全局参数级别的（比如风车只有全局 radius）→ 询问用户
   "你选的这几个其实是共享同一个参数的，我按整体调整可以吗？"
4. 如果修改可以用 handle 精确定位（比如 task 支持单图元操作）→ 直接改

### 用户可能连续多轮引用同一批选区

选区在用户重新选择前一直有效。用户第一句说"这几根往上平移"，第二句
"再给它们加圆角"——两句都指同一批 handle，不需要让用户重新选。

### 用户没说选区但说"我选中的"

如果消息里**没有** `[selected: ...]` 前缀，但用户说"我选中的"——
说明用户忘了点 📌 或者选区已清除。回复用户：
"没有读到你的选区，请点输入框上方的 📌 按钮在 ZWCAD 里框选一次。"
不要尝试自己读 ZWCAD 的预选（那套接口在 ZWCAD 上不稳定）。
