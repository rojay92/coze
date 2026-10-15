"""审核结构化数据抽取节点：从报告文本中抽取审核所需结构化数据，生成报告业务ID"""
import json
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import StructuredExtractInput, StructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import fetch_full_text_from_knowledge

logger = logging.getLogger(__name__)


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def structured_extract_node(state: StructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]) -> StructuredExtractOutput:
    """
    title: 审核结构化数据抽取
    desc: 从知识库读取报告内容（解析仅在 extract_inputs 中执行一次），调用大模型从报告全文及系统元数据中抽取需要审核的结构化数据（报告编号、工程信息、参建单位、检测依据、人员、检测项目、日期、仪器、编号等），并生成报告业务ID
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 优先从知识库读取报告内容；解析文档只在 extract_inputs 节点执行一次
    report_text = fetch_full_text_from_knowledge(ctx, state.report_library, title="报告")
    if not report_text.strip():
        report_text = state.report_text or ""
        logger.info("知识库未返回报告内容，回退到 state.report_text")

    # 解析系统元数据，用于补充抽取与生成 report_id
    meta_dict: Dict[str, Any] = {}
    if state.report_meta.strip():
        try:
            meta = json.loads(state.report_meta)
            if isinstance(meta, dict):
                meta_dict = meta
        except Exception:  # noqa: BLE001
            logger.warning(f"report_meta 解析失败: {state.report_meta[:100]}")

    result = call_review_llm(
        ctx, config,
        up_params={
            "report_text": report_text,
            "report_meta": json.dumps(meta_dict, ensure_ascii=False, default=str),
        },
    )

    if not isinstance(result, dict) or result.get("raw"):
        logger.warning(f"结构化抽取未返回有效JSON: {str(result)[:200]}")
        result = {}

    report_no = _safe_str(result.get("report_no") or result.get("报告编号") or meta_dict.get("报告编号") or "").strip()
    report_id = _safe_str(result.get("report_id") or report_no or "").strip()

    # report_id 优先用报告编号，否则用系统元数据中的报告编号，再否则生成唯一ID
    if not report_id and meta_dict.get("报告编号"):
        report_id = _safe_str(meta_dict.get("报告编号")).strip()
    if not report_id:
        report_id = f"RP{abs(hash(report_text[:50]))}"
        logger.info(f"未提取到报告编号，生成 report_id: {report_id}")

    structured_data = dict(result)
    structured_data["report_no"] = report_no
    structured_data["report_id"] = report_id

    return StructuredExtractOutput(report_id=report_id, report_no=report_no, structured_data=structured_data)