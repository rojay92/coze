"""报告标准数据组装节点：从报告结构化数据组装 LIMS 标准台账查询入参（检测日期 + 标准编号）"""
import logging
import re
import unicodedata
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StandardAuditInput, StandardAuditOutput
from tools.std_basis import normalize_code

logger = logging.getLogger(__name__)

# 兼容 2023-07-15 / 2023/7/15 / 2023.07.15 / 2023年7月15日 等写法
_DATE_PATTERN = re.compile(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})")

# 结构化标准数组里可能出现的编号字段别名
_CODE_KEYS: List[str] = ["code", "codeNo", "stdCode", "standard_code", "标准编号", "编号"]


def _normalize_check_date(raw: Any) -> str:
    """把报告中的检测日期归一为 YYYY-MM-DD，无法解析时返回空串"""
    if raw is None:
        return ""
    text: str = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        return ""
    match = _DATE_PATTERN.search(text)
    if match is None:
        return ""
    year_text, month_text, day_text = match.group(1), match.group(2), match.group(3)
    month = int(month_text)
    day = int(day_text)
    if month < 1 or month > 12 or day < 1 or day > 31:
        return ""
    return f"{int(year_text):04d}-{month:02d}-{day:02d}"


def _code_of(item: Any) -> str:
    """从单个标准项中取标准编号：兼容对象数组与字符串数组"""
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    for key in _CODE_KEYS:
        candidate: Any = item.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _standard_codes(raw_items: Any) -> List[str]:
    """提取标准编号列表：按归一化编号去重、保留首次出现的原始写法"""
    if not isinstance(raw_items, list):
        return []
    codes: List[str] = []
    seen: set[str] = set()
    for item in raw_items:
        code: str = _code_of(item)
        if not code:
            continue
        key: str = normalize_code(code)
        if key and key not in seen:
            seen.add(key)
            codes.append(code)
    return codes


def _report_standard_items(report_data: Dict[str, Any]) -> List[Any]:
    """报告侧标准清单：检测依据(detectionStandards)优先，为空时回退判定依据(judgStandards)"""
    for key in ("detectionStandards", "judgStandards"):
        raw_items: Any = report_data.get(key)
        if isinstance(raw_items, list) and raw_items:
            if key == "judgStandards":
                logger.info("报告检测依据标准为空，标准编号回退取判定依据 judgStandards")
            return raw_items
    return []


def standard_audit_node(
    state: StandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StandardAuditOutput:
    """
    title: 报告标准数据组装
    desc: 入参仅 reportData，从报告结构化数据组装 LIMS 标准台账查询入参：checkDate 取报告检测日期 testDate（归一为 YYYY-MM-DD，无法解析时为空串）；standardCodes 取报告检测依据标准编号（detectionStandards，兼容对象数组 code/codeNo/stdCode 与字符串数组，按归一化编号去重保序；检测依据为空时回退判定依据 judgStandards）。本节点不调用大模型、不访问 LIMS，仅做纯数据组装，供标准数据获取(LIMS)查询台账。
    """
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    check_date: str = _normalize_check_date(report_data.get("testDate"))
    standard_codes: List[str] = _standard_codes(_report_standard_items(report_data))

    logger.info(
        f"报告标准数据组装，检测日期: {check_date}, 标准编号({len(standard_codes)}): {standard_codes}"
    )

    return StandardAuditOutput(checkDate=check_date, standardCodes=standard_codes)
