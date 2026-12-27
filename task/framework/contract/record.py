# framework/contract.py
"""字段契约层：任务里每一个"来源不明的参数"都要过的唯一一道边界。

为什么要有这一层
----------------
任务的几何是确定性代码，模型/用户输入只是一份"参数补丁"。补丁进得来、但**没人
告诉用户它没生效**，是这类架构最伤的失败模式：

    模型返回 radius="八十"    -> float() 失败    -> 静默取默认 100
    模型返回 size=50（幻觉键）-> k in DEFAULTS   -> 无声消失

两种情况用户都会以为"已经调整了"，图却没变，也没有任何一条提示可查。本层的唯一职责
是：**任何被丢弃、被夹紧、被归一、被回退的值，都必须产出一条用户看得懂的说明**。
静默纠正在这里按 bug 处理。

四条硬约定
----------
1. `coerce(patch, base=...)` 是**补丁语义**：patch 里没出现的字段保持 base 的值。
   从字段默认值起算的实现，只要调用方传的是局部补丁，就会把其它字段悄悄重置。
   这里从接口上堵掉。
2. 解析失败的回退目标是 **base（上一轮的值）**，不是字段默认值。否则"用户上一轮
   把半径设成 250，这一轮模型回了个怪值"就会把 250 抹回 100。见 `KEEP`。
3. 纯函数：不依赖模型、网络、文件系统、上下文。所以能被单测穷举，也所以 LLM 服务
   没起时这道边界照样在工作。
4. 契约同时供**校验**与**提示词**使用（`prompt_schema()`），避免"提示词里写 >=3、
   代码里判 >=4"这类漂移。
"""

import re

__all__ = [
    "ContractViolation",
    "Coerced",
    "Field",
    "Number",
    "Integer",
    "Choice",
    "Record",
    "KEEP",
    "fmt_num",
]

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


class _Keep:
    """解析失败时"保持传入值"的哨兵。

    为什么要有它：早先版本字段失败就回退到自己的 `default`，于是 base=250 时模型
    回了个解析不出来的 "八十"，值掉回 100 —— 用户上一轮明确设过的值被一次失败解析
    抹掉。这跟"静默用默认值"是同一类错误，只是换了触发点。回退目标必须是传入的
    base，而 base 只有 `Record.coerce` 知道，所以字段用哨兵表达"我不动"。
    """

    __slots__ = ()

    def __repr__(self):  # pragma: no cover
        return "<KEEP>"


KEEP = _Keep()


class ContractViolation:
    """一次具体的契约违规。message 面向用户，kind 面向测试与统计。"""

    UNPARSEABLE = "unparseable"    # 收到值但解析不出来 -> 回退
    OUT_OF_RANGE = "out_of_range"  # 越界且不允许夹紧   -> 回退
    CLAMPED = "clamped"            # 越界              -> 夹到边界
    UNKNOWN_KEY = "unknown_key"    # 契约之外的字段（多半是模型幻觉）
    COERCED = "coerced"            # 合法但做了归一（"4.7"->4、别名、字段名同义词）

    __slots__ = ("key", "kind", "raw", "resolved", "message")

    def __init__(self, key, kind, raw, resolved, message):
        self.key = key
        self.kind = kind
        self.raw = raw
        self.resolved = resolved
        self.message = message

    def as_dict(self):
        return {"key": self.key, "kind": self.kind, "raw": self.raw,
                "resolved": self.resolved, "message": self.message}

    def __repr__(self):  # pragma: no cover - 调试辅助
        return f"<Violation {self.key}:{self.kind} raw={self.raw!r} -> {self.resolved!r}>"


class Coerced:
    """coerce() 的返回值：干净值 + 必须被朗读出来的说明。"""

    __slots__ = ("values", "violations", "notes", "changed")

    def __init__(self, values, violations, notes, changed):
        self.values = values
        self.violations = violations
        self.notes = notes      # 用户可读中文说明（去重后的 violations[].message）
        self.changed = changed  # 相对 base 真正变了的字段名

    def kinds(self):
        return [v.kind for v in self.violations]

    def __repr__(self):  # pragma: no cover
        return f"<Coerced {self.values} violations={len(self.violations)}>"


def _is_blank(v):
    """None / 空串 视为"没提供"，而不是"提供了一个非法值"。

    工具的可选参数靠 None 表达"这次不改这个字段"，混为一谈会把"未提供"误报成
    违规。
    """
    if v is None:
        return True
    if isinstance(v, str) and v.strip().lower() in ("", "null", "none", "undefined"):
        return True
    return False


def _display(v):
    """把任意值压成适合塞进中文提示的短文本。"""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return fmt_num(v)
    if isinstance(v, _Keep):
        return "保持不动"
    s = str(v).strip().replace("\n", " ")
    return s if len(s) <= 24 else s[:21] + "..."


def _to_number(raw):
    """尽力把标量收成 float，收不到返回 None（不猜、不编）。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().replace(",", "").replace("，", "").replace(" ", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    # "80mm"、"半径80"、"r=80" 这类带噪声写法：抠出第一个数字
    m = _NUM_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def fmt_num(v, integer=False):
    """给提示与用户看的数字格式：100.0 -> "100"，12.5 -> "12.5"。"""
    if integer:
        try:
            return str(int(round(float(v))))
        except (TypeError, ValueError):
            return str(v)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f.is_integer():
        return str(int(f))
    return f"{f:g}"


def _range_text(minimum, maximum):
    if minimum is not None and maximum is not None:
        return f"范围 {fmt_num(minimum)}~{fmt_num(maximum)}"
    if minimum is not None:
        return f"范围 >={fmt_num(minimum)}"
    if maximum is not None:
        return f"范围 <={fmt_num(maximum)}"
    return ""


class Field:
    """契约字段基类。

    参数:
        key    : 契约里的规范字段名
        label  : 面向用户的中文名（同时用作模型写同义词时的别名）
        default: 首次收集时"用户没给值"的兜底值。**不是**解析失败的回退目标——
                 回退目标是传入的 base，见 KEEP
        names  : 额外接受的字段名写法（如 "r"、"blades"、"叶片数量"）
    """

    def __init__(self, key, label, default, *, names=None, required=False):
        self.key = key
        self.label = label or key
        self.default = default
        self.required = required
        self.names = list(names or [])
        # 越界是否夹到边界；关掉（clamp=False）就变成"丢弃并保持不动"。
        self.clamp = True
        # 首次赋值（初始参数收集）没有"上一轮的值"可保持，那种场合回退到默认值才
        # 讲得通，所以文案跟着 fallback 走。每次 parse() 重设。
        self.fallback = "default"
        self._previous = default

    def keep_text(self):
        if self.fallback == "default":
            return f"默认值 {fmt_num(self.default, getattr(self, 'integer', False))}"
        return f"原值 {fmt_num(self._previous, getattr(self, 'integer', False))}"

    def accepted_names(self):
        """该字段能被认出来的所有写法 -> 规范名。别名匹配大小写不敏感。"""
        table = {}
        for n in [self.key, self.label] + self.names:
            if not n:
                continue
            table[str(n)] = self.key
            table[str(n).lower()] = self.key
        return table

    def hint(self):  # pragma: no cover - 子类实现
        raise NotImplementedError

    # ---------- 面向人的展示口径（表单与参数卡都从这里出，避免第二份真值）----------
    def ui_hint(self):
        """表单上那行小字：只写约束，不写给模型看的 "（key）= 数字" 口径。"""
        return ""

    def ui_options(self):
        return []

    def display(self, value):
        """值的可读写法。参数卡、摘要行、表单回填共用这一个函数。"""
        return "" if value is None else str(value)

    def parse(self, raw, previous=None):
        """返回 (值, [ContractViolation])。绝不抛异常，也绝不沉默。

        previous = base 里该字段的当前值；None 表示首次赋值。解析失败一律返回
        KEEP，由 coerce() 决定保持 previous 还是落回 default。
        """
        self.fallback = "default" if previous is None else "base"
        self._previous = self.default if previous is None else previous
        return self._parse(raw)

    def _parse(self, raw):  # pragma: no cover - 子类实现
        raise NotImplementedError


class Number(Field):
    """数值字段。integer=True 时四舍五入取整并如实报出。"""

    def __init__(self, key, label, default, *, minimum=None, maximum=None,
                 integer=False, clamp=True, **kw):
        super().__init__(key, label, default, **kw)
        self.minimum = minimum
        self.maximum = maximum
        self.integer = integer
        self.clamp = clamp

    def hint(self):
        parts = [f"{self.label}（{self.key}）= 数字"]
        if self.integer:
            parts.append("整数")
        rng = _range_text(self.minimum, self.maximum)
        if rng:
            parts.append(rng)
        parts.append(f"默认 {fmt_num(self.default, self.integer)}")
        return "，".join(parts)

    def ui_hint(self):
        rng = _range_text(self.minimum, self.maximum)
        return rng or ("整数" if self.integer else "")

    def display(self, value):
        if value is None or value == "":
            return ""
        return fmt_num(value, self.integer)

    def _parse(self, raw):
        notes = []
        num = _to_number(raw)
        if num is None:
            return KEEP, [ContractViolation(
                self.key, ContractViolation.UNPARSEABLE, raw, self._previous,
                f"{self.label} 未能识别成数字（收到「{_display(raw)}」），"
                f"保持{self.keep_text()}。")]

        if self.integer:
            snapped = int(round(num))
            if snapped != num:
                notes.append(ContractViolation(
                    self.key, ContractViolation.COERCED, raw, snapped,
                    f"{self.label} 需要整数，「{_display(raw)}」已取整为 {snapped}。"))
            num = float(snapped)

        if self.minimum is not None and num < self.minimum:
            if not self.clamp:
                notes.append(ContractViolation(
                    self.key, ContractViolation.OUT_OF_RANGE, raw, self._previous,
                    f"{self.label} 不能小于 {fmt_num(self.minimum, self.integer)}，"
                    f"「{_display(raw)}」已丢弃，保持{self.keep_text()}。"))
                return KEEP, notes
            num = float(self.minimum)
            notes.append(ContractViolation(
                self.key, ContractViolation.CLAMPED, raw, num,
                f"{self.label} 不能小于 {fmt_num(self.minimum, self.integer)}，"
                f"「{_display(raw)}」已调整为 {fmt_num(num, self.integer)}。"))
        elif self.maximum is not None and num > self.maximum:
            if not self.clamp:
                notes.append(ContractViolation(
                    self.key, ContractViolation.OUT_OF_RANGE, raw, self._previous,
                    f"{self.label} 不能大于 {fmt_num(self.maximum, self.integer)}，"
                    f"「{_display(raw)}」已丢弃，保持{self.keep_text()}。"))
                return KEEP, notes
            num = float(self.maximum)
            notes.append(ContractViolation(
                self.key, ContractViolation.CLAMPED, raw, num,
                f"{self.label} 不能大于 {fmt_num(self.maximum, self.integer)}，"
                f"「{_display(raw)}」已调整为 {fmt_num(num, self.integer)}。"))

        value = int(round(num)) if self.integer else float(num)
        return value, notes


class Integer(Number):
    def __init__(self, key, label, default, **kw):
        kw["integer"] = True
        super().__init__(key, label, default, **kw)


class Choice(Field):
    """枚举字段：值必须落在 values 里；values 之外的写法只认 value_aliases。

    values 的元素可以是字符串，也可以是数字（三值开关用 0/1/3 比 bool|None 稳：
    语法约束解码的后端对 anyOf 支持很差）。数字同样按**字符串**比较——
    模型回 1 和回 "1" 是同一个意思，不该被判成"不支持"。
    """

    def __init__(self, key, label, default, values, *, value_aliases=None, **kw):
        super().__init__(key, label, default, **kw)
        self.values = [str(v) for v in values]
        self.value_aliases = {str(k): v for k, v in (value_aliases or {}).items()}

    def _same(self, v):
        """按字符串比较返回 values 里的规范元素（保持原本的类型）。"""
        s = str(v).strip()
        return s if s in self.values else next((o for o in self.values if o == s), s)

    def hint(self):
        return (f"{self.label}（{self.key}）= 只能是 {'/'.join(self.values)} "
                f"之一（可写中文同义词），默认 {self.default}")

    def ui_hint(self):
        return ""

    def ui_options(self):
        """下拉选项：值仍是契约里的枚举，标签带上中文同义词。"""
        inverse = {}
        for alias, val in self.value_aliases.items():
            if str(val).strip() in self.values:
                v = str(val).strip()
                inverse.setdefault(v, [])
                if alias not in inverse[v] and alias != v:
                    inverse[v].append(alias)
        return [{"value": v, "label": f"{v}（{'/'.join(inverse[v])}）" if inverse.get(v) else v}
                for v in self.values]

    def display(self, value):
        if value is None or value == "":
            return ""
        text = str(value)
        for opt in self.ui_options():
            if opt["value"] == text:
                return opt["label"]
        return text

    def _parse(self, raw):
        text = str(raw).strip()
        cand = text.lower()
        if cand in self.values:
            if cand == text:
                return self._same(cand), []
            return self._same(cand), [ContractViolation(
                self.key, ContractViolation.COERCED, raw, cand,
                f"{self.label}「{_display(raw)}」已归一为 {cand}。")]

        aliased = self.value_aliases.get(text) or self.value_aliases.get(cand)
        if aliased is not None and str(aliased).strip() in self.values:
            return self._same(aliased), [ContractViolation(
                self.key, ContractViolation.COERCED, raw, aliased,
                f"{self.label}「{_display(raw)}」按同义词使用了 {aliased}。")]

        return KEEP, [ContractViolation(
            self.key, ContractViolation.UNPARSEABLE, raw, self._previous,
            f"{self.label}不支持「{_display(raw)}」（可选 {'/'.join(self.values)}），"
            f"保持{self.keep_text()}。")]


class Record:
    """一组字段 = 一类参数（通常就是一个任务节点的输入/输出契约）。"""

    def __init__(self, *fields):
        self.fields = list(fields)
        self.by_key = {f.key: f for f in self.fields}
        self.name_table = {}
        for f in self.fields:
            for alias, target in f.accepted_names().items():
                self.name_table.setdefault(alias, target)

    def keys(self):
        return list(self.by_key)

    def defaults(self):
        return {f.key: f.default for f in self.fields}

    def prompt_schema(self):
        """渲染成可塞进 system prompt 的参数说明（与校验同源，不会漂移）。"""
        return "\n".join(f"- {f.hint()}" for f in self.fields)

    def form_fields(self, current=None):
        """"一次填完"的参数表单描述。

        约束、默认值、可选值全部来自契约：不会出现"表单让填 2、提交后被夹成 3"
        这种两个界面各说一套的事。current 用于回填实际值（没给就留空占位，
        空 = 用默认值，这个约定由前端 placeholder 表达）。
        """
        current = current or {}
        out = []
        for f in self.fields:
            options = f.ui_options()
            ftype = "select" if options else ("int" if getattr(f, "integer", False) else "number")
            spec = {
                "key": f.key,
                "label": f.label,
                "hint": f.ui_hint(),
                "type": ftype,
                # default 是"留空时要回填的那个值"，必须是契约自己认得写法；
                # default_label 才是给人看的（颜色会带上中文同义词）。
                "default": "" if f.default is None else str(f.default),
                "default_label": f.display(f.default),
                "value": f.display(current[f.key]) if f.key in current else "",
            }
            if options:
                spec["options"] = options
            out.append(spec)
        return out

    def card_fields(self, values, changed=(), warned=(), asked=None):
        """参数一览卡。取代"每问一个参数就往对话里刷一行"的老做法。"""
        values = values or {}
        out = []
        for f in self.fields:
            item = {"key": f.key, "label": f.label, "value": f.display(values.get(f.key, f.default))}
            if asked is not None and f.key == asked:
                item["state"] = "asked"
            if f.key in tuple(changed or ()):
                item["state"] = "changed"
            if f.key in tuple(warned or ()):
                item["state"] = "warn"     # 被纠正过：值是真的，但用户该看见
            if f.ui_hint():
                item["hint"] = f.ui_hint()
            out.append(item)
        return out

    def resolve_name(self, key):
        """补丁键名 -> 规范字段名；认不出来返回 None。"""
        if key in self.by_key:
            return key
        text = str(key).strip()
        return self.name_table.get(text) or self.name_table.get(text.lower())

    # 「半径=80 叶片=6」这类直写语法的分隔符。值里不能出现它们——
    # 需要写带空格的复杂值时走表单，不靠这条语法硬撑。
    _ASSIGN_SPLIT = "，,、;；\n\t "

    def match_assignments(self, text):
        """解析直写语法 → ({规范字段名: 原始文本}, [看不懂的片段])。

        **现状：这条线未接线** —— 全仓没有消费者（含 server/前端/示例；曾是
        `node._fail` 话术里「半径=80 叶片=6」的出处，话术已撤，见
        `tests/test_iteration_budget.py::test_failure_copy_never_promises_an_unwired_input_path`）。
        要接就先接**输入路由**（用户消息先过这里、认不全再交模型），别先把话术加回去。

        键认英文字段名，也认 label 与 aliases（与 resolve_name 同源，不再写第二份
        对照表）。这里只管语法、不校验值：值一律交给 coerce()，于是"被夹到边界"
        和"非法输入保持原值"在所有任务里是同一套说法。
        """
        text = "" if text is None else str(text)
        if "=" not in text:
            return {}, [text.strip()] if text.strip() else []
        normalized = text
        for ch in self._ASSIGN_SPLIT:
            normalized = normalized.replace(ch, "\n")
        changes = {}
        unknown = []
        for token in normalized.split():
            key, _, value = token.partition("=")
            field = self.resolve_name(key.strip())
            value = value.strip()
            if not field or not value:
                unknown.append(token)
                continue
            changes[field] = value
        return changes, unknown

    def parse_assignments(self, text):
        """全部片段都认得才返回字典，否则返回 None。

        给"后面还有模型兜底"的流程用：一条指令认出一个键就应用一个、剩下的悄悄丢掉，
        比整条不认更糟——「叶片=6 颜色调亮」只改叶片，用户却以为两句都生效了。
        """
        changes, unknown = self.match_assignments(text)
        return changes if (changes and not unknown) else None

    def coerce(self, patch, base=None):
        """把一份来源不明的补丁收成干净值。

        参数:
            patch: dict，可只含部分字段（补丁语义）；None 视为空补丁
            base : 上一份合法状态；缺省时用字段默认值兜底
        返回:
            Coerced(values, violations, notes, changed)
        """
        first_assignment = base is None
        base = self.defaults() if first_assignment else dict(base)
        if patch is None:
            patch = {}
        if not isinstance(patch, dict):
            msg = f"没有收到结构化的参数（收到 {type(patch).__name__}），本轮未做任何修改。"
            return Coerced(base, [ContractViolation("_", ContractViolation.UNPARSEABLE,
                                                    patch, None, msg)], [msg], [])

        values = dict(base)
        violations = []
        routed = set()
        assigned = set()
        # base 里已有的键是"调用方交进来的现状"，不是模型这一轮的提案：
        # 它们即使不在本契约里（例如意图分诊节点收到整份任务状态），也不该被念成
        # 「忽略了契约之外的参数」——那是给"模型写错字段名"用的告警。
        inherited = set() if first_assignment else set(base.keys())

        for f in self.fields:
            hit = None
            for k in patch:
                if k in routed:
                    continue
                if k == f.key or self.resolve_name(k) == f.key:
                    hit = k
                    break
            if hit is None:
                continue
            routed.add(hit)
            raw = patch[hit]
            if _is_blank(raw):
                continue  # "未提供"不是违规
            if hit != f.key:
                violations.append(ContractViolation(
                    f.key, ContractViolation.COERCED, hit, f.key,
                    f"参数名「{hit}」不是契约字段名，已按 {f.label}（{f.key}）理解。"))
            previous = None if first_assignment else base.get(f.key)
            value, notes = f.parse(raw, previous)
            if isinstance(value, _Keep):
                value = base.get(f.key, f.default)
            values[f.key] = value
            assigned.add(f.key)
            violations.extend(notes)

        for k, v in patch.items():
            if k in routed or _is_blank(v) or k in inherited:
                continue
            violations.append(ContractViolation(
                str(k), ContractViolation.UNKNOWN_KEY, v, None,
                f"忽略了契约之外的参数 {k}={_display(v)}（字段名可能写错了）。"))

        notes, seen = [], set()
        for v in violations:
            if v.message not in seen:
                seen.add(v.message)
                notes.append(v.message)

        # 只认**这一轮真落过值**的字段：base 里没有契约字段时（agent 步的 base 是
        # `sees` 投影，不含契约键），没交上来的字段在 values 里是缺席的，拿它跟默认值
        # 比会把"没交"念成"改了"，`_finalize` 再按 changed 去取 clean[k] 就取不到。
        changed = [f.key for f in self.fields
                   if f.key in assigned
                   and _norm(values.get(f.key)) != _norm(base.get(f.key, f.default))]
        return Coerced(values, violations, notes, changed)


def _norm(v):
    """比较用：100 与 100.0 视为同一个值，避免"已修改"虚报。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return v
