"""汇总节点：聚合四类审核分组的子维度结果生成最终审核报告，
并按结束节点变量结构输出各审核结果变量（报告格式审核 + 上下文一致性审核合并为单一 rptContextAudit 变量）"""
import json
import logging
import re
from typing import Dict, Any, List, Tuple
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._audit_item_schema import (
    item_is_diff,
    item_is_fail,
    item_is_pending,
    keep_fail_only,
    read_items,
    to_payload,
)
from graphs.nodes._audit_kind_group import CONTENT_KIND_ORDER, KIND_ORDER, _resolve_kind
from graphs.nodes._file_item import (
    build_grouped_result,
    collapse_grouped_payload,
    flatten_grouped_items,
)
from graphs.state import SummaryAuditInput, SummaryAuditOutput
from graphs.nodes._env_audit import env_audit_parts
from graphs.nodes._validity_flag import is_rpt_broken
from tools.std_basis import judg_branch

logger = logging.getLogger(__name__)

# 各审核子维度在分组 sub_details 中的键名
DIM_COVER = "封面内容审核"
DIM_FORMAT = "文档内容格式审核"
DIM_CONTEXT = "上下文一致性审核"
DIM_ENTRUST = "委托单基础信息一致性审核"
DIM_ENTRUST_PARAM = "委托单检测项目参数一致性审核"
DIM_ENTRUST_SAMPLE = "委托单样品信息一致性审核"
DIM_RECORD = "原始记录一致性审核"
DIM_DATE = "报告日期逻辑审核"
DIM_ORIGIN_DATE = "原始记录日期逻辑审核"
DIM_RESULT = "报告结果一致性审核"
DIM_INSTRUMENT = "仪器适配与超期审核"
DIM_ORIGIN_INSTRUMENT = "原始记录仪器一致性审核"
DIM_STANDARD = "标准适配及废止审核"
DIM_ORIGIN_STANDARD = "原始记录标准一致性审核"
DIM_CODING = "编码合规审核"
DIM_QUALIFICATION = "检测项目与参数资质范围审核"

# 输出变量固定标签（输出变量属性，汇总出口统一补齐，避免上游缺省导致契约不一致）
_OUTPUT_LABELS: Dict[str, str] = {
    "rptCoverAudit": "报告封面审核",
    "rptNoAudit": "报告编号合规性审核",
    "originNoAudit": "原始记录编号合规性审核",
    "originStdAudit": "原始记录检测标准一致性审核",
    "rptDateAudit": "报告日期逻辑性审核",
    "originContextAudit": "原始记录内容审核",
    "originJudgAudit": "原始记录判定标准一致性审核",
    "rptDataAudit": "报告结果一致性审核",
    "entrustContextAudit": "委托单基础信息一致性审核",
    "entrustParamAudit": "委托单检测项目参数一致性审核",
    "entrustSampleAudit": "委托单样品信息一致性审核",
}
_TEP_OUTPUT_LABEL: str = "温湿度逻辑性审核"
# 合并后的 rptContextAudit 展示名（格式审核 + 上下文一致性审核 → 报告基础信息审核）
CONTENT_MERGE_LABEL: str = "报告基础信息审核"


def _ensure_label(raw: Any, label: str) -> str:
    """确保 JSON 对象形式的审核结果带 label 属性（空值返回空串，非 JSON 原样返回）"""
    text: str = str(raw or "").strip()
    if not text:
        return ""
    try:
        payload: Any = json.loads(text)
    except (ValueError, TypeError):
        return text
    if not isinstance(payload, dict):
        return text
    payload["label"] = label
    try:
        return json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        return text


def _qualification_dim(raw: Any) -> Dict[str, Any]:
    """资质范围审核结果（{label, status, details}）→ 汇总维度结构（三态：通过 / 不通过 / 待确认）"""
    payload: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    if not payload:
        return {}
    details_raw: Any = payload.get("details")
    details: list = [item for item in details_raw if isinstance(item, dict)] if isinstance(details_raw, list) else []
    issues: list = []
    pending: list = []
    status: str = str(payload.get("status") or "").strip()
    for item in details:
        sub_status: str = str(item.get("subStatus") or "").strip()
        if sub_status == "通过":
            continue
        content: str = str(item.get("reviewContent") or "").strip()
        summary: str = str(item.get("summary") or "").strip()
        body: str = f"{content}：{summary}" if content and summary else (content or summary)
        if sub_status in ("不通过", "不符合", "不满足"):
            issues.append(body)
        elif _is_pending_status(sub_status) or not sub_status:
            pending.append(body)
    if status == "不合规":
        status = "不通过"
    if not status:
        if issues:
            status = "不通过"
        elif pending or "status" in payload:
            # 无问题但存在待确认项，或上游为空串（未执行）→ 待确认
            status = "待确认"
            if not pending:
                pending.append(
                    str(payload.get("reason", "") or "").strip()
                    or "资质范围审核未执行（前置有效性校验未通过或数据缺失），请人工确认"
                )
        else:
            status = "通过"
    if issues:
        status = "不通过"
    elif _is_pending_status(status):
        status = "待确认"
        if not pending:
            reason_text: str = str(payload.get("reason", "") or "").strip()
            pending.append(reason_text or "资质范围无法核验（LIMS 未提供资质数据），待确认")
    passed: bool = status == "通过" and not issues
    if status == "待确认":
        overall = "；".join(pending)
    elif issues:
        overall = f"{status}（共审核 {len(details)} 项，不通过 {len(issues)} 项）"
    else:
        overall = f"{status}（共审核 {len(details)} 项）"
    return {
        "label": payload.get("label") or DIM_QUALIFICATION,
        "status": status,
        "passed": passed,
        "issues": issues,
        "pending": pending,
        "reason": overall if status == "待确认" else "",
        "details": details,
        "overall_summary": overall,
    }


def _extract_issues(result: Dict[str, Any]) -> list:
    """从审核结果中提取 issues 列表"""
    if not isinstance(result, dict):
        return []
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return []
    return [str(i) for i in issues if str(i)]


def _normalize_group(group: Dict[str, Any], default_name: str) -> Dict[str, Any]:
    """归一化单类分组的汇总结果（未执行时给出占位结构）"""
    if not isinstance(group, dict):
        return {"passed": False, "issues": [], "sub_dimensions": {}, "sub_details": {}, "category": default_name}
    return group


def _dim_result(sub_details: Dict[str, Any], name: str) -> Dict[str, Any]:
    """从分组 sub_details 中取某子维度的审核结果"""
    result = sub_details.get(name)
    return result if isinstance(result, dict) else {}


def _parse_coding_audit(raw: Any) -> Dict[str, Any]:
    """解析编码审核结果（JSON 字符串：details + status），解析失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        logger.warning("编码审核结果解析失败，按空结果处理: %s", text[:200])
        return {}
    return data if isinstance(data, dict) else {}


def _coding_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取编码审核 details"""
    items = payload.get("details", [])
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _file_prefix(item: Dict[str, Any]) -> str:
    """明细带 fileIndex/fileName 时，为问题文案加定位前缀"""
    file_name = str(item.get("fileName", "") or "").strip()
    try:
        file_index = int(item.get("fileIndex", 0) or 0)
    except (TypeError, ValueError):
        file_index = 0
    if file_index and file_name:
        return f"第{file_index}份《{file_name}》"
    if file_index:
        return f"第{file_index}份"
    if file_name:
        return f"《{file_name}》"
    return ""


def _coding_issues(payloads: List[Dict[str, Any]]) -> List[str]:
    """编码审核问题清单（两侧统一新契约，兼容旧结构 type/value/match）"""
    issues: List[str] = []
    for payload in payloads:
        for item in _coding_items(payload):
            sub_status = str(item.get("subStatus", "") or "").strip()
            legacy_match = str(item.get("match", "") or "").strip()
            if sub_status:
                if sub_status != "不通过":
                    continue
            elif legacy_match and legacy_match != "不通过":
                continue
            code_type = (
                str(item.get("reviewContent", "") or item.get("type", "") or "").strip()
                or "编号"
            )
            value = str(item.get("reviewValue", "") or item.get("value", "") or "").strip()
            summary = str(item.get("summary", "") or item.get("Summary", "") or "").strip()
            file_prefix = _file_prefix(item)
            if value:
                issues.append(f"{file_prefix}{code_type} {value} 不符合编码规则：{summary or '未知原因'}")
            else:
                issues.append(f"{file_prefix}{code_type} 不符合编码规则：{summary or '未知原因'}")
    return issues


def _coding_status(payloads: List[Dict[str, Any]]) -> str:
    """编码审核状态：任一侧不通过即不通过；空结论的一侧（如无原始记录）不参与判定"""
    statuses = [str(payload.get("status", "") or "").strip() for payload in payloads]
    valid_statuses = [status for status in statuses if status]
    if not valid_statuses:
        return ""
    if "不通过" in valid_statuses:
        return "不通过"
    if all(status == "通过" for status in valid_statuses):
        return "通过"
    return "待确认"


_COVER_OK_MATCHED = {"一致", "匹配", "通过", "相同", "符合"}
# 非终态结论：既不算通过，也不计入问题数，需人工复核
PENDING_STATUSES = {"待确认", "需确认", "无法判定", "跳过", "未执行"}


def _parse_cover_audit(raw: Any) -> Dict[str, Any]:
    """解析 rptCoverAudit（JSON 字符串），解析失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        logger.warning("rptCoverAudit 解析失败，按空结果处理: %s", text[:200])
        return {}
    return data if isinstance(data, dict) else {}


def _cover_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取 rptCoverAudit 中的审核明细（新结构 details，兼容历史 comparisons）"""
    return read_items(payload)


def _cover_issues(payload: Dict[str, Any]) -> List[str]:
    """封面内容审核问题清单：只统计 subStatus=不一致 的条目（一致/空结论均不计入问题）"""
    issues: List[str] = []
    for item in _cover_items(payload):
        if not item_is_diff(item):
            continue
        text = _item_text(item)
        if text:
            issues.append(text)
    return issues


def _cover_status(payload: Dict[str, Any], issues: List[str]) -> str:
    """封面内容审核状态：不通过 / 待确认 / 通过

    无法完成比对（LIMS 未取到封面数据或报告未抽到封面字段）统一判「待确认」，
    不再返回空字符串，也不按通过处理。
    """
    if issues:
        return "不通过"
    status = str(payload.get("status", "") or "").strip()
    if status in ("不通过", "不合规", "不合格", "不符合", "失败", "不一致"):
        return "不通过"
    if _is_pending_status(status):
        return "待确认"
    if not status:
        return "待确认"
    return "通过"


def _parse_content_audit(raw: Any) -> Dict[str, Any]:
    """解析 rptContentAudit（JSON 字符串），解析失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        logger.warning("rptContentAudit 解析失败，按空结果处理: %s", text[:200])
        return {}
    return data if isinstance(data, dict) else {}


def _content_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取审核明细列表（兼容新结构 details 与历史 non_compliant_items，条目统一为内部键）"""
    return read_items(payload)


def _item_text(item: Dict[str, Any]) -> str:
    """非合规项转文本：field：summary"""
    field = str(item.get("field", "") or "").strip()
    summary = str(item.get("summary", "") or "").strip()
    if field and summary:
        return f"{field}：{summary}"
    return field or summary


def _content_issues(payload: Dict[str, Any]) -> List[str]:
    """基础信息类审核问题清单（仅统计 subStatus=不通过 的条目，其余不计入问题数）"""
    issues: List[str] = []
    for item in _content_items(payload):
        if not item_is_fail(item):
            continue
        text = _item_text(item)
        if text:
            issues.append(text)
    return issues


def _content_pending(payload: Dict[str, Any]) -> List[str]:
    """基础信息类审核待确认清单（兼容新结构 subStatus=待确认 与历史结构 match=待确认）"""
    pending: List[str] = []
    for item in _content_items(payload):
        if not item_is_pending(item):
            continue
        text = _item_text(item)
        if text:
            pending.append(text)
    return pending


# 同类型问题合并：按 type 归并成一条，summary 汇总合并前全部条目
TYPE_ORDER: Tuple[str, ...] = (
    "字段缺失",
    "字段不一致",
    "编号不一致",
    "页眉页脚异常",
    "页码异常",
    "章节缺失",
    "章节序号异常",
    "内容不连续",
    "格式异常",
    "错别字",
    "语句不通",
    "逻辑矛盾",
    "其他",
)
# 「其他」为杂桶，合并后按子类分段展示
OTHER_SUBCLASS_ORDER: Tuple[str, ...] = ("内容重复", "内容截断", "格式杂项")
MAX_ITEM_CHARS = 300


def _shorten_text(value: Any, limit: int) -> str:
    """压平换行并截断，避免单条明细撑爆 summary"""
    text = str(value or "").replace("\r", " ").replace("\n", "；").strip()
    while "；；" in text:
        text = text.replace("；；", "；")
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


_COUNT_IN_SUMMARY_RE = re.compile(r"共\s*(\d+)\s*处")
_PAGE_REF_RE = re.compile(r"第\s*(\d{1,4})\s*页")
_PAGE_RANGE_RE = re.compile(r"(\d{1,4})\s*[-–~—]\s*(\d{1,4})\s*页")


def _item_count(item: Dict[str, Any]) -> int:
    """条目处数：优先取 count 字段，缺失时解析 summary 中的「共N处」"""
    raw = item.get("count")
    if isinstance(raw, int) and raw > 0:
        return raw
    match = _COUNT_IN_SUMMARY_RE.search(str(item.get("summary", "") or ""))
    if match:
        return max(1, int(match.group(1)))
    return 1


def _item_page_numbers(item: Dict[str, Any]) -> List[int]:
    """取条目中出现的全部页码数字（page/pages 缺失时从 summary 中解析）"""
    raw = f"{item.get('pages', '') or ''} {item.get('page', '') or ''}".strip()
    numbers: List[int] = [int(num) for num in re.findall(r"\d+", raw)]
    summary = str(item.get("summary", "") or "")
    numbers.extend(int(num) for num in _PAGE_REF_RE.findall(summary))
    for start, end in _PAGE_RANGE_RE.findall(summary):
        numbers.extend([int(start), int(end)])
    return numbers


def _page_span(items: List[Dict[str, Any]]) -> str:
    """合并后的页码区间：单页返回 "12"，多页返回 "3-116"，无页码返回空"""
    numbers: List[int] = []
    for item in items:
        numbers.extend(_item_page_numbers(item))
    if not numbers:
        return ""
    low, high = min(numbers), max(numbers)
    return str(low) if low == high else f"{low}-{high}"


def _other_subclass(item: Dict[str, Any]) -> str:
    """「其他」类条目的子类判定：内容重复 / 内容截断 / 格式杂项"""
    text = f"{item.get('field', '') or ''}{item.get('summary', '') or ''}"
    if "重复" in text:
        return "内容重复"
    if any(keyword in text for keyword in ("截断", "不完整", "未完整", "仅显示")):
        return "内容截断"
    return "格式杂项"


def _render_item_line(index: int, item: Dict[str, Any]) -> str:
    """单条明细行：N) 第X页 摘要（摘要已以页码开头时不再重复加前缀）"""
    page = str(item.get("page") or item.get("pages") or "").strip()
    body = _shorten_text(item.get("summary") or item.get("field") or "", MAX_ITEM_CHARS)
    prefix = ""
    if page and not re.match(r"^(第)?\s*\d", body):
        prefix = f"第{page}页 "
    return f"{index}) {prefix}{body}"


def _render_group_summary(group: List[Dict[str, Any]]) -> str:
    """普通类型合并摘要：共 N 处：1) …；2) …（全量列出，不做条数/总长截断）"""
    body = "；".join(_render_item_line(idx, item) for idx, item in enumerate(group, start=1))
    return f"共 {len(group)} 处：{body}"


def _render_other_summary(group: List[Dict[str, Any]]) -> str:
    """「其他」类合并摘要：按子类分段，【内容重复】1)… 2)…【内容截断】3)…（全量列出）"""
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for item in group:
        buckets.setdefault(_other_subclass(item), []).append(item)
    segments: List[str] = []
    index = 0
    for subclass in OTHER_SUBCLASS_ORDER:
        bucket_items = buckets.get(subclass) or []
        if not bucket_items:
            continue
        lines: List[str] = []
        for item in bucket_items:
            index += 1
            lines.append(_render_item_line(index, item))
        segments.append(f"【{subclass}】" + "；".join(lines))
    return f"共 {len(group)} 处：" + "".join(segments)


def _merge_by_type(items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """把相同 type 的问题合并成一条（只有一个 aNo），summary 列出合并前所有条目

    返回 (合并后的条目列表, 合并前条目总数)。
    - 单条不包装，原样返回（仅补 count）
    - 合并条目保留 details 字段，含合并前完整条目（可展开/导出明细）
    - 幂等：若传入条目已带 count（已被合并过），直接返回不再二次合并
    """
    valid: List[Dict[str, Any]] = [item for item in items if isinstance(item, dict)]
    total = len(valid)
    if total <= 1:
        single_items: List[Dict[str, Any]] = []
        places = 0
        for item in valid:
            single = dict(item)
            single["count"] = _item_count(single)
            count = single["count"]
            places += count
            single_items.append(single)
        return single_items, places
    if all(isinstance(item.get("count"), int) and int(item.get("count") or 0) > 0 for item in valid):
        return valid, sum(int(item.get("count") or 0) for item in valid)

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in valid:
        type_name = str(item.get("type") or "").strip() or "其他"
        groups.setdefault(type_name, []).append(item)

    ordered_types: List[str] = [name for name in TYPE_ORDER if name in groups]
    ordered_types.extend(name for name in groups if name not in TYPE_ORDER)

    merged: List[Dict[str, Any]] = []
    places = 0
    for type_name in ordered_types:
        group = groups[type_name]
        if len(group) == 1:
            single = dict(group[0])
            # 上游按「审核项」聚合时会把处数写在 summary「共N处」中，优先保留/解析处数
            single["count"] = _item_count(single)
            single["type"] = type_name
            places += single["count"]
            merged.append(single)
            continue
        summary = (
            _render_other_summary(group)
            if type_name == "其他"
            else _render_group_summary(group)
        )
        span = _page_span(group)
        # 组内条目可能已被上游按「字段」聚合过，处数按 count 累加而不是按条目数
        group_places = 0
        for item in group:
            group_places += _item_count(item)
        places += group_places
        merged.append(
            {
                "field": type_name,
                "match": "不通过",
                "type": type_name,
                "count": group_places,
                "summary": summary,
                "page": span,
                "pages": span,
                "details": [dict(item) for item in group],
            }
        )
    return merged, places


def _slim_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """裁剪最终审核条目字段，仅保留 aNo/field/type/match/summary

    页码与逐处明细已在 summary 中体现，page/pages/scope/count/occurrences/details 不再输出。
    """
    slim: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        summary = str(item.get("summary", "") or "").strip()
        page = str(item.get("page", "") or "").strip() or str(item.get("pages", "") or "").strip()
        if page and not _PAGE_REF_RE.search(summary) and not _PAGE_RANGE_RE.search(summary):
            summary = f"{summary}（第{page}页）" if summary else f"第{page}页内容异常"
        slim.append(
            {
                "aNo": len(slim) + 1,
                "field": str(item.get("field", "") or "").strip(),
                "type": str(item.get("type", "") or "").strip(),
                "match": str(item.get("match", "") or "").strip() or "不通过",
                "summary": summary,
            }
        )
    return slim


_KIND_NAMES: set = set(KIND_ORDER) | set(CONTENT_KIND_ORDER)


def _content_item_detail(item: Dict[str, Any]) -> str:
    """取一条审核明细的「具体结果」文本

    detail_all 结构里 type 承载已归并的明细串（如「报告编号：封面为 A，第3页为 B」）；
    历史逐条结构里 type 是问题类型（如「编号不一致」），此时退回 field：summary。
    """
    type_text = str(item.get("type", "") or "").strip()
    if type_text and type_text not in _KIND_NAMES and type_text != "未发现":
        return type_text
    return _item_text(item)


def _detail_places(text: str) -> int:
    """明细串中的问题处数（按「；」分隔计数）"""
    parts: List[str] = [part.strip() for part in str(text or "").split("；") if part.strip()]
    if parts:
        return len(parts)
    return 1 if str(text or "").strip() else 0


_CLAIM_PLACES_RE = re.compile(r"(?:发现|共)\s*(\d+)\s*处")


def _claim_places(item: Dict[str, Any], text: str) -> int:
    """一条审核明细的问题处数：优先取上游 summary 的「发现 N 处」结论，兜底按明细「；」计数"""
    matched = _CLAIM_PLACES_RE.search(str(item.get("summary", "") or ""))
    if matched is not None:
        try:
            return max(1, int(matched.group(1)))
        except (TypeError, ValueError):
            return 1
    return max(1, _detail_places(text))


def _merge_content_audit(
    rpt_content_payload: Dict[str, Any], rpt_context_audit_raw: str
) -> Tuple[str, int]:
    """将报告格式审核结果(rptContentAudit)与上下文一致性审核结果(rptContextAudit)合并

    输出 JSON：{"label":"报告基础信息审核","status":"通过/不通过",
    "details":[{"index","reviewContent","reviewValue","subStatus","summary"}]}，
    **13 类审核项固定全量列出**（不论是否通过）：
      - 字段不一致 / 编号不一致 取上下文一致性审核侧，其余 11 类取格式审核侧；
      - 命中 → reviewValue=该类全部具体结果、subStatus=不通过、summary=发现 N 处…；
      - 未命中 → reviewValue="未发现"、subStatus=通过、summary=未发现该类问题；
      - 顶层 status 只允许通过/不通过；返回合并后的问题处数（按明细「；」计数）。
    不添加 _audit_source 等内部标识字段。
    """
    # 1. 取格式审核的审核明细（11 类，固定全量）；兼容 dict / JSON 字符串入参，避免解析失败被静默判通过
    format_payload: Dict[str, Any] = _as_dict(rpt_content_payload)
    format_items: List[Dict[str, Any]] = _content_items(format_payload)

    # 2. 解析上下文一致性审核 JSON（2 类，固定全量）
    context_payload: Dict[str, Any] = _parse_content_audit(rpt_context_audit_raw)
    context_items: List[Dict[str, Any]] = _content_items(context_payload)

    # 2.1 未执行短路：任一侧结论为「待确认 + 无明细 + 带原因」或「含 status 键的空串」时，
    #     说明该维度因前置有效性校验未执行（InvalidRpt/原始记录不可用），属于权威未执行信号；
    #     按「待确认」输出，不参与合并与状态重算（不得呈现为 13 类全部通过）。
    #     注意与 State 默认空串 "" 区分："" 解析后无 status 键，走原有合并逻辑。
    context_status_text: str = str(context_payload.get("status", "") or "").strip()
    context_not_run: bool = (
        context_status_text in PENDING_STATUSES
        and not context_items
        and bool(str(context_payload.get("reason", "") or "").strip())
    )
    format_status_text: str = str(format_payload.get("status", "") or "").strip()
    format_not_run: bool = (
        format_status_text in PENDING_STATUSES
        and not format_items
        and bool(str(format_payload.get("reason", "") or "").strip())
    )
    if ("status" in context_payload and not context_status_text) or context_not_run or format_not_run:
        not_run_reason: str = str(context_payload.get("reason", "") or "").strip() or str(
            format_payload.get("reason", "") or ""
        ).strip() or "报告不可用，基础信息审核未执行"
        empty_result = {
            "label": CONTENT_MERGE_LABEL,
            "status": "待确认",
            "reason": not_run_reason,
            "details": [],
        }
        return json.dumps(empty_result, ensure_ascii=False), 0

    # 3. 按 13 类审核项固定落槽（顺序固定，index 从 1 连续）
    buckets: Dict[str, List[str]] = {kind: [] for kind in KIND_ORDER}
    pending_by_kind: Dict[str, List[str]] = {kind: [] for kind in KIND_ORDER}
    places_by_kind: Dict[str, int] = {kind: 0 for kind in KIND_ORDER}
    for item in format_items + context_items:
        field_text: str = str(item.get("field", "") or "").strip()
        kind: str = field_text if field_text in KIND_ORDER else _resolve_kind(item)
        if kind not in buckets:
            kind = "其他"
        if item_is_pending(item):
            pending_text: str = _content_item_detail(item) if field_text == kind else _item_text(item)
            if pending_text and pending_text not in pending_by_kind[kind]:
                pending_by_kind[kind].append(pending_text)
            continue
        if not item_is_fail(item):
            continue
        text: str = _content_item_detail(item) if field_text == kind else _item_text(item)
        if text and text not in buckets[kind]:
            buckets[kind].append(text)
            places_by_kind[kind] += _claim_places(item, text)

    details: List[Dict[str, Any]] = []
    total_places: int = 0
    has_issue: bool = False
    has_pending: bool = False
    for index, kind in enumerate(KIND_ORDER, start=1):
        parts: List[str] = buckets[kind]
        pending_parts: List[str] = pending_by_kind[kind]
        if not parts and not pending_parts:
            details.append(
                {
                    "index": index,
                    "reviewContent": kind,
                    "reviewValue": "未发现",
                    "subStatus": "通过",
                    "summary": "未发现该类问题",
                }
            )
            continue
        if not parts:
            has_pending = True
            details.append(
                {
                    "index": index,
                    "reviewContent": kind,
                    "reviewValue": "；".join(pending_parts),
                    "subStatus": "待确认",
                    "summary": f"发现 {len(pending_parts)} 项无法确认，需人工复核（不计入问题处数）",
                }
            )
            continue
        has_issue = True
        review_value: str = "；".join(parts)
        places: int = max(1, places_by_kind[kind])
        total_places += places
        details.append(
            {
                "index": index,
                "reviewContent": kind,
                "reviewValue": review_value,
                "subStatus": "不通过",
                "summary": f"发现 {places} 处{kind}，需修订后复核",
            }
        )

    # 4. 顶层状态：有命中即不通过；仅有待确认项则待确认；否则通过
    if has_issue:
        merged_status: str = "不通过"
    elif has_pending:
        merged_status = "待确认"
    else:
        merged_status = "通过"
    result: Dict[str, Any] = {
        "label": CONTENT_MERGE_LABEL,
        "status": merged_status,
        "details": details,
    }
    if merged_status == "待确认":
        result["reason"] = "基础信息审核存在无法确认的审核项，需人工复核"
    return json.dumps(result, ensure_ascii=False), total_places


def _as_dict(value: Any) -> Dict[str, Any]:
    """将 dict / JSON 字符串安全转为 dict，失败返回 {}"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            data = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}
    return {}


def _invalid_reason(invalid_rpt: Any, invalid_origin: Any) -> str:
    """资料不可用原因（用于汇总结论，避免无效资料被呈现为「全部通过」）"""
    reasons: List[str] = []
    rpt: Dict[str, Any] = _as_dict(invalid_rpt)
    rpt_status: str = str(rpt.get("status", "") or "").strip()
    if rpt_status in ("1", "2"):
        reasons.append(str(rpt.get("message", "") or "").strip() or "报告不可用")
    origin: Dict[str, Any] = _as_dict(invalid_origin)
    origin_status: str = str(origin.get("status", "") or "").strip()
    if origin_status == "1":
        reasons.append("未获取到原始记录")
    else:
        raw_items: Any = origin.get("fileItem")
        items: List[Any] = raw_items if isinstance(raw_items, list) else []
        if items and all(
            isinstance(item, dict) and str(item.get("itemStatus", "") or "").strip() == "1"
            for item in items
        ):
            reasons.append("原始记录文件无效")
    return "；".join(reasons)


def _fail_only_json(value: Any) -> str:
    """按「仅保留不通过」策略过滤 JSON 字符串（解析失败时原样返回）"""
    if isinstance(value, dict):
        payload: Any = value
    elif isinstance(value, str) and value.strip():
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            return value
    else:
        return str(value or "")
    if not isinstance(payload, dict) or not payload:
        return value if isinstance(value, str) else json.dumps(payload, ensure_ascii=False)
    try:
        return json.dumps(keep_fail_only(payload), ensure_ascii=False)
    except (TypeError, ValueError):
        return value if isinstance(value, str) else json.dumps(payload, ensure_ascii=False)


def _dim_failure_hint(*payloads: Any) -> str:
    """维度大模型调用失败时生成审核结论提示，避免「条目骤减但无告警」"""
    failed_dims = 0
    for raw in payloads:
        data = _as_dict(raw)
        if not data:
            continue
        error_text = str(data.get("error", "") or "")
        if data.get("llm_failed") or ("大模型调用失败" in error_text) or ("未完成" in error_text):
            failed_dims += 1
    if failed_dims > 0:
        return f"{failed_dims} 个审核维度的大模型调用未完成，已降级为待确认"
    return ""


def _join_text(*texts: str) -> str:
    """拼接多段结论文本（过滤空值，中文分号分隔）"""
    valid = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    return "；".join(valid)


_STATUS_RANK: Dict[str, int] = {"通过": 0, "待确认": 1, "不合规": 2, "不通过": 3}


def _worse_status(*statuses: str) -> str:
    """多侧审核状态取最差：不通过 > 待确认 > 通过；全为空返回空串

    「不合规」为历史词表，对外统一归并为「不通过」（词表统一：待确认 / 不通过 / 通过）。
    """
    valid = [item.strip() for item in statuses if isinstance(item, str) and item.strip()]
    if not valid:
        return ""
    worst: str = max(valid, key=lambda item: _STATUS_RANK.get(item, 1))
    if worst == "不合规":
        return "不通过"
    if worst in ("需确认", "无法判定"):
        return "待确认"
    return worst


_PENDING_SUB_STATUS: set = {"待确认", "需确认", "无法判定", "未执行", "跳过", "未比对", "未提供"}


def _is_pending_status(value: Any) -> bool:
    """判断状态文本是否为待确认语义（含历史别名）"""
    return str(value or "").strip() in _PENDING_SUB_STATUS


def _parse_std_audit(std_raw: str) -> Dict[str, Any]:
    """解析报告侧标准有效性审核（rptStdAudit）：按 details 的 subStatus 判定，与原始记录标准一致性互不相关

    三态：subStatus=无效 → 不通过；subStatus=待确认（LIMS 无数据/无法判定）→ 待确认。
    """
    issues: List[str] = []
    pending: List[str] = []

    std_obj: Dict[str, Any] = {}
    if isinstance(std_raw, str) and std_raw.strip().startswith("{"):
        try:
            parsed_std = json.loads(std_raw)
            if isinstance(parsed_std, dict):
                std_obj = parsed_std
        except json.JSONDecodeError:
            logger.warning("rptStdAudit（标准有效性审核）非合法 JSON，忽略该维度结果")

    std_status: str = str(std_obj.get("status", "") or "").strip()
    details: Any = std_obj.get("details")
    if isinstance(details, list):
        for row in details:
            if not isinstance(row, dict):
                continue
            sub_status: str = str(row.get("subStatus", "") or "").strip()
            content: str = str(row.get("reviewContent", "") or "").strip()
            note: str = str(row.get("summary", "") or "").strip()
            if sub_status == "无效" or sub_status == "不通过":
                body: str = note or "标准有效性审核判定无效"
                issues.append(f"{content}：{body}" if content else body)
            elif _is_pending_status(sub_status):
                body = note or "无法确认标准有效性"
                pending.append(f"{content}：{body}" if content else body)
    if not issues and std_status == "不通过":
        issues.append("标准有效性审核不通过（未提供无效明细）")
    if not issues and not pending and _is_pending_status(std_status):
        reason_text: str = str(std_obj.get("reason", "") or "").strip()
        pending.append(reason_text or "标准有效性审核待确认（LIMS 未提供标准数据）")

    if issues:
        status_text = "不通过"
    elif pending:
        status_text = "待确认"
    else:
        status_text = "通过"
    if status_text == "不通过":
        overall: str = "；".join(issues)
    elif status_text == "待确认":
        overall = "；".join(pending) or "标准有效性审核待确认（LIMS 未提供标准数据）"
    else:
        overall = "标准均现行有效且适配检测项目"
    return {
        "passed": status_text == "通过",
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
        "checks": [],
    }


def _payload_rows(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """取审核结果的全部明细行（优先 fileItem 分组平铺并注入 fileName，其次顶层 details）"""
    rows: List[Dict[str, Any]] = []
    file_items: Any = payload.get("fileItem")
    if isinstance(file_items, list):
        for file_item in file_items:
            if not isinstance(file_item, dict):
                continue
            file_name: str = str(file_item.get("fileName", "") or "").strip()
            file_rows: Any = file_item.get("details")
            if not isinstance(file_rows, list):
                continue
            for row in file_rows:
                if not isinstance(row, dict):
                    continue
                merged_row: Dict[str, Any] = dict(row)
                if file_name and not str(merged_row.get("fileName", "") or "").strip():
                    merged_row["fileName"] = file_name
                rows.append(merged_row)
    if rows:
        return rows
    details: Any = payload.get("details")
    if isinstance(details, list):
        for row in details:
            if isinstance(row, dict):
                rows.append(dict(row))
    return rows


def _row_text(row: Dict[str, Any], default_note: str) -> str:
    """明细行的问题/待确认描述：优先 summary，其次两侧取值，统一带文件名前缀"""
    note: str = str(row.get("summary", "") or "").strip()
    rpt_value: str = str(row.get("rptReviewValue", "") or "").strip()
    org_value: str = str(row.get("originReviewValue", "") or "").strip()
    body: str = note or default_note.format(rpt=rpt_value or "未提取", org=org_value or "未提取")
    file_name: str = str(row.get("fileName", "") or "").strip()
    return f"{file_name}｜{body}" if file_name else body


def _parse_origin_dev_audit(raw: Any) -> Dict[str, Any]:
    """解析原始记录仪器一致性审核（originDevAudit）为独立子维度

    口径：以原始记录侧为准全量列出（每份文件的每台仪器一行，一致项同样列出），
    明细全量透传到子维度 details，问题/待确认仅取不一致/待确认行。
    """
    payload: Dict[str, Any] = {}
    if isinstance(raw, dict):
        payload = raw
    else:
        text: str = str(raw or "").strip()
        if text.startswith("{"):
            try:
                parsed: Any = json.loads(text)
                if isinstance(parsed, dict):
                    payload = parsed
            except (ValueError, TypeError):
                logger.warning("originDevAudit（原始记录仪器一致性审核）非合法 JSON，忽略该维度结果")
    if not payload:
        return {}

    rows: List[Dict[str, Any]] = _payload_rows(payload)
    issues: List[str] = []
    pending: List[str] = []
    for row in rows:
        sub_status: str = str(row.get("subStatus", "") or "").strip()
        if sub_status == "不一致":
            issues.append(_row_text(row, "报告「{rpt}」与原始记录「{org}」仪器不一致"))
        elif _is_pending_status(sub_status):
            pending.append(_row_text(row, "报告「{rpt}」与原始记录「{org}」仪器无法比对"))

    status_text: str = str(payload.get("status", "") or "").strip()
    if status_text == "不合规":
        status_text = "不通过"
    if _is_pending_status(status_text):
        status_text = "待确认"
    if status_text not in ("通过", "不通过", "待确认"):
        status_text = "不通过" if issues else ("待确认" if pending else "通过")
    if issues:
        status_text = "不通过"
    elif pending:
        status_text = "待确认"
    if status_text == "不通过":
        overall: str = "；".join(issues)
    elif status_text == "待确认":
        overall = "；".join(pending) or "原始记录仪器无法与报告比对，待人工确认"
    else:
        overall = f"原始记录登记仪器均与报告一致（共 {len(rows)} 条明细）"
    return {
        "passed": status_text == "通过",
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
        "checks": [],
        "details": rows,
    }


def _merge_origin_std_dim(std_dim: Dict[str, Any], judg_payload: Dict[str, Any]) -> Dict[str, Any]:
    """把判定依据审核并入「原始记录标准一致性审核」维度（检测依据 + 判定依据全量明细）"""
    base: Dict[str, Any] = (
        dict(std_dim)
        if std_dim
        else {"issues": [], "pending": [], "status": "", "details": [], "passed": False}
    )
    judg_issues, judg_pending, judg_status = _judg_dim_parts(judg_payload)
    judg_rows: List[Dict[str, Any]] = _payload_rows(judg_payload)
    for row in judg_rows:
        row["reviewContent"] = "判定依据"

    issues: List[str] = list(base.get("issues") or []) + list(judg_issues)
    pending: List[str] = list(base.get("pending") or []) + list(judg_pending)
    details: List[Dict[str, Any]] = list(base.get("details") or []) + judg_rows
    status_text: str = _worse_status(
        str(base.get("status", "") or "").strip(), judg_status
    )
    if issues:
        status_text = "不通过"
    elif pending and status_text != "不通过":
        status_text = "待确认"
    if status_text == "不通过":
        overall: str = "；".join(issues)
    elif status_text == "待确认":
        overall = "；".join(pending) or "原始记录标准无法与报告比对，待人工确认"
    else:
        overall = f"原始记录检测依据与判定依据均与报告一致（共 {len(details)} 条明细）"
    merged: Dict[str, Any] = dict(std_dim)
    merged.update(
        {
            "passed": status_text == "通过",
            "issues": issues,
            "status": status_text,
            "overall_summary": overall,
            "reason": overall if status_text == "待确认" else "",
            "pending": pending,
            "details": details,
        }
    )
    return merged


def _parse_origin_std_audit(rpt_raw: str) -> Dict[str, Any]:
    """解析原始记录检测标准一致性审核（originStdAudit）：与报告侧标准有效性审核互不相关，单独构成一个维度

    三态：subStatus=不一致 → 不通过；subStatus=待确认（原始记录未提取到/无法比对）→ 待确认。
    """
    issues: List[str] = []
    pending: List[str] = []

    rpt_obj: Dict[str, Any] = {}
    if isinstance(rpt_raw, str) and rpt_raw.strip().startswith("{"):
        try:
            parsed_rpt = json.loads(rpt_raw)
            if isinstance(parsed_rpt, dict):
                rpt_obj = parsed_rpt
        except json.JSONDecodeError:
            logger.warning("originStdAudit（原始记录检测标准一致性审核）非合法 JSON，忽略该维度结果")

    rpt_status: str = str(rpt_obj.get("status", "") or "").strip()
    rpt_reason: str = str(rpt_obj.get("reason", "") or "").strip()
    rpt_details: Any = rpt_obj.get("details")
    raw_file_items: Any = rpt_obj.get("fileItem")
    file_items: List[Dict[str, Any]] = (
        [item for item in raw_file_items if isinstance(item, dict)]
        if isinstance(raw_file_items, list)
        else []
    )
    flat_rows: List[Dict[str, Any]] = []
    for file_item in file_items:
        file_name_of_item: str = str(file_item.get("fileName", "") or "").strip()
        file_rows: Any = file_item.get("details")
        if not isinstance(file_rows, list):
            continue
        for row in file_rows:
            if not isinstance(row, dict):
                continue
            merged_row: Dict[str, Any] = dict(row)
            if file_name_of_item and not str(merged_row.get("fileName", "") or "").strip():
                merged_row["fileName"] = file_name_of_item
            flat_rows.append(merged_row)
    if flat_rows:
        rpt_details = flat_rows
    item_statuses: List[str] = [str(item.get("itemStatus", "") or "").strip() for item in file_items]
    added_issue: bool = False
    added_pending: bool = False
    if isinstance(rpt_details, list):
        for row in rpt_details:
            if not isinstance(row, dict):
                continue
            sub_status: str = str(row.get("subStatus", "") or "").strip()
            note: str = str(row.get("summary", "") or "").strip()
            rpt_value: str = str(row.get("rptReviewValue", "") or "").strip()
            org_value: str = str(row.get("originReviewValue", "") or "").strip()
            file_name: str = str(row.get("fileName", "") or "").strip()
            if sub_status == "不一致":
                body: str = note or f"报告「{rpt_value}」与原始记录「{org_value}」检测依据标准不一致"
                if file_name:
                    body = f"{file_name}｜{body}"
                issues.append(body)
                added_issue = True
            elif _is_pending_status(sub_status):
                body = note or f"报告「{rpt_value or '未提取'}」与原始记录「{org_value or '未提取'}」检测依据标准无法比对"
                if file_name:
                    body = f"{file_name}｜{body}"
                pending.append(body)
                added_pending = True
    if not added_issue and rpt_status == "不通过":
        issues.append("原始记录检测依据标准与报告不一致")
    if not added_issue and not added_pending and _is_pending_status(rpt_status):
        pending.append(rpt_reason or "原始记录检测依据标准无法比对，待确认")
    if any(_is_pending_status(value) or not value for value in item_statuses):
        if not issues:
            added_pending = True
            if not pending:
                pending.append("原始记录检测依据标准无法比对（存在未提取到或待确认的原始记录），请人工确认")
    elif item_statuses and any(value == "不通过" for value in item_statuses) and not issues:
        issues.append("原始记录检测依据标准与报告不一致")
    if not issues and not pending and "status" in rpt_obj and not rpt_status:
        # 上游为空串（未执行）→ 无法审核，判待确认
        pending.append(rpt_reason or "未提供有效原始记录，未执行检测依据标准一致性审核，请人工确认")

    if issues:
        status_text = "不通过"
    elif pending:
        status_text = "待确认"
    else:
        status_text = "通过"
    if status_text == "不通过":
        overall: str = "；".join(issues)
    elif status_text == "待确认":
        overall = "；".join(pending)
    else:
        overall = "原始记录检测依据标准与报告一致"
    detail_rows: List[Dict[str, Any]] = []
    if isinstance(rpt_details, list):
        for row in rpt_details:
            if not isinstance(row, dict):
                continue
            detail_row: Dict[str, Any] = dict(row)
            detail_row.setdefault("reviewContent", "检测依据")
            detail_rows.append(detail_row)
    return {
        "passed": status_text == "通过",
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
        "checks": [],
        "details": detail_rows,
    }


def _parse_dev_audit(dev_raw: str, rpt_raw: str) -> Dict[str, Any]:
    """解析原始记录侧与报告侧仪器设备审核 JSON，汇总为单个审核维度结果"""
    issues: List[str] = []
    pending = False

    dev_obj: Dict[str, Any] = {}
    if isinstance(dev_raw, str) and dev_raw.strip().startswith("{"):
        try:
            parsed_dev = json.loads(dev_raw)
            if isinstance(parsed_dev, dict):
                dev_obj = parsed_dev
        except json.JSONDecodeError:
            logger.warning("仪器有效性审核结果(rptDevAudit) 非合法 JSON，忽略")

    dev_tag = str(dev_obj.get("label", "") or "仪器有效性审核").strip()
    dev_status = str(dev_obj.get("status", "") or "").strip()
    if dev_status == "不合规":
        dev_status = "不通过"
    raw_dev_details: Any = dev_obj.get("details")
    dev_detail_rows: List[Dict[str, Any]] = (
        [row for row in raw_dev_details if isinstance(row, dict)] if isinstance(raw_dev_details, list) else []
    )
    if dev_status == "不通过":
        issues_before: int = len(issues)
        # 新契约：details[{index,reviewContent,checkDate,validityDate,subStatus(有效/无效),summary}]
        for row in dev_detail_rows:
            if str(row.get("subStatus", "") or "").strip() != "无效":
                continue
            content: str = str(row.get("reviewContent", "") or "").strip() or "未知仪器"
            validity_date: str = str(row.get("validityDate", "") or "").strip()
            detail_text: str = str(row.get("summary", "") or "").strip()
            if not detail_text:
                detail_text = f"检定无效，检定有效期：{validity_date}" if validity_date else "检定无效"
            issues.append(f"{dev_tag}｜{content}：{detail_text}")
        # 兼容旧契约：instrument_review[] 承载适配性与校准状态
        review = dev_obj.get("instrument_review")
        if len(issues) == issues_before and isinstance(review, list):
            for item in review:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("instrument_name", "") or "").strip()
                code = str(item.get("instrument_id", "") or "").strip()
                summary = str(item.get("summary", "") or "").strip()
                adapt = str(item.get("adapt", "") or "").strip()
                calibration = str(item.get("calibration_status", "") or "").strip()
                if adapt == "适配" and calibration == "有效期内":
                    continue
                label = f"{name}({code})" if name and code else (name or code)
                detail = summary or f"适配性：{adapt or '未提供'}，校准状态：{calibration or '未提供'}"
                body = f"{label}：{detail}" if label else detail
                issues.append(f"{dev_tag}｜{body}")
        if len(issues) == issues_before:
            # rptDevAudit 仅保留 label/status/details，无明细可引用时使用固定兜底文案
            issues.append(f"{dev_tag}｜仪器有效性审核不通过（未获取到可判定明细）")
    elif _is_pending_status(dev_status):
        pending = True
    elif dev_detail_rows and any(
        not str(row.get("subStatus", "") or "").strip() for row in dev_detail_rows
    ):
        # B6：LIMS 未提供仪器检定状态的台次属于「无法审核」，判待确认
        pending = True

    rpt_obj: Dict[str, Any] = {}
    if isinstance(rpt_raw, str) and rpt_raw.strip().startswith("{"):
        try:
            parsed_rpt = json.loads(rpt_raw)
            if isinstance(parsed_rpt, dict):
                rpt_obj = parsed_rpt
        except json.JSONDecodeError:
            logger.warning("原始记录仪器一致性审核结果(originDevAudit) 非合法 JSON，忽略")

    rpt_tag = str(rpt_obj.get("label", "") or "原始记录仪器一致性审核").strip()
    rpt_status = str(rpt_obj.get("status", "") or "").strip()
    if rpt_status == "不合规":
        rpt_status = "不通过"
    # 新契约：fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]
    # 兼容顶层 details 写法：fileItem 存在时按 fileIndex 顺序展平并补 fileName
    raw_details: Any = rpt_obj.get("details")
    detail_rows: List[Dict[str, Any]] = (
        [row for row in raw_details if isinstance(row, dict)]
        if isinstance(raw_details, list)
        else []
    )
    raw_file_items: Any = rpt_obj.get("fileItem")
    file_items: List[Dict[str, Any]] = (
        [item for item in raw_file_items if isinstance(item, dict)]
        if isinstance(raw_file_items, list)
        else []
    )
    flat_rows: List[Dict[str, Any]] = []
    for file_item in file_items:
        file_name_of_item: str = str(file_item.get("fileName", "") or "").strip()
        file_rows: Any = file_item.get("details")
        if not isinstance(file_rows, list):
            continue
        for row in file_rows:
            if not isinstance(row, dict):
                continue
            merged_row: Dict[str, Any] = dict(row)
            if file_name_of_item and not str(merged_row.get("fileName", "") or "").strip():
                merged_row["fileName"] = file_name_of_item
            flat_rows.append(merged_row)
    if flat_rows:
        detail_rows = flat_rows
    item_statuses: List[str] = [str(item.get("itemStatus", "") or "").strip() for item in file_items]
    if any(_is_pending_status(value) or not value for value in item_statuses if value):
        pending = True
    elif item_statuses and any(not value for value in item_statuses):
        pending = True
    if any(value == "不通过" for value in item_statuses) and not detail_rows:
        issues.append(f"{rpt_tag}｜报告仪器设备与原始记录不一致")
    diff_rows: List[Dict[str, Any]] = [
        row for row in detail_rows if str(row.get("subStatus", "") or "").strip() == "不一致"
    ]
    pending_rows: List[Dict[str, Any]] = [
        row for row in detail_rows if _is_pending_status(row.get("subStatus"))
    ]
    if pending_rows or _is_pending_status(rpt_status):
        pending = True
    elif detail_rows and any(
        not str(row.get("subStatus", "") or "").strip() for row in detail_rows
    ):
        # 一致性维度中出现「未取得数据」的空结论台次（旧契约）→ 无法比对，判待确认
        pending = True
    rpt_pass_summary: str = ""
    for row in diff_rows:
        summary_text: str = str(row.get("summary", "") or "").strip()
        rpt_value: str = str(row.get("rptReviewValue", "") or "").strip()
        origin_value: str = str(row.get("originReviewValue", "") or "").strip()
        file_name: str = str(row.get("fileName", "") or "").strip()
        body: str = summary_text or (
            f"报告「{rpt_value or '未登记'}」与原始记录「{origin_value or '未登记'}」仪器不一致"
        )
        if file_name:
            body = f"{file_name}｜{body}"
        issues.append(f"{rpt_tag}｜{body}")
    if not diff_rows and rpt_status == "不通过":
        issues.append(f"{rpt_tag}｜报告仪器设备与原始记录不一致")
    elif not diff_rows and detail_rows:
        first_summary: str = str(detail_rows[0].get("summary", "") or "").strip()
        rpt_pass_summary = first_summary or f"报告与原始记录仪器设备一致（共核对 {len(detail_rows)} 项）"

    # 上游结论为空串（未执行/无可审核数据）且无任何明细 → 无法审核，判待确认
    if not issues:
        dev_not_run: bool = bool(dev_obj) and not dev_status and not dev_detail_rows
        rpt_not_run: bool = bool(rpt_obj) and not rpt_status and not detail_rows and not file_items
        if dev_not_run or rpt_not_run:
            pending = True

    if issues:
        status_text = "不通过"
        overall = "；".join(issues)
    elif pending:
        status_text = "待确认"
        reasons: List[str] = []
        for obj in (dev_obj, rpt_obj):
            reason_text = str(obj.get("reason", "") or obj.get("overall_summary", "") or obj.get("summary", "") or "").strip()
            tag = dev_tag if obj is dev_obj else rpt_tag
            text_tagged = f"{tag}｜{reason_text}"
            if (_is_pending_status(obj.get("status")) or obj.get("status") in ("", None)) and reason_text and text_tagged not in reasons:
                reasons.append(text_tagged)
        if not reasons:
            for row in pending_rows:
                note: str = str(row.get("summary", "") or "").strip()
                if note and note not in reasons:
                    reasons.append(f"{rpt_tag}｜{note}")
        if not reasons:
            for row in dev_detail_rows:
                if str(row.get("subStatus", "") or "").strip():
                    continue
                content: str = str(row.get("reviewContent", "") or "").strip() or "未知仪器"
                reasons.append(f"{dev_tag}｜{content}：未取得检定状态，无法判定有效性")
        overall = "；".join(reasons) or "仪器设备审核无法确认（缺少原始记录仪器数据或 LIMS 检定信息），建议人工复核"
    else:
        status_text = "通过"
        # rptDevAudit 仅保留 label/status/details，不再有 overall_summary，通过说明按明细台数生成
        dev_pass_summary: str = ""
        if dev_detail_rows:
            valid_rows: int = sum(
                1
                for row in dev_detail_rows
                if str(row.get("subStatus", "") or "").strip() == "有效"
            )
            empty_rows: int = sum(
                1
                for row in dev_detail_rows
                if not str(row.get("subStatus", "") or "").strip()
            )
            dev_pass_summary = (
                f"仪器有效性审核通过（共核对 {len(dev_detail_rows)} 台仪器，"
                f"有效 {valid_rows} 台、未取得检定状态 {empty_rows} 台）"
            )
        overall = rpt_pass_summary or dev_pass_summary or "仪器有效性审核通过"

    labels: List[str] = []
    if dev_obj:
        labels.append(dev_tag)
    if rpt_obj:
        labels.append(rpt_tag)

    return {
        "passed": not issues,
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": [overall] if status_text == "待确认" else [],
        "checks": [],
        "labels": labels,
    }


def _parse_date_audit(raw: str) -> Dict[str, Any]:
    """解析报告日期逻辑审核 JSON（label + status + details），转为审核维度结果"""
    payload: Dict[str, Any] = {}
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            parsed_date = json.loads(raw)
            if isinstance(parsed_date, dict):
                payload = parsed_date
        except json.JSONDecodeError:
            logger.warning("rptDateAudit 非合法 JSON，忽略日期逻辑审核结果")

    details: List[Dict[str, Any]] = []
    raw_details: Any = payload.get("details")
    if isinstance(raw_details, list):
        details = [row for row in raw_details if isinstance(row, dict)]

    issues: List[str] = []
    pending: List[str] = []
    failed_count: int = 0
    for row in details:
        sub_status = str(row.get("subStatus", "") or "").strip()
        if _is_pending_status(sub_status):
            # B4：日期逻辑因输入缺失无法执行时静默跳过并按通过处理，不产生待确认
            continue
        if sub_status != "不通过":
            # B4：输入缺失导致规则无法执行时静默跳过并按通过处理
            continue
        failed_count += 1
        content = str(row.get("reviewContent", "") or "").strip()
        summary = str(row.get("summary", "") or "").strip()
        review_value = str(row.get("reviewValue", "") or "").strip()
        detail = summary or review_value or "日期先后逻辑不成立"
        issues.append(f"{content}：{detail}" if content else detail)

    status_text = str(payload.get("status", "") or "").strip()
    if _is_pending_status(status_text):
        status_text = "待确认"
    elif status_text == "不合规":
        status_text = "不通过"
    if not status_text:
        status_text = "不通过" if issues else ("通过" if payload else "待确认")
    if not issues and pending:
        status_text = "待确认"
    if not issues and status_text == "待确认" and details:
        # B4：日期规则因输入缺失无法执行时静默跳过并按通过处理；
        # 但整维度未执行（无任何明细、带 reason）属于 C2 未执行 → 仍判待确认
        status_text = "通过"

    # 新格式已不含 tsummary，整体说明按 details 聚合生成
    if status_text == "待确认":
        overall = "；".join(pending) or "日期逻辑审核未执行或无法判定，待人工确认"
    elif details:
        if failed_count:
            overall = f"共审核 {len(details)} 项日期逻辑，不通过 {failed_count} 项：" + "；".join(issues)
        else:
            overall = f"日期逻辑审核通过（共审核 {len(details)} 项）"
    elif payload:
        overall = "无可比日期组合，本次不进行日期逻辑审核"
    else:
        overall = "日期逻辑审核未执行，待人工确认"

    return {
        "passed": status_text == "通过",
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
        "checks": details,
    }


def _parse_origin_date_audit(raw: Any) -> Dict[str, Any]:
    """解析原始记录日期逻辑审核 JSON（label + status + fileItem[].details），转为审核维度结果"""
    payload: Dict[str, Any] = {}
    if isinstance(raw, dict):
        payload = raw
    else:
        text: str = str(raw or "").strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    payload = parsed
            except (ValueError, TypeError):
                logger.warning("原始记录日期逻辑审核结果解析失败，按空结果处理: %s", text[:200])
    if not payload:
        return {}

    issues: List[str] = []
    pending: List[str] = []
    checks: List[Dict[str, Any]] = []
    file_items: Any = payload.get("fileItem")
    if isinstance(file_items, list):
        for row in file_items:
            if not isinstance(row, dict):
                continue
            prefix: str = _file_prefix(row)
            details: Any = row.get("details")
            if not isinstance(details, list):
                continue
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                sub_status: str = str(detail.get("subStatus", "") or "").strip()
                if sub_status and sub_status != "不通过":
                    # B4：日期逻辑因输入缺失无法执行时静默跳过并按通过处理，不产生待确认；
                    # 仍记录该明细，用于区分「规则级跳过」与「整维度未执行」
                    checks.append(detail)
                    continue
                content: str = str(detail.get("reviewContent", "") or "").strip() or "日期逻辑"
                value: str = str(detail.get("reviewValue", "") or "").strip()
                summary: str = str(detail.get("summary", "") or "").strip()
                detail_text: str = summary or value or "日期先后逻辑不成立"
                head: str = f"{content} {value}".strip() if value else content
                issues.append(f"{prefix}{head}：{detail_text}")
                checks.append(detail)

    status_text: str = str(payload.get("status", "") or "").strip()
    if _is_pending_status(status_text):
        status_text = "待确认"
    elif status_text == "不合规":
        status_text = "不通过"
    if not status_text:
        status_text = "不通过" if issues else "通过"
    if not issues and pending:
        status_text = "待确认"
    if not issues and status_text == "待确认" and checks:
        # B4：日期规则因输入缺失无法执行时静默跳过并按通过处理；
        # 但整维度未执行（无任何明细、带 reason）属于 C2 未执行 → 仍判待确认
        status_text = "通过"
    if status_text == "待确认":
        overall: str = "；".join(pending) or "原始记录日期逻辑审核未执行或无法判定，待人工确认"
    elif issues:
        overall = "；".join(issues)
    else:
        overall = "原始记录日期逻辑审核已完成"

    return {
        "passed": status_text == "通过",
        "issues": issues,
        "status": status_text,
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
        "checks": checks,
    }


_RECOMPUTE_VALUE_RE: re.Pattern[str] = re.compile(r"重算为\s*([^，,。；;\s]+)")


def _result_item_index(item: Dict[str, Any]) -> int:
    """取报告结果一致性审核条目的 index，用于汇总排序（非数字按 0 处理）"""
    try:
        return int(str(item.get("index", "") or 0))
    except (TypeError, ValueError):
        return 0


def _result_issue_text(item: Dict[str, Any]) -> str:
    """报告结果一致性审核的问题条目文本：样品（参数）：报告 X / 原始记录 Y（文件名）

    - 两侧都有取值 → `报告 X / 原始记录 Y（文件名）`；
    - 原始记录空 → 按 summary 区分「无原始记录（重算）」与「原始记录缺失」；
    - summary 含人工复核/无法解析提示 → 追加括注；整条截断到 120 字。
    """
    content: str = str(item.get("reviewContent", "") or "").strip() or "检测结果"
    rpt_value: str = str(item.get("rptReviewValue", "") or "").strip()
    origin_value: str = str(item.get("originReviewValue", "") or "").strip()
    summary: str = str(item.get("summary", "") or "").strip()

    body: str
    if origin_value:
        body = f"报告 {rpt_value or '缺失'} / 原始记录 {origin_value}"
    elif "无原始记录" in summary:
        recomputed_match = _RECOMPUTE_VALUE_RE.search(summary)
        recomputed: str = recomputed_match.group(1).strip() if recomputed_match else ""
        body = f"报告 {rpt_value or '缺失'} / 重算 {recomputed or '见说明'}（无原始记录）"
    elif rpt_value:
        body = f"报告 {rpt_value} / 原始记录 缺失"
    else:
        body = "报告 缺失 / 原始记录 缺失"

    text: str = f"{content}：{body}"
    if "人工复核" in summary or "无法解析" in summary:
        text = f"{text}（建议人工复核）"
    return text[:120]


def _parse_result_audit(raw: Any) -> Dict[str, Any]:
    """解析报告结果一致性审核 JSON（label + status + details），转为审核维度结果

    契约：details 只保留 `subStatus=不通过` 的条目，字段为
    index / reviewContent / rptReviewValue / originReviewValue / subStatus / summary；
    无顶层 summary，总述由问题条数派生。
    """
    if isinstance(raw, dict):
        payload: Dict[str, Any] = raw
    else:
        payload = {}
        text: str = str(raw or "").strip()
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    payload = parsed
            except (ValueError, TypeError):
                logger.warning("报告结果一致性审核结果解析失败，按空结果处理: %s", text[:200])
    if not payload:
        return {}

    raw_details: Any = payload.get("details")
    items: List[Dict[str, Any]] = (
        [item for item in raw_details if isinstance(item, dict)] if isinstance(raw_details, list) else []
    )

    fail_items: List[Dict[str, Any]] = []
    issues: List[str] = []
    pending: List[str] = []
    seen_content: set = set()
    for item in sorted(items, key=_result_item_index):
        sub_status: str = str(item.get("subStatus", "") or "").strip()
        if _is_pending_status(sub_status):
            content_p: str = str(item.get("reviewContent", "") or "").strip() or "检测结果"
            summary_p: str = str(item.get("summary", "") or "").strip()
            if content_p in seen_content:
                continue
            seen_content.add(content_p)
            pending.append(f"{content_p}：{summary_p}" if summary_p else f"{content_p}：结果无法比对，待确认")
            continue
        if sub_status and "不通过" not in sub_status and "不符合" not in sub_status and "不一致" not in sub_status:
            continue
        content: str = str(item.get("reviewContent", "") or "").strip() or "检测结果"
        if content in seen_content:
            continue
        seen_content.add(content)
        fail_items.append(item)
        issues.append(_result_issue_text(item))

    status_text: str = str(payload.get("status", "") or "").strip()
    if status_text == "不合规":
        status_text = "不通过"
    if _is_pending_status(status_text):
        status_text = "待确认"
    if status_text not in ("通过", "不通过", "待确认"):
        status_text = "不通过" if issues else ("待确认" if pending else "通过")
    if issues and status_text == "通过":
        status_text = "不通过"
    if status_text == "不通过" and not issues:
        issues.append("检测结果一致性审核未通过（明细缺失）")
    if status_text == "待确认" and not pending:
        reason_text: str = str(payload.get("reason", "") or "").strip()
        pending.append(reason_text or "检测结果一致性审核无法比对，待确认")

    overall: str
    if status_text == "不通过":
        samples: List[str] = []
        for item in fail_items:
            content: str = str(item.get("reviewContent", "") or "").strip()
            sample: str = content.split("（")[0].strip() if "（" in content else ""
            if sample and sample not in samples:
                samples.append(sample)
        overall = f"检测结果一致性审核不通过：共 {len(issues)} 项不一致"
        if samples:
            overall = f"{overall}（涉及 {len(samples)} 个样品）"
    elif status_text == "待确认":
        overall = "；".join(pending)
    else:
        overall = "检测结果与原始记录一致"
    return {
        "passed": status_text == "通过",
        "status": status_text,
        "issues": issues,
        "items": fail_items,
        "place_count": len(issues),
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else "",
        "pending": pending,
    }


def _parse_crosscheck_audit(raw: Any, label: str = "一致性审核") -> Dict[str, Any]:
    """解析三方交叉比对审核 JSON（新契约：status + details；兼容旧契约：status + matched + comparisons）
    新契约下 details[{reviewContent,rptReviewValue,originReviewValue,entrustReviewValue,subStatus,summary}]
    只按 subStatus=不一致 取问题，subStatus=待确认 进待确认清单；结论三态 通过/不通过/待确认
    """
    if isinstance(raw, dict):
        payload: Dict[str, Any] = raw
    else:
        payload = {}
        text = str(raw or "").strip()
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    payload = parsed
            except (ValueError, TypeError):
                logger.warning("%s结果解析失败，按空结果处理: %s", label, text[:200])
    if not payload:
        return {}

    details = payload.get("details")
    if isinstance(details, list):
        detail_items: List[Dict[str, Any]] = [item for item in details if isinstance(item, dict)]
        issues: List[str] = []
        pending: List[str] = []
        for item in detail_items:
            sub_status: str = str(item.get("subStatus", "") or "").strip()
            content = str(item.get("reviewContent", "") or "").strip()
            summary = str(item.get("summary", "") or "").strip()
            if sub_status == "不一致" or sub_status == "不通过":
                if content and summary:
                    issues.append(f"{content}：{summary}")
                elif summary or content:
                    issues.append(summary or content)
            elif _is_pending_status(sub_status):
                if content and summary:
                    pending.append(f"{content}：{summary}")
                elif summary or content:
                    pending.append(summary or content)
        status_text = str(payload.get("status", "") or "").strip()
        if status_text == "不合规":
            status_text = "不通过"
        if _is_pending_status(status_text):
            status_text = "待确认"
        if status_text not in ("通过", "不通过", "待确认"):
            status_text = "不通过" if issues else ("待确认" if pending else "通过")
        if issues and status_text == "通过":
            status_text = "不通过"
        if status_text == "待确认" and not pending:
            reason_text: str = str(payload.get("reason", "") or "").strip()
            pending.append(reason_text or "三方关键信息无法比对，待确认")
        if issues:
            status_text = "不通过"
        if status_text == "不通过":
            overall = "；".join(issues)
        elif status_text == "待确认":
            overall = "；".join(pending)
        else:
            overall = "三方关键信息一致性审核已完成"
        return {
            "passed": status_text == "通过",
            "issues": issues,
            "status": status_text,
            "matched": "不一致" if issues else ("待确认" if status_text == "待确认" else "一致"),
            "overall_summary": overall,
            "reason": overall if status_text == "待确认" else "",
            "pending": pending,
            "details": detail_items,
            "comparisons": [],
        }

    comparisons = payload.get("comparisons")
    items: List[Dict[str, Any]] = (
        [item for item in comparisons if isinstance(item, dict)] if isinstance(comparisons, list) else []
    )

    issues: List[str] = []
    pending_old: List[str] = []
    for item in items:
        item_status = str(item.get("status", "") or "").strip()
        dimension = str(item.get("dimension", "") or "").strip()
        summary = str(item.get("summary", "") or "").strip()
        text: str = f"{dimension}：{summary}" if dimension and summary else (summary or dimension)
        if item_status in ("不一致", "不通过", "不合规"):
            if text:
                issues.append(text)
        elif _is_pending_status(item_status):
            if text:
                pending_old.append(text)

    status_text = str(payload.get("status", "") or "").strip()
    if status_text == "不合规":
        status_text = "不通过"
    if _is_pending_status(status_text):
        status_text = "待确认"
    if status_text not in ("通过", "不通过", "待确认"):
        status_text = "不通过" if issues else ("待确认" if pending_old else "通过")
    if issues:
        status_text = "不通过"
    elif status_text == "待确认" and not pending_old:
        reason_old: str = str(payload.get("reason", "") or "").strip()
        pending_old.append(reason_old or "三方关键信息无法比对，待确认")

    matched = str(payload.get("matched", "") or "").strip()
    if matched == "不合规":
        matched = "不一致"
    if _is_pending_status(matched):
        matched = "待确认"
    overall = str(payload.get("summary", "") or "").strip()
    if not issues and status_text in ("不通过", "不合规"):
        if overall:
            issues.append(overall)
        elif matched:
            issues.append(matched)
    if not overall:
        if issues:
            overall = "；".join(issues)
        elif status_text == "待确认":
            overall = "；".join(pending_old)
        else:
            overall = "三方关键信息一致性审核已完成"

    return {
        "passed": status_text == "通过" and not issues,
        "issues": issues,
        "status": status_text,
        "matched": matched if matched else ("不一致" if issues else ("待确认" if status_text == "待确认" else "一致")),
        "overall_summary": overall,
        "reason": overall if status_text == "待确认" else str(payload.get("reason", "") or "").strip(),
        "pending": pending_old,
        "comparisons": items,
    }


def _dim_status(result: Dict[str, Any]) -> str:
    """子维度展示状态：通过 / 不通过 / 待确认

    三态口径：跳过（skipped）与未执行（有效性短路置空结论）统一并入「待确认」，
    不再单独展示「跳过 / 未执行」，避免人工复核遗漏。
    """
    if not isinstance(result, dict) or not result:
        return "待确认"
    issues = _extract_issues(result)
    if issues:
        return "通过" if result.get("passed") is True else "不通过"
    if result.get("skipped") is True:
        return "待确认"
    # 未完成比对（状态为空字符串，如 LIMS 无封面数据）→ 待确认
    if result.get("uncompared") is True:
        return "待确认"
    status_raw = str(result.get("status", "") or "").strip()
    # 未执行（有效性短路置空结论：status 为空且无问题明细）→ 待确认
    if not status_raw:
        return "待确认"
    if status_raw == "不合规":
        return "不通过"
    if _is_pending_status(status_raw):
        return "待确认"
    if status_raw == "不通过":
        return "不通过"
    checks = result.get("checks", [])
    if isinstance(checks, list):
        for c in checks:
            if isinstance(c, dict) and _is_pending_status(c.get("status")):
                return "待确认"
    if result.get("passed") is False:
        return "待确认"
    return "通过"


def _pending_list(result: Dict[str, Any], issues: List[str]) -> List[str]:
    """待确认清单：显式 pending 列表 + 跳过/未执行/非终态结论的维度摘要（不计入问题数）"""
    if not isinstance(result, dict) or not result:
        return ["该维度未执行审核，待人工确认"]
    pending: List[str] = []
    raw_pending = result.get("pending", [])
    if isinstance(raw_pending, list):
        pending.extend([str(item).strip() for item in raw_pending if str(item).strip()])
    summary_text = str(result.get("overall_summary") or result.get("tsummary") or "").strip()
    # 跳过维度（如入参声明无封面/委托单无效）：按待确认展示并计入待确认项
    if result.get("skipped") is True:
        skip_text = str(result.get("skippedReason", "") or "").strip()
        pending.append(summary_text or skip_text or "该维度已跳过审核，待人工确认")
        return pending
    status = str(result.get("status", "") or "").strip()
    if not status and not issues and not pending:
        pending.append(summary_text or "该维度未执行审核，待人工确认")
        return pending
    if result.get("passed") is not True and not issues and not pending and status in PENDING_STATUSES:
        pending.append(summary_text or f"该维度结论为{status}，需人工复核")
    return pending


def _parse_judg_audit(raw: Any) -> Dict[str, Any]:
    """解析判定依据审核结果（JSON 字符串），解析失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    text: str = str(raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        logger.warning("originJudgAudit 解析失败，按空结果处理: %s", text[:200])
        return {}
    return data if isinstance(data, dict) else {}


def _judg_dim_parts(payload: Dict[str, Any]) -> Tuple[List[str], List[str], str]:
    """判定依据审核派生：问题清单 / 待确认项 / 子维度状态（三态：通过 / 不通过 / 待确认）"""
    if not payload:
        return [], [], ""
    status: str = str(payload.get("status", "") or "").strip()
    issues: List[str] = []
    pending: List[str] = []
    details = payload.get("details")
    if isinstance(details, list):
        for row in details:
            if not isinstance(row, dict):
                continue
            sub_status: str = str(row.get("subStatus", "") or "").strip()
            if sub_status != "不一致" and not _is_pending_status(sub_status):
                continue
            summary = str(row.get("summary", "") or "").strip()
            rpt_value = str(row.get("rptReviewValue", "") or "").strip()
            org_value = str(row.get("originReviewValue", "") or "").strip()
            file_name = str(row.get("fileName", "") or "").strip()
            if sub_status == "不一致":
                body = summary or f"报告「{rpt_value}」与原始记录「{org_value}」判定依据标准不一致"
            else:
                body = summary or f"报告「{rpt_value or '未提取'}」与原始记录「{org_value or '未提取'}」判定依据标准无法比对"
            if file_name:
                body = f"{file_name}｜{body}"
            if sub_status == "不一致":
                issues.append(f"判定依据：{body}")
            else:
                pending.append(f"判定依据：{body}")
    if issues or status == "不通过":
        return issues or ["判定依据：原始记录判定依据标准与报告不一致"], pending, "不通过"
    if pending or _is_pending_status(status):
        if not pending:
            reason_text: str = str(payload.get("reason", "") or "").strip()
            pending.append(reason_text or "判定依据：无法比对，待确认")
        return [], pending, "待确认"
    if status == "通过":
        return [], [], "通过"
    return [], [], ""


def _merge_env_dim(
    result: Dict[str, Any],
    env_issues: List[str],
    env_pending: List[str],
    env_status: str,
) -> Dict[str, Any]:
    """把环境条件（温湿度）审核结果并入「原始记录一致性审核」子维度"""
    merged: Dict[str, Any] = dict(result) if isinstance(result, dict) else {}
    issues: List[str] = [str(item).strip() for item in _extract_issues(merged) if str(item).strip()]
    for item in env_issues:
        if item not in issues:
            issues.append(item)
    pending: List[str] = []
    raw_pending = merged.get("pending")
    if isinstance(raw_pending, list):
        pending.extend([str(item).strip() for item in raw_pending if str(item).strip()])
    for item in env_pending:
        if item not in pending:
            pending.append(item)
    normalized_env_status: str = "待确认" if env_status == "需确认" else env_status
    status = _worse_status(str(merged.get("status", "") or "").strip(), normalized_env_status)
    if not status and issues:
        status = "不通过"
    merged.update(
        {
            "passed": status == "通过" and not issues and not pending,
            "status": status,
            "issues": issues,
            "pending": pending,
        }
    )
    return merged


def summary_audit_node(state: SummaryAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> SummaryAuditOutput:
    """
    title: 审核结果汇总
    desc: 将 12 个子维度审核结果直接聚合，生成最终审核报告，并按资源库报告审核工作流 Report_Approval2_R 的结束节点变量结构输出审核结论与问题清单（totalResult/XXAudit 数组与 rptXXAudit 文本）；报告文档内容格式审核（rptContentAudit）与报告上下文一致性审核（rptContextAudit）在此合并为**单一**结构化 JSON 输出（结束节点变量仍为 rptContextAudit，label 固定为「报告基础信息审核」，结构为 label + status + details[index,reviewContent,reviewValue,subStatus,summary]，同 reviewValue 合并为一条、status 取两侧最差、待确认条目保留在明细中单列、计入「待确认项数」但不计入问题处数）；温湿度逻辑审核结果 originTepAudit 由温湿度逻辑审核节点输出，此处原样透传并作为「原始记录一致性审核」子维度；判定依据审核结果 originJudgAudit 由原始记录标准一致性审核节点输出，此处原样透传：有原始记录时计入原始记录一致性审核子维度，无原始记录时计入标准适配及废止审核子维度；报告侧标准有效性审核（rptStdAudit）与原始记录检测标准一致性审核（originStdAudit）互不相关、已拆为两个独立子维度：前者构成「标准适配及废止审核」（按 details 的 subStatus 判定，结论三态：通过/不通过/待确认），后者新增「原始记录标准一致性审核」子维度归入多源数据审核分组
    """
    ctx = runtime.context
    _ = ctx  # 保留上下文引用，用于链路追踪

    # 报告编号多值：不再中断流程，已按首个编号继续审核，仅在汇总结果中提示人工确认
    number_conflict_notice: str = ""
    if state.reportNoConflict:
        candidates: List[str] = [c.strip() for c in state.reportNoCandidates if c.strip()]
        display: str = "、".join(candidates) if candidates else "未提供"
        number_conflict_notice = (
            f"检测到报告编号存在多个不同值（{display}），已按首个编号继续审核，请人工确认。"
        )
        logger.warning(number_conflict_notice)

    # 原始记录侧审核结果已按文件分组（fileItem）：汇总前折叠为单份形态，明细中保留 fileName/fileIndex
    origin_no_raw: str = collapse_grouped_payload(state.originNoAudit)
    origin_context_raw: str = collapse_grouped_payload(state.originContextAudit)
    origin_std_raw: str = collapse_grouped_payload(state.originStdAudit)
    origin_judg_raw: str = collapse_grouped_payload(state.originJudgAudit)
    origin_dev_raw: str = collapse_grouped_payload(state.originDevAudit)
    rpt_date_raw: str = str(state.rptDateAudit or "").strip()
    # 报告结果一致性审核已改为扁平 details 契约（label+status+details），不再存在 fileItem 分组
    rpt_data_raw: str = str(state.rptDataAudit or "")
    entrust_context_raw: str = collapse_grouped_payload(state.entrustContextAudit)
    entrust_param_raw: str = collapse_grouped_payload(state.entrustParamAudit)
    entrust_sample_raw: str = collapse_grouped_payload(state.entrustSampleAudit)

    # 编码规则审核结果（两侧 JSON）：派生问题清单
    coding_payloads: List[Dict[str, Any]] = [
        _parse_coding_audit(state.rptNoAudit),
        _parse_coding_audit(origin_no_raw),
    ]
    coding_issues: List[str] = _coding_issues(coding_payloads)
    coding_status: str = _coding_status(coding_payloads)
    coding_dim: Dict[str, Any] = (
        {"passed": coding_status == "通过", "status": coding_status, "issues": coding_issues}
        if (str(state.rptNoAudit or "").strip() or origin_no_raw.strip())
        else {}
    )

    # 封面内容审核结果（结构化 JSON）：派生问题清单（结论三态：通过/不通过/待确认）
    cover_payload = _parse_cover_audit(state.rptCoverAudit)
    cover_issues = _cover_issues(cover_payload)
    cover_status = _cover_status(cover_payload, cover_issues)
    cover_dim: Dict[str, Any] = {}
    if str(state.rptCoverAudit or "").strip():
        cover_dim = {
            "passed": cover_status == "通过",
            "status": cover_status,
            "issues": cover_issues,
            "pending": [] if cover_status != "待确认" else ["封面字段无法比对（LIMS 未取到封面数据或报告未抽到封面字段），待确认"],
            # 未完成比对（LIMS 无封面数据 / 报告未抽到封面字段）：待确认，不计问题
            "uncompared": cover_status == "待确认",
        }

    # 文档内容格式审核结果（原始记录侧 + 报告侧）：派生问题清单
    origin_content_payload = _parse_content_audit(origin_context_raw)
    rpt_content_payload = _parse_content_audit(state.rptContentAudit)
    origin_content_issues = _content_issues(origin_content_payload)
    rpt_content_issues = _content_issues(rpt_content_payload)
    content_issues = origin_content_issues + rpt_content_issues
    content_pending = _content_pending(origin_content_payload) + _content_pending(rpt_content_payload)
    content_status = _worse_status(
        str(origin_content_payload.get("status", "") or "").strip(),
        str(rpt_content_payload.get("status", "") or "").strip(),
    )
    if not content_status and content_issues:
        content_status = "待确认"
    format_dim: Dict[str, Any] = (
        {
            "passed": content_status == "通过" and not content_pending,
            "status": content_status,
            "issues": content_issues,
            "pending": content_pending,
        }
        if content_status
        else {}
    )

    # 12 个子维度审核结果
    # 报告侧标准有效性审核（rptStdAudit）与原始记录标准一致性审核（originStdAudit）互不相关，各自构成独立维度
    std_dim = _parse_std_audit(state.rptStdAudit)
    origin_std_dim = _parse_origin_std_audit(origin_std_raw)
    # 原始记录仪器一致性审核独立成维度（明细全量列出）；「仪器适配与超期审核」只保留报告侧结论
    dev_dim = _parse_dev_audit(state.rptDevAudit, "")
    origin_dev_dim = _parse_origin_dev_audit(origin_dev_raw)
    # 原始记录侧仅保留温湿度逻辑审核：环境条件（温度/湿度）审核结论直接构成「原始记录一致性审核」子维度
    # originTepAudit 为 fileItem 分组 JSON；无有效文件明细时不参与汇总
    env_issues, env_pending, env_status = env_audit_parts(state.originTepAudit)
    env_has_items: bool = bool(flatten_grouped_items(state.originTepAudit))
    record_dim: Dict[str, Any] = (
        _merge_env_dim({}, env_issues, env_pending, env_status) if env_has_items else {}
    )
    tep_payload: str = state.originTepAudit or build_grouped_result(_TEP_OUTPUT_LABEL, [])
    # 判定依据审核（原始记录标准一致性审核节点输出）：有原始记录计入「原始记录一致性审核」，无原始记录计入「标准适配及废止审核」
    judg_payload: Dict[str, Any] = _parse_judg_audit(origin_judg_raw)
    judg_issues, judg_pending, judg_status = _judg_dim_parts(judg_payload)
    judg_branch_name: str = judg_branch(judg_payload)
    if not judg_branch_name:
        # 兼容：分组结果未携带 orgJudg 标记时，按是否存在原始记录文件明细判断归属，
        # 避免判定依据问题因分支为空而不计入任何维度
        judg_branch_name = (
            "origin" if flatten_grouped_items(state.originJudgAudit) else "no_origin"
        )
    if judg_branch_name == "origin":
        # 判定依据并入「原始记录标准一致性审核」维度（检测依据 + 判定依据全量明细）
        origin_std_dim = _merge_origin_std_dim(origin_std_dim, judg_payload)
    elif judg_branch_name == "no_origin":
        std_dim = _merge_env_dim(std_dim, judg_issues, judg_pending, judg_status)
    dim_specs = [
        ("基础信息审核", DIM_COVER, cover_dim),
        ("基础信息审核", DIM_FORMAT, format_dim),
        ("基础信息审核", DIM_CONTEXT, _parse_content_audit(state.rptContextAudit)),
        ("多源数据审核", DIM_ENTRUST, _parse_crosscheck_audit(entrust_context_raw)),
        ("多源数据审核", DIM_ENTRUST_PARAM, _parse_crosscheck_audit(entrust_param_raw)),
        ("多源数据审核", DIM_ENTRUST_SAMPLE, _parse_crosscheck_audit(entrust_sample_raw)),
        ("多源数据审核", DIM_RECORD, record_dim),
        ("多源数据审核", DIM_ORIGIN_STANDARD, origin_std_dim),
        ("多源数据审核", DIM_DATE, _parse_date_audit(rpt_date_raw)),
        ("多源数据审核", DIM_ORIGIN_DATE, _parse_origin_date_audit(state.originDateAudit)),
        ("多源数据审核", DIM_RESULT, _parse_result_audit(rpt_data_raw)),
        ("合规性审核", DIM_CODING, coding_dim),
        ("合规性审核", DIM_INSTRUMENT, dev_dim),
        ("合规性审核", DIM_STANDARD, std_dim),
        ("资质审核", DIM_QUALIFICATION, _qualification_dim(state.rptQualificationAudit)),
    ]
    # 无封面（封面审核输出空字符串）：整块不生成「封面内容审核」子维度，
    # 避免汇总里出现「未执行」的空占位（该维度为无封面时的正常业务结果）
    if not str(state.rptCoverAudit or "").strip():
        dim_specs = [spec for spec in dim_specs if spec[1] != DIM_COVER]
    # 原始记录仪器一致性审核：仅在上游产出结果时作为独立子维度参与汇总
    if origin_dev_dim:
        dim_specs.append(("多源数据审核", DIM_ORIGIN_INSTRUMENT, origin_dev_dim))

    # 按类别聚合（三态：通过 / 需确认 / 不通过）
    cat_summaries: Dict[str, Any] = {}
    sub_details_all: Dict[str, Any] = {}
    total_issues: list = []
    pending_items: list = []

    for cat_name, dim_name, dim_result in dim_specs:
        if cat_name not in cat_summaries:
            cat_summaries[cat_name] = {
                "passed": True,
                "status": "通过",
                "issues": [],
                "pending": [],
                "sub_dimensions": {},
                "sub_details": {},
            }

        # 已确认问题
        dim_issues = _extract_issues(dim_result)
        cat_summaries[cat_name]["issues"].extend(dim_issues)
        for issue in dim_issues:
            total_issues.append(f"[{cat_name}] {issue}")

        # 待确认项（未核实、无法判定、跳过等非终态结论）
        dim_pending = _pending_list(dim_result, dim_issues)
        cat_summaries[cat_name]["pending"].extend(dim_pending)
        for item in dim_pending:
            pending_items.append(f"[{cat_name}] {item}")

        cat_summaries[cat_name]["sub_dimensions"][dim_name] = _dim_status(dim_result)
        cat_summaries[cat_name]["sub_details"][dim_name] = dim_result

        if dim_issues:
            # 有已确认问题 → 该维度不通过
            cat_summaries[cat_name]["passed"] = False
            cat_summaries[cat_name]["status"] = "不通过"
        elif dim_pending and cat_summaries[cat_name]["status"] == "通过":
            cat_summaries[cat_name]["status"] = "待确认"

        # 存储到全局 sub_details
        sub_details_all[dim_name] = dim_result

    failed_cats = [name for name, s in cat_summaries.items() if s["status"] == "不通过"]
    pending_cats = [name for name, s in cat_summaries.items() if s["status"] == "待确认"]
    all_passed = not failed_cats and not pending_cats
    # 因资料无效（报告无效 / 原始记录无效）被有效性短路改写成空结论的维度（统一按待确认展示）
    dim_names_all: List[str] = list(sub_details_all.keys())
    not_run_dims: List[str] = [name for name in dim_names_all if _dim_status(sub_details_all[name]) == "待确认"]
    invalid_reason: str = _invalid_reason(state.InvalidRpt, state.InvalidOrigin)
    if failed_cats:
        conclusion = "存在不通过项，需整改后重新审核"
    elif pending_cats:
        conclusion = "存在待确认项，需人工复核后出具结论"
    else:
        conclusion = "四类审核全部通过"

    # ---- 结束节点输出变量 ----
    # 文档内容格式审核结果（同 type 已合并）：先算出来，结论里的「类/处」口径需要用到
    content_final_json, content_places = _merge_content_audit(
        rpt_content_payload, state.rptContextAudit
    )
    # 「类/处」口径仍按问题条目统计（只算不通过项），必须先于归并计算
    content_merged = _as_dict(content_final_json)
    content_classes = len(_content_issues(content_merged))
    if content_places <= 0:
        content_places = content_classes
    # 对外明细保持「审核项」归并结构：reviewContent=审核项（格式审核 11 类 / 上下文一致性 2 类），
    # reviewValue=该审核项下全部具体结果，summary=该审核项结论说明；只输出命中的审核项
    content_final_json = json.dumps(content_merged, ensure_ascii=False)
    # 合并前的基础信息类问题条目数（格式审核 + 上下文一致性审核），用于把「其他维度问题」折算成处数
    content_before = len(_content_issues(rpt_content_payload)) + len(
        _content_issues(_parse_content_audit(state.rptContextAudit))
    )
    # 报告结果一致性审核：1 类问题 + N 处（每条不一致计 1 处），需从「其他维度」中单独拆出
    result_r = _dim_result(sub_details_all, DIM_RESULT)
    result_issues = [str(issue).strip() for issue in _extract_issues(result_r) if str(issue).strip()]
    result_places = int(result_r.get("place_count", 0) or 0) if isinstance(result_r, dict) else 0
    if result_places <= 0:
        result_places = len(result_issues)
    result_classes = 1 if result_issues else 0
    other_issues = max(0, len(total_issues) - content_before - len(result_issues))
    issue_classes = content_classes + other_issues + result_classes
    issue_places = content_places + other_issues + result_places

    # 资料无效导致维度被有效性短路：不得对外呈现「全部通过」，统一按待确认展示
    rpt_unusable: bool = is_rpt_broken(state.InvalidRpt)
    if rpt_unusable:
        total_result = (
            f"审核未执行（{invalid_reason or '报告不可用'}），"
            f"共 {issue_classes} 类问题、合计 {issue_places} 处，{len(pending_items)} 项待确认"
        )
    elif failed_cats:
        total_result = f"{conclusion}（共 {issue_classes} 类问题、合计 {issue_places} 处"
        total_result = (
            f"{total_result}，另有 {len(pending_items)} 项待确认）"
            if pending_items
            else f"{total_result}）"
        )
    elif pending_cats:
        total_result = (
            f"{conclusion}（{len(pending_items)} 项待确认，"
            f"共 {issue_classes} 类问题、合计 {issue_places} 处）"
        )
    else:
        total_result = f"{conclusion}（共 {issue_classes} 类问题、合计 {issue_places} 处）"

    if not rpt_unusable and invalid_reason and not_run_dims:
        total_result = f"{total_result[:-1]}，部分维度因{invalid_reason}无法审核，已标记待确认）"

    if number_conflict_notice:
        total_result = f"{total_result}；{number_conflict_notice}"

    # 维度大模型调用失败时，在结论中显式提示，避免「条目骤减但无告警」
    failure_hint = _dim_failure_hint(
        rpt_content_payload,
        state.rptContextAudit,
        state.rptCoverAudit,
        state.rptNoAudit,
        state.entrustContextAudit,
        state.entrustParamAudit,
        state.entrustSampleAudit,
    )
    if failure_hint:
        total_result = f"{total_result}；{failure_hint}"

    logger.info(
        f"审核汇总完成: overall_passed={all_passed}, total_issues={len(total_issues)}, "
        f"pending_items={len(pending_items)}, failed_cats={failed_cats}, pending_cats={pending_cats}"
    )
    return SummaryAuditOutput(
        totalResult=total_result,
        rptCoverAudit=_ensure_label(state.rptCoverAudit, _OUTPUT_LABELS["rptCoverAudit"]),
        rptNoAudit=_ensure_label(state.rptNoAudit, _OUTPUT_LABELS["rptNoAudit"]),
        originNoAudit=_ensure_label(state.originNoAudit, _OUTPUT_LABELS["originNoAudit"]),
        # 委托单基础信息一致性/原始记录一致性审核结果：由对应子维度结果派生输出
        originStdAudit=_ensure_label(state.originStdAudit, _OUTPUT_LABELS["originStdAudit"]),
        rptStdAudit=str(state.rptStdAudit or ""),
        rptDateAudit=_ensure_label(state.rptDateAudit, _OUTPUT_LABELS["rptDateAudit"]),
        rptDataAudit=_ensure_label(state.rptDataAudit, _OUTPUT_LABELS["rptDataAudit"]),
        rptContextAudit=content_final_json,
        originContextAudit=_ensure_label(state.originContextAudit, _OUTPUT_LABELS["originContextAudit"]),
        originDevAudit=str(state.originDevAudit or ""),
        rptDevAudit=str(state.rptDevAudit or ""),
        originJudgAudit=_ensure_label(state.originJudgAudit, _OUTPUT_LABELS["originJudgAudit"]),
        originTepAudit=tep_payload,
        entrustContextAudit=_ensure_label(state.entrustContextAudit, _OUTPUT_LABELS["entrustContextAudit"]),
        entrustParamAudit=_ensure_label(state.entrustParamAudit, _OUTPUT_LABELS["entrustParamAudit"]),
        entrustSampleAudit=_ensure_label(state.entrustSampleAudit, _OUTPUT_LABELS["entrustSampleAudit"]),
        InvalidOrigin=str(state.InvalidOrigin or ""),
        InvalidRpt=str(state.InvalidRpt or ""),
    )
