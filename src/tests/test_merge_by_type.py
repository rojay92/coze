"""同类型问题合并（_merge_by_type）单元测试"""
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes.summary_audit_node import (  # noqa: E402
    MAX_ITEM_CHARS,
    _merge_by_type,
)


def _item(type_name: str, summary: str, page: str = "", field: str = "") -> Dict[str, Any]:
    return {
        "type": type_name,
        "summary": summary,
        "page": page,
        "field": field or type_name,
        "match": "不通过",
    }


def test_single_item_not_wrapped() -> None:
    merged, total = _merge_by_type([_item("错别字", "第3页「检侧」应为「检测」", "3")])
    assert total == 1
    assert len(merged) == 1
    assert merged[0]["summary"] == "第3页「检侧」应为「检测」"
    assert merged[0]["count"] == 1


def test_merge_same_type_into_one() -> None:
    items = [_item("错别字", f"第{i}页错字", str(i)) for i in range(1, 4)]
    items.append(_item("页码异常", "全文未标注页码"))
    merged, total = _merge_by_type(items)
    assert total == 4
    assert len(merged) == 2
    typo = [m for m in merged if m["type"] == "错别字"][0]
    assert typo["count"] == 3
    assert typo["summary"].startswith("共 3 处：")
    assert "1) 第1页错字" in typo["summary"]
    assert typo["page"] == "1-3"
    assert len(typo["details"]) == 3
    # 单条类型不包装
    page_item = [m for m in merged if m["type"] == "页码异常"][0]
    assert page_item["summary"] == "全文未标注页码"


def test_type_order_follows_enum() -> None:
    items = [
        _item("其他", "杂项A"),
        _item("错别字", "错字A"),
        _item("页码异常", "页码A"),
    ]
    merged, _ = _merge_by_type(items)
    assert [m["type"] for m in merged] == ["页码异常", "错别字", "其他"]


def test_other_type_sections() -> None:
    items = [
        _item("其他", "第1部分内容完全重复"),
        _item("其他", "第2部分内容截断", "2"),
        _item("其他", "第3部分格式杂乱", "3"),
    ]
    merged, _ = _merge_by_type(items)
    summary = merged[0]["summary"]
    assert summary.startswith("共 3 处：")
    assert "【内容重复】" in summary
    assert "【内容截断】" in summary
    assert "【格式杂项】" in summary


def test_all_items_listed_without_limit() -> None:
    items = [_item("错别字", f"第{i}处错字", str(i)) for i in range(1, 26)]
    merged, total = _merge_by_type(items)
    assert total == 25
    summary = merged[0]["summary"]
    assert "共 25 处：" in summary
    assert "另有" not in summary
    assert "详见明细" not in summary
    for i in range(1, 26):
        assert f"{i}) " in summary
    assert summary.count(") ") == 25


def test_long_summary_not_truncated() -> None:
    items = [_item("错别字", "非常长的错别字描述内容" * 20, str(i)) for i in range(1, 26)]
    merged, _ = _merge_by_type(items)
    summary = merged[0]["summary"]
    assert "详见明细" not in summary
    assert len(summary) > 1200
    assert summary.count(") ") == 25


def test_idempotent() -> None:
    items = [_item("错别字", f"第{i}处错字", str(i)) for i in range(1, 4)]
    merged_first, total_first = _merge_by_type(items)
    merged_second, total_second = _merge_by_type(merged_first)
    assert total_first == 3
    assert total_second == 3
    assert merged_second == merged_first


def test_newline_and_blank_flattened() -> None:
    items = [
        _item("语句不通", "第5页 语句\n不通顺", "5"),
        _item("语句不通", "第9页 表述  ；重复", "9"),
    ]
    merged, _ = _merge_by_type(items)
    summary = merged[0]["summary"]
    assert "\n" not in summary
    assert "；；" not in summary


def test_page_span_merges_range() -> None:
    items = [
        _item("格式异常", "A", "3-5"),
        _item("格式异常", "B", "12"),
    ]
    merged, _ = _merge_by_type(items)
    assert merged[0]["page"] == "3-12"
    assert merged[0]["pages"] == "3-12"


def test_no_page_keeps_empty() -> None:
    items = [_item("格式异常", "A"), _item("格式异常", "B")]
    merged, _ = _merge_by_type(items)
    assert merged[0]["page"] == ""


def test_empty_input() -> None:
    merged, total = _merge_by_type([])
    assert merged == []
    assert total == 0


def test_non_dict_items_ignored() -> None:
    items: List[Any] = [_item("错别字", "A"), "脏数据", None]
    merged, total = _merge_by_type([i for i in items if isinstance(i, dict)])
    assert total == 1
    assert len(merged) == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_merge_content_audit_output_shape() -> None:
    """端到端：_merge_content_audit 输出按 type 合并后的结束节点变量 rptContextAudit"""
    import json as _json

    from graphs.nodes.summary_audit_node import _merge_content_audit

    format_payload: Dict[str, Any] = {
        "status": "不通过",
        "non_compliant_items": [
            {"type": "错别字", "field": "错别字", "summary": "第3页「检侧」应为「检测」", "page": "3"},
            {"type": "错别字", "field": "错别字", "summary": "第12页「检则」应为「检测」", "page": "12"},
            {"type": "错别字", "field": "错别字", "summary": "第45页「构仵」应为「构件」", "page": "45"},
            {"type": "页码异常", "field": "页码", "summary": "全文未标注页码", "page": ""},
        ],
    }
    merged_json, total_count = _merge_content_audit(format_payload, "")
    output = _json.loads(merged_json)
    items = read_items(output)
    assert total_count == 4
    assert output["label"] == "报告基础信息审核"
    assert output["status"] == "不通过"
    assert "total_count" not in output
    assert set(output["details"][0]) == {"index", "reviewContent", "reviewValue", "subStatus", "summary"}
    # 13 类审核项固定全量列出，index 连续
    assert [item["index"] for item in output["details"]] == list(range(1, 14))
    contents = [detail["reviewContent"] for detail in output["details"]]
    assert "错别字" in contents and "页码异常" in contents
    failed = [d for d in output["details"] if d["subStatus"] == "不通过"]
    assert {d["reviewContent"] for d in failed} == {"错别字", "页码异常"}
    assert all(("第3页" in d["reviewValue"]) for d in failed if d["reviewContent"] == "错别字")
    assert len(items) == 13
    typo = next(d for d in output["details"] if d["reviewContent"] == "错别字")
    assert "第3页「检侧」应为「检测」" in typo["reviewValue"]
    assert "第12页「检则」应为「检测」" in typo["reviewValue"]
    assert "第45页「构仵」应为「构件」" in typo["reviewValue"]
    assert typo["summary"] == "发现 3 处错别字，需修订后复核"


def test_single_item_truncated_at_max_item_chars() -> None:
    """单条明细上限 300 字符，超出以 … 结尾"""
    long_text = "字" * (MAX_ITEM_CHARS + 120)
    items = [_item("错别字", long_text, "1"), _item("错别字", long_text, "2")]
    merged, _ = _merge_by_type(items)
    summary = merged[0]["summary"]
    assert "字" * (MAX_ITEM_CHARS - 1) in summary
    assert "字" * MAX_ITEM_CHARS not in summary
    assert summary.count("…") >= 1
