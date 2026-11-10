"""编码审核报告侧（rptNoAudit）details 契约的单元测试

覆盖点：
1. LLM 原始 items（type/value/match/Summary）→ 新契约（index/reviewContent/reviewValue/subStatus/summary）全量映射
2. status 二值化（含任一不通过即不通过；无明细即通过）
3. 汇总侧问题清单同时兼容新契约（rptNoAudit）与旧结构（originNoAudit）
"""
import json

from graphs.nodes.coding_audit_node import _build_rpt_details, _rpt_payload
from graphs.nodes.summary_audit_node import _coding_issues


def test_build_rpt_details_maps_all_items() -> None:
    """每类编号一条（含通过项），字段名与顺序符合契约"""
    raw_items = [
        {"type": "委托编号", "value": "RFJA001SCS260003-01", "match": "不通过", "Summary": "长度应为12位，实际14位"},
        {"type": "报告编号", "value": "XX-2023-001", "match": "通过", "Summary": "符合编码规则"},
    ]

    details = _build_rpt_details(raw_items)

    assert len(details) == 2
    assert details[0] == {
        "index": 1,
        "reviewContent": "委托编号",
        "reviewValue": "RFJA001SCS260003-01",
        "subStatus": "不通过",
        "summary": "长度应为12位，实际14位",
    }
    assert details[1]["index"] == 2
    assert details[1]["subStatus"] == "通过"
    assert set(details[0].keys()) == {
        "index",
        "reviewContent",
        "reviewValue",
        "subStatus",
        "summary",
    }


def test_build_rpt_details_normalizes_and_dedups() -> None:
    """match 非通过值一律归为不通过；summary 缺失给默认值；重复编号去重"""
    raw_items = [
        {"type": "样品编号", "value": "YP-01", "match": "符合", "Summary": ""},
        {"type": "样品编号", "value": "YP-01", "match": "符合", "Summary": ""},
        {"type": "任务编号", "value": "RW-01", "match": "不符合", "summary": "小写键也支持"},
    ]

    details = _build_rpt_details(raw_items)

    assert len(details) == 2
    assert details[0]["subStatus"] == "通过"
    assert details[0]["summary"] == "符合编码规则"
    assert details[1]["subStatus"] == "不通过"
    assert details[1]["summary"] == "小写键也支持"


def test_rpt_payload_status_is_binary() -> None:
    """status 只有通过/不通过；无规则或大模型失败按通过空明细处理"""
    passed = _rpt_payload(
        [{"index": 1, "reviewContent": "报告编号", "reviewValue": "A", "subStatus": "通过", "summary": ""}]
    )
    failed = _rpt_payload(
        [
            {"index": 1, "reviewContent": "报告编号", "reviewValue": "A", "subStatus": "通过", "summary": ""},
            {"index": 2, "reviewContent": "委托编号", "reviewValue": "B", "subStatus": "不通过", "summary": "长度不符"},
        ]
    )
    pending = _rpt_payload([], pending=True, reason="编码规则获取失败")

    assert passed["status"] == "通过"
    assert failed["status"] == "不通过"
    assert pending == {"details": [], "status": "通过"}
    assert "reason" not in pending


def test_coding_issues_supports_new_and_legacy_payload() -> None:
    """汇总侧：新契约取 reviewContent/reviewValue/subStatus，旧结构取 type/value/match"""
    new_payload = {
        "label": "报告编号合规性审核",
        "status": "不通过",
        "details": [
            {"index": 1, "reviewContent": "委托编号", "reviewValue": "RFJA-01", "subStatus": "不通过", "summary": "长度不符"},
            {"index": 2, "reviewContent": "报告编号", "reviewValue": "XX-01", "subStatus": "通过", "summary": "符合编码规则"},
        ],
    }
    legacy_payload = {
        "label": "原始记录编号合规性审核",
        "status": "不通过",
        "details": [
            {"type": "原始记录编号", "value": "JL-01", "match": "不通过", "Summary": "缺少专业代码段"}
        ],
    }

    issues = _coding_issues([new_payload, legacy_payload])

    assert len(issues) == 2
    assert issues[0] == "委托编号 RFJA-01 不符合编码规则：长度不符"
    assert issues[1] == "原始记录编号 JL-01 不符合编码规则：缺少专业代码段"


def test_coding_issues_ignores_passed_items() -> None:
    """通过项不生成问题"""
    payload = {
        "label": "报告编号合规性审核",
        "status": "通过",
        "details": [
            {"index": 1, "reviewContent": "报告编号", "reviewValue": "XX-01", "subStatus": "通过", "summary": "符合编码规则"}
        ],
    }

    assert _coding_issues([payload]) == []
    assert json.dumps(payload, ensure_ascii=False)
