"""语言类问题聚合与页码归一测试（错别字按「类」合并，明细保留在 details）"""
from typing import Any, Dict, List

from graphs.nodes._issue_merge_helper import merge_language_items, normalize_page, typo_pair
from graphs.nodes.issue_reduce_node import IssueReduceInput, issue_reduce_node


def _typo_items() -> List[Dict[str, Any]]:
    """复现线上样本：4 处错别字，页码写在 field 中，page 为空"""
    return [
        {"field": "第8页", "match": "不通过", "summary": "“框加结构”中“框加结构”应为“框架结构”", "type": "错别字", "page": "", "aNo": 1},
        {"field": "第5页", "match": "不通过", "summary": "“盾钩井”中“盾钩井”应为“盾构井”", "type": "错别字", "page": "", "aNo": 2},
        {"field": "第2页", "match": "不通过", "summary": "“异意”中“异意”应为“异议”", "type": "错别字", "page": "", "aNo": 3},
        {"field": "第8页", "match": "不通过", "summary": "“眼境店”中“眼境”应为“眼镜”", "type": "错别字", "page": "", "aNo": 4},
    ]


def test_typo_pair_parses_wrong_and_right():
    assert typo_pair("“框加结构”中“框加结构”应为“框架结构”") == ("框加结构", "框架结构")
    assert typo_pair("“眼境店”中“眼境”应为“眼镜”") == ("眼境", "眼镜")
    assert typo_pair("错字「异意」应改为「异议」") == ("异意", "异议")
    assert typo_pair("没有写法的描述") == ("", "")


def test_normalize_page_reads_page_from_field_and_summary():
    assert normalize_page({"field": "第8页", "page": "", "pages": "", "summary": "错别字"})["page"] == "8"
    filled = normalize_page({"field": "错别字", "page": "", "pages": "", "summary": "第 12 页出现错别字"})
    assert filled["page"] == "12"
    assert filled["pages"] == "12"
    kept = normalize_page({"field": "第3页", "page": "5", "pages": "5", "summary": ""})
    assert kept["page"] == "5"


def test_merge_language_items_collapses_typos_into_one():
    merged = merge_language_items(_typo_items())
    assert len(merged) == 1
    item = merged[0]
    assert item["field"] == "错别字"
    assert item["type"] == "错别字"
    assert item["match"] == "不通过"
    assert item["occurrences"] == 4
    assert item["count"] == 4
    assert len(item["details"]) == 4
    assert item["page"] == "2-8"
    assert item["pages"] == "2-8"
    assert "框加结构→框架结构（第8页）" in item["summary"]
    assert "全文发现 4 处错别字" in item["summary"]
    # 逐处明细保留页码与错字/正字
    pages = sorted(detail["page"] for detail in item["details"])
    assert pages == ["2", "5", "8", "8"]
    assert {"page": "2", "wrong": "异意", "right": "异议", "summary": "“异意”中“异意”应为“异议”"} in item["details"]


def test_merge_language_items_keeps_single_and_scope_separated():
    single = merge_language_items(_typo_items()[:1])
    assert len(single) == 1
    assert single[0]["occurrences"] == 1
    assert single[0]["page"] == "8"
    assert len(single[0]["details"]) == 1

    mixed: List[Dict[str, Any]] = [
        {"field": "第2页", "match": "不通过", "summary": "“异意”应为“异议”", "type": "错别字", "scope": "format", "page": ""},
        {"field": "第3页", "match": "不通过", "summary": "“甲”应为“乙”", "type": "错别字", "scope": "context", "page": ""},
    ]
    grouped = merge_language_items(mixed)
    assert len(grouped) == 2
    assert {item["scope"] for item in grouped} == {"format", "context"}


def test_issue_reduce_merges_typos_and_other_items_survive():
    chunk_items: List[Dict[str, Any]] = list(_typo_items())
    chunk_items.append(
        {"chunk_id": 1, "field": "检测依据", "match": "不通过", "summary": "依据标准编号未加书名号", "type": "格式异常", "scope": "format", "page": ""}
    )
    output = issue_reduce_node(IssueReduceInput(chunkIssues=chunk_items), None, None)  # type: ignore[arg-type]
    reduced: List[Dict[str, Any]] = output.chunkIssues
    typo_items = [item for item in reduced if item.get("type") == "错别字"]
    assert len(typo_items) == 1
    assert typo_items[0]["occurrences"] == 4
    assert len(typo_items[0]["details"]) == 4
    # 其他问题不受影响，且页码归一后按页排序（错别字 2-8 页排在无页码项之前）
    assert any(item.get("type") == "格式异常" for item in reduced)
    assert reduced[0]["type"] == "错别字"
    coverage = output.scanCoverage
    assert coverage["scan_issue_count"] == len(reduced)


def test_summary_keeps_merged_typo_count():
    """汇总层二次合并时不得把已聚合的错别字处数重置为 1"""
    from graphs.nodes.summary_audit_node import _merge_by_type

    merged = merge_language_items(_typo_items())
    extra = {"field": "检测依据", "match": "不通过", "summary": "标准编号未加书名号", "type": "格式异常", "page": "3"}
    items, places = _merge_by_type(list(merged) + [extra])
    typo = [item for item in items if item.get("type") == "错别字"]
    assert len(typo) == 1
    assert typo[0]["count"] == 4
    # 处数口径：4 处错别字 + 1 处格式异常
    assert places == 5


def test_paren_typo_pair_and_bracketed_summary_expansion():
    """「词（正字）」写法：解析词级错/正，「存在N处…」拆成逐处明细，处数按明细计"""
    assert typo_pair("建筑垃极（圾）") == ("极", "圾")

    items: List[Dict[str, Any]] = [
        {
            "field": "未命名审核项",
            "type": "错别字",
            "scope": "language",
            "match": "不通过",
            "summary": "存在3处错别字：建筑垃极（圾）、素填士（土）、铁钻（钻）质氧化物（第6页）",
            "page": "6",
        }
    ]
    merged = merge_language_items(items)
    assert len(merged) == 1
    item = merged[0]
    assert item["field"] == "错别字"  # 占位名不得进入出口
    assert item["count"] == 3
    assert item["occurrences"] == 3
    assert item["summary"].startswith("全文发现 3 处错别字：")
    assert "建筑垃极→建筑垃圾（第6页）" in item["summary"]
    assert "素填士→素填土（第6页）" in item["summary"]
    # 括号内外同字解析不出错/正对时保留原文，不编造正字
    assert "铁钻（钻）质氧化物（第6页）" in item["summary"]


def test_single_typo_with_placeholder_field_is_normalized():
    items: List[Dict[str, Any]] = [
        {
            "field": "未命名审核项",
            "type": "错别字",
            "scope": "language",
            "match": "不通过",
            "summary": "建筑垃极（圾）",
            "page": "6",
        }
    ]
    merged = merge_language_items(items)
    assert merged[0]["field"] == "错别字"
    assert merged[0]["summary"] == "建筑垃极→建筑垃圾（第6页）"
