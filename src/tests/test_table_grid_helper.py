"""表格网格还原与数值回查的回归用例

覆盖本次修复的关键场景：
1. 检测结果列上下两个试件值（325 / 325）应还原为 325/325，不能被拆走；
2. 表格页渲染出 Markdown 表格视图，让模型看到列边界；
3. 技术要求列的比较值（≥300）不得被当成实测值；
4. 纯文本回查能取到项目名附近数值，缺值时取不到；
5. 「结果列无实测数值」条目在原文有值时应降级待确认，真缺失时保留不通过。
"""

from typing import Any, Dict, List

from graphs.nodes._table_grid_helper import (
    build_page_grid,
    page_text_of,
    render_page_table_view,
    result_column_value,
    row_numbers_in_text,
)
from graphs.nodes.format_audit_node import _result_value_recall_items

HEADER_Y: float = 100.0
ROW_STEP: float = 40.0
# 列坐标区间：(x0, x1)
COL_X: Dict[str, tuple] = {
    "seq": (50.0, 80.0),
    "item": (90.0, 165.0),
    "unit": (170.0, 205.0),
    "requirement": (210.0, 265.0),
    "result": (270.0, 335.0),
    "judge": (340.0, 405.0),
}


class FakePage:
    """模拟 pymupdf 页面的 get_text('blocks') 输出"""

    def __init__(self, blocks: List[tuple]) -> None:
        self._blocks = blocks

    def get_text(self, mode: str = "blocks") -> List[tuple]:
        if mode != "blocks":
            return []
        return self._blocks


def _block(col: str, y: float, text: str, height: float = 14.0) -> tuple:
    x0, x1 = COL_X[col]
    return (x0, y, x1, y + height, text, 0, 0)


def _report_page(second_result: str = "325\n325") -> FakePage:
    """构造一页检测结果表：表头 + 屈服强度（结果列两个试件值）+ 抗拉强度"""
    blocks: List[tuple] = [
        _block("seq", HEADER_Y, "序号"),
        _block("item", HEADER_Y, "检测项目"),
        _block("unit", HEADER_Y, "单位"),
        _block("requirement", HEADER_Y, "技术要求"),
        _block("result", HEADER_Y, "检测结果"),
        _block("judge", HEADER_Y, "单项判定"),
        # 屈服强度：序号/项目/单位/技术要求 垂直居中于两行试件值之间
        _block("seq", HEADER_Y + ROW_STEP + 14, "2"),
        _block("item", HEADER_Y + ROW_STEP + 14, "屈服强度"),
        _block("unit", HEADER_Y + ROW_STEP + 14, "MPa"),
        _block("requirement", HEADER_Y + ROW_STEP + 14, "≥300"),
        _block("result", HEADER_Y + ROW_STEP, second_result, height=28.0),
        _block("judge", HEADER_Y + ROW_STEP + 14, "符合"),
        # 抗拉强度
        _block("seq", HEADER_Y + ROW_STEP * 2.5 + 14, "3"),
        _block("item", HEADER_Y + ROW_STEP * 2.5 + 14, "抗拉强度"),
        _block("unit", HEADER_Y + ROW_STEP * 2.5 + 14, "MPa"),
        _block("requirement", HEADER_Y + ROW_STEP * 2.5 + 14, "≥420"),
        _block("result", HEADER_Y + ROW_STEP * 2.5, "480\n480", height=28.0),
        _block("judge", HEADER_Y + ROW_STEP * 2.5 + 14, "符合"),
    ]
    return FakePage(blocks)


def test_grid_merges_multi_specimen_result_values() -> None:
    grid = build_page_grid(_report_page())
    assert grid is not None
    assert result_column_value(grid, "屈服强度") == "325/325"
    assert result_column_value(grid, "抗拉强度") == "480/480"


def test_render_table_view_contains_header_and_values() -> None:
    view = render_page_table_view(_report_page())
    assert "检测结果" in view
    assert "325" in view
    assert view.count("---") >= 3


def test_row_numbers_ignore_requirement_values() -> None:
    text = "2 屈服强度 MPa ≥300 325\n符合\n325"
    numbers = row_numbers_in_text(text, "屈服强度")
    assert "325" in numbers
    assert "300" not in numbers


def test_page_text_of_keeps_table_view_block() -> None:
    report_text = (
        "【第3页】\n正文\n\n【第4页】\n2 屈服强度\n\n【第4页·表格视图】\n| 序号 | 检测结果 |\n| --- | --- |\n| 2 | 325/325 |\n\n【第5页】\n后续"
    )
    page4 = page_text_of(report_text, 4)
    assert "屈服强度" in page4
    assert "325/325" in page4
    assert "后续" not in page4


def _data_gap_item() -> Dict[str, Any]:
    return {
        "index": 1,
        "field": "格式异常",
        "type": "格式异常",
        "match": "不通过",
        "summary": "第4页检测结果表序号2（屈服强度）检测结果列无实测数值，仅标注符合",
    }


def test_recall_downgrades_when_text_has_value() -> None:
    report_text = "【第4页】\n2 屈服强度 MPa ≥300 325\n符合\n325\n"
    items = _result_value_recall_items([_data_gap_item()], {}, report_text)
    assert items[0]["match"] == "待确认"
    assert "325" in str(items[0]["summary"])


def test_recall_keeps_real_missing() -> None:
    report_text = "【第4页】\n2 屈服强度 MPa ≥300 空\n符合\n"
    items = _result_value_recall_items([_data_gap_item()], {}, report_text)
    assert items[0]["match"] == "不通过"
