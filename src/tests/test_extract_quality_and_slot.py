"""抽取质量与空槽核实单测：空槽结构化定位 / 第二通道回填 / 配平感知版式还原 / 可疑页降级"""
import io
import os
import zipfile

import pytest

from utils.file.file import File
from graphs.nodes._extract_quality_helper import (
    find_empty_slots,
    page_quality_report,
    verify_and_fill_empty_slots,
)
from graphs.nodes._layout_extract_helper import normalize_layout_text
from graphs.nodes._input_extract_helper import extract_docx_full_text, collect_alt_texts
from graphs.nodes.format_audit_node import _resolve_layout_missing

BASE_LINE = "万家丽路南侧，全线长度约9981.918米（含 ），电力隧道全线沿韶山路布置。"
ALT_LINE = "万家丽路南侧，全线长度约9981.918米（含盾构井），电力隧道全线沿韶山路布置。"


def test_find_empty_slots_only_hits_empty_bracket():
    """括号内有内容不判空槽；括号内为空才定位为空槽"""
    assert find_empty_slots(ALT_LINE) == []
    slots = find_empty_slots(BASE_LINE)
    assert len(slots) == 1
    assert slots[0]["hint"] == "含"
    assert "含" in str(slots[0]["line"])


def test_find_empty_slots_records_page():
    """带页标记时记录页码，供审核侧按页降级"""
    text = "【第3页】\n" + BASE_LINE
    slots = find_empty_slots(text)
    assert slots and slots[0]["page"] == 3


def test_verify_and_fill_from_alt_channel():
    """第二通道同锚点、同引导词时回填括号内容，空槽消失"""
    repair = verify_and_fill_empty_slots(BASE_LINE, [ALT_LINE])
    assert repair["fill_count"] == 1
    text = str(repair["text"])
    assert "盾构井" in text
    assert find_empty_slots(text) == []
    fix = repair["fixes"][0]
    assert fix["before"] == "（含 ）"
    assert fix["after"] == "（含盾构井）"


def test_verify_keeps_slot_when_alt_has_no_evidence():
    """第二通道没有对应内容时不猜内容，空槽原样保留"""
    repair = verify_and_fill_empty_slots(BASE_LINE, ["检测报告编号：JC-2024-001"])
    assert repair["fill_count"] == 0
    assert str(repair["text"]) == BASE_LINE
    assert len(repair["unresolved"]) == 1


def test_verify_requires_same_hint():
    """引导词不一致（含 vs 共）时不回填，避免张冠李戴"""
    alt = "万家丽路南侧，全线长度约9981.918米（共盾构井），电力隧道全线沿韶山路布置。"
    repair = verify_and_fill_empty_slots(BASE_LINE, [alt])
    assert repair["fill_count"] == 0


def test_normalize_joins_balanced_bracket_but_keeps_empty_bracket():
    """括号内容完整时拼回；括号内为空时保留原样交自检，不洗成标准空括号"""
    joined = normalize_layout_text("全线长度约9981.918米（含\n盾构井），电力隧道。")
    assert "（含盾构井）" in joined

    kept = normalize_layout_text("全线长度约9981.918米（含 \n），电力隧道。")
    assert "盾构井" not in kept
    assert "（含" in kept


def test_page_quality_report_flags_suspect_pages():
    """括号不配平 / 第二通道更完整的页被标记为可疑页"""
    text = "【第1页】\n全线长度约9981.918米（含盾构井，电力隧道全线沿韶山路布置。\n【第2页】\n正常内容，无异常。"
    alt = "【第2页】\n正常内容，无异常，但第二通道多出一大段本页文字。"
    report = page_quality_report(text, [alt])
    assert 1 in report["suspect_pages"] or 2 in report["suspect_pages"]
    flags = {entry["page"]: entry["flags"] for entry in report["pages"]}
    assert "bracket_imbalance" in flags.get(1, [])


def test_resolve_layout_missing_downgrades_on_suspect_page():
    """可疑页上的空括号条目降为待确认，正常页仍维持不通过"""
    item = {
        "field": "空括号/空项",
        "type": "格式异常",
        "match": "不通过",
        "summary": "第1页“全线长度约9981.918米（含 ）出现空括号/空项，疑似内容漏填",
    }
    quality = {"pages": [{"page": 1, "flags": ["bracket_imbalance"]}]}
    resolved = _resolve_layout_missing([item], {}, quality)
    assert resolved[0]["match"] == "待确认"
    assert "抽取" in str(resolved[0]["summary"])

    keep = _resolve_layout_missing([item], {}, {"pages": [{"page": 2, "flags": ["bracket_imbalance"]}]})
    assert keep[0]["match"] == "不通过"


def _write_min_docx(path: str, body_xml: str) -> None:
    """构造只含 document.xml 的最小 docx，供第二通道解析使用"""
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)


def test_extract_docx_full_text_covers_revision_link_textbox(tmp_path):
    """第二通道覆盖修订插入、超链接、文本框，表格按「单元格 | 单元格」输出"""
    body_xml = (
        "<w:p><w:r><w:t>全线长度约9981.918米（含</w:t></w:r>"
        "<w:ins><w:r><w:t>盾构井</w:t></w:r></w:ins>"
        "<w:r><w:t>），电力隧道。</w:t></w:r></w:p>"
        "<w:p><w:hyperlink><w:r><w:t>超链接文字</w:t></w:r></w:hyperlink></w:p>"
        "<w:p><w:r><w:pict><w:txbxContent><w:p><w:r><w:t>文本框内容</w:t></w:r></w:p>"
        "</w:txbxContent></w:pict></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>委托单位</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>某某检测有限公司</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    )
    path = os.path.join(str(tmp_path), "sample.docx")
    _write_min_docx(path, body_xml)
    text = extract_docx_full_text(File(url=path, file_type="document"))
    assert "盾构井" in text
    assert "超链接文字" in text
    assert text.count("文本框内容") == 1
    assert "委托单位 | 某某检测有限公司" in text


def test_collect_alt_texts_skips_identical_channel(tmp_path):
    """第二通道与主通道内容一致时丢弃，避免自我印证"""
    body_xml = "<w:p><w:r><w:t>相同内容</w:t></w:r></w:p>"
    path = os.path.join(str(tmp_path), "same.docx")
    _write_min_docx(path, body_xml)
    file_obj = File(url=path, file_type="document")
    assert collect_alt_texts(file_obj, "相同内容") == []
    assert collect_alt_texts(file_obj, "不同的主通道内容") == ["相同内容"]


def test_collect_alt_texts_returns_empty_for_missing_file():
    """文件为空时返回空通道列表，不抛异常"""
    assert collect_alt_texts(None, "任意文本") == []
