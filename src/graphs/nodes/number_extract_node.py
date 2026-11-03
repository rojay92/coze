"""编号抽取节点：从报告全文中抽取报告编号/委托编号/任务编号/样品编号，含原文定位"""
import logging
import re
import unicodedata
from typing import Any, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import NumberExtractInput, NumberExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm
from graphs.nodes._anchor_helper import MAX_ANCHOR_CHARS, MIN_ANCHOR_CHARS, anchor_stats, build_anchor_text
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("reportNo", "entrustNo", "taskNo", "sampleNo")
# 锚点失效时的整篇回退输入上限（编号集中在封面/页眉，无需整篇透传）
NUMBER_FALLBACK_LIMIT = 12000
_REPORT_NO_PREFIX_RE = re.compile(
    r"^(报告编号|报告号|报告\s*no\.?|证书编号|检测报告编号|编号)\s*[:：]?\s*",
    re.IGNORECASE,
)


def _normalize_report_no_key(value: str) -> str:
    """生成报告编号比较键：全半角/破折号/空白/标签前缀归一化，字母忽略大小写"""
    text = unicodedata.normalize("NFKC", value or "").strip()
    text = _REPORT_NO_PREFIX_RE.sub("", text)
    text = re.sub(r"[－—–−]", "-", text)
    text = re.sub(r"\s+", "", text)
    return text.casefold()


def _distinct_report_numbers(number_data: dict) -> List[str]:
    """从编号抽取结果中提取归一化后不同的报告编号，保留首次出现的原文"""
    if not isinstance(number_data, dict):
        return []
    raw_items = number_data.get("reportNo")
    if isinstance(raw_items, str):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        return []

    candidates: List[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if isinstance(item, dict):
            value = str(item.get("value", "") or "").strip()
        elif isinstance(item, str):
            value = item.strip()
        else:
            continue
        if not value:
            continue
        key = _normalize_report_no_key(value)
        if not key or key in seen:
            continue
        seen.add(key)
        candidates.append(value)
    return candidates


def _first_number_value(number_data: dict, key: str = "reportNo") -> str:
    """从编号抽取结果中取指定类型的首个非空编号值"""
    if not isinstance(number_data, dict):
        return ""
    items = number_data.get(key)
    if not isinstance(items, list):
        return ""
    for item in items:
        if isinstance(item, dict):
            value = str(item.get("value", "") or "").strip()
            if value:
                return value
        elif isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def _normalize_number_data(result: Any) -> dict:
    """规范化编号抽取结果：4 类编号各为 [{value, context}] 数组"""
    data: dict = {}
    if not isinstance(result, dict) or result.get("raw"):
        logger.warning("编号抽取未返回有效JSON")
        return {key: [] for key in NUMBER_KEYS}

    for key in NUMBER_KEYS:
        raw = result.get(key)
        items: list = []
        seen: set[str] = set()
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    value = str(item.get("value", "") or "").strip()
                    context = str(item.get("context", "") or "").strip()
                    if value and value not in seen:
                        seen.add(value)
                        items.append({"value": value, "context": context})
                elif isinstance(item, str) and item.strip():
                    value = item.strip()
                    if value not in seen:
                        seen.add(value)
                        items.append({"value": value, "context": ""})
        elif isinstance(raw, str) and raw.strip():
            items.append({"value": raw.strip(), "context": ""})
        data[key] = items
    return data


def number_extract_node(
    state: NumberExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> NumberExtractOutput:
    """
    title: 报告编号抽取
    desc: 从报告全文中抽取报告编号、委托编号、任务编号、样品编号四类编号；对报告编号做归一化去重，若存在多个不同值则置 reportNoConflict=True 并输出候选列表（不中断流程，供汇总阶段提示人工确认）；否则输出首个报告编号，找不到返回空字符串，禁止编造
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not report_text or not report_text.strip():
        logger.warning("报告文本为空，编号抽取返回空结果")
        return NumberExtractOutput(
            reportNo="", entrustNo="", taskNo="", sampleNo="",
            reportNoData={key: "" for key in NUMBER_KEYS},
        )

    # 字段级锚点检索：只送「编号/样品/签署」相关行窗口，不再整篇入模
    anchor_text: str = build_anchor_text(
        report_text,
        kinds=("number", "sample", "person"),
        max_chars=MAX_ANCHOR_CHARS,
    )
    if anchor_text:
        prompt_text: str = anchor_text
        # 锚点命中过少时补一段文档开头（封面区通常同时含多类编号），避免漏抽
        if len(prompt_text) < MIN_ANCHOR_CHARS:
            prompt_text = f"{report_text[:1200]}\n===== 关键字段锚点窗口 =====\n{anchor_text}"
        stat: dict = anchor_stats(report_text, prompt_text)
        logger.info(
            "编号抽取使用锚点检索: 原文 %d 字符 → 输入 %d 字符（节省 %.1f%%）",
            stat["total_chars"],
            len(prompt_text),
            stat["save_ratio"] * 100,
        )
    else:
        prompt_text = clip_for_llm(report_text, limit=NUMBER_FALLBACK_LIMIT, title="报告全文")
        logger.info("编号抽取未命中锚点，回退整篇截断（%d 字符）", len(prompt_text))

    result, llm_error = safe_call_review_llm(
        ctx, config,
        {"reportText": prompt_text},
    )
    if llm_error:
        logger.error("报告编号抽取调用大模型失败: %s", llm_error)
    number_data = _normalize_number_data(result)

    report_no_candidates = _distinct_report_numbers(number_data)
    report_no_conflict = len(report_no_candidates) >= 2
    conflict_message = ""
    if report_no_conflict:
        conflict_message = "报告编号存在多个不同值：" + "、".join(report_no_candidates)
        logger.warning(conflict_message)

    rpt_no = report_no_candidates[0] if report_no_candidates else ""
    entrust_no = _first_number_value(number_data, "entrustNo")
    task_no = _first_number_value(number_data, "taskNo")
    sample_no = _first_number_value(number_data, "sampleNo")
    report_no_data = {
        "reportNo": rpt_no,
        "entrustNo": entrust_no,
        "taskNo": task_no,
        "sampleNo": sample_no,
    }
    total = sum(len(number_data.get(key, [])) for key in NUMBER_KEYS)
    logger.info(
        f"编号抽取完成，共抽取 {total} 个编号，报告编号(reportNo)={rpt_no or '未抽取到'}"
        f"，候选报告编号={report_no_candidates or '无'}"
        f"，委托编号={entrust_no or '空'}，任务编号={task_no or '空'}，样品编号={sample_no or '空'}"
    )
    return NumberExtractOutput(
        reportNo=rpt_no, entrustNo=entrust_no, taskNo=task_no, sampleNo=sample_no,
        reportNoData=report_no_data,
        reportNoConflict=report_no_conflict,
        reportNoCandidates=report_no_candidates,
        reportNoConflictMessage=conflict_message,
    )
