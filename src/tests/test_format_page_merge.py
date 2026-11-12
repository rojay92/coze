"""报告格式审核：页码类问题必须聚合为一条，避免逐页罗列。"""

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes.format_audit_node import _page_number_items, _to_content_payload


def _build_pages(total: int, printed_page, declared_total) -> str:
    """构造带【第N页】标记的报告文本，printed_page 决定页脚标注页码。"""
    parts = []
    for index in range(1, total + 1):
        printed = printed_page(index)
        parts.append(f"【第{index}页】\n第{index}部分正文内容，检测数据记录完整。\n第{printed}页 共{declared_total}页\n")
    return "\n".join(parts)


def test_correct_page_numbers_produce_no_items():
    text = _build_pages(30, lambda i: i, 30)
    assert _page_number_items(text) == []


def test_wrong_page_numbers_collapse_into_single_item():
    # 每页页脚都错标为同一页，此处共 60 页
    text = _build_pages(60, lambda i: 1, 60)
    items = _page_number_items(text)
    assert len(items) == 1
    item = items[0]
    assert item["field"] == "页码"
    assert item["type"] == "页码异常"
    assert "共59处" in item["summary"]
    assert "正文第2-60页" in item["summary"]


def test_wrong_total_pages_collapse_into_single_item():
    text = _build_pages(50, lambda i: i, 99)
    items = _page_number_items(text)
    assert len(items) == 1
    assert "总页数" in items[0]["summary"]
    assert "99" in items[0]["summary"]
    assert "50" in items[0]["summary"]


def test_merge_layer_collapses_model_per_page_items():
    payload = {
        "status": "不通过",
        "non_compliant_items": [
            {"field": f"第{index}页", "type": "页码异常", "match": "不通过", "summary": f"本页实际为第{index}页，页码不一致"}
            for index in range(1, 11)
        ],
    }
    result = _to_content_payload(payload)
    details = result["details"]
    assert len(details) == 11  # 11 类审核项固定全量列出
    target = next(d for d in details if d["reviewContent"] == "页码异常")
    assert target["subStatus"] == "不通过"
    # 页范围与每页明细全量保留在 reviewValue 中（合并成 1 条，不省略）
    assert "共10处" in target["reviewValue"]
    assert "涉及正文第1-10页" in target["reviewValue"]
    assert "本页实际为第1页" in target["reviewValue"]
    assert "本页实际为第10页" in target["reviewValue"]


def test_merge_layer_keeps_distinct_types():
    payload = {
        "status": "不通过",
        "non_compliant_items": [
            {"field": "第1页", "type": "页码异常", "match": "不通过", "summary": "页码错误"},
            {"field": "第2页", "type": "页码异常", "match": "不通过", "summary": "页码错误2"},
            {"field": "检测依据", "type": "章节缺失", "match": "不通过", "summary": "缺少检测依据章节"},
        ],
    }
    result = _to_content_payload(payload)
    details = result["details"]
    assert len(details) == 11  # 11 类审核项固定全量列出
    hit = {d["reviewContent"]: d for d in details}
    assert hit["页码异常"]["subStatus"] == "不通过"
    assert hit["章节缺失"]["subStatus"] == "不通过"
    assert "页码错误" in hit["页码异常"]["reviewValue"]
    assert "缺少检测依据章节" in hit["章节缺失"]["reviewValue"]
    assert [d["index"] for d in details] == list(range(1, 12))
