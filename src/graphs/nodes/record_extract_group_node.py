"""原始记录侧抽取汇聚节点：汇聚原始记录侧各细项抽取结果，映射 checkDate 供下游使用"""
import logging
import re
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordExtractGroupInput, RecordExtractGroupOutput
from graphs.nodes._env_source import attach_env_sources
from tools.env_condition_extract import file_name_of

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
    desc: 汇聚原始记录侧各细项抽取（基础数据/实验数据）分支完成标记；负责从原始记录基础数据（originBaseData）中映射 checkDate 供仪器获取(LIMS)使用、映射 standardCodes 供标准数据获取(LIMS)使用，并统一转出 originRecordData 供下游一致性/日期/仪器审核使用。
    integrations:
    """
    # 从原始记录基础数据中映射规范化检测日期，并统一转出 originRecordData 供下游使用
    base_data = state.originBaseData or {}
    if not isinstance(base_data, dict):
        base_data = {}
    check_date = _normalize_date(base_data.get("testDate")) if base_data else ""

    # 将 originRecordData.equipment 归一为仅 name/no，按编号去重（仪器清单已在抽取节点内合并）
    existing_eq = base_data.get("equipment")
    merged_equipment: List[Dict[str, str]] = []
    seen_codes: set = set()
    if isinstance(existing_eq, list):
        for it in existing_eq:
            if isinstance(it, dict):
                code = str(it.get("equipmentNo") or it.get("no") or "").strip()
                name = str(it.get("equipmentName") or it.get("name") or "").strip()
                if code:
                    if code in seen_codes:
                        continue
                    seen_codes.add(code)
                merged_equipment.append({"name": name, "no": code})
    if merged_equipment:
        base_data = dict(base_data)
        base_data["equipment"] = merged_equipment

    # 从原始记录基础数据中映射检测依据标准编号列表，供标准数据获取(LIMS)使用
    std_codes = _map_standard_codes(base_data.get("detectionStandards"))

    # 温湿度审核原文通道：把各原始记录文本引用 + 文件名挂到 originRecordData 上（结构不变，只附加两个内部键），
    # 使温湿度逻辑审核节点只需 reportData / originRecordData 两路入参即可读到原始记录原文
    if base_data:
        names: List[str] = []
        for item in state.orginfiles or []:
            url = str(item.get("url") or "") if isinstance(item, dict) else str(getattr(item, "url", "") or "")
            names.append(file_name_of(url))
        base_data = attach_env_sources(base_data, state.originTexts, names)

    return RecordExtractGroupOutput(
        checkDate=check_date,
        standardCodes=std_codes,
        originRecordData=base_data,
    )
