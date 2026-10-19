"""审核报告工作流 - 主图编排

流程：输入文件(报告/原始记录) → 【并列】报告数据提取 与 原始记录数据提取 → 报告侧(编号抽取 / 基础数据抽取 并列) 与 原始记录侧(基础数据抽取 / 仪器清单抽取 / 实验数据抽取 三并列) → 汇合于委托单获取(LIMS,type=10) → 四类审核分组(基础信息/多源数据/合规性/资质，12个子维度审核节点全部在主画布可见) → 汇总
"""
from langgraph.graph import StateGraph, END
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
)
from graphs.nodes.input_validate_node import input_validate_node
from graphs.nodes.input_extract_node import extract_inputs_node
from graphs.nodes.number_extract_node import number_extract_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.origin_input_extract_node import origin_input_extract_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.equipment_extract_node import equipment_extract_node
from graphs.nodes.record_testdata_extract_node import record_testdata_extract_node
from graphs.nodes.record_extract_group_node import record_extract_group_node
from graphs.nodes.report_extract_group_node import report_extract_group_node
from graphs.nodes.pre_entrust_group_node import pre_entrust_group_node
from graphs.nodes.entrust_fetch_node import entrust_fetch_node
# 基础信息审核分组
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.typo_logic_audit_node import typo_logic_audit_node
from graphs.nodes.keyinfo_audit_node import keyinfo_audit_node
from graphs.nodes.basic_group_node import basic_group_node
# 多源数据审核分组
from graphs.nodes.completeness_audit_node import completeness_audit_node
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.date_logic_audit_node import date_logic_audit_node
from graphs.nodes.multi_group_node import multi_group_node
# 合规性审核分组
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.coding_rule_fetch_node import coding_rule_fetch_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.lims_fetch_standard_node import lims_fetch_standard_node
from graphs.nodes.compliance_group_node import compliance_group_node
# 资质审核分组
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.qualification_group_node import qualification_group_node
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.nodes.report_webview_node import report_webview_node
# 分组汇聚透传节点（保证 summary/report_webview 只执行一次）
from graphs.nodes.basic_collector_node import basic_collector_node
from graphs.nodes.multi_collector_node import multi_collector_node
from graphs.nodes.compliance_collector_node import compliance_collector_node
from graphs.nodes.qualification_collector_node import qualification_collector_node


def route_after_input_validate(state: GlobalState) -> str:
    """
    title: 入参校验结果分流
    desc: 校验通过后同时进入「报告数据提取」与「原始记录数据提取」两条并列分支；校验失败直接结束工作流，不再执行后续审核节点。
    """
    if state.inputValid:
        return "校验通过"
    return "校验失败"


def route_to_report_branch(state: GlobalState) -> str:
    """
    title: 报告侧分流
    desc: 校验通过进入「报告数据提取」分支，校验失败结束工作流（与原始记录侧并列扇出）。
    """
    return route_after_input_validate(state)


def route_to_origin_branch(state: GlobalState) -> str:
    """
    title: 原始记录侧分流
    desc: 校验通过进入「原始记录数据提取」分支，校验失败结束工作流（与报告侧并列扇出）。
    """
    return route_after_input_validate(state)


# 创建状态图，指定工作流出入参结构
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# ---- 阶段一：报告数据提取 + 统一知识库存入 ----
builder.add_node("input_validate", input_validate_node)  # 阶段零：必填项校验（缺失则终止）
builder.add_node("extract_inputs", extract_inputs_node)  # 报告数据提取（仅报告文件）
builder.add_node("origin_input_extract", origin_input_extract_node)  # 原始记录数据提取（与报告数据提取并列）

# ---- 阶段二：编号抽取（统一报告编号 reportNo 的源头） ----
builder.add_node("number_extract", number_extract_node, metadata={"type": "agent", "llm_cfg": "config/number_extract_llm_cfg.json"})

# ---- 阶段三：报告结构化抽取及入库 与 原始记录结构化抽取 并行 ----
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})  # 报告→基础信息+标准+封面抽取+汇总（并写入 report_records）
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})  # 原始记录→基础数据抽取（与仪器清单/实验数据并列，位于最左）
# 原始记录抽取并行三兄弟：基础数据 / 仪器清单 / 实验数据
builder.add_node("equipment_extract", equipment_extract_node, metadata={"type": "agent", "llm_cfg": "config/equipment_extract_llm_cfg.json"})  # 原始记录→仪器清单（正则优先+LLM兜底）
builder.add_node("record_testdata_extract", record_testdata_extract_node, metadata={"type": "agent", "llm_cfg": "config/record_testdata_extract_llm_cfg.json"})  # 原始记录→实验数据
builder.add_node("report_extract_group", report_extract_group_node)  # 报告侧两分支汇聚（透传）
builder.add_node("record_extract_group", record_extract_group_node)  # 原始记录侧三并列分支汇聚（透传）
builder.add_node("pre_entrust_group", pre_entrust_group_node)  # 两侧抽取汇聚后的总汇聚节点（单线指向委托单获取）

# ---- 阶段四：委托单获取（LIMS type=10，结构化返回） ----
builder.add_node("entrust_fetch", entrust_fetch_node)  # 按报告编号从 LIMS 获取委托单结构化数据（前置：报告侧抽取汇聚 / 原始记录侧抽取汇聚）

# ---- 阶段五：四类审核分组（12 个子维度审核 + 4 个分组汇聚节点，全部在主画布可见） ----
# 基础信息审核分组
builder.add_node("cover_audit", cover_audit_node, metadata={"type": "agent", "llm_cfg": "config/cover_audit_llm_cfg.json"})
builder.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("typo_logic_audit", typo_logic_audit_node, metadata={"type": "agent", "llm_cfg": "config/typo_logic_audit_llm_cfg.json"})
builder.add_node("keyinfo_audit", keyinfo_audit_node)
builder.add_node("basic_group", basic_group_node)
# 多源数据审核分组
builder.add_node("completeness_audit", completeness_audit_node)
builder.add_node("entrust_consistency", entrust_consistency_node)
builder.add_node("record_crosscheck", record_crosscheck_node)
builder.add_node("date_logic_audit", date_logic_audit_node)
builder.add_node("multi_group", multi_group_node)
# 合规性审核分组
builder.add_node("coding_rule_fetch", coding_rule_fetch_node)
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
builder.add_node("lims_fetch_instrument", lims_fetch_instrument_node)
builder.add_node("instrument_audit", instrument_audit_node)
builder.add_node("lims_fetch_standard", lims_fetch_standard_node)
builder.add_node("standard_audit", standard_audit_node)
builder.add_node("compliance_group", compliance_group_node)
# 资质审核分组
builder.add_node("qualification_audit", qualification_audit_node)
builder.add_node("qualification_group", qualification_group_node)

# ---- 阶段六：分组汇聚 + 汇总 ----
builder.add_node("basic_collector", basic_collector_node)
builder.add_node("multi_collector", multi_collector_node)
builder.add_node("compliance_collector", compliance_collector_node)
builder.add_node("qualification_collector", qualification_collector_node)
builder.add_node("summary", summary_audit_node)

# ---- 阶段七：审核结果网页应用展示 ----
builder.add_node("report_webview", report_webview_node, metadata={"type": "task"})

# ---- 边编排 ----
builder.set_entry_point("input_validate")
# 校验通过后同时扇出到「报告数据提取」与「原始记录数据提取」（两条并列分支，各自一条条件边）
builder.add_conditional_edges(
    source="input_validate",
    path=route_to_report_branch,
    path_map={
        "校验通过": "extract_inputs",
        "校验失败": END,
    },
)
builder.add_conditional_edges(
    source="input_validate",
    path=route_to_origin_branch,
    path_map={
        "校验通过": "origin_input_extract",
        "校验失败": END,
    },
)

# ---- 两侧并行：报告数据提取 || 原始记录数据提取 ----
# 报告侧：报告数据提取 → （编号抽取 / 基础数据抽取 并列）
builder.add_edge("extract_inputs", "number_extract")
builder.add_edge("extract_inputs", "structured_extract")
# 原始记录侧：原始记录数据提取 → （基础数据抽取 / 仪器清单抽取 / 实验数据抽取 三并列，基础数据在最左）
builder.add_edge("origin_input_extract", "aux_structured_extract")
builder.add_edge("origin_input_extract", "equipment_extract")
builder.add_edge("origin_input_extract", "record_testdata_extract")
builder.add_edge(["aux_structured_extract", "equipment_extract", "record_testdata_extract"], "record_extract_group")
# 报告侧两分支（编号抽取/基础数据抽取）先经透传节点收拢为一条分支
builder.add_edge(["number_extract", "structured_extract"], "report_extract_group")
# 两侧分别连边到总汇聚节点，再由总汇聚节点单线指向委托单获取（画布上呈现清晰汇聚层次）
builder.add_edge("report_extract_group", "pre_entrust_group")
builder.add_edge("record_extract_group", "pre_entrust_group")
builder.add_edge("pre_entrust_group", "entrust_fetch")

# 委托单获取完成 → 四类审核分组（透传节点）→ 子维度审核分支
# entrust_fetch → 4 个分组透传节点
builder.add_edge("entrust_fetch", "basic_group")
builder.add_edge("entrust_fetch", "multi_group")
builder.add_edge("entrust_fetch", "compliance_group")
builder.add_edge("entrust_fetch", "qualification_group")

# 基础信息审核分组：basic_group → 4 个子维度并行
builder.add_edge("basic_group", "cover_audit")
builder.add_edge("basic_group", "format_audit")
builder.add_edge("basic_group", "typo_logic_audit")
builder.add_edge("basic_group", "keyinfo_audit")

# 多源数据审核分组：multi_group → 4 个子维度并行
builder.add_edge("multi_group", "completeness_audit")
builder.add_edge("multi_group", "entrust_consistency")
builder.add_edge("multi_group", "record_crosscheck")
builder.add_edge("multi_group", "date_logic_audit")

# 合规性审核分组：compliance_group → 3 条等长 2 节点分支
builder.add_edge("compliance_group", "coding_rule_fetch")
builder.add_edge("coding_rule_fetch", "coding_audit")
builder.add_edge("compliance_group", "lims_fetch_instrument")
builder.add_edge("lims_fetch_instrument", "instrument_audit")
builder.add_edge("compliance_group", "lims_fetch_standard")
builder.add_edge("lims_fetch_standard", "standard_audit")

# 资质审核分组：qualification_group → 1 个子维度
builder.add_edge("qualification_group", "qualification_audit")

# 12 个子维度审核结果：先按分组汇聚到各组收集器（透传，仅等待）
builder.add_edge(["cover_audit", "format_audit", "typo_logic_audit", "keyinfo_audit"], "basic_collector")
builder.add_edge(["completeness_audit", "entrust_consistency", "record_crosscheck", "date_logic_audit"], "multi_collector")
builder.add_edge(["coding_audit", "instrument_audit", "standard_audit"], "compliance_collector")
builder.add_edge(["qualification_audit"], "qualification_collector")
# 4 个分组收集器单次汇聚 → 汇总（保证 summary/report_webview 只执行一次）
builder.add_edge(["basic_collector", "multi_collector", "compliance_collector", "qualification_collector"], "summary")
builder.add_edge("summary", "report_webview")
builder.add_edge("report_webview", END)

main_graph = builder.compile()
