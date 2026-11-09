"""审核节点：温湿度逻辑审核（原始记录环境条件温湿度符合性判定）"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.nodes._env_source import resolve_env_sources
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput, TepAuditItem
from tools.env_condition_extract import extract_env_items

logger = logging.getLogger(__name__)

# 输出变量 originTepAudit 的固定标签（每条结果的输出变量属性）
_OUTPUT_LABEL: str = "温湿度逻辑性审核"


def record_crosscheck_node(
    state: RecordCrosscheckInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RecordCrosscheckOutput:
    """
    title: 温湿度逻辑审核
    desc: 只审核温湿度是否符合要求：逐份原始记录抽取实际温度/湿度记录，并与该记录检测依据条款中的温湿度要求原文比对，判断实际值是否落在标准允许区间内；实际值或标准要求取不到时不进行判断（结论为需确认），多时段记录取最差，结果输出到 originTepAudit。入参只有报告结构化数据（reportData）与原始记录结构化数据（originRecordData）两路，原始记录原文由 originRecordData 携带的文本引用提供，不再额外声明文本入参
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 原始记录原文随 originRecordData 下发（文本引用形式），缺失时不做判断
    texts: List[str]
    file_names: List[str]
    texts, file_names = resolve_env_sources(state.originRecordData)
    if not texts:
        logger.info("温湿度逻辑审核：originRecordData 未携带原始记录温湿度原文，本次不进行判断")
        return RecordCrosscheckOutput(originTepAudit=[])

    raw_items: List[Dict[str, Any]] = extract_env_items(ctx, config, texts, file_names)
    items: List[TepAuditItem] = []
    for raw in raw_items:
        try:
            # 固定注入输出变量标签（输出变量属性 label=温湿度逻辑性审核）
            item_data: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
            item_data["label"] = _OUTPUT_LABEL
            items.append(TepAuditItem(**item_data))
        except Exception as exc:  # 单条异常不影响整体审核
            logger.warning("温湿度审核条目构造失败: %s", exc)
            continue
    logger.info(
        "温湿度逻辑审核完成: 条目=%s, 结论=%s",
        len(items),
        [item.status for item in items],
    )
    return RecordCrosscheckOutput(originTepAudit=items)
