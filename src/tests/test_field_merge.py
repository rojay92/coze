"""同字段定位型问题合并 + 页码语义（page 精确页 / pages 分片范围）单元测试"""
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes.format_audit_node import _build_chunked_payload
from graphs.nodes._issue_merge_helper import merge_language_items
from graphs.nodes.issue_reduce_node import _merge_by_field, issue_reduce_node
from graphs.state import IssueReduceInput


def _item(field: str, page: str, pages: str, summary: str, type_name: str = "字段缺失",
          chunk_id: int = 1, scope: str = "format") -> Dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "field": field,
        "page": page,
        "pages": pages,
        "summary": summary,
        "type": type_name,
        "scope": scope,
        "match": "不通过",
    }


def _entrust_items() -> List[Dict[str, Any]]:
    return [
        _item("委托单位", "2", "1-6", "家具城C座对应委托单位处内容残缺", chunk_id=1),
        _item("委托单位", "5", "1-6", "家具城C座第二页委托单位名称被截断", chunk_id=2),
        _item("委托单位", "9", "7-12", "委托单位栏位空白未填写", chunk_id=3),
    ]


def test_merge_by_field_aggregates_same_field():
    """同一字段同一类型的多条问题合并为一条，count 记处数、details 保留逐处"""
    merged = _merge_by_field(_entrust_items())
    assert len(merged) == 1
    item = merged[0]
    assert item["field"] == "委托单位"
    assert item["type"] == "字段缺失"
    assert item["count"] == 3
    assert len(item["details"]) == 3
    assert item["page"] == "2-9"
    assert item["pages"] == "2-9"
    assert "共 3 处" in item["summary"]
    assert [d["chunk_id"] for d in item["details"]] == [1, 2, 3]
    json.dumps(item, ensure_ascii=False)


def test_merge_by_field_keeps_different_types_apart():
    """字段相同但类型不同不合并"""
    items = [
        _item("委托单位", "2", "1-6", "委托单位内容残缺"),
        _item("委托单位", "2", "1-6", "委托单位名称与委托单不一致", type_name="字段不一致"),
    ]
    assert len(_merge_by_field(items)) == 2


def test_merge_by_field_skips_systematic_and_language():
    """页码/页眉页脚、错别字、已合并条目、内容重复不参与字段聚合"""
    items = [
        _item("页码", "1", "1-6", "未标注页码", type_name="页码异常"),
        _item("错别字", "3", "1-6", "“异意”应为“异议”", type_name="错别字"),
        _item("检测过程记录重复", "4", "1-6", "内容重复：同一段数据重复出现", type_name="其他"),
    ]
    counted = _item("委托单位", "2", "1-6", "共 2 处：委托单位内容残缺")
    counted["count"] = 2
    counted["details"] = [{"page": "2"}]
    items.append(counted)
    items.append(_item("仓库地址", "3", "1-6", "地址信息缺失"))

    merged = _merge_by_field(items)
    assert len(merged) == 5


def test_build_chunked_payload_moves_page_into_summary():
    """页码并入 summary，不再单列 page/pages 字段"""
    chunk_items = [_item("委托单位", "3", "1-6", "家具城C座委托单位处内容残缺")]
    payload = _build_chunked_payload(chunk_items, [], {"scanned_chunks": 1})
    detail = payload["details"][0]
    assert set(detail) == {"index", "reviewContent", "reviewValue", "subStatus", "summary"}
    assert "（第3页）" in detail["reviewValue"]


def test_build_chunked_payload_keeps_count_info_in_summary():
    """已合并条目的处数信息保留在 summary 中，count/details 字段不再输出"""
    merged_item = {
        "field": "委托单位",
        "summary": "共 3 处：1) 内容残缺（第2页）；2) 名称截断（第5页）",
        "type": "字段缺失",
        "page": "2-9",
        "pages": "2-9",
        "count": 3,
        "details": [{"page": "2"}, {"page": "5"}, {"page": "9"}],
    }
    payload = _build_chunked_payload([merged_item], [], {"scanned_chunks": 1})
    detail = payload["details"][0]
    assert set(detail) == {"index", "reviewContent", "reviewValue", "subStatus", "summary"}
    assert "共 3 处" in detail["reviewValue"]


def test_issue_reduce_node_merges_field_and_language():
    """整链路：同字段问题合并 1 条，错别字合并 1 条"""
    chunk_issues = _entrust_items() + [
        _item("第3页", "3", "1-6", "“异意”应为“异议”", type_name="错别字"),
        _item("第8页", "8", "7-12", "“眼境”应为“眼镜”", type_name="错别字"),
    ]
    output = issue_reduce_node(IssueReduceInput(chunkIssues=chunk_issues, scanCoverage={}), None, None)
    items = output.chunkIssues
    assert len(items) == 2
    field_item = [item for item in items if item["type"] == "字段缺失"]
    typo_item = [item for item in items if item["type"] == "错别字"]
    assert len(field_item) == 1 and field_item[0]["count"] == 3
    assert len(typo_item) == 1 and typo_item[0]["count"] == 2
    assert output.scanCoverage["scan_issue_count"] == 2


def test_merge_language_items_is_idempotent():
    """已聚合条目再次聚合时不得套娃：拆回明细后合并，结果与首次一致"""
    raw = [
        {"field": "第4页", "type": "错别字", "match": "不通过", "summary": "框加结构→框架结构", "page": "4"},
        {"field": "第1页", "type": "错别字", "match": "不通过", "summary": "盾钩井→盾构井", "page": "1"},
        {"field": "第1页", "type": "错别字", "match": "不通过", "summary": "异意→异议", "page": "1"},
    ]
    first = merge_language_items(raw)
    # 上游聚合结果 + 下游再补充的同类明细（含同一处不同页码）
    second = merge_language_items(
        first
        + [
            {"field": "第2页", "type": "错别字", "match": "不通过", "summary": "盾钩井→盾构井", "page": "2"},
            {"field": "第4页", "type": "错别字", "match": "不通过", "summary": "眼境店→眼镜店", "page": "4"},
        ]
    )
    summary = second[0]["summary"]
    assert summary.count("全文发现") == 1
    assert "（第1、2页）" in summary
    assert second[0]["count"] == 4
    # 再合并一次结果不再变化
    assert merge_language_items(second)[0]["summary"] == summary


def test_merge_does_not_double_wrap_count_summary() -> None:
    """模型自带“共 N 处：”或已合并条目，不应被再次包装成“共 2 处：1) 共 2 处：…”"""
    items = [
        _item(
            "表格序号",
            "29",
            "29-31",
            "共 2 处：1) 第29页序号28缺失；2) 第31页序号32缺失",
            type_name="章节序号异常",
        ),
        _item("表格序号", "92", "92", "第92页序号从88开始，缺失序号86", type_name="章节序号异常"),
    ]
    merged = _merge_by_field(items)
    assert len(merged) == 1
    summary = str(merged[0]["summary"])
    assert summary.startswith("共 2 处：")
    assert summary.count("共 2 处") == 1
    assert "1) 第29页序号28缺失" in summary


def test_systematic_merge_marks_count_to_avoid_remerge() -> None:
    """页码类系统性合并产出 count，避免 _merge_by_field 再次聚合"""
    from graphs.nodes.issue_reduce_node import _merge_systematic

    items = [
        _item("页码", "6", "6", "第6页缺号", type_name="页码异常"),
        _item("页码", "9", "9", "第9页重号", type_name="页码异常"),
    ]
    merged = _merge_systematic(items)
    assert len(merged) == 1
    assert merged[0]["count"] == 2
    assert "同类问题共 2 处" in str(merged[0]["summary"])
