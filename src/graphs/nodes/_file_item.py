"""原始记录逐份审核结果的分组组装工具：统一 fileItem 形态与「取最差」规则"""
import json
from typing import Any, Dict, Iterable, List, Tuple

# 分组结果的固定键名
FILE_ITEM_KEY: str = "fileItem"

# 结论严重度权重：数值越大越差（不通过/不一致 > 待确认 > 通过/一致 > 空/未执行）
_STATUS_RANK: Dict[str, int] = {
    "不通过": 3,
    "不一致": 3,
    "不符合": 3,
    "不合规": 3,
    "不合格": 3,
    "待确认": 2,
    "需确认": 2,
    "无法判定": 2,
    "无法确认": 2,
    "未执行": 2,
    "跳过": 2,
    "通过": 1,
    "一致": 1,
    "符合": 1,
    "合格": 1,
    "": 0,
}

# 待确认的各类历史写法（输出统一为「待确认」）
_PENDING_VALUES: tuple = ("待确认", "需确认", "无法判定", "无法确认", "未执行", "跳过", "未审核")


def _normalize(value: Any) -> str:
    """把历史写法归并为 通过/不通过/待确认（空串保留）"""
    text: str = str(value or "").strip()
    if not text:
        return ""
    if text in _PENDING_VALUES or any(marker in text for marker in _PENDING_VALUES):
        return "待确认"
    if any(marker in text for marker in ("不通过", "不一致", "不符合", "不合规", "不合格", "未通过")):
        return "不通过"
    if any(marker in text for marker in ("通过", "一致", "符合", "合格")):
        return "通过"
    return text


def worst_status(statuses: Iterable[str]) -> str:
    """取多份结论中最差的一个：不通过 > 待确认 > 通过；无有效结论返回空串"""
    worst: str = ""
    worst_rank: int = -1
    for status in statuses:
        text: str = str(status or "").strip()
        rank: int = _STATUS_RANK.get(text, 0)
        if rank > worst_rank:
            worst_rank = rank
            worst = text
    if not worst:
        return ""
    return _normalize(worst)


def build_grouped_result(
    label: str,
    file_items: List[Dict[str, Any]],
    default_status: str = "",
    reason: str = "",
    emit_reason: bool = True,
) -> str:
    """组装按文件分组的审核结果 JSON 字符串

    file_items 每项必须含 fileIndex/fileName/itemStatus，其余字段（details/comparisons 等）原样保留。
    顶层 status 取各份最差，供汇总侧沿用「取最差」逻辑；file_items 为空时可传 default_status/reason
    表示"无文件可审"的顶层结论；emit_reason=False 时不写入 reason（用于契约里不含 reason 的输出变量）。
    """
    normalized: List[Dict[str, Any]] = []
    for item in file_items:
        entry: Dict[str, Any] = {
            "fileIndex": int(item.get("fileIndex", 0) or 0),
            "fileName": str(item.get("fileName", "") or ""),
            "itemStatus": str(item.get("itemStatus", "") or ""),
        }
        for key, value in item.items():
            if key in entry:
                continue
            entry[key] = value
        normalized.append(entry)
    normalized.sort(key=lambda row: int(row.get("fileIndex", 0) or 0))
    status: str = worst_status([str(row.get("itemStatus", "")) for row in normalized])
    if not status:
        # 无文件可审 / 全部未执行：按业务口径（C2）输出「待确认」，不臆造通过
        status = default_status or "待确认"
    payload: Dict[str, Any] = {
        "label": label,
        "status": status,
        FILE_ITEM_KEY: normalized,
    }
    if emit_reason and reason and not normalized:
        payload["reason"] = reason
    return json.dumps(payload, ensure_ascii=False)


def grouped_label(payload: str) -> str:
    """从分组结果中取 label（解析失败返回空串）"""
    try:
        data: Any = json.loads(payload) if payload else {}
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("label", "") or "")


def is_grouped_payload(payload: str) -> bool:
    """判断是否为按文件分组的新形态结果"""
    try:
        data: Any = json.loads(payload) if payload else {}
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and isinstance(data.get(FILE_ITEM_KEY), list)


def flatten_grouped_items(payload: str) -> List[Dict[str, Any]]:
    """展开分组结果中的 fileItem，输出带 fileIndex/fileName 的条目（供汇总/证据节点消费）"""
    try:
        data: Any = json.loads(payload) if payload else {}
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    rows: Any = data.get(FILE_ITEM_KEY)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


_SKIP_KEYS: Tuple[str, ...] = ("fileIndex", "fileName", "itemStatus", "label")


def collapse_grouped_payload(payload: Any) -> str:
    """把按文件分组的结果折叠为「单份形态」，供汇总/证据等下游节点复用既有解析逻辑

    规则：
    - 非分组输入（普通 JSON 字符串/空值）原样返回字符串
    - 顶层 status 取各份最差（不通过 > 待确认 > 通过）
    - 列表字段跨份按 fileIndex 顺序拼接，dict 元素注入 fileIndex/fileName
    - dict / 标量字段取首个非空值
    """
    if isinstance(payload, dict):
        raw: str = json.dumps(payload, ensure_ascii=False)
    else:
        raw = str(payload or "")
    if not is_grouped_payload(raw):
        return raw
    try:
        data: Any = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    if not isinstance(data, dict):
        return raw
    rows: Any = data.get(FILE_ITEM_KEY)
    if not isinstance(rows, list) or not rows:
        collapsed_empty: Dict[str, Any] = {
            "label": str(data.get("label", "") or ""),
            "status": str(data.get("status", "") or "") or "待确认",
        }
        if data.get("reason"):
            collapsed_empty["reason"] = str(data.get("reason", "") or "")
        return json.dumps(collapsed_empty, ensure_ascii=False)

    statuses: List[str] = []
    merged: Dict[str, Any] = {"label": str(data.get("label", "") or "")}
    for row in rows:
        if not isinstance(row, dict):
            continue
        statuses.append(str(row.get("itemStatus", row.get("status", "")) or ""))
        for key, value in row.items():
            if key in _SKIP_KEYS:
                continue
            if isinstance(value, list):
                bucket: Any = merged.get(key)
                if not isinstance(bucket, list):
                    bucket = []
                for element in value:
                    if isinstance(element, dict):
                        enriched: Dict[str, Any] = dict(element)
                        enriched.setdefault("fileIndex", int(row.get("fileIndex", 0) or 0))
                        enriched.setdefault("fileName", str(row.get("fileName", "") or ""))
                        bucket.append(enriched)
                    else:
                        bucket.append(element)
                merged[key] = bucket
            elif isinstance(value, dict):
                exist: Any = merged.get(key)
                if not isinstance(exist, dict) or not exist:
                    merged[key] = dict(value)
            elif value not in ("", None, [], {}):
                if merged.get(key) in ("", None, [], {}):
                    merged[key] = value
    merged["status"] = worst_status(statuses)
    return json.dumps(merged, ensure_ascii=False)
