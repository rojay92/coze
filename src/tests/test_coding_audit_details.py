"""编码审核 details/fileItem 契约的单元测试

覆盖点：
1. LLM 原始 items（type/value/match/Summary）→ 新契约（index/reviewContent/reviewValue/subStatus/summary）全量映射
2. status 二值化（含任一不通过即不通过；无明细即通过），失败原因只写日志不进产物
3. originNoAudit 的 fileItem 结构：fileIndex/fileName/itemStatus/details，不含 reason 与文件级 status
4. 汇总侧问题清单带文件定位前缀，且空结论的一侧不参与状态判定
"""
import json
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

from graphs.nodes._file_item import build_grouped_result
from graphs.nodes.coding_audit_node import (
    _build_details,
    _file_status,
    _side_payload,
    coding_audit_node,
)
from graphs.nodes.evidence_guard_node import _apply_file_contract
from graphs.nodes.summary_audit_node import _coding_issues, _coding_status
from graphs.state import CodingAuditInput, OriginNoDataItem


def test_build_details_maps_all_items() -> None:
    """每个编号一条（含通过项），字段名与顺序符合契约"""
    raw_items = [
        {"type": "委托编号", "value": "RFJA001SCS260003-01", "match": "不通过", "Summary": "长度应为12位，实际14位"},
        {"type": "报告编号", "value": "XX-2023-001", "match": "通过", "Summary": "符合编码规则"},
    ]

    details = _build_details(raw_items)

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


def test_build_details_normalizes_and_dedups() -> None:
    """match 非通过值一律归为不通过；summary 缺失给默认值；重复编号去重"""
    raw_items = [
        {"type": "样品编号", "value": "YP-01", "match": "符合", "Summary": ""},
        {"type": "样品编号", "value": "YP-01", "match": "符合", "Summary": ""},
        {"type": "任务编号", "value": "RW-01", "match": "不符合", "summary": "小写键也支持"},
    ]

    details = _build_details(raw_items)

    assert len(details) == 2
    assert details[0]["subStatus"] == "通过"
    assert details[0]["summary"] == "符合编码规则"
    assert details[1]["subStatus"] == "不通过"
    assert details[1]["summary"] == "小写键也支持"


def test_side_payload_status_is_binary() -> None:
    """status 只有通过/不通过；无规则或大模型失败按通过空明细处理，且不产出 reason"""
    passed = _side_payload(
        [{"index": 1, "reviewContent": "报告编号", "reviewValue": "A", "subStatus": "通过", "summary": ""}]
    )
    failed = _side_payload(
        [
            {"index": 1, "reviewContent": "报告编号", "reviewValue": "A", "subStatus": "通过", "summary": ""},
            {"index": 2, "reviewContent": "委托编号", "reviewValue": "B", "subStatus": "不通过", "summary": "长度不符"},
        ]
    )
    pending = _side_payload([], pending=True, reason="编码规则获取失败", side_name="报告侧")

    assert passed["status"] == "通过"
    assert failed["status"] == "不通过"
    assert pending == {"details": [], "status": "通过"}
    assert "reason" not in pending


def test_file_status_derived_from_details() -> None:
    """单份结论：任一子项不通过 → 不通过；无明细 → 通过"""
    assert _file_status([]) == "通过"
    assert _file_status(None) == "通过"
    assert _file_status([{"subStatus": "通过"}, {"subStatus": "不通过"}]) == "不通过"
    assert _file_status([{"subStatus": "通过"}]) == "通过"


def test_grouped_result_contract_without_reason() -> None:
    """originNoAudit 契约：顶层 label/status/fileItem；每份只有 itemStatus，不含 status/reason"""
    file_items = [
        {
            "fileIndex": 1,
            "fileName": "原始记录-1.pdf",
            "itemStatus": "不通过",
            "details": [
                {"index": 1, "reviewContent": "原始记录编号", "reviewValue": "JL-01", "subStatus": "不通过", "summary": "缺少专业代码段"}
            ],
        },
        {
            "fileIndex": 2,
            "fileName": "原始记录-2.pdf",
            "itemStatus": "通过",
            "details": [],
        },
    ]

    payload = json.loads(
        build_grouped_result("原始记录编号合规性审核", file_items, emit_reason=False)
    )

    assert payload["label"] == "原始记录编号合规性审核"
    assert payload["status"] == "不通过"
    assert "reason" not in payload
    assert [row["fileIndex"] for row in payload["fileItem"]] == [1, 2]
    for row in payload["fileItem"]:
        assert set(row.keys()) == {"fileIndex", "fileName", "itemStatus", "details"}
        assert row["itemStatus"] in ("通过", "不通过")


def test_empty_grouped_result_has_no_reason() -> None:
    """无文件可审（如编码规则缺失）时：status=通过、fileItem 为空、不写 reason"""
    payload = json.loads(
        build_grouped_result(
            "原始记录编号合规性审核", [], default_status="通过", emit_reason=False
        )
    )

    assert payload == {
        "label": "原始记录编号合规性审核",
        "status": "通过",
        "fileItem": [],
    }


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


def test_coding_issues_prefix_with_file_position() -> None:
    """折叠后的原始记录明细带 fileIndex/fileName 时，问题文案带上文件定位"""
    payload = {
        "label": "原始记录编号合规性审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "fileIndex": 2,
                "fileName": "原始记录-2.pdf",
                "reviewContent": "原始记录编号",
                "reviewValue": "JL-02",
                "subStatus": "不通过",
                "summary": "缺少专业代码段",
            }
        ],
    }

    issues = _coding_issues([payload])

    assert issues == ["第2份《原始记录-2.pdf》原始记录编号 JL-02 不符合编码规则：缺少专业代码段"]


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


def test_coding_status_binary_and_ignores_empty_side() -> None:
    """任一侧不通过 → 不通过；无原始记录（空结论）的一侧不参与判定，避免误报待确认"""
    assert _coding_status([{"status": "通过"}, {"status": ""}]) == "通过"
    assert _coding_status([{"status": "通过"}, {"status": "不通过"}]) == "不通过"
    assert _coding_status([{}, {}]) == ""


def test_apply_file_contract_strips_status_and_reason() -> None:
    """证据复核回填的文件级 status/reason 必须剔除，itemStatus 由复核后的 details 重算"""
    item = {"fileIndex": 2, "fileName": "原始记录-2.pdf", "itemStatus": "通过"}
    patched = {
        "status": "不通过",
        "reason": "复核降级",
        "details": [
            {"index": 1, "reviewContent": "原始记录编号", "reviewValue": "JL-02", "subStatus": "不通过", "summary": "缺少专业代码段"}
        ],
    }

    result = _apply_file_contract("originNoAudit", item, patched)

    assert set(result.keys()) == {"fileIndex", "fileName", "itemStatus", "details"}
    assert result["itemStatus"] == "不通过"
    assert "status" not in result
    assert "reason" not in result


def test_apply_file_contract_strips_status_for_other_fields() -> None:
    """其他分组变量同样遵守 fileItem 契约：用复核后的 status 推导 itemStatus 后剔除 status"""
    item = {"fileIndex": 1, "fileName": "原始记录-1.pdf", "itemStatus": "通过"}
    patched = {"status": "不通过", "details": []}

    result = _apply_file_contract("originStdAudit", item, patched)

    assert result["itemStatus"] == "不通过"
    assert "status" not in result
    assert set(result.keys()) == {"fileIndex", "fileName", "itemStatus", "details"}


def test_apply_file_contract_falls_back_to_existing_item_status() -> None:
    """复核结果未给出 status 时，沿用文件条目原有的 itemStatus（不因缺失而清空结论）"""
    item = {"fileIndex": 3, "fileName": "原始记录-3.pdf", "itemStatus": "不通过"}
    patched = {"status": "", "details": []}

    result = _apply_file_contract("originContextAudit", item, patched)

    assert result["itemStatus"] == "不通过"
    assert "status" not in result


def test_coding_node_assembles_origin_file_item_contract() -> None:
    """节点组装 originNoAudit：每份文件只带 fileIndex/fileName/itemStatus/details，无 status/reason"""
    state = CodingAuditInput(
        codingRulesText="编号规则示例",
        reportNoData={"reportNo": "XX-2023-001"},
        originNoData=[
            OriginNoDataItem(
                fileIndex=1,
                fileName="原始记录-1.pdf",
                fileDataNo={"originNo": "JL-01"},
            )
        ],
    )
    file_details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "原始记录编号",
            "reviewValue": "JL-01",
            "subStatus": "不通过",
            "summary": "缺少专业代码段",
        }
    ]
    report_details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "报告编号",
            "reviewValue": "XX-2023-001",
            "subStatus": "通过",
            "summary": "符合编码规则",
        }
    ]

    def _fake_audit_side(
        ctx: Any,
        config: Any,
        rule_text: str,
        number_data: Any,
        side_name: str,
        states: Any = None,
    ) -> Dict[str, Any]:
        if side_name == "报告侧":
            return {"details": report_details, "status": "通过"}
        return {"details": file_details, "status": "不通过"}

    with patch("graphs.nodes.coding_audit_node._audit_side", side_effect=_fake_audit_side):
        output = coding_audit_node(  # type: ignore[arg-type]
            state, {}, SimpleNamespace(context=None)
        )

    origin_payload = json.loads(output.originNoAudit)
    assert origin_payload["status"] == "不通过"
    assert origin_payload["fileItem"] == [
        {
            "fileIndex": 1,
            "fileName": "原始记录-1.pdf",
            "itemStatus": "不通过",
            "details": file_details,
        }
    ]
    assert "reason" not in origin_payload

    rpt_payload = json.loads(output.rptNoAudit)
    assert rpt_payload["status"] == "通过"
    assert rpt_payload["details"] == report_details
