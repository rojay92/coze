"""编号抽取节点：从报告全文中抽取报告编号/委托编号/任务编号/样品编号，含原文定位"""
import logging
import re
import unicodedata
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import NumberExtractInput, NumberExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm
from graphs.nodes._anchor_helper import MAX_ANCHOR_CHARS, MIN_ANCHOR_CHARS, anchor_stats, build_anchor_text
from graphs.nodes._cover_detect_helper import head_block
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

NUMBER_KEYS = ("reportNo", "entrustNo", "taskNo", "sampleNo")
# 候选值长度上限：超过视为整句而非编号
MAX_NUMBER_VALUE_LEN = 60
# 候选值里不应出现的标签词（候选表可能把「报告编号：」这类标签当成值）
NUMBER_LABEL_NOISE: tuple = (
    "报告编号", "报告编码", "证书编号", "委托编号", "委托单号",
    "任务编号", "任务单号", "样品编号",
)
# 锚点失效时的整篇回退输入上限（编号集中在封面/页眉，无需整篇透传）
NUMBER_FALLBACK_LIMIT = 12000
# 各类编号在原文中的标签写法：用于区分「真实未标注（无需请模型）」与「有标签但候选表没解析到（需模型补抽）」
_NUMBER_LABEL_PATTERNS: Dict[str, tuple] = {
    "reportNo": ("报告编号", "报告号", "证书编号", "检测报告编号"),
    "entrustNo": ("委托编号", "委托单编号", "委托书编号", "委托方编号", "委托单号"),
    # 「任务单号/任务单编号」与「任务编号」在实际报告里并存：漏认会让该字段被判为
    # 「原文未标注」，从而整段编号抽取直接跳过模型（0 token），永远抽不到任务单号
    "taskNo": ("任务编号", "任务书编号", "检测任务编号", "任务单号", "任务单编号", "任务号"),
    "sampleNo": ("样品编号", "样品编码", "样品号"),
}
# 文首标题块（封面区）规则兜底：封面抽取节点用「标签:值」正则能从文首块取到报告编号，
# 编号抽取侧此前只有「候选表 + 锚点窗口模型」两路，遇到封面标签与值分行/跨列时会整条漏抽。
# 这里复用封面节点的文首块截取口径（head_block），补一层确定性兜底：候选表 > 文首块 > 模型。
_HEAD_NUMBER_RES: Dict[str, "re.Pattern[str]"] = {
    "reportNo": re.compile(r"(?:报告编号|报告编码|检测报告编号|检验报告编号)\s*[:：]\s*([^\s，,；;]{2,40})"),
    "entrustNo": re.compile(r"(?:委托单号|委托编号|委托单编号|委托书编号|委托方编号)\s*[:：]\s*([^\s，,；;]{2,40})"),
    "taskNo": re.compile(r"(?:任务单号|任务编号|任务单编号|任务书编号|检测任务编号)\s*[:：]\s*([^\s，,；;]{2,40})"),
    "sampleNo": re.compile(r"(?:样品编号|样品编码|样品号)\s*[:：]\s*([^\s，,；;]{2,40})"),
}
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


def _candidate_number_values(candidates: dict, key: str) -> List[str]:
    """从上游候选表读取某类编号的确定性候选值（原文逐字，按归一化键去重）"""
    fields: Any = candidates.get("fields") if isinstance(candidates, dict) else None
    items: Any = fields.get(key) if isinstance(fields, dict) else None
    values: List[str] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return values
    for item in items:
        raw: Any = item.get("value") if isinstance(item, dict) else item
        value: str = str(raw or "").strip()
        if not value or len(value) > MAX_NUMBER_VALUE_LEN:
            continue
        if any(label in value for label in NUMBER_LABEL_NOISE):
            continue
        norm: str = _normalize_report_no_key(value)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        values.append(value)
    return values


def _number_label_present(text: str, key: str) -> bool:
    """判断原文是否存在该类编号的标签行（无标签说明报告本身未标注，无需请模型猜）"""
    if not text:
        return False
    return any(label in text for label in _NUMBER_LABEL_PATTERNS.get(key, ()))


def _head_number_values(report_text: str) -> Dict[str, str]:
    """从文首标题块（封面区）按「标签:值」规则抽取四类编号，作为候选表之外的确定性兜底

    与封面抽取节点同源口径（复用 head_block 的文首块截取规则），只认「标签:值」结构，
    不做任何字符替换；取不到就不返回，交由模型兜底，避免编造。
    """
    block: str = head_block(report_text if isinstance(report_text, str) else "")
    if not block:
        return {}
    values: Dict[str, str] = {}
    for key, pattern in _HEAD_NUMBER_RES.items():
        matched = pattern.search(block)
        if not matched:
            continue
        value: str = (matched.group(1) or "").strip()
        if value and len(value) <= MAX_NUMBER_VALUE_LEN:
            values[key] = value
    return values


def _candidates_to_number_data(candidate_numbers: Dict[str, List[str]]) -> dict:
    """把候选表编号转换为统一的编号数据结构（context 标注来源，便于回溯）"""
    return {
        key: [{"value": value, "context": "候选表"} for value in candidate_numbers.get(key, [])]
        for key in NUMBER_KEYS
    }


def _merge_candidate_numbers(number_data: dict, candidate_numbers: Dict[str, List[str]]) -> int:
    """把候选表的确定性编号并入模型结果（候选值置于最前作为首选值），返回新增条数"""
    added: int = 0
    for key in NUMBER_KEYS:
        existing: set[str] = set()
        for item in number_data.get(key, []):
            if isinstance(item, dict):
                existing.add(_normalize_report_no_key(str(item.get("value", "") or "")))
        for value in candidate_numbers.get(key, []):
            norm: str = _normalize_report_no_key(value)
            if not norm or norm in existing:
                continue
            number_data[key].insert(0, {"value": value, "context": "候选表"})
            existing.add(norm)
            added += 1
    return added


def number_extract_node(
    state: NumberExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> NumberExtractOutput:
    """
    title: 报告编号抽取
    desc: 从报告全文中抽取报告编号、委托编号、任务编号、样品编号四类编号；取值顺序为「上游候选表确定性解析 → 文首标题块（封面区）规则兜底 → 锚点窗口大模型兜底」，候选表与文首块已命中的类别不再送模型（0 token）；对报告编号做归一化去重，若存在多个不同值则置 reportNoConflict=True 并输出候选列表（不中断流程，供汇总阶段提示人工确认）；否则输出首个报告编号，找不到返回空字符串，禁止编造
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    # 候选表优先：上游「报告数据提取」已用确定性规则解析出原文逐字的编号候选。
    # 四类编号全部命中时无需调用大模型（0 token），同时避免模型改写/漏抽编号。
    candidates: dict = state.reportCandidates if isinstance(state.reportCandidates, dict) else {}
    candidate_numbers: Dict[str, List[str]] = {
        key: _candidate_number_values(candidates, key) for key in NUMBER_KEYS
    }
    # 候补顺序（方案2）：编号抽取自身候选表 > 文首标题块（封面区）规则 > 模型锚点兜底。
    # 候选表命中优先；候选表没解析到该类编号时，用文首块「标签:值」正则补（与封面节点同源），
    # 仍没有才交给模型——避免「封面能抽到、编号抽取为空」的链路断层。
    head_numbers: Dict[str, str] = _head_number_values(report_text)
    deterministic_numbers: Dict[str, List[str]] = {}
    for key in NUMBER_KEYS:
        key_values: List[str] = list(candidate_numbers.get(key) or [])
        head_value: str = head_numbers.get(key, "")
        if not key_values and head_value:
            key_values = [head_value]
            logger.info("编号抽取文首块兜底命中 %s=%s（候选表未解析到）", key, head_value)
        deterministic_numbers[key] = key_values
    candidate_numbers = deterministic_numbers
    covered_keys: List[str] = [key for key in NUMBER_KEYS if candidate_numbers.get(key)]
    # 已定论类别：候选表已命中，或原文根本不存在该类编号的标签（真实未标注，无需请模型猜）
    label_keys: List[str] = [key for key in NUMBER_KEYS if _number_label_present(report_text, key)]
    settled_keys: List[str] = [
        key for key in NUMBER_KEYS if key in covered_keys or key not in label_keys
    ]
    text_available: bool = bool(report_text and report_text.strip())
    can_skip_llm: bool = bool(text_available and covered_keys and len(settled_keys) == len(NUMBER_KEYS))

    number_data: dict = {key: [] for key in NUMBER_KEYS}
    llm_error: str = ""
    source: str = "candidates"

    if not text_available or can_skip_llm:
        if not covered_keys:
            logger.warning("报告文本为空且候选表无编号，编号抽取返回空结果")
            return NumberExtractOutput(
                reportNo="", entrustNo="", taskNo="", sampleNo="",
                reportNoData={key: "" for key in NUMBER_KEYS},
                numberExtractStatus={
                    "status": "empty",
                    "message": "报告文本为空且无编号候选",
                    "source": "none",
                    "numberCount": 0,
                },
            )
        if not text_available:
            logger.info("报告文本为空，但候选表已命中编号 %s，直接使用候选值", ",".join(covered_keys))
        elif len(covered_keys) == len(NUMBER_KEYS):
            logger.info("编号抽取命中候选表全部四类编号（%s），跳过模型调用（0 token）", ",".join(covered_keys))
        else:
            absent_keys: List[str] = [key for key in NUMBER_KEYS if key not in label_keys]
            logger.info(
                "编号抽取跳过模型调用（0 token）：候选命中 %s，原文未标注 %s（无对应标签行）",
                ",".join(covered_keys),
                ",".join(absent_keys) or "无",
            )
        number_data = _candidates_to_number_data(candidate_numbers)
    else:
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
        source = "llm"
        # 候选值并入模型结果：候选来自原文逐字解析，作为首选值并参与冲突判定（提升冲突召回）
        added: int = _merge_candidate_numbers(number_data, candidate_numbers)
        if added:
            source = "mixed"
            logger.info("编号抽取并入候选表确定性编号 %d 条（候选值优先）", added)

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
    if llm_error and total == 0:
        number_extract_status: Dict[str, Any] = {
            "status": "failed", "message": llm_error, "source": source, "numberCount": 0
        }
    elif total == 0:
        number_extract_status = {
            "status": "empty", "message": "报告未标注编号", "source": source, "numberCount": 0
        }
    else:
        number_extract_status = {"status": "ok", "message": "", "source": source, "numberCount": total}
    logger.info(
        f"编号抽取完成（来源={source}），共抽取 {total} 个编号，报告编号(reportNo)={rpt_no or '未抽取到'}"
        f"，候选报告编号={report_no_candidates or '无'}"
        f"，委托编号={entrust_no or '空'}，任务编号={task_no or '空'}，样品编号={sample_no or '空'}"
    )
    return NumberExtractOutput(
        reportNo=rpt_no, entrustNo=entrust_no, taskNo=task_no, sampleNo=sample_no,
        reportNoData=report_no_data,
        reportNoConflict=report_no_conflict,
        reportNoCandidates=report_no_candidates,
        reportNoConflictMessage=conflict_message,
        numberExtractStatus=number_extract_status,
    )
