"""委托单/原始记录入库节点：将委托单、原始记录解析文本存入知识库（语义检索）"""
import logging
from typing import Any, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from coze_coding_dev_sdk import KnowledgeClient, Config, KnowledgeDocument, DataSourceType, ChunkConfig
from graphs.state import AuxKnowledgeStoreInput, AuxKnowledgeStoreOutput

logger = logging.getLogger(__name__)


def _store_aux_doc(ctx: Context, text: str, title: str) -> List[str]:
    """将单份辅助资料（委托单/原始记录）文本存入知识库，返回文档ID列表"""
    doc_ids: List[str] = []
    if not text.strip():
        logger.info(f"{title}文本为空，跳过知识库存入")
        return doc_ids

    client = KnowledgeClient(config=Config(), ctx=ctx)
    doc = KnowledgeDocument(source=DataSourceType.TEXT, raw_data=text.strip())
    chunk_config = ChunkConfig(separator="\n", max_tokens=2000, remove_extra_spaces=False)

    response = client.add_documents(documents=[doc], table_name="coze_doc_knowledge", chunk_config=chunk_config)

    if response is None or getattr(response, "code", None) not in (0, None):
        msg = getattr(response, "msg", "未知错误")
        raise Exception(f"{title}存入知识库失败: {msg}")

    raw_ids = getattr(response, "doc_ids", None)
    if isinstance(raw_ids, list):
        doc_ids = [str(i) for i in raw_ids if i]

    logger.info(f"{title}已存入知识库，文档ID: {doc_ids}")
    return doc_ids


def aux_knowledge_store_node(state: AuxKnowledgeStoreInput, config: RunnableConfig, runtime: Runtime[Context]) -> AuxKnowledgeStoreOutput:
    """
    title: 委托单及原始记录存入知识库
    desc: 将委托单、原始记录解析出的全文文本分别导入知识库（向量化存储），返回各自的文档ID列表，供语义检索与关联分析
    integrations: 知识库
    """
    ctx = runtime.context
    _ = config

    commission_doc_ids = list(state.commission_knowledge_doc_ids or [])
    record_doc_ids = list(state.original_record_knowledge_doc_ids or [])

    # 若已存在知识库文档ID（例如已提前入库）则复用，否则重新入库
    if state.commission_text.strip() and not commission_doc_ids:
        commission_doc_ids = _store_aux_doc(ctx, state.commission_text, "委托单")
    if state.original_record_text.strip() and not record_doc_ids:
        record_doc_ids = _store_aux_doc(ctx, state.original_record_text, "原始记录")

    return AuxKnowledgeStoreOutput(
        commission_knowledge_doc_ids=commission_doc_ids,
        original_record_knowledge_doc_ids=record_doc_ids,
    )