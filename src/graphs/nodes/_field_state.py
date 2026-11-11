"""字段存在性三态判定公共工具（统一口径）

字段取值按以下四态判定：

- ``absent``      ：文档中不存在该字段的标签/表头 → **不判定**（视为通过，不输出审核条目）
- ``blank``       ：存在该字段标签但取值为空串/纯空白 → **判不通过**（字段存在但空白未填写）
- ``placeholder`` ：取值为占位符（``/`` ``\\`` ``／`` ``＼`` ``—`` ``无``）→ **不判定**（视为通过）
- ``value``       ：有实际取值 → 按业务规则判定

约定与注意事项：
1. **空串绝不是占位符**，必须判为 ``blank``，否则「字段存在但空白」会被放行；
2. 模型未声明状态（``declared`` 缺失/非法）且取值为空时，按 ``absent`` 处理 ——
   「不可判定」不判不通过，避免抽取侧漏输出状态导致大面积误报；
3. 模型声明与取值自相矛盾时以取值为准（非空取值不可能是不存在/占位符）。
"""
from typing import Any, Dict

STATE_ABSENT = "absent"
STATE_BLANK = "blank"
STATE_PLACEHOLDER = "placeholder"
STATE_VALUE = "value"

ALL_STATES = (STATE_ABSENT, STATE_BLANK, STATE_PLACEHOLDER, STATE_VALUE)

# 占位符取值集合（**空串不得进入本集合**）
PLACEHOLDER_TOKENS = frozenset({"/", "\\", "／", "＼", "—", "无"})

# 模型可能输出的状态别名 → 标准状态
_STATE_ALIASES: Dict[str, str] = {
    "absent": STATE_ABSENT,
    "missing": STATE_ABSENT,
    "not_found": STATE_ABSENT,
    "不存在": STATE_ABSENT,
    "无该字段": STATE_ABSENT,
    "未出现": STATE_ABSENT,
    "无标签": STATE_ABSENT,
    "blank": STATE_BLANK,
    "empty": STATE_BLANK,
    "空白": STATE_BLANK,
    "空": STATE_BLANK,
    "未填写": STATE_BLANK,
    "存在但为空": STATE_BLANK,
    "placeholder": STATE_PLACEHOLDER,
    "na": STATE_PLACEHOLDER,
    "占位符": STATE_PLACEHOLDER,
    "不适用": STATE_PLACEHOLDER,
    "value": STATE_VALUE,
    "有值": STATE_VALUE,
    "已填写": STATE_VALUE,
}


def normalize_field_state(value: Any) -> str:
    """把模型声明/历史写法归一为标准四态；无法识别返回空串"""
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return ""
    if text in _STATE_ALIASES:
        return _STATE_ALIASES[text]
    if text in ALL_STATES:
        return text
    return ""


def is_placeholder_value(value: Any) -> bool:
    """取值是否为「不适用」占位符（空串不算占位符）"""
    text = str(value if value is not None else "").strip()
    if not text:
        return False
    return text in PLACEHOLDER_TOKENS


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def field_state(value: Any, declared: Any = "") -> str:
    """判定单个字段的存在性状态（四态之一）

    :param value: 抽取到的取值（外部输入，允许 None/非字符串）
    :param declared: 抽取侧声明的状态（可选，优先采信，但与取值矛盾时以取值为准）
    """
    text = _text(value)
    state = normalize_field_state(declared)
    if text:
        # 非空取值：只可能是占位符或真实取值
        return STATE_PLACEHOLDER if is_placeholder_value(text) else STATE_VALUE
    # 取值为空：采信声明；未声明按 absent（不可判定不判不通过）
    if state in (STATE_ABSENT, STATE_BLANK, STATE_PLACEHOLDER):
        return state
    return STATE_ABSENT


def state_map(raw: Any) -> Dict[str, str]:
    """读取抽取结果中的 fieldState 映射（非 dict 时返回空表）"""
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        state = normalize_field_state(value)
        if state:
            result[key] = state
    return result


def read_state(states: Any, key: str) -> str:
    """从 fieldState 映射中读取指定字段的状态（缺失返回空串）"""
    if not isinstance(states, dict):
        return ""
    return normalize_field_state(states.get(key))


def is_judged_state(state: str) -> bool:
    """该状态是否需要产出判定结论（只有 blank / value 需要）"""
    return state in (STATE_BLANK, STATE_VALUE)
