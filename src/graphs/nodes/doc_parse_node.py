"""委托资料解析节点：读取委托单、原始记录并检查上传情况"""
import logging
from typing import Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from utils.file.file import FileOps
from graphs.state import DocParseInput, DocParseOutput

logger = logging.getLogger(__name__)


def _safe_extract(file_obj, name: str) -> str:
    """安全提取文件文本，失败返回空串"""
    if file_obj is None:
        return ""
    try:
        text = FileOps.extract_text(file_obj)
        if text and not text.strip().startswith("[FileOps Error]"):
            return text.strip()
        logger.warning(f"「{name}」解析失败或内容为空: {str(text)[:200]}")
        return ""
    except Exception as e:  # noqa: BLE001
        logger.warning(f"「{name}」读取异常: {str(e)}")
        return ""


def doc_parse_node(state: DocParseInput, config: RunnableConfig, runtime: Runtime[Context]) -> DocParseOutput:
    """
    title: 委托资料解析
    desc: 读取委托单、原始记录等补充资料，检查资料是否上传，并提取文本用于三方交叉比对
    """
    ctx = runtime.context

    commission_text = _safe_extract(state.commission, "委托单")
    original_record_text = _safe_extract(state.original_record, "原始记录")
    commission_url = getattr(state.commission, "url", "") or ""
    original_record_url = getattr(state.original_record, "url", "") or ""

    issues: list = []
    if state.commission is None:
        issues.append({"item": "委托单", "status": "未上传", "detail": "未上传委托单，无法完成委托单交叉比对"})
    else:
        if commission_text:
            issues.append({"item": "委托单", "status": "已上传", "detail": "委托单已上传并成功解析"})
        else:
            issues.append({"item": "委托单", "status": "已上传但解析失败", "detail": "委托单已上传但内容解析为空，请检查文件"})

    if state.original_record is None:
        issues.append({"item": "原始记录", "status": "未上传", "detail": "未上传原始记录，无法完成原始记录三方交叉比对"})
    else:
        if original_record_text:
            issues.append({"item": "原始记录", "status": "已上传", "detail": "原始记录已上传并成功解析"})
        else:
            issues.append({"item": "原始记录", "status": "已上传但解析失败", "detail": "原始记录已上传但内容解析为空，请检查文件"})

    upload_check: Dict = {"passed": all(i.get("status") == "已上传" for i in issues), "items": issues}

    return DocParseOutput(
        commission_text=commission_text,
        original_record_text=original_record_text,
        commission_url=commission_url,
        original_record_url=original_record_url,
        upload_check=upload_check,
    )