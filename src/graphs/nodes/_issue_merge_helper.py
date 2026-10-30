"""审核问题合并工具：语言类问题（错别字）按类型聚合 + 页码归一

分片扫描按「处」上报问题，而错别字天然是「一类问题、多处出现」。
本模块提供两个能力：

1. `normalize_page()`：把写在 field / summary 里的「第 N 页」归一到 `page` / `pages`，
   修复下游 `_page_bounds()` 解析不到页码导致的排序错乱；
2. `merge_language_items()`：把同一语言类问题（默认「错别字」）按 `type + scope`
   聚合为一条，摘要列出各处（错字→正字 + 页码），`occurrences` 记录处数，
   `details` 保留逐处明细，便于人工复核。
"""
import re
from typing import Any, Dict, List, Tuple

# 需要按「类」聚合的语言类问题类型
LANG_MERGE_TYPES: Tuple[str, ...] = ("错别字",)
# 聚合后 field 的展示名
LANG_FIELD_LABELS: Dict[str, str] = {"错别字": "错别字"}
# 摘要中最多列出的处数
MAX_DETAILS_IN_SUMMARY = 10

_PAGE_IN_TEXT_RE = re.compile(r"第\s*(\d{1,4})\s*页")
_QUOTED_RE = re.compile(
    r"“([^”]{1,20})”|「([^」]{1,20})」|『([^』]{1,20})』|‘([^’]{1,20})’|\"([^\"]{1,20})\""
)
_PAIR_MARKERS: Tuple[str, ...] = ("应改为", "应更正为", "应写作", "应为", "改成", "当作", "→", "->")


def _first_page(text: str) -> str:
    """从文本中提取「第 N 页」的页码，取第一个"""
    match = _PAGE_IN_TEXT_RE.search(text)
    return match.group(1) if match else ""


def normalize_page(item: Dict[str, Any]) -> Dict[str, Any]:
    """补齐 page / pages：优先已有值，其次 field 中的页码，最后 summary 中的页码"""
    page = str(item.get("page", "") or "").strip()
    pages = str(item.get("pages", "") or "").strip()
    if not page:
        page = _first_page(str(item.get("field", "") or "")) or _first_page(str(item.get("summary", "") or ""))
    if not page and pages:
        page = pages
    if not pages and page:
        pages = page
    item["page"] = page
    item["pages"] = pages
    return item


def _quoted_tokens(text: str) -> List[str]:
    """提取文本中被引号包裹的片段（支持 “”／「」／『』／‘’／""）"""
    tokens: List[str] = []
    for match in _QUOTED_RE.finditer(text):
        token = (match.group(1) or match.group(2) or match.group(3) or match.group(4) or match.group(5) or "").strip()
        if token:
            tokens.append(token)
    return tokens


def typo_pair(summary: str) -> Tuple[str, str]:
    """从错别字描述中解析 (错字, 正字)，解析失败返回 ("", "")

    兼容三种常见写法：
    - “框加结构”中“框加结构”应为“框架结构”
    - “异意”应为“异议”
    - 错字「异意」应改为「异议」
    """
    for marker in _PAIR_MARKERS:
        if marker not in summary:
            continue
        left, _, right = summary.partition(marker)
        wrong_tokens = _quoted_tokens(left)
        right_tokens = _quoted_tokens(right)
        if wrong_tokens and right_tokens:
            return wrong_tokens[-1], right_tokens[0]
    return "", ""


def _detail_of(item: Dict[str, Any]) -> Dict[str, Any]:
    """构造逐处明细：页码 + 错字 + 正字 + 原始描述"""
    summary = str(item.get("summary", "") or "").strip()
    wrong, right = typo_pair(summary)
    return {
        "page": str(item.get("page", "") or "").strip(),
        "wrong": wrong,
        "right": right,
        "summary": summary,
    }


def _page_span(page_numbers: List[int], fallback: List[str]) -> str:
    """构造页码范围文本：可解析数字时用 min-max，否则退回首个原始页码"""
    if not page_numbers:
        return fallback[0] if fallback else ""
    if len(page_numbers) == 1:
        return str(page_numbers[0])
    return f"{page_numbers[0]}-{page_numbers[-1]}"


def merge_language_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把语言类问题（错别字）按 type + scope 聚合为一条

    - 单条时保留原条目，仅补充 occurrences / details / page；
    - 多条时摘要形如「全文发现 4 处错别字：框加结构→框架结构（第8页）、…」；
    - scope 参与分组，避免把「文档格式」与「上下文一致性」两侧问题混成一条。
    """
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    others: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        if type_name in LANG_MERGE_TYPES:
            scope = str(item.get("scope", "") or "format").strip() or "format"
            grouped.setdefault((type_name, scope), []).append(item)
        else:
            others.append(item)

    merged: List[Dict[str, Any]] = []
    for (type_name, scope), group in grouped.items():
        normalized: List[Dict[str, Any]] = [normalize_page(dict(item)) for item in group]
        if len(normalized) == 1:
            single = normalized[0]
            single["occurrences"] = 1
            single["count"] = 1
            single["details"] = [_detail_of(single)]
            merged.append(single)
            continue

        details: List[Dict[str, Any]] = [_detail_of(item) for item in normalized]
        # 同一处问题可能同时由模型与确定性规则给出，按「原文→应为」去重，避免重复计数
        deduped: List[Dict[str, Any]] = []
        for detail in details:
            wrong_text = str(detail.get("wrong", "") or "").strip()
            right_text = str(detail.get("right", "") or "").strip()
            key = f"{wrong_text}|{right_text}" if (wrong_text or right_text) else str(detail.get("summary", "")).strip()
            if not key:
                continue
            replaced = False
            for index, kept in enumerate(deduped):
                kept_wrong = str(kept.get("wrong", "") or "").strip()
                kept_right = str(kept.get("right", "") or "").strip()
                if key == f"{kept_wrong}|{kept_right}":
                    replaced = True
                    if len(wrong_text) + len(right_text) > len(kept_wrong) + len(kept_right):
                        deduped[index] = detail
                    break
                # 「混泥土→混凝土」与「混泥土强度→混凝土强度」属于同一处，保留描述更完整者
                if wrong_text and right_text and kept_wrong and kept_right:
                    wrong_overlap = wrong_text in kept_wrong or kept_wrong in wrong_text
                    right_overlap = right_text in kept_right or kept_right in right_text
                    if wrong_overlap and right_overlap:
                        replaced = True
                        if len(wrong_text) + len(right_text) > len(kept_wrong) + len(kept_right):
                            deduped[index] = detail
                        break
            if not replaced:
                deduped.append(detail)
        if deduped:
            details = deduped
        raw_pages: List[str] = [str(item.get("page", "") or "").strip() for item in normalized]
        page_numbers: List[int] = sorted({int(page) for page in raw_pages if page.isdigit()})
        pieces: List[str] = []
        for detail in details[:MAX_DETAILS_IN_SUMMARY]:
            wrong = str(detail.get("wrong", "") or "")
            right = str(detail.get("right", "") or "")
            piece = f"{wrong}→{right}" if wrong and right else str(detail.get("summary", ""))
            page_text = str(detail.get("page", "") or "")
            if page_text:
                piece = f"{piece}（第{page_text}页）"
            pieces.append(piece)
        summary = f"全文发现 {len(details)} 处{type_name}：" + "、".join(pieces)
        if len(details) > MAX_DETAILS_IN_SUMMARY:
            summary += f" 等 {len(details)} 处"
        span = _page_span(page_numbers, [page for page in raw_pages if page])
        merged.append(
            {
                "field": LANG_FIELD_LABELS.get(type_name, type_name),
                "match": "不通过",
                "summary": summary,
                "type": type_name,
                "page": span,
                "pages": span,
                "scope": scope,
                "occurrences": len(details),
                "count": len(details),
                "details": details,
            }
        )
    return merged + others


# 审核结果对外字段：页码、处数、明细等辅助信息统一写进 summary，不再单列字段
AUDIT_ITEM_FIELDS: Tuple[str, ...] = ("aNo", "field", "type", "match", "summary")
_PAGE_REF_IN_SUMMARY_RE = re.compile(r"第\s*\d{1,4}\s*页|\d{1,4}\s*[-–~—]\s*\d{1,4}\s*页")


def slim_audit_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """裁剪审核条目字段，仅保留 aNo/field/type/match/summary

    - 页码（page/pages）若未出现在 summary 中，追加「（第X页）」后输出；
    - scope/occurrences/count/details 等辅助字段一律丢弃，页码与明细已在 summary 里体现。
    """
    slim: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        summary = str(raw.get("summary", "") or "").strip()
        page = str(raw.get("page", "") or "").strip() or str(raw.get("pages", "") or "").strip()
        if page and not _PAGE_REF_IN_SUMMARY_RE.search(summary):
            summary = f"{summary}（第{page}页）" if summary else f"第{page}页内容异常"
        slim.append(
            {
                "aNo": len(slim) + 1,
                "field": str(raw.get("field", "") or "").strip(),
                "type": str(raw.get("type", "") or "").strip() or "其他",
                "match": str(raw.get("match", "") or "").strip() or "不通过",
                "summary": summary,
            }
        )
    return slim
