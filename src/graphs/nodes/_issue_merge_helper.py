"""审核问题合并工具：语言类问题（错别字）按类型聚合 + 页码归一

分片扫描按「处」上报问题，而错别字天然是「一类问题、多处出现」。
本模块提供两个能力：

1. `normalize_page()`：把写在 field / summary 里的「第 N 页」归一到 `page` / `pages`，
   修复下游 `_page_bounds()` 解析不到页码导致的排序错乱；
2. `merge_language_items()`：把同一语言类问题（默认「错别字」）按 `type + scope`
   聚合为一条，摘要列出各处（错字→正字 + 页码），`occurrences` 记录处数，
   `details` 保留逐处明细，便于人工复核。
3. 跨类型重复抑制（错别字优先）：同一处文字已按「错别字」上报时，
   `CROSS_TYPE_SUPPRESS_TYPES`（当前为「语句不通」）的条目不再重复保留——
   模型常因文本层抽取顺序错位（如「异议」被抽到句尾）把错字导致的假语病
   单独报一遍，这里统一收敛，并把被抑制的描述写进错别字明细的 `note` 供回溯。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from graphs.nodes._audit_item_schema import display_field

# 需要按「类」聚合的语言类问题类型
LANG_MERGE_TYPES: Tuple[str, ...] = ("错别字",)
# 聚合后 field 的展示名
LANG_FIELD_LABELS: Dict[str, str] = {"错别字": "错别字"}
# 摘要中最多列出的处数（已取消截断：审核结果需逐条列出，不再省略）
MAX_DETAILS_IN_SUMMARY = 0
# 跨类型重复抑制：同一处文字已按「错别字」上报时，这些类型不再重复上报
CROSS_TYPE_SUPPRESS_TYPES: Tuple[str, ...] = ("语句不通",)
# 语病条目引用原文的长度上限：超过则可能是独立语病，不做抑制（防过抑制）
MAX_QUOTED_LEN_FOR_SUPPRESS = 80
# 长引用提取（不截断，用于判断是否整段引用）
_LONG_QUOTE_RE = re.compile(r"“([^”]{1,400})”|「([^」]{1,400})」|『([^』]{1,400})』")

_PAGE_IN_TEXT_RE = re.compile(r"第\s*(\d{1,4})\s*页")
_QUOTED_RE = re.compile(
    r"“([^”]{1,20})”|「([^」]{1,20})」|『([^』]{1,20})』|‘([^’]{1,20})’|\"([^\"]{1,20})\""
)
_PAIR_MARKERS: Tuple[str, ...] = ("应改为", "应更正为", "应写作", "应为", "改成", "当作", "→", "->")


def _first_page(text: str) -> str:
    """从文本中提取「第 N 页」的页码，取第一个"""
    match = _PAGE_IN_TEXT_RE.search(text)
    return match.group(1) if match else ""


def page_ref_text(value: Any) -> str:
    """把页码统一成纯数字文本：「第3页」→「3」，「第91-92页」→「91-92」

    分片模型常在 page 字段里自带「第X页」包装，下游若再套一层「（第{page}页）」，
    就会输出「（第第3页页）」。所有拼页码的地方统一走这里。
    """
    text: str = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"[【】\[\]]", "", text)
    text = re.sub(r"第", "", text)
    text = re.sub(r"页", "", text)
    text = text.replace("~", "-").replace("—", "-").replace("–", "-").replace("－", "-")
    return text.strip(" 、,，:：;；")


def normalize_page(item: Dict[str, Any]) -> Dict[str, Any]:
    """补齐 page / pages：优先已有值，其次 field 中的页码，最后 summary 中的页码

    页码统一归一为纯数字文本，避免下游重复套「第X页」。
    """
    page: str = page_ref_text(item.get("page", ""))
    pages: str = page_ref_text(item.get("pages", ""))
    if not page:
        page = _first_page(str(item.get("field", "") or "")) or _first_page(str(item.get("summary", "") or ""))
    if not page and pages:
        page = pages
    if not pages and page:
        pages = page
    item["page"] = page_ref_text(page)
    item["pages"] = page_ref_text(pages)
    return item


def _quoted_tokens(text: str) -> List[str]:
    """提取文本中被引号包裹的片段（支持 “”／「」／『』／‘’／""）"""
    tokens: List[str] = []
    for match in _QUOTED_RE.finditer(text):
        token = (match.group(1) or match.group(2) or match.group(3) or match.group(4) or match.group(5) or "").strip()
        if token:
            tokens.append(token)
    return tokens


# 模型常见写法：「建筑垃极（圾）」——错词 + 括号内正字（正字通常只有 1-2 字）
_PAREN_TYPO_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9]{2,20})[（(]([\u4e00-\u9fa5A-Za-z0-9]{1,8})[）)]")
# 括号内容为页码/页范围时不是正字，必须排除
_PAGE_PAREN_RE = re.compile(r"^第?\s*[0-9\-–~、]+\s*页?$")


def _paren_typo_pair(text: str) -> Optional[Dict[str, str]]:
    """解析「错词（正字）」写法，返回错字/正字以及词级前后对照

    「建筑垃极（圾）」→ wrong=极、right=圾、wrong_word=建筑垃极、right_word=建筑垃圾
    括号内是页码（如「（第6页）」）、或括号内外同字（模型笔误）时返回 None，
    由调用方保留原文，绝不凭空编造正字。
    """
    for match in _PAREN_TYPO_RE.finditer(str(text or "")):
        word: str = match.group(1)
        right: str = match.group(2)
        if _PAGE_PAREN_RE.match(right):
            continue
        if len(right) >= len(word):
            continue
        wrong: str = word[-len(right) :]
        if not wrong or wrong == right:
            continue
        return {
            "wrong": wrong,
            "right": right,
            "wrong_word": word,
            "right_word": word[: -len(right)] + right,
        }
    return None


def _format_typo_piece(detail: Dict[str, Any]) -> str:
    """把一处错别字格式化为「错→正」：优先词级（带上下文），退回单字级"""
    wrong_word: str = str(detail.get("wrong_word", "") or "").strip()
    right_word: str = str(detail.get("right_word", "") or "").strip()
    if wrong_word and right_word and wrong_word != right_word:
        return f"{wrong_word}→{right_word}"
    wrong: str = str(detail.get("wrong", "") or "").strip()
    right: str = str(detail.get("right", "") or "").strip()
    if wrong and right:
        return f"{wrong}→{right}"
    return str(detail.get("summary", "") or "").strip()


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
        # 无引号写法：错字→正字（模型与规则常用），按箭头两侧取纯文本
        if marker in ("→", "->"):
            raw_left = _clean_pair_side(left)
            raw_right = _clean_pair_side(right)
            if raw_left and raw_right:
                return raw_left, raw_right
    paren_pair = _paren_typo_pair(summary)
    if paren_pair is not None:
        return paren_pair["wrong"], paren_pair["right"]
    return "", ""


def _clean_pair_side(text: str) -> str:
    """取箭头一侧的纯文本：去掉「全文发现N处…：」类前缀、页码尾注与标点"""
    cleaned = re.sub(r"（第\s*[0-9\-–~、]+\s*页）\s*$", "", text.strip())
    cleaned = re.split(r"[：:、，,；;]", cleaned)[-1].strip()
    return cleaned.strip(" 「」『』“”‘’\"'。．.（）()")[:20]


def _detail_key(detail: Dict[str, Any]) -> str:
    """明细去重键：优先「错字|正字」，解析不到时退回原始描述"""
    wrong = str(detail.get("wrong", "") or "").strip()
    right = str(detail.get("right", "") or "").strip()
    if wrong or right:
        return f"{wrong}|{right}"
    return str(detail.get("summary", "") or "").strip()


def _merge_page_text(left: str, right: str) -> str:
    """合并两处同类问题的页码文本（去重、保序），如 1 + 2 → 1、2"""
    parts: List[str] = []
    for raw in (left, right):
        for part in re.split(r"[、,，]", str(raw or "")):
            token = part.strip()
            if token and token not in parts:
                parts.append(token)
    return "、".join(parts)


def _detail_of(item: Dict[str, Any]) -> Dict[str, Any]:
    """构造逐处明细：页码 + 错字 + 正字 + 原始描述

    仅在「词（正字）」写法可解析时追加词级对照（wrong_word/right_word），
    其余写法保持原有明细结构，避免改动下游契约。
    """
    summary = str(item.get("summary", "") or "").strip()
    wrong, right = typo_pair(summary)
    detail: Dict[str, Any] = {
        "page": str(item.get("page", "") or "").strip(),
        "wrong": wrong,
        "right": right,
        "summary": summary,
    }
    paren_pair = _paren_typo_pair(summary)
    if paren_pair is not None:
        detail["wrong_word"] = paren_pair["wrong_word"]
        detail["right_word"] = paren_pair["right_word"]
    return detail


def _page_span(page_numbers: List[int], fallback: List[str]) -> str:
    """构造页码范围文本：可解析数字时用 min-max，否则退回首个原始页码"""
    if not page_numbers:
        return fallback[0] if fallback else ""
    if len(page_numbers) == 1:
        return str(page_numbers[0])
    return f"{page_numbers[0]}-{page_numbers[-1]}"


# 已聚合摘要形如「全文发现 3 处错别字：A→B（第1页）、…」
# 也兼容模型/规则写法「存在3处错别字：…」「共 3 处…」「发现 3 处…」
_AGGREGATED_LANG_RE = re.compile(r"^(?:全文(?:共)?发现|全文(?:共)?存在|全文|共|存在|发现)\s*\d+\s*处")
_DETAIL_PAGE_TAIL_RE = re.compile(r"（第\s*([0-9\-–~]+)\s*页）\s*$")


def _split_aggregated_summary(summary: str) -> List[Dict[str, Any]]:
    """把「全文发现 N 处错别字：A→B（第x页）、…」拆回逐处明细（无 details 时兜底）

    兼容「存在3处错别字：建筑垃极（圾）、素填士（土）…（第6页）」这类写法：
    拆分后逐处解析错/正字对；页码写成整条尾注时回填给同一条摘要内的各处
    （原文只给了一个页码，说明是该条描述的页码，不是每处独立页码）。
    """
    if "：" not in summary:
        return []
    body = summary.split("：", 1)[1]
    pieces: List[Dict[str, Any]] = []
    for segment in re.split(r"[、；;]", body):
        text = segment.strip().strip("。")
        if not text or text.startswith("等 "):
            continue
        page = ""
        page_match = _DETAIL_PAGE_TAIL_RE.search(text)
        if page_match:
            page = page_match.group(1)
            text = text[: page_match.start()].strip()
        wrong, right = typo_pair(text)
        paren_pair = _paren_typo_pair(text)
        pieces.append(
            {
                "wrong": wrong,
                "right": right,
                "wrong_word": paren_pair["wrong_word"] if paren_pair else "",
                "right_word": paren_pair["right_word"] if paren_pair else "",
                "page": page,
                "summary": text,
            }
        )
    # 整条尾注页码回填：只有一处带页码、其余不带时，视为整条描述的页码
    tail_pages: List[str] = [str(piece.get("page", "") or "") for piece in pieces if str(piece.get("page", "") or "")]
    if len(tail_pages) == 1:
        for piece in pieces:
            if not str(piece.get("page", "") or ""):
                piece["page"] = tail_pages[0]
    return pieces


def _explode_language_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把已聚合的语言类条目拆回逐处明细，保证「合并多次 = 合并一次」

    上游（分片归并、上下文审核）可能已产出聚合条目，若直接把它当一条明细再聚合，
    就会出现「全文发现 5 处：…、全文发现 3 处：…（第1-4页）」的套娃输出。
    """
    exploded: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        if type_name not in LANG_MERGE_TYPES:
            exploded.append(item)
            continue
        scope = str(item.get("scope", "") or "format").strip() or "format"
        field = display_field(item.get("field", "")) or LANG_FIELD_LABELS.get(type_name, type_name)
        match = str(item.get("match", "") or "不通过")
        item_page = str(item.get("page", "") or "").strip()

        pieces: List[Dict[str, Any]] = []
        raw_details = item.get("details")
        if isinstance(raw_details, list) and raw_details:
            for detail in raw_details:
                if not isinstance(detail, dict):
                    continue
                detail_page = str(detail.get("page", "") or "").strip() or item_page
                detail_summary = str(detail.get("summary", "") or "").strip()
                detail_paren = _paren_typo_pair(detail_summary)
                pieces.append(
                    {
                        "wrong": str(detail.get("wrong", "") or "").strip(),
                        "right": str(detail.get("right", "") or "").strip(),
                        "wrong_word": str(detail.get("wrong_word", "") or "").strip()
                        or (detail_paren["wrong_word"] if detail_paren else ""),
                        "right_word": str(detail.get("right_word", "") or "").strip()
                        or (detail_paren["right_word"] if detail_paren else ""),
                        "page": detail_page,
                        "summary": detail_summary,
                    }
                )
        else:
            summary = str(item.get("summary", "") or "").strip()
            if not _AGGREGATED_LANG_RE.match(summary):
                exploded.append(item)
                continue
            pieces = _split_aggregated_summary(summary)
            if not pieces:
                # 兜底：拆不出明细就原样保留，避免把聚合文本当成一条明细
                exploded.append(item)
                continue

        for piece in pieces:
            wrong = str(piece.get("wrong", "") or "")
            right = str(piece.get("right", "") or "")
            piece_text = _format_typo_piece(piece)
            text = piece_text or (f"「{wrong}」应为「{right}」" if wrong and right else "")
            if not text:
                continue
            exploded.append(
                {
                    "field": field,
                    "match": match,
                    "summary": text,
                    "type": type_name,
                    "scope": scope,
                    "page": piece.get("page", ""),
                }
            )
    return exploded


def _typo_hits(items: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """收集错别字命中（错字 / 正字 / 页码），供跨类型重复抑制使用"""
    hits: List[Dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("type", "") or "").strip() not in LANG_MERGE_TYPES:
            continue
        item_page = str(item.get("page", "") or "").strip() or str(item.get("pages", "") or "").strip()
        raw_details = item.get("details")
        if isinstance(raw_details, list) and raw_details:
            for detail in raw_details:
                if not isinstance(detail, dict):
                    continue
                wrong = str(detail.get("wrong", "") or "").strip()
                right = str(detail.get("right", "") or "").strip()
                if not (wrong or right):
                    wrong, right = typo_pair(str(detail.get("summary", "") or ""))
                if wrong or right:
                    page = str(detail.get("page", "") or "").strip() or item_page
                    hits.append({"wrong": wrong, "right": right, "page": page})
            continue
        wrong, right = typo_pair(str(item.get("summary", "") or ""))
        if wrong or right:
            hits.append({"wrong": wrong, "right": right, "page": item_page})
    return hits


def _same_span(left: str, right: str) -> bool:
    """页码是否可能指向同一处：任一方缺失即视为未知，不阻断抑制"""
    first = str(left or "").strip()
    second = str(right or "").strip()
    if not first or not second:
        return True
    return first == second


def _max_quote_len(summary: str) -> int:
    """取描述中最长引用片段的长度（用于判断是否为整段引用，防过抑制）"""
    longest = 0
    for match in _LONG_QUOTE_RE.finditer(summary):
        token = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        if len(token) > longest:
            longest = len(token)
    return longest


def _typo_only_issue(summary: str, hits: List[Dict[str, str]], page: str) -> Dict[str, str]:
    """判断语病条目是否只是「错别字导致的假语病」

    三个条件同时满足才抑制（避免吞掉真实语病）：
    1. 条目描述里出现了已上报的错字，说明描述的是同一处文字；
    2. 引用原文不超过 `MAX_QUOTED_LEN_FOR_SUPPRESS` 字，长引用可能含独立语病；
    3. 页码一致，或双方任一侧页码缺失（无法判定位置时按同处理）。
    命中返回该错字，否则返回空 dict。
    """
    if not hits:
        return {}
    if _max_quote_len(summary) > MAX_QUOTED_LEN_FOR_SUPPRESS:
        return {}
    for hit in hits:
        wrong = str(hit.get("wrong", "") or "").strip()
        if not wrong or len(wrong) > 4:
            # 错字长度超过 4 字时多为整段引用，放宽容易误杀，直接跳过
            continue
        if wrong not in summary:
            continue
        if not _same_span(page, str(hit.get("page", "") or "")):
            continue
        return hit
    return {}


def _suppress_typo_duplicates(
    items: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """剔除「已按错别字上报」位置上的语病类条目，返回 (保留条目, 被抑制记录)"""
    hits = _typo_hits(items)
    if not hits:
        return items, []
    kept: List[Dict[str, Any]] = []
    suppressed: List[Dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", "") or "").strip()
        if type_name in CROSS_TYPE_SUPPRESS_TYPES:
            summary = str(item.get("summary", "") or "").strip()
            page = str(item.get("page", "") or "").strip()
            hit = _typo_only_issue(summary, hits, page)
            if hit:
                suppressed.append(
                    {
                        "wrong": str(hit.get("wrong", "") or ""),
                        "right": str(hit.get("right", "") or ""),
                        "page": page,
                        "summary": summary,
                    }
                )
                continue
        kept.append(item)
    return kept, suppressed


def _annotate_suppressed(merged: List[Dict[str, Any]], suppressed: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """把被抑制的语病条目挂到对应错别字明细的 note 上，保留可回溯线索"""
    if not suppressed:
        return merged
    notes: Dict[str, str] = {}
    for record in suppressed:
        wrong = str(record.get("wrong", "") or "")
        if wrong:
            notes.setdefault(wrong, str(record.get("summary", "") or ""))
    for item in merged:
        details = item.get("details")
        if not isinstance(details, list):
            continue
        for detail in details:
            if not isinstance(detail, dict):
                continue
            wrong = str(detail.get("wrong", "") or "").strip()
            if wrong in notes and not detail.get("note"):
                detail["note"] = f"同一处文字已按错别字处理，语病条目已合并：{notes[wrong]}"
    return merged


def merge_language_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把语言类问题（错别字）按 type + scope 聚合为一条

    - 单条时保留原条目，仅补充 occurrences / details / page；
    - 多条时摘要形如「全文发现 4 处错别字：框加结构→框架结构（第8页）、…」；
    - scope 参与分组，避免把「文档格式」与「上下文一致性」两侧问题混成一条；
    - 同一处文字已按错别字上报时，`CROSS_TYPE_SUPPRESS_TYPES` 内的语病类条目不重复保留，
      转为错别字明细的 note（错别字优先，避免一处文本报两遍）。
    """
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    others: List[Dict[str, Any]] = []
    # 先拍平已聚合条目，保证多次调用幂等（避免聚合摘要被当成一条明细再次聚合）
    exploded, suppressed = _suppress_typo_duplicates(_explode_language_items(items))
    for item in exploded:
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
            # 定位缺失（空/占位）时统一规范为「错别字」，避免占位词「未命名审核项」进入出口
            if not display_field(single.get("field", "")):
                single["field"] = LANG_FIELD_LABELS.get(type_name, type_name)
            single_detail: Dict[str, Any] = _detail_of(single)
            # 单条也按「错→正」口径输出（仅括号写法改写；箭头/引号等原文保留其可读描述）
            if _paren_typo_pair(str(single.get("summary", "") or "")) is not None:
                piece: str = _format_typo_piece(single_detail)
                page_text: str = str(single_detail.get("page", "") or "")
                single["summary"] = f"{piece}（第{page_text}页）" if page_text and page_text not in piece else piece
            single["occurrences"] = 1
            single["count"] = 1
            single["details"] = [single_detail]
            merged.append(single)
            continue

        details: List[Dict[str, Any]] = [_detail_of(item) for item in normalized]
        # 同一处问题可能同时由模型与确定性规则给出，按「原文→应为」去重，避免重复计数
        deduped: List[Dict[str, Any]] = []
        for detail in details:
            wrong_text = str(detail.get("wrong", "") or "").strip()
            right_text = str(detail.get("right", "") or "").strip()
            key = _detail_key(detail)
            if not key:
                continue
            replaced = False
            for index, kept in enumerate(deduped):
                kept_wrong = str(kept.get("wrong", "") or "").strip()
                kept_right = str(kept.get("right", "") or "").strip()
                if key == _detail_key(kept):
                    replaced = True
                    # 同一处问题出现在多页时，页码累积展示
                    kept_page = _merge_page_text(str(kept.get("page", "") or ""), str(detail.get("page", "") or ""))
                    if len(wrong_text) + len(right_text) > len(kept_wrong) + len(kept_right):
                        detail = dict(detail)
                        detail["page"] = kept_page
                        deduped[index] = detail
                    else:
                        kept = dict(kept)
                        kept["page"] = kept_page
                        deduped[index] = kept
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
        # 逐条全量列出（不截断、不省略），保证下游 reviewValue 能看到全部问题
        for detail in details:
            piece = _format_typo_piece(detail)
            page_text = str(detail.get("page", "") or "")
            if page_text:
                piece = f"{piece}（第{page_text}页）"
            pieces.append(piece)
        summary = f"全文发现 {len(details)} 处{type_name}：" + "、".join(pieces)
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
    return _annotate_suppressed(merged + others, suppressed)


# 审核结果对外字段：页码、处数、明细等辅助信息统一写进 summary，不再单列字段
AUDIT_ITEM_FIELDS: Tuple[str, ...] = ("aNo", "field", "type", "match", "summary")
_PAGE_REF_IN_SUMMARY_RE = re.compile(
    r"第\s*\d{1,4}(?:\s*[、,，]\s*\d{1,4})*\s*页|\d{1,4}\s*[-–~—]\s*\d{1,4}\s*页"
)


def slim_audit_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """裁剪审核条目字段，仅保留内部键 aNo/field/type/match/summary

    - 页码（page/pages）若未出现在 summary 中，追加「（第X页）」后输出；
    - scope/occurrences/count/details 等辅助字段一律丢弃，页码与明细已在 summary 里体现；
    - 对外变量结构（details[index/reviewContent/reviewValue/subStatus/summary]）
      由 `_audit_item_schema.to_payload()` 在出口统一转换。
    """
    slim: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        summary = str(raw.get("summary", "") or "").strip()
        type_name = str(raw.get("type", "") or "").strip()
        page = page_ref_text(raw.get("page", "")) or page_ref_text(raw.get("pages", ""))
        # 页码范围（如 6-8）不能当作问题所在页；跨页分片已在归一阶段清空 page
        page_is_span: bool = bool(re.search(r"[-–~—]", page))
        if page and not page_is_span and not _PAGE_REF_IN_SUMMARY_RE.search(summary):
            summary = f"{summary}（第{page}页）" if summary else f"第{page}页内容异常"
        slim.append(
            {
                "aNo": len(slim) + 1,
                "field": str(raw.get("field", "") or "").strip(),
                "type": type_name or "其他",
                "match": str(raw.get("match", "") or "").strip() or "不通过",
                "summary": summary,
            }
        )
    return slim
