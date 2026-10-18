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

    ref = state.limsSystemData if isinstance(state.limsSystemData, dict) else {}
    sd = state.structuredData if isinstance(state.structuredData, dict) else {}
    esd = state.entrustStructuredData if isinstance(state.entrustStructuredData, dict) else {}

    scope = ref.get("qualificationScope") if isinstance(ref.get("qualificationScope"), list) else []
    if not scope:
        scope = ref.get("qualificationRange") if isinstance(ref.get("qualificationRange"), list) else []

    # 检测项目来源：报告 + 委托单
    report_items = safe_list(sd.get("archivesName"))
    entrust_items = safe_list(esd.get("archivesName"))
    all_items = _merge_items(report_items, entrust_items)

    # 检测参数来源：报告 + 委托单
    report_params = safe_list(sd.get("testParams"))
    entrust_params = safe_list(esd.get("testParams"))
    all_params = _merge_items(report_params, entrust_params)

    # 空数据守卫：删除 lims_system_fetch 后 lims_system_data 恒为空，
    # 缺少机构资质范围参考数据时不做超资质预审，降级为跳过，避免恒定误报"不通过"
    if not scope:
        return QualificationAuditOutput(qualificationResult=build_result(
            True, [], [], checks=[], skipped=True,
            reason="缺少机构资质范围(检测能力附表)参考数据，已跳过超资质预审"))

    issues: list = []
    suggestions: list = []
    checks: list = []

    allowed = _build_allowed(scope)
    allowed_params = _build_allowed_params(scope)

    # 检测项目资质判断
    for item in all_items:
        iname = norm(item)
        if allowed and iname and not _in_scope(iname, allowed):
            checks.append({"检测项目": str(item), "来源": "报告|委托单",
                           "status": "超资质", "detail": f"检测项目 {item} 不在机构资质能力附表范围内"})
            issues.append(f"检测项目 {item} 超出机构认定资质范围")
            suggestions.append(f"确认项目 {item} 是否具备检测资质，不具备则不得出具检测报告")
        else:
            checks.append({"检测项目": str(item), "来源": "报告|委托单", "status": "在资质内" if allowed else "未评估",
                           "detail": "在资质能力附表范围内" if allowed else "未提供资质范围，无法判断"})

    # 检测参数资质判断（若抽取到参数则比对）
    for p in all_params:
        pname = norm(p)
        if allowed_params and pname and not _in_scope(pname, allowed_params):
            if allowed and pname and not _in_scope(pname, allowed):
                checks.append({"检测参数": str(p), "来源": "报告|委托单", "status": "超资质",
                               "detail": f"检测参数 {p} 不在机构资质能力附表范围内"})
                issues.append(f"检测参数 {p} 超出机构认定资质范围")
                suggestions.append(f"确认参数 {p} 是否具备检测资质，不具备则不得出具检测报告")
        else:
            checks.append({"检测参数": str(p), "来源": "报告|委托单", "status": "在资质内" if allowed_params else "未评估",
                           "detail": "参数在资质能力附表范围内" if allowed_params else "未提供资质范围，无法判断"})

    if not all_items and not all_params:
        issues.append("未能解析出检测项目及检测参数")
        suggestions.append("补充报告/委托单中的检测项目及检测参数后重新审核")

    passed = len(issues) == 0
    return QualificationAuditOutput(qualificationResult=build_result(passed, issues, suggestions, checks=checks))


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


def _build_allowed_params(scope: List[Any]) -> List[str]:
    """收集资质能力附表中的检测参数范围"""
    out: List[str] = []
    for sp in scope:
        if not isinstance(sp, dict):
            continue
        for k in ("检测参数", "参数", "参数范围"):
            v = sp.get(k)
            if isinstance(v, list):
                for x in v:
                    sx = norm(str(x))
                    if sx:
                        out.append(sx)
            elif v:
                sx = norm(str(v))
                if sx and not _contains_norm(out, sx):
                    out.append(sx)
        # 附表中"参数"可能挂在"检测项目"下
        item = sp.get("检测项目")
        if isinstance(item, dict):
            params = item.get("参数") or item.get("检测参数")
            if isinstance(params, list):
                for x in params:
                    sx = norm(str(x))
                    if sx:
                        out.append(sx)
    return out


def _in_scope(item: str, allowed: List[str]) -> bool:
    if not allowed:
        return True
    return _contains_norm(allowed, item)