# framework/kernel/engine.py
"""工作流驱动：把 `Workflow` 一步步跑完，管好数据、事件、容错与归属。

一步的执行顺序：
    check_stopped → ctx.step(名字) → 注入产物声明 → 声明输入必到（needs）
    → 按执行器分派 → 结果并进 data → 按声明登记产物（deliverables）
    → 交付物自检（声明了 deliverable 却没登记任何产物 ⇒ 响一声）

容错策略（都在 `Step` 上声明，不藏在任务代码里）：
    retry   : 失败重试次数（只对"抛异常"的那类失败生效）
    default : 失败时写进数据的兜底值（dict），写之前播一条 problem 级消息
    optional: 失败不阻断后续

一条硬规矩：**模型说"没听懂"不掀任务**。LLM 步骤拿不到结果时返回 None，
由 retry/default/optional 决定下一步；只有 TaskStopped 与 LLMUnavailable
这两种"要冒到顶"的异常会穿透。
"""

from __future__ import annotations

import contextlib
import json
import shutil
from pathlib import Path

from .data import DataValueMissing, TaskData
from .facade import ctx_of, workflow_of
from .spec import KernelError, StepFailed, StepInputMissing
from framework.timing import span as _time_span

__all__ = ["StepIO", "run_workflow"]


class StepIO:
    """步骤代码看到的唯一门面。

    为什么不让步骤直接摸 ctx / Step / Workflow：
      · `require/put` 才有归因（谁写的、缺了找谁），直接摸 ctx 就绕过了数据契约；
      · `artifact` 顺手做了"文件必须落在 outputs/ 下"的校验；
      · `decl()/flow()` 只给**声明**，不给 `Step` 对象 —— 任务读不到框架内部形状；
      · `console()/program()` 由框架统一发 `task_console*` 事件（协议只有一份）；
      · 要换实现（比如步骤级沙箱）也只动这里。

    硬约束：`ctx / step / workflow / data` 全部私有（`_ctx/_step/_workflow/_data`）。
    任务需要什么就在这里加**方法**；`tests/test_task_facade.py` 盯着"任务代码不许
    出现 io.ctx / io.step / io.workflow / io.data"。
    """

    __slots__ = ("_ctx", "_data", "_step", "_workflow", "_task_dir")

    def __init__(self, ctx, data, workflow, step):
        self._ctx = ctx
        self._data = data
        self._step = step
        self._workflow = workflow
        self._task_dir = None

    # ---------------- 路径 ----------------
    def task_dir(self):
        """本任务包的目录（技能解析用：<任务包>/skill/*.md 优先）。"""
        return self._task_dir

    def session_dir(self):
        """本次会话的根目录（`<会话>/outputs` 的上一级）。"""
        return getattr(self._ctx, "session_dir", None)

    def outputs_dir(self):
        """产物目录：写到这里才能被 `deliver()` 登记。"""
        d = getattr(self._ctx, "outputs_dir", None)
        return Path(d) if d else Path(".")

    def data_dir(self):
        """给步骤用的"任务工作目录"（变体的 `<名字>_work`，没有就回退会话目录）。"""
        path = getattr(self._ctx, "workdir_path", None)
        if path:
            return path
        return getattr(self._ctx, "session_dir", None)

    # ---------------- 数据 ----------------
    def require(self, *keys):
        """取这一步声明的输入。缺了就抛（消息里点名缺哪个、该谁产出）。"""
        return self._data.require(*keys)

    def get(self, key, default=None):
        return self._data.get(key, default)

    def put(self, key=None, value=None, **kw):
        """写数据。两种用法：`io.put("verdict", v)` 或 `io.put(verdict=v, chain=c)`。"""
        if kw and key is not None:
            raise KernelError("io.put() 一次只用一种写法：位置参数或关键字参数")
        if kw:
            self._data.update(kw)
        elif key is not None:
            self._data.put(key, value)

    def raw(self):
        """整份数据的只读快照（浅拷贝）。要写请用 `put()`。"""
        return self._data.raw()

    # ---------------- 声明 ----------------
    def decl(self):
        """本步的**只读声明**：名称/类型/产物/轮次预算。"""
        return self._step.decl()

    def flow(self):
        """整条流程每一步的只读声明（顺序即执行顺序）。"""
        return tuple(s.decl() for s in (self._workflow.steps or ()))

    # ---------------- 界面 ----------------
    def progress(self, text, kind=""):
        try:
            self._ctx.progress(text, kind)
        except Exception:                    # 播报失败不能拖垮任务
            pass

    def artifact(self, filename, label=""):
        """登记一个产物（文件必须已经在 outputs/ 下）。返回文件名，方便串起来用。

        这是**底层**入口：框架按 flow.yaml 的 deliverables 登记时走它，老任务也走它。
        声明式流程里的任务代码请用 `deliver()`（只认声明、label 取声明）。
        """
        try:
            self._ctx.artifact(filename, label=label)
        except Exception as e:               # pragma: no cover - 假 ctx 才会到这里
            self.progress(f"⚠️ 产物登记失败（{filename}）：{type(e).__name__}: {e}", "problem")
        return filename

    def deliver(self, filename):
        """把本步 flow.yaml 声明过的一个产物登记到右栏（label 取声明，不在这里写）。

        声明只有一处：flow.yaml 的 deliverables。名字没声明、或文件没落进 outputs/，
        都当场抛 —— 这样"右栏里有什么"永远能对着 YAML 一条条核对。
        """
        return self._ctx.deliver(filename)

    def collect_products(self, src_dir) -> list:
        """把外部程序生成在别处的产物，按本步 `deliverables` 的声明收进 outputs 并登记。

        为什么开这一颗：`deliver(name)` 只认**已经落进 outputs/** 的文件，于是"照着声明
        逐个：在不在？拷进去、登记；不在就播一条"这段十来行的样板，在每个"产物由外部程序
        生成"的步骤里都要抄一遍 —— 仓库里出现过四份，而且各份的 optional 处理还不一样
        （有两份干脆把名单在 Python 里又写了一遍，等于两处真值）。名单的唯一真源是 yaml。

        返回登记成功的文件名。非 optional 的缺项播一行 ⚠️ 而不抛：少出一张图要让人看见，
        不必把这一步判死；真要判死，对着返回值自己 raise（步骤结束时框架还会按非 optional
        声明核对一次，缺的那一项在那儿会变成失败）。
        """
        src = Path(str(src_dir))
        out = Path(self.outputs_dir())
        out.mkdir(parents=True, exist_ok=True)
        got: list[str] = []
        for item in self.decl().deliverables:
            name = str((item or {}).get("file") or "").strip()
            if not name:
                continue
            here = src / name
            if here.is_file():
                shutil.copyfile(here, out / name)
                self.deliver(name)              # label 取 yaml 声明，不在这里写
                got.append(name)
            elif not (item or {}).get("optional"):
                self.progress(f"⚠️ 没生成 {name}（右栏不会有这一项）", "problem")
        return got

    @contextlib.contextmanager
    def parked(self):
        """等人期间把本步占着的资源收起来；退出时**一定**恢复（除非明确说不必）。

            with io.parked() as stay:
                ans = gates.ask_stuck(io, 为什么卡住)      # 人可能走开十分钟
            stay("停" not in ans)                          # 不调 = 照常恢复

        为什么要这一颗：`pause()` 忘了配对恢复，会话目录就删不掉、下一步的工具还会拿到
        一个空句柄；而手写配对最容易在异常/中止那两条路上漏掉后半截。框架只保证"成对"，
        **收不收仍是任务的判断** —— 一次人在环里连问几轮时，每轮都重启常驻进程会把等待
        变成几十秒起步。没声明 `flow.yaml` 的 `park:` 的步骤，这里是空操作。
        """
        fn = None
        step = self._step
        if step is not None and getattr(step, "park", ""):
            fn = step.resolve_park(getattr(workflow_of(self), "base_dir", "") or "")
        stay = _Stay()
        if callable(fn):
            try:
                stay.resume = fn(self, getattr(workflow_of(self), "env", None))
            except Exception as e:                 # noqa: BLE001 收不成也要让人问得下去
                self.progress(f"⚠️ 挂起本步资源失败（{type(e).__name__}: {e}）"
                              "；照常问人", "problem")
        try:
            yield stay
        finally:
            stay.close(self)

    def program(self, argv, **kw):
        """跑一个程序并把输出实时推到命令行面板（见 kernel/console.py）。"""
        from .console import run_program
        return run_program(self._ctx, argv, **kw)

    def console(self, label="", cmdline=(), cwd="〈本会话目录〉"):
        """命令行面板的一块（逐行喂：`con.write(line)` / `con.close()`）。

        事件协议归框架：任务只负责把程序的行**喂进来**，不自己拼 `task_console*`。
        """
        from .console import Console
        return Console(self._ctx, label=label, cmdline=cmdline, cwd=cwd)

    # ---------------- 交互 ----------------
    def ask(self, prompt, default=None, **kw):
        return self._ctx.ask(prompt, default=default, **kw)

    def ask_form(self, prompt, fields, **kw):
        return self._ctx.ask_form(prompt, fields, **kw)

    def ask_number(self, prompt, default=0.0, is_int=False, **kw):
        return self._ctx.ask_number(prompt, default=default, is_int=is_int, **kw)

    def checkpoint(self, prompt, **kw):
        """挂起等人（`mode=text/choice/form/guide/multi_guide` 由 ctx 解释）。"""
        return self._ctx.checkpoint(prompt, **kw)

    def check_stop(self):
        """用户点了中止就在这里抛 TaskStopped（长循环每圈都该问一次）。"""
        return self._ctx.check_stopped()

    # 表单挂起期间用户可能点了「导入 input_data.py」：宿主的解析结果暂存在这里，
    # 由任务自己的表单层取走并清空（表单协议的一部分，见 docs/15）。
    @property
    def pending_import(self):
        return getattr(self._ctx, "pending_import", None)

    @pending_import.setter
    def pending_import(self, value):
        try:
            self._ctx.pending_import = value
        except Exception:                # noqa: BLE001 只读 ctx 就退化成不缓存
            pass

    @property
    def pending_import_name(self):
        return getattr(self._ctx, "pending_import_name", "") or ""

    @pending_import_name.setter
    def pending_import_name(self, value):
        try:
            self._ctx.pending_import_name = value
        except Exception:                # noqa: BLE001
            pass

    def __repr__(self):                      # pragma: no cover
        return f"<StepIO step={self._step.name} kind={self._step.executor}>"


def _ensure_data(ctx, workflow) -> TaskData:
    data = getattr(ctx, "data", None)
    if not isinstance(data, TaskData):
        data = TaskData(emit=getattr(ctx, "emit", None))
        try:
            ctx.data = data
        except Exception:                    # 只读 ctx（测试假件）就退化成局部数据
            pass
    setter = getattr(data, "set_producers", None)
    if callable(setter):
        setter(workflow.producers_map())
    return data


def _dispatch(step, io):
    """分派到三种执行器。返回 dict（并进 data）或 None。

    None 也算"跑成了"：code 步可以只 `io.put()` 不 return。跑成但没交出字段时，
    由 `delivers` 的承诺校验（`_require_declared`）在这一步当场说清楚，不许把
    一句和原因无关的 AttributeError 抛给写任务的人。
    """
    kind = step.executor
    if kind == "code":
        fn = step.resolve_run(getattr(workflow_of(io), "base_dir", "") or "")
        # code 步收 (io, env)。env 由 task.yaml 的 `env:` 装配，框架原样传、不认识内容。
        out = fn(io, getattr(workflow_of(io), "env", None))
        if out is None or isinstance(out, dict):
            return out
        return {step.name: out}
    if kind == "llm":
        from .agent import run_agent_step
        values = run_agent_step(step, io)
        if not values:
            # 交出空字段不算这一步成功。以前这里 `return None`，于是"模型白跑一轮"被当成
            # "这步没东西要并"，症状推到下一步才炸成"缺输入"—— 而那时没人会想到原因在上一格。
            raise StepFailed(f"「{step.name}」这个模型步骤没交出任何字段"
                             "（上面那条 ⚠️ 写了原因；通常是对不上契约字段名，"
                             "或提示词没让它非答不可）")
        if step.agent.writes:
            return {step.agent.writes: values}
        return values
    if kind == "collab":
        from .collab import run_collab_step
        out = run_collab_step(step, io)
        key = step.collab.writes or step.name
        return {key: out}
    raise KernelError(f"未知执行器：{kind}")


def _require_declared(step, data) -> None:
    """这一步在 flow.yaml 声明要写的键（`delivers`，内部字段 `Step.gives`）必须真在运行态里。

    为什么值得当场抛：`delivers` 是这一步对下游唯一的承诺。不兑现时症状出现在**下一步**
    （"这一步缺输入：应由「X」产出"），人得回头翻半天的播报才知道 X 那一步根本没写值；
    更坏的是那一步当时播的是"成功"。声明与执行对不上，声明就退化成了注释。
    """
    missing = [k for k in (step.gives or ()) if k not in data.raw()]
    if missing:
        raise StepFailed(f"步骤「{step.name}」声明产出 {'、'.join(missing)}，"
                         "却没写进运行态（`delivers` 只是声明，值要靠 return 或 io.put()）")



class _Stay:
    """`io.parked()` 的退出开关：默认恢复，任务可以明说"这次不必"。"""

    def __init__(self):
        self.resume = None
        self.keep = True
        self._done = False

    def __call__(self, keep_running=True) -> None:
        self.keep = bool(keep_running)

    def close(self, io) -> None:
        if self._done:
            return
        self._done = True
        if not self.keep or not callable(self.resume):
            return
        try:
            self.resume()
        except Exception as e:                     # noqa: BLE001 恢复不成得更响地让人看见
            io.progress(f"⚠️ 恢复本步资源失败（{type(e).__name__}: {e}）："
                        "下一步的工具可能调不动", "problem")


def _short(e: BaseException) -> str:
    text = f"{type(e).__name__}: {e}"
    return text if len(text) <= 400 else text[:397] + "..."


def run_workflow(workflow, ctx, *, plan: bool = True):
    """按顺序跑完整条流程。返回本次运行的 data 快照（dict）。"""
    if plan:
        ctx.plan(workflow.plan, meta=workflow.meta)
    data = _ensure_data(ctx, workflow)
    produced = []          # 每步结束后登记"这一步写进了哪些键"，收尾可播报

    for step in workflow.steps:
        ctx.check_stopped()
        ctx.step(step.name)
        data.set_step(step.name)
        # 产物声明只在 flow.yaml 一处：把本步的 {文件: 右栏说明} 注入 ctx，
        # 之后 ctx.deliver()/ctx.artifact() 都拿它当白名单（没声明的步骤为 None，照旧自由登记）。
        ctx.step_artifacts = ({d["file"]: d.get("label") or d["file"]
                               for d in step.deliverables} or None)
        ctx.step_delivered = set()
        io = StepIO(ctx, data, workflow, step)
        io._task_dir = getattr(ctx, "task_dir", None)
        # note 只对"跑硬编码程序"的步骤播：那种步骤中间可能几分钟没别的输出，
        # 需要一句"这一步在干什么"当锚点；其余步骤自己会播更有信息量的进度。
        if step.note and step.console:
            io.progress(f"ℹ️ {step.note}", "step")

        # ---- 1) 输入必到
        try:
            if step.needs:
                io.require(*step.needs)
        except DataValueMissing as e:
            if step.optional:
                io.progress(f"⚠️ 跳过「{step.name}」：{e}", "problem")
                continue
            raise StepInputMissing(f"「{step.name}」开始前就缺输入：{e}") from e

        # ---- 2) 交付物基线（deliverable 自检用）
        before_artifacts = _artifact_count(ctx)

        # ---- 3) 分派（带重试）
        result = None
        last_error = None
        attempts = max(0, int(step.retry)) + 1
        for attempt in range(1, attempts + 1):
            ctx.check_stopped()
            ctx.step_delivered = set()      # 每次重试重新记：上一把登记过的产物不算这一把的
            try:
                with _time_span(ctx, "step", step.name, attempt=attempt):
                    result = _dispatch(step, io)
                last_error = None
                break
            except Exception as e:           # noqa: BLE001
                name = type(e).__name__
                # 中止永远冒到顶（不许被兜底吸收）
                if name == "TaskStopped":
                    raise
                # 服务不可用：没有兜底策略时也冒到顶（调用方要永久降级）；
                # 声明了 default/optional 的步骤可以自己吸收（比如"模型不可用就跳过这一步"）。
                if name == "LLMUnavailable" and step.default is None and not step.optional:
                    raise
                if isinstance(e, (StepInputMissing, DataValueMissing)):
                    raise
                last_error = e
                if attempt < attempts:
                    io.progress(f"🔁 「{step.name}」第 {attempt} 次失败，重试：{_short(e)}", "problem")

        # ---- 4) 失败收口
        if result is None and last_error is not None:
            if step.default is not None:
                io.progress(f"⚠️ 「{step.name}」失败，改用兜底值：{_short(last_error)}", "problem")
                data.update(step.default, by=step.name)
            elif step.optional:
                io.progress(f"⚠️ 「{step.name}」失败已跳过（optional）：{_short(last_error)}", "problem")
            else:
                raise StepFailed(f"步骤「{step.name}」失败：{_short(last_error)}") from last_error
        elif result:
            data.update(result)
        if not (result is None and last_error is not None):
            # ---- 5) `delivers` 是承诺，不是注释
            try:
                _require_declared(step, data)
            except StepFailed as e:
                if step.default is not None:
                    io.progress(f"⚠️ {e}；改用兜底值", "problem")
                    data.update(step.default, by=step.name)
                elif step.optional:
                    io.progress(f"⚠️ {e}；这一步是 optional，先认下", "problem")
                else:
                    raise
            produced.append((step.name, list((result or {}).keys())))

        # ---- 4.5) 声明的产物：文件必须在 outputs/ 里，框架登记到右栏并核对。
        # 只有"这一步真的跑成了"才登记（optional 步骤失败、或用了 default 兜底时不登记）。
        if step.deliverables and not (result is None and last_error is not None):
            _register_deliverables(io, step)

        # ---- 5) 交付物自检（老写法）：只有 deliverable=True 但没给声明时才有意义
        if step.deliverable and not step.deliverables \
                and _artifact_count(ctx) <= before_artifacts:
            io.progress(f"⚠️ 「{step.name}」声明了交付物，但这一步没有登记任何产物"
                        f"（应调用 io.deliver(...) 或把它写进 flow.yaml 的 deliverables）", "problem")

    return data.raw()


def _register_deliverables(io, step) -> None:
    """按 flow.yaml 的 deliverables 登记本步产物（右栏下载链接的唯一来源）。

    两种声明，两种收口：
      · 非 optional —— 这一步**必然**产出：框架在这里核对并登记（文件必须在 outputs/，
        缺了就是步骤失败）；已经用 `io.deliver()` 点过名的跳过（不重复占一行）。
      · optional —— 这一步**可能**产出（重导/重出那一版才有）：只认代码里的
        `io.deliver()`，这里不自动登记。否则上一版还躺在 outputs/ 里时会被重复登记成
        "这一步又产出了一版"，而它其实什么都没做。
    """
    ctx = ctx_of(io)
    out_dir = getattr(ctx, "outputs_dir", None)
    delivered = getattr(ctx, "step_delivered", set()) or set()
    for d in step.deliverables:
        fn = d["file"]
        if fn in delivered or d.get("optional"):
            continue
        path = Path(out_dir) / fn if out_dir else None
        if path is not None and path.is_file():
            io.artifact(fn, label=d.get("label") or fn)
        else:
            raise StepFailed(
                f"「{step.name}」声明的交付物没有生成：{fn}"
                f"（步骤应把文件写到 outputs/；声明见 flow.yaml）")


def _artifact_count(ctx) -> int:
    try:
        return int(getattr(ctx, "artifact_count", 0) or 0)
    except Exception:                        # pragma: no cover
        return 0