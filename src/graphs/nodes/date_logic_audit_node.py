"""审核节点：报告日期逻辑审核（成型日期 / 收样日期 / 试验日期 / 报告日期的先后逻辑关系）"""
import json
import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import DateLogicAuditInput, DateLogicAuditOutput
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


def _build_tsummary(rules: List[Dict[str, Any]], overall: str) -> str:
    """生成整体结论说明"""
    if overall == "通过":
        return "所有日期逻辑关系均符合要求"
    failed = [str(r.get("id", "")) for r in rules if _safe_str(r.get("status")) == "不通过"]
    unknown = [str(r.get("id", "")) for r in rules if _safe_str(r.get("status")) == "无法判定"]
    parts: List[str] = []
    if failed:
        parts.append(f"{'、'.join(failed)} 日期逻辑不成立，需核实相关日期")
    if unknown:
        parts.append(f"{'、'.join(unknown)} 因日期缺失无法判定，需补充日期信息")
    return "；".join(parts) if parts else "日期逻辑审核已完成"


def date_logic_audit_node(state: DateLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> DateLogicAuditOutput:
    """
    title: 报告日期逻辑审核
    desc: 用代码校验报告中成型日期、收样日期、试验日期、报告日期之间的先后逻辑关系（R1-R5 五条规则），结果按固定 JSON 结构输出
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd = state.reportData if isinstance(state.reportData, dict) else {}
    osd = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    text = _safe_str(state.reportText)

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

    rules: List[Dict[str, Any]] = []
    suggestions: List[str] = []
    missing_labels: List[str] = []
    statuses: List[str] = []

    for rule_id, rule_name, left_key, right_key, expected in _RULES:
        left_raw = date_value.get(left_key, "")
        right_raw = date_value.get(right_key, "")
        left_label = _LABEL.get(left_key, left_key)
        right_label = _LABEL.get(right_key, right_key)

        status, note = _judge(parse_date(left_raw), parse_date(right_raw))
        statuses.append(status)

        actual = (
            f"{left_label}{left_raw if left_raw else '未找到'}，"
            f"{right_label}{right_raw if right_raw else '未找到'}"
        )
        if status == "不通过":
            summary: Optional[str] = (
                f"{left_label} {left_raw} 晚于 {right_label} {right_raw}，不符合「{expected}」"
            )
            suggestions.append(f"核实{rule_name}")
        elif status == "无法判定":
            missing: List[str] = []
            if not left_raw:
                missing.append(left_label)
            if not right_raw:
                missing.append(right_label)
            summary = f"报告中未找到{'、'.join(missing)}，无法判定「{expected}」"
            for label in missing:
                if label not in missing_labels:
                    missing_labels.append(label)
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

    overall = _worst_status(statuses)
    if missing_labels:
        suggestions.append(f"补充报告中缺失的日期信息（{'、'.join(missing_labels)}）")
    unique_suggestions: List[str] = []
    for item in suggestions:
        if item not in unique_suggestions:
            unique_suggestions.append(item)
    payload: Dict[str, Any] = {
        "rules": rules,
        "status": overall,
        "suggestions": "无" if not unique_suggestions else "；".join(unique_suggestions),
        "tsummary": _build_tsummary(rules, overall),
    }

    logger.info("报告日期逻辑审核完成：status=%s", overall)

    return DateLogicAuditOutput(rptDateAudit=json.dumps(payload, ensure_ascii=False))
