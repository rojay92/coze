"""格式审核「取值为占位符不算字段缺失」的护栏测试

背景：仪器设备一览表里「地质锤」的型号/唯一性编号写成「/」，表示"没有/不适用"。
模型曾按 blank（值位为空）判「字段缺失」，而原有 4 道闸门都只在"取到真实值"时抑制，
占位符口径未落地到「字段缺失」链路，产出假阳性条目。
"""
from graphs.nodes.format_audit_node import (
    _label_object_name,
    _label_variants,
    _placeholder_only_row,
    _resolve_layout_missing,
)

REPORT_TEXT = """【第9页】
表5-1 主要仪器设备一览表
序号 仪器名称 仪器型号 唯一性编号 数量
1 地质雷达（Crossover®1760） / ZDJC-2957 1
2 地质罗盘 / ZDJC-F064 1
3 地质锤 / / 1
4 检测结论：所检项目合格。
"""


def _missing_item(field: str, summary: str) -> dict:
    return {
        "type": "字段缺失",
        "field": field,
        "reviewValue": "字段缺失",
        "match": "不通过",
        "summary": summary,
    }


def test_label_object_name_strips_column_suffix():
    assert _label_object_name("地质锤型号") == "地质锤"
    assert _label_object_name("地质锤唯一性编号") == "地质锤"
    # 纯列名没有对象名
    assert _label_object_name("型号") == ""


def test_label_variants_adds_column_name():
    variants = _label_variants("地质锤型号")
    assert "地质锤型号" in variants
    assert "型号" in variants


def test_placeholder_only_row_hits_equipment_row():
    key, tokens = _placeholder_only_row(REPORT_TEXT, ["地质锤型号"])
    assert key == "地质锤"
    assert "/" in tokens


def test_placeholder_only_row_ignores_real_value_row():
    key, _ = _placeholder_only_row(REPORT_TEXT, ["地质雷达型号"])
    assert key == ""


def test_placeholder_row_not_hit_for_blank_slot():
    # 「型号：」后面什么都没有 → 真空白，不能被占位符护栏放行
    key, _ = _placeholder_only_row("型号：\n", ["型号"])
    assert key == ""


def test_resolve_layout_missing_drops_placeholder_item():
    items = [
        _missing_item(
            "地质锤型号、地质锤唯一性编号",
            "表5-1中地质锤的型号、唯一性编号字段值为空（第9页）",
        )
    ]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=REPORT_TEXT,
        candidates=None,
    )
    assert resolved == []


def test_resolve_layout_missing_keeps_blank_item():
    items = [_missing_item("生产厂家", "生产厂家字段值为空（第9页）")]
    text = "【第9页】\n生产厂家：\n"
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=text,
        candidates=None,
    )
    assert len(resolved) == 1


def test_resolve_layout_missing_table_channel_placeholder():
    # 表头匹配到「仪器型号」，取值为占位符 → 不应判缺失
    items = [_missing_item("地质锤型号", "表5-1中地质锤的型号字段值为空（第9页）")]
    resolved = _resolve_layout_missing(
        items,
        table_fields={"仪器型号": ["/", "/", "/"]},
        quality=None,
        report_text="【第9页】\n表5-1 主要仪器设备一览表\n",
        candidates=None,
    )
    assert resolved == []


def test_resolve_layout_missing_keeps_real_value_missing_item():
    # 表格里有真实型号，但条目指向的字段确实为空 → 保留（不被占位符护栏误吞）
    items = [_missing_item("出厂编号", "出厂编号字段值为空（第9页）")]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text="【第9页】\n地质锤 / /\n",
        candidates=None,
    )
    assert len(resolved) == 1
