import logging
from typing import Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import ParamNormalizeInput, ParamNormalizeOutput

logger = logging.getLogger(__name__)

_DASH: str = "-"
_SLASH: str = "/"


def _normalize_test_name(raw: Optional[str]) -> Optional[str]:
    """把检测/试验名称中的中划线替换为斜杠；空值原样透传，已替换过的值保持不变（幂等）。"""
    if raw is None:
        return None
    text: str = raw.strip()
    if not text:
        return text
    if _DASH not in text:
        return text
    return text.replace(_DASH, _SLASH)


def param_normalize_node(
    state: ParamNormalizeInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ParamNormalizeOutput:
    """
    title: 入参预处理
    desc: 开始节点传入的检测/试验名称 testName，若含中划线 `-` 则统一替换为 `/` 后往下传（空值/空串原样透传，重复执行结果不变）
    """
    raw: Optional[str] = state.testName
    normalized: Optional[str] = _normalize_test_name(raw)
    if normalized != raw:
        logger.info("入参预处理: testName 中划线替换为斜杠, 原值=%s, 新值=%s", raw, normalized)
    return ParamNormalizeOutput(testName=normalized)
