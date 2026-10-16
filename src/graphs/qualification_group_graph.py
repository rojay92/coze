"""子图：资质审核分组

将「资质审核」下的子维度（检测项目与参数资质范围）审核后汇聚到分组节点。
作为主图中 `aux_db_store` 的一个直接子节点被调用。
"""
from langgraph.graph import StateGraph, START, END

from graphs.state import GlobalState, QualificationGroupGraphInput, QualificationGroupGraphOutput
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.qualification_group_node import qualification_group_node


def _build_qualification_group_graph():
    sg = StateGraph(GlobalState, input_schema=QualificationGroupGraphInput, output_schema=QualificationGroupGraphOutput)
    sg.add_node("qualification_audit", qualification_audit_node, metadata={"type": "task"})
    sg.add_node("qualification_group", qualification_group_node)

    sg.add_edge(START, "qualification_audit")
    sg.add_edge("qualification_audit", "qualification_group")
    sg.add_edge("qualification_group", END)
    return sg.compile()


qualification_group_subgraph = _build_qualification_group_graph()
