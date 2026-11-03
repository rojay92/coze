"""P1/P2/P3 回归：字段候选装配、候选编号回填、模糊补抽、审核三态判定"""
from graphs.nodes._field_assembler import (
    apply_evidence,
    augment_missing,
    build_candidates,
    field_state,
    render_prompt,
)
from graphs.nodes.format_audit_node import _candidate_field_state, _resolve_layout_missing

SAMPLE_TEXT = """【第1页】
工程名称：井湾子家具城C座
委托单位：中国建筑第五工程局有限公司
报告编号：BA001JD04260110
签发日期：2026年2月26日
检测依据：GB/T 50344-2019 建筑结构检测技术标准

【第7页】
仪器名称        测试项目        仪器型号        唯一性编号
激光测距仪      建筑平面示意图  LM60            ZDJC-3370
钢卷尺          裂缝长度        5M              ZDJC-F2771
"""

SAMPLE_TABLES = [
    {
        "page": 7,
        "headers": ["仪器名称", "测试项目", "仪器型号", "唯一性编号"],
        "rows": [
            ["激光测距仪", "建筑平面示意图", "LM60", "ZDJC-3370"],
            ["钢卷尺", "裂缝长度", "5M", "ZDJC-F2771"],
        ],
    }
]

SAMPLE_TABLE_FIELDS = {
    "仪器名称": ["激光测距仪", "钢卷尺"],
    "仪器型号": ["LM60", "5M"],
    "唯一性编号": ["ZDJC-3370", "ZDJC-F2771"],
}


def test_build_candidates_maps_labels_with_page():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)

    eng = result["fields"]["engName"][0]
    assert eng["value"] == "井湾子家具城C座"
    assert eng["page"] == 1
    assert eng["id"].startswith("E")

    assert result["fields"]["reportNo"][0]["value"] == "BA001JD04260110"
    # 覆盖率：已覆盖字段数 + 缺失字段清单
    assert result["coverage"]["filled"] >= 4
    assert "engName" not in result["coverage"]["missing"]


def test_build_candidates_builds_equipment_rows_from_grid():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    equipment = result["arrays"]["equipment"]

    assert len(equipment) == 2
    assert equipment[0]["name"] == "激光测距仪"
    assert equipment[0]["no"] == "ZDJC-3370"
    assert equipment[0]["model"] == "LM60"
    assert equipment[0]["page"] == 7
    # 名称与编号必须来自同一行，不允许跨行配对
    assert equipment[1]["name"] == "钢卷尺"
    assert equipment[1]["no"] == "ZDJC-F2771"


def test_build_candidates_extracts_standard_codes():
    result = build_candidates(SAMPLE_TEXT)
    codes = [item["code"] for item in result["arrays"]["detectionStandards"]]
    assert "GB/T50344-2019" in codes


def test_render_prompt_is_compact_and_carries_ids():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    rendered = render_prompt(result)

    assert "编号\t字段\t报告原标签\t值\t页码" in rendered
    assert "engName" in rendered
    assert len(rendered) < len(SAMPLE_TEXT) * 2


def test_apply_evidence_corrects_mismatched_value():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    eng_id = result["fields"]["engName"][0]["id"]
    data = {"engName": "别的工程", "entrustUnit": "中国建筑第五工程局有限公司"}

    corrected, conflicts = apply_evidence(data, result, {"engName": eng_id})

    # 值以候选（原文逐字）为准；冲突同时留痕，便于质量统计
    assert corrected["engName"] == "井湾子家具城C座"
    assert conflicts == ["engName"]
    # 未引用候选的字段保持模型输出
    assert corrected["entrustUnit"] == "中国建筑第五工程局有限公司"


def test_apply_evidence_prefers_source_value_and_reports_conflict():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    entrust_id = result["fields"]["entrustUnit"][0]["id"]
    data = {"entrustUnit": "完全不相关的单位"}

    corrected, conflicts = apply_evidence(data, result, {"entrustUnit": entrust_id})

    assert corrected["entrustUnit"] == "中国建筑第五工程局有限公司"
    assert conflicts == ["entrustUnit"]


def test_apply_evidence_keeps_normalized_date():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    date_id = result["fields"]["issueDate"][0]["id"]
    data = {"issueDate": "2026-02-26"}

    corrected, conflicts = apply_evidence(data, result, {"issueDate": date_id})

    # 日期保留模型归一写法，不退回原文的「2026年2月26日」
    assert corrected["issueDate"] == "2026-02-26"
    assert conflicts == []


def test_augment_missing_recovers_alias_variant():
    text = "【第2页】\n工程名：某某大厦\n备注：无\n"
    result = build_candidates(text)
    missing_before = list(result["coverage"]["missing"])
    assert "engName" not in missing_before  # 已由别名命中

    # 人为清空后再用模糊补抽找回（容忍错字/插字）
    result["fields"].pop("engName", None)
    result["coverage"] = {"filled": 0, "total": 19, "missing": ["engName"], "ratio": 0.0}
    result = augment_missing(text, result)
    assert result["fields"].get("engName")


def test_field_state_three_states():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)

    assert field_state("engName", result, "井湾子家具城C座", SAMPLE_TEXT) == "ok"
    assert field_state("engName", result, "", SAMPLE_TEXT) == "mapped_missing"
    # 标签存在但没有任何候选 → 不可读（版式/OCR 影响）
    assert field_state("formDate", result, "", "成型日期：\n") == "unreadable"
    assert field_state("paramName", result, "", "正文没有该标签") == "absent"


def test_candidate_state_helper_maps_labels():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    assert _candidate_field_state(["工程名称"], result, SAMPLE_TEXT) == "mapped_missing"
    assert _candidate_field_state(["不存在的标签"], result, SAMPLE_TEXT) == ""


def test_resolve_layout_missing_downgrades_mapped_missing():
    result = build_candidates(SAMPLE_TEXT, SAMPLE_TABLE_FIELDS, SAMPLE_TABLES)
    items = [{"type": "字段缺失", "field": "工程名称", "summary": "工程名称处为空", "match": "不通过"}]

    # 报告此处为空，但候选表已解析到值 → 属抽取/映射缺陷，不能判「报告缺项」
    resolved = _resolve_layout_missing(items, {}, {}, "工程名称：\n", result)

    assert len(resolved) == 1
    assert resolved[0]["match"] == "待确认"
    assert "抽取" in resolved[0]["summary"]


def test_resolve_layout_missing_keeps_absent_as_fail():
    items = [{"type": "字段缺失", "field": "检测参数", "summary": "检测参数处为空", "match": "不通过"}]

    resolved = _resolve_layout_missing(items, {}, {}, "正文没有该标签", {})

    assert len(resolved) == 1
    assert resolved[0]["match"] == "不通过"
