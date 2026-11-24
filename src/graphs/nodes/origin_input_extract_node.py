"""原始记录数据提取节点：对原始记录文件数组做健壮文本提取，并存入知识库"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from utils.file.file import File
from graphs.state import (
    BreakRestorePoint,
    OriginInputExtractInput,
    OriginInputExtractOutput,
    OriginLibraryDoc,
    OriginRecordText,
)
from graphs.nodes._doc_text_cache import read_doc_text, store_doc_text
from graphs.nodes._input_extract_helper import extract_file_text, store_knowledge_doc
from graphs.nodes._origin_table_helper import build_table_block
from tools.env_condition_extract import file_name_of

logger = logging.getLogger(__name__)

# 多份原始记录时的文件边界标记（带文件名），避免下游抽取把不同文件的字段串在一起
_ORIGIN_FILE_MARKER: str = "【原始记录文件{index}：{file_name}】"


def origin_input_extract_node(
    state: OriginInputExtractInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OriginInputExtractOutput:
    """
    title: 原始记录数据提取
    desc: 逐份提取原始记录文件文本（文字层/多模态OCR/扫描版PDF逐页OCR兜底），按文件分组输出 originTexts：每项含 fileName（原始记录文件名称）、fileText（该文件提取出的全文或 cache:// 引用）、hasText（是否提取到文本）、error（失败原因）；多份文件时在文本开头写入带文件名的边界标记防止下游串页；单份文件失败只标记该文件不中断整体；文本抽取后对 docx/xlsx 做单元格直取、对 PDF 做表格网格坐标还原，生成「【表格结构化】标签 | 值」前置块写入同一份文本（结构化失败自动回退纯文本流），修复标签与值被拆行导致的字段/仪器名错配；文本成功提取后尽力存入知识库，知识库异常不影响主流程
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    raw_files: List[File] = list(state.orginfiles or [])
    records: List[OriginRecordText] = []
    failed_indexes: List[int] = []
    empty_indexes: List[int] = []

    for index, file_obj in enumerate(raw_files, start=1):
        file_name: str = file_name_of(str(getattr(file_obj, "url", "") or ""))
        text: str = ""
        error: str = ""
        restore_points: List[Dict[str, Any]] = []
        try:
            text = extract_file_text(ctx, file_obj, restore_points=restore_points)
        except Exception as e:  # noqa: BLE001
            logger.error(f"原始记录第 {index} 份文件文本提取失败，已跳过: {e}")
            failed_indexes.append(index)
            error = str(e)[:200]

        if not text or not text.strip():
            if not error:
                logger.warning(f"原始记录第 {index} 份文件未提取到文本")
                empty_indexes.append(index)
                error = "未提取到文本"
            records.append(
                OriginRecordText(
                    fileIndex=index,
                    fileName=file_name,
                    fileText="",
                    hasText=False,
                    error=error,
                )
            )
            continue

        # L0/L1：docx、xlsx 单元格直取 + PDF 表格网格坐标 → 前置结构块
        # （结构化失败/无结构化数据时返回空串，自动回退纯文本流，不影响抽取主流程）
        table_block: str = build_table_block(file_obj, text)
        if table_block:
            text = f"{table_block}\n{text}"
        if len(raw_files) > 1:
            text = f"{_ORIGIN_FILE_MARKER.format(index=index, file_name=file_name or '未命名')}\n{text}"
        records.append(
            OriginRecordText(
                fileIndex=index,
                fileName=file_name,
                fileText=store_doc_text(f"origin{index}", text),
                hasText=True,
                restorePoints=[
                    BreakRestorePoint(**point) for point in restore_points
                ],
            )
        )

    # 知识库为辅助能力：单份失败只跳过，不能因入库异常让整个原始记录侧失败
    origin_library: List[OriginLibraryDoc] = []
    for record in records:
        if not record.hasText:
            continue
        full_text: str = read_doc_text(record.fileText)
        if not full_text or not full_text.strip():
            continue
        library_id: str = ""
        try:
            doc_ids: List[str] = store_knowledge_doc(ctx, full_text, f"原始记录{record.fileIndex}")
            library_id = doc_ids[0] if doc_ids else ""
            if len(doc_ids) > 1:
                logger.warning(
                    f"原始记录第 {record.fileIndex} 份入库返回 {len(doc_ids)} 个文档ID，已取首个: {doc_ids}"
                )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"原始记录第 {record.fileIndex} 份知识库入库失败，已跳过: {e}")
        origin_library.append(
            OriginLibraryDoc(
                fileIndex=record.fileIndex,
                fileName=record.fileName,
                libraryId=library_id,
            )
        )

    logger.info(
        f"原始记录数据提取完成：共 {len(raw_files)} 份文件，"
        f"文本非空 {sum(1 for item in records if item.hasText)} 份，"
        f"提取失败 {len(failed_indexes)} 份{failed_indexes if failed_indexes else ''}，"
        f"无文本 {len(empty_indexes)} 份{empty_indexes if empty_indexes else ''}，"
        f"知识库文档 {len(origin_library)} 个，"
        f"文件清单 {[item.fileName for item in records]}"
    )

    return OriginInputExtractOutput(originTexts=records, originLibrary=origin_library)
