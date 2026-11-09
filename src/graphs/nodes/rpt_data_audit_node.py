"""报告结果一致性审核节点：比对「报告检测结果」与「原始记录检测结果 / 重新计算结果」

业务口径（与需求确认一致）：
- 多源数据审核分组下的并列分支，独立产出输出变量 `rptDataAudit`（JSON 字符串）；
- 有原始记录：按「样品编号 + 检测项目」对齐两侧结果，逐项判定一致/不一致/单侧缺失（match=false + note 含「缺失」）；
- 无原始记录：比对报告结果与「按报告内分项值重算 / 判定依据限值」的符合性，输出 `rptResult`（报告结果及重新计算结果）；
- **结果行完全抽取不到或原始记录不可解析时，直接判定通过**并说明原因（status 只允许 通过/不通过）；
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
from graphs.nodes._file_item import build_grouped_result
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


def _pick_label(sample: str, item: str) -> str:
    """条目可读名称：检测参数X（样品Y）"""
    item_text: str = item or "检测结果"
    sample_text: str = str(sample or "").strip()
    return f"{item_text}（样品 {sample_text}）" if sample_text else item_text


def _details_with_origin(
    rpt_rows: List[Dict[str, Any]],
    org_rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """有原始记录：按「样品+检测项目」确定性比对两侧结果

    - 两侧都有：数值按容差比对（原始记录多值取任一命中或平均值命中）；
    - 仅报告侧有：match=false + note「缺失」；
    - 仅原始记录侧有：以报告侧缺失记录，match=false + note「缺失」。
    """
    details: List[Dict[str, Any]] = []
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

    consumed: set = set()
    for row in rpt_rows:
        item: str = normalize_item(row.get("test_item", ""))
        if not item:
            continue
        sample: str = str(row.get("sample", "") or "").strip()
        candidates: List[Dict[str, Any]] = list(org_by_key.get(f"{sample}|{item}", []))
        if not candidates:
            candidates = list(org_by_item.get(item, []))
        label: str = _pick_label(sample, str(row.get("test_item", "") or ""))
        rpt_value: str = str(row.get("value", "") or "")
        if not candidates:
            details.append(
                {
                    "sample": sample,
                    "testItem": str(row.get("test_item", "") or ""),
                    "orgResult": "",
                    "rptResult": rpt_value,
                    "match": False,
                    "note": f"检测参数{label}结果缺失：原始记录中未找到对应结果",
                }
            )
            continue
        for candidate in candidates:
            consumed.add(id(candidate))
        org_values: List[str] = [str(candidate.get("value", "") or "") for candidate in candidates]
        verdict: Optional[bool] = match_result(rpt_value, org_values)
        if verdict is None:
            # 两侧都无法解析为可比值：按一致处理，避免无证据判罚
            details.append(
                {
                    "sample": sample,
                    "testItem": str(row.get("test_item", "") or ""),
                    "orgResult": "/".join([value for value in org_values if value]),
                    "rptResult": rpt_value,
                    "match": True,
                    "note": "检测参数结果无法解析为可比数值，按一致处理并建议人工复核",
                }
            )
            continue
        org_text: str = "、".join([value for value in org_values if value]) or "（无）"
        details.append(
            {
                "sample": sample,
                "testItem": str(row.get("test_item", "") or ""),
                "orgResult": org_text,
                "rptResult": rpt_value,
                "match": bool(verdict),
                "note": (
                    f"检测参数{label}结果一致"
                    if verdict
                    else f"检测参数{label}结果不一致：报告 {rpt_value}，原始记录 {org_text}"
                ),
            }
        )

    # 原始记录有、报告缺失的情况同样属于结果不一致（报告应体现全部结果）
    for item, rows in org_by_item.items():
        for row in rows:
            if id(row) in consumed:
                continue
            sample: str = str(row.get("sample", "") or "").strip()
            org_value: str = str(row.get("value", "") or "")
            label: str = _pick_label(sample, str(row.get("test_item", "") or ""))
            details.append(
                {
                    "sample": sample,
                    "testItem": str(row.get("test_item", "") or ""),
                    "orgResult": org_value,
                    "rptResult": "",
                    "match": False,
                    "note": f"检测参数{label}结果缺失：报告中未找到对应结果",
                }
            )
    return _sort_details(details)


def _sort_details(details: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """结果条目稳定排序：样品 → 检测项目，便于人工比对"""
    return sorted(
        details,
        key=lambda item: (
            str(item.get("sample", "") or ""),
            normalize_item(item.get("testItem", "")),
        ),
    )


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

    - 行内有 ≥2 个分项值 → 重算平均值并与报告结果比对（容差内一致 / 不一致）；
    - 无分项值可重算 → 按符合处理并注明无重算依据（不做无证据判罚）。
    """
    details: List[Dict[str, Any]] = []
    for row in rpt_rows:
        sample: str = str(row.get("sample", "") or "").strip()
        item_text: str = str(row.get("test_item", "") or "")
        rpt_value: str = str(row.get("value", "") or "")
        recomputed, unit = _recompute(row)
        if recomputed is None:
            details.append(
                {
                    "sample": sample,
                    "testItem": item_text,
                    "rptResult": rpt_value,
                    "match": True,
                    "note": "符合：报告内未列出可重算的分项值，结果按符合处理（建议人工复核计算过程）",
                }
            )
            continue
        recomputed_text: str = f"{recomputed:.6g}{unit}"
        matched: bool = values_close(rpt_value, recomputed_text)
        details.append(
            {
                "sample": sample,
                "testItem": item_text,
                "rptResult": f"{rpt_value}（重算 {recomputed_text}）",
                "match": matched,
                "note": (
                    f"符合：报告结果 {rpt_value} 与按分项值重算的 {recomputed_text} 一致"
                    if matched
                    else f"不符合：报告结果 {rpt_value} 与按分项值重算的 {recomputed_text} 不一致"
                ),
            }
        )
    return _sort_details(details)


def _status_of(details: List[Dict[str, Any]]) -> str:
    """任一结果不一致即不通过"""
    if any(item.get("match") is False for item in details):
        return STATUS_FAIL
    return STATUS_PASS


def _summary_of(details: List[Dict[str, Any]], has_origin: bool, fallback: str = "") -> str:
    """生成总述：一致 / 不一致清单（fallback 用于抽不到结果的说明）"""
    if fallback:
        return fallback
    failed: List[Dict[str, Any]] = [item for item in details if item.get("match") is False]
    if not failed:
        if has_origin:
            return "所有样品检测结果与原始记录一致"
        return "报告检测结果经重算/依据核对均符合要求"
    samples: List[str] = []
    for item in failed:
        sample: str = str(item.get("sample", "") or "").strip()
        if sample and sample not in samples:
            samples.append(sample)
    scope: str = f"，涉及样品 {'、'.join(samples)}" if samples else ""
    return f"共 {len(failed)} 项检测结果不一致{scope}"


def _payload(status: str, summary: str, details: List[Dict[str, Any]]) -> str:
    """组装输出变量 JSON（固定注入 label）"""
    payload: Dict[str, Any] = {
        "label": OUTPUT_LABEL,
        "status": status,
        "summary": summary,
        "details": details,
    }
    return json.dumps(payload, ensure_ascii=False)


def rpt_data_audit_node(
    state: RptDataAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptDataAuditOutput:
    """
    title: 报告结果一致性审核
    desc: 报告侧结果行只抽取一次（多份报告已合并）；原始记录侧按 originTexts 中的每一份文件分别单独抽取结果行，并与报告结果逐份比对（按样品+检测项目，单侧缺失记为不一致并标注「缺失」），结果不跨文件合并，按文件分组输出 rptDataAudit（JSON 字符串：label + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,summary,details}]）；原始记录为空时退化为「报告结果 vs 报告内分项值重算」的单份结论（fileItem 为空）；结果行完全抽取不到或原始记录不可解析时按通过并说明原因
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
        reason: str = "未从报告中抽取到可解析的检测结果行，本次按通过处理"
        logger.info("报告结果一致性审核：%s", reason)
        payload_absent: Dict[str, Any] = {
            "label": OUTPUT_LABEL,
            "status": STATUS_PASS,
            "summary": reason,
            "details": [],
            "fileItem": [],
        }
        return RptDataAuditOutput(rptDataAudit=json.dumps(payload_absent, ensure_ascii=False))

    if not origin_records:
        details_none: List[Dict[str, Any]] = _details_without_origin(rpt_rows)
        status_none: str = _status_of(details_none)
        payload_none: Dict[str, Any] = {
            "label": OUTPUT_LABEL,
            "status": status_none,
            "summary": _summary_of(details_none, False),
            "details": details_none,
            "fileItem": [],
        }
        return RptDataAuditOutput(rptDataAudit=json.dumps(payload_none, ensure_ascii=False))

    file_items: List[Dict[str, Any]] = []
    for record in origin_records:
        origin_text: str = read_doc_text(record.fileText)
        org_rows: List[Dict[str, Any]] = _extract_rows_llm(
            ctx, config, origin_text, f"origin{record.fileIndex}", fallback_sample
        )
        if not org_rows:
            conclusion: Dict[str, Any] = {
                "itemStatus": STATUS_PASS,
                "status": STATUS_PASS,
                "summary": "该份原始记录未解析出可比的检测结果行，本次按通过处理",
                "details": [],
            }
        else:
            details_file: List[Dict[str, Any]] = _details_with_origin(rpt_rows, org_rows)
            status_file: str = _status_of(details_file)
            conclusion = {
                "itemStatus": status_file,
                "status": status_file,
                "summary": _summary_of(details_file, True),
                "details": details_file,
            }
        conclusion["fileIndex"] = record.fileIndex
        conclusion["fileName"] = record.fileName
        file_items.append(conclusion)

    logger.info(
        "报告结果一致性审核完成：共 %d 份，各份结论 %s",
        len(file_items),
        [row.get("itemStatus") for row in file_items],
    )
    return RptDataAuditOutput(rptDataAudit=build_grouped_result(OUTPUT_LABEL, file_items))
