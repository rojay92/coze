"""审核结构化数据抽取节点：基础信息LLM抽取 + 汇总编号/标准/封面并行抽取结果，生成报告业务ID"""
import logging
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StructuredExtractInput, StructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("报告编号", "委托编号", "任务编号", "样品编号")

# 封面字段 → 报告结构化字段 映射（封面值优先填充，报告正文值兜底）
_COVER_FIELD_MAP = {
    "reportCode": "报告编号",
    "engNameNew": "工程名称",
    "entrustUnit": "委托单位",
    "sampleName": "样品名称",
    "sample_number": "样品编号",
    "entrust_date": "委托日期",
    "test_date": "检测日期",
    "issueDate": "签发日期",
    "test_unit": "检测机构",
    "test_category": "检测类别",
}


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def _first_number_value(number_data: dict, key: str) -> str:
    """从编号明细数组中取第一个有效编号值"""
    items = number_data.get(key)
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                value = str(item.get("value", "") or "").strip()
                if value:
                    return value
            elif isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def _normalize_numbers(number_data: Any) -> dict:
    """规范化编号明细：4 类编号各为 [{value, context}] 数组"""
    normalized: dict = {}
    source = number_data if isinstance(number_data, dict) else {}
    for key in NUMBER_KEYS:
        items: List[dict] = []
        raw = source.get(key)
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    value = str(item.get("value", "") or "").strip()
                    if value:
                        items.append({"value": value, "context": str(item.get("context", "") or "").strip()})
                elif isinstance(item, str) and item.strip():
                    items.append({"value": item.strip(), "context": ""})
        normalized[key] = items
    return normalized


def _normalize_standards(standards_data: Any) -> List[str]:
    """规范化标准列表"""
    source = standards_data if isinstance(standards_data, dict) else {}
    raw = source.get("detection_standards")
    standards: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                standards.append(item.strip())
            elif isinstance(item, dict):
                text = str(item.get("编号", "") or item.get("标准编号", "") or "").strip()
                if text:
                    standards.append(text)
    return standards


def structured_extract_node(
    state: StructuredExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StructuredExtractOutput:
    """
    title: 审核结构化数据抽取
    desc: 调用大模型抽取报告基础信息（工程名称、委托单位、检测机构、日期、检测项目、样品名称、检测数据、使用仪器、判断依据、参建单位、检测人员），并汇总并行抽取的编号明细、检测依据标准、封面数据为统一结构化数据，生成报告业务ID。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        title="报告",
    )

    # 基础信息 LLM 抽取
    base: dict = {}
    if report_text and report_text.strip():
        result = call_review_llm(ctx, config, {"report_text": report_text})
        if isinstance(result, dict) and not result.get("raw"):
            base = result
        else:
            logger.warning(f"基础信息抽取未返回有效JSON: {str(result)[:200]}")
    else:
        logger.warning("报告文本为空，基础信息抽取返回空结果")

    structured_data: dict = dict(base)

    # ---- 汇总编号明细（编号抽取节点结果） ----
    numbers_detail = _normalize_numbers(state.number_data)
    structured_data["编号明细"] = numbers_detail
    for key in NUMBER_KEYS:
        first_val = _first_number_value(numbers_detail, key)
        if first_val:
            structured_data[key] = first_val
        elif not _safe_str(structured_data.get(key)).strip():
            structured_data[key] = ""

    # ---- 汇总检测依据标准（标准抽取节点结果） ----
    detection_standards = _normalize_standards(state.standards_data)
    structured_data["detection_standards"] = detection_standards
    if detection_standards:
        structured_data["检测依据"] = detection_standards
    elif not isinstance(structured_data.get("检测依据"), list):
        structured_data["检测依据"] = []

    # ---- 汇总封面数据（封面抽取节点结果） ----
    cover_extract = state.cover_extract_data if isinstance(state.cover_extract_data, dict) else {}
    structured_data["cover"] = cover_extract
    if cover_extract.get("is_cover") and isinstance(cover_extract.get("cover_data"), dict):
        cover_data = cover_extract["cover_data"]
        for cover_key, field_name in _COVER_FIELD_MAP.items():
            cover_val = _safe_str(cover_data.get(cover_key)).strip()
            report_val = _safe_str(structured_data.get(field_name)).strip()
            # 封面值优先填充（正文值已有时保留，封面补充缺失字段）
            if cover_val and not report_val:
                structured_data[field_name] = cover_val

    # ---- report_id / rptNo ----
    # 报告编号优先使用编号抽取节点产出的统一变量 rptNo
    report_no = state.rptNo.strip() if state.rptNo else ""
    if not report_no:
        report_no = _safe_str(structured_data.get("报告编号")).strip()
    if not report_no:
        report_no = _safe_str(base.get("report_no") or base.get("report_id")).strip()
    report_id = _safe_str(base.get("report_id")).strip() or report_no

    # report_id 优先用报告编号，否则生成唯一ID
    if not report_id:
        report_id = f"RP{abs(hash(report_text[:50]))}"
        logger.info(f"未提取到报告编号，生成 report_id: {report_id}")

    structured_data["report_no"] = report_no
    structured_data["report_id"] = report_id

    # 英文字段映射（数据库入库及下游兼容）
    field_mapping = {
        "project_name": "工程名称",
        "client_name": "委托单位",
        "org_name": "检测机构",
        "report_date": "报告日期",
    }
    for en_key, cn_key in field_mapping.items():
        if not _safe_str(structured_data.get(en_key)).strip():
            structured_data[en_key] = _safe_str(structured_data.get(cn_key)).strip()

    logger.info(
        f"结构化数据汇总完成: 编号{sum(len(v) for v in numbers_detail.values())}个, "
        f"标准{len(detection_standards)}项, 封面{'是' if cover_extract.get('is_cover') else '否'}, "
        f"report_no={report_no}"
    )
    return StructuredExtractOutput(report_id=report_id, rptNo=report_no, structured_data=structured_data)
