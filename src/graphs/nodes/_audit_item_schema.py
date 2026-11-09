"""审核结果条目 schema 适配层

对外输出结构（本次统一后的契约）：
    {
      "label": "报告文档内容格式审核",
      "status": "通过 | 不通过",
      "details": [
        {"index": 1, "reviewContent": "审核内容", "reviewValue": "审核内容的值",
         "subStatus": "通过 | 不通过", "summary": "说明"}
      ]
    }

历史结构（内部规则仍在使用，同时用于兼容历史数据）：
    {"non_compliant_items": [{"aNo": 1, "field": "...", "type": "...",
                              "match": "...", "summary": "..."}]}

本模块只做「键名 + 状态取值」的转换，不参与任何审核判定逻辑。
"""
from typing import Any, Dict, List

SUB_PASS = "通过"
SUB_FAIL = "不通过"
# 比对型审核（封面审核）的子项取值：一致 / 不一致
MATCH_SAME = "一致"
MATCH_DIFF = "不一致"

# 新结构 / 历史结构已知键，其余键视为扩展字段（如封面审核的 rptReviewValue），转换时原样保留
_NEW_KEYS = {"index", "reviewContent", "reviewValue", "subStatus", "summary"}
_OLD_KEYS = {"aNo", "field", "type", "match", "Summary"}

# 失败语义关键词（同时覆盖 不通过/不合规/不一致/不符合 等旧写法）
_FAIL_MARKERS = ("不通过", "未通过", "不符合", "不合格", "不一致", "不合规")


def _extra_fields(item: Dict[str, Any]) -> Dict[str, Any]:
    """取扩展字段（非新/旧结构已知键），保证转换往返不丢字段"""
    return {
        key: value
        for key, value in item.items()
        if key not in _NEW_KEYS and key not in _OLD_KEYS
    }


def normalize_sub_status(value: Any, default: str = SUB_FAIL) -> str:
    """子项结论归一：只保留 通过 / 不通过；待确认等非终态一律按通过处理"""
    text = str(value or "").strip()
    if not text:
        return default
    if any(marker in text for marker in _FAIL_MARKERS):
        return SUB_FAIL
    return SUB_PASS


def normalize_status(value: Any, default: str = SUB_PASS) -> str:
    """顶层结论归一：只保留 通过 / 不通过（待确认/无法判定等非终态按通过处理）"""
    text = str(value or "").strip()
    if not text:
        return default
    if any(marker in text for marker in _FAIL_MARKERS):
        return SUB_FAIL
    return SUB_PASS


def _text(item: Dict[str, Any], *keys: str) -> str:
    """按候选键顺序读取文本值（兼容新键与历史键）"""
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def item_is_fail(item: Dict[str, Any]) -> bool:
    """条目是否为不通过/不一致（兼容 subStatus / match 两种写法）"""
    return normalize_sub_status(_text(item, "subStatus", "match")) == SUB_FAIL


def is_match_style(payload: Any) -> bool:
    """条目子项取值是否为「一致 / 不一致」风格（封面审核），用于回写时保持原契约"""
    if not isinstance(payload, dict):
        return False
    raw = payload.get("details")
    if not isinstance(raw, list):
        raw = payload.get("comparisons")
    if not isinstance(raw, list):
        return False
    for entry in raw:
        if isinstance(entry, dict):
            text = _text(entry, "subStatus", "match")
            if text in (MATCH_SAME, MATCH_DIFF):
                return True
    return False


def read_items(payload: Any) -> List[Dict[str, Any]]:
    """读取审核条目列表，统一为内部历史结构（aNo/field/type/match/summary）

    外层键兼容 details（新）与 non_compliant_items（历史），
    条目键兼容 reviewContent/reviewValue/subStatus/index 与 field/type/match/aNo。
    注意：`match` 保留原始文本（可能为「待确认」等中间态），由调用方按需归一，
    仅对外输出（`to_details`）时才强制收敛为 通过 / 不通过。
    """
    if not isinstance(payload, dict):
        return []
    raw = payload.get("details")
    if not isinstance(raw, list):
        raw = payload.get("non_compliant_items")
    if not isinstance(raw, list):
        raw = payload.get("comparisons")
    if not isinstance(raw, list):
        return []

    items: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        items.append(
            {
                "aNo": len(items) + 1,
                "field": _text(entry, "reviewContent", "field"),
                "type": _text(entry, "reviewValue", "type"),
                "match": _text(entry, "subStatus", "match"),
                "summary": _text(entry, "summary", "Summary"),
            }
        )
    return items


def to_legacy_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """单条对外条目 → 内部历史条目（供规则/复核逻辑复用，match 保留原始文本）"""
    legacy: Dict[str, Any] = {
        "aNo": 0,
        "field": _text(item, "reviewContent", "field"),
        "type": _text(item, "reviewValue", "type"),
        "match": _text(item, "subStatus", "match"),
        "summary": _text(item, "summary", "Summary"),
    }
    legacy.update(_extra_fields(item))
    return legacy


def to_details(items: List[Dict[str, Any]], match_style: bool = False) -> List[Dict[str, Any]]:
    """内部条目 → 对外 details（键名转换、index 连续重排、结论归一）

    match_style=True 时子项结论按「一致 / 不一致」输出并保留扩展字段
    （封面审核契约），否则按「通过 / 不通过」输出。
    """
    details: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        failed: bool = normalize_sub_status(_text(item, "subStatus", "match")) == SUB_FAIL
        entry: Dict[str, Any] = {
            "index": len(details) + 1,
            "reviewContent": _text(item, "reviewContent", "field"),
            "reviewValue": _text(item, "reviewValue", "type"),
        }
        if match_style:
            # 比对型契约（封面审核）需保留 rptReviewValue 等扩展字段
            entry.update(_extra_fields(item))
            entry["subStatus"] = MATCH_DIFF if failed else MATCH_SAME
        else:
            entry["subStatus"] = SUB_FAIL if failed else SUB_PASS
        entry["summary"] = _text(item, "summary", "Summary")
        details.append(entry)
    return details


def to_payload(items: List[Dict[str, Any]], status: Any, label: str) -> Dict[str, Any]:
    """组装对外审核结果对象：label + status + details"""
    return {
        "label": label,
        "status": normalize_status(status),
        "details": to_details(items),
    }
