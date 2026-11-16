"""原始记录基础数据抽取节点：按文件逐份调用大模型抽取基础数据与仪器清单（正则结果作为先验），结果不合并"""
import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import (
    AuxStructuredExtractInput,
    AuxStructuredExtractOutput,
    OriginBaseDataItem,
    OriginRecordText,
)
from graphs.nodes._llm_helper import safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._equipment_extract_helper import (
    dedup_pairs,
    merge_equipment,
    prior_text,
    regex_extract,
)
from graphs.nodes._evidence_guard_helper import compute_field_states
from graphs.nodes._audit_utils import parse_date

logger = logging.getLogger(__name__)

# 输入瘦身的片段预算：开头（表头/基本信息） / 结尾（结论/签署） / 关键字段锚点窗口
AUX_HEAD_CHARS = 2400
AUX_TAIL_CHARS = 600
AUX_ANCHOR_CHARS = 6000

# 结构化输出应固定存在的日期类字段（试验日期只有单点，不存在开始/结束字段）
_DATE_KEYS: Tuple[str, ...] = (
    "testDate",
    "detectionDate",
    "detectionStartDate",
    "detectionEndDate",
    "formDate",
    "recordDate",
)

# 已废弃字段：模型若仍按旧 schema 输出，直接丢弃，避免下游读到过期语义
_REMOVED_DATE_KEYS: Tuple[str, ...] = ("testStartDate", "testEndDate")

_DATE_YM_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})月?$")


def _normalize_date_text(value: Any) -> str:
    """日期文本归一：可解析 → YYYY-MM-DD（仅年月保留 YYYY-MM）；无法解析 → 空串"""
    raw: Any = value
    if isinstance(raw, str):
        text: str = raw.strip()
    elif raw is None:
        text = ""
    else:
        text = str(raw).strip()
    if not text:
        return ""
    matched = _DATE_YM_RE.match(text)
    if matched is not None:
        year, month = int(matched.group(1)), int(matched.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
        return ""
    parsed: Optional[date] = parse_date(text)
    if parsed is None:
        return ""
    return parsed.strftime("%Y-%m-%d")


def _normalize_date_fields(file_data: Dict[str, Any], file_index: int) -> Dict[str, Any]:
    """日期字段确定性兜底：补齐固定键、格式归一、旧区间字段拦截、检测日期互斥纠偏、龄期去空白"""
    data: Dict[str, Any] = dict(file_data)

    for removed_key in _REMOVED_DATE_KEYS:
        if removed_key in data:
            logger.warning(
                "第 %d 份原始记录返回了已废弃日期字段 %s=%s，已丢弃（试验日期只保留 testDate）",
                file_index,
                removed_key,
                str(data.get(removed_key))[:40],
            )
            data.pop(removed_key, None)

    for key in _DATE_KEYS:
        data[key] = _normalize_date_text(data.get(key))

    raw_age: Any = data.get("ageDate")
    if isinstance(raw_age, str):
        data["ageDate"] = raw_age.strip()
    elif raw_age is None:
        data["ageDate"] = ""
    else:
        data["ageDate"] = str(raw_age).strip()

    # 检测日期互斥纠偏：单点与区间不得同时非空
    single_date: str = str(data.get("detectionDate") or "")
    start_date: str = str(data.get("detectionStartDate") or "")
    end_date: str = str(data.get("detectionEndDate") or "")
    if single_date and (start_date or end_date):
        if start_date and end_date:
            logger.warning(
                "第 %d 份原始记录检测日期单点与区间同时非空，保留区间并清空 detectionDate（%s / %s~%s）",
                file_index,
                single_date,
                start_date,
                end_date,
            )
            data["detectionDate"] = ""
        else:
            logger.warning(
                "第 %d 份原始记录检测日期区间仅取到一端，保留单点并清空区间（%s / %s~%s）",
                file_index,
                single_date,
                start_date,
                end_date,
            )
            data["detectionStartDate"] = ""
            data["detectionEndDate"] = ""

    return data


def _has_items(value: Any) -> bool:
    """判断数组字段是否至少有一项带非空取值（用于检测数据 / 样品信息是否存在）"""
    if not isinstance(value, list):
        return False
    for item in value:
        if isinstance(item, dict):
            for raw in item.values():
                if raw is None:
                    continue
                if str(raw).strip():
                    return True
        elif item is not None and str(item).strip():
            return True
    return False


# 样品信息兜底回填：检测数据行里的样品编号、原文「样品名称/编号/等级」标签本身就是原文的样品标识
_PLACEHOLDER_VALUES: Tuple[str, ...] = ("", "/", "\\", "／", "＼", "—", "－", "-", "无")
_SAMPLE_NO_HINT_RE = re.compile(r"(?:样|试)\s*品\s*编\s*号\s*[:：]?\s*([^\s|,，;；、]{1,30})")
_SAMPLE_NAME_HINT_RE = re.compile(r"(?:样|试)\s*品\s*名\s*称\s*[:：]?\s*([^\s|,，;；、]{1,40})")
_SAMPLE_LEVEL_HINT_RE = re.compile(
    r"(?:样\s*品\s*(?:等\s*级|规\s*格)|规\s*格\s*型\s*号)\s*[:：]?\s*([^\s|,，;；、]{1,30})"
)
_SAMPLE_CONTEXT_RE = re.compile(r"(?:样|试)\s*品|试\s*块")
# 测区/部位/层/点号/序号是位置标识，不是样品标识，不能当 sampleNo 回填
_NON_SAMPLE_NO_RE = re.compile(
    r"^(?:测\s*区|检\s*测\s*部\s*位|部\s*位|层\s*数|层|测\s*点|点\s*位|点|序\s*号|行\s*号?)\s*[-#]?\s*\d*$"
)


def _sample_rows_from_results(file_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """从检测数据行的 sampleNo 归集样品条目（同一编号只保留一条，保持出现顺序）"""
    rows: List[Dict[str, str]] = []
    results: Any = file_data.get("testResults")
    if not isinstance(results, list):
        return rows
    seen: set = set()
    for row in results:
        if not isinstance(row, dict):
            continue
        sample_no: str = str(row.get("sampleNo") or "").strip()
        if not sample_no or sample_no in _PLACEHOLDER_VALUES or sample_no in seen:
            continue
        if _NON_SAMPLE_NO_RE.match(sample_no):
            logger.info("检测数据行 sampleNo=%s 是位置标识（测区/部位/序号），不参与样品回填", sample_no)
            continue
        seen.add(sample_no)
        rows.append({"sampleName": "", "sampleNo": sample_no, "sampleLevel": ""})
    return rows


def _sample_rows_from_text(text: str) -> List[Dict[str, str]]:
    """从原文「样品名称/样品编号/样品等级」标签取值兜底（各取首个有效值，合成 1 条样品）"""
    if not isinstance(text, str) or not text:
        return []
    values: Dict[str, str] = {}
    for key, pattern in (
        ("sampleNo", _SAMPLE_NO_HINT_RE),
        ("sampleName", _SAMPLE_NAME_HINT_RE),
        ("sampleLevel", _SAMPLE_LEVEL_HINT_RE),
    ):
        matched = pattern.search(text)
        if matched is None:
            continue
        value: str = matched.group(1).strip()
        if value and value not in _PLACEHOLDER_VALUES:
            values[key] = value
    if not values:
        return []
    return [
        {
            "sampleName": values.get("sampleName", ""),
            "sampleNo": values.get("sampleNo", ""),
            "sampleLevel": values.get("sampleLevel", ""),
        }
    ]


def _prune_location_samples(file_data: Dict[str, Any]) -> None:
    """剔除被误当样品的「测区/部位/序号」行：仅当该行没有任何样品名称与等级时才剔除"""
    rows: Any = file_data.get("sample")
    if not isinstance(rows, list):
        return
    kept: List[Any] = []
    for row in rows:
        if isinstance(row, dict):
            name: str = str(row.get("sampleName") or "").strip()
            level: str = str(row.get("sampleLevel") or "").strip()
            no: str = str(row.get("sampleNo") or "").strip()
            if not name and not level and no and _NON_SAMPLE_NO_RE.match(no):
                logger.info("样品行 sampleNo=%s 是位置标识（测区/部位/序号），已剔除", no)
                continue
        kept.append(row)
    file_data["sample"] = kept


def _backfill_sample(file_data: Dict[str, Any], text: str) -> str:
    """样品信息为空时做确定性回填（模型漏抽的表头/结果列样品标识），返回回填来源；未回填返回空串"""
    if _has_items(file_data.get("sample")):
        return ""
    derived: List[Dict[str, str]] = _sample_rows_from_results(file_data)
    source: str = "检测数据 sampleNo"
    if not derived:
        derived = _sample_rows_from_text(text)
        source = "原文样品标签"
    if not derived:
        return ""
    file_data["sample"] = derived
    return source


def _sample_context_hint(text: str, limit: int = 3) -> str:
    """摘取原文中「样品/试样/试块」附近片段，供样品信息未抽到时排查定位"""
    if not isinstance(text, str) or not text:
        return ""
    hints: List[str] = []
    for matched in _SAMPLE_CONTEXT_RE.finditer(text):
        start: int = max(0, matched.start() - 60)
        end: int = min(len(text), matched.end() + 120)
        snippet: str = re.sub(r"\s+", " ", text[start:end]).strip()
        if snippet and snippet not in hints:
            hints.append(snippet)
        if len(hints) >= limit:
            break
    return " || ".join(hints)


def _judge_file_valid(file_data: Dict[str, Any], model_valid: Any, model_reason: Any) -> Tuple[bool, str]:
    """逐份原始记录有效性判定：模型 valid=false，或检测数据 / 样品信息任一缺失（OR 口径）→ 无效

    口径：检测数据（testResults）与样品信息（sample）任一抽不出即判该文件无效。
    """
    reason: str = str(model_reason or "").strip()
    if model_valid is False:
        return False, reason or "非原始记录"
    if not _has_items(file_data.get("sample")):
        return False, reason or "未抽取出样品信息"
    if not _has_items(file_data.get("testResults")):
        return False, reason or "未抽取出检测数据"
    return True, ""


def _empty_output(report_id: str = "") -> AuxStructuredExtractOutput:
    """空原始记录时的统一输出：不产生任何结构化数据"""
    return AuxStructuredExtractOutput(originBaseData=[], reportId=report_id)


def aux_structured_extract_node(
    state: AuxStructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> AuxStructuredExtractOutput:
    """
    title: 原始记录基础数据抽取
    desc: 对 originTexts 中的每一份原始记录文件分别单独抽取（一份文件一次大模型调用，结果绝不跨文件合并），按文件分组输出 originBaseData：每项含 fileIndex（文件序号）、fileName（文件名称，由代码写入）、fileData（该文件抽取出的基础数据与仪器清单）；日期类字段固定 7 个——testDate 试验日期（只取单点，原文写成区间时取区间起点）、detectionDate 检测日期（单点）、detectionStartDate/detectionEndDate 检测开始/结束日期（仅检测日期为时间段时）、ageDate 龄期（原样文本，不换算）、formDate 成型日期、recordDate 记录日期，缺一即输出空串；抽取后由 _normalize_date_fields 做确定性兜底（格式归一为 YYYY-MM-DD、丢弃已废弃的 testStartDate/testEndDate、检测日期单点与区间互斥纠偏、龄期去空白）；单份内先按"主要仪器设备名称及编号"锚点做零 token 正则抽取作为先验，模型保留先验并补全其余仪器；单份失败只标记该文件为空数据，不影响其他文件；reportId 上提到节点输出顶层，不再写入 fileData。文档主解析只在 extract_inputs 节点执行一次。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 注意：hasText=False 的文件不再提前过滤，而是生成一条 valid=False 的占位记录，
    # 供 record_extract_group 汇总 InvalidOrigin 的 fileItem 粒度（无正文 → 无效）
    records: List[OriginRecordText] = list(state.originTexts or [])
    if not records:
        logger.info("未提供有效原始记录，跳过原始记录基础数据抽取")
        return _empty_output(state.reportId)

    library_map: Dict[int, str] = {
        doc.fileIndex: doc.libraryId for doc in (state.originLibrary or []) if doc.libraryId
    }

    items: List[OriginBaseDataItem] = []
    for record in records:
        if not record.hasText:
            logger.warning(f"第 {record.fileIndex} 份原始记录无可读正文，标记为无效（{record.fileName}）")
            items.append(
                OriginBaseDataItem(
                    fileIndex=record.fileIndex,
                    fileName=record.fileName,
                    fileData={},
                    valid=False,
                    validReason="无可读正文",
                )
            )
            continue
        record_text: str = read_doc_text(record.fileText)
        library_id: str = library_map.get(record.fileIndex, "")
        resolved_text: str = resolve_document_text(
            ctx,
            text=record_text,
            library_ids=[library_id] if library_id else [],
            title=f"原始记录第{record.fileIndex}份",
        )

        if not resolved_text or not resolved_text.strip():
            logger.warning(f"第 {record.fileIndex} 份原始记录无可用文本，跳过该份抽取（{record.fileName}）")
            items.append(
                OriginBaseDataItem(
                    fileIndex=record.fileIndex,
                    fileName=record.fileName,
                    fileData={},
                    valid=False,
                    validReason="无可读正文",
                )
            )
            continue

        # 1) 正则先验（零 token）：仅使用该份文件全文，避免跨文件混入仪器
        regex_items: List[Dict[str, str]] = dedup_pairs(regex_extract(resolved_text))
        logger.info(
            "第 %d 份原始记录仪器正则先验命中 %d 台: %s",
            record.fileIndex,
            len(regex_items),
            [item.get("no") for item in regex_items],
        )

        # 2) 输入瘦身：单份文件全文 → 「开头 + 关键字段锚点 + 结尾」片段
        excerpt_text: str = field_level_excerpt(
            resolved_text,
            head_chars=AUX_HEAD_CHARS,
            tail_chars=AUX_TAIL_CHARS,
            anchor_chars=AUX_ANCHOR_CHARS,
        )
        logger.info(
            "第 %d 份原始记录抽取输入瘦身：原文 %d 字符 → 片段 %d 字符",
            record.fileIndex,
            len(resolved_text),
            len(excerpt_text),
        )

        # 3) 单份大模型调用：基础数据 + 仪器清单（正则先验注入，模型只做保留与补齐）
        result, llm_error = safe_call_review_llm(
            ctx,
            config,
            up_params={
                "reportId": state.reportId,
                "fileName": record.fileName,
                "fileText": excerpt_text,
                "equipmentPrior": prior_text(regex_items),
            },
        )
        if llm_error:
            logger.error("第 %d 份原始记录基础数据抽取调用大模型失败: %s", record.fileIndex, llm_error)

        if not isinstance(result, dict) or result.get("raw"):
            logger.warning(
                "第 %d 份原始记录基础数据抽取未返回有效JSON: %s",
                record.fileIndex,
                str(result)[:200],
            )
            result = {}

        file_data: Any = result.get("originRecordData") or {}
        if not isinstance(file_data, dict):
            file_data = {}
        else:
            file_data = dict(file_data)
        # reportId 属于报告级关联键，已上提到节点顶层，不写入单份数据
        file_data.pop("reportId", None)

        # 4) 合并仪器清单：正则先验优先，模型补全空名称与先验之外仪器；统一只保留 name/no
        model_equipment: Any = file_data.get("equipment")
        merged_items: List[Dict[str, str]] = merge_equipment(
            regex_items,
            model_equipment if isinstance(model_equipment, list) else [],
        )
        logger.info(
            "第 %d 份原始记录仪器清单合并后 %d 台: %s",
            record.fileIndex,
            len(merged_items),
            [item.get("no") for item in merged_items],
        )
        if merged_items and file_data:
            file_data["equipment"] = merged_items

        # 5) 日期字段确定性兜底：补齐固定键 + 格式归一 + 旧区间字段拦截 + 检测日期互斥纠偏 + 龄期去空白
        if file_data:
            file_data = _normalize_date_fields(file_data, record.fileIndex)

        # 5.5) 样品信息兜底：模型只填了检测数据、把样品标识留在表头/结果列时，
        #      用结果行的 sampleNo / 原文样品标签确定性回填，避免整份记录被误判无效
        if file_data:
            _prune_location_samples(file_data)
            backfill_source: str = _backfill_sample(file_data, resolved_text)
            if backfill_source:
                logger.warning(
                    "第 %d 份原始记录模型未返回样品信息，已按%s回填 %d 条：%s",
                    record.fileIndex,
                    backfill_source,
                    len(file_data.get("sample") or []),
                    [row.get("sampleNo") or row.get("sampleName") for row in file_data.get("sample") or []],
                )

        # 6) 字段存在性三态：对单份文件抽出的全部字段做原文定位，
        #    区分「不存在（absent）」「存在但空白（blank）」「占位符（placeholder）」「有值（value）」，
        #    供内容审核与编号审核判定（空白≠不存在，空白要判不通过）
        if file_data:
            file_data["fieldState"] = compute_field_states(file_data, resolved_text)
            logger.info(
                "第 %d 份原始记录字段存在性三态：%s",
                record.fileIndex,
                {k: v for k, v in file_data["fieldState"].items() if v != "value"},
            )

        # 7) 有效性判定：模型 valid=false，或检测数据 / 样品信息任一缺失 → 该份原始记录无效
        model_valid: Any = result.get("valid")
        model_reason: Any = result.get("reason")
        file_valid: bool = True
        invalid_reason: str = ""
        if file_data:
            file_valid, invalid_reason = _judge_file_valid(file_data, model_valid, model_reason)
        else:
            # 未抽出任何结构化数据：模型给出了无效原因时沿用模型原因（如「非原始记录：目录页」），
            # 否则回落到固定文案，保证无效原因可追溯到具体文件页
            empty_reason: str = str(model_reason or "").strip()
            file_valid, invalid_reason = False, empty_reason or "未抽取出检测数据与样品信息"
        sample_rows: Any = file_data.get("sample")
        result_rows: Any = file_data.get("testResults")
        logger.info(
            "第 %d 份原始记录抽取结果：样品 %d 条，检测结果 %d 条，valid=%s%s",
            record.fileIndex,
            len(sample_rows) if isinstance(sample_rows, list) else 0,
            len(result_rows) if isinstance(result_rows, list) else 0,
            file_valid,
            f"，原因={invalid_reason}" if not file_valid else "",
        )
        if not file_valid:
            logger.warning("第 %d 份原始记录判定无效：%s", record.fileIndex, invalid_reason)
            if "样品" in invalid_reason:
                logger.warning(
                    "第 %d 份原始记录样品信息缺失，原文样品相关片段：%s",
                    record.fileIndex,
                    _sample_context_hint(resolved_text) or "（原文未出现「样品/试样/试块」字样）",
                )

        items.append(
            OriginBaseDataItem(
                fileIndex=record.fileIndex,
                fileName=record.fileName,
                fileData=file_data,
                valid=file_valid,
                validReason=invalid_reason,
            )
        )

    logger.info(
        "原始记录基础数据抽取完成：共 %d 份，有数据 %d 份，文件清单 %s",
        len(items),
        sum(1 for item in items if item.fileData),
        [item.fileName for item in items],
    )
    return AuxStructuredExtractOutput(
        originBaseData=items,
        reportId=state.reportId,
    )
