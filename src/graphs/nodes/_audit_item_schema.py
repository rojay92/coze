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
SUB_PENDING = "待确认"
# 问题定位字段缺失时的内部占位：仅用于内部判重/分组，禁止对外展示
UNNAMED_FIELD = "未命名审核项"
# 比对型审核（封面/一致性）的子项取值：一致 / 不一致 / 待确认
MATCH_SAME = "一致"
MATCH_DIFF = "不一致"
MATCH_PENDING = "待确认"

# 新结构 / 历史结构已知键，其余键视为扩展字段（如封面审核的 rptReviewValue），转换时原样保留
_NEW_KEYS = {"index", "reviewContent", "reviewValue", "subStatus", "summary"}
_OLD_KEYS = {"aNo", "field", "type", "match", "Summary"}

# 失败语义关键词（同时覆盖 不通过/不合规/不一致/不符合 等旧写法）
_FAIL_MARKERS = ("不通过", "未通过", "不符合", "不合格", "不一致", "不合规", "未通过")
# 非终态语义关键词：数据缺失 / 无法比对 / 跳过 / 未执行 → 统一「待确认」
_PENDING_MARKERS = (
    "待确认",
    "需确认",
    "无法判定",
    "无法确认",
    "无法比对",
    "未比对",
    "未确认",
    "未执行",
    "未审核",
    "跳过",
    "人工复核",
    "待人工",
    "部分一致",
)



def _extra_fields(item: Dict[str, Any]) -> Dict[str, Any]:
    """取扩展字段（非新/旧结构已知键），保证转换往返不丢字段"""
    return {
        key: value
        for key, value in item.items()
        if key not in _NEW_KEYS and key not in _OLD_KEYS
    }


def normalize_sub_status(value: Any, default: str = SUB_PENDING, allow_empty: bool = False) -> str:
    """子项结论归一：通过 / 不通过 / 待确认

    口径（B1/B2）：
    - 显式失败语义（不通过/不一致/不符合…）→ 不通过
    - 非终态语义（待确认/无法判定/跳过/未执行…）→ 待确认
    - 空值 → 待确认（数据缺失无法比对属于待确认），仅 allow_empty=True 时保留空结论
      （空结论用于「有效性短路后的未执行占位」，不参与聚合）

    :param allow_empty: 为 True 时保留空结论（仅用于内部占位判断，对外输出前须补成「待确认」）
    """
    text = str(value or "").strip()
    if not text:
        return "" if allow_empty else default
    if any(marker in text for marker in _PENDING_MARKERS):
        return SUB_PENDING
    if any(marker in text for marker in _FAIL_MARKERS):
        return SUB_FAIL
    return SUB_PASS


def normalize_match_status(value: Any, default: str = MATCH_PENDING) -> str:
    """比对型子项归一：一致 / 不一致 / 待确认（缺失/无法比对一律待确认）"""
    text = str(value or "").strip()
    if not text:
        return default
    if any(marker in text for marker in _PENDING_MARKERS):
        return MATCH_PENDING
    if any(marker in text for marker in _FAIL_MARKERS):
        return MATCH_DIFF
    return MATCH_SAME


def normalize_status(value: Any, default: str = SUB_PENDING) -> str:
    """顶层结论归一：通过 / 不通过 / 待确认（「不合规」等历史写法归并为不通过）"""
    text = str(value or "").strip()
    if not text:
        return default
    if any(marker in text for marker in _PENDING_MARKERS):
        return SUB_PENDING
    if any(marker in text for marker in _FAIL_MARKERS):
        return SUB_FAIL
    return SUB_PASS



def display_field(value: Any) -> str:
    """对外展示用的问题定位字段：空值或内部占位一律返回空串

    上游模型/规则可能给不出定位（field 为空），链路内部会兜底成 `UNNAMED_FIELD`
    以便判重与分组；该占位词不能直接拼进 reviewValue，否则会输出
    「未命名审核项：存在3处错别字…」这类把占位符当审核内容的结果。
    """
    text: str = str(value or "").strip()
    if not text or text == UNNAMED_FIELD:
        return ""
    return text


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
    """条目是否为不通过/不一致（兼容 subStatus / match 两种写法）

    注意：历史结构（non_compliant_items）里空结论代表「不合格条目」，按不通过处理；
    需要区分「空结论=未比对」的比对型契约（封面审核）请使用 item_is_diff。
    """
    return normalize_sub_status(_text(item, "subStatus", "match"), default=SUB_FAIL) == SUB_FAIL


def item_is_pending(item: Dict[str, Any]) -> bool:
    """条目是否为待确认（数据缺失 / 无法比对 / 跳过 / 无法判定）"""
    if not isinstance(item, dict):
        return False
    return normalize_sub_status(_text(item, "subStatus", "match")) == SUB_PENDING


def item_is_diff(item: Dict[str, Any]) -> bool:
    """比对型条目是否明确为「不一致」（空结论不算不一致，用于封面审核等可缺数据场景）"""
    return normalize_sub_status(_text(item, "subStatus", "match"), allow_empty=True) == SUB_FAIL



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

    match_style=True 时子项结论按「一致 / 不一致 / 待确认」输出并保留扩展字段
    （封面审核契约），否则按「通过 / 不通过 / 待确认」输出。
    空结论（数据缺失/未比对）统一输出为「待确认」，禁止对外留空。
    """
    details: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sub_status: str = normalize_sub_status(_text(item, "subStatus", "match"), allow_empty=True)
        if not sub_status:
            sub_status = SUB_PENDING
        failed: bool = sub_status == SUB_FAIL
        pending: bool = sub_status == SUB_PENDING
        entry: Dict[str, Any] = {
            "index": len(details) + 1,
            "reviewContent": _text(item, "reviewContent", "field"),
            "reviewValue": _text(item, "reviewValue", "type"),
        }
        if match_style:
            # 比对型契约（封面审核）需保留 rptReviewValue 等扩展字段
            entry.update(_extra_fields(item))
            if pending:
                entry["subStatus"] = MATCH_PENDING
            else:
                entry["subStatus"] = MATCH_DIFF if failed else MATCH_SAME
        else:
            entry["subStatus"] = SUB_PENDING if pending else (SUB_FAIL if failed else SUB_PASS)
        entry["summary"] = _text(item, "summary", "Summary")
        details.append(entry)
    return details


def to_payload(items: List[Dict[str, Any]], status: Any, label: str) -> Dict[str, Any]:
    """组装对外审核结果对象：label + status + details（status 三态，空结论归一为待确认）"""
    return {
        "label": label,
        "status": normalize_status(status),
        "details": to_details(items),
    }


def entry_is_fail(entry: Any) -> bool:
    """单条明细是否为「不通过/不一致」（空结论不算不通过）"""
    if not isinstance(entry, dict):
        return False
    return normalize_sub_status(_text(entry, "subStatus", "match"), allow_empty=True) == SUB_FAIL


def entry_is_pending(entry: Any) -> bool:
    """单条明细是否为「待确认」"""
    if not isinstance(entry, dict):
        return False
    return normalize_sub_status(_text(entry, "subStatus", "match")) == SUB_PENDING


def keep_fail_only(payload: Any) -> Dict[str, Any]:
    """保留「不通过/不一致」与「待确认」明细，index 连续重排

    用途：明细输出策略登记为「仅保留不通过」的维度（rptDataAudit / originContextAudit），
    目的是防止前端与 checkpoint 被逐项通过明细撑爆。
    待确认条目必须保留（人工需看到「哪一项没能审」），但不计入不通过。
    注意：rptContextAudit（报告基础信息审核）已改为按「审核项」全量输出，不再走本策略。

    支持两种对外结构：
    - 平铺型 ``{"label","status","details":[条目...]}``
    - 按文件分组型 ``{"label","status","fileItem":[{"fileIndex","fileName","itemStatus","details":[...]}]}``
      分组型会对每份文件分别过滤明细并重排 index，**保留 fileItem 本身**
      （逐份可见性不丢），仅剔除明细中的通过项。
    """
    if not isinstance(payload, dict):
        return {}

    result: Dict[str, Any] = dict(payload)
    raw_details = payload.get("details")
    if isinstance(raw_details, list):
        kept_flat: List[Dict[str, Any]] = to_details(
            [item for item in raw_details if entry_is_fail(item) or entry_is_pending(item)]
        )
        result["details"] = kept_flat
        # 过滤后必须同步结论，否则会出现「status=不通过 + details=[]」的矛盾
        if str(payload.get("status", "") or "").strip():
            result["status"] = _aggregate_details_status(kept_flat, fallback=payload.get("status"))

    raw_files = payload.get("fileItem")
    if isinstance(raw_files, list):
        files: List[Any] = []
        file_statuses: List[str] = []
        for entry in raw_files:
            if not isinstance(entry, dict):
                files.append(entry)
                continue
            file_entry: Dict[str, Any] = dict(entry)
            file_details = entry.get("details")
            if isinstance(file_details, list):
                kept = [item for item in file_details if entry_is_fail(item) or entry_is_pending(item)]
                file_entry["details"] = to_details(kept)
                file_status: str = _aggregate_details_status(kept, fallback=entry.get("itemStatus"))
                # 空 itemStatus（有效性短路剔除后的占位）保持原样不参与重算
                if "itemStatus" in file_entry and str(file_entry.get("itemStatus", "") or "").strip():
                    file_entry["itemStatus"] = file_status
                file_statuses.append(file_status)
            files.append(file_entry)
        result["fileItem"] = files
        if "details" not in payload and str(payload.get("status", "") or "").strip():
            result["status"] = _aggregate_statuses(file_statuses, fallback=payload.get("status"))
    return result


def _status_rank(value: Any) -> int:
    """三态排序：不通过/不一致(3) > 待确认(2) > 通过/一致(1) > 空/未执行(0)"""
    text: str = str(value or "").strip()
    if not text:
        return 0
    if any(marker in text for marker in _PENDING_MARKERS):
        return 2
    if any(marker in text for marker in _FAIL_MARKERS):
        return 3
    return 1


def _aggregate_details_status(details: List[Dict[str, Any]], fallback: Any = None) -> str:
    """按明细聚合结论：任一条不通过 → 不通过；否则任一条待确认 → 待确认；否则通过

    fallback：无明细时沿用原结论（避免「过滤后空明细」把不通过洗成通过）
    """
    if not details:
        return normalize_status(fallback)
    states: List[str] = [normalize_sub_status(_text(item, "subStatus", "match")) for item in details]
    return _aggregate_statuses(states, fallback=fallback)


def _aggregate_statuses(states: List[Any], fallback: Any = None) -> str:
    """多状态聚合：不通过 > 待确认 > 通过（空状态不参与）"""
    meaningful: List[str] = [str(state or "").strip() for state in states if str(state or "").strip()]
    if not meaningful:
        return normalize_status(fallback)
    worst: str = max(meaningful, key=_status_rank)
    return normalize_status(worst)

