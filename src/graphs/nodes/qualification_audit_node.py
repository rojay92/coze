"""审核节点：资质范围审核（代码实现，基于资源库 qualif_param 机构资质范围逐项比对检测项目/参数/标准）"""
import re
import logging
from typing import Any, List, Dict, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationAuditInput, QualificationAuditOutput
from graphs.nodes._audit_utils import norm, safe_list, first_str, build_result

logger = logging.getLogger(__name__)

# 报告正文中的资质标识（CMA 资质认定 / CNAS 实验室认可）
_CMA_PATTERN: re.Pattern = re.compile(r"CMA", re.IGNORECASE)
_CNAS_PATTERN: re.Pattern = re.compile(r"CNAS", re.IGNORECASE)
_YEAR_PATTERN: re.Pattern = re.compile(r"(19|20)\d{2}")


def qualification_audit_node(state: QualificationAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualificationAuditOutput:
    """
    title: 资质范围审核
    desc: 用代码将报告/委托单中的检测项目、检测参数、领域名称与机构资质范围(qualif_param)逐项比对，CMA/CNAS级别按印章映射出的领域判定并要求标准名称与编号一致，列出超范围项
    integrations: 资源库工作流 dzm_qualification_search
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    entrust_data: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    scope_data: Dict[str, Any] = state.qualifScopeData if isinstance(state.qualifScopeData, dict) else {}
    scope_status: Dict[str, Any] = state.qualifScopeStatus if isinstance(state.qualifScopeStatus, dict) else {}

    rows: List[Dict[str, Any]] = [r for r in (scope_data.get("rows") or []) if isinstance(r, dict)]
    domains: List[str] = []
    scope_domains: Any = scope_data.get("domains")
    if isinstance(scope_domains, list):
        domains = [str(item).strip() for item in scope_domains if str(item).strip()]
    if not domains:
        legacy_domain: str = (state.lyName or "").strip() or str(scope_data.get("domain") or "").strip()
        domains = [legacy_domain] if legacy_domain else []

    # 空数据守卫：未取到资质范围时不做超范围判定，降级为跳过，避免误报"不通过"
    if not rows:
        reason: str = str(scope_status.get("message") or "未获取到机构资质范围数据，已跳过资质范围预审")
        logger.warning(f"资质范围审核跳过：{reason}")
        return QualificationAuditOutput(qualificationAudit=build_result(
            True, [], ["资质范围数据缺失，本次未做超范围判定，建议人工复核"], checks=[],
            skipped=True, status="skipped", reason=reason,
            criteria={"领域名称": _domain_label(domains), "资质记录数": 0}))

    declared_grades: List[str] = _declared_grades_from_scope(scope_data, scope_status, domains)
    items: List[str] = _collect_items(report_data, entrust_data, state.coverData)
    params: List[str] = _collect_params(report_data, entrust_data)
    standards: List[Dict[str, str]] = _collect_standards(report_data, entrust_data)

    if not items and not params:
        return QualificationAuditOutput(qualificationAudit=build_result(
            True, [], ["未能从报告/委托单中解析出检测项目与检测参数，建议补充后重新审核"], checks=[],
            status="unknown", skipped=False,
            criteria={"领域名称": _domain_label(domains), "资质记录数": len(rows),
                      "报告声明级别": declared_grades or ["未声明"]}))

    candidates: List[Dict[str, Any]] = _filter_by_domain(rows, domains)

    issues: List[str] = []
    suggestions: List[str] = []
    checks: List[Dict[str, Any]] = []

    for item in items:
        item_rows: List[Dict[str, Any]] = _match_item(candidates, item)
        item_domain: str = _first_row_domain(item_rows, domains)
        if not item_rows:
            checks.append({
                "领域名称": _domain_label(domains), "检测项目": item, "检测参数": "",
                "资质级别": "/".join(declared_grades) or "未声明", "报告标准": _join_std(standards),
                "资质标准": "", "匹配方式": "none", "结果": "超出资质范围",
                "原因": f"检测项目「{item}」未在机构资质范围(qualif_param)中检索到",
            })
            issues.append(f"检测项目「{item}」超出机构认定资质范围")
            suggestions.append(f"确认项目「{item}」是否具备资质，不具备则不得出具报告或需分包")
            continue

        check: Dict[str, Any] = {
            "领域名称": item_domain, "检测项目": item, "检测参数": "",
            "资质级别": "/".join(declared_grades) or "未声明",
            "报告标准": _join_std(standards),
            "资质标准": _join_std_from_rows(item_rows),
            "匹配方式": "exact" if any(norm(r.get("检测项目")) == norm(item) for r in item_rows) else "contains",
            "结果": "通过", "原因": "检测项目在机构资质范围内",
        }

        # ---- 检测参数比对：资质记录检测参数为空则跳过该条，继续比对下一条 ----
        param_rows: List[Dict[str, Any]] = [r for r in item_rows if str(r.get("检测参数") or "").strip()]
        unmatched_params: List[str] = []
        if params and param_rows:
            for param in params:
                if not _match_any(param_rows, "检测参数", param):
                    unmatched_params.append(param)
        elif params and not param_rows:
            check["结果"] = "待确认"
            check["原因"] = "资质记录未登记检测参数（已跳过空参数记录），参数范围需人工确认"
            checks.append(check)
            suggestions.append(f"项目「{item}」资质记录未登记检测参数，建议人工确认参数范围")
            continue

        if unmatched_params:
            check["检测参数"] = "、".join(unmatched_params)
            check["结果"] = "检测参数超范围"
            check["原因"] = f"检测参数 {'、'.join(unmatched_params)} 未在项目「{item}」资质范围内"
            issues.append(f"检测参数 {'、'.join(unmatched_params)} 超出机构认定资质范围（项目：{item}）")
            suggestions.append(f"确认参数 {'、'.join(unmatched_params)} 是否具备资质，不具备则不得出具该参数数据")
            checks.append(check)
            continue
        if params:
            check["检测参数"] = "、".join(params)

        # ---- 级别比对：报告正文声明的 CMA/CNAS 必须都有对应资质 ----
        row_grades: List[str] = _collect_row_grades(item_rows)
        missing_grades: List[str] = [g for g in declared_grades if g not in row_grades]
        if missing_grades:
            check["结果"] = "无对应级别资质"
            check["原因"] = f"报告正文标注 {'、'.join(declared_grades)}，但资质记录中未检索到 {'、'.join(missing_grades)} 级别"
            issues.append(f"机构不具备 {'、'.join(missing_grades)} 级别资质（项目：{item}），不得使用该级别标识")
            suggestions.append(f"核实 {'、'.join(missing_grades)} 资质证书范围，或移除报告中对应级别标识")
            checks.append(check)
            continue

        # ---- CMA/CNAS 参数级：标准名称与标准编号需一致 ----
        grade_rows: List[Dict[str, Any]] = _rows_with_grades(item_rows, declared_grades)
        std_level_rows: List[Dict[str, Any]] = [r for r in grade_rows if str(r.get("标准编号") or "").strip()]
        if standards and std_level_rows:
            mismatched: List[str] = []
            for std in standards:
                if not _match_standard(std_level_rows, std):
                    mismatched.append(std.get("raw") or std.get("编号") or "")
            if mismatched:
                result_text: str = "标准不在资质范围" if declared_grades else "待确认"
                check["结果"] = result_text
                check["原因"] = f"报告检测依据 {'、'.join([m for m in mismatched if m])} 与资质记录登记标准不一致"
                if declared_grades:
                    issues.append(f"检测依据标准不在机构 {'、'.join(declared_grades)} 资质范围内（项目：{item}）")
                    suggestions.append("核实该标准是否在资质证书附表内，或改用已取得资质的标准")
                else:
                    suggestions.append(f"报告未标注 CMA/CNAS 级别，标准差异建议人工复核（项目：{item}）")
                checks.append(check)
                continue

        if not declared_grades:
            check["原因"] = "检测项目/参数在资质范围内（报告正文未标注 CMA/CNAS 级别，按任一级别判定）"
        checks.append(check)

    # ---- 仅有检测参数、无检测项目时的兜底比对 ----
    if not items and params:
        for param in params:
            if not _match_any(candidates, "检测参数", param):
                checks.append({"领域名称": _domain_label(domains), "检测项目": "", "检测参数": param,
                               "资质级别": "/".join(declared_grades) or "未声明", "报告标准": _join_std(standards),
                               "资质标准": "", "匹配方式": "none", "结果": "检测参数超范围",
                               "原因": f"检测参数「{param}」未在机构资质范围(qualif_param)中检索到"})
                issues.append(f"检测参数「{param}」超出机构认定资质范围")
                suggestions.append(f"确认参数「{param}」是否具备资质")
            else:
                checks.append({"领域名称": _domain_label(domains), "检测项目": "", "检测参数": param,
                               "资质级别": "/".join(declared_grades) or "未声明", "报告标准": _join_std(standards),
                               "资质标准": "", "匹配方式": "contains", "结果": "通过", "原因": "检测参数在资质范围内"})

    passed: bool = len(issues) == 0
    return QualificationAuditOutput(qualificationAudit=build_result(
        passed, issues, suggestions, checks=checks, status="passed" if passed else "failed",
        skipped=False,
        criteria={"领域名称": _domain_label(domains), "资质记录数": len(rows),
                  "报告声明级别": declared_grades or ["未声明"],
                  "检测项目数": len(items), "检测参数数": len(params),
                  "检测依据数": len(standards)}))


def _declared_grades_from_scope(scope_data: Dict[str, Any], scope_status: Dict[str, Any], domains: List[str]) -> List[str]:
    """从印章映射出的领域（CMA资质认定 / CNAS实验室）识别报告声称的资质级别（CMA / CNAS）"""
    texts: List[str] = [str(item) for item in domains if str(item).strip()]
    for source in (scope_data.get("domains"), scope_status.get("domains")):
        if isinstance(source, list):
            texts.extend([str(item) for item in source if str(item).strip()])
    domain_source: Any = scope_data.get("domainSource")
    if isinstance(domain_source, dict):
        texts.extend([str(key) for key in domain_source.keys() if str(key).strip()])
    blob: str = " ".join(texts).upper()
    if not blob.strip():
        return []
    grades: List[str] = []
    if _CMA_PATTERN.search(blob):
        grades.append("CMA")
    if _CNAS_PATTERN.search(blob):
        grades.append("CNAS")
    return grades


def _to_text_list(value: Any) -> List[str]:
    """把 str / list 统一成去空字符串列表（支持逗号、顿号、分号分隔）"""
    out: List[str] = []
    for item in safe_list(value):
        if item is None:
            continue
        text: str = str(item).strip()
        if not text:
            continue
        parts: List[str] = re.split(r"[、,，;；\n]+", text)
        for part in parts:
            sub: str = part.strip()
            if sub and sub not in out:
                out.append(sub)
    return out


def _collect_items(report_data: Dict[str, Any], entrust_data: Dict[str, Any], cover_data: Any = None) -> List[str]:
    """收集检测项目：报告 + 封面 + 委托单"""
    items: List[str] = []
    cover_dict: Dict[str, Any] = cover_data if isinstance(cover_data, dict) else {}
    if not cover_dict:
        nested: Any = report_data.get("coverData")
        cover_dict = nested if isinstance(nested, dict) else {}
    sources: List[Any] = [
        report_data.get("archivesName"),
        cover_dict.get("archivesName"),
        report_data.get("testItems"),
        entrust_data.get("archivesName"),
        entrust_data.get("testItems"),
        entrust_data.get("projectName"),
    ]
    for src in sources:
        for text in _to_text_list(src):
            if text not in items:
                items.append(text)
    return items


def _collect_params(report_data: Dict[str, Any], entrust_data: Dict[str, Any]) -> List[str]:
    """收集检测参数：报告 + 委托单（LIMS 为主来源）"""
    params: List[str] = []
    sources: List[Any] = [
        entrust_data.get("testParams"),
        report_data.get("testParams"),
        entrust_data.get("params"),
        report_data.get("params"),
        entrust_data.get("checkItems"),
    ]
    for src in sources:
        for text in _to_text_list(src):
            if text not in params:
                params.append(text)
    return params


def _parse_standard(raw: str) -> Dict[str, str]:
    """解析检测依据字符串，拆出标准编号与标准名称"""
    text: str = str(raw).strip()
    result: Dict[str, str] = {"raw": text, "编号": "", "名称": ""}
    if not text:
        return result
    match: Optional[re.Match] = re.search(
        r"[A-Za-z]{1,6}\s*/?\s*[A-Za-z]{0,4}\s*\d+(?:[.\-]\d+)*\s*[-—－]\s*\d{2,4}",
        text,
    )
    if match:
        result["编号"] = match.group(0).strip()
        remain: str = (text[: match.start()] + " " + text[match.end():]).strip()
        result["名称"] = re.sub(r"^[《（(：:\s、,，]+|[》）；;)\s]+$", "", remain)
    else:
        result["名称"] = text
    return result


def _collect_standards(report_data: Dict[str, Any], entrust_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """收集检测依据标准（报告 + 委托单）"""
    raws: List[str] = []
    for src in (report_data.get("detectionStandards"), entrust_data.get("detectionStandards")):
        for text in _to_text_list(src):
            if text not in raws:
                raws.append(text)
    return [_parse_standard(raw) for raw in raws]


def _contains(a: Any, b: Any) -> bool:
    """归一化后双向包含判断"""
    na: str = norm(a)
    nb: str = norm(b)
    if not na or not nb:
        return False
    return na == nb or na in nb or nb in na


def _domain_label(domains: List[str]) -> str:
    """领域列表转展示文本"""
    return "、".join([str(d).strip() for d in (domains or []) if str(d).strip()])


def _first_row_domain(rows: List[Dict[str, Any]], domains: List[str]) -> str:
    """取匹配记录中的领域名称；记录未带领域时回退到查询领域"""
    for row in rows or []:
        value: str = str(row.get("领域名称") or "").strip()
        if value:
            return value
    return str(domains[0]).strip() if domains else ""


def _filter_by_domain(rows: List[Dict[str, Any]], domains: List[str]) -> List[Dict[str, Any]]:
    """按领域列表过滤资质记录（任一领域命中）；领域字段缺失或过滤后为空时回退为全部记录"""
    targets: List[str] = [str(d).strip() for d in (domains or []) if str(d).strip()]
    if not targets:
        return rows
    with_domain: List[Dict[str, Any]] = [r for r in rows if str(r.get("领域名称") or "").strip()]
    if not with_domain:
        return rows
    matched: List[Dict[str, Any]] = [
        r for r in with_domain
        if any(_contains(r.get("领域名称"), target) for target in targets)
    ]
    return matched if matched else rows


def _match_item(rows: List[Dict[str, Any]], item: str) -> List[Dict[str, Any]]:
    """检测项目匹配：精确 → 双向包含 → 关键词全覆盖"""
    target: str = norm(item)
    if not target:
        return []
    exact: List[Dict[str, Any]] = [r for r in rows if norm(r.get("检测项目")) == target]
    if exact:
        return exact
    partial: List[Dict[str, Any]] = [r for r in rows if _contains(r.get("检测项目"), item)]
    if partial:
        return partial
    tokens: List[str] = [t for t in re.split(r"[\s、,，/（）()\-]+", str(item)) if len(t) >= 2]
    if len(tokens) >= 2:
        covered: List[Dict[str, Any]] = []
        for row in rows:
            row_text: str = norm(row.get("检测项目"))
            if row_text and all(norm(t) in row_text for t in tokens):
                covered.append(row)
        if covered:
            return covered
    return []


def _match_any(rows: List[Dict[str, Any]], field: str, value: str) -> bool:
    """在指定字段上做包含匹配"""
    for row in rows:
        if _contains(row.get(field), value):
            return True
    return False


def _split_grades(value: Any) -> List[str]:
    """拆解资质级别字段，返回 CMA / CNAS 列表"""
    text: str = str(value or "").upper()
    grades: List[str] = []
    if "CMA" in text:
        grades.append("CMA")
    if "CNAS" in text:
        grades.append("CNAS")
    return grades


def _collect_row_grades(rows: List[Dict[str, Any]]) -> List[str]:
    """收集资质记录中出现的级别"""
    grades: List[str] = []
    for row in rows:
        for grade in _split_grades(row.get("资质级别")):
            if grade not in grades:
                grades.append(grade)
        for grade in _split_grades(row.get("限制范围")):
            if grade not in grades:
                grades.append(grade)
    return grades


def _rows_with_grades(rows: List[Dict[str, Any]], declared: List[str]) -> List[Dict[str, Any]]:
    """筛选包含报告声明级别的资质记录；声明级别为空或记录未标注级别时回退全部记录"""
    if not declared:
        return rows
    matched: List[Dict[str, Any]] = [r for r in rows if set(_split_grades(r.get("资质级别"))) & set(declared)]
    if matched:
        return matched
    unlabeled: List[Dict[str, Any]] = [r for r in rows if not _split_grades(r.get("资质级别"))]
    return unlabeled if unlabeled else rows


def _strip_year(code: str) -> str:
    """去标准编号中的年代号，便于跨版本比对"""
    return _YEAR_PATTERN.sub("", code)


def _std_no_equal(a: Any, b: Any) -> bool:
    """标准编号比对：归一化后相等或前缀包含（兼容年代号差异）"""
    na: str = norm(a)
    nb: str = norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if na in nb or nb in na:
        return True
    sa: str = _strip_year(na)
    sb: str = _strip_year(nb)
    if sa and sb and (sa == sb or sa in sb or sb in sa):
        return True
    return False


def _match_standard(rows: List[Dict[str, Any]], std: Dict[str, str]) -> bool:
    """标准一致性：优先按编号比对，其次按名称比对"""
    std_no: str = str(std.get("编号") or "").strip()
    std_name: str = str(std.get("名称") or "").strip()
    if std_no:
        for row in rows:
            if _std_no_equal(row.get("标准编号"), std_no):
                return True
    if std_name:
        for row in rows:
            if _contains(row.get("标准名称"), std_name):
                return True
    return False


def _join_std(standards: List[Dict[str, str]]) -> str:
    """拼接报告检测依据展示文本"""
    parts: List[str] = []
    for std in standards:
        text: str = str(std.get("raw") or "").strip()
        if text and text not in parts:
            parts.append(text)
    return "；".join(parts)


def _join_std_from_rows(rows: List[Dict[str, Any]]) -> str:
    """拼接资质记录中的标准展示文本"""
    parts: List[str] = []
    for row in rows:
        no: str = str(row.get("标准编号") or "").strip()
        name: str = str(row.get("标准名称") or "").strip()
        text: str = " ".join([x for x in (no, name) if x]).strip()
        if text and text not in parts:
            parts.append(text)
        if len(parts) >= 5:
            break
    return "；".join(parts)
