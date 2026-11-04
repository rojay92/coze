"""原始记录数据提取节点：对原始记录文件数组做健壮文本提取，并存入知识库"""
import logging
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from utils.file.file import File
from graphs.state import OriginInputExtractInput, OriginInputExtractOutput
from graphs.nodes._doc_text_cache import store_doc_text
from graphs.nodes._input_extract_helper import extract_file_text, store_knowledge_doc

logger = logging.getLogger(__name__)

# 多份原始记录时的文件边界标记，避免下游抽取把不同文件的字段串在一起
_ORIGIN_FILE_MARKER: str = "【原始记录文件{index}】"


def origin_input_extract_node(
    state: OriginInputExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginInputExtractOutput:
    """
    title: 原始记录数据提取
    desc: 对每份原始记录文件做健壮文本提取（文字层/多模态OCR/扫描版PDF逐页OCR兜底），单份文件失败只跳过该文件不中断整体；多份文件时写入文件边界标记防止下游抽取串页；文本成功提取后尽力存入知识库，知识库异常不影响主流程
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    raw_files: List[File] = list(state.orginfiles or [])
    origin_texts: List[str] = []
    failed_indexes: List[int] = []
    empty_indexes: List[int] = []

    for index, file_obj in enumerate(raw_files, start=1):
        text: str = ""
        try:
            text = extract_file_text(ctx, file_obj)
        except Exception as e:  # noqa: BLE001
            logger.error(f"原始记录第 {index} 份文件文本提取失败，已跳过: {e}")
            failed_indexes.append(index)
            text = ""

        if not text or not text.strip():
            if index not in failed_indexes:
                logger.warning(f"原始记录第 {index} 份文件未提取到文本")
                empty_indexes.append(index)
            origin_texts.append("")
            continue

        if len(raw_files) > 1:
            text = f"{_ORIGIN_FILE_MARKER.format(index=index)}\n{text}"
        origin_texts.append(text)

    # 知识库为辅助能力：单份失败只跳过，不能因入库异常让整个原始记录侧失败
    origin_library: List[str] = []
    for index, text in enumerate(origin_texts, start=1):
        if not text or not text.strip():
            continue
        try:
            origin_library.extend(store_knowledge_doc(ctx, text, f"原始记录{index}"))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"原始记录第 {index} 份知识库入库失败，已跳过: {e}")
    origin_library = list(dict.fromkeys(origin_library))

    logger.info(
        f"原始记录数据提取完成：共 {len(raw_files)} 份文件，"
        f"文本非空 {sum(1 for t in origin_texts if t and t.strip())} 份，"
        f"提取失败 {len(failed_indexes)} 份{failed_indexes if failed_indexes else ''}，"
        f"无文本 {len(empty_indexes)} 份{empty_indexes if empty_indexes else ''}，"
        f"知识库文档 {len(origin_library)} 个"
    )
    # 每份原始记录的长文本落 /tmp 缓存，状态里只保存引用
    origin_text_refs: List[str] = [store_doc_text(f"origin{index}", text) for index, text in enumerate(origin_texts, start=1)]

    return OriginInputExtractOutput(originTexts=origin_text_refs, originLibrary=origin_library)
