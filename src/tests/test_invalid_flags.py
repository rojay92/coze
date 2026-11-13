"""InvalidRpt / InvalidOrigin 取值契约单测：status、message、fileItem.itemStatus、fileItem.itemMessage"""
import json
from typing import Any, Dict, List

import pytest

from graphs.nodes import entrust_fetch_node as entrust_module
from graphs.nodes import format_audit_node as format_audit_module
from graphs.nodes import input_validate_node as input_validate_module
from graphs.nodes import origin_format_audit_node as origin_audit_module
from graphs.state import (
    EntrustFetchInput,
    FormatAuditInput,
    InputValidateInput,
    OriginFormatAuditInput,
    OriginRecordText,
)
from utils.file.file import File


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _flag(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _fake_runtime() -> _DummyRuntime:
    return _DummyRuntime()


# ---------------------------------------------------------------- InvalidRpt


def test_invalid_rpt_without_report_files() -> None:
    """入参未传报告文件：InvalidRpt 为 status=1 + 「未获取到报告文件」"""
    out = input_validate_module.input_validate_node(
        InputValidateInput(
            reportfiles=[], entrustfiles=File(url="https://x/entrust.pdf"), lyName="公路工程"
        ),
        None,
        _fake_runtime(),
    )
    assert out.inputValid is True  # 报告文件缺失不再终止流程，继续走后续审核（仅保留原始记录日期/温湿度/内容格式三项）
    assert _flag(out.InvalidRpt) == {"status": "1", "message": "未获取到报告文件"}
    assert out.InvalidEntrust == ""
    assert out.totalResult == ""


def test_invalid_entrust_without_entrust_file() -> None:
    """入参未传委托单文件：InvalidEntrust 为 status=0 + 「未获取到委托单」，且不终止流程"""
    out = input_validate_module.input_validate_node(
        InputValidateInput(
            reportfiles=[File(url="https://x/a.pdf")], lyName="公路工程"
        ),
        None,
        _fake_runtime(),
    )
    assert out.inputValid is True
    assert _flag(out.InvalidEntrust) == {"status": "0", "message": "未获取到委托单"}
    assert out.InvalidRpt == ""
    assert out.totalResult == ""


def test_entrust_fetch_keeps_upstream_missing_entrust_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LIMS 未取到委托单时，沿用入参校验的「未获取到委托单」标记，不覆盖为通用文案"""
    monkeypatch.setattr(
        entrust_module,
        "fetch_entrust_detail",
        lambda report_code=None: {"status": "error", "message": "接口异常", "data": {}},
    )
    upstream = json.dumps({"status": "0", "message": "未获取到委托单"}, ensure_ascii=False)
    out = entrust_module.entrust_fetch_node(
        EntrustFetchInput(reportNo="BG-001", InvalidEntrust=upstream),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "0", "message": "未获取到委托单"}

    # 上游无标记时保持原行为：status=1 + 「未获取到委托单文件」
    out_plain = entrust_module.entrust_fetch_node(
        EntrustFetchInput(reportNo="BG-001", InvalidEntrust=""),
        None,
        _fake_runtime(),
    )
    assert _flag(out_plain.InvalidEntrust) == {"status": "1", "message": "未获取到委托单文件"}


def test_invalid_rpt_when_report_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """报告存在但无效（文本过短且无结构化内容）：status=2 + 「报告文件无效」"""
    monkeypatch.setattr(
        format_audit_module, "resolve_document_text", lambda *args, **kwargs: "  "
    )
    out = format_audit_module.format_audit_node(
        FormatAuditInput(reportText="  ", reportData={}),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "2", "message": "报告文件无效"}


def test_invalid_rpt_when_report_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    """报告有效：status=0 且 message 为空串"""
    monkeypatch.setattr(
        format_audit_module,
        "resolve_document_text",
        lambda *args, **kwargs: "【第1页】检测报告正文内容，足够长度的有效文本用于判定",
    )
    monkeypatch.setattr(
        format_audit_module,
        "call_review_llm",
        lambda *args, **kwargs: {"status": "通过", "details": []},
    )
    out = format_audit_module.format_audit_node(
        FormatAuditInput(reportText="有效正文", reportData={}),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "0", "message": "正常"}


def test_invalid_rpt_when_report_all_pages_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """空白报告（各页均无可读正文）：即使结构化抽取有分页信息也判无效"""
    monkeypatch.setattr(
        format_audit_module,
        "resolve_document_text",
        lambda *args, **kwargs: "【第1页】\n第1页 共2页\n【第2页】\n第2页 共2页",
    )
    out = format_audit_module.format_audit_node(
        FormatAuditInput(
            reportText="空白报告",
            reportData={"pages": [{"physical": 1}, {"physical": 2}], "pageCount": 2},
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "2", "message": "报告文件无效"}
    # 无效报告不阻断：按契约仍固定列出 11 类审核项，且全部为「未发现/通过」
    content_audit = _flag(out.rptContentAudit)
    assert len(content_audit["details"]) == 11
    assert all(d["reviewValue"] == "未发现" for d in content_audit["details"])
    assert all(d["subStatus"] == "通过" for d in content_audit["details"])


def test_invalid_rpt_when_report_partly_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """仅部分页空白：整份报告仍判有效，空白页由内容连续性审核作为格式问题上报"""
    monkeypatch.setattr(
        format_audit_module,
        "resolve_document_text",
        lambda *args, **kwargs: (
            "【第1页】\n第1页 共2页\n检测报告正文内容，足够长度的有效文本用于判定\n"
            "【第2页】\n第2页 共2页"
        ),
    )
    monkeypatch.setattr(
        format_audit_module,
        "call_review_llm",
        lambda *args, **kwargs: {"status": "通过", "details": []},
    )
    out = format_audit_module.format_audit_node(
        FormatAuditInput(reportText="有效正文", reportData={}),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "0", "message": "正常"}


def test_invalid_rpt_when_short_text_without_page_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    """无页标记且可见字符过短（<20）：判报告无效"""
    monkeypatch.setattr(
        format_audit_module,
        "resolve_document_text",
        lambda *args, **kwargs: "无正文",
    )
    out = format_audit_module.format_audit_node(
        FormatAuditInput(reportText="无正文", reportData={"pageCount": 1}),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "2", "message": "报告文件无效"}


# ---------------------------------------------------------------- InvalidOrigin


def test_invalid_org_without_origin_records() -> None:
    """未上传原始记录：status=1 + 「未获取到原始记录」，且不输出 fileItem"""
    out = origin_audit_module.origin_format_audit_node(
        OriginFormatAuditInput(originTexts=[], originBaseData=[]),
        None,
        _fake_runtime(),
    )
    assert out.originContextAudit == ""
    flag = _flag(out.InvalidOrigin)
    assert flag == {"status": "1", "message": "未获取到原始记录"}
    assert "fileItem" not in flag


def _origin_texts(texts: List[str]) -> List[OriginRecordText]:
    return [
        OriginRecordText(
            fileIndex=index,
            fileName=f"{index}.pdf",
            fileText=text,
            hasText=True,
        )
        for index, text in enumerate(texts, start=1)
    ]


def _stub_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """按原文标记返回有效 / 无效两种模型结果，便于构造混合场景"""

    def _fake_llm(ctx: Any, config: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        text: str = str(params.get("originText", "") or "")
        if "VALIDFILE" in text:
            return {"status": "通过", "overall_summary": "检测数据完整", "non_compliant_items": []}
        return {
            "status": "不合规",
            "overall_summary": "无效原始记录文件：缺少检测数据与样品信息",
            "non_compliant_items": [
                {
                    "field": "检测数据",
                    "match": "不通过",
                    "summary": "缺少检测数据",
                    "type": "字段缺失",
                }
            ],
        }

    monkeypatch.setattr(origin_audit_module, "call_review_llm", _fake_llm)


def test_invalid_org_all_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    """全部原始记录有效：status=0、顶层 message 空串、每项 itemStatus=0 且 itemMessage 空串"""
    _stub_llm(monkeypatch)
    out = origin_audit_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=_origin_texts(["VALIDFILE 第1页 共1页", "VALIDFILE 第1页 共1页"]),
            originBaseData=[],
        ),
        None,
        _fake_runtime(),
    )
    flag = _flag(out.InvalidOrigin)
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    items: List[Dict[str, Any]] = flag["fileItem"]
    assert [row["itemStatus"] for row in items] == ["0", "0"]
    assert [row["itemMessage"] for row in items] == ["", ""]


def test_invalid_org_mixed_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """部分有效：status=0、顶层 message 空串，无效项 itemStatus=1 且 itemMessage 固定原因"""
    _stub_llm(monkeypatch)
    out = origin_audit_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=_origin_texts(
                ["VALIDFILE 第1页 共1页", "第1页 共1页 目录", "第1页 共1页 说明"]
            ),
            originBaseData=[],
        ),
        None,
        _fake_runtime(),
    )
    flag = _flag(out.InvalidOrigin)
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    items: List[Dict[str, Any]] = flag["fileItem"]
    assert [row["itemStatus"] for row in items] == ["0", "1", "1"]
    assert [row["itemMessage"] for row in items] == ["", "原始记录无效", "原始记录无效"]


def test_invalid_org_all_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """全部无效：status 仍为 0（已获取到文件）、顶层 message 空串、每项 itemStatus=1 且 itemMessage 固定原因"""
    _stub_llm(monkeypatch)
    out = origin_audit_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=_origin_texts(["第1页 共1页 目录", "第1页 共1页 说明"]),
            originBaseData=[],
        ),
        None,
        _fake_runtime(),
    )
    flag = _flag(out.InvalidOrigin)
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    items: List[Dict[str, Any]] = flag["fileItem"]
    assert [row["itemStatus"] for row in items] == ["1", "1"]
    assert [row["itemMessage"] for row in items] == ["原始记录无效", "原始记录无效"]
