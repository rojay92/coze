"""子图：合规性审核分组

将「合规性审核」下的三条等长（各 2 节点）并行分支执行后汇聚：
  ① coding_rule_fetch   → coding_audit
  ② lims_fetch_instrument → instrument_audit
  ③ lims_fetch_standard → standard_audit
作为主图中 `aux_db_store` 的一个直接子节点被调用。
"""
from langgraph.graph import StateGraph, START, END

from graphs.state import GlobalState, ComplianceGroupGraphInput, ComplianceGroupGraphOutput
from graphs.nodes.coding_rule_fetch_node import coding_rule_fetch_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.lims_fetch_standard_node import lims_fetch_standard_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.compliance_group_node import compliance_group_node


def _build_compliance_group_graph():
    sg = StateGraph(GlobalState, input_schema=ComplianceGroupGraphInput, output_schema=ComplianceGroupGraphOutput)
    sg.add_node("coding_rule_fetch", coding_rule_fetch_node, metadata={"type": "task"})
    sg.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
    sg.add_node("lims_fetch_instrument", lims_fetch_instrument_node, metadata={"type": "task"})
    sg.add_node("instrument_audit", instrument_audit_node, metadata={"type": "task"})
    sg.add_node("lims_fetch_standard", lims_fetch_standard_node, metadata={"type": "task"})
    sg.add_node("standard_audit", standard_audit_node, metadata={"type": "task"})
    sg.add_node("compliance_group", compliance_group_node)

    # 三条等长（各 2 节点）并行分支
    sg.add_edge(START, "coding_rule_fetch")
    sg.add_edge("coding_rule_fetch", "coding_audit")
    sg.add_edge(START, "lims_fetch_instrument")
    sg.add_edge("lims_fetch_instrument", "instrument_audit")
    sg.add_edge(START, "lims_fetch_standard")
    sg.add_edge("lims_fetch_standard", "standard_audit")
    # 汇聚
    sg.add_edge(["instrument_audit", "standard_audit", "coding_audit"], "compliance_group")
    sg.add_edge("compliance_group", END)
    return sg.compile()


compliance_group_subgraph = _build_compliance_group_graph()
