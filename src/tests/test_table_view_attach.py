"""表格视图「正文剥离 → 审核侧回挂」链路测试

视图只给审核用：留在字段抽取正文里会把表头（如「单位」）误读成字段值。
"""
from graphs.nodes._table_grid_helper import attach_table_views, split_table_views


def test_split_table_views_strips_body_and_keeps_view() -> None:
    text = (
        "【第1页】\n报告编号：ABC\n\n"
        "【第4页·表格视图】\n| 序号 | 检测项目 | 检测结果 |\n| 2 | 屈服强度 | 325/325 |\n\n"
        "【第4页】\n2 屈服强度 MPa 符合\n"
    )
    body, views = split_table_views(text)
    assert "表格视图" not in body
    assert "325/325" not in body
    assert "报告编号：ABC" in body
    assert "2 屈服强度 MPa 符合" in body
    assert views["4"].startswith("| 序号 |")
    assert "325/325" in views["4"]


def test_split_table_views_without_view_is_noop() -> None:
    text = "【第1页】\n普通正文\n"
    body, views = split_table_views(text)
    assert body == text
    assert views == {}


def test_attach_table_views_by_page_range() -> None:
    chunks = [
        {"page_start": 1, "page_end": 2, "text": "a"},
        {"page_start": 3, "page_end": 5, "text": "b"},
        {"page_start": 6, "page_end": 6, "text": "c"},
    ]
    attach_table_views(chunks, {"4": "| 序号 | 检测项目 |\n| 2 | 屈服强度 |", 1: "| 封面无关 |"})
    assert "【第1页·表格视图】" in chunks[0]["table_view"]
    assert "【第4页·表格视图】" in chunks[1]["table_view"]
    assert "屈服强度" in chunks[1]["table_view"]
    assert "table_view" not in chunks[2]


def test_attach_table_views_ignores_empty_input() -> None:
    chunks = [{"page_start": 1, "page_end": 1, "text": "a"}]
    attach_table_views(chunks, {})
    attach_table_views(chunks, {"x": "非数字页号"})
    assert "table_view" not in chunks[0]
