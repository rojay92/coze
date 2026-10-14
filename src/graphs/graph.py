"""审核报告工作流 - 主图编排（DAG + 并行审核，原始记录维度按是否携带条件路由）"""
from langgraph.graph import StateGraph, END
from langgraph.runtime import Runtime
from langchain_core.runnables import RunnableConfig
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
    ShouldRunRecordInput,
)
from graphs.nodes.report_parse_node import report_parse_node
from graphs.nodes.doc_parse_node import doc_parse_node
from graphs.nodes.knowledge_store_node import knowledge_store_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.db_store_node import db_store_node
from graphs.nodes.aux_knowledge_store_node import aux_knowledge_store_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.aux_db_store_node import aux_db_store_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.keyinfo_audit_node import keyinfo_audit_node
from graphs.nodes.commission_crosscheck_node import commission_crosscheck_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.record_skip_node import record_skip_node
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.summary_audit_node import summary_audit_node


def should_run_record(state: ShouldRunRecordInput) -> str:
    """
    title: 是否需要原始记录三方比对
    desc: 当报告携带原始记录时执行原始记录三方交叉比对，否则跳过该维度审核
    """
    if state.original_record_text.strip():
        return "是"
    return "否"


# 创建状态图（指定图的入参 input_schema 与出参 output_schema）
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# 0. 资料准备节点
builder.add_node("report_parse", report_parse_node, metadata={"type": "agent", "llm_cfg": "config/report_parse_llm_cfg.json"})
builder.add_node("doc_parse", doc_parse_node)

# 0.5 报告入库链路（并行：存知识库 + 抽取结构化数据）
builder.add_node("knowledge_store", knowledge_store_node, metadata={"type": "task"})
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})
builder.add_node("db_store", db_store_node, metadata={"type": "task"})

# 0.6 委托单/原始记录入库链路（并行：存知识库 + 抽取结构化数据 + 数据库入库）
builder.add_node("aux_knowledge_store", aux_knowledge_store_node, metadata={"type": "task"})
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})
builder.add_node("aux_db_store", aux_db_store_node, metadata={"type": "task"})

# 1. 七个始终执行的并行审核维度 Agent 节点
builder.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("keyinfo_audit", keyinfo_audit_node, metadata={"type": "agent", "llm_cfg": "config/keyinfo_audit_llm_cfg.json"})
builder.add_node("commission_crosscheck", commission_crosscheck_node, metadata={"type": "agent", "llm_cfg": "config/commission_crosscheck_llm_cfg.json"})
# 原始记录三方比对：仅在携带原始记录时执行（条件分支）
builder.add_node("record_crosscheck", record_crosscheck_node, metadata={"type": "agent", "llm_cfg": "config/record_crosscheck_llm_cfg.json"})
builder.add_node("record_skip", record_skip_node)
builder.add_node("instrument_audit", instrument_audit_node, metadata={"type": "agent", "llm_cfg": "config/instrument_audit_llm_cfg.json"})
builder.add_node("standard_audit", standard_audit_node, metadata={"type": "agent", "llm_cfg": "config/standard_audit_llm_cfg.json"})
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
builder.add_node("qualification_audit", qualification_audit_node, metadata={"type": "agent", "llm_cfg": "config/qualification_audit_llm_cfg.json"})

# 2. 汇总节点
builder.add_node("summary_audit", summary_audit_node)

# 设置入口
builder.set_entry_point("report_parse")

# 0 -> 报告解析后并行进入入库链路（存知识库 + 抽取结构化）
builder.add_edge("report_parse", "knowledge_store")
builder.add_edge("report_parse", "structured_extract")
builder.add_edge("structured_extract", "db_store")

# 入库链路完成（知识库存入 + 数据库入库均完成后）再进入委托资料解析
builder.add_edge(["knowledge_store", "db_store"], "doc_parse")

# 委托资料解析完成后，并行进入委托单/原始记录入库链路
builder.add_edge("doc_parse", "aux_knowledge_store")
builder.add_edge("doc_parse", "aux_structured_extract")
builder.add_edge(["aux_knowledge_store", "aux_structured_extract"], "aux_db_store")

# 委托单/原始记录入库完成后，进入七个始终执行的并行审核维度
builder.add_edge("aux_db_store", "format_audit")
builder.add_edge("aux_db_store", "keyinfo_audit")
builder.add_edge("aux_db_store", "commission_crosscheck")
builder.add_edge("aux_db_store", "instrument_audit")
builder.add_edge("aux_db_store", "standard_audit")
builder.add_edge("aux_db_store", "coding_audit")
builder.add_edge("aux_db_store", "qualification_audit")

# 原始记录三方比对：条件路由（根据是否携带原始记录）
builder.add_conditional_edges(
    source="aux_db_store",
    path=should_run_record,
    path_map={
        "是": "record_crosscheck",
        "否": "record_skip",
    },
)

# 七个始终执行分支 + 原始记录分支（比对或跳过）全部完成后，汇聚到汇总节点
builder.add_edge(
    ["format_audit", "keyinfo_audit", "commission_crosscheck",
     "instrument_audit", "standard_audit", "coding_audit", "qualification_audit"],
    "summary_audit"
)
builder.add_edge("record_crosscheck", "summary_audit")
builder.add_edge("record_skip", "summary_audit")

builder.add_edge("summary_audit", END)

main_graph = builder.compile()