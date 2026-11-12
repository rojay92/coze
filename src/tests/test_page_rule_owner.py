"""页码连续性「单一 owner」回归测试

覆盖三条口径：
1. 页码数值/连续性/缺号/重号/空白页/重复页由确定性规则统一判定；
2. 标错连带产生的重号、缺号并入同一条摘要，不再拆成两条同源结论；
3. 模型侧同类条目一律丢弃，但「书写形式」矛盾与内容级连续性必须保留。
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from graphs.nodes._audit_item_schema import read_items
from graphs.nodes.format_audit_node import (
    _blank_duplicate_page_items,
    _is_page_continuity_item,
    _page_number_items,
    _rule_based_items,
    _to_content_payload,
)

BODY_TEMPLATE = "第{p}页正文：检测依据、检测数据与结论说明，各页内容互不相同，编号{p}。"


def build_report(labels: List[Optional[int]], body_counts: Optional[List[int]] = None) -> str:
    """按物理页序拼报告：labels 为每页页脚印刷页码（None 表示无页码标注）"""
    blocks: List[str] = []
    for index, printed in enumerate(labels, start=1):
        footer = "" if printed is None else f"第{printed}页 共{len(labels)}页"
        body = BODY_TEMPLATE.format(p=index)
        if body_counts is not None and index <= len(body_counts):
            body = body * max(body_counts[index - 1], 1) if body_counts[index - 1] > 0 else ""
        blocks.append(f"【第{index}页】\n{footer}\n{body}")
    return "\n".join(blocks)


def test_mislabel_merges_duplicate_and_missing_into_one_item() -> None:
    labels: List[Optional[int]] = [
        15 if physical == 16 else physical for physical in range(1, 21)
    ]
    items = _page_number_items(build_report(labels))
    assert len(items) == 1, items
    summary = items[0]["summary"]
    assert "标为第15页" in summary
    assert "重号" in summary
    assert "缺号" in summary
    assert "第15页后直接为第17页" in summary


def test_real_missing_page_detected_by_sequence() -> None:
    # 物理缺一页：第16页被删除，印刷页码从15直接跳到17，逐页比对仍对齐
    labels: List[Optional[int]] = [
        physical if physical <= 15 else physical + 1 for physical in range(1, 20)
    ]
    summaries = " ".join(item["summary"] for item in _page_number_items(build_report(labels)))
    assert "缺号" in summaries
    assert "第15页后直接为第17页" in summaries


def test_duplicate_page_number_reported() -> None:
    labels: List[Optional[int]] = list(range(1, 11))
    labels[4] = 4  # 第5页与第4页标成同一页码
    summaries = " ".join(item["summary"] for item in _page_number_items(build_report(labels)))
    assert "重号" in summaries


def test_blank_and_duplicate_pages_detected() -> None:
    report = build_report(list(range(1, 8)), body_counts=[1, 1, 0, 1, 1, 1, 1])
    items = _blank_duplicate_page_items(report)
    blank = [item for item in items if "空白页" in item["summary"]]
    assert blank, items
    assert "正文第3页" in blank[0]["summary"]

    repeated_body = BODY_TEMPLATE.format(p=99) * 2
    report_dup = build_report(list(range(1, 6)))
    report_dup = report_dup.replace(BODY_TEMPLATE.format(p=5), repeated_body)
    report_dup = report_dup.replace(BODY_TEMPLATE.format(p=4), repeated_body)
    dup_items = [item for item in _blank_duplicate_page_items(report_dup) if "重复页" in item["summary"]]
    assert dup_items, report_dup
    assert "第4、第5页正文完全一致" in dup_items[0]["summary"]


def test_blank_rule_skips_normal_report() -> None:
    assert _blank_duplicate_page_items(build_report(list(range(1, 6)))) == []


def test_model_page_continuity_item_dropped() -> None:
    assert _is_page_continuity_item("内容连续性", "第16页缺失，第15页后直接跳转至第17页，内容不连续")
    assert _is_page_continuity_item("页码", "正文页序跳号，第15页后直接为第17页")


def test_content_level_continuity_and_form_issue_kept() -> None:
    assert not _is_page_continuity_item("内容连续性", "第3章与第4章之间内容不连续，缺少过渡段落")
    assert not _is_page_continuity_item("页码", "页脚「第 1 6 页」被拆断，疑似排版错误")
    assert not _is_page_continuity_item("内容连续性", "跨页表格续表缺少续表标识，内容衔接断裂")


def test_payload_keeps_only_rule_conclusion_for_page_continuity() -> None:
    labels: List[Optional[int]] = [
        15 if physical == 16 else physical for physical in range(1, 21)
    ]
    report = build_report(labels)
    model_result: Dict[str, Any] = {
        "审核内容": [
            {
                "field": "内容连续性",
                "type": "内容不连续",
                "match": "不通过",
                "summary": "第16页缺失，第15页后直接跳转至第17页，内容不连续",
            },
            {
                "field": "页码",
                "type": "页码异常",
                "match": "不通过",
                "summary": "页脚「第 1 6 页」被拆断，疑似排版错误",
            },
            {
                "field": "内容连续性",
                "type": "内容不连续",
                "match": "不通过",
                "summary": "第3章与第4章之间内容不连续，缺少过渡段落",
            },
        ]
    }
    payload = _to_content_payload(model_result, extra_items=_rule_based_items(report), table_fields={})
    details = payload["details"]
    joined = " ".join(str(detail.get("reviewValue", "")) for detail in details)
    # 模型同源结论被丢弃，只剩规则的一条
    assert "第16页缺失" not in joined
    # 规则结论保留（含重号/缺号）
    assert "标为第15页" in joined
    # 书写形式与内容级连续性保留
    assert "被拆断" in joined
    assert "第3章与第4章之间" in joined
    kinds = [str(detail.get("reviewContent", "")) for detail in details]
    assert kinds.count("页码异常") == 1


def test_prompt_single_owner_wording() -> None:
    cfg_path = os.path.join(os.getenv("COZE_WORKSPACE_PATH", "/workspace/projects"), "config/format_audit_llm_cfg.json")
    with open(cfg_path, "r", encoding="utf-8") as fd:
        sp = json.load(fd)["sp"]
    assert "b) X 的连续性" not in sp, "整篇提示词仍在要求模型判页码连续性"
    assert "不得输出此类结论" in sp
    assert "书写形式" in sp
    chunk_path = os.path.join(os.getenv("COZE_WORKSPACE_PATH", "/workspace/projects"), "config/chunk_scan_llm_cfg.json")
    with open(chunk_path, "r", encoding="utf-8") as fd:
        chunk_sp = json.load(fd)["sp"]
    assert "不得报告此类问题" in chunk_sp
    assert "空白页、重复页由系统规则判定" in chunk_sp
