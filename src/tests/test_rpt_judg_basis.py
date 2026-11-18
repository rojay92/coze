"""originJudgAudit 语义：判定依据一致性审核结果，由「原始记录标准一致性审核」节点输出。

覆盖：
1. 判定依据提取（结构化优先 / 文本标签行兜底 / 不误取检测依据）；
2. 一致性比对二值化：两侧一致 → 通过+一致；不一致 → 不通过+不一致；
   判定依据口径：报告无「判定依据」栏或栏值为「/」等占位符 → 视为没有、不比对（通过）；
   报告有「判定依据」栏但值为空 → 视为有，对侧有依据时判不一致；两侧都没有内容 → 通过；
3. details 契约：两侧多个判定依据逐条生成明细，rptReviewValue/originReviewValue 承载两侧文本；
4. 汇总节点：原样透传，并按分支计入「原始记录一致性审核」的问题数。
"""

import json
import os
import sys
from types import SimpleNamespace
from typing import Any, Dict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes.rpt_standard_audit_node import _judg_payload, _judg_state
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.state import SummaryAuditInput
from tools.std_basis import (
    JUDG_STATE_ABSENT,
    JUDG_STATE_EMPTY,
    JUDG_STATE_VALUE,
    basis_equal,
    detection_basis,
    judg_basis,
    judg_basis_state,
)

ORG_JUDG = "混凝土强度检验评定标准(GB/T 50107-2010)"
RPT_JUDG = "混凝土强度检验评定标准(GB/T 50107-2010)"


def _dump(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


# ---------------- 判定依据提取 ----------------
def test_judg_basis_prefers_structured_fields() -> None:
    data = {"judgStandards": [{"code": "GB/T 50107-2010", "name": "混凝土强度检验评定标准"}]}
    assert judg_basis(data, "判定依据：GB 50010-2010") == ORG_JUDG


def test_judg_basis_falls_back_to_label_line() -> None:
    text = "检测依据：GB 50204-2015\n判定依据：GB/T 50107-2010\n检测项目：抗压强度"
    assert judg_basis({}, text) == "GB/T 50107-2010"


def test_judg_basis_ignores_detection_basis() -> None:
    """只有检测依据、没有判定依据时不得把检测标准当判定依据"""
    assert judg_basis({}, "检测依据：GB 50204-2015") == ""


def test_detection_basis_still_renders_report_section() -> None:
    text = "\n".join(["三、检测依据", "《建筑结构检测技术标准》GB/T 50344-2019", "四、检测设备"])
    assert detection_basis({}, text) == "《建筑结构检测技术标准》GB/T 50344-2019"
    assert detection_basis({"detectionStandards": ["兜底值"]}, "无相关章节") == "兜底值"


# ---------------- 判定依据栏位状态（value / empty / absent） ----------------
def test_judg_basis_state_value() -> None:
    items, state = judg_basis_state({"judgStandards": [{"code": "GB 8076-2008"}]}, "")
    assert state == JUDG_STATE_VALUE
    assert items == ["GB 8076-2008"]


def test_judg_basis_state_absent_when_no_label() -> None:
    items, state = judg_basis_state({}, "报告编号：X\n检测项目：抗压强度")
    assert state == JUDG_STATE_ABSENT
    assert items == []


def test_judg_basis_state_absent_when_placeholder() -> None:
    for placeholder in ("/", "\\", "／", "＼"):
        items, state = judg_basis_state({}, f"判定依据：{placeholder}\n检测日期：2023-07-15")
        assert state == JUDG_STATE_ABSENT, placeholder
        assert items == []


def test_judg_basis_state_empty_when_blank_value() -> None:
    items, state = judg_basis_state({}, "判定依据：\n检测日期：2023-07-15")
    assert state == JUDG_STATE_EMPTY
    assert items == []


def test_judg_basis_state_wrapped_values() -> None:
    items, state = judg_basis_state({}, "判定依据：GB 8076-2008、\nJT/T 523-2022\n检测日期：2023-07-15")
    assert state == JUDG_STATE_VALUE
    assert items == ["GB 8076-2008", "JT/T 523-2022"]


def test_judg_basis_state_structured_placeholder_is_absent() -> None:
    """结构化把占位符「/」当成判定依据时，业务口径仍视为没有"""
    items, state = judg_basis_state({"judgStandards": [{"code": "/"}]}, "判定依据：/")
    assert state == JUDG_STATE_ABSENT
    assert items == []


# ---------------- 节点内的栏位状态实现（与 tools.std_basis 口径一致） ----------------
def test_node_judg_state_matches_tool_states() -> None:
    assert _judg_state({}, "判定依据：\n检测日期：2023-07-15") == ([], "empty")
    assert _judg_state({}, "判定依据：/\n检测日期：2023-07-15") == ([], "absent")
    assert _judg_state({}, "检测依据：GB 50204-2015") == ([], "absent")
    assert _judg_state({"judgStandards": [{"code": "/"}]}, "判定依据：/") == ([], "absent")
    items, state = _judg_state({}, "判定依据：GB 8076-2008、\nJT/T 523-2022\n检测日期：2023-07-15")
    assert state == "value"
    assert items == ["GB 8076-2008", "JT/T 523-2022"]


# ---------------- 判定依据：一致性比对（details 契约） ----------------
def test_judg_same_basis_passes() -> None:
    payload = _judg_payload(RPT_JUDG, ORG_JUDG)
    assert payload["itemStatus"] == "通过"
    assert "matched" not in payload
    assert "orgJudg" not in payload
    rows = payload["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "一致"
    assert "GB/T 50107-2010" in rows[0]["rptReviewValue"]
    assert "GB/T 50107-2010" in rows[0]["originReviewValue"]
    assert rows[0]["summary"]


def test_judg_different_basis_fails() -> None:
    payload = _judg_payload("GB 50026-2020", ORG_JUDG)
    assert payload["itemStatus"] == "不通过"
    rows = payload["details"]
    assert all(row["subStatus"] == "不一致" for row in rows)
    assert any("未标注" in row["summary"] for row in rows)


def test_judg_version_diff_is_inconsistent() -> None:
    same, note = basis_equal("GB/T 50107-2002", "GB/T 50107-2010")
    assert same is False
    assert "版本" in note


def test_judg_multi_values_expand_to_details() -> None:
    """以原始记录为主侧：原始记录缺的标准逐条列，报告多出的标准不判定"""
    payload = _judg_payload("GB 50026-2020；GB/T 50107-2010", "GB/T 50107-2010；GB 50204-2015")
    rows = payload["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "不一致"
    assert "GB 50204-2015" in rows[0]["originReviewValue"]
    assert "未标注" in rows[0]["summary"]
    assert payload["itemStatus"] == "不通过"
    # 报告侧多出的 GB 50026-2020 不进入明细、不影响结论
    assert all("GB 50026-2020" not in row["rptReviewValue"] for row in rows)


def test_judg_report_label_empty_counts_as_present() -> None:
    """报告有「判定依据」栏但值为空 → 视为有 → 判不一致；原始记录引用逐条列出"""
    payload = _judg_payload("", ORG_JUDG, JUDG_STATE_EMPTY, JUDG_STATE_VALUE)
    assert payload["itemStatus"] == "不通过"
    rows = payload["details"]
    assert rows[0]["subStatus"] == "不一致"
    assert "GB/T 50107-2010" in rows[0]["originReviewValue"]
    assert rows[0]["rptReviewValue"] == ""
    assert "报告「判定依据」栏存在但未填写" in rows[0]["summary"]


def test_judg_origin_label_empty_is_inconsistent() -> None:
    """原始记录有「判定依据」栏但值为空、报告有值 → 不一致"""
    payload = _judg_payload(RPT_JUDG, "", JUDG_STATE_VALUE, JUDG_STATE_EMPTY)
    assert payload["itemStatus"] == "不通过"
    assert payload["details"][0]["subStatus"] == "不一致"
    assert "该份原始记录「判定依据」栏存在但未填写" in payload["details"][0]["summary"]


def test_judg_report_label_absent_is_inconsistent() -> None:
    """报告没有「判定依据」栏、原始记录有值 → 判不一致（2026-05 口径：报告不存在即不一致）"""
    payload = _judg_payload("", ORG_JUDG, JUDG_STATE_ABSENT, JUDG_STATE_VALUE)
    assert payload["itemStatus"] == "不通过"
    assert payload["details"][0]["subStatus"] == "不一致"
    assert "报告未标注「判定依据」栏" in payload["details"][0]["summary"]


def test_judg_both_missing_is_consistent() -> None:
    """两侧都没有判定依据内容 → 通过（口径：两侧都没有保持通过）"""
    payload = _judg_payload("", "")
    assert payload["itemStatus"] == "通过"
    assert payload["details"][0]["subStatus"] == "一致"
    assert "均没有判定依据内容" in payload["details"][0]["summary"]

    payload2 = _judg_payload("", "", JUDG_STATE_EMPTY, JUDG_STATE_ABSENT)
    assert payload2["itemStatus"] == "通过"
    assert "均没有判定依据内容" in payload2["details"][0]["summary"]


# ---------------- 汇总节点：透传 + 计入问题数 ----------------
def test_summary_passthrough_and_counts_issue() -> None:
    judg = _dump(_judg_payload("GB 50026-2020", ORG_JUDG))
    out = summary_audit_node(SummaryAuditInput(originJudgAudit=judg), None, SimpleNamespace(context=None))
    # 汇总节点输出前会补齐全输出变量的 label 属性（其余字段原样透传）
    assert json.loads(out.originJudgAudit) == {**json.loads(judg), "label": "原始记录判定标准一致性审核"}
    assert "共 1 类问题" in out.totalResult
    detail: Dict[str, Any] = json.loads(out.originJudgAudit)
    assert detail["itemStatus"] == "不通过"
    assert detail["label"] == "原始记录判定标准一致性审核"


def test_summary_counts_issue_when_report_side_missing() -> None:
    """报告无「判定依据」栏、原始记录有值 → 判不一致并计入问题数；报告有栏但空 → 同样计入"""
    skipped = _dump(_judg_payload("", ORG_JUDG, JUDG_STATE_ABSENT, JUDG_STATE_VALUE))
    out = summary_audit_node(SummaryAuditInput(originJudgAudit=skipped), None, SimpleNamespace(context=None))
    assert "共 1 类问题" in out.totalResult

    empty = _dump(_judg_payload("", ORG_JUDG, JUDG_STATE_EMPTY, JUDG_STATE_VALUE))
    out2 = summary_audit_node(SummaryAuditInput(originJudgAudit=empty), None, SimpleNamespace(context=None))
    assert "共 1 类问题" in out2.totalResult
