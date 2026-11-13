"""委托单基础数据抽取节点：调用大模型从委托单全文中抽取基础字段"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EntrustBasicExtractInput, EntrustBasicExtractOutput
from graphs.nodes._entrust_fields import (
    VALID_ENTRUST_MESSAGE,
    judge_invalid_entrust,
    normalize_entrust,
)
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._llm_helper import LLMInvokeError, call_review_llm

logger = logging.getLogger(__name__)

# 送给大模型的委托单文本上限（委托单通常 1-2 页，超长只取前段，避免无谓消耗）
_ENTRUST_TEXT_LIMIT: int = 12000

# 委托单抽取状态：ok=抽取到有效数据 / invalid=文本或数据不可用 / no_file=未传委托单文件
_STATUS_OK: str = "ok"
_STATUS_INVALID: str = "invalid"
_STATUS_NO_FILE: str = "no_file"


def _status_payload(
    status: str, message: str, char_count: int, missing_fields: List[str]
) -> Dict[str, Any]:
    """装配 entrustExtractStatus：状态 + 说明 + 文本字符数 + 缺失必填字段"""
    return {
        "status": status,
        "message": message,
        "charCount": char_count,
        "missingFields": missing_fields,
    }


def entrust_basic_extract_node(
    state: EntrustBasicExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> EntrustBasicExtractOutput:
    """
    title: 委托单基础数据抽取
    desc: 位于委托单数据提取之后。调用大模型从 entrustTexts（委托单全文）中抽取委托单基础字段，按业务约定标准 24 字段（engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate）输出 entrustData（缺失补空串），供多源数据审核子维度使用；同时裁决委托单有效性标记 InvalidEntrust：文本为空、大模型未抽到数据、数据全为空/占位符、或缺必填字段（工程名称 engNameNew、委托单位 entrustUnit、委托日期 entrustDate、检测项目 parName）任一 → {"status":"2","message":"委托单无效"}；抽出有效数据 → {"status":"0","message":"正常"}；**未传委托单文件时不覆盖**入参校验写入的 {"status":"0","message":"未获取到委托单"}。entrustExtractStatus 记录 status/charCount/missingFields。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 0. 未传委托单文件：入参校验已写入「未获取到委托单」，此处不覆盖该文案
    if state.entrustfiles is None:
        logger.info("委托单基础数据抽取: 未传入委托单文件，保留入参校验标记不覆盖")
        return EntrustBasicExtractOutput(
            entrustData={},
            InvalidEntrust=state.InvalidEntrust,
            entrustExtractStatus=_status_payload(_STATUS_NO_FILE, "未传入委托单文件", 0, []),
        )

    # 1. 还原委托单全文（state 里可能是 /tmp 缓存引用）
    entrust_text: str = resolve_document_text(
        ctx, text=state.entrustTexts, library_ids=[], title="委托单"
    )
    text: str = entrust_text.strip()

    # 2. 文本不可用：委托单无效
    if not text:
        invalid_flag: str
        missing: List[str]
        invalid_flag, missing = judge_invalid_entrust({}, False)
        logger.info("委托单基础数据抽取: 委托单文本为空，判定委托单无效")
        return EntrustBasicExtractOutput(
            entrustData={},
            InvalidEntrust=invalid_flag,
            entrustExtractStatus=_status_payload(
                _STATUS_INVALID, "委托单文本为空", 0, missing
            ),
        )

    # 3. 调用大模型抽取（失败按「无可用数据」处理，不阻断主流程）
    payload: Dict[str, Any] = {"entrustText": text[:_ENTRUST_TEXT_LIMIT]}
    raw_result: Dict[str, Any] = {}
    try:
        raw_result = call_review_llm(ctx, config, payload)
    except LLMInvokeError as e:
        logger.warning("委托单基础数据抽取: 大模型调用失败 err=%s", e)
    except Exception as e:  # noqa: BLE001
        logger.warning("委托单基础数据抽取: 大模型调用异常 err=%s", e)

    merged: Dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}

    # 4. 归一化为标准字段并裁决有效性
    entrust_data: Dict[str, Any] = normalize_entrust(merged) if merged else {}
    invalid_flag, missing = judge_invalid_entrust(entrust_data, True)
    is_valid: bool = bool(entrust_data) and not missing

    if not is_valid:
        logger.info(
            "委托单基础数据抽取: 数据不可用，判定委托单无效，缺失必填字段=%s",
            missing,
        )

    return EntrustBasicExtractOutput(
        entrustData=entrust_data,
        InvalidEntrust=invalid_flag,
        entrustExtractStatus=_status_payload(
            _STATUS_OK if is_valid else _STATUS_INVALID,
            VALID_ENTRUST_MESSAGE if is_valid else "委托单数据不可用",
            len(text),
            missing,
        ),
    )
