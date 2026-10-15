"""LIMS 参考数据获取辅助：封装 dzm_lims_http_request_verify 工作流调用，获取人员/仪器/标准/编码规则/资质范围等参考数据"""
import os
import json
import logging
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

_LIMS_WORKFLOW_ID: str = "7696062975732793398"

# LIMS 参考数据类型映射（待 LIMS 工作流扩展后按此对接）
LIMS_TYPE_PERSONNEL: str = "5"
LIMS_TYPE_INSTRUMENT: str = "6"
LIMS_TYPE_STANDARD: str = "7"
LIMS_TYPE_CODING_RULE: str = "8"
LIMS_TYPE_QUALIFICATION: str = "9"


def _call_lims_workflow(type_: str, input_data: str) -> Optional[Dict[str, Any]]:
    """调用 LIMS 工作流并解析返回的 data 字段"""
    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        logger.warning("未配置 COZE_WORKLOAD_API_TOKEN，无法调用 LIMS 工作流")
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

    try:
        response = requests.post(
            f"{base_url}/v1/workflow/run",
            headers=headers,
            json={
                "workflow_id": _LIMS_WORKFLOW_ID,
                "parameters": {
                    "type": type_,
                    "input": input_data,
                },
            },
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"LIMS 工作流调用异常(type={type_}): {e}")
        return None

    if payload.get("code") != 0:
        logger.warning(f"LIMS 工作流返回错误(type={type_}): {payload.get('msg')}")
        return None

    data = payload.get("data", {}) or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None
    if not isinstance(data, dict):
        return None
    return data


def _parse_list_field(data: Optional[Dict[str, Any]], key: str) -> List[Any]:
    """从 LIMS 返回的 data 中解析列表字段，兼容字符串 JSON 与嵌套结构"""
    if not data:
        return []
    raw = data.get(key)
    if raw is None:
        # 兼容 data 内嵌套一层 data 的情况
        inner = data.get("data")
        if isinstance(inner, dict):
            raw = inner.get(key)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    if isinstance(raw, list):
        return raw
    return []


def _parse_dict_field(data: Optional[Dict[str, Any]], key: str) -> Dict[str, Any]:
    """从 LIMS 返回的 data 中解析字典字段，兼容字符串 JSON 与嵌套结构"""
    if not data:
        return {}
    raw = data.get(key)
    if raw is None:
        inner = data.get("data")
        if isinstance(inner, dict):
            raw = inner.get(key)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {}
    if isinstance(raw, dict):
        return raw
    return {}


def fetch_personnel() -> List[Any]:
    """获取人员列表"""
    data = _call_lims_workflow(LIMS_TYPE_PERSONNEL, json.dumps({"dataType": "personnel"}, ensure_ascii=False))
    return _parse_list_field(data, "personnel")


def fetch_instruments() -> List[Any]:
    """获取仪器列表"""
    data = _call_lims_workflow(LIMS_TYPE_INSTRUMENT, json.dumps({"dataType": "instrument"}, ensure_ascii=False))
    return _parse_list_field(data, "instruments")


def fetch_standards() -> List[Any]:
    """获取标准规范列表"""
    data = _call_lims_workflow(LIMS_TYPE_STANDARD, json.dumps({"dataType": "standard"}, ensure_ascii=False))
    return _parse_list_field(data, "standards")


def fetch_coding_rules() -> Dict[str, Any]:
    """获取编码规则"""
    data = _call_lims_workflow(LIMS_TYPE_CODING_RULE, json.dumps({"dataType": "codingRule"}, ensure_ascii=False))
    return _parse_dict_field(data, "codingRules")


def fetch_qualifications() -> List[Any]:
    """获取资质范围列表"""
    data = _call_lims_workflow(LIMS_TYPE_QUALIFICATION, json.dumps({"dataType": "qualification"}, ensure_ascii=False))
    return _parse_list_field(data, "qualifications")


def fetch_all_reference_data(report_no: Optional[str] = None) -> Dict[str, Any]:
    """获取全部 LIMS 参考数据，返回统一结构的 dict

    返回字段与历史 reference_data JSON 结构保持一致，便于下游审核节点直接消费：
    - 人员
    - 仪器设备
    - 标准规范
    - 编码规则
    - 资质范围
    """
    return {
        "人员": fetch_personnel(),
        "仪器设备": fetch_instruments(),
        "标准规范": fetch_standards(),
        "编码规则": fetch_coding_rules(),
        "资质范围": fetch_qualifications(),
    }
