"""报告数据提取节点：把「一份报告拆成多份文件上传」的多个文件按上传顺序拼接成完整报告，
再做健壮文本提取（文字层/多模态OCR/扫描PDF拆页OCR兜底）、页标记全局平移、分页连续性校验，
存入知识库并产出报告关联键"""
import logging
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ExtractInputsInput, ExtractInputsOutput
from graphs.nodes._doc_text_cache import store_doc_text
from graphs.nodes._report_parts_helper import merge_report_parts
from graphs.nodes._input_extract_helper import (
    store_knowledge_doc,
    build_report_id,
    ask_slot_inner_by_image,
    SLOT_VISION_MAX_PAGES,
)
from graphs.nodes._field_assembler import augment_missing, build_candidates
from graphs.nodes._table_row_helper import render_table_rows
from graphs.nodes._extract_quality_helper import (
    find_empty_slots,
    verify_and_fill_empty_slots,
    page_quality_report,
)
from graphs.nodes._table_grid_helper import split_table_views
from utils.file.file import File

logger = logging.getLogger(__name__)


def extract_inputs_node(
    state: ExtractInputsInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ExtractInputsOutput:
    """
    title: 报告数据提取
    desc: 报告文件数组按上传顺序拼接成一份完整报告（各份印刷页码连续，逐份提取后把【第N页】平移为全局页），并做分页连续性校验；随后做健壮文本提取（文字层/多模态OCR/扫描版PDF逐页OCR兜底）、空槽二次核实与页级抽取质量自检，产出报告全文 reportText、知识库文档ID与报告侧关联键 reportId；分页不连续时由下游分册闸门终止工作流
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    merged: Dict[str, Any] = merge_report_parts(ctx, list(state.reportfiles or []))
    report_text: str = str(merged.get("text") or "")
    status_raw: Any = merged.get("status")
    parts_status: Dict[str, Any] = status_raw if isinstance(status_raw, dict) else {}
    alt_texts: List[str] = [str(item) for item in (merged.get("altTexts") or []) if isinstance(item, str)]
    tables: List[Dict[str, Any]] = [item for item in (merged.get("tables") or []) if isinstance(item, dict)]
    table_fields_raw: Any = merged.get("tableFields")
    table_fields: Dict[str, List[str]] = table_fields_raw if isinstance(table_fields_raw, dict) else {}
    table_layout_pages: List[int] = [int(page) for page in (merged.get("tableLayoutPages") or []) if page]
    page_router_raw: Any = merged.get("pageRouter")
    page_router: Dict[int, Tuple[File, int]] = page_router_raw if isinstance(page_router_raw, dict) else {}
    parts: List[Dict[str, Any]] = [item for item in (merged.get("parts") or []) if isinstance(item, dict)]

    report_candidates: Dict[str, Any] = {}
    extraction_quality: Dict[str, Any] = {}
    if report_text.strip():
        # 空槽二次核实：先按合并后全文（全局页）定位空槽，再用第二通道交叉核对回填；
        # 核对不到的再用「页图定向核对」兜底（仅 PDF、页数在阈值内、仅针对存在空槽的页）
        slots = find_empty_slots(report_text)
        page_verifier = None
        if slots and page_router:
            verified_pages: set = set()

            def _verify_slot_by_page(page_no: int, anchor: str, hint: str) -> str:
                # 全局页号受 SLOT_VISION_MAX_PAGES 总量限制，避免多份文件叠加后成本失控
                if page_no not in verified_pages:
                    if len(verified_pages) >= SLOT_VISION_MAX_PAGES:
                        return ""
                    verified_pages.add(page_no)
                target: Optional[Tuple[File, int]] = page_router.get(int(page_no))
                if not target:
                    return ""
                file_obj, local_page = target
                # 页图核对必须用「该份文件的局部页号」，否则会取错页
                return ask_slot_inner_by_image(ctx, file_obj, local_page, anchor, hint)

            page_verifier = _verify_slot_by_page
        repair = verify_and_fill_empty_slots(report_text, alt_texts, slots, page_verifier=page_verifier)
        repaired_text = repair.get("text")
        if isinstance(repaired_text, str) and repaired_text:
            report_text = repaired_text
        # 字段候选装配：把 KV 行 / 表格单元格 / 标准编号整理成「目标字段→候选值（带页码）」，
        # 让结构化抽取从「整篇找字段」变为「在候选表里选值 + 归一」，从机制上消除错配与改写
        # 候选表是增强项：装配失败不能连带丢掉已成功提取的 reportText，降级为空表继续
        try:
            report_candidates = build_candidates(report_text, table_fields, tables)
            report_candidates = augment_missing(report_text, report_candidates, table_fields)
        except Exception as e:  # noqa: BLE001 - 候选装配失败降级，不阻断主链路
            logger.error("字段候选装配失败（降级为空候选表，抽取改走纯文本路径）：%s", e)
            report_candidates = {}
        # 页级抽取质量自检：标注可疑页（空页/单字成行/数字单位断行/括号不配平/第二通道更完整/空槽未核实）
        # 多列表格页单独标记：这类页文本层按视觉行拼接，文字「错位」多为抽取伪影，审核侧据此降级待确认
        # 表格视图单独保存：留在正文里会让字段抽取节点把表头（如「单位」）当成字段值
        report_text, table_views = split_table_views(report_text)
        unresolved_slots = repair.get("unresolved")
        try:
            extraction_quality = page_quality_report(
                report_text,
                alt_texts,
                find_empty_slots(report_text),
                int(repair.get("fill_count", 0) or 0),
                unresolved_slots if isinstance(unresolved_slots, list) else None,
                table_layout_pages,
            )
        except Exception as e:  # noqa: BLE001 - 质量自检失败不阻断抽取
            logger.warning("页级抽取质量自检失败（不影响抽取）：%s", e)
            extraction_quality = {}
        if table_views:
            extraction_quality = dict(extraction_quality or {})
            extraction_quality["table_views"] = table_views
            logger.info("表格视图：%d 页已单独保存，供格式审核使用（不进入字段抽取正文）", len(table_views))

    report_library: list = []
    if report_text and report_text.strip():
        # 知识库是辅助能力：入库失败不应让整个报告侧入口失败（reportText 才是主产物）
        # 多份文件合并后只入库一份，保证知识库兜底文本与报告全文一致
        try:
            report_library = store_knowledge_doc(ctx, report_text, "报告")
        except Exception as e:  # noqa: BLE001 - 知识库异常降级
            logger.error("报告文本入库失败（降级为空知识库，reportText 仍可用）：%s", e)
            report_library = []

    part_names: List[str] = [str(item.get("name") or "") for item in parts]
    report_id = build_report_id(report_text, part_names)
    coverage: dict = (report_candidates or {}).get("coverage") or {}
    logger.info(
        "报告数据提取完成：分册 %d 份（连续性=%s），报告文本 %d 字符，知识库文档 %d 个，reportId=%s，表格结构化字段 %d 个，候选覆盖 %s/%s（缺 %s），抽取质量[%s]",
        int(parts_status.get("partCount") or 0),
        "通过" if parts_status.get("continuityOk", True) else "不通过",
        len(report_text),
        len(report_library),
        report_id,
        len(table_fields),
        coverage.get("filled", 0),
        coverage.get("total", 0),
        ",".join(coverage.get("missing", [])[:8]),
        str(extraction_quality.get("summary", "")),
    )
    return ExtractInputsOutput(
        # 长文本落 /tmp 缓存，状态里只保存引用，避免 checkpoint 反复序列化全文
        reportText=store_doc_text("report", report_text),
        reportLibrary=report_library,
        reportId=report_id,
        reportTableFields=table_fields,
        reportCandidates=report_candidates,
        extractionQuality=extraction_quality,
        reportPartsStatus=parts_status,
        # 表格行记录（一行一条、带页码与列名）：供一致性审核按行归属判定，避免文本层行拼接误配
        reportTableRows=render_table_rows(tables),
    )
