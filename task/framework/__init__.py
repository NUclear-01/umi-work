"""UMI Work 框架层：节点定义、信息交换范式与流程调度。

公开接口统一从 `framework.api` 导入（`__init__.py` 本身不导入任何子模块，避免副作用）。
内部子包：paradigms（五种范式）、runtime（引擎/上下文/表单/控制台/计时/状态摘要）、
llm（模型节点与工具协议）、contract（Record 输出契约）、spec（声明加载/校验/注册/清单）与 ports.py。
"""
