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

from graphs.nodes._issue_merge_helper import merge_language_items, normalize_page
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
                "summary": f"{head}（同类问题共 {len(group)} 处{page_hint}）",
                "type": type_name,
                "page": f"{starts[0]}-{ends[-1]}" if starts and ends else "",
                "pages": f"{starts[0]}-{ends[-1]}" if starts and ends else "",
                "scope": "format",
                "match": "不通过",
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


def _is_duplication_item(item: Dict[str, Any]) -> bool:
    """判断是否为「内容重复」类问题"""
    summary = str(item.get("summary", "") or "")
    if "重复" not in summary:
        return False
    return any(keyword in summary for keyword in _DUPLICATION_KEYWORDS)


def _merge_duplication(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把各分片各报一次的「内容重复」问题合并成一条，摘要保留页范围、出现次数与示例"""
    duplicated: List[Dict[str, Any]] = []
    others: List[Dict[str, Any]] = []
    for item in items:
        if _is_duplication_item(item):
            duplicated.append(item)
        else:
            others.append(item)

    if not duplicated:
        return others
    if len(duplicated) == 1:
        return duplicated + others

    bounds = [_page_bounds(item) for item in duplicated]
    starts = sorted({start for start, _ in bounds if start < 10 ** 6})
    ends = sorted({end for _, end in bounds if end < 10 ** 6})
    page_numbers: List[str] = []
    for item in duplicated:
        page_text = str(item.get("page", "") or item.get("pages", "") or "").strip()
        if page_text and page_text not in page_numbers:
            page_numbers.append(page_text)
    page_hint = "、".join(page_numbers[:MAX_PAGES_IN_SUMMARY])
    if len(page_numbers) > MAX_PAGES_IN_SUMMARY:
        page_hint += " 等"

    head = str(duplicated[0].get("summary", "") or "").strip()
    merged_item: Dict[str, Any] = {
        "field": "检测过程记录重复",
        "summary": (
            f"全文存在大面积内容重复：共 {len(duplicated)} 处（涉及第 {page_hint} 页），"
            f"属复制粘贴导致的成片重复，需逐条核对并重写。示例：{head}"
        ),
        "type": "其他",
        "page": f"{starts[0]}-{ends[-1]}" if starts and ends else (page_numbers[0] if page_numbers else ""),
        "pages": f"{starts[0]}-{ends[-1]}" if starts and ends else "",
        "scope": "context",
        "match": "不通过",
    }
    return [merged_item] + others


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
        items.append(
            {
                "chunk_id": int(raw.get("chunk_id", 0) or 0),
                "pages": str(raw.get("pages", "") or ""),
                "page": str(raw.get("page", "") or ""),
                "field": str(raw.get("field", "") or "").strip() or "未命名审核项",
                "summary": summary,
                "type": str(raw.get("type", "") or "").strip() or "其他",
                "scope": str(raw.get("scope", "") or "").strip() or "format",
                "match": "不通过",
            }
        )

    # 页码归一：「第 N 页」若写在 field / summary 中，回填到 page / pages，修复排序与聚合
    items = [normalize_page(item) for item in items]
    deduped = _dedupe(items)
    merged = _merge_systematic(deduped)
    merged = _merge_duplication(merged)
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
