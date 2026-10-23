"""审核节点：资质范围审核（按领域逐参数核对资质范围 / 等级 / 检测依据 / 有效期）"""
import re
import logging
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationAuditInput, QualificationAuditOutput
from graphs.nodes._audit_utils import norm, safe_list, first_str, build_result

logger = logging.getLogger(__name__)

_GROUP_CMA = "cma"
_GROUP_CNAS = "cnas"
_GROUP_HIGHWAY = "highway"
_GROUP_WATERWAY = "waterway"
_GROUP_CONSTRUCTION = "construction"
_GROUP_HYDRAULIC = "hydraulic"
_GROUP_OTHER = "other"

_UNAPPLIED_PREFIXES: Tuple[str, ...] = ("未获取", "未在")
_TEST_DATE_KEYS: Tuple[str, ...] = ("testDate", "检测日期", "试验日期", "test_date")
_ISSUE_DATE_KEYS: Tuple[str, ...] = ("issueDate", "签发日期", "报告日期", "reportDate", "批准日期", "发放日期")

_REMARK_PATTERN = re.compile(r"资质外|不在资质范围|超出(?:认定)?资质范围|非资质范围|未在资质范围|不具备资质|无资质")
_DATE_PATTERN = re.compile(r"(?:19|20)\d{2}\D{0,3}\d{1,2}\D{0,3}\d{1,2}")
_SPLIT_PATTERN = re.compile(r"[、,，;；|\n\r\t]+")
_PARAM_SPLIT_PATTERN = re.compile(r"[、,，;；/|\n\r\t]+")
_STD_PATTERN = re.compile(r"[A-Z]{2,6}(?:/T)?\s*\d+(?:[-—.]\d+)*(?::\d{4})?", re.IGNORECASE)
_MISSING_PARAM_FLAG = "未在资质范围中检索到"


def qualification_audit_node(
    state: QualificationAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> QualificationAuditOutput:
    """
    title: 资质范围审核
    desc: 按印章映射出的领域逐参数核对：参数是否在资质范围、资质等级是否为未申请（未获取/未在）、检测依据是否一致（CMA/CNAS）、资质有效期（检测日期≥开始日期、签发日期≤结束日期）；公路/水运支持「报告备注声明资质外+CMA有该参数」豁免；建设/水利对范围内参数提醒复核领域专用章
    integrations: 资源库工作流 dzm_qualification_search、dzm_lyName_mapping
    """
    _ = config
    _ = runtime

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    entrust_data: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    origin_data: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    cover_data: Dict[str, Any] = state.coverData if isinstance(state.coverData, dict) else {}
    scope_data: Dict[str, Any] = state.qualifScopeData if isinstance(state.qualifScopeData, dict) else {}
    scope_status: Dict[str, Any] = state.qualifScopeStatus if isinstance(state.qualifScopeStatus, dict) else {}

    domain_rows: Dict[str, List[Dict[str, Any]]] = _domain_rows(scope_data)
    domains: List[str] = _resolve_domains(scope_data, domain_rows, state.lyName)

    if not domain_rows:
        reason: str = first_str(scope_status.get("message")) or "未获取到机构资质范围数据"
        logger.warning(f"资质范围审核跳过：{reason}")
        return QualificationAuditOutput(qualificationAudit=build_result(
            True, [], ["资质范围数据缺失，本次未做超资质判定，建议人工复核"],
            checks=[], reminders=[], status="跳过", skipped=True,
            criteria={"涉及领域": domains, "资质记录数": 0},
            overall_summary="未获取到资质范围数据，已跳过超资质判定"))

    params: List[str] = _collect_params(report_data, entrust_data, origin_data)
    if not params:
        return QualificationAuditOutput(qualificationAudit=build_result(
            True, [], ["报告与原始记录均未抽取到检测参数，建议人工复核资质范围"],
            checks=[], reminders=[], status="待确认", skipped=False,
            criteria={"涉及领域": domains},
            overall_summary="未识别到检测参数，无法开展资质范围审核"))

    standards: List[Dict[str, str]] = _collect_standards(report_data, origin_data)
    test_date: Optional[date] = _pick_date([report_data, origin_data], _TEST_DATE_KEYS)
    issue_date: Optional[date] = _pick_date([report_data, cover_data], _ISSUE_DATE_KEYS)
    remarks: str = _collect_text(report_data, ("remarks", "备注", "remark", "note"))

    checks: List[Dict[str, Any]] = []
    issues: List[str] = []
    suggestions: List[str] = []
    reminders: List[str] = []

    cma_rows: List[Dict[str, Any]] = []
    for domain_name in domains:
        if _group_of(domain_name) in (_GROUP_CMA, _GROUP_CNAS):
            cma_rows.extend(_rows_of(domain_rows, domain_name))

    for domain_name in domains:
        rows: List[Dict[str, Any]] = _rows_of(domain_rows, domain_name)
        group: str = _group_of(domain_name)
        if not rows:
            issues.append(f"{domain_name}：未检索到该领域的资质记录")
            suggestions.append(f"确认{domain_name}资质数据是否完整")
            continue
        if group in (_GROUP_CMA, _GROUP_CNAS):
            _audit_strict(domain_name, rows, params, standards, test_date, issue_date, True,
                          checks, issues, suggestions)
        elif group in (_GROUP_HIGHWAY, _GROUP_WATERWAY):
            _audit_road(domain_name, rows, params, cma_rows, remarks, test_date, issue_date,
                        checks, issues, suggestions)
        elif group in (_GROUP_CONSTRUCTION, _GROUP_HYDRAULIC):
            _audit_build(domain_name, rows, params, test_date, issue_date,
                         checks, issues, suggestions, reminders)
        else:
            _audit_strict(domain_name, rows, params, standards, test_date, issue_date, False,
                          checks, issues, suggestions)

    issues = list(dict.fromkeys([item for item in issues if item]))
    suggestions = list(dict.fromkeys([item for item in suggestions if item]))
    reminders = list(dict.fromkeys([item for item in reminders if item]))

    passed: bool = len(issues) == 0
    pending: bool = any(bool(check.get("无法判定")) for check in checks)
    status: str = "不通过" if not passed else ("待确认" if pending else "通过")
    overall: str = _overall_summary(params, domains, checks, issues, pending)

    return QualificationAuditOutput(qualificationAudit=build_result(
        passed, issues, suggestions, checks=checks, reminders=reminders,
        status=status, skipped=False,
        criteria={
            "检测参数": params,
            "检测依据": [item.get("raw", "") for item in standards if item.get("raw")],
            "检测日期": _fmt_date(test_date),
            "签发日期": _fmt_date(issue_date),
            "涉及领域": domains,
            "备注": remarks,
            "资质记录数": sum(len(value) for value in domain_rows.values()),
        },
        overall_summary=overall))


def _domain_rows(scope_data: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """从 qualifScopeData 解析「领域 → 资质记录」；兼容按行内领域名称分组"""
    result: Dict[str, List[Dict[str, Any]]] = {}
    raw: Any = scope_data.get("domainSource")
    if isinstance(raw, dict):
        for key, value in raw.items():
            name: str = str(key).strip()
            if not name or not isinstance(value, list):
                continue
            domain_rows_list: List[Dict[str, Any]] = [dict(item) for item in value if isinstance(item, dict)]
            if domain_rows_list:
                result[name] = domain_rows_list
    if result:
        return result
    flat_rows: Any = scope_data.get("rows")
    if isinstance(flat_rows, list):
        for item in flat_rows:
            if not isinstance(item, dict):
                continue
            name = str(item.get("领域名称") or "").strip()
            if not name:
                continue
            result.setdefault(name, []).append(dict(item))
    return result


def _resolve_domains(scope_data: Dict[str, Any], domain_rows: Dict[str, List[Dict[str, Any]]], ly_name: str) -> List[str]:
    """解析待审核领域列表：domainSource 键 → qualifScopeData.domains → lyName"""
    domains: List[str] = [str(name).strip() for name in domain_rows.keys() if str(name).strip()]
    if domains:
        return domains
    raw: Any = scope_data.get("domains")
    if isinstance(raw, list):
        domains = [str(item).strip() for item in raw if str(item).strip()]
    if domains:
        return domains
    fallback: str = str(ly_name or "").strip()
    return [fallback] if fallback else []


def _rows_of(domain_rows: Dict[str, List[Dict[str, Any]]], domain: str) -> List[Dict[str, Any]]:
    """按领域取资质记录，支持名称包含匹配"""
    exact: Optional[List[Dict[str, Any]]] = domain_rows.get(domain)
    if exact:
        return exact
    target: str = norm(domain)
    for name, rows in domain_rows.items():
        current: str = norm(name)
        if not target or not current:
            continue
        if target in current or current in target:
            return rows
    return []


def _group_of(domain: str) -> str:
    """领域归类"""
    text: str = norm(domain)
    if "cnas" in text:
        return _GROUP_CNAS
    if "cma" in text:
        return _GROUP_CMA
    if "公路" in text:
        return _GROUP_HIGHWAY
    if "水运" in text:
        return _GROUP_WATERWAY
    if "水利" in text:
        return _GROUP_HYDRAULIC
    if "建设" in text:
        return _GROUP_CONSTRUCTION
    return _GROUP_OTHER


def _split_text(value: Any, allow_slash: bool = False) -> List[str]:
    """字符串/列表统一拆分为去重文本列表"""
    pattern: re.Pattern[str] = _PARAM_SPLIT_PATTERN if allow_slash else _SPLIT_PATTERN
    items: List[str] = []
    for raw in safe_list(value):
        text: str = str(raw).strip()
        if not text:
            continue
        for part in pattern.split(text):
            current: str = str(part).strip()
            if current:
                items.append(current)
    return list(dict.fromkeys(items))


def _collect_text(data: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    """按候选键取第一个非空文本"""
    for key in keys:
        value: str = first_str(data.get(key))
        if value.strip():
            return value.strip()
    return ""


def _collect_params(report_data: Dict[str, Any], entrust_data: Dict[str, Any], origin_data: Dict[str, Any]) -> List[str]:
    """收集检测参数：报告 → 原始记录 → 委托单，兜底用检测项目"""
    params: List[str] = []
    for data, keys in (
        (report_data, ("paramName", "testParams", "params", "checkItems")),
        (origin_data, ("paramName", "testParams", "params", "checkItems")),
        (entrust_data, ("testParams", "params", "checkItems", "paramName")),
    ):
        for key in keys:
            params.extend(_split_text(data.get(key), allow_slash=True))
    if params:
        return list(dict.fromkeys(params))
    for data, keys in (
        (report_data, ("archivesName", "testItems", "detectionItems", "items")),
        (origin_data, ("archivesName", "testItems", "detectionItems")),
    ):
        for key in keys:
            params.extend(_split_text(data.get(key), allow_slash=True))
    return list(dict.fromkeys(params))


def _parse_standard(raw: Any) -> Dict[str, str]:
    """拆分标准编号与名称"""
    text: str = str(raw or "").strip()
    if not text:
        return {"raw": "", "no": "", "name": ""}
    match: Optional[re.Match[str]] = _STD_PATTERN.search(text)
    if match:
        number: str = str(match.group(0)).strip()
        name: str = text.replace(number, " ").strip(" ，,；;、")
        return {"raw": text, "no": norm(number), "name": norm(name)}
    return {"raw": text, "no": "", "name": norm(text)}


def _collect_standards(report_data: Dict[str, Any], origin_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """检测依据：报告优先，缺失时取原始记录"""
    for data in (report_data, origin_data):
        raws: List[str] = _split_text(data.get("detectionStandards"))
        if raws:
            return [_parse_standard(raw) for raw in raws]
    return []


def _parse_date(value: Any) -> Optional[date]:
    """解析日期文本（支持 2023年07月15日 / 2023-07-15 / 2023/7/15 / 20230715）"""
    text: str = str(value or "").strip()
    if not text:
        return None
    match: Optional[re.Match[str]] = _DATE_PATTERN.search(text)
    if not match:
        return None
    digits: List[str] = re.findall(r"\d{1,2}", match.group(0)[4:])
    if len(digits) < 2:
        return None
    year: int = int(match.group(0)[:4])
    try:
        return date(year, int(digits[0]), int(digits[1]))
    except ValueError:
        return None


def _pick_date(sources: List[Dict[str, Any]], keys: Tuple[str, ...]) -> Optional[date]:
    """按多数据源、多候选键取第一个可解析日期"""
    for data in sources:
        for key in keys:
            parsed: Optional[date] = _parse_date(data.get(key))
            if parsed:
                return parsed
    return None


def _fmt_date(value: Optional[date]) -> str:
    """日期格式化"""
    return value.isoformat() if isinstance(value, date) else ""


def _match_param(name: Any, param: str) -> bool:
    """参数名匹配：相等或互相包含（>=2 字）"""
    left: str = norm(name)
    right: str = norm(param)
    if not left or not right:
        return False
    if left == right:
        return True
    if len(left) >= 2 and left in right:
        return True
    if len(right) >= 2 and right in left:
        return True
    return False


def _match_param_rows(rows: List[Dict[str, Any]], param: str) -> List[Dict[str, Any]]:
    """在资质记录中匹配检测参数"""
    return [row for row in rows if _match_param(row.get("检测参数"), param)]


def _is_unapplied(row: Dict[str, Any]) -> bool:
    """资质等级前缀为「未获取/未在」视为未申请"""
    level: str = norm(row.get("资质级别"))
    return any(level.startswith(prefix) for prefix in _UNAPPLIED_PREFIXES)


def _row_matches_standard(row: Dict[str, Any], standards: List[Dict[str, str]]) -> bool:
    """资质记录登记标准与报告检测依据是否一致"""
    row_no: str = norm(row.get("标准编号"))
    row_name: str = norm(row.get("标准名称"))
    if not row_no and not row_name:
        return False
    for standard in standards:
        std_no: str = standard.get("no", "")
        std_name: str = standard.get("name", "")
        if row_no and std_no and (row_no == std_no or row_no in std_no or std_no in row_no):
            return True
        if row_name and std_name and (row_name in std_name or std_name in row_name):
            return True
        if row_name and std_no and std_no and (row_no == std_no):
            return True
    return False


def _date_check(row: Dict[str, Any], test_date: Optional[date], issue_date: Optional[date]) -> Tuple[List[str], List[str]]:
    """资质有效期校验：返回 (超资质原因, 无法判定提示)"""
    reasons: List[str] = []
    pending: List[str] = []
    start: Optional[date] = _parse_date(row.get("开始日期"))
    end: Optional[date] = _parse_date(row.get("结束日期"))
    if start:
        if not test_date:
            pending.append(f"缺少检测日期，无法核对资质开始日期{_fmt_date(start)}")
        elif test_date < start:
            reasons.append(f"检测日期{_fmt_date(test_date)}早于资质开始日期{_fmt_date(start)}")
    if end:
        if not issue_date:
            pending.append(f"缺少报告签发日期，无法核对资质结束日期{_fmt_date(end)}")
        elif issue_date > end:
            reasons.append(f"报告签发日期{_fmt_date(issue_date)}晚于资质结束日期{_fmt_date(end)}")
    return reasons, pending


def _eval_param(rows: List[Dict[str, Any]], param: str, standards: List[Dict[str, str]],
                test_date: Optional[date], issue_date: Optional[date], need_std: bool) -> Dict[str, Any]:
    """单领域下单个参数的判定结果"""
    matched: List[Dict[str, Any]] = _match_param_rows(rows, param)
    if not matched:
        return {"判定": "超资质", "原因": f"{_MISSING_PARAM_FLAG}该检测参数（视为未申请）",
                "记录": {}, "无法判定": False}
    applied: List[Dict[str, Any]] = [row for row in matched if not _is_unapplied(row)]
    if not applied:
        levels: str = "、".join(sorted({
            str(row.get("资质级别") or "").strip()
            for row in matched if str(row.get("资质级别") or "").strip()
        })) or "未获取"
        return {"判定": "超资质", "原因": f"资质等级为「{levels}」，视为未申请该参数资质",
                "记录": matched[0], "无法判定": False}
    candidates: List[Dict[str, Any]] = applied
    if need_std and standards:
        std_ok: List[Dict[str, Any]] = [row for row in applied if _row_matches_standard(row, standards)]
        if not std_ok:
            return {"判定": "超资质",
                    "原因": f"资质登记标准（{_rows_std_text(applied)}）与报告检测依据（{_standards_text(standards)}）不一致",
                    "记录": applied[0], "无法判定": False}
        candidates = std_ok
    date_reasons: List[str] = []
    pending_notes: List[str] = []
    for row in candidates:
        reasons, pending = _date_check(row, test_date, issue_date)
        if not reasons:
            note: str = "；".join(dict.fromkeys(pending))
            return {"判定": "通过",
                    "原因": note or "参数在资质范围内且资质有效期符合",
                    "记录": row, "无法判定": bool(note)}
        date_reasons.extend(reasons)
        pending_notes.extend(pending)
    reason: str = "；".join(dict.fromkeys(date_reasons)) or "资质有效期不满足"
    return {"判定": "超资质", "原因": reason, "记录": candidates[0], "无法判定": False}


def _make_check(domain: str, param: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """构建单条审核明细"""
    row: Dict[str, Any] = result.get("记录") if isinstance(result.get("记录"), dict) else {}
    verdict: str = first_str(result.get("判定"))
    reason: str = first_str(result.get("原因"))
    if verdict == "通过":
        date_flag: str = "无法判定" if result.get("无法判定") else "通过"
    elif "日期" in reason:
        date_flag = "不通过"
    else:
        date_flag = ""
    return {
        "领域名称": domain,
        "检测参数": param,
        "判定": verdict,
        "原因": reason,
        "资质等级": first_str(row.get("资质级别")),
        "标准编号": first_str(row.get("标准编号")),
        "标准名称": first_str(row.get("标准名称")),
        "开始日期": first_str(row.get("开始日期")),
        "结束日期": first_str(row.get("结束日期")),
        "有效期判定": date_flag,
        "无法判定": bool(result.get("无法判定")),
    }


def _update_check(checks: List[Dict[str, Any]], domain: str, param: str, verdict: str, reason: str) -> None:
    """回写明细判定（用于公路/水运备注豁免）"""
    for check in reversed(checks):
        if check.get("领域名称") == domain and check.get("检测参数") == param:
            check["判定"] = verdict
            check["原因"] = reason
            check["无法判定"] = False
            return


def _rows_std_text(rows: List[Dict[str, Any]]) -> str:
    """资质记录标准文本汇总"""
    parts: List[str] = []
    for row in rows[:3]:
        no: str = first_str(row.get("标准编号"))
        name: str = first_str(row.get("标准名称"))
        text: str = " ".join([item for item in (no, name) if item]).strip()
        if text:
            parts.append(text)
    return "；".join(parts) or "未登记标准"


def _standards_text(standards: List[Dict[str, str]]) -> str:
    """报告检测依据文本汇总"""
    raws: List[str] = [item.get("raw", "") for item in standards if item.get("raw")]
    return "；".join(raws) or "无"


def _audit_strict(domain: str, rows: List[Dict[str, Any]], params: List[str],
                  standards: List[Dict[str, str]], test_date: Optional[date], issue_date: Optional[date],
                  need_std: bool, checks: List[Dict[str, Any]], issues: List[str],
                  suggestions: List[str]) -> None:
    """CMA/CNAS 等严格领域：参数 + 等级 + 标准（可选）+ 有效期"""
    for param in params:
        result: Dict[str, Any] = _eval_param(rows, param, standards, test_date, issue_date, need_std)
        checks.append(_make_check(domain, param, result))
        if result.get("判定") == "超资质":
            issues.append(f"{domain}：参数「{param}」{result.get('原因')}")
            suggestions.append(f"核实参数「{param}」在{domain}的资质范围/等级/有效期，不满足则不得出具该参数数据")
        elif result.get("无法判定"):
            suggestions.append(f"{domain}：参数「{param}」{result.get('原因')}，建议人工复核资质有效期")


def _audit_road(domain: str, rows: List[Dict[str, Any]], params: List[str],
                cma_rows: List[Dict[str, Any]], remarks: str,
                test_date: Optional[date], issue_date: Optional[date],
                checks: List[Dict[str, Any]], issues: List[str], suggestions: List[str]) -> None:
    """公路/水运领域：范围 + 等级 + 有效期，领域外参数支持「CMA 有 + 备注资质外」豁免"""
    missing: List[str] = []
    for param in params:
        result: Dict[str, Any] = _eval_param(rows, param, [], test_date, issue_date, False)
        checks.append(_make_check(domain, param, result))
        verdict: str = first_str(result.get("判定"))
        reason: str = first_str(result.get("原因"))
        if verdict == "通过":
            if result.get("无法判定"):
                suggestions.append(f"{domain}：参数「{param}」{reason}，建议人工复核资质有效期")
            continue
        if _MISSING_PARAM_FLAG in reason:
            missing.append(param)
            continue
        issues.append(f"{domain}：参数「{param}」{reason}")
        suggestions.append(f"核实参数「{param}」在{domain}的资质等级与有效期，不满足则不得出具该参数数据")
    if not missing:
        return
    all_in_cma: bool = all(bool(_match_param_rows(cma_rows, param)) for param in missing) if cma_rows else False
    remark_ok: bool = bool(_REMARK_PATTERN.search(remarks))
    if all_in_cma and remark_ok:
        for param in missing:
            _update_check(checks, domain, param, "通过",
                          "参数未在本领域资质范围，但 CMA 资质含该参数且报告备注已声明资质外")
        suggestions.append(f"{domain}：参数「{'、'.join(missing)}」未在本领域资质范围，已按报告备注声明资质外处理，建议复核备注表述")
        return
    for param in missing:
        reason = "未在本领域资质范围"
        reason += "，且 CMA 资质中未检索到该参数" if not all_in_cma else "，报告备注未声明该参数在资质外"
        _update_check(checks, domain, param, "超资质", reason)
        issues.append(f"{domain}：参数「{param}」{reason}")
        suggestions.append(f"补充参数「{param}」的{domain}资质，或在报告中备注该参数在资质范围外")


def _audit_build(domain: str, rows: List[Dict[str, Any]], params: List[str],
                 test_date: Optional[date], issue_date: Optional[date],
                 checks: List[Dict[str, Any]], issues: List[str],
                 suggestions: List[str], reminders: List[str]) -> None:
    """建设/水利领域：范围 + 等级 + 有效期，范围内参数提醒复核领域专用章"""
    passed_params: List[str] = []
    for param in params:
        result: Dict[str, Any] = _eval_param(rows, param, [], test_date, issue_date, False)
        checks.append(_make_check(domain, param, result))
        if result.get("判定") == "通过":
            passed_params.append(param)
            if result.get("无法判定"):
                suggestions.append(f"{domain}：参数「{param}」{result.get('原因')}，建议人工复核资质有效期")
            continue
        issues.append(f"{domain}：参数「{param}」{result.get('原因')}")
        suggestions.append(f"补充参数「{param}」的{domain}资质或在报告备注中说明，不满足则不得开展该参数检测")
    if passed_params:
        reminders.append(f"{domain}：参数「{'、'.join(passed_params)}」在资质范围内，请复核是否需加盖{domain}领域专用章")


def _overall_summary(params: List[str], domains: List[str], checks: List[Dict[str, Any]],
                     issues: List[str], pending: bool) -> str:
    """整体结论文本"""
    total: int = len(checks)
    failed: int = len([check for check in checks if check.get("判定") == "超资质"])
    suffix: str = ""
    if pending and not issues:
        suffix = "，部分资质有效期因日期缺失无法判定，建议人工复核"
    domain_text: str = "、".join(domains) or "无"
    return (f"共 {len(params)} 个检测参数，覆盖领域：{domain_text}；"
            f"判定 {total} 项，超资质 {failed} 项，问题 {len(issues)} 项{suffix}")

