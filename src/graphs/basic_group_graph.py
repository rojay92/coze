"""子图：基础信息审核分组

将「基础信息审核」下的四个子维度（封面内容 / 文档格式 / 错别字与语言逻辑 / 关键信息一致性）
并行执行后汇聚到分组节点。作为主图中 `aux_db_store` 的一个直接子节点被调用。
"""
from langgraph.graph import StateGraph, START, END

from graphs.state import GlobalState, BasicGroupGraphInput, BasicGroupGraphOutput
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.typo_logic_audit_node import typo_logic_audit_node
from graphs.nodes.keyinfo_audit_node import keyinfo_audit_node
from graphs.nodes.basic_group_node import basic_group_node


def _build_basic_group_graph():
    sg = StateGraph(GlobalState, input_schema=BasicGroupGraphInput, output_schema=BasicGroupGraphOutput)
    sg.add_node("cover_audit", cover_audit_node, metadata={"type": "agent", "llm_cfg": "config/cover_audit_llm_cfg.json"})
    sg.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
    sg.add_node("typo_logic_audit", typo_logic_audit_node, metadata={"type": "agent", "llm_cfg": "config/typo_logic_audit_llm_cfg.json"})
    sg.add_node("keyinfo_audit", keyinfo_audit_node, metadata={"type": "task"})
    sg.add_node("basic_group", basic_group_node)

    # 四个子维度并行
    sg.add_edge(START, "cover_audit")
    sg.add_edge(START, "format_audit")
    sg.add_edge(START, "typo_logic_audit")
    sg.add_edge(START, "keyinfo_audit")
    # 汇聚
    sg.add_edge(["cover_audit", "format_audit", "typo_logic_audit", "keyinfo_audit"], "basic_group")
    sg.add_edge("basic_group", END)
    return sg.compile()


basic_group_subgraph = _build_basic_group_graph()
