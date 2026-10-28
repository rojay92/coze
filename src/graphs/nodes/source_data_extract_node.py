"""源数据提取节点：抽取阶段的入口分发点，扇出报告侧（报告数据提取）与原始记录侧（原始记录数据提取）。"""
import logging
from typing import List, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import SourceDataExtractInput, SourceDataExtractOutput
from utils.file.file import File

logger = logging.getLogger(__name__)


def _file_name(file: File) -> str:
    """取文件名用于日志与画布排查。"""
    url: str = str(file.url or "").strip()
    if not url:
        return ""
    return url.rsplit("/", 1)[-1]


def source_data_extract_node(
    state: SourceDataExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> SourceDataExtractOutput:
    """
    title: 源数据提取
    desc: 工作流进入抽取阶段的分发点，将报告侧（报告数据提取）与原始记录侧（原始记录数据提取）两路并列启动；报告编号抽取位于报告数据提取下游，本节点不做编号冲突判断
    """
    _ = config
    _ = runtime

    report_file: Optional[File] = state.reportfiles
    origin_files: List[File] = list(state.orginfiles or [])

    report_name: str = _file_name(report_file) if report_file is not None else ""
    origin_names: List[str] = [name for name in (_file_name(f) for f in origin_files) if name]

    logger.info(
        "源数据提取：报告文件=%s，原始记录文件数=%d（%s）",
        report_name or "无",
        len(origin_names),
        "、".join(origin_names) if origin_names else "无",
    )

    return SourceDataExtractOutput(sourceDataExtractDone="done")
