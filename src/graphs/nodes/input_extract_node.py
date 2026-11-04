"""报告数据提取节点：对报告文件做健壮文本提取（文字层/多模态OCR/扫描PDF拆页OCR兜底），存入知识库并产出报告关联键"""
import logging

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ExtractInputsInput, ExtractInputsOutput
from graphs.nodes._doc_text_cache import store_doc_text
from graphs.nodes._input_extract_helper import (
    extract_file_text,
    store_knowledge_doc,
    build_report_id,
    collect_alt_texts,
    ask_slot_inner_by_image,
    is_pdf_file,
    detect_table_layout_pages,
    SLOT_VISION_MAX_PAGES,
)
from graphs.nodes._layout_extract_helper import extract_table_fields, normalize_layout_text
from graphs.nodes._field_assembler import augment_missing, build_candidates
from graphs.nodes._extract_quality_helper import (
    find_empty_slots,
    verify_and_fill_empty_slots,
    page_quality_report,
)

logger = logging.getLogger(__name__)


def extract_inputs_node(
    state: ExtractInputsInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ExtractInputsOutput:
    """
    title: 报告数据提取
    desc: 对检测报告文件做健壮文本提取（文字层/多模态OCR/扫描版PDF逐页OCR兜底），产出报告全文 reportText 与知识库文档ID，并生成报告侧关联键 reportId；同时做空槽二次核实与页级抽取质量自检，避免抽取残缺被下游当成内容漏填；原始记录文件由并行的「原始记录数据提取」节点处理
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    report_text = ""
    table_fields: dict = {}
    report_candidates: dict = {}
    extraction_quality: dict = {}
    if state.reportfiles is not None:
        report_text = extract_file_text(ctx, state.reportfiles)
        # 版式还原：标签/值与括号内容被换行拆开时先拼回，避免下游把抽取丢失当成内容未填
        report_text = normalize_layout_text(report_text)
        # 空槽二次核实：括号内为空时先用第二通道（DOCX 全结构 / PDF 文本层）交叉核对并回填，
        # 核对不到的再用「页图定向核对」兜底（仅 PDF、页数在阈值内、仅针对存在空槽的页）
        slots = find_empty_slots(report_text)
        alt_texts = collect_alt_texts(state.reportfiles, report_text) if slots else []
        page_verifier = None
        if slots and is_pdf_file(state.reportfiles):
            report_file = state.reportfiles
            verified_pages: set = set()

            def _verify_slot_by_page(page_no: int, anchor: str, hint: str) -> str:
                # 只对「存在空槽的页」做页图核对，且总量受 SLOT_VISION_MAX_PAGES 限制，避免多页报告成本失控
                if page_no not in verified_pages:
                    if len(verified_pages) >= SLOT_VISION_MAX_PAGES:
                        return ""
                    verified_pages.add(page_no)
                return ask_slot_inner_by_image(ctx, report_file, page_no, anchor, hint)

            page_verifier = _verify_slot_by_page
        repair = verify_and_fill_empty_slots(report_text, alt_texts, slots, page_verifier=page_verifier)
        repaired_text = repair.get("text")
        if isinstance(repaired_text, str) and repaired_text:
            report_text = repaired_text
        # 表格结构化：抽取「标签→值」，供格式审核做真假缺失交叉校验
        tables: list = []
        table_fields = extract_table_fields(state.reportfiles, report_text, tables)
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
        table_layout_pages: list = []
        if is_pdf_file(state.reportfiles):
            try:
                table_layout_pages = detect_table_layout_pages(state.reportfiles)
            except Exception as e:  # noqa: BLE001 - 多列表格页探测失败仅影响降级提示
                logger.warning("多列表格页探测失败（不影响抽取）：%s", e)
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

    report_library = []
    if report_text and report_text.strip():
        # 知识库是辅助能力：入库失败不应让整个报告侧入口失败（reportText 才是主产物）
        try:
            report_library = store_knowledge_doc(ctx, report_text, "报告")
        except Exception as e:  # noqa: BLE001 - 知识库异常降级
            logger.error("报告文本入库失败（降级为空知识库，reportText 仍可用）：%s", e)
            report_library = []

    report_id = build_report_id(report_text)
    coverage: dict = (report_candidates or {}).get("coverage") or {}
    logger.info(
        "报告数据提取完成：报告文本 %d 字符，知识库文档 %d 个，reportId=%s，表格结构化字段 %d 个，候选覆盖 %s/%s（缺 %s），抽取质量[%s]",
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
    )
