"""温湿度审核结果的详情展开与汇总工具（graphs.nodes 层，随图模块一起热加载）

职责：
1. 把 tools.env_condition_extract.finalize_item 的单份判定结果展开为标准 details 清单；
2. 把按文件分组的 originTepAudit（fileItem JSON）汇总为 (问题清单, 需确认清单, 维度状态)。
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from tools.env_condition_extract import MATCH_BAD, STATUS_FAIL, STATUS_PASS
from tools.env_condition_extract import to_float


def _fmt_actual(value: Optional[float], unit: str) -> str:
    """实际值格式化：数值 + 单位（未取到返回空串）"""
    if value is None:
        return ""
    return f"{value:g}{unit}"


def _match_to_sub_status(match: Optional[str]) -> str:
    """单项判定（符合/不符合/None）→ 子项结论（仅 通过/不通过）

    None 表示实测值或标准要求取不到：按业务口径"取不到即为通过"处理。
    """
    if match == MATCH_BAD:
        return STATUS_FAIL
    return STATUS_PASS


def build_tep_details(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把单份温湿度审核结果展开为 details 清单（一条温度、一条湿度）

    每条字段严格对齐输出契约：index / tempActual / tempRequired / subStatus / summary。
    tempActual 与 tempRequired 表示「该检查项（温度或湿度）的实际值与标准要求值」，
    湿度项同样写入这两个字段（结构不变），具体项由 summary 文案标注「温度/湿度」。
    """
    details: List[Dict[str, Any]] = []
    specs: Tuple[Tuple[str, str, str, str, str, str], ...] = (
        ("温度", "temp_actual", "temp_required", "temp_match", "temp_summary", "℃"),
        ("湿度", "humidity_actual", "humidity_required", "humidity_match", "humidity_summary", "%RH"),
    )
    for offset, (label, actual_key, required_key, match_key, summary_key, unit) in enumerate(specs, start=1):
        actual: Optional[float] = to_float(item.get(actual_key))
        required: str = str(item.get(required_key) or "").strip()
        actual_text: str = _fmt_actual(actual, unit)
        raw_match: Any = item.get(match_key)
        match: Optional[str] = raw_match if isinstance(raw_match, str) else None
        sub_status: str = _match_to_sub_status(match)
        if match is None:
            # 实测值或标准要求取不到：按通过处理，并说明原因
            summary_text: str = f"未获取到{label}实测值或标准要求的数值，按通过处理"
        else:
            summary_text = str(item.get(summary_key) or "").strip()
            if not summary_text:
                if sub_status == STATUS_FAIL:
                    summary_text = f"实测{label} {actual_text} 超出标准要求 {required}，不符合要求"
                else:
                    summary_text = f"实测{label} {actual_text} 符合标准要求 {required}"
        details.append(
            {
                "index": offset,
                "tempActual": actual_text,
                "tempRequired": required,
                "subStatus": sub_status,
                "summary": summary_text,
            }
        )
    return details


def payload_file_items(payload: Any) -> List[Dict[str, Any]]:
    """从分组结果（JSON 字符串或 dict）中取出 fileItem 列表"""
    data: Dict[str, Any] = {}
    if isinstance(payload, dict):
        data = payload
    else:
        try:
            parsed: Any = json.loads(payload) if payload else {}
            data = parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return []
    rows: Any = data.get("fileItem")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def env_audit_parts(payload: Any) -> Tuple[List[str], List[str], str]:
    """把 originTepAudit（fileItem 分组结果）汇总为 (问题清单, 待确认清单, 维度状态)

    结论只有 通过/不通过（取不到数据按通过处理），故待确认清单恒为空，仅作汇总接口占位。
    """
    issues: List[str] = []
    pending: List[str] = []
    statuses: List[str] = []
    for row in payload_file_items(payload):
        file_name: str = str(row.get("fileName", "") or "").strip() or "原始记录"
        item_status: str = str(row.get("itemStatus", "") or "").strip()
        if not item_status:
            continue
        statuses.append(item_status)
        raw_details: Any = row.get("details")
        details: List[Dict[str, Any]] = (
            [detail for detail in raw_details if isinstance(detail, dict)]
            if isinstance(raw_details, list)
            else []
        )
        if item_status == STATUS_FAIL:
            for detail in details:
                if str(detail.get("subStatus", "") or "").strip() != STATUS_FAIL:
                    continue
                text: str = str(detail.get("summary", "") or "").strip()
                issues.append(f"环境条件（{file_name}）：{text or '实测值超出标准要求'}")
    if STATUS_FAIL in statuses:
        status: str = STATUS_FAIL
    elif statuses:
        status = STATUS_PASS
    else:
        status = ""
    return issues, pending, status
