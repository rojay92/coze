"""委托单数据提取节点：把开始节点上传的委托单文件解析为委托单全文文本"""
import logging
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EntrustExtractInput, EntrustExtractOutput
from graphs.nodes._doc_text_cache import store_doc_text
from graphs.nodes._input_extract_helper import extract_file_text

logger = logging.getLogger(__name__)

# 文本提取器失败时的返回前缀（解析异常不抛错，而是返回带前缀的错误串）
_ERROR_PREFIX: str = "[FileOps Error]"

# 委托单文本提取状态：ok=已提取到文本 / empty=无文件或无文本层 / error=解析异常
_STATUS_OK: str = "ok"
_STATUS_EMPTY: str = "empty"
_STATUS_ERROR: str = "error"


def _status_payload(status: str, message: str, text: str) -> Dict[str, Any]:
    """装配 entrustExtractStatus：状态 + 说明 + 文本字符数"""
    return {"status": status, "message": message, "charCount": len(text)}


def entrust_extract_node(
    state: EntrustExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> EntrustExtractOutput:
    """
    title: 委托单数据提取
    desc: 与报告侧/原始记录侧并列的委托单数据提取节点，位于源数据提取之后。读取开始节点上传的委托单文件（只会有 1 个文件），复用报告的健壮文本提取链路（PDF 按页提取并打页码标记 → 文字层不足的页补 OCR → 无文字层的图片/扫描件走多模态 OCR）解析出委托单全文文本，长文本落 /tmp 缓存后以短引用写入 entrustTexts（下游用 read_doc_text 还原全文）。未传文件/无文本层/解析异常时 entrustTexts 置空，并记录 entrustExtractStatus（status=ok/empty/error、message、charCount），不阻断主流程。
    """
    _ = config
    ctx = runtime.context

    entrust_file = state.entrustfiles
    if entrust_file is None:
        logger.info("委托单数据提取: 未传入委托单文件，entrustTexts 置空")
        return EntrustExtractOutput(
            entrustTexts="",
            entrustExtractStatus=_status_payload(_STATUS_EMPTY, "未传入委托单文件", ""),
        )

    raw_text: str = ""
    try:
        extracted: Any = extract_file_text(ctx, entrust_file)
        raw_text = extracted if isinstance(extracted, str) else ""
    except Exception as e:  # noqa: BLE001
        logger.warning("委托单数据提取: 文本提取异常 file=%s, err=%s", entrust_file.url, e)
        return EntrustExtractOutput(
            entrustTexts="",
            entrustExtractStatus=_status_payload(_STATUS_ERROR, f"委托单文本提取异常: {e}", ""),
        )

    if raw_text.startswith(_ERROR_PREFIX):
        logger.warning("委托单数据提取: 文件解析失败 %s", raw_text[:200])
        return EntrustExtractOutput(
            entrustTexts="",
            entrustExtractStatus=_status_payload(_STATUS_ERROR, raw_text[:200], ""),
        )

    text: str = raw_text.strip()
    if not text:
        logger.info("委托单数据提取: 文件未提取到文本 file=%s", entrust_file.url)
        return EntrustExtractOutput(
            entrustTexts="",
            entrustExtractStatus=_status_payload(_STATUS_EMPTY, "委托单文件未提取到文本", ""),
        )

    entrust_texts: str = store_doc_text("entrust", text)
    logger.info("委托单数据提取完成: 字符数=%d, 文本引用=%s", len(text), entrust_texts[:40])
    return EntrustExtractOutput(
        entrustTexts=entrust_texts,
        entrustExtractStatus=_status_payload(_STATUS_OK, "", text),
    )
