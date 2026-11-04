"""rptJudgAudit 语义（方案 A）：只存放报告检测依据，不参与判定。

覆盖：
1. `_detection_basis()` 去空白/去重/保序，空值返回空串；
2. 汇总节点输出检测依据原文，不再输出「通过/不通过」类判定文本；
3. 网页「文档内容格式审核」状态只由 rptContexAudit/contexAudit 决定，检测依据单独只读展示。
"""

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes.report_webview_node import _build_view_model, _render_html
from graphs.nodes.summary_audit_node import _detection_basis, summary_audit_node
from graphs.state import ReportWebviewInput, SummaryAuditInput

BASIS = "《建筑结构检测技术标准》GB/T 50344-2019"
BASIS2 = "《建筑抗震鉴定标准》GB 50023-2009"


def test_detection_basis_prefers_report_text_section() -> None:
    """正文「检测依据」章节存在时按原文抽取（含标准编号），并跳过目录行与非标准条目"""
    report_text = "\n".join(
        [
            "三、检测依据........3",
            "三、检测依据",
            "    (1) 《建筑结构检测技术标准》(GB/T 50344-2004)；",
            "    (2) 《房屋裂缝检测与处理规程》(CECS 293：2011)；",
            "    (3) 实地查勘、测量、检测和调查的原始记录。",
            "四、检测设备",
            "    《不应纳入的标准》(GB 99999-2020)",
        ]
    )
    basis = _detection_basis({"detectionStandards": ["兜底值"]}, report_text)
    assert basis == "《建筑结构检测技术标准》(GB/T 50344-2004)；《房屋裂缝检测与处理规程》(CECS 293：2011)"
    assert "兜底值" not in basis


def test_detection_basis_falls_back_when_section_missing() -> None:
    """正文无「检测依据」章节时回落结构化抽取结果，仍不编造"""
    assert _detection_basis({"detectionStandards": [BASIS]}, "无相关章节的正文") == BASIS


def test_detection_basis_dedup_keeps_order_and_empty() -> None:
    assert _detection_basis({}) == ""
    assert _detection_basis({"detectionStandards": []}) == ""
    assert _detection_basis({"detectionStandards": ["", "   "]}) == ""
    assert (
        _detection_basis({"detectionStandards": [f" {BASIS} ", "", BASIS, BASIS2]})
        == f"{BASIS}；{BASIS2}"
    )
    assert _detection_basis({"detectionStandards": BASIS}) == BASIS


def test_summary_outputs_basis_only_not_judgement_text() -> None:
    out = summary_audit_node(
        SummaryAuditInput(reportData={"detectionStandards": [BASIS, BASIS2]}),
        None,
        SimpleNamespace(context=None),
    )
    assert out.rptJudgAudit == f"{BASIS}；{BASIS2}"
    assert "通过" not in out.rptJudgAudit


def test_summary_outputs_empty_basis_when_report_has_none() -> None:
    out = summary_audit_node(SummaryAuditInput(), None, SimpleNamespace(context=None))
    assert out.rptJudgAudit == "", "报告未给出检测依据时不得编造，也不得写「通过」"


def test_webview_status_ignores_basis_and_renders_block() -> None:
    model = _build_view_model(
        ReportWebviewInput(
            rptContexAudit='{"status": "通过", "non_compliant_items": []}',
            rptJudgAudit=f"{BASIS}；{BASIS2}",
        )
    )
    sub_dims = model["categories"]["基础信息审核"]["sub_dimensions"]
    assert sub_dims["文档内容格式审核"] == "通过"

    html = _render_html(model)
    assert "报告检测依据" in html
    assert "GB/T 50344-2019" in html
    assert "GB 50023-2009" in html
