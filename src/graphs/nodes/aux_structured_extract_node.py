"""原始记录结构化数据抽取节点：从原始记录文本中抽取审核所需结构化数据"""
import json
import logging
import re
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import AuxStructuredExtractInput, AuxStructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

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


def _extract_equipment_codes(record_data: Dict[str, Any]) -> List[str]:
    """从原始记录 equipment 列表提取非空仪器编号（equipmentNo，兼容 no）。"""
    items = record_data.get("equipment")
    codes: List[str] = []
    if not isinstance(items, list):
        return codes
    for item in items:
        if not isinstance(item, dict):
            continue
        code = item.get("equipmentNo")
        if code is None:
            code = item.get("no")
        if isinstance(code, str):
            code = code.strip()
        elif code is not None:
            code = str(code).strip()
        else:
            code = ""
        if code:
            codes.append(code)
    return codes


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 原始记录结构化数据抽取
    desc: 按"已解析文本 > 知识库"的顺序获取原始记录内容，调用大模型抽取需要审核的结构化数据，与报告通过 report_id 关联。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    original_record_text = resolve_document_text(
        ctx,
        text="\n\n".join([t for t in (state.originTexts or []) if t and t.strip()]),
        library_ids=state.originLibrary,
        title="原始记录",
    )

    # 原始记录无内容时，直接返回空结构化数据，不调用 LLM，避免幻觉数据污染下游
    record_empty = not original_record_text or not original_record_text.strip()
    if record_empty:
        return AuxStructuredExtractOutput(
            originRecordData={},
            checkDate="",
            equipmentCodes=[],
        )

    result = call_review_llm(
        ctx, config,
        up_params={
            "reportId": state.reportId,
            "originTexts": original_record_text,
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"原始记录结构化抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    record_data = result.get("originRecordData") or {}
    if not isinstance(record_data, dict):
        record_data = {}

    # 仅当对应文本存在且有实际抽取字段时，补充 report_id 关联并保留；空文本保持空对象
    record_data = dict(record_data)
    if original_record_text.strip() and record_data:
        record_data["reportId"] = state.reportId
    else:
        record_data = {}

    check_date = _normalize_date(record_data.get("testDate")) if record_data else ""
    equipment_codes = _extract_equipment_codes(record_data) if record_data else []

    return AuxStructuredExtractOutput(
        originRecordData=record_data,
        checkDate=check_date,
        equipmentCodes=equipment_codes,
    )
