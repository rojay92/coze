"""rptContentAudit 归并出口契约测试（方案一：按 11 类审核项归并，reviewValue 全量列出）。"""

from graphs.nodes._audit_kind_group import (
    CONTENT_AUDIT_LABEL,
    CONTENT_KIND_ORDER,
    build_content_audit_payload,
)


def _item(type_: str, summary: str, field: str = "", match: str = "不通过") -> dict:
    return {"type": type_, "summary": summary, "field": field, "match": match}


def test_review_content_only_from_eleven_kinds():
    # 编号不一致不属 11 类（属报告编号维度），兜底归入「其他」
    items = [
        _item("错别字", "第3页「检侧」应为「检测」"),
        _item("编号不一致", "首页编号与封面编号不一致"),
    ]
    payload = build_content_audit_payload(items, "不通过")
    kinds = [d["reviewContent"] for d in payload["details"]]
    assert set(kinds) <= set(CONTENT_KIND_ORDER)
    assert "错别字" in kinds
    assert "编号不一致" not in kinds
    assert "其他" in kinds


def test_review_value_lists_all_without_truncation():
    items = [_item("错别字", f"第{i}页「检侧」应为「检测」") for i in range(3, 15)]
    payload = build_content_audit_payload(items, "不通过")
    detail = next(d for d in payload["details"] if d["reviewContent"] == "错别字")
    value = detail["reviewValue"]
    assert "等" not in value and "…" not in value
    assert all(f"第{i}页" in value for i in range(3, 15))


def test_all_eleven_kinds_output_and_index_contiguous():
    items = [
        _item("页码异常", "第2页页码缺失"),
        _item("逻辑矛盾", "结论与数据矛盾"),
    ]
    payload = build_content_audit_payload(items, "不通过")
    details = payload["details"]
    # 11 类审核项固定全量列出（不论是否通过），顺序固定、index 从 1 连续
    assert [d["reviewContent"] for d in details] == list(CONTENT_KIND_ORDER)
    assert [d["index"] for d in details] == list(range(1, 12))
    hit = {d["reviewContent"]: d for d in details}
    assert "第2页页码缺失" in hit["页码异常"]["reviewValue"]
    assert hit["页码异常"]["subStatus"] == "不通过"
    assert hit["错别字"]["reviewValue"] == "未发现"
    assert hit["错别字"]["subStatus"] == "通过"
    assert hit["错别字"]["summary"] == "未发现该类问题"


def test_empty_status_still_lists_all_kinds():
    payload = build_content_audit_payload([], "")
    # 只允许通过/不通过；未命中就是通过
    assert payload["label"] == CONTENT_AUDIT_LABEL
    assert payload["status"] == "通过"
    assert len(payload["details"]) == 11
    assert all(d["reviewValue"] == "未发现" for d in payload["details"])
    assert all(d["subStatus"] == "通过" for d in payload["details"])


def test_pending_items_kept_and_marked():
    items = [
        _item("错别字", "第5页疑似错字", match="待确认"),
        _item("错别字", "第8页表述无误", match="通过"),
    ]
    payload = build_content_audit_payload(items, "待确认")
    detail = next((d for d in payload["details"] if d["reviewContent"] == "错别字"), None)
    assert detail is not None
    # 有明细即不通过（只允许通过/不通过），summary 不再写待人工确认
    assert detail["subStatus"] == "不通过"
    assert "待人工确认" not in detail["summary"]
    assert "第5页" in detail["reviewValue"]
    assert "第8页" not in detail["reviewValue"]  # 通过条目不列出
    assert payload["status"] == "不通过"


def test_summary_carriers_review_requirement():
    items = [_item("格式异常", "标题未居中"), _item("格式异常", "行距不一致")]
    payload = build_content_audit_payload(items, "不通过")
    detail = next(d for d in payload["details"] if d["reviewContent"] == "格式异常")
    assert "需修订后复核" in detail["summary"]
    assert "2 处" in detail["summary"]
    assert "待人工确认" not in detail["summary"]


def test_review_value_uses_location_colon_form():
    items = [_item("字段缺失", "未填写", field="委托单位")]
    payload = build_content_audit_payload(items, "不通过")
    detail = payload["details"][0]
    assert detail["reviewContent"] == "字段缺失"
    assert detail["reviewValue"] == "委托单位：未填写"


def test_status_rollup_fail_overrides_pending():
    items = [
        _item("错别字", "第3页错", match="不通过"),
        _item("格式异常", "第4页存疑", match="待确认"),
    ]
    payload = build_content_audit_payload(items, "不通过")
    assert payload["status"] == "不通过"
