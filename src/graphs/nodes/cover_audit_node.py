"""审核节点：封面内容审核"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import fetch_full_text_from_knowledge


def cover_audit_node(state: CoverAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CoverAuditOutput:
    """
    title: 封面内容审核
    desc: 从知识库读取报告内容（解析仅在 extract_inputs 中执行一次），审核封面核心字段是否齐全、规范，并与报告系统元数据/封面数据进行一致性比对
    integrations: 大语言模型
    """
    ctx = runtime.context
    report_text = fetch_full_text_from_knowledge(ctx, state.report_library, title="报告")
    if not report_text.strip():
        report_text = state.report_text or ""
    result = call_review_llm(ctx, config, {"report_text": report_text, "report_meta": state.report_meta, "structured_data": state.structured_data})
    return CoverAuditOutput(cover_result=result)