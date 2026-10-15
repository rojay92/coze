"""文档内容解析工具：统一收口文档获取策略

优先级（由高到低）：
1. 已解析文本（state 中的 *_text）：工作流中只解析一次，优先复用。
2. 知识库（extract_inputs_node 入库的 library IDs）：文本为空时尝试从知识库召回。
3. 重新解析原始文件 URL：当文本和知识库都拿不到时，用 File URL 重新提取一次兜底。
"""
import logging
from typing import List, Optional
from coze_coding_dev_sdk import KnowledgeClient, Config
from coze_coding_utils.runtime_ctx.context import Context
from utils.file.file import File, FileOps

logger = logging.getLogger(__name__)


KNOWLEDGE_TABLE = "coze_doc_knowledge"
SEARCH_TOP_K = 1000
MIN_KNOWLEDGE_TEXT_LEN = 200


def fetch_full_text_from_knowledge(ctx: Context, doc_ids: List[str], title: str = "文档") -> str:
    """
    从知识库中检索指定文档 ID 对应的所有文本片段并拼接为完整文本。

    说明：
    - 仅在 extract_inputs_node 中解析并入库一次，后续节点通过此函数复用知识库中的文本。
    - 若知识库未返回有效内容，返回空字符串，调用方应继续回退到 URL 重新解析。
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
    # 知识库语义检索不适合取完整原文；若召回内容过短，视为失败由调用方继续回退
    if len(full_text) < MIN_KNOWLEDGE_TEXT_LEN:
        logger.warning(f"{title} 从知识库召回的文本过短（{len(full_text)} 字符），不足 {MIN_KNOWLEDGE_TEXT_LEN}，视为读取失败")
        return ""

    logger.info(f"{title} 已从知识库读取 {len(parts)} 个片段，总长度 {len(full_text)}")
    return full_text


def reparse_text_from_url(file_url: Optional[str], title: str = "文档") -> str:
    """
    使用文件 URL 重新提取文档文本，作为最终兜底手段。

    说明：
    - 仅在 state 文本为空且知识库也拿不到内容时才调用。
    - 工作流中仍只有 extract_inputs_node 负责主解析链路，此处仅做容错兜底。
    """
    if not file_url or not str(file_url).strip():
        logger.info(f"{title} 未提供文件 URL，跳过重新解析")
        return ""

    url = str(file_url).strip()
    try:
        text = FileOps.extract_text(File(url=url, file_type="document"))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"{title} 重新解析文件失败: {e}")
        return ""

    if not text or not str(text).strip():
        logger.info(f"{title} 重新解析文件后文本为空")
        return ""

    result = str(text).strip()
    logger.info(f"{title} 已通过 URL 重新解析，文本长度 {len(result)}")
    return result


def resolve_document_text(
    ctx: Context,
    text: str,
    library_ids: List[str],
    file_url: Optional[str] = None,
    title: str = "文档",
) -> str:
    """
    统一解析文档内容获取策略。

    优先级：
    1. text：state 中已解析的文本，优先复用。
    2. library_ids：文本为空时从知识库召回。
    3. file_url：文本和知识库都为空时，重新解析原始文件 URL 兜底。

    返回：可用的文档文本；若均不可用，返回空字符串。
    """
    # 1. 优先使用已解析文本
    if text and str(text).strip():
        result = str(text).strip()
        logger.info(f"{title} 使用已解析文本，长度 {len(result)}")
        return result

    # 2. 已解析文本为空，尝试从知识库读取
    logger.info(f"{title} 已解析文本为空，尝试从知识库读取")
    knowledge_text = fetch_full_text_from_knowledge(ctx, library_ids, title=title)
    if knowledge_text:
        return knowledge_text

    # 3. 知识库也拿不到，重新解析原始文件 URL
    logger.info(f"{title} 知识库读取失败，尝试重新解析文件 URL")
    return reparse_text_from_url(file_url, title=title)
