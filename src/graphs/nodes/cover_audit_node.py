"""审核节点：封面内容审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text


def cover_audit_node(state: CoverAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CoverAuditOutput:
    """
    title: 封面内容审核
    desc: 按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，审核封面核心字段是否齐全、规范，并与报告系统元数据/封面数据进行一致性比对。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        file_url=state.report_url,
        title="报告",
    )
    result = call_review_llm(ctx, config, {"report_text": report_text, "report_meta": state.report_meta, "structured_data": state.structured_data})
    return CoverAuditOutput(cover_result=result)
