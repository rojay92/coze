"""审核结构化数据抽取节点：一次性抽取报告基础信息 + 检测依据标准 + 封面数据，并汇总编号抽取结果，生成报告业务ID

原 standard_extract / cover_extract 两个独立大模型节点的职责已合并到本节点，减少报告全文的重复解析（LLM 调用 4→2）
"""
import logging
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StructuredExtractInput, StructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

# docx 文本无分页信息，取报告开头片段作为封面候选区
COVER_SEGMENT_LEN = 800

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

# 大模型输出中属于「标准 / 封面」专用字段，需从基础信息中剔除
_SPECIAL_KEYS = ("detection_standards", "is_cover", "cover_data", "cover_message")


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def _normalize_standards(result: Any) -> List[str]:
    """从大模型抽取结果中规范化检测依据标准列表"""
    source = result if isinstance(result, dict) else {}
    raw = source.get("detection_standards")
    standards: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                standards.append(item.strip())
            elif isinstance(item, dict):
                text = str(item.get("编号", "") or item.get("标准编号", "") or item.get("name", "") or "").strip()
                if text:
                    standards.append(text)
    return standards


def _normalize_cover(result: Any) -> dict:
    """从大模型抽取结果中规范化封面数据：{is_cover: bool, cover_data: {...}}"""
    source = result if isinstance(result, dict) else {}
    if source.get("is_cover") is True:
        cover_data = source.get("cover_data")
        if isinstance(cover_data, dict):
            return {"is_cover": True, "cover_data": cover_data}
        return {"is_cover": False, "message": "封面抽取缺少 cover_data"}
    message = str(source.get("cover_message", "") or "第一页不是检测报告封面")
    return {"is_cover": False, "message": message}


def structured_extract_node(
    state: StructuredExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StructuredExtractOutput:
    """
    title: 审核结构化数据抽取
    desc: 调用大模型一次性抽取报告基础信息（工程名称、委托单位、检测机构、日期、检测项目、样品名称、检测数据、使用仪器、判断依据、参建单位、检测人员）、检测依据标准，并基于报告开头片段判断是否为封面及抽取封面字段；随后汇总编号抽取节点产出的报告编号/委托编号/任务编号/样品编号统一变量，生成报告业务ID。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )

    # 一次大模型调用完成：基础信息 + 检测依据标准 + 封面判断与字段
    base: dict = {}
    detection_standards: List[str] = []
    cover_extract: dict = {"is_cover": False, "message": "报告文本为空"}
    if report_text and report_text.strip():
        cover_segment = report_text[:COVER_SEGMENT_LEN]
        result = call_review_llm(ctx, config, {"report_text": report_text, "cover_segment": cover_segment})
        if isinstance(result, dict) and not result.get("raw"):
            detection_standards = _normalize_standards(result)
            cover_extract = _normalize_cover(result)
            # 从基础信息中剔除标准/封面专用字段，其余作为报告基础信息
            base = {k: v for k, v in result.items() if k not in _SPECIAL_KEYS}
        else:
            logger.warning(f"结构化抽取未返回有效JSON: {str(result)[:200]}")
    else:
        logger.warning("报告文本为空，结构化抽取返回空结果")

    structured_data: dict = dict(base)

    # ---- 汇总编号（编号抽取节点产出的统一变量） ----
    number_map = {
        "报告编号": state.reportNo,
        "委托编号": state.entrustNo,
        "任务编号": state.taskNo,
        "样品编号": state.sampleNo,
    }
    structured_data["编号明细"] = {k: _safe_str(v).strip() for k, v in number_map.items() if _safe_str(v).strip()}
    for key, val in number_map.items():
        if _safe_str(val).strip():
            structured_data[key] = _safe_str(val).strip()
        elif not _safe_str(structured_data.get(key)).strip():
            structured_data[key] = ""

    # ---- 汇总检测依据标准（本节点抽取） ----
    structured_data["detection_standards"] = detection_standards
    if detection_standards:
        structured_data["检测依据"] = detection_standards
    elif not isinstance(structured_data.get("检测依据"), list):
        structured_data["检测依据"] = []

    # ---- 汇总封面数据（本节点抽取） ----
    structured_data["cover"] = cover_extract
    if cover_extract.get("is_cover") and isinstance(cover_extract.get("cover_data"), dict):
        cover_data = cover_extract["cover_data"]
        for cover_key, field_name in _COVER_FIELD_MAP.items():
            cover_val = _safe_str(cover_data.get(cover_key)).strip()
            report_val = _safe_str(structured_data.get(field_name)).strip()
            # 封面值优先填充（正文值已有时保留，封面补充缺失字段）
            if cover_val and not report_val:
                structured_data[field_name] = cover_val

    # ---- report_id / reportNo ----
    # 报告编号优先使用编号抽取节点产出的统一变量 reportNo
    report_no = state.reportNo.strip() if state.reportNo else ""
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

    number_detail_cnt = len(structured_data.get("编号明细", {})) if isinstance(structured_data.get("编号明细"), dict) else 0
    logger.info(
        f"结构化数据汇总完成: 编号{number_detail_cnt}项, "
        f"标准{len(detection_standards)}项, 封面{'是' if cover_extract.get('is_cover') else '否'}, "
        f"report_no={report_no}"
    )
    return StructuredExtractOutput(report_id=report_id, reportNo=report_no, structured_data=structured_data)
