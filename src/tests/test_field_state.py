"""字段存在性三态（absent/blank/placeholder/value）与缺失类幻觉拦截测试

口径（2026-02 定稿）：
- absent：文档中没有该字段标签 → 不判定（通过，不输出条目）；
- blank：标签存在但值为空 → 不通过（「字段存在但空白未填写」）；
- placeholder：取值为 / \\ ／ ＼ — 无 → 不判定（通过）；
- value：有实际取值 → 按业务规则判定。
空串绝不是占位符；行内定位到真实取值时不得误判 blank。
"""
from typing import Dict

from graphs.nodes._evidence_guard_helper import (
    compute_field_states,
    drop_absent_blank_items,
    is_missing_claim,
    missing_claim_candidates,
)
from graphs.nodes._field_state import (
    STATE_ABSENT,
    STATE_BLANK,
    STATE_PLACEHOLDER,
    STATE_VALUE,
)
from graphs.nodes.record_origin_no_extract_node import _number_states

DOC = (
    "建设工程质量检测原始记录\n"
    "委托编号：WT20230701-001\n"
    "报告编号：BG20230710001\n"
    "工程名称：XX市人民医院门诊楼改扩建工程\n"
    "样品编号：\n"
    "任务编号：/\n"
    "检测日期：2023年07月15日\n"
)


# ---------------------------------------------------------------------------
# compute_field_states
# ---------------------------------------------------------------------------


def test_compute_states_extracted_value_wins() -> None:
    states = compute_field_states({"reportNo": "BG20230710001"}, DOC)
    assert states["reportNo"] == STATE_VALUE


def test_compute_states_extracted_placeholder() -> None:
    states = compute_field_states({"taskNo": "无"}, DOC)
    assert states["taskNo"] == STATE_PLACEHOLDER


def test_compute_states_row_with_value_not_blank() -> None:
    """抽取为空但原文行内有真实取值 → value（回归：曾误判 blank）"""
    states = compute_field_states({"reportNo": ""}, DOC)
    assert states["reportNo"] == STATE_VALUE


def test_compute_states_row_empty_is_blank() -> None:
    """标签存在且行内为空 → blank"""
    states = compute_field_states({"sampleNo": ""}, DOC)
    assert states["sampleNo"] == STATE_BLANK


def test_compute_states_row_placeholder() -> None:
    """标签存在且行内为占位符 → placeholder"""
    states = compute_field_states({"taskNo": ""}, DOC)
    assert states["taskNo"] == STATE_PLACEHOLDER


def test_compute_states_label_absent() -> None:
    """原文没有该标签 → absent"""
    states = compute_field_states({"sampleName": ""}, DOC)
    assert states["sampleName"] == STATE_ABSENT


def test_compute_states_list_and_dict() -> None:
    states = compute_field_states({"items": [1], "extra": {}, "fieldState": {"x": "y"}}, DOC)
    assert states["items"] == STATE_VALUE
    assert states["extra"] == STATE_ABSENT
    assert "fieldState" not in states


# ---------------------------------------------------------------------------
# _number_states（原始记录五类编号）
# ---------------------------------------------------------------------------


def _no_data(**kwargs: str) -> Dict[str, str]:
    data = {"originNo": "", "reportNo": "", "entrustNo": "", "taskNo": "", "sampleNo": ""}
    data.update(kwargs)
    return data


def test_number_states_extracted_value() -> None:
    states = _number_states(DOC, _no_data(reportNo="BG20230710001"))
    assert states["reportNo"] == STATE_VALUE


def test_number_states_row_with_value_not_blank() -> None:
    """模型漏抽但原文行内有值 → value（回归：曾误判 blank 导致假不通过）"""
    states = _number_states(DOC, _no_data())
    assert states["reportNo"] == STATE_VALUE
    assert states["entrustNo"] == STATE_VALUE


def test_number_states_row_empty_is_blank() -> None:
    states = _number_states(DOC, _no_data())
    assert states["sampleNo"] == STATE_BLANK


def test_number_states_row_placeholder() -> None:
    states = _number_states(DOC, _no_data())
    assert states["taskNo"] == STATE_PLACEHOLDER


def test_number_states_absent_when_label_missing() -> None:
    states = _number_states(DOC, _no_data())
    assert states["originNo"] == STATE_ABSENT


def test_number_states_declared_true_is_blank() -> None:
    """模型声明存在但未抽到值 → blank（表格类文档行定位失效时的兜底）"""
    states = _number_states(DOC, _no_data(), declared={"originNo": True})
    assert states["originNo"] == STATE_BLANK


def test_number_states_declared_false_is_absent() -> None:
    """模型声明不存在 → absent（声明优先于行定位兜底）"""
    states = _number_states(DOC, _no_data(), declared={"sampleNo": False})
    assert states["sampleNo"] == STATE_ABSENT


def test_number_states_value_overrides_declared() -> None:
    """已抽到取值时声明不生效（取值优先于声明）"""
    states = _number_states(DOC, _no_data(reportNo="BG20230710001"), declared={"reportNo": False})
    assert states["reportNo"] == STATE_VALUE


# ---------------------------------------------------------------------------
# is_missing_claim / missing_claim_candidates
# ---------------------------------------------------------------------------


def test_is_missing_claim_by_type() -> None:
    assert is_missing_claim({"type": "字段缺失", "summary": "委托单位字段存在但空白未填写"})


def test_is_missing_claim_by_summary() -> None:
    assert is_missing_claim({"type": "其他", "summary": "样品编号字段存在但空白未填写"})


def test_is_missing_claim_rejects_other_types() -> None:
    assert not is_missing_claim({"type": "章节缺失", "summary": "缺少签字章节"})
    assert not is_missing_claim({"type": "逻辑矛盾", "summary": "证书有效期早于检测日期"})
    assert not is_missing_claim({"type": "页码异常", "summary": "第3页页面空白"})


def test_missing_claim_candidates_parentheses() -> None:
    candidates = missing_claim_candidates("环境条件（温湿度）")
    assert "环境条件（温湿度）" in candidates
    assert "环境条件" in candidates
    assert "温湿度" in candidates


def test_missing_claim_candidates_split_and_filter() -> None:
    candidates = missing_claim_candidates("委托单位、检测单位")
    assert candidates == ["委托单位", "检测单位"]
    # 单字标签被过滤
    assert missing_claim_candidates("人") == []


# ---------------------------------------------------------------------------
# drop_absent_blank_items
# ---------------------------------------------------------------------------


def _item(field: str, type_name: str = "字段缺失", summary: str = "") -> Dict[str, str]:
    return {
        "aNo": 0,
        "field": field,
        "type": type_name,
        "match": "不通过",
        "summary": summary or f"{field}字段存在但空白未填写",
    }


def test_drop_absent_blank_items_removes_hallucination() -> None:
    """栏位在原文中不存在 → 剔除（absent 不判定）"""
    items = [_item("样品名称"), _item("环境条件（温湿度）")]
    kept, dropped = drop_absent_blank_items(items, DOC)
    assert kept == []
    assert len(dropped) == 2


def test_drop_absent_blank_items_keeps_real_blank() -> None:
    """标签真实存在且为空 → 保留（真 blank 必须判不通过）"""
    items = [_item("样品编号")]
    kept, dropped = drop_absent_blank_items(items, DOC)
    assert len(kept) == 1
    assert dropped == []


def test_drop_absent_blank_items_keeps_row_with_value() -> None:
    """标签存在且行内有值 → 保留（交给其他规则/人工处理，不在本规则内拦截）"""
    items = [_item("报告编号")]
    kept, _ = drop_absent_blank_items(items, DOC)
    assert len(kept) == 1


def test_drop_absent_blank_items_ignores_non_missing_types() -> None:
    """非缺失类条目不拦截，即使字段在原文中找不到"""
    items = [
        _item("混凝土回弹仪证书有效期", "逻辑矛盾", "证书有效期早于检测日期"),
        _item("计算过程章节", "章节缺失", "缺少计算过程章节"),
    ]
    kept, dropped = drop_absent_blank_items(items, DOC)
    assert len(kept) == 2
    assert dropped == []


def test_drop_absent_blank_items_empty_text_keeps_all() -> None:
    items = [_item("样品名称")]
    kept, dropped = drop_absent_blank_items(items, "")
    assert len(kept) == 1
    assert dropped == []


def test_drop_absent_blank_items_partial_parentheses_hit() -> None:
    """括号内别名命中原文也算存在（如「环境条件（温度）」原文写「温度：20℃」）"""
    text = "温度：20℃\n湿度：45%\n"
    items = [_item("环境条件（温度）")]
    kept, dropped = drop_absent_blank_items(items, text)
    assert len(kept) == 1
    assert dropped == []
