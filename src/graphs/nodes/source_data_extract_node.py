"""源数据提取节点：合并入参校验逻辑，校验通过后作为统一入口并行分发到报告侧与原始记录侧"""
from typing import List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import SourceDataExtractInput, SourceDataExtractOutput


def source_data_extract_node(
    state: SourceDataExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> SourceDataExtractOutput:
    """
    title: 源数据提取
    desc: 合并入参校验与统一入口透传。校验 reportfiles、lyName、hasCover 是否齐全；任一缺失则终止并回传缺失原因。校验通过后作为正方形 task 节点，并行分出「报告数据提取」与「原始记录数据提取」两条并列分支。
    """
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
        return SourceDataExtractOutput(
            sourceDataExtractDone="done",
            inputValid=False,
            inputError=err_msg,
        )

    return SourceDataExtractOutput(
        sourceDataExtractDone="done",
        inputValid=True,
        inputError="",
    )
