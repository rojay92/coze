"""委托单一致性审核：固定字段清单三方比对规则单测"""
import json
from typing import Any, Dict

from graphs.state import EntrustConsistencyInput, OriginBaseDataItem
from graphs.nodes.entrust_consistency_node import entrust_consistency_node


class _DummyRuntime:
    context = None


def _run(report: Dict[str, Any], origin: Dict[str, Any], entrust: Dict[str, Any]) -> Dict[str, Any]:
    out = entrust_consistency_node(
        EntrustConsistencyInput(
            reportData=report,
            entrustData=entrust,
            originBaseData=[
                OriginBaseDataItem(fileIndex=1, fileName="origin_1.pdf", fileData=origin)
            ],
        ),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    grouped: Any = json.loads(out.entrustAudit)
    assert isinstance(grouped, dict)
    items: Any = grouped.get("fileItem")
    assert isinstance(items, list) and len(items) == 1
    payload: Any = items[0]
    assert isinstance(payload, dict)
    return payload


def _by_dim(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {item["dimension"]: item for item in payload.get("comparisons", [])}


def test_three_sides_same_value_passes() -> None:
    """三方都有且取值一致 → 一致、整体通过"""
    payload = _run(
        {"engName": "XX工程", "sampleName": "混凝土", "archivesName": [{"name": "抗压强度"}]},
        {"engName": "XX工程", "sample": [{"sampleName": "混凝土"}], "archivesName": [{"name": "抗压强度"}]},
        {"engNameNew": "XX工程", "sampleName": "混凝土", "parName": "抗压强度"},
    )
    dims = _by_dim(payload)
    assert dims["工程名称"]["status"] == "一致"
    assert dims["样品名称"]["status"] == "一致"
    assert dims["检测项目"]["status"] == "一致"
    assert payload["status"] == "通过"


def test_single_side_field_missing_others_is_inconsistent() -> None:
    """只有委托单有该字段、其余两份没有 → 不一致"""
    payload = _run(
        {"engName": "XX工程"},
        {"engName": "XX工程"},
        {"engNameNew": "XX工程", "buildUnit": "建设单位A"},
    )
    dims = _by_dim(payload)
    assert dims["建设单位"]["status"] == "不一致"
    assert "报告、原始记录未提取到" in dims["建设单位"]["summary"]
    assert payload["status"] == "不通过"


def test_slash_means_missing_but_empty_string_means_present() -> None:
    """/ 视为没有数据；空字符串视为有数据（两方空串一致、遇 / 或缺侧即不一致）"""
    payload = _run(
        {"engName": "XX工程", "sampleName": "", "entrustUnit": ""},
        {"engName": "XX工程", "sample": [{"sampleName": ""}], "entrustUnit": "/"},
        {"engNameNew": "XX工程", "sampleName": "", "entrustUnit": ""},
    )
    dims = _by_dim(payload)
    assert dims["样品名称"]["status"] == "一致"
    assert dims["委托单位"]["status"] == "不一致"


def test_values_differ_is_inconsistent() -> None:
    """三方都有但取值不同 → 不一致，并给出三方原文取值"""
    payload = _run(
        {"engName": "XX工程", "sampleAmount": "3"},
        {"engName": "YY工程", "sampleAmount": "3个"},
        {"engNameNew": "XX工程", "sampleAmount": "3"},
    )
    dims = _by_dim(payload)
    assert dims["工程名称"]["status"] == "不一致"
    assert "报告「XX工程」" in dims["工程名称"]["summary"]
    assert dims["样品数量"]["status"] == "不一致"


def test_all_sides_missing_field_is_skipped() -> None:
    """三方都没有的字段不审核：不出现在 comparisons，并在 summary 中列出"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {"engNameNew": "XX工程"})
    assert "批号" not in _by_dim(payload)
    assert "未审核字段" in payload["summary"]
    assert "批号" in payload["summary"]


def test_entrust_empty_degrades_to_pending() -> None:
    """委托单结构化数据为空：仍降级为待确认，不判不一致"""
    payload = _run({"engName": "XX工程"}, {"engName": "XX工程"}, {})
    assert payload["status"] == "待确认"
