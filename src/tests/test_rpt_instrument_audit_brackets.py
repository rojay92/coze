"""原始记录仪器一致性审核：名称残留孤立括号不得造成误报"""
from graphs.nodes.rpt_instrument_audit_node import (
    _device_label,
    _device_list,
    _audit_rows,
    _norm,
)


def test_device_label_strips_dangling_bracket() -> None:
    device = {"instrument_name": "电脑全自动水泥抗折抗压试验机（", "instrument_id": "ZDJC-4376"}
    assert _device_label(device) == "电脑全自动水泥抗折抗压试验机（ZDJC-4376）"


def test_norm_ignores_dangling_bracket() -> None:
    assert _norm("电脑全自动水泥抗折抗压试验机（（ZDJC-4376）") == _norm(
        "电脑全自动水泥抗折抗压试验机（ZDJC-4376）"
    )


def test_audit_rows_no_false_positive_on_dangling_bracket() -> None:
    """历史脏数据（名称尾部带「（」）也应判一致，不再输出不一致明细"""
    org = _device_list([{"name": "电脑全自动水泥抗折抗压试验机（", "no": "ZDJC-4376"}])
    rpt = _device_list([{"name": "电脑全自动水泥抗折抗压试验机", "no": "ZDJC-4376"}])
    assert _audit_rows(org, rpt) == []
    assert _audit_rows(rpt, org) == []


def test_audit_rows_keeps_real_name_mismatch() -> None:
    """真正的名称不一致仍然要报出来"""
    org = _device_list([{"name": "标准恒温恒湿养护箱", "no": "ZDJC-4377"}])
    rpt = _device_list([{"name": "水泥养护箱", "no": "ZDJC-4377"}])
    rows = _audit_rows(org, rpt)
    assert len(rows) == 1
    assert "名称不一致" in rows[0]["summary"]
