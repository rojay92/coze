"""分片扫描循环子图（列表循环）

主图中的 `chunk_scan` 节点调用本子图；子图按批次遍历分片缓存，
每个批次内并发调用大模型对若干分片做「多维度合并扫描」，实现全文 100% 覆盖且只读一遍。

循环结构：
    scan_batch → (还有批次) → scan_batch → ... → END
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, END
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ChunkLoopState, ChunkBatchOutput
from graphs.nodes._doc_slice_helper import BATCH_SIZE, get_batch
from graphs.nodes._llm_helper import call_review_llm

logger = logging.getLogger(__name__)

# 问题类型枚举（与格式审核节点保持一致的词表）
TYPE_ENUM = (
    "字段缺失",
    "字段不一致",
    "编号不一致",
    "页眉页脚异常",
    "页码异常",
    "章节缺失",
    "章节序号异常",
    "内容不连续",
    "格式异常",
    "错别字",
    "语句不通",
    "逻辑矛盾",
    "其他",
)
# 审核范围分类：格式 / 文字 / 上下文一致性
SCOPE_ENUM = ("format", "language", "context")

# 失败原因最多保留条数，避免状态膨胀
MAX_ERRORS = 10
# 单批次并发度
BATCH_WORKERS = 4


def _normalize_type(raw_type: str, field: str, summary: str) -> str:
    """归一化问题类型：非法值按关键词兜底推导"""
    value = (raw_type or "").strip()
    if value in TYPE_ENUM:
        return value
    text = f"{field}{summary}"
    if "页码" in text or "页脚标" in text:
        return "页码异常"
    if "页眉" in text or "页脚" in text:
        return "页眉页脚异常"
    if "错别字" in text or "别字" in text or "应为" in text:
        return "错别字"
    if "语句" in text or "语病" in text or "不通" in text:
        return "语句不通"
    if "矛盾" in text or "不一致" in text or "不符" in text:
        return "逻辑矛盾"
    if "序号" in text:
        return "章节序号异常"
    if "章节" in text:
        return "章节缺失"
    if "连续" in text or "跳页" in text or "空白页" in text or "重复页" in text:
        return "内容不连续"
    if "格式" in text or "字体" in text or "字号" in text or "排版" in text or "乱码" in text:
        return "格式异常"
    if "缺失" in text or "缺少" in text or "未填" in text or "为空" in text:
        return "字段缺失"
    return "其他"


def _normalize_scope(raw_scope: str, type_name: str) -> str:
    """归一化审核范围：非法值按问题类型推导"""
    value = (raw_scope or "").strip().lower()
    if value in SCOPE_ENUM:
        return value
    if type_name == "错别字" or type_name == "语句不通":
        return "language"
    if type_name in ("字段不一致", "编号不一致", "逻辑矛盾"):
        return "context"
    return "format"


def _normalize_item(raw: Any, chunk: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把模型输出的单条问题归一化为内部结构，非法条目返回 None"""
    if not isinstance(raw, dict):
        return None
    summary = str(raw.get("summary", "") or raw.get("Summary", "") or "").strip()
    if not summary:
        return None
    field = str(raw.get("field", "") or raw.get("field_name", "") or "").strip() or "未命名审核项"
    type_name = _normalize_type(str(raw.get("type", "") or ""), field, summary)
    scope = _normalize_scope(str(raw.get("scope", "") or ""), type_name)
    page = str(raw.get("page", "") or "").strip() or str(chunk.get("pages", "") or "")
    return {
        "chunk_id": int(chunk.get("chunk_id", 0) or 0),
        "pages": str(chunk.get("pages", "") or ""),
        "field": field,
        "summary": summary,
        "type": type_name,
        "page": page,
        "scope": scope,
        "match": "不通过",
    }


def _scan_one_chunk(
    ctx: Context,
    config: RunnableConfig,
    chunk: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], str]:
    """扫描单个分片，返回 (问题清单, 错误信息)"""
    payload: Dict[str, Any] = {
        "chunk_id": chunk.get("chunk_id", ""),
        "pages": chunk.get("pages", ""),
        "chunk_text": chunk.get("text", ""),
    }
    try:
        result = call_review_llm(ctx, config, payload)
    except Exception as exc:  # noqa: BLE001
        return [], f"分片{chunk.get('chunk_id')}: {type(exc).__name__}: {exc}"

    raw_items = result.get("issues")
    if not isinstance(raw_items, list):
        raw_items = result.get("审核内容")
    if not isinstance(raw_items, list):
        return [], ""
    issues: List[Dict[str, Any]] = []
    for raw in raw_items:
        item = _normalize_item(raw, chunk)
        if item is not None:
            issues.append(item)
    return issues, ""


def scan_batch_node(state: ChunkLoopState, config: RunnableConfig, runtime: Runtime[Context]) -> ChunkBatchOutput:
    """处理一个批次：并发扫描批次内的分片（跳过无可审内容的分片）"""
    ctx = runtime.context
    batch = get_batch(state.cacheKey, state.batchIndex, BATCH_SIZE)
    next_index = state.batchIndex + 1

    issues: List[Dict[str, Any]] = list(state.issues)
    errors: List[str] = list(state.errors)
    scanned = state.scannedChunks
    failed = state.failedChunks
    covered = state.coveredChars

    target = [chunk for chunk in batch if not bool(chunk.get("skip"))]
    # 跳过的分片（空白/目录点线）仍计入覆盖度，但不产生模型调用
    for chunk in batch:
        if bool(chunk.get("skip")):
            covered += len(str(chunk.get("text", "") or ""))

    if target:
        with ThreadPoolExecutor(max_workers=min(BATCH_WORKERS, len(target))) as executor:
            futures = [executor.submit(_scan_one_chunk, ctx, config, chunk) for chunk in target]
            for index, future in enumerate(futures):
                chunk = target[index]
                try:
                    chunk_issues, error = future.result()
                except Exception as exc:  # noqa: BLE001
                    chunk_issues, error = [], f"分片{chunk.get('chunk_id')}: {type(exc).__name__}: {exc}"
                covered += len(str(chunk.get("text", "") or ""))
                if error:
                    failed += 1
                    if len(errors) < MAX_ERRORS:
                        errors.append(error)
                    logger.warning("分片扫描失败: %s", error)
                else:
                    scanned += 1
                    issues.extend(chunk_issues)

    logger.info(
        "分片扫描批次 %d/%d 完成: 本批 %d 片, 累计扫描 %d 片, 失败 %d 片, 问题 %d 条",
        next_index,
        state.batchCount,
        len(batch),
        scanned,
        failed,
        len(issues),
    )
    return ChunkBatchOutput(
        batchIndex=next_index,
        issues=issues,
        scannedChunks=scanned,
        failedChunks=failed,
        coveredChars=covered,
        errors=errors,
    )


def should_scan_next(state: ChunkLoopState) -> str:
    """
    title: 是否继续扫描下一批
    desc: 当前批次下标小于批次总数时继续循环，否则结束分片扫描
    """
    if state.batchIndex < state.batchCount:
        return "继续"
    return "结束"


_builder = StateGraph(ChunkLoopState, input_schema=ChunkLoopState, output_schema=ChunkLoopState)
_builder.add_node("scan_batch", scan_batch_node)
_builder.set_entry_point("scan_batch")
_builder.add_conditional_edges(
    source="scan_batch",
    path=should_scan_next,
    path_map={
        "继续": "scan_batch",
        "结束": END,
    },
)

chunk_loop_graph = _builder.compile()
