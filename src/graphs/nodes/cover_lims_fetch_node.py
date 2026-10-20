"""数据获取节点：报告封面获取（LIMS）"""
import logging
import time
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverLimsFetchInput, CoverLimsFetchOutput
from graphs.nodes._lims_system_helper import fetch_cover

logger = logging.getLogger(__name__)

# 失败重试次数（不含首次）
_RETRY_TIMES: int = 1
# 重试间隔（秒）
_RETRY_INTERVAL: float = 1.0


def cover_lims_fetch_node(
    state: CoverLimsFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverLimsFetchOutput:
    """
    title: 报告封面获取(LIMS)
    desc: 依据报告编号调用 LIMS 工作流（type=3）获取系统侧封面数据，并做字段化归一；编号缺失、无数据、接口异常三类情况分别标记状态，失败重试 1 次且不中断主流程。
    integrations: Coze Workflow
    """
    ctx = runtime.context
    del ctx, config  # 本节点为纯代码节点，不使用上下文与模型配置

    started_at: float = time.time()
    report_no: str = (state.reportNo or "").strip()

    logger.info(f"LIMS 封面获取开始, reportNo={report_no}")
    result: Dict[str, Any] = fetch_cover(report_no)
    attempt: int = 0
    while result.get("status") == "error" and attempt < _RETRY_TIMES:
        attempt += 1
        logger.warning(f"LIMS 封面获取失败，第 {attempt} 次重试, reportNo={report_no}")
        time.sleep(_RETRY_INTERVAL)
        result = fetch_cover(report_no)

    elapsed_ms: int = int((time.time() - started_at) * 1000)
    status: str = str(result.get("status") or "error")
    fields: Dict[str, Any] = result.get("fields") if isinstance(result.get("fields"), dict) else {}
    message: str = str(result.get("message") or "")
    cover_text: str = str(result.get("text") or "")

    lims_cover_data: Dict[str, Any] = {
        "reportNo": report_no,
        "fields": fields,
        "text": cover_text,
        "count": len(fields),
    }
    cover_lims_status: Dict[str, Any] = {
        "status": status,
        "message": message,
        "httpCode": 0,
        "elapsedMs": elapsed_ms,
        "fieldCount": len(fields),
        "retry": attempt,
    }

    if status == "ok":
        logger.info(f"LIMS 封面获取成功: {len(fields)} 个字段, 耗时 {elapsed_ms}ms")
    elif status == "empty":
        logger.warning(f"LIMS 封面无数据: {message}")
    else:
        logger.error(f"LIMS 封面获取失败: {message}")

    return CoverLimsFetchOutput(
        limsCoverData=lims_cover_data,
        coverLimsStatus=cover_lims_status,
    )
