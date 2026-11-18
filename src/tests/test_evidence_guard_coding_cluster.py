"""回归用例：编码规则类结论不得被「全文聚类」误驳回（线上 BSLB545-GCS020-260001）

线上事故：报告编号 BSLB545-GCS020-260001 已抽取成功、也已判「长度不合规（21 位 vs 规则 18/19 位）」，
但 evidence_guard 的 R5/R6 全文聚类规则把它当成「编号前后不一致」去复核 ——
报告编号在页眉逐页重复、全文只有一个取值簇，于是被判「不存在不一致」整条驳回，
页面「报告编号合规性审核」少了报告编号那一行（审核日志 4 个编号/不通过 3 项，
复核日志 驳回=1，页面只剩 3 行/2 项不通过）。

修复口径（方案2 为主 + 方案1 最小闸门）：
1. 维度级白名单：只有一致性类维度（CLUSTER_SOURCES）参与聚类复核，编码规则维度不参与；
2. 条目级兜底：结论语义属于长度/位数/段位/固定字符时，即使维度在白名单内也跳过聚类。
"""
import json
from typing import Any, Dict, List

from graphs.nodes._evidence_guard_helper import (
    RULE_CLUSTER_PASS,
    RULE_CLUSTER_SKIP,
    build_clusters,
    guard_audit_json,
    guard_item,
)

REPORT_NO = "BSLB545-GCS020-260001"
ENTRUST_NO = "WSLB545-GCS-260003"
TASK_NO = "RSLB545-GCS020-260003-1"
SAMPLE_NO = "YSLB545-GCS020-260003-1"

LENGTH_SUMMARY = "长度应为 18/19 位，实际 21 位"
SEGMENT_SUMMARY = "第23-24位应为数字，实际为「-1」"


def _report_text() -> str:
    """构造 4 页报告全文：报告编号在每页页眉重复（全文仅 1 个取值簇）"""
    pages: List[str] = []
    for index in range(1, 5):
        pages.append(f"【第{index}页】")
        pages.append(f"报告编号：{REPORT_NO}")
        pages.append("检测报告")
    return "\n".join(pages)


def _coding_payload() -> Dict[str, Any]:
    """线上真实形态：rptNoAudit 的扁平 details（4 条编号明细）"""
    return {
        "label": "报告编号合规性审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "报告编号",
                "reviewValue": REPORT_NO,
                "subStatus": "不通过",
                "summary": LENGTH_SUMMARY,
            },
            {
                "index": 2,
                "reviewContent": "委托编号",
                "reviewValue": ENTRUST_NO,
                "subStatus": "通过",
                "summary": "长度符合编码规则（18位，合法位数 18/19 位）",
            },
            {
                "index": 3,
                "reviewContent": "任务编号",
                "reviewValue": TASK_NO,
                "subStatus": "不通过",
                "summary": SEGMENT_SUMMARY,
            },
            {
                "index": 4,
                "reviewContent": "样品编号",
                "reviewValue": SAMPLE_NO,
                "subStatus": "不通过",
                "summary": SEGMENT_SUMMARY,
            },
        ],
    }


def test_cluster_of_report_no_is_consistent_in_source_text() -> None:
    """前置事实：报告编号全文只有一个取值簇（这正是误驳回的成因）"""
    clusters = build_clusters(_report_text(), ["报告编号"])
    assert "报告编号" in clusters
    assert clusters["报告编号"]["consistent"] is True
    assert clusters["报告编号"]["majority"] == REPORT_NO


def test_online_case_coding_audit_keeps_all_four_details() -> None:
    """线上 case 固化：编码规则维度不参与聚类 → 4 条明细全部保留、驳回 0、结论仍不通过"""
    report_text = _report_text()
    clusters = build_clusters(report_text, ["报告编号"])
    raw = json.dumps(_coding_payload(), ensure_ascii=False)

    patched, actions, stats = guard_audit_json(
        raw, "报告编号编码审核", clusters, report_text, use_cluster=False
    )
    payload = json.loads(patched)

    assert stats["rejected"] == 0
    assert stats["total"] == 4
    assert payload["status"] == "不通过"
    contents = [item["reviewContent"] for item in payload["details"]]
    assert contents == ["报告编号", "委托编号", "任务编号", "样品编号"]
    assert payload["details"][0]["subStatus"] == "不通过"
    assert payload["details"][0]["reviewValue"] == REPORT_NO
    # 明细 index 连续重排
    assert [item["index"] for item in payload["details"]] == [1, 2, 3, 4]


def test_item_level_gate_skips_cluster_for_coding_claim() -> None:
    """条目级兜底：维度白名单漏配（use_cluster=True）时，长度/段位类结论仍不被聚类驳回"""
    report_text = _report_text()
    clusters = build_clusters(report_text, ["报告编号"])
    item: Dict[str, Any] = {
        "field": "报告编号",
        "type": "其他",
        "match": "不通过",
        "summary": LENGTH_SUMMARY,
    }

    patched, action = guard_item(item, clusters, report_text, use_cluster=True)

    assert patched is not None
    assert patched.get("match") == "不通过"
    assert action.get("action") == "keep"
    assert action.get("rule") == RULE_CLUSTER_SKIP


def test_consistency_dimension_still_rejects_false_positive() -> None:
    """一致性维度能力保留：页眉编号全文唯一簇，却报「不一致」→ 仍按 R5 驳回"""
    report_text = _report_text()
    clusters = build_clusters(report_text, ["页眉"])
    item: Dict[str, Any] = {
        "field": "页眉",
        "type": "其他",
        "match": "不通过",
        "summary": "页眉中的报告编号与正文列示的编号不一致",
    }

    patched, action = guard_item(item, clusters, report_text, use_cluster=True)

    assert not patched
    assert action.get("action") == "reject"
    assert action.get("rule") == RULE_CLUSTER_PASS


def test_node_whitelist_excludes_coding_dimensions() -> None:
    """维度白名单：编码规则维度不进白名单，且不占用聚类字段配额"""
    from graphs.nodes.evidence_guard_node import CLUSTER_SOURCES, _collect_cluster_fields

    assert "rptNoAudit" not in CLUSTER_SOURCES
    assert "originNoAudit" not in CLUSTER_SOURCES
    assert "rptCoverAudit" in CLUSTER_SOURCES

    coding_raw = json.dumps(_coding_payload(), ensure_ascii=False)
    cover_raw = json.dumps(
        {
            "label": "封面内容审核",
            "status": "通过",
            "details": [
                {
                    "index": 1,
                    "reviewContent": "页眉报告编号",
                    "reviewValue": REPORT_NO,
                    "subStatus": "一致",
                    "summary": "一致",
                }
            ],
        },
        ensure_ascii=False,
    )
    fields = _collect_cluster_fields(
        [
            ("rptNoAudit", "报告编号编码审核", coding_raw),
            ("rptCoverAudit", "封面内容审核", cover_raw),
        ]
    )
    assert "页眉报告编号" in fields
    assert "报告编号" not in fields
