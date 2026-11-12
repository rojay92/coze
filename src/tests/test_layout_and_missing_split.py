"""D+E 验证：版式还原、表格结构化抽取、真假缺失分流"""
import json

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes._layout_extract_helper import (
    extract_table_fields,
    lookup_field_value,
    normalize_layout_text,
)
from graphs.nodes.format_audit_node import (
    _resolve_layout_missing,
    _to_content_payload,
)


def test_normalize_merges_label_and_value_split_by_newline() -> None:
    raw = "工程概况\n全线长度：\n9981.918米\n线路长度约\n5.2公里\n"
    text = normalize_layout_text(raw)
    assert "全线长度：9981.918米" in text
    assert "线路长度约5.2公里" in text


def test_normalize_keeps_paragraph_and_block_boundaries() -> None:
    raw = "说明：\n本报告依据国家现行标准编制，检测数据真实有效并由检测人员签字确认。\n第3章 检测结果\n结论：\n合格"
    text = normalize_layout_text(raw)
    # 长段落不承接；章节标题不做承接；末尾「合格」仍正常承接
    assert "说明：\n本报告依据" in text
    assert "第3章 检测结果" in text
    assert "合格" in text


def test_normalize_merges_bracket_split_across_lines() -> None:
    raw = "全线长度约9981.918米（含\n桥梁12座、隧道3座）"
    text = normalize_layout_text(raw)
    assert "（含桥梁12座、隧道3座）" in text


def test_extract_table_fields_from_text_rows() -> None:
    text = "工程名称 | 某某公路工程\n全线长度 | 9981.918米\n委托单位 | 某某建设集团"
    fields = extract_table_fields(None, text)
    assert fields["全线长度"] == ["9981.918米"]
    assert fields["委托单位"] == ["某某建设集团"]


def test_lookup_field_value_matches_wording_variants() -> None:
    fields = {"线路长度": ["5.2公里"], "全线长度": ["9981.918米"]}
    assert lookup_field_value(fields, "线路长") == "5.2公里"
    assert lookup_field_value(fields, "全线长度") == "9981.918米"
    assert lookup_field_value(fields, "不存在的字段") == ""


def test_resolve_layout_missing_suppresses_when_table_has_value() -> None:
    """表格结构化通道已取到值时，属抽取/版式缺陷，报告本身不缺项 → 抑制该条（不留待确认噪音）"""
    items = [
        {
            "field": "工程概况",
            "match": "不通过",
            "type": "字段缺失",
            "summary": "工程概况段落存在多处内容空缺：“线路长约 ”（第1页）",
        }
    ]
    resolved = _resolve_layout_missing(items, {"线路长度": ["5.2公里"]})
    assert resolved == []


def test_resolve_layout_missing_keeps_real_missing() -> None:
    items = [
        {
            "field": "委托单位",
            "match": "不通过",
            "type": "字段缺失",
            "summary": "委托单位字段为空（第2页）",
        }
    ]
    resolved = _resolve_layout_missing(items, {"线路长度": ["5.2公里"]})
    assert resolved[0]["match"] == "不通过"
    # 表格里也空 → 保持真缺失
    resolved_empty = _resolve_layout_missing(items, {"委托单位": []})
    assert resolved_empty[0]["match"] == "不通过"


def test_payload_status_passes_when_only_layout_issue_suppressed() -> None:
    """唯一的字段缺失条目被证明是抽取缺陷 → 0 条时必须判「通过」，不得出现 0 条却不通过"""
    result = {
        "non_compliant_items": [
            {
                "field": "工程概况",
                "type": "字段缺失",
                "match": "不通过",
                "summary": "工程概况段落存在多处内容空缺：“线路长约 ”（第1页）",
            }
        ],
        "status": "不通过",
    }
    payload = _to_content_payload(result, [], False, {"线路长度": ["5.2公里"]})
    body = json.loads(json.dumps(payload, ensure_ascii=False))
    assert body["status"] == "通过"
    # 11 类审核项固定全量列出，全部为「未发现/通过」，不产生不通过条目
    assert len(body["details"]) == 11
    assert all(d["reviewValue"] == "未发现" for d in body["details"])
    assert all(d["subStatus"] == "通过" for d in body["details"])
