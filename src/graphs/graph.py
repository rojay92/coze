"""审核报告工作流 - 主图编排

流程：输入文件(报告/委托单/原始记录) → 三类资料分别入库(知识库+数据库) → 四类审核(基础信息/多源数据/合规性/资质) → 汇总
"""
from langgraph.graph import StateGraph, END
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
)
from graphs.nodes.input_extract_node import extract_inputs_node
from graphs.nodes.knowledge_store_node import knowledge_store_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.db_store_node import db_store_node
from graphs.nodes.aux_knowledge_store_node import aux_knowledge_store_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.aux_db_store_node import aux_db_store_node
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.typo_logic_audit_node import typo_logic_audit_node
from graphs.nodes.keyinfo_audit_node import keyinfo_audit_node
from graphs.nodes.completeness_audit_node import completeness_audit_node
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.date_logic_audit_node import date_logic_audit_node
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.summary_audit_node import summary_audit_node

# 创建状态图，指定工作流出入参结构
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# ---- 阶段一：输入文本提取 ----
builder.add_node("extract_inputs", extract_inputs_node)

# ---- 阶段二：报告入库（知识库 + 数据库） ----
builder.add_node("knowledge_store", knowledge_store_node)                       # 报告→知识库
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})  # 报告→结构化抽取
builder.add_node("db_store", db_store_node)                                     # 报告结构化→数据库

# ---- 阶段三：委托单/原始记录入库（知识库 + 数据库） ----
builder.add_node("aux_knowledge_store", aux_knowledge_store_node)               # 委托单/原始记录→知识库
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})  # 委托单/原始记录→结构化抽取
builder.add_node("aux_db_store", aux_db_store_node)                             # 委托单/原始记录结构化→数据库

# ---- 阶段四：四类审核（十二个子维度） ----
# 基础信息审核
builder.add_node("cover_audit", cover_audit_node, metadata={"type": "agent", "llm_cfg": "config/cover_audit_llm_cfg.json"})
builder.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("typo_logic_audit", typo_logic_audit_node, metadata={"type": "agent", "llm_cfg": "config/typo_logic_audit_llm_cfg.json"})
builder.add_node("keyinfo_audit", keyinfo_audit_node, metadata={"type": "task"})
# 多源数据审核
builder.add_node("completeness_audit", completeness_audit_node, metadata={"type": "task"})
builder.add_node("entrust_consistency", entrust_consistency_node, metadata={"type": "task"})
builder.add_node("record_crosscheck", record_crosscheck_node, metadata={"type": "task"})
builder.add_node("date_logic_audit", date_logic_audit_node, metadata={"type": "task"})
# 合规性审核
builder.add_node("instrument_audit", instrument_audit_node, metadata={"type": "task"})
builder.add_node("standard_audit", standard_audit_node, metadata={"type": "task"})
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "task"})
# 资质审核
builder.add_node("qualification_audit", qualification_audit_node, metadata={"type": "task"})

# ---- 阶段五：汇总 ----
builder.add_node("summary", summary_audit_node)

# ---- 边编排 ----
builder.set_entry_point("extract_inputs")

# 输入提取 → 报告入库并行
builder.add_edge("extract_inputs", "knowledge_store")
builder.add_edge("extract_inputs", "structured_extract")
builder.add_edge("structured_extract", "db_store")

# 报告入库完成（knowledge_store + db_store 汇聚）→ 委托/原始记录入库并行
builder.add_edge(["knowledge_store", "db_store"], "aux_knowledge_store")
builder.add_edge(["knowledge_store", "db_store"], "aux_structured_extract")
# 委托/原始记录入库完成 → 数据库入库
builder.add_edge(["aux_knowledge_store", "aux_structured_extract"], "aux_db_store")

# 三类资料全部入库完成 → 进入四类审核（并行十二个维度）
all_audits = [
    "completeness_audit",
    "entrust_consistency",
    "record_crosscheck",
    "date_logic_audit",
    "cover_audit",
    "format_audit",
    "typo_logic_audit",
    "keyinfo_audit",
    "instrument_audit",
    "standard_audit",
    "coding_audit",
    "qualification_audit",
]
for node_name in all_audits:
    builder.add_edge("aux_db_store", node_name)

# 十二个审核维度汇聚 → 汇总
builder.add_edge(all_audits, "summary")
builder.add_edge("summary", END)

main_graph = builder.compile()