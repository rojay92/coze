"""审核报告工作流 - 主图编排

流程：输入文件（报告可拆成多份按上传顺序拼接） → 源数据提取 →【并列】报告侧(报告数据提取 → 报告编号抽取 ∥ 报告基础数据抽取 ∥ 报告封面抽取)、原始记录侧(原始记录数据提取 → 原始记录基础数据抽取/实验数据抽取 两并列) 与 委托单侧(委托单数据提取 → 委托单基础数据抽取) → 三侧汇聚 → 四类审核分组(基础信息/多源数据/合规性/资质，13个子维度审核节点全部在主画布可见) → 汇总（报告编号多值不再中断流程，按首个编号继续审核并在汇总中提示人工确认；分册分页连续性仅记录不阻断）→ 结束
（原「审核结果网页展示」节点已移除，summary 产出扁平审核结论，output_group 收拢为 rptReview/originReview/entrustReview 三组后作为工作流终节点。）
"""
from langgraph.graph import StateGraph, END
from graphs.state import (
    GlobalState,
    GraphInput,
    GraphOutput,
    InputValidateOutput,
)
from graphs.nodes.param_normalize_node import param_normalize_node
from graphs.nodes.input_validate_node import input_validate_node
from graphs.nodes.stage_source_split_node import stage_source_split_node
from graphs.nodes.input_extract_node import extract_inputs_node
from graphs.nodes.number_extract_node import number_extract_node
from graphs.nodes.structured_extract_node import structured_extract_node
from graphs.nodes.cover_extract_node import cover_extract_node
from graphs.nodes.origin_input_extract_node import origin_input_extract_node
from graphs.nodes.aux_structured_extract_node import aux_structured_extract_node
from graphs.nodes.record_origin_no_extract_node import record_origin_no_extract_node
from graphs.nodes.record_extract_group_node import record_extract_group_node
from graphs.nodes.report_extract_group_node import report_extract_group_node
from graphs.nodes.entrust_extract_node import entrust_extract_node
from graphs.nodes.entrust_basic_extract_node import entrust_basic_extract_node
from graphs.nodes.validity_filter_node import validity_filter_node
from graphs.nodes.validity_shortcut_node import validity_shortcut_node
# 基础信息审核分组
from graphs.nodes.cover_audit_node import cover_audit_node
from graphs.nodes.cover_lims_fetch_node import cover_lims_fetch_node
from graphs.nodes.format_audit_node import format_audit_node
from graphs.nodes.origin_format_audit_node import origin_format_audit_node
from graphs.nodes.context_audit_node import context_audit_node
# 长文档分片审核链路（切片 -> 分片扫描循环子图 -> 问题融合裁决）
from graphs.nodes.doc_slice_node import doc_slice_node
from graphs.nodes.chunk_scan_node import chunk_scan_node
from graphs.nodes.issue_reduce_node import issue_reduce_node
from graphs.nodes.stage_basic_split_node import stage_basic_split_node
from graphs.nodes.stage_origin_basic_sync_node import stage_origin_basic_sync_node
from graphs.nodes.stage_rpt_cover_sync_node import stage_rpt_cover_sync_node
from graphs.nodes.stage_multi_entrust_sync_node import stage_multi_entrust_sync_node
from graphs.nodes.rpt_data_audit_node import rpt_data_audit_node
from graphs.nodes.join_rpt_basic_node import join_rpt_basic_node
# 多源数据审核分组
from graphs.nodes.rpt_date_logic_audit_node import rpt_date_logic_audit_node
from graphs.nodes.origin_date_logic_audit_node import origin_date_logic_audit_node
from graphs.nodes.entrust_consistency_node import entrust_consistency_node
from graphs.nodes.record_crosscheck_node import record_crosscheck_node
from graphs.nodes.stage_multi_split_node import stage_multi_split_node
# 合规性审核分组
from graphs.nodes.rpt_instrument_assemble_node import rpt_instrument_assemble_node
from graphs.nodes.rpt_instrument_audit_node import rpt_instrument_audit_node
from graphs.nodes.standard_audit_node import standard_audit_node
from graphs.nodes.rpt_standard_audit_node import rpt_standard_audit_node
from graphs.nodes.coding_rule_fetch_node import coding_rule_fetch_node
from graphs.nodes.coding_audit_node import coding_audit_node
from graphs.nodes.lims_fetch_instrument_node import lims_fetch_instrument_node
from graphs.nodes.lims_fetch_standard_node import lims_fetch_standard_node
from graphs.nodes.stage_compliance_split_node import stage_compliance_split_node
# 资质审核分组
from graphs.nodes.qualification_audit_node import qualification_audit_node
from graphs.nodes.qualif_scope_fetch_node import qualif_scope_fetch_node
from graphs.nodes.report_seal_fetch_node import report_seal_fetch_node
from graphs.nodes.stage_qualification_link_node import stage_qualification_link_node
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.nodes.output_group_node import output_group_node
from graphs.nodes.evidence_guard_node import evidence_guard_node
# 分组汇聚透传节点（保证 summary 只执行一次）
from graphs.nodes.join_basic_node import join_basic_node
from graphs.nodes.join_multi_node import join_multi_node
from graphs.nodes.join_compliance_node import join_compliance_node


def route_after_input_validate(state: InputValidateOutput) -> str:
    """
    title: 入参校验结果分流
    desc: 若 inputValid 为 True（必填项齐全），则继续进入报告数据提取节点；否则直接结束工作流，不再执行后续审核节点。
    """
    if state.inputValid:
        return "校验通过"
    return "校验失败"


# 创建状态图，指定工作流出入参结构
builder = StateGraph(GlobalState, input_schema=GraphInput, output_schema=GraphOutput)

# ---- 阶段一：入参预处理（入口）→ 入参校验 → 源数据提取（扇出）→ 两侧并列 ----
builder.add_node("param_normalize", param_normalize_node)  # 入参预处理：testName 中的中划线 `-` 替换为 `/` 后同名回写全局
builder.add_node("input_validate", input_validate_node)  # 入参校验（菱形 condition 节点）：校验必填项
builder.add_node("stage_source_split", stage_source_split_node)  # 源数据提取：扇出报告侧（报告数据提取）与原始记录侧（原始记录数据提取）
builder.add_node("extract_inputs", extract_inputs_node)  # 报告数据提取（报告侧入口，位于源数据提取下游）
builder.add_node("origin_input_extract", origin_input_extract_node)  # 原始记录数据提取（原始记录侧入口，与报告数据提取并列）

# ---- 阶段二：报告侧基础数据/封面抽取（编号抽取后串行进入基础数据抽取） ----
builder.add_node("structured_extract", structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/structured_extract_llm_cfg.json"})  # 报告→基础信息+检测依据标准+汇总（并写入 report_records）

# ---- 阶段三：报告编号抽取（报告数据提取下游，与封面抽取并列；编号多值不再分流） ----
builder.add_node("number_extract", number_extract_node, metadata={"type": "agent", "llm_cfg": "config/number_extract_llm_cfg.json"})
builder.add_node("cover_extract", cover_extract_node, metadata={"type": "agent", "llm_cfg": "config/cover_extract_llm_cfg.json"})  # 报告→封面抽取（与编号抽取/基础数据抽取三并列，均在报告数据提取下游）
builder.add_node("aux_structured_extract", aux_structured_extract_node, metadata={"type": "agent", "llm_cfg": "config/aux_structured_extract_llm_cfg.json"})  # 原始记录→基础数据抽取（一次调用，正则先验注入，同时产出仪器清单；与实验数据并列，位于最左）
# 原始记录抽取并行两兄弟：基础数据抽取（同时产出仪器清单） / 实验数据
builder.add_node("record_origin_no_extract", record_origin_no_extract_node, metadata={"type": "agent", "llm_cfg": "config/record_origin_no_extract_llm_cfg.json"})  # 原始记录→原始记录编号
builder.add_node("report_extract_group", report_extract_group_node)  # 报告侧三分支汇聚（编号权威回填 + 封面回填）
builder.add_node("record_extract_group", record_extract_group_node)  # 原始记录侧两并列分支汇聚（透传）

# ---- 阶段四：委托单获取（LIMS type=5，按报告编号结构化返回） ----
builder.add_node("entrust_extract", entrust_extract_node)  # 委托单数据提取：委托单文件 → 委托单全文文本（与报告侧/原始记录侧并列，起点同为源数据提取）
builder.add_node(
    "entrust_basic_extract",
    entrust_basic_extract_node,
    metadata={"type": "agent", "llm_cfg": "config/entrust_basic_extract_llm_cfg.json"},
)  # 委托单基础数据抽取：大模型从委托单全文抽取 24 个标准字段 → entrustData + InvalidEntrust
builder.add_node("validity_filter", validity_filter_node)  # 依据 InvalidRpt / InvalidOrigin 清空不参与审核的输入并剔除无效原始记录文件
builder.add_node("validity_shortcut", validity_shortcut_node)  # 依据两个有效性标记统一收口审核结论（不在范围内的维度改写为空结论，格式不变）

# ---- 阶段五：四类审核分组（11 个子维度审核 + 4 个分组汇聚节点，全部在主画布可见） ----
# 基础信息审核分组
builder.add_node("cover_lims_fetch", cover_lims_fetch_node)
builder.add_node("rpt_cover_audit", cover_audit_node)
builder.add_node("origin_format_audit", origin_format_audit_node, metadata={"type": "agent", "llm_cfg": "config/origin_format_audit_llm_cfg.json"})
builder.add_node("rpt_format_audit", format_audit_node, metadata={"type": "agent", "llm_cfg": "config/format_audit_llm_cfg.json"})
builder.add_node("rpt_context_audit", context_audit_node, metadata={"type": "agent", "llm_cfg": "config/context_audit_llm_cfg.json"})
# 长文档分片审核链路：全文只切一次、只入模一遍，供格式/一致性两个审核节点复用
builder.add_node("doc_slice", doc_slice_node)
builder.add_node("chunk_scan", chunk_scan_node, metadata={"type": "looparray", "llm_cfg": "config/chunk_scan_llm_cfg.json", "prescreen_llm_cfg": "config/chunk_prescreen_llm_cfg.json"})
builder.add_node("issue_reduce", issue_reduce_node)
builder.add_node("stage_basic_split", stage_basic_split_node)
# 多源数据审核分组
builder.add_node("rpt_date_logic_audit", rpt_date_logic_audit_node)  # 报告日期逻辑审核（原「日期逻辑审核」改名，位于报告结果一致性审核之前）
builder.add_node("origin_date_logic_audit", origin_date_logic_audit_node)  # 原始记录日期逻辑审核（逐份审核原始记录自身日期链）
builder.add_node("entrust_consistency", entrust_consistency_node)
builder.add_node(
    "record_crosscheck",
    record_crosscheck_node,
    metadata={"type": "agent", "llm_cfg": "config/record_crosscheck_env_llm_cfg.json"},
)
builder.add_node("stage_multi_split", stage_multi_split_node)
# 合规性审核分组
builder.add_node("coding_rule_fetch", coding_rule_fetch_node)
builder.add_node("coding_audit", coding_audit_node, metadata={"type": "agent", "llm_cfg": "config/coding_audit_llm_cfg.json"})
builder.add_node("lims_fetch_instrument", lims_fetch_instrument_node)
builder.add_node("rpt_instrument_assemble", rpt_instrument_assemble_node)
builder.add_node("rpt_instrument_audit", rpt_instrument_audit_node)
builder.add_node("lims_fetch_standard", lims_fetch_standard_node)
builder.add_node("standard_audit", standard_audit_node)
builder.add_node("rpt_standard_audit", rpt_standard_audit_node)
builder.add_node("stage_compliance_split", stage_compliance_split_node)
# 资质审核分组
builder.add_node("report_seal_fetch", report_seal_fetch_node)
builder.add_node("qualif_scope_fetch", qualif_scope_fetch_node)
builder.add_node("qualification_audit", qualification_audit_node)
builder.add_node("stage_qualification_link", stage_qualification_link_node)

# ---- 阶段六：分组汇聚 + 汇总 ----
builder.add_node("stage_origin_basic_sync", stage_origin_basic_sync_node)
builder.add_node("stage_rpt_cover_sync", stage_rpt_cover_sync_node)
builder.add_node("stage_multi_entrust_sync", stage_multi_entrust_sync_node)
builder.add_node(
    "rpt_data_audit",
    rpt_data_audit_node,
    metadata={"type": "agent", "llm_cfg": "config/rpt_data_audit_llm_cfg.json"},
)  # 报告结果一致性审核（报告结果 vs 原始记录结果 / 重新计算结果），输出 rptDataAudit
builder.add_node("join_rpt_basic", join_rpt_basic_node)
builder.add_node("join_basic", join_basic_node)
builder.add_node("join_multi", join_multi_node)
builder.add_node("join_compliance", join_compliance_node)
builder.add_node("evidence_guard", evidence_guard_node)  # 证据复核（结论-依据一致性校验，不改动各审核节点实现）
builder.add_node("summary", summary_audit_node)
builder.add_node("output_group", output_group_node)  # 输出分组：扁平审核结果 → rptReview/originReview/entrustReview

# ---- 边编排 ----
builder.set_entry_point("param_normalize")
# 入参预处理：testName 中划线替换为斜杠后返回（同名覆盖全局 testName），再进入入参校验
builder.add_edge("param_normalize", "input_validate")
# 入参校验：通过后进入源数据提取，失败后直接结束
builder.add_conditional_edges(
    source="input_validate",
    path=route_after_input_validate,
    path_map={
        "校验通过": "stage_source_split",
        "校验失败": END,
    },
)

# ---- 源数据提取 → 报告侧（报告数据提取）与原始记录侧（原始记录数据提取）两路并列 ----
builder.add_edge("stage_source_split", "extract_inputs")
builder.add_edge("stage_source_split", "origin_input_extract")
# 委托单侧：源数据提取 → 委托单数据提取（委托单文件解析为全文）→ 委托单基础数据抽取（大模型抽字段）
builder.add_edge("stage_source_split", "entrust_extract")
builder.add_edge("entrust_extract", "entrust_basic_extract")
# 报告侧：报告数据提取 → 报告编号抽取（串行，编号为基础数据抽取的必要入参）与报告封面抽取并列
# 报告侧三条分支并行：编号抽取 / 基础数据抽取 / 封面抽取（编号不参与基础数据抽取的 LLM 入参，仅用于编号回填，故可并行）
builder.add_edge("extract_inputs", "number_extract")
builder.add_edge("extract_inputs", "structured_extract")
builder.add_edge("extract_inputs", "cover_extract")
# 原始记录侧：原始记录数据提取 → （原始记录基础数据抽取（同时产出仪器清单） / 实验数据抽取 两并列）
builder.add_edge("origin_input_extract", "aux_structured_extract")
builder.add_edge("origin_input_extract", "record_origin_no_extract")
builder.add_edge(["aux_structured_extract", "record_origin_no_extract"], "record_extract_group")
# 报告侧两条并行分支（基础数据抽取/封面抽取）必须用一条汇聚边收拢，避免同父并行节点写冲突
# 汇聚必须等待编号抽取完成：编号权威值在汇聚节点回填，缺此入边会取到空编号
builder.add_edge(["number_extract", "structured_extract", "cover_extract"], "report_extract_group")
# 三侧（报告侧 / 原始记录侧 / 委托单侧）汇聚后进入有效性过滤。必须写成**一条**三入边的汇聚边：
# 多入边是「逐触发」，拆成多条时只要各侧落在不同超级步，validity_filter 就会被执行多次
# 分册分页连续性只记录到 reportPartsStatus，不阻断流程（缺页/漏传由页码类审核给出结论）
builder.add_edge(
    ["report_extract_group", "record_extract_group", "entrust_basic_extract"],
    "validity_filter",
)

# 封面取数已后置到「报告基础信息审核」之后（见下方 doc_slice → cover_lims_fetch），
# 使其与正文审核链路重叠，不再阻塞四类审核分组的启动
# 四类审核分组（透传节点）→ 子维度审核分支，由三侧抽取汇聚完成后触发
builder.add_edge("validity_filter", "stage_basic_split")
builder.add_edge("validity_filter", "stage_multi_split")
builder.add_edge("validity_filter", "stage_compliance_split")
builder.add_edge("validity_filter", "stage_qualification_link")

# 基础信息审核分组：stage_basic_split 分发到原始记录侧 / 报告侧两条分支
builder.add_edge("stage_basic_split", "origin_format_audit")
builder.add_edge("stage_basic_split", "doc_slice")
# 原始记录侧：原始记录内容格式审核 → 原始记录分组汇聚
builder.add_edge("origin_format_audit", "stage_origin_basic_sync")
# 报告侧：文档切片 → 报告封面/文档内容格式/上下文一致性审核 → 报告分组汇聚
# 封面取数后置（V2）：文档切片之后、报告封面内容审核之前
# 挂在「文档切片」之后，使其与耗时的「分片扫描」落在同一超级步内并行执行（LangGraph 按超级步同步，
# 若挂在 stage_basic_split 之后，会与耗时极短的 doc_slice 同批，下游 chunk_scan 仍需等它结束，收益被屏障吃掉）
# 该位置仍晚于委托单获取，串行语义不变
builder.add_edge("doc_slice", "cover_lims_fetch")
builder.add_edge("cover_lims_fetch", "rpt_cover_audit")
builder.add_edge("doc_slice", "chunk_scan")
builder.add_edge("chunk_scan", "issue_reduce")
# 格式审核与上下文一致性审核都以 issue_reduce 的问题清单为输入，彼此不消费对方结果：
# 并行执行可省掉一次串行的整篇大模型调用（两者输入均为全文，耗时最长），分组汇聚节点统一等待三路
builder.add_edge("issue_reduce", "rpt_format_audit")
builder.add_edge("issue_reduce", "rpt_context_audit")
# 三路并入 join_rpt_basic 必须写成**一条**同深度 list 边：
# 1) LangGraph 的多入边是「逐触发」而非「等全部」，拆成两条边时先完成的短分支会先触发一次汇聚，
#    形成「格式/上下文尚未写入」的半成品合并，随后再触发一次（节点被执行 2 次）；
# 2) 平台校验器要求「同一 fork 的兄弟分支只能由一条 list 边收拢」，封面分支不能并入 format/context 的 list，
#    只能单独连边；因此封面分支先经 stage_rpt_cover_sync 补齐一个超级步，使两条边在同一超级步触发
#    （触发同批 → 汇聚节点只执行一次）
builder.add_edge("rpt_cover_audit", "stage_rpt_cover_sync")
builder.add_edge(["rpt_format_audit", "rpt_context_audit"], "join_rpt_basic")
builder.add_edge("stage_rpt_cover_sync", "join_rpt_basic")
builder.add_edge(["stage_origin_basic_sync", "join_rpt_basic"], "join_basic")

# 多源数据审核分组：stage_multi_split →（原始记录日期链 / 委托单基础信息一致性审核链 / 仪器+标准一致性链 / 报告结果+报告日期链 四支并列）
builder.add_edge("stage_multi_split", "origin_date_logic_audit")
builder.add_edge("stage_multi_split", "entrust_consistency")
builder.add_edge("stage_multi_split", "rpt_instrument_audit")
# 分支 1：原始记录日期逻辑审核（逐份审核原始记录自身日期链）→ 温湿度逻辑审核（环境条件属原始记录核查范畴）
builder.add_edge("origin_date_logic_audit", "record_crosscheck")
# 分支 3：仪器一致性 → 标准一致性（两者入参均只有 reportData + originRecordData，
# 不依赖 record_crosscheck / lims_fetch_instrument 的输出），保持自成一支
builder.add_edge("rpt_instrument_audit", "rpt_standard_audit")
# 分支 2：委托单基础信息一致性审核 → 委托单样品信息一致性审核（样品信息 10 字段三方比对，同时作为分支末尾节点）。
# 平台校验器要求「汇聚目标只能由一条 list 边收拢，且 list 内不能同时混入分组的直接子节点与更深层节点」
builder.add_edge("entrust_consistency", "stage_multi_entrust_sync")
# 分支 4：报告日期逻辑审核 → 报告结果一致性审核（串行仅为语义归位，两节点无数据依赖）；
# 报告结果一致性审核不需要末端透传，由它作为该分支末端汇聚
builder.add_edge("stage_multi_split", "rpt_date_logic_audit")
builder.add_edge("rpt_date_logic_audit", "rpt_data_audit")

# 合规性审核分组：stage_compliance_split → 3 条并行分支（编码 2 节点 / 仪器 2 节点：报告仪器数据组装→LIMS 取数 / 标准 2 节点：报告标准数据组装→LIMS 台账取数）
builder.add_edge("stage_compliance_split", "coding_rule_fetch")
builder.add_edge("coding_rule_fetch", "coding_audit")
builder.add_edge("stage_compliance_split", "rpt_instrument_assemble")
builder.add_edge("rpt_instrument_assemble", "lims_fetch_instrument")
builder.add_edge("stage_compliance_split", "standard_audit")
builder.add_edge("standard_audit", "lims_fetch_standard")

# 资质审核分组：stage_qualification_link → 报告印章获取(LIMS) → 资质范围获取 → 资质范围审核
builder.add_edge("stage_qualification_link", "report_seal_fetch")
builder.add_edge("report_seal_fetch", "qualif_scope_fetch")
builder.add_edge("qualif_scope_fetch", "qualification_audit")

# 11 个子维度审核结果：先按分组汇聚到各组收集器（透传，仅等待）
# 多源分组：四条分支末尾（报告结果一致性审核 / 温湿度逻辑审核 / 委托单样品信息一致性审核 / 标准一致性）放进同一条 list 边收拢
builder.add_edge(
    ["rpt_data_audit", "record_crosscheck", "stage_multi_entrust_sync", "rpt_standard_audit"],
    "join_multi",
)
# 合规性分组：三条分支末尾收拢（code/仪器台账取数/标准有效性，均非 stage_compliance_split 的直接子节点）
builder.add_edge(["coding_audit", "lims_fetch_instrument", "lims_fetch_standard"], "join_compliance")
# 资质分组为单链（末尾即 qualification_audit），直接作为汇聚边入参，无需额外透传占位节点
# 3 个分组收集器 + 资质分支末尾单次汇聚 → 证据复核 → 汇总（保证 summary 只执行一次）
builder.add_edge(["join_basic", "join_multi", "join_compliance", "qualification_audit"], "validity_shortcut")
builder.add_edge("validity_shortcut", "evidence_guard")
builder.add_edge("evidence_guard", "summary")
# 汇总为工作流最后一个节点（审核结果网页展示节点已移除）
builder.add_edge("summary", "output_group")
builder.add_edge("output_group", END)

main_graph = builder.compile()
