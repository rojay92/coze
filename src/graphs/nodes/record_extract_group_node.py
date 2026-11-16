"""原始记录侧抽取汇聚节点：按文件分组透传原始记录抽取结果，不做任何跨文件合并"""
import json
import logging
import re
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordExtractGroupInput, RecordExtractGroupOutput

logger = logging.getLogger(__name__)


def _judge_invalid_origin(items: List[Any], texts: List[Any]) -> str:
    """原始记录有效性判定（唯一权威产出）：逐文件判定，未抽取出检测数据即该文件无效

    口径（现场检测记录无样品）：有效性只看该份文件抽取到的检测数据；样品信息缺失不判无效。
    fileItem 结构：fileIndex / fileName / itemStatus / itemMessage。
    顶层 status 只表达「有没有拿到文件」：status=0 已获取（有效性看子项 itemStatus）；
    status=1 未获取到原始记录（此时不带 fileItem 键）。子项 itemStatus：0=该文件正常，1=该文件无效。
    """
    text_map: Dict[int, bool] = {}
    for record in texts:
        index: Any = getattr(record, "fileIndex", None)
        if isinstance(index, int):
            text_map[index] = bool(getattr(record, "hasText", False))

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_index: int = int(getattr(item, "fileIndex", 0) or 0)
        file_name: str = str(getattr(item, "fileName", "") or "")
        reason: str = str(getattr(item, "validReason", "") or "")
        is_valid: bool = bool(getattr(item, "valid", True)) and text_map.get(file_index, True)
        file_items.append(
            {
                "fileIndex": file_index,
                "fileName": file_name,
                "itemStatus": "0" if is_valid else "1",
                "itemMessage": "" if is_valid else (reason or "原始记录无效"),
            }
        )

    # 顶层只表达「有没有拿到文件」：拿到即 0（全部无效同样是 0，差异在子项 itemStatus）
    if not file_items:
        payload: Dict[str, Any] = {"status": "1", "message": "未获取到原始记录"}
    else:
        payload = {"status": "0", "message": "正常", "fileItem": file_items}
    return json.dumps(payload, ensure_ascii=False)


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
    desc: 按文件分组透传原始记录侧各细项抽取结果（originBaseData 基础数据、originNoData 编号、originTexts 文本、originLibrary 知识库文档），不做任何跨文件合并（每个文件的数据保持独立、顺序与 fileIndex 一致）；仅派生两个 LIMS 取数入参：checkDate 按“检测日期 > 检测开始日期 > 检测结束日期 > 试验日期”取首个非空检测日期并规范化为 YYYY-MM-DD、standardCodes 取各份检测依据标准编号并集（去重保序），供仪器/标准数据获取使用
    integrations:
    """
    _ = (config, runtime)

    items: List[Any] = list(state.originBaseData or [])

    # 派生 LIMS 取数入参：检测日期按“检测日期 > 检测开始日期 > 检测结束日期 > 试验日期”取首个非空值
    # （报告侧有 reducer 非空优先，不会被空串覆盖）
    check_date: str = ""
    all_standards: List[Any] = []
    for item in items:
        file_data: Any = getattr(item, "fileData", None)
        if not isinstance(file_data, dict):
            continue
        if not check_date:
            for date_key in ("detectionDate", "detectionStartDate", "detectionEndDate", "testDate"):
                candidate: str = _normalize_date(file_data.get(date_key))
                if candidate:
                    check_date = candidate
                    break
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
        InvalidOrigin=_judge_invalid_origin(items, list(state.originTexts or [])),
    )
