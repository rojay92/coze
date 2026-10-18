"""审核节点：标准规范审核（代码实现，基于 LIMS 标准状态与报告检测依据比对）"""
import logging
import re
from typing import Any, List, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StandardAuditInput, StandardAuditOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result, safe_list

logger = logging.getLogger(__name__)


def standard_audit_node(state: StandardAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> StandardAuditOutput:
    """
    title: 标准规范审核
    desc: 基于LIMS标准规范状态及替代关系，用代码核对报告检测依据是否存在废止、版本已更新或超范围适用
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    ref = state.limsStandardData if isinstance(state.limsStandardData, dict) else {}
    sd = state.structuredData if isinstance(state.structuredData, dict) else {}
    standards_ref = ref.get("standards") if isinstance(ref.get("standards"), list) else []
    scope_ref = ref.get("qualificationScope") if isinstance(ref.get("qualificationScope"), list) else []

    basis = safe_list(sd.get("detectionStandards"))
    if not basis:
        # 退化：尝试从报告中解析标准编号
        basis = _extract_standards(state.reportText)

    issues: list = []
    suggestions: list = []
    checks: list = []

    if not basis:
        issues.append("报告未解析出检测依据标准")
        suggestions.append("补充报告的检测依据标准后重新审核")

    for b in basis:
        bnorm = norm(b)
        check = {"standard": str(b), "status": "现行", "detail": "未在LIMS标准列表中找到该标准，按现行处理"}
        matched = _find_standard(standards_ref, b)
        if matched:
            status = norm(first_str(matched.get("状态")))
            replacement = first_str(matched.get("替代"))
            if status == "已废止":
                check = {"standard": str(b), "status": "已废止",
                         "detail": f"报告使用的 {b} 已废止" + (f"，应改用 {replacement}" if replacement else "")}
                issues.append(f"检测依据 {b} 已废止" + (f"，应改用 {replacement}" if replacement else ""))
                suggestions.append(f"将检测依据中的 {b} 替换为现行标准 {replacement}" if replacement
                                   else f"核实 {b} 的现行标准")
            elif status and ("更新" in status or "新版" in status or "替代" in status or "作废" in status):
                check = {"standard": str(b), "status": "已更新",
                         "detail": f"标准 {b} 已有新版/替代版本" + (f"：{replacement}" if replacement else "")}
                issues.append(f"标准 {b} 已有更新版本" + (f"：{replacement}" if replacement else ""))
                suggestions.append(f"更新检测依据为 {replacement}" if replacement else f"核实 {b} 最新版本")
            else:
                check["detail"] = f"标准 {b} 为现行有效版本"
        checks.append(check)

    # 资质范围内的标准核对：检测依据是否在能力附表适用标准内
    allowed_std = set()
    for sp in scope_ref:
        if not isinstance(sp, dict):
            continue
        for k in ("适用标准", "标准", "标准编号"):
            v = sp.get(k)
            if v:
                if isinstance(v, list):
                    allowed_std.update([norm(str(x)) for x in v])
                else:
                    allowed_std.add(norm(str(v)))
    for b in basis:
        bnorm = norm(b)
        if allowed_std and bnorm and not any(bnorm in s or s in bnorm for s in allowed_std):
            issues.append(f"检测依据 {b} 不在机构资质能力附表适用标准范围内")
            suggestions.append(f"确认机构是否具备 {b} 对应的检测能力资质")
            checks.append({"standard": str(b), "status": "超资质", "detail": f"标准 {b} 不在能力附表范围内"})

    passed = len(issues) == 0
    return StandardAuditOutput(standardResult=build_result(passed, issues, suggestions, checks=checks))


def _find_standard(ref_list: List[Any], name: str) -> Dict[str, Any]:
    bnorm = norm(name)
    if not bnorm:
        return {}
    for st in ref_list:
        if not isinstance(st, dict):
            continue
        for k in ("编号", "名称", "标准编号"):
            v = st.get(k)
            if v and (bnorm in norm(str(v)) or norm(str(v)) in bnorm):
                return st
    return {}


def _extract_standards(text: str) -> List[str]:
    """从文本中提取标准编号（GB/T/GB/JGJ等 + 数字)"""
    if not text:
        return []
    pat = r"[A-Z]{1,5}(?:/[A-Z]{1,5})?\s*\d+(?:\.\d+)?[－\-—]?\d*"
    found: List[str] = []
    for m in re.finditer(pat, text):
        s = str(m.group(0)).strip()
        if s and s not in found:
            found.append(s)
    return found