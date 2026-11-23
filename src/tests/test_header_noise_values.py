"""表头噪声值拦截：表格栏位名（单位/序号/检测结果…）不得成为字段取值"""
from graphs.nodes._field_assembler import _value_acceptable, is_header_only_value


def test_header_only_values_detected() -> None:
    assert is_header_only_value("单位")
    assert is_header_only_value(" 单 位 ")
    assert is_header_only_value("检测结果")
    assert is_header_only_value("单项判定")


def test_real_values_not_blocked() -> None:
    assert not is_header_only_value("混凝土抗压强度")
    assert not is_header_only_value("屈服强度")
    assert not is_header_only_value("钢筋混凝土用钢热轧光圆钢筋")
    # 含栏位词但不止栏位名的真实值不受影响
    assert not is_header_only_value("单位工程：XX门诊楼")


def test_value_acceptable_rejects_header_noise_for_any_field() -> None:
    assert not _value_acceptable("archivesName", "单位")
    assert not _value_acceptable("paramName", "检测结果")
    assert _value_acceptable("archivesName", "混凝土抗压强度")
