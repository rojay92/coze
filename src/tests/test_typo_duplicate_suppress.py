"""错别字优先：同一处文字不重复上报语病

回归场景：线上「注意事项第6条」被同时报成
「错别字：异意→异议」与「语句不通：语序错乱（原文 …逾期不予受理。异意）」两条。
"""
from typing import Any, Dict, List

from graphs.nodes._issue_merge_helper import merge_language_items, slim_audit_items

_TYPO_ITEM: Dict[str, Any] = {
    "field": "错别字",
    "type": "错别字",
    "match": "不通过",
    "summary": "「异意」应为「异议」",
    "page": "1",
}

_FAKE_GRAMMAR_ITEM: Dict[str, Any] = {
    "field": "注意事项第6条",
    "type": "语句不通",
    "match": "不通过",
    "summary": "注意事项第6条文字语序错乱，原文为“对鉴定报告若有 ， 应于本报告发出之日起十五天内向本单位提出，逾期不予受理。异意”（第1页）",
    "page": "1",
}


def _merge(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return merge_language_items([dict(item) for item in items])


def test_grammar_item_caused_by_typo_is_suppressed() -> None:
    """同一处错字导致的「假语病」只保留错别字一条"""
    merged = _merge([_TYPO_ITEM, _FAKE_GRAMMAR_ITEM])
    types = [item["type"] for item in merged]
    assert types == ["错别字"]
    assert "异意" in merged[0]["summary"] and "异议" in merged[0]["summary"]
    # 被抑制的语病描述挂到明细 note 上，保留回溯线索
    assert merged[0]["details"][0]["note"].startswith("同一处文字已按错别字处理")


def test_real_grammar_issue_without_typo_is_kept() -> None:
    """不含错字的真实语病必须保留，防止过抑制"""
    real = {
        "field": "第3章",
        "type": "语句不通",
        "match": "不通过",
        "summary": "第3章结论句缺少谓语，语句不通顺（第12页）",
        "page": "12",
    }
    merged = _merge([_TYPO_ITEM, real])
    types = [item["type"] for item in merged]
    assert "语句不通" in types
    assert "错别字" in types


def test_same_typo_on_other_page_is_not_suppressed() -> None:
    """错字相同但页码不同，视为两处，不抑制"""
    other_page = dict(_FAKE_GRAMMAR_ITEM)
    other_page["page"] = "20"
    other_page["summary"] = "注意事项措辞错乱，原文“……逾期不予受理。异意”（第20页）"
    merged = _merge([_TYPO_ITEM, other_page])
    types = [item["type"] for item in merged]
    assert "语句不通" in types


def test_long_quoted_grammar_item_is_not_suppressed() -> None:
    """引用原文超过抑制长度上限时，可能含独立语病，保守保留"""
    long_quote = "“" + "异意" + "，".join(["该条款同时存在主语缺失与搭配不当" for _ in range(6)]) + "”"
    item = {
        "field": "注意事项第6条",
        "type": "语句不通",
        "match": "不通过",
        "summary": f"语序错乱且缺少主语，原文为{long_quote}（第1页）",
        "page": "1",
    }
    merged = _merge([_TYPO_ITEM, item])
    types = [item["type"] for item in merged]
    assert "语句不通" in types


def test_aggregated_typo_item_also_suppresses_grammar_duplicate() -> None:
    """错别字已聚合成一条（含 details）时，仍能抑制同处的语病条目"""
    aggregated = {
        "field": "错别字",
        "type": "错别字",
        "match": "不通过",
        "summary": "全文发现 1 处错别字：异意→异议（第1页）",
        "page": "1",
        "details": [{"page": "1", "wrong": "异意", "right": "异议", "summary": "异意→异议"}],
    }
    merged = _merge([aggregated, _FAKE_GRAMMAR_ITEM])
    slim = slim_audit_items(merged)
    assert [entry["type"] for entry in slim] == ["错别字"]
