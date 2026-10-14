"""审核节点：资质范围预审（代码实现，基于 LIMS 机构资质能力附表对检测项目超资质预审）"""
import logging
from typing import Any, List, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationAuditInput, QualificationAuditOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result, safe_list

logger = logging.getLogger(__name__)


def qualification_audit_node(state: QualificationAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationAuditOutput:
    """
    title: 资质范围预审
    desc: 基于LIMS机构资质范围(检测能力附表)，用代码比对报告/委托单中的检测项目是否超出机构认定资质范围
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    ref = load_json(state.reference_data)
    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    csd = state.commission_structured_data if isinstance(state.commission_structured_data, dict) else {}

    scope = ref.get("机构资质范围检测能力附表") if isinstance(ref.get("机构资质范围检测能力附表"), list) else []
    if not scope:
        scope = ref.get("资质范围") if isinstance(ref.get("资质范围"), list) else []

    # 检测项目来源：报告 + 委托单
    report_items = safe_list(sd.get("检测项目"))
    commission_items = safe_list(csd.get("检测项目"))
    all_items = _merge_items(report_items, commission_items)

    issues: list = []
    suggestions: list = []
    checks: list = []

    if not scope:
        issues.append("参考数据未提供机构资质范围(检测能力附表)，无法进行超资质预审")
        suggestions.append("补充机构资质范围检测能力附表后重新审核")

    allowed = _build_allowed(scope)

    for item in all_items:
        iname = norm(item)
        if allowed and iname and not _in_scope(iname, allowed):
            checks.append({"检测项目": str(item), "state": "报告|委托" if item in [str(x) for x in report_items] and item in [str(x) for x in commission_items] else ("" if item in [str(x) for x in report_items] else ""),
                           "status": "超资质", "detail": f"检测项目 {item} 不在机构资质能力附表范围内"})
            issues.append(f"检测项目 {item} 超出机构认定资质范围")
            suggestions.append(f"确认项目 {item} 是否具备检测资质，不具备则不得出具检测报告")
        else:
            checks.append({"检测项目": str(item), "status": "在资质内" if allowed else "未评估",
                           "detail": "在资质能力附表范围内" if allowed else "未提供资质范围，无法判断"})

    if not all_items:
        issues.append("未能解析出检测项目")
        suggestions.append("补充报告/委托单中的检测项目后重新审核")

    passed = len(issues) == 0
    return QualificationAuditOutput(qualification_result=build_result(passed, issues, suggestions, checks=checks))


def _merge_items(a: List[Any], b: List[Any]) -> List[str]:
    out: List[str] = []
    for x in list(a) + list(b):
        sx = str(x).strip()
        if sx and sx not in out:
            out.append(sx)
    return out


def _build_allowed(scope: List[Any]) -> List[str]:
    allowed: List[str] = []
    for sp in scope:
        if not isinstance(sp, dict):
            continue
        for k in ("检测项目", "项目名称", "项目", "参数", "检测能力"):
            v = sp.get(k)
            if isinstance(v, list):
                for x in v:
                    sx = norm(str(x))
                    if sx:
                        allowed.append(sx)
            elif v:
                sx = norm(str(v))
                if sx and not _contains_norm(allowed, sx):
                    allowed.append(sx)
        # 若整个条目是一段描述
        name = first_str(sp.get("名称"), sp.get("检测项目"))
        if name and not _contains_norm(allowed, norm(name)):
            allowed.append(norm(name))
    return allowed


def _contains_norm(lst: List[str], s: str) -> bool:
    for x in lst:
        if s in x or x in s:
            return True
    return False


def _in_scope(item: str, allowed: List[str]) -> bool:
    if not allowed:
        return True
    return _contains_norm(allowed, item)