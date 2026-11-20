"""日期逻辑审核公共工具：按规则清单比对日期先后，产出统一结论结构

被「报告日期逻辑审核」与「原始记录日期逻辑审核」两个节点共用，保证两侧判定口径、文案结构一致。
"""
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from graphs.nodes._audit_utils import parse_date

# 日期键 → 展示标签
DATE_LABELS: Dict[str, str] = {
    "entrustDate": "委托日期",
    "formDate": "成型日期",
    "receiveDate": "收样日期",
    "testDate": "试验日期",
    "reportDate": "报告日期",
    "detectionDate": "检测日期",
    "detectionStartDate": "检测开始日期",
    "detectionEndDate": "检测结束日期",
    "ageDate": "龄期",
    "recordDate": "记录日期",
}

# 规则：(规则编号, 规则名称, 左侧日期键, 右侧日期键, 期望关系描述)
DateRule = Tuple[str, str, str, str, str]

_STATUS_ORDER: Dict[str, int] = {"通过": 0, "无法判定": 1, "不通过": 2}


def safe_str(v: Any) -> str:
    """安全转字符串并去空白"""
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def pick(entries: Sequence[Tuple[str, str]]) -> Tuple[str, str]:
    """按优先级取第一个非空日期，返回 (日期原文, 来源名)；全空返回 ("", "")"""
    for source, value in entries:
        text = safe_str(value)
        if text:
            return text, source
    return "", ""


def judge(left: date, right: date) -> Tuple[str, Optional[str]]:
    """比较两个已解析的日期，返回 (状态, 说明)。两端必可解析，故不存在「无法判定」分支。"""
    if left > right:
        return "不通过", "日期先后逻辑不成立"
    return "通过", None


def worst_status(statuses: Sequence[str]) -> str:
    """取最差状态：不通过 > 无法判定 > 通过"""
    worst = "通过"
    for status in statuses:
        if _STATUS_ORDER.get(status, 0) > _STATUS_ORDER.get(worst, 0):
            worst = status
    return worst


def build_tsummary(
    rules: List[Dict[str, Any]],
    overall: str,
    present_labels: List[str],
    listed_prefix: str,
    source_desc: str,
) -> str:
    """生成整体结论说明：只陈述已审规则；无可比规则时说明本次不进行审核"""
    if not rules:
        if present_labels:
            return (
                f"{listed_prefix}中仅包含{'、'.join(present_labels)}，不存在可相互比较的日期组合，"
                "本次不进行日期逻辑审核"
            )
        return f"未从{source_desc}中提取到可审核的日期，本次不进行日期逻辑审核"
    audited_ids = "、".join(str(rule.get("id", "")) for rule in rules)
    if overall == "通过":
        return f"实际取到的日期所涉规则（{audited_ids}）先后逻辑均符合要求"
    failed = [str(rule.get("id", "")) for rule in rules if safe_str(rule.get("status")) == "不通过"]
    if failed:
        return f"{'、'.join(failed)} 日期逻辑不成立，需核实相关日期"
    return "日期逻辑审核已完成"


def audit_rules(
    date_value: Dict[str, str],
    date_source: Dict[str, str],
    rules: Sequence[DateRule],
    listed_prefix: str,
    source_desc: str,
    with_source: bool = True,
) -> Dict[str, Any]:
    """按规则清单比对日期，返回该组数据的统一结论（status/audited_dates/date_sources/rules/suggestions/tsummary）

    with_source=False 时，规则 actual/summary 不再标注日期来源（用于只审单一数据源自身的场景）
    """
    parsed: Dict[str, Optional[date]] = {key: parse_date(value) for key, value in date_value.items()}
    present: Dict[str, str] = {
        key: value for key, value in date_value.items() if parsed.get(key) is not None
    }
    audited_dates: Dict[str, str] = {DATE_LABELS.get(key, key): value for key, value in present.items()}
    date_sources: Dict[str, str] = {
        DATE_LABELS.get(key, key): date_source.get(key, "") for key in present
    }

    rule_results: List[Dict[str, Any]] = []
    suggestions: List[str] = []
    statuses: List[str] = []

    for rule_id, rule_name, left_key, right_key, expected in rules:
        left_label = DATE_LABELS.get(left_key, left_key)
        right_label = DATE_LABELS.get(right_key, right_key)
        left_parsed = parsed.get(left_key)
        right_parsed = parsed.get(right_key)

        # 只有规则两端日期都能解析时才纳入审核，缺失的规则直接跳过
        if left_parsed is None or right_parsed is None:
            continue

        left_raw = date_value.get(left_key, "")
        right_raw = date_value.get(right_key, "")
        left_from = date_source.get(left_key, "")
        right_from = date_source.get(right_key, "")
        status, note = judge(left_parsed, right_parsed)
        statuses.append(status)

        if with_source:
            actual = f"{left_label}{left_raw}（{left_from}），{right_label}{right_raw}（{right_from}）"
        else:
            actual = f"{left_label}{left_raw}，{right_label}{right_raw}"
        summary: Optional[str]
        if status == "不通过":
            if with_source:
                summary = (
                    f"{left_label} {left_raw}（{left_from}）晚于 {right_label} {right_raw}（{right_from}），"
                    f"不符合「{expected}」"
                )
            else:
                summary = (
                    f"{left_label} {left_raw} 晚于 {right_label} {right_raw}，"
                    f"不符合「{expected}」"
                )
            suggestions.append(f"核实{rule_name}")
        else:
            summary = note

        rule_results.append(
            {
                "id": rule_id,
                "name": rule_name,
                "expected": expected,
                "actual": actual,
                "status": status,
                "summary": summary,
            }
        )

    overall = worst_status(statuses) if statuses else "通过"
    unique_suggestions: List[str] = []
    for suggestion in suggestions:
        if suggestion not in unique_suggestions:
            unique_suggestions.append(suggestion)

    return {
        "status": overall,
        "audited_dates": audited_dates,
        "date_sources": date_sources,
        "rules": rule_results,
        "suggestions": "无" if not unique_suggestions else "；".join(unique_suggestions),
        "tsummary": build_tsummary(
            rule_results, overall, list(audited_dates.keys()), listed_prefix, source_desc
        ),
    }


# details 形态下「通过项」的固定说明文案
PASS_DETAIL_SUMMARY: str = "日期先后逻辑符合要求"

# details 形态下「不通过项」在 summary 缺失时的兜底说明
FAIL_DETAIL_SUMMARY: str = "日期先后逻辑不成立"


def rules_to_details(
    rules: Any,
    start_index: int = 1,
    pass_summary: str = PASS_DETAIL_SUMMARY,
) -> List[Dict[str, Any]]:
    """把 audit_rules 产出的 rules 明细转为通用 details 形态（页面/契约统一结构）

    字段映射：name→reviewContent、actual→reviewValue、status→subStatus（仅 通过/不通过）、
    summary 保留不通过原因，通过项统一填 pass_summary；index 从 start_index 起连续编号，
    便于把多份原始记录的明细拼成一个扁平列表。
    """
    details: List[Dict[str, Any]] = []
    if not isinstance(rules, list):
        return details
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        # B4：日期逻辑无法判定（规则因输入缺失未执行）时按通过处理，不产生待确认
        sub_status: str = "不通过" if safe_str(rule.get("status")) == "不通过" else "通过"
        summary: str = safe_str(rule.get("summary"))
        if not summary:
            summary = pass_summary if sub_status == "通过" else FAIL_DETAIL_SUMMARY
        details.append(
            {
                "index": start_index + len(details),
                "reviewContent": safe_str(rule.get("name")),
                "reviewValue": safe_str(rule.get("actual")),
                "subStatus": sub_status,
                "summary": summary,
            }
        )
    return details


def worst_detail_status(details: Sequence[Dict[str, Any]]) -> str:
    """按 details 的 subStatus 取最差结论：任一「不通过」→ 不通过，否则通过"""
    for detail in details:
        if safe_str(detail.get("subStatus")) == "不通过":
            return "不通过"
    return "通过"
