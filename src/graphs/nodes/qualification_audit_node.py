"""审核节点：资质范围审核（按报告印章组合 + 参数级判定 + 资质有效期）"""
import re
import logging
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualificationAuditInput, QualificationAuditOutput
from graphs.nodes._audit_utils import norm, first_str

logger = logging.getLogger(__name__)

_GROUP_CMA = "cma"
_GROUP_CNAS = "cnas"
_GROUP_HIGHWAY = "highway"
_GROUP_WATERWAY = "waterway"
_GROUP_CONSTRUCTION = "construction"
_GROUP_HYDRAULIC = "hydraulic"
_GROUP_OTHER = "other"

_UNAPPLIED_PREFIXES: Tuple[str, ...] = ("未获取", "未在")
_TEST_DATE_KEYS: Tuple[str, ...] = (
    "detectionDate",
    "detectionStartDate",
    "detectionEndDate",
    "检测日期",
    "检测开始日期",
    "检测结束日期",
    "testDate",
    "试验日期",
    "test_date",
)
_ISSUE_DATE_KEYS: Tuple[str, ...] = ("issueDate", "签发日期", "报告日期", "reportDate", "批准日期", "发放日期")

_DATE_PATTERN = re.compile(r"(?:19|20)\d{2}\D{0,3}\d{1,2}\D{0,3}\d{1,2}")
_STD_CODE_PATTERN = re.compile(r"[A-Z]{2,6}(?:/[A-Z])?\s*\d+(?:[.\-]\d+)*(?:\s*[-—]\s*\d{2,4})?")
_SPLIT_PATTERN = re.compile(r"[、,，;；|\n\r\t]+")
_PARAM_SPLIT_PATTERN = re.compile(r"[、,，;；/|\n\r\t]+")
# 「及 / 以及」连接词拆分：仅当连接词两侧均为 ≥2 个汉字时才拆（「安定性及凝结时间」→ 两项），
# 「和 / 与」不参与拆分，避免把「和易性」这类参数名本身拆散；「&」按分隔符处理。
_CONJUNCTION_PATTERN = re.compile(r"(?<=[\u4e00-\u9fa5]{2})\s*(?:以及|及)\s*(?=[\u4e00-\u9fa5]{2})")
_CONJUNCTION_WORDS = frozenset({"及", "以及", "和", "与", "＆", "&"})
# 参数名清洗：序号前缀（1. / （1） / ①）、尾缀「等」、首尾标点
_PARAM_PREFIX_PATTERN = re.compile(r"^\s*(?:\d+[.、)）]|（\d+）|\(\d+\)|[①-⑳])\s*")
_PARAM_TAIL_SUFFIXES: Tuple[str, ...] = ("等项", "等项目", "等")
# 括号（含全角）：展示保留原文，匹配时额外尝试「去括号主干」
_BRACKET_PATTERN = re.compile(r"[（(][^（）()]*[）)]")
# 正向包含匹配允许的最大长度差（资质参数比报告参数短多少字以内算命中；反向包含不算命中）
_PARAM_CONTAIN_MAX_DIFF = 8
_STD_KEYS: Tuple[str, ...] = (
    "testBasis", "test_basis", "检测依据", "检测标准", "依据标准",
    "standard", "standards", "std_no", "std_name",
)
_PARAM_KEYS: Tuple[str, ...] = ("paramName", "param_name", "testParams", "params", "checkItems", "检测参数")
# 参数三级取值兜底链：检测参数 → 检测内容 → 检测项目/鉴定项目（逐级取第一个非空，同级内合并去重）
_CONTENT_PARAM_KEYS: Tuple[str, ...] = (
    "contentName", "content_name", "检测内容", "检验内容", "测试内容", "试验内容",
)
_ITEM_PARAM_KEYS: Tuple[str, ...] = (
    "archivesName", "检测项目", "检测项目名称", "鉴定项目", "排查内容", "排查项目",
)
_PARAM_LEVEL_PARAM = "检测参数"
_PARAM_LEVEL_CONTENT = "检测内容"
_PARAM_LEVEL_ITEM = "检测项目"
_PARAM_LEVEL_NONE = "无"
_TEST_ITEM_KEYS: Tuple[str, ...] = ("archivesName", "testItems", "test_items", "detectionItems", "items", "检测参数", "检测项目", "parameters")
_STD_PATTERN = re.compile(r"[A-Z]{2,6}(?:/T)?\s*\d+(?:[-—.]\d+)*(?::\d{4})?", re.IGNORECASE)

# 统一输出结构（label / status / details）
_LABEL = "资质范围审核"
_NO_SEAL_VALUE = "LIMS未返回报告印章"
_UNKNOWN_DOMAIN = "未知领域"
_UNKNOWN_TEST_NAME = "未提供检测名称"
_UNKNOWN_ITEM = "未标注检测项目"
_UNKNOWN_PARAM = "检测参数未抽取"
_FAIL_STATUS = "超资质"

# 资质记录字段别名（资质检索工作流输出中文键，兼容英文键）
_ROW_PARAM_KEYS: Tuple[str, ...] = ("检测参数", "param_name", "paramName")
_ROW_ITEM_KEYS: Tuple[str, ...] = ("检测项目", "item_name", "itemName")
_ROW_LEVEL_KEYS: Tuple[str, ...] = ("资质级别", "qualif_level")
_ROW_STD_NO_KEYS: Tuple[str, ...] = ("标准编号", "std_no")
_ROW_STD_NAME_KEYS: Tuple[str, ...] = ("标准名称", "std_name")
_ROW_START_KEYS: Tuple[str, ...] = ("有效期起", "s_date", "开始日期")
_ROW_END_KEYS: Tuple[str, ...] = ("有效期止", "e_date", "结束日期")


def qualification_audit_node(
    state: QualificationAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> QualificationAuditOutput:
    """
    title: 资质范围审核
    desc: 按报告印章组合（R1/R2/R3a/R3b/M27）逐参数判定，输出统一审核项结构 {label, status, details}：每条明细为「开始节点入参 lyName/入参 testName/报告检测参数」，值为 LIMS 报告印章值，子项结论取「通过/不通过/待确认」。reviewContent 前两段固定取入参（仅展示，不参与资质判定；领域与检测项目允许重复），第三段仅取报告抽取的检测参数且已去重（不做检测项目类字段兜底）；仅当参数确实超出资质范围时判不通过，印章取数失败、M27 无有效印章、资质范围无数据、参数未抽取、规则未定义等因数据缺失无法判定的场景一律判定为「待确认」并说明原因（不判通过、不判不通过）；整体结论按 不通过>待确认>通过 取最差
    integrations: 无（读取 reportData 与 qualifScopeData、limsSealData，资质数据由 qualification_search_v1 / lyName_mapping_v1 / LIMS 报告印章接口提供）
    """
    _ = config
    _ = runtime

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    entrust_data: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    origin_items: List[Any] = list(state.originBaseData or [])
    origin_data: Dict[str, Any] = {}
    for origin_item in origin_items:
        candidate: Any = getattr(origin_item, "fileData", None)
        if isinstance(candidate, dict) and candidate:
            origin_data = candidate
            break
    cover_data: Dict[str, Any] = state.coverData if isinstance(state.coverData, dict) else {}
    scope_data: Dict[str, Any] = state.qualifScopeData if isinstance(state.qualifScopeData, dict) else {}
    scope_status: Dict[str, Any] = state.qualifScopeStatus if isinstance(state.qualifScopeStatus, dict) else {}
    seal_status: Dict[str, Any] = state.limsSealStatus if isinstance(state.limsSealStatus, dict) else {}
    seal_state: str = str(seal_status.get("status") or "").strip()
    seal_message: str = str(seal_status.get("message") or "").strip()
    seal_texts: List[str] = [str(item).strip() for item in (state.limsSealData or []) if str(item).strip()]

    domain_rows: Dict[str, List[Dict[str, Any]]] = _domain_rows(scope_data)
    domains: List[str] = _resolve_domains(scope_data, domain_rows, state.lyName)
    seal_ctx: Dict[str, Any] = _seal_context(scope_data, domains)
    combo: str = str(seal_ctx.get("comboRule") or "M27")
    param_result: Tuple[List[str], str] = _collect_param_candidates(report_data, cover_data)
    params: List[str] = param_result[0]
    param_source: str = param_result[1]
    item_hint: str = _item_hint(report_data, cover_data, origin_data, entrust_data)
    seal_value: str = _seal_text_of(seal_texts)
    # 展示段固定取开始节点入参：领域名称 lyName、检测项目 testName；判定仍按印章映射领域执行
    display_domain: str = first_str(state.lyName) or _UNKNOWN_DOMAIN
    display_item: str = first_str(state.testName) or _UNKNOWN_TEST_NAME

    # 数据缺失/无法判定：判待确认（无法审核），并在说明中留痕
    blocker: str = ""
    if seal_state == "error":
        blocker = (f"LIMS 报告印章取数失败（{seal_message or '未知错误'}），"
                   "无法判定印章组合与资质范围，判待确认，建议排查 LIMS 后人工复核")
    elif combo == "M27":
        if seal_state == "empty":
            blocker = ("LIMS 未返回报告印章数据（可能是报告编号不在系统中或报告未盖章），"
                       "无法判定资质范围，判待确认，建议人工复核")
        else:
            blocker = "未识别到任何有效印章（M27 规则未定义），无法判定资质范围，判待确认，建议人工复核"
    elif not domain_rows:
        scope_reason: str = first_str(scope_status.get("message")) or "未获取到机构资质范围数据"
        blocker = f"{scope_reason}，无法核验检测参数是否超出资质范围，判待确认，建议人工复核"
    elif not params:
        blocker = ("报告未抽取到检测参数，检测内容与检测项目/鉴定项目亦未抽取到，"
                   "无法核验资质范围，判待确认，建议人工复核")

    if blocker:
        logger.warning(f"资质范围审核判待确认：{blocker}")
        details: List[Dict[str, Any]] = _blocked_details(
            domains, params, seal_ctx, seal_texts, blocker, display_domain, display_item
        )
        return _build_output(details, seal_value, display_domain, display_item)

    standards: List[Dict[str, str]] = _collect_standards(report_data, origin_data)
    test_date: Optional[date] = _pick_date(report_data, origin_data, _TEST_DATE_KEYS)
    issue_date: Optional[date] = _pick_date(report_data, cover_data, _ISSUE_DATE_KEYS)
    ref_rows, ref_status = _reference_rows(scope_data, domain_rows)

    checks: List[Dict[str, Any]] = []
    for domain_name in _business_domains(domains):
        d_rows: List[Dict[str, Any]] = _rows_of(domain_rows, domain_name)
        _audit_domain(
            combo, domain_name, d_rows, ref_rows, ref_status,
            params, standards, test_date, issue_date, item_hint, checks,
        )

    details = [
        _detail_from_check(check, seal_ctx, seal_texts, display_domain, display_item)
        for check in checks
    ]
    fail_count: int = len([item for item in details if item.get("subStatus") == "不通过"])
    logger.info(
        f"资质范围审核完成: combo={combo} 参数来源={param_source} params={len(params)} "
        f"details={len(details)} 不通过={fail_count}"
    )
    return _build_output(details, seal_value, display_domain, display_item)

def _seal_context(scope_data: Dict[str, Any], domains: List[str]) -> Dict[str, Any]:
    """读取印章组合；缺失时从领域与 sealSource 兜底推导"""
    raw: Any = scope_data.get("sealInfo")
    if isinstance(raw, dict) and raw.get("comboRule"):
        return dict(raw)

    has_cma: bool = any(_group_of(item) == _GROUP_CMA for item in domains)
    has_cnas: bool = any(_group_of(item) == _GROUP_CNAS for item in domains)
    has_domain: bool = any(_group_of(item) in (_GROUP_HIGHWAY, _GROUP_WATERWAY) for item in domains)

    seal_source_raw: Any = scope_data.get("sealSource")
    seal_source: Dict[str, Any] = seal_source_raw if isinstance(seal_source_raw, dict) else {}
    fallback: bool = any(
        "fallback:lyName" in [str(value) for value in values]
        for values in seal_source.values() if isinstance(values, list)
    )
    has_report: bool = any(
        _group_of(item) in (_GROUP_CONSTRUCTION, _GROUP_HYDRAULIC) for item in domains
    ) and not fallback

    if has_domain and (has_cma or has_cnas):
        combo = "R3b"
    elif has_domain:
        combo = "R3a"
    elif has_cma or has_cnas:
        combo = "R1"
    elif has_report:
        combo = "R2"
    else:
        combo = "M27"

    parts: List[str] = []
    if has_domain:
        parts.append("领域专用章")
    if has_cma:
        parts.append("CMA")
    if has_cnas:
        parts.append("CNAS")
    if has_report:
        parts.append("检测报告章")

    return {
        "hasCma": has_cma,
        "hasCnas": has_cnas,
        "hasReportSeal": has_report,
        "hasDomainSeal": has_domain,
        "comboRule": combo,
        "comboLabel": "+".join(parts) if parts else "无章",
    }


def _effective_combo(global_combo: str, domain: str) -> str:
    """建设/水利没有领域专用章：无 CMA/CNAS 时固定 R2，有 CMA/CNAS 时固定 R1"""
    group: str = _group_of(domain)
    if group in (_GROUP_CONSTRUCTION, _GROUP_HYDRAULIC):
        return "R1" if global_combo in ("R1", "R3b") else "R2"
    return global_combo


def _business_domains(domains: List[str]) -> List[str]:
    """业务领域：优先非 CMA/CNAS 领域；只有 CMA/CNAS 章时以 CMA/CNAS 作为审核领域"""
    business: List[str] = [item for item in domains if _group_of(item) not in (_GROUP_CMA, _GROUP_CNAS)]
    return business or list(domains)


def _reference_rows(scope_data: Dict[str, Any], domain_rows: Dict[str, List[Dict[str, Any]]]) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, str]]:
    """获取 CMA/CNAS 参考资质记录与状态"""
    ref_rows: Dict[str, List[Dict[str, Any]]] = {"cma": [], "cnas": []}
    ref_status: Dict[str, str] = {}

    raw_rows_data: Any = scope_data.get("referenceSource")
    raw_rows: Dict[str, Any] = raw_rows_data if isinstance(raw_rows_data, dict) else {}
    raw_status_data: Any = scope_data.get("referenceStatus")
    raw_status: Dict[str, Any] = raw_status_data if isinstance(raw_status_data, dict) else {}

    for domain, key in (("CMA资质认定", "cma"), ("CNAS实验室", "cnas")):
        rows: List[Dict[str, Any]] = []
        value: Any = raw_rows.get(domain)
        if isinstance(value, list):
            rows = [dict(item) for item in value if isinstance(item, dict)]
        if not rows:
            rows = _rows_of(domain_rows, domain)
        ref_rows[key] = rows
        status: str = first_str(raw_status.get(domain))
        ref_status[key] = status or ("ok" if rows else "empty")

    return ref_rows, ref_status


def _param_relation(rows: List[Dict[str, Any]], param: str) -> Tuple[str, List[Dict[str, Any]]]:
    """参数与领域资质关系：IN / UNAPPLIED / OUT"""
    matched: List[Dict[str, Any]] = _match_param_rows(rows, param)
    if not matched:
        return "OUT", []
    applied: List[Dict[str, Any]] = [row for row in matched if not _is_unapplied(row)]
    if not applied:
        return "UNAPPLIED", matched
    return "IN", applied


def _coverage(param: str, ref_rows: Dict[str, List[Dict[str, Any]]],
              ref_status: Dict[str, str]) -> Tuple[str, List[Dict[str, Any]]]:
    """CMA/CNAS 覆盖：COVERED / NOT_COVERED / NO_DATA"""
    unknown: bool = False
    for key in ("cma", "cnas"):
        rows: List[Dict[str, Any]] = ref_rows.get(key, [])
        status: str = ref_status.get(key, "ok" if rows else "empty")
        matched: List[Dict[str, Any]] = _match_param_rows(rows, param)
        applied: List[Dict[str, Any]] = [row for row in matched if not _is_unapplied(row)]
        if applied:
            return "COVERED", applied
        if status == "error":
            unknown = True
    if unknown:
        return "NO_DATA", []
    return "NOT_COVERED", []


def _std_status(rows: List[Dict[str, Any]], standards: List[Dict[str, str]], need_std: bool) -> str:
    """检测标准一致性：一致 / 不一致 / 不适用 / 无法判定"""
    if not need_std:
        return "不适用"
    if not standards:
        return "无法判定"
    has_std_info: bool = any(
        _row_std_no(row) or _row_std_name(row)
        for row in rows
    )
    if not has_std_info:
        return "无法判定"
    for row in rows:
        if _row_matches_standard(row, standards):
            return "一致"
    return "不一致"


def _date_status(rows: List[Dict[str, Any]], test_date: Optional[date], issue_date: Optional[date]) -> str:
    """资质有效期：有效 / 过期 / 无法判定（日期缺失按超资质口径处理）"""
    if not rows:
        return "无法判定"
    statuses: List[str] = []
    for row in rows:
        start: Optional[date] = _parse_date(_row_start(row))
        end: Optional[date] = _parse_date(_row_end(row))
        if start and (not test_date or test_date < start):
            statuses.append("过期")
        elif end and (not issue_date or issue_date > end):
            statuses.append("过期")
        else:
            statuses.append("有效")
    if "有效" in statuses:
        return "有效"
    return "过期"

def _audit_domain(combo: str, domain: str, rows: List[Dict[str, Any]],
                  ref_rows: Dict[str, List[Dict[str, Any]]], ref_status: Dict[str, str],
                  params: List[str], standards: List[Dict[str, str]],
                  test_date: Optional[date], issue_date: Optional[date],
                  item_hint: str, checks: List[Dict[str, Any]]) -> None:
    """单领域参数级判定（领域无资质数据时逐参数留痕并按通过处理）"""
    effective_combo: str = _effective_combo(combo, domain)
    combo_label: str = _combo_label_of(effective_combo)
    domain_need_std: bool = effective_combo in ("R1", "R3b")

    if not rows:
        for param in params:
            checks.append({
                "领域名称": domain,
                "检测项目": item_hint,
                "检测参数": param,
                "印章组合": combo_label,
                "参数关系": "未检索到资质记录",
                "领域资质申请状态": "无法判定",
                "CMA覆盖": "不适用",
                "标准一致性": "不适用",
                "有效期判定": "不适用",
                "判定": "待确认",
                "决策编号": "NO_DATA",
                "原因": f"{domain} 未检索到资质记录，无法核验该参数是否超出资质范围，按通过处理",
                "建议": f"确认{domain}资质数据是否完整",
                "提醒": "",
                "资质等级": "",
                "标准编号": "",
                "标准名称": "",
                "开始日期": "",
                "结束日期": "",
                "无法判定": "是",
            })
        return

    relations: Dict[str, str] = {}
    applied_rows: Dict[str, List[Dict[str, Any]]] = {}
    for param in params:
        relation, applied = _param_relation(rows, param)
        relations[param] = relation
        applied_rows[param] = applied
    has_any_in_scope: bool = any(value == "IN" for value in relations.values())

    for param in params:
        relation: str = relations[param]
        applied: List[Dict[str, Any]] = applied_rows[param]
        coverage: str = "不适用"
        cov_rows: List[Dict[str, Any]] = []
        if relation == "OUT":
            coverage, cov_rows = _coverage(param, ref_rows, ref_status)

        std: str = _std_status(applied, standards, domain_need_std) if relation == "IN" else "不适用"
        cov_std: str = _std_status(cov_rows, standards, domain_need_std) if relation == "OUT" and cov_rows else "不适用"
        date_status: str = _date_status(applied, test_date, issue_date) if relation == "IN" else "不适用"
        cov_date: str = _date_status(cov_rows, test_date, issue_date) if cov_rows else "不适用"

        decision: Dict[str, Any] = _decide(
            effective_combo, relation, coverage, std, cov_std, date_status, cov_date, has_any_in_scope
        )
        row: Dict[str, Any] = applied[0] if applied else (cov_rows[0] if cov_rows else {})
        checks.append(_make_check(domain, param, relation, coverage, std, date_status,
                                  decision, row, combo_label, item_hint))


def _decide(combo: str, relation: str, coverage: str, std: str, cov_std: str,
            date_status: str, cov_date: str, has_any_in_scope: bool) -> Dict[str, Any]:
    """按印章组合与参数维度给出判定"""
    if combo == "R1":
        return _decide_r1(relation, std, date_status)
    if combo == "R2":
        return _decide_r2(relation, coverage, date_status, cov_date)
    if combo == "R3a":
        return _decide_r3a(relation, coverage, date_status, cov_date)
    if combo == "R3b":
        return _decide_r3b(relation, coverage, std, cov_std, date_status, cov_date, has_any_in_scope)
    return {"status": "待确认", "code": "M27", "reason": "未识别的印章组合"}


def _decide_r1(relation: str, std: str, date_status: str) -> Dict[str, Any]:
    """R1：含 CMA/CNAS，不含领域专用章"""
    if relation == "OUT":
        return {"status": "超资质", "code": "M04/M06",
                "reason": "参数不在领域资质范围内，按最严参数判定超资质"}
    if relation == "UNAPPLIED":
        return {"status": "超资质", "code": "M03", "reason": "参数在领域资质内但未申请"}
    if std == "不一致":
        return {"status": "超资质", "code": "M02",
                "reason": "资质登记标准与报告检测依据不一致，按最严参数判定超资质"}
    if std == "无法判定":
        return {"status": "待确认", "code": "规则缺口",
                "reason": "缺少检测依据或资质标准信息，无法判断标准一致性"}
    if date_status == "过期":
        return {"status": "超资质", "code": "日期补充",
                "reason": "资质有效期不满足（检测日期早于开始日期或签发日期晚于结束日期）"}
    if date_status == "无法判定":
        return {"status": "待确认", "code": "日期补充", "reason": "资质有效期无法判定"}
    return {"status": "符合", "code": "M01", "reason": "参数在资质范围内且标准一致、有效期符合"}


def _decide_r2(relation: str, coverage: str, date_status: str, cov_date: str) -> Dict[str, Any]:
    """R2：仅检测报告章（建设/水利）"""
    if relation == "UNAPPLIED":
        return {"status": "超资质", "code": "M08/M11",
                "reason": "参数在领域资质内但未申请，即使 CMA/CNAS 有也不能开展"}
    if relation == "IN":
        if date_status == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "资质有效期不满足（检测日期早于开始日期或签发日期晚于结束日期）"}
        if date_status == "有效":
            return {"status": "未超资质", "code": "M07",
                    "reason": "参数在领域资质范围内且有效期符合",
                    "reminder": "参数在领域资质范围内，请复核是否需加盖领域专用章"}
        return {"status": "待确认", "code": "日期补充", "reason": "资质有效期无法判定"}
    if coverage == "COVERED":
        if cov_date == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "范围外参数由 CMA/CNAS 覆盖，但覆盖资质有效期不满足"}
        return {"status": "待确认", "code": "M09/M12",
                "reason": "范围外参数由 CMA/CNAS 覆盖，但未在领域资质范围内",
                "reminder": "参数未在领域资质范围内，但 CMA/CNAS 资质有覆盖，请人工确认"}
    if coverage == "NO_DATA":
        return {"status": "待确认", "code": "M09/M12",
                "reason": "CMA/CNAS 资质数据缺失，无法判断范围外参数是否被覆盖"}
    return {"status": "超资质", "code": "M10/M13",
            "reason": "范围外参数未在 CMA/CNAS 资质内，按最严参数判定超资质"}


def _decide_r3a(relation: str, coverage: str, date_status: str, cov_date: str) -> Dict[str, Any]:
    """R3a：领域专用章，不含 CMA/CNAS"""
    if relation == "UNAPPLIED":
        return {"status": "超资质", "code": "业务补充",
                "reason": "参数在领域资质内但未申请，即使 CMA/CNAS 有也不能开展"}
    if relation == "IN":
        if date_status == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "资质有效期不满足（检测日期早于开始日期或签发日期晚于结束日期）"}
        if date_status == "有效":
            return {"status": "未超资质", "code": "M14",
                    "reason": "参数在领域资质范围内且有效期符合"}
        return {"status": "待确认", "code": "日期补充", "reason": "资质有效期无法判定"}
    if coverage == "COVERED":
        if cov_date == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "范围外参数由 CMA/CNAS 覆盖，但覆盖资质有效期不满足"}
        return {"status": "待确认", "code": "M15",
                "reason": "范围外参数由 CMA/CNAS 覆盖，但未在领域资质范围内",
                "reminder": "参数未在领域资质范围内，但 CMA/CNAS 资质有覆盖，请人工确认"}
    if coverage == "NO_DATA":
        return {"status": "待确认", "code": "M15",
                "reason": "CMA/CNAS 资质数据缺失，无法判断范围外参数是否被覆盖"}
    return {"status": "超资质", "code": "M16/M17",
            "reason": "范围外参数未在 CMA/CNAS 资质内，按最严参数判定超资质"}


def _decide_r3b(relation: str, coverage: str, std: str, cov_std: str,
                date_status: str, cov_date: str, has_any_in_scope: bool) -> Dict[str, Any]:
    """R3b：领域专用章 + CMA/CNAS"""
    if relation == "UNAPPLIED":
        return {"status": "超资质", "code": "M20", "reason": "参数在领域资质内但未申请"}
    if relation == "IN":
        if std == "不一致":
            return {"status": "超资质", "code": "M19/M22",
                    "reason": "资质登记标准与报告检测依据不一致，按最严参数判定超资质"}
        if std == "无法判定":
            return {"status": "待确认", "code": "规则缺口",
                    "reason": "缺少检测依据或资质标准信息，无法判断标准一致性"}
        if date_status == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "资质有效期不满足（检测日期早于开始日期或签发日期晚于结束日期）"}
        if date_status == "有效":
            return {"status": "未超资质", "code": "M18",
                    "reason": "参数在领域资质范围内、标准一致且有效期符合"}
        return {"status": "待确认", "code": "日期补充", "reason": "资质有效期无法判定"}

    # OUT
    if not has_any_in_scope:
        return {"status": "超资质", "code": "M24-M26",
                "reason": "全部参数不在领域资质范围内，按最严参数判定超资质"}
    if coverage == "COVERED":
        if cov_std == "不一致":
            return {"status": "超资质", "code": "M22",
                    "reason": "范围外参数由 CMA/CNAS 覆盖，但覆盖资质标准与报告检测依据不一致"}
        if cov_std == "无法判定":
            return {"status": "待确认", "code": "规则缺口",
                    "reason": "范围外参数由 CMA/CNAS 覆盖，但无法判断标准一致性"}
        if cov_date == "过期":
            return {"status": "超资质", "code": "日期补充",
                    "reason": "范围外参数由 CMA/CNAS 覆盖，但覆盖资质有效期不满足"}
        return {"status": "未超资质", "code": "M21",
                "reason": "范围外参数由 CMA/CNAS 覆盖且标准一致",
                "suggestion": "请在报告中备注该参数在领域资质范围外"}
    if coverage == "NO_DATA":
        return {"status": "待确认", "code": "M21",
                "reason": "CMA/CNAS 资质数据缺失，无法判断范围外参数是否被覆盖"}
    return {"status": "超资质", "code": "M23",
            "reason": "范围外参数未在 CMA/CNAS 资质内，按最严参数判定超资质"}


def _seal_text_of(seal_texts: List[str]) -> str:
    """报告印章整体文本（LIMS）"""
    texts: List[str] = [item for item in seal_texts if item]
    return "、".join(texts) if texts else _NO_SEAL_VALUE


def _seal_value_of(domain: str, seal_ctx: Dict[str, Any], seal_texts: List[str]) -> str:
    """按领域取报告印章值（LIMS 获取），缺失时回落到整体印章文本"""
    raw: Any = seal_ctx.get("domainSeals")
    if isinstance(raw, dict):
        value: Any = raw.get(domain)
        if isinstance(value, list):
            texts: List[str] = [str(item).strip() for item in value if str(item).strip()]
            if texts:
                return "、".join(texts)
        text: str = first_str(value)
        if text:
            return text
    return _seal_text_of(seal_texts)


def _blocked_details(domains: List[str], params: List[str],
                     seal_ctx: Dict[str, Any], seal_texts: List[str],
                     reason: str, display_domain: str,
                     display_item: str) -> List[Dict[str, Any]]:
    """数据缺失场景：逐参数输出明细，子项结论判待确认并留痕

    reviewContent 前两段固定取开始节点入参（lyName / testName），第三段为报告检测参数。
    """
    domain_list: List[str] = _business_domains(domains) or domains or [_UNKNOWN_DOMAIN]
    param_list: List[str] = params or [_UNKNOWN_PARAM]
    details: List[Dict[str, Any]] = []
    for domain in domain_list:
        for param in param_list:
            details.append({
                "reviewContent": "/".join([display_domain, display_item, param]),
                "reviewValue": _seal_value_of(domain, seal_ctx, seal_texts),
                "subStatus": "待确认",
                "summary": reason,
            })
    return details


def _detail_from_check(check: Dict[str, Any], seal_ctx: Dict[str, Any],
                       seal_texts: List[str], display_domain: str,
                       display_item: str) -> Dict[str, Any]:
    """参数级判定 → 统一明细结构（仅超资质判不通过）

    reviewContent 前两段固定取开始节点入参（lyName / testName），第三段为报告检测参数；
    内部判定领域/检测项目仅用于 summary 留痕，不进入 reviewContent。
    """
    domain: str = first_str(check.get("领域名称")) or _UNKNOWN_DOMAIN
    param: str = first_str(check.get("检测参数")) or _UNKNOWN_PARAM
    check_status: str = first_str(check.get("判定"))
    sub_status: str = "不通过" if check_status == _FAIL_STATUS else (
        "待确认" if check_status == "待确认" else "通过"
    )
    return {
        "reviewContent": "/".join([display_domain, display_item, param]),
        "reviewValue": _seal_value_of(domain, seal_ctx, seal_texts),
        "subStatus": sub_status,
        "summary": _check_summary(check, sub_status),
    }


def _check_summary(check: Dict[str, Any], sub_status: str) -> str:
    """说明：不通过逐项给出原因；数据缺失无法判定的补充“按通过处理”留痕"""
    reason: str = first_str(check.get("原因"))
    code: str = first_str(check.get("决策编号"))
    decision_status: str = first_str(check.get("判定"))
    unable: bool = (
        first_str(check.get("无法判定")) == "是"
        or code in ("NO_DATA", "M27", "LIMSError", "M00")
        or decision_status in ("待确认", "规则未定义")
    )
    if sub_status == "通过":
        text: str = reason or "参数在资质范围内且标准一致、资质有效期符合"
        if unable and "按通过处理" not in text:
            text = f"{text}（按通过处理，建议人工复核）"
        return text

    extras: List[str] = []
    if code:
        extras.append(f"决策编号：{code}")
    relation: str = first_str(check.get("参数关系"))
    if relation:
        extras.append(f"参数关系：{relation}")
    coverage: str = first_str(check.get("CMA覆盖"))
    if coverage and coverage != "不适用":
        extras.append(f"CMA/CNAS覆盖：{coverage}")
    std: str = first_str(check.get("标准一致性"))
    if std and std != "不适用":
        extras.append(f"标准一致性：{std}")
    date_status: str = first_str(check.get("有效期判定"))
    if date_status and date_status != "不适用":
        extras.append(f"资质有效期：{date_status}")
    text = reason or "检测参数超出资质范围"
    if extras:
        text = f"{text}（{'；'.join(extras)}）"
    suggestion: str = first_str(check.get("建议"))
    if suggestion:
        text = f"{text}；建议：{suggestion}"
    reminder: str = first_str(check.get("提醒"))
    if reminder:
        text = f"{text}；提醒：{reminder}"
    return text


def _combo_label_of(combo: str) -> str:
    """组合规则展示名"""
    return {
        "R1": "CMA/CNAS",
        "R2": "检测报告章",
        "R3a": "领域专用章",
        "R3b": "领域专用章+CMA/CNAS",
        "M27": "无章",
    }.get(combo, combo)


def _make_check(domain: str, param: str, relation: str, coverage: str, std: str,
                date_status: str, decision: Dict[str, Any], row: Dict[str, Any],
                combo_label: str, item_hint: str) -> Dict[str, Any]:
    """组装参数级判定明细"""
    relation_text: str = {
        "IN": "在领域资质范围内",
        "UNAPPLIED": "在领域资质内但未申请",
        "OUT": "不在领域资质范围内",
    }.get(relation, relation)
    coverage_text: str = {
        "COVERED": "CMA/CNAS覆盖",
        "NOT_COVERED": "未覆盖",
        "NO_DATA": "CMA/CNAS数据缺失",
        "不适用": "不适用",
    }.get(coverage, coverage)

    return {
        "领域名称": domain,
        "检测项目": _row_item(row) or item_hint,
        "检测参数": param,
        "印章组合": combo_label,
        "参数关系": relation_text,
        "领域资质申请状态": "未申请" if relation == "UNAPPLIED" else "已申请",
        "CMA覆盖": coverage_text,
        "标准一致性": std,
        "有效期判定": date_status,
        "判定": first_str(decision.get("status")),
        "决策编号": first_str(decision.get("code")),
        "原因": first_str(decision.get("reason")),
        "建议": first_str(decision.get("suggestion")),
        "提醒": first_str(decision.get("reminder")),
        "资质等级": _row_level(row),
        "标准编号": _row_std_no(row),
        "标准名称": _row_std_name(row),
        "开始日期": _row_start(row),
        "结束日期": _row_end(row),
        "无法判定": "是" if (std == "无法判定" or date_status == "无法判定") else "否",
    }


def _build_output(details: List[Dict[str, Any]], seal_value: str,
                  display_domain: str, display_item: str) -> QualificationAuditOutput:
    """生成最终输出 {label, status, details}；任一子项不通过即整体不通过"""
    rows: List[Dict[str, Any]] = []
    for index, item in enumerate(details, start=1):
        item_status: str = first_str(item.get("subStatus"))
        sub_status: str = (
            "不通过" if item_status == "不通过" else ("待确认" if item_status == "待确认" else "通过")
        )
        rows.append({
            "index": index,
            "reviewContent": first_str(item.get("reviewContent")),
            "reviewValue": first_str(item.get("reviewValue")) or seal_value,
            "subStatus": sub_status,
            "summary": first_str(item.get("summary")),
        })
    if not rows:
        rows = [{
            "index": 1,
            "reviewContent": "/".join([display_domain, display_item, _UNKNOWN_PARAM]),
            "reviewValue": seal_value,
            "subStatus": "待确认",
            "summary": "未抽取到可审核的检测参数，无法核验资质范围，判待确认，建议人工复核",
        }]
    has_fail: bool = any(item.get("subStatus") == "不通过" for item in rows)
    has_pending: bool = any(item.get("subStatus") == "待确认" for item in rows)
    status: str = "不通过" if has_fail else ("待确认" if has_pending else "通过")
    fail_count: int = len([item for item in rows if item.get("subStatus") == "不通过"])
    pending_count: int = len([item for item in rows if item.get("subStatus") == "待确认"])
    result: Dict[str, Any] = {"label": _LABEL, "status": status, "details": rows}
    logger.info(
        f"资质范围审核输出: status={status} details={len(rows)} 不通过={fail_count} 待确认={pending_count}"
    )
    return QualificationAuditOutput(rptQualificationAudit=result)


def _domain_rows(scope_data: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """从 qualifScopeData.domainSource 读取领域记录"""
    raw: Any = scope_data.get("domainSource")
    result: Dict[str, List[Dict[str, Any]]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            name: str = first_str(key)
            if not name:
                continue
            if isinstance(value, list):
                result[name] = [dict(item) for item in value if isinstance(item, dict)]
    return result


def _resolve_domains(scope_data: Dict[str, Any], domain_rows: Dict[str, List[Dict[str, Any]]],
                     ly_name: str) -> List[str]:
    """确定审核领域：优先 qualifScopeData.domains，缺失时回退记录键"""
    declared: List[str] = []
    raw: Any = scope_data.get("domains")
    if isinstance(raw, list):
        for item in raw:
            name: str = first_str(item)
            if name and name not in declared:
                declared.append(name)
    if declared:
        return declared
    resolved: List[str] = list(domain_rows.keys())
    if not resolved and ly_name:
        resolved = [ly_name]
    return resolved


def _rows_of(domain_rows: Dict[str, List[Dict[str, Any]]], domain: str) -> List[Dict[str, Any]]:
    """按领域读取记录（兼容名称前后缀）"""
    direct: List[Dict[str, Any]] = domain_rows.get(domain, [])
    if direct:
        return direct
    key: str = norm(domain)
    for name, rows in domain_rows.items():
        current: str = norm(name)
        if key and current and (key in current or current in key):
            return rows
    return []


def _group_of(domain: str) -> str:
    """领域分组"""
    name: str = norm(domain)
    if "cnas" in name:
        return _GROUP_CNAS
    if "cma" in name:
        return _GROUP_CMA
    if "公路" in name:
        return _GROUP_HIGHWAY
    if "水运" in name:
        return _GROUP_WATERWAY
    if "水利" in name:
        return _GROUP_HYDRAULIC
    if "建设" in name:
        return _GROUP_CONSTRUCTION
    return _GROUP_OTHER


def _split_by_conjunction(text: str) -> List[str]:
    """按「及 / 以及」拆分；仅当连接词两侧均为 ≥2 个汉字时拆分"""
    if not text:
        return []
    return [segment.strip() for segment in _CONJUNCTION_PATTERN.split(text) if segment.strip()]


def _clean_param_name(text: str) -> str:
    """参数名单项清洗：去序号前缀、尾缀「等」、首尾标点；长度 < 2 或为连接词则丢弃"""
    name: str = first_str(text).replace("\u3000", " ").strip()
    if not name:
        return ""
    name = _PARAM_PREFIX_PATTERN.sub("", name).strip()
    for suffix in _PARAM_TAIL_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            name = name[: -len(suffix)].strip()
    name = name.strip(" 　\t:：,，、;；.。·-—_/|")
    if len(name) < 2 or name in _CONJUNCTION_WORDS:
        return ""
    return name


def _split_params(value: Any) -> List[str]:
    """参数拆分：字符串按分隔符 + 「及/以及」拆分，list 逐元素递归拆分，逐项清洗（未去重）"""
    if isinstance(value, list):
        items: List[str] = []
        for element in value:
            items.extend(_split_params(element))
        return items
    if not isinstance(value, str):
        return []
    names: List[str] = []
    for chunk in _PARAM_SPLIT_PATTERN.split(value):
        for piece in _split_by_conjunction(chunk):
            name: str = _clean_param_name(piece)
            if name:
                names.append(name)
    return names


def _split_text(value: Any) -> List[str]:
    """字符串/列表统一转为文本片段"""
    if isinstance(value, list):
        return [first_str(item) for item in value if first_str(item)]
    if isinstance(value, str):
        return [item.strip() for item in _SPLIT_PATTERN.split(value) if item.strip()]
    return []


def _collect_text(source: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    """按多个字段收集文本"""
    values: List[str] = []
    for key in keys:
        values.extend(_split_text(source.get(key)))
    return " ".join(values)


def _dedupe_params(values: List[str]) -> List[str]:
    """参数去重：原文精确 + 归一化两级去重，保留首次出现的原文并保序"""
    params: List[str] = []
    seen: set[str] = set()
    for item in values:
        name: str = first_str(item)
        if not name:
            continue
        token: str = norm(name) or name
        if token in seen:
            continue
        seen.add(token)
        params.append(name)
    return params


def _collect_param_candidates(report_data: Dict[str, Any],
                              cover_data: Dict[str, Any]) -> Tuple[List[str], str]:
    """按三级兜底收集检测参数，返回 (参数列表, 命中层级)

    取值顺序（逐级取第一个非空，不跨级合并；同级内正文与封面合并后去重）：
    1) 检测参数（paramName 等）→ 2) 检测内容（contentName 等）→ 3) 检测项目/鉴定项目（archivesName 等）
    三级都为空时返回 ([], 无)，由调用方按通过处理并留痕。
    """
    levels: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        (_PARAM_LEVEL_PARAM, _PARAM_KEYS),
        (_PARAM_LEVEL_CONTENT, _CONTENT_PARAM_KEYS),
        (_PARAM_LEVEL_ITEM, _ITEM_PARAM_KEYS),
    )
    for level, keys in levels:
        raw_values: List[str] = []
        for source in (report_data, cover_data):
            if not isinstance(source, dict):
                continue
            for key in keys:
                raw_values.extend(_split_params(source.get(key)))
        params: List[str] = _dedupe_params(raw_values)
        if params:
            if level != _PARAM_LEVEL_PARAM:
                logger.info("资质范围审核：检测参数缺失，参数取自「%s」兜底（共 %d 条）", level, len(params))
            return params, level
    return [], _PARAM_LEVEL_NONE


def _item_hint(report_data: Dict[str, Any], cover_data: Dict[str, Any],
               origin_data: Dict[str, Any], entrust_data: Dict[str, Any]) -> str:
    """检测项目兜底取值：报告 → 封面 → 原始记录 → 委托单 → 检测项目列表首个"""
    for source in (report_data, cover_data, origin_data, entrust_data):
        value: str = first_str(source.get("archivesName")) or first_str(source.get("检测项目"))
        if value:
            return value
    for source in (report_data, cover_data, origin_data):
        for key in _TEST_ITEM_KEYS:
            for item in _split_params(source.get(key)):
                name: str = first_str(item)
                if name:
                    return name
    return _UNKNOWN_ITEM


def _parse_standard(text: str) -> List[Dict[str, str]]:
    """解析检测依据文本为标准条目"""
    tokens: List[str] = [item.strip() for item in _SPLIT_PATTERN.split(text) if item.strip()]
    entries: List[Dict[str, str]] = []
    for token in tokens:
        match = _STD_CODE_PATTERN.search(token)
        if match:
            entries.append({"编号": match.group(0).strip(), "名称": token})
        else:
            entries.append({"编号": "", "名称": token})
    return entries


def _collect_standards(report_data: Dict[str, Any], origin_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """收集报告与原始记录的检测依据（结构化 detectionStandards + 文本兜底）"""
    entries: List[Dict[str, str]] = []
    seen: set = set()

    def _push(code: str, name: str) -> None:
        key: str = f"{code}|{name}"
        if (code or name) and key not in seen:
            seen.add(key)
            entries.append({"编号": code, "名称": name})

    for source in (report_data, origin_data):
        raw: Any = source.get("detectionStandards")
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    _push(
                        first_str(item.get("code")) or first_str(item.get("编号")) or first_str(item.get("std_no")),
                        first_str(item.get("name")) or first_str(item.get("名称")) or first_str(item.get("std_name")),
                    )
                else:
                    for entry in _parse_standard(first_str(item)):
                        _push(entry.get("编号", ""), entry.get("名称", ""))
        for entry in _parse_standard(_collect_text(source, _STD_KEYS)):
            _push(entry.get("编号", ""), entry.get("名称", ""))
    return entries


def _parse_date(value: Any) -> Optional[date]:
    """解析日期"""
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        match = _DATE_PATTERN.search(value)
        if not match:
            return None
        numbers = re.findall(r"\d+", match.group(0))
        if len(numbers) < 3:
            return None
        try:
            return date(int(numbers[0]), int(numbers[1]), int(numbers[2]))
        except ValueError:
            return None
    return None


def _pick_date(primary: Dict[str, Any], secondary: Dict[str, Any],
               keys: Tuple[str, ...]) -> Optional[date]:
    """按优先级取日期"""
    for source in (primary, secondary):
        parsed: Optional[date] = _parse_date(_collect_text(source, keys))
        if parsed:
            return parsed
    return None


def _param_variants(param: str) -> List[str]:
    """参数匹配变体：完整文本 + 去括号主干（展示保留括号原文，匹配两者都尝试）"""
    variants: List[str] = []
    text: str = first_str(param)
    if text:
        variants.append(text)
        stripped: str = _BRACKET_PATTERN.sub("", text).strip()
        if stripped and stripped != text:
            variants.append(stripped)
    return variants


def _row_param_tokens(row: Dict[str, Any]) -> List[str]:
    """资质记录中的检测参数集合（用与报告侧相同的规则拆分，解决「细度、凝结时间」整串比对不上）"""
    tokens: List[str] = []
    for key in _ROW_PARAM_KEYS:
        tokens.extend(_split_params(row.get(key)))
    return tokens


def _param_hit(param: str, tokens: List[str]) -> bool:
    """报告参数是否命中资质参数集合

    命中规则（全部基于 norm 归一化）：
    1) 完全一致；
    2) 报告参数「正向包含」资质参数（如报告「水泥胶砂抗压强度」包含资质「抗压强度」），
       且资质参数 ≥2 字、长度差 ≤ _PARAM_CONTAIN_MAX_DIFF；
    3) 反向包含（报告参数更短，如报告「强度」⊂ 资质「抗压强度」）**不算命中**，避免粗匹配漏报。
    """
    variants: List[str] = _param_variants(param)
    if not variants:
        return False
    for token in tokens:
        token_norm: str = norm(token)
        if not token_norm:
            continue
        for variant in variants:
            variant_norm: str = norm(variant)
            if not variant_norm:
                continue
            if variant_norm == token_norm:
                return True
            if (
                len(token_norm) >= 2
                and token_norm in variant_norm
                and len(variant_norm) - len(token_norm) <= _PARAM_CONTAIN_MAX_DIFF
            ):
                return True
    return False


def _row_param(row: Dict[str, Any]) -> str:
    """资质记录中的检测参数（兼容中英文键）"""
    for key in _ROW_PARAM_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_item(row: Dict[str, Any]) -> str:
    """资质记录中的检测项目（兼容中英文键）"""
    for key in _ROW_ITEM_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_level(row: Dict[str, Any]) -> str:
    """资质记录中的资质级别"""
    for key in _ROW_LEVEL_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_std_no(row: Dict[str, Any]) -> str:
    """资质记录中的标准编号"""
    for key in _ROW_STD_NO_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_std_name(row: Dict[str, Any]) -> str:
    """资质记录中的标准名称"""
    for key in _ROW_STD_NAME_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_start(row: Dict[str, Any]) -> str:
    """资质记录中的有效期起"""
    for key in _ROW_START_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _row_end(row: Dict[str, Any]) -> str:
    """资质记录中的有效期止"""
    for key in _ROW_END_KEYS:
        value: str = first_str(row.get(key))
        if value:
            return value
    return ""


def _match_param_rows(rows: List[Dict[str, Any]], param: str) -> List[Dict[str, Any]]:
    """匹配参数对应的资质记录：资质侧参数先拆成集合，再与报告参数做参数级比对"""
    matched: List[Dict[str, Any]] = []
    for row in rows:
        tokens: List[str] = _row_param_tokens(row)
        if not tokens:
            continue
        if _param_hit(param, tokens):
            matched.append(row)
    return matched


def _is_unapplied(row: Dict[str, Any]) -> bool:
    """判断是否未申请"""
    level: str = _row_level(row)
    return any(level.startswith(prefix) for prefix in _UNAPPLIED_PREFIXES)


def _row_matches_standard(row: Dict[str, Any], standards: List[Dict[str, str]]) -> bool:
    """资质记录标准与报告检测依据匹配"""
    row_code: str = norm(_row_std_no(row))
    row_name: str = norm(_row_std_name(row))
    for entry in standards:
        code: str = norm(entry.get("编号"))
        name: str = norm(entry.get("名称"))
        if row_code and code and row_code == code:
            return True
        if row_name and name and (row_name in name or name in row_name):
            return True
        if row_code and name and row_code in name:
            return True
    return False




