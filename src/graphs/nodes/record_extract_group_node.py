"""原始记录侧抽取汇聚节点：汇聚原始记录侧各细项抽取结果，映射 checkDate 供下游使用"""
import logging
import re
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordExtractGroupInput, RecordExtractGroupOutput

logger = logging.getLogger(__name__)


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
    desc: 汇聚原始记录侧各细项抽取（基础数据/仪器清单/实验数据）分支完成标记；负责从原始记录基础数据（originBaseData）中映射 checkDate 供仪器获取(LIMS)使用，并统一转出 originRecordData 供下游一致性/日期/仪器审核使用。
    integrations:
    """
    # 从原始记录基础数据中映射规范化检测日期，并统一转出 originRecordData 供下游使用
    base_data = state.originBaseData or {}
    if not isinstance(base_data, dict):
        base_data = {}
    check_date = _normalize_date(base_data.get("testDate")) if base_data else ""

    return RecordExtractGroupOutput(
        recordExtractDone="done",
        checkDate=check_date,
        originRecordData=base_data,
    )
