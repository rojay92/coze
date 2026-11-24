"""分片扫描循环子图（列表循环）

主图中的 `chunk_scan` 节点调用本子图；子图按批次遍历分片缓存，
每个批次内并发调用大模型对若干分片做「多维度合并扫描」，实现全文 100% 覆盖且只读一遍。

循环结构：
    scan_batch → (还有批次) → scan_batch → ... → END
"""
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, END
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ChunkLoopState, ChunkBatchOutput
from graphs.nodes._audit_item_schema import UNNAMED_FIELD
from graphs.nodes._prescreen_helper import (
    data_duplicate_groups,
    hint_signals,
    is_low_value,
    load_dup_config,
    rule_signals,
)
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
# 单批次并发度（可用环境变量 CHUNK_BATCH_WORKERS 覆盖，默认 6）
BATCH_WORKERS = max(1, int(os.environ.get("CHUNK_BATCH_WORKERS", "6")))
# 可疑引文前后保留的上下文字符数（用于构造精审窗口）
SUSPECT_RADIUS = 240
# 精审窗口文本总长上限（字符），超过则丢弃靠后的窗口
SUSPECT_MAX_CHARS = 2600
# 模板化重复聚焦文本长度上限（字符）
REPEAT_FOCUS_MAX_CHARS = 1600
# 精审窗口说明，避免模型把窗口之间的省略误判为内容缺失/错乱
WINDOW_NOTICE = (
    "【重要说明】以下内容是从同一分片中截取的部分窗口，窗口之间以及窗口两端都可能存在省略或断句，"
    "这是检索截取造成的结果。严禁据此判定内容缺失、错乱、前后不连续或内容截断；"
    "只就完整呈现的文字核对错别字、单位、编号、取值一致性等问题。"
)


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
    field = str(raw.get("field", "") or raw.get("field_name", "") or "").strip() or UNNAMED_FIELD
    type_name = _normalize_type(str(raw.get("type", "") or ""), field, summary)
    scope = _normalize_scope(str(raw.get("scope", "") or ""), type_name)
    # 分片页码范围（如 6-8）不能当作单条问题的精确页码，只保留单页分片的继承
    chunk_pages = str(chunk.get("pages", "") or "").strip()
    page = str(raw.get("page", "") or "").strip()
    if not page:
        page = chunk_pages if chunk_pages and not re.search(r"[-–~—至]", chunk_pages) else ""
    return {
        "chunk_id": int(chunk.get("chunk_id", 0) or 0),
        "pages": str(chunk.get("pages", "") or ""),
        "field": field,
        "summary": summary,
        "type": type_name,
        "page": page,
        "scope": scope,
        "match": "不通过",
        "source": "model",
    }


def _model_text(chunk: Dict[str, Any]) -> str:
    """模型阅读用的分片正文：带【第N页】页锚 + 本分片的表格行记录

    规则判定仍使用不带锚的 chunk["text"]，避免锚行干扰行级判重。
    表格行记录（attach_table_rows 按页码挂载）是一行一条、带列名的结构化记录，
    供模型判定「两处取值是否属于同一行」，避免文本层行拼接把相邻两行单元格值当成同一字段。
    """
    marked = str(chunk.get("text_marked", "") or "")
    body = marked if marked.strip() else str(chunk.get("text", "") or "")
    rows = str(chunk.get("table_rows", "") or "").strip()
    if rows:
        body = f"{body}\n\n【本分片表格行记录（一行一条；判定字段归属以本块为准）】\n{rows}\n"
    # 表格视图（按页坐标还原的矩阵）只给审核用：字段抽取正文不含视图，避免表头被当成字段值
    table_view = str(chunk.get("table_view", "") or "").strip()
    if table_view:
        body = (
            f"{body}\n\n【本分片表格视图（按页面坐标还原的表格矩阵；表内判定以本块为准，"
            f"「325/325」这类写法是同一单元格内多个试件的实测值，不属于无数值）】\n{table_view}\n"
        )
    return body


def _scan_one_chunk(
    ctx: Context,
    config: RunnableConfig,
    chunk: Dict[str, Any],
    hints: str = "",
) -> Tuple[List[Dict[str, Any]], str]:
    """扫描单个分片，返回 (问题清单, 错误信息)"""
    payload: Dict[str, Any] = {
        "chunk_id": chunk.get("chunk_id", ""),
        "pages": chunk.get("pages", ""),
        "chunk_text": _model_text(chunk),
        "prescreen_hints": hints or "无",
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


def _prescreen_suspects(
    ctx: Context,
    config: RunnableConfig,
    chunk: Dict[str, Any],
) -> Tuple[List[str], List[str], str]:
    """轻量模型标记可疑原文，返回 (引文列表, 可疑类型列表, 错误信息)"""
    payload: Dict[str, Any] = {
        "chunk_id": chunk.get("chunk_id", ""),
        "pages": chunk.get("pages", ""),
        "chunk_text": _model_text(chunk),
    }
    try:
        result = call_review_llm(ctx, config, payload)
    except Exception as exc:  # noqa: BLE001
        return [], [], f"分片{chunk.get('chunk_id')} 预筛异常: {type(exc).__name__}: {exc}"

    raw_items: Any = result.get("suspects")
    if not isinstance(raw_items, list):
        return [], [], ""

    quotes: List[str] = []
    kinds: List[str] = []
    for raw in raw_items:
        if isinstance(raw, dict):
            quote = str(raw.get("quote", "") or "").strip()
            kind = str(raw.get("kind", "") or "").strip()
        elif isinstance(raw, str):
            quote = raw.strip()
            kind = ""
        else:
            continue
        if len(quote) >= 8:
            quotes.append(quote)
            if kind:
                kinds.append(kind)
    return quotes[:6], kinds, ""


def _build_suspect_windows(text: str, quotes: List[str]) -> str:
    """把可疑引文还原成原文窗口（引文 ± 上下文），拼成只含可疑局部的精审输入"""
    spans: List[Tuple[int, int]] = []
    for quote in quotes:
        position: int = text.find(quote)
        if position < 0:
            continue
        start: int = max(0, position - SUSPECT_RADIUS)
        end: int = min(len(text), position + len(quote) + SUSPECT_RADIUS)
        spans.append((start, end))
    if not spans:
        return ""

    spans.sort()
    merged: List[Tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + 40:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    parts: List[str] = []
    total: int = 0
    for start, end in merged:
        piece: str = text[start:end].strip()
        if not piece:
            continue
        if total + len(piece) > SUSPECT_MAX_CHARS:
            break
        parts.append(piece)
        total += len(piece) + 10
    if not parts:
        return ""
    return WINDOW_NOTICE + "\n" + "\n--- 窗口分隔 ---\n".join(parts)


def _build_repeat_focus_text(text: str, groups: List[List[str]]) -> str:
    """模板化重复命中时，只送「片段开头 + 重复条文样本」，把整片精审压缩到千字符级"""
    head: str = text[:600]
    # 按行边界截断，避免把半句话交给模型导致误判「内容截断」
    cut: int = head.rfind("\n")
    if cut > 200:
        head = head[:cut]
    parts: List[str] = [WINDOW_NOTICE, head.strip()]
    total: int = len(head)
    for group in groups[:3]:
        block: str = f"【重复条文样本（同源表述共 {len(group)} 条）】\n" + "\n".join(group[:4])
        if total + len(block) > REPEAT_FOCUS_MAX_CHARS:
            break
        parts.append(block)
        total += len(block)
    return "\n--- 窗口分隔 ---\n".join(parts)


def _scan_whole_chunk(
    ctx: Context,
    config: RunnableConfig,
    chunk: Dict[str, Any],
    hints: str,
    outcome: Dict[str, Any],
) -> Dict[str, Any]:
    """整片强模型精审（规则命中或预筛异常时使用）"""
    outcome["deep"] = True
    items, error = _scan_one_chunk(ctx, config, chunk, hints)
    existing: List[Dict[str, Any]] = outcome.get("issues") if isinstance(outcome.get("issues"), list) else []
    outcome["issues"] = list(existing) + list(items)
    outcome["error"] = error
    if error:
        outcome["status"] = "fail"
    return outcome


def _page_text(pages: List[int]) -> str:
    """把真实页码集合拼成可读页范围（用于 page/pages 字段与排序）"""
    clean: List[int] = sorted({page for page in pages if page > 0})
    if not clean:
        return ""
    if len(clean) == 1:
        return str(clean[0])
    return f"{clean[0]}-{clean[-1]}"


def _sample_page(group: Dict[str, Any], index: int) -> str:
    """取组内第 index 行的真实页码文案"""
    pages = group.get("pages")
    if not isinstance(pages, list) or index >= len(pages):
        return ""
    page = pages[index]
    if isinstance(page, int) and page > 0:
        return f"（第{page}页）"
    return ""


def _build_dup_issue(chunk: Dict[str, Any], groups: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把数据级重复组转成一条「检测过程记录重复」问题（含真实页码与原文样本）

    证据分级：逐字重复 → 不通过；仅空格/标点差异（弱证据）→ 待确认，
    避免续表表头/版式抽取伪影被直接判成不符项。
    """
    real_pages: List[int] = []
    keys: List[str] = []
    counts: List[int] = []
    samples: List[List[str]] = []
    for group in groups:
        pages = group.get("real_pages")
        if isinstance(pages, list):
            for page in pages:
                if isinstance(page, int) and page > 0 and page not in real_pages:
                    real_pages.append(page)
        keys.append(str(group.get("key", "") or ""))
        counts.append(int(group.get("count", 0) or 0))
        lines = group.get("lines")
        samples.append([str(line) for line in lines[:2]] if isinstance(lines, list) else [])

    first: Dict[str, Any] = groups[0] if groups else {}
    first_lines = first.get("lines")
    sample_a: str = str(first_lines[0]) if isinstance(first_lines, list) and first_lines else ""
    sample_b: str = str(first_lines[1]) if isinstance(first_lines, list) and len(first_lines) > 1 else sample_a
    evidence: str = str(first.get("evidence", "data") or "data")
    total_lines: int = sum(counts)
    summary: str = (
        f"本片段检出 {total_lines} 条文字一致的重复行（{len(groups)} 组，最长一组 {max(counts) if counts else 0} 条）："
        f"A：{sample_a}{_sample_page(first, 0)}；B：{sample_b}{_sample_page(first, 1)}"
    )
    if evidence != "verbatim":
        summary += "；A、B 仅空格/标点差异、数值与文字一致（弱证据，需人工确认是否为跨页续表/版式重复）"

    real_page_text: str = _page_text(real_pages)
    return {
        "chunk_id": int(chunk.get("chunk_id", 0) or 0),
        "pages": str(chunk.get("pages", "") or ""),
        "field": "检测过程记录重复",
        "summary": summary,
        "type": "其他",
        "page": real_page_text or str(chunk.get("pages", "") or ""),
        "scope": "context",
        "match": "不通过" if evidence == "verbatim" else "待确认",
        "source": "rule",
        "dup_key": keys,
        "dup_evidence": evidence,
        "dup_pages": sorted(real_pages),
        "dup_group_size": counts,
        "dup_samples": samples,
    }


def _process_chunk(
    ctx: Context,
    deep_config: RunnableConfig,
    prescreen_config: RunnableConfig,
    chunk: Dict[str, Any],
    dup_cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """两阶段处理单个分片：规则强信号 → 低信息量 → 轻量模型标记可疑点 → 强模型只确认可疑窗口"""
    text = str(chunk.get("text", "") or "")
    raw_spans = chunk.get("page_spans")
    page_spans: List[Dict[str, Any]] = raw_spans if isinstance(raw_spans, list) else []
    outcome: Dict[str, Any] = {
        "status": "scan",
        "issues": [],
        "error": "",
        "prescreened": False,
        "deep": False,
    }

    # 阶段一之 A：强信号命中 → 精审；仅「数据级重复」由规则确定性产出问题
    signals = rule_signals(text, page_spans, dup_cfg)
    hints = hint_signals(text, page_spans, dup_cfg) + signals
    if signals:
        dup_groups: List[Dict[str, Any]] = data_duplicate_groups(text, page_spans, dup_cfg)
        if dup_groups:
            # 只有「整行文字与数值都一致（且跨页）」的重复才由规则确定性判定；
            # 模板相同（记录表）、同页重复（抽取伪影）均不产出结论。
            outcome["issues"] = [_build_dup_issue(chunk, dup_groups)]
            focus_chunk: Dict[str, Any] = dict(chunk)
            focus_chunk["text"] = _build_repeat_focus_text(
                text, [list(group.get("lines", [])) for group in dup_groups]
            )
            return _scan_whole_chunk(ctx, deep_config, focus_chunk, "；".join(hints), outcome)
        return _scan_whole_chunk(ctx, deep_config, chunk, "；".join(hints), outcome)

    # 阶段一之 B：低信息量分片（目录/点线/符号页）直接跳过
    if is_low_value(text):
        outcome["status"] = "skip"
        return outcome

    # 阶段一之 C：轻量模型标记可疑原文
    quotes, kinds, prescreen_error = _prescreen_suspects(ctx, prescreen_config, chunk)
    outcome["prescreened"] = True
    if prescreen_error:
        # 预筛异常时保守处理：整片精审，保证不漏审
        return _scan_whole_chunk(ctx, deep_config, chunk, "预筛调用异常，改为整片精审", outcome)
    if not quotes:
        outcome["status"] = "skip"
        return outcome

    # 阶段二：强模型只确认可疑窗口（不再读整片，输入通常只有几百字符）
    window_text: str = _build_suspect_windows(text, quotes)
    if not window_text:
        # 引文无法在原文定位（模型改写），保守回退整片精审
        return _scan_whole_chunk(ctx, deep_config, chunk, "预筛引文无法定位，改为整片精审", outcome)

    deep_chunk: Dict[str, Any] = dict(chunk)
    deep_chunk["text"] = window_text
    hint_text: str = "预筛标出的可疑类型：" + "、".join(sorted(set(kinds))) if kinds else "预筛已标出可疑点"
    return _scan_whole_chunk(ctx, deep_config, deep_chunk, hint_text, outcome)


def scan_batch_node(state: ChunkLoopState, config: RunnableConfig, runtime: Runtime[Context]) -> ChunkBatchOutput:
    """处理一个批次：两阶段扫描（规则/低信息量/轻量预筛 → 强模型精审）"""
    ctx = runtime.context
    batch = get_batch(state.cacheKey, state.batchIndex, BATCH_SIZE)
    next_index = state.batchIndex + 1

    issues: List[Dict[str, Any]] = list(state.issues)
    errors: List[str] = list(state.errors)
    scanned = state.scannedChunks
    failed = state.failedChunks
    covered = state.coveredChars
    prescreened = state.prescreenedChunks
    deep_scanned = state.deepScannedChunks
    skipped_by_prescreen = state.skippedByPrescreen

    metadata: Any = config.get("metadata") if isinstance(config, dict) else None
    meta_dict: Dict[str, Any] = metadata if isinstance(metadata, dict) else {}
    deep_cfg_path: Any = meta_dict.get("llm_cfg")
    prescreen_cfg_path: Any = meta_dict.get("prescreen_llm_cfg") or deep_cfg_path

    # 子图内部通过 config.metadata 传参（配置路径均由主图 add_node 注入，节点内不硬编码）
    deep_config: Dict[str, Any] = {"metadata": {"llm_cfg": deep_cfg_path}}
    prescreen_config: Dict[str, Any] = {"metadata": {"llm_cfg": prescreen_cfg_path}}

    target = [chunk for chunk in batch if not bool(chunk.get("skip"))]
    # 判重阈值每批次加载一次（配置缺失/非法时内部回退默认值，不阻断审核）
    dup_cfg: Dict[str, Any] = load_dup_config()
    # 跳过的分片（空白/目录点线）仍计入覆盖度，但不产生模型调用
    for chunk in batch:
        if bool(chunk.get("skip")):
            covered += len(str(chunk.get("text", "") or ""))

    if target:
        with ThreadPoolExecutor(max_workers=min(BATCH_WORKERS, len(target))) as executor:
            futures = [
                executor.submit(_process_chunk, ctx, deep_config, prescreen_config, chunk, dup_cfg)
                for chunk in target
            ]
            for index, future in enumerate(futures):
                chunk = target[index]
                try:
                    outcome: Dict[str, Any] = future.result()
                except Exception as exc:  # noqa: BLE001
                    outcome = {
                        "status": "fail",
                        "issues": [],
                        "error": f"分片{chunk.get('chunk_id')}: {type(exc).__name__}: {exc}",
                        "prescreened": False,
                        "deep": False,
                    }
                covered += len(str(chunk.get("text", "") or ""))
                if bool(outcome.get("prescreened")):
                    prescreened += 1
                if bool(outcome.get("deep")):
                    deep_scanned += 1
                status = str(outcome.get("status", "scan"))
                if status == "fail":
                    failed += 1
                    error_text = str(outcome.get("error", "") or "")
                    if error_text and len(errors) < MAX_ERRORS:
                        errors.append(error_text)
                    logger.warning("分片扫描失败: %s", error_text)
                    continue
                scanned += 1
                if status == "skip":
                    skipped_by_prescreen += 1
                    continue
                chunk_issues: Any = outcome.get("issues")
                if isinstance(chunk_issues, list):
                    issues.extend(chunk_issues)

    logger.info(
        "分片扫描批次 %d/%d 完成: 本批 %d 片, 累计处理 %d 片(其中精审 %d 片, 预筛跳过 %d 片, 预筛调用 %d 次), "
        "失败 %d 片, 问题 %d 条",
        next_index,
        state.batchCount,
        len(batch),
        scanned,
        deep_scanned,
        skipped_by_prescreen,
        prescreened,
        failed,
        len(issues),
    )
    return ChunkBatchOutput(
        batchIndex=next_index,
        issues=issues,
        scannedChunks=scanned,
        failedChunks=failed,
        coveredChars=covered,
        prescreenedChunks=prescreened,
        deepScannedChunks=deep_scanned,
        skippedByPrescreen=skipped_by_prescreen,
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
