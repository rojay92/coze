"""审核节点：原始记录日期逻辑审核（逐份审核每份原始记录**自身**的日期链 + 成型日期/龄期推算）

取值口径：只读取每份原始记录自己的结构化数据（`originBaseData[].fileData`）中的
`testDate`（试验日期，只有单点）/ `detectionDate`（检测日期，单点）/
`detectionStartDate`、`detectionEndDate`（检测日期为时间段时的开始/结束日期）/
`formDate`（成型日期）/ `ageDate`（龄期）/ `recordDate`（记录日期），
不引用报告日期、不引用委托单日期，也不跨文件合并，因此与「报告日期逻辑审核」的结论不重复。

审核规则按该份原始记录实际能取到的日期动态适配：规则所需的每个日期都能解析时才判定，
任一日期缺失或无法解析时该条规则直接跳过（不判不通过、不计入明细）；一份原始记录内
没有可判定的规则时判「通过」并说明原因。
"""
import logging
import re
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import (
    OriginBaseDataItem,
    OriginDateLogicAuditInput,
    OriginDateLogicAuditOutput,
)
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._audit_utils import first_str, parse_date
from graphs.nodes._date_audit_helper import DATE_LABELS, audit_rules

logger = logging.getLogger(__name__)

# 逐份原始记录自身的日期规则：(编号, 名称, 左侧键, 右侧键, 期望关系)
# O1~O2 表示「试验日期落在检测日期区间内」（检测日期为时间段时），O3 覆盖检测日期为单点的情况
_ORIGIN_RULES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("O1", "试验日期不早于检测开始日期", "detectionStartDate", "testDate", "检测开始日期≤试验日期"),
    ("O2", "试验日期不晚于检测结束日期", "testDate", "detectionEndDate", "试验日期≤检测结束日期"),
    ("O3", "试验日期不晚于检测日期", "testDate", "detectionDate", "试验日期≤检测日期"),
    ("O4", "检测开始日期不晚于检测结束日期", "detectionStartDate", "detectionEndDate", "检测开始日期≤检测结束日期"),
    ("O5", "检测日期不晚于记录日期", "detectionDate", "recordDate", "检测日期≤记录日期"),
    ("O6", "检测结束日期不晚于记录日期", "detectionEndDate", "recordDate", "检测结束日期≤记录日期"),
    ("O7", "试验日期不晚于记录日期", "testDate", "recordDate", "试验日期≤记录日期"),
)

# 输出变量 originDateAudit 的固定标签（输出变量属性）
_OUTPUT_LABEL: str = "原始记录日期逻辑性审核"

# 参与日期解析的字段（龄期不是日期，单独处理）
_DATE_KEYS: Tuple[str, ...] = (
    "testDate",
    "detectionDate",
    "detectionStartDate",
    "detectionEndDate",
    "formDate",
    "recordDate",
)

# 成型日期 + 龄期 = 试验日期（容差天数，0 表示严格相等）
_AGE_RULE_ID: str = "O8"
_AGE_RULE_NAME: str = "成型日期加龄期等于试验日期"
_AGE_TOLERANCE_DAYS: int = 0
_AGE_PATTERN = re.compile(r"(\d+)(\.\d+)?\s*([a-zA-Z\u4e00-\u9fa5]*)")
_AGE_DAY_UNITS: Tuple[str, ...] = ("", "d", "day", "days", "天", "日")
_AGE_HOUR_UNITS: Tuple[str, ...] = ("h", "hr", "hours", "小时")

# 通过项的固定说明文案
_PASS_SUMMARY: str = "日期先后逻辑符合要求"
_FAIL_SUMMARY: str = "日期先后逻辑不成立"

def _parse_age_days(value: Any) -> Optional[int]:
    """把龄期文本解析为天数；无法解析（缺单位换算依据/非整数天/不支持的单位）返回 None

    支持：`28d` / `28天` / `28` / `标养28d`（取首个“数字+单位”）；
    `48h` / `48小时` 仅在能被 24 整除时折算为天；`90min`、`7.5d` 等不支持，返回 None。
    """
    text: str = first_str(value)
    if not text:
        return None
    matched = _AGE_PATTERN.search(text)
    if matched is None:
        return None
    # 小数龄期（7.5d）无法按整日推算，直接跳过
    if matched.group(2):
        return None
    try:
        amount: int = int(matched.group(1))
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    unit: str = str(matched.group(3) or "").strip().lower()
    if unit in _AGE_DAY_UNITS:
        return amount
    if unit in _AGE_HOUR_UNITS:
        if amount % 24 == 0:
            return amount // 24
        return None
    return None


def _age_rule_detail(file_data: Dict[str, Any], index: int) -> Optional[Dict[str, Any]]:
    """判定「成型日期 + 龄期 = 试验日期」；任一字段缺失/无法解析时返回 None（跳过，不判不通过）"""
    form_raw: str = first_str(file_data.get("formDate"))
    test_raw: str = first_str(file_data.get("testDate"))
    age_raw: str = first_str(file_data.get("ageDate"))
    if not form_raw or not test_raw or not age_raw:
        logger.info(
            "跳过日期规则 %s(%s)：成型日期/试验日期/龄期存在缺失（%s / %s / %s）",
            _AGE_RULE_ID,
            _AGE_RULE_NAME,
            form_raw or "缺成型日期",
            test_raw or "缺试验日期",
            age_raw or "缺龄期",
        )
        return None

    form_date: Optional[date] = parse_date(form_raw)
    test_date: Optional[date] = parse_date(test_raw)
    age_days: Optional[int] = _parse_age_days(age_raw)
    if form_date is None or test_date is None or age_days is None:
        logger.info(
            "跳过日期规则 %s(%s)：成型日期/试验日期/龄期无法解析（%s / %s / %s）",
            _AGE_RULE_ID,
            _AGE_RULE_NAME,
            form_raw,
            test_raw,
            age_raw,
        )
        return None

    expected: date = form_date + timedelta(days=age_days)
    diff_days: int = (test_date - expected).days
    passed: bool = abs(diff_days) <= _AGE_TOLERANCE_DAYS
    review_value: str = (
        f"成型日期{form_raw}，龄期{age_raw}，推算试验日期{expected.isoformat()}，试验日期{test_raw}"
    )
    summary: str = _PASS_SUMMARY
    if not passed:
        summary = (
            f"成型日期 {form_raw} 加龄期 {age_raw} 推算为 {expected.isoformat()}，"
            f"与试验日期 {test_raw} 不一致（相差 {abs(diff_days)} 天）"
        )
    return {
        "index": index,
        "reviewContent": _AGE_RULE_NAME,
        "reviewValue": review_value,
        "subStatus": "通过" if passed else "不通过",
        "summary": summary,
    }


def _log_skipped_rules(file_data: Dict[str, Any], file_index: int) -> None:
    """记录因日期缺失/无法解析而被跳过的规则（跳过不判不通过，仅留痕便于排查）"""
    parsed: Dict[str, Optional[date]] = {
        key: parse_date(first_str(file_data.get(key))) for key in _DATE_KEYS
    }
    skipped: List[str] = []
    for rule_id, rule_name, left_key, right_key, _expected in _ORIGIN_RULES:
        missing: List[str] = []
        if parsed.get(left_key) is None:
            missing.append(DATE_LABELS.get(left_key, left_key))
        if parsed.get(right_key) is None:
            missing.append(DATE_LABELS.get(right_key, right_key))
        if missing:
            skipped.append(f"{rule_id}({rule_name}) 缺 {'、'.join(missing)}")
    if skipped:
        logger.info("第 %d 份原始记录跳过日期规则：%s", file_index, "；".join(skipped))


def _origin_details(file_data: Dict[str, Any], file_index: int = 0) -> List[Dict[str, Any]]:
    """审核单份原始记录自身的日期链，返回该份的编号明细（全量，含通过项）"""
    date_value: Dict[str, str] = {
        key: first_str(file_data.get(key)) for key in _DATE_KEYS
    }
    date_source: Dict[str, str] = {
        key: ("原始记录" if value else "") for key, value in date_value.items()
    }
    conclusion: Dict[str, Any] = audit_rules(
        date_value, date_source, _ORIGIN_RULES, "该份原始记录", "该份原始记录", with_source=False
    )

    details: List[Dict[str, Any]] = []
    raw_rules: Any = conclusion.get("rules")
    if isinstance(raw_rules, list):
        for rule in raw_rules:
            if not isinstance(rule, dict):
                continue
            # B4：日期逻辑无法判定（规则因输入缺失未执行）时按通过处理，不产生待确认
            sub_status: str = "不通过" if first_str(rule.get("status")) == "不通过" else "通过"
            summary: str = first_str(rule.get("summary"))
            if not summary:
                summary = _PASS_SUMMARY if sub_status == "通过" else _FAIL_SUMMARY
            details.append(
                {
                    "index": len(details) + 1,
                    "reviewContent": first_str(rule.get("name")),
                    "reviewValue": first_str(rule.get("actual")),
                    "subStatus": sub_status,
                    "summary": summary,
                }
            )

    # 跨字段规则：成型日期 + 龄期 = 试验日期（任一缺失即跳过，不判不通过）
    age_detail: Optional[Dict[str, Any]] = _age_rule_detail(file_data, len(details) + 1)
    if age_detail is not None:
        details.append(age_detail)

    _log_skipped_rules(file_data, file_index)
    return details

def origin_date_logic_audit_node(
    state: OriginDateLogicAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginDateLogicAuditOutput:
    """
    title: 原始记录日期逻辑审核
    desc: 逐份读取 originBaseData 中每份原始记录自身的 testDate（试验日期，单点）/detectionDate（检测日期，单点）/detectionStartDate、detectionEndDate（检测日期为时间段时的开始、结束日期）/formDate（成型日期）/ageDate（龄期）/recordDate（记录日期），只审核该份记录内部的日期逻辑：①试验日期落在检测日期区间内（检测开始日期≤试验日期≤检测结束日期）②试验日期不晚于检测日期（检测日期为单点）③检测开始日期不晚于检测结束日期④检测日期不晚于记录日期⑤检测结束日期不晚于记录日期⑥试验日期不晚于记录日期⑦成型日期加龄期等于试验日期（容差 0 天，龄期只解析“天/日/d”与可整除的“小时”）；不引用报告日期与委托单日期、不跨文件合并；规则所需日期缺失或无法解析时该条规则直接跳过、不判不通过，一份内无可判定规则判「通过」；按文件分组输出 originDateAudit（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,details:[{index,reviewContent,reviewValue,subStatus,summary}]}]，details 只列已判定规则且含通过项，reviewValue/summary 不标注日期来源）；无原始记录时输出空字符串
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        logger.info("原始记录日期逻辑审核：未提供原始记录，不输出审核结果")
        return OriginDateLogicAuditOutput(originDateAudit="")

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        details: List[Dict[str, Any]] = _origin_details(file_data, int(item.fileIndex or 0))
        item_status: str = (
            "不通过"
            if any(detail.get("subStatus") == "不通过" for detail in details)
            else "通过"
        )
        file_items.append(
            {
                "fileIndex": item.fileIndex,
                "fileName": item.fileName,
                "itemStatus": item_status,
                "details": details,
            }
        )

    logger.info(
        "原始记录日期逻辑审核完成：共 %d 份，各份结论 %s",
        len(items),
        [row.get("itemStatus") for row in file_items],
    )
    return OriginDateLogicAuditOutput(
        originDateAudit=build_grouped_result(_OUTPUT_LABEL, file_items)
    )

