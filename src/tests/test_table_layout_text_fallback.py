"""多列表格页「错位类」结论降级的文本层兜底测试

背景：列边界的坐标识别依赖列间隙阈值，无框线/合并单元格/大字号表格会漏判
（实测表4-1 第7页未进 table_pages），导致「备注列与有效期拼接」这类
抽取伪影结论无法降级为待确认。这里覆盖文本层形态兜底的两条边界：
命中多列形态 → 降级；普通段落页 → 保持原判定。
"""

from typing import Any, Dict, List

from graphs.nodes.format_audit_node import (
    _downgrade_table_layout_items,
    _page_text_looks_tabular,
)


def _tabular_page_text() -> str:
    return """【第7页】
仪器设备投入一览表
序号   设备名称     规格型号    唯一性编号      有效期      备注
1      回弹仪       HT-225     SB-2021-001    2025-06-30  良好无异常
2      钢筋扫描仪   ZBL-R630   SB-2021-002    2025-08-15  良好无异常
3      超声波仪     UST-100    SB-2021-003    2025-09-01  良好无异常
"""


def _prose_page_text() -> str:
    return """【第7页】
本章介绍仪器设备投入情况。
所有设备均在检定有效期内。
检测前后对设备进行了核查。
未发现设备异常情况。
检测人员按规程操作。
"""


def _offset_item() -> List[Dict[str, Any]]:
    return [
        {
            "field": "仪器设备投入一览表-备注",
            "type": "格式异常",
            "match": "不通过",
            "summary": "第7页表4-1中3台仪器的备注列内容与有效期拼接，排版错位",
        }
    ]


def test_page_text_looks_tabular_detects_multi_column_page() -> None:
    assert _page_text_looks_tabular(_tabular_page_text(), 7) is True
    assert _page_text_looks_tabular(_prose_page_text(), 7) is False
    assert _page_text_looks_tabular(_tabular_page_text(), 99) is False


def test_fallback_downgrades_when_coordinate_detection_misses() -> None:
    """table_pages 未包含第7页时，靠文本层多列形态兜底降级为待确认"""
    quality: Dict[str, Any] = {"table_pages": []}
    out = _downgrade_table_layout_items(_offset_item(), quality, _tabular_page_text())
    assert out[0]["match"] == "待确认"
    assert "多列表格页" in out[0]["summary"]


def test_prose_page_keeps_verdict() -> None:
    """非多列页不得降级，避免把真实排版问题一并放过"""
    quality: Dict[str, Any] = {"table_pages": []}
    out = _downgrade_table_layout_items(_offset_item(), quality, _prose_page_text())
    assert out[0]["match"] == "不通过"


def test_coordinate_detection_still_takes_priority() -> None:
    """坐标识别已命中时行为不变（不依赖文本层形态）"""
    quality: Dict[str, Any] = {"table_pages": [7]}
    out = _downgrade_table_layout_items(_offset_item(), quality, "")
    assert out[0]["match"] == "待确认"
