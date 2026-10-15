"""知识库工具：从知识库中读取已入库文档的完整文本内容"""
import logging
from typing import List
from coze_coding_dev_sdk import KnowledgeClient, Config
from coze_coding_utils.runtime_ctx.context import Context

logger = logging.getLogger(__name__)


KNOWLEDGE_TABLE = "coze_doc_knowledge"
SEARCH_TOP_K = 1000


def fetch_full_text_from_knowledge(ctx: Context, doc_ids: List[str], title: str = "文档") -> str:
    """
    从知识库中检索指定文档 ID 对应的所有文本片段并拼接为完整文本。

    说明：
    - 仅在 extract_inputs_node 中解析并入库一次，后续 agent 节点通过此函数复用知识库中的文本。
    - 若知识库未返回有效内容，返回空字符串，调用方应回退到 state 中的文本字段。
    """
    valid_ids = [str(d).strip() for d in doc_ids if d]
    if not valid_ids:
        logger.info(f"{title} 未提供知识库文档 ID，跳过知识库读取")
        return ""

    client = KnowledgeClient(config=Config(), ctx=ctx)
    try:
        # 使用通用查询词召回文档片段；空查询会导致 embed 失败
        response = client.search(
            query="文档全部内容",
            table_names=[KNOWLEDGE_TABLE],
            top_k=SEARCH_TOP_K,
            min_score=0.0,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"{title} 知识库检索异常: {e}")
        return ""

    if response is None:
        logger.warning(f"{title} 知识库检索返回 None")
        return ""

    code = getattr(response, "code", None)
    if code not in (0, None):
        msg = getattr(response, "msg", "未知错误")
        logger.warning(f"{title} 知识库检索失败: {msg}")
        return ""

    chunks = getattr(response, "chunks", None) or []
    if not chunks:
        logger.info(f"{title} 知识库检索未返回任何片段")
        return ""

    seen: set = set()
    parts: List[str] = []
    for chunk in chunks:
        chunk_doc_id = getattr(chunk, "doc_id", None)
        if chunk_doc_id is None:
            continue
        chunk_doc_id_str = str(chunk_doc_id).strip()
        if chunk_doc_id_str not in valid_ids:
            continue
        content = getattr(chunk, "content", None)
        if content is None:
            continue
        content_str = str(content).strip()
        if not content_str:
            continue
        dedup_key = f"{chunk_doc_id_str}:{content_str}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        parts.append(content_str)

    if not parts:
        logger.info(f"{title} 在知识库中未找到匹配文档内容")
        return ""

    full_text = "\n\n".join(parts)
    # 知识库语义检索不适合取完整原文；若召回内容过短，视为失败由调用方回退
    MIN_KNOWLEDGE_TEXT_LEN = 200
    if len(full_text) < MIN_KNOWLEDGE_TEXT_LEN:
        logger.warning(f"{title} 从知识库召回的文本过短（{len(full_text)} 字符），不足 {MIN_KNOWLEDGE_TEXT_LEN}，视为读取失败")
        return ""

    logger.info(f"{title} 已从知识库读取 {len(parts)} 个片段，总长度 {len(full_text)}")
    return full_text
