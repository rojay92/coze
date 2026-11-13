"""报告印章获取(LIMS)节点：调用测试环境工作流 lims_http_request_test_v1 / lims_http_request_prod_v1（按 LIMS_ENV 选择）（type=6），按报告编号获取报告印章文本列表（limsSealData）"""
import logging
import re
import time
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ReportSealFetchInput, ReportSealFetchOutput
from graphs.nodes._lims_system_helper import LIMS_MAX_ATTEMPTS, fetch_report_seal

logger = logging.getLogger(__name__)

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
    """报告编号取值：从 reportNoData 中依次读取 reportNo/reportCode/report_no"""
    no_data: Dict[str, Any] = state.reportNoData if isinstance(state.reportNoData, dict) else {}
    candidates: List[str] = []
    for key in ("reportNo", "reportCode", "report_no"):
        value: Any = no_data.get(key)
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
    desc: 按报告编号调用测试环境 LIMS 工作流 lims_http_request_test_v1 / lims_http_request_prod_v1（按 LIMS_ENV 选择）（type=6，请求体 {"reportCode": 报告编号}，reportCode 由 reportNo 映射）获取报告印章文本列表 limsSealData（形如 ["CNAS检验","湘SJC材乙2019-002","CMA"]），同时输出取数状态 limsSealStatus（ok/empty/error + message），供资质审核区分「接口失败」与「无印章」；编号缺失/无数据/接口异常时返回空列表，失败重试与成功结果缓存由 LIMS 统一出口（_workflow_runner）负责，节点内不重复重试且不阻断主流程。
    integrations: Coze Workflow
    """
    ctx = runtime.context
    del ctx, config  # 本节点为纯代码节点，不使用上下文与模型配置

    started_at: float = time.time()
    report_no: str = _pick_report_no(state)
    logger.info(f"LIMS 报告印章获取开始, reportNo={report_no}")

    result: Dict[str, Any] = fetch_report_seal(report_no, lims_env=state.limsEnv)

    elapsed_ms: int = int((time.time() - started_at) * 1000)
    status: str = str(result.get("status") or "error")
    message: str = str(result.get("message") or "")

    # 输出印章文本列表：从 fetch_report_seal 归一化后的 sealTexts 中取值（List[str]）
    seal_texts_raw: Any = result.get("sealTexts")
    lims_seal_data: List[str] = []
    if isinstance(seal_texts_raw, list):
        for item in seal_texts_raw:
            if isinstance(item, str) and item.strip():
                lims_seal_data.append(item)

    if status == "ok":
        logger.info(f"LIMS 报告印章获取成功: {len(lims_seal_data)} 条印章文本, 耗时 {elapsed_ms}ms")
    elif status == "empty":
        logger.warning(f"LIMS 报告印章无数据: {message}")
    else:
        logger.error(f"LIMS 报告印章获取失败: {message}, 统一出口重试预算 {max(0, LIMS_MAX_ATTEMPTS - 1)} 次已用尽")

    return ReportSealFetchOutput(
        limsSealData=lims_seal_data,
        limsSealStatus={
            "status": status,
            "message": message,
            "count": len(lims_seal_data),
            "elapsedMs": elapsed_ms,
        },
    )
