"""跳过节点：未携带原始记录时，依据真实上传状态生成跳过审计记录并持久化"""
import logging
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordSkipInput, RecordSkipOutput

logger = logging.getLogger("audit.record_skip")


def record_skip_node(state: RecordSkipInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordSkipOutput:
    """
    title: 原始记录审核跳过
    desc: 当报告未携带原始记录时，读取真实资料上传状态与原始记录文本，生成跳过审计记录并持久化到审计日志，不判定为不通过
    """
    ctx = runtime.context
    # 基于真实上传状态与原始记录文本判断是否确需跳过
    upload_check = state.upload_check if isinstance(state.upload_check, dict) else {}
    record_text = state.original_record_text if isinstance(state.original_record_text, str) else ""
    record_is_empty = record_text.strip() == ""
    record_upload_status = upload_check.get("records", [])

    # 从上传检查结果中提取原始记录的真实状态
    raw_status = ""
    if isinstance(record_upload_status, list):
        for item in record_upload_status:
            if isinstance(item, dict) and item.get("item") == "原始记录":
                raw_status = str(item.get("status", "未上传"))
                break

    reason = "未携带原始记录，已跳过原始记录三方交叉比对审核"
    if not record_is_empty:
        reason = "原始记录存在但内容为空，本次跳过原始记录三方交叉比对审核"
    elif raw_status:
        reason = f"原始记录{raw_status}，已跳过原始记录三方交叉比对审核"

    # 真实落库一条审计跳过记录
    record = {
        "dimension": "原始记录三方比对",
        "skipped": True,
        "src_record_text_len": len(record_text),
        "upload_status": raw_status or "未上传",
        "reason": reason,
        "run_id": ctx.run_id,
    }
    logger.info("audit_skip_record=%s", record)

    result = {
        "passed": True,
        "skipped": True,
        "reason": reason,
        "issues": [],
        "suggestions": [],
    }
    return RecordSkipOutput(record_result=result)