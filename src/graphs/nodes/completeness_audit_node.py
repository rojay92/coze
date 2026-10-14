"""审核节点：文件完整性审核（委托单/原始记录是否缺失）"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CompletenessAuditInput, CompletenessAuditOutput
from graphs.nodes._audit_utils import build_result

logger = logging.getLogger(__name__)


def completeness_audit_node(state: CompletenessAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CompletenessAuditOutput:
    """
    title: 文件完整性审核
    desc: 检查委托单、原始记录是否缺失，缺失项作为文件不完整问题反馈
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    uc = state.upload_check if isinstance(state.upload_check, dict) else {}
    items = uc.get("items") if isinstance(uc.get("items"), list) else []
    status_map: dict = {}
    for it in items:
        if isinstance(it, dict):
            status_map[str(it.get("item", ""))] = str(it.get("status", ""))

    issues: list = []
    suggestions: list = []
    checks: list = []

    entrust_status = status_map.get("委托单", "未上传")
    record_status = status_map.get("原始记录", "未上传")

    checks.append({"文件": "委托单", "状态": entrust_status, "detail": "委托单已上传" if "已" in entrust_status else "未识别到委托单，无法完成委托单交叉比对"})
    checks.append({"文件": "原始记录", "状态": record_status, "detail": "原始记录已上传" if "已" in record_status else "未识别到原始记录，无法完成原始记录三方交叉比对"})

    if "未" in entrust_status or "空" in entrust_status:
        issues.append("委托单缺失，无法进行委托单一致性审核")
        suggestions.append("补充提交委托单资料")
    if "未" in record_status or "空" in record_status:
        issues.append("原始记录缺失，无法进行原始记录一致性审核")
        suggestions.append("补充提交原始记录资料")

    return CompletenessAuditOutput(completeness_result=build_result(len(issues) == 0, issues, suggestions, checks=checks))