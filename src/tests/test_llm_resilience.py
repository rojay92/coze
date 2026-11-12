"""大模型调用健壮性：JSON 容错解析与超时重试策略（A1 / A4 加固的回归测试）"""

from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Dict

import pytest

from graphs.nodes import _llm_helper as h


class _Resp:
    """模拟模型返回对象（只暴露 content 与 response_metadata）"""

    def __init__(self, text: str) -> None:
        self.content = text
        self.response_metadata: Dict[str, Any] = {}


class _DummyClient:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


@pytest.fixture()
def _patch_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离缓存与配置读取，避免真实配置文件与 /tmp 缓存干扰"""
    monkeypatch.setattr(h, "_load_llm_cfg", lambda config: {"config": {"model": "test-model"}, "sp": "", "up": "{{q}}"})
    monkeypatch.setattr(h, "_read_cached_payload", lambda key: None)
    monkeypatch.setattr(h, "_write_cached_payload", lambda key, payload: None)
    monkeypatch.setattr(h, "LLMClient", _DummyClient)


def test_extract_json_fixes_trailing_comma() -> None:
    data = h.extract_json('{"label": "甲", "items": [{"a": 1}, ],}')
    assert data["label"] == "甲"
    assert data["items"] == [{"a": 1}]


def test_extract_json_fixes_chinese_quotes_inside_value() -> None:
    data = h.extract_json('{"label": "他说“好”", "n": 1,}')
    assert data["label"] == "他说'好'"
    assert data["n"] == 1


def test_extract_json_still_returns_raw_for_broken_text() -> None:
    payload = h.extract_json("这不是 JSON，只是普通文本")
    assert "raw" in payload


def test_timeout_retries_once_then_succeeds(monkeypatch: pytest.MonkeyPatch, _patch_env: None) -> None:
    calls: Dict[str, int] = {"n": 0}
    timeouts: list = []

    def fake_invoke(client: Any, messages: Any, model: str, llm_config: Any, timeout: float) -> _Resp:
        calls["n"] += 1
        timeouts.append(timeout)
        if calls["n"] == 1:
            raise FuturesTimeoutError()
        return _Resp('{"ok": true}')

    monkeypatch.setattr(h, "_invoke_with_timeout", fake_invoke)
    payload = h.call_review_llm(ctx=None, config={}, up_params={"q": "x"})  # type: ignore[arg-type]
    assert payload == {"ok": True}
    assert calls["n"] == 2, "超时后应缩减时限重试一次"
    assert timeouts[1] <= timeouts[0], "重试轮的单次时限不应大于首轮"


def test_timeout_second_time_gives_up(monkeypatch: pytest.MonkeyPatch, _patch_env: None) -> None:
    calls: Dict[str, int] = {"n": 0}

    def always_timeout(client: Any, messages: Any, model: str, llm_config: Any, timeout: float) -> _Resp:
        calls["n"] += 1
        raise FuturesTimeoutError()

    monkeypatch.setattr(h, "_invoke_with_timeout", always_timeout)
    with pytest.raises(h.LLMInvokeError):
        h.call_review_llm(ctx=None, config={}, up_params={"q": "x"})  # type: ignore[arg-type]
    assert calls["n"] == 2, "超时最多重试 1 次，不得持续重试"
