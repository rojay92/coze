"""审核节点：问题融合裁决（去重、同类合并、按页排序）

分片扫描会按片输出问题，同一类系统性问题（页码、页眉页脚）可能被多个分片各报一次。
本节点在进入审核结论前统一收口：
1. 归一 match / 页码（「第 N 页」从 field/summary 归一到 page/pages）；
2. 按 field + type + summary 去重；
3. 页码 / 页眉页脚类问题合并为一条，摘要中保留涉及页范围；
4. 错别字等语言类问题按「类」聚合为一条，`details` 保留逐处明细；
5. 按起始页排序，保证输出稳定、可供下游直接展示。
"""
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._issue_merge_helper import (
    LANG_MERGE_TYPES,
    merge_language_items,
    normalize_page,
    page_ref_text,
)
from graphs.nodes._audit_item_schema import UNNAMED_FIELD, display_field
from graphs.state import IssueReduceInput, IssueReduceOutput

logger = logging.getLogger(__name__)

# 需要按类别合并的系统性问题类型
MERGE_TYPES = ("页码异常", "页眉页脚异常")
# 页码解析（支持 "12" / "12-15" / "12~15" / "第12页"）
_PAGE_RANGE_RE = re.compile(r"(\d{1,4})\s*[-~—至]\s*(\d{1,4})")
_PAGE_SINGLE_RE = re.compile(r"(\d{1,4})")


def _norm_text(value: Any) -> str:
    """归一化文本用于去重：去空白与常见标点、转小写"""
    raw = str(value or "")
    return re.sub(r"[\s，。；：、（）()《》【】\[\]\"'“”‘’,.:;!?\-_/]+", "", raw).lower()


def _page_bounds(item: Dict[str, Any]) -> Tuple[int, int]:
    """解析问题的页范围，无法解析时返回 (10**6, 10**6) 排到末尾"""
    text = f"{item.get('page', '')} {item.get('pages', '')} {item.get('summary', '')}"
    match = _PAGE_RANGE_RE.search(text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        return (min(start, end), max(start, end))
    match = _PAGE_SINGLE_RE.search(str(item.get("page", "") or ""))
    if match:
        value = int(match.group(1))
        return (value, value)
    match = _PAGE_SINGLE_RE.search(str(item.get("pages", "") or ""))
    if match:
        value = int(match.group(1))
        return (value, value)
    return (10 ** 6, 10 ** 6)


def _dedupe(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 field + type + summary 归一化去重"""
    seen: set = set()
    result: List[Dict[str, Any]] = []
    for item in items:
        summary = str(item.get("summary", "") or "").strip()
        if not summary:
            continue
        key = (
            _norm_text(item.get("field", "")),
            _norm_text(item.get("type", "")),
            _norm_text(summary),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


_COUNT_PREFIX_RE = re.compile(r"^共\s*\d+\s*处\s*[:：]\s*")
_SYS_MERGE_SUFFIX_RE = re.compile(r"（同类问题共\s*\d+\s*处[^）]*）\s*$")


def _strip_merge_decorations(text: str) -> str:
    """去掉模型或上一轮合并自带的“共 N 处：”前缀与“（同类问题共 N 处）”后缀，避免二次包装"""
    out = _COUNT_PREFIX_RE.sub("", str(text or "").strip())
    out = _SYS_MERGE_SUFFIX_RE.sub("", out)
    return out.strip() or str(text or "").strip()


def _merge_systematic(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """页码 / 页眉页脚类问题按类型合并为一条，摘要保留涉及页范围与出现次数"""
    grouped: Dict[str, List[Dict[str, Any]]] = {name: [] for name in MERGE_TYPES}
    others: List[Dict[str, Any]] = []
    for item in items:
        type_name = str(item.get("type", "") or "").strip()
        if type_name in grouped:
            grouped[type_name].append(item)
        else:
            others.append(item)

    merged: List[Dict[str, Any]] = []
    for type_name, group in grouped.items():
        if not group:
            continue
        if len(group) == 1:
            merged.append(group[0])
            continue
        bounds = [_page_bounds(item) for item in group]
        starts = sorted({start for start, _ in bounds if start < 10 ** 6})
        ends = sorted({end for _, end in bounds if end < 10 ** 6})
        head = str(group[0].get("summary", "") or "").strip()
        if starts and ends:
            page_hint = f"，涉及第 {starts[0]}-{ends[-1]} 页"
        else:
            page_hint = ""
        merged.append(
            {
                "field": "页码" if type_name == "页码异常" else "页眉页脚",
                "summary": f"{_strip_merge_decorations(head)}（同类问题共 {len(group)} 处{page_hint}）",
                "type": type_name,
                "page": f"{starts[0]}-{ends[-1]}" if starts and ends else "",
                "pages": f"{starts[0]}-{ends[-1]}" if starts and ends else "",
                "scope": "format",
                "match": "不通过",
                "count": len(group),
            }
        )
    return merged + others


# 「内容重复」类问题的关键词：这类问题天然是全文级的，分片会各报一次，必须合并成一条
_DUPLICATION_KEYWORDS = (
    "完全重复",
    "内容重复",
    "重复内容",
    "大量重复",
    "高度重复",
    "重复出现",
    "多次重复",
    "重复记录",
    "内容完全一致",
    "表述完全重复",
    "同源重复",
)
# 合并后摘要里最多列出的页码个数
MAX_PAGES_IN_SUMMARY = 8
# 这些类型的「重复」是各自维度的独立问题（页码重号、编号重号等），不并入「内容重复」
_DUP_EXCLUDE_TYPES = ("页码异常", "页眉页脚异常", "编号不一致", "章节序号异常", "字段缺失")


def _is_duplication_item(item: Dict[str, Any]) -> bool:
    """判断是否为「内容重复」类问题

    - 带 dup_key 的规则条目：直接认定（规则是重复判定的单一 owner）；
    - 模型条目：要求 field 或 summary 明确指向内容重复，且不属于页码/编号等独立维度。
    """
    if _dup_group_keys(item):
        return True
    summary = str(item.get("summary", "") or "")
    if "重复" not in summary:
        return False
    type_name = str(item.get("type", "") or "").strip()
    if type_name in _DUP_EXCLUDE_TYPES:
        return False
    field_text = str(item.get("field", "") or "")
    if "重复" in field_text:
        return True
    return any(keyword in summary for keyword in _DUPLICATION_KEYWORDS)


def _dup_group_keys(item: Dict[str, Any]) -> List[str]:
    """取出条目携带的重复组指纹（跨分片用于判定是否同一组重复）"""
    raw = item.get("dup_key")
    if isinstance(raw, list):
        return [str(key) for key in raw if str(key)]
    return []


def _merge_duplication(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把各分片各报一次的「内容重复」问题合并成一条

    口径（与规则侧单一 owner 对齐）：
    1. 带 `dup_key` 的规则条目：按组指纹跨分片去重，组数即「处数」；
    2. 无 `dup_key` 的模型条目：不计处数、一律降级为「待确认（未核实）」；
    3. 只有拿到逐字重复（verbatim）证据才判「不通过」，弱证据与无证据一律「待确认」。
    """
    rule_items: List[Tuple[Dict[str, Any], List[str]]] = []
    model_items: List[Dict[str, Any]] = []
    others: List[Dict[str, Any]] = []
    for item in items:
        if not _is_duplication_item(item):
            others.append(item)
            continue
        keys = _dup_group_keys(item)
        if keys:
            rule_items.append((item, keys))
        else:
            model_items.append(item)

    if not rule_items and not model_items:
        return others

    unique_keys: List[str] = []
    evidences: List[str] = []
    pages: List[int] = []
    samples: List[List[str]] = []
    group_sizes: List[int] = []
    details: List[Dict[str, Any]] = []
    for item, keys in rule_items:
        for key in keys:
            if key not in unique_keys:
                unique_keys.append(key)
        evidence = str(item.get("dup_evidence", "") or "").strip()
        if evidence and evidence not in evidences:
            evidences.append(evidence)
        item_pages = item.get("dup_pages")
        if isinstance(item_pages, list):
            for page in item_pages:
                if isinstance(page, int) and page > 0 and page not in pages:
                    pages.append(page)
        item_samples = item.get("dup_samples")
        if isinstance(item_samples, list):
            for sample in item_samples:
                if isinstance(sample, list) and sample:
                    samples.append([str(text) for text in sample[:2]])
        item_sizes = item.get("dup_group_size")
        if isinstance(item_sizes, list):
            for size in item_sizes:
                if isinstance(size, int) and size > 0:
                    group_sizes.append(size)
        details.append(
            {
                "chunk_id": int(item.get("chunk_id", 0) or 0),
                "pages": str(item.get("pages", "") or ""),
                "evidence": evidence,
                "group_size": item_sizes if isinstance(item_sizes, list) else [],
                "keys": keys,
            }
        )

    # 证据分级：只有逐字重复才判「不通过」；仅空格/标点差异属弱证据，降为「待确认」交人工判定
    verbatim_evidenced: bool = "verbatim" in evidences
    data_evidenced: bool = "data" in evidences
    if verbatim_evidenced:
        evidence_text = "其中含逐字重复"
    elif data_evidenced:
        evidence_text = "仅空格/标点存在差异、数值与文字一致（弱证据，需人工确认是否为跨页续表/版式重复）"
    else:
        evidence_text = "未提供逐条并列证据，需人工核对"

    result: List[Dict[str, Any]] = []
    if unique_keys:
        page_numbers: List[int] = sorted({page for page in pages})
        page_hint = "、".join(str(page) for page in page_numbers[:MAX_PAGES_IN_SUMMARY])
        if len(page_numbers) > MAX_PAGES_IN_SUMMARY:
            page_hint += " 等"
        if not page_hint:
            page_hint = "未定位"
        summary = (
            f"全文检出 {len(unique_keys)} 组内容重复（涉及第 {page_hint} 页），{evidence_text}"
        )
        if samples:
            first = samples[0]
            sample_a = first[0] if first else ""
            sample_b = first[1] if len(first) > 1 else sample_a
            summary += f"。A：{sample_a}；B：{sample_b}"
        span = ""
        if page_numbers:
            span = str(page_numbers[0]) if len(page_numbers) == 1 else f"{page_numbers[0]}-{page_numbers[-1]}"
        result.append(
            {
                "field": "检测过程记录重复",
                "summary": summary,
                "type": "其他",
                "page": span,
                "pages": span,
                "scope": "context",
                "match": "不通过" if verbatim_evidenced else "待确认",
                "source": "rule",
                "dup_key": unique_keys,
                "dup_evidence": ",".join(evidences),
                "dup_pages": page_numbers,
                "dup_group_size": group_sizes,
                "dup_samples": samples,
                "details": details,
            }
        )

    # 模型自报的重复疑点：不计处数，仅作为待人工核实的线索保留
    for item in model_items:
        downgraded: Dict[str, Any] = dict(item)
        downgraded["match"] = "待确认"
        downgraded["source"] = "model"
        downgraded["summary"] = "【模型疑点·未核实】" + str(item.get("summary", "") or "").strip()
        result.append(downgraded)

    return result + others


# 合并后摘要里最多列出的处数
MAX_FIELD_DETAILS_IN_SUMMARY = 5


def _page_bounds_of_item(item: Dict[str, Any]) -> Tuple[int, int]:
    """按「精确页码」解析页范围，解析不到再退回 page/pages/summary 兜底"""
    text = str(item.get("page", "") or "")
    match = _PAGE_RANGE_RE.search(text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        return (min(start, end), max(start, end))
    match = _PAGE_SINGLE_RE.search(text)
    if match:
        page_no = int(match.group(1))
        return (page_no, page_no)
    return _page_bounds(item)


def _merge_by_field(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把「同一字段 + 同一类型」的定位型问题合并为一条

    分片扫描会按「这一片里看到的那一处」上报，同一字段在多个分片/多处出现时会散成多条。
    这里按 `scope + type + field` 聚合，`count` 记处数、`page/pages` 给出页范围、
    `details` 保留逐处（页码 + 描述 + 分片号），便于人工复核定位。
    页码/页眉页脚（系统性问题）、错别字（语言类）、内容重复已有各自合并策略，跳过。
    """
    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    others: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        if type_name in MERGE_TYPES or type_name in LANG_MERGE_TYPES:
            others.append(item)
            continue
        # 已经合并过的条目（带 count/details）或内容重复条目不再二次聚合
        existing_count = item.get("count")
        if isinstance(existing_count, int) and existing_count > 1:
            others.append(item)
            continue
        if "重复" in str(item.get("summary", "") or ""):
            others.append(item)
            continue
        scope = str(item.get("scope", "") or "format").strip() or "format"
        field_text = str(item.get("field", "") or "").strip()
        # 没有字段名的条目内容彼此无关，不能按名字兜底合并
        if not display_field(field_text):
            others.append(item)
            continue
        key = (scope, type_name, _norm_text(field_text))
        grouped.setdefault(key, []).append(item)

    merged: List[Dict[str, Any]] = []
    for (scope, type_name, _field_key), group in grouped.items():
        if len(group) == 1:
            merged.append(group[0])
            continue
        ordered = sorted(group, key=lambda item: (_page_bounds_of_item(item)[0], _page_bounds_of_item(item)[1]))
        details: List[Dict[str, Any]] = []
        pieces: List[str] = []
        for item in ordered:
            page_text = page_ref_text(item.get("page", "")) or page_ref_text(item.get("pages", ""))
            summary_text = str(item.get("summary", "") or "").strip()
            details.append(
                {
                    "page": page_text,
                    "pages": page_ref_text(item.get("pages", "")),
                    "chunk_id": int(item.get("chunk_id", 0) or 0),
                    "summary": summary_text,
                }
            )
            if len(pieces) < MAX_FIELD_DETAILS_IN_SUMMARY:
                piece_text = _strip_merge_decorations(summary_text)
                if not page_text or re.search(r"第\s*\d+\s*页", piece_text):
                    piece = piece_text
                else:
                    piece = f"{piece_text}（第{page_text}页）"
                if piece not in pieces:
                    pieces.append(f"{len(pieces) + 1}) {piece}")
        summary = f"共 {len(details)} 处：" + "；".join(pieces)
        if len(details) > MAX_FIELD_DETAILS_IN_SUMMARY:
            summary += f" 等 {len(details)} 处"
        starts = sorted({start for start, _ in (_page_bounds_of_item(item) for item in ordered) if start < 10 ** 6})
        ends = sorted({end for _, end in (_page_bounds_of_item(item) for item in ordered) if end < 10 ** 6})
        span = f"{starts[0]}-{ends[-1]}" if starts and ends else str(ordered[0].get("page", "") or "")
        merged.append(
            {
                "field": str(ordered[0].get("field", "") or "").strip() or UNNAMED_FIELD,
                "summary": summary,
                "type": type_name,
                "scope": scope,
                "match": "不通过",
                "page": span,
                "pages": span,
                "count": len(details),
                "details": details,
            }
        )
    return merged + others


def issue_reduce_node(state: IssueReduceInput, config: RunnableConfig, runtime: Runtime[Context]) -> IssueReduceOutput:
    """
    title: 问题融合裁决
    desc: 把各分片扫描出的问题统一收口：归一字段与页码、按问题内容去重、把页码与页眉页脚类系统性问题按类型合并为一条（摘要保留涉及页范围与出现次数）、把错别字等语言类问题聚合为一条（details 保留逐处明细）、按起始页排序，输出可被格式审核与上下文一致性审核直接消费的问题清单。
    integrations: 无
    """
    raw_items: List[Dict[str, Any]] = state.chunkIssues if isinstance(state.chunkIssues, list) else []
    items: List[Dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        summary = str(raw.get("summary", "") or "").strip()
        if not summary:
            continue
        raw_match = str(raw.get("match", "") or "").strip()
        match = raw_match if raw_match in ("通过", "不通过", "待确认") else "不通过"
        item: Dict[str, Any] = {
            "chunk_id": int(raw.get("chunk_id", 0) or 0),
            "pages": str(raw.get("pages", "") or ""),
            "page": str(raw.get("page", "") or ""),
            "field": str(raw.get("field", "") or "").strip() or UNNAMED_FIELD,
            "summary": summary,
            "type": str(raw.get("type", "") or "").strip() or "其他",
            "scope": str(raw.get("scope", "") or "").strip() or "format",
            "match": match,
        }
        # 判重证据透传（合并层按 dup_key 跨分片去重、按 evidence 分级）
        raw_keys = raw.get("dup_key")
        if isinstance(raw_keys, list):
            item["dup_key"] = [str(key) for key in raw_keys if str(key).strip()]
        elif isinstance(raw_keys, str) and raw_keys.strip():
            item["dup_key"] = [raw_keys.strip()]
        raw_evidence = raw.get("dup_evidence")
        if isinstance(raw_evidence, str) and raw_evidence.strip():
            item["dup_evidence"] = raw_evidence.strip()
        raw_pages = raw.get("dup_pages")
        if isinstance(raw_pages, list):
            item["dup_pages"] = [page for page in raw_pages if isinstance(page, int) and page > 0]
        raw_sizes = raw.get("dup_group_size")
        if isinstance(raw_sizes, list):
            item["dup_group_size"] = [size for size in raw_sizes if isinstance(size, int)]
        raw_samples = raw.get("dup_samples")
        if isinstance(raw_samples, list):
            item["dup_samples"] = [
                [str(text) for text in sample[:2]]
                for sample in raw_samples
                if isinstance(sample, list) and sample
            ]
        raw_source = raw.get("source")
        if isinstance(raw_source, str) and raw_source.strip():
            item["source"] = raw_source.strip()
        items.append(item)

    # 页码归一：「第 N 页」若写在 field / summary 中，回填到 page / pages，修复排序与聚合
    items = [normalize_page(item) for item in items]
    deduped = _dedupe(items)
    merged = _merge_systematic(deduped)
    merged = _merge_duplication(merged)
    # 同一字段同一类型的定位型问题合并（count 记处数、details 保留逐处页码与分片号）
    merged = _merge_by_field(merged)
    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    merged = merge_language_items(merged)
    merged = [normalize_page(item) for item in merged]
    merged.sort(key=lambda item: (_page_bounds(item)[0], _page_bounds(item)[1]))

    coverage: Dict[str, Any] = dict(state.scanCoverage) if isinstance(state.scanCoverage, dict) else {}
    coverage["scan_issue_count"] = len(merged)
    by_scope: Dict[str, int] = {}
    for item in merged:
        scope = str(item.get("scope", "") or "format")
        by_scope[scope] = by_scope.get(scope, 0) + 1
    coverage["issue_by_scope"] = by_scope

    logger.info(
        "问题融合完成: 原始 %d 条, 去重后 %d 条, 合并后 %d 条（按范围 %s）",
        len(items),
        len(deduped),
        len(merged),
        by_scope,
    )
    return IssueReduceOutput(chunkIssues=merged, scanCoverage=coverage)
