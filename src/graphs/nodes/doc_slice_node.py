"""审核节点：报告长文档分片（长文档审核第一层：全文只切一次，后续所有维度复用）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import DocSliceInput, DocSliceOutput
from graphs.nodes._cover_flag import cover_enabled
from graphs.nodes._doc_slice_helper import build_slices, save_chunks
from graphs.nodes._table_row_helper import attach_table_rows
from graphs.nodes._table_grid_helper import attach_table_views
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)


def doc_slice_node(state: DocSliceInput, config: RunnableConfig, runtime: Runtime[Context]) -> DocSliceOutput:
    """
    title: 报告长文档分片
    desc: 按「页标记 > 换行 + 目标字符数」把报告全文切分为带页码定位的分片（目标 7000 字符/片，硬上限 9000；有封面时不切分封面页，封面由封面审核节点单独审核），分片正文写入 /tmp 缓存，图状态只保留缓存键与统计。后续分片扫描节点按批次读取缓存逐片审核，解决长文档被头尾截断导致中间内容漏审的问题。
    integrations: 无
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not isinstance(report_text, str):
        report_text = ""

    # 封面口径统一走 _cover_flag：取值来自封面抽取节点的自行判定结果（是/否），
    # true/是/1/yes 等均视为有封面，与封面审核、格式审核保持一致
    has_cover = cover_enabled(state.hasCover)
    chunks, stats = build_slices(report_text, fallback_key=state.reportId, skip_cover=has_cover)
    # 表格行记录按页码挂到分片：分片扫描时随正文送模型，判定字段归属以行记录为准，
    # 避免文本层行拼接把相邻两行的单元格值当成同一字段（跨行误配）
    attach_table_rows(chunks, str(getattr(state, "reportTableRows", "") or ""))
    # 表格视图只进审核分片：字段抽取正文已剥离视图，避免表头（如「单位」）被当成字段值
    quality: Dict[str, Any] = state.extractionQuality if isinstance(state.extractionQuality, dict) else {}
    views: Any = quality.get("table_views")
    if isinstance(views, dict) and views:
        attach_table_views(chunks, views)
    key = str(stats.get("cache_key", "") or "")
    chunk_count = int(stats.get("chunk_count", 0) or 0)
    batch_count = int(stats.get("batch_count", 0) or 0)
    page_count = int(stats.get("page_count", 0) or 0)

    if chunk_count:
        try:
            save_chunks(key, chunks, stats)
        except OSError as exc:
            # 缓存写失败：清空缓存键，下游自动回退到整篇审核逻辑，避免静默丢审
            logger.error("分片缓存写入失败，下游回退整篇模式: %s", exc)
            key = ""
            chunk_count = 0
            batch_count = 0
            stats = dict(stats)
            stats["cache_error"] = str(exc)

    logger.info(
        "报告分片完成: 总字符=%d, 页数=%d(%s), 分片数=%d, 批次=%d, 跳过分片=%d",
        int(stats.get("total_chars", 0) or 0),
        page_count,
        stats.get("page_source", ""),
        chunk_count,
        batch_count,
        int(stats.get("skipped_chunks", 0) or 0),
    )

    return DocSliceOutput(
        docChunkCacheKey=key,
        docChunkCount=chunk_count,
        docBatchCount=batch_count,
        docPageCount=page_count,
        docSliceStats=stats,
    )
