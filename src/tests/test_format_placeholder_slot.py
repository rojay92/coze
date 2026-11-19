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


# PDF 表格文本层「一格一行」形态：序号/设备名/型号/编号/数量各占一行。
# 线上实例 BTL-SDX002-260048 第 9 页表5-1 即为此形态：模型报「地质锤型号、唯一性编号为空」，
# 而原文该行取值是两个占位符，必须抑制。
CELL_PER_LINE_TEXT = """【第9页】
表5-1 仪器设备投入一览表
序号
仪器设备名称
型号
唯一性编号
数量
1
地质雷达
SIR-4000
ZDJC-2957
1
3
地质锤
/
/
1
"""


def test_placeholder_row_hits_cell_per_line_layout():
    key, tokens = _placeholder_only_row(
        CELL_PER_LINE_TEXT,
        ["表5-1 仪器设备投入一览表的地质锤型号、地质锤唯一性编号"],
    )
    assert key == "地质锤"
    assert "/" in tokens


def test_placeholder_row_hits_joined_without_spaces():
    # 文本层丢空格：「3 地质锤//1」
    key, _ = _placeholder_only_row("【第9页】\n3 地质锤//1\n", ["地质锤型号"])
    assert key == "地质锤"


def test_placeholder_row_hits_half_width_dash():
    # 占位符也可能是半角减号
    key, _ = _placeholder_only_row("【第9页】\n3 地质锤 - - 1\n", ["地质锤型号"])
    assert key == "地质锤"


def test_placeholder_row_not_hit_when_one_value_present():
    # 只有一列是占位符、另一列有真实编号 → 可能是真实漏填，不得抑制
    key, _ = _placeholder_only_row("【第9页】\n3 地质锤 / ZDJC-2957 1\n", ["地质锤型号"])
    assert key == ""


def test_placeholder_row_not_hit_when_values_missing():
    # 两列都无内容（文本层只剩序号/名称）→ 真缺失，不得抑制
    key, _ = _placeholder_only_row("【第9页】\n3 地质锤\n", ["地质锤型号"])
    assert key == ""


def test_resolve_layout_missing_drops_cell_per_line_placeholder_item():
    """线上实例：字段名带表题前缀 + 文本层一格一行，仍须抑制"""
    items = [
        _missing_item(
            "表5-1 仪器设备投入一览表的地质锤型号、地质锤唯一性编号",
            "表5-1中序号3地质锤的型号、唯一性编号字段值为空（第9页）",
        )
    ]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=CELL_PER_LINE_TEXT,
        candidates=None,
    )
    assert resolved == []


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


# ---------------------------------------------------------------------------
# 「整块占位」：职业资格表整块栏位填 / 表示该栏不适用（线上实例 BTL-SDX002-260048 第3页）
# 该条被模型归为「格式异常」，原闸门只认「字段缺失」，故需独立的块级闸门。
# ---------------------------------------------------------------------------

from graphs.nodes._field_state import find_na_block  # noqa: E402

NA_BLOCK_TEXT = """【第3页】
表3-2 职业资格表
姓名 性别 岗位 职称 证书编号 签字
/ / / / / /
/ / / / / /
/ / / / / /
/ / / / / /
11. 检测结论：所检项目合格。
"""

NA_BLOCK_CELL_PER_LINE_TEXT = """【第3页】
表3-2 职业资格表
姓名
性别
岗位
证书编号
/
/
/
/
/
/
/
/
"""


def _format_item(field: str, summary: str) -> dict:
    return {
        "type": "格式异常",
        "field": field,
        "reviewValue": "格式异常",
        "match": "不通过",
        "summary": summary,
    }


def test_find_na_block_hits_visual_row_layout():
    line, rows = find_na_block(NA_BLOCK_TEXT, ("职业资格",))
    assert rows == 4
    assert "/" in line


def test_find_na_block_hits_cell_per_line_layout():
    _line, rows = find_na_block(NA_BLOCK_CELL_PER_LINE_TEXT, ("职业资格",))
    assert rows >= 4


def test_find_na_block_requires_table_header():
    # 没有表头特征、也没命中提示词 → 不认作占位块（防止吞掉正文里的斜杠）
    _line, rows = find_na_block("【第3页】\n备案号\n/\n/\n/\n", ("职业资格",))
    assert rows == 0


def test_find_na_block_ignores_single_row():
    _line, rows = find_na_block("【第3页】\n姓名 性别 岗位 证书编号\n/ / / /\n", ("职业资格",))
    assert rows == 0


def test_find_na_block_ignores_rows_with_real_values():
    # 有真实姓名、只是别的列为 / → 属真实漏填，不得整块吞掉
    text = "【第3页】\n姓名 性别 岗位 证书编号\n张三 男 / /\n李四 女 / /\n"
    _line, rows = find_na_block(text, ("职业资格",))
    assert rows == 0


def test_resolve_layout_missing_drops_na_block_format_item():
    """线上实例：整块斜杠被判「格式异常」→ 必须剔除"""
    items = [
        _format_item(
            "职业资格表格检测主要参与人员行",
            "第3页职业资格表格中检测主要参与人员的4行取值均为斜杠空值",
        )
    ]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=NA_BLOCK_TEXT,
        candidates=None,
    )
    assert resolved == []


def test_resolve_layout_missing_keeps_layout_format_item():
    # 真实版式问题（无空值语义）不得被块级闸门误吞
    items = [_format_item("表格排版", "第3页表格列宽错位，第二列内容压到第一列")]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=NA_BLOCK_TEXT,
        candidates=None,
    )
    assert len(resolved) == 1


def test_resolve_layout_missing_keeps_na_block_item_with_real_names():
    # 表格里有人名、其余列为 / → 保留（真实漏填，交由人工确认）
    text = "【第3页】\n姓名 性别 岗位 证书编号\n张三 男 / /\n李四 女 / /\n"
    items = [
        _format_item(
            "职业资格表格检测主要参与人员行",
            "第3页职业资格表格中检测主要参与人员的取值均为斜杠空值",
        )
    ]
    resolved = _resolve_layout_missing(
        items,
        table_fields={},
        quality=None,
        report_text=text,
        candidates=None,
    )
    assert len(resolved) == 1
