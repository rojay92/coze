"""大文本缓存层：报告/原始记录全文落 /tmp，图状态只保留引用，避免每一步 checkpoint 反复序列化全文。

设计要点：
1. 只在文本长度达到 `DOC_TEXT_CACHE_MIN_CHARS`（默认 4000 字符）时才落盘，短文本保持内联，避免小文件开销。
2. 状态字段仍是 `str`（列表字段仍是 `List[str]`），内容形如 `cache://doc/report/<sha256前24位>`；
   读取方统一调用 `read_doc_text` / `read_doc_texts`，对「内联文本」与「缓存引用」两种形态都兼容，历史状态可直接复用。
3. `DOC_TEXT_INLINE=1` 可整体关闭该机制，退回「全文进状态」的旧行为；缓存读写失败同样自动退回内联，不影响主流程。
"""
import hashlib
import logging
import os
from pathlib import Path
from typing import Any, List

logger = logging.getLogger(__name__)

# 缓存引用前缀：cache://doc/<kind>/<digest>
TEXT_REF_PREFIX: str = "cache://doc/"
# 缓存目录：默认与文档切片缓存同目录，便于统一清理
DOC_TEXT_CACHE_DIR: str = os.environ.get("DOC_TEXT_CACHE_DIR", "/tmp/audit_doc_cache")
# 是否强行内联（1=旧行为：全文进状态；0=默认：状态只存引用）
DOC_TEXT_INLINE: bool = os.environ.get("DOC_TEXT_INLINE", "0") == "1"
# 低于该长度不做缓存，直接内联
MIN_CACHE_CHARS: int = max(0, int(os.environ.get("DOC_TEXT_CACHE_MIN_CHARS", "4000")))


def inline_enabled() -> bool:
    """当前是否为「全文进状态」模式"""
    return DOC_TEXT_INLINE


def _digest(text: str) -> str:
    """文本指纹（取 sha256 前 24 位，足够防冲突且路径更短）"""
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:24]


def _cache_path(kind: str, digest: str) -> Path:
    return Path(DOC_TEXT_CACHE_DIR) / f"{kind}_{digest}.txt"


def store_doc_text(kind: str, text: Any) -> str:
    """把大文本写入 /tmp 并返回引用；空文本、短文本或内联模式下直接返回原文"""
    if not isinstance(text, str) or not text:
        return ""
    if DOC_TEXT_INLINE or len(text) < MIN_CACHE_CHARS:
        return text
    try:
        Path(DOC_TEXT_CACHE_DIR).mkdir(parents=True, exist_ok=True)
        digest = _digest(text)
        path = _cache_path(kind, digest)
        if not path.exists():
            path.write_text(text, encoding="utf-8")
        logger.info(f"{kind} 文本已落缓存({len(text)} 字符) -> {TEXT_REF_PREFIX}{kind}/{digest}")
        return f"{TEXT_REF_PREFIX}{kind}/{digest}"
    except Exception as e:  # 缓存不可用不应影响主流程
        logger.warning(f"{kind} 文本缓存写入失败，退回全文入状态: {e}")
        return text


def store_doc_texts(kind: str, texts: Any) -> List[str]:
    """批量版本：逐项缓存，保持顺序与「空项丢弃」语义"""
    if not isinstance(texts, (list, tuple)):
        return []
    stored: List[str] = []
    for item in texts:
        stored.append(store_doc_text(kind, item))
    return stored


def read_doc_text(value: Any) -> str:
    """读取文本：缓存引用则从 /tmp 载入，内联文本原样返回"""
    if not isinstance(value, str) or not value:
        return ""
    if not value.startswith(TEXT_REF_PREFIX):
        return value
    kind, _, digest = value[len(TEXT_REF_PREFIX):].partition("/")
    if not kind or not digest:
        logger.error(f"非法的文档文本引用: {value}")
        return ""
    try:
        return _cache_path(kind, digest).read_text(encoding="utf-8")
    except Exception as e:
        logger.error(f"文档文本缓存读取失败({value}): {e}")
        return ""


def read_doc_texts(values: Any) -> List[str]:
    """批量读取并丢弃空项"""
    if not isinstance(values, (list, tuple)):
        return []
    result: List[str] = []
    for item in values:
        text = read_doc_text(item)
        if text and text.strip():
            result.append(text)
    return result
