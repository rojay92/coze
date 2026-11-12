"""页图定向核对（P1）与「未核实空槽 → 待确认」降级（P0）单测

覆盖：
1. 页图核对命中 → 回填并标注来源；
2. 视觉通道返回不合理内容（空/无法确认/超长）→ 不回填，保留待核实；
3. 页图渲染真实可用（assets/mock/test_report.pdf），非法页序安全返回空；
4. 未核实空槽页被抽取自检标记 → 空括号条目降「待确认」；
5. 无任何残缺信号时，真漏填仍判「不通过」（防止降级扩大化）。
"""
import os

import pytest

from utils.file.file import File
from graphs.nodes._audit_item_schema import read_items
from graphs.nodes._extract_quality_helper import (
    find_empty_slots,
    page_quality_report,
    verify_and_fill_empty_slots,
)
from graphs.nodes._input_extract_helper import render_pdf_page_png, _parse_slot_inner
from graphs.nodes.format_audit_node import _to_content_payload, _rule_based_items

BASE_LINE = "【第1页】\n万家丽路南侧，全线长度约 9981.918 米（含 ），电力隧道全线沿韶山路布置。"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PDF_PATH = "assets/mock/test_report.pdf"


def _stub_verifier(inner: str):
    """构造页图核对桩：模拟视觉通道返回值（生产代码不 mock，仅单测注入）"""

    def _verify(page_no: int, anchor: str, hint: str) -> str:
        _ = (page_no, anchor, hint)
        return inner

    return _verify


def test_page_verifier_fills_slot_and_marks_source():
    """视觉通道取到内容 → 回填，并标注来源为页图核对"""
    slots = find_empty_slots(BASE_LINE)
    assert len(slots) == 1
    result = verify_and_fill_empty_slots(BASE_LINE, [], slots, page_verifier=_stub_verifier("盾构井"))
    assert result["fill_count"] == 1
    assert "（含盾构井）" in str(result["text"])
    assert "页图核对" in str(result["fixes"][0]["source"])
    assert find_empty_slots(str(result["text"])) == []


@pytest.mark.parametrize("bad_inner", ["", "无法确认", "空", "该页括号内没有看到任何文字内容请人工核对确认谢谢"])
def test_page_verifier_rejects_unreasonable_inner(bad_inner):
    """视觉通道返回空/无法确认/超长 → 一律不回填，保留待核实"""
    slots = find_empty_slots(BASE_LINE)
    result = verify_and_fill_empty_slots(BASE_LINE, [], slots, page_verifier=_stub_verifier(bad_inner))
    assert result["fill_count"] == 0
    assert result["unresolved"]
    assert result["unresolved"][0]["page"] == 1


def test_page_verifier_exception_does_not_break_flow():
    """视觉通道异常不得影响主流程，降级为未核实"""
    slots = find_empty_slots(BASE_LINE)

    def _boom(page_no: int, anchor: str, hint: str) -> str:
        raise RuntimeError("模型超时")

    result = verify_and_fill_empty_slots(BASE_LINE, [], slots, page_verifier=_boom)
    assert result["fill_count"] == 0
    assert result["unresolved"]


def test_render_pdf_page_png_renders_real_page():
    """真实 PDF 渲染：返回合法 PNG；越界页序与非法文件返回空字节"""
    if not os.path.exists(PDF_PATH):
        pytest.skip(f"缺少测试用 PDF：{PDF_PATH}（不影响审核逻辑）")
    file_obj = File(url=PDF_PATH, file_type="document")
    png = render_pdf_page_png(file_obj, 1)
    assert png.startswith(PNG_MAGIC)
    assert len(png) > 1000
    assert render_pdf_page_png(file_obj, 999) == b""
    assert render_pdf_page_png(file_obj, 0) == b""


def test_parse_slot_inner_handles_json_and_plain_text():
    """页图核对返回解析：JSON / 代码块 / 纯文本首行"""
    assert _parse_slot_inner('{"inner": "盾构井"}') == "盾构井"
    assert _parse_slot_inner('```json\n{"inner": "检查井"}\n```') == "检查井"
    assert _parse_slot_inner("盾构井") == "盾构井"
    assert _parse_slot_inner("") == ""


def test_quality_marks_unverified_slot_page():
    """未核实空槽所在页被标记 unverified_slot 并计入可疑页"""
    slots = find_empty_slots(BASE_LINE)
    quality = page_quality_report(BASE_LINE, [], slots, 0, slots)
    assert "unverified_slot" in quality["pages"][0]["flags"]
    assert 1 in quality["suspect_pages"]
    assert quality["unverified_slot_count"] == 1
    assert "待核实空槽" in quality["summary"]


def test_unverified_slot_item_suppressed_on_unverified_page():
    """空括号条目所在页被标记「待核实空槽」→ 整页抽取不可靠，抑制该条（不留待确认噪音）"""
    slots = find_empty_slots(BASE_LINE)
    quality = page_quality_report(BASE_LINE, [], slots, 0, slots)
    payload = _to_content_payload({"审核内容": []}, extra_items=_rule_based_items(BASE_LINE), table_fields={}, extraction_quality=quality)
    # 条目被抑制后仍固定列出 11 类审核项，全部为「未发现/通过」
    assert len(payload["details"]) == 11
    assert all(d["reviewValue"] == "未发现" for d in payload["details"])
    assert all(d["subStatus"] == "通过" for d in payload["details"])
    assert payload["status"] == "通过"


def test_true_missing_still_fails_without_residual_signal():
    """无残缺信号（页质量干净）时，空槽仍判不通过，避免降级扩大化"""
    clean_quality = page_quality_report(BASE_LINE, [], find_empty_slots(BASE_LINE), 0, None)
    clean_quality["pages"][0]["flags"] = []
    clean_quality["suspect_pages"] = []
    payload = _to_content_payload({"审核内容": []}, extra_items=_rule_based_items(BASE_LINE), table_fields={}, extraction_quality=clean_quality)
    details = payload["details"]
    assert len(details) == 11
    failed = [d for d in details if d["subStatus"] == "不通过"]
    assert failed and "空括号" in failed[0]["reviewValue"]
