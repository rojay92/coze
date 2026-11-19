"""报告基础信息审核明细按「审核项」归并的行为测试

覆盖：
1. 无问题 → 仍固定输出 13 条审核项，全部「通过 / 未发现」
2. 同类多处问题（3 处错别字）→ 只占「错别字」1 条，summary 内合并为「共3处」
3. 不同类型问题 → 各自 1 条，顺序/index 固定，顶层结论取不通过
4. 非白名单的 reviewValue → 归入「其他」，不新增行数
5. 上游无条目但结论为不通过 → 保留原结论（不臆造通过）
"""

from typing import Any, Dict

from graphs.nodes._audit_kind_group import KIND_ORDER, group_audit_kinds

LABEL = "报告基础信息审核"


def _payload(items: list, status: str = "不通过") -> Dict[str, Any]:
    return {"label": "报告基础信息审核", "status": status, "details": items}


def _item(content: str, value: str, sub_status: str, summary: str, index: int) -> Dict[str, Any]:
    return {
        "index": index,
        "reviewContent": content,
        "reviewValue": value,
        "subStatus": sub_status,
        "summary": summary,
    }


def test_no_issue_still_lists_all_kinds() -> None:
    result = group_audit_kinds(_payload([], status="通过"), LABEL)

    details = result["details"]
    assert result["label"] == LABEL
    assert result["status"] == "通过"
    assert len(details) == len(KIND_ORDER)
    assert [row["reviewContent"] for row in details] == list(KIND_ORDER)
    assert [row["index"] for row in details] == list(range(1, len(KIND_ORDER) + 1))
    assert all(row["subStatus"] == "通过" for row in details)
    assert all(row["reviewValue"] == "未发现" for row in details)


def test_same_kind_issues_are_merged_into_one_row() -> None:
    payload = _payload(
        [
            _item("异意", "错别字", "不通过", "第2页“异意”→异议", 1),
            _item("检侧", "错别字", "不通过", "第5页“检侧”→检测", 2),
            _item("混泥土", "错别字", "不通过", "第9页“混泥土”→混凝土", 3),
        ]
    )

    result = group_audit_kinds(payload, LABEL)
    details = result["details"]
    assert len(details) == len(KIND_ORDER)
    typo_rows = [row for row in details if row["reviewContent"] == "错别字"]
    assert len(typo_rows) == 1
    row = typo_rows[0]
    assert row["reviewValue"] == "发现 3 处"
    assert row["subStatus"] == "不通过"
    assert "共3处" in row["summary"]
    assert "异意" in row["summary"] and "混泥土" in row["summary"]
    assert result["status"] == "不通过"


def test_different_kinds_keep_fixed_order() -> None:
    payload = _payload(
        [
            _item("页码", "页码异常", "不通过", "第3页被拆成“第 3 页”", 1),
            _item("报告编号", "编号不一致", "不通过", "封面为'A'，第3页为'B'", 2),
        ]
    )

    result = group_audit_kinds(payload, LABEL)
    details = result["details"]
    page_row = details[KIND_ORDER.index("页码异常")]
    code_row = details[KIND_ORDER.index("编号不一致")]
    assert page_row["reviewValue"] == "发现 1 处"
    assert code_row["reviewValue"] == "发现 1 处"
    assert sum(1 for row in details if row["subStatus"] == "不通过") == 2
    assert result["status"] == "不通过"


def test_unknown_review_value_falls_into_other() -> None:
    payload = _payload([_item("某要素", "填写风格异常项", "不通过", "位置不明", 1)])

    result = group_audit_kinds(payload, LABEL)
    details = result["details"]
    assert len(details) == len(KIND_ORDER)
    other_row = details[KIND_ORDER.index("其他")]
    assert other_row["reviewValue"] == "发现 1 处"
    assert result["status"] == "不通过"


def test_source_fail_status_is_kept_when_no_items() -> None:
    result = group_audit_kinds(_payload([], status="不通过"), LABEL)
    assert result["status"] == "不通过"
    assert len(result["details"]) == len(KIND_ORDER)


def test_empty_payload_does_not_claim_pass() -> None:
    result = group_audit_kinds("", LABEL)
    assert result["status"] == ""
    assert len(result["details"]) == len(KIND_ORDER)
    assert all(row["subStatus"] == "通过" for row in result["details"])


def test_placeholder_field_is_not_shown_in_review_value() -> None:
    """定位缺失（内部占位「未命名审核项」）不得作为审核内容展示"""
    from graphs.nodes._audit_kind_group import build_content_audit_payload

    items = [
        {
            "type": "错别字",
            "field": "未命名审核项",
            "match": "不通过",
            "summary": "全文发现 3 处错别字：建筑垃极→建筑垃圾（第6页）",
        }
    ]
    payload = build_content_audit_payload(items, "不通过")
    row = next(d for d in payload["details"] if d["reviewContent"] == "错别字")
    assert "未命名审核项" not in row["reviewValue"]
    assert row["reviewValue"].startswith("全文发现 3 处错别字")
    assert row["subStatus"] == "不通过"
    # 处数取聚合条目的实际问题数，而不是「1 条 = 1 处」
    assert "发现 3 处错别字" in row["summary"]


def test_field_same_as_kind_is_not_repeated_in_review_value() -> None:
    """定位与审核项同名时不重复展示前缀，避免「错别字：存在3处错别字…」"""
    from graphs.nodes._audit_kind_group import build_content_audit_payload

    items = [{"type": "错别字", "field": "错别字", "match": "不通过", "summary": "建筑垃极→建筑垃圾（第6页）"}]
    payload = build_content_audit_payload(items, "不通过")
    row = next(d for d in payload["details"] if d["reviewContent"] == "错别字")
    assert row["reviewValue"] == "建筑垃极→建筑垃圾（第6页）"


def test_field_prefix_duplicated_in_summary_is_dropped() -> None:
    """summary 已以定位开头时不再重复前缀，避免「职业资格表：职业资格表中…」"""
    from graphs.nodes._audit_kind_group import build_content_audit_payload

    items = [
        {
            "type": "字段缺失",
            "field": "职业资格表",
            "match": "不通过",
            "summary": "职业资格表中廖振华、谭文强行岗位字段为空（第3页）",
        }
    ]
    payload = build_content_audit_payload(items, "不通过")
    row = next(d for d in payload["details"] if d["reviewContent"] == "字段缺失")
    assert row["reviewValue"] == "职业资格表中廖振华、谭文强行岗位字段为空（第3页）"
    assert "职业资格表：" not in row["reviewValue"]
