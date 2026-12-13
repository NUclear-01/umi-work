"""任务上下文管理器。

为任务线程提供统一的上下文接口，包括：
  - plan / step:                  流程预告（前端渲染成步骤条）
  - progress / artifact / checkpoint: 任务与前端交互的三个正入口（推荐用法）
  - emit: 底层事件发射函数，**只接受一个事件字典**（高级用法）
  - session_dir / outputs_dir: 会话目录与其产物子目录
  - runner: 关联的 AgentRunner 实例（可选）

事件是"一个字典"，不是"类型 + 载荷"两段式：
    对：ctx.emit({"type": "task_progress", "content": "..."})
    错：ctx.emit("message", "...")        # 那是聊天 SSE（action_agent）的签名
   日常写任务请直接用 ctx.progress() / ctx.artifact()，不必手拼事件。

TaskStopped 异常：当任务被用户主动中止时抛出，用于优雅终止任务线程。
"""

import json
import threading
from pathlib import Path

# 产物声明的契约异常（任务代码违规登记产物时要报一条能照着改的话）
from .kernel.spec import KernelError


# 过程流的 7 类：`ctx.progress(text, kind=…)` 的取值，也是前端渲染的唯一依据。
# 类目要克制：轮次、生成中、用时、思考字数都归 `round`
# （渲染成一条原地更新的进度），提醒/预算耗尽归 `round` 的收尾或 `problem` 的弱档。
# 前端遇到不认识的 kind 一律按 `note` 渲染（宁可少归类，不可瞎归类）。
# 改这里必须同时改前端映射与 `tests/test_frontend_inventory.py` 的白名单——
#    那条闸会比对"后端真发的 kind"与"前端认识的 kind"，两边不一致就红。
TRACE_KINDS = ("step", "round", "tool", "problem", "human", "output", "note")


class TaskStopped(Exception):
    """任务被主动中止时抛出的异常。

    在任务线程中捕获此异常后，应将任务状态标记为 "stopped" 并保存产物。
    """
    pass


class TaskContext:
    """任务执行上下文。

    参数:
        emit: 底层事件发射函数，签名 emit(event_dict)（一个字典，不是两个位置参数）
              支持的事件类型：
              - {"type": "task_progress", "content": str}  进度消息
              - {"type": "task_artifact", "filename": str, "url": str, "label": str}  产物通知
              - {"type": "checkpoint", "prompt": str, "mode": str, "options": list, "default": any}  检查点
              - {"type": "checkpoint_resolved", "value": any, "content": str}  检查点回复
        session_dir: 当前会话的目录路径
        runner: 关联的 AgentRunner 实例（可选，用于访问 Agent 状态）
        sid: 会话 id（Manager 传话信箱的键；不传时框架退回目录名）
    """

    def __init__(self, emit, session_dir, runner=None, sid=None):
        # 事件发射与 usage 累计共用一把锁：任务侧并行 worker（ThreadPoolExecutor）
        # 会从多个线程同时调 run_node → _account/progress。裸的 dict += 与
        # list.append 在 CPython 里多数情况侥幸安全，但"多数"不是"一定"，而且
        # usage 的三步 += 一旦交错，token 统计就会凭空多出来。
        # 必须用 RLock 而不是 Lock：任何在 emit 回调里同步 resolve_checkpoint 的
        # 前端（含测试假前端）会让 checkpoint() 正持锁调 _emit 时再重入 _emit，
        # Lock 会自锁死在 wait() 上。RLock 同线程可重入，跨线程互斥不受影响；
        # 宿主 TaskRun.emit 自带自己的锁，不重入。
        self._lock = threading.RLock()
        raw_emit = emit

        def _emit_guarded(ev, *extra):
            with self._lock:
                return raw_emit(ev, *extra)

        self._emit = _emit_guarded
        self.session_dir = Path(session_dir)
        self.runner = runner
        self.sid = str(sid or "")
        self._stopped = False
        self._checkpoint_event = threading.Event()
        self._checkpoint_response = None
        # 任务内所有 LLM 节点的 token 累计。由 framework/llm_node.py 写入，
        # 任务结束时由 server 落进这一轮的历史里 —— 没有它，任务轮的
        # usage 永远是 0（模型明明烧了 token，统计栏却说没烧）。
        self.usage = {"prompt": 0, "completion": 0, "calls": 0}
        self.stop_requested = False   # 用户已请求中止（尚未生效时给前端看的显式态）
        self.on_usage = None          # 宿主注入：usage 一变就回推一次（见 add_usage）
        # 表单挂起期间用户点「导入 input_data.py」时，宿主（server）把解析好的整份
        # 值字典放这里；任务线程从 checkpoint 醒来后由**任务自己的表单层**取走并清空
        # （解析端在任务的 form_module 里，框架不认识也不需要认识那个函数名）。
        # 走这条道而不是把值塞进表单应答：表单只收白名单字段，导入文件里那些
        # 表单上没有的键（导入文件里多出来的那些）就没有归宿。
        self.pending_import = None
        self.pending_import_name = ""
        # 人类信号（人机回路的计数板）：任务在"这一问之后要做什么"上依赖它。
        # 没有它，页面一刷新就只剩一个空输入框，人不知道自己上一句到底被理解成了什么。
        # 任务侧往里写（last_response / next_action），宿主（server）把它并进 task_state、
        # 前端据此在输入框里显示同一句话。
        self.signals = {"last_response": "", "next_action": ""}
        # 流程预告：{"steps": ["收集参数", ...], "meta": [{kind/deliverable/...}],
        #           "index": 当前第几步（-1=还没开始）}
        # 前端把它渲染成步骤条。没有它，用户看到的是一串没有边界的 ⏸ 检查点，
        # 不知道"总共几步、现在第几步、还要等多久"。
        self.flow = {"steps": [], "meta": [], "index": -1}

        # ---- 工作流内核用的绑定（不经过内核的调用方不用，全为空也不影响任何东西）----
        # data          : 步骤间数据总线（framework/kernel.data.TaskData），懒创建
        # task_dir      : 本任务包目录（技能按 <task_dir>/skill/*.md 解析）
        # variant       : 变体 key（"" = 本体）；tool_dir/workdir 由注册表条目给出
        # workdir_path  : 变体会话工作目录的绝对路径（程序执行的默认 cwd）
        self._data = None
        self.task_dir = None
        self.variant = ""
        self.tool_dir = None
        self.workdir = ""
        self.workdir_path = None
        # 已登记的产物数：工作流内核用它做"声明了 deliverable 却没登记产物"的自检
        self.artifact_count = 0
        # ---- 工作流内核的产物声明（由引擎在每步开始时注入）----
        # step_artifacts : {文件名: label} —— 本步 flow.yaml 声明的产物；None=这一步没声明
        #                  （未声明 deliverables 的步骤仍可自由调 artifact() 登记）
        # step_delivered : 本步已经登记过的产物名（引擎据此不重复登记/不重复核对）
        self.step_artifacts = None
        self.step_delivered = set()

    def add_usage(self, prompt, completion):
        """累计一次模型调用的 token。后端没回 usage 就不要调（不猜数）。"""
        notifier = None
        with self._lock:   # 并行 worker 会同时记账，+= 三步必须原子
            try:
                self.usage["prompt"] += int(prompt or 0)
                self.usage["completion"] += int(completion or 0)
                self.usage["calls"] += 1
                # 上下文窗口 ≠ 累计消耗：任务模式也要给出"最近一次调用送进模型多少 token"，
                # 否则顶栏的「上下文」在跑任务时永远是 0。
                self.usage["last_prompt"] = int(prompt or 0)
                self.usage["last_completion"] = int(completion or 0)
            except (TypeError, ValueError):
                return
            notifier = getattr(self, "on_usage", None)
        # 把数字推给宿主（server 的 TaskRun）→ 前端。任务模式没有 chat 那套
        # llm_speed 事件，不发这一条就变成"跑完了统计栏还是空的"。
        if callable(notifier):
            try:
                notifier()   # 锁外回调：宿主回推若重入本上下文不会死锁
            except Exception:  # 统计回传不许反过来搞死任务
                pass

    # ---------------- 底层事件 ----------------
    @property
    def outputs_dir(self) -> Path:
        """产物目录：写到这里的文件才能被 ctx.artifact() 生成下载链接。"""
        d = self.session_dir / "outputs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def emit(self, ev, *extra):
        """发射一个事件字典（高级用法；日常请用 progress/artifact/checkpoint）。"""
        if extra or not isinstance(ev, dict):
            raise TypeError(
                "TaskContext.emit() 只接受一个事件字典，例如 "
                'ctx.emit({"type": "task_progress", "content": "..."})。'
                "推送进度请用 ctx.progress(text)，推送产物请用 ctx.artifact(filename)。"
            )
        return self._emit(ev)

    def request_stop(self):
        """请求中止任务执行。

        纯计算段抢不下来，中止在下一个 `check_stopped()` 生效；`stop_requested`
        让"已请求但尚未生效"成为可展示的显式状态，而不是让前端以为卡死。
        """
        self._stopped = True
        self.stop_requested = True
        self._checkpoint_event.set()

    def check_stopped(self):
        """检查任务是否已被请求中止，如果是则抛出 TaskStopped 异常。

        任务的长时间循环、以及每一次模型调用之前，都应调用此方法
        （走 framework/llm_node.py 的节点由框架代调，任务代码不必重复写）。
        """
        if self._stopped:
            raise TaskStopped("任务已被用户中止")

    def progress(self, text, kind=""):
        """推送一条进度消息到前端。

        参数:
            text: 进度文本内容
            kind: 这一条**是什么种类**（见 `TRACE_KINDS`）。缺省 `"note"`。

        为什么要 kind：靠 emoji 前缀嗅语义得不到真分类 —— 前缀种类多、有的条目
        连前缀都没有，同一个警告前缀还背三种意思，
        嗅出来的"分类"必然是假的。
        **分类由发的人负责，不由猜的人负责。**
        不认识的值一律降级成 `note`（宁可少归类，不可瞎归类）。
        """
        if self._emit:
            k = kind if kind in TRACE_KINDS else "note"
            self._emit({"type": "task_progress", "content": str(text), "kind": k})

    # ---------------- 流程预告 ----------------
    @staticmethod
    def _step_label_meta(item):
        """步骤描述的三种写法：字符串 / dict / framework/kernel.Step。"""
        if isinstance(item, str):
            return item.strip(), {}
        if isinstance(item, dict):
            return str(item.get("name") or "").strip(), dict(item)
        label = str(getattr(item, "name", "") or "").strip()
        meta = item.meta() if callable(getattr(item, "meta", None)) else {}
        return label, dict(meta or {})

    def plan(self, steps, meta=None):
        """预告这条任务的完整流程，前端渲染成步骤条。

        参数:
            steps: 步骤描述列表，按执行顺序。三种写法都吃：
                   - 字符串：`ctx.plan(["收集参数", "绘制初稿"])`
                   - dict  ：`{"name": "收集参数", "deliverable": False, ...}`
                   - Step  ：`framework/kernel.Step` 对象（框架自己就是这么调的）
            meta : 可选的步骤元数据列表（与 steps 等长）。由工作流内核传入，
                   前端据此决定"这一步给不给展开控件 / 给不给命令行入口"。

        约定：一条任务只声明一次。中途改流程是允许发生的（比如模型降级后少一步），
        但那必须让用户看见，所以会额外播报一条 problem 级消息，而不是悄悄换掉步骤条。
        """
        labels, metas = [], []
        for item in (steps or []):
            label, m = self._step_label_meta(item)
            if not label:
                continue
            labels.append(label)
            metas.append(m)
        if isinstance(meta, (list, tuple)):
            metas = [dict(m or {}) for m in meta][:len(labels)]
            metas += [{}] * (len(labels) - len(metas))
        if not labels:
            self.progress("⚠️ plan() 收到空步骤列表，已忽略（步骤条宁缺勿假）", "problem")
            return
        old = self.flow.get("steps") or []
        if old and old != labels:
            self.progress("⚠️ 流程被重新声明：" + " → ".join(old) + "  改为  " + " → ".join(labels), "problem")
        self.flow = {"steps": labels, "meta": metas, "index": -1}
        if self._emit:
            self._emit({"type": "task_plan", "steps": labels, "index": -1,
                        "meta": metas})

    def step(self, name):
        """进入某一步：按步骤名（推荐）或序号。

        名字不在预告列表里**不会**被悄悄加进步骤条，而是播报一条 problem 级消息并不前进：
        步骤条最大的风险就是"看着在推进、其实和真实流程脱钩"，那比没有更糟。
        """
        if not self.flow.get("steps"):
            # 悄悄替任务编一条流程，等于步骤条从第一帧起就在说谎：先响一声再补上
            self.progress(f"⚠️ 没预告流程就直接进入了步骤「{name}」，步骤条从这一步开始显示", "problem")
            self.plan([name])
        steps = self.flow["steps"]
        if isinstance(name, int):
            idx = name
        else:
            text = str(name).strip()
            idx = steps.index(text) if text in steps else -1
        if not (0 <= idx < len(steps)):
            self.progress(f"⚠️ 步骤「{name}」不在预告的流程里（{' → '.join(steps)}），步骤条不前进", "problem")
            return
        self.flow["index"] = idx
        if self._emit:
            self._emit({"type": "task_step", "index": idx, "label": steps[idx],
                        "total": len(steps)})

    def artifact(self, filename, url=None, label=""):
        """推送一条产物通知到前端。

        参数:
            filename: 产物文件名（必须位于 session_dir/outputs/ 下，只传文件名本身）
            url: 产物下载 URL（可选，留空由框架自动生成并做重名保护）
            label: 产物的中文说明（可选，前端展示"已生成（说明）"）

        声明式流程里产物**只在 flow.yaml 声明一处**：这一步声明了 deliverables 时，
        文件名必须在声明里（否则这里直接报错 —— 免得右栏出现 YAML 里查不到的东西）；
        任务代码要登记就调 `ctx.deliver(名字)`，label 由声明给。
        """
        declared = self.step_artifacts
        if declared is not None and str(filename) not in declared:
            raise KernelError(
                f"产物 {filename} 没有在本步 flow.yaml 的 deliverables 里声明"
                f"（这一步声明了：{sorted(declared) or '无'}）。"
                "产物声明只有 flow.yaml 一处：要么把它写进 deliverables，要么别登记它。")
        self.artifact_count += 1
        if self._emit:
            self._emit({
                "type": "task_artifact",
                "filename": filename,
                "url": url,
                "label": label,
            })

    def deliver(self, filename):
        """登记本步 flow.yaml 声明过的一个产物（右栏上的说明取声明里的 label）。

        与 `artifact()` 的区别：这里**只认声明**。名字不在本步 deliverables 里、
        或文件没落进 outputs/，都当场报错 —— 让"YAML 是唯一声明处"成为可执行的事实，
        而不是靠自觉。返回文件名，方便串起来用。
        """
        name = str(filename)
        declared = self.step_artifacts
        if not declared:
            raise KernelError(f"本步没有在 flow.yaml 里声明任何产物，不能登记 {name}")
        if name not in declared:
            raise KernelError(
                f"产物 {name} 没有在本步 flow.yaml 的 deliverables 里声明"
                f"（这一步声明了：{sorted(declared)}）")
        if not (Path(self.outputs_dir) / name).is_file():
            raise KernelError(f"产物 {name} 不在 outputs/ 下，登记不了（先写文件再登记）")
        # 每次都登记：同一步里"重出/重导"会再产一版，右栏就该多一行（一版一个时间戳）；
        # 这个集合只用来让引擎在步骤末尾不重复登记已经点名过的那一版。
        self.artifact(name, label=declared[name])
        self.step_delivered.add(name)
        return name

    # ---------------- 工作流内核的接点 ----------------
    @property
    def data(self):
        """步骤间数据总线（懒创建）。老任务可以完全不用它。"""
        if self._data is None:
            from .kernel.data import TaskData
            self._data = TaskData(emit=self._emit)
        return self._data

    @data.setter
    def data(self, value):
        self._data = value

    def run_program(self, argv, **kw):
        """跑一个程序并把输出实时推到命令行面板。见 framework/kernel/console.py。

        返回 ProcResult（不抛异常）；要"非 0 就报错"用 `result.raise_for_status()`。
        """
        from .kernel.console import run_program
        return run_program(self, argv, **kw)

    def load_skill(self, name):
        """读一份技能手册的正文（先找 <任务包>/skill/，再找全局 skills/）。"""
        from .kernel.skills import load_skill_text
        return load_skill_text(name, self.task_dir)

    def checkpoint(self, prompt, default=None, skill="", mode="text", options=None,
                   fields=None, guide=None, multi_guide=None):
        """暂停任务执行，等待用户输入。

        此方法会向客户端发送检查点事件，前端会展示 prompt 并等待用户回复。
        任务线程会阻塞在此处，直到用户通过 resolve_checkpoint() 回复，或被中止。
        如果用户提交了纯空白内容且提供了 default 值，则自动回退并返回 default；
        如果这一等期间用户请求中止，则**不回落 default**，直接抛 TaskStopped
        （中止就是中止，不许静默按默认值把后面几步跑完）。

        参数:
            prompt: 显示给用户的提示文本
            default: 默认值（字符串），用户空提交时的回退值（可选）。中止不回落它。
                     第二个位置参数就是它：ctx.checkpoint("半径？", "100")
            skill: 关联的技能名称（可选，仅在前端做提示）
            mode: 输入模式，"text"=文本输入，"choice"=选项按钮，"form"=一次填完整张表单，
                 "guide"=带指引的模块表单（说明文字 + 配图 + 字段，字段可含文件选择器），
                 "multi_guide"=多页指引表单（一次弹出所有页，翻页浏览，统一提交）。
            options: 当 mode="choice" 时的选项列表 [{"value": "a", "label": "选项A"}, ...]
            fields: 当 mode="form" 时的字段列表（Record.form_fields() 的结果）
            guide: 当 mode="guide" 时的指引结构：
                 {"title": str, "intro": str,
                  "images": [{"name": 会话outputs下的文件名, "caption": str}, ...],
                  "fields": [{key,label,type("number"/"int"/"text"/"select"/"file"),
                              default,hint,options}, ...]}
                 前端弹窗按序渲染 标题→说明→配图→字段；type="file" 的字段是文件选择器，
                 走既有上传通道，提交值是被上传文件在会话内的文件名。
                 另支持可选的 "image_fields_map"（图片与字段的对应关系，用于左右排版）：
                 [{"image": str, "fields": [key...], "caption": str,
                   "layout": "vertical",          # 可选：上下排布
                   "type_group": str, "type_value": str}, ...]  # 可选：随类型选择器切换显隐
            multi_guide: 当 mode="multi_guide" 时的多页指引结构：
                 {"title": str, "pages": [{"title": str, "prompt": str,
                    "guide": {同 guide 的结构}}, ...]}

        返回:
            用户回复的值（字典格式 {"value":..., "content":...}），
            或在无回复/空输入时返回 default（有 default）／原始回复（无 default）
        """
        self._checkpoint_event.clear()
        self._checkpoint_response = None

        if self._emit:
            self._emit({
                "type": "checkpoint",

                "prompt": prompt,
                "skill": skill,
                "mode": mode,
                "options": options or [],
                "fields": fields or [],
                "guide": guide if isinstance(guide, dict) else None,
                "multi_guide": multi_guide if isinstance(multi_guide, dict) else None,
                "default": default,
            })

        self._checkpoint_event.wait()

        self.check_stopped()

        # 用户提交纯空白内容时按"留空=用默认"处理
        if self._checkpoint_response is not None:
            resp = self._checkpoint_response

            # 提取用户实际输入的文本内容
            content = resp.get("content") if isinstance(resp, dict) else resp
            is_empty = (content is None or str(content).strip() == "")

            # 如果用户输入为空，且调用方提供了 default，则自动回退到 default
            if is_empty and default is not None:
                self.progress(f"↩️ 未输入，已使用默认值 {default}", "human")
                # 为了保持下游代码（如 isinstance(resp, dict) 分支）的兼容性，
                # 我们将 default 包装成与正常回复相同的字典结构返回。
                return {"value": str(default), "content": str(default)}

            return resp

        return default

    def resolve_checkpoint(self, value, content=""):
        """回复检查点提问，唤醒被阻塞的任务线程。

        此方法通常在 checkpoint() 之后由用户输入触发调用，
        用于向任务线程传递用户的回复并解除阻塞。

        参数:
            value: 用户选择的值（choice 模式下）
            content: 用户输入的文本内容
        """
        self._checkpoint_response = {
            "value": value,
            "content": content,
        }

        if self._emit:
            self._emit({
                "type": "checkpoint_resolved",
                "value": value,
                "content": content,
            })

        self._checkpoint_event.set()

    @staticmethod
    def response_text(resp, default=""):
        """把 checkpoint() 的结构化回复压成纯文本，任务里就不用到处写 isinstance 分支。

        参数:
            resp: checkpoint() 的返回值（字典 / 字符串 / None）
            default: 取不到内容时的回退文本
        """
        if resp is None:
            return default
        if isinstance(resp, dict):
            raw = resp.get("content") or resp.get("value") or ""
        else:
            raw = resp
        text = str(raw).strip()
        return text if text else default

    def ask(self, prompt, default=None, skill="", mode="text", options=None):
        """checkpoint() 的便捷封装：直接返回用户输入的纯文本。

        参数与 checkpoint() 相同，区别只在返回值——永远是 strip 过的字符串，
        用户空输入且给了 default 时返回 str(default)。
        """
        resp = self.checkpoint(prompt=prompt, default=default, skill=skill,
                               mode=mode, options=options)
        return self.response_text(resp, "" if default is None else str(default))

    def ask_number(self, prompt, default=0.0, is_int=False, **kw):
        """问一个数字：非法输入自动回退默认值并提示用户，不抛异常。

        参数:
            is_int: True 时按整数解析（四舍五入）
            其余参数透传给 ask()
        """
        # 100 和 100.0 展示成 "100"，12.5 展示成 "12.5"，别让前端提示串里冒出 100.0
        default_num = float(int(default)) if is_int else float(default)
        default_text = str(int(default_num)) if float(default_num).is_integer() else repr(default_num)
        raw = self.ask(prompt, default=default_text, **kw)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            self.progress(f"⚠️ 输入内容 '{raw}' 不是数字，已使用默认值 {default_text}", "problem")
            value = default_num
        if is_int:
            return int(round(value))
        return value

    # ---------------- 参数一览卡与表单 ----------------
    def card(self, fields, title="当前参数", card_id="params", note=""):
        """推/更新一张参数卡：**原地刷新**，不往对话流里加行。

        参数:
            fields: [{"key","label","value","state"?,"hint"?}]，用
                    Record.card_fields(values, changed=..., warned=...) 直接生成
            title : 卡片标题
            card_id: 一张卡一个 id，同 id 再调一次就是更新它
            note  : 卡片下方的一行小字（可选）

        为什么要有这个：一个参数一行地往对话里刷，参数一多整条流被顶出屏幕，步骤条也被
        挤没了。参数是"当前状态"而不是"历史消息"，状态就该显示在一块常驻的面板上。
        """
        if self._emit:
            self._emit({
                "type": "task_card",
                "id": card_id,
                "title": title,
                "fields": [dict(f) for f in (fields or [])],
                "note": note,
            })

    def ask_form(self, prompt, fields, title="参数"):
        """一次收完整张表单：只挂起**一个**检查点。

        返回 {字段key: 文本}，用户留空的字段填回该字段的 default（表单上的
        placeholder 就是那个默认值，所以"留空=用默认"这个约定两边一致）。

        值仍然要过契约：本方法只做"收集原始文本"，不解释、不校正，校正交给
        Record.coerce()，这样提示词、表单、校验用的是同一份规则。
        """
        resp = self.checkpoint(prompt=prompt, mode="form", fields=fields)
        raw = resp.get("value") if isinstance(resp, dict) else None
        if not isinstance(raw, dict):
            raw = {}
        out = {}
        for spec in fields:
            key = spec["key"]
            text = "" if raw.get(key) is None else str(raw.get(key)).strip()
            out[key] = text or str(spec.get("default", ""))
        return out


    def save_checkpoint(self, data):
        """保存检查点数据到磁盘，用于任务断点续跑。

        参数:
            data: 要保存的字典数据
        """
        checkpoint_file = self.session_dir / "checkpoint.json"
        try:
            checkpoint_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            print(f"[TaskContext] 保存检查点失败: {e}")

    def load_checkpoint(self):
        """从磁盘加载检查点数据。

        返回:
            dict: 检查点数据，不存在则返回 None
        """
        checkpoint_file = self.session_dir / "checkpoint.json"
        if checkpoint_file.exists():
            try:
                return json.loads(checkpoint_file.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[TaskContext] 加载检查点失败: {e}")
        return None

    def clear_checkpoint(self):
        """清除已保存的检查点数据。"""
        checkpoint_file = self.session_dir / "checkpoint.json"
        try:
            checkpoint_file.unlink(missing_ok=True)
        except Exception as e:
            print(f"[TaskContext] 清除检查点失败: {e}")