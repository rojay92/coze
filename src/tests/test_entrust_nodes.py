"""委托单链路单测：委托单数据提取（文件 → 全文）与委托单基础数据抽取（全文 → entrustData + InvalidEntrust）"""
import json
from typing import Any, Dict

import pytest

from graphs.nodes import entrust_basic_extract_node as basic_module
from graphs.nodes import entrust_extract_node as extract_module
from graphs.nodes._llm_helper import LLMInvokeError
from graphs.state import EntrustBasicExtractInput, EntrustExtractInput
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


# ------------------------------------------------- 委托单数据提取（entrust_extract）


def test_entrust_extract_without_file() -> None:
    """未传委托单文件：entrustTexts 置空，status=empty，不抛错"""
    out = extract_module.entrust_extract_node(
        EntrustExtractInput(entrustfiles=None), None, _fake_runtime()
    )
    assert out.entrustTexts == ""
    assert out.entrustExtractStatus.get("status") == "empty"
    assert out.entrustExtractStatus.get("charCount") == 0


def test_entrust_extract_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """委托单文件解析出文本：entrustTexts 非空，status=ok 且记录字符数"""
    monkeypatch.setattr(
        extract_module,
        "extract_file_text",
        lambda ctx, file_obj: "【第1页】\n委托单\n工程名称：XX公路改建工程\n委托单位：XX集团",
    )
    out = extract_module.entrust_extract_node(
        EntrustExtractInput(entrustfiles=File(url="https://x/entrust.pdf")),
        None,
        _fake_runtime(),
    )
    assert "XX公路改建工程" in out.entrustTexts
    assert out.entrustExtractStatus.get("status") == "ok"
    assert int(out.entrustExtractStatus.get("charCount") or 0) > 0


def test_entrust_extract_parser_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """解析器返回错误前缀：entrustTexts 置空，status=error"""
    monkeypatch.setattr(
        extract_module,
        "extract_file_text",
        lambda ctx, file_obj: "[FileOps Error] unsupported file",
    )
    out = extract_module.entrust_extract_node(
        EntrustExtractInput(entrustfiles=File(url="https://x/entrust.doc")),
        None,
        _fake_runtime(),
    )
    assert out.entrustTexts == ""
    assert out.entrustExtractStatus.get("status") == "error"


def test_entrust_extract_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """解析器抛异常：不冒泡，entrustTexts 置空，status=error"""

    def _boom(ctx: Any, file_obj: Any) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(extract_module, "extract_file_text", _boom)
    out = extract_module.entrust_extract_node(
        EntrustExtractInput(entrustfiles=File(url="https://x/entrust.pdf")),
        None,
        _fake_runtime(),
    )
    assert out.entrustTexts == ""
    assert out.entrustExtractStatus.get("status") == "error"


# ------------------------------------------- 委托单基础数据抽取（entrust_basic_extract）


def _patch_text(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(
        basic_module, "resolve_document_text", lambda *args, **kwargs: text
    )


def test_basic_extract_no_file_keeps_upstream_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """未传委托单文件：不覆盖入参校验写入的「未获取到委托单」标记，且不调用大模型"""
    called: Dict[str, Any] = {}

    def _fake_llm(ctx: Any, config: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        called["hit"] = True
        return {}

    monkeypatch.setattr(basic_module, "call_review_llm", _fake_llm)
    _patch_text(monkeypatch, "")
    upstream = json.dumps({"status": "0", "message": "未获取到委托单"}, ensure_ascii=False)
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(entrustfiles=None, entrustTexts="", InvalidEntrust=upstream),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "0", "message": "未获取到委托单"}
    assert out.entrustData == {}
    assert out.entrustExtractStatus.get("status") == "no_file"
    assert "hit" not in called


def test_basic_extract_empty_text_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """传了文件但文本为空：委托单无效（status=2）"""
    _patch_text(monkeypatch, "   ")
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(
            entrustfiles=File(url="https://x/entrust.pdf"), entrustTexts="cache://doc/entrust/x"
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "2", "message": "委托单无效"}
    assert out.entrustData == {}
    assert out.entrustExtractStatus.get("status") == "invalid"


def _valid_llm_result() -> Dict[str, Any]:
    return {
        "engNameNew": "XX公路改建工程",
        "entrustUnit": "XX建设集团有限公司",
        "entrustDate": "2026-03-05",
        "parName": "水泥混凝土抗压强度",
        "sampleName": "水泥混凝土",
    }


def test_basic_extract_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    """抽出必填字段齐全：InvalidEntrust 为 0/正常，且标准字段固定下发"""
    _patch_text(monkeypatch, "【第1页】\n委托单\n工程名称：XX公路改建工程")
    monkeypatch.setattr(
        basic_module, "call_review_llm", lambda ctx, config, payload: _valid_llm_result()
    )
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(
            entrustfiles=File(url="https://x/entrust.pdf"), entrustTexts="委托单全文"
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "0", "message": "正常"}
    assert out.entrustData.get("engNameNew") == "XX公路改建工程"
    assert out.entrustData.get("parName") == "水泥混凝土抗压强度"
    # 未抽取到的标准字段补空串
    assert out.entrustData.get("manufacturer") == ""
    assert len(out.entrustData) >= 24
    assert out.entrustExtractStatus.get("status") == "ok"
    assert out.entrustExtractStatus.get("missingFields") == []


def test_basic_extract_missing_required_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺必填字段（委托单位/委托日期/检测项目）：委托单无效并记录缺失字段"""
    _patch_text(monkeypatch, "【第1页】\n委托单\n工程名称：XX公路改建工程")
    monkeypatch.setattr(
        basic_module,
        "call_review_llm",
        lambda ctx, config, payload: {"engNameNew": "XX公路改建工程"},
    )
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(
            entrustfiles=File(url="https://x/entrust.pdf"), entrustTexts="委托单全文"
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "2", "message": "委托单无效"}
    missing = out.entrustExtractStatus.get("missingFields")
    assert isinstance(missing, list)
    assert set(missing) == {"entrustUnit", "entrustDate", "parName"}


def test_basic_extract_placeholder_values_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """必填字段全是占位符（- / 无）：视为空 → 委托单无效"""
    _patch_text(monkeypatch, "委托单全文")
    monkeypatch.setattr(
        basic_module,
        "call_review_llm",
        lambda ctx, config, payload: {
            "engNameNew": "-",
            "entrustUnit": "无",
            "entrustDate": "暂无",
            "parName": "n/a",
        },
    )
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(
            entrustfiles=File(url="https://x/entrust.pdf"), entrustTexts="委托单全文"
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "2", "message": "委托单无效"}


def test_basic_extract_llm_error_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """大模型调用失败：按无可用数据处理，委托单无效且不阻断"""
    _patch_text(monkeypatch, "委托单全文")

    def _raise(ctx: Any, config: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise LLMInvokeError("llm down")

    monkeypatch.setattr(basic_module, "call_review_llm", _raise)
    out = basic_module.entrust_basic_extract_node(
        EntrustBasicExtractInput(
            entrustfiles=File(url="https://x/entrust.pdf"), entrustTexts="委托单全文"
        ),
        None,
        _fake_runtime(),
    )
    assert _flag(out.InvalidEntrust) == {"status": "2", "message": "委托单无效"}
    assert out.entrustData == {}
