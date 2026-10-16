"""子图：多源数据审核分组

将「多源数据审核」下的四个子维度（文件完整性 / 委托单一致性 / 原始记录一致性 / 日期逻辑）
并行执行后汇聚到分组节点。作为主图中 `aux_db_store` 的一个直接子节点被调用。
"""
from langgraph.graph import StateGraph, START, END

from graphs.state import GlobalState, MultiGroupGraphInput, MultiGroupGraphOutput
from graphs.nodes.completeness_audit_node import completeness_audit_node
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.date_logic_audit_node import date_logic_audit_node
from graphs.nodes.multi_group_node import multi_group_node


def _build_multi_group_graph():
    sg = StateGraph(GlobalState, input_schema=MultiGroupGraphInput, output_schema=MultiGroupGraphOutput)
    sg.add_node("completeness_audit", completeness_audit_node, metadata={"type": "task"})
    sg.add_node("entrust_consistency", entrust_consistency_node, metadata={"type": "task"})
    sg.add_node("record_crosscheck", record_crosscheck_node, metadata={"type": "task"})
    sg.add_node("date_logic_audit", date_logic_audit_node, metadata={"type": "task"})
    sg.add_node("multi_group", multi_group_node)

    # 四个子维度并行
    sg.add_edge(START, "completeness_audit")
    sg.add_edge(START, "entrust_consistency")
    sg.add_edge(START, "record_crosscheck")
    sg.add_edge(START, "date_logic_audit")
    # 汇聚
    sg.add_edge(
        ["completeness_audit", "entrust_consistency", "record_crosscheck", "date_logic_audit"],
        "multi_group",
    )
    sg.add_edge("multi_group", END)
    return sg.compile()


multi_group_subgraph = _build_multi_group_graph()
