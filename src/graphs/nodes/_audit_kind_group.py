"""报告基础信息审核（rptContextAudit）明细按「审核项」归并。

背景：
    报告基础信息审核 = 报告上下文一致性审核（context_audit_node）
    + 报告文档内容格式审核（format_audit_node），两路都只输出「问题项」。
    对外契约要求 details 按「审核项（问题类型）」展示：每个审核项固定 1 条，
    不论是否通过都要列出；同一审核项下的多处问题合并到该条 summary 内
    （例如多处错别字只占「错别字」1 条）。

约定（本模块对外入口）：
    - group_audit_kinds: 通用归并，value_style 取 "count"（13 类、reviewValue=发现 N 处）/
      "detail"（仅命中项、明细进 reviewValue）/ "detail_all"（全量铺行 + 明细进 reviewValue）；
    - build_content_audit_payload：报告文档内容格式审核（rptContentAudit）专用，11 类、
      "detail_all" 风格：reviewContent=审核项、reviewValue=该类全部具体结果或「未发现」、
      summary=结论说明；不论是否通过都占一行，index 从 1 连续；
    - subStatus/status 为三态：通过 / 不通过 / 待确认（有 fail → 不通过；仅待确认 → 待确认；
      未命中 → 通过）；上游未执行（空结论）→ 待确认，不臆造通过。
"""

import re
from typing import Any, Dict, List, Tuple

from graphs.nodes._audit_item_schema import display_field, item_is_fail, read_items

# 对外展示的审核项清单（固定顺序，禁止增删顺序 —— 画布/前端按此顺序渲染）
KIND_ORDER: Tuple[str, ...] = (
    "字段缺失",
    "字段不一致",
    "编号不一致",
    "错别字",
    "语句不通",
    "逻辑矛盾",
    "格式异常",
    "页眉页脚异常",
    "页码异常",
    "章节缺失",
    "章节序号异常",
    "内容不连续",
    "其他",
)

# 报告文档内容格式审核维度的固定 label（与 format_audit_node.CONTENT_AUDIT_LABEL 保持一致）
CONTENT_AUDIT_LABEL: str = "报告文档内容格式审核"

_KIND_SET = set(KIND_ORDER)

# 报告文档内容格式审核（rptContentAudit）对外展示的审核项清单（固定顺序）。
# 该维度不判定「字段不一致」「编号不一致」（分别属数据一致性、报告编号维度），故裁掉这两类：
# 兜底时归入「其他」，保证 reviewContent 只出现下列 11 类之一。
CONTENT_KIND_ORDER: Tuple[str, ...] = (
    "字段缺失",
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

# reviewValue 关键字 → 审核项（按顺序匹配，命中即止；顺序即优先级）
_KEYWORD_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("页眉页脚异常", ("页眉", "页脚")),
    ("页码异常", ("页码",)),
    ("章节序号异常", ("章节序号", "序号")),
    ("章节缺失", ("章节缺", "缺章节")),
    ("内容不连续", ("不连续", "续表", "截断")),
    ("编号不一致", ("编号不一致", "编号错误", "编号不同")),
    ("错别字", ("错别字", "错字", "别字", "同音", "形近", "多字", "漏字")),
    ("语句不通", ("语句", "语病", "不通顺", "赘余", "口语化", "歧义")),
    ("逻辑矛盾", ("逻辑", "矛盾")),
    ("字段不一致", ("字段不一致", "字段不同", "前后不同", "取值不同")),
    ("字段缺失", ("字段缺失", "缺失", "未填写", "空白", "空缺")),
    ("格式异常", ("格式", "排版", "字体", "字号", "行距", "乱码", "标点", "括号", "换行")),
)

_MAX_LISTED = 3
_MAX_SUMMARY_LEN = 200
_PENDING_MARKERS = (
    "待确认",
    "需确认",
    "无法判定",
    "无法确认",
    "无法比对",
    "未比对",
    "未执行",
    "未审核",
    "跳过",
    "待人工",
    "部分一致",
)


def _item_state(item: Dict[str, Any]) -> str:
    """条目状态：fail（不通过/不一致）/ pending（待确认）/ pass（通过）"""
    raw = str(item.get("match") or "").strip()
    if any(marker in raw for marker in _PENDING_MARKERS):
        return "pending"
    if item_is_fail(item):
        return "fail"
    return "pass"


def _resolve_kind(item: Dict[str, Any]) -> str:
    """把一条问题条目归到某个审核项"""
    review_value = str(item.get("type") or "").strip()
    if review_value in _KIND_SET:
        return review_value
    for kind, keywords in _KEYWORD_RULES:
        if any(keyword in review_value for keyword in keywords):
            return kind
    summary = str(item.get("summary") or "").strip()
    if summary:
        for kind, keywords in _KEYWORD_RULES:
            if any(keyword in summary for keyword in keywords):
                return kind
    return "其他"


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


def _build_summary(summaries: List[str]) -> str:
    """把同一审核项下的多处问题合并成一句（最多列 3 处）"""
    uniq: List[str] = []
    for raw in summaries:
        text = _clean(raw)
        if text and text not in uniq:
            uniq.append(text)
    if not uniq:
        return "存在该类问题（未提供具体说明）"
    head = "；".join(uniq[:_MAX_LISTED])
    if len(uniq) > _MAX_LISTED:
        head = f"{head} 等"
    prefix = f"共{len(uniq)}处：" if len(uniq) > 1 else ""
    return f"{prefix}{head}"[:_MAX_SUMMARY_LEN]


def _build_detail_value(hits: List[Dict[str, Any]], kind: str = "") -> str:
    """把同一审核项下的**全部**问题按「定位：表现」逐条列出（不省略、不截断、仅去重重复文本）

    定位缺失（空值/内部占位）、与审核项同名、或表述本身已以定位开头时不展示定位前缀：
    占位词「未命名审核项」只用于内部判重，不能当作审核内容展示；模型常写
    `field="职业资格表"` + `summary="职业资格表中…岗位字段为空"`，避免「表名：表名中…」重复。
    """
    parts: List[str] = []
    kind_text: str = _clean(kind)
    for hit in hits:
        desc: str = _clean(hit.get("summary") or "")
        field: str = _clean(display_field(hit.get("field")))
        if field and kind_text and field == kind_text:
            field = ""
        if field and desc and desc.startswith(field):
            field = ""
        if field and desc:
            text: str = f"{field}：{desc}"
        else:
            text = field or desc
        if text and text not in parts:
            parts.append(text)
    if not parts:
        return "存在该类问题（未提供具体说明）"
    return "；".join(parts)


def _build_detail_summary(kind: str, hits: List[Dict[str, Any]], kind_state: str = "不通过") -> str:
    """该审核项的结论说明（问题处数 + 处置要求）

    - 不通过：发现 N 处，需修订后复核
    - 待确认：该项数据缺失/无法判断，需人工确认（不计入问题处数）
    """
    places: int = sum(max(1, int(hit.get("places", 1) or 1)) for hit in hits)
    if kind_state == "待确认":
        return f"{places} 处{kind}无法判定（数据缺失/无法比对），需人工确认"
    return f"发现 {places} 处{kind}，需修订后复核"


_PLACES_IN_SUMMARY_RE = re.compile(r"(?:发现|共|存在)\s*(\d+)\s*处")


def _hit_places(item: Dict[str, Any]) -> int:
    """条目代表的问题处数：优先 occurrences/count，其次从 summary 的「发现 N 处」提取"""
    for key in ("occurrences", "count"):
        value = item.get(key)
        if isinstance(value, int) and value > 0:
            return value
    text: str = str(item.get("summary") or "")
    matched = _PLACES_IN_SUMMARY_RE.search(text)
    if matched is not None:
        try:
            return max(1, int(matched.group(1)))
        except (TypeError, ValueError):
            return 1
    return 1


def group_audit_kinds(
    payload: Any,
    label: str,
    kinds: Tuple[str, ...] = KIND_ORDER,
    value_style: str = "count",
) -> Dict[str, Any]:
    """把审核条目按审核项归并为固定条数的明细

    Args:
        payload: 审核原始结果（dict，或含 details / non_compliant_items 的对象）
        label: 输出 label，如「报告文档内容格式审核」
        kinds: 审核项清单（顺序即 details 顺序）；默认 13 类，内容格式审核传 11 类子集
        value_style:
            - "count"（默认）：reviewValue="未发现"/"发现 N 处"，summary=最多列 3 处明细；
              未命中的审核项也输出一行（固定条数，前端表格直出）
            - "detail"：reviewValue=该审核项下**全部**问题明细（"定位：表现"，不省略），
              summary=结论说明；**只输出命中的审核项**（未命中不占行）
            - "detail_all"：明细口径同 "detail"，但**未命中的审核项也占一行**
              （reviewValue="未发现"/subStatus="通过"）；status/subStatus 为三态
              （通过/不通过/待确认），上游未执行时整表输出待确认

    Returns:
        {"label": ..., "status": 通过/不通过/待确认, "details": [...]}
    """
    kind_order: Tuple[str, ...] = tuple(kinds) if kinds else KIND_ORDER
    kind_set: set = set(kind_order)
    detail_mode: bool = value_style in ("detail", "detail_all")
    all_mode: bool = value_style == "detail_all"
    # 「含 status 键的空串」是有效性短路的「未执行」空结论：
    # 非 detail_all 原样透出（由汇总层显示为待确认）；detail_all 需固定列出全部审核项，
    # 逐行输出「待确认」，避免未执行被误读为通过。
    unexecuted: bool = (
        isinstance(payload, dict)
        and "status" in payload
        and not str(payload.get("status", "") or "").strip()
    )
    if unexecuted and not all_mode:
        return {"label": label, "status": "待确认", "details": [], "reason": "该维度未执行（报告无效或跳过）"}
    items = read_items(payload)
    buckets: Dict[str, List[Dict[str, str]]] = {kind: [] for kind in kind_order}
    for item in items:
        state = _item_state(item)
        if state == "pass":
            continue
        kind: str = _resolve_kind(item)
        if kind not in kind_set:
            kind = "其他" if "其他" in kind_set else kind_order[-1]
        buckets[kind].append(
            {
                "state": state,
                "summary": str(item.get("summary") or ""),
                "field": str(item.get("field") or ""),
                "places": _hit_places(item),
            }
        )

    details: List[Dict[str, Any]] = []
    kind_states: List[str] = []
    index = 0
    for kind in kind_order:
        hits = buckets[kind]
        if not hits:
            if detail_mode and not all_mode:
                continue
            index += 1
            if unexecuted:
                details.append(
                    {
                        "index": index,
                        "reviewContent": kind,
                        "reviewValue": "未审核",
                        "subStatus": "待确认",
                        "summary": "该维度未执行（报告无效或跳过），需人工确认",
                    }
                )
                kind_states.append("待确认")
            else:
                details.append(
                    {
                        "index": index,
                        "reviewContent": kind,
                        "reviewValue": "未发现",
                        "subStatus": "通过",
                        "summary": "未发现该类问题",
                    }
                )
                kind_states.append("通过")
            continue
        index += 1
        # 三态：有 fail → 不通过；仅有待确认 → 待确认
        if any(hit["state"] == "fail" for hit in hits):
            kind_state = "不通过"
        elif any(hit["state"] == "pending" for hit in hits):
            kind_state = "待确认"
        else:
            kind_state = "通过"
        details.append(
            {
                "index": index,
                "reviewContent": kind,
                "reviewValue": _build_detail_value(hits, kind)
                if detail_mode
                else f"发现 {sum(max(1, int(hit.get('places', 1) or 1)) for hit in hits)} 处",
                "subStatus": kind_state,
                "summary": _build_detail_summary(kind, hits, kind_state)
                if detail_mode
                else _build_summary([hit["summary"] for hit in hits]),
            }
        )
        kind_states.append(kind_state)

    status: str = "通过"
    if any(state == "不通过" for state in kind_states):
        status = "不通过"
    elif any(state == "待确认" for state in kind_states):
        status = "待确认"

    source_status = ""
    if isinstance(payload, dict):
        source_status = str(payload.get("status") or "").strip()
    if "不通过" in source_status:
        status = "不通过"
    elif source_status and not items:
        # 上游给出通过/待确认但无明细：以更差者为准，不臆造通过
        if "待确认" in source_status:
            status = "待确认"
    elif not source_status and not items and not all_mode:
        # 上游未产出结论（如维度未执行）：不臆造通过，按待确认
        status = "待确认"

    return {"label": label, "status": status, "details": details}


def build_content_audit_payload(
    items: Any,
    status: str = "",
    label: str = CONTENT_AUDIT_LABEL,
) -> Dict[str, Any]:
    """报告文档内容格式审核（rptContentAudit）出口：把逐处问题按 11 类审核项归并

    对外契约：
        - reviewContent：审核项，11 类枚举之一（CONTENT_KIND_ORDER），**固定 11 行全量列出**；
        - reviewValue：该审核项下的**全部**具体审核结果，逐条「定位：表现」用「；」连接，
          不省略、不截断（仅去掉完全重复的文本）；未命中 → 「未发现」；
        - subStatus：命中且有不通过 → 不通过；仅有待确认 → 待确认；未命中 → 通过；
          维度未执行 → 待确认；
        - summary：不通过 → 「发现 N 处{审核项}，需修订后复核」；待确认 → 「N 处…无法判定，需人工确认」；
          未命中 → 「未发现该类问题」；未执行 → 「该维度未执行…需人工确认」；
        - 顶层 status 为三态：不通过 > 待确认 > 通过。

    Args:
        items: 归并前的逐处问题列表（保留原始 match 语义）
        status: 上游结论（通过/不通过/待确认；空串表示未执行，按待确认输出）
        label: 输出 label

    Returns:
        {"label": ..., "status": 通过/不通过/待确认, "details": [...11 行...]}
    """
    raw_items: List[Any] = list(items) if isinstance(items, (list, tuple)) else []
    return group_audit_kinds(
        {"details": raw_items, "status": str(status or "").strip()},
        label,
        kinds=CONTENT_KIND_ORDER,
        value_style="detail_all",
    )
