"""仪器获取(LIMS)节点：按检测日期与仪器编号从 LIMS 获取仪器台账，并转换为仪器有效性审核结果（rptDevAudit）"""
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchInstrumentInput, LimsFetchInstrumentOutput
from graphs.nodes._lims_system_helper import fetch_instruments_detail
from graphs.nodes._equipment_extract_helper import normalize_code, strip_dangling_brackets

logger = logging.getLogger(__name__)

_LABEL: str = "仪器有效性审核"
_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_SUB_VALID: str = "有效"
_SUB_INVALID: str = "无效"
# 未取得检定数据 / 无法识别状态 → 待确认（数据缺失无法判定，不再视为通过）
_SUB_PENDING: str = "待确认"
_STATUS_PENDING: str = "待确认"
_EMPTY_LABEL: str = "未知仪器"
_SUMMARY_NO_DATA: str = "LIMS 台账未提供检定状态"
_SUMMARY_UNRECOGNIZED: str = "LIMS系统未返回有效检定数据"

# 报告侧仪器名称的占位符：命中即视为「未提供名称」，由 LIMS 台账名称兜底
_NAME_PLACEHOLDERS: Tuple[str, ...] = (
    "-",
    "--",
    "—",
    "无",
    "无名称",
    "未提供",
    "未填写",
    "空",
    "未知",
    "未知仪器",
    "n/a",
    "na",
    "null",
    "none",
)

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
    - 取值为空（LIMS 未返回检定状态）或非空但无法识别 → 返回空字符串（由调用方映射为「待确认」）
    """
    raw: str = _text(value)
    normalized: str = raw.lower().replace(" ", "")
    if not normalized:
        return "", raw
    if any(word in normalized for word in _INVALID_WORDS) or normalized in _INVALID_VALUES:
        return _SUB_INVALID, raw
    if any(word in normalized for word in _VALID_WORDS) or normalized in _VALID_VALUES:
        return _SUB_VALID, raw
    return "", raw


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
    """审核内容：仪器名称（仪器编号），单侧缺失时只保留另一侧；名称已含编号时不再重复拼接"""
    name_text: str = _text(name)
    code_text: str = _text(code)
    if name_text and code_text:
        if _code_in_name(name_text, code_text):
            return name_text
        return f"{name_text}（{code_text}）"
    return name_text or code_text or _EMPTY_LABEL


def _detail_summary(sub_status: str, validity_date: str, raw_status: str, ledger_note: str = "") -> str:
    """单台仪器的确定性说明文案（不调用大模型）

    未取得检定数据（LIMS 接口失败 / 该设备未返回 / 返回无 measureStatus）→
    summary 固定为「LIMS 台账未提供检定状态」；
    返回了状态但无法识别（如「已检」）→「LIMS系统未返回有效检定数据」。
    ledger_note 非空（编号命中台账、但台账名称与报告名称主体不一致）时，
    在说明末尾追加「；台账名称：XXX」，供审核员看到报告与台账的名称差异。
    """
    base: str
    if not sub_status:
        if raw_status:
            base = _SUMMARY_UNRECOGNIZED
        else:
            base = _SUMMARY_NO_DATA
    elif sub_status == _SUB_VALID:
        if validity_date:
            base = f"该仪器检定有效，检定有效期至 {validity_date}"
        else:
            base = "该仪器检定有效（LIMS 台账未提供检定有效期）"
    else:
        raw_note: str = f"；LIMS 台账 measureStatus={raw_status}" if raw_status else ""
        if validity_date:
            base = f"该仪器检定无效，检定有效期为 {validity_date}{raw_note}"
        else:
            base = f"该仪器检定无效（LIMS 台账未提供检定有效期）{raw_note}"
    if ledger_note:
        return f"{base}；台账名称：{ledger_note}"
    return base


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


def _code_key(value: Any) -> str:
    """编号匹配键：去空白后统一大写（报告侧与台账侧同规则）"""
    return _text(value).strip().upper()


def _plain(value: Any) -> str:
    """比对用的紧凑文本：统一连字符、去空白、全角括号转半角并统一大写"""
    text: str = normalize_code(_text(value)).upper()
    return text.replace("（", "(").replace("）", ")")


_NAME_PLACEHOLDER_SET: set[str] = {_plain(item) for item in _NAME_PLACEHOLDERS}


def _code_in_name(name: str, code: str) -> bool:
    """名称中是否已包含该编号（避免拼成「名称（编号）（编号）」）"""
    code_text: str = _plain(code)
    if not code_text:
        return False
    return code_text in _plain(name)


_TAIL_CODE_NOTE = re.compile(r"[（(][^（()）]*\d[^（()）]*[）)]\s*$")


def _name_core(name: str, code: str) -> str:
    """名称主体：去掉编号本身、末尾编号括注与所有括号空白，仅用于「报告名称 vs 台账名称」是否一致的比较"""
    text: str = strip_dangling_brackets(_text(name))
    code_text: str = normalize_code(_text(code))
    if text and code_text:
        text = re.sub(re.escape(code_text), " ", text, flags=re.IGNORECASE)
    text = _TAIL_CODE_NOTE.sub("", text)
    # 编号括注被移除后可能残留空括号，统一去掉括号字符再比对
    return re.sub(r"[()（）]", "", _plain(text))


def _ledger_name_note(report_name: str, ledger_name: str, code: str) -> str:
    """需追加到说明列的台账名称：编号命中同一台账记录、两侧名称都非空且名称主体不一致时返回台账名称

    报告侧无名称（含台账多返回的设备）或名称主体一致时不追加，避免说明列无意义变长。
    """
    report_text: str = _text(report_name)
    ledger_text: str = strip_dangling_brackets(_text(ledger_name))
    if not report_text or not ledger_text:
        return ""
    if _name_core(report_text, code) == _name_core(ledger_text, code):
        return ""
    return ledger_text


def _report_name_map(items: Any) -> Dict[str, str]:
    """报告侧 编号→名称 映射（键为去空白大写编号；名称裁首尾孤立括号，占位符视为空）"""
    mapping: Dict[str, str] = {}
    if not isinstance(items, list):
        return mapping
    for item in items:
        if not isinstance(item, dict):
            continue
        key: str = _code_key(item.get("no") or item.get("equipmentNo"))
        if not key:
            continue
        name: str = strip_dangling_brackets(_text(item.get("name") or item.get("equipmentName")))
        if _plain(name) in _NAME_PLACEHOLDER_SET:
            name = ""
        if key not in mapping or (not mapping[key] and name):
            mapping[key] = name
    return mapping


def _detail_row(
    record: Dict[str, Any], code: str, index: int, check_date: str, report_name: str = ""
) -> Dict[str, Any]:
    """单台设备 → 一条明细

    record 为空表示 LIMS 未返回该设备的检定数据：此时名称仍可用报告侧抽取值，
    reviewContent 不再只剩编号；台账命中时名称按「报告侧名称优先、台账名称兜底」。
    """
    report_text: str = _text(report_name)
    if not record:
        return {
            "index": index,
            "reviewContent": _review_content(report_text, code),
            "checkDate": check_date,
            "validityDate": "",
            "subStatus": _SUB_PENDING,
            "summary": _SUMMARY_NO_DATA,
        }
    ledger_name: str = _record_name(record)
    name: str = report_text or ledger_name
    final_code: str = code or _record_code(record)
    sub_status, raw_status = _norm_measure_status(
        _raw_value(record, ["measureStatus", "measure_status", "calibrationStatus", "检定状态", "状态", "检定是否有效"])
    )
    validity_date: str = _norm_date(
        _raw_value(
            record,
            ["measureValidityDate", "measure_validity_date", "validUntil", "检定有效期", "检定有效期至", "有效期"],
        )
    )
    ledger_note: str = _ledger_name_note(report_text, ledger_name, final_code)
    return {
        "index": index,
        "reviewContent": _review_content(name, final_code),
        "checkDate": check_date,
        "validityDate": validity_date,
        "subStatus": sub_status or _SUB_PENDING,
        "summary": _detail_summary(sub_status, validity_date, raw_status, ledger_note),
    }


def _detail_row_no_code(name: str, index: int, check_date: str) -> Dict[str, Any]:
    """无唯一性编号的设备 → 一条提示明细（不参与有效性判定）"""
    return {
        "index": index,
        "reviewContent": f"{name}（报告未提供唯一性编号）",
        "checkDate": check_date,
        "validityDate": "",
        "subStatus": _SUB_PENDING,
        "summary": "报告未提供唯一性编号，无法查询 LIMS 台账，请人工核实",
    }


def _build_details(
    instruments: List[Dict[str, Any]],
    check_date: str,
    equipment_codes: List[str],
    report_names: Optional[Dict[str, str]] = None,
    equipment_items: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """把 LIMS 仪器台账转换为逐台明细（index 从 1 开始）

    遍历主键为**报告侧解析出的设备清单**（equipmentCodes）：
    - LIMS 命中该设备 → 正常判定，名称按「报告侧名称优先、台账名称兜底」；
    - LIMS 未返回该设备（接口失败/部分缺失）→ 仍出一行，subStatus 为空结论，
      summary 为「LIMS 台账未提供检定状态」，名称仍可用报告侧抽取值，
      保证「部分设备缺数据」可见、不被静默丢弃；
    之后再追加 LIMS 多返回、不在清单内的设备（保持原有行为，名称只能用台账值）。
    report_names 为报告侧「编号→名称」映射，为空时退化为仅用 LIMS 台账名称（旧行为）。
    equipment_items 为报告侧完整仪器清单（含无编号项）：无编号项单独出一行提示明细，
    subStatus 为空结论、不计入不通过，保证「有名称但无编号」的仪器在审核结果中可见。
    """
    names: Dict[str, str] = report_names if isinstance(report_names, dict) else {}
    code_map: Dict[str, Dict[str, Any]] = {}
    ordered_codes: List[str] = []
    extras: List[Dict[str, Any]] = []
    for record in instruments:
        code: str = _record_code(record)
        key: str = _code_key(code)
        if not key:
            extras.append(record)
            continue
        if key in code_map:
            continue
        code_map[key] = record
        ordered_codes.append(key)

    ordered_items: List[Dict[str, str]] = []
    if isinstance(equipment_items, list) and equipment_items:
        for item in equipment_items:
            if isinstance(item, dict):
                ordered_items.append(
                    {"name": str(item.get("name") or ""), "no": str(item.get("no") or "")}
                )
    else:
        ordered_items = [{"name": "", "no": str(code)} for code in equipment_codes]

    details: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_names: set[str] = set()
    for item in ordered_items:
        code: str = str(item.get("no") or "").strip()
        key: str = _code_key(code)
        if key:
            if key in seen_keys:
                continue
            seen_keys.add(key)
            record: Dict[str, Any] = code_map.get(key, {})
            details.append(_detail_row(record, code, len(details) + 1, check_date, names.get(key, "")))
            continue
        name: str = strip_dangling_brackets(_text(item.get("name") or ""))
        if not name or _plain(name) in _NAME_PLACEHOLDER_SET:
            continue
        name_key: str = _plain(name)
        if name_key in seen_names:
            continue
        seen_names.add(name_key)
        details.append(_detail_row_no_code(name, len(details) + 1, check_date))
    for key in ordered_codes:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        details.append(
            _detail_row(code_map[key], _record_code(code_map[key]), len(details) + 1, check_date, "")
        )
    for record in extras:
        details.append(_detail_row(record, _record_code(record), len(details) + 1, check_date, ""))
    return details


def _overall_status(details: List[Dict[str, Any]]) -> str:
    """批次结论：存在任一「无效」→ 不通过；无「无效」但存在待确认（未取得检定状态）→ 待确认；否则通过"""
    has_pending: bool = False
    for row in details:
        sub_status: str = str(row.get("subStatus", "") or "")
        if sub_status == _SUB_INVALID:
            return _STATUS_FAIL
        if sub_status == _SUB_PENDING:
            has_pending = True
    if not details or has_pending:
        return _STATUS_PENDING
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
        no_code_count: int = sum(
            1 for row in details if "报告未提供唯一性编号" in str(row.get("summary", "") or "")
        )
        if no_code_count:
            summary = f"{summary}；其中无编号仪器 {no_code_count} 台（未参与有效性判定）"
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
        return f"LIMS 仪器台账取数失败（{reason}），未获取到仪器数据，未执行仪器有效性判定，判待确认"
    detail_text: str = f"status={lims_status or 'empty'}"
    if message:
        detail_text = f"{detail_text}，{message}"
    return f"LIMS 未返回仪器台账数据（{detail_text}），未执行仪器有效性判定，判待确认"


def _build_payload(
    check_date: str,
    instruments: List[Dict[str, Any]],
    equipment_codes: List[str],
    report_names: Optional[Dict[str, str]] = None,
    equipment_items: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """把 LIMS 取数结果组装为 rptDevAudit（仅 label + status + details，一项设备一条明细）"""
    details: List[Dict[str, Any]] = _build_details(
        instruments, check_date, equipment_codes, report_names, equipment_items
    )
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
    desc: 入参为 {checkDate, equipmentCodes, equipmentList}（由报告仪器数据组装节点产出），据此调用 LIMS 工作流获取仪器台账（含 measureStatus、measureValidityDate），并转换为仪器有效性审核结果 rptDevAudit（JSON 字符串，仅含三个字段：label=仪器有效性审核 + status(通过/不通过/待确认) + details[index,reviewContent(仪器名称（仪器编号）),checkDate(入参检测日期),validityDate(LIMS 检定有效期),subStatus(有效/无效/待确认),summary]）。**reviewContent 的名称取「报告侧 equipmentList 的仪器名称优先、LIMS 台账名称兜底」**（报告名称为空/占位符时才用台账名称；名称已含编号则不再重复拼接），编号仍为报告编号优先、台账编号兜底，因此 LIMS 未返回该设备时也能显示「名称（编号）」而非只有编号。明细以报告侧设备清单 equipmentCodes 为主键逐台出行：LIMS 未返回该设备（接口失败或部分设备缺数据）时仍出一行，subStatus 为「待确认」、summary 为「LIMS 台账未提供检定状态」；返回了状态但无法识别时 subStatus 为「待确认」、summary 为「LIMS系统未返回有效检定数据」；**台账命中且台账名称与报告名称主体不一致时，summary 末尾追加「；台账名称：XXX」供审核员比对差异**；只有命中明确无效词才判「无效」。status 只要有任一设备检定无效即为不通过；无无效但有任一台未取得检定状态（待确认）时 status 为待确认；失败原因仅记录运行日志、不写入产物。
    integrations: Coze工作流
    """
    check_date: str = (state.checkDate or "").strip()
    equipment_codes: List[str] = [str(c).strip() for c in (state.equipmentCodes or []) if str(c).strip()]
    report_names: Dict[str, str] = _report_name_map(state.equipmentList)

    logger.info(
        f"仪器获取(LIMS)，检测日期: {check_date}, 仪器编号: {equipment_codes}, "
        f"报告侧仪器名称: {report_names}"
    )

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

    equipment_items: List[Dict[str, str]] = [
        item for item in (state.equipmentList or []) if isinstance(item, dict)
    ]
    payload: Dict[str, Any] = _build_payload(
        check_date=check_date,
        instruments=instruments,
        equipment_codes=equipment_codes,
        report_names=report_names,
        equipment_items=equipment_items,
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
