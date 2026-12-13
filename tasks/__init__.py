"""任务包的家。**这里只放任务**，机制都在上一级的 `framework/`。

一个任务包 = 一个目录 + 契约文件：

    tasks/<id>/
      task.yaml          声明：id / name / flow / workdir / form / tags（元信息唯一真源）
      flow/flow.yaml     步骤顺序与产物声明
      flow/<n>_x/…       每步的文件夹（step.py，或 agent 步的 prompt/system/instruction/skill/tool）
      domain/ runtime/   判据与决策（纯） / 进程与 IO（机制）
      toolchain/ 由 flow 下的 <step>/toolchain 与 _shared/toolchain 存放
      res/               表单配图

放进来的目录**不需要改任何注册代码**：`framework/registry.py::discover()` 会扫到它。
`_` 或 `.` 开头的目录被跳过（那是内部目录的写法）；示例任务**不带前缀** ⇒
`tasks/demo_hello_gate/` 会出现在前端列表里，点开就能看七要素怎么落。

守门：任务包必须自足（不 import 别的任务包），框架不许 import 任何任务包
（`tests/test_layering.py`、`tests/test_scaffold.py`）。

写一个新任务请照 `docs/09-new-task.md`；架构总览看 `docs/11-alpha-architecture.md`。
"""
