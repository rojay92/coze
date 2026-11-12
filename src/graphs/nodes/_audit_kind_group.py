"""报告基础信息审核（rptContextAudit）明细按「审核项」归并。

背景：
    报告基础信息审核 = 报告上下文一致性审核（context_audit_node）
    + 报告文档内容格式审核（format_audit_node），两路都只输出「问题项」。
    对外契约要求 details 按「审核项（问题类型）」展示：每个审核项固定 1 条，
    不论是否通过都要列出；同一审核项下的多处问题合并到该条 summary 内
    （例如多处错别字只占「错别字」1 条）。

约定（本模块对外唯一入口 group_audit_kinds）：
    - details 固定 13 条，顺序见 KIND_ORDER，index 从 1 连续；
    - 未命中的审核项：reviewValue="未发现"、subStatus="通过"、summary="未发现该类问题"；
    - 命中的审核项：reviewValue="发现 N 处"、subStatus="不通过"（含待确认项时可为"待确认"），
      summary 写「共N处：位置+表现；…」（最多列 3 处，其余以「等」收尾）；
    - 顶层 status：存在不通过 → 不通过；仅待确认 → 待确认；否则通过。
"""

from typing import Any, Dict, List, Tuple

from graphs.nodes._audit_item_schema import item_is_fail, read_items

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

_KIND_SET = set(KIND_ORDER)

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
_PENDING_MARKERS = ("待确认", "需确认", "无法判定", "待人工")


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


def group_audit_kinds(payload: Any, label: str) -> Dict[str, Any]:
    """把审核条目按审核项归并为固定 13 条明细（不论是否通过都输出）

    Args:
        payload: 报告基础信息审核原始结果（dict，或含 details / non_compliant_items 的对象）
        label: 输出 label，如「报告基础信息审核」

    Returns:
        {"label": ..., "status": 通过/不通过/待确认, "details": [13 条]}
    """
    # 「含 status 键的空串」是有效性短路的「未执行」空结论，原样透出不参与归并
    if isinstance(payload, dict) and "status" in payload and not str(payload.get("status", "") or "").strip():
        return {"label": label, "status": "", "details": []}
    items = read_items(payload)
    buckets: Dict[str, List[Dict[str, str]]] = {kind: [] for kind in KIND_ORDER}
    for item in items:
        state = _item_state(item)
        if state == "pass":
            continue
        buckets[_resolve_kind(item)].append(
            {"state": state, "summary": str(item.get("summary") or "")}
        )

    details: List[Dict[str, Any]] = []
    status = "通过"
    for index, kind in enumerate(KIND_ORDER, 1):
        hits = buckets[kind]
        if not hits:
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
        kind_state = "不通过" if any(hit["state"] == "fail" for hit in hits) else "待确认"
        details.append(
            {
                "index": index,
                "reviewContent": kind,
                "reviewValue": f"发现 {len(hits)} 处",
                "subStatus": kind_state,
                "summary": _build_summary([hit["summary"] for hit in hits]),
            }
        )
        if kind_state == "不通过":
            status = "不通过"
        elif status == "通过":
            status = "待确认"

    source_status = ""
    if isinstance(payload, dict):
        source_status = str(payload.get("status") or "").strip()
    if "不通过" in source_status:
        status = "不通过"
    elif not source_status and not items:
        # 上游未产出结论（如维度未执行）：不臆造通过
        status = ""

    return {"label": label, "status": status, "details": details}
