"""审核报告工作流 - 主图编排（DAG + 并行审核）"""
from langgraph.graph import StateGraph, END
from graphs.state import GlobalState, GraphInput, GraphOutput
from graphs.nodes.report_parse_node import report_parse_node
from graphs.nodes.doc_parse_node import doc_parse_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.keyinfo_audit_node import keyinfo_audit_node
from graphs.nodes.commission_crosscheck_node import commission_crosscheck_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.summary_audit_node import summary_audit_node

# 创建状态图（指定图的入参 input_schema 与出参 output_schema）
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# 0. 资料准备节点
builder.add_node("report_parse", report_parse_node)
builder.add_node("doc_parse", doc_parse_node)

# 1. 八个并行审核维度 Agent 节点
builder.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("keyinfo_audit", keyinfo_audit_node, metadata={"type": "agent", "llm_cfg": "config/keyinfo_audit_llm_cfg.json"})
builder.add_node("commission_crosscheck", commission_crosscheck_node, metadata={"type": "agent", "llm_cfg": "config/commission_crosscheck_llm_cfg.json"})
builder.add_node("record_crosscheck", record_crosscheck_node, metadata={"type": "agent", "llm_cfg": "config/record_crosscheck_llm_cfg.json"})
builder.add_node("instrument_audit", instrument_audit_node, metadata={"type": "agent", "llm_cfg": "config/instrument_audit_llm_cfg.json"})
builder.add_node("standard_audit", standard_audit_node, metadata={"type": "agent", "llm_cfg": "config/standard_audit_llm_cfg.json"})
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
builder.add_node("qualification_audit", qualification_audit_node, metadata={"type": "agent", "llm_cfg": "config/qualification_audit_llm_cfg.json"})

# 2. 汇总节点
builder.add_node("summary_audit", summary_audit_node)

# 设置入口
builder.set_entry_point("report_parse")

# 0 -> 资料解析
builder.add_edge("report_parse", "doc_parse")

# 资料解析完成后，进入八个并行审核维度
builder.add_edge("doc_parse", "format_audit")
builder.add_edge("doc_parse", "keyinfo_audit")
builder.add_edge("doc_parse", "commission_crosscheck")
builder.add_edge("doc_parse", "record_crosscheck")
builder.add_edge("doc_parse", "instrument_audit")
builder.add_edge("doc_parse", "standard_audit")
builder.add_edge("doc_parse", "coding_audit")
builder.add_edge("doc_parse", "qualification_audit")

# 八个并行审核分支全部完成后，汇聚到汇总节点
builder.add_edge(
    ["format_audit", "keyinfo_audit", "commission_crosscheck", "record_crosscheck",
     "instrument_audit", "standard_audit", "coding_audit", "qualification_audit"],
    "summary_audit"
)

builder.add_edge("summary_audit", END)

main_graph = builder.compile()