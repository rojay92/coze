"""审核节点：文件完整性审核（委托单/原始记录是否缺失）"""
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CompletenessAuditInput, CompletenessAuditOutput
from graphs.nodes._audit_utils import build_result

logger = logging.getLogger(__name__)


def _has_content(value: Any) -> bool:
    """判断结构化数据中是否存在有效内容（递归，忽略空值/空容器）"""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set)):
        return any(_has_content(item) for item in value)
    if isinstance(value, dict):
        return any(_has_content(v) for v in value.values())
    return True


def completeness_audit_node(state: CompletenessAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CompletenessAuditOutput:
    """
    title: 文件完整性审核
    desc: 检查委托单、原始记录是否缺失，缺失项作为文件不完整问题反馈
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    entrust_present = _has_content(state.entrustData)
    record_present = bool(state.originTexts) and any(t and t.strip() for t in state.originTexts)

    entrust_status = "已上传" if entrust_present else "未上传"
    record_status = "已上传" if record_present else "未上传"

    issues: list = []
    suggestions: list = []
    checks: list = []

    checks.append({"文件": "委托单", "状态": entrust_status, "detail": "委托单已上传" if entrust_present else "未识别到委托单，无法完成委托单交叉比对"})
    checks.append({"文件": "原始记录", "状态": record_status, "detail": "原始记录已上传" if record_present else "未识别到原始记录，无法完成原始记录三方交叉比对"})

    if not entrust_present:
        issues.append("委托单缺失，无法进行委托单一致性审核")
        suggestions.append("补充提交委托单资料")
    if not record_present:
        issues.append("原始记录缺失，无法进行原始记录一致性审核")
        suggestions.append("补充提交原始记录资料")

    return CompletenessAuditOutput(completenessResult=build_result(len(issues) == 0, issues, suggestions, checks=checks))