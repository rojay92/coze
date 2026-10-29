"""格式审核页码/总页数确定性规则单测（P1：页码类问题不再依赖大模型）"""
from typing import List, Tuple

from graphs.nodes._input_extract_helper import _paginate_by_footer
from graphs.nodes.format_audit_node import _page_missing_items, _page_number_items


def _paged_doc(pages: List[Tuple[str, str]]) -> str:
    """按给定 (正文, 页脚) 构造带【第N页】标记的文本"""
    blocks: List[str] = []
    for index, (body, footer) in enumerate(pages, start=1):
        block = f"【第{index}页】\n{body}"
        if footer:
            block = f"{block}\n{footer}"
        blocks.append(block)
    return "\n\n".join(blocks)


def test_paginate_by_footer_splits_docx_text() -> None:
    """DOCX 文本按页脚标注切分，插入真实页序标记"""
    raw = "封面\n第一页\n第1页 共3页\n第二页\n第2页 共3页\n第三页\n第3页 共3页"
    out = _paginate_by_footer(raw)
    assert out.count("【第1页】") == 1
    assert "【第3页】" in out
    assert "【第4页】" not in out


def test_paginate_by_footer_ignores_short_document() -> None:
    """页脚标注不足 3 处时不切分，避免误判"""
    raw = "正文\n第1页 共2页\n正文2\n第2页 共2页"
    assert _paginate_by_footer(raw) == raw


def test_paginate_by_footer_keeps_existing_markers() -> None:
    """已含【第N页】标记（PDF 路径）时不重复切分"""
    raw = "【第1页】\n正文\n第1页 共3页"
    assert _paginate_by_footer(raw) == raw


def test_page_number_mismatch_detected() -> None:
    """标注页码与实际页序不一致时输出 1 条合并结论"""
    text = _paged_doc([("正文一", "第2页 共3页"), ("正文二", "第3页 共3页"), ("正文三", "第4页 共3页")])
    items = _page_number_items(text)
    assert len(items) == 1
    assert items[0]["type"] == "页码异常"
    assert "不一致" in items[0]["summary"]


def test_total_pages_mismatch_detected() -> None:
    """总页数标注与实际页数不一致时输出 1 条结论"""
    text = _paged_doc([("正文一", "第1页 共9页"), ("正文二", "第2页 共9页"), ("正文三", "第3页 共9页")])
    items = _page_number_items(text)
    assert any("总页数" in item["summary"] for item in items)


def test_missing_footer_all_pages() -> None:
    """所有页都没有页码标注时输出 1 条「均未标注」结论"""
    text = _paged_doc([("正文一", ""), ("正文二", ""), ("正文三", "")])
    items = _page_missing_items(text)
    assert len(items) == 1
    assert "未标注页码" in items[0]["summary"]


def test_missing_footer_partial_pages() -> None:
    """部分页缺页码标注时输出 1 条合并结论"""
    text = _paged_doc([("正文一", "第1页 共3页"), ("正文二", ""), ("正文三", "第3页 共3页")])
    items = _page_missing_items(text)
    assert len(items) == 1
    assert "部分页缺少页码标注" in items[0]["summary"]


def test_long_text_without_any_footer_reported() -> None:
    """无分页标记的长文本且全篇无页码标注时，判为未标注"""
    items = _page_missing_items("正文内容" * 1000)
    assert len(items) == 1
    assert "未标注页码" in items[0]["summary"]


def test_long_text_with_footer_not_reported() -> None:
    """无分页标记但存在页码标注时，不判未标注"""
    assert _page_missing_items("正文内容" * 500 + "\n第1页 共9页\n" + "正文" * 500) == []
