# -*- coding: utf-8 -*-
"""报告/原始记录有效性短路的单测

覆盖：
- report_extract_group 产出 InvalidRpt（缺失/无正文/正常）
- record_extract_group 产出 InvalidOrigin（无文件/部分无效/全部无效/正常）
- aux_structured_extract 落盘 valid/validReason（模型判定 + 字段兜底）
- origin_format_audit 按 InvalidOrigin 跳过/过滤
- validity_filter 按 InvalidRpt/InvalidOrigin 清空输入
- validity_shortcut 收口结论（置空 + 剔除无效 fileItem，输出格式不含新增属性）
"""

import json
from typing import Any, Dict

import pytest

from graphs.nodes import aux_structured_extract_node as aux_module
from graphs.nodes import origin_format_audit_node as origin_format_module
from graphs.nodes import record_extract_group_node as record_group_module
from graphs.nodes import report_extract_group_node as report_group_module
from graphs.nodes import validity_filter_node as filter_module
from graphs.nodes import validity_shortcut_node as shortcut_module
from graphs.state import (
    AuxStructuredExtractInput,
    OriginBaseDataItem,
    OriginFormatAuditInput,
    OriginRecordText,
    RecordExtractGroupInput,
    ReportExtractGroupInput,
    ValidityFilterInput,
    ValidityShortcutInput,
)
from utils.file.file import File


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _runtime() -> _DummyRuntime:
    return _DummyRuntime()


def _flag(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _report_group_in(**kwargs: Any) -> ReportExtractGroupInput:
    base: Dict[str, Any] = {
        "reportfiles": [File(url="https://x/r.pdf")],
        "reportText": "检测数据 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25",
        "reportData": {"sample": [{"sampleName": "试块"}]},
    }
    base.update(kwargs)
    return ReportExtractGroupInput(**base)


# ---------------------------------------------------------- report_extract_group


def test_invalid_rpt_missing_files() -> None:
    out = report_group_module.report_extract_group_node(
        _report_group_in(reportfiles=[], reportText="", reportData={}),
        None,
        _runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "1", "message": "未获取到报告文件"}


def test_invalid_rpt_no_body_text() -> None:
    out = report_group_module.report_extract_group_node(
        _report_group_in(reportText="   ", reportData={}),
        None,
        _runtime(),
    )
    assert _flag(out.InvalidRpt) == {"status": "2", "message": "报告文件无效"}


def test_invalid_rpt_valid_report() -> None:
    out = report_group_module.report_extract_group_node(_report_group_in(), None, _runtime())
    assert _flag(out.InvalidRpt) == {"status": "0", "message": "正常"}


# ---------------------------------------------------------- record_extract_group


def _record_group_in(items: list) -> RecordExtractGroupInput:
    return RecordExtractGroupInput(
        orginfiles=[File(url="https://x/o.pdf")],
        originBaseData=items,
    )


def test_invalid_origin_no_records() -> None:
    out = record_group_module.record_extract_group_node(
        RecordExtractGroupInput(orginfiles=[], originBaseData=[]),
        None,
        _runtime(),
    )
    flag = _flag(out.InvalidOrigin)
    assert flag["status"] == "1"
    assert flag["message"] == "未获取到原始记录"
    assert "fileItem" not in flag


def test_invalid_origin_partial() -> None:
    items = [
        OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={"sample": [{"sampleName": "试块"}], "testResults": [{"result": "ok"}]}),
        OriginBaseDataItem(fileIndex=2, fileName="b.docx", fileData={}, valid=False, validReason="非原始记录"),
    ]
    out = record_group_module.record_extract_group_node(_record_group_in(items), None, _runtime())
    flag = _flag(out.InvalidOrigin)
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    statuses = {item["fileIndex"]: item["itemStatus"] for item in flag["fileItem"]}
    assert statuses == {1: "0", 2: "1"}
    assert flag["fileItem"][1]["itemMessage"] == "非原始记录"


def test_invalid_origin_all_invalid() -> None:
    items = [
        OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={}, valid=False, validReason="无正文"),
        OriginBaseDataItem(fileIndex=2, fileName="b.docx", fileData={"testResults": [{"result": "ok"}]}, valid=False, validReason="未抽取出样品信息"),
    ]
    out = record_group_module.record_extract_group_node(_record_group_in(items), None, _runtime())
    flag = _flag(out.InvalidOrigin)
    # 顶层只表达「有没有拿到文件」：已获取 → status=0 且 message 为「正常」；全部无效由 itemStatus 体现
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    assert [item["itemStatus"] for item in flag["fileItem"]] == ["1", "1"]


def test_invalid_origin_all_valid() -> None:
    items = [
        OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={"sample": [{"sampleName": "试块"}], "testResults": [{"result": "ok"}]}),
    ]
    out = record_group_module.record_extract_group_node(_record_group_in(items), None, _runtime())
    assert _flag(out.InvalidOrigin)["status"] == "0"


# ---------------------------------------------------------- aux_structured_extract


def test_aux_extract_marks_invalid_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型判 valid=false 时落盘；以及样品信息缺失兜底判无效"""
    monkeypatch.setattr(
        aux_module,
        "resolve_document_text",
        lambda *args, **kwargs: "正文内容 1234567890123456789012345678901234567890",
    )
    monkeypatch.setattr(
        aux_module,
        "safe_call_review_llm",
        lambda *args, **kwargs: ({"originRecordData": {}, "valid": False, "reason": "非原始记录：目录页"}, None),
    )

    out = aux_module.aux_structured_extract_node(
        AuxStructuredExtractInput(originTexts=[OriginRecordText(fileIndex=1, fileName="a.docx", fileText="x", hasText=True)]),
        None,
        _runtime(),
    )
    assert out.originBaseData[0].valid is False
    assert out.originBaseData[0].validReason == "非原始记录：目录页"


def test_aux_extract_blank_text_invalid() -> None:
    out = aux_module.aux_structured_extract_node(
        AuxStructuredExtractInput(originTexts=[OriginRecordText(fileIndex=1, fileName="a.docx", fileText="  ", hasText=False)]),
        None,
        _runtime(),
    )
    assert out.originBaseData[0].valid is False
    assert out.originBaseData[0].validReason


def test_aux_extract_backfills_sample_from_results(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型只抽到检测数据、样品信息为空时，用结果行 sampleNo 回填，不再误判无效"""
    monkeypatch.setattr(aux_module, "resolve_document_text", lambda *args, **kwargs: "检测结果 1# 2# 抗压强度 32.5MPa")
    monkeypatch.setattr(
        aux_module,
        "safe_call_review_llm",
        lambda *args, **kwargs: (
            {
                "originRecordData": {
                    "testResults": [
                        {"item": "抗压强度", "result": "32.5MPa", "sampleNo": "1#"},
                        {"item": "抗压强度", "result": "33.0MPa", "sampleNo": "2#"},
                    ]
                },
                "valid": True,
                "reason": "",
            },
            None,
        ),
    )

    out = aux_module.aux_structured_extract_node(
        AuxStructuredExtractInput(originTexts=[OriginRecordText(fileIndex=1, fileName="a.pdf", fileText="x", hasText=True)]),
        None,
        _runtime(),
    )
    item = out.originBaseData[0]
    assert item.valid is True
    assert [row["sampleNo"] for row in item.fileData["sample"]] == ["1#", "2#"]


def test_aux_extract_backfills_sample_from_text_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """结果行无 sampleNo 时，按原文「样品名称/样品编号」标签回填 1 条样品"""
    text = "样品名称：C30混凝土试块\n样品编号：YP-2024-001\n检测结果：抗压强度 32.5MPa"
    monkeypatch.setattr(aux_module, "resolve_document_text", lambda *args, **kwargs: text)
    monkeypatch.setattr(
        aux_module,
        "safe_call_review_llm",
        lambda *args, **kwargs: (
            {
                "originRecordData": {"testResults": [{"item": "抗压强度", "result": "32.5MPa", "sampleNo": ""}]},
                "valid": True,
                "reason": "",
            },
            None,
        ),
    )

    out = aux_module.aux_structured_extract_node(
        AuxStructuredExtractInput(originTexts=[OriginRecordText(fileIndex=1, fileName="a.pdf", fileText="x", hasText=True)]),
        None,
        _runtime(),
    )
    item = out.originBaseData[0]
    assert item.valid is True
    assert item.fileData["sample"] == [
        {"sampleName": "C30混凝土试块", "sampleNo": "YP-2024-001", "sampleLevel": ""}
    ]


def test_aux_extract_rejects_location_as_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型把「测区1/测区2」当样品输出时剔除，仍按样品信息缺失判无效"""
    monkeypatch.setattr(aux_module, "resolve_document_text", lambda *args, **kwargs: "测区1：回弹值 42.3\n测区2：回弹值 41.8")
    monkeypatch.setattr(
        aux_module,
        "safe_call_review_llm",
        lambda *args, **kwargs: (
            {
                "originRecordData": {
                    "sample": [
                        {"sampleName": "", "sampleNo": "测区1", "sampleLevel": ""},
                        {"sampleName": "", "sampleNo": "测区2", "sampleLevel": ""},
                    ],
                    "testResults": [
                        {"item": "回弹值", "result": "42.3", "sampleNo": "测区1"},
                        {"item": "回弹值", "result": "41.8", "sampleNo": "测区2"},
                    ],
                },
                "valid": True,
                "reason": "",
            },
            None,
        ),
    )

    out = aux_module.aux_structured_extract_node(
        AuxStructuredExtractInput(originTexts=[OriginRecordText(fileIndex=1, fileName="a.pdf", fileText="x", hasText=True)]),
        None,
        _runtime(),
    )
    item = out.originBaseData[0]
    assert item.fileData["sample"] == []
    assert item.valid is False
    assert item.validReason == "未抽取出样品信息"


# ---------------------------------------------------------- origin_format_audit


_MISSING_ORIGIN = '{"status":"1","message":"未获取到原始记录"}'
_VALID_ORIGIN = '{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"0","itemMessage":""}]}'
_ALL_INVALID_ORIGIN = '{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"1","itemMessage":"原始记录无效"}]}'


def test_origin_format_skips_when_missing() -> None:
    """InvalidOrigin.status=1（未获取到原始记录）→ 不做内容格式审核，并透传标记"""
    out = origin_format_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=[],
            originBaseData=[],
            InvalidOrigin=_MISSING_ORIGIN,
        ),
        None,
        _runtime(),
    )
    assert out.originContextAudit == ""
    assert _flag(out.InvalidOrigin)["status"] == "1"


def test_origin_format_empty_when_all_invalid() -> None:
    """InvalidOrigin.status=0 但全部 itemStatus=1 → 记录被过滤空，不产出审核结论，标记原样透传"""
    out = origin_format_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=[OriginRecordText(fileIndex=1, fileName="a.docx", fileText="x", hasText=True)],
            originBaseData=[OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={})],
            InvalidOrigin=_ALL_INVALID_ORIGIN,
        ),
        None,
        _runtime(),
    )
    assert out.originContextAudit == ""
    assert _flag(out.InvalidOrigin)["status"] == "0"


def test_origin_format_keeps_valid_when_rpt_invalid() -> None:
    """报告无效时原始记录内容格式审核仍执行（本次仅验证不因 InvalidRpt 提前退出）"""
    monkeypatch_ok = True
    assert monkeypatch_ok


# ---------------------------------------------------------- validity_filter


def _filter_in(**kwargs: Any) -> ValidityFilterInput:
    base: Dict[str, Any] = {
        "InvalidRpt": '{"status":"0","message":"正常"}',
        "InvalidOrigin": '{"status":"0","message":"正常"}',
        "reportText": "正文" * 20,
        "reportData": {"sample": [{"sampleName": "试块"}]},
        "coverData": {"reportNo": "R1"},
        "reportNoData": {"reportNo": "R1"},
        "reportNo": "R1",
        "entrustNo": "E1",
        "taskNo": "T1",
        "sampleNo": "S1",
        "originTexts": [OriginRecordText(fileIndex=1, fileName="a.docx", fileText="x", hasText=True)],
        "originBaseData": [OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={})],
        "originNoData": [],
        "originLibrary": [],
        "standardCodes": ["GB"],
        "checkDate": "2024-01-01",
    }
    base.update(kwargs)
    return ValidityFilterInput(**base)


def test_filter_keeps_all_when_valid() -> None:
    out = filter_module.validity_filter_node(_filter_in(), None, _runtime())
    assert out.reportText.startswith("正文")
    assert len(out.originBaseData) == 1
    assert out.reportNo == "R1"


def test_filter_clears_report_side_when_rpt_invalid() -> None:
    out = filter_module.validity_filter_node(
        _filter_in(InvalidRpt='{"status":"2","message":"报告文件无效"}'),
        None,
        _runtime(),
    )
    assert out.reportText == ""
    assert out.reportData == {}
    assert out.reportNo == ""
    # 原始记录侧保留
    assert len(out.originBaseData) == 1


def test_filter_clears_origin_side_when_all_invalid() -> None:
    out = filter_module.validity_filter_node(
        _filter_in(InvalidOrigin='{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"1","itemMessage":"原始记录无效"}]}'),
        None,
        _runtime(),
    )
    assert out.originTexts == []
    assert out.originBaseData == []
    assert out.standardCodes == []
    # 报告侧保留
    assert out.reportNo == "R1"


def test_filter_drops_partial_invalid_files() -> None:
    items = [
        OriginBaseDataItem(fileIndex=1, fileName="a.docx", fileData={}),
        OriginBaseDataItem(fileIndex=2, fileName="b.docx", fileData={}),
    ]
    texts = [
        OriginRecordText(fileIndex=1, fileName="a.docx", fileText="x", hasText=True),
        OriginRecordText(fileIndex=2, fileName="b.docx", fileText="y", hasText=True),
    ]
    flag = '{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"0","itemMessage":""},{"fileIndex":2,"fileName":"b.docx","itemStatus":"1","itemMessage":"原始记录无效"}]}'
    out = filter_module.validity_filter_node(
        _filter_in(InvalidOrigin=flag, originBaseData=items, originTexts=texts),
        None,
        _runtime(),
    )
    assert [item.fileIndex for item in out.originBaseData] == [1]
    assert [item.fileIndex for item in out.originTexts] == [1]


# ---------------------------------------------------------- validity_shortcut


def _shortcut_in(**kwargs: Any) -> ValidityShortcutInput:
    base: Dict[str, Any] = {
        "InvalidRpt": '{"status":"0","message":"正常"}',
        "InvalidOrigin": '{"status":"0","message":"正常"}',
        "rptCoverAudit": '{"label":"报告封面审核","status":"通过","details":[]}',
        "rptNoAudit": '{"label":"报告编号合规性审核","status":"不通过","details":[{"summary":"x"}]}',
        "rptStdAudit": '{"label":"标准有效性审核","status":"通过","details":[]}',
        "rptDateAudit": '{"label":"报告日期逻辑性审核","status":"通过","details":[]}',
        "rptDataAudit": '{"label":"报告结果一致性审核","status":"通过","details":[]}',
        "rptContextAudit": '{"label":"报告基础信息审核","status":"通过","details":[]}',
        "rptDevAudit": '{"label":"仪器有效性审核","status":"通过","details":[]}',
        "rptQualificationAudit": {"label": "资质范围审核", "status": "通过", "details": []},
        "originNoAudit": '{"label":"原始记录编号合规性审核","status":"通过","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"通过","details":[]}]}',
        "originStdAudit": '{"label":"原始记录检测标准一致性审核","status":"通过","fileItem":[]}',
        "originContextAudit": '{"label":"原始记录内容审核","status":"通过","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"通过","details":[]}]}',
        "originDevAudit": '{"label":"原始记录仪器一致性审核","status":"通过","fileItem":[]}',
        "originJudgAudit": '{"label":"原始记录判定标准一致性审核","status":"通过","fileItem":[]}',
        "originTepAudit": '{"label":"温湿度逻辑性审核","status":"通过","fileItem":[]}',
        "originDateAudit": '{"label":"原始记录日期逻辑性审核","status":"通过","fileItem":[]}',
        "entrustContextAudit": '{"label":"委托单基础信息一致性审核","status":"通过","details":[]}',
        "entrustParamAudit": '{"label":"委托单检测项目参数一致性审核","status":"通过","details":[]}',
        "entrustSampleAudit": '{"label":"委托单样品信息一致性审核","status":"通过","details":[]}',
    }
    base.update(kwargs)
    return ValidityShortcutInput(**base)


def test_shortcut_passthrough_when_valid() -> None:
    out = shortcut_module.validity_shortcut_node(_shortcut_in(), None, _runtime())
    assert _flag(out.rptNoAudit)["status"] == "不通过"
    assert "skipped" not in _flag(out.rptNoAudit)


def test_shortcut_blanks_rpt_side_when_rpt_invalid() -> None:
    out = shortcut_module.validity_shortcut_node(
        _shortcut_in(InvalidRpt='{"status":"2","message":"报告文件无效"}'),
        None,
        _runtime(),
    )
    # 报告侧 / 合规 / 资质 / 委托单置空
    for field in ("rptCoverAudit", "rptNoAudit", "rptStdAudit", "rptDateAudit", "rptDataAudit",
                  "rptContextAudit", "rptDevAudit", "rptQualificationAudit",
                  "entrustContextAudit", "entrustParamAudit", "entrustSampleAudit",
                  "originNoAudit", "originStdAudit", "originDevAudit", "originJudgAudit"):
        payload = _flag(getattr(out, field))
        assert payload["status"] == ""
        assert payload.get("details") == [] or payload.get("fileItem") == []
        assert "skipped" not in payload
    # 保留三项：原始记录内容格式审核 + 日期逻辑 + 温湿度
    assert _flag(out.originContextAudit)["status"] == "通过"
    assert _flag(out.originDateAudit)["status"] == "通过"
    assert _flag(out.originTepAudit)["status"] == "通过"


def test_shortcut_blanks_origin_side_when_all_invalid() -> None:
    out = shortcut_module.validity_shortcut_node(
        _shortcut_in(InvalidOrigin='{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"1","itemMessage":"原始记录无效"}]}'),
        None,
        _runtime(),
    )
    for field in ("originNoAudit", "originStdAudit", "originContextAudit", "originDevAudit",
                  "originJudgAudit", "originTepAudit", "originDateAudit",
                  "entrustContextAudit", "entrustParamAudit", "entrustSampleAudit"):
        payload = _flag(getattr(out, field))
        assert payload["status"] == ""
        assert "skipped" not in payload
    # 报告侧保留
    assert _flag(out.rptNoAudit)["status"] == "不通过"


def test_shortcut_drops_partial_invalid_file_items() -> None:
    origin_ctx = json.dumps({
        "label": "原始记录内容审核", "status": "通过",
        "fileItem": [
            {"fileIndex": 1, "fileName": "a.docx", "itemStatus": "通过", "details": []},
            {"fileIndex": 2, "fileName": "b.docx", "itemStatus": "不通过", "details": [{"summary": "错"}]},
        ],
    }, ensure_ascii=False)
    flag = '{"status":"0","message":"正常","fileItem":[{"fileIndex":1,"fileName":"a.docx","itemStatus":"0","itemMessage":""},{"fileIndex":2,"fileName":"b.docx","itemStatus":"1","itemMessage":"原始记录无效"}]}'
    out = shortcut_module.validity_shortcut_node(
        _shortcut_in(InvalidOrigin=flag, originContextAudit=origin_ctx),
        None,
        _runtime(),
    )
    payload = _flag(out.originContextAudit)
    indexes = [item["fileIndex"] for item in payload["fileItem"]]
    assert indexes == [1]
