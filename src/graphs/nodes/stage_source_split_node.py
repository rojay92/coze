"""
    title: 源数据分发（扇出）
    desc: 审核入口分发点：扇出报告侧与原始记录侧数据提取两支，纯透传不产生数据
    """
import logging
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import StagePassOutput, StageSourceSplitInput
from utils.file.file import File

logger = logging.getLogger(__name__)


def _file_name(file: File) -> str:
    """取文件名用于日志与画布排查。"""
    url: str = str(file.url or "").strip()
    if not url:
        return ""
    return url.rsplit("/", 1)[-1]


def stage_source_split_node(
    state: StageSourceSplitInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> StagePassOutput:
    """
    title: 源数据提取
    desc: 工作流进入抽取阶段的分发点，将报告侧（报告数据提取，支持多份文件按上传顺序拼接成一份完整报告）与原始记录侧（原始记录数据提取）两路并列启动；报告编号抽取位于报告数据提取下游，本节点不做编号冲突判断
    """
    _ = config
    _ = runtime

    report_files: List[File] = list(state.reportfiles or [])
    origin_files: List[File] = list(state.orginfiles or [])

    report_names: List[str] = [name for name in (_file_name(f) for f in report_files) if name]
    origin_names: List[str] = [name for name in (_file_name(f) for f in origin_files) if name]

    logger.info(
        "源数据提取：报告文件 %d 份（%s），原始记录文件 %d 份（%s）",
        len(report_files),
        "、".join(report_names) if report_names else "无",
        len(origin_files),
        "、".join(origin_names) if origin_names else "无",
    )

    return StagePassOutput(stage="stage_source_split")
