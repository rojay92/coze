"""入参校验节点：校验 lyName 必填并终止流程，同时为缺失的 reportfiles / entrustfiles 写入有效性标记（不终止）；并解析本次请求实际生效的 LIMS 环境"""
import json
import logging
from typing import List, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InputValidateInput, InputValidateOutput
from graphs.nodes._coze_workflows import resolve_lims_env
from utils.file.file import File

logger = logging.getLogger(__name__)

# 报告文件为空时的有效性标记文案（status 语义与 format_audit 的 InvalidRpt 保持一致：1=未获取到文件）
_NO_REPORT_MESSAGE: str = "未获取到报告文件"
# 委托单文件为空时的有效性标记文案（按需求指定：status=0，message=未获取到委托单）
_NO_ENTRUST_MESSAGE: str = "未获取到委托单"
# 领域名称为空时的总述文案（带「入参校验未通过」前缀，避免被当成审核结论）
_NO_LY_NAME_RESULT: str = "入参校验未通过：未获取到领域名称（lyName 为空），已终止工作流，未进入审核流程"


def _has_usable_file(file_item: Optional[File]) -> bool:
    """判断单文件入参是否可用：非 None 且 url 去空格非空"""
    if file_item is None:
        return False
    raw_url = file_item.url
    url_text: str = raw_url.strip() if isinstance(raw_url, str) else ""
    return bool(url_text)


def input_validate_node(state: InputValidateInput, config: RunnableConfig, runtime: Runtime[Context]) -> InputValidateOutput:
    """
    title: 入参校验
    desc: 只校验一项必填：lyName（去空格非空），为空时写入 totalResult（「入参校验未通过：未获取到领域名称…」）并终止流程。reportfiles 缺失时写入 InvalidRpt（{"status":"1","message":"未获取到报告文件"}，status 取值：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）但**不终止**，继续进入抽取链路，下游按「只做原始记录日期逻辑审核 + 温湿度逻辑审核 + 原始记录内容格式审核」执行，其余审核维度跳过。entrustfiles 为必传单文件，缺失（未传或 url 为空）时写入 InvalidEntrust（{"status":"0","message":"未获取到委托单"}）同样**不终止**，标记由下游委托单获取节点沿用。报告是否有封面由报告封面抽取节点自行判定。同时按「入参 limsEnv > 环境变量 LIMS_ENV > assets/runtime_env.json > prod」解析本次请求实际生效的 LIMS 环境并写入 limsEnvResolved，供全部 LIMS 取数节点与工作流输出共用。
    """
    _ = config
    _ = runtime

    # 解析本次请求实际生效的 LIMS 环境（入参为空时完全回退环境变量链路，行为与改造前一致）
    lims_env_resolved: str = resolve_lims_env(env_override=state.limsEnv)
    logger.info(
        "LIMS 环境解析: 入参 limsEnv=%r -> 生效环境=%s",
        state.limsEnv,
        lims_env_resolved,
    )

    report_files: List[File] = list(state.reportfiles or [])
    raw_ly_name = state.lyName
    ly_name: str = raw_ly_name.strip() if isinstance(raw_ly_name, str) else ""

    invalid_rpt: str = ""
    if not report_files:
        invalid_rpt = json.dumps(
            {"status": "1", "message": _NO_REPORT_MESSAGE}, ensure_ascii=False
        )

    invalid_entrust: str = ""
    if not _has_usable_file(state.entrustfiles):
        invalid_entrust = json.dumps(
            {"status": "0", "message": _NO_ENTRUST_MESSAGE}, ensure_ascii=False
        )

    total_result: str = ""
    if not ly_name:
        total_result = _NO_LY_NAME_RESULT

    if not ly_name:
        return InputValidateOutput(
            inputValid=False,
            InvalidRpt=invalid_rpt,
            InvalidEntrust=invalid_entrust,
            totalResult=total_result,
            limsEnvResolved=lims_env_resolved,
        )

    return InputValidateOutput(
        inputValid=True,
        InvalidRpt=invalid_rpt,
        InvalidEntrust=invalid_entrust,
        totalResult="",
        limsEnvResolved=lims_env_resolved,
    )
