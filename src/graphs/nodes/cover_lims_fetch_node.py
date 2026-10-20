"""数据获取节点：报告封面获取（LIMS）"""
import logging
import re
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
# LIMS 报告编号去噪前缀（去空白后匹配）
_CODE_PREFIX_PATTERN: str = r"^(?:报告编号|报告书编号|编号|报告号|no\.?|no:|number)[:：]?"


def _to_report_code(report_no: str) -> str:
    """把上游 reportNo 映射为 LIMS 请求体中的 reportCode（提取到的报告编号）

    规则：全角转半角 → 去首尾空白 → 去噪前缀（报告编号：/No./编号 等）→ 去内部空白。
    保留原始字母大小写，LIMS 侧为精确匹配。
    """
    text: str = str(report_no or "")
    # 全角字符转半角
    normalized: str = ""
    for char in text:
        code: int = ord(char)
        if code == 0x3000:
            normalized += " "
        elif 0xFF01 <= code <= 0xFF5E:
            normalized += chr(code - 0xFEE0)
        else:
            normalized += char

    normalized = normalized.strip()
    # 去噪前缀（忽略大小写）
    normalized = re.sub(_CODE_PREFIX_PATTERN, "", normalized, flags=re.IGNORECASE).strip()
    # 去内部空白
    normalized = re.sub(r"\s+", "", normalized)
    return normalized


def cover_lims_fetch_node(
    state: CoverLimsFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverLimsFetchOutput:
    """
    title: 报告封面获取(LIMS)
    desc: 节点入参 reportCode（提取到的报告编号）由 reportNo 在节点内映射生成（全角转半角、去噪前缀、去空白；reportCode 为空时回退 reportNo），并以 {"reportCode": 值} 调用 LIMS 工作流（type=3）获取系统侧封面数据并字段化；编号缺失、无数据、接口异常三类情况分别标记状态，失败重试 1 次且不中断主流程。
    integrations: Coze Workflow
    """
    ctx = runtime.context
    del ctx, config  # 本节点为纯代码节点，不使用上下文与模型配置

    started_at: float = time.time()
    mapped_code: str = _to_report_code(state.reportCode) or _to_report_code(state.reportNo)
    report_no: str = str(state.reportNo or "").strip()

    logger.info(f"LIMS 封面获取开始, reportNo={report_no}, reportCode={mapped_code}")
    result: Dict[str, Any] = fetch_cover(mapped_code)
    attempt: int = 0
    while result.get("status") == "error" and attempt < _RETRY_TIMES:
        attempt += 1
        logger.warning(f"LIMS 封面获取失败，第 {attempt} 次重试, reportCode={mapped_code}")
        time.sleep(_RETRY_INTERVAL)
        result = fetch_cover(mapped_code)

    elapsed_ms: int = int((time.time() - started_at) * 1000)
    status: str = str(result.get("status") or "error")
    fields: Dict[str, Any] = result.get("fields") if isinstance(result.get("fields"), dict) else {}
    message: str = str(result.get("message") or "")
    cover_text: str = str(result.get("text") or "")

    lims_cover_data: Dict[str, Any] = {
        "reportNo": report_no,
        "reportCode": mapped_code,
        "fields": fields,
        "text": cover_text,
        "count": len(fields),
    }
    cover_lims_status: Dict[str, Any] = {
        "status": status,
        "message": message,
        "reportCode": mapped_code,
        "requestPayload": {"reportCode": mapped_code},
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
