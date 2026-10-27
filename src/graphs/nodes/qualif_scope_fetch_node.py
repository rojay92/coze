"""资质范围获取节点：按报告印章映射领域（dzm_lyName_mapping），再逐个领域调用 dzm_qualification_search 拉取资质范围"""
import os
import re
import json
import time
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import requests
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualifScopeFetchInput, QualifScopeFetchOutput

logger = logging.getLogger(__name__)

# 资源库工作流：领域映射（mapping_tbl，入参 lyName → 出参 output）
_WF_LYNAME_MAPPING: str = os.getenv("QUALIF_LYNAME_MAPPING_WORKFLOW_ID", "7699753218885156899")
# 资源库工作流：资质范围检索（入参 domain → 出参 output 数组）
_WF_QUALIFICATION: str = os.getenv("QUALIF_SCOPE_WORKFLOW_ID", "7698428027038056498")

_MAPPING_TIMEOUT: int = 60
_QUALIFICATION_TIMEOUT: int = 60
_MAX_WORKERS: int = 4

# 固定印章规则：印章关键字（归一化后）→ 领域
_SEAL_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("交检桥隧", "交检公甲", "交检公"), "公路工程"),
    (("湘SJC结乙", "湘SJC材乙", "湘SC结乙", "湘SC材乙"), "水运工程"),
    (("CNAS",), "CNAS实验室"),
    (("CMA",), "CMA资质认定"),
]
# 通用章：需借助 lyName 经 dzm_lyName_mapping 判定建设/水利
_GENERIC_SEAL_KEYS: Tuple[str, ...] = ("检验检测报告专用章", "检测报告专用章", "检验检测报告章", "检测报告章")
# 检测报告章（不含公章）：用于印章组合识别
_REPORT_SEAL_KEYS: Tuple[str, ...] = ("检验检测报告专用章", "检测报告专用章", "检验检测报告章", "检测报告章")
# 领域专用章：仅公路/水运有（建设/水利没有领域专用章，统一盖检测报告章）
_DOMAIN_SEAL_RULES: List[Tuple[Tuple[str, ...], str]] = [
    (("交检桥隧", "交检公甲", "交检公", "公路工程检测专用章"), "公路工程"),
    (("湘SJC结乙", "湘SJC材乙", "湘SC结乙", "湘SC材乙", "水运工程检测专用章"), "水运工程"),
]
# 始终作为参考拉取的资质领域（用于判断范围外参数的 CMA/CNAS 覆盖）
_REFERENCE_DOMAINS: Tuple[str, ...] = ("CMA资质认定", "CNAS实验室")
# 领域展示顺序
_DOMAIN_ORDER: List[str] = ["公路工程", "水运工程", "建设工程", "水利工程", "CNAS实验室", "CMA资质认定"]
# 建设/水利 判定关键字
_CONSTRUCTION_KEYS: Tuple[str, ...] = ("建设", "房建", "市政")
_WATER_KEYS: Tuple[str, ...] = ("水利",)

# 领域映射结果缓存（同一进程内避免重复调用工作流）
_MAPPING_CACHE: Dict[str, Tuple[List[str], Dict[str, Any]]] = {}

# 资质记录字段别名（统一去空格/下划线/连字符后小写比对）
_ALIAS_DOMAIN: List[str] = ["lyname", "lvname", "domain", "field", "detectfield", "business", "领域", "领域名称", "检测领域", "行业领域"]
_ALIAS_ITEM: List[str] = ["testitemname", "testitem", "itemname", "item", "项目", "检测项目", "项目名称", "检测对象"]
_ALIAS_PARAM: List[str] = ["paramname", "param", "parameter", "参数", "检测参数", "参数名称", "检测参数名称"]
_ALIAS_STDNAME: List[str] = ["stdname", "standardname", "std", "标准名称", "标准"]
_ALIAS_STDNO: List[str] = ["stdno", "standardno", "stdcode", "standardcode", "标准编号", "标准号", "标准代号"]
_ALIAS_GRADE: List[str] = ["qualiflevel", "qualificationlevel", "grade", "level", "certtype", "qualificationtype",
                           "资质级别", "级别", "资质类型", "资质等级", "认证类型", "类型"]
_ALIAS_METHOD: List[str] = ["testmethod", "method", "检测方法", "试验方法", "方法"]
_ALIAS_SDATE: List[str] = ["sdate", "startdate", "validdate", "begindate", "有效期起", "起始日期", "开始日期"]
_ALIAS_EDATE: List[str] = ["edate", "enddate", "expiredate", "有效期止", "截止日期", "结束日期"]
_ALIAS_REMARK: List[str] = ["remark", "remarks", "scope", "limit", "limitation", "note",
                            "限制范围", "说明", "备注", "限制", "限制性说明"]

_GRADE_PATTERN: re.Pattern = re.compile(r"CNAS|CMA", re.IGNORECASE)


def _normalize(text: Any) -> str:
    """归一化文本：全角转半角 → 大写 → 去空白与常见分隔符（用于印章关键字匹配）"""
    raw: str = str(text or "")
    converted: List[str] = []
    for char in raw:
        code: int = ord(char)
        if code == 0x3000:
            converted.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            converted.append(chr(code - 0xFEE0))
        else:
            converted.append(char)
    upper: str = "".join(converted).upper()
    return re.sub(r"[\s\-_/·.,，、:：;；()（）\[\]【】]+", "", upper)


def _norm_key(key: Any) -> str:
    """字段名归一化：去空白、下划线、连字符与标点，转小写"""
    if key is None:
        return ""
    text: str = str(key).strip()
    text = re.sub(r"[\s_\-./（）()]+", "", text)
    return text.lower()


def _workflow_run(workflow_id: str, parameters: Dict[str, Any], timeout: int) -> Optional[Any]:
    """调用扣子工作流并返回解析后的 output；失败返回 None"""
    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        logger.warning(f"未配置 COZE_WORKLOAD_API_TOKEN，无法调用工作流 {workflow_id}")
        return None

    base_url: str = os.environ.get("COZE_API_BASE_URL", "https://api.coze.cn").rstrip("/")
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    extra_headers: str = os.environ.get("COZE_EXTRA_HEADERS", "")
    for pair in extra_headers.split(";"):
        pair = pair.strip()
        if "=" in pair:
            key, value = pair.split("=", 1)
            headers[key.strip()] = value.strip()

    payload: Dict[str, Any] = {"workflow_id": workflow_id, "parameters": parameters}
    try:
        response = requests.post(f"{base_url}/v1/workflow/run", headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
        body: Any = response.json()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"工作流调用异常(workflow_id={workflow_id}, params={parameters}): {e}")
        return None

    if not isinstance(body, dict):
        logger.warning(f"工作流返回非字典结构(workflow_id={workflow_id})")
        return None
    if body.get("code") != 0:
        logger.warning(f"工作流返回错误(workflow_id={workflow_id}): {body.get('msg')}")
        return None
    return _parse_output(body.get("data"))


def _parse_output(data: Any) -> Any:
    """逐层解析工作流出参：兼容 JSON 字符串、{"output": ...} 包装与多层嵌套"""
    parsed: Any = data
    for _ in range(4):
        if isinstance(parsed, str):
            text: str = parsed.strip()
            if not text:
                return ""
            try:
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001
                return text
        elif isinstance(parsed, dict) and "output" in parsed:
            parsed = parsed.get("output")
        else:
            break
    return parsed


def _push_name(container: List[str], value: Any) -> None:
    """把单个或列表形式的名称追加到去重列表"""
    if isinstance(value, str):
        text: str = value.strip()
        if text and text not in container:
            container.append(text)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _push_name(container, item)
    elif isinstance(value, dict):
        for item in value.values():
            _push_name(container, item)


def _extract_mapping_names(output: Any) -> List[str]:
    """从 dzm_lyName_mapping 的出参中解析映射后的领域名称（兼容 names/name/领域名称/lyname）"""
    names: List[str] = []
    name_keys: List[str] = ["names", "name", "orgname", "领域名称", "领域", "lyname", "domain"]

    def walk(node: Any, depth: int) -> None:
        if depth > 5 or node is None:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                key_norm: str = _norm_key(key)
                if key_norm in [_norm_key(k) for k in name_keys]:
                    _push_name(names, value)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node[:100]:
                walk(item, depth + 1)
        elif isinstance(node, str):
            text: str = node.strip()
            if not text:
                return
            parts: List[str] = re.split(r"[、,，;；\n]+", text)
            for part in parts:
                _push_name(names, part)

    walk(output, 0)
    return names


def _lookup_mapping_names(ly_name: str) -> Tuple[List[str], Dict[str, Any]]:
    """以 lyName 调用 dzm_lyName_mapping，返回映射后的领域名称与状态"""
    key: str = ly_name.strip()
    status: Dict[str, Any] = {"status": "no_hit", "input": key, "names": [], "used": ""}
    if not key:
        status["status"] = "error"
        status["message"] = "lyName 为空，无法查询领域映射"
        return [], status

    if key in _MAPPING_CACHE:
        cached_names, cached_status = _MAPPING_CACHE[key]
        return list(cached_names), dict(cached_status)

    output: Any = _workflow_run(_WF_LYNAME_MAPPING, {"lyName": key}, _MAPPING_TIMEOUT)
    if output is None:
        status["status"] = "error"
        status["message"] = "领域映射工作流调用失败"
        _MAPPING_CACHE[key] = ([], dict(status))
        return [], status

    names: List[str] = _extract_mapping_names(output)
    if names:
        status["status"] = "ok"
        status["names"] = names
    else:
        status["status"] = "no_hit"
        status["message"] = "领域映射工作流未返回映射结果"
    _MAPPING_CACHE[key] = (list(names), dict(status))
    return names, status


def _match_domains_by_seals(normalized_seals: List[str]) -> Tuple[List[str], Dict[str, List[str]]]:
    """固定印章规则匹配：返回领域列表与领域来源印章"""
    domains: List[str] = []
    source: Dict[str, List[str]] = {}
    for keys, domain in _SEAL_RULES:
        hit_keys: List[str] = []
        for key in keys:
            if any(key in seal for seal in normalized_seals) and key not in hit_keys:
                hit_keys.append(key)
        if hit_keys:
            if domain not in domains:
                domains.append(domain)
            source[domain] = hit_keys
    return domains, source


def _has_generic_seal(normalized_seals: List[str]) -> bool:
    """是否存在通用章（检验检测报告专用章 / 检测报告专用章）"""
    for seal in normalized_seals:
        for key in _GENERIC_SEAL_KEYS:
            if key in seal:
                return True
    return False


def _combo_label(has_cma: bool, has_cnas: bool, has_report: bool, has_domain: bool) -> str:
    """印章组合展示名"""
    parts: List[str] = []
    if has_domain:
        parts.append("领域专用章")
    if has_cma:
        parts.append("CMA")
    if has_cnas:
        parts.append("CNAS")
    if has_report:
        parts.append("检测报告章")
    return "+".join(parts) if parts else "无章"


def _classify_seals(seal_texts: List[str]) -> Dict[str, Any]:
    """印章分类：识别 CMA/CNAS/检测报告章/领域专用章，并给出组合规则"""
    pairs: List[Tuple[str, str]] = []
    for raw in seal_texts:
        normalized: str = _normalize(raw)
        if normalized:
            pairs.append((raw, normalized))

    has_cma: bool = any("CMA" in normalized for _, normalized in pairs)
    has_cnas: bool = any("CNAS" in normalized for _, normalized in pairs)

    report_seals: List[str] = []
    domain_seals: Dict[str, List[str]] = {}
    for raw, normalized in pairs:
        if any(key in normalized for key in _REPORT_SEAL_KEYS):
            if raw not in report_seals:
                report_seals.append(raw)
        for keys, domain in _DOMAIN_SEAL_RULES:
            if any(key in normalized for key in keys):
                bucket: List[str] = domain_seals.setdefault(domain, [])
                if raw not in bucket:
                    bucket.append(raw)

    has_report: bool = bool(report_seals)
    has_domain: bool = bool(domain_seals)

    if has_domain and (has_cma or has_cnas):
        combo_rule: str = "R3b"
    elif has_domain:
        combo_rule = "R3a"
    elif has_cma or has_cnas:
        combo_rule = "R1"
    elif has_report:
        combo_rule = "R2"
    else:
        combo_rule = "M27"

    return {
        "rawSeals": list(seal_texts),
        "hasCma": has_cma,
        "hasCnas": has_cnas,
        "hasReportSeal": has_report,
        "hasDomainSeal": has_domain,
        "reportSeals": report_seals,
        "domainSeals": domain_seals,
        "comboRule": combo_rule,
        "comboLabel": _combo_label(has_cma, has_cnas, has_report, has_domain),
    }


def _resolve_generic_domains(ly_name: str) -> Tuple[List[str], Dict[str, Any]]:
    """通用章领域解析：先经 dzm_lyName_mapping 映射，判定不出建设/水利时回退原始 lyName"""
    names, mapping_status = _lookup_mapping_names(ly_name)

    judged: List[str] = []
    for name in names:
        normalized_name: str = _normalize(name)
        is_construction: bool = any(key in normalized_name for key in _CONSTRUCTION_KEYS)
        is_water: bool = any(key in normalized_name for key in _WATER_KEYS)
        if (is_construction or is_water) and name not in judged:
            judged.append(name)

    if judged:
        mapping_status["used"] = "、".join(judged)
        return judged, mapping_status

    fallback: str = ly_name.strip()
    mapping_status["used"] = fallback
    if names:
        mapping_status["message"] = "映射结果无法判定建设工程/水利工程，已回退原始 lyName"
    return ([fallback] if fallback else []), mapping_status


def _order_domains(domains: List[str]) -> List[str]:
    """领域去重并按固定顺序排序（未知领域保持原始顺序追加在后）"""
    unique: List[str] = []
    for domain in domains:
        text: str = str(domain or "").strip()
        if text and text not in unique:
            unique.append(text)

    ordered: List[str] = []
    for preset in _DOMAIN_ORDER:
        for domain in unique:
            if _normalize(domain) == _normalize(preset) or preset in _normalize(domain):
                if domain not in ordered:
                    ordered.append(domain)
    for domain in unique:
        if domain not in ordered:
            ordered.append(domain)
    return ordered


def _pick(row: Dict[str, Any], aliases: List[str]) -> str:
    """按别名列表从资质记录中取值（第一个非空值）"""
    for alias in aliases:
        if alias in row:
            value: Any = row.get(alias)
            if isinstance(value, list):
                joined: str = "、".join([str(x).strip() for x in value if str(x).strip()])
                if joined:
                    return joined
            elif value is not None and str(value).strip():
                return str(value).strip()
    return ""


def _normalize_row(raw: Any, domain: str) -> Optional[Dict[str, Any]]:
    """将一条原始资质记录归一化为统一字段结构（领域名称缺失时用本次查询领域回填）"""
    if isinstance(raw, dict):
        flat: Dict[str, Any] = {}
        for key, value in raw.items():
            flat[_norm_key(key)] = value
        origin: Dict[str, Any] = raw
    elif isinstance(raw, str):
        text: str = raw.strip()
        if not text:
            return None
        flat = {}
        origin = {"内容": text}
    else:
        return None

    domain_name: str = _pick(flat, _ALIAS_DOMAIN) or domain
    item: str = _pick(flat, _ALIAS_ITEM)
    param: str = _pick(flat, _ALIAS_PARAM)
    std_name: str = _pick(flat, _ALIAS_STDNAME)
    std_no: str = _pick(flat, _ALIAS_STDNO)
    grade: str = _pick(flat, _ALIAS_GRADE)
    method: str = _pick(flat, _ALIAS_METHOD)
    start_date: str = _pick(flat, _ALIAS_SDATE)
    end_date: str = _pick(flat, _ALIAS_EDATE)
    remark: str = _pick(flat, _ALIAS_REMARK)

    # 级别兜底：字段缺失时从整行文本中识别 CMA / CNAS 标识
    if not grade:
        text_all: str = " ".join([str(v) for v in origin.values() if isinstance(v, (str, int, float))])
        grades: List[str] = sorted(set([g.upper() for g in _GRADE_PATTERN.findall(text_all)]))
        grade = "/".join(grades)

    has_value: bool = any([domain_name, item, param, std_name, std_no, grade, method, start_date, end_date, remark])
    if not has_value:
        return None

    return {
        "领域名称": domain_name,
        "检测项目": item,
        "检测参数": param,
        "标准名称": std_name,
        "标准编号": std_no,
        "资质级别": grade,
        "检测方法": method,
        "有效期起": start_date,
        "有效期止": end_date,
        "限制范围": remark,
        "原始记录": origin,
    }


def _call_qualification_workflow(domain: str) -> Optional[List[Any]]:
    """调用资质范围检索工作流，返回原始记录列表；调用失败返回 None，无数据返回空列表"""
    output: Any = _workflow_run(_WF_QUALIFICATION, {"domain": domain}, _QUALIFICATION_TIMEOUT)
    if output is None:
        return None

    rows: Any = output
    if isinstance(rows, dict):
        for key in ("output", "data", "rows", "records", "list", "result"):
            inner: Any = rows.get(key)
            if isinstance(inner, list):
                rows = inner
                break
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except Exception:  # noqa: BLE001
            return []
    if isinstance(rows, list):
        return rows
    return []


def _fetch_domain_rows(domain: str) -> Tuple[str, Optional[List[Any]], int]:
    """拉取单个领域的资质记录：返回 (领域, 原始行, 耗时毫秒)"""
    started_at: float = time.time()
    rows: Optional[List[Any]] = _call_qualification_workflow(domain)
    elapsed_ms: int = int((time.time() - started_at) * 1000)
    return domain, rows, elapsed_ms


def qualif_scope_fetch_node(state: QualifScopeFetchInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualifScopeFetchOutput:
    """
    title: 资质范围获取
    desc: 按报告印章 limsSealData 分类并输出 sealInfo（CMA/CNAS/检测报告章/领域专用章 → R1/R2/R3a/R3b/M27）；再映射领域（交检桥隧/交检公甲→公路工程、湘SJC结乙/湘SJC材乙→水运工程、CNAS→CNAS实验室、CMA→CMA资质认定；通用章经 dzm_lyName_mapping 由 lyName 判定建设工程/水利工程，判定不出时回退原始 lyName；建设/水利无领域专用章），逐个领域调用 dzm_qualification_search 拉取资质范围，并固定追加 CMA/CNAS 参考领域用于范围外参数覆盖判断；单领域失败降级不阻断
    integrations: Coze Workflow（dzm_lyName_mapping / dzm_qualification_search）
    """
    ctx = runtime.context
    del ctx, config

    started_at: float = time.time()
    ly_name: str = (state.lyName or "").strip()
    seal_texts: List[str] = [str(item).strip() for item in (state.limsSealData or []) if str(item).strip()]
    normalized_seals: List[str] = [_normalize(item) for item in seal_texts if _normalize(item)]

    logger.info(f"资质范围获取开始: lyName={ly_name}, seals={seal_texts}")

    seal_info: Dict[str, Any] = _classify_seals(seal_texts)

    domains: List[str] = []
    domain_source: Dict[str, List[str]] = {}
    degraded: bool = False
    mapping_status: Dict[str, Any] = {}

    # 1) 固定印章规则
    fixed_domains, fixed_source = _match_domains_by_seals(normalized_seals)
    for domain in fixed_domains:
        if domain not in domains:
            domains.append(domain)
    domain_source.update(fixed_source)

    # 2) 通用章：经 dzm_lyName_mapping 由 lyName 判定建设/水利，判定不出回退原始 lyName
    if _has_generic_seal(normalized_seals):
        generic_domains, mapping_status = _resolve_generic_domains(ly_name)
        for domain in generic_domains:
            if domain not in domains:
                domains.append(domain)
            sources: List[str] = domain_source.get(domain, [])
            if "generic_seal" not in sources:
                sources.append("generic_seal")
            domain_source[domain] = sources

    # 3) 兜底：印章未命中任何规则时，用原始 lyName 作为领域，避免资质审核整体失效
    if not domains:
        if ly_name:
            domains = [ly_name]
            domain_source[ly_name] = ["fallback:lyName"]
            degraded = True
            logger.warning(f"报告印章未匹配到任何领域规则，已回退 lyName={ly_name}")
        else:
            message: str = "未获取到报告印章且缺少领域名称，无法获取机构资质范围"
            logger.warning(message)
            return QualifScopeFetchOutput(
                domain=[],
                qualifScopeData={"domains": [], "domainSource": {}, "sealSource": {}, "sealInfo": seal_info,
                                 "referenceSource": {}, "referenceStatus": {}, "items": [], "rows": [],
                                 "count": 0, "rawCount": 0},
                qualifScopeStatus={"status": "error", "message": message, "count": 0, "domains": [],
                                   "perDomain": [], "lyNameMapping": mapping_status, "degraded": degraded},
            )

    domains = _order_domains(domains)

    # 4) 查询领域 = 印章映射领域 + CMA/CNAS 参考领域（参考领域用于判断范围外参数覆盖）
    query_domains: List[str] = list(domains)
    for ref_domain in _REFERENCE_DOMAINS:
        if ref_domain not in query_domains:
            query_domains.append(ref_domain)

    raw_results: Dict[str, Tuple[Optional[List[Any]], int]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(_MAX_WORKERS, len(query_domains)))) as pool:
        futures = {pool.submit(_fetch_domain_rows, domain): domain for domain in query_domains}
        for future in as_completed(futures):
            domain: str = futures[future]
            try:
                _, rows, elapsed_ms = future.result()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"领域取数异常(domain={domain}): {e}")
                rows, elapsed_ms = None, 0
            raw_results[domain] = (rows, elapsed_ms)

    # 归一化所有查询领域的记录（含参考领域）
    normalized_results: Dict[str, List[Dict[str, Any]]] = {}
    for domain in query_domains:
        rows, _ = raw_results.get(domain, (None, 0))
        if rows is None:
            normalized_results[domain] = []
            continue
        normalized: List[Dict[str, Any]] = []
        for raw in rows:
            row: Optional[Dict[str, Any]] = _normalize_row(raw, domain)
            if row:
                normalized.append(row)
        normalized_results[domain] = normalized

    all_rows: List[Dict[str, Any]] = []
    domain_rows_map: Dict[str, List[Dict[str, Any]]] = {}
    per_domain: List[Dict[str, Any]] = []
    seen: set = set()
    raw_total: int = 0

    for domain in domains:
        rows, elapsed_ms = raw_results.get(domain, (None, 0))
        if rows is None:
            per_domain.append({"domain": domain, "status": "error", "count": 0, "elapsedMs": elapsed_ms,
                               "message": f"领域「{domain}」资质检索工作流调用失败"})
            logger.warning(f"领域「{domain}」资质检索工作流调用失败")
            continue

        raw_total += len(rows)
        normalized: List[Dict[str, Any]] = []
        for row in normalized_results.get(domain, []):
            signature = (row.get("领域名称"), row.get("检测项目"), row.get("检测参数"),
                         row.get("标准编号"), row.get("资质级别"), row.get("标准名称"))
            if signature in seen:
                continue
            seen.add(signature)
            normalized.append(row)

        all_rows.extend(normalized)
        domain_rows_map[domain] = normalized
        domain_status: str = "ok" if normalized else "empty"
        domain_message: str = (f"领域「{domain}」已获取资质记录 {len(normalized)} 条" if normalized
                               else f"领域「{domain}」未取到资质记录，已跳过该领域比对")
        per_domain.append({"domain": domain, "status": domain_status, "count": len(normalized),
                           "rawCount": len(rows), "elapsedMs": elapsed_ms, "message": domain_message})
        logger.info(f"资质范围获取: domain={domain} raw={len(rows)} normalized={len(normalized)} status={domain_status}")

    # 参考领域（CMA/CNAS）状态：供资质审核判断范围外参数覆盖
    reference_source: Dict[str, List[Dict[str, Any]]] = {}
    reference_status: Dict[str, str] = {}
    for ref_domain in _REFERENCE_DOMAINS:
        ref_rows, _ = raw_results.get(ref_domain, (None, 0))
        if ref_rows is None:
            reference_status[ref_domain] = "error"
            reference_source[ref_domain] = []
        else:
            normalized_ref: List[Dict[str, Any]] = list(normalized_results.get(ref_domain, []))
            reference_source[ref_domain] = normalized_ref
            reference_status[ref_domain] = "ok" if normalized_ref else "empty"

    ok_count: int = sum(1 for item in per_domain if item.get("status") == "ok")
    error_count: int = sum(1 for item in per_domain if item.get("status") == "error")
    if ok_count == len(per_domain):
        overall: str = "ok"
    elif ok_count == 0 and error_count == len(per_domain):
        overall = "error"
    elif ok_count == 0:
        overall = "empty"
    else:
        overall = "partial"

    if overall == "ok":
        message = f"按印章解析出 {len(domains)} 个领域，已全部取到资质记录，共 {len(all_rows)} 条"
    elif overall == "partial":
        message = f"按印章解析出 {len(domains)} 个领域，部分领域取数失败或无数据，共 {len(all_rows)} 条"
    elif overall == "empty":
        message = f"按印章解析出 {len(domains)} 个领域，但均未取到资质记录"
    else:
        message = f"按印章解析出 {len(domains)} 个领域，资质检索工作流全部调用失败"

    if degraded:
        message = f"{message}（印章未命中规则，已回退 lyName）"

    elapsed_ms_total: int = int((time.time() - started_at) * 1000)
    logger.info(f"资质范围获取完成: domains={domains} status={overall} count={len(all_rows)} 耗时 {elapsed_ms_total}ms")

    return QualifScopeFetchOutput(
        domain=domains,
        qualifScopeData={
            "domains": domains,
            "domainSource": domain_rows_map,
            "sealSource": domain_source,
            "sealInfo": seal_info,
            "referenceSource": reference_source,
            "referenceStatus": reference_status,
            "items": per_domain,
            "rows": all_rows,
            "count": len(all_rows),
            "rawCount": raw_total,
        },
        qualifScopeStatus={
            "status": overall,
            "message": message,
            "count": len(all_rows),
            "domains": domains,
            "perDomain": per_domain,
            "lyNameMapping": mapping_status,
            "degraded": degraded,
            "sealInfo": seal_info,
            "referenceStatus": reference_status,
            "elapsedMs": elapsed_ms_total,
        },
    )
