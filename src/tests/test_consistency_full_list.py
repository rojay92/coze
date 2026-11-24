"""一致性审核「全量列出」口径回归：主侧驱动逐条列出、异常场景仍有明细行

覆盖四类审核：
1. 原始记录仪器一致性审核：逐台全量（一致也列）、同编号多名称全展示、无原始记录仍有说明行
2. 原始记录标准一致性审核：逐条全量（一致也列）、同号多名称全展示、无原始记录仍有说明行
3. 委托单基础信息一致性审核：委托单不可用时仍按固定字段全量列出
4. 委托单样品信息一致性审核：原始记录样品信息为扁平结构时仍正常比对（不误判未提供）
"""
import json
from typing import Any, Dict, List

from graphs.nodes._validity_flag import MSG_NO_ENTRUST
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.nodes.rpt_standard_audit_node import rpt_standard_audit_node
from graphs.nodes.stage_multi_entrust_sync_node import stage_multi_entrust_sync_node
from graphs.nodes.summary_audit_node import (
    _merge_origin_std_dim,
    _parse_judg_audit,
    _parse_origin_dev_audit,
    _parse_origin_std_audit,
)
from graphs.state import (
    EntrustConsistencyInput,
    OriginBaseDataItem,
    RptInstrumentAuditInput,
    RptStandardAuditInput,
    StageMultiEntrustSyncInput,
)


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _payload(raw: str) -> Dict[str, Any]:
    data: Any = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _file(index: int, file_data: Dict[str, Any], valid: bool = True) -> OriginBaseDataItem:
    return OriginBaseDataItem(
        fileIndex=index,
        fileName=f"原始记录{index}.docx",
        fileData=file_data,
        valid=valid,
        validReason="" if valid else "无可读正文",
    )


# ---------------------------------------------------------------- 仪器一致性
def _instrument(report_equipment: List[Dict[str, Any]], items: List[OriginBaseDataItem]) -> Dict[str, Any]:
    out = rpt_instrument_audit_node(
        RptInstrumentAuditInput(
            reportData={"equipment": report_equipment, "testDate": "2023-07-15"},
            originBaseData=items,
        ),
        None,
        _DummyRuntime(),
    )
    return _payload(out.originDevAudit)


def test_instrument_all_consistent_rows_still_listed() -> None:
    """原始记录 2 台仪器与报告完全一致：明细仍逐台 2 行，不只给一条汇总"""
    payload = _instrument(
        [{"no": "ZDJC-1", "name": "电子天平"}, {"no": "ZDJC-2", "name": "压力机"}],
        [_file(1, {"equipment": [{"no": "ZDJC-1", "name": "电子天平"}, {"no": "ZDJC-2", "name": "压力机"}]})],
    )
    assert payload["status"] == "通过"
    details = payload["fileItem"][0]["details"]
    assert len(details) == 2
    assert [row["subStatus"] for row in details] == ["一致", "一致"]


def test_instrument_same_code_multiple_names_all_shown() -> None:
    """同编号登记多个名称：合并为 1 行，但原始记录侧名称全量展示"""
    payload = _instrument(
        [{"no": "ZDJC-1", "name": "电子天平"}],
        [
            _file(
                1,
                {
                    "equipment": [
                        {"no": "ZDJC-1", "name": "电子天平"},
                        {"no": "ZDJC-1", "name": "电子分析天平"},
                    ]
                },
            )
        ],
    )
    details = payload["fileItem"][0]["details"]
    assert len(details) == 1
    assert "电子天平" in details[0]["originReviewValue"]
    assert "电子分析天平" in details[0]["originReviewValue"]


def test_instrument_no_origin_still_has_row() -> None:
    """未提供原始记录：仍产出说明行并标记待确认（不留空白）"""
    payload = _instrument([{"no": "ZDJC-1", "name": "电子天平"}], [])
    assert payload["status"] == "待确认"
    items = payload["fileItem"]
    assert len(items) == 1
    assert "未提供原始记录文件" in items[0]["details"][0]["summary"]


# ---------------------------------------------------------------- 标准一致性
def _standard(report_data: Dict[str, Any], items: List[OriginBaseDataItem]) -> Dict[str, Any]:
    out = rpt_standard_audit_node(
        RptStandardAuditInput(reportData=report_data, originBaseData=items),
        None,
        _DummyRuntime(),
    )
    return {"std": _payload(out.originStdAudit), "judg": _payload(out.originJudgAudit)}


def test_standard_all_consistent_rows_still_listed() -> None:
    """原始记录 2 条检测依据与报告一致：明细仍逐条 2 行"""
    std_a: Dict[str, Any] = {"code": "JGJ/T 23-2011", "name": "回弹法检测混凝土抗压强度技术规程"}
    std_b: Dict[str, Any] = {"code": "GB/T 50081-2019", "name": "混凝土物理力学性能试验方法标准"}
    payload = _standard(
        {"detectionStandards": [std_a, std_b]},
        [_file(1, {"detectionStandards": [std_a, std_b]})],
    )
    details = payload["std"]["fileItem"][0]["details"]
    assert len(details) == 2
    assert all(row["subStatus"] == "一致" for row in details)
    assert payload["std"]["status"] == "通过"


def test_standard_same_code_multiple_names_all_shown() -> None:
    """同标准号多名称：合并 1 条，原始记录侧名称全量展示"""
    payload = _standard(
        {"detectionStandards": [{"code": "JGJ/T 23-2011", "name": "回弹法检测混凝土抗压强度技术规程"}]},
        [
            _file(
                1,
                {
                    "detectionStandards": [
                        {"code": "JGJ/T 23-2011", "name": "回弹法检测混凝土抗压强度技术规程"},
                        {"code": "JGJ/T 23-2011", "name": "回弹法检测混凝土强度技术规程"},
                    ]
                },
            )
        ],
    )
    details = payload["std"]["fileItem"][0]["details"]
    assert len(details) == 1
    assert "回弹法检测混凝土抗压强度技术规程" in details[0]["originReviewValue"]
    assert "回弹法检测混凝土强度技术规程" in details[0]["originReviewValue"]


def test_standard_no_origin_still_has_row() -> None:
    """未提供原始记录：检测依据与判定依据各自产出说明行"""
    payload = _standard({"detectionStandards": [{"code": "JGJ/T 23-2011", "name": "回弹法"}]}, [])
    assert payload["std"]["fileItem"][0]["details"][0]["summary"]
    assert "未提供原始记录文件" in payload["std"]["fileItem"][0]["details"][0]["summary"]
    assert "未提供原始记录文件" in payload["judg"]["fileItem"][0]["details"][0]["summary"]


# ---------------------------------------------------------------- 委托单一致性
def test_entrust_broken_still_lists_all_fields() -> None:
    """委托单不可用：基础信息仍全量列 5 项、检测项目参数 2 项，结论待确认"""
    out = entrust_consistency_node(
        EntrustConsistencyInput(
            reportData={"engName": "某工程"},
            entrustData={},
            originBaseData=[_file(1, {"engName": "某工程"})],
            InvalidEntrust=json.dumps({"status": "2", "reason": "委托单无有效正文"}, ensure_ascii=False),
        ),
        None,
        _DummyRuntime(),
    )
    context_payload = _payload(out.entrustContextAudit)
    param_payload = _payload(out.entrustParamAudit)
    assert len(context_payload["details"]) == 5
    assert len(param_payload["details"]) == 2
    assert context_payload["status"] == "待确认"
    assert param_payload["status"] == "待确认"
    assert context_payload.get("skipped") is True
    assert "委托单无效" in context_payload["details"][0]["entrustReviewValue"]


def test_sample_broken_still_lists_all_fields() -> None:
    """委托单不可用：样品信息仍全量列 10 项，结论待确认"""
    out = stage_multi_entrust_sync_node(
        StageMultiEntrustSyncInput(
            reportData={"sampleName": "土样"},
            entrustData={},
            originBaseData=[_file(1, {"sampleName": "土样"})],
            InvalidEntrust=json.dumps({"status": "1"}, ensure_ascii=False),
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.entrustSampleAudit)
    assert len(payload["details"]) == 10
    assert payload["status"] == "待确认"
    assert payload.get("skipped") is True
    assert payload["details"][0]["entrustReviewValue"] == MSG_NO_ENTRUST


def test_sample_flat_origin_structure_is_compared() -> None:
    """原始记录样品信息为扁平结构（无 sample 数组）：仍正常比对，不误判「未提供样品信息」"""
    out = stage_multi_entrust_sync_node(
        StageMultiEntrustSyncInput(
            reportData={"sampleName": "扰动土样", "sampleAmount": "50kg"},
            entrustData={"sampleName": "扰动土样", "sampleAmount": "50kg"},
            originBaseData=[
                _file(
                    1,
                    {
                        "sampleName": "扰动土样",
                        "sampleAmount": "50kg",
                    },
                )
            ],
            InvalidEntrust=json.dumps({"status": "0"}, ensure_ascii=False),
        ),
        None,
        _DummyRuntime(),
    )
    payload = _payload(out.entrustSampleAudit)
    rows: Dict[str, Dict[str, Any]] = {row["reviewContent"]: row for row in payload["details"]}
    assert all("未提供样品信息" not in row["summary"] for row in payload["details"])
    assert rows["样品名称"]["subStatus"] == "一致"


# ---------------------------------------------------------------- 汇总维度归属
def _grouped(label: str, file_index: int, file_name: str, details: List[Dict[str, Any]], status: str) -> str:
    return json.dumps(
        {
            "label": label,
            "status": status,
            "fileItem": [
                {
                    "fileIndex": file_index,
                    "fileName": file_name,
                    "itemStatus": status,
                    "details": details,
                }
            ],
        },
        ensure_ascii=False,
    )


def test_origin_instrument_dimension_full_details() -> None:
    """原始记录仪器一致性审核独立成维度：明细全量（一致 + 不一致都保留）"""
    raw = _grouped(
        "原始记录仪器一致性审核",
        1,
        "原始记录1.docx",
        [
            {
                "index": 1,
                "rptReviewValue": "电子天平（ZDJC-1）",
                "originReviewValue": "电子天平（ZDJC-1）",
                "subStatus": "一致",
                "summary": "一致",
            },
            {
                "index": 2,
                "rptReviewValue": "压力机（ZDJC-2）",
                "originReviewValue": "万能试验机（ZDJC-2）",
                "subStatus": "不一致",
                "summary": "报告与原始记录仪器名称不一致",
            },
        ],
        "不通过",
    )
    dim = _parse_origin_dev_audit(raw)
    assert len(dim["details"]) == 2
    assert dim["status"] == "不通过"
    assert len(dim["issues"]) == 1
    # 汇总侧传入的是 collapse 后的单份形态（details 在顶层、无 fileItem），同样按全量取明细
    collapsed = json.dumps(
        {
            "label": "原始记录仪器一致性审核",
            "status": "通过",
            "details": [
                {
                    "index": 1,
                    "fileName": "原始记录1.docx",
                    "rptReviewValue": "电子天平（ZDJC-1）",
                    "originReviewValue": "电子天平（ZDJC-1）",
                    "subStatus": "一致",
                    "summary": "一致",
                }
            ],
        },
        ensure_ascii=False,
    )
    collapsed_dim = _parse_origin_dev_audit(collapsed)
    assert len(collapsed_dim["details"]) == 1
    assert collapsed_dim["status"] == "通过"


def test_origin_standard_dimension_merges_judgment_details() -> None:
    """原始记录标准一致性审核：检测依据 + 判定依据明细合并，状态取最差"""
    std_raw = _grouped(
        "原始记录检测标准一致性审核",
        1,
        "原始记录1.docx",
        [
            {
                "index": 1,
                "rptReviewValue": "回弹法（JGJ/T 23-2011）",
                "originReviewValue": "回弹法（JGJ/T 23-2011）",
                "subStatus": "一致",
                "summary": "一致",
            }
        ],
        "通过",
    )
    judg_raw = _grouped(
        "原始记录判定标准一致性审核",
        1,
        "原始记录1.docx",
        [
            {
                "index": 1,
                "rptReviewValue": "GB/T 50081-2019",
                "originReviewValue": "GB/T 50080-2016",
                "subStatus": "不一致",
                "summary": "判定依据标准不一致",
            }
        ],
        "不通过",
    )
    dim = _merge_origin_std_dim(_parse_origin_std_audit(std_raw), _parse_judg_audit(judg_raw))
    assert [row["reviewContent"] for row in dim["details"]] == ["检测依据", "判定依据"]
    assert dim["status"] == "不通过"
    assert len(dim["issues"]) == 1

