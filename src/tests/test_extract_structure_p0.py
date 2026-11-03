"""P0 结构抽取回归：表格网格装配、锚点片段去重与边界、字段回验"""
import sys

sys.path.insert(0, "src")

from graphs.nodes._layout_extract_helper import (
    _clean_cell,
    _join_open_brackets,
    _merge_grid_rows,
    _pdf_table_page_numbers,
    normalize_layout_text,
)
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._verify_helper import verify_fields


def test_grid_header_columns_keep_row_pairing():
    """表头列模式：仪器名称/型号/唯一性编号 必须来自同一行（修复文本线性化导致的错配）"""
    rows = [
        ["项数", "仪器名称", "测试项目", "仪器型号", "唯一性编号"],
        ["1", "激光测距仪", "建筑平面示意图", "LM60", "ZDJC-3370"],
        ["2", "钢卷尺", "建筑平面示意图、裂缝长度", "5M", "ZDJC-F2771"],
    ]
    fields: dict = {}
    _merge_grid_rows(rows, fields)
    assert fields["仪器名称"] == ["激光测距仪", "钢卷尺"]
    assert fields["仪器型号"] == ["LM60", "5M"]
    assert fields["唯一性编号"] == ["ZDJC-3370", "ZDJC-F2771"]
    record_key: str = "表格记录:项数/仪器名称/测试项目/仪器型号"
    assert record_key in fields
    assert "仪器名称=钢卷尺" in fields[record_key][1]


def test_grid_kv_table_pairs_label_with_value():
    """「项目/内容」两列表：按行做标签-值配对"""
    rows = [
        ["项目", "内容"],
        ["结构形式", "框架结构"],
        ["层数", "地上4层"],
    ]
    fields: dict = {}
    _merge_grid_rows(rows, fields)
    assert fields["结构形式"] == ["框架结构"]
    assert fields["层数"] == ["地上4层"]


def test_grid_cell_watermark_space_removed():
    """单元格字间空格（水印导致）归一后表头仍可读"""
    rows = [["唯 性编号", "备注"], ["ZDJC-3370", "2027/02/25"]]
    fields: dict = {}
    _merge_grid_rows(rows, fields)
    assert fields["唯性编号"] == ["ZDJC-3370"]


def test_pdf_table_pages_pick_keyword_and_lone_label_pages():
    """候选表格页：命中章节关键词或存在多个孤标签行"""
    text = (
        "【第1页】\n封面：某某报告\n\n"
        "【第2页】\n仪器设备一览表\n\n"
        "【第3页】\n委托单位：\n收样日期：\n\n"
        "【第4页】\n缺陷描述照片\n"
    )
    pages = _pdf_table_page_numbers(text, 4)
    assert 2 in pages and 3 in pages
    assert 4 not in pages


def test_excerpt_drops_repeated_header_and_keeps_page_coverage():
    """重复页眉只保留一次；末页字段不因预算上限被整段丢弃"""
    header: str = "报告编号：BA001JD04260110 共251页"
    pages: list = []
    for page_no in range(1, 41):
        pages.append(f"【第{page_no}页】\n{header}")
        pages.append(f" 检测依据：GB/T {50000 + page_no}-2017")
        pages.append("  结构形式                  框架结构")
    text: str = "\n\n".join(pages)
    excerpt: str = field_level_excerpt(text, head_chars=500, tail_chars=300, anchor_chars=2000)
    assert excerpt.count("BA001JD04260110") == 1
    assert "【第40页】" in excerpt or "GB/T 50040-2017" in excerpt
    for line in excerpt.splitlines():
        if not line or line.startswith("【第") or line.startswith("====="):
            continue
        content: str = line.split(": ", 1)[-1] if line.startswith("【") else line
        assert content in text, f"片段出现被切断或拼凑的行: {line}"


def test_verify_fields_marks_hallucination_and_page():
    """值能逐字命中（含换行/空格差异）则通过并给出页码；命中不到判未通过"""
    source: str = "【第2页】\n工程名称：井湾子家具城C 座\n\n【第5页】\n委托单位：中大智能科技\n"
    data: dict = {
        "engName": "井湾子家具城C座",
        "entrustUnit": "中大智能科技",
        "issueDate": "2026-02-26",
    }
    result: dict = verify_fields(data, source)
    fields: dict = result["fields"]
    assert fields["engName"]["verified"] is True
    assert fields["engName"]["page"] == 2
    assert fields["entrustUnit"]["page"] == 5
    assert fields["issueDate"]["verified"] is False
    assert result["summary"]["verified"] == 2
    assert result["summary"]["unverified"] == 1


def test_verify_date_variants_and_derived_skip():
    """日期写法归一后应命中原文；派生字段（reportId）不计入命中率"""
    source: str = "【第3页】\n签发日期：2026年2月26日\n"
    data: dict = {"issueDate": "2026-02-26", "reportId": "RPf05d843a54fa73d7"}
    result: dict = verify_fields(data, source)
    assert result["fields"]["issueDate"]["verified"] is True
    assert result["fields"]["issueDate"]["page"] == 3
    assert result["summary"]["skipped"] == 1
    assert result["summary"]["pass_ratio"] == 1.0


def test_match_field_rejects_shared_prefix_but_keeps_watermark_noise():
    """同前缀字段不能互撞（检测日期/检测类别）；水印插字（唯性编号一）仍应命中"""
    from graphs.nodes._layout_extract_helper import match_field

    fields: dict = {
        "唯性编号一": ["ZDJC-3370"],
        "检测日期": ["2026-02-26"],
        "检测类别": ["委托检测"],
        "线路长度": ["5.2km"],
    }
    assert match_field(fields, "唯一性编号")[1] == "ZDJC-3370"
    assert match_field(fields, "检测类别")[1] == "委托检测"
    assert match_field(fields, "检测项目")[1] == ""
    assert match_field(fields, "线路长约")[1] == "5.2km"


def test_numeric_cells_are_never_glued_by_bracket_repair():
    """回归：未闭合括号续行拼接时，纯数字单元格行不得被粘连（1 + 199 → 1199）"""
    lines = ["序号", "（详见附图", "1", "199"]
    joined = _join_open_brackets(list(lines))
    assert "1199" not in "\n".join(joined)
    assert "1" in joined and "199" in joined

    normalized = normalize_layout_text("序号\n（详见附图\n1\n199")
    assert "1199" not in normalized


def test_multi_line_cell_keeps_token_separator():
    """回归：单元格内换行不得把两个数字粘成一个数（1\\n199 → 1199）"""
    assert _clean_cell("1\n199") == "1 199"
    assert "1199" not in _clean_cell("1\n199")
