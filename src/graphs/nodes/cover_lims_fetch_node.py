"""数据获取节点：报告封面获取（LIMS）"""
import logging
import re
import time
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverLimsFetchInput, CoverLimsFetchOutput
from graphs.nodes._lims_system_helper import LIMS_MAX_ATTEMPTS, fetch_cover
from graphs.nodes._cover_flag import cover_enabled

logger = logging.getLogger(__name__)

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
    desc: 入参 reportNo 在节点内映射为 LIMS 请求体 reportCode（全角转半角、去噪前缀、去空白），以 {"reportCode": 值} 调用 LIMS 工作流（type=3）获取系统侧封面数据；接口返回 {"code":"00000","data":{...},"errno":0,"msg":"success"} 时，limsCoverData 直接取 data 对象（扁平：archivesName/engNameNew/entrustUnit/issueDate/reportCode/sampleName），若取数成功且返回了其它封面字段、但 data.reportCode 为空，则用查询入参 reportCode 回填。入参 hasCover 为报告封面抽取节点的判定结果，判定为无封面时不发起任何 LIMS 调用，limsCoverData 置空；编号缺失、业务码非 00000、无数据、接口异常等情况同样置空并标记状态，失败不中断主流程。
    integrations: Coze Workflow
    """
    ctx = runtime.context
    del ctx, config  # 本节点为纯代码节点，不使用上下文与模型配置

    # 封面抽取节点判定为无封面：不调用 LIMS 封面接口，limsCoverData 置空
    if not cover_enabled(state.hasCover):
        logger.info(
            f"LIMS 封面获取跳过: hasCover={state.hasCover}, reportNo={str(state.reportNo or '').strip()}（未调用 LIMS 接口）"
        )
        return CoverLimsFetchOutput(
            limsCoverData={},
            coverLimsStatus={
                "status": "skipped",
                "message": "封面抽取节点判定该报告无封面，未调用 LIMS 封面接口",
                "reportCode": "",
                "requestPayload": {},
                "httpCode": 0,
                "elapsedMs": 0,
                "fieldCount": 0,
                "retry": 0,
                "requestId": "",
            },
        )

    started_at: float = time.time()
    mapped_code: str = _to_report_code(state.reportNo)
    report_no: str = str(state.reportNo or "").strip()

    logger.info(f"LIMS 封面获取开始, reportNo={report_no}, reportCode={mapped_code}")
    # 重试/超时/缓存统一在 LIMS 出口（_workflow_runner）完成，节点内不再重复重试
    result: Dict[str, Any] = fetch_cover(mapped_code, lims_env=state.limsEnv)

    elapsed_ms: int = int((time.time() - started_at) * 1000)
    status: str = str(result.get("status") or "error")
    fields_raw: Any = result.get("data")
    # limsCoverData 直接取 LIMS 响应中的 data 对象，不再二次包装
    lims_cover_data: Dict[str, Any] = dict(fields_raw) if isinstance(fields_raw, dict) else {}
    message: str = str(result.get("message") or "")
    request_id: str = str(result.get("requestId") or "")

    cover_lims_status: Dict[str, Any] = {
        "status": status,
        "message": message,
        "reportCode": mapped_code,
        "requestPayload": {"reportCode": mapped_code},
        "httpCode": 0,
        "elapsedMs": elapsed_ms,
        "fieldCount": len(lims_cover_data),
        # 重试由 LIMS 统一出口执行，此处上报其重试预算（总尝试次数 - 首次）
        "retry": max(0, LIMS_MAX_ATTEMPTS - 1),
        "requestId": request_id,
    }

    if status == "ok":
        logger.info(f"LIMS 封面获取成功: {len(lims_cover_data)} 个字段, 耗时 {elapsed_ms}ms")
    elif status == "empty":
        logger.warning(f"LIMS 封面无数据: {message}")
    else:
        logger.error(f"LIMS 封面获取失败: {message}")

    return CoverLimsFetchOutput(
        limsCoverData=lims_cover_data,
        coverLimsStatus=cover_lims_status,
    )
