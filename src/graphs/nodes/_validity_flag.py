"""三个有效性标记（InvalidRpt / InvalidEntrust / InvalidOrigin）的统一读取工具。

顶层 status 契约：
- InvalidRpt：      "0" 正常 / "1" 未获取到报告文件 / "2" 报告文件无效
- InvalidEntrust：  "0" 正常 / "1" 未获取到委托单文件 / "2" 委托单无效
- InvalidOrigin：   "0" 已获取原始记录（有效性看 fileItem） / "1" 未获取到原始记录（无 fileItem 键）
  - InvalidOrigin.fileItem[].itemStatus："0" 该文件正常 / "1" 该文件无效

防御约定：空串 / 解析失败 / 非字典 / status 不在取值域内，一律视为「正常·不适用」，
不跳过审核、不剔除数据，避免上游异常时误把全部数据清空。
"""
import json
from typing import Any, Dict, List

# 顶层 status 取值
FLAG_VALID: str = "0"
FLAG_NOT_FOUND: str = "1"
FLAG_BROKEN: str = "2"

# InvalidOrigin.fileItem[].itemStatus 取值
ITEM_VALID: str = "0"
ITEM_BROKEN: str = "1"

# 两个「单份文件」标记（InvalidRpt / InvalidEntrust）的未获取文案
MSG_NO_REPORT: str = "未获取到报告文件"
MSG_NO_ENTRUST: str = "未获取到委托单文件"
MSG_RPT_INVALID: str = "报告文件无效"
MSG_ENTRUST_INVALID: str = "委托单无效"
# InvalidOrigin 仅在顶层表达「未获取到」，无效信息下沉到 fileItem
MSG_NO_ORIGIN: str = "未获取到原始记录"

_KNOWN_STATES: tuple = (FLAG_VALID, FLAG_NOT_FOUND, FLAG_BROKEN)


def read_flag_payload(raw: Any) -> Dict[str, Any]:
    """把 JSON 字符串 / 字典安全解析为字典，失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    text: str = raw.strip()
    if not text:
        return {}
    try:
        payload: Any = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def read_flag_status(raw: Any) -> str:
    """读取顶层 status：返回 "0"/"1"/"2"；缺失或非法值返回空串（表示未判定）"""
    payload: Dict[str, Any] = read_flag_payload(raw)
    status: str = str(payload.get("status", "") or "").strip()
    return status if status in _KNOWN_STATES else ""


def _is_pair_broken(raw: Any) -> bool:
    """InvalidRpt / InvalidEntrust 通用判定：status 为 "1"（未获取到）或 "2"（无效）"""
    return read_flag_status(raw) in (FLAG_NOT_FOUND, FLAG_BROKEN)


def is_rpt_broken(raw: Any) -> bool:
    """报告侧是否不可用：未获取到报告文件（1）或报告文件无效（2）"""
    return _is_pair_broken(raw)


def is_entrust_broken(raw: Any) -> bool:
    """委托单侧是否不可用：未获取到委托单文件（1）或委托单无效（2）"""
    return _is_pair_broken(raw)


def read_origin_file_items(raw: Any) -> List[Dict[str, Any]]:
    """读取 InvalidOrigin.fileItem 列表（非列表、元素非字典均跳过）"""
    payload: Dict[str, Any] = read_flag_payload(raw)
    items: Any = payload.get("fileItem")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def origin_missing(raw: Any) -> bool:
    """是否未获取到原始记录：status == "1"（该形态不带 fileItem）"""
    return read_flag_status(raw) == FLAG_NOT_FOUND


def origin_all_invalid(raw: Any) -> bool:
    """是否「全部原始记录文件均无效」：status == "0" 且 fileItem 非空且全部 itemStatus == "1"

    新契约下顶层 status 只表达「有没有拿到文件」，全部无效时 status 仍为 "0"，
    因此下游必须用本函数复合判定，否则会漏清空、把无效数据送进审核。
    """
    if read_flag_status(raw) != FLAG_VALID:
        return False
    items: List[Dict[str, Any]] = read_origin_file_items(raw)
    if not items:
        return False
    for item in items:
        item_status: str = str(item.get("itemStatus", "") or "").strip()
        if item_status != ITEM_BROKEN:
            return False
    return True


def origin_broken(raw: Any) -> bool:
    """原始记录侧是否整体不可用（未获取到 或 全部文件无效），用于全量清空判定"""
    return origin_missing(raw) or origin_all_invalid(raw)


def origin_invalid_indices(raw: Any) -> List[int]:
    """读取无效文件序号列表：fileItem 中 itemStatus == "1" 的 fileIndex"""
    invalid: List[int] = []
    for item in read_origin_file_items(raw):
        item_status: str = str(item.get("itemStatus", "") or "").strip()
        if item_status != ITEM_BROKEN:
            continue
        try:
            invalid.append(int(item.get("fileIndex", 0) or 0))
        except (TypeError, ValueError):
            continue
    return invalid


def origin_file_indices(raw: Any) -> List[int]:
    """读取 fileItem 中的全部文件序号"""
    indices: List[int] = []
    for item in read_origin_file_items(raw):
        try:
            indices.append(int(item.get("fileIndex", 0) or 0))
        except (TypeError, ValueError):
            continue
    return indices
