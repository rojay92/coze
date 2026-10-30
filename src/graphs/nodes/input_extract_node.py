"""报告数据提取节点：对报告文件做健壮文本提取（文字层/多模态OCR/扫描PDF拆页OCR兜底），存入知识库并产出报告关联键"""
import logging

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ExtractInputsInput, ExtractInputsOutput
from graphs.nodes._input_extract_helper import extract_file_text, store_knowledge_doc, build_report_id
from graphs.nodes._layout_extract_helper import extract_table_fields, normalize_layout_text

logger = logging.getLogger(__name__)


def extract_inputs_node(
    state: ExtractInputsInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ExtractInputsOutput:
    """
    title: 报告数据提取
    desc: 对检测报告文件做健壮文本提取（文字层/多模态OCR/扫描版PDF逐页OCR兜底），产出报告全文 reportText 与知识库文档ID，并生成报告侧关联键 reportId；原始记录文件由并行的「原始记录数据提取」节点处理
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    report_text = ""
    table_fields: dict = {}
    if state.reportfiles is not None:
        report_text = extract_file_text(ctx, state.reportfiles)
        # 版式还原：标签/值与括号内容被换行拆开时先拼回，避免下游把抽取丢失当成内容未填
        report_text = normalize_layout_text(report_text)
        # 表格结构化：抽取「标签→值」，供格式审核做真假缺失交叉校验
        table_fields = extract_table_fields(state.reportfiles, report_text)

    report_library = []
    if report_text and report_text.strip():
        report_library = store_knowledge_doc(ctx, report_text, "报告")

    report_id = build_report_id(report_text)
    logger.info(
        "报告数据提取完成：报告文本 %d 字符，知识库文档 %d 个，reportId=%s，表格结构化字段 %d 个",
        len(report_text),
        len(report_library),
        report_id,
        len(table_fields),
    )
    return ExtractInputsOutput(
        reportText=report_text,
        reportLibrary=report_library,
        reportId=report_id,
        reportTableFields=table_fields,
    )
