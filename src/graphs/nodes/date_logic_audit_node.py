"""审核节点：日期逻辑审核（委托日期 / 成型日期 / 收样日期 / 试验日期 / 报告日期的先后逻辑关系）

取值口径：**只用三份结构化数据取数**（报告 `reportData`、原始记录 `originRecordData`、委托单 `entrustData`），
按「报告 > 原始记录 > 委托单」的优先级补全各日期键，不再读取报告正文（`reportText` 已从入参移除）。
审核规则按实际能取到的日期动态适配：只有规则两端日期都能解析成功的规则才纳入审核，
缺失/无法解析的规则直接跳过（不输出 skipped_rules）；一条可比规则都没有时判「通过」并说明原因。
"""
import json
import logging
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import DateLogicAuditInput, DateLogicAuditOutput, OriginBaseDataItem
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._audit_utils import first_str, parse_date

logger = logging.getLogger(__name__)

# (规则编号, 规则名称, 左侧日期键, 右侧日期键, 期望关系描述)
_RULES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("R1", "成型日期不晚于报告日期", "formDate", "reportDate", "成型日期≤报告日期"),
    ("R2", "收样日期不晚于报告日期", "receiveDate", "reportDate", "收样日期≤报告日期"),
    ("R3", "试验日期不晚于报告日期", "testDate", "reportDate", "试验日期≤报告日期"),
    ("R4", "成型日期不晚于收样日期", "formDate", "receiveDate", "成型日期≤收样日期"),
    ("R5", "收样日期不晚于试验日期", "receiveDate", "testDate", "收样日期≤试验日期"),
    ("R6", "委托日期不晚于收样日期", "entrustDate", "receiveDate", "委托日期≤收样日期"),
    ("R7", "委托日期不晚于试验日期", "entrustDate", "testDate", "委托日期≤试验日期"),
    ("R8", "委托日期不晚于报告日期", "entrustDate", "reportDate", "委托日期≤报告日期"),
)

_LABEL: Dict[str, str] = {
    "entrustDate": "委托日期",
    "formDate": "成型日期",
    "receiveDate": "收样日期",
    "testDate": "试验日期",
    "reportDate": "报告日期",
}

# 输出变量 rptDateAudit 的固定标签（输出变量属性）
_OUTPUT_LABEL: str = "日期逻辑性审核"

_STATUS_ORDER: Dict[str, int] = {"通过": 0, "无法判定": 1, "不通过": 2}


def _safe_str(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def _pick(entries: Sequence[Tuple[str, str]]) -> Tuple[str, str]:
    """按优先级取第一个非空日期，返回 (日期原文, 来源名)；全空返回 ("", "")"""
    for source, value in entries:
        text = _safe_str(value)
        if text:
            return text, source
    return "", ""


def _judge(left: date, right: date) -> Tuple[str, Optional[str]]:
    """比较两个已解析的日期，返回 (状态, 说明)。两端必可解析，故不再有「无法判定」分支。"""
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


def _build_tsummary(rules: List[Dict[str, Any]], overall: str, present_labels: List[str]) -> str:
    """生成整体结论说明：只陈述已审规则；无可比规则时说明「本次不进行审核」"""
    audited_ids = "、".join(str(r.get("id", "")) for r in rules)
    if not rules:
        if present_labels:
            return (
                f"三份数据中仅包含{'、'.join(present_labels)}，不存在可相互比较的日期组合，"
                "本次不进行日期逻辑审核"
            )
        return "未从报告、原始记录、委托单中提取到可审核的日期，本次不进行日期逻辑审核"
    if overall == "通过":
        return f"实际取到的日期所涉规则（{audited_ids}）先后逻辑均符合要求"
    failed = [str(r.get("id", "")) for r in rules if _safe_str(r.get("status")) == "不通过"]
    if failed:
        return f"{'、'.join(failed)} 日期逻辑不成立，需核实相关日期"
    return "日期逻辑审核已完成"


def _audit_dates(
    sd: Dict[str, Any],
    ed: Dict[str, Any],
    od: Dict[str, Any],
) -> Dict[str, Any]:
    """对一组（报告/委托单 + 单份原始记录）数据执行日期逻辑审核，返回该份结论"""
    # 委托日期：委托单 entrustDate
    entrust_date, entrust_src = _pick((("委托单", first_str(ed.get("entrustDate"), ed.get("委托日期"))),))
    # 成型日期：报告 formDate > 委托单 moldingDate
    form_date, form_src = _pick(
        (("报告", first_str(sd.get("formDate"))), ("委托单", first_str(ed.get("moldingDate"))))
    )
    # 收样日期：报告 receiveDate > 委托单 sampleReceiveTime
    receive_date, receive_src = _pick(
        (("报告", first_str(sd.get("receiveDate"))), ("委托单", first_str(ed.get("sampleReceiveTime"))))
    )
    # 试验/检测日期：报告 testDate > 该份原始记录 testDate > 该份原始记录 testStartDate
    test_date, test_src = _pick(
        (
            ("报告", first_str(sd.get("testDate"))),
            ("原始记录", first_str(od.get("testDate"), od.get("testStartDate"))),
        )
    )
    # 报告日期只可能来自报告
    report_date, report_src = _pick((("报告", first_str(sd.get("reportDate"), sd.get("issueDate"))),))

    date_value: Dict[str, str] = {
        "entrustDate": entrust_date,
        "formDate": form_date,
        "receiveDate": receive_date,
        "testDate": test_date,
        "reportDate": report_date,
    }
    date_source: Dict[str, str] = {
        "entrustDate": entrust_src,
        "formDate": form_src,
        "receiveDate": receive_src,
        "testDate": test_src,
        "reportDate": report_src,
    }
    parsed: Dict[str, Optional[date]] = {key: parse_date(value) for key, value in date_value.items()}

    present: Dict[str, str] = {
        key: value for key, value in date_value.items() if parsed.get(key) is not None
    }
    audited_dates: Dict[str, str] = {_LABEL[key]: value for key, value in present.items()}
    date_sources: Dict[str, str] = {_LABEL[key]: date_source.get(key, "") for key in present}

    rules: List[Dict[str, Any]] = []
    suggestions: List[str] = []
    statuses: List[str] = []

    for rule_id, rule_name, left_key, right_key, expected in _RULES:
        left_label = _LABEL.get(left_key, left_key)
        right_label = _LABEL.get(right_key, right_key)
        left_parsed = parsed.get(left_key)
        right_parsed = parsed.get(right_key)

        if left_parsed is None or right_parsed is None:
            continue

        left_raw = date_value.get(left_key, "")
        right_raw = date_value.get(right_key, "")
        left_from = date_source.get(left_key, "")
        right_from = date_source.get(right_key, "")
        status, note = _judge(left_parsed, right_parsed)
        statuses.append(status)

        actual = f"{left_label}{left_raw}（{left_from}），{right_label}{right_raw}（{right_from}）"
        if status == "不通过":
            summary: Optional[str] = (
                f"{left_label} {left_raw}（{left_from}）晚于 {right_label} {right_raw}（{right_from}），"
                f"不符合「{expected}」"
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

    overall = _worst_status(statuses) if statuses else "通过"
    unique_suggestions: List[str] = []
    for item in suggestions:
        if item not in unique_suggestions:
            unique_suggestions.append(item)
    return {
        "status": overall,
        "audited_dates": audited_dates,
        "date_sources": date_sources,
        "rules": rules,
        "suggestions": "无" if not unique_suggestions else "；".join(unique_suggestions),
        "tsummary": _build_tsummary(rules, overall, list(audited_dates.keys())),
    }


def date_logic_audit_node(state: DateLogicAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> DateLogicAuditOutput:
    """
    title: 日期逻辑审核
    desc: 只用 reportData、entrustData 与 originBaseData 中各份原始记录的结构化数据取委托日期/成型日期/收样日期/试验日期/报告日期（报告优先、其次该份原始记录、再次委托单，不读报告正文）；对每一份原始记录单独审核日期逻辑，结果不跨文件合并，按文件分组输出 rptDateAudit（JSON 字符串：label + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,audited_dates,date_sources,rules,suggestions,tsummary}]）；只有规则两端日期都可解析时才审核，缺失的规则直接跳过，一份内无可比规则时该份判「通过」；无原始记录时按报告+委托单审核一次且 fileItem 为空
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    ed: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        single: Dict[str, Any] = _audit_dates(sd, ed, {})
        payload_absent: Dict[str, Any] = {
            "label": _OUTPUT_LABEL,
            "status": single.get("status", ""),
            "audited_dates": single.get("audited_dates", {}),
            "date_sources": single.get("date_sources", {}),
            "rules": single.get("rules", []),
            "suggestions": single.get("suggestions", "无"),
            "tsummary": single.get("tsummary", ""),
            "fileItem": [],
        }
        logger.info("日期逻辑审核完成（无原始记录）：status=%s", payload_absent.get("status"))
        return DateLogicAuditOutput(rptDateAudit=json.dumps(payload_absent, ensure_ascii=False))

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        conclusion: Dict[str, Any] = _audit_dates(sd, ed, file_data)
        conclusion["fileIndex"] = item.fileIndex
        conclusion["fileName"] = item.fileName
        conclusion["itemStatus"] = str(conclusion.get("status", "") or "")
        file_items.append(conclusion)

    logger.info(
        "日期逻辑审核完成：共 %d 份，各份结论 %s",
        len(items),
        [row.get("itemStatus") for row in file_items],
    )
    return DateLogicAuditOutput(rptDateAudit=build_grouped_result(_OUTPUT_LABEL, file_items))
