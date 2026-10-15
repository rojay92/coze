"""审核报告工作流 - 主图编排

流程：输入文件(报告/委托单/原始记录) → 统一文本提取+知识库存入 → 编号抽取 → 三路并行(带报告编号调LIMS参考数据/标准抽取/封面抽取) → 基础信息抽取+结构化汇总 → 委托/原始记录抽取与编码规则获取并行 → 统一数据库入库 → 四类审核(基础信息/多源数据/合规性/资质，各自含若干并行子维度) → 汇总
"""
from langgraph.graph import StateGraph, END
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
)
from graphs.nodes.input_extract_node import extract_inputs_node
from graphs.nodes.lims_reference_fetch_node import lims_reference_fetch_node
from graphs.nodes.number_extract_node import number_extract_node
from graphs.nodes.standard_extract_node import standard_extract_node
from graphs.nodes.cover_extract_node import cover_extract_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.db_store_node import db_store_node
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
from graphs.nodes.coding_rule_fetch_node import coding_rule_fetch_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.basic_group_node import basic_group_node
from graphs.nodes.multi_group_node import multi_group_node
from graphs.nodes.compliance_group_node import compliance_group_node
from graphs.nodes.qualification_group_node import qualification_group_node
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.nodes.report_webview_node import report_webview_node

# 创建状态图，指定工作流出入参结构
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# ---- 阶段一：输入文本提取 + 统一知识库存入 ----
builder.add_node("extract_inputs", extract_inputs_node)

# ---- 阶段二：并行抽取（编号 / 标准 / 封面，编号完成后带报告编号调LIMS参考数据） ----
builder.add_node("lims_reference_fetch", lims_reference_fetch_node)  # LIMS参考数据获取（依赖编号抽取的报告编号）
builder.add_node("number_extract", number_extract_node, metadata={"type": "agent", "llm_cfg": "config/number_extract_llm_cfg.json"})            # 报告编号抽取
builder.add_node("standard_extract", standard_extract_node, metadata={"type": "agent", "llm_cfg": "config/standard_extract_llm_cfg.json"})      # 检测依据标准抽取
builder.add_node("cover_extract", cover_extract_node, metadata={"type": "agent", "llm_cfg": "config/cover_extract_llm_cfg.json"})                # 报告封面抽取

# ---- 阶段三：基础信息抽取 + 结构化数据汇总（报告 / 委托单及原始记录） ----
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})  # 报告→基础信息抽取+汇总
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})  # 委托单/原始记录→结构化抽取

# ---- 阶段四：审核数据统一数据库入库 ----
builder.add_node("db_store", db_store_node)  # 报告+委托单+原始记录结构化数据→数据库

# ---- 阶段五：四类审核（十二个子维度，按四大类分组并行） ----
# 基础信息审核（四子维度）
builder.add_node("cover_audit", cover_audit_node, metadata={"type": "agent", "llm_cfg": "config/cover_audit_llm_cfg.json"})
builder.add_node("format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("typo_logic_audit", typo_logic_audit_node, metadata={"type": "agent", "llm_cfg": "config/typo_logic_audit_llm_cfg.json"})
builder.add_node("keyinfo_audit", keyinfo_audit_node, metadata={"type": "task"})
builder.add_node("basic_group", basic_group_node)  # 基础信息审核分组汇聚
# 多源数据审核（四子维度）
builder.add_node("completeness_audit", completeness_audit_node, metadata={"type": "task"})
builder.add_node("entrust_consistency", entrust_consistency_node, metadata={"type": "task"})
builder.add_node("record_crosscheck", record_crosscheck_node, metadata={"type": "task"})
builder.add_node("date_logic_audit", date_logic_audit_node, metadata={"type": "task"})
builder.add_node("multi_group", multi_group_node)  # 多源数据审核分组汇聚
# 合规性审核（三子维度）
builder.add_node("instrument_audit", instrument_audit_node, metadata={"type": "task"})
builder.add_node("standard_audit", standard_audit_node, metadata={"type": "task"})
builder.add_node("coding_rule_fetch", coding_rule_fetch_node)  # 编码规则获取（知识库检索）
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})  # 编码规则审核（LLM）
builder.add_node("compliance_group", compliance_group_node)  # 合规性审核分组汇聚
# 资质审核（一子维度）
builder.add_node("qualification_audit", qualification_audit_node, metadata={"type": "task"})
builder.add_node("qualification_group", qualification_group_node)  # 资质审核分组汇聚

# ---- 阶段五：汇总 ----
builder.add_node("summary", summary_audit_node)

# ---- 阶段六：审核结果网页应用展示 ----
builder.add_node("report_webview", report_webview_node, metadata={"type": "task"})

# ---- 边编排 ----
builder.set_entry_point("extract_inputs")

# 文本提取+知识库存入 → 编号抽取（先抽出报告编号，作为 LIMS 查询条件）
builder.add_edge("extract_inputs", "number_extract")

# 编号抽取完成 → 三路并行：LIMS参考数据（用报告编号查询）/ 标准抽取 / 封面抽取
builder.add_edge("number_extract", "lims_reference_fetch")
builder.add_edge("number_extract", "standard_extract")
builder.add_edge("number_extract", "cover_extract")
# 三路全部完成 → 汇聚到结构化抽取汇总节点
builder.add_edge(["lims_reference_fetch", "standard_extract", "cover_extract"], "structured_extract")

# 结构化汇总 → 委托单/原始记录抽取（依赖 report_id）与 编码规则获取（依赖工作流入参领域名称lyName）并行
builder.add_edge("structured_extract", "aux_structured_extract")
builder.add_edge("structured_extract", "coding_rule_fetch")

# 委托单/原始记录抽取 + 编码规则获取 全部完成 → 统一数据库入库
builder.add_edge(["aux_structured_extract", "coding_rule_fetch"], "db_store")

# 三类资料全部入库完成 → 进入四类审核：各分类下子维度并行，再汇聚到分类分组节点
# 基础信息审核（封面/格式/错别字逻辑/关键信息）
builder.add_edge("db_store", "cover_audit")
builder.add_edge("db_store", "format_audit")
builder.add_edge("db_store", "typo_logic_audit")
builder.add_edge("db_store", "keyinfo_audit")
builder.add_edge(["cover_audit", "format_audit", "typo_logic_audit", "keyinfo_audit"], "basic_group")
# 多源数据审核（完整性/委托单一致/原始记录一致/日期逻辑）
builder.add_edge("db_store", "completeness_audit")
builder.add_edge("db_store", "entrust_consistency")
builder.add_edge("db_store", "record_crosscheck")
builder.add_edge("db_store", "date_logic_audit")
builder.add_edge(["completeness_audit", "entrust_consistency", "record_crosscheck", "date_logic_audit"], "multi_group")
# 合规性审核（仪器/标准/编码）：三子维度从 db_store 并行分叉
builder.add_edge("db_store", "instrument_audit")
builder.add_edge("db_store", "standard_audit")
builder.add_edge("db_store", "coding_audit")
builder.add_edge(["instrument_audit", "standard_audit", "coding_audit"], "compliance_group")
# 资质审核（项目与参数资质范围）
builder.add_edge("db_store", "qualification_audit")
builder.add_edge("qualification_audit", "qualification_group")

# 四类审核分组汇聚 → 汇总
builder.add_edge(["basic_group", "multi_group", "compliance_group", "qualification_group"], "summary")
builder.add_edge("summary", "report_webview")
builder.add_edge("report_webview", END)

main_graph = builder.compile()