"""原始记录基础数据抽取节点：按文件逐份调用大模型抽取基础数据与仪器清单（正则结果作为先验），结果不合并"""
import logging
from typing import Any, Dict, List, Tuple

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

logger = logging.getLogger(__name__)

# 输入瘦身的片段预算：开头（表头/基本信息） / 结尾（结论/签署） / 关键字段锚点窗口
AUX_HEAD_CHARS = 2400
AUX_TAIL_CHARS = 600
AUX_ANCHOR_CHARS = 6000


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
    desc: 对 originTexts 中的每一份原始记录文件分别单独抽取（一份文件一次大模型调用，结果绝不跨文件合并），按文件分组输出 originBaseData：每项含 fileIndex（文件序号）、fileName（文件名称，由代码写入）、fileData（该文件抽取出的基础数据与仪器清单）；单份内先按"主要仪器设备名称及编号"锚点做零 token 正则抽取作为先验，模型保留先验并补全其余仪器；单份失败只标记该文件为空数据，不影响其他文件；reportId 上提到节点输出顶层，不再写入 fileData。文档主解析只在 extract_inputs 节点执行一次。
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

        # 5) 字段存在性三态：对单份文件抽出的全部字段做原文定位，
        #    区分「不存在（absent）」「存在但空白（blank）」「占位符（placeholder）」「有值（value）」，
        #    供内容审核与编号审核判定（空白≠不存在，空白要判不通过）
        if file_data:
            file_data["fieldState"] = compute_field_states(file_data, resolved_text)
            logger.info(
                "第 %d 份原始记录字段存在性三态：%s",
                record.fileIndex,
                {k: v for k, v in file_data["fieldState"].items() if v != "value"},
            )

        # 6) 有效性判定：模型 valid=false，或检测数据 / 样品信息任一缺失 → 该份原始记录无效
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
        if not file_valid:
            logger.warning("第 %d 份原始记录判定无效：%s", record.fileIndex, invalid_reason)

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
