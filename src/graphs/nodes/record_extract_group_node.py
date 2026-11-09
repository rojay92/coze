"""原始记录侧抽取汇聚节点：按文件分组透传原始记录抽取结果，不做任何跨文件合并"""
import logging
import re
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordExtractGroupInput, RecordExtractGroupOutput

logger = logging.getLogger(__name__)


def _map_standard_codes(raw_list: Any) -> List[str]:
    """从 detectionStandards 列表中提取标准编号，去重去空。"""
    if not isinstance(raw_list, list):
        return []
    codes: List[str] = []
    seen: set = set()
    for item in raw_list:
        # 兼容对象形态 [{code,name,type,year}] 与字符串形态
        if isinstance(item, dict):
            text = str(
                item.get("code") or item.get("codeNo") or item.get("stdCode") or item.get("编号") or item.get("name") or ""
            ).strip()
        else:
            text = str(item).strip()
        if not text:
            continue
        m = re.search(r"^([A-Z]{2,4}(?:/[A-Z])?\s*[\d.]+(?:-\d{4})?)", text)
        code = m.group(1).strip() if m else text
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _normalize_date(raw: Any) -> str:
    """将检测日期规范化为 YYYY-MM-DD；无法解析时原样返回。"""
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    m = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", text)
    if m:
        y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y}-{mo:02d}-{d:02d}"
    m2 = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
    return text


def record_extract_group_node(
    state: RecordExtractGroupInput, config: RunnableConfig, runtime: Runtime[Context]
) -> RecordExtractGroupOutput:
    """
    title: 原始记录侧抽取汇聚
    desc: 按文件分组透传原始记录侧各细项抽取结果（originBaseData 基础数据、originNoData 编号、originTexts 文本、originLibrary 知识库文档），不做任何跨文件合并（每个文件的数据保持独立、顺序与 fileIndex 一致）；仅派生两个 LIMS 取数入参：checkDate 取首个非空的检测日期并规范化为 YYYY-MM-DD、standardCodes 取各份检测依据标准编号并集（去重保序），供仪器/标准数据获取使用
    integrations:
    """
    _ = (config, runtime)

    items: List[Any] = list(state.originBaseData or [])

    # 派生 LIMS 取数入参：检测日期取首个非空值（报告侧有 reducer 非空优先，不会被空串覆盖）
    check_date: str = ""
    all_standards: List[Any] = []
    for item in items:
        file_data: Any = getattr(item, "fileData", None)
        if not isinstance(file_data, dict):
            continue
        if not check_date:
            check_date = _normalize_date(file_data.get("testDate"))
        standards: Any = file_data.get("detectionStandards")
        if isinstance(standards, list):
            all_standards.extend(standards)

    standard_codes: List[str] = _map_standard_codes(all_standards)

    logger.info(
        "原始记录侧抽取汇聚完成：基础数据 %d 份，编号数据 %d 份，文本 %d 份，"
        "checkDate=%s，standardCodes=%s（分支透传，不做跨文件合并）",
        len(items),
        len(state.originNoData or []),
        len(state.originTexts or []),
        check_date or "空",
        standard_codes,
    )

    return RecordExtractGroupOutput(
        checkDate=check_date,
        standardCodes=standard_codes,
        originBaseData=items,
        originNoData=list(state.originNoData or []),
        originTexts=list(state.originTexts or []),
        originLibrary=list(state.originLibrary or []),
    )
