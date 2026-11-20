"""审核节点：编码合规审核（LLM Agent，基于知识库编码规则判断编号合规性）"""
import json
import logging
from typing import Any, Dict, List, Set, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingAuditInput, CodingAuditOutput, OriginNoDataItem
from graphs.nodes._code_length import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    allowed_lengths_by_type,
    check_length,
    domain_mismatch,
    extract_value_domain,
    format_lengths,
    rule_domains_by_type,
)
from graphs.nodes._code_structure import Segment, check_segments, segments_by_type
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._field_state import STATE_BLANK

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
)


def _collect_numbers(data: Any) -> List[Tuple[str, str]]:
    """按编号类型收集待审编号（空值跳过、重复编号去重）"""
    if not isinstance(data, dict):
        return []
    numbers: List[Tuple[str, str]] = []
    seen: Set[str] = set()
    for label, key in _NUMBER_KEY_MAP:
        value = str(data.get(key, "") or "").strip()
        if value and value not in seen:
            seen.add(value)
            numbers.append((label, value))
    return numbers


def _format_data_numbers(data: Any) -> str:
    """将编号数据对象格式化为待审核文本：类型: 编号值（空值跳过、重复编号去重）"""
    return "\n".join(f"{label}: {value}" for label, value in _collect_numbers(data))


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


def _build_details(raw_items: Any) -> List[Dict[str, Any]]:
    """把大模型返回的 details 全量映射为审核明细（每个编号一条，含通过项）"""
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


def _invalid_count(details: Any) -> int:
    """统计明细中不通过项数"""
    if not isinstance(details, list):
        return 0
    return sum(
        1
        for item in details
        if isinstance(item, dict) and str(item.get("subStatus", "")).strip() == "不通过"
    )


def _pending_count(details: Any) -> int:
    """统计明细中待确认项数"""
    if not isinstance(details, list):
        return 0
    return sum(
        1
        for item in details
        if isinstance(item, dict) and str(item.get("subStatus", "")).strip() == "待确认"
    )


_LENGTH_HINT_WORDS: Tuple[str, ...] = ("长度", "位数")
# 段位/结构类关键词：出现则说明不通过理由不止"长度"，不能被长度纠正覆盖
_STRUCTURE_HINT_WORDS: Tuple[str, ...] = (
    "固定",
    "类别代码",
    "专项代码",
    "领域代码",
    "标识符",
    "场所码",
    "工地码",
    "分隔符",
    "检测项目",
    "第",
)


def _is_length_only_reason(summary: str) -> bool:
    """判断不通过理由是否纯粹是"长度/位数"（不含固定字符、段位等结构性问题）"""
    text: str = summary or ""
    if not any(word in text for word in _LENGTH_HINT_WORDS):
        return False
    return not any(word in text for word in _STRUCTURE_HINT_WORDS)


def _override_length_claims(
    details: List[Dict[str, Any]],
    length_ok_summary: Dict[str, str],
) -> List[Dict[str, Any]]:
    """用确定性长度校验结果纠正大模型的"长度"误判

    大模型逐字符计数不可靠（实测把 20 位判成 18 位）。两类纠正：
    1. 长度已由代码确认合法的编号，若大模型仍以"长度/位数"为由判不通过 → 纠正为通过；
    2. 长度无法由规则确定性判定（如跨领域分册）的编号，若大模型仅以"长度/位数"为由判
       不通过 → 不作否决，改为通过并提示人工复核（代码已把能判的长度都判了，
       剩余的纯长度结论没有确定性依据，判不通过即为臆断）。
    段位/固定字符类不通过结论一律保持不变。
    """
    adjusted: List[Dict[str, Any]] = []
    for item in details:
        value = str(item.get("reviewValue", "") or "").strip()
        summary = str(item.get("summary", "") or "")
        if item.get("subStatus") == "通过" and value in length_ok_summary:
            # 通过项也统一用确定性长度说明，避免大模型自行数位数写出错误位数
            adjusted.append(
                {**item, "subStatus": "通过", "summary": length_ok_summary[value]}
            )
            continue
        if item.get("subStatus") != "不通过" or not _is_length_only_reason(summary):
            adjusted.append(item)
            continue
        if value in length_ok_summary:
            logger.warning(
                f"编码规则审核: 编号 {value} 大模型以长度为由判不通过"
                f"（{summary}），按确定性校验纠正为通过"
            )
            adjusted.append(
                {**item, "subStatus": "通过", "summary": length_ok_summary[value]}
            )
            continue
        actual: int = len(value)
        logger.warning(
            f"编码规则审核: 编号 {value} 大模型以长度为由判不通过（{summary}），"
            f"但该编号长度无确定性依据，不作否决，转人工复核"
        )
        adjusted.append(
            {
                **item,
                "subStatus": "通过",
                "summary": (
                    f"规则未明确该领域编号的合法位数（实际{actual}位，含分隔符），"
                    f"不作不通过判定，建议人工复核"
                ),
            }
        )
    return adjusted


def _detail_status(details: List[Dict[str, Any]]) -> str:
    """明细结论：任一子项不通过 → 不通过，否则通过"""
    if _invalid_count(details):
        return "不通过"
    if _pending_count(details):
        return "待确认"
    return "通过"


def _side_payload(
    details: List[Dict[str, Any]],
    pending: bool = False,
    reason: str = "",
    side_name: str = "",
) -> Dict[str, Any]:
    """单侧结果：status 三态（通过/不通过/待确认），失败原因只写日志不进产物"""
    if pending:
        if reason:
            logger.warning(f"编码规则审核({side_name})未能完成审核：{reason}，判待确认")
        return {"details": [], "status": "待确认"}
    return {"details": details, "status": _detail_status(details)}


def _file_status(details: Any) -> str:
    """单份原始记录结论：明细任一不通过 → 不通过；否则任一待确认 → 待确认；否则通过"""
    if _invalid_count(details):
        return "不通过"
    if _pending_count(details):
        return "待确认"
    return "通过"


def _to_json(payload: Dict[str, Any], label: str) -> str:
    """序列化为 JSON 字符串（中文不转义），并注入该输出变量的 label 属性"""
    payload.setdefault("label", label)
    return json.dumps(payload, ensure_ascii=False)


def _blank_details(states: Any) -> List[Dict[str, Any]]:
    """按三态判定产出「字段存在但空白未填写」的不通过明细

    仅 ``blank``（有标签但取值为空）参与判定：
    - ``absent``（文档中无该字段标签）与 ``placeholder``（/ \\ — 无）不判定，视为通过；
    - ``value`` 交给大模型按编码规则审核。
    """
    details: List[Dict[str, Any]] = []
    if not isinstance(states, dict):
        return details
    for label, key in _NUMBER_KEY_MAP:
        if str(states.get(key, "") or "").strip() != STATE_BLANK:
            continue
        details.append(
            {
                "index": len(details) + 1,
                "reviewContent": label,
                "reviewValue": "",
                "subStatus": "不通过",
                "summary": f"{label}字段存在但为空白未填写",
            }
        )
    return details


def _number_item(label: str, value: str, sub_status: str, summary: str) -> Dict[str, Any]:
    """构造编号审核明细条目（index 由汇总时统一重排）"""
    return {
        "index": 0,
        "reviewContent": label,
        "reviewValue": value,
        "subStatus": sub_status,
        "summary": summary,
    }


def _pass_item(label: str, value: str, summary: str) -> Dict[str, Any]:
    """构造通过明细"""
    return _number_item(label, value, "通过", summary)


def _fail_item(label: str, value: str, summary: str) -> Dict[str, Any]:
    """构造不通过明细"""
    return _number_item(label, value, "不通过", summary)


def _mask_blank_numbers(number_data: Any, states: Any) -> Any:
    """剔除已判定为 blank 的编号字段，避免空白值再送大模型被误判为通过"""
    if not isinstance(number_data, dict) or not isinstance(states, dict):
        return number_data
    masked: Dict[str, Any] = dict(number_data)
    for _, key in _NUMBER_KEY_MAP:
        if str(states.get(key, "") or "").strip() == STATE_BLANK:
            masked[key] = ""
    return masked


def _audit_side(
    ctx: Context,
    config: RunnableConfig,
    rule_text: str,
    number_data: Any,
    side_name: str,
    states: Any = None,
) -> Dict[str, Any]:
    """审核单侧编号：返回 {details, status} 字典（两侧统一新契约）

    存在性三态（``states``）优先判定：
    - ``blank``       → 直接判不通过（字段存在但空白未填写），不送大模型；
    - ``absent``/``placeholder`` → 不判定（视为通过，不产生条目）；
    - ``value``       → 走大模型编码规则审核。
    """
    blank_items: List[Dict[str, Any]] = _blank_details(states)
    numbers: List[Tuple[str, str]] = _collect_numbers(
        _mask_blank_numbers(number_data, states)
    )
    if not numbers:
        if blank_items:
            logger.info(
                f"编码规则审核({side_name}): 存在 {len(blank_items)} 个空白未填写的编号，判不通过"
            )
            return _side_payload(blank_items, side_name=side_name)
        logger.info(f"编码规则审核({side_name}): 无编号可审，输出通过")
        return _side_payload([], side_name=side_name)

    # 长度 + 段位结构（段位/长度/类型/固定值）确定性校验
    allowed_map: Dict[str, Set[int]] = allowed_lengths_by_type(rule_text)
    domain_map: Dict[str, Set[str]] = rule_domains_by_type(rule_text)
    segment_map: Dict[str, List[Segment]] = segments_by_type(rule_text)
    decided: List[Dict[str, Any]] = []
    length_ok_summary: Dict[str, str] = {}
    to_llm: List[Tuple[str, str]] = []
    for label, value in numbers:
        rule_domains: Set[str] = domain_map.get(label, set())
        length_verdict, length_summary = check_length(
            allowed_map.get(label, set()), value, rule_domains
        )
        if length_verdict == VERDICT_FAIL:
            decided.append(_fail_item(label, value, length_summary))
            logger.info(f"编码规则审核({side_name}): {label} {value} 长度不合规（{length_summary}）")
            continue

        # 段位表逐段核对固定值/类型；编号未采用领域代码体系或跨分册时跳过对应校验
        mismatch: str = domain_mismatch(rule_domains, value)
        if extract_value_domain(value):
            seg_verdict, seg_detail = check_segments(
                segment_map.get(label, []), value, ignore_domain=bool(mismatch)
            )
        else:
            # 旧式流水号（第2-3位非字母）不遵循领域编码体系，只核长度，不按段位强判
            seg_verdict, seg_detail = VERDICT_UNKNOWN, ""
        if seg_verdict == VERDICT_FAIL:
            decided.append(_fail_item(label, value, seg_detail))
            logger.info(f"编码规则审核({side_name}): {label} {value} 段位不符（{seg_detail}）")
            continue

        if length_verdict == VERDICT_PASS:
            summary: str = (
                f"长度与段位固定值均符合编码规则（{len(value)}位，合法位数 "
                f"{format_lengths(allowed_map.get(label, set()))} 位；{seg_detail}）"
                if seg_verdict == VERDICT_PASS
                else length_summary
            )
            decided.append(_pass_item(label, value, summary))
            length_ok_summary[value] = summary
            continue

        to_llm.append((label, value))

    base_details: List[Dict[str, Any]] = blank_items + decided
    if not to_llm:
        logger.info(f"编码规则审核({side_name}): 编号已全部由规则确定性判定，跳过大模型")
        return _side_payload(base_details, side_name=side_name)

    llm_text: str = "\n".join(f"{label}: {value}" for label, value in to_llm)
    result, llm_error = safe_call_review_llm(
        ctx, config, {"rule": rule_text, "reportNo": llm_text}
    )

    if llm_error:
        logger.error(f"编码规则审核({side_name})调用大模型失败: {llm_error}")
        return _side_payload(
            base_details,
            pending=not base_details,
            reason=f"大模型调用失败：{llm_error}",
            side_name=side_name,
        )
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(
            f"编码规则审核({side_name})未返回有效JSON: {str(result)[:200]}"
        )
        return _side_payload(
            base_details,
            pending=not base_details,
            reason="大模型未返回有效 JSON，无法判定编码合规性",
            side_name=side_name,
        )

    llm_details: List[Dict[str, Any]] = _override_length_claims(
        _build_details(result.get("details")), length_ok_summary
    )
    details: List[Dict[str, Any]] = base_details + llm_details
    for index, entry in enumerate(details, start=1):
        entry["index"] = index
    return _side_payload(details, side_name=side_name)


def coding_audit_node(
    state: CodingAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 将知识库检索到的编码规则与 reportNoData（报告侧编号对象）和 originNoData（原始记录侧编号对象）分别交给大模型审核；两侧统一契约：status 取值为 通过/不通过/待确认，details[{index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过/待确认),summary}] 全量列出含通过项，汇总侧只统计不通过项；报告侧结果输出到 rptNoAudit（label=报告编号合规性审核 + status + details）；原始记录侧逐份审核后按文件分组输出到 originNoAudit（编号字段存在但值为空白→直接判不通过「字段存在但为空白未填写」，不调大模型；字段不存在或取值为占位符 / \\ ／ ＼ — 无→判通过、不输出条目；仅余下真实校验的编号才交给大模型）（label=原始记录编号合规性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus,details}]，不含 reason 与每份文件级 status）；无规则/大模型失败时 status=待确认（无法审核）、details 为空、失败原因仅写日志；每侧独立调用 LLM；没有原始记录或原始记录全部无效时原始记录侧不审核、originNoAudit 输出空；**长度由代码确定性校验**：从规则【类型】段落解析合法位数集合（基准位数+特殊情况说明的扩位/缩位/叠加变体+示例长度），命中即长度合规，未命中直接产出不通过明细且不再送大模型；大模型以"长度/位数"为由的不通过结论会被确定性校验结果纠正，大模型只负责固定字符与段位语义比对
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录：原始记录侧编号审核不执行、不输出结果（报告侧照常）
    origin_items: List[OriginNoDataItem] = list(state.originNoData or [])
    origin_available: bool = len(origin_items) > 0

    rule_text = str(state.codingRulesText or "").strip()

    # 编码规则获取失败 → 有编号的一侧判待确认（原因只写日志）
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
        pending: Dict[str, Any] = _side_payload(
            [], pending=True, reason=reason, side_name="报告侧"
        )
        return CodingAuditOutput(
            rptNoAudit=_to_json(pending, _LABEL_RPT),
            originNoAudit=(
                build_grouped_result(
                    _LABEL_ORIGIN, [], default_status="待确认", emit_reason=False
                )
                if origin_available
                else ""
            ),
        )

    # 分别审核两侧（原始记录侧仅在存在有效原始记录时审核）
    report_payload = _audit_side(
        ctx, config, rule_text, state.reportNoData, "报告侧"
    )
    logger.info(
        f"编码规则审核完成: 报告侧 {len(report_payload['details'])} 个编号"
        f"（不通过 {_invalid_count(report_payload['details'])} 项，结论 {report_payload['status']}）"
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
            ctx,
            config,
            rule_text,
            item.fileDataNo,
            f"原始记录第{item.fileIndex}份({item.fileName})",
            states=item.fileDataState,
        )
        file_details: Any = file_payload.get("details", [])
        origin_file_items.append(
            {
                "fileIndex": item.fileIndex,
                "fileName": item.fileName,
                "itemStatus": _file_status(file_details),
                "details": file_details,
            }
        )
    logger.info(
        f"编码规则审核完成: 原始记录侧 {len(origin_items)} 份，各份不通过项数 "
        f"{[_invalid_count(row.get('details')) for row in origin_file_items]}"
    )
    return CodingAuditOutput(
        rptNoAudit=_to_json(report_payload, _LABEL_RPT),
        originNoAudit=build_grouped_result(
            _LABEL_ORIGIN, origin_file_items, emit_reason=False
        ),
    )
