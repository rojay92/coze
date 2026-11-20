"""报告结果一致性审核结果的证据复核

与其它审核结果不同，本结果的 `details` **只保留 subStatus=不通过 的条目**（该维度在
「明细输出策略登记表」中登记为唯一限制项，目的是防止前端 / checkpoint 撑爆），且契约只允许
`status=通过/不通过/待确认`，因此单独实现复核（不改动审核节点本身）：

1. **数值实际一致 → 移除**：条目被判不通过，但报告侧与原始记录侧数值实际相等（容差内）时，
   该不通过项不成立，直接剔除；
2. **缺原文证据 → 移除**：报告侧数值必须在报告全文中出现、原始记录侧数值必须在原始记录全文中出现
   （原始记录取值带「（文件名）」括注，取数值前先剥离），取不到证据的条目不成立，直接剔除；
3. **状态重算并规范化**：剔除后按剩余条目重算 status（仍有不通过项 → 不通过；无不合格但存在待确认 → 待确认；否则通过），
   并重新连续编号；即使没有任何修正动作也返回规范化结构，不回吐原始串，
   保持契约不变（label + status + details，无顶层 summary）。
"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from tools.result_rows_extract import values_close

logger = logging.getLogger(__name__)

_NUMBER_RE: re.Pattern[str] = re.compile(r"-?\d+(?:\.\d+)?")
# 原始记录取值里的文件名括注：「值（文件名）」/「值(文件名)」，取数值前剥离，避免文件名中的数字被当结果
_FILE_SUFFIX_RE: re.Pattern[str] = re.compile(r"[（(][^（）()]*[）)]")
# 不通过语义（兼容历史写法）
_FAIL_MARKERS: Tuple[str, ...] = ("不通过", "不符合", "不一致", "不合格")


def _load_payload(raw: Any) -> Dict[str, Any]:
    """解析 JSON 字符串，失败返回空 dict"""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _numbers_in(text: str) -> List[float]:
    """文本中出现的全部数值（用于证据存在性校验）"""
    result: List[float] = []
    for match in _NUMBER_RE.finditer(str(text or "")):
        try:
            result.append(float(match.group(0)))
        except ValueError:
            continue
        if len(result) >= 5000:
            break
    return result


def _value_numbers(value: Any) -> List[float]:
    """从结果取值中提取数值：先剥离「（文件名）」括注，再取全部数值"""
    text: str = _FILE_SUFFIX_RE.sub("", str(value or ""))
    numbers: List[float] = []
    for match in _NUMBER_RE.finditer(text):
        try:
            numbers.append(float(match.group(0)))
        except ValueError:
            continue
    return numbers


def _evidenced(value: Any, text_numbers: List[float]) -> bool:
    """结果值能否在原文数值集合中找到证据（非数值结果无法确定性核验，视为有证据）"""
    numbers: List[float] = _value_numbers(value)
    if not numbers:
        return True
    if not text_numbers:
        return True
    return any(any(values_close(number, candidate) for candidate in text_numbers) for number in numbers)


def _is_fail(item: Dict[str, Any]) -> bool:
    """条目是否为不通过（兼容历史 match 布尔/字符串写法）"""
    sub_status: str = str(item.get("subStatus", "") or "").strip()
    if sub_status:
        return any(marker in sub_status for marker in _FAIL_MARKERS)
    match_value: Any = item.get("match")
    if isinstance(match_value, bool):
        return not match_value
    if isinstance(match_value, str):
        return match_value.strip().lower() not in ("true", "一致", "通过", "")
    return True


def _is_pending(item: Dict[str, Any]) -> bool:
    """条目是否为待确认（数据缺失无法比对，需保留在明细中供人工复核）"""
    sub_status: str = str(item.get("subStatus", "") or "").strip()
    if sub_status:
        return ("待确认" in sub_status) or ("需确认" in sub_status)
    match_value: Any = item.get("match")
    if isinstance(match_value, str):
        return match_value.strip() in ("待确认", "需确认", "人工复核")
    return False


def _numeric_equal(rpt_value: Any, origin_value: Any) -> bool:
    """两侧取值中是否存在容差内相等的数值（原始记录多值时任一命中即视为一致）"""
    rpt_numbers: List[float] = _value_numbers(rpt_value)
    org_numbers: List[float] = _value_numbers(origin_value)
    if not rpt_numbers or not org_numbers:
        return False
    return any(
        values_close(rpt_number, org_number)
        for rpt_number in rpt_numbers
        for org_number in org_numbers
    )


def guard_result_audit_json(
    raw: Any,
    report_text: str,
    origin_texts: List[str],
) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """复核报告结果一致性审核结果，返回 (修正后 JSON, 留痕, 统计)"""
    stats: Dict[str, int] = {
        "total": 0,
        "kept": 0,
        "downgraded": 0,
        "rejected": 0,
        "corrected": 0,
        "filtered": 0,
    }
    payload: Dict[str, Any] = _load_payload(raw)
    if not payload:
        return str(raw or ""), [], stats

    details: Any = payload.get("details")
    if not isinstance(details, list):
        return str(raw or ""), [], stats

    report_numbers: List[float] = _numbers_in(report_text)
    origin_numbers: List[float] = _numbers_in("\n".join(origin_texts))
    actions: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []

    for position, item in enumerate(details, start=1):
        if not isinstance(item, dict):
            continue
        stats["total"] += 1
        current: Dict[str, Any] = dict(item)
        content: str = str(current.get("reviewContent", "") or "")
        rpt_value: Any = current.get("rptReviewValue", "")
        org_value: Any = current.get("originReviewValue", "")

        if _is_pending(current) and not _is_fail(current):
            # 待确认条目（数据缺失无法比对）必须保留在明细中供人工复核，不做假阳性校验
            kept.append(current)
            stats["kept"] += 1
            continue

        if not _is_fail(current):
            # rptDataAudit 的明细输出策略登记为「仅保留不通过/待确认项」（防止前端/checkpoint 撑爆），
            # 通过项按策略过滤，不计入假阳性（stats.filtered 单独留痕）
            stats["filtered"] += 1
            continue

        # 1) 两侧数值实际一致 → 不通过项不成立，移除
        if _numeric_equal(rpt_value, org_value):
            stats["rejected"] += 1
            stats["corrected"] += 1
            actions.append(
                {
                    "aNo": int(current.get("index", position) or position),
                    "field": content,
                    "action": "reject",
                    "rule": "R-NUM-EQUAL",
                    "reason": "报告结果与原始记录结果数值实际一致，判定为一致后移除此不通过项",
                    "detail": {
                        "rptReviewValue": str(rpt_value or ""),
                        "originReviewValue": str(org_value or ""),
                    },
                }
            )
            continue

        # 2) 缺原文证据 → 移除（假阳性）
        rpt_evidenced: bool = (
            _evidenced(rpt_value, report_numbers) if str(rpt_value or "").strip() else True
        )
        org_evidenced: bool = (
            _evidenced(org_value, origin_numbers) if str(org_value or "").strip() else True
        )
        if not rpt_evidenced or not org_evidenced:
            stats["rejected"] += 1
            actions.append(
                {
                    "aNo": int(current.get("index", position) or position),
                    "field": content,
                    "action": "reject",
                    "rule": "R-EVIDENCE-MISSING",
                    "reason": "不通过项引用的结果值在原文中无对应证据，按假阳性剔除",
                    "detail": {
                        "rptReviewValue": str(rpt_value or ""),
                        "originReviewValue": str(org_value or ""),
                        "rptEvidenced": rpt_evidenced,
                        "orgEvidenced": org_evidenced,
                    },
                }
            )
            continue

        kept.append(current)
        stats["kept"] += 1

    # 无论是否产生修正动作，都必须返回规范化后的结构：
    # 全通过/空明细是常态（rptDataAudit 明细策略为「仅保留不通过项」），
    # 直接回吐原始串会导致 index 不连续、键缺失、status 与 details 不一致。
    # 例外：空 status 是有效性短路的「未执行」空结论，保持原样不参与重算
    if str(payload.get("status", "") or "").strip():
        has_fail: bool = any(_is_fail(item) for item in kept)
        has_pending: bool = any(_is_pending(item) for item in kept)
        if has_fail:
            status = "不通过"
        elif has_pending or str(payload.get("status", "") or "").strip() == "待确认":
            status = "待确认"
        else:
            status = "通过"
    else:
        status = ""
    # 剔除条目后重编 index，保持「从 1 开始连续」的契约
    renumbered: List[Dict[str, Any]] = []
    for position, item in enumerate(kept, start=1):
        entry: Dict[str, Any] = {"index": position}
        entry.update({key: value for key, value in item.items() if key != "index"})
        renumbered.append(entry)
    patched: Dict[str, Any] = {
        "label": str(payload.get("label", "") or "报告结果一致性审核"),
        "status": status,
        "details": renumbered,
    }
    try:
        return json.dumps(patched, ensure_ascii=False), actions, stats
    except (TypeError, ValueError):
        return str(raw or ""), [], stats
