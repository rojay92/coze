"""入参校验节点：校验必填项，缺失时直接返回错误信息终止工作流"""
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InputValidateInput, InputValidateOutput
from graphs.nodes._report_parts_helper import MAX_REPORT_PARTS
from utils.file.file import File


def input_validate_node(state: InputValidateInput, config: RunnableConfig, runtime: Runtime[Context]) -> InputValidateOutput:
    """
    title: 入参校验
    desc: 校验必填参数 reportfiles（报告文件数组非空、每份文件 url 非空、份数不超过上限）、lyName（去空格非空）、hasCover（去空格非空）；任一缺失即返回 inputError 并终止后续流程（分页连续性由下游分册闸门校验）
    """
    _ = config
    _ = runtime
    missing: List[str] = []

    report_files: List[File] = list(state.reportfiles or [])
    if not report_files:
        missing.append("reportfiles")
    elif len(report_files) > MAX_REPORT_PARTS:
        missing.append(f"reportfiles（最多 {MAX_REPORT_PARTS} 份，当前 {len(report_files)} 份）")
    else:
        invalid_indexes: List[str] = []
        for index, report_file in enumerate(report_files, start=1):
            raw_url = getattr(report_file, "url", None)
            if not isinstance(raw_url, str) or not raw_url.strip():
                invalid_indexes.append(str(index))
        if invalid_indexes:
            missing.append("reportfiles（第" + "、".join(invalid_indexes) + "份文件url为空）")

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
