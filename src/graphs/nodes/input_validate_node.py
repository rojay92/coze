"""入参校验节点：校验必填项，缺失时直接返回错误信息终止工作流"""
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InputValidateInput, InputValidateOutput


def input_validate_node(state: InputValidateInput, config: RunnableConfig, runtime: Runtime[Context]) -> InputValidateOutput:
    """
    title: 入参校验
    desc: 校验必填参数 reportfiles（文件url非空）、lyName（去空格非空）、hasCover（去空格非空）；任一缺失即返回 inputError 并终止后续流程
    """
    missing = []

    report_file = state.reportfiles
    report_url = ""
    if report_file is not None:
        raw_url = report_file.url
        if isinstance(raw_url, str):
            report_url = raw_url.strip()
    if not report_url:
        missing.append("reportfiles")

    raw_ly = state.lyName
    ly_name = ""
    if isinstance(raw_ly, str):
        ly_name = raw_ly.strip()
    if not ly_name:
        missing.append("lyName")

    raw_cover = state.hasCover
    has_cover = ""
    if isinstance(raw_cover, str):
        has_cover = raw_cover.strip()
    if not has_cover:
        missing.append("hasCover")

    if missing:
        err_msg = "缺少必填项：" + "、".join(missing) + "，已终止工作流，未进入审核流程"
        return InputValidateOutput(
            inputValid=False,
            inputError=err_msg,
        )

    return InputValidateOutput(
        inputValid=True,
        inputError="",
    )
