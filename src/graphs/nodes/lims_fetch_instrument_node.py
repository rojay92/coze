"""仪器获取(LIMS)节点：按检测日期与仪器编号从 LIMS 获取仪器台账，并转换为仪器有效性审核结果（rptDevAudit）"""
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments_detail

logger = logging.getLogger(__name__)

_LABEL: str = "仪器有效性审核"
_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_SUB_VALID: str = "有效"
_SUB_INVALID: str = "无效"
# 空结论：未取得检定数据 / 无法识别状态时不给出判定（既不算通过也不算不通过）
_SUB_EMPTY: str = ""
_EMPTY_LABEL: str = "未知仪器"
_SUMMARY_NO_DATA: str = "LIMS 台账未提供检定状态"
_SUMMARY_UNRECOGNIZED: str = "LIMS系统未返回有效检定数据"

# 判定顺序很重要：「不合格」包含「合格」，「无效」包含「有效」，先判无效再判有效
_INVALID_WORDS: Tuple[str, ...] = ("无效", "过期", "超期", "停用", "报废", "不合格", "失效")
_VALID_WORDS: Tuple[str, ...] = ("有效", "正常", "合格")
_INVALID_VALUES: Tuple[str, ...] = ("否", "0", "false", "n", "no")
_VALID_VALUES: Tuple[str, ...] = ("是", "1", "true", "y", "yes")

_DATE_PATTERN = re.compile(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})")


def _text(value: Any) -> str:
    """把外部输入安全转为去空白字符串（None/容器一律为空串）"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _raw_value(record: Dict[str, Any], keys: List[str]) -> Any:
    """按候选键取首个非 None 原始值"""
    for key in keys:
        if key in record:
            value: Any = record[key]
            if value is not None:
                return value
    return None


def _norm_measure_status(value: Any) -> Tuple[str, str]:
    """归一检定状态，返回 (子项结论, 原始值文本)

    结论三态：
    - 命中无效词/否值 → 「无效」
    - 命中有效词/是值 → 「有效」
    - 取值为空（LIMS 未返回检定状态）或非空但无法识别 → **空字符串（不给判定结论）**
    """
    raw: str = _text(value)
    normalized: str = raw.lower().replace(" ", "")
    if not normalized:
        return _SUB_EMPTY, raw
    if any(word in normalized for word in _INVALID_WORDS) or normalized in _INVALID_VALUES:
        return _SUB_INVALID, raw
    if any(word in normalized for word in _VALID_WORDS) or normalized in _VALID_VALUES:
        return _SUB_VALID, raw
    return _SUB_EMPTY, raw


def _norm_date(value: Any) -> str:
    """检定有效期归一为 YYYY-MM-DD；解析不出则保留原文"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp: float = float(value)
        if stamp > 1e12:
            stamp = stamp / 1000.0
        if stamp > 1e9:
            return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")
        return ""
    raw: str = _text(value)
    if not raw:
        return ""
    matched = _DATE_PATTERN.search(raw)
    if matched is None:
        return raw
    year: int = int(matched.group(1))
    month: int = int(matched.group(2))
    day: int = int(matched.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return raw
    return f"{year:04d}-{month:02d}-{day:02d}"


def _review_content(name: str, code: str) -> str:
    """审核内容：仪器名称（仪器编号），单侧缺失时只保留另一侧"""
    if name and code:
        return f"{name}（{code}）"
    return name or code or _EMPTY_LABEL


def _detail_summary(sub_status: str, validity_date: str, raw_status: str) -> str:
    """单台仪器的确定性说明文案（不调用大模型）

    未取得检定数据（LIMS 接口失败 / 该设备未返回 / 返回无 measureStatus）→
    summary 固定为「LIMS 台账未提供检定状态」；
    返回了状态但无法识别（如「已检」）→「LIMS系统未返回有效检定数据」。
    """
    if not sub_status:
        if raw_status:
            return _SUMMARY_UNRECOGNIZED
        return _SUMMARY_NO_DATA
    if sub_status == _SUB_VALID:
        if validity_date:
            return f"该仪器检定有效，检定有效期至 {validity_date}"
        return "该仪器检定有效（LIMS 台账未提供检定有效期）"
    raw_note: str = f"；LIMS 台账 measureStatus={raw_status}" if raw_status else ""
    if validity_date:
        return f"该仪器检定无效，检定有效期为 {validity_date}{raw_note}"
    return f"该仪器检定无效（LIMS 台账未提供检定有效期）{raw_note}"


def _record_code(record: Dict[str, Any]) -> str:
    """取台账记录的仪器编号"""
    return _text(
        _raw_value(
            record,
            ["equipmentCode", "equipment_code", "equipmentNo", "no", "instrument_id", "仪器编号", "设备编号"],
        )
    )


def _record_name(record: Dict[str, Any]) -> str:
    """取台账记录的仪器名称"""
    return _text(
        _raw_value(
            record,
            [
                "equipmentName",
                "equipment_name",
                "name",
                "instrumentName",
                "instrument_name",
                "仪器名称",
                "设备名称",
            ],
        )
    )


def _detail_row(record: Dict[str, Any], code: str, index: int, check_date: str) -> Dict[str, Any]:
    """单台设备 → 一条明细；record 为空表示 LIMS 未返回该设备的检定数据"""
    if not record:
        return {
            "index": index,
            "reviewContent": _review_content("", code),
            "checkDate": check_date,
            "validityDate": "",
            "subStatus": _SUB_EMPTY,
            "summary": _SUMMARY_NO_DATA,
        }
    name: str = _record_name(record)
    sub_status, raw_status = _norm_measure_status(
        _raw_value(record, ["measureStatus", "measure_status", "calibrationStatus", "检定状态", "状态", "检定是否有效"])
    )
    validity_date: str = _norm_date(
        _raw_value(
            record,
            ["measureValidityDate", "measure_validity_date", "validUntil", "检定有效期", "检定有效期至", "有效期"],
        )
    )
    return {
        "index": index,
        "reviewContent": _review_content(name, code or _record_code(record)),
        "checkDate": check_date,
        "validityDate": validity_date,
        "subStatus": sub_status,
        "summary": _detail_summary(sub_status, validity_date, raw_status),
    }


def _build_details(
    instruments: List[Dict[str, Any]],
    check_date: str,
    equipment_codes: List[str],
) -> List[Dict[str, Any]]:
    """把 LIMS 仪器台账转换为逐台明细（index 从 1 开始）

    遍历主键为**报告侧解析出的设备清单**（equipmentCodes）：
    - LIMS 命中该设备 → 正常判定；
    - LIMS 未返回该设备（接口失败/部分缺失）→ 仍出一行，subStatus 为空结论，
      summary 为「LIMS 台账未提供检定状态」，保证「部分设备缺数据」可见、不被静默丢弃；
    之后再追加 LIMS 多返回、不在清单内的设备（保持原有行为）。
    """
    code_map: Dict[str, Dict[str, Any]] = {}
    ordered_codes: List[str] = []
    extras: List[Dict[str, Any]] = []
    for record in instruments:
        code: str = _record_code(record)
        key: str = code.upper()
        if not key:
            extras.append(record)
            continue
        if key in code_map:
            continue
        code_map[key] = record
        ordered_codes.append(key)

    def _norm_key(value: str) -> str:
        return str(value or "").strip().upper()

    details: List[Dict[str, Any]] = []
    seen_keys: set = set()
    for code in equipment_codes:
        key: str = _norm_key(code)
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        record: Dict[str, Any] = code_map.get(key, {})
        details.append(_detail_row(record, str(code).strip(), len(details) + 1, check_date))
    for key in ordered_codes:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        details.append(_detail_row(code_map[key], _record_code(code_map[key]), len(details) + 1, check_date))
    for record in extras:
        details.append(_detail_row(record, _record_code(record), len(details) + 1, check_date))
    return details


def _overall_status(details: List[Dict[str, Any]]) -> str:
    """批次结论：存在任一「无效」即不通过；无明细时按通过处理（不阻断）"""
    for row in details:
        if str(row.get("subStatus", "") or "") == _SUB_INVALID:
            return _STATUS_FAIL
    return _STATUS_PASS


def _log_summary(
    details: List[Dict[str, Any]],
    lims_status: str,
    message: str,
) -> str:
    """批次说明文本：仅用于日志留痕，不写入 rptDevAudit 产物"""
    if details:
        valid_count: int = sum(1 for row in details if str(row.get("subStatus", "") or "") == _SUB_VALID)
        invalid_count: int = sum(1 for row in details if str(row.get("subStatus", "") or "") == _SUB_INVALID)
        empty_count: int = len(details) - valid_count - invalid_count
        summary: str = (
            f"共核对 {len(details)} 台仪器，有效 {valid_count} 台、无效 {invalid_count} 台、"
            f"未取得检定状态 {empty_count} 台"
        )
        if invalid_count:
            labels: List[str] = [
                str(row.get("reviewContent", "") or "").strip()
                for row in details
                if str(row.get("subStatus", "") or "") == _SUB_INVALID
            ]
            summary = f"{summary}；检定无效仪器：{'、'.join([label for label in labels if label])}"
        return summary
    if lims_status == "error":
        reason: str = message or "网络异常或返回错误码"
        return f"LIMS 仪器台账取数失败（{reason}），未获取到仪器数据，未执行仪器有效性判定，需人工复核；按通过处理（不阻断）"
    detail_text: str = f"status={lims_status or 'empty'}"
    if message:
        detail_text = f"{detail_text}，{message}"
    return f"LIMS 未返回仪器台账数据（{detail_text}），未执行仪器有效性判定，需人工复核；按通过处理（不阻断）"


def _build_payload(
    check_date: str,
    instruments: List[Dict[str, Any]],
    equipment_codes: List[str],
) -> Dict[str, Any]:
    """把 LIMS 取数结果组装为 rptDevAudit（仅 label + status + details，一项设备一条明细）"""
    details: List[Dict[str, Any]] = _build_details(instruments, check_date, equipment_codes)
    return {
        "label": _LABEL,
        "status": _overall_status(details),
        "details": details,
    }


def lims_fetch_instrument_node(
    state: LimsFetchInstrumentInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchInstrumentOutput:
    """
    title: 仪器获取(LIMS)
    desc: 入参为 {checkDate, equipmentCodes}（由报告仪器数据组装节点产出），据此调用 LIMS 工作流获取仪器台账（含 measureStatus、measureValidityDate），并转换为仪器有效性审核结果 rptDevAudit（JSON 字符串，仅含三个字段：label=仪器有效性审核 + status(通过/不通过) + details[index,reviewContent(仪器名称（仪器编号）),checkDate(入参检测日期),validityDate(LIMS 检定有效期),subStatus(有效/无效/空字符串),summary]）。明细以报告侧设备清单 equipmentCodes 为主键逐台出行：LIMS 未返回该设备（接口失败或部分设备缺数据）时仍出一行，subStatus 为空字符串（不给判定结论）、summary 为「LIMS 台账未提供检定状态」；返回了状态但无法识别时 subStatus 为空字符串、summary 为「LIMS系统未返回有效检定数据」；只有命中明确无效词才判「无效」。status 只要有任一设备检定无效即为不通过，空结论不计入不通过（不阻断）；失败原因仅记录运行日志、不写入产物。
    integrations: Coze工作流
    """
    check_date: str = (state.checkDate or "").strip()
    equipment_codes: List[str] = [str(c).strip() for c in (state.equipmentCodes or []) if str(c).strip()]

    logger.info(f"仪器获取(LIMS)，检测日期: {check_date}, 仪器编号: {equipment_codes}")

    detail: Dict[str, Any] = fetch_instruments_detail(
        check_date=check_date, equipment_codes=equipment_codes, lims_env=state.limsEnv
    )
    raw_instruments: Any = detail.get("data")
    instruments: List[Dict[str, Any]] = []
    if isinstance(raw_instruments, list):
        for item in raw_instruments:
            if isinstance(item, dict):
                instruments.append(item)
    lims_status: str = str(detail.get("status") or "empty")
    message: str = str(detail.get("message") or "")

    payload: Dict[str, Any] = _build_payload(
        check_date=check_date, instruments=instruments, equipment_codes=equipment_codes
    )
    raw_details: Any = payload.get("details")
    payload_details: List[Dict[str, Any]] = (
        [row for row in raw_details if isinstance(row, dict)] if isinstance(raw_details, list) else []
    )
    note: str = _log_summary(payload_details, lims_status, message)
    logger.info(
        f"仪器获取(LIMS)完成，lims_status={lims_status}, 台账{len(instruments)}台, "
        f"明细{len(payload_details)}条, 结论={payload.get('status')}, 说明：{note}"
    )

    return LimsFetchInstrumentOutput(rptDevAudit=json.dumps(payload, ensure_ascii=False))
