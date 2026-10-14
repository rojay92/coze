"""跳过节点：未携带原始记录时，跳过原始记录三方比对并给出占位结果"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordSkipInput, RecordSkipOutput


def record_skip_node(state: RecordSkipInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordSkipOutput:
    """
    title: 原始记录审核跳过
    desc: 当报告未携带原始记录时，跳过原始记录三方交叉比对审核，并返回占位结果（不判定为不通过）
    """
    ctx = runtime.context
    _ = ctx
    result = {
        "passed": True,
        "skipped": True,
        "reason": "未携带原始记录，已跳过原始记录三方交叉比对审核",
        "issues": [],
        "suggestions": [],
    }
    return RecordSkipOutput(record_result=result)