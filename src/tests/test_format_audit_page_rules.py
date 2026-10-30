"""格式审核页码/总页数确定性规则单测（P1：页码类问题不再依赖大模型）"""
from typing import List, Tuple

from graphs.nodes._doc_slice_helper import build_slices
from graphs.nodes._input_extract_helper import _paginate_by_footer
from graphs.nodes.format_audit_node import (
    _page_missing_items,
    _page_number_items,
    drop_cover_items,
    strip_cover_page,
)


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
    """标注页码与正文页序不一致时输出 1 条合并结论"""
    text = _paged_doc([("正文一", "第2页 共3页"), ("正文二", "第3页 共3页"), ("正文三", "第4页 共3页")])
    items = _page_number_items(text)
    assert len(items) == 1
    assert items[0]["type"] == "页码异常"
    assert "应为" in items[0]["summary"]


def test_page_number_body_offset_ignored() -> None:
    """封面/目录等前置页不计入正文页序：正文第1页标为第1页不应判页码异常"""
    pages: List[Tuple[str, str]] = [("封面", ""), ("目录", ""), ("正文一", "第1页 共3页"), ("正文二", "第2页 共3页"), ("正文三", "第3页 共3页")]
    text = _paged_doc(pages)
    assert _page_number_items(text) == []
    assert _page_missing_items(text) == []


def test_page_number_body_offset_mismatch_reported() -> None:
    """前置页存在时，正文内页码错位仍能报出，并用正文页号描述"""
    pages: List[Tuple[str, str]] = [
        ("封面", ""),
        ("目录", ""),
        ("正文一", "第1页 共3页"),
        ("正文二", "第4页 共3页"),
        ("正文三", "第3页 共3页"),
    ]
    items = _page_number_items(_paged_doc(pages))
    assert len(items) == 1
    assert "正文第2页标为第4页（应为第2页）" in items[0]["summary"]


def test_footer_broken_by_linebreak_not_reported() -> None:
    """文本抽取换行把「第X页 共Y页」拆断时，不判页码异常/缺页码"""
    text = _paged_doc([("正文一", "第1页\n共3页"), ("正文二", "第2页\n共3页"), ("正文三", "第3页\n共3页")])
    assert _page_number_items(text) == []
    assert _page_missing_items(text) == []


def test_total_pages_mismatch_detected() -> None:
    """总页数标注与正文实际页数不一致时输出 1 条结论"""
    text = _paged_doc([("正文一", "第1页 共9页"), ("正文二", "第2页 共9页"), ("正文三", "第3页 共9页")])
    items = _page_number_items(text)
    assert any("总页数" in item["summary"] for item in items)


def test_total_pages_uses_body_page_count() -> None:
    """总页数按正文页数核对：前置页不计入正文实际页数"""
    pages: List[Tuple[str, str]] = [("封面", ""), ("正文一", "第1页 共3页"), ("正文二", "第2页 共3页"), ("正文三", "第3页 共3页")]
    assert _page_number_items(_paged_doc(pages)) == []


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
    assert "缺少页码标注" in items[0]["summary"]


def test_long_text_without_any_footer_reported() -> None:
    """无分页标记的长文本且全篇无页码标注时，判为未标注"""
    items = _page_missing_items("正文内容" * 1000)
    assert len(items) == 1
    assert "未标注页码" in items[0]["summary"]


def test_long_text_with_footer_not_reported() -> None:
    """无分页标记但存在页码标注时，不判未标注"""
    assert _page_missing_items("正文内容" * 500 + "\n第1页 共9页\n" + "正文" * 500) == []


def test_front_matter_pages_do_not_trigger_page_number_error() -> None:
    """封面/目录等前置页无页码时，正文页按正文页序判定，不误报页码异常（提示词：正文第1页=目录后第1页）"""
    text = _paged_doc([("封面", ""), ("目录", ""), ("正文一", "第1页 共3页"), ("正文二", "第2页 共3页"), ("正文三", "第3页 共3页")])
    assert _page_number_items(text) == []
    assert _page_missing_items(text) == []


def test_body_page_offset_applied_to_wrong_page_numbers() -> None:
    """存在 2 页前置页时，正文页脚错标按正文页序报错，页范围使用正文页号"""
    text = _paged_doc([("封面", ""), ("目录", ""), ("正文一", "第1页 共3页"), ("正文二", "第6页 共3页"), ("正文三", "第3页 共3页")])
    items = _page_number_items(text)
    assert len(items) == 1
    assert "正文第2页" in items[0]["summary"]
    assert "应为第2页" in items[0]["summary"]


def test_total_pages_compared_with_body_page_count() -> None:
    """总页数按正文实际页数判定：前置页不计入，故 共3页 视为正确"""
    text = _paged_doc([("封面", ""), ("目录", ""), ("正文一", "第1页 共4页"), ("正文二", "第2页 共4页"), ("正文三", "第3页 共4页")])
    items = _page_number_items(text)
    assert len(items) == 1
    assert "总页数" in items[0]["summary"]
    assert "正文实际总页数是3" in items[0]["summary"]


def test_footer_split_by_newline_not_reported_missing() -> None:
    """文本抽取导致「第X页 共Y页」被换行拆断时，不判页码标注缺失（提示词：OCR/抽取换行不判问题）"""
    text = _paged_doc([("正文一", "第1\n页 共\n2\n页"), ("正文二", "第\n2\n页 共2页")])
    assert _page_missing_items(text) == []
    assert _page_number_items(text) == []


def test_strip_cover_page_removes_first_page_only() -> None:
    """格式审核不审封面：整篇入模前剔除【第1页】封面段，正文页保留"""
    text = _paged_doc([("封面 报告编号：BG001", ""), ("正文一", "第1页 共1页")])
    stripped = strip_cover_page(text)
    assert "封面 报告编号" not in stripped
    assert "正文一" in stripped


def test_drop_cover_items_filters_cover_findings() -> None:
    """封面类问题条目被过滤，正文页问题保留"""
    items = [
        {"field": "报告编号、工程名称", "match": "不通过", "summary": "第1页封面处报告编号、工程名称字段为空", "type": "字段缺失"},
        {"field": "第3章", "match": "不通过", "summary": "‘混泥土强度’→‘混凝土强度’", "type": "错别字"},
    ]
    kept = drop_cover_items(items)
    assert len(kept) == 1
    assert kept[0]["field"] == "第3章"


def test_build_slices_skips_cover_page_when_has_cover() -> None:
    """有封面时分片不包含封面页，页数统计仍按全文"""
    text = _paged_doc([("封面", ""), ("正文一", "第1页 共2页"), ("正文二", "第2页 共2页")])
    chunks, stats = build_slices(text, fallback_key="cover_case", skip_cover=True)
    assert stats["page_count"] == 3
    assert all("封面" not in chunk["text"] for chunk in chunks)
    assert any("正文一" in chunk["text"] for chunk in chunks)


def test_trailing_pages_without_page_label_not_counted_as_body() -> None:
    """封底/签字表等后置页不计入正文：正文 3 页不得算成 5 页"""
    pages = [("封面", ""), ("目录", "")]
    pages += [(f"正文{i}", f"第{i}页 共3页") for i in range(1, 4)]
    pages += [("声明页（无页码）", ""), ("封底（无页码）", "")]
    text = _paged_doc(pages)
    assert _page_number_items(text) == []
    # 后置页缺页码也不得报「页码标注缺失」
    assert _page_missing_items(text) == []


def test_cover_items_with_home_page_wording_are_dropped() -> None:
    """模型把封面写成「报告首页顶部…（第1页）」时同样归封面审核，格式审核不得重复报"""
    items = [
        {"field": "报告编号", "match": "不通过", "type": "字段缺失", "summary": "报告首页顶部报告编号字段为空（第1页）"},
        {"field": "工程名称", "match": "不通过", "type": "字段缺失", "summary": "报告首页顶部工程名称字段为空（第1页）"},
        {"field": "第5章", "match": "不通过", "type": "错别字", "summary": "第5页‘混泥土’→‘混凝土’"},
    ]
    kept = drop_cover_items(items, has_cover=True)
    assert [item["field"] for item in kept] == ["第5章"]


def test_first_page_cover_field_without_keyword_dropped_when_has_cover() -> None:
    """有封面时，只写「第1页页首」的封面条目按封面审核归属剔除（封面整体不属格式审核范围）"""
    items = [
        {"field": "工程名称", "match": "不通过", "type": "字段缺失", "summary": "第1页页首工程名称为空", "page": "1"},
        {"field": "报告标题", "match": "不通过", "type": "内容格式", "summary": "第1页页首标题字号不规范", "page": "1"},
        {"field": "第2章", "match": "不通过", "type": "内容格式", "summary": "正文第5页标题字号不规范", "page": "5"},
    ]
    kept = drop_cover_items(items, has_cover=True)
    assert [item["field"] for item in kept] == ["第2章"]
