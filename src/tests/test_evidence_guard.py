"""证据复核三件套测试：空 diff 熔断 / 结论-依据一致性 / 全文聚类

样本取自线上真实误判：
- aNo1：页眉「报告编号」误写为「报告编号」（两侧文本完全相同）
- aNo2：检测鉴定人字段缺失（签字为手写/图片，文本层不可判）
- aNo4：页眉编号与全文一致、无格式错误，却判「不通过」
- aNo3：缺陷描述语句不通（真实缺陷，必须保留，不能被复核误伤）
"""
import json
from typing import Any, Dict, List

from graphs.nodes._evidence_guard_helper import (
    build_clusters,
    cluster_field,
    evidence_pair,
    guard_audit_json,
    guard_item,
    guard_payload,
    has_affirmative_claim,
    has_empty_diff,
    has_negative_claim,
)


def _items() -> List[Dict[str, Any]]:
    """线上四条样本"""
    return [
        {
            "aNo": 1,
            "field": "页眉",
            "type": "错别字",
            "match": "不通过",
            "summary": "第203页页眉将“报告编号”误写为“报告编号”",
        },
        {
            "aNo": 2,
            "field": "检测鉴定人",
            "type": "字段缺失",
            "match": "待确认",
            "summary": "第3页签字表中检测鉴定人对应姓名、职业资格/职称证书编号、职称字段值为空；签字/签名/盖章通常为手写或图片，PDF 文本层无法判定是否已签，需人工复核",
        },
        {
            "aNo": 3,
            "field": "缺陷描述",
            "type": "语句不通",
            "match": "不通过",
            "summary": "共 3 处：1) 第144页138号缺陷描述中“竖向 3条，层 水平4条”语句不通；2) 第210页缺陷描述“墙面裂纹(竖向条)(L=1780mm，d层=0.12mm)”语句不通；3) 第213页缺陷描述“吊顶渗水”表述不完整",
        },
        {
            "aNo": 4,
            "field": "页眉",
            "type": "其他",
            "match": "不通过",
            "summary": "第239、240、241页页眉的报告编号为BA001JD04260110，与其他页一致，但对应页脚页码分别为235、236、237，无格式错误",
        },
    ]


def _report(pages: Dict[int, str]) -> str:
    """构造带【第N页】标记的报告全文"""
    return "".join(f"【第{int(page)}页】\n{text}\n" for page, text in sorted(pages.items()))


# ---------------- 基础解析 ----------------


def test_evidence_pair_parses_wrong_and_right():
    assert evidence_pair("第203页页眉将“报告编号”误写为“报告编号”") == ("报告编号", "报告编号")
    assert evidence_pair("“异意”应为“异议”") == ("异意", "异议")
    assert evidence_pair("没有配对写法的描述") == ("", "")


def test_empty_diff_only_hits_identical_sides():
    assert has_empty_diff("将“报告编号”误写为“报告编号”") is True
    # 全角/半角、空白差异不影响「相同」判定
    assert has_empty_diff("将“ＢＡ００１”误写为“BA001”") is True
    # 真正不同的错别字不得被熔断
    assert has_empty_diff("“框加结构”应为“框架结构”") is False


def test_affirmative_and_negative_claim_are_separated():
    assert has_affirmative_claim("与其他页一致，无格式错误") is True
    assert has_negative_claim("与其他页一致，无格式错误") is False
    assert has_negative_claim("第5页报告编号与其他页不一致") is True
    assert has_affirmative_claim("第5页报告编号与其他页不一致") is False


# ---------------- 三条核心规则 ----------------


def test_rule1_empty_diff_rejects_false_positive():
    """aNo1：两侧文本完全相同 → 空 diff 熔断，剔除该条"""
    kept, action = guard_item(_items()[0], {})
    assert kept == {}
    assert action["action"] == "reject"
    assert action["rule"] == "R1_空diff熔断"


def test_rule2_direction_mismatch_rejects_contradiction():
    """aNo4：摘要说「与其他页一致 / 无格式错误」却判不通过 → 剔除"""
    kept, action = guard_item(_items()[3], {})
    assert kept == {}
    assert action["action"] == "reject"
    assert action["rule"] == "R2_结论方向与依据相反"


def test_rule3_capability_limit_reclassifies_to_manual():
    """aNo2：手写/图片/文本层不可读 → 改归类为「人工复核」+ 待确认"""
    patched, action = guard_item(_items()[1], {})
    assert action["action"] == "downgrade"
    assert action["rule"] == "R3_能力边界改归类"
    assert patched["match"] == "待确认"
    assert patched["type"] == "人工复核"
    assert "人工复核" in patched["summary"]


def test_real_defect_is_not_touched():
    """aNo3：真实语句不通缺陷必须原样保留，不能被复核误伤"""
    original = _items()[2]
    kept, action = guard_item(original, {})
    assert action == {}
    assert kept == original


def test_guard_payload_stats_on_real_sample():
    """四条样本整体复核：2 条驳回、1 条降级、1 条保留"""
    payload = {"non_compliant_items": _items(), "status": "不通过"}
    result, actions, stats = guard_payload(payload, {})

    assert stats["total"] == 4
    assert stats["rejected"] == 2
    assert stats["downgraded"] == 1
    assert stats["kept"] == 1

    kept_items = result["non_compliant_items"]
    assert len(kept_items) == 2
    # aNo 重新连续编号
    assert [item["aNo"] for item in kept_items] == [1, 2]
    assert {item["field"] for item in kept_items} == {"检测鉴定人", "缺陷描述"}


# ---------------- 全文聚类 ----------------


def test_cluster_single_bucket_marks_consistent():
    """全文页眉编号完全一致 → 唯一簇，天然通过"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文第一页",
            2: "报告编号：BA001JD04260110\n正文第二页",
            3: "报告编号：BA001JD04260110\n正文第三页",
        }
    )
    cluster = cluster_field(report, "页眉")
    assert cluster["sampleCount"] == 3
    assert cluster["consistent"] is True
    assert cluster["majority"] == "BA001JD04260110"
    assert cluster["outliers"] == []


def test_cluster_detects_outlier_page():
    """出现离群页 → 保留结论并定位离群页"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
            4: "报告编号：BA001JD0426011O\n正文",
        }
    )
    cluster = cluster_field(report, "页眉")
    assert cluster["consistent"] is False
    assert cluster["outliers"][0]["pages"] == [4]


def test_cluster_rejects_consistency_claim_when_single_bucket():
    """聚类唯一簇时，「页眉不一致」类结论被剔除（aNo1/aNo4 的第二道防线）"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
        }
    )
    clusters = build_clusters(report, ["页眉"])
    item = {
        "aNo": 1,
        "field": "页眉",
        "type": "其他",
        "match": "不通过",
        "summary": "第2页页眉编号与全文存在差异",
    }
    kept, action = guard_item(item, clusters)
    assert kept == {}
    assert action["rule"] == "R5_全文聚类唯一簇"


def test_cluster_keeps_outlier_claim_with_evidence():
    """真的有离群页时，结论保留并补上聚类证据"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
            4: "报告编号：BA001JD0426011O\n正文",
        }
    )
    clusters = build_clusters(report, ["页眉"])
    item = {
        "aNo": 1,
        "field": "页眉",
        "type": "其他",
        "match": "不通过",
        "summary": "第4页页眉编号存在差异",
    }
    kept, action = guard_item(item, clusters)
    assert action["rule"] == "R6_全文聚类离群页"
    assert "全文聚类" in kept["summary"]


# ---------------- 兜底 ----------------


def test_guard_audit_json_handles_invalid_and_empty():
    assert guard_audit_json("", "x", {})[0] == ""
    assert guard_audit_json("not json", "x", {})[0] == "not json"
    assert guard_audit_json("[1,2,3]", "x", {})[0] == "[1,2,3]"


def test_guard_audit_json_roundtrip_keeps_json_valid():
    raw = json.dumps({"non_compliant_items": _items(), "status": "不通过"}, ensure_ascii=False)
    patched, actions, stats = guard_audit_json(raw, "文档内容格式审核", {})
    payload = json.loads(patched)
    assert isinstance(payload["non_compliant_items"], list)
    assert stats["rejected"] == 2
    assert all(action.get("source") == "文档内容格式审核" for action in actions)
