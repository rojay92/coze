"""机构资质范围取数节点：调用资源库工作流 dzm_qualification_search 拉取 qualif_param 数据库中机构已拥有的资质范围"""
import os
import re
import json
import logging
from typing import Any, Dict, List, Optional

import requests
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import QualifScopeFetchInput, QualifScopeFetchOutput

logger = logging.getLogger(__name__)

# 资源库工作流 dzm_qualification_search（资质范围数据库检索）
_WORKFLOW_ID: str = "7698428027038056498"

# 开始节点 5 个必填参数：lyName（领域）+ testitemName（检测项目）+ paramName（检测参数）
# + stdName（标准名称）+ stdNo（标准编号）。
# 本次采用“领域级全量”模式：领域按实际值传入，其余 4 个条件传通配符，由工作流侧 LIKE 过滤返回该领域全部资质记录。
_WILDCARD: str = "%"

# 资质记录字段别名（统一去空格/下划线/连字符后小写比对），兼容中英文列名
_ALIAS_DOMAIN: List[str] = ["lyname", "lvname", "domain", "field", "detectfield", "business", "领域", "领域名称", "检测领域", "行业领域"]
_ALIAS_ITEM: List[str] = ["testitemname", "testitem", "itemname", "item", "项目", "检测项目", "项目名称", "检测对象"]
_ALIAS_PARAM: List[str] = ["paramname", "param", "parameter", "parameterName", "参数", "检测参数", "参数名称", "检测参数名称"]
_ALIAS_STDNAME: List[str] = ["stdname", "standardname", "std", "标准名称", "标准"]
_ALIAS_STDNO: List[str] = ["stdno", "standardno", "stdcode", "standardcode", "标准编号", "标准号", "标准代号"]
_ALIAS_GRADE: List[str] = ["grade", "level", "certtype", "qualificationtype", "qualificationlevel",
                           "资质级别", "级别", "资质类型", "资质等级", "认证类型", "类型"]
_ALIAS_REMARK: List[str] = ["remark", "remarks", "scope", "limit", "limitation", "note",
                            "限制范围", "说明", "备注", "限制", "限制性说明"]

_GRADE_PATTERN: re.Pattern = re.compile(r"CNAS|CMA", re.IGNORECASE)


def _norm_key(key: Any) -> str:
    """字段名归一化：去空白、下划线、连字符与标点，转小写"""
    if key is None:
        return ""
    text: str = str(key).strip()
    text = re.sub(r"[\s_\-./（）()]+", "", text)
    return text.lower()


def _call_qualification_workflow(ly_name: str) -> Optional[List[Any]]:
    """调用资质检索工作流，返回资质记录列表；失败返回 None"""
    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        logger.warning("未配置 COZE_WORKLOAD_API_TOKEN，无法调用资质检索工作流")
        return None

    base_url: str = os.environ.get("COZE_API_BASE_URL", "https://api.coze.cn")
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

    payload: Dict[str, Any] = {
        "workflow_id": _WORKFLOW_ID,
        "parameters": {
            "lyName": ly_name,
            "testitemName": _WILDCARD,
            "paramName": _WILDCARD,
            "stdName": _WILDCARD,
            "stdNo": _WILDCARD,
        },
    }

    try:
        response = requests.post(f"{base_url}/v1/workflow/run", headers=headers, json=payload, timeout=90)
        response.raise_for_status()
        body: Any = response.json()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"资质检索工作流调用异常(lyName={ly_name}): {e}")
        return None

    if not isinstance(body, dict):
        logger.warning("资质检索工作流返回非字典结构")
        return None
    if body.get("code") != 0:
        logger.warning(f"资质检索工作流返回错误: {body.get('msg')}")
        return None
    return _extract_rows(body.get("data"))


def _extract_rows(data: Any) -> List[Any]:
    """从工作流出参中提取资质记录列表，兼容字符串 JSON 与多层嵌套结构"""
    parsed: Any = data
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except Exception:  # noqa: BLE001
            return []

    if isinstance(parsed, list):
        return parsed
    if not isinstance(parsed, dict):
        return []

    for key in ("output", "data", "rows", "records", "list", "result"):
        inner: Any = parsed.get(key)
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except Exception:  # noqa: BLE001
                continue
        if isinstance(inner, list):
            return inner
        if isinstance(inner, dict):
            nested: List[Any] = _extract_rows(inner)
            if nested:
                return nested
    return []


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


def _normalize_row(raw: Any) -> Optional[Dict[str, Any]]:
    """将一条原始资质记录归一化为统一字段结构"""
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
        for key, value in {"内容": text}.items():
            flat[_norm_key(key)] = value
        origin = {"内容": text}
    else:
        return None

    domain: str = _pick(flat, _ALIAS_DOMAIN)
    item: str = _pick(flat, _ALIAS_ITEM)
    param: str = _pick(flat, _ALIAS_PARAM)
    std_name: str = _pick(flat, _ALIAS_STDNAME)
    std_no: str = _pick(flat, _ALIAS_STDNO)
    grade: str = _pick(flat, _ALIAS_GRADE)
    remark: str = _pick(flat, _ALIAS_REMARK)

    # 级别兜底：字段缺失时从整行文本中识别 CMA / CNAS 标识
    if not grade:
        text_all: str = " ".join([str(v) for v in origin.values() if isinstance(v, (str, int, float))])
        grades: List[str] = sorted(set([g.upper() for g in _GRADE_PATTERN.findall(text_all)]))
        grade = "/".join(grades)

    has_value: bool = any([domain, item, param, std_name, std_no, grade, remark])
    if not has_value:
        return None

    return {
        "领域名称": domain,
        "检测项目": item,
        "检测参数": param,
        "标准名称": std_name,
        "标准编号": std_no,
        "资质级别": grade,
        "限制范围": remark,
        "原始记录": origin,
    }


def _fallback_domain(report_data: Any, cover_data: Any = None) -> str:
    """领域名称兜底：优先封面抽取结果，其次报告结构化数据"""
    for source in (cover_data, report_data):
        if not isinstance(source, dict):
            continue
        for key in ("testCategory", "lyName", "领域名称", "检测领域", "domain"):
            value: Any = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(report_data, dict):
        cover: Any = report_data.get("coverData")
        if isinstance(cover, dict):
            for key in ("testCategory", "lyName", "领域名称", "检测领域"):
                value = cover.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return ""


def qualif_scope_fetch_node(state: QualifScopeFetchInput, config: RunnableConfig, runtime: Runtime[Context]) -> QualifScopeFetchOutput:
    """
    title: 机构资质范围取数
    desc: 按领域名称调用资源库工作流(dzm_qualification_search)，从 qualif_param 数据库拉取机构已拥有的资质范围；领域级全量拉取，失败降级为空数据不阻断流程
    integrations: 资源库工作流 dzm_qualification_search
    """
    ctx = runtime.context
    _ = ctx
    _ = config

    domain: str = (state.lyName or "").strip()
    if not domain:
        domain = _fallback_domain(state.reportData, state.coverData)

    if not domain:
        logger.warning("缺少领域名称，跳过机构资质范围取数")
        return QualifScopeFetchOutput(
            qualifScopeData={"domain": "", "rows": [], "count": 0},
            qualifScopeStatus={"status": "error", "message": "缺少领域名称，无法获取机构资质范围", "count": 0},
        )

    raw_rows: Optional[List[Any]] = _call_qualification_workflow(domain)
    if raw_rows is None:
        return QualifScopeFetchOutput(
            qualifScopeData={"domain": domain, "rows": [], "count": 0},
            qualifScopeStatus={"status": "error", "message": "资质检索工作流调用失败，已跳过资质范围比对", "count": 0},
        )

    rows: List[Dict[str, Any]] = []
    seen: set = set()
    for raw in raw_rows:
        row: Optional[Dict[str, Any]] = _normalize_row(raw)
        if not row:
            continue
        signature = (row.get("检测项目"), row.get("检测参数"), row.get("标准编号"), row.get("资质级别"), row.get("标准名称"))
        if signature in seen:
            continue
        seen.add(signature)
        rows.append(row)

    status: str = "ok" if rows else "empty"
    message: str = f"已获取领域「{domain}」资质记录 {len(rows)} 条" if rows else f"领域「{domain}」未取到资质记录（qualif_param 数据库无数据），已跳过资质范围比对"

    logger.info(f"资质范围取数：domain={domain} raw={len(raw_rows)} normalized={len(rows)} status={status}")

    return QualifScopeFetchOutput(
        qualifScopeData={"domain": domain, "rows": rows, "count": len(rows), "rawCount": len(raw_rows)},
        qualifScopeStatus={"status": status, "message": message, "count": len(rows)},
    )
