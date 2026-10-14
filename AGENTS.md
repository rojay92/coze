## 项目概述
- **名称**: 检测报告智能审核工作流
- **功能**: 对检测报告及委托单、原始记录、检测数据、标准规范、人员等多源信息进行智能比对与关联分析，实现报告格式规范、信息一致性、数据真实性、标准适用性、资质与专项要求的全维度审核。

### 节点清单
| 节点名 | 文件位置 | 类型 | 功能描述 | 分支逻辑 | 配置文件 |
|-------|---------|------|---------|---------|---------|
| classify_doc | `nodes/classify_doc_node.py` | agent | 文档类型自动识别（入口节点）：读取上传文件内容自动判定属于检测报告/委托单/原始记录并提取全文文本；支持未指定类型的 files 列表批量识别 或 report/commission/original_record 槽位 | 识别结果归入报告/委托单/原始记录三条解析链路 | `config/classify_doc_llm_cfg.json` |
| knowledge_store | `nodes/knowledge_store_node.py` | task | 报告文本存入知识库（向量化），返回知识库文档ID；文本为空时优雅降级跳过，不抛异常中断工作流 | - | - |
| structured_extract | `nodes/structured_extract_node.py` | agent | 抽取报告审核所需结构化数据并生成报告业务ID(report_id) | - | `config/structured_extract_llm_cfg.json` |
| db_store | `nodes/db_store_node.py` | task | 报告结构化审核数据按 report_id 写入数据库 report_records 表 | - | - |
| aux_knowledge_store | `nodes/aux_knowledge_store_node.py` | task | 委托单、原始记录文本存入知识库，返回各自文档ID | - | - |
| aux_structured_extract | `nodes/aux_structured_extract_node.py` | agent | 抽取委托单、原始记录结构化数据（与报告按 report_id 关联） | - | `config/aux_structured_extract_llm_cfg.json` |
| aux_db_store | `nodes/aux_db_store_node.py` | task | 委托单/原始记录结构化数据按 report_id 分别写入 commission_records、original_record_records 表 | - | - |
| format_audit | `nodes/format_audit_node.py` | agent | 格式规范与完整性审核（封面一致性/页眉页脚/页码/章节/错别字/格式） | - | `config/format_audit_llm_cfg.json` |
| keyinfo_audit | `nodes/keyinfo_audit_node.py` | task | 关键信息一致性审核（代码实现：工程/参建单位/检测依据废止/证书编号职称比对/仪器/委托编号） | - | - |
| commission_crosscheck | `nodes/commission_crosscheck_node.py` | task | 委托单与报告交叉比对（代码实现：工程/单位/项目/依据/日期/委托编号） | - | - |
| record_crosscheck | `nodes/record_crosscheck_node.py` | task | 原始记录/报告/委托单三方交叉比对（代码实现：人员/标准/仪器/日期逻辑/工程名称） | 仅携带原始记录时执行 | - |
| should_run_record | `graph.py` | condition | 判断是否携带原始记录 | "是"→record_crosscheck, "否"→record_skip | - |
| record_skip | `nodes/record_skip_node.py` | task | 未携带原始记录时跳过三方比对并返回占位结果 | - | - |
| instrument_audit | `nodes/instrument_audit_node.py` | task | 仪器设备审核（代码实现：检定有效期vs检测日期超期判断/标准适配） | - | - |
| standard_audit | `nodes/standard_audit_node.py` | task | 标准规范审核（代码实现：废止状态/超能力范围核对） | - | - |
| coding_audit | `nodes/coding_audit_node.py` | task | 编码规则审核（代码实现：报告/委托/样品编号正则校验） | - | - |
| qualification_audit | `nodes/qualification_audit_node.py` | task | 资质范围超资质(超范围)预审（代码实现：检测项目vs能力附表比对） | - | - |
| summary_audit | `nodes/summary_audit_node.py` | task | 汇总各维度审核结果生成最终报告 | - | - |

**类型说明**: task(task节点) / agent(大模型) / condition(条件分支) / looparray(列表循环) / loopcond(条件循环)

### 子图清单
| 子图名 | 文件位置 | 功能描述 | 被调用节点 |
|-------|---------|------|---------|
| - | - | - | - |

### 技能使用
- classify_doc 文档类型自动识别节点（agent 类型）使用大语言模型技能，模型 `doubao-seed-2-0-pro-260215`，用于判定上传文件属于检测报告/委托单/原始记录并提取文本
  - **文本提取兜底（多级降级）**：`_extract_text`(文本层)→ 若空且为图片则 `_ocr_image`(多模态OCR)；若为文档类型(PDF/DOCX)则 `_fetch_doc`(FetchClient, fetch-url技能，提取文字层/拆出扫描页图片)→ 拆出的页面图片用 `_ocr_images`(多模态OCR)，保证 `report_text` 非空、可存入知识库，避免"报告文本为空"错误
- format_audit 审核节点（agent 类型）使用大语言模型技能，模型 `doubao-seed-2-0-pro-260215`
- 其余 7 个审核维度（keyinfo/commission_crosscheck/record_crosscheck/instrument/standard/coding/qualification）为代码化节点（task 类型），基于 reference_data（LIMS/结构化数据库）与抽取的结构化字段做确定性比对，不使用大模型
- 报告/委托单/原始记录文本提取使用 `utils.file.file.FileOps.extract_text` 文档解析能力；图片型文件走多模态大模型识别/OCR；文档型文件（PDF/DOCX）走 URL 内容解析（FetchClient，fetch-url技能），扫描版 PDF 拆页图片再逐页多模态 OCR
- knowledge_store / aux_knowledge_store 使用知识库技能（KnowledgeClient），将报告、委托单、原始记录文本导入 `coze_doc_knowledge` 数据集
- db_store / aux_db_store 使用数据库技能（Supabase SDK），分别写入 `report_records`、`commission_records`、`original_record_records` 表（`src/storage/database/shared/model.py` 定义），均以 report_id 关联
- 代码化审核公共工具位于 `nodes/_audit_utils.py`（load_json/norm/parse_date/validate_code/build_result 等）