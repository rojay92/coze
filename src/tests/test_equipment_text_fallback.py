"""仪器设备抽取回归：无表格网格 / 单元格逐行排列 / 无编号仪器

背景（BTL-SDX002-260048）：扫描件报告里「五、探测设备 表5-1 仪器设备投入一览表」
既没有矢量框线（lines 策略识别不到网格），文本层又把每个单元格拆成独立行，
导致 equipment 候选为空、模型片段也不含该表格，最终三台仪器全部漏抽。

这里锁定三条修复口径：
1. lines 策略无结果时回退 text 策略（多列 + 表头关键词收口）；
2. 文本层「序号 / 名称 / 型号 / 产地 / 编号」逐行排列也能还原一台一条；
3. 唯一性编号为「/」的仪器仍要输出（no 为空），不能整条丢弃。
"""
from typing import Any, Dict, List

import pymupdf

from graphs.nodes import _layout_extract_helper as layout
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._field_assembler import _normalize_equipment_no, build_candidates
from utils.file.file import File

TABLE_OCR_TEXT = """【第14页】
五、探测设备
表5-1 仪器设备投入一览表
序号
仪器设备
型号
产地
唯一性编号
1
地质雷达
CrossOver®1760
（170MHz+600MHz 双频天线）
瑞典
ZDJC-2957
2
地质罗盘
DQY-1
中国
ZDJC-F064
3
地质锤
/
中国
/
"""


def _filler(prefix: str, count: int) -> str:
    return "\n".join(
        f"{prefix}第{index}条：本次检测按规范布置测线并记录原始数据，具体内容见相应章节说明。"
        for index in range(1, count + 1)
    )


def test_text_layer_equipment_keeps_rows_without_code() -> None:
    candidates = build_candidates(TABLE_OCR_TEXT)
    equipment: List[Dict[str, Any]] = candidates["arrays"]["equipment"]

    assert [item["name"] for item in equipment] == ["地质雷达", "地质罗盘", "地质锤"]
    assert equipment[0]["no"] == "ZDJC-2957"
    assert equipment[1]["no"] == "ZDJC-F064"
    # 地质锤唯一性编号是「/」：按业务口径视为无编号，但整条仍要保留
    assert equipment[2]["no"] == ""


def test_equipment_table_anchor_expands_to_full_page() -> None:
    text = (
        "【第1页】\n检测报告\n报告编号:BTL-SDX002-260048\n签发日期:2026年11月06日\n"
        + _filler("工程概况", 120)
        + "\n"
        + TABLE_OCR_TEXT
        + "\n"
        + _filler("检测结论", 80)
    )
    excerpt = field_level_excerpt(text, head_chars=2400, tail_chars=600, anchor_chars=3000)

    # 表头与三行数据都在片段里（此前整段被锚点窗口排除）
    for keyword in ("地质雷达", "ZDJC-2957", "地质罗盘", "ZDJC-F064", "地质锤"):
        assert keyword in excerpt


def test_usable_text_grid_requires_header_semantics() -> None:
    assert layout._usable_text_grid(
        [["序号", "仪器设备", "型号", "产地", "唯一性编号"], ["1", "地质雷达", "X", "瑞典", "ZDJC-2957"]]
    )
    # 多栏正文：列数够但表头没有表格语义 → 拒绝
    assert not layout._usable_text_grid(
        [["本章介绍仪器设备投入情况", "所有设备均在检定有效期内"], ["检测前后对设备进行了核查", "未发现异常"]]
    )
    # 只有两列（标签-值）→ 不算表格网格，避免误判
    assert not layout._usable_text_grid([["仪器设备", "地质雷达"], ["型号", "CrossOver1760"]])


def test_pdf_grid_falls_back_to_text_strategy(monkeypatch: Any, tmp_path: Any) -> None:
    pdf_path = tmp_path / "borderless.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((50, 80), "五、探测设备 表5-1 仪器设备投入一览表", fontname="china-s")
    document.save(str(pdf_path))
    document.close()

    calls: List[str] = []

    def fake_iter_page_grids(page_obj: Any, strategy: str) -> List[List[List[Any]]]:
        calls.append(strategy)
        if strategy == "lines":
            return []
        return [
            [
                ["序号", "仪器设备", "型号", "产地", "唯一性编号"],
                ["1", "地质雷达", "CrossOver®1760", "瑞典", "ZDJC-2957"],
            ]
        ]

    monkeypatch.setattr(layout, "_iter_page_grids", fake_iter_page_grids)
    monkeypatch.setattr(layout, "_pdf_table_page_numbers", lambda text, page_count: [1])

    tables: List[Dict[str, Any]] = []
    fields = layout._fields_from_pdf_grid(File(url=str(pdf_path)), "【第1页】\n仪器设备\n", tables)

    assert calls == ["lines", "text"]
    assert fields
    assert tables and tables[0]["headers"][1] == "仪器设备"
    assert tables[0]["rows"][0][4] == "ZDJC-2957"


def test_normalize_equipment_no_treats_placeholder_as_empty() -> None:
    assert _normalize_equipment_no("/") == ""
    assert _normalize_equipment_no("—") == ""
    assert _normalize_equipment_no("无") == ""
    assert _normalize_equipment_no("ZDJC—2957") == "ZDJC-2957"


def test_equipment_table_anchor_only_matches_table_headings() -> None:
    from graphs.nodes._anchor_helper import _RULES_COMPILED

    rule = dict(_RULES_COMPILED)["equipment_table"]
    assert rule.search("五、探测设备")
    assert rule.search("表5-1 仪器设备投入一览表")
    assert rule.search("唯一性编号")
    # 正文里的「设备使用/检测设备」不是表格，不能触发整页扩窗（否则挤占其它字段锚点预算）
    assert not rule.search("检测设备使用前应检查并记录")
    assert not rule.search("设备使用说明书见附件")


def test_equipment_region_stops_at_next_section() -> None:
    text = TABLE_OCR_TEXT + "\n六、检测人员\n序号\n姓名\n唯一性编号\n1\n张三\nZDJC-9999\n"
    equipment: List[Dict[str, Any]] = build_candidates(text)["arrays"]["equipment"]

    assert [item["name"] for item in equipment] == ["地质雷达", "地质罗盘", "地质锤"]
    assert [item["no"] for item in equipment] == ["ZDJC-2957", "ZDJC-F064", ""]
