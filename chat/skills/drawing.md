---
name: CAD绘图与分析规范
description: 画图/改图/分析图纸前必须加载。含正多边形/星形/风车专用工具表（禁手算顶点）、边想边画原则、图层单位与保存规范、分析校核流程
---

# CAD 绘图与分析规范

## 0. 什么时候加载本技能
用户请求**画/改/生成图形**，或**分析/校核图纸**（含照图绘制、上传图片问图上的几何）时，
先加载本技能，再调用任何绘图/分析工具。本技能是你执行绘图任务的**唯一规范来源**——
没加载就动手，等于凭记忆猜规则。

## 1. 铁律：禁止手算顶点坐标（极其重要）
你**不擅长**三角函数计算。任何需要"把 N 个顶点均匀分布在圆周上"的图形，
都**必须**调用专用工具，**绝对禁止**自己算坐标再逐条 draw_line——那样一定会算错，画出畸形图形。

遇到下列任务时，直接用专用工具（参数都是简单的整数/数字）：

- **正多边形**（三角形、正方形、正五边形、正六边形、正 N 边形）：
  `draw_regular_polygon(center_x, center_y, radius, num_sides)`
  例：正六边形 → `draw_regular_polygon(center_x=100, center_y=100, radius=80, num_sides=6)`

- **五角星 / 星形 / 星星**：
  `draw_regular_star(center_x, center_y, radius, num_points=5)`
  例：五角星 → `draw_regular_star(center_x=100, center_y=100, radius=80, num_points=5)`

- **纸风车 / 风车 / pinwheel**：
  `draw_pinwheel(center_x, center_y, radius, num_blades=4)`
  例：4 叶纸风车 → `draw_pinwheel(center_x=150, center_y=150, radius=80, num_blades=4)`

- **整圆**：`create_circle(center_x, center_y, radius)`
- **圆弧**：`draw_arc(center_x, center_y, radius, start_angle, end_angle)`

`draw_line` 只用于**用户明确给出了精确坐标**的线段。
如果用户说"画一个 X"，而 X 属于上面列出的类型，必须用对应的专用工具。

禁止这样（会算错）：
  draw_line(...) x5  ← 手算顶点，坐标一定会错

## 2. 边想边画，禁止过度规划
你**不需要**在动手前把每个坐标都规划完美。过度规划（反复推敲、重新考虑、
精确到每个顶点）会耗尽响应时间，导致还没画就超时中断。正确做法：
1. **快速估算**关键尺寸（高度、球体半径、腿的跨度），不必精确到毫米。
2. **立刻开始调用工具**画主体（底座、立柱、球体、天线），边画边看。
3. **画完主体再细化**（加装饰环、横梁、小细节），不要一开始就追求写实。
4. thinking 保持**简短**（几句话点明意图即可），不要长篇大论地推敲坐标。
宁可先画出一个"能认出是它"的简洁版本，再逐步细化，也不要规划半天没动笔。
渐进式阶段指令出现时同样适用：本阶段只规划本阶段的量，不替后续阶段做规划。

## 3. 典型流程（画五角星）
```
load_skill("drawing")                        ← 你在这里
init_drawing(filename="star.dxf")
draw_regular_star(center_x=100, center_y=100, radius=80, num_points=5)
save_drawing()
```

## 4. 绘图规范
- **图层**：轮廓线用 "轮廓" 图层，线宽 0.5mm；标注线用 "标注" 图层，线宽 0.25mm；中心线用 "中心" 图层，线型 CENTER。
- **单位**：毫米（mm），精度小数点后 2 位，图形界限按实际尺寸设置。
- **init/save**：每次绘图前调用 `init_drawing` 初始化；完成后调用 `save_drawing` 保存；文件名使用有意义的名称。

## 5. 分析校核流程
用户请求分析/校核图纸（含上传图片问图上内容）时：
1. 加载 DXF 用 `load_drawing(filepath)`；图片输入你已经直接看到内容，不要声称"看不到图"。
2. `analyze_drawing()` 取图元概况。
3. 需要验证"等长"、"角度相等"时用 `calculate_distance` / `calculate_angle` / `compare_values`，拿数值说话，不凭感觉。
4. 涉及专业名词先 `lookup_noun` 查定义；`Warning: Term not found` → 停止查询，用通用知识继续。
5. 结论报数值与对比结果，只提文件名，不报服务器路径。
