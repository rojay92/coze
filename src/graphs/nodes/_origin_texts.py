"""原始记录分组文本的统一读取工具

原始记录文本在状态中的形态为 ``List[OriginRecordText]``（按文件分组，定义见 graphs.state）：
- ``fileName``：原始记录文件名称
- ``fileText``：该文件提取出的全文文本，长文本为 ``cache://doc/origin<i>/<digest>`` 引用

本模块统一负责「解引用 → 过滤空文本 → 按文件取证/拼接」，避免各节点各自处理引用格式。
"""
import logging
from typing import Any, List, Tuple

from graphs.state import OriginRecordText
from graphs.nodes._doc_text_cache import read_doc_text

logger = logging.getLogger(__name__)


def read_origin_texts(records: Any) -> List[Tuple[str, str]]:
    """解引用并按文件返回 [(fileName, 全文)]，丢弃未提取到文本的文件，保持原始顺序"""
    result: List[Tuple[str, str]] = []
    if not isinstance(records, (list, tuple)):
        return result
    for record in records:
        if not isinstance(record, OriginRecordText):
            continue
        full_text: str = read_doc_text(record.fileText)
        if not full_text or not full_text.strip():
            continue
        result.append((str(record.fileName or ""), full_text))
    return result


def join_origin_text(records: Any, separator: str = "\n\n") -> str:
    """按文件顺序拼接全文（多份文件的边界标记已由原始记录数据提取节点写入各文件文本开头）"""
    return separator.join(text for _, text in read_origin_texts(records))


def origin_file_names(records: Any) -> List[str]:
    """按文件顺序返回「有文本文件」的名称列表，与 join_origin_text 的文本段一一对应"""
    return [name for name, _ in read_origin_texts(records)]
