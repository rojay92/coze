"""占位符（/ 、／、—、无 等）被误判字段缺失的口径回归

业务口径：组次等「逐行必填」列填 `/` 表示该栏不适用（如「无第二组」），不属于字段缺失。
"""
from typing import Any, Dict, List

from graphs.nodes.format_audit_node import _drop_placeholder_absence_items

REPORT = """节理裂隙统计表
序号 组次 倾角（°） 间距（m）
1 1组 45 0.5
2 / 47 0.6
3 2组 50 0.7
"""


def _item(summary: str, type_name: str = "字段缺失", field: str = "组次") -> Dict[str, Any]:
    return {
        "type": type_name,
        "field": field,
        "summary": summary,
        "match": "不通过",
    }


def test_placeholder_cell_absence_is_dropped() -> None:
    """原文为 / 的行被判「为空」→ 按不适用丢弃"""
    items: List[Dict[str, Any]] = [_item("第2行组次列在同列其他行有真实取值的情况下为空（第15页）")]
    assert _drop_placeholder_absence_items(items, REPORT) == []


def test_real_missing_is_kept() -> None:
    """原文确实为空（无占位符）→ 保留，真实缺失仍要报"""
    report = REPORT.replace("2 / 47 0.6", "2 47 0.6")
    items: List[Dict[str, Any]] = [_item("第2行组次列为空（第15页）")]
    assert len(_drop_placeholder_absence_items(items, report)) == 1


def test_unlocatable_item_is_kept() -> None:
    """报告文本定位不到该行 → 不拦截（宁放过不误杀）"""
    items: List[Dict[str, Any]] = [_item("第9行组次列为空（第15页）")]
    assert len(_drop_placeholder_absence_items(items, REPORT)) == 1


def test_non_field_absence_type_is_untouched() -> None:
    """非「字段缺失」类型不受该守卫影响"""
    items: List[Dict[str, Any]] = [_item("第2行组次列为空（第15页）", type_name="格式异常")]
    assert len(_drop_placeholder_absence_items(items, REPORT)) == 1


def test_empty_report_text_does_not_filter() -> None:
    """没有原文证据时不做任何拦截"""
    items: List[Dict[str, Any]] = [_item("第2行组次列为空（第15页）")]
    assert len(_drop_placeholder_absence_items(items, "")) == 1


def test_table_scope_limits_false_positive() -> None:
    """带表号的条目只在表号附近检索，避免命中其它表的同名序号行"""
    report = """表5-1 仪器设备投入一览表
序号 名称 型号 数量
1 地质锤 DZ-1 2
2 地质锤 DZ-1 1

表5-2 人员一览表
序号 姓名 岗位
3 廖振华 /
"""
    items: List[Dict[str, Any]] = [_item("表5-1序号3地质锤的型号列为空（第9页）", field="型号")]
    assert len(_drop_placeholder_absence_items(items, report)) == 1
