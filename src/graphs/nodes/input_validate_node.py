"""入参校验节点：只校验两项必填（报告文件数组非空、领域名称非空），失败结果写入业务字段并终止工作流"""
import json
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InputValidateInput, InputValidateOutput
from utils.file.file import File

# 报告文件为空时的有效性标记文案（status 语义与 format_audit 的 InvalidRpt 保持一致）
_NO_REPORT_MESSAGE: str = "未获取到报告文件"
# 领域名称为空时的总述文案（带「入参校验未通过」前缀，避免被当成审核结论）
_NO_LY_NAME_RESULT: str = "入参校验未通过：未获取到领域名称（lyName 为空），已终止工作流，未进入审核流程"


def input_validate_node(state: InputValidateInput, config: RunnableConfig, runtime: Runtime[Context]) -> InputValidateOutput:
    """
    title: 入参校验
    desc: 只校验两项必填：reportfiles（报告文件数组非空）与 lyName（去空格非空）。报告文件缺失时写入 InvalidRpt（{"status":"0","message":"未获取到报告文件"}）；领域名称为空时写入 totalResult（「入参校验未通过：未获取到领域名称…」）；两项都缺失则同时写入。不再校验报告份数上限与单份文件 url（允许任意数量报告文件）。任一不通过即终止后续流程（分页连续性由下游分册闸门校验）；hasCover 非必填，报告是否有封面由报告封面抽取节点自行判定。
    """
    _ = config
    _ = runtime

    report_files: List[File] = list(state.reportfiles or [])
    raw_ly_name = state.lyName
    ly_name: str = raw_ly_name.strip() if isinstance(raw_ly_name, str) else ""

    invalid_rpt: str = ""
    if not report_files:
        invalid_rpt = json.dumps(
            {"status": "0", "message": _NO_REPORT_MESSAGE}, ensure_ascii=False
        )

    total_result: str = ""
    if not ly_name:
        total_result = _NO_LY_NAME_RESULT

    if invalid_rpt or total_result:
        return InputValidateOutput(
            inputValid=False,
            InvalidRpt=invalid_rpt,
            totalResult=total_result,
        )

    return InputValidateOutput(
        inputValid=True,
        InvalidRpt="",
        totalResult="",
    )
