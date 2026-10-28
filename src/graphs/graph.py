"""审核报告工作流 - 主图编排

流程：输入文件 → 报告数据提取 → 报告编号抽取（前置闸门：编号冲突直达汇总；编号唯一则分支分发）→ 【并列】报告侧(基础数据抽取/封面抽取) 与 原始记录侧(基础数据抽取/仪器清单抽取/实验数据抽取 三并列) → 汇合于委托单获取(LIMS,type=5) → 四类审核分组(基础信息/多源数据/合规性/资质，12个子维度审核节点全部在主画布可见) → 汇总
"""
from langgraph.graph import StateGraph, END
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
    InputValidateOutput,
    NumberExtractOutput,
)
from graphs.nodes.input_validate_node import input_validate_node
from graphs.nodes.report_branch_entry_node import report_branch_entry_node
from graphs.nodes.input_extract_node import extract_inputs_node
from graphs.nodes.number_extract_node import number_extract_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.cover_extract_node import cover_extract_node
from graphs.nodes.origin_input_extract_node import origin_input_extract_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.equipment_extract_node import equipment_extract_node
from graphs.nodes.record_origin_no_extract_node import record_origin_no_extract_node
from graphs.nodes.record_extract_group_node import record_extract_group_node
from graphs.nodes.report_extract_group_node import report_extract_group_node
from graphs.nodes.entrust_fetch_node import entrust_fetch_node
# 基础信息审核分组
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.cover_lims_fetch_node import cover_lims_fetch_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.origin_format_audit_node import origin_format_audit_node
from graphs.nodes.context_audit_node import context_audit_node
from graphs.nodes.basic_group_node import basic_group_node
from graphs.nodes.origin_basic_group_node import origin_basic_group_node
from graphs.nodes.rpt_basic_group_node import rpt_basic_group_node
from graphs.nodes.origin_basic_collector_node import origin_basic_collector_node
from graphs.nodes.rpt_basic_collector_node import rpt_basic_collector_node
# 多源数据审核分组
from graphs.nodes.date_logic_audit_node import date_logic_audit_node
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.multi_group_node import multi_group_node
# 合规性审核分组
from graphs.nodes.instrument_audit_node import instrument_audit_node
from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.rpt_standard_audit_node import rpt_standard_audit_node
from graphs.nodes.coding_rule_fetch_node import coding_rule_fetch_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.lims_fetch_standard_node import lims_fetch_standard_node
from graphs.nodes.compliance_group_node import compliance_group_node
# 资质审核分组
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.qualif_scope_fetch_node import qualif_scope_fetch_node
from graphs.nodes.report_seal_fetch_node import report_seal_fetch_node
from graphs.nodes.qualification_group_node import qualification_group_node
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.nodes.report_webview_node import report_webview_node
# 分组汇聚透传节点（保证 summary/report_webview 只执行一次）
from graphs.nodes.basic_collector_node import basic_collector_node
from graphs.nodes.multi_collector_node import multi_collector_node
from graphs.nodes.compliance_collector_node import compliance_collector_node
from graphs.nodes.qualification_collector_node import qualification_collector_node


def route_after_input_validate(state: InputValidateOutput) -> str:
    """
    title: 入参校验结果分流
    desc: 若 inputValid 为 True（必填项齐全），则继续进入报告数据提取节点；否则直接结束工作流，不再执行后续审核节点。
    """
    if state.inputValid:
        return "校验通过"
    return "校验失败"


def route_after_number_extract(state: NumberExtractOutput) -> str:
    """
    title: 报告编号冲突分流
    desc: 报告编号存在多个不同值时，直接进入审核汇总节点；编号唯一时进入分支分发节点，继续报告侧与原始记录侧抽取。
    """
    if state.reportNoConflict:
        return "编号不唯一"
    return "编号唯一"


# 创建状态图，指定工作流出入参结构
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# ---- 阶段一：入参校验（入口）→ 报告数据提取 → 报告编号抽取（前置闸门）→ 分支分发 ----
builder.add_node("input_validate", input_validate_node)  # 入参校验（菱形 condition 节点）：校验必填项
builder.add_node("extract_inputs", extract_inputs_node)  # 报告数据提取：取代原源数据提取，作为工作流首个数据节点
builder.add_node("report_branch_entry", report_branch_entry_node)  # 分支分发：编号唯一时并行启动报告侧与原始记录侧
builder.add_node("origin_input_extract", origin_input_extract_node)  # 原始记录数据提取（编号抽取的下游）

# ---- 阶段二：编号唯一后，报告侧基础数据/封面抽取（经 report_branch_entry 扇出） ----
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})  # 报告→基础信息+检测依据标准+汇总（并写入 report_records）

# ---- 阶段三：报告编号抽取（前置闸门：编号多值直达 summary，唯一则进入分支分发） ----
builder.add_node("number_extract", number_extract_node, metadata={"type": "agent", "llm_cfg": "config/number_extract_llm_cfg.json"})
builder.add_node("cover_extract", cover_extract_node, metadata={"type": "agent", "llm_cfg": "config/cover_extract_llm_cfg.json"})  # 报告→封面抽取（与编号抽取并列）
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})  # 原始记录→基础数据抽取（与仪器清单/实验数据并列，位于最左）
# 原始记录抽取并行三兄弟：基础数据 / 仪器清单 / 实验数据
builder.add_node("equipment_extract", equipment_extract_node, metadata={"type": "agent", "llm_cfg": "config/equipment_extract_llm_cfg.json"})  # 原始记录→仪器清单（正则优先+LLM兜底）
builder.add_node("record_origin_no_extract", record_origin_no_extract_node, metadata={"type": "agent", "llm_cfg": "config/record_origin_no_extract_llm_cfg.json"})  # 原始记录→原始记录编号
builder.add_node("report_extract_group", report_extract_group_node)  # 报告侧两分支汇聚（透传）
builder.add_node("record_extract_group", record_extract_group_node)  # 原始记录侧三并列分支汇聚（透传）

# ---- 阶段四：委托单获取（LIMS type=5，按报告编号结构化返回） ----
builder.add_node("entrust_fetch", entrust_fetch_node)  # 按报告编号从 LIMS 获取委托单结构化数据（前置：报告侧抽取汇聚 / 原始记录侧抽取汇聚）

# ---- 阶段五：四类审核分组（11 个子维度审核 + 4 个分组汇聚节点，全部在主画布可见） ----
# 基础信息审核分组
builder.add_node("cover_lims_fetch", cover_lims_fetch_node)
builder.add_node("rpt_cover_audit", cover_audit_node, metadata={"type": "agent", "llm_cfg": "config/cover_audit_llm_cfg.json"})
builder.add_node("origin_format_audit", origin_format_audit_node, metadata={"type": "agent", "llm_cfg": "config/origin_format_audit_llm_cfg.json"})
builder.add_node("rpt_format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("rpt_context_audit", context_audit_node, metadata={"type": "agent", "llm_cfg": "config/context_audit_llm_cfg.json"})
builder.add_node("basic_group", basic_group_node)
builder.add_node("origin_basic_group", origin_basic_group_node)
builder.add_node("rpt_basic_group", rpt_basic_group_node)
# 多源数据审核分组
builder.add_node("date_logic_audit", date_logic_audit_node)
builder.add_node("entrust_consistency", entrust_consistency_node)
builder.add_node("record_crosscheck", record_crosscheck_node)
builder.add_node("multi_group", multi_group_node)
# 合规性审核分组
builder.add_node("coding_rule_fetch", coding_rule_fetch_node)
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
builder.add_node("lims_fetch_instrument", lims_fetch_instrument_node)
builder.add_node("instrument_audit", instrument_audit_node, metadata={"type": "agent", "llm_cfg": "config/instrument_audit_llm_cfg.json"})
builder.add_node("rpt_instrument_audit", rpt_instrument_audit_node, metadata={"type": "agent", "llm_cfg": "config/rpt_instrument_audit_llm_cfg.json"})
builder.add_node("lims_fetch_standard", lims_fetch_standard_node)
builder.add_node("standard_audit", standard_audit_node, metadata={"type": "agent", "llm_cfg": "config/standard_audit_llm_cfg.json"})
builder.add_node("rpt_standard_audit", rpt_standard_audit_node, metadata={"type": "agent", "llm_cfg": "config/rpt_standard_audit_llm_cfg.json"})
builder.add_node("compliance_group", compliance_group_node)
# 资质审核分组
builder.add_node("report_seal_fetch", report_seal_fetch_node)
builder.add_node("qualif_scope_fetch", qualif_scope_fetch_node)
builder.add_node("qualification_audit", qualification_audit_node)
builder.add_node("qualification_group", qualification_group_node)

# ---- 阶段六：分组汇聚 + 汇总 ----
builder.add_node("origin_basic_collector", origin_basic_collector_node)
builder.add_node("rpt_basic_collector", rpt_basic_collector_node)
builder.add_node("basic_collector", basic_collector_node)
builder.add_node("multi_collector", multi_collector_node)
builder.add_node("compliance_collector", compliance_collector_node)
builder.add_node("qualification_collector", qualification_collector_node)
builder.add_node("summary", summary_audit_node)

# ---- 阶段七：审核结果网页应用展示 ----
builder.add_node("report_webview", report_webview_node, metadata={"type": "task"})

# ---- 边编排 ----
builder.set_entry_point("input_validate")
# 入参校验：通过后进入报告数据提取，失败后直接结束
builder.add_conditional_edges(
    source="input_validate",
    path=route_after_input_validate,
    path_map={
        "校验通过": "extract_inputs",
        "校验失败": END,
    },
)

# ---- 报告数据提取 → 编号抽取（前置闸门）→ 编号唯一时再并行分出报告侧与原始记录侧 ----
builder.add_edge("extract_inputs", "number_extract")
# 编号存在多个不同值时直达审核汇总；编号唯一时由 report_branch_entry 统一扇出三路
builder.add_conditional_edges(
    source="number_extract",
    path=route_after_number_extract,
    path_map={
        "编号唯一": "report_branch_entry",
        "编号不唯一": "summary",
    },
)
builder.add_edge("report_branch_entry", "structured_extract")
builder.add_edge("report_branch_entry", "cover_extract")
builder.add_edge("report_branch_entry", "origin_input_extract")
# 原始记录侧：原始记录数据提取 → （基础数据抽取 / 仪器清单抽取 / 实验数据抽取 三并列，基础数据在最左）
builder.add_edge("origin_input_extract", "aux_structured_extract")
builder.add_edge("origin_input_extract", "equipment_extract")
builder.add_edge("origin_input_extract", "record_origin_no_extract")
builder.add_edge(["aux_structured_extract", "equipment_extract", "record_origin_no_extract"], "record_extract_group")
# 报告侧两条并行分支（基础数据抽取/封面抽取）必须用一条汇聚边收拢，避免同父并行节点写冲突
builder.add_edge(["structured_extract", "cover_extract"], "report_extract_group")
# 两侧抽取汇聚后分别连边到委托单获取（不同父节点可各自独立连边到同一目标）
builder.add_edge("report_extract_group", "entrust_fetch")
builder.add_edge("record_extract_group", "entrust_fetch")

# 委托单获取完成 → 四类审核分组（透传节点）→ 子维度审核分支
# entrust_fetch → 4 个分组透传节点
builder.add_edge("entrust_fetch", "cover_lims_fetch")
builder.add_edge("cover_lims_fetch", "basic_group")
builder.add_edge("cover_lims_fetch", "multi_group")
builder.add_edge("cover_lims_fetch", "compliance_group")
builder.add_edge("cover_lims_fetch", "qualification_group")

# 基础信息审核分组：basic_group 分发到原始记录侧 / 报告侧两个子分组
builder.add_edge("basic_group", "origin_basic_group")
builder.add_edge("basic_group", "rpt_basic_group")
# 原始记录侧：原始记录基础信息审核 → 原始记录内容格式审核 → 原始记录分组汇聚
builder.add_edge("origin_basic_group", "origin_format_audit")
builder.add_edge("origin_format_audit", "origin_basic_collector")
# 报告侧：报告基础信息审核 → 报告封面/文档内容格式/上下文一致性审核 → 报告分组汇聚
builder.add_edge("rpt_basic_group", "rpt_cover_audit")
builder.add_edge("rpt_basic_group", "rpt_format_audit")
builder.add_edge("rpt_basic_group", "rpt_context_audit")
builder.add_edge(["rpt_cover_audit", "rpt_format_audit", "rpt_context_audit"], "rpt_basic_collector")
builder.add_edge(["origin_basic_collector", "rpt_basic_collector"], "basic_collector")

# 多源数据审核分组：multi_group →（日期逻辑审核 / 委托单一致性审核 / 原始记录一致性审核 三并列）
builder.add_edge("multi_group", "date_logic_audit")
builder.add_edge("multi_group", "entrust_consistency")
builder.add_edge("multi_group", "record_crosscheck")

# 合规性审核分组：compliance_group → 3 条等长 2 节点分支
builder.add_edge("compliance_group", "coding_rule_fetch")
builder.add_edge("coding_rule_fetch", "coding_audit")
builder.add_edge("compliance_group", "lims_fetch_instrument")
builder.add_edge("lims_fetch_instrument", "instrument_audit")
builder.add_edge("instrument_audit", "rpt_instrument_audit")
builder.add_edge("compliance_group", "lims_fetch_standard")
builder.add_edge("lims_fetch_standard", "standard_audit")
builder.add_edge("standard_audit", "rpt_standard_audit")

# 资质审核分组：qualification_group → 报告印章获取(LIMS) → 资质范围获取 → 资质范围审核
builder.add_edge("qualification_group", "report_seal_fetch")
builder.add_edge("report_seal_fetch", "qualif_scope_fetch")
builder.add_edge("qualif_scope_fetch", "qualification_audit")

# 11 个子维度审核结果：先按分组汇聚到各组收集器（透传，仅等待）
builder.add_edge(["date_logic_audit", "entrust_consistency", "record_crosscheck"], "multi_collector")
builder.add_edge(["coding_audit", "rpt_instrument_audit", "rpt_standard_audit"], "compliance_collector")
builder.add_edge(["qualification_audit"], "qualification_collector")
# 4 个分组收集器单次汇聚 → 汇总（保证 summary/report_webview 只执行一次）
builder.add_edge(["basic_collector", "multi_collector", "compliance_collector", "qualification_collector"], "summary")
builder.add_edge("summary", "report_webview")
builder.add_edge("report_webview", END)

main_graph = builder.compile()
