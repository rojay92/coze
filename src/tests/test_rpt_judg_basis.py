"""originJudgAudit 语义：判定依据一致性审核结果，由「原始记录标准一致性审核」节点输出。

覆盖：
1. 判定依据提取（结构化优先 / 文本标签行兜底 / 不误取检测依据）；
2. 一致性比对三态：两侧一致 → 通过+一致；不一致 → 不通过+不一致；任一侧缺失或两侧均缺失 → 无法判定；
3. 汇总节点：原样透传，并按分支计入「原始记录一致性审核」的问题数/待确认数；
4. 网页渲染：判定依据区块与两侧对照展示。
"""

import json
import os
import sys
from types import SimpleNamespace
from typing import Any, Dict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes.report_webview_node import _build_view_model, _render_html
from graphs.nodes.rpt_standard_audit_node import _judg_payload
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.state import ReportWebviewInput, SummaryAuditInput
from tools.std_basis import basis_equal, detection_basis, judg_basis, judg_branch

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


# ---------------- 判定依据：一致性比对 ----------------
def test_judg_same_basis_passes() -> None:
    payload = _judg_payload(RPT_JUDG, ORG_JUDG)
    assert payload["status"] == "通过"
    assert payload["matched"] == "一致"
    assert payload["orgJudg"] == ORG_JUDG
    assert judg_branch(payload) == "origin"


def test_judg_different_basis_fails() -> None:
    payload = _judg_payload("GB 50026-2020", ORG_JUDG)
    assert payload["status"] == "不通过"
    assert payload["matched"] == "不一致"
    assert "不一致" in payload["summary"]


def test_judg_version_diff_is_inconsistent() -> None:
    same, note = basis_equal("GB/T 50107-2002", "GB/T 50107-2010")
    assert same is False
    assert "版本" in note


def test_judg_missing_side_is_unknown() -> None:
    payload = _judg_payload("", ORG_JUDG)
    assert payload["status"] == "无法判定"
    assert payload["matched"] == "无法判定"
    assert "报告未解析出判定依据标准" in payload["summary"]

    payload2 = _judg_payload(RPT_JUDG, "")
    assert payload2["status"] == "无法判定"
    assert "原始记录未解析出判定依据标准" in payload2["summary"]


def test_judg_both_missing_is_unknown() -> None:
    payload = _judg_payload("", "")
    assert payload["status"] == "无法判定"
    assert payload["orgJudg"] == ""
    assert "均未解析出判定依据标准" in payload["summary"]


# ---------------- 汇总节点：透传 + 计入问题数 ----------------
def test_summary_passthrough_and_counts_issue() -> None:
    judg = _dump(_judg_payload("GB 50026-2020", ORG_JUDG))
    out = summary_audit_node(SummaryAuditInput(originJudgAudit=judg), None, SimpleNamespace(context=None))
    # 汇总节点输出前会补齐全输出变量的 label 属性（其余字段原样透传）
    assert json.loads(out.originJudgAudit) == {**json.loads(judg), "label": "原始记录判定标准一致性审核"}
    assert "共 1 类问题" in out.rptResult
    detail: Dict[str, Any] = json.loads(out.originJudgAudit)
    assert detail["matched"] == "不一致"
    assert detail["label"] == "原始记录判定标准一致性审核"


def test_summary_counts_pending_when_unknown() -> None:
    judg = _dump(_judg_payload("", ORG_JUDG))
    out = summary_audit_node(SummaryAuditInput(originJudgAudit=judg), None, SimpleNamespace(context=None))
    assert "1 项待确认" in out.rptResult


# ---------------- 网页渲染 ----------------
def test_webview_renders_judg_section() -> None:
    judg = _dump(_judg_payload(RPT_JUDG, ORG_JUDG))
    model = _build_view_model(ReportWebviewInput(originJudgAudit=judg))
    html = _render_html(model)
    assert "判定依据审核" in html
    assert "GB/T50107-2010" in html or "GB/T 50107-2010" in html


def test_webview_judg_branch_maps_to_dimension() -> None:
    origin_judg = _dump(_judg_payload("GB 50026-2020", ORG_JUDG))
    model = _build_view_model(ReportWebviewInput(originJudgAudit=origin_judg))
    record_dim = model["categories"]["多源数据审核"]["sub_dimensions"]["原始记录一致性审核"]
    assert record_dim == "不通过"
