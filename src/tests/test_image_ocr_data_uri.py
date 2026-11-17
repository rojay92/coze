"""图片 OCR 预处理单测：图片 URL 先下载转 data URI，规避 SDK 的 HEAD 可达性预检

覆盖：
1. 图片字节 → 压缩后的 JPEG data URI（尺寸收敛、体积受控）
2. `_ocr_image` 正常时把 data URI 交给多模态模型（不再直传第三方 URL）
3. 下载失败时回退 URL 直传（保持旧行为，不因预处理失败直接判空）
"""
import base64
import io
from typing import Any, Dict, List

from PIL import Image

from graphs.nodes import _input_extract_helper as helper


def _png_bytes(size: tuple = (2400, 3200), mode: str = "RGBA") -> bytes:
    """构造测试用 PNG 字节（默认带透明通道的大图，覆盖转 RGB + 缩放分支）"""
    color: Any = (255, 255, 255, 255) if mode == "RGBA" else (255, 255, 255)
    image = Image.new(mode, size, color)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class _FakeResponse:
    """模拟大模型返回体（content 为纯文本）"""

    def __init__(self, text: str) -> None:
        self.content = text


class _RecordingClient:
    """记录送进多模态模型的图片 URL，并返回固定文本"""

    captured: Dict[str, Any] = {}

    def __init__(self, ctx: Any = None) -> None:
        pass

    def invoke(self, messages: List[Any], model: str, **kwargs: Any) -> _FakeResponse:
        content = messages[1].content
        _RecordingClient.captured["image_url"] = content[1]["image_url"]["url"]
        _RecordingClient.captured["model"] = model
        return _FakeResponse("委托单全文")


def test_image_bytes_to_data_uri_compresses() -> None:
    """大图 PNG（含透明通道）应转成受控体积的 JPEG data URI"""
    uri = helper._image_bytes_to_data_uri(_png_bytes())
    assert uri.startswith("data:image/jpeg;base64,")
    assert len(uri) <= helper.OCR_DATA_URI_MAX_CHARS

    raw = base64.b64decode(uri.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as decoded:
        assert decoded.mode == "RGB"
        assert decoded.width <= max(helper.OCR_RESIZE_WIDTHS)


def test_ocr_image_sends_data_uri(monkeypatch: Any) -> None:
    """URL 正常下载时应把 data URI（而非原始 URL）交给模型"""
    _RecordingClient.captured = {}

    def fake_download(url: str) -> bytes:
        _RecordingClient.captured["download_url"] = url
        return _png_bytes()

    monkeypatch.setattr(helper, "_download_image_bytes", fake_download)
    monkeypatch.setattr(helper, "LLMClient", _RecordingClient)

    text = helper._ocr_image(ctx=None, image_url="https://oss.example.com/entrust.png?sign=abc")

    assert text == "委托单全文"
    assert _RecordingClient.captured["image_url"].startswith("data:image/jpeg;base64,")
    assert _RecordingClient.captured["download_url"] == (
        "https://oss.example.com/entrust.png?sign=abc"
    )


def test_ocr_image_falls_back_to_url(monkeypatch: Any) -> None:
    """下载失败时回退 URL 直传，保持原有调用方式"""
    _RecordingClient.captured = {}

    def broken_download(url: str) -> bytes:
        raise RuntimeError("GET failed: HTTP 403")

    monkeypatch.setattr(helper, "_download_image_bytes", broken_download)
    monkeypatch.setattr(helper, "LLMClient", _RecordingClient)

    text = helper._ocr_image(ctx=None, image_url="https://oss.example.com/entrust.png?sign=abc")

    assert text == "委托单全文"
    assert _RecordingClient.captured["image_url"] == (
        "https://oss.example.com/entrust.png?sign=abc"
    )


def test_ocr_image_passes_through_data_uri(monkeypatch: Any) -> None:
    """已是 data URI 的输入（如扫描 PDF 逐页图）不再重复下载"""
    _RecordingClient.captured = {}

    def unexpected_download(url: str) -> bytes:
        raise AssertionError("data URI 不应触发下载")

    monkeypatch.setattr(helper, "_download_image_bytes", unexpected_download)
    monkeypatch.setattr(helper, "LLMClient", _RecordingClient)

    data_uri = "data:image/png;base64," + base64.b64encode(_png_bytes((200, 200), "RGB")).decode()
    text = helper._ocr_image(ctx=None, image_url=data_uri)

    assert text == "委托单全文"
    assert _RecordingClient.captured["image_url"] == data_uri
