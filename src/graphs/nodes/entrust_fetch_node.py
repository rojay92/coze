"""委托单获取节点：调用 LIMS 系统接口(type=5)按报告编号获取委托单结构化数据"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EntrustFetchInput, EntrustFetchOutput
from graphs.nodes._lims_system_helper import fetch_entrust_detail

logger = logging.getLogger(__name__)

# LIMS 委托单返回的中文 key → 内部英文驼峰 key 映射（保留历史兼容字段，供下游审核维度读取）
_LIMS_TO_EN: Dict[str, str] = {
    "委托编号": "entrustNo",
    "工程名称": "projectName",
    "委托单位": "entrustUnit",
    "检测机构": "testUnit",
    "参建单位": "constructionUnits",
    "检测项目": "archivesName",
    "检测依据": "detectionStandards",
    "检测参数": "testParams",
    "委托日期": "entrustDate",
}

# 委托单标准输出字段（target_key, 取值候选键）——按业务约定固定下发，缺失补空串
_ENTRUST_STANDARD_FIELDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("engNameNew", ("engNameNew", "工程名称", "projectName", "engName")),
    ("constructionUnit", ("constructionUnit", "施工单位")),
    ("buildUnit", ("buildUnit", "建设单位")),
    ("supervisionUnit", ("supervisionUnit", "监理单位")),
    ("entrustUnit", ("entrustUnit", "委托单位")),
    ("entrustDate", ("entrustDate", "委托日期")),
    ("entrustSign", ("entrustSign", "委托人", "委托方")),
    ("entrustPhone", ("entrustPhone", "委托人电话", "联系电话", "电话")),
    ("receiverSign", ("receiverSign", "收样人")),
    ("sampleReceiveTime", ("sampleReceiveTime", "收样日期")),
    ("partSampleNumber", ("partSampleNumber", "样品序号", "sampleNo")),
    ("parName", ("parName", "检测项目", "archivesName", "testParams", "testItem")),
    ("sampleName", ("sampleName", "样品名称")),
    ("specificationModel", ("specificationModel", "规格型号")),
    ("batchEntrance", ("batchEntrance", "批号", "batchNo")),
    ("sampleAmount", ("sampleAmount", "样品数量")),
    ("productQualityLevel", ("productQualityLevel", "产品质量等级")),
    ("sampleShape", ("sampleShape", "样品形态")),
    ("representativeParts", ("representativeParts", "样品代表部位")),
    ("manufacturer", ("manufacturer", "生产单位")),
    ("entryBatch", ("entryBatch", "进场批量")),
    ("maintenanceConditions", ("maintenanceConditions", "养护条件")),
    ("agePeriod", ("agePeriod", "龄期")),
    ("moldingDate", ("moldingDate", "成型日期")),
)

# 委托单必填字段：(内部 key, 业务名称)，缺失任一即判委托单无效
_REQUIRED_ENTRUST_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("engNameNew", "工程名称"),
    ("entrustUnit", "委托单位"),
    ("entrustDate", "委托日期"),
    ("parName", "检测项目"),
)

# 视为「空」的占位值（LIMS 常用占位符，避免被误判为有效数据）
_BLANK_PLACEHOLDERS: Tuple[str, ...] = ("-", "--", "—", "无", "暂无", "不适用", "n/a", "null", "none", "未提供")

# InvalidEntrust 的两种无效文案（与 InvalidRpt/InvalidOrigin 的空数据/无效形态口径对齐）
_NO_ENTRUST_MESSAGE: str = "未获取到委托单文件"
_INVALID_ENTRUST_MESSAGE: str = "委托单无效"
_VALID_ENTRUST_MESSAGE: str = "正常"

# 上游入参校验标记中「未获取到委托单」的识别关键字（委托单文件未传时的文案）
_NO_ENTRUST_KEYWORD: str = "未获取到委托单"


def _to_english_keys(structured: Dict[str, Any]) -> Dict[str, Any]:
    """将 LIMS 返回的中文 key 映射为内部英文驼峰 key；未知 key 原样保留"""
    result: Dict[str, Any] = {}
    for k, v in structured.items():
        result[_LIMS_TO_EN.get(k, k)] = v
    return result


def _to_text(value: Any) -> str:
    """将字段值归一为字符串（容器取名称或逗号拼接，避免下游类型漂移）"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        texts: List[str] = []
        for item in value:
            text: str = _to_text(item)
            if text and text not in texts:
                texts.append(text)
        return "、".join(texts)
    if isinstance(value, dict):
        for key in ("name", "value", "text", "label"):
            text: str = _to_text(value.get(key))
            if text:
                return text
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _normalize_entrust(merged: Dict[str, Any]) -> Dict[str, Any]:
    """按标准字段清单重建委托单数据：标准字段固定下发（缺失为空串），其余兼容键原样保留"""
    normalized: Dict[str, Any] = {}
    for target, candidates in _ENTRUST_STANDARD_FIELDS:
        text: str = ""
        for key in candidates:
            text = _to_text(merged.get(key))
            if text:
                break
        normalized[target] = text

    known_targets: List[str] = [item[0] for item in _ENTRUST_STANDARD_FIELDS]
    for key, value in merged.items():
        if key in known_targets or not key.isascii():
            continue
        normalized[key] = value
    return normalized


def _normalize_for_check(value: Any) -> str:
    """判空归一：转文本后去掉首尾空格，占位符（- / 无 / null 等）统一视为空"""
    text: str = _to_text(value)
    return "" if text.strip().lower() in _BLANK_PLACEHOLDERS else text


def _judge_invalid_entrust(entrust_data: Dict[str, Any], fetch_status: str) -> Tuple[str, List[str]]:
    """判定委托单有效性，status 三态：0=正常 / 1=未获取到委托单文件 / 2=委托单无效

    - 未获取到委托单文件（{"status":"1","message":"未获取到委托单文件"}）：
      接口调用失败（fetch_status=error，含返回了数据）或接口未返回任何委托单数据（无字段）。
    - 委托单无效（{"status":"2","message":"委托单无效"}）：
      接口返回了字段但数据全空（全部为 - / 无 / null 等占位符），或缺少必填字段
      （工程名称 engNameNew、委托单位 entrustUnit、委托日期 entrustDate、检测项目 parName）。
    - 正常：{"status":"0","message":"正常"}

    返回 (InvalidEntrust JSON 字符串, 缺失的必填字段 key 列表)
    """
    missing_fields: List[str] = []
    for key, _name in _REQUIRED_ENTRUST_FIELDS:
        if not _normalize_for_check(entrust_data.get(key)):
            missing_fields.append(key)
    # 接口失败或接口未返回任何数据：均属「未获取到委托单文件」
    if fetch_status == "error" or not entrust_data:
        flag: Dict[str, str] = {"status": "1", "message": _NO_ENTRUST_MESSAGE}
        return json.dumps(flag, ensure_ascii=False), missing_fields
    # 有返回数据但不可用（数据全空 / 缺必填字段）：委托单无效
    invalid: bool = bool(missing_fields)
    result: Dict[str, str] = {
        "status": "2" if invalid else "0",
        "message": _INVALID_ENTRUST_MESSAGE if invalid else _VALID_ENTRUST_MESSAGE,
    }
    return json.dumps(result, ensure_ascii=False), missing_fields


def _flag_status(flag_text: Any) -> str:
    """解析 InvalidEntrust 标记 JSON 字符串，取出 status（解析失败返回空串）"""
    raw_text: str = _to_text(flag_text).strip()
    if not raw_text:
        return ""
    try:
        parsed: Any = json.loads(raw_text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    return _to_text(parsed.get("status")).strip()


def _upstream_missing_entrust_flag(flag_text: Any) -> str:
    """取上游（入参校验）写入的「未获取到委托单」标记原文，无可沿用时返回空串

    入参校验在未传委托单文件（entrustfiles 为空）时写入
    {"status":"0","message":"未获取到委托单"}；LIMS 也没取到可用委托单时沿用该文案，
    避免被本节点的通用文案「未获取到委托单文件」覆盖，保证开始节点缺失委托单文件可被下游识别。
    """
    raw_text: str = _to_text(flag_text).strip()
    if not raw_text:
        return ""
    try:
        parsed: Any = json.loads(raw_text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    message: str = _to_text(parsed.get("message")).strip()
    if not message or message == _VALID_ENTRUST_MESSAGE:
        return ""
    return raw_text if _NO_ENTRUST_KEYWORD in message else ""


def entrust_fetch_node(state: EntrustFetchInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustFetchOutput:
    """
    title: 委托单获取(LIMS)
    desc: 调用 LIMS 系统接口(type=5，请求体 {"reportCode": 报告编号})按报告编号获取委托单数据（出参 entrustInfo），并按业务约定标准字段（engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate）下发，供多源数据审核子维度使用；同时输出委托单有效性标记 InvalidEntrust（status 三态：0=正常 / 1=未获取到委托单文件 / 2=委托单无效），两种不可用形态：①未获取到委托单文件 {"status":"1","message":"未获取到委托单文件"}——LIMS 接口调用失败（status=error）或接口未返回任何委托单数据；②委托单无效 {"status":"2","message":"委托单无效"}——有返回数据但数据全空（字段全为 -/无/null 等占位符）或缺少必填字段（工程名称 engNameNew、委托单位 entrustUnit、委托日期 entrustDate、检测项目 parName）任一；正常时输出 {"status":"0","message":"正常"}。下游委托单相关一致性审核维度据此跳过；entrustFetchStatus.missingFields 记录缺失的必填字段 key。**入参未传委托单文件**（入参校验已写 {"status":"0","message":"未获取到委托单"}）且 LIMS 也未取到可用委托单时，沿用该入参标记文案，不做覆盖。
    integrations: LIMS系统数据获取
    """
    _ = config
    _ = runtime.context

    report_no: str = state.reportNo or ""
    detail: Dict[str, Any] = fetch_entrust_detail(report_no or None)
    raw_obj: Any = detail.get("data")
    raw: Dict[str, Any] = raw_obj if isinstance(raw_obj, dict) else {}
    fetch_status: str = str(detail.get("status") or "error")
    fetch_message: str = str(detail.get("message") or "")

    if fetch_status != "ok" or not raw:
        logger.warning(
            "委托单获取(LIMS)未返回结构化数据，status=%s, message=%s, reportNo=%s",
            fetch_status,
            fetch_message,
            report_no,
        )

    merged: Dict[str, Any] = _to_english_keys(raw)
    entrust_data: Dict[str, Any] = _normalize_entrust(merged) if raw else {}

    invalid_entrust: str
    missing_fields: List[str]
    invalid_entrust, missing_fields = _judge_invalid_entrust(entrust_data, fetch_status)

    # 入参未传委托单文件（上游已标记「未获取到委托单」）且 LIMS 也没取到可用委托单：沿用上游标记文案
    upstream_flag: str = _upstream_missing_entrust_flag(state.InvalidEntrust)
    if upstream_flag and _flag_status(invalid_entrust) == "1":
        logger.info(
            "委托单获取(LIMS): 入参未传委托单文件，沿用上游标记 InvalidEntrust=%s",
            upstream_flag,
        )
        invalid_entrust = upstream_flag

    logger.info(
        "委托单获取(LIMS)完成: reportNo=%s, status=%s, 非空字段=%s, 缺失必填字段=%s, InvalidEntrust=%s",
        report_no,
        fetch_status,
        [k for k, v in entrust_data.items() if _to_text(v)],
        missing_fields,
        invalid_entrust,
    )
    return EntrustFetchOutput(
        entrustData=entrust_data,
        entrustFetchStatus={
            "status": fetch_status,
            "message": fetch_message,
            "reportNo": report_no,
            "missingFields": missing_fields,
        },
        InvalidEntrust=invalid_entrust,
    )
