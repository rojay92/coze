## 项目概述
- **名称**: 检测报告智能审核工作流
- **功能**: 输入领域名称（lyName，必填）、是否含封面（hasCover，必填）、检测报告文件（reportfiles，必填）、检测/试验名称（testName，可空）、原始记录文件数组（orginfiles，可空/多份）；`input_validate` 节点校验必填项（reportfiles/lyName/hasCover 任一缺失即写入 inputError 并终止，不进入审核），通过后由 `source_data_extract` 作为统一入口并行分出「报告数据提取」与「原始记录数据提取」两条并列分支；两类资料统一存入知识库并抽取结构化数据到数据库（委托单数据由 entrust_fetch 从 LIMS 获取）；资料处理完后再统一进入四类审核（基础信息、多源数据、合规性、资质），生成最终审核结论。

### 节点清单
| 节点名 | 文件位置 | 类型 | 功能描述 | 分支逻辑 | 配置文件 |
|-------|---------|------|---------|---------|---------|
| input_validate | `nodes/input_validate_node.py` | condition | **入参校验**：校验必填项 reportfiles（File.url 非空）、lyName（去空格非空）、hasCover（去空格非空）；缺失项汇总为 `inputError` 并置 `inputValid=False`；校验失败则后续节点不执行 | inputValid==True→source_data_extract；False→END | - |
| source_data_extract | `nodes/source_data_extract_node.py` | task | **源数据提取**：统一入口正方形 task 透传节点，将「报告数据提取」与「原始记录数据提取」作为两条并列分支并行启动 | - | - |
| extract_inputs | `nodes/input_extract_node.py` | task | **报告数据提取**：仅处理报告文件（reportfiles），做健壮全文提取（文本层/多模态OCR/扫描版PDF逐页OCR兜底）并存入知识库，产出 `reportText`/`reportLibrary`，同时生成报告侧关联键 `reportId`（按报告文本 md5 生成，跨进程稳定）。与 `origin_input_extract` 从 `source_data_extract` 并行分出 | - | - |
| number_extract | `nodes/number_extract_node.py` | agent | 编号抽取：从报告原文提取报告编号/委托编号/任务编号/样品编号四类编号，分别输出统一变量 `reportNo`/`entrustNo`/`taskNo`/`sampleNo`（各取首个非空值），并打包为 `reportNoData` 对象；供后续所有节点使用 | - | `config/number_extract_llm_cfg.json` |
| structured_extract | `nodes/structured_extract_node.py` | agent | 报告基础数据抽取：按"已解析文本 > 知识库"获取报告原文，**一次大模型调用**完成①基础信息抽取②检测依据标准抽取（`detectionStandards`）（封面抽取已拆分为独立节点 `cover_extract`，本节点不抽封面、不输出 `coverData`）；将提示词英文输出字段归一化为英文驼峰字段（engName/testUnit/testDate/archivesName/equipment/testUsers/detectionStandards 等），汇总编号抽取节点产出的四类编号统一变量（`reportNo`/`entrustNo`/`taskNo`/`sampleNo`），优先复用 number_extract 产出的 `reportId`（缺省时兜底生成）；**并将报告结构化数据写入 report_records 表**（失败时记录警告并继续，不阻断后续审核）；报告编号优先使用统一变量 `reportNo` | - | `config/structured_extract_llm_cfg.json` |
| origin_input_extract | `nodes/origin_input_extract_node.py` | task | **原始记录数据提取**：仅处理原始记录文件数组（orginfiles），逐份健壮全文提取并存入知识库，产出 `originTexts`/`originLibrary`；与 `extract_inputs` 从 `source_data_extract` 并行分出 | - | - |
| cover_extract | `nodes/cover_extract_node.py` | agent | 报告封面抽取（与编号抽取并列）：**仅当入参 `hasCover` 等于 true 时才执行封面抽取**，`hasCover=false`（或空/其他非 true 取值）直接跳过、不调用大模型并返回 `coverStatus=no_cover`；执行时取报告首页开头片段（约 3000 字）**一次大模型调用**判断是否为检测报告封面并抽取封面字段（`reportNo`/`engName`/`entrustUnit`/`sampleName`/`sampleNo`/`specification`/`manufacturer`/`entrustDate`/`testDate`/`archivesName`/`issueDate`/`testUnit`/`testCategory`），输出 `coverData`（含 `isCover`）+ `coverStatus`（ok/no_cover/skipped/error）；空文本/异常均降级不阻断 | - | `config/cover_extract_llm_cfg.json` |
| report_extract_group | `nodes/report_extract_group_node.py` | task | 报告侧（基础数据抽取/编号抽取/封面抽取）汇聚节点：把同一父节点的三条并行分支用一条汇聚边收拢，并把封面抽取结果中报告侧**为空**的基础字段回填到 `reportData`（`reportNo`/`engName`/`entrustUnit`/`sampleName`/`sampleNo`/`entrustDate`/`testDate`/`archivesName`/`issueDate`/`testUnit`/`testCategory`，不覆盖已有值），同时输出 `reportData`/`coverData`/`ok`；封面缺失或失败时原样透传。**输入变量为画布展示显式声明，仅保留 9 个报告侧核心字段（lyName/hasCover/testName/reportfiles/checkDate/reportText/reportId/reportNo/reportData），其余原始记录侧/LIMS/入参校验/入库/委托单/审核结果类变量已全部剔除** | - | - |
| record_extract_group | `nodes/record_extract_group_node.py` | task | **原始记录侧抽取汇聚**：原始记录侧三个并列细项抽取（基础数据/仪器清单/实验数据）之后的汇聚节点。输入 `originBaseData` + `equipmentList`，负责：①从 `originBaseData.testDate` 映射 `checkDate`（YYYY-MM-DD）供仪器获取(LIMS)使用；②**将 `equipmentList` 合并到 `originBaseData.equipment` 去重后统一转出为 `originRecordData`**（下游一致性/日期/仪器审核统一读该键）。作用是把**同一父节点**的并行子节点用一条汇聚边收拢（平台校验器硬性要求），同时解决并行时序导致的合并失效问题 | - | - |
| aux_structured_extract | `nodes/aux_structured_extract_node.py` | agent | 【原始记录基础数据抽取】与仪器清单/实验数据并列（位于最左）| 按"已解析文本 > 知识库"获取原始记录原文，抽取结构化数据（提示词输出键 `originRecordData`，节点读取后**写入全局键 `originBaseData`**，并以 reportId 关联；`originRecordData` 由汇聚节点 `record_extract_group` 统一转出）；原始记录文本为空时直接返回空对象，不调用 LLM，避免幻觉数据污染 | - | `config/aux_structured_extract_llm_cfg.json` |
| entrust_fetch | `nodes/entrust_fetch_node.py` | task | 委托单获取（LIMS type=10）：用统一变量 `reportNo` 调用 LIMS 接口获取委托单**结构化数据**，将 LIMS 中文 key 映射为英文驼峰（projectName/testUnit/constructionUnits/archivesName/detectionStandards/entrustNo/entrustDate/testParams），输出 `entrustData`，并由结构化数据拼装 `entrustTexts`（委托单文本，供完整性/一致性审核判断是否存在）；LIMS 未返回时优雅降级为空。位于两侧抽取汇聚之后、四类分组之前 | - | - |
| equipment_extract | `nodes/equipment_extract_node.py` | agent | 原始记录仪器清单抽取：**正则优先（零 token）**，按"主要仪器设备名称及编号"锚点与"仪器编号"单元格抓取名称/编号对；正则命中不足 3 台时才启用大模型兜底（仅传入"仪器/设备"关键词附近片段，≤12000 字符）识别非常规格式；输出 `equipmentCodes` 与 `equipmentList`。**输入仅 `originTexts`（已删除 `originBaseData`）；不再在节点内合并上游已抽取 equipment（避免与 aux_structured_extract 并行时读取同一全局键的时序问题），合并去重下沉到 `record_extract_group` 汇聚节点执行** | - | `config/equipment_extract_llm_cfg.json` |
| record_origin_no_extract | `nodes/record_origin_no_extract_node.py` | agent | 原始记录**编号**抽取（与 equipment_extract 并行）：从原始记录全文抽取原始记录编号/报告编号/委托编号/任务编号/样品编号五类编号，输出 `originNo`（取首个非空原始记录编号）与 `originNoData` 对象（五类编号汇总），禁止编造；原文为空时不调 LLM | - | `config/record_origin_no_extract_llm_cfg.json` |
| cover_lims_fetch | `nodes/cover_lims_fetch_node.py` | task | 节点入参 `reportCode`（提取到的报告编号，由 `reportNo` 在节点内映射：全角转半角/去噪前缀/去空白，`reportCode` 为空时回退 `reportNo`），以 `{"reportCode": 值}` 调用资源库工作流 `dzm_lims_http_request_verify`（type=3）获取 LIMS 封面并字段化，输出 `limsCoverData`/`coverLimsStatus`（ok/empty/error），失败重试 1 次且不阻断 | - | - |
| cover_audit | `nodes/cover_audit_node.py` | agent | 按"已解析文本 > 知识库"获取报告原文；先用代码做 9 个封面字段级比对（`fieldDiff`），再交大模型出结论；输出 `rptCoverAudit`（JSON 字符串：`status` + `comparisons[field,cover,system,matched]`，空值用 fieldDiff 回填、matched 归一为 一致/不一致/待确认、非法 JSON 用 fieldDiff 兜底）；LIMS 非 ok / 无报告文本输出 `待确认` + `未执行：原因`，报告无封面输出 `待确认` + `无封面` | - | `config/cover_audit_llm_cfg.json` |
| format_audit | `nodes/format_audit_node.py` | agent | 按"已解析文本 > 知识库"获取报告原文，审核文档内容格式（封面关键字段完整性/页眉页脚/页码/章节/序号/格式）**及错别字、语句通顺性、前后一致性等语言文字与逻辑问题**（原 typo_logic_audit 已并入本节点）；输出 `rptContexAudit`（JSON 字符串：`non_compliant_items[{aNo,field,match,summary,type}]` + `status`），type 缺失时按关键词兜底推导 | - | `config/format_audit_llm_cfg.json` |
| context_audit | `nodes/context_audit_node.py` | agent | 上下文一致性审核（替代原关键信息一致性审核）：大模型核查 `reportData` 中各关键字段（编号/单位/名称/日期/数值等）在 `reportText` 全文重复出现时取值是否一致；输出 `contextResult`（dict：`passed/issues/suggestions/status/items`）；报告全文为空→`待确认`，无关键数据→`通过` | - | `config/context_audit_llm_cfg.json` |
| completeness_audit | `nodes/completeness_audit_node.py` | task | 文件完整性审核（委托单/原始记录是否缺失） | - | - |
| entrust_consistency | `nodes/entrust_consistency_node.py` | task | 委托单一致性审核（工程/机构/参建/检测项目/检测依据双向比对），无委托单文本、或委托单结构化数据(`entrustData`)未抽取时跳过（避免把单侧缺失误判为不一致） | - | - |
| record_crosscheck | `nodes/record_crosscheck_node.py` | task | 原始记录一致性审核（人员/标准/仪器/日期/工程名称），无原始记录且结构化数据为空时跳过 | - | - |
| date_logic_audit | `nodes/date_logic_audit_node.py` | task | 日期逻辑审核（委托/检测/原始记录/报告出具日期先后逻辑） | - | - |
| lims_fetch_instrument | `nodes/lims_fetch_instrument_node.py` | task | 仪器获取(LIMS)：入参为 `{checkDate, equipmentCodes}`（由 aux 节点从原始记录 testDate/仪器编号映射产出），以 `{checkDate, equipmentCodes}`（不含 dataType）调用 LIMS 工作流 **type=1（仪器审核）** 获取仪器设备数据（出参取 `dev` 字段内的 data 列表），输出独立状态键 `limsInstrumentData`，供 instrument_audit 消费（合规性分组并行分支之一） | - | - |
| instrument_audit | `nodes/instrument_audit_node.py` | task | 仪器适配与超期审核（检定有效期vs检测日期），基于 LIMS 仪器数据 `limsInstrumentData`；按 LIMS 英文键 `equipmentCode/equipmentName/measureValidityDate/measureStatus` 匹配（兼容报告侧 `name/no`、原始记录侧 `equipmentName/equipmentNo`），空仪器项跳过，不误报「未备案」 | - | - |
| lims_fetch_standard | `nodes/lims_fetch_standard_node.py` | task | LIMS 标准数据获取：标准规范审核前，用报告编号调用 LIMS 工作流（**type=2**，出参取 `std` 字段内的 data 列表）获取标准规范数据，输出独立状态键 `limsStandardData`，供 standard_audit 消费（合规性分组并行分支之一） | - | - |
| standard_audit | `nodes/standard_audit_node.py` | task | 标准适配及是否废止审核，基于本分支前置获取的 LIMS 标准数据 `limsStandardData` | - | - |
| coding_rule_fetch | `nodes/coding_rule_fetch_node.py` | task | 编码规则获取（双通道）：通道1 按领域名称调用资源库工作流 `dzm_number_rules_search`（workflow_id=7696039798683680819，入参 lyName=领域名称【工作流开始节点输入参数】，出参 output 规则原文），通道2 兜底检索工作区 `coding_rules` 数据集；位于合规性审核分组内、编码规则审核之前（coding_rule_fetch → coding_audit） | - | - |
| coding_audit | `nodes/coding_audit_node.py` | agent | 编码合规审核（LLM Agent）：将编码规则分别与 `reportNoData`（报告侧编号对象）和 `originNoData`（原始记录侧编号对象）交大模型独立审核；每侧按"先比总长度、再逐段比对固定字符与可变字符位数"判断，重复编号只审一次，规则中未含该类编号规则时不审；无规则时两侧均「待确认」，无编号时该侧「通过」；`reportNoData` 审核结果 → `rptNoAudit`，`originNoData` 审核结果 → `NoAudit`（均为 JSON 字符串，仅含不通过项，字段 Summary/match/type/value） | - | `config/coding_audit_llm_cfg.json` |
| qualif_scope_fetch | `nodes/qualif_scope_fetch_node.py` | task | 机构资质范围取数：按 `lyName` 调用资源库工作流 `dzm_qualification_search`（`7698428027038056498`）拉取 qualif_param 资质记录（领域级全量：其余 4 个条件传 `%` 通配），归一化出 领域/项目/参数/标准名/标准编号/级别；失败或空数据降级 `empty`/`error` 不阻断 | - | - |
| qualification_audit | `nodes/qualification_audit_node.py` | task | 资质范围预审（纯代码比对）：领域 → 检测项目 → 检测参数（**资质记录参数为空则跳过该条**）→ CMA/CNAS 级别（按报告**正文标识**判定）→ 标准名称/编号一致性；空数据降级"跳过"，不误报"不通过" | - | - |
| basic_group | `nodes/basic_group_node.py` | task | 「基础信息审核」分组透传节点：不做聚合，仅作为 entrust_fetch 的子节点，向下分发到 3 个子维度（cover_audit/format_audit/context_audit） | - | - |
| multi_group | `nodes/multi_group_node.py` | task | 「多源数据审核」分组透传节点：不做聚合，仅作为 entrust_fetch 的子节点，向下分发到 4 个子维度（completeness_audit/entrust_consistency/record_crosscheck/date_logic_audit） | - | - |
| compliance_group | `nodes/compliance_group_node.py` | task | 「合规性审核」分组透传节点：不做聚合，仅作为 entrust_fetch 的子节点，向下分发到 3 条分支（coding_rule_fetch→coding_audit / lims_fetch_instrument→instrument_audit / lims_fetch_standard→standard_audit） | - | - |
| qualification_group | `nodes/qualification_group_node.py` | task | 「资质审核」分组透传节点：不做聚合，仅作为 entrust_fetch 的子节点，向下分发到资质分支（qualif_scope_fetch → qualification_audit） | - | - |
| basic_collector | `nodes/basic_collector_node.py` | task | 「基础信息审核」分组汇聚透传节点：等待 cover_audit/format_audit/context_audit 完成后汇聚，仅写完成标记 `basicGroupDone`，不加工数据 | - | - |
| multi_collector | `nodes/multi_collector_node.py` | task | 「多源数据审核」分组汇聚透传节点：等待 completeness_audit/entrust_consistency/record_crosscheck/date_logic_audit 完成后汇聚，仅写完成标记 `multiGroupDone` | - | - |
| compliance_collector | `nodes/compliance_collector_node.py` | task | 「合规性审核」分组汇聚透传节点：等待 coding_audit/instrument_audit/standard_audit 完成后汇聚，仅写完成标记 `complianceGroupDone` | - | - |
| qualification_collector | `nodes/qualification_collector_node.py` | task | 「资质审核」分组汇聚透传节点：等待 qualification_audit 完成后汇聚，仅写完成标记 `qualificationGroupDone` | - | - |
| summary_audit | `nodes/summary_audit_node.py` | task | 汇总 11 个子维度审核结果生成 final_report（categories 按四大类组织），并解析 rptContexAudit 派生 contexAudit 与语言类结论 rptJudgAudit/tepAudit | - | - |
| report_webview | `nodes/report_webview_node.py` | task | 将 final_report JSON 渲染为网页应用列表，上传对象存储并返回访问 URL | - | - |

**类型说明**: task(task节点) / agent(大模型) / condition(条件分支) / looparray(列表循环) / loopcond(条件循环)

**注意**：11 个子维度审核节点（cover_audit / format_audit（含错别字与语言逻辑审核） / context_audit / completeness_audit / entrust_consistency / record_crosscheck / date_logic_audit / instrument_audit / standard_audit / coding_audit / qualification_audit）及其前置取数节点（coding_rule_fetch / lims_fetch_instrument / lims_fetch_standard / qualif_scope_fetch / cover_lims_fetch）全部在主图注册，画布上可见；4 个分组节点为透传节点，不做聚合。

### 主图 DAG 结构（graph.py）
【入参校验（菱形）→ 源数据提取（正方形）→ 两侧并行分出】
- input_validate(入参校验，菱形 condition 节点)：校验必填项 reportfiles/lyName/hasCover；通过后 → source_data_extract，失败后 → END
- source_data_extract(源数据提取，正方形 task 透传节点)：将报告数据提取与原始记录数据提取作为两条并列分支并行启动
- 两侧并行分出：
  - 报告侧：extract_inputs(**报告数据提取**，产出 reportText/reportLibrary 与关联键 reportId)
    → 【并行三兄弟】number_extract(编号抽取，产出统一变量 reportNo) ∥ structured_extract(报告基础数据抽取 + **报告入库 report_records**) ∥ cover_extract(报告封面抽取，产出 coverData)
    → report_extract_group(汇聚：封面缺失字段回填 reportData，单条 list 边收拢)
  - 原始记录侧：origin_input_extract(**原始记录数据提取**，产出 originTexts/originLibrary)
    → **并行三兄弟（同层，基础数据在最左）**：aux_structured_extract(原始记录基础数据抽取) ∥ equipment_extract(仪器清单：正则优先+LLM兜底) ∥ record_origin_no_extract(原始记录编号)
    → record_extract_group(透传汇聚，单条 list 边收拢)
→ report_extract_group 与 record_extract_group **同层并列**，分别连边到 entrust_fetch(委托单获取, LIMS type=10 结构化) →

LIMS 封面取数节点（全局前置）：entrust_fetch → cover_lims_fetch → 四类分组

四类审核分组透传节点（每个分组作为 cover_lims_fetch 的直接子节点并行执行）：[basic_group]、[multi_group]、[compliance_group]、[qualification_group] →
各分组向下分发到子维度审核分支：
- basic_group → [cover_audit, format_audit, context_audit]
- multi_group → [completeness_audit, entrust_consistency, record_crosscheck, date_logic_audit]
- compliance_group → [coding_rule_fetch→coding_audit, lims_fetch_instrument→instrument_audit, lims_fetch_standard→standard_audit]
- qualification_group → qualif_scope_fetch → [qualification_audit]
→ 11 个子维度审核结果先按分组汇聚到 4 个透传收集器（basic_collector / multi_collector / compliance_collector / qualification_collector）→ 4 个收集器以单条 list 边单次汇聚 → summary_audit → report_webview(生成网页应用URL) → END
- **统一编号变量**：number_extract 节点从编号抽取结果中取首个非空值，分别输出 `reportNo`（报告编号）/`entrustNo`（委托编号）/`taskNo`（任务编号）/`sampleNo`（样品编号）四个统一变量；需要报告编号的节点（structured_extract / entrust_fetch / cover_lims_fetch）统一使用 `reportNo`，不再各自解析编号明细
- **抽取职责合并（方案B）**：原 `standard_extract`（检测依据标准）节点已合并入 `structured_extract`；封面判断与字段抽取已**再次拆分为独立节点 `cover_extract`**（与 `number_extract` 并列，报告侧三路并行），`structured_extract` SP 已删除封面章节与 `coverData` 输出
- **报告入库前置**：报告入库（report_records 表）已合并入 `structured_extract` 节点，失败时记录警告并继续；原始记录入库节点（`aux_db_store`）已删除（原始记录不再写 `original_record_records` 表）
- **关联键 reportId 归属**：现已改由公共上游 `extract_inputs`（报告数据提取）唯一产出（`RP` + 报告文本 md5 前16位，跨进程稳定），下游**只读不写**——`structured_extract`（入库 `report_id`）与 `aux_structured_extract`（`originRecordData.reportId`）读到同一个值；`number_extract` 不再产出 reportId。**注意：任何与产出节点同层的并行节点都不能再写 reportId，否则触发 `InvalidUpdateError: At key 'reportId'`**
- **并行结构（现状）**：`input_validate`（入参校验，菱形 condition 节点）通过后 → `source_data_extract`（正方形 task 透传节点）同时扇出「报告数据提取」与「原始记录数据提取」两条并列主分支；报告侧再并行「编号抽取 / 基础数据抽取」，原始记录侧并行「基础数据 / 仪器清单 / 实验数据 三并列」
- **并行汇聚硬约束（实测）**：①**同一父节点**下的多个并行子节点必须用**一条**汇聚边 `add_edge([子1, 子2], 汇聚节点)` 收拢，分别 `add_edge(子i, target)` 会被校验器拒绝；②**不同父节点**的分支**不要**混在同一条 list 边里（会被判为“同一父节点多分支”），但它们可以各自独立 `add_edge` 连到同一个目标。当前实现：各侧先用 `report_extract_group` / `record_extract_group` 收拢本侧兄弟，再由两条独立边共同指向 `entrust_fetch`
- **条件边约束（实测）**：同一源节点若要扇出到多个目标，不能复用同一个 path 函数（报 `Branch with name ... already exists`），需为每条条件边定义独立的 path 函数
- 全局前置取数：`{extract_inputs → [number_extract ∥ structured_extract]} ∥ {origin_input_extract → [aux_structured_extract ∥ equipment_extract ∥ record_origin_no_extract]}`，两侧各经 group 透传后汇合于 `entrust_fetch`

- **并行写键归属（报告侧）**：`structured_extract` 只写 `reportData`/`dbStoreResult`；`number_extract` 只写四类编号统一变量与 `reportId`；`cover_extract` 只写 `coverData`/`coverStatus`。三者**同层并行**，严禁同时写同一个全局键（会触发 `InvalidUpdateError`）；封面字段向 `reportData` 的回填**统一在汇聚节点 `report_extract_group` 执行**
- **并行写键归属（原始记录侧）**：`aux_structured_extract` 只写 `originBaseData`；`equipment_extract` 只写 `equipmentCodes`/`equipmentList`；`record_origin_no_extract` 只写 `originNo`/`originNoData`。三者**同层并行**，严禁同时写同一个全局键（会触发 `InvalidUpdateError`）。**`originRecordData` 与 `checkDate` 统一由汇聚节点 `record_extract_group` 写出**（读取 `originBaseData` 后映射/转出），从而保证并行安全且下游读取键稳定。仪器清单的合并比对下沉到 `instrument_audit`（合并报告 `reportData.equipment`、原始记录 `originRecordData.equipment`、清单节点 `equipmentList` 三方来源）
- **原始记录细项抽取设计**：`record_origin_no_extract` 与 `aux_structured_extract` 并行且互不依赖——aux 负责"审核所需的合并视图"（`originRecordData`），编号节点只负责**原始记录编号的专一召回**（独立提示词与 token 预算 800）。两者均基于 `originTexts` 独立抽取；编号结果 `originNo` 已接入 `coding_audit`，与报告编号同规则审核（编码规则中未含该类规则时不审）
- 四类审核分组为**透传节点**：4 个分组节点（basic_group/multi_group/compliance_group/qualification_group）不做聚合，仅作为 entrust_fetch 的子节点向下分发到各自的子维度审核分支；11 个子维度审核节点全部在主图注册，画布上可见
- 合规性审核分组内为**三条等长（各 2 节点）并行分支**：① coding_rule_fetch → coding_audit；② lims_fetch_instrument → instrument_audit；③ lims_fetch_standard → standard_audit；三者汇聚到 summary。**平台 DAG 校验器要求同一汇聚点的并行分支长度一致**，故三条分支必须等长
- LIMS 仪器/标准数据分别由 `lims_fetch_instrument` / `lims_fetch_standard` 在对应审核前获取，输出**独立状态键** `limsInstrumentData` / `limsStandardData`（避免两个并行取数节点写同一状态键触发 LangGraph InvalidUpdateError）
- **委托单获取（LIMS type=10）**：委托单不再由用户上传，改由 `entrust_fetch` 按 `reportNo` 调用 LIMS 接口获取结构化数据，产出 `entrustData`（供 entrust_consistency/record_crosscheck/date_logic/qualification 消费）并拼装 `entrustTexts`（供 completeness/entrust_consistency 判断存在性）；LIMS 未支持 type=10 时返回空并优雅降级（不做用户上传兜底）。位置：aux_structured_extract → entrust_fetch → 四类分组（全局前置，因委托单被多组共享）
- 入口仅 `extract_inputs`；报告/委托单/原始记录的知识库存入在 extract_inputs 内完成，报告数据库入库在 structured_extract 完成；原始记录入库节点已删除，aux_structured_extract 与 entrust_fetch 完成后资料即就绪，之后进入审核阶段

### 工作流输出变量（结束节点，与资源库 Report_Approval2_R 一致）
共 19 个变量：在 18 个对齐 `Report_Approval2_R`（workflow_id=7670355553369931776）的变量（6 个数组 `DevAudit/tepAudit/contexAudit/DataAudit/StdAudit/DateAudit` + 13 个字符串 `rptDevAudit/rptJudgAudit/InvalidOrg/rptContexAudit/rptDataAudit/rptResult/rptStdAudit/rptNoAudit/NoAudit/InvalidRpt/rptDateAudit/rptCoverAudit/inputError`）基础上，额外输出 `reportUrl`（审核结果网页访问URL）。
由 `summary_audit_node.py` 从四类分组 sub_details 生成，映射关系：

| 输出变量 | 来源审核维度 |
|---------|------------|
| rptCoverAudit | 封面内容审核：JSON 字符串 `{"status":"通过/不通过/待确认","comparisons":[{"field","cover","system","matched"}]}`；`matched` 取 一致/不一致/待确认 |
| rptNoAudit | 报告侧编号（报告/委托/任务/样品编号）编码审核：JSON 字符串 `{"details":[{"Summary","match","type","value"}],"status"}`，仅含不通过项；规则缺失/无编号 → `待确认`/`通过` |
| NoAudit | 原始记录编号 `originNo` 编码审核：结构同 `rptNoAudit`；由 coding_audit 按 `type` 分桶输出（原 `List[str]` 已改为 `str`） |
| rptDataAudit / DataAudit | 原始记录一致性审核 + 委托单一致性审核 |
| rptStdAudit / StdAudit | 标准适配及废止审核 |
| rptDateAudit / DateAudit | 日期逻辑审核 |
| rptContexAudit / contexAudit | 文档内容格式审核（含错别字与语言逻辑）：`rptContexAudit` 为 JSON 字符串 `{"non_compliant_items":[{"aNo","field","match","summary","type"}],"status"}`；`contexAudit` 由 `non_compliant_items` 派生为 `field：summary` 列表 |
| rptDevAudit / DevAudit | 仪器适配与超期审核 |
| rptJudgAudit / tepAudit | 由文档内容格式审核中 `type ∈ {错别字, 语句不通, 逻辑矛盾}` 的条目派生（无此类条目 → `通过` / `[]`） |
| InvalidOrg | 检测项目与参数资质范围审核 |
| InvalidRpt | 文件完整性审核 |
| rptResult | 四类审核总结论 + 问题总数 |

注：`reportUrl` 由 report_webview 生成并作为结束节点输出；`finalReport` 与各维度明细仍在 GlobalState 中，不作为结束节点输出。

### 技能使用
- extract_inputs 文本提取兜底（多级降级）：`_extract_text`(文本层)→ 图片则 `_ocr_image`(多模态OCR)；文档类型(PDF/DOCX)则 `_fetch_doc`(FetchClient, fetch-url技能)→ 页面图片 `_ocr_images`(多模态OCR)；无扩展名 URL 直接对原URL多模态识别，保证文本非空可入库
- extract_inputs 统一知识库存入使用知识库技能（KnowledgeClient）：报告/委托单/多份原始记录分别导入 `coze_doc_knowledge` 数据集，输出 reportLibrary/entrustLibrary/originLibrary
- number_extract / structured_extract / cover_extract / aux_structured_extract / equipment_extract（仅正则兜底时调用）/ cover_audit / format_audit（含错别字与语言逻辑） / coding_audit 使用大语言模型技能，模型 `doubao-seed-2-0-pro-260215`
- cover_lims_fetch 调用 Coze 资源库工作流 `dzm_lims_http_request_verify`（workflow_id=7696062975732793398，type=3，input 固定为 `{"reportCode": 提取到的报告编号}`）获取 LIMS 系统封面数据并字段化；`reportCode` 由节点内 `_to_report_code(reportNo)` 映射（全角转半角、去噪前缀、去空白，`reportCode` 入参非空时优先使用）；cover_audit 不再直连工作流，改为"代码字段级比对（fieldDiff）+ 大模型出结论"
- coding_rule_fetch 双通道获取编码规则：通道1 调用资源库编码规则检索工作流 `dzm_number_rules_search`（workflow_id=7696039798683680819，入参 lyName=领域名称【来自工作流开始节点输入参数 lyName】，出参 output=规则原文，常量 `CODING_RULE_WORKFLOW_ID` 定义于 `nodes/coding_rule_fetch_node.py`）；通道2 兜底检索工作区 `coding_rules` 数据集（KnowledgeClient）；lyName 为空时跳过通道1（其入参必填）；获取结果与失败原因记录在 coding_rule_status，编码审核跳过时透出具体原因
- `lims_fetch_instrument` / `lims_fetch_standard` 分别调用资源库工作流 `dzm_lims_http_request_verify`（type=1 仪器 / type=2 标准）获取 LIMS 仪器/标准数据，输出独立状态键 `limsInstrumentData` / `limsStandardData`，分别供 instrument_audit / standard_audit 消费。仪器出参取 `dev` 字段、标准出参取 `std` 字段（均为 JSON 字符串）内的 `data` 列表
- 其余审核维度（completeness/entrust_consistency/record_crosscheck/date_logic/instrument/standard/qualification）为代码化节点（task），基于结构化字段做确定性比对；qualification 因 lims_system_fetch 删除而失去 LIMS 参考数据，已加空数据守卫降级（跳过）；上下文一致性审核（context_audit）改为大模型节点（agent）
- 文本/图片提取使用 `utils.file.file.FileOps.extract_text` 文档解析能力；多模态OCR与图片识别用大语言模型视觉能力
- structured_extract 使用数据库技能（Supabase SDK），将报告结构化数据写入 `report_records` 表（失败时记录警告并继续，不阻断后续审核）
- report_webview 使用对象存储技能（S3SyncStorage），将渲染的 HTML 网页上传并返回签名 URL，并按 `reportId` 回填 `report_records.report_url`
- agent 节点公共工具位于 `nodes/_llm_helper.py`（call_review_llm / parse_json_response）和 `nodes/_knowledge_helper.py`（resolve_document_text：统一按"已解析文本 > 知识库"获取文档内容；fetch_full_text_from_knowledge 为内部子步骤）
- 代码化审核公共工具位于 `nodes/_audit_utils.py`

### 已知问题 / 待优化
- **[已修复] 汇总字段名不匹配**：`SummaryAuditInput` 曾用 `entrust_consistency_result`/`record_crosscheck_result`，与状态键 `entrust_result`/`record_result` 不符，导致 rptDataAudit 恒为"未执行该维度审核"；已统一为 `entrust_result`/`record_result`。
- **[已修复] 委托单结构化数据缺失误报**：当前不再抽取委托单结构化数据（`entrustStructuredData` 恒空），`entrust_consistency` 的列表比对曾把单侧缺失判为"不一致"；现已改为 esd 为空直接跳过、单侧为空记"待确认"。
- **[已修复] reportUrl 未透出**：`GraphOutput` 已新增 `reportUrl`。
- **[已修复] summary / report_webview 重复执行**：原 `summary` 由 4 组独立 list 汇聚边触发，单次运行 summary/report_webview 会各执行 2 次（2 次 S3 上传）。现已在各分组审核后新增 4 个透传汇聚节点（basic_collector/multi_collector/compliance_collector/qualification_collector），每组审核先汇聚到本组收集器，再由 4 个收集器以单条 list 边汇聚到 summary；经日志验证 summary/report_webview 已各执行 1 次。收集器输出写入独立标记字段（basic_group_done 等，已在 GlobalState 声明），避免空模型返回触发 LangGraph "Expected dict" 报错。
- 已清理死代码：`basic_group_graph.py`/`compliance_group_graph.py`/`multi_group_graph.py`/`qualification_group_graph.py` 及对应 `*_group_call_node.py`（旧子图方案遗留，已不被引用）。
- **[已删除] lims_system_fetch 节点**：原全局前置 LIMS 系统数据获取节点（人员/仪器/标准/编码规则/资质范围，type=5~9）已删除。消费方降级处理：`context_audit` 已改为大模型实现，不再依赖 LIMS 参考数据；`qualification_audit` 缺资质范围参考数据时标记"跳过"。仪器/标准数据仍由合规分组前置的 `lims_fetch_instrument`/`lims_fetch_standard`（type=1/7）提供，委托单由 `entrust_fetch`（type=10）提供。`_lims_system_helper.py` 中 `fetch_all_lims_data`/`fetch_personnel`/`fetch_coding_rules`/`fetch_qualifications` 及 type=5/8/9 常量等死代码已清理。
- **[待优化] 大模型返回非法 JSON 时审核项整体丢失**：`_llm_helper.extract_json` 在 `json.loads` 失败时降级为 `{"raw": text}`，下游若按 schema 取字段则拿到空列表。实测 `format_audit` 偶发模型输出字符串内**裸引号**（如 `采用"一、二、三"格式`）导致 JSON 非法，该次运行 `contexAudit` 为空、仅返回"不通过"，问题总数从 5 波动到 10（同一输入第二次运行恢复正常）。建议为 `extract_json` 增加修复步骤（转义字符串内裸引号 / 引入 json-repair）并在失败时重试一次。
- **[已修复] 仪器设备抽取恒空（字段名不匹配）**：提示词输出 `equipment: [{equipmentName,equipmentNo}]` 列表，`structured_extract` 的 `_normalize_equipment` 原读顶层 `equipmentName`/`equipmentNo` 导致 `structuredData["equipment"]` 恒空；已改为优先解析 `equipment` 列表并兼容旧顶层标量。
- **[已修复] 人员一致性比对恒跳过（字段名不匹配）**：原始记录提示词输出 `参与人员`，`record_crosscheck` 原读 `osd["检测人员"]` 恒空；已改为读 `参与人员`（回落 `检测人员`），并对人员/仪器按「姓名/名称」字段比对（`_name_list`），避免整 dict 字符串归一化误判。
- **[已修复] 仪器审核误报"未备案"**：LIMS 仪器参考为空时，所有使用仪器曾被判"未备案"；已加空数据守卫，`instruments_ref` 为空时降级"待确认"。
- **[已修复] 当前日期超期判断失效**：`instrument_audit` 曾用 `today = parse_date("")`（恒 None）导致"当前超期"分支永不触发；已改为 `datetime.now()`。
- **[已修复] report_records.report_url 未回填**：`structured_extract` 写入 `report_url=""` 且 `report_webview` 未更新；现 `report_webview` 生成 URL 后按 `report_id` 回填 `report_records.report_url`（失败仅告警），`ReportWebviewInput` 已新增 `reportId`。
- **[已修复] 仪器获取(LIMS)恒返回空（type 值与出参字段均错）**：实测 `dzm_lims_http_request_verify` 仅支持 type 1~4（1=仪器审核/2=标准判定/3=标准封面审核/4=编号一致性审核），非此范围直接结束返回空。原 `LIMS_TYPE_INSTRUMENT="6"` 导致工作流直接结束；且出参为 `cover/dev/std` 三字段（JSON 字符串），仪器数据在 `dev` 内 `{"code","data":[...],"msg"}`，原代码却读不存在的 `instruments` 键。已改：`LIMS_TYPE_INSTRUMENT="1"`；新增 `_parse_lims_field_list` 从 `dev` 反序列化并提取 `data` 列表。实测 `fetch_instruments` 返回 1 条真实仪器记录。**输入 `{checkDate, equipmentCodes}` 本身一直是合法 JSON，非格式问题**。遗留：`LIMS_TYPE_STANDARD="7"`/`LIMS_TYPE_ENTRUST="10"` 同样不在 1~4 范围，标准/委托单获取疑似也返回空，待确认正确 type。
- **[已修复] 仪器审核误报"未备案"（LIMS 键与抽取键双不匹配）**：① `instrument_audit._find_instrument` 原按中文键 `编号/名称`、有效期读 `检定有效期至`、状态读 `状态`，但 LIMS 返回英文键 `equipmentCode/equipmentName/measureValidityDate/measureStatus` → 永远匹配不上，报告仪器被判"未在参考仪器设备列表中备案"；已改为优先读 LIMS 英文键（兼容中文键）。② 原始记录 `equipment` 由 aux 输出为 `equipmentName/equipmentNo`，而审核侧只读 `name/no` → 原始记录仪器恒为 `()`；已兼容两种键并跳过空仪器项。修复后 `rptDevAudit` 由"不通过"转为"通过"。
- **[已修复] 标准获取 type 错误**：`LIMS_TYPE_STANDARD` 由 `"7"` 改为 `"2"`（标准判定），出参由无效的 `standards` 键改为从 `std` 字段内的 `data` 列表解析（实测 type=2 返回 `std` 内 `{"code":"00000","data":[...]}`）。`fetch_standards` 改用 `_parse_lims_field_list(data, "std")`，并清理死代码 `_parse_list_field`。
- **[已修复] 原始记录提示词输出 schema 重复 key**：`config/aux_structured_extract_llm_cfg.json` 输出格式中 `"testStartDate"` 出现两次（"检测开始日期"/"检测结束日期"），后者被覆盖导致**检测结束日期恒抽取不到**；已将第二处改为 `"testEndDate"`（当前无下游消费，属数据完整性修复）。
- **[已修复] date_logic 记录日期回退分支重复读同一字段**：`record_date = first_str(osd.get("recordDate")) or first_str(osd.get("recordDate"))` 两个分支完全相同，第二分支失效；已改为回退读报告侧 `sd.get("recordDate")`。
- **[设计说明] 原始记录仪器抽取为何拆为 aux + equipment 两个节点（token 成本结论）**：`aux_structured_extract` 必调 LLM（输入含原始记录全文 L）；`equipment_extract` **正则优先，命中 ≥3 台时零 LLM 调用**，仅命中不足时以"仪器/设备"关键词片段（≤12000 字符）兜底。因此拆分在规范电子版场景下几乎不增加 token（不重复发送全文 L），仅在扫描件/OCR 噪声场景多一次兜底调用（约 +3k~10k tokens）；合并虽可省该次调用，但单次输出需同时承载十余个字段+仪器清单，在 `max_completion_tokens=3000` 下截断重试风险更高，故**保持拆分**。
- **[已实施] 报告抽取与原始记录抽取改为并行（方案A）**：原串行 `structured_extract → aux_structured_extract → equipment_extract → entrust_fetch` 改为 `number_extract` 之后双分支并行（报告分支：`structured_extract → report_extract_pass`；原始记录分支：`aux_structured_extract → equipment_extract`），在 `entrust_fetch` 上方汇合。收益：前置阶段耗时由 T1+T2+正则 降为 max(T1,T2)+正则，**节省一次大模型调用时延**，token 不变。前置改造：`reportId` 生成由 `structured_extract` **上移至 `number_extract`**（新增 `NumberExtractOutput.reportId`），否则并行后原始记录分支会拿到空关联键；`StructuredExtractInput.reportId`/`AuxStructuredExtractInput.reportId` 均改为有默认值并优先复用。等长约束：报告分支加透传节点 `report_extract_pass`，两分支各 2 节点。
- **[待确认] 委托单获取 type 不受支持**：`entrust_fetch` 仍以 `type=10` 调用同一工作流，而该工作流仅支持 1~4，实测 type=10 返回空 → 委托单数据恒为空（表现为 `InvalidRpt:"委托单缺失"`）。委托单需改用支持它的工作流/类型，待提供后修复。
- **[已修复] 原始记录表格中仪器未被识别（识别层拆散表格行 + 提示词过严）**：① `utils/file/file.py` 的 `read_docx` 原用 docx2python 且把同一行单元格用换行拆成多行，表格"仪器名称 / 型号 / 仪器编号"被打散，名称与编号无法对应；已改为 **python-docx 主路径**（按文档顺序解析段落与表格，表格同一行单元格用 ` | ` 连接、保留行内列关联，合并单元格相邻去重），docx2python 作为兜底。② `config/aux_structured_extract_llm_cfg.json` 仪器提示词原要求"编号必须紧跟名称之后"，表格列场景被丢弃；已扩展规则 b 支持"同一行不同列（`|` 分隔 / 表头含仪器编号列）"关联提取，并说明编号可含多段连字符（如 `IV`/`FJ` 纯字母段）。③ 验证：构造表格版原始记录（行"混凝土回弹仪 | HT-225 | ZDJC-IV-FJ0368"）跑全流程，LIMS 取数日志显示 `仪器编号: ['ZDJC-IV-FJ0368','ZDJC-YJ-F066']`、`LIMS 仪器获取返回 2 条`，表格仪器已被正确抽取。
- **[已修复] 网页子维度状态显示不准**：`summary` 的 `sub_dimensions` 原为布尔（跳过/待确认显示为"通过"）；现改为三态字符串（通过/不通过/跳过/待确认，`_dim_status`），`report_webview` 按状态分别渲染并新增 sub-skip/sub-warn 样式。
- **[已完成] 命名规范重构（A+）**：①全部输入输出状态字段由蛇形改驼峰（32 个字段，如 `structured_data`→`structuredData`、`report_url`→`reportUrl`、`entrust_structured_data`→`entrustStructuredData`、`lims_instrument_data`→`limsInstrumentData`、`*_result`→`*Result`、`*_group_done`→`*GroupDone`），GlobalState/NodeInput/NodeOutput 三处同步；②结构化数据中文 key 全部改英文驼峰（`工程名称`→`projectName`、`检测人员`→`testUsers`、`仪器设备`→`equipment`、`检测依据`→`detectionStandards` 等），`structured_extract` 的 `_FIELD_MAP` 与 `aux_structured_extract` 提示词输出 schema 同步英文化，`entrust_fetch` 新增 LIMS 中文→英文映射（`_LIMS_TO_EN`/`_to_english_keys`）；③删除死代码（8 个 GroupGraph 类 + `entrust_db_result`/`record_db_result` 字段）。**边界保留**：DB 列名（`report_records.report_id/report_url/structured_data`）、模板变量（up_params dict key）、LIMS 外部契约项键（`检定有效期至`/`状态`/`适用范围` 等）、GraphInput 入参名（`reportfiles`/`orginfiles`，`entrustfiles` 已于后续需求删除）、GraphOutput 资源库契约字段（`rpt*`/`NoAudit`）均不改。
- **[已完成] 消除同义重复字段**：`structured_extract` 原步骤①把大模型输出字段原样拷贝、步骤②再按 `_FIELD_MAP` 追加目标键，导致 `structuredData` 中 `engName`/`projectName`、`entrust_date`/`entrustDate` 同义并存。现已：①步骤①拷贝时跳过 `_FIELD_MAP` 中的源键（`engName`/`entrust_date`），仅保留驼峰目标键（`projectName`/`entrustDate`）；②`_FIELD_MAP` 清理恒等映射，仅保留 `engName→projectName`、`entrust_date→entrustDate`；③顺带修正提示词 `testUsers` 项的键名笔误（原 `"检测人员职称": "testUserProfess"` 改为 `"testUserTitle": "检测人员职称"`，修复职称抽取为空）。下游无读取 `engName`/`entrust_date`，安全。
- **[已完成] 删除开始节点委托单文件入参 `entrustfiles`**：`GraphInput.entrustfiles` 已删除，工作流不再接受委托单文件上传。级联清理：`ExtractInputsInput.entrustfiles`、`input_extract_node` 委托单文本提取循环与 `entrustLibrary` 知识库入库、`ExtractInputsOutput.entrustTexts`/`entrustLibrary`、`GlobalState.entrustLibrary` 均已删除。**保留** `GlobalState.entrustTexts`（由 `entrust_fetch` 从 LIMS type=10 拼装产出，供 `completeness_audit`/`entrust_consistency` 消费）。行为变化：委托单文本来源改为**仅 LIMS**，LIMS 无委托单时 `entrustTexts=[]`，完整性审核判"委托单缺失"、一致性审核跳过（已优雅降级）。**调用方需同步移除 `entrustfiles` 入参**。
- **[已修复] 部分审核节点提示词模板变量未注入（大模型拿不到报告全文）**：`call_review_llm` 用 `Template(up).render(up_params)` 渲染，但多个节点传参键与模板变量名不一致，导致 Jinja 渲染为空、大模型收到空文本。涉及：`number_extract`/`format_audit`/`cover_audit` 传 `report_text` 而模板用 `{{reportText}}`（cover 配置另有拼写错 `{{rreportText}}`）；`coding_audit` 的 `{{rule}}` 位于 **sp** 而 sp 未被渲染（故报"未提供编码规则"）。已统一：节点传参改 `reportText`、修正 cover 配置拼写、`_llm_helper` 对 sp 也执行 Jinja 渲染。验证：编号抽取恢复（`reportNo=WT20230701001`），format 审核现能读取报告全文。
- **[已完成] 报告结构化数据字段 `projectName` 改名为 `engName`**：`structured_extract` 的 `_FIELD_MAP`/`_COVER_FIELD_MAP` 目标键由 `projectName` 改为 `engName`，入库 `report_records.project_name` 列取值改为 `structuredData["engName"]`；消费侧 `entrust_consistency`/`context_audit`/`record_crosscheck` 读取报告侧改为 `sd.get("engName")`。**边界保留**：委托单侧（`entrust_fetch` 工程名称→`projectName`、`esd`）与原始记录侧（aux 提示词 `projectName`、`osd`）均不变。
- **[已完成] 开始节点必填项校验（input_validate）**：新增入口节点 `input_validate`，校验 `reportfiles`/`lyName`/`hasCover` 三项必填（reportfiles 取 `File.url` 去空格非空；lyName/hasCover 字符串去空格非空）。任一缺失即置 `inputValid=False`、将缺失项写入 `inputError`（如"缺少必填项：lyName，已终止工作流，未进入审核流程"），条件边直连 END，**不执行任何后续审核节点**。配套：`GraphInput` 三项改为可空（由校验节点强制必填，避免 schema 层直接抛错）、`GlobalState` 新增 `reportfiles`/`orginfiles` 通道与 `inputValid`/`inputError`、`GraphOutput` 新增 `inputError`、`ExtractInputsInput.reportfiles` 改 Optional（节点已有 `is not None` 守卫）。验证：有效入参全流程通过（inputError 空）；缺 lyName、缺 reportfiles+hasCover 均正确短路并一次列出全部缺失项。
- **[已完成] 仪器获取(LIMS) 节点改造 + aux 抽取键对齐**：①节点 `lims_fetch_instrument` 标题改为"仪器获取(LIMS)"，输入由 `reportNo` 改为 `originalRecordStructuredData`，节点内映射 `testDate`→`checkDate`（规范化为 YYYY-MM-DD）、`equipment[].equipmentNo`→`equipmentCodes`，LIMS 请求 payload 改为 `{checkDate, equipmentCodes}`（移除 dataType），`fetch_instruments(check_date, equipment_codes)` 同步调整，输出 `limsInstrumentData` 不变；②修复 `aux_structured_extract` 与提示词键不匹配：传参键 `original_record_text`→`originTexts`（对齐 up 模板 `{{originTexts}}`）、读取键 `original_record`→`originRecordData`（对齐 sp 输出），否则原始记录结构化数据恒为空、仪器节点无法取到检测日期/编号。验证：日志确认 `仪器获取(LIMS)，检测日期: 2023-07-12, 仪器编号: ['YQ-0012']`，请求 payload `{"checkDate":"2023-07-12","equipmentCodes":["YQ-0012"]}`，test_run 通过。
- **[已完成] 结构化数据字段命名简化**：`structuredData`→`reportData`（报告结构化数据）、`originalRecordStructuredData`→`originRecordData`（原始记录结构化数据）、`entrustStructuredData`→`entrustData`（委托单结构化数据）。全局统一替换（state.py 字段定义 + 各节点 `state.<field>` 读取 + Output 构造键），同步更新 AGENTS.md 当前描述。**边界保留**：蛇形 `structured_data` 局部变量、DB 列名、LIMS 外部契约键均不变；封面审核模板参数已按新提示词对齐为 `reportText`/`coverData`/`limsCoverData`/`reportData`/`field_diff`。验证：全库无旧名残留（仅 `.pyc` 缓存），test_run 通过。
- **[已完成] 仪器获取(LIMS) 入参改为 `{checkDate, equipmentCodes}`**：按用户要求，节点入参字段本身即 `checkDate`+`equipmentCodes`（而非 `originRecordData`）。映射上移到 `aux_structured_extract`：新增 `_normalize_date`（testDate→YYYY-MM-DD）与 `_extract_equipment_codes`（equipment[].equipmentNo→列表），`AuxStructuredExtractOutput` 增加 `checkDate`/`equipmentCodes`，`GlobalState` 同步新增两通道；`LimsFetchInstrumentInput` 由 `originRecordData` 改为 `checkDate: str`+`equipmentCodes: List[str]`，节点直接读取并调用 `fetch_instruments(check_date, equipment_codes)`，LIMS 请求 payload 为 `{checkDate, equipmentCodes}`（不含 dataType）。验证：日志确认 `仪器获取(LIMS)，检测日期: 2023-07-12, 仪器编号: ['YQ-0012']`、payload `{"checkDate":"2023-07-12","equipmentCodes":["YQ-0012"]}`，test_run 通过。
- **[已完成] 原始记录基础数据抽取上移为并列节点**：①`aux_structured_extract` 显示名改为**原始记录基础数据抽取**（内部 key 不变），在画布上由「仪器清单/原始记录编号的父节点」变为与二者**同层并列、位于最左**；②`origin_input_extract` 直接扇出三个并列子节点，汇聚边为 `add_edge(["aux_structured_extract","equipment_extract","record_testdata_extract"], "record_extract_group")`；③为规避同 superstep 写同一全局键，`equipment_extract` 不再回写 `originRecordData`、`aux_structured_extract` 不再产出 `equipmentCodes`，改由 `equipmentList` 承载明细，`instrument_audit` 合并「报告 equipment + 原始记录 equipment + equipmentList」三方来源；④连带删除已无调用方的 `_extract_equipment_codes`
- **[已完成] 两侧汇聚节点与委托单获取的连边方式调整**：`report_extract_group` 与 `record_extract_group` 保持同层并列（深度均为 4），二者各自用一条独立边指向 `entrust_fetch`（不再合并成一条 list 边）。已验证平台校验器接受该形态（不同父节点的分支可分别连边），`entrust_fetch` 仍只执行一次，`summary`/网页产物正常
- **[已完成] 画布布局微调**：`report_extract_group`（报告侧抽取汇聚）调整为紧邻 `entrust_fetch`（委托单获取）之前注册，作为其在画布上方的**主前置节点**；`record_extract_group` 紧随其后注册，二者仍同层并列（深度均为 4），各自独立连边指向 `entrust_fetch`（深度 5）。注册顺序代表画布横向排布：报告侧汇聚位于其正上方，原始记录侧汇聚在其左侧汇入
- **[已回滚] 入参校验合并到源数据提取节点**：~~删除独立 `input_validate`（condition 菱形节点），将其校验逻辑合并进 `source_data_extract`（源数据提取，正方形 task 节点）~~。已恢复为独立 `input_validate`（condition 菱形节点）+ `source_data_extract`（正方形 task 透传节点）两层结构：`input_validate` 校验失败后 → `END`，通过后 → `source_data_extract` → 并行分出 `extract_inputs` 与 `origin_input_extract`。
- **[已完成] 原始记录基础数据输出键改名 + 汇聚节点统一转出 `originRecordData`**：①`AuxStructuredExtractOutput` 输出键 `originRecordData` → **`originBaseData`**（`GlobalState` 同步新增 `originBaseData`）；②`RecordExtractGroupInput` 输入改为 `originBaseData`，`RecordExtractGroupOutput` **新增 `originRecordData`**（读 `originBaseData` 后原样转出）；③`EquipmentExtractInput` 输入同步改为 `originBaseData`；④下游 `date_logic_audit`/`instrument_audit`/`record_crosscheck` 保持不变，仍读 `originRecordData`。收益：并行分支（基础数据/仪器清单/实验数据）只写各自独立键，`originRecordData` 由汇聚节点单一写出，彻底避免并行写同键冲突，同时保持下游读取契约稳定。验证：test_run 通过
- **[已修复] 排查并修复 6 项 BUG**：
  1. **仪器超期审核失效**（`instrument_audit_node.py`）：`expiring()` 类型检查 `isinstance(expire_dt, datetime)` 因 `parse_date` 返回 `date` 对象而恒为 `False`，导致超期仪器永远报告"通过"。修复：改为 `isinstance(expire_dt, (date, datetime))`。
  2. **仪器去重合并不生效**（`equipment_extract_node.py` + `record_extract_group_node.py`）：`equipment_extract` 与 `aux_structured_extract` 并行时读取 `originBaseData`（同一 superstep 尚未产出），合并上游逻辑恒为空。修复：删除 `equipment_extract` 内的合并逻辑，改由 `record_extract_group` 汇聚节点统一将 `equipmentList` 合并到 `originRecordData.equipment` 并去重。
  3. **原始记录检测标准比对字段重复**（`record_crosscheck_node.py`）：`record_basis = norm_items(osd.get("detectionStandards")) or norm_items(osd.get("detectionStandards"))` 第二个 fallback 与第一个完全相同。修复：第二个改为 `osd.get("testStandard")`。
  4. **LIMS 委托单 type 注释误导**（`_lims_system_helper.py`）：注释写"官方仅支持 1~4"但实际 `type=10` 用于委托单获取。修复：更新注释为 `1=仪器审核 2=标准判定 3=标准封面内容审核 4=编号系统一致性审核 10=委托单获取`。
  5. **格式审核 LLM 偶发输出非法 JSON**（`_llm_helper.py`）：模型输出字符串值含裸引号导致 `json.loads` 失败降级为 `{"raw": text}`，审核项整体丢失。修复：`extract_json` 增加 `_fix_bare_quotes` 辅助函数，在第二次 `json.loads` 前将字符串值内部裸引号替换为单引号，再尝试解析。
  6. **委托单一致性审核过时注释**（`entrust_consistency_node.py`）：注释写"当前流程不再对委托单做结构化抽取，esd 恒为空"，但实际 `entrust_fetch` 已接入 LIMS 返回结构化数据。修复：删除该过时注释。
