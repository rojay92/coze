"""审核节点：分片扫描（调用分片扫描循环子图，全文只入模一遍）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ChunkScanInput, ChunkScanOutput
from graphs.nodes._doc_slice_helper import build_coverage, load_chunks
from graphs.loop_graph import chunk_loop_graph

logger = logging.getLogger(__name__)


def chunk_scan_node(state: ChunkScanInput, config: RunnableConfig, runtime: Runtime[Context]) -> ChunkScanOutput:
    """
    title: 报告分片扫描
    desc: 调用分片扫描循环子图，按批次（每批 4 片并发）读取 /tmp 分片缓存逐片审核，一次调用同时输出格式、文字、上下文一致性三类问题，实现全文 100% 覆盖且全文只读一遍。分片为空或全部失败时返回空结果，下游自动回退整篇审核模式。
    integrations: 大语言模型
    """
    cache_key = state.docChunkCacheKey if isinstance(state.docChunkCacheKey, str) else ""
    batch_count = int(state.docBatchCount or 0)

    if not cache_key or batch_count <= 0:
        logger.info("分片扫描跳过: 无可用分片（下游回退整篇审核）")
        return ChunkScanOutput(
            chunkIssues=[],
            scanCoverage={"reason": "无可扫描分片", "scanned_chunks": 0, "failed_chunks": 0},
        )

    payload: Dict[str, Any] = load_chunks(cache_key)
    stats: Dict[str, Any] = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}

    metadata: Any = config.get("metadata") if isinstance(config, dict) else None
    llm_cfg: Any = metadata.get("llm_cfg") if isinstance(metadata, dict) else None
    if not isinstance(llm_cfg, str) or not llm_cfg.strip():
        raise ValueError("分片扫描节点缺少 metadata.llm_cfg 配置")
    prescreen_llm_cfg: Any = metadata.get("prescreen_llm_cfg") if isinstance(metadata, dict) else None

    # 子图节点同样通过 config.metadata 读取模型配置（配置路径由主图 add_node 注入，禁止在节点内硬编码）
    sub_config: Dict[str, Any] = {
        "metadata": {
            "llm_cfg": llm_cfg,
            "prescreen_llm_cfg": prescreen_llm_cfg if isinstance(prescreen_llm_cfg, str) else llm_cfg,
        },
        # 子图每处理一个批次消耗一个超级步，LangGraph 默认 recursion_limit=25，
        # 超长报告（批次数 > 24）会误报 GraphRecursionError；这里按批次数自适应放宽上限。
        "recursion_limit": max(25, batch_count * 2 + 10),
    }

    init_state: Dict[str, Any] = {
        "cacheKey": cache_key,
        "batchCount": batch_count,
        "batchIndex": 0,
        "issues": [],
        "scannedChunks": 0,
        "failedChunks": 0,
        "coveredChars": 0,
        "prescreenedChunks": 0,
        "deepScannedChunks": 0,
        "skippedByPrescreen": 0,
        "errors": [],
    }
    try:
        result: Any = chunk_loop_graph.invoke(init_state, config=sub_config, context=runtime.context)
    except TypeError:
        # 兼容不支持 context 关键字的历史运行时
        result = chunk_loop_graph.invoke(init_state, config=sub_config)

    result_dict: Dict[str, Any] = result if isinstance(result, dict) else {}
    issues: List[dict] = result_dict.get("issues") if isinstance(result_dict.get("issues"), list) else []
    scanned = int(result_dict.get("scannedChunks", 0) or 0)
    failed = int(result_dict.get("failedChunks", 0) or 0)
    covered = int(result_dict.get("coveredChars", 0) or 0)
    prescreened = int(result_dict.get("prescreenedChunks", 0) or 0)
    deep_scanned = int(result_dict.get("deepScannedChunks", 0) or 0)
    skipped_by_prescreen = int(result_dict.get("skippedByPrescreen", 0) or 0)
    errors: List[str] = result_dict.get("errors") if isinstance(result_dict.get("errors"), list) else []

    coverage = build_coverage(
        stats,
        scanned,
        failed,
        covered,
        prescreened,
        deep_scanned,
        skipped_by_prescreen,
    )
    if errors:
        coverage["errors"] = errors[:10]

    logger.info(
        "分片扫描完成: 处理 %d 片（精审 %d 片 / 预筛跳过 %d 片 / 预筛调用 %d 次）, 失败 %d 片, 问题 %d 条, 覆盖字符 %d/%d",
        scanned,
        deep_scanned,
        skipped_by_prescreen,
        prescreened,
        failed,
        len(issues),
        covered,
        int(stats.get("total_chars", 0) or 0),
    )
    return ChunkScanOutput(chunkIssues=issues, scanCoverage=coverage)
