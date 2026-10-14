"""报告解析节点：读取检测报告文件并提取全文文本"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from utils.file.file import FileOps
from graphs.state import ReportParseInput, ReportParseOutput


def report_parse_node(state: ReportParseInput, config: RunnableConfig, runtime: Runtime[Context]) -> ReportParseOutput:
    """
    title: 报告文本解析
    desc: 读取上传的检测报告文件，提取全文文本，供各审核节点进行智能比对分析
    """
    ctx = runtime.context
    text = FileOps.extract_text(state.report)
    if not text or text.strip().startswith("[FileOps Error]"):
        raise Exception(f"报告文件解析失败或内容为空: {text[:200]}")
    return ReportParseOutput(report_text=text.strip())