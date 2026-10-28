"""canonical 适配层单元测试：验证三方同义异名字段映射、归一化与三态判定"""
import json
from typing import Any, Dict

from graphs.nodes._canonical import (
    SIDE_ENTRUST,
    SIDE_ORIGIN,
    SIDE_REPORT,
    compare_canonical_field,
    compare_date_logic,
    to_canonical,
)

REPORT_DATA: Dict[str, Any] = {
    "engName": "G60 高速改扩建工程",
    "entrustUnit": "湖南省交通建设质量监督检测有限公司",
    "testUnit": "湖南检测中心",
    "archivesName": "混凝土抗压强度、抗折强度",
    "paramName": "抗压强度",
    "sampleName": "混凝土试块",
    "sampleNo": ["YP-001", "YP-002"],
    "testData": "抗压强度：35.2MPa；抗折强度：4.5MPa",
    "testDate": "2026年1月11日",
    "receiveDate": "2026/1/5",
    "issueDate": "2026-01-15",
    "entrustDate": "2026.1.4",
    "formDate": "2026-01-08",
    "testUsers": [{"testUserName": "张三"}, {"testUserName": "李四"}],
    "equipment": [{"name": "全站仪", "no": "ZDJC-F2771"}],
    "detectionStandards": [{"code": "GB/T 50081-2019", "name": "混凝土物理力学性能试验方法标准"}],
}

ORIGIN_DATA: Dict[str, Any] = {
    "recordNo": "JL-2026-001",
    "engName": "G60高速改扩建工程",
    "archivesName": ["混凝土抗压强度", "抗折强度"],
    "sample": [{"sampleName": "混凝土试块", "sampleNo": "YP-001", "sampleLevel": "150mm"}],
    "testResults": [
        {"item": "抗压强度", "result": "35.3 MPa", "sampleNo": "YP-001"},
        {"item": "抗折强度", "result": "4.5MPa", "sampleNo": "YP-001"},
    ],
    "testDate": "2026-01-11",
    "detectionStandards": [{"code": "GB/T 50081—2019"}],
    "equipment": [{"name": "全站仪", "no": "ZDJC-F2771", "model": "X1"}],
    "testUsers": [{"testUserName": "张三"}],
}

ENTRUST_DATA: Dict[str, Any] = {
    "engNameNew": "G60高速改扩建工程",
    "entrustUnit": "湖南省交通建设质量监督检测有限公司",
    "parName": "混凝土抗压强度、抗折强度",
    "sampleName": "混凝土试块",
    "partSampleNumber": "1",
    "specificationModel": "150mm×150mm×150mm",
    "entrustDate": "2026-01-04",
    "sampleReceiveTime": "2026-01-05",
    "moldingDate": "2026-01-08",
    "entrustSign": "王五",
    "receiverSign": "赵六",
    "detectionStandards": ["GB/T 50081-2019"],
}

CANON: Dict[str, Dict[str, Any]] = {
    SIDE_REPORT: to_canonical(SIDE_REPORT, REPORT_DATA),
    SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, ORIGIN_DATA),
    SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, ENTRUST_DATA),
}


def test_alias_mapping_covers_three_sides() -> None:
    """同义异名字段应映射到同一 canonical key"""
    assert CANON[SIDE_REPORT]["project_name"].values == ["G60高速改扩建工程"]
    assert CANON[SIDE_ORIGIN]["project_name"].values == ["G60高速改扩建工程"]
    assert CANON[SIDE_ENTRUST]["project_name"].values == ["G60高速改扩建工程"]
    # 委托单 parName 与报告 archivesName 归入同一检测项目字段
    assert CANON[SIDE_ENTRUST]["test_item"].values == ["混凝土抗压强度", "抗折强度"]
    assert CANON[SIDE_REPORT]["test_item"].values == ["混凝土抗压强度", "抗折强度"]
    # 溯源：记录命中的源字段名
    assert CANON[SIDE_ENTRUST]["project_name"].source_key == "engNameNew"
    assert CANON[SIDE_ENTRUST]["receive_date"].source_key == "sampleReceiveTime"


def test_date_normalization() -> None:
    """多格式日期应归一为统一格式后再比对"""
    assert CANON[SIDE_REPORT]["entrust_date"].values == ["2026-01-04"]
    assert CANON[SIDE_ENTRUST]["entrust_date"].values == ["2026-01-04"]
    assert CANON[SIDE_REPORT]["receive_date"].values == ["2026-01-05"]
    assert CANON[SIDE_ENTRUST]["receive_date"].values == ["2026-01-05"]
    assert CANON[SIDE_REPORT]["form_date"].values == CANON[SIDE_ENTRUST]["form_date"].values


def test_standard_code_normalization() -> None:
    """标准号全角/破折号差异应归一后判一致"""
    result: Dict[str, Any] = compare_canonical_field("检测标准", CANON, "detection_std")
    assert result["status"] == "一致", result["summary"]


def test_numeric_tolerance_in_results() -> None:
    """检测结果数值容差内应判一致（35.2MPa vs 35.3 MPa）"""
    result = compare_canonical_field("检测结果", CANON, "test_result")
    assert result["status"] == "一致", result["summary"]
    assert "疑似不一致" != result["matched"]


def test_not_comparable_person() -> None:
    """委托单签署人不得被当作检测人员参与比对；原始记录人员为报告人员子集时判一致"""
    assert CANON[SIDE_ENTRUST]["testers"].present is False
    result = compare_canonical_field("人员信息", CANON, "testers")
    assert result["status"] == "一致", result["summary"]
    assert "王五" not in json.dumps(result, ensure_ascii=False)
    assert "赵六" not in json.dumps(result, ensure_ascii=False)


def test_person_superset_violation() -> None:
    """原始记录出现报告中没有的人员时应判不一致"""
    canon: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, {"testUsers": [{"testUserName": "张三"}]}),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, {"testUsers": [{"testUserName": "张三"}, {"testUserName": "陈七"}]}),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, {}),
    }
    result = compare_canonical_field("人员信息", canon, "testers")
    assert result["status"] == "不一致", result["summary"]


def test_suspect_three_state() -> None:
    """名称写法差异应判「疑似不一致」而非直接不一致"""
    report_side: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, {"entrustUnit": "湖南省交通建设质量监督检测有限公司"}),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, {}),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, {"entrustUnit": "湖南省交通建设质量监督检测有限股份公司"}),
    }
    result = compare_canonical_field("委托单位", report_side, "entrust_unit")
    assert result["status"] == "待确认", result["summary"]
    assert result["matched"] == "疑似不一致", result["summary"]


def test_true_mismatch() -> None:
    """实质性差异应判不一致"""
    report_side: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, {"engName": "G60高速改扩建工程"}),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, {}),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, {"engNameNew": "长沙绕城高速项目"}),
    }
    result = compare_canonical_field("工程信息", report_side, "project_name")
    assert result["status"] == "不一致", result["summary"]


def test_date_logic_ok() -> None:
    """委托日期 ≤ 检测日期 ≤ 签发日期 时应一致"""
    result = compare_date_logic(CANON)
    assert result["status"] == "一致", result["summary"]


def test_date_logic_violation() -> None:
    """签发日期早于检测日期时应判不一致"""
    bad_canon: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, {"testDate": "2026-01-20", "issueDate": "2026-01-10"}),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, {"testDate": "2026-01-20"}),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, {"entrustDate": "2026-01-01"}),
    }
    result = compare_date_logic(bad_canon)
    assert result["status"] == "不一致", result["summary"]


def test_missing_side_degraded() -> None:
    """原始记录侧无该字段时应降级为待确认，不得判不一致"""
    canon: Dict[str, Dict[str, Any]] = {
        SIDE_REPORT: to_canonical(SIDE_REPORT, {"entrustUnit": "湖南检测中心"}),
        SIDE_ORIGIN: to_canonical(SIDE_ORIGIN, {}),
        SIDE_ENTRUST: to_canonical(SIDE_ENTRUST, {"entrustUnit": "湖南检测中心"}),
    }
    result = compare_canonical_field("委托单位", canon, "entrust_unit")
    assert result["status"] == "一致", result["summary"]
