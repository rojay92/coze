"""审核节点：编码合规审核（LLM Agent，基于知识库编码规则判断编号合规性）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingAuditInput, CodingAuditOutput, OriginNoDataItem
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.nodes._file_item import build_grouped_result

logger = logging.getLogger(__name__)

# 模型可能输出的编号类型近义词 → 标准类型
CANONICAL_TYPES = ("报告编号", "委托编号", "任务编号", "样品编号", "原始记录编号")

# 输出变量固定标签（输出变量属性）
_LABEL_RPT: str = "报告编号合规性审核"
_LABEL_ORIGIN: str = "原始记录编号合规性审核"
_MATCH_PASS_VALUES = ("通过", "符合", "合格", "一致", "是")
_MATCH_FAIL_KEYWORDS = ("不通过", "不符合", "不合格", "不一致")

_NUMBER_KEY_MAP = (
    ("报告编号", "reportNo"),
    ("委托编号", "entrustNo"),
    ("任务编号", "taskNo"),
    ("样品编号", "sampleNo"),
    ("原始记录编号", "originNo"),
)


def _format_data_numbers(data: Any) -> str:
    """将编号数据对象格式化为待审核文本：类型: 编号值（空值跳过、重复编号去重）"""
    if not isinstance(data, dict):
        return ""
    lines: List[str] = []
    seen: set = set()
    for label, key in _NUMBER_KEY_MAP:
        value = str(data.get(key, "") or "").strip()
        if value and value not in seen:
            seen.add(value)
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def _has_any_number(data: Any) -> bool:
    """判断编号对象中是否至少有一个非空编号"""
    if not isinstance(data, dict):
        return False
    for _, key in _NUMBER_KEY_MAP:
        if str(data.get(key, "") or "").strip():
            return True
    return False


def _normalize_type(raw_type: Any) -> str:
    """编号类型归一：近义词 → 标准类型"""
    text = str(raw_type or "").strip()
    if not text:
        return "未标注类型"
    for name in CANONICAL_TYPES:
        if name in text:
            return name
    if "原始" in text or "记录" in text:
        return "原始记录编号"
    return text


def _normalize_match(value: Any) -> str:
    """match 归一：通过 / 不通过（未知值按不通过处理，避免漏报）"""
    text = str(value or "").strip()
    if text in _MATCH_PASS_VALUES:
        return "通过"
    if any(word in text for word in _MATCH_FAIL_KEYWORDS):
        return "不通过"
    if not text:
        return "不通过"
    return "通过"


def _filter_failures(details: Any) -> List[Dict[str, str]]:
    """仅保留 details 中不通过项"""
    items: List[Dict[str, str]] = []
    if not isinstance(details, list):
        return items
    for item in details:
        if not isinstance(item, dict):
            continue
        code_type = _normalize_type(item.get("type"))
        value = str(item.get("value", "") or "").strip()
        match = _normalize_match(item.get("match"))
        summary = str(item.get("Summary", "") or item.get("summary", "") or "").strip()
        if match == "通过" or not value:
            continue
        items.append({
            "Summary": summary or "不符合编码规则",
            "match": "不通过",
            "type": code_type,
            "value": value,
        })
    return items


def _build_rpt_details(raw_items: Any) -> List[Dict[str, Any]]:
    """把大模型返回的 details 全量映射为报告侧明细（每类编号一条，含通过项）"""
    details: List[Dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return details
    seen: set[tuple[str, str]] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        code_type = _normalize_type(raw.get("type"))
        value = str(raw.get("value", "") or "").strip()
        match = _normalize_match(raw.get("match"))
        summary = str(raw.get("Summary", "") or raw.get("summary", "") or "").strip()
        key = (code_type, value)
        if key in seen:
            continue
        seen.add(key)
        sub_status = "通过" if match == "通过" else "不通过"
        details.append({
            "index": len(details) + 1,
            "reviewContent": code_type,
            "reviewValue": value,
            "subStatus": sub_status,
            "summary": summary or ("符合编码规则" if sub_status == "通过" else "不符合编码规则"),
        })
    return details


def _rpt_payload(
    details: List[Dict[str, Any]], pending: bool = False, reason: str = ""
) -> Dict[str, Any]:
    """报告侧结果：status 二值化（通过/不通过），失败原因只写日志不进产物"""
    if pending:
        if reason:
            logger.warning(f"编码规则审核(报告侧)未能完成审核：{reason}，按通过处理")
        return {"details": [], "status": "通过"}
    invalid = sum(1 for item in details if str(item.get("subStatus", "")).strip() == "不通过")
    return {"details": details, "status": "不通过" if invalid else "通过"}


def _side_payload(items: List[Dict[str, str]], pending: bool = False, reason: str = "") -> Dict[str, Any]:
    """组装单侧结果：{details, status[, reason]}"""
    if pending:
        payload: Dict[str, Any] = {"details": [], "status": "待确认"}
        if reason:
            payload["reason"] = reason
        return payload
    return {"details": items, "status": "不通过" if items else "通过"}


def _to_json(payload: Dict[str, Any], label: str) -> str:
    """序列化为 JSON 字符串（中文不转义），并注入该输出变量的 label 属性"""
    payload.setdefault("label", label)
    return json.dumps(payload, ensure_ascii=False)


def _audit_side(
    ctx: Context,
    config: RunnableConfig,
    rule_text: str,
    number_data: Any,
    side_name: str,
    rpt_style: bool = False,
) -> Dict[str, Any]:
    """审核单侧编号：返回 {details, status} 字典（rpt_style=True 时走报告侧新契约）"""
    text = _format_data_numbers(number_data)
    if not text:
        logger.info(f"编码规则审核({side_name}): 无编号可审，输出通过")
        return _rpt_payload([]) if rpt_style else _side_payload([])

    result, llm_error = safe_call_review_llm(
        ctx, config, {"rule": rule_text, "reportNo": text}
    )

    if llm_error:
        logger.error(f"编码规则审核({side_name})调用大模型失败: {llm_error}")
        fail_reason = f"大模型调用失败：{llm_error}"
        return (
            _rpt_payload([], pending=True, reason=fail_reason)
            if rpt_style
            else _side_payload([], pending=True, reason=fail_reason)
        )
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(
            f"编码规则审核({side_name})未返回有效JSON: {str(result)[:200]}"
        )
        invalid_json_reason = "大模型未返回有效 JSON，无法判定编码合规性"
        return (
            _rpt_payload([], pending=True, reason=invalid_json_reason)
            if rpt_style
            else _side_payload([], pending=True, reason=invalid_json_reason)
        )

    raw_items = result.get("details")
    if rpt_style:
        return _rpt_payload(_build_rpt_details(raw_items))
    return _side_payload(_filter_failures(raw_items))


def coding_audit_node(
    state: CodingAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 将知识库检索到的编码规则与 reportNoData（报告侧编号对象）和 originNoData（原始记录侧编号对象）分别交给大模型审核；reportNoData 审核结果输出到 rptNoAudit（JSON：label=报告编号合规性审核 + status(通过/不通过) + details[{index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary}]，每类编号一条含通过项，无规则/无编号时 status=通过 且 details 为空、失败原因仅写日志）；originNoData 审核结果输出到 originNoAudit（fileItem 分组结构，无规则时待确认，暂未改造细节契约）；每侧独立调用 LLM；没有原始记录或原始记录全部无效时原始记录侧不审核、originNoAudit 输出空
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录：原始记录侧编号审核不执行、不输出结果（报告侧照常）
    origin_items: List[OriginNoDataItem] = list(state.originNoData or [])
    origin_available: bool = len(origin_items) > 0

    rule_text = str(state.codingRulesText or "").strip()

    # 编码规则获取失败 → 有编号的一侧输出待确认
    if not rule_text:
        rule_status: Dict[str, Any] = state.codingRuleStatus if isinstance(state.codingRuleStatus, dict) else {}
        failed_reasons: Any = rule_status.get("failed_reasons")
        if isinstance(failed_reasons, list) and failed_reasons:
            reason: str = "编码规则获取失败: " + "；".join(str(r) for r in failed_reasons)
        else:
            reason = "编码规则获取失败"
        business_type: str = str(rule_status.get("business_type", "") or "").strip()
        if business_type:
            reason += f"（领域名称lyName: {business_type}）"
        logger.warning(f"编码规则审核跳过: {reason}")
        pending: Dict[str, Any] = _rpt_payload([], pending=True, reason=reason)
        return CodingAuditOutput(
            rptNoAudit=_to_json(pending, _LABEL_RPT),
            originNoAudit=(
                build_grouped_result(_LABEL_ORIGIN, [], default_status="待确认", reason=reason)
                if origin_available
                else ""
            ),
        )

    # 分别审核两侧（原始记录侧仅在存在有效原始记录时审核）
    report_payload = _audit_side(
        ctx, config, rule_text, state.reportNoData, "报告侧", rpt_style=True
    )
    report_invalid = sum(
        1
        for item in report_payload["details"]
        if str(item.get("subStatus", "")).strip() == "不通过"
    )
    logger.info(
        f"编码规则审核完成: 报告侧 {len(report_payload['details'])} 类编号（不通过 {report_invalid} 项，结论 {report_payload['status']}）"
    )
    if not origin_available:
        logger.info("未提供有效原始记录，不输出原始记录编号审核结果")
        return CodingAuditOutput(
            rptNoAudit=_to_json(report_payload, _LABEL_RPT),
            originNoAudit="",
        )

    origin_file_items: List[Dict[str, Any]] = []
    for item in origin_items:
        file_payload: Dict[str, Any] = _audit_side(
            ctx, config, rule_text, item.fileDataNo, f"原始记录第{item.fileIndex}份({item.fileName})"
        )
        file_payload["fileIndex"] = item.fileIndex
        file_payload["fileName"] = item.fileName
        file_payload["itemStatus"] = str(file_payload.get("status", ""))
        origin_file_items.append(file_payload)
    logger.info(
        f"编码规则审核完成: 原始记录侧 {len(origin_items)} 份，各份不通过项数 "
        f"{[len(row.get('details') or []) for row in origin_file_items]}"
    )
    return CodingAuditOutput(
        rptNoAudit=_to_json(report_payload, _LABEL_RPT),
        originNoAudit=build_grouped_result(_LABEL_ORIGIN, origin_file_items),
    )
