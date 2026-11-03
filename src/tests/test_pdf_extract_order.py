"""PDF 文本层「标签与取值被拆开」的抽取与判定回归用例

覆盖：
1. 孤标签行 + 孤立值行 → 页级文本顺序异常旗标；
2. 同页就近重连能把孤立值补回标签；
3. 全文别处取到值 + 本页顺序异常 → 抑制「字段缺失」条目；
4. 全文别处取到值但本页顺序正常 → 降级待确认并写明另一处取值；
5. 分片生成带【第N页】页锚的模型版正文。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.nodes._doc_slice_helper import build_slices  # noqa: E402
from graphs.nodes._extract_quality_helper import page_quality_report  # noqa: E402
from graphs.nodes._input_extract_helper import _reconnect_lone_labels  # noqa: E402
from graphs.nodes.format_audit_node import _label_value_elsewhere, _resolve_layout_missing  # noqa: E402


def _missing_item(page: str = "3") -> dict:
    return {
        "field": "委托单位",
        "type": "字段缺失",
        "match": "不通过",
        "summary": "第3页“委托单位：”字段后值位为空，存在字段缺失",
        "page": page,
    }


def _order_suspect_quality() -> dict:
    return {
        "status": "可用",
        "pages": [{"page": 3, "flags": ["text_order_suspect"]}],
        "text_order_pages": [3],
    }


def test_order_suspect_page_flagged() -> None:
    """孤标签行（值被挤到别处）+ 孤立短值行 → 打 text_order_suspect"""
    page = "【第1页】\n（报告编号：BA001\n中国建筑第五工程局有限公司\n签字表\n岗位 姓名\n委托单位：\n项目负责人：\n"
    quality = page_quality_report(page, [], None, 0, None)
    assert 1 in quality.get("text_order_pages", [])


def test_reconnect_lone_label_takes_next_value_line() -> None:
    """标签后紧跟孤立值行时，就近重连成「标签：值」"""
    page = "委托单位：\n中国建筑第五工程局有限公司\n项目负责人：娄宏博"
    merged, count = _reconnect_lone_labels(page)
    assert count == 1
    assert "委托单位：中国建筑第五工程局有限公司" in merged


def test_reconnect_skips_when_next_line_is_another_label() -> None:
    """下一行是另一个标签时不猜值，保持原样"""
    page = "委托单位：\n项目负责人：\n工程名称：井湾子家具城C座"
    merged, count = _reconnect_lone_labels(page)
    assert count == 0
    assert "委托单位：" in merged


def test_label_value_elsewhere_finds_value() -> None:
    """全文任意位置的「标签：值」都能取到"""
    text = "【第1页】\n委托单位： 中国建筑第五工程局有限公司\n【第3页】\n委托单位：\n"
    label, value = _label_value_elsewhere(text, ["委托单位"])
    assert label == "委托单位"
    assert value == "中国建筑第五工程局有限公司"


def test_missing_field_suppressed_when_elsewhere_value_and_order_suspect() -> None:
    """别处有值 + 本页文本顺序错乱 → 纯抽取问题，抑制该条"""
    text = "【第1页】\n委托单位：中国建筑第五工程局有限公司\n【第3页】\n委托单位：\n"
    items = _resolve_layout_missing([_missing_item()], {}, _order_suspect_quality(), text)
    assert items == []


def test_missing_field_downgraded_when_elsewhere_value_without_order_flag() -> None:
    """别处有值但本页顺序正常 → 降级待确认，不判不通过"""
    text = "【第1页】\n委托单位：中国建筑第五工程局有限公司\n【第3页】\n委托单位：\n"
    items = _resolve_layout_missing([_missing_item()], {}, {"pages": []}, text)
    assert len(items) == 1
    assert items[0]["match"] == "待确认"
    assert "全文另一处已取到" in items[0]["summary"]


def test_missing_field_kept_when_no_evidence_anywhere() -> None:
    """无处取到值、也无抽取残缺失信号 → 保留不通过"""
    text = "【第3页】\n委托单位：\n项目负责人：\n"
    items = _resolve_layout_missing([_missing_item()], {}, {"pages": []}, text)
    assert len(items) == 1
    assert items[0]["match"] == "不通过"


def test_chunk_carries_page_anchors_for_model() -> None:
    """分片为模型提供带【第N页】锚点的正文，规则正文仍不带锚"""
    text = "【第1页】\n封面内容\n【第2页】\n第二页内容\n"
    chunks, _stats = build_slices(text, fallback_key="t")
    assert chunks
    marked = str(chunks[0]["text_marked"])
    assert "【第1页】" in marked and "【第2页】" in marked
    assert "【第1页】" not in str(chunks[0]["text"])


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
