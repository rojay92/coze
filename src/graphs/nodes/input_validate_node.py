"""入参校验节点：校验开始节点必填项 reportfiles / lyName / hasCover 是否齐全。"""
from typing import List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InputValidateInput, InputValidateOutput


def input_validate_node(
    state: InputValidateInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> InputValidateOutput:
    """
    title: 入参校验
    desc: 校验开始节点必填项 reportfiles、lyName、hasCover 是否均已填写；任一缺失则终止工作流并回传缺失原因，不进入后续审核节点。
    """
    ctx = runtime.context

    missing: List[str] = []

    # reportfiles：须为非空 File（url 非空）
    report_url: str = ""
    report_file = state.reportfiles
    if report_file is not None:
        raw_url = report_file.url
        if isinstance(raw_url, str):
            report_url = raw_url.strip()
    if not report_url:
        missing.append("reportfiles")

    # lyName：去空格后非空
    ly_name: str = ""
    raw_ly = state.lyName
    if isinstance(raw_ly, str):
        ly_name = raw_ly.strip()
    if not ly_name:
        missing.append("lyName")

    # hasCover：去空格后非空
    has_cover: str = ""
    raw_cover = state.hasCover
    if isinstance(raw_cover, str):
        has_cover = raw_cover.strip()
    if not has_cover:
        missing.append("hasCover")

    if missing:
        err_msg = "缺少必填项：" + "、".join(missing) + "，已终止工作流，未进入审核流程"
        return InputValidateOutput(inputValid=False, inputError=err_msg)

    return InputValidateOutput(inputValid=True, inputError="")
