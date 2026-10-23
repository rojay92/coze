"""报告印章获取(LIMS)节点：调用测试环境工作流 dzm_lims_http_request_test（type=6），按报告编号获取报告印章文本列表（limsSealData）"""
import logging
import re
import time
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportSealFetchInput, ReportSealFetchOutput
from graphs.nodes._lims_system_helper import fetch_report_seal

logger = logging.getLogger(__name__)

# 失败重试次数（不含首次）
_RETRY_TIMES: int = 1
# 重试间隔（秒）
_RETRY_INTERVAL: float = 1.0
# 报告编号去噪前缀（去空白后匹配）
_CODE_PREFIX_PATTERN: str = r"^(?:报告编号|报告书编号|编号|报告号|no\.?|no:|number)[:：]?"


def _normalize_report_no(report_no: Any) -> str:
    """报告编号归一化：全角转半角 → 去首尾空白 → 去噪前缀 → 去内部空白（保留原有大小写）"""
    text: str = str(report_no or "")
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
    normalized = re.sub(_CODE_PREFIX_PATTERN, "", normalized, flags=re.IGNORECASE).strip()
    return re.sub(r"\s+", "", normalized)


def _pick_report_no(state: ReportSealFetchInput) -> str:
    """报告编号取值：优先 reportNoData.reportNo，其次 LIMS 封面 reportCode/reportNo"""
    no_data: Dict[str, Any] = state.reportNoData if isinstance(state.reportNoData, dict) else {}
    candidates: List[str] = []
    for key in ("reportNo", "reportCode", "report_no"):
        value: Any = no_data.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)

    cover: Dict[str, Any] = state.limsCoverData if isinstance(state.limsCoverData, dict) else {}
    for key in ("reportCode", "reportNo"):
        value = cover.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)

    for raw in candidates:
        normalized: str = _normalize_report_no(raw)
        if normalized:
            return normalized
    return ""


def report_seal_fetch_node(
    state: ReportSealFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ReportSealFetchOutput:
    """
    title: 报告印章获取(LIMS)
    desc: 按报告编号调用测试环境 LIMS 工作流 dzm_lims_http_request_test（type=6，请求体 {"reportCode": 报告编号}，reportCode 由 reportNo 映射）获取报告印章文本列表 limsSealData（形如 ["CNAS检验","湘SJC材乙2019-002","CMA"]）；编号缺失、无数据、接口异常三类情况分别标记状态，失败重试 1 次且不阻断主流程。
    integrations: Coze Workflow
    """
    ctx = runtime.context
    del ctx, config  # 本节点为纯代码节点，不使用上下文与模型配置

    started_at: float = time.time()
    report_no: str = _pick_report_no(state)
    logger.info(f"LIMS 报告印章获取开始, reportNo={report_no}")

    result: Dict[str, Any] = fetch_report_seal(report_no)
    attempt: int = 0
    while result.get("status") == "error" and report_no and attempt < _RETRY_TIMES:
        attempt += 1
        logger.warning(f"LIMS 报告印章获取失败，第 {attempt} 次重试, reportNo={report_no}")
        time.sleep(_RETRY_INTERVAL)
        result = fetch_report_seal(report_no)

    elapsed_ms: int = int((time.time() - started_at) * 1000)
    status: str = str(result.get("status") or "error")
    message: str = str(result.get("message") or "")
    field_count: int = int(result.get("fieldCount") or 0)

    # 输出印章文本列表：从 fetch_report_seal 归一化后的 sealTexts 中取值（List[str]）
    seal_texts_raw: Any = result.get("sealTexts")
    lims_seal_data: List[str] = []
    if isinstance(seal_texts_raw, list):
        for item in seal_texts_raw:
            if isinstance(item, str) and item.strip():
                lims_seal_data.append(item)

    report_seal_status: Dict[str, Any] = {
        "status": status,
        "message": message,
        "requestPayload": {"reportCode": report_no},
        "elapsedMs": elapsed_ms,
        "fieldCount": field_count,
        "retry": attempt,
    }

    if status == "ok":
        logger.info(f"LIMS 报告印章获取成功: {len(lims_seal_data)} 条印章文本, 耗时 {elapsed_ms}ms")
    elif status == "empty":
        logger.warning(f"LIMS 报告印章无数据: {message}")
    else:
        logger.error(f"LIMS 报告印章获取失败: {message}")

    return ReportSealFetchOutput(
        limsSealData=lims_seal_data,
        reportSealStatus=report_seal_status,
    )
