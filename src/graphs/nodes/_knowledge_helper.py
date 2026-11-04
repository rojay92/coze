"""文档内容解析工具：统一收口文档获取策略

优先级（由高到低）：
1. 已解析文本（state 中的 *_text）：工作流中只解析一次，优先复用。
2. 知识库（extract_inputs_node 入库的 library IDs）：文本为空时尝试从知识库召回。
"""
import logging
from typing import Any, Dict, List, Optional, Tuple
from coze_coding_dev_sdk import KnowledgeClient, Config
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._doc_text_cache import read_doc_text

logger = logging.getLogger(__name__)


KNOWLEDGE_TABLE = "coze_doc_knowledge"
SEARCH_TOP_K = 1000
MIN_KNOWLEDGE_TEXT_LEN = 200

# 语义检索按 query 取 top-k，单一查询无法覆盖全文，故用多主题查询并集召回
RECALL_QUERIES: Tuple[str, ...] = (
    "报告封面 报告编号 委托单位 检测单位 签发日期",
    "工程概况 工程名称 工程地址 结构类型 建筑面积",
    "检测项目 检测依据 标准规范 检测方法 抽样方案",
    "仪器设备 名称 编号 检定校准 有效期",
    "检测数据 检测结果 结论 评定 计算过程",
    "样品信息 规格型号 数量 代表部位 生产厂家",
    "检测日期 收样日期 试验日期 报告日期",
    "声明 签字 批准 审核 检测人员 记录人员",
    "原始记录 环境条件 温度 湿度 备注",
    "目录 章节 页码 附件 示意图",
)


def _chunk_order_key(chunk: Any) -> Tuple[str, int, str]:
    """按文档 + 片段序号排序，尽量还原原文顺序"""
    doc_id = str(getattr(chunk, "doc_id", "") or "")
    chunk_id = str(getattr(chunk, "chunk_id", "") or "")
    parts = chunk_id.rsplit("-", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return (doc_id, int(parts[1]), chunk_id)
    return (doc_id, 10 ** 6, chunk_id)


def fetch_full_text_from_knowledge(ctx: Context, doc_ids: List[str], title: str = "文档") -> str:
    """
    从知识库中检索指定文档 ID 对应的文本片段并拼接为完整文本。

    说明：
    - 仅在 extract_inputs_node 中解析并入库一次，后续节点通过此函数复用知识库中的文本。
    - 知识库仅提供语义检索接口，故用多主题查询词并集召回，去重后按片段序号还原顺序。
    - 若知识库未返回有效内容，返回空字符串。
    """
    valid_ids = [str(d).strip() for d in doc_ids if d]
    if not valid_ids:
        logger.info(f"{title} 未提供知识库文档 ID，跳过知识库读取")
        return ""

    client = KnowledgeClient(config=Config(), ctx=ctx)
    collected: Dict[str, Any] = {}
    failed_queries = 0

    for query in RECALL_QUERIES:
        try:
            response = client.search(
                query=query,
                table_names=[KNOWLEDGE_TABLE],
                top_k=SEARCH_TOP_K,
                min_score=0.0,
            )
        except Exception as e:  # noqa: BLE001
            failed_queries += 1
            logger.warning(f"{title} 知识库检索异常（query={query[:12]}）: {e}")
            continue

        if response is None:
            failed_queries += 1
            continue
        if getattr(response, "code", None) not in (0, None):
            failed_queries += 1
            logger.warning(f"{title} 知识库检索失败: {getattr(response, 'msg', '未知错误')}")
            continue

        for chunk in getattr(response, "chunks", None) or []:
            chunk_doc_id = getattr(chunk, "doc_id", None)
            if chunk_doc_id is None:
                continue
            if str(chunk_doc_id).strip() not in valid_ids:
                continue
            content = getattr(chunk, "content", None)
            if content is None or not str(content).strip():
                continue
            key = f"{chunk_doc_id}:{getattr(chunk, 'chunk_id', '') or str(content)[:40]}"
            collected.setdefault(key, chunk)

    if not collected:
        logger.info(f"{title} 在知识库中未找到匹配文档内容（失败查询 {failed_queries} 个）")
        return ""

    seen_content: set = set()
    parts: List[str] = []
    for chunk in sorted(collected.values(), key=_chunk_order_key):
        content_str = str(getattr(chunk, "content", "")).strip()
        if not content_str or content_str in seen_content:
            continue
        seen_content.add(content_str)
        parts.append(content_str)

    if not parts:
        logger.info(f"{title} 知识库召回内容为空")
        return ""

    full_text = "\n\n".join(parts)
    # 知识库语义检索不适合取完整原文；若召回内容过短，视为失败
    if len(full_text) < MIN_KNOWLEDGE_TEXT_LEN:
        logger.warning(f"{title} 从知识库召回的文本过短（{len(full_text)} 字符），不足 {MIN_KNOWLEDGE_TEXT_LEN}，视为读取失败")
        return ""

    logger.info(f"{title} 已从知识库读取 {len(parts)} 个片段，总长度 {len(full_text)}（失败查询 {failed_queries} 个）")
    return full_text



def resolve_document_text(
    ctx: Context,
    text: str,
    library_ids: List[str],
    title: str = "文档",
) -> str:
    """
    统一解析文档内容获取策略。

    优先级：
    1. text：state 中已解析的文本（可能是 /tmp 缓存引用），优先复用。
    2. library_ids：文本为空时从知识库召回。

    返回：可用的文档文本；若均不可用，返回空字符串。
    """
    # 0. state 里存的可能是缓存引用（cache://doc/...），先还原成全文
    resolved_text: str = read_doc_text(text) if text else ""

    # 1. 优先使用已解析文本
    if resolved_text and resolved_text.strip():
        result = resolved_text.strip()
        logger.info(f"{title} 使用已解析文本，长度 {len(result)}")
        return result

    # 2. 已解析文本为空，尝试从知识库读取
    logger.info(f"{title} 已解析文本为空，尝试从知识库读取")
    knowledge_text = fetch_full_text_from_knowledge(ctx, library_ids, title=title)
    if knowledge_text:
        return knowledge_text

    logger.warning(f"{title} 已解析文本和知识库均无法获取内容")
    return ""
