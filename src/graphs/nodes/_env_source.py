"""原始记录温湿度审核原文通道

温湿度逻辑审核节点只声明 reportData / originRecordData 两路结构化入参，
原始记录原文不再通过节点入参传递，改由本模块把「文本引用 + 文件名」随
originRecordData 一起下发：

- 写入端：原始记录侧抽取汇聚节点（attach_env_sources）
- 读取端：温湿度逻辑审核节点（resolve_env_sources）

文本引用是 /tmp 缓存的短引用（见 _doc_text_cache.store_doc_text），
不会把原始记录全文塞进全局状态。
"""
import json
import logging
from typing import Any, Dict, List, Tuple

from graphs.state import OriginRecordText

logger = logging.getLogger(__name__)

# originRecordData 中承载温湿度原文通道的内部键（仅温湿度审核使用）
ENV_TEXT_REFS_KEY: str = "envTextRefs"
ENV_FILE_NAMES_KEY: str = "envFileNames"

# 兼容上游直接给文本片段的形态
_ENV_TEXT_KEYS: Tuple[str, ...] = ("envTexts", "envText", "environmentText", "originText")
# 兼容上游直接给结构化环境条件的形态
_ENV_STRUCT_KEYS: Tuple[str, ...] = (
    "envConditions",
    "envCondition",
    "environment",
    "环境条件",
    "温湿度",
)


def attach_env_sources(
    data: Any,
    origin_texts: Any,
) -> Dict[str, Any]:
    """把温湿度原文引用与文件名挂到 originRecordData 上（不改动原始数据其他字段）

    入参是按文件分组的原始记录文本 List[OriginRecordText]：引用与文件名同源于同一条记录，
    天然一一对应，不会出现「文本与文件名错位」；未提取到文本的文件跳过。
    """
    target: Dict[str, Any] = dict(data) if isinstance(data, dict) else {}
    if not target:
        return target
    refs: List[str] = []
    names: List[str] = []
    if isinstance(origin_texts, (list, tuple)):
        for record in origin_texts:
            if not isinstance(record, OriginRecordText):
                continue
            text_ref: str = str(record.fileText or "").strip()
            if not text_ref:
                continue
            refs.append(text_ref)
            names.append(str(record.fileName or ""))
    if not refs:
        return target
    target[ENV_TEXT_REFS_KEY] = refs
    target[ENV_FILE_NAMES_KEY] = names
    return target


def _structured_texts(value: Any) -> List[str]:
    """把结构化环境条件转成文本片段，交给温湿度抽取工具做统一解析"""
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
        return [text] if text.strip() else []
    if isinstance(value, list):
        texts: List[str] = []
        for item in value:
            texts.extend(_structured_texts(item))
        return texts
    return []


def resolve_env_sources(data: Any) -> Tuple[List[str], List[str]]:
    """从 originRecordData 解析温湿度原文（文本引用或文本片段）与对应文件名"""
    record: Dict[str, Any] = data if isinstance(data, dict) else {}

    refs: Any = record.get(ENV_TEXT_REFS_KEY)
    if isinstance(refs, list) and refs:
        texts: List[str] = [str(item) for item in refs if isinstance(item, str) and item.strip()]
        raw_names: Any = record.get(ENV_FILE_NAMES_KEY)
        names: List[str] = (
            [str(item) for item in raw_names] if isinstance(raw_names, list) else []
        )
        aligned: List[str] = [names[index] if index < len(names) else "" for index in range(len(texts))]
        return texts, aligned

    for key in _ENV_TEXT_KEYS:
        texts = _structured_texts(record.get(key))
        if texts:
            logger.info("温湿度原文取自 originRecordData.%s（%d 段）", key, len(texts))
            return texts, ["" for _ in texts]

    for key in _ENV_STRUCT_KEYS:
        texts = _structured_texts(record.get(key))
        if texts:
            logger.info("温湿度条件取自 originRecordData.%s（%d 段）", key, len(texts))
            return texts, ["" for _ in texts]

    return [], []
