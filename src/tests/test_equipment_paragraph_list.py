"""仪器清单「段落式顿号列表」+「台账栏位名」回归（BGLQ11260389）

问题现场：报告 1.4 主检仪器设备写成
「电热鼓风恒温干燥箱(ZDJC-4579)、电热鼓风恒温干燥箱(ZDJC-4580)、标准恒温水
浴（ZDJC-4673）、…」这样的顿号长段落（PDF 折行会把名称切断），
既不是表格网格、也不是「一行一台」，导致 18 台仪器全部漏抽；
下游 LIMS 只拿到「厂名/产地」「品种标、号/规格」两条栏位名，逐台输出「待确认」。
"""

import os
import sys
from typing import Dict, List

import pytest

WORKSPACE = os.getenv("COZE_WORKSPACE_PATH", "/workspace/projects")
SRC = os.path.join(WORKSPACE, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from graphs.nodes._anchor_helper import field_level_excerpt  # noqa: E402
from graphs.nodes._equipment_extract_helper import (  # noqa: E402
    dedup_pairs,
    is_field_label,
    merge_equipment,
    regex_extract,
)
from graphs.nodes._field_assembler import (  # noqa: E402
    _build_equipment,
    _build_equipment_from_text,
    is_equipment_label,
)

PARAGRAPH = (
    "电热鼓风恒温干燥箱(ZDJC-4579)、电热鼓风恒温干燥箱(ZDJC-4580)、标准恒温水\n"
    "浴（ZDJC-4673）、电热恒温水浴（ZDJC-4648）、电子天平(ZDJC-4633)、电子力学静\n"
    "水平天平(ZDJC-4695)、沥青混合料理论最大相对密度试验器(ZDJC-4677)、自动混合料拌\n"
    "和机（ZDJC-4678）、马歇尔击实仪（ZDJC-4672）、数显自动马歇尔稳定度测定仪\n"
    "（ZDJC-4674）、数显游标卡尺（ZDJC-F3486）、气动型车载试样成型机（ZDJC-4676）、\n"
    "自动车载试验仪（ZDJC-4675）、低温试验箱（ZDJC-4589）、20kN微机控制电子万能\n"
    "试验机（ZDJC-4690）、低温试验箱（ZDJC-4592）、沥青混合料弯曲试验机(ZDJC-4764)、\n"
    "沥青混合料渗水系数测定仪（ZDJC-4536）。"
)
EXPECTED_CODES: List[str] = [
    "ZDJC-4579", "ZDJC-4580", "ZDJC-4673", "ZDJC-4648", "ZDJC-4633", "ZDJC-4695",
    "ZDJC-4677", "ZDJC-4678", "ZDJC-4672", "ZDJC-4674", "ZDJC-F3486", "ZDJC-4676",
    "ZDJC-4675", "ZDJC-4589", "ZDJC-4690", "ZDJC-4592", "ZDJC-4764", "ZDJC-4536",
]

REPORT_TEXT = "【第1页】\n检测报告\n报告编号：BGLQ11260389\n【第8页】\n1.4 主检仪器设备\n" + PARAGRAPH + "\n\n1.5 检测依据\nGB/T 50081-2019\n"


def test_paragraph_list_codes_all_extracted() -> None:
    """段落式仪器清单：18 台全部还原，名称与编号配对正确"""
    items = _build_equipment_from_text(REPORT_TEXT)
    assert [item["no"] for item in items] == EXPECTED_CODES


def test_paragraph_list_names_joined_across_wrapped_lines() -> None:
    """PDF 折行把名称切断时（标准恒温水/浴）按语义拼接，不留残片与空格"""
    names: Dict[str, str] = {item["no"]: item["name"] for item in _build_equipment_from_text(REPORT_TEXT)}
    assert names["ZDJC-4673"] == "标准恒温水浴"
    assert names["ZDJC-4580"] == "电热鼓风恒温干燥箱"
    assert names["ZDJC-F3486"] == "数显游标卡尺"
    assert names["ZDJC-4690"] == "20kN微机控制电子万能试验机"
    for name in names.values():
        assert " " not in name
        assert "、" not in name


def test_label_names_are_not_instruments() -> None:
    """台账栏位名不是仪器：复合标签逐词判定，真实仪器名不被误杀"""
    for label in ("厂名/产地", "品种标、号/规格", "规格型号", "检测日期", "唯一性编号", "仪器名称"):
        assert is_equipment_label(label) is True
        assert is_field_label(label) is True
    for name in ("电热鼓风恒温干燥箱", "数显游标卡尺", "20kN微机控制电子万能试验机", "标准恒温水浴"):
        assert is_equipment_label(name) is False
        assert is_field_label(name) is False


def test_grid_with_bare_instrument_header() -> None:
    """表头只写「仪器」时：名称列可用，编号/型号列不得被同一列顶替，栏位行丢弃"""
    tables = [
        {
            "page": 7,
            "headers": ["仪器", "检测日期", "检定有效期", "结论", "说明"],
            "rows": [
                ["厂名/产地", "2026-11-15", "-", "待确认", "x"],
                ["品种标、号/规格", "2026-11-15", "-", "待确认", "x"],
                ["电热鼓风恒温干燥箱", "2026-11-15", "2027-11-14", "合格", "y"],
            ],
        }
    ]
    records = _build_equipment(tables)
    assert records == [{"name": "电热鼓风恒温干燥箱", "no": "", "model": "", "page": 7}]


def test_standard_equipment_grid_unchanged() -> None:
    """标准三列表头（名称/唯一性编号/型号）行为保持不变"""
    tables = [
        {
            "page": 3,
            "headers": ["仪器名称", "唯一性编号", "型号"],
            "rows": [["电子天平", "ZDJC-4633", "FA2004"]],
        }
    ]
    assert _build_equipment(tables) == [
        {"name": "电子天平", "no": "ZDJC-4633", "model": "FA2004", "page": 3}
    ]


def test_paragraph_enters_llm_excerpt_in_middle_of_document() -> None:
    """1.4 主检仪器设备在报告第 8 页（中段）时，锚点片段必须带上整段清单"""
    padding = ("本页为检测数据正文，内容仅用于填充篇幅。" * 40 + "\n") * 12
    doc = (
        "【第1页】\n检测报告\n报告编号：BGLQ11260389\n"
        + padding
        + "【第8页】\n1.4 主检仪器设备\n"
        + PARAGRAPH
        + "\n\n1.5 检测依据\nGB/T 50081-2019\n"
        + padding
    )
    excerpt = field_level_excerpt(doc, head_chars=2400, tail_chars=600, anchor_chars=3000)
    assert "主检仪器设备" in excerpt
    assert "ZDJC-4579" in excerpt
    assert "ZDJC-4536" in excerpt


def test_origin_side_regex_matches_report_side_names() -> None:
    """原始记录侧正则先验与报告侧段落解析结果一致（避免一致性审核误报名称不一致）"""
    origin: Dict[str, str] = {pair["no"]: pair["name"] for pair in dedup_pairs(regex_extract(REPORT_TEXT))}
    report: Dict[str, str] = {item["no"]: item["name"] for item in _build_equipment_from_text(REPORT_TEXT)}
    assert origin == report
    assert list(origin.keys()) == EXPECTED_CODES


def test_merge_equipment_drops_label_rows() -> None:
    """合并兜底时，无编号的栏位名条目不得进入仪器清单"""
    merged = merge_equipment(
        [],
        [
            {"name": "厂名/产地", "no": ""},
            {"name": "品种标、号/规格", "no": ""},
            {"name": "电子天平", "no": "ZDJC-4633"},
        ],
    )
    assert merged == [{"name": "电子天平", "no": "ZDJC-4633"}]
