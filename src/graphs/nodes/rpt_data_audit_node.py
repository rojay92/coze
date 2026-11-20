"""报告结果一致性审核节点：比对「报告检测结果」与「原始记录检测结果 / 重新计算结果」

业务口径（与需求确认一致）：
- 多源数据审核分组下的并列分支，独立产出输出变量 `rptDataAudit`（JSON 字符串）；
- 输出契约：`{label, status(通过/不通过/待确认), details[{index, reviewContent, rptReviewValue, originReviewValue, subStatus(通过/不通过/待确认), summary}]}`，
  `details` **只保留 subStatus=不通过 的条目**，无顶层 summary、无 fileItem 分组；
- 有原始记录：各份原始记录的结果行合并后按「样品 + 检测参数」唯一对齐（同一样品同一参数合并取值并括注来源文件名），
  单侧缺失记为不通过；
- 无原始记录：比对报告结果与「按报告内分项值重算」的代表值，`originReviewValue` 留空、重算值写入 `summary`；
- **结果行完全抽取不到、或原始记录无可比结果行时判待确认**（数据缺失无法比对）；
- **结果行抽取交给模型**（原文逐字片段 `raw` 回验，回验失败直接丢弃，防幻觉），
  对齐与数值一致性一律由 `tools.result_rows_extract` 确定性比对，模型不参与判定；
- 输出固定带 `label=报告结果一致性审核`。
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._doc_text_cache import read_doc_text, read_doc_texts
from graphs.nodes._env_source import resolve_env_sources
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.state import RptDataAuditInput, RptDataAuditOutput, OriginRecordText
from tools.result_rows_extract import (
    extract_result_rows,
    match_result,
    normalize_item,
    numeric_of,
    values_close,
)

logger = logging.getLogger(__name__)

STATUS_PASS: str = "通过"
STATUS_FAIL: str = "不通过"
STATUS_PENDING: str = "待确认"
# 输出变量固定标签（输出变量属性 label=报告结果一致性审核）
OUTPUT_LABEL: str = "报告结果一致性审核"
# 单次送模型的文本上限与分片上限（超长文档按行分片多次抽取）
MAX_DOC_CHARS: int = 24000
MAX_CHUNKS: int = 3
# 单份文本最多接受的结果行数
MAX_ROWS: int = 80


# 「数值 + 单位」匹配（单位按长度降序，避免 MPa 被 m 抢先匹配）
_UNITS: Tuple[str, ...] = (
    "N/mm2", "N/mm²", "kg/m3", "kg/m³", "g/cm3", "g/cm³", "kN·m", "MPa", "kPa", "kN", "μm", "um",
    "mol/L", "pH", "℃", "°C", "mL", "mm", "cm", "%", "g", "kg", "mg", "L", "h", "min", "s", "d",
)
_VALUE_RE: re.Pattern[str] = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(" + "|".join(re.escape(unit) for unit in _UNITS) + r")?"
)
_DATE_RE: re.Pattern[str] = re.compile(r"\d{4}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?")
_STD_CODE_RE: re.Pattern[str] = re.compile(r"(?:GB|JGJ|JTG|JT|CJJ|DL|SL|TB|HG|SH|CECS|DB)\s*/?\s*[A-Z]*\s*\d+")


def _extract_values(text: str) -> List[Tuple[float, str]]:
    """抽取文本中的「数值 + 单位」对（排除日期与标准编号中的数字）"""
    cleaned: str = _DATE_RE.sub(" ", str(text or ""))
    cleaned = _STD_CODE_RE.sub(" ", cleaned)
    pairs: List[Tuple[float, str]] = []
    for match in _VALUE_RE.finditer(cleaned):
        try:
            number: float = float(match.group(1))
        except ValueError:
            continue
        pairs.append((number, str(match.group(2) or "").strip()))
    return pairs


def _load_origin_texts(origin_record_data: Any) -> List[str]:
    """读取原始记录全文（originRecordData 内携带的文本引用，统一解引用）

    文本引用可能是 `cache://doc/origin*/<digest>`，也可能是内联文本；
    `resolve_env_sources` 兼容 envTextRefs / 文本片段 / 结构化环境条件等多种形态。
    """
    refs, _names = resolve_env_sources(origin_record_data)
    if not refs:
        return []
    texts: List[str] = read_doc_texts(refs)
    return [text for text in texts if text and text.strip()]


def _content_label(sample: str, item: str) -> str:
    """条目审核内容：样品（检测参数）"""
    item_text: str = str(item or "").strip() or "检测结果"
    sample_text: str = str(sample or "").strip()
    return f"{sample_text}（{item_text}）" if sample_text else item_text


def _origin_text_of(candidates: List[Dict[str, Any]]) -> str:
    """原始记录侧取值文本：值（文件名），多值用「、」连接，重复值去重"""
    parts: List[str] = []
    for candidate in candidates:
        value: str = str(candidate.get("value", "") or "").strip()
        if not value:
            continue
        file_name: str = str(candidate.get("file_name", "") or "").strip()
        text: str = f"{value}（{file_name}）" if file_name else value
        if text not in parts:
            parts.append(text)
    return "、".join(parts)


def _unique_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按「样品 + 检测参数」去重（同一样品同一参数全局唯一，保留首次出现）"""
    unique: List[Dict[str, Any]] = []
    seen: set = set()
    for row in rows:
        item: str = normalize_item(row.get("test_item", ""))
        if not item:
            continue
        sample: str = str(row.get("sample", "") or "").strip()
        key: str = f"{sample}|{item}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def _fail_item(content: str, rpt_value: str, origin_value: str, summary: str) -> Dict[str, Any]:
    """构造一条不通过明细（index 由 _renumber 统一编号）"""
    return {
        "reviewContent": content,
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": STATUS_FAIL,
        "summary": summary,
    }


def _pending_item(content: str, rpt_value: str, origin_value: str, summary: str) -> Dict[str, Any]:
    """构造一条待确认明细（数据缺失无法比对，index 由 _renumber 统一编号）"""
    return {
        "reviewContent": content,
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": STATUS_PENDING,
        "summary": summary,
    }


def _details_with_origin(
    rpt_rows: List[Dict[str, Any]],
    org_rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """有原始记录：各份原始记录结果行合并后按「样品+检测参数」确定性比对

    - 同一样品同一参数在多份原始记录中出现时合并取值，并括注来源文件名；
    - 两侧都有且一致 → 不输出；数值无法解析为可比值的判待确认（无法比对）；
    - 仅报告侧有 / 仅原始记录侧有 → 判待确认（数据缺失无法比对），summary 说明缺失侧；
    返回值只含 subStatus=不通过/待确认 的条目（index 由调用方统一编号）。
    """
    # 原始记录按 样品|项目 与 项目 两种键归组，缺样品时退化为按项目对齐
    org_by_key: Dict[str, List[Dict[str, Any]]] = {}
    org_by_item: Dict[str, List[Dict[str, Any]]] = {}
    for row in org_rows:
        item: str = normalize_item(row.get("test_item", ""))
        if not item:
            continue
        sample: str = str(row.get("sample", "") or "").strip()
        org_by_key.setdefault(f"{sample}|{item}", []).append(row)
        org_by_item.setdefault(item, []).append(row)

    details: List[Dict[str, Any]] = []
    consumed: set = set()
    for row in _unique_rows(rpt_rows):
        item: str = normalize_item(row.get("test_item", ""))
        sample: str = str(row.get("sample", "") or "").strip()
        content: str = _content_label(sample, str(row.get("test_item", "") or ""))
        rpt_value: str = str(row.get("value", "") or "")
        candidates: List[Dict[str, Any]] = list(org_by_key.get(f"{sample}|{item}", []))
        if not candidates:
            candidates = list(org_by_item.get(item, []))
        if not candidates:
            details.append(
                _pending_item(content, rpt_value, "", f"原始记录中未找到{content}的检测结果，无法比对，请人工确认")
            )
            continue
        for candidate in candidates:
            consumed.add(id(candidate))
        org_text: str = _origin_text_of(candidates)
        org_values: List[str] = [str(candidate.get("value", "") or "") for candidate in candidates]
        verdict: Optional[bool] = match_result(rpt_value, org_values)
        if verdict:
            continue
        if verdict is None:
            # 两侧无法解析为可比数值 → 无法比对，判待确认（不做无证据判罚）
            details.append(
                _pending_item(
                    content,
                    rpt_value,
                    org_text,
                    f"报告结果 {rpt_value} 与原始记录结果 {org_text or '（空）'} 无法按数值比对，请人工确认",
                )
            )
            continue
        details.append(
            _fail_item(
                content,
                rpt_value,
                org_text,
                f"报告结果 {rpt_value} 与原始记录结果 {org_text or '（空）'} 不一致",
            )
        )

    # 原始记录有、报告缺失：同样属于结果不一致（报告应体现全部结果）
    for row in _unique_rows(org_rows):
        item: str = normalize_item(row.get("test_item", ""))
        sample: str = str(row.get("sample", "") or "").strip()
        candidates: List[Dict[str, Any]] = list(org_by_key.get(f"{sample}|{item}", []))
        if not candidates or any(id(candidate) in consumed for candidate in candidates):
            continue
        for candidate in candidates:
            consumed.add(id(candidate))
        content = _content_label(sample, str(row.get("test_item", "") or ""))
        details.append(
            _pending_item(content, "", _origin_text_of(candidates), f"报告中未找到{content}的检测结果，无法比对，请人工确认")
        )
    return _sort_details(details)


def _sort_details(details: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """结果条目稳定排序：按审核内容（样品 → 检测参数）排序，便于人工比对"""
    return sorted(details, key=lambda item: str(item.get("reviewContent", "") or ""))


def _chunks(text: str) -> List[str]:
    """按行把长文本切成若干片（每片不超过 MAX_DOC_CHARS，最多 MAX_CHUNKS 片）"""
    raw: str = str(text or "")
    if len(raw) <= MAX_DOC_CHARS:
        return [raw]
    chunks: List[str] = []
    buffer: List[str] = []
    size: int = 0
    for line in raw.splitlines():
        if size + len(line) + 1 > MAX_DOC_CHARS and buffer:
            chunks.append("\n".join(buffer))
            buffer = []
            size = 0
            if len(chunks) >= MAX_CHUNKS:
                break
        buffer.append(line)
        size += len(line) + 1
    if buffer and len(chunks) < MAX_CHUNKS:
        chunks.append("\n".join(buffer))
    return chunks


def _compact(text: str) -> str:
    """去空白用于原文片段回验（兼容换行/制表/多空格差异）"""
    return re.sub(r"\s+", "", str(text or ""))


def _rows_from_llm(
    payload: Dict[str, Any],
    source: str,
    source_text: str,
    fallback_sample: str = "",
) -> List[Dict[str, Any]]:
    """把模型抽取结果转换为内部结果行

    **每一行都必须提供原文片段 `raw`，且该片段能在源文本中逐字找到**（去空白比对），
    否则整行丢弃 —— 这是防止模型编造结果的关键约束。
    """
    raw_items: Any = payload.get("rows")
    if not isinstance(raw_items, list):
        return []
    compact_source: str = _compact(source_text)
    rows: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_fragment: str = str(item.get("raw", "") or "").strip()
        if not raw_fragment or _compact(raw_fragment) not in compact_source:
            logger.info("丢弃无原文证据的结果行：%s", raw_fragment[:60] or str(item)[:60])
            continue
        value: str = str(item.get("value", "") or "").strip()
        item_name: str = str(item.get("testItem", "") or "").strip()
        if not value or not item_name:
            continue
        pairs: List[Tuple[float, str]] = _extract_values(raw_fragment) or _extract_values(value)
        numbers: List[float] = [number for number, _unit in pairs]
        numeric = numeric_of(value)
        unit: str = ""
        for number, candidate_unit in pairs:
            if numeric is not None and abs(number - numeric) <= 1e-9 and candidate_unit:
                unit = candidate_unit
                break
        sample: str = str(item.get("sample", "") or "").strip() or fallback_sample
        rows.append(
            {
                "sample": sample,
                "test_item": item_name,
                "value": value,
                "unit": unit,
                "numeric": numeric,
                "values": numbers,
                "line": raw_fragment[:300],
                "source": source,
            }
        )
        if len(rows) >= MAX_ROWS:
            break
    return rows


def _extract_rows_llm(
    ctx: Context,
    config: RunnableConfig,
    text: str,
    source: str,
    fallback_sample: str = "",
) -> List[Dict[str, Any]]:
    """模型抽取结果行（分片调用）；模型失败时退化为规则抽取，保证分支不空转"""
    if not str(text or "").strip():
        return []
    rows: List[Dict[str, Any]] = []
    llm_ok: bool = True
    for chunk in _chunks(text):
        payload, error = safe_call_review_llm(ctx, config, {"docText": chunk})
        if error:
            llm_ok = False
            logger.warning("结果行抽取模型调用失败，退化为规则抽取：%s", error)
            break
        rows.extend(_rows_from_llm(payload, source, chunk, fallback_sample))
    if not llm_ok:
        return extract_result_rows(text, source)
    return rows


def _recompute(row: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """由行内分项值重算代表值（平均值），返回 (重算值, 单位)

    仅当行内可用数值 ≥ 2 且报告结果值可解析时返回，否则返回 (None, "")。
    """
    numbers: List[float] = [float(number) for number in (row.get("values") or [])]
    reported: Optional[float] = row.get("numeric")
    if reported is None or len(numbers) < 2:
        return None, ""
    parts: List[float] = list(numbers)
    for index, number in enumerate(parts):
        if abs(number - reported) <= 1e-9:
            parts.pop(index)
            break
    if len(parts) < 2:
        return None, ""
    return sum(parts) / len(parts), str(row.get("unit", "") or "")


def _details_without_origin(rpt_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """无原始记录：报告结果 vs 由报告内分项值重算的代表值（确定性）

    - 行内有 ≥2 个分项值 → 重算平均值并与报告结果比对，不一致才输出（originReviewValue 留空、重算值写入 summary）；
    - 无分项值可重算 → 按符合处理（不做无证据判罚，不输出）。
    """
    details: List[Dict[str, Any]] = []
    for row in _unique_rows(rpt_rows):
        sample: str = str(row.get("sample", "") or "").strip()
        content: str = _content_label(sample, str(row.get("test_item", "") or ""))
        rpt_value: str = str(row.get("value", "") or "")
        recomputed, unit = _recompute(row)
        if recomputed is None:
            continue
        recomputed_text: str = f"{recomputed:.6g}{unit}"
        if values_close(rpt_value, recomputed_text):
            continue
        details.append(
            _fail_item(
                content,
                rpt_value,
                "",
                f"无原始记录：按报告内分项值重算为 {recomputed_text}，与报告结果 {rpt_value} 不一致",
            )
        )
    return _sort_details(details)


def _status_of(details: List[Dict[str, Any]]) -> str:
    """整体结论：任一不通过 → 不通过；否则任一待确认 → 待确认；否则通过"""
    if any(str(item.get("subStatus", "") or "").strip() == STATUS_FAIL for item in details):
        return STATUS_FAIL
    if any(str(item.get("subStatus", "") or "").strip() == STATUS_PENDING for item in details):
        return STATUS_PENDING
    return STATUS_PASS


def _renumber(details: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按输出顺序重编 index（从 1 开始连续）"""
    numbered: List[Dict[str, Any]] = []
    for position, item in enumerate(details, start=1):
        entry: Dict[str, Any] = {"index": position}
        entry.update(item)
        numbered.append(entry)
    return numbered


def _payload(details: List[Dict[str, Any]]) -> str:
    """组装输出变量 JSON：label + status + details（无顶层 summary，index 连续）"""
    numbered: List[Dict[str, Any]] = _renumber(details)
    payload: Dict[str, Any] = {
        "label": OUTPUT_LABEL,
        "status": _status_of(numbered),
        "details": numbered,
    }
    return json.dumps(payload, ensure_ascii=False)


def rpt_data_audit_node(
    state: RptDataAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptDataAuditOutput:
    """
    title: 报告结果一致性审核
    desc: 报告侧结果行只抽取一次（多份报告已合并），各份原始记录的结果行也逐份抽取后**合并比对**（同一样品同一检测参数唯一，取值括注来源文件名）；按「样品+检测参数」确定性判定，只输出不通过项，契约固定为 JSON 字符串「label=报告结果一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus(通过/不通过/待确认),summary(不通过/待确认原因)}]」；原始记录为空时退化为「报告结果 vs 报告内分项值重算」，originReviewValue 留空、重算值写入 summary；结果行完全抽取不到、原始记录无可比结果行、两侧取值无法按数值比对、单侧缺失等无法比对的情形一律判待确认（不再按通过处理）
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text: str = read_doc_text(state.reportText)
    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    fallback_sample: str = ""
    raw_sample_no: Any = report_data.get("sampleNo")
    if isinstance(raw_sample_no, list) and raw_sample_no:
        fallback_sample = str(raw_sample_no[0] or "").strip()
    elif isinstance(raw_sample_no, str):
        fallback_sample = raw_sample_no.strip()

    origin_records: List[OriginRecordText] = [r for r in (state.originTexts or []) if r.hasText]

    # 报告侧结果行（模型抽取 + 原文回验；模型不可用时退化为规则抽取）——合并报告只抽一次
    rpt_rows: List[Dict[str, Any]] = _extract_rows_llm(
        ctx, config, report_text, "report", fallback_sample
    )
    logger.info(
        "报告结果一致性审核：报告结果行=%d，原始记录份数=%d",
        len(rpt_rows),
        len(origin_records),
    )

    if not rpt_rows:
        logger.info("报告结果一致性审核：未从报告中抽取到可解析的检测结果行，判待确认（无法比对）")
        return RptDataAuditOutput(
            rptDataAudit=_payload(
                [
                    _pending_item(
                        "检测结果一致性审核",
                        "",
                        "",
                        "未从报告中抽取到可解析的检测结果行，无法与原始记录比对，请人工确认",
                    )
                ]
            )
        )

    if not origin_records:
        details_none: List[Dict[str, Any]] = _details_without_origin(rpt_rows)
        logger.info(
            "报告结果一致性审核：无原始记录，按报告内分项值重算，不通过项=%d",
            len(details_none),
        )
        return RptDataAuditOutput(rptDataAudit=_payload(details_none))

    # 合并各份原始记录的结果行（同名条目由 _details_with_origin 按样品+参数合并取值）
    org_rows_all: List[Dict[str, Any]] = []
    for record in origin_records:
        origin_text: str = read_doc_text(record.fileText)
        org_rows: List[Dict[str, Any]] = _extract_rows_llm(
            ctx, config, origin_text, f"origin{record.fileIndex}", fallback_sample
        )
        if not org_rows:
            logger.info(
                "报告结果一致性审核：第 %d 份原始记录未解析出结果行，跳过该份",
                record.fileIndex,
            )
            continue
        file_name: str = str(record.fileName or f"原始记录{record.fileIndex}").strip()
        for row in org_rows:
            merged_row: Dict[str, Any] = dict(row)
            merged_row["file_name"] = file_name
            org_rows_all.append(merged_row)

    if not org_rows_all:
        logger.info("报告结果一致性审核：原始记录均未解析出可比的检测结果行，判待确认（无法比对）")
        return RptDataAuditOutput(
            rptDataAudit=_payload(
                [
                    _pending_item(
                        "检测结果一致性审核",
                        "",
                        "",
                        "原始记录均未解析出可比的检测结果行，无法比对，请人工确认",
                    )
                ]
            )
        )

    details: List[Dict[str, Any]] = _details_with_origin(rpt_rows, org_rows_all)
    logger.info(
        "报告结果一致性审核完成：不通过项=%d（报告结果行=%d，原始记录结果行=%d）",
        len(details),
        len(rpt_rows),
        len(org_rows_all),
    )
    return RptDataAuditOutput(rptDataAudit=_payload(details))
