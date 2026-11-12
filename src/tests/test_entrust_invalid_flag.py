"""InvalidEntrust 契约单测：接口失败 / 接口未返回数据 → 未获取到委托单文件；数据全空 / 缺必填字段 → 委托单无效；无效时三个委托单维度跳过审核"""
import json
from typing import Any, Dict, Optional

import pytest

from graphs.nodes import entrust_consistency_node as entrust_consistency_module
from graphs.nodes import entrust_fetch_node as entrust_fetch_module
from graphs.nodes import stage_multi_entrust_sync_node as stage_entrust_module
from graphs.nodes._audit_utils import (
    ENTRUST_INVALID_SKIP_REASON,
    build_skipped_payload,
)
from graphs.nodes._validity_flag import is_entrust_broken
from graphs.state import (
    EntrustConsistencyInput,
    EntrustFetchInput,
    StageMultiEntrustSyncInput,
)


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _flag(raw: str) -> Dict[str, Any]:
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _full_entrust() -> Dict[str, Any]:
    """LIMS 正常返回：含 4 个必填字段（工程名称/委托单位/委托日期/检测项目）"""
    return {
        "工程名称": "某市政道路工程",
        "委托单位": "某建设工程检测有限公司",
        "委托日期": "2024-05-01",
        "检测项目": "混凝土抗压强度",
        "建设单位": "某建设集团",
        "样品名称": "混凝土试块",
    }


def _run_fetch(
    monkeypatch: pytest.MonkeyPatch,
    data: Optional[Dict[str, Any]],
    status: str = "ok",
    message: str = "",
) -> Any:
    """替换 LIMS 取数结果后调用委托单获取节点"""

    def _fake_fetch(_report_no: Optional[str]) -> Dict[str, Any]:
        return {"data": data, "status": status, "message": message}

    monkeypatch.setattr(entrust_fetch_module, "fetch_entrust_detail", _fake_fetch)
    return entrust_fetch_module.entrust_fetch_node(
        EntrustFetchInput(reportNo="RPT-001"),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- 有效性判定


def test_valid_entrust(monkeypatch: pytest.MonkeyPatch) -> None:
    """必填字段齐全：status=0 且 message 为空，无缺失字段"""
    out = _run_fetch(monkeypatch, _full_entrust())
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "0"
    assert flag["message"] == "正常"
    assert out.entrustFetchStatus.get("missingFields") == []


def test_empty_entrust_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """LIMS 无委托单数据：status=1 + 空数据形态「未获取到委托单文件」"""
    out = _run_fetch(monkeypatch, {}, status="empty")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "1"
    assert flag["message"] == "未获取到委托单文件"
    missing = out.entrustFetchStatus.get("missingFields")
    assert isinstance(missing, list)
    assert set(missing) == {"engNameNew", "entrustUnit", "entrustDate", "parName"}


def test_blank_values_entrust_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """接口返回了字段但全部为占位符：属「委托单无效」（数据全空）"""
    data: Dict[str, Any] = {"工程名称": "-", "委托单位": "无", "委托日期": "null", "检测项目": "暂无"}
    out = _run_fetch(monkeypatch, data, status="ok")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "2"
    assert flag["message"] == "委托单无效"
    missing = out.entrustFetchStatus.get("missingFields")
    assert isinstance(missing, list)
    assert set(missing) == {"engNameNew", "entrustUnit", "entrustDate", "parName"}


@pytest.mark.parametrize(
    ("drop_key", "missing_key"),
    [
        ("工程名称", "engNameNew"),
        ("委托单位", "entrustUnit"),
        ("委托日期", "entrustDate"),
        ("检测项目", "parName"),
    ],
)
def test_missing_required_field(
    monkeypatch: pytest.MonkeyPatch,
    drop_key: str,
    missing_key: str,
) -> None:
    """缺任一必填字段（工程名称/委托单位/委托日期/检测项目）即判委托单无效"""
    data = _full_entrust()
    data.pop(drop_key)
    out = _run_fetch(monkeypatch, data, status="ok")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "2"
    assert flag["message"] == "委托单无效"
    missing = out.entrustFetchStatus.get("missingFields")
    assert isinstance(missing, list)
    assert missing == [missing_key]


def test_placeholder_values_treated_as_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """占位符（- / 无 / null）视为缺失，不得判为有效"""
    data = _full_entrust()
    data["工程名称"] = "-"
    data["委托单位"] = "无"
    data["委托日期"] = "null"
    out = _run_fetch(monkeypatch, data, status="ok")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "2"
    missing = out.entrustFetchStatus.get("missingFields")
    assert isinstance(missing, list)
    assert set(missing) == {"engNameNew", "entrustUnit", "entrustDate"}


def test_fetch_error_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """接口调用失败且无数据：文案为「未获取到委托单文件」"""
    out = _run_fetch(monkeypatch, None, status="error", message="调用 LIMS 接口失败")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "1"
    assert flag["message"] == "未获取到委托单文件"
    assert out.entrustFetchStatus.get("status") == "error"


def test_fetch_error_with_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """接口调用失败（即便返回了数据）：文案为「未获取到委托单文件」"""
    out = _run_fetch(monkeypatch, _full_entrust(), status="error")
    flag = _flag(out.InvalidEntrust)
    assert flag["status"] == "1"
    assert flag["message"] == "未获取到委托单文件"


# ---------------------------------------------------------------- 跳过审核


def _invalid_flag_text() -> str:
    return json.dumps({"status": "2", "message": "委托单无效"}, ensure_ascii=False)


def test_skip_context_and_param_audit() -> None:
    """委托单无效：基础信息 5 项与检测项目参数 2 项均跳过输出"""
    out = entrust_consistency_module.entrust_consistency_node(
        EntrustConsistencyInput(reportData={}, entrustData={}, InvalidEntrust=_invalid_flag_text()),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    context_payload = _flag(out.entrustContextAudit)
    param_payload = _flag(out.entrustParamAudit)
    for payload in (context_payload, param_payload):
        assert payload.get("skipped") is True
        assert payload.get("details") == []
        assert payload.get("status") == ""
        assert str(payload.get("skippedReason", "")) == ENTRUST_INVALID_SKIP_REASON


def test_skip_sample_audit() -> None:
    """委托单无效：样品信息 10 项跳过输出"""
    out = stage_entrust_module.stage_multi_entrust_sync_node(
        StageMultiEntrustSyncInput(reportData={}, entrustData={}, InvalidEntrust=_invalid_flag_text()),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    payload = _flag(out.entrustSampleAudit)
    assert payload.get("skipped") is True
    assert payload.get("details") == []
    assert str(payload.get("skippedReason", "")) == ENTRUST_INVALID_SKIP_REASON


def test_valid_flag_keeps_normal_audit() -> None:
    """委托单正常（status=0）时不跳过，正常产出明细"""
    valid_flag = json.dumps({"status": "0", "message": "正常"}, ensure_ascii=False)
    report: Dict[str, Any] = {"engName": "某市政道路工程", "entrustUnit": "某检测公司"}
    entrust: Dict[str, Any] = {"engNameNew": "某市政道路工程", "entrustUnit": "某检测公司"}
    out = entrust_consistency_module.entrust_consistency_node(
        EntrustConsistencyInput(reportData=report, entrustData=entrust, InvalidEntrust=valid_flag),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    context_payload = _flag(out.entrustContextAudit)
    assert context_payload.get("skipped") is None
    details = context_payload.get("details")
    assert isinstance(details, list)
    assert details


def test_empty_flag_keeps_normal_audit() -> None:
    """未传标记（空串，如入参校验直接终止链路）时不跳过"""
    out = stage_entrust_module.stage_multi_entrust_sync_node(
        StageMultiEntrustSyncInput(reportData={}, entrustData={}, InvalidEntrust=""),
        None,  # type: ignore[arg-type]
        _DummyRuntime(),  # type: ignore[arg-type]
    )
    payload = _flag(out.entrustSampleAudit)
    assert payload.get("skipped") is None


# ---------------------------------------------------------------- 公共工具


def test_is_entrust_broken() -> None:
    """有效性标记解析：status 为 1（未获取到）或 2（委托单无效）时视为不可用"""
    assert is_entrust_broken('{"status":"2","message":"委托单无效"}') is True
    assert is_entrust_broken('{"status":"1","message":"未获取到委托单文件"}') is True
    assert is_entrust_broken({"status": "2"}) is True
    assert is_entrust_broken('{"status":"0","message":"正常"}') is False
    assert is_entrust_broken("") is False
    assert is_entrust_broken("not-json") is False
    assert is_entrust_broken(None) is False


def test_build_skipped_payload() -> None:
    """跳过结果结构：skipped=True + 空 status + 空明细"""
    payload = build_skipped_payload("委托单基础信息一致性审核")
    assert payload["label"] == "委托单基础信息一致性审核"
    assert payload["skipped"] is True
    assert payload["status"] == ""
    assert payload["details"] == []
    assert payload["skippedReason"] == ENTRUST_INVALID_SKIP_REASON
