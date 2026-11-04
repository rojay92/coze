"""审核节点：报告日期逻辑审核（成型日期 / 收样日期 / 试验日期 / 报告日期的先后逻辑关系）

审核规则按报告实际包含的日期动态适配：只有规则两端日期都真实存在的规则才纳入审核，
报告中未出现的日期（如该报告没有成型日期）对应规则自动跳过，不再产生"无法判定"结论。
"""
import json
import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import DateLogicAuditInput, DateLogicAuditOutput
from graphs.nodes._doc_text_cache import read_doc_text, read_doc_texts
from graphs.nodes._audit_utils import first_str, parse_date

logger = logging.getLogger(__name__)

# 日期关键词 → 报告中可能出现的同义写法（按顺序尝试）
_KEYWORD_ALIAS: Dict[str, Tuple[str, ...]] = {
    "formDate": ("成型日期", "成型时间", "制样日期", "制样时间"),
    "receiveDate": ("收样日期", "收样时间", "送样日期", "送样时间"),
    "testDate": ("试验日期", "检测日期", "试验时间", "检测时间"),
    "reportDate": ("报告日期", "签发日期", "出具日期", "批准日期"),
}

_DATE_TEXT_RE = r"(\d{4}\s*[年\-/\.]\s*\d{1,2}\s*[月\-/\.]\s*\d{1,2}\s*日?)"

# (规则编号, 规则名称, 左侧日期键, 右侧日期键, 期望关系描述)
_RULES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("R1", "成型日期不晚于报告日期", "formDate", "reportDate", "成型日期≤报告日期"),
    ("R2", "收样日期不晚于报告日期", "receiveDate", "reportDate", "收样日期≤报告日期"),
    ("R3", "试验日期不晚于报告日期", "testDate", "reportDate", "试验日期≤报告日期"),
    ("R4", "成型日期不晚于收样日期", "formDate", "receiveDate", "成型日期≤收样日期"),
    ("R5", "收样日期不晚于试验日期", "receiveDate", "testDate", "收样日期≤试验日期"),
)

_LABEL: Dict[str, str] = {
    "formDate": "成型日期",
    "receiveDate": "收样日期",
    "testDate": "试验日期",
    "reportDate": "报告日期",
}

_STATUS_ORDER: Dict[str, int] = {"通过": 0, "无法判定": 1, "不通过": 2}


def _safe_str(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def _search_from_text(text: str, date_key: str) -> str:
    """从报告全文中按关键词定位日期原文，未命中返回空串"""
    if not text:
        return ""
    for kw in _KEYWORD_ALIAS.get(date_key, ()):
        pattern = re.escape(kw) + r"[^0-9]{0,12}" + _DATE_TEXT_RE
        m = re.search(pattern, text)
        if m:
            return m.group(1).strip()
    return ""


def _pick_date(raw: str, text: str, date_key: str) -> str:
    """优先使用结构化抽取结果，缺失时从报告全文兜底抽取"""
    value = _safe_str(raw)
    if value:
        return value
    return _search_from_text(text, date_key)


def _judge(left: Optional[date], right: Optional[date]) -> Tuple[str, Optional[str]]:
    """比较两个日期，返回 (状态, 说明)"""
    if left is None or right is None:
        return "无法判定", "日期缺失，无法判定先后逻辑"
    if left > right:
        return "不通过", "日期先后逻辑不成立"
    return "通过", None


def _worst_status(statuses: List[str]) -> str:
    """取最差状态：不通过 > 无法判定 > 通过"""
    worst = "通过"
    for s in statuses:
        if _STATUS_ORDER.get(s, 0) > _STATUS_ORDER.get(worst, 0):
            worst = s
    return worst


def _build_tsummary(
    rules: List[Dict[str, Any]],
    skipped_ids: List[str],
    overall: str,
    present_labels: List[str],
    absent_labels: List[str],
) -> str:
    """生成整体结论说明（跳过的规则只做说明，不作为问题项）"""
    audited_ids = "、".join(str(r.get("id", "")) for r in rules)
    if not rules:
        if present_labels:
            return (
                f"报告中仅包含{'、'.join(present_labels)}，不存在可相互比较的日期组合，"
                "本次不进行日期逻辑审核"
            )
        return "报告中未提取到可审核的日期，本次不进行日期逻辑审核"
    if overall == "通过":
        base = f"报告实际包含的日期所涉规则（{audited_ids}）先后逻辑均符合要求"
    else:
        failed = [str(r.get("id", "")) for r in rules if _safe_str(r.get("status")) == "不通过"]
        unknown = [str(r.get("id", "")) for r in rules if _safe_str(r.get("status")) == "无法判定"]
        parts: List[str] = []
        if failed:
            parts.append(f"{'、'.join(failed)} 日期逻辑不成立，需核实相关日期")
        if unknown:
            parts.append(f"{'、'.join(unknown)} 因日期缺失无法判定")
        base = "；".join(parts) if parts else "日期逻辑审核已完成"
    if skipped_ids:
        note = f"{'、'.join(skipped_ids)} 未纳入审核"
        if absent_labels:
            note = f"{note}（报告未包含{'、'.join(absent_labels)}）"
        base = f"{base}；{note}"
    return base


def date_logic_audit_node(state: DateLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> DateLogicAuditOutput:
    """
    title: 报告日期逻辑审核
    desc: 先提取报告中实际存在的日期（报告/试验/收样/成型），再按存在的日期动态挑选先后逻辑规则进行审核，报告中缺失的日期对应规则自动跳过，不产生问题项
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.reportData if isinstance(state.reportData, dict) else {}
    osd = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    text = _safe_str(read_doc_text(state.reportText))

    # 报告日期：结构化抽取的 reportDate（= 签发日期）
    report_date = _pick_date(first_str(sd.get("reportDate"), sd.get("issueDate")), text, "reportDate")
    # 试验日期：优先报告结构化数据，兜底原始记录
    test_date = _pick_date(first_str(sd.get("testDate")) or first_str(osd.get("testDate")), text, "testDate")
    # 成型日期 / 收样日期：优先结构化抽取（structured_extract 已扩展），兜底报告全文
    form_date = _pick_date(first_str(sd.get("formDate")), text, "formDate")
    receive_date = _pick_date(first_str(sd.get("receiveDate")), text, "receiveDate")

    date_value: Dict[str, str] = {
        "formDate": form_date,
        "receiveDate": receive_date,
        "testDate": test_date,
        "reportDate": report_date,
    }
    parsed: Dict[str, Optional[date]] = {key: parse_date(value) for key, value in date_value.items()}

    # 报告中真实存在的日期（可解析出有效日期才算存在）
    present: Dict[str, str] = {
        key: value for key, value in date_value.items() if parsed.get(key) is not None
    }
    audited_dates: Dict[str, str] = {_LABEL[key]: value for key, value in present.items()}

    rules: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    absent_all: List[str] = []
    suggestions: List[str] = []
    statuses: List[str] = []

    for rule_id, rule_name, left_key, right_key, expected in _RULES:
        left_label = _LABEL.get(left_key, left_key)
        right_label = _LABEL.get(right_key, right_key)
        left_parsed = parsed.get(left_key)
        right_parsed = parsed.get(right_key)

        # 规则两端日期只要有一端在报告中不存在，该规则不适用，直接跳过（不算问题、不影响结论）
        if left_parsed is None or right_parsed is None:
            absent_labels: List[str] = []
            if left_parsed is None:
                absent_labels.append(left_label)
            if right_parsed is None and right_label not in absent_labels:
                absent_labels.append(right_label)
            skipped.append(
                {
                    "id": rule_id,
                    "name": rule_name,
                    "reason": f"报告未包含{'、'.join(absent_labels)}",
                }
            )
            for label in absent_labels:
                if label not in absent_all:
                    absent_all.append(label)
            continue

        left_raw = date_value.get(left_key, "")
        right_raw = date_value.get(right_key, "")
        status, note = _judge(left_parsed, right_parsed)
        statuses.append(status)

        actual = f"{left_label}{left_raw}，{right_label}{right_raw}"
        if status == "不通过":
            summary: Optional[str] = (
                f"{left_label} {left_raw} 晚于 {right_label} {right_raw}，不符合「{expected}」"
            )
            suggestions.append(f"核实{rule_name}")
        else:
            summary = note

        rules.append(
            {
                "id": rule_id,
                "name": rule_name,
                "expected": expected,
                "actual": actual,
                "status": status,
                "summary": summary,
            }
        )

    # 无可审核规则时不产生问题项，但也不能判定为"通过"（应提示待确认，避免"未审核=合规"的误读）
    if statuses:
        overall = _worst_status(statuses)
        if overall == "无法判定":
            overall = "待确认"
    else:
        overall = "待确认"
    unique_suggestions: List[str] = []
    for item in suggestions:
        if item not in unique_suggestions:
            unique_suggestions.append(item)
    payload: Dict[str, Any] = {
        "status": overall,
        "audited_dates": audited_dates,
        "rules": rules,
        "skipped_rules": skipped,
        "suggestions": "无" if not unique_suggestions else "；".join(unique_suggestions),
        "tsummary": _build_tsummary(
            rules,
            [str(item.get("id", "")) for item in skipped],
            overall,
            list(audited_dates.keys()),
            absent_all,
        ),
    }

    logger.info(
        "报告日期逻辑审核完成：status=%s，审核规则=%s，跳过规则=%s",
        overall,
        [r.get("id") for r in rules],
        [s.get("id") for s in skipped],
    )

    return DateLogicAuditOutput(rptDateAudit=json.dumps(payload, ensure_ascii=False))
