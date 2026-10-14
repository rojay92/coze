"""报告入库节点：将报告解析文本存入知识库（语义检索）"""
import logging
from typing import Any, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from coze_coding_dev_sdk import KnowledgeClient, Config, KnowledgeDocument, DataSourceType, ChunkConfig
from graphs.state import KnowledgeStoreInput, KnowledgeStoreOutput

logger = logging.getLogger(__name__)


def knowledge_store_node(state: KnowledgeStoreInput, config: RunnableConfig, runtime: Runtime[Context]) -> KnowledgeStoreOutput:
    """
    title: 报告存入知识库
    desc: 将报告解析出的全文文本导入知识库（向量化存储），返回知识库文档ID，供后续语义检索与关联分析
    integrations: 知识库
    """
    ctx = runtime.context
    _ = config

    if not state.report_text or not state.report_text.strip():
        # 报告文本为空：不再硬抛异常中断整个工作流，降级为跳过入库并记录告警，
        # 由后续汇总节点将"报告内容为空"作为审核发现项反馈
        logger.warning("报告文本为空，跳过知识库入库，交由审核维度以'报告内容为空'发现项反馈")
        return KnowledgeStoreOutput(knowledge_doc_ids=[])

    text = state.report_text.strip()
    # 附带报告编号便于溯源定位，确保知识库内容可追溯
    if state.report_no:
        text = f"报告编号：{state.report_no}\n{text}"

    client = KnowledgeClient(config=Config(), ctx=ctx)
    doc = KnowledgeDocument(source=DataSourceType.TEXT, raw_data=text)
    chunk_config = ChunkConfig(separator="\n", max_tokens=2000, remove_extra_spaces=False)

    response = client.add_documents(documents=[doc], table_name="coze_doc_knowledge", chunk_config=chunk_config)

    if response is None or getattr(response, "code", None) not in (0, None):
        msg = getattr(response, "msg", "未知错误")
        raise Exception(f"报告存入知识库失败: {msg}")

    doc_ids: List[str] = []
    raw_ids = getattr(response, "doc_ids", None)
    if isinstance(raw_ids, list):
        doc_ids = [str(i) for i in raw_ids if i]

    logger.info(f"报告已存入知识库，文档ID: {doc_ids}")
    return KnowledgeStoreOutput(knowledge_doc_ids=doc_ids)