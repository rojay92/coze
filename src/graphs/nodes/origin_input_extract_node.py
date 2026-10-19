"""原始记录数据提取节点：对原始记录文件数组做健壮文本提取，并存入知识库"""
import logging
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import OriginInputExtractInput, OriginInputExtractOutput
from graphs.nodes._input_extract_helper import extract_file_text, store_knowledge_doc

logger = logging.getLogger(__name__)


def origin_input_extract_node(
    state: OriginInputExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginInputExtractOutput:
    """
    title: 原始记录数据提取
    desc: 对每份原始记录文件做健壮文本提取（文字层/多模态OCR/扫描版PDF逐页OCR兜底），产出原始记录文本数组并存入知识库，供其下方并行的仪器清单/实验数据/基础数据抽取使用
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    origin_texts: List[str] = []
    for rf in state.orginfiles or []:
        origin_texts.append(extract_file_text(ctx, rf))

    origin_library: List[str] = []
    for idx, rt in enumerate(origin_texts, start=1):
        if rt and rt.strip():
            origin_library.extend(store_knowledge_doc(ctx, rt, f"原始记录{idx}"))
    origin_library = list(dict.fromkeys(origin_library))

    logger.info(
        f"原始记录数据提取完成：共 {len(origin_texts)} 份文件，"
        f"文本非空 {sum(1 for t in origin_texts if t and t.strip())} 份，知识库文档 {len(origin_library)} 个"
    )
    return OriginInputExtractOutput(originTexts=origin_texts, originLibrary=origin_library)
