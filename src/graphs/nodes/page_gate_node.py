"""分册分页闸门节点：报告由多份文件拼接而成时校验分页连续性，不连续直接终止工作流"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import PageGateInput, PageGateOutput


def page_gate_node(
    state: PageGateInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> PageGateOutput:
    """
    title: 分册分页校验
    desc: 报告由多份文件拼接而成时，校验各份印刷页码是否首尾相接、份内抽取页数是否与印刷页码区间一致；不连续说明漏传一份或某份缺页，直接终止工作流并在 inputError 返回原因（印刷页码识别不到时不阻断，只记录待人工确认）；报告只有一份文件时直接通过
    """
    _ = config
    _ = runtime

    status = state.reportPartsStatus if isinstance(state.reportPartsStatus, dict) else {}
    continuity_ok = bool(status.get("continuityOk", True))
    if continuity_ok:
        return PageGateOutput(reportPartsValid=True, inputError="")

    raw_message = status.get("message")
    message = str(raw_message).strip() if isinstance(raw_message, str) else ""
    reason = message or "各份文件印刷页码不连续"
    return PageGateOutput(
        reportPartsValid=False,
        inputError=f"报告分册分页不连续：{reason}，已终止工作流，请补齐缺失文件或缺失页后重试",
    )
