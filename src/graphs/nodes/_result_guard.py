"""报告结果一致性审核结果的证据复核

与其它审核结果（non_compliant_items / details 文本型 match）不同，本结果的 `match` 是**布尔**，
且契约只允许 `status=通过/不通过`，因此单独实现复核，避免通用复核器把布尔 match 当文本处理：

1. **缺证据剔除**：`match=false` 的条目，其 `rptResult` 数值必须在报告全文中出现、
   `orgResult` 数值必须在原始记录全文中出现；取不到证据的条目按假阳性剔除；
2. **数值纠正**：条目被判不一致，但两侧数值实际相等（容差内）时，纠正为一致并改写说明；
3. **状态重算**：剔除/纠正后重算 `status` 与 `summary`，保持契约不变（通过/不通过）。
"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from tools.result_rows_extract import numeric_of, values_close

logger = logging.getLogger(__name__)

_NUMBER_RE: re.Pattern[str] = re.compile(r"-?\d+(?:\.\d+)?")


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


def _value_evidenced(value: Any, text_numbers: List[float]) -> bool:
    """结果值能否在原文数值集合中找到证据（数值容差比对）"""
    if numeric_of(value) is None:
        # 文本型结果（如「无裂纹」）：无法确定性核验，不做剔除，交由人工
        return True
    return any(values_close(value, number) for number in text_numbers)


def guard_result_audit_json(
    raw: Any,
    report_text: str,
    origin_texts: List[str],
) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """复核报告结果一致性审核结果，返回 (修正后 JSON, 留痕, 统计)"""
    stats: Dict[str, int] = {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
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

    for index, item in enumerate(details):
        if not isinstance(item, dict):
            continue
        stats["total"] += 1
        current: Dict[str, Any] = dict(item)
        match_value: Any = current.get("match")
        # 兼容上游把 match 写成字符串的形式
        if isinstance(match_value, str):
            current["match"] = match_value.strip() in ("true", "True", "一致", "通过")
            match_value = current["match"]
        if match_value is not False:
            kept.append(current)
            stats["kept"] += 1
            continue

        rpt_value: Any = current.get("rptResult", "")
        org_value: Any = current.get("orgResult", "")
        # 1) 数值实际一致 → 纠正为一致（避免模型/抽取错位导致的假不一致）
        if str(org_value or "").strip() and numeric_of(rpt_value) is not None and numeric_of(org_value) is not None:
            if values_close(rpt_value, org_value):
                current["match"] = True
                current["note"] = f"经证据复核：报告结果与原始记录结果数值一致（{rpt_value}）"
                kept.append(current)
                stats["kept"] += 1
                actions.append(
                    {
                        "aNo": index + 1,
                        "field": str(current.get("testItem", "") or ""),
                        "action": "keep",
                        "rule": "R-NUM-EQUAL",
                        "reason": "不一致条目经复核两侧数值一致，纠正为一致",
                    }
                )
                continue

        # 2) 缺原文证据 → 剔除（假阳性）
        rpt_evidenced: bool = _value_evidenced(rpt_value, report_numbers) if str(rpt_value or "").strip() else True
        org_evidenced: bool = (
            _value_evidenced(org_value, origin_numbers) if str(org_value or "").strip() and origin_numbers else True
        )
        if not rpt_evidenced or not org_evidenced:
            stats["rejected"] += 1
            actions.append(
                {
                    "aNo": index + 1,
                    "field": str(current.get("testItem", "") or ""),
                    "action": "reject",
                    "rule": "R-EVIDENCE-MISSING",
                    "reason": "不一致条目引用的结果值在原文中无对应证据，按假阳性剔除",
                    "detail": {
                        "rptResult": str(rpt_value or ""),
                        "orgResult": str(org_value or ""),
                        "rptEvidenced": rpt_evidenced,
                        "orgEvidenced": org_evidenced,
                    },
                }
            )
            continue

        kept.append(current)
        stats["kept"] += 1

    if not actions:
        return str(raw or ""), [], stats

    failed: List[Dict[str, Any]] = [item for item in kept if item.get("match") is False]
    status: str = "不通过" if failed else "通过"
    summary: str = str(payload.get("summary", "") or "").strip()
    if failed:
        summary = summary or f"共 {len(failed)} 项检测结果不一致"
    else:
        removed: int = stats["rejected"]
        summary = (
            f"经证据复核：原 {removed} 项不一致条目缺少原文证据已剔除，本次判定通过"
            if removed
            else "经证据复核：检测结果一致"
        )
    patched: Dict[str, Any] = dict(payload)
    patched["details"] = kept
    patched["status"] = status
    patched["summary"] = summary
    patched.setdefault("label", "报告结果一致性审核")
    try:
        return json.dumps(patched, ensure_ascii=False), actions, stats
    except (TypeError, ValueError):
        return str(raw or ""), [], stats
