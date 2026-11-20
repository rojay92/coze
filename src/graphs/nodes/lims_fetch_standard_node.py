"""标准数据获取(LIMS)节点：按检测日期与标准编号从 LIMS 获取标准台账，并转换为 rptStdAudit（details 契约）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import LimsFetchStandardInput, LimsFetchStandardOutput
from graphs.nodes._lims_system_helper import fetch_standards_detail

logger = logging.getLogger(__name__)

_LABEL: str = "标准有效性审核"
_STATUS_TEXT: Dict[str, str] = {"0": "现行", "1": "待实施", "2": "待废止", "3": "已废止"}
_INVALID_KEYS: frozenset = frozenset(("1", "3"))
_VALID_KEYS: frozenset = frozenset(("0", "2"))


def _norm_status_key(value: Any) -> str:
    """把 LIMS 返回的 standardStatus 归一为 '0'~'3'；未识别/空返回空串"""
    if value is None:
        return ""
    text: str = str(value).strip()
    if not text:
        return ""
    if text in _STATUS_TEXT:
        return text
    number: int = -1
    try:
        number = int(float(text))
    except (TypeError, ValueError):
        number = -1
    if str(number) in _STATUS_TEXT:
        return str(number)
    for key, label in _STATUS_TEXT.items():
        if text == label or text.startswith(label):
            return key
    return ""


def _status_text(value: Any) -> str:
    """把 standardStatus 转为中文；未识别时保留原文（空则为「未知」）"""
    key: str = _norm_status_key(value)
    if key:
        return _STATUS_TEXT[key]
    raw_text: str = str(value).strip() if value is not None else ""
    return raw_text or "未知"


def _review_content(name_value: Any, code_value: Any) -> str:
    """拼接「标准名称（标准号）」；仅一侧时只保留该侧，名称与标准号相同时不重复，全缺为「未知标准」"""
    name_text: str = str(name_value).strip() if name_value is not None else ""
    code_text: str = str(code_value).strip() if code_value is not None else ""
    if name_text and code_text:
        if name_text == code_text:
            return name_text
        return f"{name_text}（{code_text}）"
    if name_text or code_text:
        return name_text or code_text
    return "未知标准"


def _sub_status(key: str) -> str:
    """子项结论：现行、待废止 → 有效；待实施、已废止 → 无效；未识别 → 待确认（无法判定）"""
    if key in _INVALID_KEYS:
        return "无效"
    if key in _VALID_KEYS:
        return "有效"
    return "待确认"


def _summary_text(review_content: str, key: str, status_label: str) -> str:
    """按标准状态生成确定性说明文案"""
    if key == "0":
        return f"标准「{review_content}」现行有效，可作为本次检测依据"
    if key == "2":
        return f"标准「{review_content}」处于待废止状态，当前仍有效，可作为本次检测依据"
    if key == "1":
        return f"标准「{review_content}」尚未实施（待实施），不得作为本次检测依据"
    if key == "3":
        return f"标准「{review_content}」已废止，不得作为本次检测依据"
    return f"LIMS 未返回可识别的标准状态（原始值：{status_label}），无法判定标准有效性，请人工确认"


def _build_details(standards: List[Dict[str, Any]], check_date: str) -> List[Dict[str, Any]]:
    """LIMS 台账每一项标准生成一条明细"""
    details: List[Dict[str, Any]] = []
    for index, row in enumerate(standards, start=1):
        raw_status: Any = row.get("standardStatus")
        key: str = _norm_status_key(raw_status)
        status_label: str = _status_text(raw_status)
        review_content: str = _review_content(row.get("standardName"), row.get("standardCode"))
        details.append(
            {
                "index": index,
                "reviewContent": review_content,
                "checkDate": check_date,
                "standardStatus": status_label,
                "subStatus": _sub_status(key),
                "summary": _summary_text(review_content, key, status_label),
            }
        )
    return details


def _build_payload(
    check_date: str,
    standards: List[Dict[str, Any]],
    lims_status: str,
    message: str,
) -> Dict[str, Any]:
    """把 LIMS 标准台账转换为 rptStdAudit：仅 label / status / details，批次统计写日志"""
    details: List[Dict[str, Any]] = _build_details(standards, check_date)
    invalid_count: int = len([item for item in details if item.get("subStatus") == "无效"])
    pending_count: int = len([item for item in details if item.get("subStatus") == "待确认"])
    status_text: str = "通过"
    if invalid_count > 0:
        status_text = "不通过"
    elif pending_count > 0:
        status_text = "待确认"

    if lims_status == "error":
        reason: str = message or "网络异常或返回错误码"
        logger.warning(f"rptStdAudit：LIMS 标准台账取数失败（{reason}），未执行有效性判定，判待确认")
        details = [
            {
                "index": 1,
                "reviewContent": "标准有效性审核",
                "checkDate": check_date,
                "standardStatus": "未获取",
                "subStatus": "待确认",
                "summary": f"LIMS 标准台账取数失败（{reason}），无法判定标准有效性，请人工确认",
            }
        ]
        status_text = "待确认"
    elif not details:
        if lims_status == "empty" and message and "缺少检测日期与标准编号" in message:
            # 入参本身为空：不涉及标准有效性判定，不属于数据缺失
            logger.info("rptStdAudit：检测日期与标准编号皆为空，不涉及标准有效性判定")
        else:
            detail_msg: str = f"，{message}" if message else ""
            logger.warning(
                f"rptStdAudit：LIMS 未返回标准台账数据（status={lims_status or 'empty'}{detail_msg}），未执行有效性判定，判待确认"
            )
            details = [
                {
                    "index": 1,
                    "reviewContent": "标准有效性审核",
                    "checkDate": check_date,
                    "standardStatus": "未返回",
                    "subStatus": "待确认",
                    "summary": f"LIMS 未返回标准台账数据{detail_msg}，无法判定标准有效性，请人工确认",
                }
            ]
            status_text = "待确认"
    else:
        logger.info(
            f"rptStdAudit：共核对 {len(details)} 项标准，有效 {len(details) - invalid_count - pending_count} 项、"
            f"无效 {invalid_count} 项、待确认 {pending_count} 项"
        )

    return {"label": _LABEL, "status": status_text, "details": details}


def lims_fetch_standard_node(
    state: LimsFetchStandardInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> LimsFetchStandardOutput:
    """
    title: 标准数据获取(LIMS)
    desc: 入参为 {checkDate, standardCodes}（由报告标准数据组装节点产出），据此调用 LIMS 工作流获取标准台账，并把台账每一项标准转换为 rptStdAudit 的一条明细（reviewContent=标准名称（标准号）、checkDate=入参检测日期、standardStatus=中文状态、subStatus=有效/无效、summary=说明）。standardStatus 为 0 现行 / 2 待废止判有效，1 待实施 / 3 已废止判无效，未识别→待确认；全部有效→通过，任一无效→不通过，无无效但存在待确认→待确认；LIMS 无数据或接口失败→待确认并产出一条待确认明细（原因同时写日志）。检测日期与标准编号两者皆空时直接跳过，不涉及有效性判定。
    integrations: Coze工作流
    """
    check_date: str = (state.checkDate or "").strip()
    std_codes: List[str] = [str(c).strip() for c in (state.standardCodes or []) if str(c).strip()]

    if not check_date and not std_codes:
        logger.warning("检测日期与标准编号皆为空，标准数据获取(LIMS)已跳过")
        payload: Dict[str, Any] = _build_payload(
            check_date=check_date,
            standards=[],
            lims_status="empty",
            message="缺少检测日期与标准编号，未向 LIMS 查询标准台账",
        )
        return LimsFetchStandardOutput(rptStdAudit=json.dumps(payload, ensure_ascii=False))

    logger.info(f"标准数据获取(LIMS)，检测日期: {check_date}, 标准数: {len(std_codes)}")
    detail: Dict[str, Any] = fetch_standards_detail(check_date, std_codes, lims_env=state.limsEnv)
    raw_standards: Any = detail.get("data")
    standards: List[Dict[str, Any]] = []
    if isinstance(raw_standards, list):
        for item in raw_standards:
            if isinstance(item, dict):
                standards.append(item)
    lims_status: str = str(detail.get("status") or "empty")
    message: str = str(detail.get("message") or "")

    payload = _build_payload(
        check_date=check_date,
        standards=standards,
        lims_status=lims_status,
        message=message,
    )
    logger.info(
        f"标准数据获取(LIMS)完成，status={lims_status}, 台账{len(standards)}条, 编号{len(std_codes)}个"
    )

    return LimsFetchStandardOutput(rptStdAudit=json.dumps(payload, ensure_ascii=False))
