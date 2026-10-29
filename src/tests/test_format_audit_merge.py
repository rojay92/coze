"""报告格式审核合并逻辑单元测试：页码/页眉页脚的系统性同类异常只保留一条，禁止逐页罗列"""
from typing import Any, Dict, List

from graphs.nodes.format_audit_node import (
    _collapse_repeated_items,
    _infer_type,
    _to_contex_payload,
)

PAGE_ITEM_TEMPLATE: Dict[str, str] = {"field": "页码", "match": "不通过"}


def _build_items(type_name: str, summaries: List[str]) -> List[Dict[str, Any]]:
    """按给定 type 与多条 summary 构造模型输出条目"""
    items: List[Dict[str, Any]] = []
    for summary in summaries:
        item: Dict[str, Any] = dict(PAGE_ITEM_TEMPLATE)
        item["summary"] = summary
        if type_name:
            item["type"] = type_name
        items.append(item)
    return items


def test_merge_when_type_is_page_number_error() -> None:
    """type 正确为「页码异常」时，多条合并为一条并保留页范围"""
    items = _build_items(
        "页码异常",
        ["本页实际第2页，页脚标3", "本页实际第3页，页脚标4", "本页实际第4页，页脚标5"],
    )
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页码异常"
    assert merged[0]["field"] == "页码"
    assert "同类问题共 3 处" in merged[0]["summary"]
    assert "涉及第2-4页" in merged[0]["summary"]


def test_merge_when_type_drifts_to_format_error() -> None:
    """type 漂移为「格式异常」时，按关键词兜底仍合并为一条"""
    items = _build_items(
        "格式异常",
        ["本页实际第2页，页脚标3", "本页实际第3页，页脚标4", "本页实际第4页，页脚标5"],
    )
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页码异常"
    assert "同类问题共 3 处" in merged[0]["summary"]


def test_merge_when_type_drifts_to_field_inconsistency() -> None:
    """type 漂移为「字段不一致」时，同样合并为一条"""
    items = _build_items("字段不一致", ["第2页页脚标注3", "第3页页脚标注4"])
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页码异常"


def test_merge_when_model_omits_type() -> None:
    """模型未给 type 时，兜底推导应判为页码异常而非逻辑矛盾"""
    assert _infer_type("页码", "页脚数字与页序不符") == "页码异常"
    assert _infer_type("页眉页脚", "第2-4页为「第2页 共10页」，顺序不符") == "页眉页脚异常"
    items = _build_items("", ["本页实际第2页，页脚数字与页序不符", "本页实际第3页，页脚数字与页序不符"])
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页码异常"


def test_page_and_header_footer_merge_into_separate_single_items() -> None:
    """页码与页眉页脚各自合并为一条，两类不互相吞并"""
    items: List[Dict[str, Any]] = _build_items("页码异常", ["第2页页码为3", "第3页页码为4"])
    items.extend(_build_items("页眉页脚异常", ["第2页页眉缺失", "第3页页眉缺失"]))
    merged = _collapse_repeated_items(items)
    types = sorted(str(item["type"]) for item in merged)
    assert types == ["页眉页脚异常", "页码异常"]
    assert len(merged) == 2


def test_single_item_keeps_type_normalized() -> None:
    """仅一条时保留原条目，但 type 归一为合并桶名，保证下游统计一致"""
    merged = _collapse_repeated_items(_build_items("格式异常", ["页码与页序不符，仅一处"]))
    assert len(merged) == 1
    assert merged[0]["type"] == "页码异常"


def test_other_types_are_not_merged() -> None:
    """非页码/页眉页脚类问题不受合并影响，逐条保留"""
    items: List[Dict[str, Any]] = [
        {"field": "检测结论", "match": "不通过", "summary": "缺少结论", "type": "字段缺失"},
        {"field": "附件", "match": "不通过", "summary": "缺少附件", "type": "字段缺失"},
    ]
    merged = _collapse_repeated_items(items)
    assert len(merged) == 2


def test_to_contex_payload_collapses_page_items() -> None:
    """端到端结构转换：多条页码问题只产出一条 non_compliant_items"""
    result: Dict[str, Any] = {
        "status": "不通过",
        "审核内容": [
            {"field": "页码", "type": "页码异常", "match": "不通过", "summary": "本页实际第2页，页脚标3"},
            {"field": "页码", "type": "页码异常", "match": "不通过", "summary": "本页实际第3页，页脚标4"},
            {"field": "页码", "type": "页码异常", "match": "不通过", "summary": "本页实际第4页，页脚标5"},
        ],
    }
    payload = _to_contex_payload(result, [])
    page_items = [item for item in payload["non_compliant_items"] if item["type"] == "页码异常"]
    assert len(page_items) == 1
    assert "同类问题共 3 处" in page_items[0]["summary"]
    assert "涉及第2-4页" in page_items[0]["summary"]


def test_non_enum_page_type_drift_merges() -> None:
    """模型自造 type「页眉页脚顺序错误」时仍归入页眉页脚桶合并（真实线上样本回归）"""
    samples: List[str] = [
        "“第 222 页 共 251 页”顺序错误，规范顺序应为“共251页 第222页”",
        "“第 223 页 共 251 页”顺序错误，规范顺序应为“共251页 第223页”",
        "“第 224 页 共 251 页”顺序错误，规范顺序应为“共251页 第224页”",
    ]
    items: List[Dict[str, Any]] = []
    for offset, summary in enumerate(samples):
        items.append(
            {
                "field": f"第{226 + offset}页",
                "match": "不通过",
                "summary": summary,
                "type": "页眉页脚顺序错误",
            }
        )
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页眉页脚异常"
    assert "共 3 处" in str(merged[0]["summary"])
    assert _infer_type(items[0]["field"], items[0]["summary"]) == "页眉页脚异常"


def test_spaced_total_page_text_detected_without_type() -> None:
    """type 缺失且 summary 写「共 251 页」（带空格）时仍可识别为页眉页脚类并合并"""
    items = _build_items(
        "",
        [
            "“第 222 页 共 251 页”顺序错误",
            "“第 223 页 共 251 页”顺序错误",
        ],
    )
    merged = _collapse_repeated_items(items)
    assert len(merged) == 1
    assert merged[0]["type"] == "页眉页脚异常"


def test_to_contex_payload_normalizes_non_enum_page_type() -> None:
    """端到端：模型输出白名单外 type 时，payload 中归一为「页眉页脚异常」且只保留一条"""
    result: Dict[str, Any] = {
        "status": "不通过",
        "non_compliant_items": [
            {
                "field": f"第{226 + i}页",
                "match": "不通过",
                "type": "页眉页脚顺序错误",
                "summary": f"“第 {222 + i} 页 共 251 页”顺序错误",
            }
            for i in range(4)
        ],
    }
    payload = _to_contex_payload(result)
    items = payload["non_compliant_items"]
    assert len(items) == 1
    assert items[0]["type"] == "页眉页脚异常"
    assert items[0]["aNo"] == 1


def test_body_problem_mentioning_total_pages_not_merged() -> None:
    """正文类问题（field 非页范围）即使提到「共N页」也不应被误合并为页眉页脚"""
    items: List[Dict[str, Any]] = [
        {"field": "必要章节", "match": "不通过", "type": "章节缺失", "summary": "报告共251页，缺少目录与附件章节"},
        {"field": "检测结论", "match": "不通过", "type": "字段缺失", "summary": "报告共251页，结论章节未填写"},
    ]
    merged = _collapse_repeated_items(items)
    assert len(merged) == 2
    assert {str(item["type"]) for item in merged} == {"章节缺失", "字段缺失"}
