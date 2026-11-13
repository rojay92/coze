"""委托单字段契约与有效性判定（供「委托单数据提取」「委托单基础数据抽取」节点共享）

字段清单与下游多源数据审核子维度保持一致：标准 24 字段固定下发，缺失补空串。
"""
import json
import logging
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)

# 委托单标准输出字段（target_key, 取值候选键）——按业务约定固定下发，缺失补空串
ENTRUST_STANDARD_FIELDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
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
REQUIRED_ENTRUST_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("engNameNew", "工程名称"),
    ("entrustUnit", "委托单位"),
    ("entrustDate", "委托日期"),
    ("parName", "检测项目"),
)

# 视为「空」的占位值（委托单常用占位符，避免被误判为有效数据）
BLANK_PLACEHOLDERS: Tuple[str, ...] = (
    "-",
    "--",
    "—",
    "无",
    "暂无",
    "不适用",
    "n/a",
    "null",
    "none",
    "未提供",
)

# InvalidEntrust 文案（与 InvalidRpt/InvalidOrigin 口径对齐）
NO_ENTRUST_MESSAGE: str = "未获取到委托单"
INVALID_ENTRUST_MESSAGE: str = "委托单无效"
VALID_ENTRUST_MESSAGE: str = "正常"


def to_text(value: Any) -> str:
    """将字段值归一为字符串（容器取名称或顿号拼接，避免下游类型漂移）"""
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
            text: str = to_text(item)
            if text and text not in texts:
                texts.append(text)
        return "、".join(texts)
    if isinstance(value, dict):
        for key in ("name", "value", "text", "label"):
            text: str = to_text(value.get(key))
            if text:
                return text
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def normalize_for_check(value: Any) -> str:
    """判空归一：转文本后去首尾空格，占位符（- / 无 / null 等）统一视为空"""
    text: str = to_text(value)
    return "" if text.strip().lower() in BLANK_PLACEHOLDERS else text.strip()


def normalize_entrust(merged: Dict[str, Any]) -> Dict[str, Any]:
    """按标准字段清单重建委托单数据：标准字段固定下发（缺失为空串），其余 ASCII 兼容键原样保留"""
    normalized: Dict[str, Any] = {}
    for target, candidates in ENTRUST_STANDARD_FIELDS:
        text: str = ""
        for key in candidates:
            text = normalize_for_check(merged.get(key))
            if text:
                break
        normalized[target] = text

    known_targets: List[str] = [item[0] for item in ENTRUST_STANDARD_FIELDS]
    for key, value in merged.items():
        if not isinstance(key, str):
            continue
        if key in known_targets or not key.isascii():
            continue
        normalized[key] = value
    return normalized


def judge_invalid_entrust(
    entrust_data: Dict[str, Any], has_text: bool
) -> Tuple[str, List[str]]:
    """判定委托单有效性（本函数只产出 0/2 两态，1 由入参校验负责）

    - 委托单无效 {"status":"2","message":"委托单无效"}：委托单文本为空（文件不存在文本层/解析失败）、
      大模型未抽到任何数据、或缺少必填字段（工程名称 engNameNew、委托单位 entrustUnit、
      委托日期 entrustDate、检测项目 parName）任一。
    - 正常 {"status":"0","message":"正常"}：文本可用且必填字段齐全。

    返回 (InvalidEntrust JSON 字符串, 缺失的必填字段 key 列表)
    """
    missing_fields: List[str] = []
    for key, _name in REQUIRED_ENTRUST_FIELDS:
        if not normalize_for_check(entrust_data.get(key)):
            missing_fields.append(key)

    if not has_text or not entrust_data or missing_fields:
        flag: Dict[str, str] = {"status": "2", "message": INVALID_ENTRUST_MESSAGE}
        return json.dumps(flag, ensure_ascii=False), missing_fields

    valid: Dict[str, str] = {"status": "0", "message": VALID_ENTRUST_MESSAGE}
    return json.dumps(valid, ensure_ascii=False), missing_fields
