## 工作流注册表与 LIMS_ENV 配置（唯一出口，禁止硬编码 workflow_id）

- **注册表**：`src/graphs/nodes/_coze_workflows.py` 是全项目工作流唯一出口；节点/helper 内禁止出现裸 `workflow_id` 字面量（由 `src/tests/test_coze_workflows.py::test_no_hardcoded_workflow_id_in_nodes` 守卫）。

| 逻辑键 | test 名称 / ID | prod 名称 / ID | 环境 |
|-------|---------------|---------------|------|
| `lims` | `lims_http_request_test_v1` / 7699012669826793512 | `lims_http_request_prod_v1` / 7696062975732793398 | 受 `LIMS_ENV` 控制 |
| `lyname_mapping` | `lyName_mapping_v1` / 7699753218885156899 | 同左 | test/prod 共用 |
| `qualification` | `qualification_search_v1` / 7698428027038056498 | 同左 | test/prod 共用 |
| `number_rules` | `number_rules_search_v1` / 7696039798683680819 | 同左 | test/prod 共用 |

- **`LIMS_ENV` 语义**（仅影响 LIMS 取数：type=1 仪器 / 2 标准 / 3 封面 / 5 委托单 / 6 印章）：
  - 未设置、`prod` / `PROD` / `production`（任意大小写）、空串 → **prod**（`lims_http_request_prod_v1`，默认）
  - `test` / `TEST`（任意大小写） → test（`lims_http_request_test_v1`）
  - 其它未知值 → 回退 prod 并打印 ERROR 日志
- **环境来源优先级（高 -> 低，方案 C）**：
  1. **工作流入参 `limsEnv`**（请求级，随本次调用生效；由 `input_validate` 节点解析后写入 `limsEnvResolved` 并随输出返回）
  2. 环境变量 `LIMS_ENV`（部署配置里改，重启生效）
  3. `assets/runtime_env.json`：`{"LIMS_ENV": "prod"}`（仓库内小文件，本地/临时切换最方便；必须放在 config/ 之外，否则会被大模型配置校验当作 llm_cfg 扫描）
  4. 缺省值 prod（无需任何配置）
  - **入参为空（`None`/空串/纯空格）时完全回退第 2~4 项**，行为与改造前一致；非法取值按 prod 处理并记 ERROR（与 `LIMS_ENV` 语义一致）
- **入参如何流转到取数（方案 C 显式透传）**：`GraphInput.limsEnv` → `input_validate`（解析出 `limsEnvResolved` 留痕）→ 4 个 LIMS 取数节点 Input 各自带 `limsEnv` → `_lims_system_helper.fetch_cover / fetch_instruments_detail / fetch_standards_detail / fetch_report_seal(..., lims_env=...)` → `_call_lims_workflow(..., lims_env=...)` → `_coze_workflows.resolve("lims", env_override=lims_env)`。**不使用全局变量/环境变量写入方式**（避免并发串环境）
- **workflow_id 覆盖优先级**：调用方显式传入 > 环境变量（`LIMS_TEST_WORKFLOW_ID`、`LIMS_PROD_WORKFLOW_ID`、`QUALIF_LYNAME_MAPPING_WORKFLOW_ID`、`QUALIF_SCOPE_WORKFLOW_ID`、`CODING_RULE_WORKFLOW_ID`） > `assets/runtime_env.json` 同名键 > 注册表内置默认值
- **共用工作流不受影响**：`lyname_mapping` / `qualification` / `number_rules` 为 `multi_env=False`，`limsEnv` 对它们无效（始终走 prod 侧定义）
- **缓存与环境隔离**：`_workflow_runner._cache_key` 含 workflow_id，切环境不会命中另一环境缓存；`_lims_system_helper._sync_cache_on_env_change` 在检测到生效环境变化时额外清一次结果缓存（防御：两环境被覆盖成同一 workflow_id 的场景）
- **启动自检**：首次取数时 `log_registry_once()` 打印 `LIMS_ENV=<env> | lims=<name>(<id>) | ...`；环境发生切换时 `_mark_resolved_env()` 会重置该「只打一次」标记，保证切环境后重新打印，线上排查"走错环境/取到空数据"先看该行日志
- **当前仓库配置**：`assets/runtime_env.json` 已设为 `{"LIMS_ENV": "prod"}`（本地/开发默认打**生产** LIMS）；如需临时打测试环境，传 `limsEnv=test` 或设置环境变量 `LIMS_ENV=test`
- **LLM 调用健壮性**（`_llm_helper.py`）：JSON 非法时按「裸引号修复 → 中文引号/尾逗号/单引号键名清洗 → 截断恢复」三层容错，重试轮会追加「只输出合法 JSON」纠正提示；单次调用超时后缩减 60% 时限重试 1 次，仍超时才降级为「待确认」

## 项目概述
- **名称**: 检测报告智能审核工作流
- **功能**: 输入领域名称（lyName，必填）、检测报告文件（reportfiles，必填·份数不限）、检测/试验名称（testName，可空，**图入口先经 `param_normalize` 把中划线 `-` 替换为 `/` 后同名回写全局**）、原始记录文件数组（orginfiles，可空/多份）、**委托单文件（entrustfiles，`Optional[File]` 单文件，必传）**、**LIMS 系统环境配置（limsEnv，`Optional[str]`，非必填）**（**已删除 hasCover 入参**）；`input_validate` 节点校验：lyName 去空格为空→写 `totalResult`〔未获取到领域名称〕并终止；reportfiles 为空→写 `InvalidRpt`〔`{"status":"1","message":"未获取到报告文件"}`〕、entrustfiles 为空→写 `InvalidEntrust`〔`{"status":"0","message":"未获取到委托单"}`〕，两者不终止，通过后先经 `stage_source_split`（源数据提取）并行分出「报告侧：报告数据提取 → 报告编号抽取 ∥ 报告基础数据抽取 ∥ 报告封面抽取」与「原始记录侧：原始记录数据提取」两类分支（报告编号多值不再中断流程，按首个编号继续审核并在汇总提示人工确认）；**报告是否有封面由 `cover_extract` 自行判定并覆写 `hasCover`（是/否），开始节点入参值不参与该判断**；两类资料统一存入知识库并抽取结构化数据到数据库（委托单数据改由「委托单数据提取 → 委托单基础数据抽取」从委托单文件全文抽取，不再调用 LIMS 委托单接口）；资料处理完后再统一进入四类审核（基础信息、多源数据、合规性、资质），生成最终审核结论。

- **字段变更（最新）**：开始节点（`GraphInput` + `GlobalState` 入参通道）两项调整 + 一项删除：① **`entrustfiles`** 由「文件数组」改为 **单文件 `Optional[File]`**（只会有一个文件，默认 `None`），并由 `input_validate` 校验——缺失（未传或 url 去空格为空）时写 `InvalidEntrust={"status":"0","message":"未获取到委托单"}`，**不终止流程**；`entrust_basic_extract` 未传文件时透传该标记、不做覆盖；② **`limsEnv`** 改为 **`Optional[str]`（默认 `None`）**，非必填；**已接入 LIMS 取数环境控制（方案 C）**，优先级为「入参 `limsEnv` > 环境变量 `LIMS_ENV` > `assets/runtime_env.json` > prod」，入参为空时完全回退旧行为，实际生效值写入 `limsEnvResolved` 出参留痕；取数环境由环境变量 `LIMS_ENV` / `assets/runtime_env.json` 经 `_coze_workflows.resolve_lims_env(env_override=limsEnv)` 解析；③ **删除开始节点入参 `hasCover`**（`GlobalState.hasCover` 保留为内部通道，初值 `None`，由 `cover_extract` 判定后覆写；`ExtractInputsInput`/`OriginInputExtractInput` 中未被消费的 `hasCover` 展示字段、`CoverExtractInput.hasCover` 与 `coverStatus.hasCoverInput` 留痕一并删除）。**注意**：`entrustfiles` 不在 schema 层强制（避免调用方抛错），必传语义由校验节点落地。
- **字段新增**：输出变量新增 **`InvalidEntrust`**（委托单有效性标记，顶层，与 `InvalidRpt`/`InvalidOrigin` 并列）：`{"status":"0","message":"正常"}` 正常；`{"status":"1","message":"未获取到委托单文件"}` 未获取到委托单（LIMS 接口调用失败 status=error、或接口未返回任何委托单数据）；`{"status":"2","message":"委托单无效"}` 有返回数据但不可用（数据全空、字段全为占位符，或缺少 4 个必填字段（工程名称 `engNameNew` / 委托单位 `entrustUnit` / 委托日期 `entrustDate` / 检测项目 `parName`）任一；委托单编号不参与判定，`-`/`无`/`null` 等占位符视为空）。无效时 `entrust_consistency`（基础信息 5 项 + 检测项目参数 2 项）与 `stage_multi_entrust_sync`（样品信息 10 项）**跳过审核**，输出 `{"status":"","skipped":true,"skippedReason":"委托单无效，跳过审核","details":[]}`（汇总显示「跳过」，不计问题、不计待确认），其余节点照常执行。
- **有效性短路规则（最新）**：`InvalidRpt.status∈{1,2}`（1=未获取到报告文件、2=报告文件无效，由 `input_validate`/`report_extract_group` 在 **三侧抽取汇聚（validity_filter）之前**定稿，`format_audit` 仅沿用上游 `1` 态兜底 `0`/`2`）时，仅保留 `originContextAudit`/`originDateAudit`/`originTepAudit` 三个原始记录侧维度，其余维度全部跳过；`InvalidOrigin` 不可用（`status=1` 未获取到原始记录；或 `status=0` 但 `fileItem` 全部 `itemStatus=1`）时，多源数据审核分组全部节点 + `origin_format_audit` 跳过（原始记录有效性判定由 `aux_structured_extract` 逐份落盘 `valid`/`validReason`、`record_extract_group` 汇聚产出）；fileItem 粒度的部分无效只跳过对应文件。**对外 `*Audit` 变量格式完全不变**（不增加 `skipped` 等属性）：被跳过维度由 `validity_shortcut` 统一改写为 `{"label":...,"status":"","details":[]}` 空结论，`summary_audit` 展示为「未执行」（不计通过/不通过/待确认）。实现路径：`report_extract_group`/`record_extract_group` 产出标记 → `validity_filter`（三侧抽取汇聚之后，清空不参与审核的输入、剔除无效 fileItem）→ 四类分组照常执行（空输入自然产出空/通过结论）→ `validity_shortcut`（四组汇聚之后收口空结论、剔除无效 fileItem）→ `evidence_guard`。**汇总侧防误导（本轮）**：`summary_audit` 读取 `InvalidRpt`/`InvalidOrigin`（`_invalid_reason` + `is_rpt_broken`），报告不可用（status 1/2）时 `totalResult` 输出「未执行审核（报告文件无效…，共 X 类问题、合计 Y 处）」，**不再出现「四类审核全部通过」**；仅原始记录/委托单侧不可用（报告正常）时保持通过结论并在末尾追加「部分维度因…未执行」，避免无效资料被呈现为审核通过。
- **字段改名**：输出变量 `InvalidOrg` 已更名为 **`InvalidOrigin`**（`GlobalState` / `GraphOutput` / `OriginFormatAuditOutput` / `summary_audit` / `output_group` 及全部测试同步，语义不变：原始记录有效性标记，取值结构完全一致）；对外调用方请按 `InvalidOrigin` 取值。
- **字段改名**：原顶层审核总述字段 `rptResult` 已更名为 **`totalResult`**（`GlobalState` / `GraphOutput` / `InputValidateOutput` / `SummaryAuditOutput` 及全部节点、测试同步）；对外调用方若仍按 `rptResult` 取值需同步改为 `totalResult`。文档中历史变更记录里的 `rptResult`（如 details 明细字段、旧字段改名说明）指旧明细字段语义，未改动。

### 节点清单
| 节点名 | 文件位置 | 类型 | 功能描述 | 分支逻辑 | 配置文件 |
|-------|---------|------|---------|---------|---------|
| param_normalize | `nodes/param_normalize_node.py` | task | **入参预处理**（图入口，纯代码无 LLM）：把开始节点入参 `testName` 中的中划线 `-` 统一替换为 `/` 后**同名回写全局** `testName`（空值/空串原样透传、已替换过的值不变即幂等、连续 `--` 不折叠）；有变化时打 INFO 日志（原值→新值）。下游 `qualification_audit`（reviewContent 第二段展示）、`origin_format_audit`（提示词「领域 / 检测项目」）等读取方零改动 | - | - |
| input_validate | `nodes/input_validate_node.py` | condition | **入参校验**：校验 lyName（去空格非空）、reportfiles（数组非空）、entrustfiles（单文件且 url 非空）；报告文件为空→写 `InvalidRpt`（`{"status":"1","message":"未获取到报告文件"}`），**委托单文件为空→写 `InvalidEntrust`（`{"status":"0","message":"未获取到委托单"}`）**，领域名称为空→写 `totalResult`（「入参校验未通过：未获取到领域名称…」），都缺失则同时写入。**报告文件缺失不再终止流程**（`inputValid` 仅由 lyName 非空决定），缺失报告按「报告无效」短路规则走（仅保留原始记录侧 3 个维度）；仅 lyName 为空时置 `inputValid=False` 终止。**不再校验报告份数上限与单份文件 url**（允许任意数量报告文件）；**`hasCover` 非必填且不参与校验**（报告是否有封面由 `cover_extract` 自行判定） | inputValid==True→stage_source_split；False→END | - |
| extract_inputs | `nodes/input_extract_node.py` | task | **报告数据提取（报告侧入口，位于源数据提取下游）**：处理报告文件（reportfiles），做健壮全文提取（文本层/多模态OCR/扫描版PDF逐页OCR兜底）并存入知识库，产出 `reportText`/`reportLibrary`，同时生成报告侧关联键 `reportId`（按报告文本 md5 生成，跨进程稳定）；下游串行 `number_extract` | - | - |
| number_extract | `nodes/number_extract_node.py` | agent | **报告编号抽取（前置闸门）**：从报告原文提取报告编号/委托编号/任务编号/样品编号四类编号，分别输出统一变量 `reportNo`/`entrustNo`/`taskNo`/`sampleNo`；对报告编号做标签前缀/全半角/破折号/空白/大小写归一化去重，存在 ≥2 个不同值时置 `reportNoConflict=True`、输出 `reportNoCandidates`/`reportNoConflictMessage`，不再中断流程，由 summary 输出「已按首个编号继续审核，请人工确认」 | -（不做编号冲突分流；串行进入 structured_extract） | `config/number_extract_llm_cfg.json`（**候选表优先 + 文首标题块兜底：四类编号全部定论时 0 token 跳过模型**，输出 `numberExtractStatus`） |
| stage_source_split | `nodes/stage_source_split_node.py` | task | **源数据提取**：工作流进入抽取阶段的分发点，扇出报告侧（报告数据提取）与原始记录侧（原始记录数据提取）两路并列；不做编号冲突判断 | - | - |
| structured_extract | `nodes/structured_extract_node.py` | agent | 报告基础数据抽取：按"已解析文本 > 知识库"获取报告原文，**一次大模型调用**完成①基础信息抽取②两类依据标准抽取（`detectionStandards` 检测依据 / `judgStandards` 判定依据，均归一为对象数组 `[{code,name,type,year}]`，与原始记录侧各份 `fileData.judgStandards` 结构一致）（封面抽取已拆分为独立节点 `cover_extract`，本节点不抽封面、不输出 `coverData`）；将提示词英文输出字段归一化为英文驼峰字段（engName/testUnit/**testDate（试验日期，只取单点）**/**detectionDate（检测日期单点）+detectionStartDate+detectionEndDate（检测日期区间，与单点互斥：区间时 detectionDate 置空）**/formDate（成型日期）/receiveDate/issueDate/entrustDate/archivesName/equipment/testUsers/detectionStandards 等），汇总编号抽取节点产出的四类编号统一变量（`reportNo`/`entrustNo`/`taskNo`/`sampleNo`），优先复用 extract_inputs 产出的 `reportId`（缺省时兜底生成）；**并将报告结构化数据写入 report_records 表**（失败时记录警告并继续，不阻断后续审核）；报告编号优先使用统一变量 `reportNo`。**候选编号回填双重安全**：①`_assign_ids` 幂等全量重排（fields+arrays 全局唯一编号，修复 augment_missing 二次排号导致 entrustNo=E9 与 detectionStandards=E9 撞号、把委托单号写进检测依据的事故）；②`apply_evidence` 校验「编号存在 + 编号属于本字段 + 标量字段」才回填，数组字段（detectionStandards/judgStandards/equipment/testUsers）拒绝标量覆盖，拒绝项留痕到 `structuredExtractStatus.evidenceIssues`；③`_to_std_objects` 对裸字符串要求含标准编号或标准名称特征词，非标准值（如委托单号）丢弃；④`fill_from_candidates` 跳过对象数组字段，避免 list 被写成 str | - | `config/structured_extract_llm_cfg.json` |
| origin_input_extract | `nodes/origin_input_extract_node.py` | task | **原始记录数据提取**：仅处理原始记录文件数组（orginfiles），逐份健壮全文提取并存入知识库，**按文件分组产出 `originTexts`**（`List[OriginRecordText]`，每项 `fileIndex`/`fileName`/`fileText`（全文或 `cache://` 引用）/`hasText`/`error`，顺序与 orginfiles 严格一致）+ `originLibrary`（`List[OriginLibraryDoc]`，每项 `fileIndex`/`fileName`/`libraryId`，每份原始记录一份入库文档）；多份文件时文本开头写入带文件名的边界标记；由 `stage_source_split` 扇出，与报告数据提取并列；**每份文件先按 L0（docx/xlsx 单元格直取）/ L1（PDF 表格网格坐标）生成「【表格结构化】」前置块并注入全文最前**（`nodes/_origin_table_helper.build_table_block`，异常/无结构化数据自动回落纯文本流） | - | - |
| cover_extract | `nodes/cover_extract_node.py` | agent | 报告封面抽取（与结构化抽取并列，位于编号抽取之后）：**节点自行判定报告是否有封面**——**开始节点已无 `hasCover` 入参**（`coverStatus` 不再有 `hasCoverInput` 留痕）。**判定链路（按页证据，替代原「首 3000 字盲判」）**：①`_cover_detect_helper.split_pages` 按「【第N页】」切页（首标记前内容保留为第 0 页），仅扫描文首 ≤6 页；**无页标记时（docx 且页脚无页码 → 整份被当成一页）先用 `head_block()` 切出文首标题块再送模**，避免「第N部分 检测过程记录」等正文混入触发反向排除（`hasPageMarker`/`headSliced` 留痕；`hasPageMarker` 按**是否命中页标记**判断，单页 PDF 只带一个 `【第1页】` 也算有标记，不再被标题块截断）；**单页即整份报告**（`hasPageMarker=True` + `pageCount==1` + 该页含数据表/正文页码/结论句式等正文证据，或页文本 ≥1500 字）由 `detect_single_page_body()` 直接判「无独立封面页」，不调用大模型、`hasCover=否`、`hasCoverSource=single_page_guard`；②`score_page` 逐页打分——正向证据（报告标题独立成行 +3、报告编号 +2、机构/资质、工程/委托单位、样品信息、签署信息、检测类别各 +1），反向证据（目录标题+引导线 −3~−4、声明/注意事项段 −2、正文数据表/数值行密集 −3、正文页码「第X页 共Y页 X≥2」 −2）；③`pick_candidates` 按分值择优取前 3 页（首页恒保留），**首选页送模**；④`rule_verdict` 给出 cover/not_cover/uncertain，与模型结论经 `decide_verdict` 互校：模型说有但规则指向正文/目录页（或字段全空）→ 换次优候选页**二次复核**，模型说无但规则指向封面（标题独立成行等）→ 同样复核；**复核只用于把漏掉的封面找回来，不再把「无封面」结论翻转成「有封面」**（`rule_confirm` 分支已删除）；复核仍非封面则按**无封面**处理（`hasCoverSource=model_recheck`）；⑤确认有封面后用 `extract_head_fields` 从文首「标题块」（遇「一、」「1.」等正文章节即停）规则回填模型漏抽的字段（`judge.ruleFillFields` 留痕），避免「判有封面但零字段」使封面审核空转；标题/编号/委托单位/样品等正则同时兼容中英双语（`Test Report`/`Report No`），英文报告不再只能靠模型盲判。判定有封面输出 `hasCover=是` 并抽取 14 个封面字段（`reportNo`/`engName`/`entrustUnit`/`sampleName`/`sampleNo`/`specification`/`manufacturer`/`entrustDate`/`testDate`（试验日期）/`detectionDate`（检测日期）/`archivesName`/`issueDate`/`testUnit`/`testCategory`），**判无封面则 `coverData={}`（判定与抽取互斥：不抽取任何字段，含报告编号）且 `hasCover=否`**；输出 `coverData`（含 `isCover`）+ `coverStatus`（ok/no_cover/skipped/error，含 `hasCover`/`hasCoverSource`/`recheckUsed`/`candidatePages`/`judge{candidatePage,ruleScore,ruleVerdict,positives,negatives,reason,recheck}`）+ **`hasCover`（是/否，覆写全局状态，下游 LIMS 封面取数/文档分片/格式审核据此处理封面）**；模型自述「不确定：」前缀时有候选页则复核、仍不确定按**无封面**处理（`hasCoverSource=model_uncertain`）；文本缺失/异常/非法JSON 时**按无封面处理**（`coverData={}`、`hasCover=否`、`hasCoverSource=fallback`），不调 LIMS、不审封面。**检测单位标签校验（本轮收紧）**：模型或规则回填出的 `testUnit` 必须能在送模页原文中找到「检测单位/检测机构/检验单位/检验机构/试验单位」标签，且值与标签构成同行（标签右侧或左侧 ≤60 字）或紧邻下一行（表格版式）的对应关系；校验前先用 `strip_watermarks` 剔除流转水印（`公司名-姓名(部门)`）与同页重复行。无标签支撑的机构名（封面落款、公章/印章文字、页眉页脚、水印、logo）一律丢弃（`judge.droppedFields.testUnit` 留痕），避免封面上没有「检测单位」栏的报告产出该审核项、并把整单拉成「待确认」。单测见 `src/tests/test_cover_detect.py`（封面/目录/声明/正文页判定、候选页择优、冲突复核）与 `src/tests/test_cover_unit_label.py`（落款/公章/水印不认、显式标签与表格式标签保留） | - | `config/cover_extract_llm_cfg.json`（档位 `lite`，输出预算 1500 tokens，提示词不接收 hasCover；SP 采用「先反向排除 R1-R5、再确认正特征 P0 必含标题 + ≥2 条 P1」口径；本轮收紧：`isCover=false` 时禁止输出任何字段键（含 reportNo），「不确定」等价于非封面；抽取规则新增「testUnit 必须标签+值成对，落款/公章/页眉页脚/水印/logo 中的机构名不得输出」与「水印及同页重复 ≥2 次的版式噪声一律忽略」） |
| report_extract_group | `nodes/report_extract_group_node.py` | task | 报告侧（编号抽取/基础数据抽取/封面抽取）汇聚节点：把同一父节点（`extract_inputs`）的三条并行分支（`number_extract` / `structured_extract` / `cover_extract`）用一条汇聚边收拢，先按**「编号抽取 > 封面 > 报告基础数据」优先级合并四类编号**（`_merge_numbers_by_priority`：编号抽取为空时用封面 `coverData` 兜底、封面也没有时用 `reportData` 兜底，只填空不覆盖），并把合并结果回写 `reportNo`/`entrustNo`/`taskNo`/`sampleNo` 与 `reportNoData`（供编号合规审核/印章取数/LIMS 封面取数使用，兜底来源留痕 `reportData.numberSources`）；随后用编号抽取产出的统一变量**权威覆盖** `reportData` 的 `reportNo`/`entrustNo`/`taskNo`/`sampleNo` 并重建 `numberDetail`（保持既有契约：编号抽取为空时不重建），再把封面抽取结果中报告侧**为空**的基础字段回填到 `reportData`（`reportNo`/`engName`/`entrustUnit`/`sampleName`/`sampleNo`/`entrustDate`/`testDate`/`archivesName`/`issueDate`/`testUnit`/`testCategory`，不覆盖已有值；**仅当 `coverData.isCover=true` 时回填，无封面时 `coverData` 为空字典，不再用文首/正文页同名值兜底**），同时输出 `reportData`/`coverData`/`ok`；封面缺失或失败时原样透传（`coverData={}`）。**报告有效性标记 `InvalidRpt` 在本节点定稿**（复用 `format_audit._report_valid` 同口径：报告文件缺失/无可读正文→`status=0`，保证短路判定在三侧汇聚之前完成；`format_audit` 内仍保留同口径兜底判定，两处结论一致）。**输入变量为画布展示显式声明，仅保留 12 个报告侧核心字段（lyName/hasCover/testName/reportfiles/checkDate/reportText/reportId/reportNo/entrustNo/taskNo/sampleNo/reportData），其余原始记录侧/LIMS/入参校验/入库/委托单/审核结果类变量已全部剔除**；并输出封面 vs 正文编号一致性留痕（`reportData.numberConflict`） | - | - |
| record_extract_group | `nodes/record_extract_group_node.py` | task | **原始记录侧抽取汇聚（纯透传，不做跨文件合并）**：原始记录侧两个并列细项抽取（基础数据/编号）之后的汇聚节点。按文件分组**原样透传** `originBaseData`（List[OriginBaseDataItem]）/`originNoData`（List[OriginNoDataItem]）/`originTexts`（List[OriginRecordText]）/`originLibrary`（List[OriginLibraryDoc]），每份文件数据保持独立、顺序与 fileIndex 一致；仅派生两个 LIMS 取数入参：`checkDate`（各份 `fileData.testDate` 首个非空，归一 YYYY-MM-DD）、`standardCodes`（各份 `fileData.detectionStandards` 标准编号并集去重保序）。**原始记录有效性标记 `InvalidOrigin` 在本节点定稿**（fileItem 粒度：逐份按 `OriginBaseDataItem.valid` 生成 `itemStatus`/`itemMessage`；无原始记录→`status=1`+`message="未获取到原始记录"`且**不含 `fileItem` 键**；已获取→`status=0`+`message=""`+`fileItem`（任一份有效与全部无效的顶层完全一致，全部无效由 `itemStatus` 全为 `1` 表达；`itemStatus`：0=正常 / 1=该文件无效）），保证短路判定在三侧汇聚之前完成；`origin_format_audit` 只消费透传该标记，不再自行判定。**`originRecordData` 合并视图已删除**，下游审核节点一律按文件分组逐份消费 | - | - |
| aux_structured_extract | `nodes/aux_structured_extract_node.py` | agent | 【原始记录基础数据抽取】对 `originTexts` 下**每一份文件的 fileText 分别单独抽取（一份一次大模型调用），结果不合并**，按文件分组填 `originBaseData`（`List[OriginBaseDataItem]`，每项 `fileIndex`/`fileName`/`fileData`；fileData 含 recordNo/engName/sample/archivesName/testResults/detectionStandards/judgStandards/equipment/**日期固定 7 字段：testDate（试验日期，只取单点，原文区间取起点）/detectionDate（检测日期，单点）/detectionStartDate、detectionEndDate（检测日期为时间段时的开始、结束日期）/**ageDate（龄期，原样文本）/formDate（成型日期）/recordDate（记录日期）**；抽取后 `_normalize_date_fields` 做确定性兜底（格式归一 YYYY-MM-DD、丢弃废弃的 testStartDate/testEndDate、检测日期单点与区间互斥纠偏、龄期去空白）；**testResults 不截断，是多少就是多少**）；`reportId` 提到 `originBaseData` 下一级（节点输出顶层字段）；每份独立做**正则仪器先验**（零 token）并注入提示词，`equipment` 每项仅 `name`/`no`；单份文本为空时按同 fileIndex 的 `originLibrary` 知识库文档兜底，仍空则该份 fileData 为空结构。**逐份有效性判定（`_judge_file_valid`）**：模型返回 `valid=false` → 该份 `valid=False`、`validReason` 沿用模型 `reason` 原文；否则代码兜底——**只有 `testResults`（检测数据）缺失才无效**（`sample` 样品信息缺失不再影响有效性——现场检测类记录本身没有样品；`_backfill_sample` 样品回填已彻底下线，样品只保留模型抽取值，未提供时输出「样品/试样/试块」上下文日志留痕，下游样品维度按一致处理）、无可读正文（hasText=False 且兜底仍空）直接生成 `valid=False` 占位记录（不再预过滤 hasText，保证每份文件都有 item 供 `record_extract_group` 定稿 `InvalidOrigin`） | - | `config/aux_structured_extract_llm_cfg.json` |
| entrust_extract | `nodes/entrust_extract_node.py` | task | **委托单数据提取（委托单侧第一跳，与报告侧/原始记录侧并列，起点同为 `stage_source_split`）**：读取开始节点上传的委托单文件（只会有 1 个文件），复用报告的健壮文本提取链路 `_input_extract_helper.extract_file_text`（PDF 按页提取并打【第N页】标记 → 文字层不足的页定向补 OCR → 无文字层的图片/扫描件走多模态 OCR）解析出委托单全文，长文本经 `store_doc_text("entrust", …)` 落 /tmp 后以短引用写入 **`entrustTexts`**（下游 `read_doc_text`/`resolve_document_text` 还原全文）；未传文件/无文本层/解析异常时 `entrustTexts=""` 并落 `entrustExtractStatus`（status=ok/empty/error、message、charCount），不阻断主流程（图片 OCR 先下载转 data URI 再送模型，规避第三方签名 URL 的 HEAD 403，见文末变更记录） | - | - |
| entrust_basic_extract | `nodes/entrust_basic_extract_node.py` | agent | **委托单基础数据抽取（agent，委托单侧第二跳）**：还原 `entrustTexts` 全文（上限 12000 字）调用大模型抽取委托单基础字段，产出 **`entrustData`**（业务约定标准 24 字段：engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate，缺失补空串），供多源数据审核子维度消费；同时裁决 **`InvalidEntrust`**：文本为空 / 模型未抽到数据 / 数据全为占位符（-、无、null 等）/ 缺必填字段（工程名称 engNameNew、委托单位 entrustUnit、委托日期 entrustDate、检测项目 parName）任一 → `{"status":"2","message":"委托单无效"}`；抽出有效数据 → `{"status":"0","message":"正常"}`；**未传委托单文件时不覆盖**入参校验写入的 `{"status":"0","message":"未获取到委托单"}`（透传）。`entrustExtractStatus` 追加 missingFields/charCount；模型异常按「无可用数据」降级不阻断 | - | `config/entrust_basic_extract_llm_cfg.json`（档位 `lite`，输出预算 2000 tokens） |
| record_origin_no_extract | `nodes/record_origin_no_extract_node.py` | agent | 原始记录**编号**抽取（与原始记录基础数据抽取并行）：对 `originTexts` 下**每一份文件的 fileText 分别单独抽取（一份一次大模型调用），结果不合并**，按文件分组填 `originNoData`（`List[OriginNoDataItem]`，每项 `fileIndex`/`fileName`/`fileDataNo`；fileDataNo 含 originNo/reportNo/entrustNo/taskNo/sampleNo 五类编号字符串，取各类首个非空值）；输入瘦身用「开头+编号锚点+结尾」片段；单份无文本时按同 fileIndex 的知识库文档兜底，仍空则该份 fileDataNo 为全空结构；禁止编造编号 | - | `config/record_origin_no_extract_llm_cfg.json` |
| cover_lims_fetch | `nodes/cover_lims_fetch_node.py` | task | 节点入参 `reportNo`（报告编号，节点内映射为 LIMS 请求体 reportCode：全角转半角/去噪前缀/去空白），以 `{"reportCode": 值}` 调用资源库工作流 `lims_http_request_test_v1`（type=3）获取 LIMS 封面；**`limsCoverData` 直接取响应 `data` 对象（扁平：archivesName/engNameNew/entrustUnit/issueDate/reportCode/sampleName），不再二次包装**；**取数成功且返回其它封面字段、但 `data.reportCode` 为空时，用查询入参 reportCode 回填**（LIMS 部分记录该列为空，仍能按编号命中记录）；`_lims_system_helper.fetch_cover` 校验业务码（`code=00000` 且 `errno=0` 才算成功，否则 status=error），输出 `limsCoverData`/`coverLimsStatus`（ok/empty/error/skipped，含 requestId），重试/超时/缓存由 `_workflow_runner` 统一负责且失败不阻断；位置已后置到 `doc_slice` 之后（报告基础信息审核之后、报告封面内容审核之前），仍晚于委托单获取；**入参 `hasCover` 为「否」时（该值来自 `cover_extract` 的判定结果，不再是开始节点入参）在入口短路，返回 `coverLimsStatus={status:"skipped"}`，不发起任何 LIMS 调用（`hasCover` 口径由 `nodes/_cover_flag.py` 统一）** | - | - |
| cover_audit | `nodes/cover_audit_node.py` | task | **纯代码节点（不调用大模型）**：**先判 `hasCover`——为「否」（或空）时直接短路：不比对任何字段、不产生明细行，`rptCoverAudit` 输出空字符串**（此时上游 `cover_lims_fetch` 也已跳过 LIMS 调用）；为「是」时把 `coverData`（报告封面抽取结果）与 `limsCoverData`（LIMS 响应 data）逐字段比对，输出 `rptCoverAudit`（JSON：`label` + `status`(通过/不通过/空字符串) + `details[index,reviewContent,reviewValue(LIMS 值),rptReviewValue(封面值),subStatus(一致/不一致/空字符串),summary]`）；**details 行 = coverData 中实际抽到的字段**（排除 isCover/coverMessage），`reviewContent` 为字段中文名；字段映射 `reportNo↔reportCode`、`engName↔engNameNew`、`entrustUnit`、`sampleName`、`archivesName`(检测项目)、`issueDate`，其余字段（样品编号/规格型号/生产厂家/委托日期/检测日期/检测单位/检测类别）LIMS 不提供 → 该项结论为空字符串；两侧均有值时归一化（全角转半角/去标点空白/日期统一 YYYY-MM-DD）比较；**整体结论**：`limsCoverData` 为空或报告未抽到任何字段 → 空字符串（未完成比对，`details` 为空）；存在不一致 → 不通过；否则通过。不再有「封面审核执行情况」占位行与「报告必填字段缺失即不通过」规则 | - | - |
| origin_format_audit | `nodes/origin_format_audit_node.py` | agent | **原始记录内容格式审核（逐份审核）**：入参 `originTexts` + `originBaseData`（均按文件分组）+ `InvalidOrigin`（由 `record_extract_group` 定稿，本节点只消费透传，不再自行判定产出），对**每一份原始记录文件单独审核**基本信息完整性、检测数据完整性、记录规范性（编号/划改/签名/页码/表格/有效数字）及错别字、语句通顺性、逻辑矛盾；**按 `InvalidOrigin` 入口早退/过滤**：`status=1`（未获取到原始记录）→ 直接返回空 `originContextAudit` 并透传标记；`status=0` 时剔除 `itemStatus=1` 的无效 fileIndex 对应文件后逐份审核（全部无效则记录被过滤空，同样返回空结论并透传标记）；**缺失类幻觉拦截**：LLM 产出条目后调用 `drop_absent_blank_items(items, 该份原文)`（`_evidence_guard_helper`），「字段缺失/存在但空白未填写」类条目其栏位标签（含括号别名、顿号拆分）在该份原文中不存在 → 剔除并按剩余条目重算 status（条目清空则该份转通过），标签真实存在的 blank 条目保留判不通过；输出 `originContextAudit`（**fileItem 分组 JSON**：`label=原始记录内容审核` + 顶层 `status`（各份最差）+ `fileItem[{fileIndex,fileName,itemStatus,details[{index,reviewContent,reviewValue,subStatus,summary}]}]`；`status/subStatus` 仅取 通过/不通过，原「待确认」一律归一为通过）与 `InvalidOrigin`（透传上游标记：fileItem 分组 `{"status":"0"|"1","message":"","fileItem":[{"fileIndex","fileName","itemStatus":"0"|"1","itemMessage":...}]}`）；**不审核与报告的一致性** | - | `config/origin_format_audit_llm_cfg.json` |
| validity_filter | `nodes/validity_filter_node.py` | task | **有效性过滤（报告侧/原始记录侧/委托单侧三侧抽取汇聚之后、四类分组之前）**：按 `InvalidRpt`/`InvalidOrigin` 清空不参与审核的输入，让下游分组节点拿到空输入后自然产出空/通过结论——`InvalidRpt.status∈{1,2}` → 清空报告侧输入（reportText/reportData/coverData/reportNoData/reportNo/entrustNo/taskNo/sampleNo）；`InvalidOrigin` 不可用（`status=1`，或 `status=0` 但全部 `itemStatus=1`）→ 清空原始记录侧输入（originTexts/originBaseData/originNoData/originLibrary）；fileItem 粒度部分无效 → 按无效 fileIndex（`itemStatus=1`）过滤 originTexts/originBaseData/originNoData/originLibrary 中对应项（有效文件照常审核）。标记有效时不改任何数据 | - | - |
| format_audit | `nodes/format_audit_node.py` | agent | **报告内容格式审核**：按"已解析文本 > 知识库"获取报告原文，审核文档内容格式（封面关键字段完整性/页眉页脚/页码/章节/序号/格式）**及错别字、语句通顺性、前后一致性等语言文字与逻辑问题**（原 typo_logic_audit 已并入本节点）；输出 `rptContentAudit`（JSON 字符串：`label`=报告文档内容格式审核 + `status` + `details[{index,reviewContent,reviewValue,subStatus,summary}]`，**对外按 11 类审核项固定全量归并**（reviewContent∈字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他，由 `_audit_kind_group.build_content_audit_payload`（`value_style="detail_all"`）统一生成；**不论是否通过都占一行，index 按 11 类顺序固定**）：`reviewValue`=命中→该审核项下**全部**具体结果（「定位：表现」逐条「；」连接，不省略不截断）/未命中→`未发现`，`summary`=命中→`发现N处…需修订后复核`/未命中→`未发现该类问题`，`status/subStatus` 仅 通过/不通过（有明细即不通过，无明细即通过，不存在待确认/空串））；**页码/页眉页脚系统性异常强制合并**：`TYPE_RULES` 前置页码/页眉页脚规则（避免「不符」先命中「逻辑矛盾」而脱离合并白名单）+ `_merge_bucket()` 按 field/summary 关键词二次归类兜底 + `_collect_page_refs()/_page_ref_hint()` 保留涉及页范围，摘要形如「共N处，涉及正文第A-B页：逐处明细全列（不省略）」；**页码口径与提示词 P1 对齐**：`_page_layout()/_body_offset()` 以页脚标注页码众数推出前置页偏移，页码与总页数一律按**正文页序**判定（封面/目录/签字表不计入，目录后第1页=正文第1页），文本抽取换行拆断的「第X页 共Y页」不判缺失，页码类最终最多两条（X 值错/跳重 + 总页数单独一条）；`_is_footer_label_item()` 仅丢弃逐页罗列型页脚标注条目，页眉页脚**内容**问题保留模型结论；**页码页界口径**：`_body_page_bounds()` 统一计算（前置页数, 正文实际总页数, 正文最后一页物理页序）——正文起点优先取「页脚标注第1页」的物理位置（众数在多数页错标时会失真），兜底用「物理页序-印刷页码」众数；正文末尾取最后一个标注了页码的物理页，**后置页（封底/签字表等无页码页）不计入正文总页数、也不要求标注页码**；逐页校验与缺失判定均限定在正文区间内。**格式审核不含封面**：封面由 `rpt_cover_audit`（封面审核）单独负责，格式审核三处排除封面——① `doc_slice` 分片时 `build_slices(skip_cover=hasCover=="是")` 不切封面页（页数统计仍按全文）；② 整篇回退模式 `strip_cover_page()` 剔除【第1页】封面段再入模；③ 结果侧 `drop_cover_items(items, has_cover)` 兜底过滤（规则、分片、整篇三路都过）：显式含「封面/扉页/报告首页/首页/封面页」的条目一律剔除；`has_cover=True` 时另有 `_is_first_page_item()` + `_COVER_POSITION_HINTS`（顶部/页首/抬头）+ `_COVER_FIELD_KEYWORDS`（报告编号/工程名称/委托单位…）兜底，覆盖模型写成「报告首页顶部报告编号字段为空（第1页）」这类不含「封面」二字的口径；④ 提示词输出硬约束第 9 条与自查清单已声明该边界。**错别字优先·跨类型去重**：同一处文字已判错别字时不再重复报语病——`merge_language_items()` 内 `_suppress_typo_duplicates()` 用 `_typo_hits()` 收集错字命中（含已聚合条目的 `details`），对 `CROSS_TYPE_SUPPRESS_TYPES`（当前「语句不通」）条目按三条件抑制：① 描述中出现命中错字（错字长度 ≤4 字）② 引用原文 ≤ `MAX_QUOTED_LEN_FOR_SUPPRESS`（80 字，超出视为可能含独立语病，保守保留）③ 页码一致或任一侧缺失；被抑制条目转写进错别字明细 `note` 便于回溯；**语言类聚合幂等**：`merge_language_items()` 入口先经 `_explode_language_items()` 把已聚合条目（带 `details` 或 summary 形如「全文发现 N 处…」）拆回逐处明细，并按「错字|正字」去重、同类跨页时累积页码，避免 `issue_reduce_node` → `format_audit_node` 两次聚合产生套娃摘要；**审核结果字段精简**：`_issue_merge_helper.slim_audit_items()` 统一裁剪条目（内部仍用 `aNo/field/type/match/summary`），由 `_audit_item_schema.由 `_audit_kind_group.build_content_audit_payload()` 在出口按 11 类审核项归并转换为对外契约 `details[{index,reviewContent,reviewValue,subStatus,summary}]`；页码（page/pages）与处数/明细信息一律并入 summary，不再输出 `page/pages/scope/occurrences/count/details`；串行编排中天然位于 `origin_format_audit` 之后（origin_format_audit → stage_basic_split → format_audit），但不使用原始记录结论做判定；**报告有效性判定（输出 `InvalidRpt`）**：`_report_valid` 先经 `_report_has_no_body_text` 前置判定（空文本 / 全部带页码页正文可见字符 <15 且非图表页 / 无页标记剥离页标记后 <20 字 → 整份无效，输出 `InvalidRpt={"status":"2","message":"报告文件无效"}`；部分页空白不判整份无效），再回落「文本 ≥20 字或结构化有内容」判有效（`{"status":"1","message":""}`） | - | `config/format_audit_llm_cfg.json` |
| doc_slice | `nodes/doc_slice_node.py` | task | **长文档分片（长文档审核第 1 层）**：复用 `reportText`，按「`【第N页】` 页标记 > 换行 + 目标字符数」切分（目标 7000 字符/片、硬上限 9000、有效字符 <40 的分片标记为跳过不送模型），无页标记时按 1200 字符/页估算页码；分片正文写入 `/tmp/audit_doc_cache/{md5}.json`，图状态只保留 `docChunkCacheKey`/`docChunkCount`/`docBatchCount`/`docPageCount`/`docSliceStats`，避免大文本进状态；缓存写失败自动清空键让下游回退整篇模式 | - | - |
| chunk_scan | `nodes/chunk_scan_node.py` | looparray | **分片扫描（长文档审核第 2 层，全文只入模一遍）**：调用 `loop_graph.chunk_loop_graph` 子图，按批次（每批 4 片并发）读取分片缓存逐片审核，一次调用同时输出格式/文字/上下文一致性三类问题（`scope`=format/language/context），产出 `chunkIssues` + `scanCoverage`（total_chunks/scanned_chunks/failed_chunks/page_count 等纯统计字段，不含 mode/coverage_ratio）；无分片或全部失败时产出空结果，下游自动回退整篇模式 | - | `config/chunk_scan_llm_cfg.json` |
| issue_reduce | `nodes/issue_reduce_node.py` | task | **问题融合裁决（长文档审核第 3 层）**：归一 field/type/scope、按「字段+类型+摘要」去重、把页码类与页眉页脚类系统性问题按类型各合并为一条（摘要保留页范围）、按起始页排序，输出 `chunkIssues`（`match` 统一为「不通过」）+ 补齐 `scan_issue_count`/`issue_by_scope` 的 `scanCoverage`，供 `rpt_format_audit`（scope=format/language）与 `rpt_context_audit`（scope=context）直接消费 | - | - |
| rpt_context_audit | `nodes/context_audit_node.py` | agent | **报告上下文一致性审核**：替代原关键信息一致性审核：大模型核查 `reportData` 中各关键字段（编号/单位/名称/日期/数值等）在 `reportText` 全文重复出现时取值是否一致；输出 `rptContextAudit`（JSON 字符串：`label`=报告上下文一致性审核 + `status` + `details[{index,reviewContent,reviewValue,subStatus,summary}]`，与 `rptContentAudit` 结构一致；`status/subStatus` 仅取 通过/不通过，原「待确认」归一为通过）；报告全文为空/无关键数据→`通过`；**出口按 2 类审核项固定全量归并**（`_build_context_payload`）：`reviewContent`=`编号不一致`/`字段不一致`（**不论是否通过都占一行，index 固定 1、2**）；`reviewValue`=命中→该审核项下全部具体结果（`字段：位置+两处取值`，去重「；」连接、不截断）/未命中→`未发现`；`summary`=命中→`发现 N 处{审核项}，需修订后复核`/未命中→`未发现该类问题`；`status/subStatus` 仅 通过/不通过（有明细即不通过）；**额外内置仪器设备「名称—编号」配对确定性核查**（`_check_equipment_consistency`，覆盖「全站仪（5M，ZDJC-F2771）」这类括号写法与仪器表格行，代码结论优先并与大模型结果去重合并） | - | `config/context_audit_llm_cfg.json` |
| entrust_consistency | `nodes/entrust_consistency_node.py` | task | 委托单基础信息一致性审核（**已恢复注册主图**；样品信息 10 字段已迁出至 `stage_multi_entrust_sync`；本节点 7 字段再拆两路输出：`entrustContextAudit`(5 项) + `entrustParamAudit`(2 项)）：入参 `{reportData, entrustData, originBaseData}`，按 **7 个基础信息字段**（工程名称、委托单位、建设单位、施工单位、监理单位、检测项目、检测参数）对**报告/原始记录/委托单三方**逐项比对；输出 `entrustAudit`（JSON 字符串：`label`(=委托单基础信息一致性审核) + `status`(通过/不通过) + `details[{index,reviewContent,rptReviewValue,originReviewValue,entrustReviewValue,subStatus,summary}]`）；`details` 按「原始记录份数 × 字段」**平铺**（原 `fileItem` 分组与 `comparisons` 已删除，`reviewContent`←dimension、`rptReviewValue`←reportValue、`originReviewValue`←originValue **并在值后追加「（fileName）」标明所在原始记录文件**、`entrustReviewValue`←entrustValue、`subStatus`←comparisons.status 二值化为 一致/不一致（原「待确认」归为一致）、`summary`=一致/不一致原因）；`status` 只有 通过/不通过（原「待确认」归为通过）；**整侧数据缺失**（`has_content` 判定，含无原始记录入参）时该侧取值写「报告文件不存在」/「原始记录文件不存在」/「委托单文件不存在」（原始记录侧带文件名）、`subStatus=一致` 并在 summary 说明「该侧未提供数据，未参与比对，按一致处理」；字段级缺失写「未提取到」判不一致；三侧文件都在但该字段三方皆空同样产出该项（取值「无此栏位」、subStatus=一致）；**汇总节点已输出该变量**（`SummaryAuditOutput.entrustAudit` / `GraphOutput.entrustAudit`）；**委托单无效仍全量列出**：入参含 `InvalidEntrust`，`status∈{1,2}`（`is_entrust_broken`：1=未获取到 / 2=委托单无效）时本节点仍按固定字段全量产出 5 项 + 2 项明细，`entrustReviewValue` 写「未获取到委托单文件/委托单无效」、`subStatus=待确认`、`status=待确认`，并保留 `skipped=true` 与 `skippedReason`（汇总计入待确认、不计问题） | - | - |
| output_group | `nodes/output_group_node.py` | task | **输出分组（工作流终节点）**：把 `summary` 产出的 15 个扁平审核结果收拢为三个分组对象——`rptReview`（7 个 rpt 开头 Audit 结尾变量，对外统一 JSON 字符串，含 `rptQualificationAudit`；**`rptDataAudit` 暂不纳入分组输出**，仍由 `summary` 计算并保存在全局状态）、`originReview`（7 个 origin 开头 Audit 结尾变量，含 `originDateAudit`）、`entrustReview`（`entrustAudit` + `entrustSampleAudit`），组内**保留原字段名**；纯字段搬运，不解析、不判定、不改变任何结论（仅把 dict 型的 `rptQualificationAudit` 序列化为 JSON 字符串）；`GraphOutput` 由 21 个扁平变量收敛为 6 个顶层变量（3 分组 + `totalResult`/`InvalidRpt`/`InvalidOrigin`；`DateAudit`、`InvalidQual`、`inputError` 均已删除） | - | - |
| rpt_data_audit | `nodes/rpt_data_audit_node.py` | agent | **报告结果一致性审核**（多源数据审核分组第 4 支）：入参 `reportText` + `reportData` + `originTexts`（按文件分组）；**报告侧结果行只抽一次，各份原始记录的结果行逐份抽取后合并比对**（模型按「原文逐字片段 `raw`」抽取，`raw` 去空白回验失败整行丢弃；模型不可用时退化为 `tools/result_rows_extract` 规则抽取），再由代码按「样品+检测参数」归一化对齐（同一样品同一参数全局唯一、跨文件合并取值并括注来源文件名）与数值比对（`values_close` 容差、多分项值时按平均值对齐），单侧缺失 → `subStatus=不通过` + `summary` 说明；无原始记录时按行内分项值重算平均值比对（`originReviewValue` 留空、重算值写入 `summary`）；**抽不到结果行 → `通过` 且 `details=[]`**（不做无证据判罚）；输出 `rptDataAudit`（**扁平 details JSON**，固定 `label=报告结果一致性审核`：`{label, status(通过/不通过), details[{index, reviewContent(样品（检测参数）), rptReviewValue(报告结果), originReviewValue(原始记录结果（文件名）), subStatus(通过/不通过), summary(不通过原因)}]}`，**details 只保留不通过项（属「明细输出策略登记表」例外项，防前端/checkpoint 膨胀）、index 从 1 连续，无顶层 summary、无 fileItem 分组**） | - | `config/rpt_data_audit_llm_cfg.json` |
| record_crosscheck | `nodes/record_crosscheck_node.py` | agent | **温湿度逻辑审核**（节点标题；id/文件名/配置未改）：**只审核温湿度是否符合要求**，**入参只保留 `reportData` + `originTexts`（按文件分组）**；**输出只有 `originTepAudit`**，为**fileItem 分组 JSON 字符串**（`{"label":"温湿度逻辑性审核","status":各份最差,"fileItem":[{"fileIndex","fileName","itemStatus","details":[{"index","tempActual","tempRequired","subStatus","summary"}]}]}`，一份原始记录一个 fileItem，温度与湿度各占一条 detail —— `tempActual`/`tempRequired` 承载该检查项（温度或湿度）的实际值与标准要求值，具体项由 summary 文案标注）；原始记录原文由 `originTexts` 提供（fileText 为全文或 `cache://` 引用，节点内解引用），按份调用 `config/record_crosscheck_env_llm_cfg.json` 只做抽取（`file_name`/`standard_source`/`temp_required`/`humidity_required`/`records[]`），区间解析与比较全部由 `tools/env_condition_extract.py` 代码完成（支持 `20±2℃`/`20℃~24℃`/`≤80%`/`≥45%` 等写法，标准编号连字符不误判），**实际值或检测依据条款中的温湿度要求取不到时按通过处理（`subStatus`=通过，summary 说明原因）**，**多时段记录取最差**；details 展开与汇总由 `nodes/_env_audit.py`（`build_tep_details`/`env_audit_parts`）实现；无有效原始记录时输出 `fileItem=[]` + `reason`（不判不合规） | - | `config/record_crosscheck_env_llm_cfg.json` |
| rpt_date_logic_audit | `nodes/rpt_date_logic_audit_node.py` | task | **报告日期逻辑审核**（画布位置在「报告结果一致性审核」上方（前置），`rpt_date_logic_audit → rpt_data_audit`）：**入参只有 `reportData`/`originBaseData`（按文件分组）/`entrustData` 三份结构化数据**，**拿报告的日期逐份与各份原始记录的日期做先后逻辑比对**。取值：委托日期=委托单 `entrustDate`；成型日期=报告 `formDate` > 委托单 `moldingDate`；收样日期=报告 `receiveDate` > 委托单 `sampleReceiveTime`；**试验日期=该份原始记录 `fileData.testDate` > 报告 `testDate`（逐份优先，保证每份结论独立；试验日期只有单点，已删除 testStartDate 兜底）**；报告日期只取报告 `reportDate`/`issueDate`；**检测日期三键只取报告 `detectionDate`/`detectionStartDate`/`detectionEndDate`（不取原始记录）**。逐份比对公共规则 R1-R8；再按报告检测日期形态追加：检测日期为**单点**（`detectionDate` 非空）→ R9-R12（试验日期≤检测日期、检测日期≤报告日期、收样≤检测日期、委托≤检测日期）；检测日期为**区间**（`detectionStartDate`+`detectionEndDate` 均非空）→ R13-R18（检测开始≤检测结束、检测开始≤试验、试验≤检测结束、检测结束≤报告、收样≤检测开始、委托≤检测开始）；两者都空只跑 R1-R8。所有规则只有两端日期都可解析才纳入，缺失规则直接跳过；输出 `rptDateAudit`（**扁平 details JSON**，固定 `label=报告日期逻辑性审核`：`status`(通过/不通过，取各条最差) + `details[{index(全局连续序号),reviewContent(规则名称),reviewValue(实际日期对，来源于原始记录时标注「（原始记录《文件名》）」),subStatus(通过/不通过),summary(不通过原因；通过项固定「日期先后逻辑符合要求」)}]`；多份明细按序号连续拼接，无可比规则时 `status=通过` 且 `details=[]`；无原始记录时按报告+委托单审一次并把明细放顶层 details） | - | - |
| origin_date_logic_audit | `nodes/origin_date_logic_audit_node.py` | task | **原始记录日期逻辑审核**（多源数据审核分组第 1 支首位，`stage_multi_split → origin_date_logic_audit → record_crosscheck`）：**逐份审核每份原始记录自身的日期链**，只读取该份 `originBaseData[].fileData` 的 `testDate`（试验日期，单点）/`detectionDate`（检测日期，单点）/`detectionStartDate`、`detectionEndDate`（检测日期为时间段）/`formDate`（成型日期）/`ageDate`（龄期）/`recordDate`（记录日期），**不引用报告日期与委托单日期、不跨文件合并**；规则 O1 检测开始≤试验日期、O2 试验日期≤检测结束（O1+O2 = **试验日期落在检测日期区间内**）、O3 试验日期≤检测日期（检测为单点）、O4 检测开始≤检测结束、O5 检测日期≤记录日期、O6 检测结束≤记录日期、O7 试验日期≤记录日期、**O8 成型日期+龄期=试验日期（容差 0 天，龄期只解析“天/日/d”与可整除的“小时”，`_AGE_TOLERANCE_DAYS` 可调）**；规则两端日期都能解析才纳入，**缺失/无法解析的规则跳过（不判不通过）**，一份内无可判定规则 `details=[]` 判「通过」；输出 `originDateAudit`（**fileItem 分组 JSON**，固定 `label=原始记录日期逻辑性审核`：status（各份最差）+ fileItem[{fileIndex,fileName,itemStatus,details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；**details 全量含通过项**，reviewValue 形如「试验开始日期2024-01-01，试验结束日期2024-01-02」、summary 不标注「原始记录」来源，通过项 summary 固定「日期先后逻辑符合要求」；无原始记录时为空字符串） | - | - |
| lims_fetch_instrument | `nodes/lims_fetch_instrument_node.py` | task | 仪器获取(LIMS)：入参为 `{checkDate, equipmentCodes, equipmentList}`（`equipmentCodes`/`equipmentList` 由「报告仪器数据组装」从报告 `equipment[].no`/`.name` 产出；`checkDate` 由「报告仪器数据组装」与「报告标准数据组装」各自从报告 `testDate` 归一写入，`GlobalState.checkDate` 声明非空优先 reducer，两个并行分支同 superstep 写同一键不报错），以 `{checkDate, equipmentCodes}`（不含 dataType）调用 LIMS 工作流 **type=1（仪器审核）** 获取仪器台账（含 `measureStatus`/`measureValidityDate`），输出 **`rptDevAudit`**（JSON：`label=仪器有效性审核` + `status(通过/不通过)` + `details[{index,reviewContent(仪器名称（仪器编号）),checkDate(入参检测日期),validityDate(measureValidityDate 归一),subStatus(measureStatus 归一为有效/无效),summary}]`，产物仅此三个字段）。**`reviewContent` 名称取值：报告侧 `equipmentList` 名称优先、LIMS 台账 `equipmentName` 兜底**（报告名称为空或 `-`/`无`/`未提供`/`null` 等占位符时才用台账名称；`_code_in_name` 判断名称已含编号则不重复拼接；`equipmentList` 为空时退化为仅用台账名称＝旧行为），编号仍为报告编号优先、台账编号兜底，故 **LIMS 未返回该设备时也能显示「名称（编号）」而非只有编号**；**台账命中且台账名称与报告名称主体不一致（`_name_core` 去编号括注/括号/空白后比较）时，`summary` 末尾追加「；台账名称：XXX」**供审核员比对差异（未命中/报告侧无名称时不追加）。LIMS 返回数组一台设备一条明细；任一设备无效即 `不通过`；LIMS 返回空或接口失败时 `details` 为空、`status` 按通过处理（不阻断），取数失败原因仅记录运行日志。是合规性分组第 2 支的末尾节点 | - | - |
| rpt_instrument_assemble | `nodes/rpt_instrument_assemble_node.py` | task | **报告仪器数据组装**（节点标题；由原「仪器有效性审核」节点改造并前移）：**入参仅 `reportData`**，输出 `{checkDate, equipmentCodes, equipmentList}`：`checkDate` 按 `_audit_utils.pick_check_date` 三级回落取报告日期（`detectionDate` 检测日期 → `detectionStartDate` 检测开始日期 → `testDate` 试验日期）归一为 `YYYY-MM-DD`（无法解析为空串），`equipmentCodes` 取报告 `equipment[].no` 按出现顺序去重（`no/equipmentNo/instrument_id` 兼容，无编号项忽略），**`equipmentList` 同源保留每台的 `{name,no}`（`_equipment_extract_helper.to_equipment_list`，按编号去重保序、仅含有编号项、名称已裁首尾孤立括号），供 `lims_fetch_instrument` 做「报告侧名称优先、台账名称兜底」的名称来源**。与并行的「报告标准数据组装」同源同规则写 `checkDate`，全局状态该通道为 `Annotated[str, _prefer_non_empty_text]`（非空优先）故不冲突；不调用大模型、不做审核判定，无配置文件 | - | - |
| rpt_instrument_audit | `nodes/rpt_instrument_audit_node.py` | task | **原始记录仪器一致性审核**（节点标题）：入参仅 `reportData` + `originBaseData`（按文件分组），**以原始记录文件为主侧逐份独立审核**——每份取 `fileData.equipment`，**仅文件内去重**（编号优先、无编号退回名称；同编号多名称合并为 1 台、名称任一命中即视为名称一致），**不跨文件去重、不跨文件汇总、不跨文件补全**，同一台仪器在多份文件出现则各份各自判定（报告侧索引只读，不得标记消耗）；逐台到报告清单查找：编号命中且名称（仅格式归一：去空白/全半角/括号统一/裁首尾孤立括号/大写）严格相等→一致；同编号名称不同（含简称、型号混写）→不一致；编号未命中但报告有同名仪器（编号不同或未写编号）→不一致；编号与名称都不命中→不一致；任一侧未写名称时只核编号→一致；**报告有而原始记录没有的仪器不判定、不计数、不输出任何明细**（以原始记录侧为准）；**原始记录侧逐台成行，一致项同样逐台列出**；同编号多名称合并为一行但登记名称全量展示；**原始记录侧没有仪器时该份产出一条说明行**（区分「未登记仪器设备」「原文有栏位但未抽取到，建议人工复核」「两侧均无数据」三种说明，itemStatus 为空、不参与状态判定）；无效文件（valid=False）保留一条说明行（itemStatus 为空、不参与状态）；无原始记录时产出一条说明行且 `status=待确认`；输出 `originDevAudit`（**fileItem 分组 JSON**：`label` + 顶层 `status`(各份最差) + fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue(报告侧匹配到的「名称（编号）」，未匹配为空),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致),summary}]}]），`status`/`itemStatus` 仅 通过/不通过；**纯确定性比对，已不再调用大模型**（`config/rpt_instrument_audit_llm_cfg.json` 保留但节点不再引用，节点类型由 agent→task）；分组归属「多源数据审核」，`record_crosscheck → rpt_instrument_audit → rpt_standard_audit` | - | - |
| lims_fetch_standard | `nodes/lims_fetch_standard_node.py` | task | 标准数据获取(LIMS)：按「报告标准数据组装」产出的 `checkDate` + `standardCodes`（`checkDate` 与仪器分支同源、由并行两节点写入同一 reducer 通道） 调用 LIMS 工作流（**type=2**，出参取 `std` 字段内的 data 列表）获取标准台账，并把台账每项标准转换为 **`rptStdAudit`**（JSON：label=标准有效性审核 + status(通过/不通过) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary]；0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；任一无效→不通过，LIMS 无数据/失败→通过且 details 为空、原因仅记日志）；**本节点完成「取数 + 有效性判定」**；出参仅 `rptStdAudit`（原 `limsStandardData`/`limsStandardStatus` 已删除），位于合规性分组末位 | - | - |
| standard_audit | `nodes/standard_audit_node.py` | task | **报告标准数据组装**（节点标题；节点 id/文件名沿用）：**入参只有 `reportData`**（原 `limsStandardData`/`limsStandardStatus`/`originTexts`/`orginfiles`/`standardCodes`/`lyName`/`testName` 已全部删除），**不再调用大模型**：`checkDate` 与仪器分支同源，按 `_audit_utils.pick_check_date` 三级回落（`detectionDate` → `detectionStartDate` → `testDate`）归一为 `YYYY-MM-DD`（无法解析为空串）；`standardCodes` 取报告 `detectionStandards`（兼容对象数组 `code/codeNo/stdCode` 与字符串数组，按归一化编号去重保序；检测依据为空时回退 `judgStandards`）；出参仅 `{checkDate, standardCodes}`，供标准数据获取(LIMS) 查询台账 | - | - |
| rpt_standard_audit | `nodes/rpt_standard_audit_node.py` | task | **原始记录标准一致性审核**（节点标题）：入参 `reportData` + `originBaseData`（按文件分组）+ `reportText` + `originTexts`；**以每份原始记录文件为主侧逐份独立审核**——检测依据取本份 `detectionStandards`、判定依据取本份 `judgStandards`/正文标签行；**仅文件内去重**（标准号优先、无编号退回名称，同号多名称合并为 1 条并保留别名），**不跨文件汇总、不跨文件补全**（A 只引用标准1、B 只引用标准2 → 两份各自通过）；逐条到报告清单检索：编号命中且名称（归一化）一致→一致；同编号名称不同→不一致；同基础号但年代号不同→不一致（版本不同）；编号未命中但报告有同名标准→不一致（标准号不一致）；都未命中→不一致（报告未标注）；**报告有而本份没有的依据不判定、不计数、不出明细**；本份无检测依据→通过+说明（区分「未标注」「原文有栏位但未抽取到，建议人工复核」「两侧均无」三种）；判定依据：报告无「判定依据」栏或占位符而本份有值→**不一致**，报告有栏但值为空→**不一致**，两侧都无→通过；无效文件（`valid=False`）保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录时检测依据/判定依据各自产出一条说明行且 `status=待确认`；输出 `originStdAudit`/`originJudgAudit`（**details 契约的 fileItem 分组 JSON**：label + 顶层 status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]；`status`/`itemStatus` 仅 通过/不通过，`subStatus` 仅 一致/不一致；**主侧逐条全量列出：有差异逐条列、一致项同样逐条列**（不压缩为汇总行））；**纯确定性比对，已不调用大模型**（`config/rpt_standard_audit_llm_cfg.json` 已删除，节点类型 agent→task）；归属「多源数据审核」分组，`rpt_instrument_audit → rpt_standard_audit` | - | - |
| coding_rule_fetch | `nodes/coding_rule_fetch_node.py` | task | 编码规则获取（双通道）：通道1 按「领域名称 + 编号类型」**四类分别**调用资源库工作流 `number_rules_search_v1`（workflow_id=7696039798683680819，入参 lyName=检索词【工作流开始节点输入参数】，出参 output 规则原文）——先查 `"{领域} {类型} 编码规则"` 取领域专用规则，仅命中标题级（<30 字符或不含"位"）时再查 `"{类型} 编码规则"` 取通用规则；通道2 兜底检索工作区 `coding_rules` 数据集；输出按 `【报告编号】【委托编号】【任务编号】【样品编号】` 分段拼接（表格行间空行已清理），供 coding_audit 按类型解析合法位数；位于合规性审核分组内、编码规则审核之前（coding_rule_fetch → coding_audit） | - | - |
| coding_audit | `nodes/coding_audit_node.py` | agent | 编码合规审核（LLM Agent）：将编码规则分别与 `reportNoData`（报告侧编号对象）和 `originNoData`（原始记录侧编号对象，**按文件分组**）交大模型独立审核；报告侧审核一次，**原始记录侧逐份审核**（每份 fileDataNo 一次调用）；每侧**先做代码确定性长度校验**（`nodes/_code_length.py`：从规则【类型】段落解析合法位数集合，位数口径=含分隔符总字符数；命中 → 长度合规；未命中 → 直接产出不通过明细「长度应为 A/B/C 位，实际 N 位」且不再送大模型；解析不出 → 不判长度）**；**同一类型存在多套规则时（如报告编号「不使用/使用工地代码」两套段位表写在同一段正文）按「独立段位表块」拆成多套候选规则（`nodes/_code_structure.build_rule_cases`），先按「编号=规则示例」放行，再按长度命中 + 段位基准偏差 ≤ `MAX_ALIGN_DELTA`(3) 选表，任一候选段位通过即通过；多套均完成段位比对且全部不符（情况归属不明）时不硬判不通过、转大模型复核；单套规则沿用改造前判定语义**，再由大模型逐段比对固定字符与可变字符位数（大模型以"长度/位数"为由的不通过结论会被确定性校验结果纠正，段位类结论保持不变），重复编号只审一次，规则中未含该类编号规则时不审；**无规则/大模型失败时两侧统一按通过处理（status=通过、details 为空，失败原因仅写日志）**，无编号时该侧「通过」；`reportNoData` 审核结果 → `rptNoAudit`（JSON 字符串：label=报告编号合规性审核 + status(通过/不通过) + details[{index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary(说明)}]，**全量明细含通过项**）；`originNoData` 审核结果 → `originNoAudit`（**fileItem 分组 JSON**：label=原始记录编号合规性审核 + 顶层 status（各份最差，仅 通过/不通过）+ fileItem[{fileIndex,fileName,itemStatus,details[{index,reviewContent,reviewValue,subStatus,summary}]}]，**全量明细含通过项，不含 reason 与文件级 status**）；没有有效原始记录时 originNoAudit 输出空 | - | `config/coding_audit_llm_cfg.json` |
| report_seal_fetch | `nodes/report_seal_fetch_node.py` | task | 报告印章获取(LIMS)：按报告编号（`reportNoData.reportNo`，全角转半角/去噪前缀/去空白）以 `{"reportCode": 值}` 调用测试环境工作流 `lims_http_request_test_v1`（type=6，reportCode 由 reportNo 映射）获取报告印章文本列表，输出 `limsSealData`（List[str]，形如 `["CNAS检验","湘SJC材乙2019-002","CMA"]`）与取数状态 `limsSealStatus`（ok/empty/error + message + count + elapsedMs）；输入仅 `reportNoData`，失败重试 1 次且不阻断；位于 stage_qualification_link → **report_seal_fetch** → qualif_scope_fetch | - | - |
| qualif_scope_fetch | `nodes/qualif_scope_fetch_node.py` | task | 资质范围获取：按报告印章 `limsSealData` 分类（CMA/CNAS/检测报告章/领域专用章，**不含公章**）并输出 `sealInfo`（`comboRule=R1/R2/R3a/R3b/M27`）；领域映射：交检桥隧/交检公甲→公路工程、湘SJC结乙/湘SJC材乙→水运工程、CNAS→CNAS实验室、CMA→CMA资质认定；通用章「检验检测报告专用章/检测报告专用章」经 `lyName_mapping_v1`（`7699753218885156899`）判定建设/水利，判定不出回退 `lyName`；**建设/水利无领域专用章，统一按检测报告章处理**。取数：印章领域 + **固定追加 CMA/CNAS 参考领域**（用于范围外参数覆盖判断），逐个调用 `qualification_search_v1`（`7698428027038056498`，入参 `{"domain": 领域}`），输出 `domainSource`/`referenceSource`/`referenceStatus`；单领域失败降级 `partial`，不阻断 | - | - |
| qualification_audit | `nodes/qualification_audit_node.py` | task | 资质范围审核（纯代码比对）：按 `sealInfo.comboRule` 识别 **R1（CMA/CNAS）/R2（检测报告章）/R3a（领域专用章）/R3b（领域专用章+CMA/CNAS）/M27（无章）**；逐参数判定 参数关系（IN/OUT/UNAPPLIED）、CMA/CNAS 覆盖、标准一致性（仅 R1/R3b）、有效期（有效期起/止，`_row_*` 兼容中英文键，**日期缺失按超资质**）；建设/水利按 `_effective_combo` 固定 R2（无 CMA/CNAS）或 R1（有 CMA/CNAS）；输出统一审核项结构 `rptQualificationAudit = {label, status, details:[{index, reviewContent(入参 lyName/入参 testName/报告检测参数·已去重), reviewValue(LIMS 印章值), subStatus(通过/不通过), summary}]}`，**仅超资质判不通过**，数据缺失/无法判定（印章取数失败、M27、资质范围无数据、参数未抽取、待确认、规则未定义）一律按通过处理并留痕，任一子项不通过即整体不通过；**`reviewContent` 三段来源（2026-01 已确认，仅改展示不改判定）**：① 第一段取开始节点入参 `lyName`（为空回落「未知领域」），内部判定仍按印章映射领域，行维度仍是「内部领域 × 去重后参数」，故领域名称与检测项目允许跨行重复；② 第二段取入参 `testName`（为空回落「未提供检测名称」），不再取资质记录行/报告 `archivesName`；③ 第三段按 **三级兜底** 取值（逐级取第一个非空，不跨级合并，同级内正文+封面合并后原文与 `norm()` 两级去重保序）：L1 检测参数 `paramName`/`param_name`/`testParams`/`params`/`checkItems`/`检测参数` → L2 检测内容 `contentName`/`content_name`/`检测内容`/`检验内容`/`测试内容`/`试验内容` → L3 检测项目/鉴定项目 `archivesName`/`检测项目`/`检测项目名称`/`鉴定项目`/`排查内容`/`排查项目`（L2/L3 同时读 `reportData` 与 `coverData`），**兜底值照常参与超资质判定（方案A）**，三级皆空才输出「检测参数未抽取」占位行并留痕 | - | - |
| stage_basic_split | `nodes/stage_basic_split_node.py` | task | 「基础信息审核」分组透传节点：不做聚合，仅作为 validity_filter 的子节点，向下分发到原始记录侧（origin_format_audit → stage_origin_basic_sync）与报告侧（doc_slice → …）两条分支；原 `stage_origin_basic_link`（原始记录基础信息审核）/`stage_rpt_basic_link`（报告基础信息审核）两个单线占位节点已删除 | - | - |
| stage_multi_split | `nodes/stage_multi_split_node.py` | task | 「多源数据审核」分组透传节点：不做聚合，仅作为 validity_filter 的子节点，向下分发到 4 个并列分支（各链均单出边、无二次汇聚，末尾节点深度统一为 2 层）：① `origin_date_logic_audit`（原始记录日期逻辑审核）→ `record_crosscheck`（温湿度逻辑审核）；② `entrust_consistency` → `stage_multi_entrust_sync`（委托单样品信息一致性审核）；③ `rpt_instrument_audit`（原始记录仪器一致性审核）→ `rpt_standard_audit`（原始记录标准一致性审核）；④ `rpt_date_logic_audit`（报告日期逻辑审核）→ `rpt_data_audit`（报告结果一致性审核）。**温湿度逻辑审核移动时，仪器/标准两个一致性节点不跟随**，自成第 3 支；第 4 支入参只有 `reportText`/`reportData`/`originTexts`，与其它三支无数据依赖，可真正并行 | - | - |
| stage_compliance_split | `nodes/stage_compliance_split_node.py` | task | 「合规性审核」分组透传节点：不做聚合，仅作为 validity_filter 的子节点，向下分发到 3 条分支（coding_rule_fetch→coding_audit / rpt_instrument_assemble→lims_fetch_instrument / standard_audit→lims_fetch_standard） | - | - |
| stage_qualification_link | `nodes/stage_qualification_link_node.py` | task | 「资质审核」分组透传节点：不做聚合，仅作为 validity_filter 的子节点，向下分发到资质分支（report_seal_fetch → qualif_scope_fetch → qualification_audit） | - | - |
| stage_origin_basic_sync | `nodes/stage_origin_basic_sync_node.py` | task | 「原始记录基础信息审核」子分组汇聚：等待 `origin_format_audit` 完成后汇聚 | - | - |
| stage_rpt_cover_sync | `nodes/stage_rpt_cover_sync_node.py` | task | 报告封面审核分支的**超级步对齐占位**：封面审核依赖 `cover_lims_fetch`，比格式/上下文审核浅一个超级步，直接并入同一汇聚边会让 `join_rpt_basic` 先被短分支触发一次（半成品合并 + 重复执行）。本节点仅透传对齐，不产生/修改任何数据 | - | - |
| join_rpt_basic | `nodes/join_rpt_basic_node.py` | task | 「报告基础信息审核」子分组汇聚：等待 `rpt_format_audit`/`rpt_context_audit`（同一 fork 兄弟，单条 list 边）与 `stage_rpt_cover_sync`（封面分支独立边，已对齐到同一超级步）完成后汇聚；三条入边同批触发，保证只执行一次 | - | - |
| join_basic | `nodes/join_basic_node.py` | task | 「基础信息审核」总汇聚：等待 `stage_origin_basic_sync` 与 `join_rpt_basic` 完成后汇聚（origin_format_audit 在 stage_basic_split 之前，故 format_audit 天然在其之后执行），不写任何状态字段、不加工数据 | - | - |
| stage_multi_entrust_sync | `nodes/stage_multi_entrust_sync_node.py` | task | 「多源数据审核」-委托单样品信息一致性审核（画布标题「委托单样品信息一致性审核」，原名「委托单审核结果透传」）：入参 `{reportData, entrustData, originBaseData}`，按 **10 个样品信息字段**（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）对**报告/原始记录（逐份）/委托单三方**逐项比对；输出 `entrustSampleAudit`（JSON 字符串：`label`(=委托单样品信息一致性审核) + `status`(通过/不通过) + `details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致),summary}]`），`details` 按「原始记录份数 × 字段」平铺、`index` 全局连续；**某份原始记录 `sample` 为空（现场检测等无样品记录）→ 该份文件各字段写「未提供样品信息（文件名）」并按一致处理、不产出问题**（`build_payload(..., sample_missing_same=True)`）；**整侧数据缺失**时该侧取值写「报告/原始记录/委托单文件不存在」（原始记录侧带 `（文件名）`）并按一致处理，字段级缺失写「未提取到」判不一致，三方皆无该字段则不产出该项；比对内核与 `entrust_consistency` 共用 `nodes/_entrust_compare.py`（字段清单由各自传入）；**委托单无效仍全量列出**：入参含 `InvalidEntrust`，`status∈{1,2}`（`is_entrust_broken`：1=未获取到 / 2=委托单无效）时仍按 10 个固定字段全量产出明细，`entrustReviewValue` 写「未获取到委托单文件/委托单无效」、`subStatus=待确认`、`status=待确认`，并保留 `skipped=true` 与 `skippedReason`（汇总计入待确认、不计问题）；本节点同时是委托单分支末尾节点（令其不是 `stage_multi_split` 的直接子节点，满足平台并行汇聚校验） | - | - |
| join_multi | `nodes/join_multi_node.py` | task | 「多源数据审核」分组汇聚透传节点：等待四条分支末尾 `record_crosscheck`（温湿度逻辑审核）、`stage_multi_entrust_sync`（委托单样品信息一致性审核）、`rpt_standard_audit`（仪器→标准一致性链末端）、`rpt_data_audit`（报告结果一致性审核，串在报告日期逻辑审核之后）全部完成后汇聚，不写任何状态字段 | - | - |
| join_compliance | `nodes/join_compliance_node.py` | task | 「合规性审核」分组汇聚透传节点：等待 `coding_audit`（编码）与 `lims_fetch_instrument`（仪器台账取数）、`lims_fetch_standard`（标准台账取数）三条分支完成后汇聚（`rpt_instrument_audit`、`rpt_standard_audit` 均已迁至多源分组，本节点不再等待），不写任何状态字段 | - | - |
| validity_shortcut | `nodes/validity_shortcut_node.py` | task | **有效性收口（四组汇聚之后、evidence_guard 之前）**：按 `InvalidRpt`/`InvalidOrigin` 把不在本次审核范围内的维度统一改写为空结论 `{"label":...,"status":"","details":[]}`（**格式与原审核结果完全一致，不新增 `skipped` 等任何属性**，汇总展示「未执行」）——`InvalidRpt.status∈{1,2}` → 除 `originContextAudit`/`originDateAudit`/`originTepAudit` 外的全部维度置空；`InvalidOrigin` 不可用（`status=1`，或 `status=0` 但全部 `itemStatus=1`）→ 多源分组维度（originNoAudit/originStdAudit/originDevAudit/originJudgAudit/entrustContextAudit/entrustParamAudit/entrustSampleAudit/rptDateAudit/rptDataAudit）与 `originContextAudit` 置空；fileItem 粒度部分无效 → 剔除分组结果中 `itemStatus=1` 的 fileIndex 对应 fileItem 并按剩余项重算顶层 status。标记有效时原样透传 | - | - |
| evidence_guard | `nodes/evidence_guard_node.py`（逻辑在 `nodes/_evidence_guard_helper.py`（`rptDataAudit` 由 `nodes/_result_guard.py` 专用复核：details 只保留不通过项，数值实际一致 / 原文无证据的条目不成立直接剔除并重编 index、重算 status）） | task | 审核结论复核闸门（纯代码，零 LLM 调用）：消费 8 路审核结果 JSON + `reportText`，执行三项最小改动——**① 空 diff 熔断**：把条目的对比对解析出来（`将X误写为Y`/`X应为Y`/`cover vs system`/`value`），两侧归一化后完全相同即判「差异不存在」，一律驳回；**② 结论—依据一致性复核**：R1 摘要含「与其他页一致/无格式错误」等肯定语义却判不通过 → 驳回；R2 依据方向与结论相反 → 驳回；R3 命中能力边界词（无法判定/手写/图片/文本层无法）→ 降级「待确认」并改归类 `人工复核`；R4 错别字解析不出对照对 → 降级；R5 字段缺失无定位信息 → 降级；**③ 全文聚类替代基准值比对**：对页眉/报告编号/页脚按「页 → 值」做频次聚类，单簇即证明全文一致并驳回该字段的「不一致/错别字」类不通过项（附「N 页一致」证据），多簇则以最大簇为主流值、输出离群页清单与 diff。动作三态 `keep/downgrade/reject` 全量留痕到 `guardReport`，统计到 `guardStats`；**分组结果（含 fileItem）逐份复核后重组、顶层 status 重取各份最差，fileItem 为空时退化为整份复核并保留原 status/reason**；修正后的各审核结果同名覆盖写回，供 `summary_audit` 直接消费 | - | - |
| summary_audit | `nodes/summary_audit_node.py` | task | 汇总 15 个子维度审核结果（**8 路原始记录侧分组结果先经 `collapse_grouped_payload` 折叠为单份形态**——details 注入 fileIndex/fileName、状态取各份最差——再复用原解析逻辑），直接输出各结束节点变量（**不再输出 `finalReport`**）；若入参 `reportNoConflict=True`，在最前面直接返回「报告编号不唯一」阻断结论（`totalResult`/`rptNoAudit`/`InvalidRpt`），不再聚合 12 个维度；文档内容格式审核合并原始记录侧 `originContextAudit` 与报告侧 `rptContentAudit` 的问题清单（状态取最差）；`originTepAudit`（环境条件温湿度审核，原 `tepAudit`）由 `record_crosscheck` 输出、此处**原样透传**，并通过 `_merge_env_dim` 直接构成「原始记录一致性审核」子维度的问题数与待确认项（`originRecordAudit` 三方比对结果已删除，该子维度现只反映温湿度结论；不再派生语言类结论）；**报告内容格式审核结果（`rptContentAudit`）与报告上下文一致性审核结果（`rptContextAudit`）合并后统一由 `rptContextAudit` 输出**（`summary_audit` 内 `_merge_content_audit` 实现：按 `KIND_ORDER` 13 类固定槽位聚合，编号不一致/字段不一致取上下文侧、其余 11 类取格式侧，命中→具体结果+不通过、未命中→`未发现`+通过，`status` 任一行不通过即不通过，不添加内部标识字段；`rptContentAudit` 不再作为结束节点变量）；**跳过维度展示「未执行」**：`_dim_status` 对 `status` 为空字符串且无 issues 的维度返回「未执行」（有效性短路置空的空结论，不计通过/不通过/待确认、不进问题数与 pending；正常维度不会产出空 status，改动安全）；**一致性审核全量列出（本轮）**：①「原始记录仪器一致性审核」（`DIM_ORIGIN_INSTRUMENT`）独立成子维度，明细取 `originDevAudit` 全量（含一致项），issues/pending 只取不一致/待确认行，「仪器适配与超期审核」只保留报告侧 `rptDevAudit`（避免同一问题重复计数）；②「原始记录标准一致性审核」（`DIM_ORIGIN_STANDARD`）= `originStdAudit` + `originJudgAudit` 全量明细合并（行内 `reviewContent` 标注「检测依据/判定依据」，status 取最差），判定依据不再并入「原始记录一致性审核」（该维度只反映温湿度）；③ 各一致性维度解析结果统一携带 `details`（全量、含一致项）供展示层使用，`issues`/`pending` 仍只含差异与待确认，`totalResult` 的「类/处」统计口径不变 | - | - |


**类型说明**: task(task节点) / agent(大模型) / condition(条件分支) / looparray(列表循环) / loopcond(条件循环)

**注意**：10 个审核节点（rpt_cover_audit（报告封面） / origin_format_audit（原始记录内容格式，含错别字与语言逻辑审核） / rpt_format_audit（报告内容格式，含错别字与语言逻辑审核） / rpt_context_audit（报告上下文一致性） / entrust_consistency / record_crosscheck / origin_date_logic_audit（原始记录日期逻辑） / rpt_date_logic_audit（报告日期逻辑） / coding_audit / qualification_audit；`standard_audit` 已改为纯数据组装节点，不计入审核节点）及其前置取数节点（coding_rule_fetch / lims_fetch_instrument / lims_fetch_standard / qualif_scope_fetch / cover_lims_fetch）全部在主图注册，画布上可见；**10 个透传节点**（4 个分发 `stage_*_split`、1 个单线占位 `stage_*_link`、1 个超级步对齐 `stage_*_sync`、4 个真汇聚 `join_*`）不做任何数据加工，命名与保留理由见「节点命名约定与透传节点说明」。

### 子图清单
| 子图名 | 文件位置 | 功能描述 | 被调用节点 |
|-------|---------|---------|-----------|
| chunk_loop_graph | `graphs/loop_graph.py` | **分片扫描列表循环子图**：`ChunkLoopState`（cacheKey/batchCount/batchIndex/issues/scannedChunks/failedChunks/coveredChars/errors）逐批次推进，每个批次内用 4 线程并发调用大模型审核该批分片，逐片归一 field/type/scope（非法值按关键词兜底）、单批失败不影响整体（记录错误并累计 failedChunks）；条件边「继续/结束」控制循环 | `chunk_scan`（主图普通节点内部 `chunk_loop_graph.invoke`，禁止直接把子图 add_node 到主图） |
| 子图配置注入 | 同上 | 子图节点同样从 `config.metadata.llm_cfg` 读取模型配置：`chunk_scan_node` 从主图 `add_node` metadata 取出 `llm_cfg` 后以 `{"metadata": {"llm_cfg": ...}}` 传给子图，禁止在节点内硬编码配置路径；同时按 `batch_count * 2 + 10` 自适应设置 `recursion_limit`（默认 25 会在超长报告批次数 > 24 时误报 `GraphRecursionError`） | - |

### 主图 DAG 结构（graph.py）
【入参预处理 → 入参校验（菱形）→ 报告数据提取 → 编号抽取前置闸门 → 源数据提取 → 两侧并行分出】
- param_normalize(**入参预处理**，图入口，纯代码)：开始节点 `testName` 中的中划线 `-` 替换为 `/` 后同名回写全局，再 → input_validate
- input_validate(入参校验，菱形 condition 节点)：校验必填项 reportfiles/lyName（hasCover 非必填、不参与校验）；通过后 → stage_source_split，失败后 → END
- stage_source_split(**源数据提取**)：入口后即分发，扇出两路并列
  - 报告侧：extract_inputs(**报告数据提取**，产出 reportText/reportLibrary 与关联键 reportId) → number_extract(**报告编号抽取**) → structured_extract
  - 报告侧旁路：extract_inputs → cover_extract(**报告封面抽取**)
  - 原始记录侧：origin_input_extract(**原始记录数据提取**，按文件分组产出 originTexts（fileName/fileText）+ originLibrary)
- number_extract(**报告编号抽取**)：产出统一变量 reportNo/entrustNo/taskNo/sampleNo；报告编号多值不再中断流程，按首个编号继续审核，由 summary 输出「已按首个编号继续审核，请人工确认」提示
  - 报告侧：structured_extract(报告基础数据抽取 + **报告入库 report_records**，复用编号抽取产物) ∥ cover_extract(报告封面抽取，产出 coverData)
    → report_extract_group(汇聚：编号权威回填 + 封面缺失字段回填，单条 list 边收拢三路)
  - 原始记录侧：origin_input_extract(**原始记录数据提取**，按文件分组产出 originTexts（fileName/fileText）+ originLibrary)
    → **并行两兄弟（同层，结构化抽取在最左）**：aux_structured_extract(原始记录基础数据抽取，同时产出仪器清单) ∥ record_origin_no_extract(原始记录编号)
    → record_extract_group(透传汇聚，单条 list 边收拢)
→ report_extract_group / record_extract_group / entrust_basic_extract **三侧同层并列**汇聚到 validity_filter（委托单侧为 stage_source_split → entrust_extract → entrust_basic_extract；分册分页连续性只记录到 reportPartsStatus，不阻断流程） →

三侧汇聚：report_extract_group / record_extract_group / entrust_basic_extract → validity_filter（按 InvalidRpt/InvalidOrigin 清空不参与审核的输入）→ 四类分组（封面取数已后置，不再作为全局前置阻塞）

四类审核分组透传节点（每个分组作为 validity_filter 的直接子节点并行执行）：[stage_basic_split]、[stage_multi_split]、[stage_compliance_split]、[stage_qualification_link] →
各分组向下分发到子维度审核分支：
- validity_filter → 四类分组并行：① [stage_basic_split → [origin_format_audit → stage_origin_basic_sync, doc_slice → {cover_lims_fetch → rpt_cover_audit → stage_rpt_cover_sync ∥ (chunk_scan → issue_reduce → {rpt_format_audit ∥ rpt_context_audit})} → join_rpt_basic（封面分支经 stage_rpt_cover_sync 补齐超级步，与格式/上下文同批触发）] → join_basic]；② stage_multi_split / ③ stage_compliance_split / ④ stage_qualification_link 各自独立汇聚（基础信息审核拆为原始记录侧与报告侧两个子分组，再总汇聚；报告侧的长文档分片审核链路先切分片、再分片扫描、再融合裁决，最后由格式审核与一致性审核消费分片结论，二者互不消费对方结果、**同层并行**，省掉一次串行整篇大模型调用；封面取数与分片扫描同批并行，LIMS 慢/超时不再拖慢正文链路）
- stage_multi_split → [origin_date_logic_audit → record_crosscheck, entrust_consistency → stage_multi_entrust_sync, rpt_instrument_audit → rpt_standard_audit, rpt_date_logic_audit → rpt_data_audit]（四条并列分支，各支单出边；末尾由单条 list 边汇聚到 join_multi，结论由 summary 汇总进 `totalResult`）
- stage_compliance_split → [coding_rule_fetch→coding_audit, rpt_instrument_assemble→lims_fetch_instrument, standard_audit→lims_fetch_standard]
- stage_qualification_link → report_seal_fetch → qualif_scope_fetch → [qualification_audit]
→ 15 个子维度审核结果先按分组收拢：基础信息→join_basic、多源数据→join_multi、合规性→join_compliance，资质分组为单链故直接取链尾 qualification_audit → 四者以单条 list 边单次汇聚 → validity_shortcut(有效性收口：被短路维度改写为空结论，格式不变) → evidence_guard(审核结论复核闸门) → summary_audit → END（**「审核结果网页展示」节点、资质分组对齐占位节点 stage_qualification_sync 均已删除，工作流以 summary 为终节点**）
- **统一编号变量**：number_extract 节点从编号抽取结果中取首个非空值，分别输出 `reportNo`（报告编号）/`entrustNo`（委托编号）/`taskNo`（任务编号）/`sampleNo`（样品编号）四个统一变量；需要报告编号的节点（structured_extract / cover_lims_fetch）统一使用 `reportNo`，不再各自解析编号明细
- **编号取值链路（方案2，本轮）**：取值优先级统一为 **「编号抽取节点（候选表 + 文首标题块兜底 + 锚点模型）> 封面 coverData > 报告基础数据（正文）」**。
  - `number_extract` 内部新增**文首标题块（封面区）规则兜底**（`_head_number_values`，复用封面节点的 `head_block` 截取口径 + 四类「标签:值」正则），顺序为「候选表 → 文首块 → 锚点模型」，前三者命中的类别不再送模型（0 token）；修复「封面能抽到报告编号、编号抽取为空」的链路断层。
  - `report_extract_group` 新增 `_merge_numbers_by_priority`，按优先级合并四类编号并**回写** `reportNo`/`entrustNo`/`taskNo`/`sampleNo` 与 `reportNoData`（编号合规审核 `coding_audit`、印章取数 `report_seal_fetch`、LIMS 封面取数 `cover_lims_fetch` 读的都是这两个出口），兜底来源留痕写入 `reportData.numberSources`；
  - 保持既有契约：`reportData` 的编号权威回填**仍只用编号抽取节点的值**（编号抽取为空时不重建 `numberDetail`，`test_graph_contract` 已锁定），封面/正文兜底值只作用于对外的四类编号与 `reportNoData`。
- **抽取链路成本优化（本轮）**：
  - `number_extract` 改为**候选表优先**：读 `reportCandidates.fields` 中确定性解析的编号候选，「候选已命中 + 原文无该类标签行（真实未标注）」视为已定论，四类全部定论时**跳过模型调用（0 token）**；只有存在标签但候选缺失/需补抽时才调用模型，且候选值恒被并入结果并参与冲突判定（提升页眉/封面多值冲突召回）。输出新增 `numberExtractStatus{status,message,source(candidates/llm/mixed),numberCount}`
  - `cover_extract` 档位由 `pro` 收敛为 `lite`，`max_completion_tokens` 8000→1500（输入仅首页约 3000 字 + 13 字段，实测封面字段无损失；截断有 `_repair_truncated_json` 兜底）
  - **`cover_extract` 封面判定加固（本轮）**：原「首 3000 字 + 命中 ≥2 条特征即封面」易误判（首页是目录/声明/正文数据表 → 判无封面而整类审核被跳过；正文数据页有「报告编号+工程名称」→ 被判成封面），改为**逐页规则打分 + 择优候选页 + 模型规则互校 + 冲突二次复核 + 规则回填**（`_cover_detect_helper.py`，`SCAN_PAGE_LIMIT=6`/`MAX_CANDIDATES=3`/`STRONG_COVER_SCORE=6`）；`coverStatus` 新增 `recheckUsed`/`candidatePages`/`judge{candidatePage,ruleScore,ruleVerdict,positives,negatives,reason,recheck,ruleFillFields}` 留痕；`hasCoverSource` 新增 `model_recheck`/`rule_confirmed`；无可复核候选页但规则强证据（≥6 分）时按有封面保守处理并用文首标题块回填字段（实测 `检测报告.docx`：原「无封面→封面审核整类空转」变为判有封面、回填 5 字段、封面审核实际比对）；仅在冲突/低置信时多一次调用，命中路径成本不变
  - **`cover_extract` 无页标记长文档漏判修复（本轮）**：`split_pages` 只认「【第N页】」标记，docx / 页脚无「第X页 共Y页」的报告会被**整份当成一页**，送模片段截前 3000 字必然混入「第1部分 检测过程记录」「检测结论…」→ 命中提示词反向特征 R3/R5 → **真实封面被判成正文页（实测 40 页 / 120 页报告：`hasCover=否`、字段 0，封面审核整类空转）**。修复三处：① `pick_candidates` 在 `hasPageMarker=False` 时只把文首 `head_block()`（标题块，遇「第N部分/第N章/一、1.」等正文分界即停，兜底 40 行）作为候选片段，并输出 `headSliced` 留痕；② `_HEAD_BLOCK_END_RE` 增补「第N部分/第N章/第N节/正文/检测过程/原始记录/试验过程」分界；③ `_TITLE_LINE_RE` 允许标题前业务修饰词（「建设工程质量检测报告」「混凝土结构实体强度检测报告」判为独立标题行），同时负向排除「详见/参见/依据…」引用句。SP 同步收敛：R5 明确「封面区块内单行『检测结论：…满足要求』属封面摘要字段，不得据此判非封面」，1.3 冲突规则改为「连续多行结论叙述」才优先判非封面；P0 标题支持中英文（Test Report / Inspection Report / Test Certificate）。`STRONG_COVER_SCORE` 6→5，与 `rule_verdict` 的 cover 条件（score≥5 且 ≥3 条正向证据）对齐，避免规则已判 cover 却被阈值卡住。`_HEAD_FIELD_RES` 补齐英文标签（Report No / Project Name / Client / Testing Unit / Issue Date / Sample / Specification / Manufacturer / Test Category），取值改为「首个非空分组」。实测：40 页报告 `否/0 字段 → 是/6 字段`，120 页 `否/0 → 是/5`，短中文 `rule_confirmed 兜底 → 模型直判有封面`，英文封面由 `0 字段` 变为模型直判 + 规则回填；单测见 `src/tests/test_cover_detect.py`
  - `structured_extract` 输出新增 `structuredExtractStatus{status,message,filledFields,candidateCoverage}`；`_FIELD_MAP` 已删除恒等映射（engName/formDate/receiveDate 改由 `_STR_FIELDS` 只做类型收敛），避免「剔除后原样写回」的无意义往返
  - 两个新增状态字段名**刻意不叫 `extractStatus`**（编号/结构化分支与 `cover_extract` 并行，同名字段会触发并行写冲突，`test_graph_contract` 会拦截）
  - `report_extract_group` 新增**封面 vs 正文编号一致性留痕**：两者都非空且归一化后不同 → 写入 `reportData.numberConflict`（封面回填仍只在报告侧为空时生效）
  - **`cover_extract` 判定与抽取解耦（本轮）**：修复「报告没有封面却单独审了封面报告编号」。根因是判无封面后仍被三处兜底改写：① `decide_verdict` 的 `rule_confirm`（规则分≥5 → 翻成有封面）；② 模型自述「不确定」直接按有封面；③ 文本缺失/异常/非法 JSON 的 `fallback` 按有封面；随后 `_fill_head_fields` 从文首标题块把 `reportNo` 回填进 `coverData`，下游便按封面字段审了报告编号。本轮统一为：**判定为封面才抽取，判否（含不确定/复核仍非封面/降级）→ `coverData={}`、`hasCover=否`**，删除 `rule_confirm` 与 `STRONG_COVER_SCORE` 用法（复核只用于找回漏掉的封面），`hasCoverSource` 收敛为 `model`/`model_recheck`/`model_uncertain`/`fallback`；`cover_audit` 新增 `hasCover` 入参并在非「是」时短路输出 `rptCoverAudit=""`；`summary_audit` 在封面结论为空时不生成「封面内容审核」子维度（不再出现「未执行」占位）；SP 同步收紧「isCover=false 禁止输出任何字段键（含 reportNo）、不确定等价于非封面」。回归点：`report_extract_group` 的封面字段回填仅在 `isCover=true` 时生效（无封面不再用文首同名值兜底），`numberConflict` 仅在真有封面时产生
  - **`cover_extract` 单页报告误审封面修复（本轮，实测 BGLQ07241101）**：单页 PDF（1 页检测报告）同样带 `【第1页】` 标记，而旧 `pick_candidates` 用 `len(split_pages(text)) > 1` 判断「有无页标记」，单页文档因此被当成「无页标记文档」→ 候选片段被 `head_block()` 截成文首标题块（标题+报告编号+工程名称+委托单位），模型只看得到表头，必然判封面（实测 `hasCover=是`、10 字段、`规则分=6`），触发 LIMS 封面取数 + 封面审核并产出假的「不一致/不通过」。修复两处：① `has_page_marker` 改为**按是否命中页标记**判断（`PAGE_MARKER_RE.search`），单页 PDF 不再被标题块截断，整页参与打分（正文数据表负向证据才能生效）；② 新增 `detect_single_page_body()` 护城河——`hasPageMarker=True` 且 `pageCount==1` 且该页有正文证据（数据表/正文页码/结论句式 ≥2 类，或 ≥1 类且 ≥800 字，或页文本 ≥1500 字兜底表格类报告）→ 判「无独立封面页」，**不调用大模型**、`coverData={}`、`hasCover=否`、`hasCoverSource=single_page_guard`，封面取数/封面审核随之跳过（真的只上传了封面页的短单页不受影响，实测 85 字纯封面仍按原链路审封面）。回归点：`doc_slice` 不再跳过单页报告的首页，格式审核覆盖到该页正文；单测见 `src/tests/test_cover_detect.py`（单页正文报告/超长单页/单页封面 三例）
- **LLM 结果缓存**：`_llm_helper.call_review_llm` 内置结果缓存，键 = md5(model + 渲染后 sp + 渲染后 up)，落 `/tmp/llm_cache`，提示词/模型一改自动失效；环境变量 `LLM_CACHE_ENABLED=0` 可关闭、`LLM_CACHE_DIR` 可改目录。重跑/重试不再重复计费
- **知识库入库去重（第二批）**：`store_knowledge_doc` 入库前按「去空白后的文本 sha256」查台账表 `knowledge_ingest_ledger`（`content_hash` / `doc_title` / `doc_ids` / `hit_count` / `last_seen_at`），命中直接复用历史 doc_ids、跳过向量化；台账读写异常一律降级为「按未入库处理」。关闭开关 `KNOWLEDGE_DEDUPE_ENABLED=0`，表名可用 `KNOWLEDGE_LEDGER_TABLE` 覆盖。
- **分片并发与预筛阈值可配（第二批）**：`CHUNK_BATCH_SIZE`（默认4）、`CHUNK_BATCH_WORKERS`（默认6，原4）、`PRESCREEN_MIN_MEANINGFUL_CHARS`（默认80）、`PRESCREEN_MIN_INFO_DENSITY`（默认0.35）。
- **输出预算收敛（第二批）**：JSON 审核类配置 `max_completion_tokens` 8000 → 3000；结构化抽取类 8000 → 4000；`chunk_scan` 保持 4000、预筛 600、槽位视觉 200（实测单次输出最大仅约 1.7KB，远低于新预算）。
- **抽取入口防御**：`extract_inputs` 中知识库入库、候选装配、多列表格页探测、页级质量自检均改为 try/except 降级（`reportText` 为主产物，辅助能力失败不再让报告侧入口整体失败）
- **抽取职责合并（方案B）**：原 `standard_extract`（检测依据标准）节点已合并入 `structured_extract`；封面判断与字段抽取已**再次拆分为独立节点 `cover_extract`**（编号唯一时与 `structured_extract` 并列，报告侧两路并行），`structured_extract` SP 已删除封面章节与 `coverData` 输出
- **报告入库前置**：报告入库（report_records 表）已合并入 `structured_extract` 节点，失败时记录警告并继续；原始记录入库节点（`aux_db_store`）已删除（原始记录不再写 `original_record_records` 表）
- **关联键 reportId 归属**：现已改由公共上游 `extract_inputs`（报告数据提取）唯一产出（`RP` + 报告文本 md5 前16位，跨进程稳定），下游**只读不写**——`structured_extract`（入库 `report_id`）与 `aux_structured_extract`（顶层输出 `reportId`，已不挂在 originRecordData 下）读到同一个值；`number_extract` 不再产出 reportId。**注意：任何与产出节点同层的并行节点都不能再写 reportId，否则触发 `InvalidUpdateError: At key 'reportId'`**
- **并行结构（现状）**：`input_validate` 通过后 → `stage_source_split`（源数据提取）→ 两路并列：报告侧 `extract_inputs` → `number_extract ∥ structured_extract ∥ cover_extract` 三路并行，与 原始记录侧 `origin_input_extract`（再并行「原始记录基础数据抽取/ 实验数据 两并列」）；报告编号多值不再分流；`structured_extract` 不消费编号（编号为暂定值），权威编号在 `report_extract_group` 回填
- **并行汇聚硬约束（实测）**：①**同一父节点**下的多个并行子节点必须用**一条**汇聚边 `add_edge([子1, 子2], 汇聚节点)` 收拢，分别 `add_edge(子i, target)` 会被校验器拒绝；②**不同父节点**的分支**不要**混在同一条 list 边里（会被判为“同一父节点多分支”），但它们可以各自独立 `add_edge` 连到同一个目标。当前实现：各侧先用 `report_extract_group` / `record_extract_group` 收拢本侧兄弟，委托单侧由 `entrust_extract → entrust_basic_extract` 串行终结，再以**一条**三入边共同指向 `validity_filter`
- **条件边约束（实测）**：同一源节点若要扇出到多个目标，不能复用同一个 path 函数（报 `Branch with name ... already exists`），需为每条条件边定义独立的 path 函数
- 全局前置取数：`input_validate → stage_source_split → { [extract_inputs → number_extract ∥ structured_extract ∥ cover_extract] ∥ [origin_input_extract → aux_structured_extract ∥ record_origin_no_extract] }`，报告侧/原始记录侧各经 group 透传、委托单侧经两级抽取后三路汇合于 `validity_filter`；报告编号多值不改变路径（按首个编号继续）

- **并行写键归属（报告侧）**：`extract_inputs` 之后 `number_extract` / `structured_extract` / `cover_extract` 三路并行，三者写键互不重叠：编号抽取只写四类编号统一变量与 `reportNoData`；基础数据抽取只写 `reportData`（编号为暂定值）/`dbStoreResult`；封面抽取只写 `coverData`/`coverStatus`（重叠会触发 `InvalidUpdateError`）；封面字段向 `reportData` 的回填**统一在汇聚节点 `report_extract_group` 执行**
- **无封面处理（hasCover=否）**：`hasCover` 由 `cover_extract` 自行判定产出（开始节点入参不参与判断）：判定无封面时 `coverStatus=no_cover`、`cover_lims_fetch` 不调 LIMS（`coverLimsStatus.status=skipped`）、`cover_audit` 直接输出 `rptCoverAudit={"status":"跳过","skipped":true,"comparisons":[],"reason":...}`；`summary_audit` 对 `skipped=true` 的封面维度展示「跳过」且**不计入 pending**（`_cover_status`/`_pending_list`/`cover_dim` 三处已适配）；因此「基础信息审核」不会因封面被拉成「需确认」。编排（`graph.py` 边）保持不变
- **并行写键归属（原始记录侧）**：`aux_structured_extract` **单节点写** `originBaseData`（正则先验与模型输出已在节点内合并；`equipmentCodes` 已移交「报告仪器数据组装」节点，`equipmentList` 已删除，均不再写出，避免与合规性分组同名键重复赋值）；`record_origin_no_extract` 只写 `originNo`/`originNoData`。两者**同层并行**，写键互不重叠，严禁同时写同一个全局键（会触发 `InvalidUpdateError`）。**`originRecordData` 合并视图已删除**：`record_extract_group` 改为纯透传四个分组字段 + 派生 `checkDate`/`standardCodes`，保证并行安全且下游读取键稳定。仪器一致性比对在 `rpt_instrument_audit` 逐份进行（各份 `fileData.equipment` vs 报告 `reportData.equipment`）
- **原始记录细项抽取设计（逐份化）**：`record_origin_no_extract` 与 `aux_structured_extract` 并行且互不依赖——aux 对每份 fileText 单独抽取基础数据填 `originBaseData`（分组），编号节点对每份 fileText 单独抽取五类编号填 `originNoData`（分组），**结果均不跨文件合并**。两者均基于按文件分组的 `originTexts`（`List[OriginRecordText]`）独立抽取，读取统一走 `nodes/_origin_texts.py` 的 `join_origin_text` / `read_origin_texts`（内部解 `cache://` 引用），知识库兜底按 fileIndex 精确取对应 libraryId；编号结果按文件分组接入 `coding_audit` 逐份审核，与报告编号同规则（编码规则中未含该类规则时不审）
- 四类审核分组为**透传节点**：4 个一级分组节点（stage_basic_split/stage_multi_split/stage_compliance_split/stage_qualification_link）不做聚合，仅作为 validity_filter 的子节点向下分发到各自的子维度审核分支；其中 `stage_basic_split` 直接扇出原始记录侧（`origin_format_audit`）与报告侧（`doc_slice` 起始链路）两条分支，各自经审核后由 `stage_origin_basic_sync`/`join_rpt_basic` 汇聚到 `join_basic`（原 `stage_origin_basic_link`/`stage_rpt_basic_link` 两个子分组占位节点已删除，减少 2 个节点与 2 条边）；各子维度审核节点全部在主图注册，画布上可见
- 合规性审核分组内为三条并行分支：① coding_rule_fetch → coding_audit；② rpt_instrument_assemble（报告仪器数据组装，报告仪器编号）→ lims_fetch_instrument（仪器台账取数 + 有效性映射，输出 `rptDevAudit`：label + status(通过/不通过) + details[{index,reviewContent,checkDate,validityDate,subStatus(有效/无效),summary}]，任一设备无效即不通过，无数据按通过处理）；**仪器超期/适配判定已不再由主图执行**（有效性只取 LIMS `measureStatus`，不做有效期与检测日期的超期推算），报告侧仪器一致性仍在多源分组的 `rpt_instrument_audit`；③ standard_audit（报告标准数据组装，报告 `testDate`/标准编号）→ lims_fetch_standard（标准台账取数 + 有效性映射，输出 `rptStdAudit`：label + status(通过/不通过) + details[{index,reviewContent,checkDate,standardStatus,subStatus(有效/无效),summary}]，任一标准无效即不通过，无数据按通过处理）；三者汇聚到 join_compliance。**平台 DAG 校验器要求同一汇聚点的并行分支长度一致**，调整分支长度时需同步其他分支
- 多源数据审核分组为**四支并列**（各支均为单出边，不存在二次汇聚）：① `origin_date_logic_audit`（原始记录日期逻辑审核）→ `record_crosscheck`（温湿度逻辑审核）；② `entrust_consistency` → `stage_multi_entrust_sync`（委托单样品信息一致性审核）；③ `rpt_instrument_audit`（原始记录仪器一致性审核）→ `rpt_standard_audit`（原始记录标准一致性审核）；④ `rpt_date_logic_audit`（报告日期逻辑审核）→ `rpt_data_audit`（报告结果一致性审核）。四支的**末尾节点**（`record_crosscheck` / `stage_multi_entrust_sync` / `rpt_standard_audit` / `rpt_data_audit`）必须放进**同一条 list 边**汇聚到 join_multi——平台校验器不允许「同一分发节点的直接子节点与更深层节点混在同一条汇聚边」，也不允许某节点存在两条最终再次汇聚的分支；因此每支都串一个节点后再汇聚（`rpt_data_audit` 的旧透传节点 `stage_multi_data_sync` 已删除，改由 `rpt_date_logic_audit` 承接其末端）
- LIMS 仪器/标准数据分别由 `lims_fetch_instrument` / `lims_fetch_standard` 获取：仪器侧输出 **`rptDevAudit`**（label=仪器有效性审核 + status(通过/不通过) + details 逐台明细，有效性取自 LIMS `measureStatus`，无数据/接口失败按通过处理、失败原因仅记运行日志），标准侧输出 **`rptStdAudit`**（label=标准有效性审核 + status(通过/不通过) + details 逐条明细，有效性按 standardStatus 判定：0 现行 / 2 待废止 有效，1 待实施 / 3 已废止 无效，未识别按有效；异常/空数据按通过处理并仅记运行日志）；`checkDate` 由两个报告侧组装节点并行写入（`GlobalState.checkDate` 为 `Annotated[str, _prefer_non_empty_text]`，非空优先：报告侧取不到日期时保留原始记录侧已写入的检测日期，避免 LIMS 取数丢日期）
- **委托单数据（改为用户上传文件 + 模型抽取，不再调 LIMS 委托单接口）**：开始节点上传的委托单文件经 `entrust_extract`（PDF 按页/OCR 兜底解析全文 → `entrustTexts`，长文本落 /tmp 缓存引用）→ `entrust_basic_extract`（大模型抽取 24 个标准字段 → `entrustData`，供 entrust_consistency / stage_multi_entrust_sync / record_crosscheck 消费）。委托单有效性标记 `InvalidEntrust` 两处写入：① `input_validate` 未传委托单文件时写 `{"status":"0","message":"未获取到委托单"}`（不终止）；② `entrust_basic_extract` 在传了文件时裁决——文本为空 / 模型未抽到数据 / 全为占位符 / 缺必填字段〔工程名称、委托单位、委托日期、检测项目〕任一 → `{"status":"2","message":"委托单无效"}`，抽出有效数据 → `{"status":"0","message":"正常"}`；**未传文件时透传 ① 的文案不覆盖**。位置：stage_source_split → entrust_extract → entrust_basic_extract → validity_filter → 四类分组（全局前置，因委托单被多组共享）
- 入口仅 `extract_inputs`；报告/委托单/原始记录的知识库存入在 extract_inputs 内完成，报告数据库入库在 structured_extract 完成；原始记录入库节点已删除，aux_structured_extract 与 entrust_basic_extract 完成后资料即就绪，之后进入审核阶段

### 原始记录按文件分组与逐份审核（批次4，重要）

**分组数据模型（state.py，均定义在 GlobalState 之前）**：

| 模型 | 字段 | 产出节点 |
|---|---|---|
| `OriginRecordText` | fileIndex / fileName / fileText（全文或 `cache://doc/origin<i>/<sha256前24位>` 引用，4000 字符阈值，读取统一走 `nodes/_origin_texts.py` 的 `join_origin_text`/`read_origin_texts` 解引用）/ hasText / error | origin_input_extract |
| `OriginBaseDataItem` | fileIndex / fileName / fileData（recordNo/engName/sample/archivesName/testResults/detectionStandards/judgStandards/equipment/testDate（试验日期单点）/detectionDate（检测日期单点）/detectionStartDate、detectionEndDate（检测日期时间段）/ageDate（龄期）/formDate（成型日期）/recordDate（记录日期）；**testResults 不截断**）/ **valid（该份是否有效，默认 True）/ validReason（无效原因，空串=有效）** | aux_structured_extract |
| `OriginNoDataItem` | fileIndex / fileName / fileDataNo（originNo/reportNo/entrustNo/taskNo/sampleNo） | record_origin_no_extract |
| `OriginLibraryDoc` | fileIndex / fileName / libraryId（每份原始记录一份入库文档；知识库兜底按 fileIndex 精确取，不扁平串数据） | origin_input_extract |

**统一分组结果形态（`nodes/_file_item.py`）**：所有原始记录侧审核结果输出为 JSON 字符串，内部含 `fileItem` 数组——`{"label":..., "status":各份最差, "fileItem":[{"fileIndex","fileName","itemStatus","details"/其余字段原样}]}`；`worst_status` 取最差（不通过 > 待确认/需确认/无法判定 > 通过）；`build_grouped_result` 组装、`is_grouped_payload` 判定、`collapse_grouped_payload` 折叠为单份形态（details 注入 fileIndex/fileName）供汇总侧复用原解析逻辑。

**逐份审核节点（9 个，仅原始记录侧）**：origin_format_audit（内容格式）/ origin_date_logic_audit（原始记录日期逻辑）/ record_crosscheck（温湿度）/ entrust_consistency（委托单一致性）/ rpt_instrument_audit（仪器一致性）/ rpt_standard_audit（检测与判定标准一致性）/ rpt_data_audit（结果一致性）/ coding_audit（编号合规，原始记录侧）。**报告侧不逐份**：多份报告文件由 `merge_report_parts` 合并成一份审核，报告侧结果禁止 fileItem。

**配套改造**：`record_extract_group` 改为纯透传（不再产 `originRecordData` 合并视图，该字段及 9 个旧 Input 引用、平铺 `originNo` 均已删除）；`summary_audit` 入口对 8 路分组结果先 `collapse_grouped_payload` 折叠再复用原汇总逻辑；`evidence_guard` 的 `_guard_payload` 对分组结果逐份复核后重组 fileItem、顶层 status 重取最差，fileItem 为空时退化为整份复核并保留原 status/reason（**`originNoAudit` 例外**：复核后剔除 reason 与文件级 status，`itemStatus` 由 details 重算）；`qualification_audit` 改从 `originBaseData` 取首份非空 fileData。

### 节点命名约定与透传节点说明（本轮变更）

**命名约定**（画布节点 id 与函数名、文件名一致）：

| 命名 | 含义 | 产生数据 | 数量 | 清单 |
|---|---|---|---|---|
| `stage_*_split` | 一对多**分发**（扇出） | 否 | 4 | stage_source_split / stage_basic_split / stage_multi_split / stage_compliance_split |
| `stage_*_link` | 单进单出**阶段占位**，链路上的画布锚点 | 否 | 1 | stage_qualification_link（原 stage_origin_basic_link / stage_rpt_basic_link 已删除） |
| `stage_*_sync` | **超级步对齐占位**，让不同深度的分支同层汇合 | 否 | 3 | stage_origin_basic_sync / stage_multi_entrust_sync（资质分组单链，原 stage_qualification_sync 已删除）/ stage_rpt_cover_sync（对齐报告封面分支） |
| `join_*` | **真汇聚**，等待全部分支完成，防止并行分支重复执行 | 否 | 4 | join_basic / join_multi / join_compliance / join_rpt_basic |

> `join_*` 与 `stage_*` 的本质区别：`join_*` 承担**执行语义**（LangGraph 只在"同一超级步"合并分支，跨深度分支若各自连边会让下游重复执行），不能当空节点删除；`stage_*` 只承担**画布可读性**。

**分组示意（自上而下）**：

```
input_validate
└─ stage_source_split
   ├─ extract_inputs ─┬─ number_extract ─────┐
   │                  ├─ structured_extract ─┼─ report_extract_group ───────────────┐
   │                  └─ cover_extract ──────┘                                      │
   ├─ origin_input_extract ─┬─ aux_structured_extract ────┐                          │
   │                        └─ record_origin_no_extract ──┴─ record_extract_group ───┤
   └─ entrust_extract → entrust_basic_extract ───────────────────────────────────────┴─ validity_filter
├─ stage_basic_split
│  ├─ origin_format_audit → stage_origin_basic_sync ────────────────────────────────┐
│  └─ doc_slice                                                                     │
│       ├─ chunk_scan → issue_reduce → rpt_format_audit ─┐                          │
│       │                            └→ rpt_context_audit┼─ join_rpt_basic ─────────┴─ join_basic
│       └─ cover_lims_fetch → rpt_cover_audit → stage_rpt_cover_sync ─┘
├─ stage_multi_split → (origin_date_logic_audit → record_crosscheck) ∥ (entrust_consistency → stage_multi_entrust_sync) ∥ (rpt_instrument_audit → rpt_standard_audit) ∥ (rpt_date_logic_audit → rpt_data_audit) → join_multi
├─ stage_compliance_split → (coding_rule_fetch→coding_audit) ∥ (rpt_instrument_assemble→lims_fetch_instrument) ∥ (standard_audit→lims_fetch_standard) → join_compliance
└─ stage_qualification_link → report_seal_fetch → qualif_scope_fetch → qualification_audit（单链，链尾直接参与汇聚）
join_basic ∥ join_multi ∥ join_compliance ∥ qualification_audit → validity_shortcut → evidence_guard → summary_audit → END
```

**为什么保留这些透传节点**（成本已量化）：
- 纯函数执行耗时：13 个节点合计约 **0.01 ms**；LangGraph 每节点调度/状态合并为毫秒级 → 对单次审核（数十秒~数分钟）影响 <0.1%，**不是性能问题**；
- 保留收益：画布分组语义清晰、日志有阶段锚点、后续新增子维度有现成挂载点；
- 代价：节点数 50、边 67，画布连线较密 —— 通过上表的前缀约定消解理解成本。

**本轮清理的死字段与占位模型（重要，别回退）**：
- 删除：`sourceDataExtractDone`（GlobalState 唯一真正进入状态的标记字段）、`basicGroupResult`/`multiGroupResult`/`complianceGroupResult`/`qualificationGroupResult`、`basicGroupDone`/`multiGroupDone`/`complianceGroupDone`/`qualificationGroupDone`，以及原始记录侧/报告侧 4 个 `*Result`/`*Done` 变体，共 14 个只写不读字段；13 个透传节点的 `*Output` 类同步删除，收敛为**一个共享模型 `StagePassOutput`**（字段 `stage`）。
- **框架约束（实测踩坑）**：LangGraph 1.0 用「节点返回值类型的注释键集合」判定返回值合法性，**空 Pydantic 模型（无任何字段）会直接抛 `InvalidUpdateError: Expected dict, got`**。所以 `StagePassOutput` 必须保留 `stage` 这一个占位字段，不能删成空类。
- **为什么不会冲突**：`stage` 不在 GlobalState 中，节点写入时会被图按输出键过滤（已用最小图验证：并行写未入状态的键不报错、不落状态）。契约测试 `test_parallel_branch_outputs_do_not_conflict` 已按「只统计 GlobalState 字段」的口径修正，并由 `test_stage_pass_output_not_in_global_state` 守住「`stage` 不得进 GlobalState」这条红线。

**不要做的事**：① 不要把 `join_*` 当装饰删除；② 不要为了"结构清爽"把四类分组改成子图 —— 子图在画布上只显示一个方块、内部不可见，排障与演示都更差。

## 明细输出策略与字段存在性口径（统一契约，2026-02 定稿）

### 1. 明细输出策略登记表（details 是否保留通过项）

**公共契约（默认）**：`details` 不做过滤，允许「全通过 / 全不通过 / 部分通过部分不通过」三种形态，条目按审核单元逐条输出。

**例外清单（仅保留不通过/不一致项，必须在此登记，理由均为防前端与 checkpoint 膨胀）**：

| 维度 | 策略 | 限制实现位置 |
|------|------|-------------|
| `rptDataAudit` | 仅不通过项 | `rpt_data_audit_node` 只 append 差异行 + `_result_guard` 过滤 |
| `originContextAudit` | 仅不通过项 | `evidence_guard._apply_fail_only` |

**按「审核项」全量输出的维度（同类问题合并为一条，不论是否通过都列出）**：

| 维度 | 输出形态 | 实现位置 |
|------|---------|---------|
| `rptContextAudit`（报告基础信息审核） | 按审核项固定全量铺行：13 类 = 格式审核 11 类 + 上下文一致性 2 类（编号不一致 / 字段不一致），**不论是否通过都占一行、顺序固定**；`reviewContent`=审核项、`reviewValue`=命中→该审核项下全部具体结果 / 未命中→`未发现`、`summary`=命中→`发现N处…需修订后复核` / 未命中→`未发现该类问题`；`status/subStatus` 取值为 通过/不通过/待确认（任一行命中即不通过；无命中但有待确认行则为待确认） | `summary_audit._merge_content_audit`（13 槽位固定聚合）；上下文侧见 `context_audit._build_context_payload`、格式侧见 `_audit_kind_group.build_content_audit_payload` |

- 例外维度即使 `details=[]` 也必须返回**规范化结构**（`index` 从 1 连续、键齐全、`status` 与明细一致），不得回吐原始串。
- 新增维度若需列入例外，必须同步修改本表与 `evidence_guard_node.FAIL_ONLY_FIELDS`。

### 2. 字段存在性三态（四态）判定

统一实现：`nodes/_field_state.py`（纯逻辑）+ `_evidence_guard_helper.find_field_row_state()`（原文行定位）。

| 状态 | 定义 | 判定结果 |
|------|------|---------|
| `absent` | 文档中不存在该字段标签/表头 | 不判定，视为通过，**不输出条目**（严禁写成"字段缺失"） |
| `blank` | 有字段标签但取值为空串/纯空白 | **判不通过**（"字段存在但空白未填写"） |
| `placeholder` | 取值为 `/` `\` `／` `＼` `—` `无` | 不判定，视为通过，不输出条目 |
| `value` | 有实际取值 | 按维度业务规则判定 |

> 一致性比对类维度（`originStdAudit` / `originJudgAudit` / `originDevAudit` / `entrust*` / `rptCoverAudit` / `rptDataAudit`）中，`blank`（有栏位但未取到值、抽取到空白串、未抽到值）一律判**待确认**（数据缺失无法比对），仅两侧都有值且不同才判"不一致"。

- **空字符串绝不属于占位符**（`_NA_TOKENS` 已移除空串），必须走 `blank`；
- 抽取层（`structured_extract` / `aux_structured_extract`）对**全部抽取字段**在 `fieldState` 中输出三态；`record_origin_no_extract` 输出 `fileDataState`；两者均以原文行定位计算（不依赖模型自述）；
- **行定位优先防误伤**：抽取值为空但原文行内有真实取值（模型漏抽）→ `value`，不得误判 `blank`（`compute_field_states` / `_number_states` 均已按 行值非占位符→value、行值为空→blank、行值为占位符→placeholder、无标签→absent 判定）；
- **编号存在性双通道**：`record_origin_no_extract` 还要求模型输出顶层 `present` 声明（五类编号 bool），行定位失效（表格类文档）时以声明兜底——声明存在但无取值→`blank`，声明不存在→`absent`，已抽到取值时取值优先（`_number_states(declared=)`）；
- 审核层（`coding_audit` 与 4 个内容/封面/上下文审核 prompt）按上表判定；
- **缺失类幻觉拦截**：`origin_format_audit` 在 LLM 产出条目后调用 `drop_absent_blank_items(items, 原文)`（`_evidence_guard_helper`），凡「字段缺失 / 存在但空白未填写」类条目其栏位标签（含括号别名、顿号拆分）在该份原文中不存在 → 剔除并按条目重算 status（条目清空则该份转通过）；标签真实存在的 blank 条目保留判不通过；
- 兜底层只做条目内自洽归一（占位符不得判缺失），不做原文 absent 降级（避免误伤原始记录独有字段）。

### 工作流输出变量（结束节点，已按命名规则分组）

输出结构收敛为 **7 个顶层变量**（`GraphOutput`，由终节点 `output_group` 收拢，组内保留原字段名）：

| 顶层变量 | 类型 | 组内字段 |
|---------|------|---------|
| `rptReview`（报告审核） | `RptReviewGroup` | `rptCoverAudit` / `rptNoAudit` / `rptStdAudit` / `rptDateAudit` / `rptContextAudit` / `rptDevAudit` / `rptQualificationAudit`（7 个「rpt 开头 + Audit 结尾」，对外统一为 JSON 字符串；**`rptDataAudit` 暂不纳入分组输出**，仍由 `summary` 计算并保存在 `GlobalState`） |
| `originReview`（原始记录审核） | `OriginReviewGroup` | `originNoAudit` / `originStdAudit` / `originContextAudit` / `originDateAudit` / `originDevAudit` / `originJudgAudit` / `originTepAudit`（7 个「origin 开头 + Audit 结尾」） |
| `entrustReview`（委托单审核） | `EntrustReviewGroup` | `entrustContextAudit` / `entrustParamAudit` / `entrustSampleAudit`（「entrust 开头 + Audit 结尾」） |
| `totalResult` / `InvalidRpt` / `InvalidOrigin` / `InvalidEntrust` | `str` | 无分组归属，保留顶层不动（顶层共 7 个变量；`InvalidEntrust` 为委托单有效性标记，由 `input_validate`（未传文件时）与 `entrust_basic_extract`（文件抽取裁决）产出，无效时三个委托单一致性维度输出 skipped；`DateAudit`/`InvalidQual`/`inputError` 均已删除，日期逻辑问题统一看 `rptReview.rptDateAudit`，资质结论看 `rptReview.rptQualificationAudit`） |

数据流：`summary_audit_node` 产出扁平结论 → `output_group_node` 按上表搬运到三组 → `END`。**下游调用方取值路径变更**（如 `rptCoverAudit` → `rptReview.rptCoverAudit`）。以下为各变量明细说明（均指组内/顶层同名字段）：

| 输出变量 | 来源审核维度 |
|---------|------------|
| rptCoverAudit | 封面内容审核：JSON 字符串 `{"label":"报告封面审核","status":"通过/不通过/待确认","comparisons":[{"field","cover","system","matched"}]}`（固定带 `label=报告封面审核`）；`matched` 取 一致/不一致/待确认 |
| rptNoAudit | 报告侧编号（报告/委托/任务/样品编号）编码审核：JSON 字符串 `{"label":"报告编号合规性审核","status":"通过/不通过","details":[{"index":1,"reviewContent":"委托编号","reviewValue":"RFJA…","subStatus":"通过/不通过","summary":"说明"}]}`，**每类编号一条（通过项也输出）**；规则缺失/大模型失败/无编号 → `status=通过` + `details=[]`（原因仅写日志）；`originNoAudit` 仍为旧 fileItem 分组结构（暂未改造） |
| originNoAudit | 原始记录编号编码审核（**fileItem 分组**）：JSON 字符串 `{"label":"原始记录编号合规性审核","status":"各份最差","fileItem":[{"fileIndex","fileName","itemStatus","details":[{"Summary","match","type","value"}]}]}`；由 coding_audit 对每份原始记录的 fileDataNo 逐份审核，仅含不通过项（编号字段**存在但值为空白 → 判不通过**「字段存在但为空白未填写」；字段**不存在**或取值为占位符 `/` `\\` `／` `＼` `—` `无` → 判通过、不输出条目）；规则缺失 → 待确认+reason（fileItem 为空），无有效原始记录 → 输出空 |
| rptStdAudit | **标准有效性审核结果**（`lims_fetch_standard`＝画布节点「标准数据获取(LIMS)」输出，字符串化 JSON，固定带 `label=标准有效性审核`、`status(通过/不通过)`）：`details[{index,reviewContent(标准名称（标准号），名称与标准号相同时不重复),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary}]`；LIMS 台账每项标准一条明细；0现行/2待废止→有效，1待实施/3已废止→无效，未识别或空→有效（按确认口径）；任一无效→不通过；LIMS 无数据/接口失败→通过且 details 为空，失败原因仅写运行日志（原 test_date/standard_codes/standards/standard_review/lims_status/reason/overall_summary 已全部删除） |
| originStdAudit | **原始记录标准一致性审核**（`rpt_standard_audit` 节点输出，**details 契约的 fileItem 分组** JSON，固定带 `label=原始记录检测标准一致性审核`）：顶层 `status`(通过/不通过，各份最差) + `fileItem[{fileIndex,fileName,itemStatus(通过/不通过),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致),summary}]}]`，逐份比对各份原始记录与报告的 `detectionStandards`（多个标准逐条生成明细，按标准号对齐；原「无法判定/待确认」归一为 一致/通过） |
| rptDataAudit | **报告结果一致性审核**（多源数据审核分组第 4 支 `rpt_data_audit` 输出，**扁平 details** JSON `{label:"报告结果一致性审核", status:"通过/不通过", details:[{index, reviewContent(样品（检测参数）), rptReviewValue(报告结果), originReviewValue(原始记录结果（文件名）), subStatus(通过/不通过), summary(不通过原因)}]}`）：**details 只保留不通过项（属「明细输出策略登记表」例外项，防前端/checkpoint 膨胀）、index 从 1 连续，无顶层 summary、无 fileItem 分组**；报告结果行只抽一次，各份原始记录结果行抽取后**合并比对**（同一样品+检测参数全局唯一，跨文件取值括注各自文件名）；无原始记录时比对报告结果与「按报告内分项值重算的平均值」，`originReviewValue` 留空、重算值写入 `summary`；**结果行完全抽取不到 / 原始记录全部不可解析 → 直接判 `通过` 且 `details=[]`**；纳入 `totalResult` 计数与证据复核 |
| rptDateAudit | 报告日期逻辑审核（**扁平 details** JSON，固定带 `label=报告日期逻辑性审核`：`{label, status(通过/不通过，取各条最差), details[{index(全局连续序号), reviewContent(日期逻辑规则名称), reviewValue(实际日期对，来源于原始记录时标注「（原始记录《文件名》）」), subStatus(通过/不通过), summary(不通过原因；通过项固定「日期先后逻辑符合要求」)}]}`；**拿报告日期逐份与各份原始记录的日期比对 R1-R8 公共规则，并按报告检测日期形态追加检测日期规则（单点 R9-R12 / 区间 R13-R18）**，试验日期优先取该份原始记录、缺失才回落报告，明细按序号连续拼接，两端日期都可解析的规则才输出；无原始记录时按报告+委托单审一次并把明细放顶层 details；**原 fileItem/audited_dates/date_sources/rules/suggestions/tsummary 字段已删除**；原派生变量 `DateAudit`（`subStatus=不通过` 的问题清单）已随本次改动删除） |
| originDateAudit | 原始记录日期逻辑审核（**fileItem 分组** JSON，固定带 `label=原始记录日期逻辑性审核`：顶层 status（各份最差）+ fileItem[{fileIndex,fileName,itemStatus,details[{index,reviewContent,reviewValue,subStatus,summary}]}]；**逐份只看该份原始记录自身**的 `testDate`/`detectionDate`/`detectionStartDate`/`detectionEndDate`/`formDate`/`ageDate`/`recordDate`，规则 O1-O8（含「试验日期落在检测日期区间内」与「成型日期加龄期等于试验日期」），不引用报告与委托单日期、不跨文件合并；规则所需日期缺失或无法解析时该条跳过、不判不通过；details 全量含通过项，subStatus 仅 通过/不通过，reviewValue/summary 不带来源标注；无原始记录时为空字符串；归入 `originReview`） |
| originContextAudit | 原始记录内容审核（含错别字与语言逻辑，**fileItem 分组**）：JSON 字符串 `{"label":"原始记录内容审核","status":"各份最差","fileItem":[{"fileIndex","fileName","itemStatus","details":[{"index","reviewContent","reviewValue","subStatus","summary"}]}]}`；`origin_format_audit` 对每份原始记录文件单独审核，无效原始记录文件该份按通过处理并留痕 |
| rptContextAudit | **报告上下文一致性审核 + 报告内容格式审核（含错别字与语言逻辑）的合并结果（唯一输出变量）**：JSON 字符串 `{"non_compliant_items":[{"aNo","field","match","summary","type"}],"status","total_count"}`；`format_audit` 输出 `rptContentAudit`、`context_audit` 输出 `rptContextAudit`（两者格式相同：`non_compliant_items` + `status`），由 `summary_audit` 节点经 `_merge_content_audit` 合并（按 13 类固定槽位聚合、`status` 任一行不通过即不通过）后**覆盖写回 `rptContextAudit`**，不添加内部标识字段；`rptContentAudit` 不再作为结束节点变量输出 |；**对外明细按「审核项」固定全量输出：13 类审核项（格式审核 11 类 + 上下文一致性 `编号不一致`、`字段不一致`）不论是否通过都占一行、index 顺序固定；`reviewValue`=命中→该类全部具体结果 / 未命中→`未发现`；`summary`=命中→`发现N处…需修订后复核` / 未命中→`未发现该类问题`；`status/subStatus` 仅通过/不通过**
| rptDevAudit | 「仪器获取(LIMS)」输出（JSON 字符串，**仅三个字段**）：`label`(=仪器有效性审核) + `status`(=通过/不通过，由 `details` 推导) + `details[{index,reviewContent(仪器名称（仪器编号）),checkDate,validityDate,subStatus(有效/无效/空串),summary}]`；**subStatus 允许空字符串**＝未取得判定结论（LIMS 接口失败 / 部分或全部设备未返回检定数据 / 状态非空但无法识别）：该台设备仍输出明细，subStatus=""，summary 分别为「LIMS 台账未提供检定状态」「LIMS系统未返回有效检定数据」，空结论不计入不通过（不阻断）；以报告侧 equipmentCodes 为主键遍历，LIMS 未返回的设备同样出行。原附加字段 `test_date`/`equipment_codes`/`equipment`/`lims_status`/`overall_summary`/`reason` **已全部删除**，取数失败原因仅记录运行日志 |
| originDevAudit | 原始记录仪器一致性审核（**fileItem 分组**）：JSON `label`(=原始记录仪器一致性审核) + 顶层 status（各份最差）+ `fileItem[{fileIndex,fileName,itemStatus,matched,orgDev,rptDev,summary,reason}]`，matched=一致/不一致/无法判定；逐份比对各份 `fileData.equipment` 与 `reportData.equipment`，不再含适配性/有效期组合口径 |
| originJudgAudit | **原始记录判定标准一致性审核结果（`rpt_standard_audit` 节点输出，details 契约的 fileItem 分组 JSON，固定带 `label=原始记录判定标准一致性审核`）**：顶层 status(通过/不通过) + `fileItem[{fileIndex,fileName,itemStatus(通过/不通过),details[{index,rptReviewValue(报告侧判定依据标准文本),originReviewValue(原始记录侧判定依据标准文本),subStatus(一致/不一致),summary}]}]`，逐份对各份 `judgStandards` 经 `tools/std_basis.basis_equal` 判定整体一致性并按多值拆条生成明细；**任一侧缺失或两侧均缺失 → 该份 `一致`/`通过`（原「无法判定」归一）**。汇总节点折叠后按 `judg_branch` 计入问题数（orgJudg 非空 → 原始记录一致性审核，否则 → 标准适配及废止审核） |
| tepAudit | **原始记录一致性审核的环境条件（温度/湿度）审核结果，由 `record_crosscheck` 输出**：`List[TepAuditItem]`（每条含 `label=温湿度逻辑性审核` + `fileIndex`/`fileName`，字段 `status/temp_required/temp_actual/temp_match/temp_lower_limit/temp_upper_limit/humidity_*/temp_summary/humidity_summary/standard_source`），一文件一条；`status ∈ {通过, 不通过, 需确认}`，取不到温湿度实际值或检测依据条款中的要求时 `*_match=null` 且不做判断（`需确认`），多时段记录取最差 |
| rptQualificationAudit | **资质范围审核结果（`qualification_audit` 输出；内部 `GlobalState` 为 dict，对外 `output_group` 序列化为 JSON 字符串）**：`{"label":"资质范围审核","status":"通过/不通过","details":[{"index","reviewContent":"领域/检测项目/检测参数","reviewValue":"LIMS 报告印章值","subStatus":"通过/不通过","summary"}]}`；`reviewContent` 由「入参 `lyName`/入参 `testName`/报告检测参数（检测参数→检测内容→检测项目/鉴定项目 三级兜底）」拼接（三段来源见节点表 `qualification_audit` 行；领域名称仅展示、判定仍按印章映射领域，参数已两级去重且兜底值照常参与判定，领域与检测项目允许重复），`reviewValue` 取 `limsSealData`（按领域取 `sealInfo.domainSeals`，缺失回落全部印章）；**仅参数确实超资质判 `subStatus=不通过`**，印章取数失败/M27 无有效印章/资质范围无数据/参数未抽取/待确认/规则未定义等数据缺失无法判定场景一律 `通过` 并在 `summary` 留痕；`status` 任一子项不通过即 `不通过`（`details` 为空时兜底一条通过明细） |
| entrustContextAudit | **委托单基础信息一致性审核**（`entrust_consistency` 输出，**扁平 details** JSON：`label`(=委托单基础信息一致性审核) + `status`(通过/不通过) + `details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致),summary}]`）：仅覆盖 **5 项基础信息字段**（工程名称、委托单位、建设单位、施工单位、监理单位）；检测项目/检测参数 2 项见 `entrustParamAudit`，样品信息 10 项见 `entrustSampleAudit` |
| entrustParamAudit | **委托单检测项目参数一致性审核**（同为 `entrust_consistency` 输出，与 `entrustContextAudit` 完全同构的扁平 details JSON：`label`(=委托单检测项目参数一致性审核) + `status`(通过/不通过) + `details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致),summary}]`）：覆盖 **2 项**（检测项目、检测参数），details 按「原始记录份数 × 字段」平铺、`index` 从 1 连续；与 `entrustContextAudit` 各自独立判定 `status` |
| entrustSampleAudit | **委托单样品信息一致性审核**（`stage_multi_entrust_sync` 输出，与 `entrustAudit` 同构的**扁平 details** JSON：`label`(=委托单样品信息一致性审核) + `status`(通过/不通过) + `details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致),summary}]`）：覆盖 **10 个样品信息字段**（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期），按「原始记录份数 × 字段」平铺、`index` 全局连续；三方（报告/原始记录逐份/委托单）逐项比对，整侧缺失写「报告/原始记录/委托单文件不存在」并按一致处理，字段级缺失写「未提取到」判不一致，三方皆无不产出；**某份原始记录完全未提供样品信息（现场检测等无样品记录，`sample` 为空）→ 该份文件各字段写「未提供样品信息（文件名）」并按一致处理、不产出问题**（`_entrust_compare.build_details(sample_missing_same=True)`，仅本节点开启） |
| InvalidOrigin | 原始记录有效性标记（**fileItem 分组** JSON）：无原始记录 → `{"status":"1","message":"未获取到原始记录"}`（不含 `fileItem`）；有记录 → `{"status":"0","message":"正常","fileItem":[{"fileIndex","fileName","itemStatus":"0"|"1","itemMessage":无效原因|""}]}`（`itemStatus`：0=正常 / 1=该文件无效；任一份有效与全部无效的顶层相同，全部无效由 itemStatus 全为 1 表达）；**判定口径**：无可读正文，或抽不出检测数据与样品信息（`sample`/`testResults` 任一缺失即无效，OR 口径；模型返回 `valid=false` 时优先沿用模型原因）；**由 `record_extract_group` 定稿产出**（依据 `aux_structured_extract` 逐份落盘的 `valid`/`validReason`），`origin_format_audit` 只消费透传；`status=0` 时多源数据审核分组全部节点 + `origin_format_audit` 跳过（fileItem 粒度部分无效只跳过对应文件），被跳过维度由 `validity_shortcut` 置空结论、汇总展示「未执行」 |
| InvalidRpt | 报告有效性标记（JSON 字符串）：`{"status":"0","message":"正常"}` 正常 / `{"status":"2","message":"报告文件无效"}` 无效（空文本、全部带页码页正文可见字符 <15 且非图表页、无页标记剥离页标记后可见字符 <20，或文本 <20 字且结构化无内容；部分页空白不判整份无效，详见变更记录「空白报告页识别」）/ `{"status":"1","message":"未获取到报告文件"}` 入参未传报告文件（`input_validate` 输出，**不再终止流程**）；**由 `report_extract_group` 在三侧汇聚（`validity_filter`）之前定稿**（复用 `format_audit._report_valid` 同口径），`format_audit` 保留兜底判定；`status=0` 时仅保留 `originContextAudit`/`originDateAudit`/`originTepAudit` 三个维度，其余维度由 `validity_shortcut` 置空结论、汇总展示「未执行」 |
| totalResult | 四类审核总结论 + 问题总数 |

注：`reportUrl` 已删除（审核结果网页展示节点移除，`GlobalState`/`GraphOutput` 均不再包含该变量）；`finalReport` 亦已删除（`GlobalState`/`SummaryAuditOutput` 均不包含该变量），汇总结论直接由各维度输出字段与 `totalResult` 承载。

### 技能使用
- extract_inputs 文本提取兜底（多级降级）：`_extract_text`(文本层)→ 图片则 `_ocr_image`(多模态OCR)；文档类型(PDF/DOCX)则 `_fetch_doc`(FetchClient, fetch-url技能)→ 页面图片 `_ocr_images`(多模态OCR)；无扩展名 URL 直接对原URL多模态识别，保证文本非空可入库
- extract_inputs 统一知识库存入使用知识库技能（KnowledgeClient）：报告/委托单/多份原始记录分别导入 `coze_doc_knowledge` 数据集，输出 reportLibrary/entrustLibrary/originLibrary
- number_extract / structured_extract / cover_extract / aux_structured_extract（一次调用产出基础数据+仪器清单）/ cover_audit / origin_format_audit（含错别字与语言逻辑） / format_audit（含错别字与语言逻辑） / context_audit / rpt_instrument_audit / rpt_standard_audit / coding_audit 使用大语言模型技能，模型 `doubao-seed-2-0-pro-260215`
- cover_lims_fetch 调用 LIMS 取数工作流（按 `LIMS_ENV` 选择 `lims_http_request_test_v1` / `lims_http_request_prod_v1`，默认 prod，type=3，input 固定为 `{"reportCode": 提取到的报告编号}`）获取 LIMS 系统封面数据并字段化；`reportCode` 由节点内 `_to_report_code(reportNo)` 映射（全角转半角、去噪前缀、去空白，`reportCode` 入参非空时优先使用）；cover_audit 不再直连工作流，改为"代码字段级比对（fieldDiff）+ 大模型出结论"
- coding_rule_fetch 双通道获取编码规则：通道1 调用资源库编码规则检索工作流 `number_rules_search_v1`（workflow_id=7696039798683680819，入参 lyName=领域名称【来自工作流开始节点输入参数 lyName】，出参 output=规则原文，常量 `CODING_RULE_WORKFLOW_ID` 定义于 `nodes/coding_rule_fetch_node.py`）；通道2 兜底检索工作区 `coding_rules` 数据集（KnowledgeClient）；lyName 为空时跳过通道1（其入参必填）；获取结果与失败原因记录在 coding_rule_status，编码审核跳过时透出具体原因
- `lims_fetch_instrument` / `lims_fetch_standard` 分别调用 LIMS 取数工作流（按 `LIMS_ENV` 选择 test/prod，默认 prod；type=1 仪器 / type=2 标准）获取 LIMS 仪器/标准数据，仪器侧输出 `rptDevAudit`（label + status(通过/不通过) + details 逐台映射 `measureStatus`/`measureValidityDate`）、标准侧输出 `rptStdAudit`（label + status + details，按 standardStatus 判定有效性）。仪器出参取 `dev` 字段、标准出参取 `std` 字段（均为 JSON 字符串）内的 `data` 列表
- `report_seal_fetch` 调用 LIMS 取数工作流（按 `LIMS_ENV` 选择，默认 prod；type=6，input 固定为 `{"reportCode": 报告编号}`（reportCode 由 reportNo 映射））获取报告印章信息，出参按 `seal`/`reportSeal`/`stamp`/`data` 候选键解析（JSON 字符串自动反序列化），输出 `limsSealData`（List[str] 印章文本列表）
- 其余审核维度（entrust_consistency/record_crosscheck/date_logic/instrument/standard/qualification）为代码化节点（task），基于结构化字段做确定性比对；date_logic 已改为日期逻辑审核（R1-R5 规则引擎，输出 `rptDateAudit`），成型/收样日期由 structured_extract 抽取（`formDate`/`receiveDate`），缺失时从 `reportText` 正则兜底；qualification 因 lims_system_fetch 删除而失去 LIMS 参考数据，已加空数据守卫降级（跳过）；上下文一致性审核（context_audit）改为大模型节点（agent）
- 文本/图片提取使用 `utils.file.file.FileOps.extract_text` 文档解析能力；多模态OCR与图片识别用大语言模型视觉能力
- structured_extract 使用数据库技能（Supabase SDK），将报告结构化数据写入 `report_records` 表（失败时记录警告并继续，不阻断后续审核）
- agent 节点公共工具位于 `nodes/_llm_helper.py`（call_review_llm / parse_json_response）和 `nodes/_knowledge_helper.py`（resolve_document_text：统一按"已解析文本 > 知识库"获取文档内容；fetch_full_text_from_knowledge 为内部子步骤）；平台工作流调用统一走 `nodes/_workflow_runner.py`（run_coze_workflow：重试+超时+缓存+日志），LIMS 封装在 `nodes/_lims_system_helper.py`
- 代码化审核公共工具位于 `nodes/_audit_utils.py`
- **编号位数确定性校验位于 `nodes/_code_length.py`**：`split_sections(rule_text)` 按 `【编号类型】` 切分规则原文；`parse_allowed_lengths(section)` 解析「共X位」基准位数 + 特殊情况说明的声明变体（`X位完整示例` / `特殊情况下会有X位` / `可能有X位` / `位数则是X位`）+ 全部示例值长度，取并集为合法位数集合；`allowed_lengths_by_type(rule_text)` 返回 `{类型: 集合}`；`check_length(allowed, value)` 返回 `pass/fail/unknown`（位数口径=**含分隔符的总字符数**，解析不出时返回 unknown，绝不判不通过）。规则文本无 `【类型】` 分段（知识库兜底通道）时不解析、长度不判定，仍交大模型
- 问题合并公共工具位于 `nodes/_issue_merge_helper.py`（normalize_page 页码归一 / typo_pair 错字解析 / merge_language_items 语言类按类聚合 + `_suppress_typo_duplicates()` 错别字优先的跨类型去重）
- **统一字段适配层位于 `nodes/_canonical.py`**（配合 `assets/canonical_fields.json` 字段注册表）：把报告/原始记录/委托单三套异构字段映射为同一套 canonical 字段（19 个维度），提供归一化值（比对用）与原文值（展示用）、缺侧/不可比识别、三态判定（一致/疑似不一致/不一致）。核心 API：`to_canonical(side, data)`、`compare_canonical_field(dimension, canon_by_side, key)`、`compare_date_logic(canon_by_side)`。**注意**：注册表放 `assets/` 而非 `config/`，因为平台会把 `config/*.json` 当作大模型配置校验（缺 config/sp/up 会构建失败）；`_config_path()` 按 `assets/ → config/mappings/ → config/` 顺序探测。

### 抽取层结构增强（P0，坐标与完整性修复）
- **PDF 表格网格抽取**（`_layout_extract_helper._fields_from_pdf_grid`）：对「命中章节关键词（工程概况/仪器设备/检测依据…）或存在 ≥2 个孤标签行」的页（`_pdf_table_page_numbers`，复用以抽取文本不重复解析 PDF，上限 `PDF_TABLE_MAX_PAGES=30`）跑 `pymupdf.find_tables(strategy="lines")`，按**行列坐标**装配字段，替代原来「按基线排序的线性文本」；`_merge_grid_rows` 区分两种表形——表头列模式（仪器名称/型号/唯一性编号 按列聚合，附加 `表格记录:表头/…` 整行记录）与「项目/内容」标签-值模式。实测示例报告字段数 8→29，仪器三行「名称/型号/编号」配对 100% 正确。`extract_table_fields` 现为「网格优先 + 文本层兜底补候选」，docx 路径不变。
- **`match_field` 容错**：① 有序子序列兜底（`_is_ordered_subsequence`，要求两侧长度 ≥4、长度差 ≤3），使水印/OCR 插入杂字的表头（「唯 性编号」→「唯性编号」）仍能命中「唯一性编号」；② 相似度兜底（`difflib.SequenceMatcher` 相似度 ≥0.8，两侧长度 ≥4），覆盖水印杂字插到表头任意位置（「唯性编号一」）；③ **收紧首两字规则**：原「首两字相同即命中」会让「检测日期 / 检测类别 / 检测项目」互撞并取到别的字段的值，现要求长度差 ≤1 且相似度 ≥0.7（保留「线路长度 / 线路长约」容错）。
- **页级内容完整性**（`_input_extract_helper._supplement_low_content_pages`）：不再只看总字符数（`MIN_PAGED_TEXT_LEN=20` 会让「文字层只剩页眉页脚」的扫描件误判为有文字层），改为按页判断——单页去空白字符 <`PAGE_TEXT_MIN_CHARS=120` 且位图覆盖 ≥`PAGE_IMAGE_MIN_RATIO=0.45`，且（字符 <`PAGE_OCR_FORCE_CHARS=40` 或命中 `PAGE_OCR_KEYWORD_RE`）才对该页定向 OCR 回填；单份上限 `PAGE_OCR_MAX_PAGES=8`，图注型照片页不送 OCR。
- **片段裁剪去噪与边界对齐**（`_anchor_helper`）：`_demote_repeated_lines()` 把重复 ≥3 次的页眉/页脚/水印行只保留首次（示例报告「报告编号」178 次 → 3 次）；`_safe_head/_safe_tail` 按行/页边界截断，杜绝「标签在片段尾、值在片段外」的跨片段错配；`build_anchor_text(include_kv=True)` 新增「标签+空白+值」「a | b | c」锚点，把不带冒号的表格字段行纳入；超预算时 `_round_robin_by_page()` 按页轮转而非 `break`，后段页码不再整段丢失；锚点只在中段（头尾之间）检索，避免同一字段重复送。示例报告片段 18528 → 7777 字符（占原文 12.0%），结构形式/层数/仪器/签字等字段全部保留。
- **字段级回验 `nodes/_verify_helper.py`**：`verify_fields(data, source_text)` 把抽取值逐字回查原文（`SourceIndex` 去空白归一 + 每个字符所属页码），产出 `{路径: {value, verified, page}}` 与 `summary{checked/verified/unverified/pass_ratio/unverified_fields}`；组合值按 `；、\n` 拆段分别回验；日期做写法归一（`2026-02-26` ↔ `2026年2月26日`/`2026/02/26`/`20260226`）；派生字段（`reportId`/`reportDate`/`numberDetail`/`dbStoreResult`，由工作流计算生成）不计入命中率（`summary.skipped`）。结果写入 `GlobalState.reportDataMeta` 与 `StructuredExtractOutput.reportDataMeta`，供审核侧把「未命中」的值降级为待确认（识别错配/幻觉，不再当不合规）。回验失败不阻断抽取。
- **回归测试**：`src/tests/test_extract_structure_p0.py`（8 项：表头列模式配对、标签-值两列、水印表头归一、候选表格页筛选、片段去重与边界、回验命中/幻觉与页码、日期归一与派生字段跳过、同前缀字段互斥）。

### 抽取-审核链路 P1/P2/P3（候选表映射、覆盖率闭环、三态审核）
- **字段候选装配 `nodes/_field_assembler.py`（P1 核心）**：`FIELD_LABELS` 定义 19 个目标字段的报告别名；`build_candidates(text, table_fields, tables)` 用三条零成本通道产出「目标字段 → 候选值（含 page/source/label）」——① `_collect_kv_lines` 扫「标签：值」「标签＋多空格＋值」「孤标签承接下一行」（后者收紧为精确别名 + 值 ≤30 字 + 值内无其它别名 + 行内别名命中 <2，避免双列排版错位）；② 表格网格列值（`tables[].headers/rows`）；③ 表格键值。另预装配 `equipment`（名称/型号/编号**同行**配对）、`testUsers`（姓名/证书/职称/岗位）、`judgStandards`（**仅**取「判定依据/评定依据/验评依据/验收依据/判定标准/评定标准/合格标准/评价标准」标签窗口内的标准编号）、`detectionStandards`（标准编号正则，并**跳过**判定依据标签窗口，避免两类依据串栏）；`_match_field` 对含判定类标签且不含检测类词的候选直接归入 `judgStandards`；`judgStandards` 已加入 `ARRAY_FIELDS`（不参与跨字段去重）。`_value_acceptable` 做类型合理性校验（日期字段必须可解析、编号字段须含字母数字、纯符号值丢弃）；`_resolve_cross_field_duplicates` 按来源可信度（table > table_kv > kv > fuzzy_kv > fuzzy）消解「同一串文本落在多个字段」的错位，日期/短值不参与。
- **映射式抽取（替代「在碎片里找字段」）**：`render_prompt(candidates)` 把候选压成 TSV「编号 字段 原标签 值 页码」+ 数组 JSON；`config/structured_extract_llm_cfg.json` 的 `up` 改为 `{{candidates}}` + `{{reportText}}`，`sp` 增加「候选表优先 / 禁止改写候选值 / 必须给 evidence 编号」规则；`structured_extract_node` 正文片段预算降为 `head 2400 / anchor 3000 / tail 600`（候选表已承载字段值）。示例报告入模 18528 → 6040 字符（其中候选表 1299、片段 4741）。
- **候选编号回填 `apply_evidence(data, candidates, evidence)`**：模型只允许引用候选编号，值最终取自候选（原文逐字）——完全一致不动；互为片段以候选为准；硬冲突回填候选并记录冲突字段；日期字段保留模型归一写法（`2026-02-26` 不退回 `2026年2月26日`）。冲突写入日志，`evidence` 键在 `_SPECIAL_KEYS` 中被剔除，不进入结构化结果。
- **覆盖率闭环（P2，全规则、0 token）**：`augment_missing(text, result, table_fields)` 对 `coverage.missing` 中的字段做别名模糊补抽；`_fuzzy_match_field` 从严三级（先正常匹配 → 去通用后缀后核心相等 → 核心等长相似度 ≥0.66 → 核心互为子串且长度差 ≤1），并取最长别名命中，避免「检测鉴定人→检测单位」这类误配。缺失字段仍由模型在给定片段内补，规则层不发起额外调用。
- **页级 OCR 缓存（P2）**：`_input_extract_helper._ocr_page_cached(ctx, file, page_no, digest)` 以「文件 sha1 + 页码 + dpi」为键缓存到 `/tmp/page_ocr/{digest}_{dpi}_{page}.txt`，同一报告重审/补审 OCR 成本为 0（缓存只存文本，不存图片）。
- **平台工作流统一出口（P2）**：`nodes/_workflow_runner.run_coze_workflow(workflow_id, parameters, timeout, attempts, cache_ttl, cache_scope)` 统一承担「超时 → 失败重试+线性退避 → 成功结果缓存 → 结构化日志」；默认 `WORKFLOW_TIMEOUT_SECONDS=30 / WORKFLOW_MAX_ATTEMPTS=2 / WORKFLOW_CACHE_TTL_SECONDS=300`（环境变量可覆盖，0 关闭缓存）。调用方：`_lims_system_helper._call_lims_workflow`（scope=lims，LIMS_* 变量覆盖）、`coding_rule_fetch_node`（scope=coding_rule）、`qualif_scope_fetch_node`（scope=qualif_scope）。节点内不再各自重试（`cover_lims_fetch`/`report_seal_fetch` 的 `_RETRY_TIMES` 已移除），避免「节点重试 × 出口重试」指数放大日志与耗时。
- **LIMS 两路取数并行（P2）**：`report_extract_group/record_extract_group → entrust_fetch` 与 `→ cover_lims_fetch` 并列，再由列表边 `["entrust_fetch","cover_lims_fetch"]` 汇聚到 `stage_basic_split/stage_multi_split/stage_compliance_split/stage_qualification_link`。封面只需报告编号，不再等委托单取数完成，省一次网络往返（超时场景最多省一个超时周期）。
- **原始记录侧入口加固（P2）**：`origin_input_extract_node` 逐文件 try（单份失败只跳过并记录失败/无文本序号）、多文件时写入 `【原始记录文件N】` 边界标记（防下游抽取跨文件串页）、知识库入库 try/except 降级（`store_knowledge_doc` 异常不再中断原始记录侧）。
- **审核三态（P3）**：`_field_assembler.field_state(field, candidates, value, text)` 返回 `ok / mapped_missing / unreadable / absent`；`format_audit_node._candidate_field_state(labels, candidates, report_text)` 把该判定接入 `_resolve_layout_missing`：候选表已解析到值而报告此处为空 → `mapped_missing`（判「待确认·抽取映射缺陷」，不再判报告缺项）；原文有标签但无可用值 → `unreadable`（待确认）；只有 `absent` 才维持「不通过」。`FormatAuditInput.reportCandidates` 由 `input_extract_node` 产出并透传。
- **回归测试**：`src/tests/test_field_candidates_p1.py`（12 项：候选带页码、仪器同行配对、标准编号、prompt 紧凑性、evidence 回填/纠正/冲突/日期保留、模糊补抽、三态判定、审核降级与真缺失保留）。

### 统一字段适配层（canonical，本轮变更）
- **目标**：报告 `reportData`、原始记录 `originRecordData`、委托单 `entrustData` 三处抽取结果存在同义异名字段（如 `engName`/`engNameNew`、`archivesName`/`parName`、`receiveDate`/`sampleReceiveTime`、`formDate`/`moldingDate`），在「抽取完成 → 一致性审核」之间新增一层适配层统一为同一套字段，供委托单一致性与原始记录一致性审核共用。
- **不改抽取层**：三份抽取提示词与 LIMS 字段映射保持原样（源文档标签直抽准确率最高，且委托单由 LIMS 固定中文 key 返回、无法在抽取点统一）。
- **产物**：`assets/canonical_fields.json`（19 个 canonical 字段的别名映射 + 归一化器 + 匹配策略 + 可比性等级）与 `nodes/_canonical.py`（适配/归一化/三态比对）。
- **归一化口径**：名称（NFKC 全半角、去空白、去尾部标点）、编号（大写、破折号统一，不做模糊）、日期（多格式→`YYYY-MM-DD` 并记录日/月/年精度）、多值切分（`、,，;；/|` 与换行）、标准号（`std_code_of` 同口径）、仪器（名称+编号组合）、数值（拆分值与单位，默认 ±0.5% 相对容差）。
- **判定三态**：`一致` / `疑似不一致`（相似度 0.80~0.95，对外降级为「待确认」不判不合规）/ `不一致`（<0.80）。缺侧与不可比字段不参与比对，避免误判。
- **可比性规则**：`entrustSign`/`receiverSign`（委托人/收样人）与 `testUsers` 角色不同，标注 `not_comparable` 禁止比对；检测人员按 `subset` 策略（原始记录人员为报告人员子集即一致，报告可含审核/批准人）。
- **输出兼容**：comparisons 在原字段基础上新增 `fieldKey`/`sourceKeys`（命中的源字段名，可溯源）/`normalized`（归一化值），原 `orgValue`/`rptValue`/`entrustValue` 仍展示原文。
- **验证**：离线单测 11 项（`src/tests/test_canonical.py`：别名映射、日期/标准号归一、数值容差、不可比人员、疑似三态、日期逻辑、缺侧降级）全通过；全量离线测试 30 项通过；`test_run` 端到端通过（LIMS 无委托单时正确降级待确认，原始记录侧检出检测标准/仪器设备/日期不一致）。

### 已知问题 / 待优化

- **[已完成] 新增「多源数据审核」第 4 支：报告结果一致性审核（输出变量 `rptDataAudit`）**：链路 `stage_multi_split → rpt_data_audit（agent）→ stage_multi_data_sync（透传）→ join_multi`（汇聚 list 由 3 项扩为 4 项，末尾均 3 层，符合平台 list 边深度校验）；变量契约按需求实现：有原始记录 `{status, summary, details[sample,testItem,orgResult,rptResult,match,note]}`，无原始记录 details 不含 `orgResult`；**判定口径**：结果行由模型抽取且 `raw` 必须逐字回验（防幻觉），对齐与数值一致性全部由代码确定性判定，单侧缺失记 `match=false` + note「缺失」，无原始记录时用行内分项值重算平均值比对；**抽不到结果行/原始记录不可解析 → 直接 `通过` 并说明**（按确认口径，不判不合规）；`status` 仅 `通过/不通过`；纳入 `totalResult` 类/处计数、纳入 `evidence_guard` 复核（专用复核器 `_result_guard.py`）、纳入 `report_webview`（新增「检测结果一致性审核」明细表 + 多源分组维度卡片，问题清单条目名取 `检测项目（样品X）`）；变量数 17→18（对齐资源库 16→17，需资源库侧同步新增该变量）；验证：444 项测试通过；`test_run` 双场景——①现有 mock 报告无数值结果 → `通过` + 「未从报告中抽取到可解析的检测结果行」；②构造的数值报告/原始记录 → `坚固性 4% vs 3%` 判 `match=false`、`抗压强度 35.6MPa` 判一致，`status=不通过`，总述计数同步 +1（14 类/14 处）
- **[已完成] 删除冗余输出变量 `rptDataAudit`**：该字段为 `summary_audit` 派生的纯文本（「委托单一致性审核：…；原始记录一致性审核：…」），无任何下游消费——`report_webview` 的 `_DIM_GROUPS` 只读 `entrustAudit`/`originRecordAudit`，`totalResult` 计数由 `details` 维度独立推导。已删除 `state.py` 4 处字段（`GlobalState`/`GraphOutput`/`SummaryAuditOutput`/`ReportWebviewInput`）、`summary_audit_node` 的 `data_text_parts`/`rpt_data_audit` 派生与出参赋值（顺带移除仅为其服务的 `entrust_r`/`record_r`）、`test_graph_contract` 产出清单；出参由 18 降为 17（对齐资源库变量 17→16），`_dim_text` 仍被 `InvalidQual` 复用故保留。验证：`pytest src/tests` 428 passed，`test_run` 通过且 `totalResult`/网页报告正常。
- **[已完成] `originStdAudit` 的 label 恢复为「原始记录检测标准一致性审核」**：按需求回退上一轮文案统一（改为「原始记录标准一致性审核」）；同步 `rpt_standard_audit._LABEL_STD`、`summary_audit._OUTPUT_LABELS["originStdAudit"]` 兜底值、`state.py` 7 处字段描述文案。节点标题/类名/文件名保持不变。
- **[已完成] 审核输出变量补充 `label` 属性 + `NoAudit` 更名 `originNoAudit`**：①输出变量统一携带固定标签属性（下游可据此展示/归类，无需硬编码）：`rptCoverAudit`=报告封面审核（`cover_audit._payload`）、`rptNoAudit`=报告编号合规性审核 / `originNoAudit`=原始记录编号合规性审核（`coding_audit._to_json(payload, label)`）、`originStdAudit`=原始记录检测标准一致性审核（`rpt_standard_audit._LABEL_STD`）、`rptDateAudit`=日期逻辑性审核（`date_logic_audit`）、`originContextAudit`=原始记录上下文一致性审核（`origin_format_audit._payload`）、`originJudgAudit`=原始记录判定标准一致性审核（已有）、`originTepAudit`=温湿度逻辑性审核（`TepAuditItem.label` 新增字段，`record_crosscheck` 构造时写入，一文件一条）。②`NoAudit` → `originNoAudit` 全链路重命名（`GlobalState`/`GraphOutput`/`CodingAuditOutput`/`StageComplianceSplitInput`/`EvidenceGuardInput·Output`/`SummaryAuditInput·Output`/`ReportWebviewInput` 及 `coding_audit`/`evidence_guard`/`summary_audit`/`report_webview`/`test_graph_contract`），**资源库输出契约字段名同步变更，调用方需改为 `originNoAudit`**。③`summary_audit` 输出前用 `_ensure_label`/`_ensure_tep_label` 兜底补齐标签，保证结束节点契约稳定（上游缺标签时自动注入）。验证：`test_run` 通过，8 个变量均带预期 `label`，`originTepAudit` 每条含 `label=温湿度逻辑性审核`。
- **[已完成] 委托单一致性审核改为固定 17 字段三方逐字段比对**：`entrust_consistency_node` 不再走 `_canonical` 适配层，改为内置 `_FIELD_SOURCES`（17 字段 × 报告/原始记录/委托单取值候选键，支持点号路径与数组展开，如 `originRecordData.sample.sampleLevel`）。判定口径：①三份都没有该字段数据 → 不审核（记入 summary「未审核字段」）；②任一份存在该字段 → 要求其余两份也有，缺失即「不一致」；③三份都有但归一化取值不同 → 「不一致」；④三份都有且一致 → 「一致」；⑤空字符串视为有数据，`/`、`\`（含全角 `／＼`）或未提取到视为没有数据。比对前做 NFKC/去空白/小写/数值归一，多值按 `、,，;；|` 与换行切分后集合比对。新增单测 `src/tests/test_entrust_consistency_fields.py`（6 例：三方一致、单侧缺失、空串与 `/` 语义、取值不同、三方均无跳过、委托单为空降级待确认），全量离线测试 425 项通过。
- **[已修复] 汇总字段名不匹配**：`SummaryAuditInput` 曾用 `entrust_consistency_result`/`record_crosscheck_result`，与状态键 `entrust_result`/`record_result` 不符，导致 rptDataAudit 恒为"未执行该维度审核"；已统一为 `entrust_result`/`record_result`。
- **[已修复] 委托单结构化数据缺失误报**：当前不再抽取委托单结构化数据（`entrustStructuredData` 恒空），`entrust_consistency` 的列表比对曾把单侧缺失判为"不一致"；现已改为 esd 为空直接跳过、单侧为空记"待确认"。
- **[已修复] reportUrl 未透出**：`GraphOutput` 已新增 `reportUrl`。
- **[已修复] 委托单一致性审核按新 24 字段结构校正字段映射**：`entrust_consistency` 存在两处会产生误判不一致的问题并已修复——①人员信息维度曾把委托单的委托人/收样人（`entrustSign`/`receiverSign`）当检测人员与报告 `testUsers` 双向比对（角色不同→必误判），现委托单侧只读检测人员类字段、无则如实降级待确认；②参建单位维度报告侧含 `testUnit`（检测机构）、委托单侧含建设/施工/监理单位，双向比对互缺→误判，现收敛为「委托单位」（`entrustUnit`）单值一致性比对。工程信息（`engNameNew`）、检测项目（`parName`）、日期（`entrustDate`/`sampleReceiveTime`）等字段映射经核对确认为正确。
- **[已修复] summary / report_webview 重复执行**：原 `summary` 由 4 组独立 list 汇聚边触发，单次运行 summary/report_webview 会各执行 2 次（2 次 S3 上传）。现已在各分组审核后新增 4 个透传汇聚节点（join_basic/join_multi/join_compliance/stage_qualification_sync），每组审核先汇聚到本组收集器，再由 4 个收集器以单条 list 边汇聚到 summary；经日志验证 summary/report_webview 已各执行 1 次。收集器输出写入独立标记字段（stage_basic_split_done 等，已在 GlobalState 声明），避免空模型返回触发 LangGraph "Expected dict" 报错。
- 已清理死代码：`stage_basic_split_graph.py`/`stage_compliance_split_graph.py`/`stage_multi_split_graph.py`/`stage_qualification_link_graph.py` 及对应 `*_group_call_node.py`（旧子图方案遗留，已不被引用）。
- **[已删除] lims_system_fetch 节点**：原全局前置 LIMS 系统数据获取节点（人员/仪器/标准/编码规则/资质范围，type=5~9）已删除。消费方降级处理：`context_audit` 已改为大模型实现，不再依赖 LIMS 参考数据；`qualification_audit` 缺资质范围参考数据时标记"跳过"。仪器/标准数据仍由合规分组前置的 `lims_fetch_instrument`/`lims_fetch_standard`（type=1 仪器 / type=2 标准）提供，委托单曾由 `entrust_fetch`（LIMS 接口 type=5）提供，**现已改为委托单文件抽取链路（`entrust_extract` → `entrust_basic_extract`）**，见文末最新变更记录。`_lims_system_helper.py` 中 `fetch_all_lims_data`/`fetch_personnel`/`fetch_coding_rules`/`fetch_qualifications` 及 type=5/8/9 常量等死代码已清理。
- **[已修复] 照片页触发「正文完全一致・疑似重复页」误报**：`assets/房屋排查普查报告.pdf` 第 248/250/254 页正文由照片承载，文字层只剩页眉 + 表头「轴线/位置/现状照片」+ 页脚，分片扫描把它们判成「正文完全一致，疑似重复页」。已由 `format_audit_node._drop_page_rule_items()` 在表格页（`extractionQuality.table_pages`，占比 ≥0.6）上丢弃该类越界条目——重复页/空白页/页码跳重号统一由系统页码规则判定。
- **[待优化] 大模型返回非法 JSON 时审核项整体丢失**：`_llm_helper.extract_json` 在 `json.loads` 失败时降级为 `{"raw": text}`，下游若按 schema 取字段则拿到空列表。实测 `format_audit` 偶发模型输出字符串内**裸引号**（如 `采用"一、二、三"格式`）导致 JSON 非法，该次运行 `originContextAudit` 为空、仅返回"不通过"，问题总数从 5 波动到 10（同一输入第二次运行恢复正常）。建议为 `extract_json` 增加修复步骤（转义字符串内裸引号 / 引入 json-repair）并在失败时重试一次。
- **[已修复] 仪器设备抽取恒空（字段名不匹配）**：提示词输出 `equipment: [{equipmentName,equipmentNo}]` 列表，`structured_extract` 的 `_normalize_equipment` 原读顶层 `equipmentName`/`equipmentNo` 导致 `structuredData["equipment"]` 恒空；已改为优先解析 `equipment` 列表并兼容旧顶层标量。
- **[已修复] 人员一致性比对恒跳过（字段名不匹配）**：原始记录提示词输出 `参与人员`，`record_crosscheck` 原读 `osd["检测人员"]` 恒空；已改为读 `参与人员`（回落 `检测人员`），并对人员/仪器按「姓名/名称」字段比对（`_name_list`），避免整 dict 字符串归一化误判。
- **[已修复] 仪器审核误报"未备案"**：LIMS 仪器参考为空时，所有使用仪器曾被判"未备案"；已加空数据守卫，`instruments_ref` 为空时降级"待确认"。
- **[已修复] 当前日期超期判断失效**：`instrument_audit` 曾用 `today = parse_date("")`（恒 None）导致"当前超期"分支永不触发；已改为 `datetime.now()`。
- **[已修复] report_records.report_url 未回填**：`structured_extract` 写入 `report_url=""` 且 `report_webview` 未更新；现 `report_webview` 生成 URL 后按 `report_id` 回填 `report_records.report_url`（失败仅告警），`ReportWebviewInput` 已新增 `reportId`。
- **[已修复] 仪器获取(LIMS)恒返回空（type 值与出参字段均错）**：实测 `lims_http_request_test_v1` 仅支持 type 1~4（1=仪器审核/2=标准判定/3=标准封面审核/4=编号一致性审核），非此范围直接结束返回空。原 `LIMS_TYPE_INSTRUMENT="6"` 导致工作流直接结束；且出参为 `cover/dev/std` 三字段（JSON 字符串），仪器数据在 `dev` 内 `{"code","data":[...],"msg"}`，原代码却读不存在的 `instruments` 键。已改：`LIMS_TYPE_INSTRUMENT="1"`；新增 `_parse_lims_field_list` 从 `dev` 反序列化并提取 `data` 列表。实测 `fetch_instruments` 返回 1 条真实仪器记录。**输入 `{checkDate, equipmentCodes}` 本身一直是合法 JSON，非格式问题**。遗留：`LIMS_TYPE_STANDARD="7"`/`LIMS_TYPE_ENTRUST="10"` 同样不在 1~4 范围，标准/委托单获取疑似也返回空，待确认正确 type。
- **[已修复] 仪器审核误报"未备案"（LIMS 键与抽取键双不匹配）**：① `instrument_audit._find_instrument` 原按中文键 `编号/名称`、有效期读 `检定有效期至`、状态读 `状态`，但 LIMS 返回英文键 `equipmentCode/equipmentName/measureValidityDate/measureStatus` → 永远匹配不上，报告仪器被判"未在参考仪器设备列表中备案"；已改为优先读 LIMS 英文键（兼容中文键）。② 原始记录 `equipment` 由 aux 输出为 `equipmentName/equipmentNo`，而审核侧只读 `name/no` → 原始记录仪器恒为 `()`；已兼容两种键并跳过空仪器项。修复后 `rptDevAudit` 由"不通过"转为"通过"。
- **[已修复] 标准获取 type 错误**：`LIMS_TYPE_STANDARD` 由 `"7"` 改为 `"2"`（标准判定），出参由无效的 `standards` 键改为从 `std` 字段内的 `data` 列表解析（实测 type=2 返回 `std` 内 `{"code":"00000","data":[...]}`）。`fetch_standards` 改用 `_parse_lims_field_list(data, "std")`，并清理死代码 `_parse_list_field`。
- **[已修复] 原始记录被判「未抽取出样品信息」导致整份文件无效 → 口径改为「只看检测数据」**：`InvalidOrigin.fileItem.itemMessage="未抽取出样品信息"` 来自 `aux_structured_extract._judge_file_valid`（原判定顺序：模型 `valid=false` → `sample` 空 → `testResults` 空）。业务确认：**现场检测类原始记录本身没有样品（回弹法/保护层厚度/桩身完整性等）**，样品缺失不应影响该份原始记录的有效性。现口径（唯一权威在 `record_extract_group._judge_invalid_origin`，取值来自 `OriginBaseDataItem.valid`）：**模型 `valid=false`（非原始记录）或未抽取出检测数据 → 该文件无效；`sample` 缺失不判无效**。配套改动：① `_judge_file_valid` 删除 sample 判空分支，空 no-fileData 兜底文案改为「未抽取出检测数据」；② **样品信息回填彻底下线**（删除 `_backfill_sample`/`_sample_rows_from_results`/`_sample_rows_from_text` 及标签正则，样品只保留模型抽取值，避免把结果行编号/位置标识伪造成样品）；③ 保留 `_prune_location_samples`/`_NON_SAMPLE_NO_RE`：把「测区/部位/层/点号/序号」从样品里剔除（这些是位置标识）；④ 样品为空时仅 info 日志 + 原文「样品/试样/试块」上下文留痕，不再判无效；⑤ **下游一致性口径**：`_entrust_compare.build_details/build_payload` 新增 `sample_missing_same` 开关，`stage_multi_entrust_sync` 开启——某份原始记录 `sample` 为空时，10 个样品信息字段写「未提供样品信息（文件名）」并**按一致处理、不产出问题**（报告/委托单也无该字段取值时不产出该子项）；`entrust_consistency`（基础信息 7 字段）不开启，口径不变；⑥ 提示词同步：`config/origin_format_audit_llm_cfg.json` 的文件有效性预处理改为「缺检测数据/检测过程/仪器/人员 → 无效」，并显式声明「样品信息不属于有效性判定条件，现场检测记录禁止因缺样品判无效」；`config/aux_structured_extract_llm_cfg.json` 样品取样优先级保留（标签栏位 → 结果表『样品编号/试件编号』列 → 标题样品名称；测区/部位/层/点号/序号禁止当 sampleNo），但不再与有效性挂钩；⑦ `_anchor_helper` 的 sample 锚点支持「样 品 编 号」这类 OCR/排版空白与「试块」。验证：`src/tests/test_validity_shortcut.py`（样品空仍有效 / 只有样品无检测数据 → 无效「未抽取出检测数据」/ 测区被剔除仍有效）与 `src/tests/test_entrust_sample_fields.py`（原始记录未提供样品 → 全字段一致、`status=通过`；报告与委托单也无取值时不产出子项）合计 `pytest src/tests` **775 项通过**；`test_run` 实测 mock 原始记录（全文无样品栏）→ `InvalidOrigin.fileItem.itemStatus=0`，原始记录 7 个维度正常执行，样品维度全部「一致・原始记录未提供样品信息」。
- **[已修复] 原始记录提示词输出 schema 重复 key**：`config/aux_structured_extract_llm_cfg.json` 输出格式中 `"testStartDate"` 出现两次（"检测开始日期"/"检测结束日期"），后者被覆盖导致**检测结束日期恒抽取不到**；已将第二处改为 `"testEndDate"`（当前无下游消费，属数据完整性修复）。
- **[已修复] date_logic 记录日期回退分支重复读同一字段**：`record_date = first_str(osd.get("recordDate")) or first_str(osd.get("recordDate"))` 两个分支完全相同，第二分支失效；已改为回退读报告侧 `sd.get("recordDate")`。
- **[设计说明→已被取代] 原始记录仪器抽取为何拆为 aux + equipment 两个节点（token 成本结论；后续已合并为单节点，正则先验在节点内保留，成本不变）**：`aux_structured_extract` 必调 LLM（输入含原始记录全文 L）；`equipment_extract` **正则优先，命中 ≥3 台时零 LLM 调用**，仅命中不足时以"仪器/设备"关键词片段（≤12000 字符）兜底。因此拆分在规范电子版场景下几乎不增加 token（不重复发送全文 L），仅在扫描件/OCR 噪声场景多一次兜底调用（约 +3k~10k tokens）；合并虽可省该次调用，但单次输出需同时承载十余个字段+仪器清单，在 `max_completion_tokens=3000` 下截断重试风险更高，故**保持拆分**。
- **[已实施] 报告抽取与原始记录抽取改为并行（方案A）**：原串行 `structured_extract → aux_structured_extract → equipment_extract → entrust_fetch` 改为 `number_extract` 之后双分支并行（报告分支：`structured_extract → report_extract_pass`；原始记录分支：`aux_structured_extract → equipment_extract`），在 `entrust_fetch` 上方汇合。收益：前置阶段耗时由 T1+T2+正则 降为 max(T1,T2)+正则，**节省一次大模型调用时延**，token 不变。前置改造：`reportId` 生成由 `structured_extract` **上移至 `number_extract`**（新增 `NumberExtractOutput.reportId`），否则并行后原始记录分支会拿到空关联键；`StructuredExtractInput.reportId`/`AuxStructuredExtractInput.reportId` 均改为有默认值并优先复用。等长约束：报告分支加透传节点 `report_extract_pass`，两分支各 2 节点。
- **[已完成] 委托单获取改为 LIMS 系统接口 type=5**：`entrust_fetch` 原错误走了「生产版工作流 `lims_http_request_prod_v1`」type=5（实测返回 `code=00000` 但 `data=null`，取不到委托单）。现改为调用**校验版 LIMS 系统接口 `lims_http_request_test_v1`（`_LIMS_WORKFLOW_ID`）type=5**，请求体 `{"reportCode": 报告编号}`，出参 `entrustInfo`（JSON 字符串，内含 code/data/msg，取 `data` 内业务字段）。实测该接口已真正透传至 LIMS 委托单后端（当前返回 `A0230 用户登录已过期`，属 LIMS 侧会话过期，链路正确；会话有效时即返回委托单数据）。接口异常/未返回时优雅降级为 24 字段空串。
- **[已修复] 原始记录表格中仪器未被识别（识别层拆散表格行 + 提示词过严）**：① `utils/file/file.py` 的 `read_docx` 原用 docx2python 且把同一行单元格用换行拆成多行，表格"仪器名称 / 型号 / 仪器编号"被打散，名称与编号无法对应；已改为 **python-docx 主路径**（按文档顺序解析段落与表格，表格同一行单元格用 ` | ` 连接、保留行内列关联，合并单元格相邻去重），docx2python 作为兜底。② `config/aux_structured_extract_llm_cfg.json` 仪器提示词原要求"编号必须紧跟名称之后"，表格列场景被丢弃；已扩展规则 b 支持"同一行不同列（`|` 分隔 / 表头含仪器编号列）"关联提取，并说明编号可含多段连字符（如 `IV`/`FJ` 纯字母段）。③ 验证：构造表格版原始记录（行"混凝土回弹仪 | HT-225 | ZDJC-IV-FJ0368"）跑全流程，LIMS 取数日志显示 `仪器编号: ['ZDJC-IV-FJ0368','ZDJC-YJ-F066']`、`LIMS 仪器获取返回 2 条`，表格仪器已被正确抽取。
- **[已修复] 网页子维度状态显示不准**：`summary` 的 `sub_dimensions` 原为布尔（跳过/待确认显示为"通过"）；现改为三态字符串（通过/不通过/跳过/待确认，`_dim_status`），`report_webview` 按状态分别渲染并新增 sub-skip/sub-warn 样式。
- **[已完成] 命名规范重构（A+）**：①全部输入输出状态字段由蛇形改驼峰（32 个字段，如 `structured_data`→`structuredData`、`report_url`→`reportUrl`、`entrust_structured_data`→`entrustStructuredData`、`lims_instrument_data`→`limsInstrumentData`、`*_result`→`*Result`、`*_group_done`→`*GroupDone`），GlobalState/NodeInput/NodeOutput 三处同步；②结构化数据中文 key 全部改英文驼峰（`工程名称`→`projectName`、`检测人员`→`testUsers`、`仪器设备`→`equipment`、`检测依据`→`detectionStandards` 等），`structured_extract` 的 `_FIELD_MAP` 与 `aux_structured_extract` 提示词输出 schema 同步英文化，`entrust_fetch` 新增 LIMS 中文→英文映射（`_LIMS_TO_EN`/`_to_english_keys`）；③删除死代码（8 个 GroupGraph 类 + `entrust_db_result`/`record_db_result` 字段）。**边界保留**：DB 列名（`report_records.report_id/report_url/structured_data`）、模板变量（up_params dict key）、LIMS 外部契约项键（`检定有效期至`/`状态`/`适用范围` 等）、GraphInput 入参名（`reportfiles`/`orginfiles`，`entrustfiles` 曾于历史需求删除、**已按最新需求重新加回开始节点入参**）、GraphOutput 资源库契约字段（`rpt*`/`originNoAudit`）均不改。
- **[已完成] 消除同义重复字段**：`structured_extract` 原步骤①把大模型输出字段原样拷贝、步骤②再按 `_FIELD_MAP` 追加目标键，导致 `structuredData` 中 `engName`/`projectName`、`entrust_date`/`entrustDate` 同义并存。现已：①步骤①拷贝时跳过 `_FIELD_MAP` 中的源键（`engName`/`entrust_date`），仅保留驼峰目标键（`projectName`/`entrustDate`）；②`_FIELD_MAP` 清理恒等映射，仅保留 `engName→projectName`、`entrust_date→entrustDate`；③顺带修正提示词 `testUsers` 项的键名笔误（原 `"检测人员职称": "testUserProfess"` 改为 `"testUserTitle": "检测人员职称"`，修复职称抽取为空）。下游无读取 `engName`/`entrust_date`，安全。
- **[已修复] 无有效原始记录时跳过全部原始记录相关审核且不输出结果**：新增公共判据 `_audit_utils.origin_text_available`（原始记录文本累计 ≥20 字符或结构化数据非空才算"有原始记录"）。未命中时 `aux_structured_extract`/`equipment_extract`/`record_origin_no_extract` 不抽取，`origin_format_audit`（originContextAudit 空、InvalidOrigin=`{"status":"0"}`）/`standard_audit`（StdAudit 空）/`instrument_audit`（rptDevAudit 空）/`coding_audit`（originNoAudit 空）不审核不输出；报告侧 `rpt_standard_audit`、`rpt_instrument_audit` 自动退化为全量模式（不含 orgStd/orgDev 比对）；汇总与网页按空值自动隐藏对应子维度。同时修正网页「文档内容格式审核」问题来源漏掉 `rptContentAudit` 导致报告侧格式问题不展示的问题。
- **[已修复] 报告日期逻辑审核按报告实际日期自适应**：`date_logic_audit` 原逻辑对缺失日期输出"无法判定"并计入问题/建议（如报告中无成型日期仍报 R1、R4 无法判定）。现改为：先解析报告中**真实存在**的日期（`audited_dates`），R1-R5 中只要有一端日期不存在即判定规则不适用并跳过（`skipped_rules`），不计入问题项、不产生"补充缺失日期"建议；无任何可比较日期组合时 status=通过、tsummary 说明"不进行日期逻辑审核"。
- **[已修复] 上下文一致性审核漏检仪器名称—编号配对不一致**：现象为最近一次运行报「未检出」正文中「仪器名称：全站仪（5M，ZDJC-F2771）」——该编号实际属于「钢卷尺」（全站仪应为 ZDJC-2966）。根因：`reportData.equipment` 是列表型字段，大模型倾向整段忽略，提示词也只按标量字段描述一致性规则。修复：①`context_audit_node` 新增确定性核查 `_check_equipment_consistency`（配套 `_equipment_pairs` / `_extract_codes` / `_norm_code` / `_norm_code_name`），规则 A「名称后紧跟括号，括号内编号 ≠ 该名称登记编号」、规则 B「行内仅出现一台仪器名称，但该行编号属于另一台仪器」，并排除标准编号（GB/JGJ…）与纯型号（5M/2″）误判；②结论与大模型结果通过 `_merge_items` 合并，代码项优先并去重，整体 `status` 由合并后条目决定（大模型调用失败时只要代码命中仍输出「不通过」）；③`config/context_audit_llm_cfg.json` 的 sp 新增「仪器设备专项核查（必须执行）」章节，明确配对规则与「型号不是编号」。已用真实结构化数据（BA001JD01260148X 的 7 台仪器）验证：异常文本命中 1 项且定位到「钢卷尺」，一致文本与并列叙述文本均 0 项（无新增误报）；全流程 `test_run` 通过。
- **[已完成] 删除开始节点委托单文件入参 `entrustfiles`**（**注：该入参已按后续最新需求重新加入开始节点，详见上方「字段新增（最新）」条目；本次重新加入仅做入参声明，未恢复委托单文本提取/知识库入库链路，委托单数据仍以 LIMS 取数为主**）：`GraphInput.entrustfiles` 已删除，工作流不再接受委托单文件上传。级联清理：`ExtractInputsInput.entrustfiles`、`input_extract_node` 委托单文本提取循环与 `entrustLibrary` 知识库入库、`ExtractInputsOutput.entrustTexts`/`entrustLibrary`、`GlobalState.entrustLibrary` 均已删除。~~保留 `GlobalState.entrustTexts`~~ → 已在后续变更中删除（见下方「删除 entrustTexts」条目）。行为变化：委托单文本来源改为**仅 LIMS**，LIMS 无委托单时 `entrustTexts=[]`，完整性审核判"委托单缺失"、一致性审核跳过（已优雅降级）。**调用方需同步移除 `entrustfiles` 入参**。
- **[已修复] 部分审核节点提示词模板变量未注入（大模型拿不到报告全文）**：`call_review_llm` 用 `Template(up).render(up_params)` 渲染，但多个节点传参键与模板变量名不一致，导致 Jinja 渲染为空、大模型收到空文本。涉及：`number_extract`/`format_audit`/`cover_audit` 传 `report_text` 而模板用 `{{reportText}}`（cover 配置另有拼写错 `{{rreportText}}`）；`coding_audit` 的 `{{rule}}` 位于 **sp** 而 sp 未被渲染（故报"未提供编码规则"）。已统一：节点传参改 `reportText`、修正 cover 配置拼写、`_llm_helper` 对 sp 也执行 Jinja 渲染。验证：编号抽取恢复（`reportNo=WT20230701001`），format 审核现能读取报告全文。
- **[已完成] 报告结构化数据字段 `projectName` 改名为 `engName`**：`structured_extract` 的 `_FIELD_MAP`/`_COVER_FIELD_MAP` 目标键由 `projectName` 改为 `engName`，入库 `report_records.project_name` 列取值改为 `structuredData["engName"]`；消费侧 `entrust_consistency`/`context_audit`/`record_crosscheck` 读取报告侧改为 `sd.get("engName")`。**边界保留**：委托单侧（`entrust_fetch` 工程名称→`projectName`、`esd`）与原始记录侧（aux 提示词 `projectName`、`osd`）均不变。
- **[已完成] 开始节点必填项校验（input_validate）**：新增入口节点 `input_validate`，校验 `reportfiles`/`lyName`/`hasCover` 三项必填（reportfiles 取 `File.url` 去空格非空；lyName/hasCover 字符串去空格非空）。任一缺失即置 `inputValid=False`、将缺失项写入 `inputError`（如"缺少必填项：lyName，已终止工作流，未进入审核流程"），条件边直连 END，**不执行任何后续审核节点**。配套：`GraphInput` 三项改为可空（由校验节点强制必填，避免 schema 层直接抛错）、`GlobalState` 新增 `reportfiles`/`orginfiles` 通道与 `inputValid`/`inputError`、`GraphOutput` 新增 `inputError`、`ExtractInputsInput.reportfiles` 改 Optional（节点已有 `is not None` 守卫）。验证：有效入参全流程通过（inputError 空）；缺 lyName、缺 reportfiles+hasCover 均正确短路并一次列出全部缺失项。
- **[已完成] 仪器获取(LIMS) 节点改造 + aux 抽取键对齐**：①节点 `lims_fetch_instrument` 标题改为"仪器获取(LIMS)"，输入由 `reportNo` 改为 `originalRecordStructuredData`，节点内映射 `testDate`→`checkDate`（规范化为 YYYY-MM-DD）、`equipment[].equipmentNo`→`equipmentCodes`，LIMS 请求 payload 改为 `{checkDate, equipmentCodes}`（移除 dataType），`fetch_instruments(check_date, equipment_codes)` 同步调整，输出 `limsInstrumentData` 不变；②修复 `aux_structured_extract` 与提示词键不匹配：传参键 `original_record_text`→`originTexts`（对齐 up 模板 `{{originTexts}}`）、读取键 `original_record`→`originRecordData`（对齐 sp 输出），否则原始记录结构化数据恒为空、仪器节点无法取到检测日期/编号。验证：日志确认 `仪器获取(LIMS)，检测日期: 2023-07-12, 仪器编号: ['YQ-0012']`，请求 payload `{"checkDate":"2023-07-12","equipmentCodes":["YQ-0012"]}`，test_run 通过。
- **[已完成] 结构化数据字段命名简化**：`structuredData`→`reportData`（报告结构化数据）、`originalRecordStructuredData`→`originRecordData`（原始记录结构化数据）、`entrustStructuredData`→`entrustData`（委托单结构化数据）。全局统一替换（state.py 字段定义 + 各节点 `state.<field>` 读取 + Output 构造键），同步更新 AGENTS.md 当前描述。**边界保留**：蛇形 `structured_data` 局部变量、DB 列名、LIMS 外部契约键均不变；封面审核模板参数已按新提示词对齐为 `reportText`/`coverData`/`limsCoverData`/`reportData`/`field_diff`。验证：全库无旧名残留（仅 `.pyc` 缓存），test_run 通过。
- **[已完成] 仪器获取(LIMS) 入参改为 `{checkDate, equipmentCodes}`**：按用户要求，节点入参字段本身即 `checkDate`+`equipmentCodes`（而非 `originRecordData`）。映射上移到 `aux_structured_extract`：新增 `_normalize_date`（testDate→YYYY-MM-DD）与 `_extract_equipment_codes`（equipment[].equipmentNo→列表），`AuxStructuredExtractOutput` 增加 `checkDate`/`equipmentCodes`，`GlobalState` 同步新增两通道；`LimsFetchInstrumentInput` 由 `originRecordData` 改为 `checkDate: str`+`equipmentCodes: List[str]`，节点直接读取并调用 `fetch_instruments(check_date, equipment_codes)`，LIMS 请求 payload 为 `{checkDate, equipmentCodes}`（不含 dataType）。验证：日志确认 `仪器获取(LIMS)，检测日期: 2023-07-12, 仪器编号: ['YQ-0012']`、payload `{"checkDate":"2023-07-12","equipmentCodes":["YQ-0012"]}`，test_run 通过。
- **[已完成] 原始记录基础数据抽取上移为并列节点**：①`aux_structured_extract` 显示名改为**原始记录基础数据抽取**（内部 key 不变），在画布上由「仪器清单/原始记录编号的父节点」变为与二者**同层并列、位于最左**；②`origin_input_extract` 直接扇出三个并列子节点，汇聚边为 `add_edge(["aux_structured_extract","equipment_extract","record_testdata_extract"], "record_extract_group")`；③为规避同 superstep 写同一全局键，`equipment_extract` 不再回写 `originRecordData`、`aux_structured_extract` 不再产出 `equipmentCodes`，改由 `equipmentList` 承载明细，`instrument_audit` 合并「报告 equipment + 原始记录 equipment + equipmentList」三方来源；④连带删除已无调用方的 `_extract_equipment_codes`
- **[已完成] 两侧汇聚节点与委托单获取的连边方式调整**：`report_extract_group` 与 `record_extract_group` 保持同层并列（深度均为 4），二者各自用一条独立边指向 `entrust_fetch`（不再合并成一条 list 边）。已验证平台校验器接受该形态（不同父节点的分支可分别连边），`entrust_fetch` 仍只执行一次，`summary`/网页产物正常
- **[已完成] 画布布局微调**：`report_extract_group`（报告侧抽取汇聚）调整为紧邻 `entrust_fetch`（委托单获取）之前注册，作为其在画布上方的**主前置节点**；`record_extract_group` 紧随其后注册，二者仍同层并列（深度均为 4），各自独立连边指向 `entrust_fetch`（深度 5）。注册顺序代表画布横向排布：报告侧汇聚位于其正上方，原始记录侧汇聚在其左侧汇入
- **[已回滚] 入参校验合并到源数据提取节点**：~~删除独立 `input_validate`（condition 菱形节点），将其校验逻辑合并进 `stage_source_split`（源数据提取，正方形 task 节点）~~。已恢复为独立 `input_validate`（condition 菱形节点）+ `stage_source_split`（正方形 task 透传节点）两层结构：`input_validate` 校验失败后 → `END`，通过后 → `stage_source_split` → 并行分出 `extract_inputs` 与 `origin_input_extract`。
- **[已完成] 删除死变量 `limsSystemData`**：该变量为早期「单一 LIMS 聚合获取节点」的遗留设计，重构为按需专用获取（`limsStandardData`/`limsEquipmentData`/`limsCoverData`/`entrustData` 及各审核节点内部直连请求）后已无任何节点写入或读取，恒为 `{}`。已删除 `GlobalState`、`EntrustConsistencyInput`、`RecordCrosscheckInput` 三处声明。验证：test_run 通过
- **[已完成] 删除文件完整性审核节点 + 变更 `InvalidRpt` 语义**：`completeness_audit_node.py` 已删除，原「委托单/原始记录是否存在」两项职责转移：委托单缺失并入 `entrust_consistency`（缺失时由「跳过」改为**不通过** + issue + 建议），原始记录缺失并入 `record_crosscheck`（同理）；`_has_content()` 上移至 `_audit_utils.py` 复用；`graph.py` 汇聚列表由 4 节点改 3 节点，`state.py` 删除 `CompletenessAuditInput/Output`/`completenessResult`，`summary_audit` 删除 `DIM_COMPLETENESS` 维度；`stage_multi_split/join_multi` docstring 同步为 3 个子维度。`InvalidRpt` 语义由「文件完整性审核结论文本」改为「报告有效性标记（JSON：`{\"status\": \"1\"}` 有效 / `{\"status\": \"0\"}` 无效）」，由 `format_audit` 输出：节点内判定 `reportText`≥20 字符或 `reportData` 有有效字段 → `1`，否则跳过 LLM 直接返回 `0`；`state.py` 相关描述同步更新，`summary_audit` 改为透传。验证：test_run 通过（正常报告 `status=1`，委托单缺失仍在 `rptDataAudit` 中）
- **[已完成] 删除 `entrustTexts` 输出变量**：`entrust_fetch` 仅输出 `entrustData`，移除 `_render_entrust_text`/`_EN_LABEL`/`_TEXT_KEY_ORDER`/`_to_text` 等文本拼装逻辑；`GlobalState`、`CompletenessAuditInput`（改为 `entrustData` + 新增 `_has_content` 递归判空）、`EntrustConsistencyInput`、`RecordCrosscheckInput`、`EntrustFetchOutput` 中的 `entrustTexts` 全部删除。行为不变：委托单为空时完整性审核仍判「委托单缺失」，一致性审核仍跳过（提示语改为「未取到委托单结构化数据（未上传或内容为空）」）。验证：test_run 通过
- **[已完成] 日期逻辑审核改为报告日期逻辑审核**：输出变量 `dateLogicResult`(dict) → **`rptDateAudit`(str)**；`DateLogicAuditInput` 移除 `entrustData`、新增 `reportText`；规则改为 R1-R5（成型≤报告、收样≤报告、试验≤报告、成型≤收样、收样≤试验），单条 status ∈ 通过/不通过/无法判定，整体取最差；`structured_extract` 的 SP 新增 `formDate`/`receiveDate` 抽取（`_FIELD_MAP` 同步）；`summary_audit` 新增 `_parse_date_audit` 解析该 JSON 供「日期逻辑审核」维度与 `DateAudit` 使用，`rptDateAudit` 改为透传。验证：test_run 通过
- **[已完成] 原始记录基础数据输出键改名 + 汇聚节点统一转出 `originRecordData`**：①`AuxStructuredExtractOutput` 输出键 `originRecordData` → **`originBaseData`**（`GlobalState` 同步新增 `originBaseData`）；②`RecordExtractGroupInput` 输入改为 `originBaseData`，`RecordExtractGroupOutput` **新增 `originRecordData`**（读 `originBaseData` 后原样转出）；③`EquipmentExtractInput` 输入同步改为 `originBaseData`；④下游 `date_logic_audit`/`instrument_audit`/`record_crosscheck` 保持不变，仍读 `originRecordData`。收益：并行分支（基础数据/仪器清单/实验数据）只写各自独立键，`originRecordData` 由汇聚节点单一写出，彻底避免并行写同键冲突，同时保持下游读取契约稳定。验证：test_run 通过
- **[已修复] 排查并修复 6 项 BUG**：
  1. **仪器超期审核失效**（`instrument_audit_node.py`）：`expiring()` 类型检查 `isinstance(expire_dt, datetime)` 因 `parse_date` 返回 `date` 对象而恒为 `False`，导致超期仪器永远报告"通过"。修复：改为 `isinstance(expire_dt, (date, datetime))`。
  2. **仪器去重合并不生效**（`equipment_extract_node.py` + `record_extract_group_node.py`）：`equipment_extract` 与 `aux_structured_extract` 并行时读取 `originBaseData`（同一 superstep 尚未产出），合并上游逻辑恒为空。修复：删除 `equipment_extract` 内的合并逻辑，改由 `record_extract_group` 汇聚节点统一将 `equipmentList` 合并到 `originRecordData.equipment` 并去重。
  3. **原始记录检测标准比对字段重复**（`record_crosscheck_node.py`）：`record_basis = norm_items(osd.get("detectionStandards")) or norm_items(osd.get("detectionStandards"))` 第二个 fallback 与第一个完全相同。修复：第二个改为 `osd.get("testStandard")`。
  4. **LIMS 委托单 type 注释误导**（`_lims_system_helper.py`）：注释写"官方仅支持 1~4"，实际历史实现用 `type=10` 取委托单。**现已更正为 `type=5`**（`LIMS_TYPE_ENTRUST="5"`）：`1=仪器审核 2=标准判定 3=标准封面内容审核 5=委托单获取 6=报告印章`。
  5. **格式审核 LLM 偶发输出非法 JSON**（`_llm_helper.py`）：模型输出字符串值含裸引号导致 `json.loads` 失败降级为 `{"raw": text}`，审核项整体丢失。修复：`extract_json` 增加 `_fix_bare_quotes` 辅助函数，在第二次 `json.loads` 前将字符串值内部裸引号替换为单引号，再尝试解析。
  6. **委托单一致性审核过时注释**（`entrust_consistency_node.py`）：注释写"当前流程不再对委托单做结构化抽取，esd 恒为空"，但实际 `entrust_fetch` 已接入 LIMS 返回结构化数据。修复：删除该过时注释。
- **[已完成] 原始记录一致性审核重构（三方交叉比对 + 输出变量改名）**：`record_crosscheck` 输出变量 `recordResult`（dict）→ **`originRecordAudit`**（JSON 字符串），`GlobalState`/`RecordCrosscheckOutput`/`StageMultiSplitInput`/`SummaryAuditInput` 四处同步改名；节点改为对 `originRecordData`/`reportData`/`entrustData` **三方**交叉比对，覆盖检测结果（精确比对）、检测标准、仪器设备、检测参与人员、日期（含检测日期≤报告日期逻辑）5 个维度，结构为 `{status, matched, summary, comparisons[{dimension,matched,orgValue,rptValue,entrustValue,status,summary}]}`；原始记录结构化数据缺失 → `status=不合规`、`matched=无原始记录文件`；单侧缺数据 → 该维度 `待确认`、`matched=无XX信息`（不误判不通过）；`summary_audit` 新增 `_parse_origin_record_audit()` 从 `comparisons` 中提取「不一致」项转为 issues 供汇总。验证：test_run 通过
- **[已完成] 委托单一致性审核重构（三方交叉比对 + 输入/输出变量调整）**：`entrust_consistency` 输入新增 `originRecordData`；输出变量 `entrustResult`（dict）→ **`entrustAudit`**（JSON 字符串，结构与 `originRecordAudit` 完全一致），`GlobalState`/`EntrustConsistencyOutput`/`StageMultiSplitInput`/`SummaryAuditInput` 四处同步改名与改类型（`dict`→`str`）；节点改为对 `entrustData`/`originRecordData`/`reportData` 三方交叉比对，覆盖工程信息、参建单位名称、人员信息、检测项目、日期（含「委托日期 ≤ 检测日期 ≤ 报告日期」跨侧逻辑校验）5 个维度；委托单结构化数据缺失 → `status=不合规`、`matched=无委托单文件`（原行为为「跳过」）；原始记录侧无对应字段的维度（参建单位/人员）自动退化为「报告 vs 委托单」双侧比对（`compare_dimension(skip_sides=...)`）。**内核复用**：比对函数下沉到新公共模块 `nodes/_crosscheck_utils.py`（`compare_dimension`/`build_payload`/`first_values`/`name_list`/`std_code_of`），`record_crosscheck` 同步改为引用，保证两节点输出格式与判定口径完全一致；`summary_audit` 的 `_parse_origin_record_audit` 泛化为 `_parse_crosscheck_audit(raw, label)`，两维度共用同一解析器。验证：离线单测 6 场景（全一致/单位不一致/日期倒置/委托单缺失/原始记录缺失/正常三方）+ test_run 通过
- **[已完成] 删除汇总节点输出变量 finalReport**：`summary_audit` 不再输出 `finalReport`（`SummaryAuditOutput.finalReport`、`GlobalState.finalReport` 删除，内部 `details` 聚合变量一并移除，`conclusion` 直接由 `all_passed` 推导）；`ReportWebviewInput` 由「finalReport」改为接收各维度字段（totalResult / rptCoverAudit / rptNoAudit / originNoAudit / rptDataAudit / DataAudit / originRecordAudit / entrustAudit / rptStdAudit / StdAudit / rptDateAudit / DateAudit / rptContentAudit / rptContextAudit / originContextAudit / originDevAudit / rptDevAudit / rptJudgAudit / tepAudit / InvalidQual / InvalidOrigin / InvalidRpt / reportId）；`report_webview` 新增 `_build_view_model()`，按四大类 10 个子维度（`_DIM_GROUPS`，状态来源字段与问题来源字段分离）重建 `overall_passed/conclusion/categories/issues`，`_render_html` 保持不变。验证：test_run 通过，拉取生成的 HTML 校验 4 类卡片 / 8 个子维度 / 问题总数与清单条数自洽
- **[已完成] 新增「报告印章获取(LIMS)」节点**：新建 `nodes/report_seal_fetch_node.py`（task），插入资质审核分组：`stage_qualification_link → report_seal_fetch → qualif_scope_fetch → qualification_audit`；输入 `reportNoData` + `limsCoverData`（编号兜底），输出 `limsSealData` / `reportSealStatus`；`_lims_system_helper.py` 新增 `LIMS_TYPE_REPORT_SEAL="6"`、`_LIMS_PROD_WORKFLOW_ID`（默认 `7699012669826793512`，环境变量 `LIMS_PROD_WORKFLOW_ID` 可覆盖）、`_call_lims_workflow(..., workflow_id=None)` 参数化工作流、`fetch_report_seal(report_no)`（input 为 `{"reportCode": 编号}`，reportCode 由报告编号 reportNo 映射，出参按 `seal/reportSeal/stamp/data` 候选键解析）；失败重试 1 次、三类状态 ok/empty/error 不阻断主流程。验证：test_run 通过，实测该节点执行耗时 456ms、`status=empty`（LIMS 生产库无该测试报告编号 BG20230710001 的印章数据），不影响后续节点与最终报告生成
- **[已完成] 委托单获取(LIMS) 输出 entrustData 标准化**：`entrust_fetch` 新增 `_ENTRUST_STANDARD_FIELDS`（24 个标准字段及取值候选键）与 `_normalize_entrust()`，`entrustData` 固定输出 engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate（缺失为空串，容器值归一为名称/顿号拼接，未映射中文键丢弃，保留英文兼容键）；`entrust_consistency` 同步补充候选键（工程信息 `engNameNew`、参建单位 `constructionUnit/buildUnit/supervisionUnit`、人员 `entrustSign/receiverSign`、检测项目 `parName`、日期 `sampleReceiveTime`），保证三方比对可读取新字段。验证：映射单测（24 字段全填/空输入）+ test_run 通过
- **[已完成] 委托单获取(LIMS) 改用 type=5**：`LIMS_TYPE_ENTRUST` 由 `"10"` 改为 `"5"`；请求体由 `{"dataType":"entrust","reportNo":编号}` 改为 `{"reportCode": 编号}`（reportCode 由报告编号映射），默认调用生产版工作流 `lims_http_request_prod_v1`（可用 `LIMS_PROD_WORKFLOW_ID` 覆盖）；出参字段名改为 `LIMS_FIELD_ENTRUST="entrustInfo"`，`fetch_entrust()` 剥离 RPC 包装（`requestId/code/msg/errno`）并取 `data` 内业务字段，`code!=00000`（如登录过期）时记录告警并返回空；编号缺失/异常/无数据统一返回 `{}`，节点仍下发 24 个标准字段（空串）。验证：真实接口调用（测试编号返回 `data:null` → `{}`）+ test_run 通过
- **[已完成] 5 个 LIMS 取数节点统一切换到测试环境工作流 `lims_http_request_test_v1`**：经平台工作流列表接口确认真实 workflow_id：`lims_http_request_test_v1=7699012669826793512`、`lims_http_request_prod_v1=7696062975732793398`（此前代码常量命名与实际环境相反：`_LIMS_WORKFLOW_ID=prod`、`_LIMS_PROD_WORKFLOW_ID=test`）。改造：`_lims_system_helper.py` 新增 `_LIMS_TEST_WORKFLOW_ID`（环境变量 `LIMS_TEST_WORKFLOW_ID` 可覆盖），`_LIMS_WORKFLOW_ID` 改为指向测试环境，`_LIMS_PROD_WORKFLOW_ID` 纠正为真实生产 id（`7696062975732793398`）。仪器(type=1)/标准(type=2)/封面(type=3) 走默认即 test；委托单(type=5)、报告印章(type=6) 显式传 `_LIMS_TEST_WORKFLOW_ID`。5 个节点文件无需改动（均经 helper）。实测 test 工作流支持 type 1~6、出参字段 `{cover,dev,entrustInfo,seal,std}` 与现解析一致（解析无需改）：instruments/standards/cover 正常取数；entrust/report_seal 因测试库无对应报告数据而空（接口 code=00000，属测试数据问题）。验证：5 个 fetch 直调 + 全链 test_run 通过、无报错、报告网页正常生成
- **[已完成] 报告印章节点输出改为 `limsSealData`（List[str]）**：`report_seal_fetch_node.py` 输出字段由 `reportSealData`(dict) 改为 `limsSealData`(`List[str]`，形如 `["CNAS检验","湘SJC材乙2019-002","CMA"]`)，保留 `reportSealStatus`。`_lims_system_helper.py` 新增 `_seal_obj_to_texts()` 将 LIMS seal list 归一化为印章文本列表（兼容字符串列表/字典列表/单字符串，去空去重保序），`fetch_report_seal` 出参新增 `sealTexts`。`state.py` 中 `GlobalState.limsSealData` 与 `ReportSealFetchOutput.limsSealData` 均定义为 `List[str]`。验证：`_seal_obj_to_texts` 单测（字符串列表/字典列表均得到目标格式）+ 全链 test_run 通过、无报错、报告网页正常生成
- **[已完成] 报告印章节点精简出入参**：`ReportSealFetchOutput` 删除输出字段 `reportSealStatus`（仅保留 `limsSealData: List[str]`）；`ReportSealFetchInput` 删除输入字段 `limsCoverData`（编号仅从 `reportNoData` 取值）；同步移除 `GlobalState.reportSealStatus` 死字段。`fetch_report_seal` 出参中的 status 仅用于节点内部日志/重试，不再对外输出
- **[已完成] 资质范围获取改为「印章 → 领域」驱动 + 新增全局变量 `domain`**：`qualif_scope_fetch` 输入删除 `reportData`/`coverData`（现仅 `lyName` + `limsSealData`），输出新增 `domain: List[str]`（写入 `GlobalState.domain`，供 `qualification_audit` 使用）。映射规则：`交检桥隧/交检公甲（兼容"交检公"）→公路工程`、`湘SJC结乙/湘SJC材乙（兼容 湘SC 变体）→水运工程`、`CNAS→CNAS实验室`、`CMA→CMA资质认定`；通用章「检验检测报告专用章/检测报告专用章」经资源库工作流 `lyName_mapping_v1`（`7699753218885156899`，入参 `{"lyName": 值}`，出参 `{"output": ...}`）取映射 `names`，能判定建设工程/水利工程则写入 `domain`，判定不出或映射失败/无命中则**回退原始 `lyName`**；印章完全未命中规则时同样回退 `lyName`（状态 `degraded`）。取数改为**逐领域**调用 `qualification_search_v1`（`7698428027038056498`，入参已收敛为 `{"domain": 领域}`，旧 5 参数写法作废），最多 4 线程并发、单领域失败降级 `partial`；出参字段归一化新增 `qualif_level→资质级别`、`test_method→检测方法`、`s_date/e_date→有效期起/止`，行内 `领域名称` 缺失时用查询领域回填。`qualification_audit` 同步改为按 `domain` 列表过滤（任一领域命中，无命中回退全量），`checks[].领域名称` 优先取命中记录领域、未命中项展示领域列表。验证：compiled 图导入通过（47 节点）、印章规则/排序/mapping 回退单测通过；测试环境 `lyName_mapping_v1` 返回 `output:""`、`qualification_search_v1` 返回 `output:[]`（库内暂无数据），走降级路径无异常
- **[已完成] 资质范围预审 → 资质范围审核（变量重命名）**：节点标题/描述改为「资质范围审核」；输出变量 `qualificationResult` → `qualificationAudit`（`QualificationAuditOutput`、`GlobalState`、`SummaryAuditInput`、`summary_audit` 引用同步）；`QualificationAuditInput` 删除 `domain`、`reportText`，领域改从 `qualifScopeData.domains` 取值，CMA/CNAS 级别改由印章映射出的领域（`CMA资质认定`/`CNAS实验室`）判定
- **[已完成] 资质范围审核引擎重构**：`qualifScopeData.domainSource` 结构改为 `{领域: [资质记录]}`（新增 `sealSource` 存印章映射）；`qualification_audit` 重写为逐领域逐参数判定引擎，统一适用 `参数不存在即超资质`、`级别前缀含“未获取/未在”即超资质`、`CMA/CNAS/公路/水运/建设/水利统一判有效期（s_date/e_date）`；公路/水运保留“领域外+CMA有+报告备注资质外”豁免；建设/水利命中通过时提醒复核盖章；输出保留 `passed/issues/reminders/overall_summary`，兼容 `summary_audit`
- **[已完成] 项目体检问题集中修复（本轮）**：①汇总节点 `rptDataAudit`/`DataAudit` 由硬编码空值改为从委托单/原始记录一致性结果真实派生，补全 `InvalidQual`，通过平台 code review；②`number_extract` 前置为 `extract_inputs` 的串行后继，`structured_extract`/`cover_extract` 改为其并行后继，修复「结构化抽取读不到四类编号」的时序缺陷；③`entrust_fetch` 新增 `entrustFetchStatus`（ok/empty/error），`entrust_consistency` 按状态降级待确认，避免「LIMS 取数失败」被判不合规；④`report_seal_fetch` 新增 `limsSealStatus`，印章取数 error 时资质审核直接待确认；⑤编码规则检索失败原因写入 `rptNoAudit`/`originNoAudit` 的 `reason`；⑥`_dim_text` 支持 `待确认/跳过` 语义；⑦报告网页 URL 有效期提升至 7 天（S3 上限）并新增 `report_records.report_key` 便于重新签名；⑧`CoverLimsFetchInput` 移除恒空入参 `reportCode`；⑨`qualif_scope_fetch`/`coding_rule_fetch` 的 workflow_id 支持环境变量覆盖；⑩修复 6 处 pyright 类型收窄告警。
- **[已恢复] 报告数据审核/原始记录数据审核重新上线**：`graph.py` 恢复 `entrust_consistency` / `record_crosscheck` 的 `import`、`add_node` 与连边，`stage_multi_split` 并列指向 `date_logic_audit` / `entrust_consistency` / `record_crosscheck`，`join_multi` 等待三条分支；`summary_audit_node.py` 的 `dim_specs` 保留 `DIM_ENTRUST` / `DIM_RECORD`，`rptDataAudit` / `DataAudit` 由两个子维度真实审核结果派生（不再返回硬编码空值），并补全 `InvalidQual`（由资质审核结果派生）。历史上曾于 10766be 提交中暂时下线
- **[已完成] 资质范围审核改为“印章组合 + 决策表”引擎**：新增 `sealInfo`（CMA/CNAS/检测报告章/领域专用章分类，`comboRule=R1/R2/R3a/R3b/M27`）；`qualif_scope_fetch` 固定追加 CMA/CNAS 参考领域并输出 `referenceSource/referenceStatus`；`qualification_audit` 按 `assets/资质审核决策_v5.xlsx` 决策表重写：R1 标准一致性+范围外超资质、R2 检测报告章（范围外 CMA/CNAS 覆盖→待确认，未覆盖→超资质）、R3a 领域专用章（范围外 CMA/CNAS 覆盖→待确认）、R3b 领域专用章+CMA/CNAS（标准一致性+范围外覆盖豁免）、M27 无章→规则未定义；建设/水利无领域专用章，`_effective_combo` 固定 R2（无 CMA/CNAS）或 R1（有 CMA/CNAS）；有效期统一 `s_date/e_date`，**日期缺失按超资质**；多参数最严聚合
- **[已完成] 资质范围审核输出改为 `rptQualificationAudit`（label/status/details）**：`qualificationAudit` 全链重命名为 `rptQualificationAudit`（`GlobalState`、`QualificationAuditOutput`、`SummaryAuditInput`、`StageQualificationLinkInput`、`summary_audit` 同步引用）；输出结构统一为 `{label:"资质范围审核", status, details:[{index, reviewContent:"领域/检测项目/检测参数", reviewValue:"LIMS 报告印章值", subStatus, summary}]}`；`QualificationAuditInput` 新增 `limsSealData`，`reviewValue` 按领域取 `sealInfo.domainSeals`（缺失回落全部 `limsSealData`）；**子项结论取消“待确认”只有通过/不通过，且印章取数失败/M27/资质范围无数据/参数未抽取/待确认/规则未定义等数据缺失无法判定的场景一律判通过**并在 `summary` 留痕，仅「参数确实超资质」判不通过，`status` 任一子项不通过即不通过；`_row_param/_row_item/_row_level/_row_std_*` 兼容资质记录中文键（修复原先只读英文键导致参数匹配/标准/有效期全部失效的问题）；`summary_audit` 新增 `_qualification_dim` 将新结构转成维度结果（失败项转 `issues`）
- **[已完成] 报告文档内容格式审核增强**：`_input_extract_helper.extract_file_text` 对 PDF 优先按页提取并写入 `【第N页】` 真实页序标记；`format_audit_node` 新增确定性规则检查（错别字词表含“异意→异议”“盾钩井→盾构井”、空引号、`共X座包括Y座`数量矛盾、页脚页码/总页数与真实页序不一致），并与大模型结果按 `field+type+summary` 去重合并；`config/format_audit_llm_cfg.json` 增加“重点必检项”提示词，明确页码以 `【第N页】` 为准、错别字/空引号/数量矛盾/页码异常不得漏检
- **[修复] 文档内容格式审核 LLM 结果被丢弃**：提示词要求输出 `non_compliant_items`，但 `_to_content_payload` 只读 `审核内容`，导致模型检出的问题全部被忽略；已改为 `result.get("审核内容") or result.get("non_compliant_items")`，并保留 `field/type/match/summary` 解析与去重合并
- **[已完成] 文档格式审核补充规则**：错别字词表增加“框加结构→框架结构”“视光眼境店→视光眼镜店”；新增页眉页脚顺序检查（规范为“共Y页 第X页”，出现“第X页 共Y页”或各页顺序不一致即报错）；新增楼层号逻辑检查（“楼层号：六层”超过“地上5层”等总层数即报逻辑矛盾）；提示词同步补充 11.5/11.6 规则
- **[已完成] 新增离线契约测试**：见文末「测试与验证」章节。
- **[已完成] 标准规范审核增加版本号核对**：`state.py` 在 `RptStandardAuditInput` 中新增 `limsStandardData`；`rpt_standard_audit_node` 在一致性模式和独立模式后均执行 `_version_notes` 检查，已知映射表（如 `GB/T 50344-2004`→`GB/T 50344-2019`）与 LIMS 替代标准/状态双重校验；版本号错误直接判不通过，并过滤掉该标准旧版本的 LLM 通过结论；提示词新增“版本号核对”章节，明确“引用旧版本”独立于“是否废止”，并给出 GB/T 50344 示例
- **[已完成] 「检测过程记录重复」误报治理（页眉当重复 + 页码失真 + 计数虚高 + 配置空转）**：线上结论「全文存在大面积内容重复：共 4 处（涉及第 107-133、160-188、189-216、251 页）…示例：XX普查报告 报告编号：BA001JD04260110（第107-257页）」为旧口径（模板级指纹删数字 + 截断 + 无固定行过滤 + 页码取分片页范围）。本轮四处修根因：① `_prescreen_helper.fixed_line_keys()` 用「位置×跨页频次」识别页眉页脚（通道一：位于 ≥`fixed_line_min_pages` 个不同页的页首/页尾 `fixed_line_edge_lines` 行内且文本重复；通道二：**只在**页首页尾出现、跨 ≥2 页且行内无句读，用于分片仅含两页时的「公司名+网址」页脚，避免 2 页分片绕过 3 页门槛被判重复），叠加原有关键词过滤，杜绝把每页重复的抬头行判成复制粘贴；② `data_duplicate_groups()` 判重键改为**整行归一化文本（保留数字、不截断）**，消除「前缀相同、后文不同」碰撞，`similar_line_groups/template_only_groups` 降级为模板提示（仅进 hints，不产出结论）；③ `_doc_slice_helper` 分片新增 `page_spans`（每页 `[start,end)` 字符区间，超长单页/无页标记估算模式均有），`_process_chunk` 用 `iter_lines_with_page()/page_at_offset()` 把命中行反查为**真实页码**，结论 `page/dup_pages` 不再拿分片页范围充数；④ 默认只认**跨页**重复（同页重复多为表格/版式抽取伪影，`same_page_repeat_groups()` 仅提示），`near_duplicate_pairs()`（≥`similar_ratio`）仅提示。合并层 `issue_reduce_node._merge_duplication()` 同步收口：只有带 `dup_key` 的规则条目计入「处数」（按组指纹跨分片去重），模型自报重复条目不计处数、一律「待确认」并加「【模型疑点·未核实】」前缀，只有 `verbatim/data` 级证据才判「不通过」，摘要改为「全文检出 N 组内容重复（涉及第…页）+ A/B 原文样本」，去掉「需逐条核对并重写」定性措辞；`_is_duplication_item()` 排除 `页码异常/页眉页脚异常/编号不一致/章节序号异常/字段缺失` 类型误入桶。阈值配置迁至 `assets/rules/dup_check_cfg.json` 并由 `load_dup_config()` 接线（每批次加载一次，文件缺失/JSON 非法/字段越界均回退默认值，不阻断审核；配置改放 `assets/rules/`（平台会把 `config/` 下所有 json 当大模型配置校验，必须要求 config/sp/up，故规则配置不能放 config 及其子目录））。`chunk_scan` SP 新增约束：条文/段落级重复一律由系统规则判定，模型不得输出「内容重复/同源重复/大面积重复」。验证：`src/tests` 185 项全绿（新增 `test_dup_rule_scope.py` 11 项覆盖页眉排除/前缀碰撞/同页跨页/配置生效与兜底/页码反查/入桶口径），`test_prescreen_anchor.py` 两处旧口径断言同步更新
- **[已完成] 「检测过程记录重复」误报治理二期（跨页续表表头被判记录重复 + 弱证据直判不通过）**：报告 BGLQ11260389 报告基础信息审核被判「全文检出 1 组内容重复（涉及第 6、7 页），仅空格/标点存在差异，数值与文字一致。A：检测项目 单位 技术指标 检测结果 单项评定 备注；B：同上」，经核第 6、7 页表头下方数据行并不重复，实为**跨页续表重复表头**。根因两处：① 该表头无数字、归一化后正好 25 字卡在 `min_len` 门槛上，且第 6 页表头落在页中（进 `body_pages`），`fixed_line_keys()` 两条通道（≥3 页页首页尾 / 只在页首页尾且无句读）都拦不住；② `loop_graph._build_dup_issue()` 的 `match` 写死「不通过」，`_merge_duplication()` 把 `data`（仅空格/标点差异）与 `verbatim` 同等判「不通过」。修复：`_prescreen_helper.py` 新增**表格表头（列名行）识别**——`_is_header_line()` 三重判据「无数字 + 无句读 + 列名命中」，列名命中含两条通道：`_header_by_segments()`（按空白/制表符/竖线/斜杠/顿号切段，段数 ≥`header_min_segments`、单段 ≤`header_segment_max_len`、命中 `header_col_whitelist` 词数 ≥`header_min_word_hits`）与 `_header_by_composition()`（PDF 把列名挤成一行时，用列名词对整行做 DP 完整切分，命中词数达标）；新词表与阈值全部进 `assets/rules/dup_check_cfg.json` 的 `header_*` 字段（`load_dup_config()` 用 `_as_str_list()` 读取，缺失/非法回退默认，不阻断审核）。`data_duplicate_groups()` 增加**组级复核** `_group_weak_reason()`：整组均为表头 → `weak_reason=header`；`evidence!=verbatim` 且组内无任何数字行 → `weak_reason=no_data`；两类组**不产出结论**（`keep_weak=True` / `weak_duplicate_groups()` 一并返回，由 `hint_signals()` 输出「跨页续表表头N组（正常排版，仅提示）」「疑似版式重复N组（无数据行，仅提示）」）；**只要有任意一行不是表头，或属逐字一致的正文重复，仍照常判重**（`test_two_page_chunk_body_duplicate_still_detected`、表头+数据行整块重复用例均守）。证据分级统一为「逐字重复→不通过；仅空格/标点差异→待确认（弱证据，需人工确认是否为跨页续表/版式重复）」，`_build_dup_issue()` 的 `match` 改为按 `evidence` 分级，`issue_reduce_node._merge_duplication()` 同步收口并更新 `evidence_text` 措辞。验证：`test_dup_rule_scope.py` 新增 6 项（续表表头不判重、表头+数据行整块重复仍判、无数据行弱重复仅提示、含数据行空格差异仍成组、产出层与合并层证据分级），全量 **878 passed**（56 项既有失败与本轮无关，改造前基线同为 56 项失败）
- **[已完成] 日期逻辑审核口径收敛**：取值只认 `reportData`（字段空则用报告正文兜底），**移除 `originRecordData.testDate` 兜底**；只有规则两端日期都可解析才纳入审核，缺失规则直接跳过、`rptDateAudit` **删除 `skipped_rules` 字段**；一条可比规则都没有时 `status=通过` 并在 `tsummary` 说明「本次不进行日期逻辑审核」。`DateLogicAuditInput` 同步删除 `originRecordData` 入参，新增 `tests/test_date_logic_audit.py`（7 例）。
- **[已完成] `rptJudgAudit` 语义改为「报告检测依据」**（方案 A）：按正文「检测依据」章节原文抽取（保留标准编号），缺失时回落 `reportData.detectionStandards`，不再派生「不通过/通过」判定文本；长文本入参需 `read_doc_text()` 解引用；原职责拆分——语言类判定由 `rptContentAudit`+`tepAudit` 承载、日期待确认由 `rptDateAudit` 承载；`report_webview` 的「文档内容格式审核」状态来源移除 `rptJudgAudit`，并在页面新增只读「报告检测依据」区块；`SummaryAuditInput` 增补 `reportData` 入参，出参个数不变（18）。
- **[已完成] 删除冗余出参 `DataAudit`**：确认无下游消费后彻底移除——`state.py` 4 处字段（`GlobalState` / `GraphOutput` / `SummaryAuditOutput` / `ReportWebviewInput`）、`summary_audit_node` 的出参赋值与 `data_issues` 派生、`test_graph_contract` 的输出字段清单与断言同步删除；出参由 19 个降为 18 个（对齐资源库 `Report_Approval2_R` 的变量由 18 降为 17）。该维度结论仍由 `rptDataAudit`（文本）+ `entrustAudit`/`originRecordAudit`（结构化 JSON）承载，网页渲染只读后两者，故渲染与结论计数不受影响；编号冲突提示仍写入 `totalResult` 与 `rptNoAudit.details`，未丢失。
- **[已完成] 「编号跳号/缺号」误报治理（页码双套壳 + 守卫关键词漏配 + 折返序列误裁）**：线上正确报告被判「缺陷序号缺 28/缺 32/缺 86」且摘要出现「（第第3页页）」。三处根因：① 分片模型把 `page` 写成「第3页」，`issue_reduce_node` 与 `_issue_merge_helper.slim_audit_items` 又套一层「（第{page}页）」→ 新增 `_issue_merge_helper.page_ref_text()` 统一归一为纯数字文本（`第3页`→`3`、`第91-92页`→`91-92`），`normalize_page`/`slim_audit_items`/`issue_reduce` 三处接线，并在摘要已含页码时不再重复追加；② `_number_claim_guard._GAP_KEYWORDS` 只有「缺号/缺少/缺第」，**裸「缺28」「缺32」不命中关键词直接穿透守卫**（无日志、不复核）→ 补充「缺/仅出现/未出现/只出现/只到」；③ 「从 85 跳至 186 后又回到 87，缺 86 号」被按 85→186 大区间覆盖率裁决（覆盖 6% → 判真实缺号）→ `_detect_gap` 改为**点名缺失优先**，`_verdict_missing` 增加 `_number_token_present()` 宽松取证（独立数字出现即认存在，排除「第N页」页码语境），识别跨页/行拼接导致的「看不见」。验证：`src/tests/test_number_guard_and_page_ref.py` 6 项全绿，全量 229 passed（基线 5 项既有失败与本轮无关），`test_run`（`assets/mock/report_slot_pdf.pdf`）跑通 `rptContentAudit=通过`、`reportUrl` 正常
- **[已完成] 「表格错位 + 缺序号列表」误报治理（坐标漏判 + 缺失正则不认字段名词）**：线上正确报告仍被判「第7页表4-1备注列与有效期拼接，排版错位」与「表5-3病害情况调查表缺序号5、6」。两处根因：① `_input_extract_helper._page_is_multi_column` 依赖 PDF 文字块列间隙阈值，无框线/合并单元格/大字号表格漏判（第7页未进 `table_pages`），`_downgrade_table_layout_items` 因 `hits/len(refs) < 0.6` 直接放行 → 新增 `_page_only_text()` / `_page_text_looks_tabular()`（按「一行被 2+ 空格/制表符切成 ≥3 段」识别多列形态）作为文本层兜底，函数加 `report_text` 参数并在 `format_audit_node`（2 处）与 `context_audit_node`（1 处）接线；坐标识别命中时行为不变，兜底命中会打日志标注来源；② `_number_claim_guard._MISSING_RE` 要求「缺」后紧跟数字，`缺序号5、6` 不匹配 → 整条绕过守卫；改为允许「缺」与编号间夹 0~6 个字段名词（序号/编号/条目等），并新增 `strip_page_refs()` 先剔除 summary 里的页码引用（防「缺少封面（第3页）」把页码 3 当缺失编号）。验证：`test_table_layout_text_fallback.py` 4 项 + `test_number_guard_and_page_ref.py` 共 12 项全绿，全量 235 passed（基线 5 项既有失败与本轮无关），`test_run` 跑通 `rptContentAudit=通过`、`reportUrl` 正常
- **[已完成] 误报治理三项落地（签字类缺失 / 拼接编号 / 表格错位直接剔除）**：① `_resolve_layout_missing` 新增 `_is_signature_slot()`（关键词：签字/签名/签署/手签/盖章/签章），命中后降级「待确认」并注明「文本层无法判定是否已签」，解决「签字表中检测鉴定人姓名/证书编号/职称/签字均为空」；② `_number_claim_guard._verdict_missing` 增加第三级兜底 `_joined_number_present()`（编号 ≥10 才启用，识别 1|28→128、8|6→86 的相邻单元格压行），同时 `_number_token_present()` 排除「表N-M」「图N」标号引用（原先「表5-3」会把编号 5 误救回来）；③ `_downgrade_table_layout_items` 增加 `drop` 参数，`format_audit_node` 两处 + `context_audit_node` 一处调用均传 `drop=True`，多列表格页的「错位类」结论由「降级待确认」改为**直接剔除**（默认参数仍为降级，供单测/复用）；④ 文本层多列形态兜底的行数下限由 5 行放宽到 3 行（短表格页如 3 台仪器的表 4-1 正好被 5 行门槛挡住）。验证：`test_signature_joined_and_drop.py` 7 项 + 既有守卫/表格兜底用例共 19 项全绿，全量 **242 passed**（基线 5 项既有失败与本轮无关），`test_run` 跑通 `rptContentAudit=通过`、`reportUrl` 正常
- **[已完成] 「跨页续表缺序号」误报治理**：`_number_claim_guard` 新增 `_is_cross_page_sequence_item`（field/type 命中序号类且 summary 含「跨页/续表/续页/表格空白/无对应序号」→ 编号连续性不可判定，直接剔除）与 `_sequence_row_present`（全文范围按「行首编号 + 分隔符/多空格」取证，跨页续表的序号落在其它页时不再判缺号）。仅对 `missing` 类兜底，真实缺号仍保留并打 `SEQUENCE_VERIFIED_KEY`。测试：`tests/test_cross_page_sequence.py`。
- **[已完成] 仪器类审核输出变量改名 + 输出 JSON 增加 `label` 标识**：① **仪器有效性审核**（`instrument_audit`）出参 `DevAudit` → **`rptDevAudit`**，`_dump()` 统一 `payload.setdefault("label", "仪器有效性审核")`，覆盖全部返回分支（正常结论 / `_skip_payload` 待确认 / LLM 异常 / 无有效原始记录时输出空串）；② **原始记录仪器一致性审核**（`rpt_instrument_audit`）出参 `rptDevAudit` → **`originDevAudit`**，`_payload()` 增加 `"label": "原始记录仪器一致性审核"`；③ 级联同步：`state.py` 7 处字段（`GlobalState`/`GraphOutput`/`InstrumentAuditOutput`/`RptInstrumentAuditOutput`/`StageComplianceSplitInput`/`SummaryAuditInput`/`ReportWebviewInput`）、`summary_audit_node`（`_parse_dev_audit(state.rptDevAudit, state.originDevAudit)`，日志与透传同步；解析侧继续以 `label` 优先、中文默认值兜底）、`report_webview_node._DIM_GROUPS`、`tests/test_graph_contract.py`、`tests/test_missing_data_pending.py`。**注意语义已互换**：现 `rptDevAudit`=仪器有效性审核（原始记录侧），`originDevAudit`=原始记录仪器一致性审核（报告侧）。验证：`pytest src/tests` 413 passed，仅 2 项既有基线失败（封面 `hasCover` 跳过断言 / 提示词快照），与本轮无关。
- **[已完成] 「原始记录仪器一致性审核」迁至「多源数据审核」分组，串在 `record_crosscheck` 之后（方案 A：严格串行）**：`graph.py` 边调整——① 删除 `instrument_audit → rpt_instrument_audit`；② 新增 `record_crosscheck → rpt_instrument_audit`；③ `join_compliance` 汇聚列表去掉 `rpt_instrument_audit`（避免跨分组屏障，合规性分组仪器分支缩为 `lims_fetch_instrument → instrument_audit` 2 节点）；④ 多源分组汇聚必须等 `rpt_instrument_audit`（漏掉会让 `summary_audit` 在 `originDevAudit` 写入前读到空值）。**平台校验器约束（踩坑记录）**：汇聚目标只能由一条 list 边收拢，且 list 内不能同时混入「分发节点的直接子节点」与「更深层节点」，同时任一节点不得有两条最终再次汇聚的分支（否则报「并行节点汇聚错误」）。因此新增 2 个透传对齐节点 `stage_multi_date_sync`（`date_logic_audit` 之后）/ `stage_multi_entrust_sync`（`entrust_consistency` 之后），使三条分支深度一致，汇聚边统一为 `add_edge(["stage_multi_date_sync", "stage_multi_entrust_sync", "rpt_instrument_audit"], "join_multi")`；`state.py` 新增两个空透传入参模型（`StageMultiDateSyncInput`/`StageMultiEntrustSyncInput`，输出统一复用 `StagePassOutput`），**业务字段零改动**。`summary_audit` 维度合并逻辑与字段名无关；`report_webview._DIM_GROUPS` 卡片归属（「仪器适配与超期审核」仍留在合规性审核大类）保持不变。
- **[已完成] 「原始记录标准一致性审核」比对口径改为「以原始记录为主侧、单文件内去重」（对齐仪器一致性审核）**：原实现按「报告全集 − 该份文件子集」取差集、且按文件分组不汇总，导致多份原始记录分工支撑同一报告时每份都缺别人的标准而全线假阳性。改为：① 只做**文件内去重**（标准号优先、无编号退回名称、同号多名称合并为 1 条并保留别名），**不跨文件汇总、不跨文件补全**；② 报告侧建 `by_code`/`by_base`（去年代号）/`by_name` 只读索引；③ 逐条主侧检索：编号命中且名称一致→一致，同编号名称不同→不一致，同基础号年代号不同→版本不一致，编号未命中但同名→标准号不一致，全未命中→报告未标注；④ **报告有而本份没有的依据不判定、不计数、不出明细**；⑤ 判定依据同范式：报告侧无「判定依据」栏/占位符而本份有值→不一致，本份有栏但空白且报告有值→不一致；⑥ `valid=False` 跳过；⑦ 输出契约不变（`label + 各份最差 status + fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]`，有差异逐条、全一致汇总一条）；⑧ 去掉大模型补说明，节点 agent→task，删除 `config/rpt_standard_audit_llm_cfg.json`；`summary_audit` 判定依据维度归属改为「有 fileItem/details 即归原始记录一致性审核」。测试：新增 `test_rpt_standard_audit.py`（13 例），改写 `test_rpt_judg_basis.py`/`test_judg_basis_missing_std.py`（报告多出不再判不一致），全量 816 passed；`test_run` 跑通
- **[已完成] 「原始记录标准一致性审核」入参收敛为报告/原始记录两路结构化数据，节点只做一致性比对**：`RptStandardAuditInput` 由 10 个字段裁剪为 `reportData` + `originRecordData`（删除 `reportText`/`StdAudit`/`limsStandardData`/`limsStandardStatus`/`lyName`/`testName`/`originTexts`/`orginfiles`）；`rpt_standard_audit_node` 重写为纯比对逻辑——检测依据取两侧 `detectionStandards`、判定依据取两侧 `judgStandards`（`tools/std_basis.judg_basis` + `basis_equal`），**移除**LIMS 版本号/废止核对（`_version_notes`、`_KNOWN_VERSION_UPDATES`、`prompts/standard_status_table.md` 引用）、适配性与有效性判定、报告全文正则兜底、`_has_origin_record`、全量模式 details；提示词同步改为一致性比对（`config/rpt_standard_audit_llm_cfg.json` 的 sp/up 只保留 `rptStdData/orgStdData/rptJudgData/orgJudgData`），模型结论仅取 `matched`，编号集合比对兜底防幻觉；`rptStdAudit` 输出精简为 `status/matched/orgStd/rptStd/summary/reason`，`rptJudgAudit` 输出 `status/matched/orgJudg/rptJudg/summary`（下游 `summary_audit`/`report_webview` 解析逻辑不变）。测试同步：`test_rpt_judg_basis.py` 改为覆盖 `_judg_payload` 一致性三态，提示词快照已刷新
- **[已完成] 三处标准类输出变量改名并补充 label（与仪器/设备维度同一套口径）**：`StandardAuditOutput.StdAudit → rptStdAudit`（JSON 内 `label=标准有效性审核`，由 `_dump` 统一 `setdefault` 注入，含待确认/大模型失败各分支）；`RptStandardAuditOutput.rptStdAudit → originStdAudit`（`label=原始记录检测标准一致性审核`）、`rptJudgAudit → originJudgAudit`（`label=原始记录判定标准一致性审核`），两个输出分别由 `_dump(payload, _LABEL_STD/_LABEL_JUDG)` 注入 label。级联同步：`state.py` 20 处字段定义（GlobalState/GraphOutput/两个 Output/StageComplianceSplit/SummaryAudit/ReportWebview 等）、`summary_audit`（改读 `state.rptStdAudit`/`state.originStdAudit`/`state.originJudgAudit`，维度解析入参顺序与口径不变）、`report_webview`（`_JUDG_FIELD=originJudgAudit`，标准维度字段对调为 `originStdAudit`+`rptStdAudit`）、契约测试与相关单测、`AGENTS.md` 变量表；**空结果分支（无有效原始记录时）仍输出空串，不带 label**，语义与仪器侧一致
- **[已完成] 「原始记录标准一致性审核」迁至「多源数据审核」分组，串在「原始记录仪器一致性审核」之后（方案 A：严格串行）**：新链路 `record_crosscheck → rpt_instrument_audit → rpt_standard_audit → join_multi`；`graph.py` 边调整——① 删除 `standard_audit → rpt_standard_audit`；② 新增 `rpt_instrument_audit → rpt_standard_audit`；③ `join_multi` 汇聚 list 的第三条 tip 由 `rpt_instrument_audit` 换成 `rpt_standard_audit`；④ `join_compliance` 汇聚 list 改回 `["coding_audit", "instrument_audit", "standard_audit"]`（标准分支缩为 `lims_fetch_standard → standard_audit` 2 节点）。该节点入参只有 `reportData` + `originRecordData`，**与 `rpt_instrument_audit` 无数据依赖**，本次仅为归属/阅读顺序调整；`state.py`、`summary_audit`（`_parse_std_audit(state.rptStdAudit, state.originStdAudit)`）、`report_webview` 维度卡片（「标准适配及废止审核」保持原样）均不改。验证：全量测试仅剩 1 项既有基线失败（封面 `hasCover`），`test_run` 端到端输出与迁移前一致（12 类问题 / 6 项待确认，`originStdAudit` 等 JSON 及 label 不变）
- **[已完成] 「原始记录一致性审核」节点更名为「温湿度逻辑审核」**：仅改节点标题与描述（`record_crosscheck_node` 函数名/文件名/`add_node` id/`metadata` 与配置文件均不变，画布按 docstring 的 `title` 展示）：title 由「原始记录一致性审核」→「温湿度逻辑审核」，desc 重排为主职责在前——先做环境条件温湿度逻辑审核（`tepAudit`），再说明同一节点仍保留三方交叉比对（`originRecordAudit`）。**行为与输出零改动**：`originRecordAudit`/`tepAudit` 字段、汇总维度名（多源数据审核-原始记录一致性审核）、`report_webview` 卡片均保持原样；`graph.py` 相关注释同步更新
- **[已完成] 删除「多源数据分组-日期分支对齐节点」并将「温湿度逻辑审核」移到「报告日期逻辑审核」之后**：`graph.py` 删除 `stage_multi_date_sync` 的 import/`add_node`/两条边（`stage_multi_split → record_crosscheck`、`date_logic_audit → stage_multi_date_sync`），新增 `date_logic_audit → record_crosscheck`，`join_multi` 汇聚改为 `add_edge(["stage_multi_entrust_sync", "rpt_standard_audit"], "join_multi")`；删除 `src/graphs/nodes/stage_multi_date_sync_node.py` 与 `state.py` 的 `StageMultiDateSyncInput`（节点数 54 → 53）。**注意**：不能只删占位节点——那样 `date_logic_audit` 会同时是 `stage_multi_split` 的直接子节点与汇聚 tip，必然触发平台「并行节点汇聚错误」；把温湿度逻辑审核串到它后面正好消解该冲突，`stage_multi_entrust_sync` 仍必须保留。验证：全量测试 409 passed（仅剩 1 项既有封面基线失败），`test_run` 端到端输出与改动前完全一致
- **[已完成] 仅移动「温湿度逻辑审核」，仪器/标准两个一致性节点不跟随（方案 A）**：`graph.py` 删除 `record_crosscheck → rpt_instrument_audit`，新增 `stage_multi_split → rpt_instrument_audit`（仪器→标准链自成第 3 支），`join_multi` 汇聚改为 `add_edge(["record_crosscheck", "stage_multi_entrust_sync", "rpt_standard_audit"], "join_multi")`。多源分组由此回到三支并列（温湿度 / 委托单 / 仪器+标准），温湿度逻辑审核与仪器、标准一致性改为并行；`stage_multi_entrust_sync` 保留（委托单支末尾仍需非直接子节点）。`state.py`/`summary_audit`/`report_webview`/两节点入参与提示词均未改。验证：全量测试 409 passed（仅剩 1 项既有封面基线失败），`test_run` 端到端跑通，各输出字段与 label 保持原样（条数差异属模型非确定性，非结构问题）

- **[已完成] 「多源数据分组-委托单分支对齐」节点更名为「多源数据分组-委托单审核结果透传」**：仅改节点标题与描述、同步文档与注释——`nodes/stage_multi_entrust_sync_node.py` 模块/函数 docstring 的 `title` 改为「多源数据分组-委托单审核结果透传」、`desc` 改为「委托单一致性审核结果（`entrustAudit`）由全局状态原样透传给 `join_multi`/`summary_audit`，节点不读取/修改审核数据、仅作等待汇聚」；`state.py` 的 `StageMultiEntrustSyncInput` docstring、`graph.py` 两处分支注释同步。**函数名/文件名/`add_node` id/`metadata`/出入参/边结构全部不变**（画布按 docstring 的 `title` 展示），因此不影响 DAG 校验与运行结果。

- **[已完成] 「报告日期逻辑审核」节点更名为「日期逻辑审核」**：仅改节点标题与说明、同步文档与注释——`nodes/date_logic_audit_node.py` 模块 docstring 与函数 docstring 的 `title` 改为「日期逻辑审核」；`state.py` 的 `DateLogicAuditInput`/`DateLogicAuditOutput` docstring、`graph.py` 两处分支注释、`summary_audit` 解析函数 docstring 与告警日志同步；`AGENTS.md` 节点清单/DAG 结构/输出变量表引用同步。**函数名/文件名/`add_node` id/出入参/审核规则（R1-R5）/输出变量 `rptDateAudit`·`DateAudit` 全部不变**，运行结果不受影响。

- **[已完成] 原始记录「基础数据抽取」与「仪器清单抽取」合并为单节点（方案B：单次 lite 调用）**：① `equipment_extract` 节点与 `config/equipment_extract_llm_cfg.json` 删除，`equipmentCodes`/`equipmentList` 改由 `aux_structured_extract` 单节点一次性写出，原始记录侧由"三兄弟"收敛为"两兄弟"（`aux_structured_extract ∥ record_origin_no_extract` → `record_extract_group`），主图节点数 53→52；② 正则抽取逻辑抽到 `nodes/_equipment_extract_helper.py`（锚点段落/仪器编号单元格/去重/合并），仍**零 token** 运行，结果作为 `equipmentPrior` 注入提示词，模型只做"保留先验 + 补齐其余"，仅 **1 次 lite 调用**（省掉原 mini 兜底调用）；③ `aux_structured_extract` 提示词新增仪器先验规则（第 7/8 条）与 `{{equipmentPrior}}` 入参，输出 schema 不变；④ `state.py` 删除 `EquipmentExtractInput/Output`，`AuxStructuredExtractOutput` 增加 `equipmentCodes`/`equipmentList`；⑤ 节点显示名改为「原始记录结构化抽取（基础数据+仪器清单）」，函数名/文件名/`add_node` id 不变，画布位置沿用。⑥ 文本口径：仪器正则与模型共用 `originTexts` 全文，基础抽取仍走"文本 > 知识库"，避免表格结构丢失。

- **[已完成] 节点显示名回退为「原始记录基础数据抽取」**：合并后的节点标题由「原始记录结构化抽取（基础数据+仪器清单）」改为「原始记录基础数据抽取（含仪器清单）」，业务逻辑、一次调用策略、输入输出与 DAG 结构均不变（仍同时产出 `originBaseData`/`equipmentCodes`/`equipmentList`）。

- **[已完成] 合并节点标题精确为 10 字「原始记录基础数据抽取」**：去掉括号说明后画布标题为 10 个汉字；节点仍为一次调用同时产出基础数据与仪器清单（`originBaseData`/`equipmentCodes`/`equipmentList`），逻辑与 DAG 不变。

- **[修复] 原始记录基础数据抽取提示词先验占位符纠错**：`config/aux_structured_extract_llm_cfg.json` 的 `up` 中「先验清单」段误写为 `{{originTexts}}`（渲染后原文重复、正则先验静默丢失），已修正为 `{{equipmentPrior}}`；新增 `src/tests/test_aux_prior_prompt.py` 契约测试（占位符唯一性、SP 先验规则、渲染后先验与原文互不替代），并补充 `assets/mock/原始记录_仪器先验.docx` 作为先验链路回归样本（含 3 台 `ZDJC-*` 编号仪器）。

- **[变更] `originRecordData.equipment` 只保留 `name`/`no`**：`_equipment_extract_helper.merge_equipment` 不再合并/透出 `model`/`calibDate`/`validUntil`/`certNo`，统一输出 `{"name","no"}`；`record_extract_group` 汇聚时同样只写 `name`/`no`；配套精简 aux 提示词（第 3/5 条与输出 schema 改为 `[{"name":"","no":""}]`，型号列不输出），降低输出 token。下游兼容性已确认：`_canonical.normalize_equipment`、`instrument_audit._device_lines` 优先读 `name`/`no`，比对口径不变。

- **[已完成] 「仪器有效性审核」改造为「报告仪器数据组装」并前移至 LIMS 取数之前**：① 节点 `instrument_audit` 删除，新增 `rpt_instrument_assemble`（task，无 LLM/无配置）：**入参仅 `reportData`**，输出 `{checkDate(YYYY-MM-DD), equipmentCodes[]}`（报告 `testDate` 归一、`equipment[].no` 去重）；② 边改为 `stage_compliance_split → rpt_instrument_assemble → lims_fetch_instrument`，`join_compliance` 收拢节点改为 `lims_fetch_instrument`；③ `lims_fetch_instrument` 出参由 `limsEquipmentData`/`limsEquipmentStatus` 改为 **单一 `rptDevAudit`**（JSON：label/status=待确认/test_date/equipment_codes/equipment/lims_status/overall_summary），只透出 LIMS 台账、不代替审核，避免汇总层把"未判定"误当"通过"；④ 删除 `config/instrument_audit_llm_cfg.json` 与提示词快照，`InstrumentAuditInput/Output` 替换为 `RptInstrumentAssembleInput/Output`；⑤ 单测改为组装节点 + LIMS 节点（monkeypatch 取数）。

- **[已完成] `equipmentCodes` 归属收敛：从「原始记录基础数据抽取」移交「报告仪器数据组装」**：① `AuxStructuredExtractOutput` 删除 `equipmentCodes` 字段，`aux_structured_extract` 只输出 `originBaseData`（含合并后 `equipment`）与 `equipmentList`，不再写全局 `equipmentCodes`；② `rpt_instrument_assemble` 保持**入参仅 `reportData`**、输出 `{checkDate, equipmentCodes}`（`testDate` 归一为 `YYYY-MM-DD`、`equipment[].no` 兼容 `no`/`equipmentNo`/`instrument_id` 按出现顺序去重，无编号项忽略）；③ `GlobalState.checkDate`/`equipmentCodes` 描述改标注真实来源（报告侧由 `rpt_instrument_assemble` 组装，`equipmentCodes` 不再来自原始记录侧）；④ `lims_fetch_instrument` 读取链路不变（`stage_compliance_split → rpt_instrument_assemble → lims_fetch_instrument`），确保 LIMS 查询入参只来源于报告数据口径

- **[已完成] 节点显示名「标准有效性审核」更名为「报告标准数据组装」**：仅改画布标题（`standard_audit_node` 的 docstring `title`）与相关文档描述，节点 id `standard_audit`、文件名、`config/standard_audit_llm_cfg.json`、`StandardAuditInput/Output`、DAG 边（`lims_fetch_standard → standard_audit → join_compliance`）以及输出 `rptStdAudit` 的 `label=标准有效性审核`（审核维度名，下游 summary/webview 依赖）全部保持不变
- **[已完成] 「报告标准数据组装」改为纯数据组装、`standard_audit` 分支次序对调**：`StandardAuditInput` 收敛为仅 `reportData`（删除 `limsStandardData`/`limsStandardStatus`/`originTexts`/`orginfiles`/`standardCodes`/`lyName`/`testName`），`StandardAuditOutput` 改为 `{checkDate, standardCodes}`（`checkDate`=报告 `testDate` 归一 `YYYY-MM-DD`，解析不出为空串；`standardCodes`=报告 `detectionStandards` 按 `normalize_code` 去重保序、为空回退 `judgStandards`），节点去除大模型调用（`add_node` 去掉 agent metadata，删除 `config/standard_audit_llm_cfg.json` 及提示词快照）。`lims_fetch_standard` 出参改为单一 `rptStdAudit`（删除 `limsStandardData`/`limsStandardStatus`，`GlobalState` 同步删除这两个键）：携带 LIMS 原始台账与取数状态，status 恒为 `待确认`、`standard_review` 固定空数组，仅取数不判现行/废止。DAG：`stage_compliance_split → standard_audit → lims_fetch_standard`，三支末尾仍为 `coding_audit` / `lims_fetch_instrument` / `lims_fetch_standard`（分支长度各 2，等长）。**并行写 `checkDate` 的处理**：`rpt_instrument_assemble` 与 `standard_audit` 同为 `stage_compliance_split` 的子节点，同 superstep 重复写同一键会触发 `InvalidUpdateError`，因此 `GlobalState.checkDate` 声明为 `Annotated[str, _prefer_non_empty_text]`（非空优先 reducer），两节点各自按 `reportData.testDate` 归一写入、由 reducer 合并；`test_graph_contract` 的并行冲突断言同步允许「声明了 reducer 的通道」
- **[已完成] 「报告仪器数据组装」输出补回 `checkDate`**：`RptInstrumentAssembleOutput` 增加 `checkDate`（取 `reportData.testDate` 归一 `YYYY-MM-DD`，解析不出为空串）与 `equipmentCodes` 并列；为支持两个并行组装节点同时写 `checkDate`，`GlobalState.checkDate` 改为 `Annotated[str, _prefer_non_empty_text]`（空值不覆盖已有值，报告侧日期缺失时保留原始记录侧日期兜底），`test_graph_contract.test_parallel_branch_outputs_do_not_conflict` 增加 reducer 通道白名单；实测不再触发 `InvalidUpdateError`，`lims_fetch_instrument` / `lims_fetch_standard` 的 `test_date` 均正确取到 `2023-07-15`
- **[已完成] 删除 `equipmentList`（冗余清单通道）**：`AuxStructuredExtractOutput` / `GlobalState` / `RecordExtractGroupInput` 三处 `equipmentList` 字段删除，`aux_structured_extract` 出参仅 `originBaseData`（正常路径它与 `originBaseData.equipment` 完全重复，合并时零新增）；`record_extract_group` 改为只对 `originBaseData.equipment` 做 `{name,no}` 归一与编号去重，不再做跨来源幂等合并。收益：模型失败/无结构化结果时不再出现"只有仪器"的半成品 `originRecordData` 污染 `entrust_consistency`/`record_crosscheck`/`rpt_standard_audit`/`qualification_audit` 等按字段缺失判定的审核维度；`originRecordData.equipment` 语义不变，原始记录仪器一致性审核取数不受影响
- **[已完成] 节点标题「多源数据分组-委托单审核结果透传」→「委托单审核结果透传」**（`stage_multi_entrust_sync`，节点 id/文件名/逻辑不变，仅改画布标题与模块 docstring）
- **[已完成] `entrust_consistency` 删除输入变量 `entrustFetchStatus`**：`EntrustConsistencyInput` 收敛为 `{reportData, entrustData, originRecordData}`，节点不再读 LIMS 取数状态；委托单为空时仍统一降级为**待确认**（reason 改为合并表述「接口未返回或委托单缺失」，不再区分 error/empty）。`GlobalState.entrustFetchStatus` 与 `entrust_fetch` 的输出保持不变（仍可供报告/排障展示），仅该审核节点不再消费

## 测试与验证

### 离线契约测试（不调用外部服务）
```bash
PYTHONPATH=/workspace/projects/src uv run pytest src/tests -q
```
覆盖内容（`src/tests/test_graph_contract.py`）：
1. 主图可加载且为无环图；
2. 所有节点函数签名为 `(state, config, runtime)`，`runtime` 标注 `Runtime[Context]`，入参/出参为 `state.py` 中的独立类型且互不相同；
3. 同一父节点下的并行子节点输出字段不冲突（防止 LangGraph 并行写同一状态键）；
4. `config/*.json` 均含非空 `config.model`/`sp`/`up` 且 `tools` 为数组；
5. `GraphOutput` 的 19 个变量均有节点产出（各维度审核结论变量 + `InvalidQual`/`InvalidOrigin`/`InvalidRpt` 标记 + `inputError`；`reportNoData`/`originNoData`/`guardStats` 已收敛为内部状态字段，不再对外输出）。

### 端到端验证
- 使用 `test_run` 传入真实报告/原始记录 URL（`assets/mock/` 下文件需先上传对象存储取 URL），确认 `totalResult`、`rptReview.rptQualificationAudit` 等维度输出均有值；
- 入参缺失场景：`reportfiles` 为空 → `InvalidRpt={"status":"1","message":"未获取到报告文件"}`（**status=1 = 未获取到**，与 `state.py` 定义一致）；`lyName` 为空 → `totalResult` 以「入参校验未通过：未获取到领域名称」开头；两者均缺失时两个字段都有值，且不进入审核流程。`hasCover` 不传不影响流程（由 `cover_extract` 自行判定）；
- 报告份数不设上限、单份文件 url 为空不再拦截（由下游抽取按空文本兜底）。
- `orginfiles=[]` 时原始记录相关审核应整体跳过，不产生误判。

### 抽取质量与空槽核实（本轮变更）
- `src/tests/test_extract_quality_and_slot.py`（11 项）覆盖：空槽结构化定位（有内容/空括号、页码记录）、第二通道同锚点同引导词回填、无证据不猜内容、引导词不一致不回填、配平感知版式还原（括号完整才拼、空括号保留）、可疑页标记、可疑页上的空槽条目降待确认（正常页仍不通过）、docx 全结构通道覆盖 `w:ins`/超链接/文本框/表格、第二通道与主通道一致时丢弃。
- 端到端：`test_run` 传入 `assets/mock/report_slot_case.docx`（括号内容以 `w:ins` 修订插入方式存在，常规通道抽不到）→ 日志「空槽二次核实：回填 1 处，未核实 0 处」，`rptContentAudit` 为 `{"status":"通过","total_count":0}`，不再出现「空括号/空项 不通过」。
- 复跑基线：`PYTHONPATH=/workspace/projects/src uv run pytest src/tests -q` → 153 项全通过。

### 多文件报告分册（本轮变更）
- **背景**：一份报告会被拆成多份文件上传（`reportfiles` 为文件数组），各份**按上传顺序即文档顺序**，且**印刷页码跨份连续**（第 1 份到第 30 页，第 2 份从第 31 页开始）。
- **入参契约**：`GraphInput.reportfiles` / `GlobalState.reportfiles` 改为 `ReportFileList = Annotated[List[File], BeforeValidator(_coerce_report_file_list)]`（`state.py`），**单文件对象入参自动归一为数组**，历史调用方无需改造；画布开始节点展示为「文件数组」上传组件。
- **合并与页平移**：`_report_parts_helper.merge_report_parts()` 逐份调用 `extract_file_text()`（复用文字层/多模态OCR/扫描PDF逐页OCR兜底），把每份的**局部页标记**`【第k页】`平移为**全局页标记**`【第(offset+k)页】`，再以换行拼接成单一 `reportText`。
  - `offset` 取值：**始终按物理页序累加**（第 n 份偏移 = 前 n−1 份页数之和）。报告首部常有无页码的封面/声明/目录等前置页（如 `assets/房屋排查普查报告.pdf` 前置 4 页），印刷页码会与物理页序错开固定值，**不能**用「印刷页码 − 1」当偏移（否则第 2 份会与第 1 份页重叠）；全局页 = 物理页序，`format_audit` 才能用「物理页 − 印刷页」众数推出正文起点。
  - 印刷页码解析 `_label_of()` 只扫页首/页尾 200 字符，且分数式（`31/60`）与简单页码（`第31页`）要求独占一行，避免把正文「详见第3页」、日期 `2024/06/01` 误判为页码。
  - `pageRouter`（全局页 → (文件, 局部页)）供空槽页图定向核对使用；页图核对与多列表格页探测均按「该份文件 + 局部页」路由后回填全局页。
- **分页连续性校验（只记录不阻断）**：份间 `printedStart == 上一份 printedEnd + 1`；份内 `抽取页数 == printedEnd − printedStart + 1`。任一不符 → `reportPartsStatus.continuityOk=False` + `message`（写明缺页位置），**流程继续**：缺页/漏传由下游页码类审核给出「不通过/待确认」结论，页脚识别噪声不会导致整单失败。**不校验**「第 1 份 printedStart 必须为 1」（前置页无页码属正常）。
- **无法判定不阻断**：印刷页码识别不到时只记 `reportPartsStatus.verify="unverified"` 与 warning，按页数累加继续（无法判定 ≠ 判定不连续）。
- **其他口径**：知识库只入一份合并文档；`build_report_id(report_text, part_names)` 多份时把「份数 + 各份文件名 + 文本首段」一起入哈希（单份行为与历史一致）；审核结论页码**不带**「第几份文件」；`report_records` **不存**分册元信息。
- **测试**：`src/tests/test_report_parts.py`（11 项）覆盖页标记平移、页脚页码解析、连续/缺页判定、前置页无页码、单文件不受影响、入参数组校验、主图无分册闸门拓扑。复跑基线：`PYTHONPATH=/workspace/projects/src uv run pytest src/tests -q` → 415 项全通过。

### 多列表格页「错位类」结论降级（本轮变更）
- **现象**：`assets/房屋排查普查报告.pdf`（257 页缺陷清单表）第 210 页被判「序号 199 的缺陷描述排版错位，“层”字错位到括号内容之后」，另有大量表头被判「典型照片度 文字错位」；实际印刷版面正常。
- **根因**：PDF 文字层按**视觉行**拼接，同一视觉行内的多个单元格碎片被压成一行。坐标实证（第 210 页）：`2~3×B~C轴二` 在 x≈98/142、`层` 在 x≈125（同属「检查位置」单元格的换行内容），而 `=0.12mm)` 在 x≈197（属「缺陷描述」列），文字层输出成 `层          =0.12mm)` → 模型读成“层”错位到括号之后。原页级信号 `single_char_lines` 抓不到（该行不是单字行）。
- **修复**：
  1. `_input_extract_helper.detect_table_layout_pages()`：用 pymupdf 文字坐标识别「多列表格页」（`TABLE_COL_GAP=25pt` 跨列间隙、列簇 ≥3、跨列行占比 ≥0.35；本报告命中 244 页），`input_extract_node` 传入 `page_quality_report(..., table_pages=)`，输出 `extractionQuality.table_pages` 与逐页 `table_columns` 标记。
  2. `format_audit_node._downgrade_table_layout_items()`：条目 field/type/summary 含「错位/排版/拆分/拼接/列标题」等关键词，或 type 为 `编号不一致`/`章节序号异常`，且引用页中表格页占比 ≥0.6 时，`match` 降为「待确认」并追加「疑为抽取伪影，需人工复核」（实测第 210 页「序号出现 1199」= 相邻行 `1` 与 `199` 拼接）；引用页含普通正文页时保持原判定（如第 7 页检测依据括号混用仍不通过）。
  3. `format_audit_node._drop_self_dismissed_items()`：丢弃 summary 已自述「无需处置/属抽取伪影/符合规则」却仍标「不通过」的自相矛盾条目；判定走 `_is_self_dismissed_summary()`，除命中既定词表外，还按「肯定语义且无任何缺陷表述」的句式兜底（覆盖 `与其他页一致 / 无格式错误 / 全篇一致` 等词表补不完的变体，典型如「第239页页眉编号与其他页一致，但页脚页码为235，无格式错误」）；`_drop_page_rule_items()`：丢弃表格页上的「正文完全一致/疑似重复页」条目（重复页/空白页/页码跳重号由系统页码规则统一判定，模型不得输出；照片页文字层只剩表头会造成此类误报）。
  4. 提示词收口：`config/chunk_scan_llm_cfg.json`（分栏/文本框假象条款后）与 `config/format_audit_llm_cfg.json`（S9 格式异常）补「表格清单页文本层按视觉行拼接，列标题与相邻列相连（典型照片度）、单元格换行字被甩到括号内容之后（层）属抽取伪影，不得判格式异常/排版错位」。
- **验证**：`pytest src/tests` 227 项全通过（新增 `test_table_layout_offset.py` 9 项）；`test_run` 复跑同一 257 页 PDF：第 210 页「错位」「序号 1199」条目与「典型照片度」表头条目、照片页「疑似重复页」条目均消失或降为待确认，真实问题保留（第 151 页裂缝长度 m/mm 错别字、页码书写形式缺空格）。

### 页码精确化 + 同字段问题聚合（本轮变更）
- **A. 页码精确优先**：`format_audit._build_chunked_payload.push()` 改为 `page = 精确页(raw.page) or 分片范围(raw.pages)`、`pages = 分片范围 or 精确页`，输出同时保留 `page`（模型定位的具体页）与 `pages`（所在分片覆盖页）；`count`、`details` 也一并在 push 时透传（此前会被重建丢弃）。
- **C. 同字段同类型聚合**：`issue_reduce._merge_by_field()` 在「系统性问题合并 / 内容重复合并」之后、错别字聚合之前执行，按 `scope + type + field` 聚合多处出现的定位型问题：`count` 记处数、`page/pages` 给页范围、`summary="共 N 处：1) …（第X页）；2) …"`、`details` 保留逐处 `{page, pages, chunk_id, summary}`；字段名为空或「未命名审核项」、带 `count` 的已聚合条目、含「重复」的条目不参与聚合（避免误并）。
- **汇总口径**：`summary_audit._merge_by_type()` 多条目分组时 `count`/`places` 改为按上游 `count` 累加，避免「字段聚合后再按类型聚合」导致处数被重复压缩。
- **定位口径**：输出条目现在可回溯「具体第几页（page）」+「所在分片页范围（pages）」+「逐处明细（details.chunk_id/page）」，不再只有分片范围。

### 错别字按「类」聚合 + 页码归一（本轮变更）
- **新增工具** `nodes/_issue_merge_helper.py`：`normalize_page()`（把 field/summary 里的「第 N 页」回填到 `page`/`pages`）、`typo_pair()`（从“X”应为“Y”解析错字/正字）、`merge_language_items()`（按 `type + scope` 聚合语言类问题）。
- **聚合口径**：`LANG_MERGE_TYPES = ("错别字",)`；多条时输出一条 `field=错别字`、`count/occurrences=处数`、`page=页范围`、`summary="全文发现 N 处错别字：框加结构→框架结构（第8页）、…"`，`details` 保留逐处 `{page, wrong, right, summary}`；单条时仅补 `count`/`details`；`scope` 参与分组，避免格式/上下文两侧混并。
- **接入位置**：`issue_reduce`（去重→页码/页眉页脚合并→重复内容合并→**错别字聚合**→按页排序，且入口统一 `normalize_page`）、`format_audit`（分片模式 `_build_chunked_payload` 与整篇模式 `_to_content_payload` 均聚合）、`context_audit._merge_items`。
- **汇总层**：`summary_audit._merge_by_type()` 单条分支保留上游已带 `count` 的处数，不再重置为 1；`places` 改为按计数累加，`total_count` 处数口径正确。
- **排障要点**：错别字不再逐条罗列，问题数按「类」计；若需逐处明细看 `details`。

### 数据取不到时统一改判「待确认」（本轮变更）
- **统一口径**：报告封面 / 委托单 / 原始记录 / 仪器设备 / 标准编号等维度，凡是**上游数据取不到**（接口失败、未维护、解析为空）导致无法比对的，一律 `status=待确认` + `reason`，不产出不合规项、不计入问题数；**报告自身内容缺陷仍判不合规**（如报告未标注标准编号、报告未列仪器设备）。
- **状态位补齐**：`lims_fetch_instrument`、`lims_fetch_standard` 新增 `limsEquipmentStatus` / `limsStandardStatus`（`{status: ok|empty|error, message}`），`_lims_system_helper` 新增 `fetch_instruments_detail()` / `fetch_standards_detail()`，用于区分「接口失败」与「确实没有数据」。
- **改判清单**：`record_crosscheck`（原始记录结构化数据缺失 → 待确认，`pending_payload()` 替代 `invalid_payload()`）；`instrument_audit`（`_skip_payload` 改待确认 + LIMS 台账非 ok 不判超期）；`rpt_instrument_audit`（两侧均无仪器 / LIMS 台账缺失 → 待确认，`无法判定` 并入待确认）；`standard_audit` / `rpt_standard_audit`（两侧均无标准编号、LIMS 标准台账缺失 → 待确认，`_STATUS_UNKNOWN` 统一为「待确认」）；`origin_format_audit`（无检测数据/样品信息 → 「无效原始记录文件」待确认 + `reason`，`InvalidOrigin` 仍为 0）；`cover_audit`（`_pending_payload(reason)` 不再把原因塞进 `comparisons[].field`）。
- **reason 字段**：上述节点输出 JSON 新增 `reason`（待确认原因，人工复核用，向后兼容）；`summary_audit` 的封面/仪器/标准/一致性维度待确认清单改为透出节点 `reason`；`report_webview` 大类状态改为三态（通过/待确认/不通过），新增「待确认事项」区块与 `待确认` 徽标。
- **验证**：`pytest src/tests` 92 项全通过（新增 `test_missing_data_pending.py` 6 项）；`test_run` 端到端验证 LIMS 全故障场景——封面/委托单/仪器/标准/编码/资质全部为 `待确认`（不再出现「不合规」），真实数据不一致维度（原始记录一致性、日期逻辑、原始记录格式）仍判不通过。

### 报告编号前置与多值直达汇总（本轮变更）
- **拓扑调整**：删除 `stage_source_split`，由 `extract_inputs`（报告数据提取）直接作为 `input_validate` 校验通过后的首个数据节点；`number_extract` 紧随其后，成为报告侧与原始记录侧共同上游。
- **源数据提取**：新增 `stage_source_split`（纯透传 task 节点），作为抽取阶段入口统一扇出报告侧 `extract_inputs` 与原始记录侧 `origin_input_extract` 两路，替代原 `add_conditional_edges` 单目标限制的写法。
- **多值判定**：`number_extract` 对 `reportNo` 做标签前缀/NFKC 全半角/破折号/空白/大小写归一化后去重，≥2 个不同值置 `reportNoConflict=True` 并输出 `reportNoCandidates`；条件边直达 `summary`，其余抽取/审核/LIMS 节点全部不执行。
- **汇总早退**：`summary_audit` 首部判断 `reportNoConflict`，直接输出 `totalResult`（含候选编号）、`rptNoAudit`（严格 `{status, details}`：status=不通过，details 单项含 `type=报告编号`、`value=候选编号`、`match=不通过`、`Summary=编号冲突原因`）、`InvalidRpt={"status":"1"}`；网页「编码合规审核」显示不通过，其他维度显示未执行。
- **SP 同步**：`number_extract_llm_cfg.json` 的 `reportNo` 由单字符串改为 `[{value, context}]` 数组，并明确要求「全文出现多个不同报告编号时必须全部列出，禁止只取第一个」。
- **验证**：离线测试 19 项通过（新增编号归一化/冲突检测/路由/summary 早退测试）；主图 48 节点、63 边，`number_extract` 的出边为 `summary` 与 `stage_source_split`。

- **[已完成] 报告格式审核页码/页眉页脚系统性异常合并加固**：提示词虽要求「页眉页脚、页码的系统性同类异常各合并一条，禁止逐页罗列」，实测仍逐页输出，根因为三层叠加：①SP 第 23 条合并指令与第 26 条单页模板（"本页实际第N页，页脚标X"）冲突；②SP 未强制 type 归属，模型常输出空 type 或 type="格式异常"；③`_infer_type` 规则顺序让"不符"先命中「逻辑矛盾」，使页码问题脱离合并白名单，且 `_collapse_repeated_items` 仅认精确 type、无关键词兜底。修复：`config/format_audit_llm_cfg.json` SP 强化合并约束（同类问题只准出现一条、禁止逐页描述、summary 必须写"共N处、涉及第X-Y页"）、新增 type 归属强制条款、单页模板改为合并式；`format_audit_node.py` 中 `TYPE_RULES` 前置页码/页眉页脚规则（"页眉>页码>页脚标"优先级，避免与「逻辑矛盾/字段不一致」抢命中）、新增 `_merge_bucket()` 关键词兜底归桶、`_collect_page_refs()`/`_page_ref_hint()` 保留涉及页范围、`_collapse_repeated_items()` 改为按桶合并（单条时仍归一 type 保证下游统计一致）。新增 `src/tests/test_format_audit_merge.py`（8 项：type 正确/漂移为格式异常/无 type 含"不符"/页码与页眉页脚互不吞并/单条归一/无页码问题不误合并等）。验证：全量单测 40 项通过，test_run 端到端通过（`rptContentAudit` 无页码类重复条目）
- **[已修复] 页码/页眉页脚仍逐页罗列（提示词反例被模型照抄）**：实测输出仍为 `{"field":"第226页","type":"页眉页脚顺序错误","summary":"“第 222 页 共 251 页”顺序错误…"}` 逐页条目，根因为 `config/format_audit_llm_cfg.json` 的 sp 尾部「反例（禁止输出）」块给出了完整可比对的结构（`"field":"第6页"`、`"type":"页眉页脚顺序错误"`），模型把反例当输出模板照抄并逐页扩展；且该 type 不在 `TYPE_ENUM` 白名单内。修复：①sp 删除反例块，改为「输出硬约束」三条（field 禁写“第N页”、type 禁出白名单、页脚顺序差异不输出任何条目）；②P1 合并口径统一为「全篇同类只输出 1 条」，修正原 P1-4「不得全篇合并」与示例 `共246处，涉及第6-251页` 的自相矛盾；③自查清单新增「是否出现顺序错误表述」「页码类是否已合并」两项；④up 补「页脚顺序差异一律不报」；⑤`format_audit_node.py` 新增 `_normalize_page_type()`（白名单外 type 含页眉/页脚→页眉页脚异常、含页码→页码异常）与 `_is_page_scoped()`（field 为页码/页眉/页脚或纯页号“第N页”），`_infer_type`/`_merge_bucket` 用「共N页」正则 + 顺序关键词兜底，且正则判定限定在页范围字段内避免误合并正文问题。新增 4 项单测（线上样本回归、带空格“共 251 页”、端到端 payload 归一并置 aNo=1、正文提及“共251页”不误合并）。验证：全量单测 44 项通过；test_run（120 页长报告）通过，`rptContentAudit` 页码类条目仅 1 条，无逐页罗列
- **[已修复] 页脚「书写先后」被当成问题输出（合并成一条仍带「顺序错误」）**：输出 `{"field":"页眉页脚","type":"页眉页脚异常","summary":"“第 2 页 共 251 页”顺序错误…（同类问题共 249 处，涉及第2-255页）"}`，说明**合并生效但过滤缺失**。根因四处：①`config/format_audit_llm_cfg.json` 的 **up** 残留「同一类页码顺序问题只能输出一条」——把"顺序问题"定义成需要报的一类项，与前一句"顺序差异一律不报"互相抵消，模型折中执行"报一条"；②sp 中"顺序"相关负面指令共 6 处（S1/P1-1/P1-6/P8-1/P8-7/硬约束3），长文档（251 页页脚反复出现）场景下负面清单反而起注意力提示作用；③代码层只合并、不丢弃，`_collapse_repeated_items` 取组内首条 summary 作 head，首条是顺序描述则整条带顺序措辞；④页范围 2-255 超出总页数 251，说明该批条目本属模型对页脚的误读。修复：①up 删除全部"顺序"措辞，只保留「页码异常/页眉页脚异常各合并一条 + summary 写共几处与涉及页范围」；②sp 将顺序相关表述从 6 处压到 2 处且改为中性描述（不再枚举"顺序错误/顺序不符/顺序颠倒/页序错误"关键词）；③`format_audit_node.py` 新增 `_is_order_only_item()`：含顺序措辞且不含「缺失/缺少/错位/冲突/跳号/重号/不连续/空白页/重复页/总页数/未标/未设置」等实质问题词的条目判定为纯书写先后问题，在合并前**剔除**；④剔除后若已无非合规项，status 不再维持「不通过」（避免"不通过却 0 条"矛盾）。新增 2 项单测（纯顺序条目被剔除且 status=通过、混有真实页码值错时保留真问题并重排 aNo）。验证：全量单测 45 项通过；test_run 通过，`rptContentAudit` 无页码/页眉页脚条目、无「顺序」字样
- **[已完成] 长文档审核链路三期改造（分片全覆盖 → 两阶段 → 同 type 合并）**：
  - **分片全覆盖**：新增 `doc_slice`（页标记优先切分，目标 7000 字符/片、硬上限 9000，正文落 `/tmp/audit_doc_cache/{md5}.json`，状态只留缓存键与统计）、`chunk_scan` + `graphs/loop_graph.py::chunk_loop_graph` 循环子图（每批 4 片线程并发，一次调用同时输出 format/language/context 三类问题）、`issue_reduce`（去重 + 同类合并 + 按页排序）。`format_audit`/`context_audit` 在分片模式下不再整篇入模（保留零 token 规则扫描），无分片结果时回退原逻辑。取代原 `clip_for_llm(60000)` 头尾截断（长报告仅约 20% 入模）。
  - **两阶段 + 锚点检索**：`_prescreen_helper` 三档分流——强信号（模板化重复/重复行/空值/占位符/留白）整片直审、低价值片跳过、其余交 `chunk_prescreen_llm_cfg.json`（`doubao-seed-2-0-mini-260215`）预筛，仅可疑点进强模型；强审输入收敛为「可疑片段 ±240 字窗口（≤2600 字符）+ 片段开头 800 字符」，并注入「检索截取说明」防止窗口边界被误判为截断。`_anchor_helper` 提供编号/日期/标准/仪器/结论/样品六类锚点窗口（≤12k 字符）、封面片段、字段级混合片段，`number_extract`/`cover_audit`/`structured_extract` 不再整篇入模。
  - **同 type 合并**：`summary_audit._merge_content_audit` 内按 `TYPE_ENUM` 归并，每组 1 条、单一 `aNo`（按 `TYPE_ORDER` 重编号）、`count` 计数、`details` 存合并前全量条目、`page`/`pages` 取页区间；`summary` 用「共 N 处：1) 第X页 …；2) …」**全量**列出（不设条数/总长上限），单条上限 300 字符；「其他」类按 `【内容重复】/【内容截断】/【格式杂项】` 分段；已带 `count` 的条目幂等跳过。payload 新增 `total_count`，`totalResult` 口径为「共 N 类问题、合计 M 处」。
  - **分片统计**：`scanCoverage` 含 `total_chars`/`covered_chars`/`total_chunks`/`scanned_chunks`/`failed_chunks`/`page_count`/`prescreened_chunks`/`deep_scanned_chunks`/`prescreen_skipped_chunks` 等纯统计字段，**已去掉 `mode` 与 `coverage_ratio`**（审核结论不再透出覆盖率）；问题项带 `page` 定位。
  - **验证**：`pytest src/tests` 86 项全通过（`test_doc_slice.py` 5 项、`test_prescreen_anchor.py` 12 项、`test_merge_by_type.py` 14 项）；`assets/mock/长报告_120页测试.docx`（极端重复样张）32/32 片全覆盖、重复问题收敛为 1 条；`assets/mock/干净报告_40页.docx` 9 片预筛、7 片精审、2 片跳过。
- **[已完成] 封面字段缺失改由封面审核判定（格式审核去重）**：线上出现 `{"aNo":4,"field":"报告编号","type":"字段缺失","match":"不通过","summary":"报告首页顶部报告编号字段为空（第1页）"}` 与 `工程名称` 同类条目落在「报告内容格式审核」结果里，与提示词「封面（第1页）由封面审核节点单独审核」冲突，根因两处——①`format_audit_node.drop_cover_items()` / `is_cover_item()` 仅匹配「封面」二字，模型把封面写成「报告首页…（第1页）」时未命中；②封面审核把 `fieldDiff` 中「报告缺失」一律降级为待确认，导致封面空字段在封面维度无人判定。修复：①`format_audit_node` 增加 `_COVER_PAGE_KEYWORDS`（封面/扉页/报告首页/首页/封面页）+ `has_cover` 场景下的 `_is_first_page_item()`、`_COVER_POSITION_HINTS`（顶部/页首/抬头）、`_COVER_FIELD_KEYWORDS`（报告编号/工程名称/委托单位…）三重兜底，`drop_cover_items(items, has_cover)` 贯通规则/分片/整篇三路（`_build_chunked_payload(..., has_cover)`、`_to_content_payload(..., has_cover)`）；②`cover_audit_node` 新增 `_REQUIRED_COVER_FIELDS`（报告编号、工程名称）、`_required_missing_comparisons()`（报告缺失且 LIMS 有值 → `matched=不一致` + `summary=报告封面「X」字段为空（字段缺失）`）、`_merge_required_comparisons()`（覆盖模型同字段结论并强制不通过，双方缺失仍待确认）、`_cover_field_count()`（识别到封面但零字段 → 抽取失败，输出待确认，避免误判缺失）；③提示词同步：`cover_audit_llm_cfg.json` 修正比对字段为 9 项、新增「封面必填字段完整性」规则 0、规则 4 限定仅非必填字段「报告缺失」才待确认，up 补判定提醒；`format_audit_llm_cfg.json` 硬约束第 9 条显式点名「报告首页顶部报告编号字段为空（第1页）」这类写法、自查清单新增封面条目检查；④`summary_audit._cover_issues()` 优先使用条目自带 `summary`，输出「报告封面「报告编号」字段为空（字段缺失）」而非空值比对描述。新增 `src/tests/test_cover_required_fields.py`（4 项）+ 格式审核封面口径 2 项。验证：`pytest src/tests` 123 项全通过
- **[已完成] 错别字与语句不通重复上报收敛（错别字优先）**：线上 `{"aNo":6,"field":"注意事项第6条","type":"语句不通","match":"不通过","summary":"…原文为“对鉴定报告若有 …逾期不予受理。异意”（第1页）"}` 与错别字条目 `异意→异议` 同处双报。根因：① 提示词 S6/S7 并列无互斥、无条件「按正字替换后再判断通顺」、版式假象排除清单不含「抽取顺序错位/分栏错位」；② 代码 `LANG_MERGE_TYPES` 仅含「错别字」，语病类条目不参与聚合、无跨类型交叉去重，去重键 `(field,type,summary)` 又带 type；③ 确定性规则项在模型调用之后才合并，模型不知道某处已按错别字上报。修复（方案一 + 方案二）：① `config/format_audit_llm_cfg.json`——S6 加「错别字优先，同处禁止再报语句不通/逻辑矛盾/格式异常」；S7 加「先按正字替换再判断通顺」「抽取顺序错位、分栏/文本框错位、标点被挤出句外、单字甩到段尾不判语句不通」；P3 加「一处文字只落一个 type，优先级 错别字 > 语句不通 > 逻辑矛盾 > 其他」；P8 自检新增两条交叉检查；输出硬约束加第 10 条；up 加同口径提醒。② `config/chunk_scan_llm_cfg.json`——文字质量拆成有优先级的检查顺序并加同口径互斥与版式假象排除，约束区加「type 归属唯一」。③ `_issue_merge_helper.py`——新增 `CROSS_TYPE_SUPPRESS_TYPES=("语句不通",)`、`MAX_QUOTED_LEN_FOR_SUPPRESS=80`、`_typo_hits()`、`_same_span()`、`_max_quote_len()`、`_typo_only_issue()`、`_suppress_typo_duplicates()`、`_annotate_suppressed()`；`merge_language_items()` 先在拍平后的条目上做跨类型抑制，被抑制的语病描述写入错别字明细 `note`（可回溯）；过抑制保护：错字长度 >4 字、引用原文 >80 字、页码明确不一致时一律不抑制，真实语病不受影响。新增 `src/tests/test_typo_duplicate_suppress.py`（6 项：假语病被抑制、真实语病保留、跨页不抑制、长引用不抑制、聚合条目仍生效、note 回写）。验证：`pytest src/tests` 128 项全通过；端到端 test_run 通过
- **[已完成] 「空括号/空项」不再误判为字段缺失（A+B+C 落地）**：线上 `{"aNo":7,"field":"工程概况","type":"字段缺失","summary":"工程概况段落存在多处内容空缺：“全线长度约9981.918米（含 ）”“线路长约 。”“包括 。”（第1页）"}` 属类型口径漂移。修复：**A 规则**——`config/format_audit_llm_cfg.json` 新增 S11「字段缺失/字段不一致」判定定义（必须“字段标签+值位为空+field 写具体字段名”，明确排除空括号/空项、跨栏/跨页/图片层取值问题），P3 优先级链改为 错别字 > 语句不通 > 逻辑矛盾 > **格式异常 > 字段缺失** > 其他并声明两者按证据形态互斥，P6 增加空括号/空项合并口径；**B 自检**——P8 新增第 18/19 条（空括号是否被报成字段缺失、字段缺失 field 是否为具体字段名），输出硬约束新增第 11 条，up 同步；`config/chunk_scan_llm_cfg.json` 内容格式段与 type 归属唯一约束同步同口径。**C 代码兜底**——`format_audit_node.py` 新增 `_EMPTY_SLOT_PATTERNS`（空括号/“约 。”“共计 。”“包括 。”“：。”“长度为 。”等空槽）、`_empty_slot_items()`（确定性产出 `type=格式异常, field=空括号/空项`，规则项在 `_rule_based_items()` 汇总）、`_is_empty_slot_evidence()`/`_reclassify_missing_field_items()`（模型把空项报成字段缺失时改判，段落名+空缺措辞亦改判）、`_merge_empty_slot_items()`（全篇合并为 1 条，摘要“共N处空括号/空项…”），并接入 `_to_content_payload()` 与 `_build_chunked_payload()` 两条链路。新增 `src/tests/test_empty_slot_reclassify.py`（6 项：空槽检出、正常句子不误判、段落名改判、真缺失保留、多空槽合并、payload 端到端）。验证：`pytest src/tests` 134 项全通过，pyright 0 错误
- **[已完成] D+E：版式还原 + 表格结构化 + 真假缺失分流**：**D 抽取侧修根因**——新增 `src/graphs/nodes/_layout_extract_helper.py`：`normalize_layout_text()` 做三类版式还原（括号跨行逐行拼回 `_join_open_brackets()`、标签与值跨行/分隔符拆开重拼 `_LABEL_TAIL_RE`+`_can_take_value()`、保留页标记与序号块不被误拼），`extract_table_fields()` 抽取「标签→值」（docx 走 python-docx 表格成对单元格，无表格或 pdf 走文本行「标签：值」与 `a | b` 行兜底），`match_field()`/`lookup_field_value()` 做标签归一命中（去空白标点、首两字容忍「线路长约 vs 线路长度」措辞差异）；`input_extract_node` 在取到报告文本后先 `normalize_layout_text()` 再抽表格字段，新增状态字段 `reportTableFields`（`GlobalState` / `ExtractInputsOutput` / `FormatAuditInput` 三处同名字段打通）。**E 判定侧分流**——`format_audit_node` 新增 `_slot_labels()`/`_resolve_layout_missing()`：对 `type=字段缺失` 与「空括号/空项」条目，若表格结构化结果里同标签有非空值 → `match` 降级为「待确认」，summary 追加“……表格结构化抽取到「X」有值“Y”，疑为版式或抽取导致的空缺，需人工复核”；结构化侧也为空则维持「不通过」（真缺失）。整篇 `_to_content_payload(..., table_fields)` 与分片 `_build_chunked_payload(..., table_fields)` 两条链路都接入，状态改用 `_status_with_pending()`（有确认不通过才不通过、仅有待确认条目则待确认、条目全被剔除回落通过）。**汇总口径同步**——`summary_audit_node` 新增 `_content_pending()`，`_content_issues()` 只取 `match=不通过`，格式维度带 `pending`；`_merge_content_audit()` 对待确认条目单列不参与 `_merge_by_type()` 计处，`merged_status` 由已确认条目决定，避免“待确认条目被计成 1 处问题并推成不通过”。新增 `src/tests/test_layout_and_missing_split.py`（8 项：括号跨行拼回、标签值重拼、序号块不误拼、docx 表格字段、文本兜底字段、假缺失降待确认、真缺失保持不通过、待确认不计处数）。验证：`pytest src/tests` 142 项全通过，pyright 0 错误；端到端 test_run 实测一次命中 E 流程（模型报「批准人员」字段缺失，结构化表格取到“王工”→ 自动降为待确认并给出复核说明，问题处数 1→0）
- **[已完成] F+G：抽取自检 + 空槽二次核实 + 配平感知版式还原（P0/P2 落地）**：线上 `{"field":"空括号/空项","type":"格式异常","summary":"共3处空括号/空项…如第1页“家丽路南侧，全线长度约 9981.918 米（含 ），电力隧道全线沿韶山路布置。其中”"}` 实为**抽取残缺**（原文「（含盾构井）」），而非报告漏填。**根因 1：抽取通道丢字**——单通道抽到的文本里括号已空，规则只看形状无从分辨。**根因 2：版式规整把残缺洗白**——旧实现无条件抹掉右括号前的换行，把「内容被抽到别处」的残缺压成标准空括号。修复：① **F 抽取自检**——新增 `src/graphs/nodes/_extract_quality_helper.py`：`EMPTY_SLOT_PATTERNS`（空槽模式单一来源，`format_audit_node` 改为 `from ... import EMPTY_SLOT_PATTERNS` 复用避免口径漂移）、`find_empty_slots()`（把空槽结构化定位为 页码/原文行/引导词 hint/标签候选 context/字符区间）、`page_quality_report()`（页级质量信号：`empty_page`/`single_char_lines`/`numeric_unit_break`/`bracket_imbalance`/`alt_channel_richer`，输出 `suspect_pages`，**刻意不把「有空槽」本身当可疑证据**，否则真漏填会被自身空槽无限降级）、`verify_and_fill_empty_slots()`（**空槽二次核实**：只对括号型空槽、要求「同锚点 + 同引导词」双重一致才回填，核对不到保留原样，绝不猜内容）；② **第二抽取通道**——`_input_extract_helper.extract_docx_full_text()` 直接解析 `word/document.xml`，覆盖常规 run 抽取会漏的 `w:ins`（修订插入）/`w:fldSimple`/`w:hyperlink`/`w:txbxContent`（文本框），表格按「单元格 \| 单元格」输出；`collect_alt_texts()` 为 docx 走全结构通道、为 PDF 走 `FileOps` 文本层（与主通道 pypdf 逐页抽取是不同实现），与主通道完全一致的通道自动丢弃避免自我印证；③ **配平感知版式还原**——`_layout_extract_helper._normalize_bracket_newlines()` 替换原两条全局 `re.sub`，只在「左右括号成对且括号内去空白后非空」时抹换行，括号内为空则保留原样交自检；④ **判定侧兜底**——`format_audit_node._resolve_layout_missing(items, table_fields, quality)` 新增 `extraction_quality` 通道：条目所在页命中结构性残缺信号时降 `待确认` 并写明“第N页抽取质量偏低（……），疑为抽取残缺而非内容漏填，需人工复核”；新状态字段 `extractionQuality`（`GlobalState`/`ExtractInputsOutput`/`FormatAuditInput` 三处打通），`_to_content_payload(..., extraction_quality)` 与 `_build_chunked_payload(..., extraction_quality)` 两条链路接入；`input_extract_node` 串起「抽取 → 版式还原 → 空槽核实回填 → 表格结构化 → 页级质量自检」。新增 `src/tests/test_extract_quality_and_slot.py`（11 项）。验证：`pytest src/tests` 153 项全通过；端到端 test_run（`assets/mock/report_slot_case.docx`，括号内容藏在 `w:ins` 修订里）日志实测「空槽二次核实：回填 1 处，未核实 0 处」，`rptContentAudit` 由「空括号/空项 不通过」变为 `{"status":"通过","total_count":0}`
- **[已完成] 页码连续性「单一 owner」改造（消除同源重复结论）**：同一处页脚错标会同时产出 `页码异常`（规则：「正文第16页标为第15页」）与 `内容不连续`（模型：「第16页缺失，第15页后直接跳转至第17页」）两条结论。根因：①规则的 `_page_number_items` 只做「逐页值比对」，不判序列层面的缺号/重号；②整篇 SP 的 S2 b) 与 S5 仍要求模型自判「连续性/跳号/重号/空白页/重复页」，与分片 SP「页码连续性由系统规则统一判断」口径冲突；③两条 type 不同（页码异常 vs 内容不连续），按 type 分桶的合并天然无法归并。修复：① `format_audit_node` 新增 `_body_printed_sequence()`/`_sequence_defects()`/`_duplicate_hint()`/`_missing_hint()`，`_page_number_items()` 在同一条摘要内合并「标错 + 重号 + 缺号」（如「…标为第15页（应为第16页）；并造成重号（第15页出现2次），因此正文第16页缺号（第15页后直接为第17页）」），并新增「无标错但序列断裂」（真实缺页/重号）分支；② 新增 `_blank_duplicate_page_items()` 承接空白页/重复页（正文范围内、且该页能抽出页码标注证明文本层可用，含插图页豁免、全篇空白不误报、续表不参与重复比对）、`_is_page_label_line()` 精确识别页脚行（避免把「第5页正文：…」当页脚删掉导致整页误判空白）；③ 新增 `_is_page_continuity_item()` + `_page_owner_flags()`：模型侧「跳号/缺号/缺页/重号/页码不连续/跳转至」类条目一律丢弃（`_to_content_payload` 与 `_build_chunked_payload` 两条链路），`空白页/重复页` 仅在规则已产出同类结论时丢弃；「书写形式」白名单（拆断/格式/位置/字号等）与内容级连续性（章节/编号/续表衔接）必须保留；④ `_merge_bucket()` 对页码书写形式类条目**不并入**合并桶，避免被「标错页码」的合并摘要吞掉；⑤ 提示词收口：`config/format_audit_llm_cfg.json` S2 改为「数值与连续性不由你判定，只审书写形式」、S5 把空白页/重复页移出模型职责、S10 必检项删除页码数值/连续性/总页数、P1 强制归属改为只认书写形式；`config/chunk_scan_llm_cfg.json` 第 4 条与页码条款同步（明确「不得报告此类问题」）。新增 `src/tests/test_page_rule_owner.py`（9 项）。验证：`pytest src/tests` 162 项全通过；pyright 0 错误；test_run 端到端通过（`rptContentAudit` 通过、无页码类重复结论）
- **[已完成] PDF 空槽「页图定向核对」+ 未核实降级（修复 PDF 空括号误报未生效问题）**：上一版空槽回填只对 DOCX 生效——`FileOps.extract_text` 对 PDF 内部同样是 pypdf（`src/utils/file/file.py` 的 `_parse_document_bytes`），与主通道 `_extract_pdf_text_with_pages` 同源，两通道去空白后完全相等被去重丢弃，导致 PDF 报告「回填 0 处」；同时该页无任何结构型残缺信号（字符数正常、括号配平），降级也不触发，于是仍判「不通过」。本次新增：① 依赖 `pymupdf 2.0`（`uv add pymupdf`）；② `_input_extract_helper` 新增 `is_pdf_file()` / `render_pdf_page_png()`（PyMuPDF 渲染整页 PNG，默认 220dpi）/ `ask_slot_inner_by_image()`（**闭式提问**：只问「这处括号里写了什么」，复用 `LLMClient` 多模态通道，配置 `config/slot_vision_cfg.json`）/ `_parse_slot_inner()`；③ `_extract_quality_helper` 新增 `page_verifier` 参数与 `_fill_from_page_image()`（按页缓存、异常不阻断）、`_clean_verifier_inner()` 加强校验（长度≤20、含自然语言停用词/句读标点一律丢弃，防止把「该页没有看到文字，请人工核对」这类句子当括号内容回填）、`SLOT_INNER_MAX_LEN=20`；④ `page_quality_report(..., unverified_slots=)` 对未核实空槽所在页打 `unverified_slot` 标志并计入 `suspect_pages`，`format_audit_node._QUALITY_FLAG_TEXT` 增加该信号 → 空括号条目降「待确认（疑为抽取残缺，需人工复核）」；⑤ `input_extract_node` 装配 verifier（仅 PDF、仅存在空槽、最多 `SLOT_VISION_MAX_PAGES=8` 页、每页一次调用）并把 `unresolved` 传入质量报告。新增 `src/tests/test_slot_vision_and_downgrade.py`（11 项）。验证：`pytest src/tests` 173 项全通过；pyright 0 错误；端到端 `test_run`（`assets/mock/report_slot_pdf.pdf`：括号内容以图片形式存在、文字层取不到）日志实测「页图核对: 第1页命中」+「空槽二次核实：回填 1 处」+ 抽取质量干净 + `rptContentAudit` 通过

- **[已修复] 原始记录仪器名称尾部残留「（」导致「原始记录仪器一致性审核」误报不通过**：线上现象——原始记录列显示「电脑全自动水泥抗折抗压试验机（（ZDJC-4376）」。根因链：① `_equipment_extract_helper.clean_name()` 只 strip `" :：|-"`、前置非中文字符与尾部字段标签，未处理按编号切段后残留在名称尾部的孤立左括号；② `merge_equipment()` 同一编号「正则先验名称优先」，用带「（」的正则名覆盖了模型给出的干净名称；③ `rpt_instrument_audit_node._device_label()` 拼 `f"{name}（{code}）"` 时不做处理 → 双括号；④ `_norm()` 只统一括号不裁孤立括号 → 两侧文本不等，被判「名称不一致」。修复（方案 1+3）：① 新增 `strip_dangling_brackets()`（仅裁首尾**不成对**的括号，成对括注如「压力试验机（数显）」保留），`clean_name()` 与 `merge_equipment()` 的 name 统一走该清洗（正则侧与模型侧同口径）；② `rpt_instrument_audit_node` 兜底：`_norm()` 先裁孤立括号并把连续括号折叠为一个，`_device_list()` 抽取时清洗名称、`_device_label()` 拼接前再清洗，保证历史脏数据也不再误报。新增单测 `src/tests/test_rpt_instrument_audit_brackets.py`（4 项）+ `test_equipment_extract_helper.py` 扩 3 项。验证：`pytest src/tests` 782 项全通过；`test_run` 端到端通过（`originDevAudit` 正常输出、无异常括号）

- **[本轮变更] testName 入参规范化（中划线 → 斜杠）**：开始节点 `testName` 传入后需把 `-` 替换为 `/` 再往下传。落地点：① `state.py` 新增 `ParamNormalizeInput`/`ParamNormalizeOutput`（均只含 `testName`），`GlobalState.testName`/`GraphInput.testName` 描述标注「已由图入口规范化」；② 新增 `nodes/param_normalize_node.py`（task 节点、无 LLM、无 metadata），逻辑 `strip()` 后 1:1 替换 ASCII `-` → `/`，`None`/空串原样透传、已含 `/` 幂等、连续 `--` 不折叠为单个 `/`，仅在值有变化时打 INFO 日志（原值→新值）；③ `graph.py` 入口改为 `param_normalize`，新增边 `param_normalize → input_validate`，`input_validate` 条件边不变；**同名回写** GlobalState，下游 `qualification_audit`（reviewContent 第二段）、`origin_format_audit`（提示词「领域 / 检测项目」）零改动自动读到新值；④ 新增 `src/tests/test_param_normalize.py`（9 项：单/多中划线、strip、幂等、混合 `-` 与 `/`、连续 `--`、None、空串、纯 `-`）。验证：单测 9 项通过；`test_run`（入参 `testName="土工-击实"`）输出 `rptQualificationAudit.details[0].reviewContent="公路工程/土工/击实/抗压强度"`，确认替换已生效且链路无回归

## 模型档位与成本控制（本轮变更）

### 一、模型档位化（原「全部节点 pro」改为按任务量级分档）
模型 id 不再散落在各节点代码里，统一由 `nodes/_llm_helper.py::resolve_model_id()` 解析：
配置文件只声明 `model_tier`（pro / lite / mini），真实 model_id 集中在 `DEFAULT_TIER_MODELS`。

优先级（高 → 低）：
1. 配置项 `model_pin`（单节点固定模型，默认不配置）
2. 环境变量 `AUDIT_MODEL_ALL` —— **全部节点切到同一个模型**（用于整体切到自有/第三方模型）
3. 环境变量 `AUDIT_MODEL_{PRO|LITE|MINI}` —— 按档位切换
4. 档位默认模型（pro=`doubao-seed-2-0-pro-260215` / lite=`doubao-seed-2-0-lite-260215` / mini=`doubao-seed-2-0-mini-260215`）
5. 配置文件 `config.model`（兜底）

| 档位 | 节点（配置文件） | 理由 |
|------|----------------|------|
| pro | structured_extract / cover_extract / origin_format_audit / cover_audit / chunk_scan / report_parse / slot_vision | 核心抽取、原始记录格式审核、封面审核（依赖 LIMS，降档无实测依据）、分片精审、多模态解析，精度敏感 |
| lite | aux_structured_extract / format_audit / context_audit / rpt_instrument_audit / rpt_standard_audit / coding_audit | 比对型、规则型结论生成，输入已结构化；`format_audit`/`context_audit` 经受控回归验证与 pro 结论一致 |
| mini | number_extract / record_origin_no_extract / chunk_prescreen | 编号抽取与分片预筛（仪器清单已并入 aux_structured_extract，正则先验零额外调用） |

### 二、分片粒度（`_doc_slice_helper.py`）
- `TARGET_CHARS` 4500 → **7000**，`MAX_CHUNK_CHARS` 6000 → **9000**，`CHUNK_SCHEMA` 2 → **3**（旧分片缓存自动失效重建）
- 每片可覆盖约 4-5 页，分片数与 `chunk_scan` 调用次数同比减少约 40%
- `chunk_scan` 输出上限 3000 → 4000（片更大，问题条目更多）；`chunk_scan_llm_cfg.json` 的 sp 中「约 4500 字符」同步改为「约 7000 字符」

### 三、输入瘦身（长文本不再整篇入模）
| 节点 | 原输入 | 现输入 | 实现 |
|------|--------|--------|------|
| structured_extract | 已有瘦身 | 不变 | `field_level_excerpt` + 候选表 |
| aux_structured_extract | 逐份 fileText 全文 | 逐份 fileText（一份一次调用，不跨文件合并） | 按文件分组独立抽取 |
| record_origin_no_extract | 上限 60000 | 开头 4000 + 锚点 4000 + 结尾 1000 | `field_level_excerpt` |
| number_extract | 锚点失效回退 60000 | 回退上限 **12000**（常量 `NUMBER_FALLBACK_LIMIT`） | 锚点优先不变 |
| context_audit | `clip_for_llm` 上限 60000 | 已抽取取值的**全部出现位置窗口**（±160 字符，上限 16000） | 新增 `_anchor_helper.value_occurrence_excerpt` + `_key_values_for_occurrence()`；无命中回退 16000 |
| format_audit（整篇回退模式） | `clip_for_llm` 上限 60000 | 开头 8000 + 锚点 12000 + 结尾 2000 | `field_level_excerpt`（常量 `FALLBACK_*_CHARS`） |

各节点均新增 INFO 日志输出「原文 N 字符 → 输入 M 字符（压缩 X%）」，可按日志核对实际入模量。

### 四、调用通道收敛
全部 LLM 调用统一走 `call_review_llm()`（含 `loop_graph` 子图）；`_input_extract_helper` 的 OCR 与页图核对两处直连 `LLMClient` 的调用也已接入 `resolve_model_id()`，避免绕过档位配置。每次调用输出 `大模型调用：档位=X，模型=Y` 日志，便于核对账单。

## 二轮优化：档位回归调优 + 提示词片段复用

### 一、档位回归调优（受控实验，而非拍脑袋降档）
- 方法：固定 `temperature=0`，用两个方向样本各跑 pro / lite 一轮再比对——`干净报告_40页.docx`（验误报）、`普查报告_重复检测样本.txt`（验召回）。
- 结论：
  - `format_audit`、`context_audit` 降 `lite` 后与 pro 结论一致（重复检测样本同样报出「检测过程记录重复」1 条，field 一致；干净报告两边均为「通过」0 条）→ 保留降档。
  - `cover_audit` 维持 `pro`：沙箱无 LIMS 封面数据，降档后正确性无法验证，不做无依据降档。
- 教训：`temperature=0.1` 时同一份 pro 配置复跑结论会漂移（干净报告偶发误报「章节标题重复」），**单跑对比不可作为调档依据**；审核类配置已统一 `temperature=0`。

### 二、提示词公共片段复用（运行时零差异）
- 公共片段放 `config/prompts/*.md`，配置 `sp` 用 `{% include "prompts/xxx.md" %}` 引用；`nodes/_llm_helper.py::render_prompt()` 对含 `{%` 的模板启用 `FileSystemLoader`（根目录 `${COZE_WORKSPACE_PATH}/config`，可用 `PROMPT_FRAGMENT_ROOT` 覆盖），不含 `{%` 时与原 `Template(...).render(...)` 完全等价。
- 已抽取的逐字重复块：`output_json_format_header.md`（instrument/standard 四份配置共用）、`standard_status_table.md`（首行标签用 `current_status_labels` 参数化）、`standard_forbidden_actions.md`（两份标准配置共用）。
- 校验：`src/tests/test_prompt_configs.py` 覆盖「配置结构 + 渲染无残留标记 + 渲染快照」；提示词需变更时执行 `UPDATE_PROMPT_SNAPSHOTS=1 pytest src/tests/test_prompt_configs.py` 刷新快照并在评审中确认 diff。
- 边界说明：实测各配置提示词逐字重合度仅 1%~3%（主体是领域专有内容），因此只抽取真正逐字相同的块，不为了"复用"改写措辞；改造前后渲染结果已逐字节比对一致。

## 表格页编号连续性：证据化二次裁决（本轮变更）

### 现象
审核结果出现 `{"field":"序号","type":"编号不一致","match":"待确认","summary":"第91页缺陷编号从85跳至186…疑为抽取伪影"}`，实际表格编号并未跳号。

### 根因（不是模型算错，是判据错误 + 兜底无效）
1. `format_audit` S5 要求模型审「章节、表格、图片、附件编号连续」→ 模型见到 85 后接 186 即判跳号；
2. 该页为多列/多段表格页，PDF 文本层按视觉行拼接，并排两列（左列 1-85、右列 86-186）被压成 `85 → 186`，**相邻关系本身不可信**；
3. 代码侧只做 `_downgrade_table_layout_items()` 降级「待确认」——既没证实也没否定，条目仍在结果里污染汇总、白占人工复核。

### 设计原则：编号连续性必须真判，不能一刀切丢弃
判据从「两个编号是否相邻出现」改为「**编号集合是否覆盖完整**」——文本层打乱的是顺序，不会丢编号。

### 修复
| 位置 | 改动 |
|------|------|
| `config/chunk_scan_llm_cfg.json` sp | 表格内编号连续性**可以报**，但必须写明缺失的具体编号（如「缺 87、88」）；不得以相邻出现顺序为据；已连续覆盖仅顺序错乱则不得输出 |
| `config/format_audit_llm_cfg.json` sp S5 | 同上口径；「表格/附件编号覆盖完整性」保留为审核项 |
| `format_audit_node._adjudicate_sequence_gap_items()`（新增，替换原 `_drop_table_sequence_items`） | 按原文区间覆盖率二次裁决：覆盖率 ≥ `_SEQUENCE_EVIDENCE_RATIO`(0.3) → 顺序伪影，丢弃并打日志；覆盖率≈0 → 真实缺号，保留并标记 `_sequenceVerified`；模型点名缺失编号且原文均存在 → 伪影丢弃 |
| `format_audit_node._page_scope_text()` / `_number_coverage()`（新增） | 按「【第N页】」取引用页 ±1 页正文；统计区间内编号出现比例 |
| `format_audit_node._downgrade_table_layout_items()` | 跳过 `_sequenceVerified` 条目——已核实为真实缺号的，不再降级待确认 |
| 调用点 | `_to_content_payload`、`_build_chunked_payload`、`context_audit_node` 三处，均传入全文并在 `_downgrade_table_layout_items` **之前**执行 |

### 判定口径（三分法）
| 证据 | 结论 |
|------|------|
| 区间内编号在原文覆盖 ≥ 30% | 顺序被行拼接打乱 → **判伪影丢弃**（你的实际案例属此类，覆盖率 100%） |
| 区间内编号在原文几乎不出现 | **真实缺号 → 保留且不被降级** |
| 模型未给出可比对的编号信息 | 保留，交由错位类降级逻辑处理 |

## 审核结果噪音治理第二轮（10 条误报归因）

### 根因分类与修复
| 编号 | 现象 | 根因 | 修复 |
|------|------|------|------|
| aNo=1 | 「病害情况调查表中序号缺失，缺第6号」被标 `章节序号异常/不通过` | 模型把**表内缺陷记录序号**误归类为章节序号；`_is_sequence_gap_item` 见「章节」直接 `return False`，绕过证据化裁决 | 章节豁免收紧：`章节` 命中时再看 summary 是否指向表内编号（`_SEQUENCE_TABLE_CONTEXT_RE`：表中/表内/调查表/记录表/缺陷编号），是则仍走覆盖率裁决；`_SEQUENCE_GAP_KEYWORDS` 补 `缺失/缺少/缺第/顺序错乱/抽取错位/显示为`；缺失编号判定改用 `_sequence_cell_number_present()`（必须是行首/单元格编号，避免单数字在正文中到处命中） |
| aNo=2 | 模型自述「属于抽取错位不判定异常」却仍输出待确认 | `_drop_self_dismissed_items` 只处理 `match=不通过`，且词表无「不判定」类表述 | 词表补 `不判定/不予判定/不做判定/不属于异常/不构成异常/属抽取错位/疑为抽取残缺/抽取残缺而非内容漏填`；适用范围扩到 `不通过 + 待确认` |
| aNo=3,6,7,8,9,10 | 第255页委托书 6 个字段「缺失」逐条待确认 | 整页文本顺序错乱 → 该页所有栏位抽成空值 → 逐字段产出缺失条目；代码逐条降级为「提取残缺」但条目仍在 | 新增 `_suppress_page_wide_extraction_missing()`：该页被标记「文本顺序错乱」且字段缺失条目数 ≥ `_PAGE_WIDE_MISSING_MIN_ITEMS`(3) → **整页抑制**，汇总记一条日志 |
| aNo=4,5 | 「委托编号」「通讯地址」报缺失，但 summary 自己写着表格通道已抽到值（委托单号/地址） | `_resolve_layout_missing` 的 `hit_value`（表格通道有值）与 `mapped_missing`（候选表已解析到值）两个分支都只是降级为待确认——既然值已取到，报告本身并不缺项 | 两分支改为**抑制该条**并打日志（属抽取/映射缺陷，非内容漏填） |

### 调用顺序（`_to_content_payload` 与 `_build_chunked_payload` 一致）
```
去重 → _suppress_page_wide_extraction_missing → _resolve_layout_missing
     → _adjudicate_sequence_gap_items → _downgrade_table_layout_items
     → _drop_self_dismissed_items → _drop_page_rule_items
```

### 遗留问题已修复：取值串行污染 + 候选回补（`_field_assembler.py`）
**根因**：`_clean_value()` 值边界取到「行尾」。双列/多段表格页会把右侧单元格拼进同一行，
于是「委托单号」的值变成 `WA001JD04260110)中大智能科技股份有限公司对井`——开括号留在上一列、
闭括号落在本值里，后方粘连了别的单元格内容。

| 修复 | 说明 |
|------|------|
| `_cut_unbalanced_closing_bracket()`（新增） | 扫描值的括号栈，遇到**无配对开括号的闭括号**即判定为单元格边界，截断其后内容。`WA001JD04260110)中大智能…` → `WA001JD04260110` |
| `_trim_number_value()`（新增） | 编号类字段（reportNo/entrustNo/taskNo/sampleNo）在 `_add_candidate` 写入前只取开头编号 token（字母/数字/连字符），`WA001JD04260110中大智能…` → `WA001JD04260110` |
| `_clean_value()` | 在原有清洗后追加孤闭括号截断；不再把正常值误伤（配对括号、地址、日期均保持原样） |
| `fill_from_candidates()`（新增） | **候选回补**：结构化结果为空但候选表有值的字段，用可信来源（`table`/`table_kv`/`kv`）直接补齐；`fuzzy`/`fuzzy_kv` 不采信，避免脏值入结果；已有值不覆盖 |
| `structured_extract_node` 步骤 5.5 | 在编号/日期归一后、入库前调用 `fill_from_candidates()`，把 `mapped_missing` 字段补上，避免下游把「抽取缺陷」误判为「报告漏填」 |

顺带修正 `structured_extract_node` 两处既有 pyright 报错：`result: dict` → `Dict[str, Any]`，`evidence_map` 取值改用中间变量 `evidence_raw` 收窄类型。

**说明**：「通讯地址 / 代表人签字日期 / 检测费用」这类**委托书空槽**字段不在 `FIELD_LABELS` 目标字段表内，
由 `_extract_quality_helper.find_empty_slots()` 动态定位，不走候选回补；该类误报由上面的**整页抑制**兜住。

## 编号「写错位/位数错误」类误报治理（第三轮）

### 现象
`{"field":"缺陷编号","type":"编号不一致","match":"待确认","summary":"第210页缺陷条目编号错误将1199写成199、200前误加1…疑为抽取伪影"}`
——实际表格序号就是 199。

### 根因
1. 模型判据仍是「相邻 token 推断」：多列表格页把左列末号 `1199` 与右侧 `199`、`200` 排在一起，
   模型看到 1199 附近出现 199，就反推「199 应为 1199 / 200 前误加 1」；
2. 该表述**既不含「跳至」也不含「缺」**，上一轮的 `_adjudicate_sequence_gap_items` 覆盖率裁决接不住：
   - `_SEQUENCE_GAP_PAIR_RE`（跳至/跳到/→/至）不匹配
   - `_SEQUENCE_MISSING_RE`（缺号/漏号/缺少…）不匹配
   → 落到 `_downgrade_table_layout_items` 降级为「待确认」输出。

### 修复：用「连续序列自证」否定相邻推断
| 新增 | 作用 |
|------|------|
| `_SEQUENCE_RECAST_KEYWORDS` | 识别「写成/误加/误写/多写/少写/应为/多一位/少一位/位数错误」等表述 |
| `_is_sequence_recast_item()` | 编号类字段 + recast 表述即命中（章节类同样按 summary 是否指表内编号放宽） |
| `_summary_sequence_numbers()` | 抽取编号数值并**剔除「第210页」页码引用与个位数噪声**（避免「误加1」的 1 污染 min 值） |
| `_adjudicate_recast_item()` | 裁决：取最小值为被质疑编号；若它与其**后继编号**都作为表格单元格编号存在 → 说明它嵌在真实连续序列里 → 判伪影丢弃；若它存在而模型推断值在原文根本不存在 → 纯推断丢弃；若推断值确实存在 → 保留 |
| 裁决主流程 gate | `_is_sequence_gap_item(item) or _is_sequence_recast_item(item)`，recast 分支排在跳号分支之前 |

### 验证（纯函数级）
| 场景 | 结果 |
|------|------|
| 199、200 均作为表格编号存在（你的案例） | 丢弃 ✅ |
| 199 存在、无 200、1199 也不存在（纯推断） | 丢弃 ✅ |
| 199/200 连续，1199 也确实存在（两段序列） | 丢弃 ✅ |
| 199 存在、无 200，但 1199 确实存在 | **保留**（模型可能有依据，不误伤）✅ |
| 真实缺号「85 跳至 186」（覆盖率 10%） | 保留 ✅ |

## 数字类断言统一守卫（第 1 层治理，`_number_claim_guard.py`）

### 为什么收口
编号类误报已出现三种变体（跳号 85→186、缺号「缺第6号」、位数写错 1199→199），
根因同一个：**模型把「文本相邻」当成「序列相邻」**——多列表格页文本层丢失列边界，并排两列编号被压成相邻 token。
原先每类各写一套判定分支，每出一次新变体就再加一段，属于追着跑。

### 架构
```
模型条目 ──► 检测器（_DETECTORS）──► 断言 NumberClaim(kind, numbers)
                                        │
原文 report_text ──► 页码定位 ──► 证据域（引用页 ±1）──► 裁决策略（_VERDICTS）
                                        │
                          drop（丢弃） / verify（保留 + 标记已核实） / keep（原样）
```

| 模块元素 | 职责 |
|---|---|
| `NumberClaim(kind, numbers)` | 一条可复核的数字断言 |
| `_DETECTORS`（有序元组） | `_detect_recast`（位数写错）→ `_detect_gap`（跳号/缺号）→ `_detect_page_continuity`（页码类） |
| `_VERDICTS`（kind → 策略） | `recast` / `gap` / `missing` / `page_rule` |
| `guard_number_claims(items, quality, report_text)` | 统一入口；`format_audit._adjudicate_sequence_gap_items` 是其薄封装（保留旧名，`context_audit` 复用同一实现） |
| `page_scope_text()` | 按 `【第N页】` 取引用页 ±1 页作为证据域 |
| `cell_number_present()` | 编号是否作为**表格行首/单元格编号**存在（避免正文里的数字误命中） |
| `number_coverage()` | 区间编号覆盖率（≥ `COVERAGE_RATIO` 0.3 判顺序伪影） |
| `summary_numbers()` | 抽取编号数值，剔除「第210页」页码引用与个位数噪声 |
| `SEQUENCE_VERIFIED_KEY` | 核实为真实问题的标记；`format_audit._downgrade_table_layout_items()` 见标记即放行，不再降级待确认 |

### 裁决策略要点
| kind | 判据 | drop 条件 | verify 条件 |
|---|---|---|---|
| `gap` | 区间编号覆盖率 | 覆盖率 ≥ 30%（编号都在、只是顺序乱） | 覆盖率 < 30%（真实缺号） |
| `missing` | 点名编号是否作为表格编号存在 | 点名的缺失编号**全部**存在 | 否则 |
| `recast` | 被质疑编号是否嵌在真实连续序列 | 被质疑编号与其**后继编号**都在（如 199、200）／推断值在原文根本不存在 | — |
| `page_rule` | 页码类归系统规则 | 一律 drop | — |

### 扩展方式（新增变体不再改主流程）
1. 写一个 `_detect_xxx(item) -> Optional[NumberClaim]`，返回 `kind` 与涉及的编号；
2. 写一个 `_verdict_xxx(claim, scope) -> Optional[str]`，返回 `"drop"` / `"verify"` / `None`；
3. 分别注册进 `_DETECTORS` 与 `_VERDICTS` 即可。

### 回归口径（9 个场景，全部通过）
跳号顺序伪影→丢；跳号真缺失→留+标记；缺号真缺失→留+标记；缺号实为伪影→丢；
位数写错伪影→丢；位数写错有依据→留；页码类→丢；非数字类→不动；无原文→不误杀。

---

## 审核结论复核闸门（evidence_guard）——最小改动三项

> **[适用范围铁律]** R5/R6「全文聚类」只适用于**一致性类维度**（`evidence_guard_node.CLUSTER_SOURCES` 白名单：`rptCoverAudit`/`rptContentAudit`/`rptContextAudit`/`originContextAudit`/`rptDataAudit`）。`rptNoAudit`/`originNoAudit` 等**编码规则维度**（判据是长度/段位/固定字符）不得参与聚类复核，否则「同一编号全文只有一个取值」必然把「编码不合规」误判成「假阳性」而驳回该条明细；条目级再用 `CODING_RULE_CLAIM_MARKERS` 做兜底闸门。详见「改动 3.1」。

> 背景：线上审核结果出现 4 类「结论与依据断裂」的假阳性——① 两侧文本完全相同却判「错别字/不通过」；② 把「PDF 文本层读不到」当成「字段为空」；③ 把抽取串行噪声（`d层=0.12mm`、`竖向 3条，层`）判成原文语病；④ 摘要自述「与其他页一致、无格式错误」却判「不通过」。落地最小改动三件，不改动任何审核节点的抽取逻辑。

### 结构
| 文件 | 职责 |
|---|---|
| `nodes/_evidence_guard_helper.py` | 纯函数内核，无 IO、无 LLM，可独立单测 |
| `nodes/evidence_guard_node.py` | 图节点，串联 8 路审核结果 + `reportText` |
| `graphs/state.py` | `EvidenceGuardInput` / `EvidenceGuardOutput`；`GlobalState` 新增 `guardReport`(str) / `guardStats`(dict)；`guardStats` 仅为内部状态字段（结束节点已不暴露，需在画布查看 `evidence_guard` 节点输出） |

> **[CRITICAL] 长文本必须解引用**：`GlobalState.reportText` 在文本 ≥ `DOC_TEXT_CACHE_MIN_CHARS`(4000) 时只存 `cache://doc/report/<digest>` 引用。节点内**必须**用 `read_doc_text(state.reportText)` 取全文（与 `context_audit_node` / `date_logic_audit_node` / `rpt_standard_audit_node` 一致），直接 `str(state.reportText)` 会让 R8 占位符核验与 R5 全文聚类**静默失效**（取不到页标记与表格行，不报错、只不生效）。
> 排查手法：看输出 `guardStats.reportChars` —— 若远小于报告实际字符数、且 `clusterFields=0`，说明拿到的是引用而非全文。

### 改动 1：空 diff 熔断（拦 aNo1）
- `extract_diff_pair(summary)` 依次尝试 4 类句式：`将X误写为Y` / `X应为Y` / `X与Y不一致` / `X为A，Y为B`，优先取引号内内容；
- 归一化（全角转半角、去空白/标点/引号）后 **X == Y → 判定「差异不存在」→ reject**；
- `comparisons` 条目走 `cover/system` 两侧比对，`value` 类条目要求 `value` 非空，否则视为无证据。
- 原则：**diff 为空不得「不通过」**；只做高置信拦截（两侧完全相等），不做模糊匹配，避免误伤。

### 改动 2：结论—依据一致性复核（拦 aNo1/aNo4，纠正 aNo2）
| 规则 | 触发条件 | 动作 |
|---|---|---|
| R1 | 摘要含 `与其他页一致/无格式错误/无错误/无异常/均正确` 等肯定语义，且不含 `不一致/应为/误写/缺失/为空`，但 `match=不通过` | **reject**（结论方向与依据相反） |
| R2 | 空 diff 命中（同改动 1） | **reject** |
| R3 | 摘要命中能力边界词（`无法判定/无法识别/文本层无法/手写/图片/需人工复核`） | **downgrade** 为 `待确认`，`type` 改归类 `人工复核` |
| R4 | `type=错别字` 但解析不出对照对 | **downgrade** |
| R5 | `type=字段缺失` 且摘要无定位（页码/`第N页`/章节号） | **downgrade** |
| R7 | `type ∈ {语句不通/表述不完整/语句错误/表述不清}`，且条目被拆分后**每一处**都既无改写建议（`应为/应改为/修改为`）也无缺失要素（`未说明/缺少/未注明`） | **downgrade**；部分子项缺依据时保留 `不通过` 但在摘要追加「复核提示：第 N 处依据不足，建议人工确认」 |
| R8 | `type` 含「缺失」或摘要含「为空/空白/未填写」，且原文对应行取值**全部为不适用占位符**（`/` `-` `—` `无` `N/A` `不适用` 等，需 ≥2 列） | **reject**：该栏不适用、无需填写与签名，字段缺失不成立。置于 R3 之前；定位不到该行（抽取失败）时**不触发**，回落 R3 转人工，防止真实缺失被放行 |
| R11 | 条目指向签字/签章/签署栏位（`签字/签名/签署/手签/盖章/签章`），或签署角色栏位（`检测鉴定人/审核人/批准人/签发人/编制人/复核人/校对人/项目负责人`）+ 摘要含「为空/空白/未填写/空缺」 | **reject**：签名为手写或图片、签字表整行在文本层会被拆散，机器读不到 ≠ 报告没填，不保留「待确认」噪音 |

- **结构兼容（历史盲区）**：审核结果顶层为**裸数组**时同样复核（内部包成 `non_compliant_items` 处理，输出保持数组形态）；元素全非对象的数组（如 `[1,2,3]`）原样返回。此前 `isinstance(payload, dict)` 直接放行，会导致闸门整条链路空转。
- **状态一致性**：条目被剔除/降级后由 `_recompute_status()` 重算外壳 `status`/`total_count`（有 `不通过` → 不通过；仅剩 `待确认` → 待确认；**0 条 → 通过**，`无法判定/未完成` 保持原样）。`summary_audit._merge_content_audit` 同样在合并后 0 条时回落「通过」，避免出现「0 条却判不通过」的幽灵结论（网页端会显示「XX审核未通过」但问题列表为空）。
- 只对 `match ∈ {不通过, 不合规, 不一致}` 的条目动手，`通过/待确认` 原样透传；
- 三种动作 `keep / downgrade / reject` 全部写入 `guardReport.actions`（含 `source / aNo / field / rule / reason / before / after`），可点击回溯。

### 改动 3：全文聚类替代基准值比对（aNo1/aNo4 第二道防线）
- `split_pages(reportText)` 按 `【第N页】` 切页（兼容 `第N页` 行首无括号写法）；
- `extract_field_values(pages, field)`：报告编号类走 `报告编号[:：]值` 正则并做全文去重统计，页眉/页脚类按页首尾行取值；
- `cluster_values()` 以**值 → 页列表**做频次聚类：**单簇 → `consistent=True`**，证明全文一致，直接驳回该字段上的「不一致/错别字」类条目并附「N 页一致」证据；**多簇 → 最大簇为主流值**，输出 `majority/outlier_pages`，把「主流值 vs 离群值」写进条款摘要作为 diff 证据；
- 收益：不依赖外部标准值，天然免疫「基准值配错 / 变量同源渲染」导致的假阳性。

#### 改动 3.1：聚类复核的适用范围收敛（编码规则维度不参与，2026-11-18）

> 线上 case（run_id `4339b17a…`，报告 `BSLB545-GCS020-260001`）：编号抽取 4 个编号全中、`coding_audit` 也已判「报告编号长度不合规（21 位 vs 18/19 位）」，但页面上报告编号那一行消失、`guardStats` 出现 `驳回=1`。根因：R5/R6 全文聚类只做「字段名包含匹配」，把**编码格式类**结论当成「同一字段前后不一致」复核——报告编号在页眉逐页出现且只有 1 个取值簇，于是被判「不存在不一致」整条驳回。若某次只有报告编号不合规，会把维度结论从「不通过」误改为「通过」。

修法（两层，互补）：

| 层 | 位置 | 规则 |
|---|---|---|
| 维度级（主干） | `evidence_guard_node.CLUSTER_SOURCES` | **显式一致性维度白名单**（`rptCoverAudit`/`rptContentAudit`/`rptContextAudit`/`originContextAudit`/`rptDataAudit`）才参与 R5/R6；`rptNoAudit`/`originNoAudit` 等编码规则维度默认不参与（默认拒绝 + 显式白名单，新增维度漏配也不会复发）。同时 `_collect_cluster_fields` 只从白名单维度收集聚类字段，聚类字段数相应减少 |
| 条目级（兜底） | `_evidence_guard_helper.CODING_RULE_CLAIM_MARKERS` | 条目 `field+summary` 命中 `位数/段位/应为数字/应为字母/固定字符/字符数/编码规则/长度应为/长度不合规/位应为` → 返回 `keep` + `RULE_CLUSTER_SKIP` 留痕，跳过聚类（白名单漏配时的第二道保险；刻意不用裸「长度」，避免误放行「长度不一致」这类一致性结论） |

实现要点：`guard_item/guard_payload/guard_audit_json` 增加 `use_cluster: bool = True` 形参并逐层透传；`use_cluster=False` 时整段 R5/R6 不进入。

回归口径（新增 `src/tests/test_evidence_guard_coding_cluster.py`，5 例）：

| 场景 | 期望 |
|---|---|
| 线上 case：`rptNoAudit` 4 条（报告编号长度不合规 + 任务/样品段位不符 + 委托通过）+ 报告编号单簇 | `use_cluster=False` 后 4 条全保留、`rejected=0`，报告编号行仍在 |
| 一致性维度（页眉报告编号被误报不一致）+ 单簇 | 仍 reject（白名单维度保留原能力） |
| 编码类条目（「第23-24位应为数字」）走 `use_cluster=True` | 条目级闸门 keep + `RULE_CLUSTER_SKIP` 留痕，不被聚类驳回 |
| 一致性语义条目（「与封面不一致」，无编码关键词） | 不属于编码类闸门，仍可被聚类复核 |
| `use_cluster=True` + 多簇离群 | 保持原「主流值 vs 离群页」逻辑，不回归 |

### 改动 4：源头抑制（`format_audit_node._drop_unverifiable_language_items`）

闸门是「第二道防线」，源头先按同一口径过滤，避免错误结论出现在节点输出里反复被复现（线上反馈「改了几轮还在」即源于只在末端拦截 + 上游 LLM 结果缓存复用）：

| 场景 | 处理 |
|---|---|
| `type=错别字` 且「错字/正字」两侧归一化后相同 | 源头剔除（空 diff） |
| `type ∈ 语句类`：按「1) …；2) …」拆子项，逐处核验 | 剔除「抽取串行失真 / 改写建议原文无依据 / 未给改写建议与缺失要素」的子项；全部不成立则整条剔除，部分成立则重建摘要 |
| `type=字段缺失` 且指向签字/签章/签署角色栏位 | 源头剔除（原为降级待确认，线上仍占据人工复核清单） |

> 语言类过滤复用 `_evidence_guard_helper` 的 `detect_extraction_noise / extract_rewrite_target / is_rewrite_traceable / has_empty_diff`，源头与闸门口径一致，避免两套规则漂移。

### 回归口径（单测 `src/tests/test_evidence_guard.py`，19 例全通过）
| 场景 | 期望 |
|---|---|
| `将“报告编号”误写为“报告编号”` | reject（R1 空 diff），源头同步剔除 |
| 签字/签章栏位为空 + 「手写/文本层无法判定」 | reject（R11，不再降级占人工清单） |
| 「与其他页一致…无格式错误」但判不通过 | reject（R1） |
| 页眉全文同一编号（1 簇） | consistent=True，簇内条目 reject |
| 页眉出现 1 页离群 | 输出离群页 + 主流值 diff |
| 真实不一致（`误写为“报告编号”` vs 其他值） | keep，不误伤 |
| 空 `reportText` | 聚类跳过，退化为规则复核，不报错 |
| `match=通过` 的条目 | 原样透传，永不改写 |
| 顶层裸数组（`[{...}]`） | 同样复核，输出保持数组形态（防闸门空转） |
| 非对象数组（`[1,2,3]`） | 原样返回，不重新序列化 |
| 多问题合并条目，部分无改写建议 | keep + 「复核提示：第 N 处依据不足」 |
| 签字表行取值为 `/  /  /`（占位符） | reject（R8：不适用，无需填写签名） |
| 签字表行真空白（无占位符） | downgrade → 人工复核（R3），不得被 R8 放行 |
| 无 `reportText`（无法核验占位符） | 保持改造前行为，转人工复核 |
| 单列取值 `/` | 不判「整行不适用」（需 ≥2 个占位符列） |
| 多问题合并条目，全部无依据 | downgrade（R7） |
| 语义类子项已说清「未说明渗漏面积」 | keep（有效依据，不降级） |

### 端到端验证（test_run）
- `assets/mock/干净报告_40页.docx`：全链路通过，`rptContentAudit` 透传未被破坏；
- `assets/mock/检测报告.docx` + `原始记录.docx`：`originContextAudit` 中「页码」条目被 R3 改写为 `type=人工复核`/`match=待确认` 并追加「命中能力边界『无法确认』」说明，证明闸门在真实链路生效且不阻断主流程。

### 日期逻辑审核入参改为三份结构化数据（删 reportText，增 originRecordData/entrustData）
- **入参**：`DateLogicAuditInput` = `reportData` + `originRecordData` + `entrustData`；`reportText` 删除，`read_doc_text` 正文兜底逻辑一并移除。
- **取数优先级**：报告 > 原始记录 > 委托单；新增日期键 `entrustDate`（委托日期）与 R6/R7/R8 三条规则；`payload` 增加 `date_sources`（各日期来源：报告/原始记录/委托单），`rules[].actual`/`summary` 同时标注来源便于追溯。
- **验证**：428 项单测通过（`test_date_logic_audit.py` 已按新入参/新规则重写，含跨来源补全、报告优先、委托日期倒挂三类用例）+ `test_run` 端到端跑通。

### 内容格式审核输出变量更名（contexAudit → originContextAudit，rptContexAudit → rptContentAudit）
- **原始记录侧**：`contexAudit` → `originContextAudit`，`GlobalState`/`GraphOutput`/`OriginFormatAuditOutput`/`EvidenceGuard*`/`StageOriginBasicLinkInput`/`SummaryAuditInput`/`SummaryAuditOutput` 及测试统一更名，`report_webview` 该维度来源字段同步改为 `originContextAudit`。
- **报告侧**：`rptContexAudit` → `rptContentAudit`（采用与「报告上下文一致性审核」`rptContextAudit` 不冲突的命名），`GlobalState`/`GraphOutput`/`ReportFormatAuditOutput`/`EvidenceGuard*`/`StageRptBasicLinkInput`/`SummaryAudit*`/`format_audit_node`/`summary_audit_node`/`report_webview` 与测试同步；内部辅助命名（`_to_content_payload`/`_merge_content_audit`/`_parse_content_audit`/`_content_items`/`_content_issues`/`_content_pending`）一并统一。
- **对外契约提醒**：`GraphOutput.rptContentAudit` 为报告文档内容格式审核的最终结论（已含同 `type` 合并结果），资源库 `Report_Approval2_R` 结束节点变量名需同步改为 `rptContentAudit`。
- **验证**：425 项单测通过 + `test_run` 端到端跑通（输出中 `rptContentAudit`、`originContextAudit` 均正常产出）。

### 温湿度逻辑审核收敛为纯温湿度节点（入参/出参裁剪，originRecordAudit 删除）
- **入参裁剪**：`RecordCrosscheckInput` 只剩 `reportData` + `originRecordData`（删除 `entrustData`/`originTexts`/`orginfiles`）。
- **出参裁剪**：删除 `originRecordAudit`（三方 canonical 交叉比对整段逻辑随之移除，本节点不再引用 `_canonical`/`_crosscheck_utils`）；`tepAudit` 更名 `originTepAudit`，`GlobalState`/`GraphOutput`/`SummaryAuditInput`/`SummaryAuditOutput` 同步更名。
- **原文通道（保证温湿度判定不失效）**：`record_extract_group` 把各原始记录文本**引用**（`/tmp` 缓存短引用）与文件名写入 `originRecordData.envTextRefs`/`envFileNames`，温湿度节点经 `nodes/_env_source.py` 解析后仍能读到原文，状态体积不增加；`originBaseData` 为空时不写入，避免「无原始记录」被下游误判为有数据。
- **汇总口径变化**：`summary_audit` 的「原始记录一致性审核」子维度改由 `originTepAudit` 单独构成（条目为空时该子维度不出现）；`report_webview` 该维度的状态/问题来源字段同步改为 `originTepAudit`。
- **验证**：425 项单测通过 + `test_run` 端到端跑通（`originTepAudit` 正常产出 1 条并回填真实文件名）。

### 环境条件（温湿度）审核落地至原始记录一致性审核（tepAudit 语义调整）
- **变量归属迁移**：`tepAudit` 不再由 `summary` 从格式审核条目（`type ∈ {错别字, 语句不通, 逻辑矛盾}`）派生，改为 `record_crosscheck` 直接输出；`summary` 仅原样透传并用 `_merge_env_dim` 并入「原始记录一致性审核」子维度。语言类问题仍保留在 `originContextAudit`/`rptContentAudit` 的 `non_compliant_items` 中，不丢失。
- **类型变更（破坏性）**：`tepAudit` 由 `List[str]` → `List[TepAuditItem]`（`state.py` 新增模型）。资源库对齐工作流 `Report_Approval2_R` **保持原样不变**，变量名与 18 变量契约不变，仅本项目内部结构变化。
- **判定分工**：`config/record_crosscheck_env_llm_cfg.json` 只做「抽取」（`standard_source`/`temp_required`/`humidity_required`/`records[]`），`tools/env_condition_extract.py` 负责区间解析（`±`/`~`/`至`/`≤`/`≥`，并剔除标准编号 `GB/T 1234-2020` 的连字符干扰）、逐记录比较、最差取值、结论归纳；模型不参与算数与结论。
- **标准来源**：仅从**原始记录中标注的检测依据条款**取温湿度上下限（项目无标准全文库）；取不到 → `*_required` 留空、`*_match=null`、`status=需确认`，summary 写明「未获取到标准要求，不进行判断」。
- **多时段口径**：同一文件多个记录时取最差（任一时点越界 → 不通过，`*_actual` 回填越界值；全部符合 → 通过，回填首条）。
- **失败降级**：LLM 调用异常/输出非法 → 该文件 `需确认` 并写明原因；文件数超过 10 份或文本为空 → 同样降级 `需确认`，不阻断主流程。
- **渲染**：`report_webview` 的 `_DIM_GROUPS` 已把 `tepAudit` 从「文档内容格式审核」迁到「原始记录一致性审核」，并新增温湿度明细表；列表项不再走 `_load_json`（`List[BaseModel]`），统一由 `to_dicts()` 归一。
- **测试**：新增 `src/tests/test_env_condition_audit.py`（区间解析/取最差/缺值不做判断/待确认降级，共 13 例）；`test_prompt_configs` 快照已追加新配置；`test_run` 端到端通过（`assets/mock/检测报告.docx` + `原始记录.docx`，原始记录无温湿度记录 → `tepAudit` 正确输出 `需确认`）。

### rptJudgAudit 迁移至标准规范审核（报告）并改为判定依据审核
- **变量归属迁移**：`rptJudgAudit` 不再由 `summary` 从报告正文「检测依据」章节派生（该职责已与变量名不符），改由 `rpt_standard_audit` 输出；`summary` 改为透传（`rptJudgAudit=state.rptJudgAudit`），原 `_detection_basis`/`_basis_from_text` 已迁至 `src/tools/std_basis.py`（`detection_basis`）。
- **结构变化**：由纯文本「；」清单 → 字符串化 JSON，两种形态（有/无原始记录），变量名与 18 变量契约不变（资源库 `Report_Approval2_R` 无需改动）。
- **数据源**：原始记录侧 `originRecordData.judgStandards`（结构化优先）+ `originTexts` 标签行正则兜底；报告侧无 `judgStandards` 结构化字段，改用 `tools/std_basis.judg_basis` 从正文「判定依据/评定依据/验收依据/合格标准…」标签行抽取（编号优先），并以同一次大模型调用的 `rptJudg` 兜底。
- **判定分工**：有原始记录 → **纯代码**比对（标准编号集合相等→一致/通过；集合相同但年代号不同→不一致；无编号时归一化文本比对）；无原始记录 → 有效性取 LIMS 台账（`_version_notes` → 已作废），适配性取模型 `judgMatched`（适配/不适配/无法判定），组合成 `适配｜有效` 等；台账失败、报告未标注、模型未判定 → `status/matched=无法判定`（该降级值已确认接受）。
- **计数口径**：`rptJudgAudit` **计入问题数**——`origin` 分支并入「多源数据审核-原始记录一致性审核」，`no_origin` 分支并入「合规性审核-标准适配及废止审核」；`无法判定` 计为待确认项（汇总与页面同源，保证数字一致）。
- **页面**：`report_webview` 新增「判定依据审核」区块（两侧对照/适配结论/说明），并按 `judg_branch` 动态并入对应子维度；「报告检测依据」区块改由 `ReportWebviewInput.reportData + reportText` 经 `detection_basis` 渲染（新增两个输入字段，不影响输出契约）。
- **测试**：`src/tests/test_rpt_judg_basis.py` 已重写（18 例：结构化/标签行提取、忽略检测依据、一致/不一致/版本差异/缺侧、无原始记录三种 matched、台账失败、汇总计数、页面渲染与维度归属）；`test_prompt_configs` 快照已刷新（`rpt_standard_audit_llm_cfg.json` 的 sp/up 增加 `hasOrigin/rptJudgData/orgJudgData` 与 `rptJudg/judgMatched` 输出要求）。
- **验证**：`src/tests` 全量 377 passed；`test_run` 端到端通过，`rptJudgAudit={"status":"无法判定","matched":"无法判定","orgJudg":"","rptJudg":"","summary":"报告未抽取到判定依据，无法比对，需人工确认"}`（样例报告只有「检测依据」，确无判定依据），页面已渲染「判定依据审核」区块。

### 报告侧判定依据 judgStandards 抽取（与原始记录侧口径一致，detectionStandards 同步对象化）
- **抽取链路**：`structured_extract`（报告基础数据抽取）提示词已增加「判定依据标准」章节 + 输出 `judgStandards`；节点侧 `_SPECIAL_KEYS` 追加 `judgStandards`，新增 `_to_std_objects()` 把 `detectionStandards` 与 `judgStandards` **统一归一为对象数组 `[{code,name,type,year}]`**（不再输出纯编号字符串），结构与原始记录侧 `originRecordData.judgStandards` 一致；编号归一规则：去空白/书名号、连字符统一、大写、前缀与数字间补空格（`GB/T50081-2019` → `GB/T 50081-2019`）、按 `code` 去重保序；`type` 支持 6 类并按编号前缀兜底（GB→国家标准、JGJ/JTG/JTS/CJJ 等→行业标准、DB→地方标准、CECS→团体标准、ISO/ASTM/EN→国际标准，其余→其他）。
- **候选表隔离**：`_field_assembler` 新增 `judgStandards`（标签别名 8 个 + `ARRAY_FIELDS` + `render_prompt` 名单 + 候选上限 10）；`_build_judg_standards()` 只在判定类标签窗口（标签起 200 字）内取编号，`_build_standards()` 跳过这些窗口；`_match_field` 对「判定依据标准」这类候选直接归 `judgStandards`，避免被 `detectionStandards` 的「依据标准」别名截胡。
- **取数顺序（报告侧 = 原始记录侧）**：`std_basis.judg_basis(data, text)` = 结构化 `judgStandards`（优先）→ 正文标签行正则 → 本次大模型返回的 `rptJudg`（同一次调用兜底）→ 仍为空则 `rptJudgAudit.status/matched = 无法判定`。
- **兼容改造**：`rpt_standard_audit._std_list()` 支持 `code/codeNo/stdCode` 键；`record_extract_group_node._map_standard_codes()` 支持对象与字符串两种形态；`std_basis.detection_basis()` 回落结构化时改用 `_structured_basis()`（对象安全），并新增 `display_code()` 让「名称(编号)」展示带空格。
- **未做（按确认）**：LIMS 委托单不做「判定依据」字段映射（E 项暂不实施）。
- **测试**：新增 `src/tests/test_report_judg_standards.py`（标签隔离、`_match_field` 归属、对象归一/去重/类型兜底/年份、`judg_basis` 结构化优先、`detection_basis` 对象兼容、`_std_list` 对象兼容）；`test_rpt_judg_basis.py` 期望值随展示格式微调；`test_prompt_configs` 快照已刷新（sp 增加 `judgStandards` 预装配数组说明与两类依据不得串用约束）。
- **现状提示**：`assets/mock/检测报告.docx` 无「判定依据」栏，端到端 `judgStandards` 仍为空数组 → `rptJudgAudit=无法判定`；正向链路（一致/不一致、适配｜有效等）由单测覆盖，需要端到端正向验证时请提供含判定依据栏的真实报告。
- **补充（多编号串拆分）**：`_to_std_objects()` 对「一条字符串含多个标准编号」的情形（如 `《混凝土结构工程施工质量验收规范》GB 50204-2015、JGJ/T 23-2011`）按编号位置切分，名称取编号前后片段并清洗（去书名号/括号/顿号，残留编号则丢弃），同名条目按 `code` 合并并优先保留非空名称。修复前会把整串当成一个名称导致「检测标准不一致」误报；修复后端到端 `rptDataAudit` 的检测标准不一致已消失（报告与原始记录均识别出 `GB 50204-2015` + `JGJ/T 23-2011`），问题数由 15 降为 14。

### 删除「审核结果网页展示」节点（report_webview）
- **变更**：移除节点 `report_webview`（`nodes/report_webview_node.py` 已删除），主图边由 `summary → report_webview → END` 改为 `summary → END`，工作流以汇总节点为终节点；不再渲染 HTML、不调用对象存储（S3SyncStorage）、不回填 `report_records.report_url`/`report_key`。
- **状态契约**：删除 `ReportWebviewInput` / `ReportWebviewOutput`；`GlobalState.reportUrl` 与 `GraphOutput.reportUrl` 一并删除（无生产者）；`GraphOutput` 业务字段 23 → 22，资源库 `Report_Approval2_R` 的 `reportUrl` 输出变量需同步移除（否则结束节点该变量恒为空）。
- **测试同步**：`test_graph_contract` 产出清单移除 `reportUrl`；`test_rpt_judg_basis` 删除两项网页渲染用例（节点删除后 `_build_view_model`/`_render_html` 不再存在）。全量 `pytest src/tests`：442 passed。

### 报告上下文一致性审核与文档内容格式审核合并为单一输出变量 rptContextAudit
- **需求**：结束节点原有两个变量 `rptContextAudit`（报告上下文一致性审核）与 `rptContentAudit`（报告文档内容格式审核），合并为一个输出变量 `rptContextAudit`。
- **落地（方案一：汇总节点改输出名，复用既有合并逻辑）**：
  - `summary_audit_node` 返回由 `rptContentAudit=content_final_json` 改为 `rptContextAudit=content_final_json`，合并仍由 `_merge_content_audit` 完成（同 `type` 合并为一条、`status` 取两侧最差、`aNo` 重排、待确认单列不计数、不写内部标识字段）。
  - `state.py`：`GraphOutput.rptContentAudit` → `rptContextAudit`（描述改为合并结果）；`SummaryAuditOutput.rptContentAudit` 删除、`rptContextAudit` 描述改为合并结果；`GlobalState.rptContextAudit` 描述补「context_audit 写原始值 → 汇总节点覆盖写合并值」。
  - **上游零改动**：`format_audit` 仍输出 `rptContentAudit`、`context_audit` 仍输出 `rptContextAudit`、`evidence_guard` 仍两路复核；`SummaryAuditInput` 与 `StageRptBasicLinkInput` 字段保持原样（`rptContentAudit` 仍为内部链路字段）。
- **对外契约**：结束节点业务变量仍为 17 个，仅 `rptContentAudit` 更名为 `rptContextAudit`；**资源库 `Report_Approval2_R` 按需求保持不动**，下游若按 `rptContentAudit` 取名需改读 `rptContextAudit`（已确认当前无此类消费方）。
- **验证**：`pytest src/tests` 442 passed；`test_run`（检测报告 + 原始记录）输出中仅存在 `rptContextAudit`（`{"status":"通过","total_count":0}`），无 `rptContentAudit`。

### 结束节点输出变量删除 reportNoData / originNoData / guardStats
- **需求**：结束节点不再对外输出 `reportNoData`、`originNoData`、`guardStats` 三个变量。
- **落地**：`GraphOutput` 删除上述 3 个字段（结束节点变量由 22 收敛为 19：审核结论变量口径不变，另含 `InvalidQual`/`InvalidOrigin`/`InvalidRpt` 标记与 `inputError`），`test_graph_contract` 的「产出清单」同步移除；**`GlobalState` 与各节点出入参保持原样**——三者仍为内部链路字段：`reportNoData` 由 `number_extract` 产出、被 `coding_audit`/`report_seal_fetch` 消费；`originNoData` 由 `record_origin_no_extract` 产出、被 `coding_audit` 消费；`guardStats` 由 `evidence_guard` 产出（画布可在该节点输出查看复核统计，`guardReport` 明细同样保留）。
- **影响**：无业务逻辑变更，仅收敛对外契约；`summary_audit`/`evidence_guard` 等节点实现零改动。
- **验证**：`pytest src/tests` 442 passed；`test_run` 实测结束节点仅输出 19 个变量（`totalResult` … `inputError`），已无 `reportNoData`/`originNoData`/`guardStats`。

## 审核结果变量 schema 统一（details / index / reviewContent / reviewValue / subStatus）

**目标结构（对外契约）**
```json
{"label": "变量名", "status": "通过|不通过",
 "details": [{"index": 1, "reviewContent": "审核内容", "reviewValue": "审核内容的值", "subStatus": "通过|不通过", "summary": "说明"}]}
```

| 变量 | 产出位置 | label | 备注 |
|---|---|---|---|
| `rptContentAudit` | `nodes/format_audit_node.py`（`_to_content_payload` / `_build_chunked_payload`） | 报告文档内容格式审核 | 全篇与分片两路出口同一结构 |
| `rptContextAudit`（合并前） | `nodes/context_audit_node.py` | 报告上下文一致性审核 | 空文本/无数据也输出同结构空 `details` |
| `rptContextAudit`（合并后） | `nodes/summary_audit_node.py`（`_merge_content_audit`） | 报告基础信息审核 | **不含 `total_count`**；`_merge_content_audit` 返回 `(json, places)`，`places` 仅供结论文本口径 |
| `originContextAudit` | `nodes/origin_format_audit_node.py` | 原始记录内容审核 | 额外带 `fileName`；不再输出 `overall_summary/reason`，无效原始记录改为 `details` 中 `reviewValue=无效原始记录` 的通过项（`InvalidOrigin=0` 判定不变） |

**实现要点**
- 新增 `nodes/_audit_item_schema.py`：仅做「键名 + 状态取值」转换（`read_items` / `to_legacy_item` / `to_details` / `to_payload` / `normalize_sub_status` / `item_is_fail`），内部规则仍沿用 `aNo/field/type/match/summary`，规则逻辑零改动；读取同时兼容新结构与历史 `non_compliant_items` 结构。
- `status` / `subStatus` 只允许 `通过` / `不通过`：出口统一归一（`不合规/不符合/不一致/不合格`→不通过；`待确认/无法判定`→通过）。原「待确认」条目**保留**在 `details` 中但 `subStatus=通过`，不计入问题数；汇总合并时通过项单列在末尾、不参与同 `reviewValue` 合并。
- 复核闸门 `nodes/_evidence_guard_helper.py`：`guard_payload` 按条目键判定风格（`reviewContent/subStatus` → 新结构），内部转旧键复核后按原风格写回、`index` 连续重排；`_recompute_status` 兼容 `details`，新结构下「无 `不通过` 条 → 通过」，不再产生 `待确认`。
- 提示词 `config/format_audit_llm_cfg.json` / `config/context_audit_llm_cfg.json` / `config/origin_format_audit_llm_cfg.json` 输出示例与硬约束同步改键名（`tests/prompt_snapshots.json` 已刷新）。
- `state.py` 中 `rptContentAudit` / `rptContextAudit` / `originContextAudit` 的字段描述统一改为新结构说明。
- 测试：更新 9 个既有用例（含 `test_merge_by_type`、`test_missing_data_pending`、`test_slot_vision_and_downgrade`），新增 `src/tests/test_audit_schema_contract.py`（契约 + 兼容 + 复核写回 13 项）。`pytest src/tests` 455 项全通过。

## 原始记录文本按文件分组（originTexts 结构变更）

- **新结构**：`state.py` 新增 `OriginRecordText`（`fileIndex` / `fileName` / `fileText` / `hasText` / `error`），`originTexts` 由 `List[str]` 改为 `List[OriginRecordText]`，**一个文件一条记录、顺序与 `orginfiles` 严格一致**（失败/无文本文件保留占位并置 `hasText=false`）。定义位置在 `state.py` 靠前（`GlobalState` 之前），共 6 处字段同步：`GlobalState` / `OriginInputExtractOutput` / `AuxStructuredExtractInput` / `OriginFormatAuditInput` / `RecordExtractGroupInput` / `RecordOriginNoExtractInput`。
- **产出端**（`origin_input_extract`）：`fileName` 由 `tools/env_condition_extract.file_name_of` 从 `File.url` 的 basename 解码得到；`fileText` 仍走 `_doc_text_cache.store_doc_text`（≥4000 字符落 `/tmp` 并返回 `cache://doc/origin<i>/<digest>` 引用，短文本内联）；多份文件时边界标记升级为 `【原始记录文件{index}：{fileName}】`；知识库入库使用解引用后的全文。
- **统一读取**（`nodes/_origin_texts.py`）：`read_origin_texts` 返回 `[(fileName, 全文)]`（解引用 + 丢弃空文本）、`join_origin_text` 按文件拼接全文、`origin_file_names` 取有文本文件的名字列表。**禁止直接把 `fileText` 当全文使用**。
- **消费端改造**：`aux_structured_extract` / `record_origin_no_extract` 改用 `join_origin_text`；`origin_format_audit` 的 `fileName` 直接取自分组（删除从 `orginfiles` 二次推断的 `_file_names`，`OriginFormatAuditInput.orginfiles` 字段删除），`origin_text_available` 入参改为分组列表；`record_extract_group` 删除自建 names 逻辑，`_env_source.attach_env_sources(data, origin_texts)` 直接从同一分组记录取引用与文件名（**修复原「空文本过滤导致文本与文件名错位」隐患**）；`EvidenceGuardInput.originTextRefs` 死字段删除，`evidence_guard` 改读 `originTexts`；`_audit_utils.origin_text_available` 内部改用 `read_origin_texts`。
- **不兼容旧格式**（项目未上线）：不做 `List[str]` 兼容分支；3 处测试（`test_audit_schema_contract` ×2、`test_missing_data_pending` ×1）已改为传 `OriginRecordText` 对象。
- **验证**：`pytest src/tests` 455 项全通过；`test_run` 传 2 份原始记录（`origin_1_08e36615.docx`、`origin_2_bf58a3af.docx`）通过，日志确认「共 2 份文件…文件清单 ['origin_1_08e36615.docx','origin_2_bf58a3af.docx']」，`originContextAudit.fileName` 为两份文件名「、」拼接，`originTepAudit` 每条 `file_name` 与文件一一对应。

## 删除两个单线占位节点（原始记录/报告基础信息审核）

- **删除对象**：`stage_origin_basic_link`（画布标题「原始记录基础信息审核」）与 `stage_rpt_basic_link`（画布标题「报告基础信息审核」）。两者均为 `StagePassOutput` 透传占位，**零业务逻辑、不写任何状态字段**，仅作画布分组标签；其下挂的 `origin_format_audit`（原始记录内容格式审核，输出 `originContextAudit`/`InvalidOrigin`）与 `doc_slice`（报告长文档切片）均为真实节点，保留不动。
- **图结构变化**：`stage_basic_split` 由「分发到两个 link 子分组」改为**直接扇出** `origin_format_audit`（原始记录侧）与 `doc_slice`（报告侧）；`stage_origin_basic_sync` → `join_rpt_basic` → `join_basic` 的汇聚边保持不变。**`stage_origin_basic_sync` 必须保留**——它是 `join_basic` 那条跨深度汇聚 list 边 `["stage_origin_basic_sync", "join_rpt_basic"]` 的成员，删掉会改变汇聚边形态（原始记录侧深度 2 / 报告侧深度 7），触发下游重复执行与画布校验风险。
- **改动清单**：`graph.py` 删 2 个 import、2 个 `add_node`，4 条边收敛为 2 条（`stage_basic_split → origin_format_audit`、`stage_basic_split → doc_slice`），`cover_lims_fetch` 后的 `doc_slice → chunk_scan` 等边不变；删除 `nodes/stage_origin_basic_link_node.py`、`nodes/stage_rpt_basic_link_node.py`；`tests/test_graph_contract.py` 透传白名单同步移除两个名字。主图节点数 50→48、边数 51→49。
- **验证**：`pytest src/tests` 455 项全通过；`test_run`（2 份原始记录 + 1 份报告）端到端输出结构与改动前一致（`originContextAudit` 2 条 fileItem、`rptDataAudit` 通过、`join_basic` 单次执行）。

## originTepAudit 改为 fileItem 分组形态（温湿度逻辑审核）

- **输出形态变更**：`originTepAudit` 由 `List[TepAuditItem]`（一文件一条的 pydantic 数组）改为**统一 fileItem 分组 JSON 字符串**，与其它原始记录侧审核节点一致：
  `{"label":"温湿度逻辑性审核","status":"各份最差","fileItem":[{"fileIndex":1,"fileName":"a.pdf","itemStatus":"通过/不通过/需确认","details":[{"index":1,"tempActual":"6.2℃","tempRequired":"20±2℃","subStatus":"通过/不通过/需确认","summary":"说明"}]}]}`
- **details 口径**：一份原始记录展开两条 detail —— `index=1` 温度、`index=2` 湿度；`tempActual`/`tempRequired` **只存放该检查项（温度或湿度）的实际值与标准要求值，带单位**（℃ / %RH），取不到为空串 `""`，**禁止写入任何说明文字**；具体是温度还是湿度由 summary 文案标注。
- **状态口径**：`status`/`itemStatus`/`subStatus` **只能是 通过 或 不通过**（无 需确认 等第三态）；`itemStatus` 由 details 推导——任一条 detail 不通过即该份不通过，否则通过；顶层 `status` 取各份最差；**实测值或标准要求取不到时按通过处理**，由 `summary` 说明原因（如「未获取到温度实测值或标准要求的数值，按通过处理」）。`env_audit_parts` 的待确认清单恒为空，该维度不再产生待确认项。
- **代码落点**：`state.py` 删除 `TepAuditItem`，5 处 `originTepAudit` 字段类型改 `str`；新增 `nodes/_env_audit.py`（`build_tep_details` 详情展开、`payload_file_items`、`env_audit_parts` 分组汇总，放在 `graphs.nodes` 层以便热加载生效，`tools/env_condition_extract.py` 保持原抽取/判定职责不变）；`record_crosscheck_node` 用 `build_grouped_result` 组装；`summary_audit_node` 删除 `_ensure_tep_label`，改用 `flatten_grouped_items` 判断是否有文件明细、`env_audit_parts` 读 fileItem 汇总，并原样透传 `originTepAudit`。
- **汇总口径变化**：结论二值化后温湿度不再产生待确认项（取不到数据即通过，仅在 details 里说明），问题项按 detail 逐条计入维度问题数；无有效原始记录时该子维度不出现。
- **验证**：`pytest src/tests` 457 项全通过；`test_run`（2 份原始记录 + 1 份报告）输出 `originTepAudit` 为 2 条 fileItem、每份 details 各 2 条（温度/湿度，本轮样本无温湿度记录 → `tempActual`/`tempRequired` 为空串、`subStatus=通过` + 「按通过处理」说明），顶层 `status=通过`；`totalResult` 待确认项由 6 项降为 4 项（温湿度不再计入待确认）。

## rptCoverAudit 输出结构改为 details 契约（结论二值化）

- **结构调整**：`rptCoverAudit` 由 `{label,status,comparisons[field,cover,system,matched],reason,skipped}` 改为 `{"label":"报告封面审核","status":"通过|不通过","details":[{"index":1,"reviewContent":"审核内容","reviewValue":"审核内容的值（LIMS）","rptReviewValue":"审核内容的值（报告封面）","subStatus":"一致|不一致","summary":"说明"}]}`；`details` 替代 `comparisons`，删除 `reason`/`skipped`
- **取值口径**：`reviewContent` ← 原 `field`、`reviewValue` ← 原 `system`、`rptReviewValue` ← 原 `cover`、`subStatus` ← 原 `matched`（只有 一致/不一致，原「待确认」归为一致）、`status` 只有 通过/不通过（原「待确认/跳过」归为通过）
- **summary**：每条 detail 均给出判定说明（一致：两侧值相同/按一致处理的原因；不一致：写明两侧具体值或字段缺失），模型给出的说明与归一后结论方向冲突时回退代码生成说明
- **无法比对场景**（LIMS 非 ok、报告无文本、报告无封面、未抽到字段、`hasCover=false`）：输出 `status=通过` + 一条 `reviewContent=封面审核执行情况` 的 detail，原因写入 `summary`
- **代码落点**：`nodes/cover_audit_node.py`（`_assemble_details`/`_fallback_details`/`_required_missing_details`/`_merge_required_details`/`_normalize_status`/`_normalize_sub_status`/`_exec_payload`，删除 `_payload(status, comparisons, reason)`/`_pending_payload`/`_skipped_payload`）；`nodes/summary_audit_node.py` 封面维度改为按 `details` + `subStatus=不一致` 取问题、`pending` 恒为空（删除 `_cover_pending`/`_COVER_PENDING_MATCHED`/`cover_skipped` 分支，原 skipped 展示分支不再触发）；`nodes/_audit_item_schema.py` 新增 `MATCH_SAME/MATCH_DIFF`、`to_details(..., match_style=True)` 保留 `rptReviewValue` 并按 一致/不一致 回写、`to_legacy_item` 透传扩展字段；`nodes/_evidence_guard_helper.py` 复核回写时按原契约（比对型=一致/不一致）收敛，避免把封面 subStatus 改写成 通过/不通过；`state.py` 9 处 `rptCoverAudit` 字段描述同步；`config/cover_audit_llm_cfg.json` 提示词输出契约改为 `status + details[reviewContent,reviewValue,rptReviewValue,subStatus,summary]`
- **验证**：`pytest src/tests` 460 项全通过（新增 `_assemble_details` 映射、待确认归一、LIMS 异常按通过 3 项断言，提示词快照刷新）；`test_run` 端到端通过，`rptCoverAudit` 输出 `{"label":"报告封面审核","status":"通过","details":[{...reviewContent:"封面审核执行情况"...}]}`，无 `comparisons`/`reason`/`skipped` 字段

## originDevAudit 输出结构改为 details 契约（结论二值化）

- **结构调整**：`originDevAudit` 由 `{label,status,fileItem[{fileIndex,fileName,itemStatus,status,matched,orgDev,rptDev,summary,reason}]}` 改为 `{"label":"原始记录仪器一致性审核","status":"通过|不通过","fileItem":[{"fileIndex":1,"fileName":"原始记录.docx","itemStatus":"通过|不通过","details":[{"index":1,"rptReviewValue":"报告侧「名称（编号）」","originReviewValue":"原始记录侧「名称（编号）」","subStatus":"一致|不一致","summary":"说明"}]}]}`；fileItem 内删除 `status`/`matched`/`reason`/`orgDev`/`rptDev`
- **取值口径**：`rptReviewValue` ← 原 `rptDev`（每台 `instrument_name（instrument_id）`，多台用「、」连接）、`originReviewValue` ← 原 `orgDev`（同规则拼接）、`subStatus` ← 原 `matched`（只有 一致/不一致，原「无法判定」归为一致）、`status`/`itemStatus` 只有 通过/不通过（原「待确认」归为通过）
- **summary**：逐台说明判定原因（报告有原始记录无 / 原始记录有报告无 / 同编号名称不同），一致场景给汇总说明；大模型只补 `summary`（单条追加「补充说明：…」并截断 120 字），模型失败回退代码说明
- **代码落点**：`nodes/rpt_instrument_audit_node.py` 重写（`_device_label`/`_device_labels`/`_device_key`/`_diff_rows`/`_compare_details`/`_one_side_details`/`_item_status`/`_file_item`/`_ask_model`，删除 `_payload(status, matched, orgDev, rptDev, summary, reason)` 与 `_STATUS_PENDING`/`_STATUS_UNKNOWN`/`_MATCHED_*`；`_device_list` 候选键补 `code`/`equipmentCode`/`instrumentNo`）；`nodes/summary_audit_node.py::_parse_dev_audit` 改为按 `details` 取 `subStatus=不一致` 明细拼问题（带 `fileName` 前缀），一致时取首条 `summary` 作 `overall_summary`；`state.py` 6 处 `originDevAudit` 字段描述同步；`config/rpt_instrument_audit_llm_cfg.json` 提示词改为仅输出 `{"summary": ...}`
- **验证**：`pytest src/tests` 462 项全通过（新增 details 契约与两侧一致两项断言、无原始记录归一为通过、提示词快照刷新）；`test_run` 端到端通过，输出 `{"label":"原始记录仪器一致性审核","status":"不通过","fileItem":[{"fileIndex":1,"fileName":"原始记录.docx","itemStatus":"不通过","details":[{"index":1,"rptReviewValue":"混凝土回弹仪 HT-225（YQ-0012）","originReviewValue":"混凝土回弹仪（YQ-0012）","subStatus":"不一致",...}]}]}`，无 `matched`/`orgDev`/`rptDev`/`reason` 字段

## originStdAudit / originJudgAudit 输出结构改为 details 契约（结论二值化）

- **结构调整**：两个变量均由 `{label,status,fileItem[{fileIndex,fileName,itemStatus,matched,orgStd/rptStd 或 orgJudg/rptJudg,summary,reason}]}` 改为 `{"label":"原始记录检测标准一致性审核|原始记录判定标准一致性审核","status":"通过|不通过","fileItem":[{"fileIndex":1,"fileName":"原始记录.docx","itemStatus":"通过|不通过","details":[{"index":1,"rptReviewValue":"报告侧「标准名称（标准号）」","originReviewValue":"原始记录侧「标准名称（标准号）」","subStatus":"一致|不一致","summary":"说明"}]}]}`；删除 `reason`/`matched`/`orgStd`/`rptStd`/`orgJudg`/`rptJudg`
- **取值口径**：`rptReviewValue` ← 原 `rptStd`/`rptJudg`（名称与标准号拼接为「名称（标准号）」，报告侧只给编号时仅保留编号）、`originReviewValue` ← 原 `orgStd`/`orgJudg`（同规则）、`subStatus` ← 原 `matched`（只有 一致/不一致，原「无法判定」归为一致）、`status`/`itemStatus` 只有 通过/不通过（原「待确认」归为通过）
- **多值拆条**：两侧任一有多个值时逐条生成 details（按标准号对齐，取不到标准号退回文本归一）：两侧同号 → `一致`；仅报告有 / 仅原始记录有 → `不一致`，summary 写明「报告引用了…该份原始记录未引用」等差异原因；判定依据先按「；、换行」拆多值，再用 `basis_equal` 判整体一致性（**注意：逐条明细出现差异时必须保留 `不一致`，不得用「整体一致」收敛成一条一致明细 —— 该收敛已删除，见文末「判定依据单侧缺项漏审」修复）
- **无法比对场景**：两侧均无标准 / 原始记录侧缺失 → 该份输出 `itemStatus=通过` + 一条 `一致` 明细，原因写入 `summary`；报告侧缺失而原始记录有（检测依据）→ 逐条 `不一致` / `不通过`
- **代码落点**：`nodes/rpt_standard_audit_node.py` 重写（新增 `_std_labels`/`_label_key`/`_join_name_code`/`_dedup_labels`/`_split_basis`/`_detail_rows`/`_with_index`/`_item`/`_item_status`/`_covered_item`/`_ask_model`/`_attach_model_note`，删除 `_std_payload_single` 旧 payload、`_normalize_matched`、`_JUDG_*`/`_MATCHED_*` 常量；`_std_list`/`_report_standards` 保留供测试复用）；`nodes/summary_audit_node.py`（`_parse_std_audit` 原始记录段改按 `details` 的 `subStatus=不一致` 取问题并带文件名前缀；`_judg_dim_parts` 改为 details 版并去掉待确认分支）；`state.py`（`originStdAudit` 6 处、`originJudgAudit` 5 处描述同步）；`config/rpt_standard_audit_llm_cfg.json` 提示词改为仅输出 `{"summary": ...}`
- **验证**：`pytest src/tests` 463 项全通过（`test_rpt_judg_basis.py` 重写：details 契约、多值拆条、单侧/双侧缺失归一为一致、汇总计数与无待确认；`test_missing_data_pending.py` 无原始记录归一为通过；提示词快照刷新）；`test_run` 端到端通过，输出 `originStdAudit` 两条一致明细（`混凝土结构工程施工质量验收规范（GB 50204-2015）`、`JGJ/T 23-2011`）与 `originJudgAudit` 一条「均未解析出判定依据标准文本，未完成比对，按一致处理」，无 `matched`/`orgStd`/`rptStd`/`reason` 字段

## rptDevAudit（仪器有效性审核）输出改为 details 契约

- **结构调整**：`lims_fetch_instrument` 输出由 `{label,status=待确认,test_date,equipment_codes,equipment,instrument_review,lims_status,reason,overall_summary}` 改为 `{"label":"仪器有效性审核","status":"通过|不通过","details":[{"index":1,"reviewContent":"仪器名称（仪器编号）","checkDate":"检测日期","validityDate":"检定有效期","subStatus":"有效|无效","summary":"说明"}]}`；**产物仅保留这三个字段**，原附加字段 `test_date`/`equipment_codes`/`equipment`/`lims_status`/`overall_summary`/`reason` 已全部删除（单测用 `set(payload.keys()) == {"label","status","details"}` 锁定契约）
- **取值口径**：`reviewContent` = `equipmentName（equipmentCode）`（单侧缺失只留另一侧，均缺省为「未知仪器」）、`checkDate` = 节点入参 `checkDate`、`validityDate` = `measureValidityDate`（时间戳/中文/斜杠日期归一 `YYYY-MM-DD`，解析不出保留原文）、`subStatus` = `measureStatus` 归一（有效/有效期内/正常/合格/是/1 → 有效；无效/过期/超期/停用/报废/不合格/否/0 及无法识别 → 无效）、`summary` 确定性生成（有效写「检定有效期至 X」，无效写「检定无效，检定有效期为 X」并附原始 `measureStatus`）
- **结论口径**：LIMS 返回数组一台设备一条明细（`index` 从 1，不去重不排序）；任一 `subStatus=无效` → `status=不通过`，全部有效 → `通过`；LIMS 返回空或接口失败 → `details=[]` + `status=通过`（不阻断，与项目「无数据不作阻断」约定一致），取数失败原因与批次统计仅写入运行日志（`_log_summary` → `logger.info`），**不进入产物**；因此「未取到数据」与「全部有效」只能靠 `details` 是否为空区分
- **代码落点**：`nodes/lims_fetch_instrument_node.py` 重写组装（`_text`/`_raw_value`/`_norm_measure_status`/`_norm_date`/`_review_content`/`_detail_summary`/`_build_details`/`_overall_status`/`_log_summary`/`_build_payload`，无 LLM 调用；`_build_payload` 只产出 `label/status/details`，`_log_summary` 仅拼日志说明）；`nodes/summary_audit_node.py::_parse_dev_audit` 改为优先按 `details` 取 `subStatus=无效` 明细拼问题（`仪器有效性审核｜名称（编号）：说明`），保留 `instrument_review` 旧分支兼容，不通过但无明细时用固定兜底文案（不再读 `overall_summary`）；`state.py` 6 处 `rptDevAudit` 字段描述同步
- **验证**：`pytest src/tests` 463 项全通过（`test_missing_data_pending.py` 两个 LIMS 仪器用例改为 details 契约：接口失败 → `details=[]` + `status=通过` + 产物仅三字段；两台台账 → 一条有效一条无效、有效期归一 `2023-01-05`、`reviewContent` 带全角括号、结论 `不通过`）

## entrustAudit 输出结构改为 details 契约（删除 fileItem 分组，结论二值化）

- **结构调整**：`entrustAudit` 无论有无原始记录、有无委托单，统一为 `{"label":"委托单基础信息一致性审核","status":"通过|不通过","details":[{"index":1,"reviewContent":"工程名称","rptReviewValue":"报告值","originReviewValue":"原始记录值（原始记录.docx）","entrustReviewValue":"委托单值","subStatus":"一致|不一致","summary":"说明"}]}`；删除 `fileItem`/`itemStatus`/`comparisons`/`matched`/`reason`/`skippedFields`
- **取值口径**：`details` 替代 `comparisons`（按「原始记录份数 × 17 字段」平铺，`index` 全局连续）；`reviewContent`←`dimension`、`rptReviewValue`←`reportValue`、`originReviewValue`←`originValue`**并追加 `（fileName）`**、`entrustReviewValue`←`entrustValue`、`subStatus`←`comparisons.status`（只有 一致/不一致，原「待确认」归为一致）、`status` 只有 通过/不通过（原「待确认」归为通过）；删除 `comparisons` 内 `matched`
- **缺失口径**：整侧数据缺失（`has_content` 为假，含无原始记录入参）→ 该侧值写「报告文件不存在」/「原始记录文件不存在（fileName）」/「委托单文件不存在」，`subStatus=一致`，summary 说明「该侧未提供数据，未参与比对，按一致处理」；字段级缺失（该侧有数据但字段空）→ 写「未提取到」，判 `不一致`；三侧文件都在但该字段三方皆空 → 不产出该项
- **汇总接入**：新增输出 `SummaryAuditOutput.entrustAudit` 与 `GraphOutput.entrustAudit`（结束节点可见），`_OUTPUT_LABELS` 增加 `entrustAudit`；`summary_audit._parse_crosscheck_audit` 新增 details 解析分支（`details[].subStatus=不一致` → issues，`status` 取二值），保留旧 `comparisons`/`fileItem` 兼容分支
- **代码落点**：`nodes/entrust_consistency_node.py`（新增 `_SIDE_MISSING_TEXT`/`_origin_views`/`_side_display`/`_detail_entry`/`_detail_entries`/`_to_payload`，删除 `_field_compare_item`/`_missing_entrust_payload`/`_covers_all_sides`/`_matched_from_values` 与 `build_payload`/`build_grouped_result` 调用；`_FIELD_SOURCES`/`_side_texts`/`_display`/`_norm_values` 保留）；`state.py`（6 处 `entrustAudit` 描述同步 + `SummaryAuditOutput`/`GraphOutput` 新增字段）；`nodes/summary_audit_node.py`（输出与解析）
- **验证**：`pytest src/tests` 468 项全通过（`test_entrust_consistency_fields.py` 重写：17 条明细平铺、`（fileName）` 后缀、三方不一致/一致文案、委托单缺失归一为一致、无原始记录「原始记录文件不存在」、`GraphOutput` 覆盖校验）；`test_run` 端到端 `entrustAudit` 输出 17 条明细、`entrustReviewValue=委托单文件不存在`、`subStatus=一致`、`status=通过`，最终输出已包含该变量

### 2026-02 输出变量按命名规则分组（方案 A：结构重构）
- **需求**：审核结果汇总的输出变量按命名规则分三组——报告侧「rpt 开头 + Audit 结尾」→ `rptReview`、原始记录侧「origin 开头 + Audit 结尾」→ `originReview`、委托单侧「entrust 开头 + Audit 结尾」→ `entrustReview`；组内**保留原字段名**（不加/不减前缀）
- **结构**：`GraphOutput` 由 20 个扁平变量收敛为 9 个顶层变量 = 3 个分组（`RptReviewGroup`/`OriginReviewGroup`/`EntrustReviewGroup`，共 14 个审核字段）+ 6 个无分组归属的特殊字段（`totalResult`/`DateAudit`/`InvalidRpt`/`InvalidOrigin`/`InvalidQual`/`inputError`，按确认口径留在顶层不动）
- **实现**：`state.py` 新增三个分组 BaseModel（定义前置在 `GlobalState` 之前）与 `OutputGroupInput`/`OutputGroupOutput`，`GlobalState` 增加三个分组通道字段；新增 `nodes/output_group_node.py`（纯字段搬运，不解析不判定）；主图末端 `summary → output_group → END`，节点数 22→23
- **兼容性**：`GlobalState` 内部仍保留全部扁平字段，节点间数据流与所有审核结论零变化；**对外输出取值路径变更**（如 `rptCoverAudit` → `rptReview.rptCoverAudit`），外部调用方/前端需同步
- **验证**：`pytest src/tests` 468 项全通过（`test_graph_contract.test_graph_output_fields_have_producer` 改为校验「3 分组 + 6 顶层」且分组子字段与汇总产出字段一一对应）；`test_run` 端到端输出为 `totalResult/DateAudit/InvalidQual/InvalidOrigin/InvalidRpt/inputError + rptReview{rptCoverAudit…rptDevAudit} + originReview{originNoAudit…originTepAudit} + entrustReview{entrustAudit}`，各 `label`/`status`/`details` 内容与改造前一致

### 2026-02 rptStdAudit details 化 + 标准维度拆分（拆法 2）
- **需求**：`标准数据获取(LIMS)` 把 LIMS 标准台账数组转为 `rptStdAudit` 的 `details`（每项标准一条），并明确 `rptStdAudit`（报告侧标准有效性）与 `originStdAudit`（原始记录检测标准一致性）互不相关
- **契约**：`{label:"标准有效性审核", status:"通过/不通过", details:[{index, reviewContent(标准名称（标准号），名称与标准号相同时不重复), checkDate, standardStatus(中文), subStatus, summary}]}`
- **判定口径**：`standardStatus` 0 现行 / 2 待废止 → `有效`；1 待实施 / 3 已废止 → `无效`；未识别或空 → **`有效`**（按用户确认口径）；任一无效 → `不通过`；LIMS 无数据/接口失败/两入参皆空 → `通过` + `details=[]`（原因仅写日志）。附加字段 `test_date`/`standard_codes`/`standards`/`standard_review`/`lims_status`/`reason`/`overall_summary` 全部删除
- **维度拆分（拆法 2）**：`_parse_std_audit` 拆分前会同时吃 `rptStdAudit` 与 `originStdAudit` 并合并成一个维度；现拆为 `_parse_std_audit(rptStdAudit)`（→`DIM_STANDARD`「标准适配及废止审核」）与 `_parse_origin_std_audit(originStdAudit)`（→新增 `DIM_ORIGIN_STANDARD`「原始记录标准一致性审核」，归入「多源数据审核」分组）；子维度数 11 → 12，`dim_specs` 增加一行；删除 `rptStdAudit` 的 `待确认` 分支（该维度二值化）
- **行为变化**：标准有效性由「永远待确认」变为真实「通过/不通过」，已废止/待实施标准会作为不通过项进入问题清单；`totalResult` 的待确认项数量相应减少
- **验证**：`pytest src/tests` 469 项全通过（新增 4 种状态映射 + 未识别 + 名称与标准号相同去重用例）；`test_run` 端到端输出 `rptStdAudit.details` 每条标准一项、`status=通过`，`RptResult`/其余维度结论不受影响

### 2026-02 rptNoAudit 改为 details 契约（全量明细）+ originNoAudit 暂不动
- **需求**：`rptNoAudit` 统一为 `{label, status(通过/不通过), details[{index, reviewContent, reviewValue, subStatus, summary}]}`
- **字段映射**（代码层映射，LLM 输出协议不变）：`type`→`reviewContent`（沿用 `_normalize_type`）、`value`→`reviewValue`、`match`→`subStatus`（非「通过」一律归「不通过」）、`Summary`→`summary`（空则「符合编码规则」/「不符合编码规则」）、新增 `index` 从 1 递增
- **全量口径（选项 A）**：`config/coding_audit_llm_cfg.json` 的 SP 第 4 条由「通过的编号可省略不输出」改为「每类待审核编号都必须输出一条明细（通过也要输出）」，配合新增 `_build_rpt_details()` 全量组装（按 `(type,value)` 去重）；`originNoAudit` 仍走 `_filter_failures()` 旧逻辑
- **状态二值化**：报告侧 `_rpt_payload()`，任一 `subStatus=不通过` → 不通过；无规则/大模型失败/无编号 → `通过` + `details=[]`，失败原因仅 `logger.warning`，**删除 `reason` 键**；原始记录侧 `_side_payload()` 保持三值（含「待确认」）
- **下游适配**：`summary_audit_node._coding_issues()` 改为优先读新字段（`reviewContent/reviewValue/subStatus/summary`），保留 `type/value/match/Summary` 旧键回退以兼容 `originNoAudit`
- **提示词快照**：`config/coding_audit_llm_cfg.json` 的 sp 变更后按项目流程执行 `UPDATE_PROMPT_SNAPSHOTS=1 pytest src/tests/test_prompt_configs.py` 刷新 `prompt_snapshots.json`（仅该文件 1 行哈希变化）
- **验证**：`pytest src/tests` 474 项全通过（新增 `test_coding_audit_details.py` 覆盖字段映射、全量、去重、状态判定与下游解析兼容）；`test_run` 端到端 `rptNoAudit={"details":[],"status":"通过","label":"报告编号合规性审核"}`（当前无编码规则环境），`originNoAudit` 仍为旧结构待确认
- **遗留**：`originNoAudit` 未改造，故 `DIM_CODING`「编码合规审核」维度仍可能显示「待确认」（`totalResult` 仍有 1 项待确认）

### 2026-02 修复：资质范围审核结果未进入工作流输出
- **现象**：`qualification_audit` 正常产出 `rptQualificationAudit`（`GlobalState` 中有值、`summary_audit` 也据此生成 `InvalidQual` 文本），但结束节点输出中看不到该变量
- **根因**：输出变量三分组重构时，`RptReviewGroup` / `OutputGroupInput` / `output_group_node` 按「rpt 开头 + Audit 结尾」**逐个枚举 str 字段**，漏掉了 `dict` 型的 `rptQualificationAudit`；`GraphOutput` 又不单独暴露该字段，导致细节结构（`details` 逐参数明细）在终点被丢弃，只剩 `InvalidQual` 一段文本
- **修复**：`RptReviewGroup` 新增 `rptQualificationAudit`；`OutputGroupInput` 新增同名字段；`output_group_node` 透传 `state.rptQualificationAudit`。`GlobalState` 与节点间数据流不变，仅补齐对外输出
- **验证**：`pytest src/tests` 474 项全通过（`test_graph_contract.test_graph_output_fields_have_producer` 的 `RptReviewGroup` 字段集补入 `rptQualificationAudit`）；`test_run` 端到端输出已包含 `rptReview.rptQualificationAudit = {"label":"资质范围审核","status":"通过","details":[{"index":1,"reviewContent":"建设工程/未标注检测项目/检测参数未抽取","reviewValue":"LIMS未返回报告印章","subStatus":"通过","summary":"..."}]}`

### 2026-02 修复：rptQualificationAudit 对外输出统一为 JSON 字符串
- **现象**：`rptQualificationAudit` 是 15 个审核变量里唯一的 `dict` 型，其余均为 JSON 字符串，下游需要按类型分支解析
- **根因**：`qualification_audit` 是纯代码判定的 task 节点（不经大模型），产出原生 `dict` 后全程按 dict 在 `GlobalState`/`SummaryAuditInput` 流转，从未字符串化，输出分组重构时直接沿用了 dict
- **修复**：内部仍保留 dict（避免重复解析、保持类型安全），仅在**输出边界**统一——`RptReviewGroup.rptQualificationAudit` 改为 `str`，`output_group_node` 新增 `_as_json_text()` 用 `json.dumps(..., ensure_ascii=False)` 序列化（空 dict → `""`）
- **验证**：`pytest src/tests` 474 项全通过（契约测试新增 `RptReviewGroup.model_fields["rptQualificationAudit"].annotation is str` 断言）；`test_run` 端到端输出该字段为 JSON 字符串（`"{\"label\": \"资质范围审核\", \"status\": \"通过\", \"details\": [...]}"`），与其余 14 个审核变量类型一致

### 2026-02 改造：originNoAudit（原始记录编号合规性审核）统一新契约
- **目标结构**：`{"label":"原始记录编号合规性审核","status":"通过/不通过","fileItem":[{"fileIndex","fileName","itemStatus","details":[{"index","reviewContent","reviewValue","subStatus","summary"}]}]}`——`type/value/match/Summary` 分别改为 `reviewContent/reviewValue/subStatus/summary`；`subStatus` 只留 通过/不通过；**删除 reason 与文件级 status**
- **实现**：`coding_audit_node` 删除 `_filter_failures`/`_side_payload` 旧分支，`_build_details` 供两侧共用（`(reviewContent,reviewValue)` 去重、index 连续重排、**全量含通过项**）；`_side_payload` 二值化，失败原因仅 `logger.warning`；`_file_status` 由该份 details 推导 `itemStatus`；`build_grouped_result` 新增 `emit_reason`（默认 True，不影响其他分组变量），origin 侧传 False
- **待确认态对齐**：无编码规则 / 大模型失败时两侧统一 `status=通过`、`details=[]`（原始记录侧 `fileItem=[]`），原因只写日志，不再输出「待确认」
- **下游**：`summary_audit._coding_issues` 增加文件定位前缀（`第N份《fileName》…`），`_coding_status` 二值化并忽略空结论一侧（修复「无原始记录时编码维度误判待确认」）；`evidence_guard` 对 `originNoAudit` 分组剔除复核后回填的 `status/reason`，`itemStatus` 由 details 重算
- **验证**：`pytest src/tests` 479 项全通过（新增 fileItem 契约、二值化、文件前缀、状态判定用例）；`test_run` 端到端 `originNoAudit` 为 `{"label":"原始记录编号合规性审核","status":"通过","fileItem":[]}`，无 `reason`/文件级 `status`

### 2026-02 改造：日期逻辑审核拆分 + 节点迁移 + 删除结果审核透传
- **改名与迁移**：`date_logic_audit`（日期逻辑审核）→ **`rpt_date_logic_audit`（报告日期逻辑审核）**，文件 `date_logic_audit_node.py` → `rpt_date_logic_audit_node.py`，模型 `DateLogicAuditInput/Output` → `RptDateLogicAuditInput/Output`；`rptDateAudit.label` 由「日期逻辑性审核」改为「报告日期逻辑性审核」；拓扑由 `stage_multi_split → date_logic_audit` 改为 `stage_multi_split → rpt_date_logic_audit → rpt_data_audit`（画布位于「报告结果一致性审核」上方）
- **删除透传节点**：删除「报告结果一致性审核结果透传」`stage_multi_data_sync`（节点文件、`StageMultiDataSyncInput`、注册与边），其分支末端由 `rpt_date_logic_audit` 承接
- **新增节点**：`origin_date_logic_audit`（原始记录日期逻辑审核，task，无 LLM 配置）位于温湿度逻辑审核之前（`stage_multi_split → origin_date_logic_audit → record_crosscheck`），**逐份只审每份原始记录自身的日期链**（`testStartDate`/`testEndDate`/`testDate`/`recordDate`，规则 O1 试验开始≤试验结束、O2 试验开始≤检测日期、O3 试验结束≤检测日期、O4 检测日期≤记录日期），不引用报告/委托单日期、不跨文件合并；输出 `originDateAudit`（fileItem 分组 JSON 字符串，label=原始记录日期逻辑性审核，无原始记录时为空串），归入 `originReview`
- **公共抽取**：新增 `nodes/_date_audit_helper.py`（`pick`/`judge`/`worst_status`/`build_tsummary`/`audit_rules`），两侧日期审核共用判定与文案口径
- **汇聚**：`join_multi` list 边改为 `[rpt_data_audit, record_crosscheck, stage_multi_entrust_sync, rpt_standard_audit]`，四支末尾节点深度统一为 2 层
- **汇总**：`SummaryAuditInput` 新增 `originDateAudit`；`summary_audit` 新增「原始记录日期逻辑审核」维度（从 rules 派生问题计数），原「日期逻辑审核」维度改名为「报告日期逻辑审核」；顶层变量数量不变（仍 6 个）
- **验证**：`pytest src/tests` 488 项全通过（新增 `test_origin_date_logic.py` 5 例 + 拓扑断言）；`test_run` 端到端通过

### 2026-02 调整：报告日期逻辑审核与报告结果一致性审核交换顺序
- 分支 4 由 `rpt_data_audit → rpt_date_logic_audit` 改为 **`rpt_date_logic_audit → rpt_data_audit`**（报告日期逻辑审核在前，报告结果一致性审核作为该支末端）
- `join_multi` list 边同步改为 `[rpt_data_audit, record_crosscheck, stage_multi_entrust_sync, rpt_standard_audit]`，四支末端深度仍统一为 2 层
- 两节点无数据依赖，仅执行顺序变化；输出变量 `rptDateAudit` / `rptDataAudit` 结构与 label 均不变

### 2026-02 改造：originDateAudit 改为 details 明细契约
- **结构**：`originDateAudit` 由 `rules` 版改为 `{label, status, fileItem:[{fileIndex, fileName, itemStatus, details:[{index, reviewContent, reviewValue, subStatus, summary}]}]}`
- **字段映射**：`rules[].name → details[].reviewContent`、`rules[].actual → details[].reviewValue`、`rules[].status → details[].subStatus`、`rules[].summary → details[].summary`；`index` 文件内从 1 连续编号
- **删除**：`rules`、`rules[].id/expected`、`audited_dates`、`date_sources`、`suggestions`、`tsummary`、文件级 `status`
- **口径**：details **全量含通过项**（与 `originNoAudit` 一致）；通过项 `summary` 固定「日期先后逻辑符合要求」；`reviewValue` 形如「试验开始日期2024-01-01，试验结束日期2024-01-02」，`reviewValue`/`summary` **均不标注「原始记录」来源**（该节点只审原始记录自身日期链，不与报告比对）
- **公共工具**：`_date_audit_helper.evaluate_rules` 新增 `with_source` 参数（默认 True 保持报告侧 `rptDateAudit` 文案不变，原始记录侧传 False）
- **汇总**：新增 `_parse_origin_date_audit()` 按 `details[].subStatus` 统计问题并带 `第N份《fileName》` 前缀；`rptDateAudit` 仍用原 rules 解析器
- **验证**：`pytest src/tests` 489 项全通过（`test_origin_date_logic.py` 6 例覆盖契约字段集合、全量含通过项、无来源标注、逐份独立、空明细、汇总解析）

### 2026-02 改造：rptDateAudit 改为扁平 details 明细契约
- **结构**：`rptDateAudit` 由 `{label, status, fileItem:[…rules…]}` 改为 **`{label, status, details:[{index, reviewContent, reviewValue, subStatus, summary}]}`**，多份原始记录明细**序号全局连续**拼接为一层（不再按文件分组）
- **字段映射**：`rules[].name → reviewContent`、`rules[].actual → reviewValue`、`rules[].status → subStatus`（仅 通过/不通过）、`rules[].summary → summary`；`index` 为 `int`，跨文件从 1 连续编号
- **删除**：`fileItem`、`audited_dates`、`date_sources`、`suggestions`、`tsummary`、`rules[].id/expected`、`reason`
- **口径调整**：**取报告的日期逐份与各份原始记录的日期比对**；试验日期改为「该份原始记录 `testDate`/`testStartDate` > 报告 `testDate`」（逐份优先，避免报告有值时各份结论雷同）；`reviewValue` 中来源为原始记录的日期标注「（原始记录《文件名》）」；只有两端日期都可解析的规则才进 details；顶层 `status` 取各条 `subStatus` 最差，`通过项 summary` 固定「日期先后逻辑符合要求」
- **公共工具**：`_date_audit_helper` 新增 `rules_to_details(rules, start_index, pass_summary)` 转换器（origin 侧未使用、`audit_rules` 签名未变）
- **汇总适配**：`summary_audit._parse_date_audit` 改按 `details[].subStatus` 派生问题（文案「reviewContent：summary」）、`checks` 回填 details，因 `tsummary` 删除改由节点内聚合 `overall_summary`；`collapse_grouped_payload(state.rptDateAudit)` 改为直接取原字符串；`DateAudit` 问题清单格式不变
- **验证**：`pytest src/tests` 491 项全通过（`test_date_logic_audit.py` 9 例覆盖新契约字段集合、序号全局连续、文件名标注、试验日期逐份优先、无原始记录兜底）；`test_run` 端到端 `rptDateAudit={"label":"报告日期逻辑性审核","status":"通过","details":[]}`

### 2026-02 节点改名：委托单两支审核节点
- **委托单一致性审核 → 委托单基础信息一致性审核**：`nodes/entrust_consistency_node.py` 模块 docstring、函数 docstring 的 `title`、`_OUTPUT_LABEL`（输出 JSON 的 `label`）、两条日志文案同步改名；`summary_audit_node` 的 `DIM_ENTRUST` 维度名与 `_OUTPUT_LABELS["entrustAudit"]` 同步为「委托单基础信息一致性审核」（网页报告/分组 sub_details 维度名随之一致）
- **委托单审核结果透传 → 委托单样品信息一致性审核**：`nodes/stage_multi_entrust_sync_node.py` 模块 docstring 与函数 docstring 的 `title` 改为「委托单样品信息一致性审核」，`desc` 保留「原委托单审核结果透传」说明；`state.py` 的 `StageMultiEntrustSyncInput` docstring 同步
- **同步范围**：`state.py` 6 处 `entrustAudit` 字段描述、`graph.py` 3 处分支注释、`stage_multi_split_node`/`join_multi_node` 的 `desc`、`_crosscheck_utils` 模块 docstring、`test_entrust_consistency_fields.py` 的 label 断言与文件 docstring；**函数名/文件名/`add_node` id/`metadata`/出入参/边结构/DAG 全部不变**（画布标题与输出 `label` 随 docstring/常量变化）
- **未改动**：历史变更记录中的旧名称保留（描述当时状态）；`entrustAudit` 变量名与字段结构不变

### 2026-02 样品信息比对迁出 + 新增输出变量 `entrustSampleAudit`
- **职责拆分**：`entrust_consistency`（委托单基础信息一致性审核）由 17 字段收敛为 **7 个基础信息字段**（工程名称、委托单位、建设单位、施工单位、监理单位、检测项目、检测参数），输出 `entrustAudit` 契约与变量名不变；**10 个样品信息字段**（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）迁至 `stage_multi_entrust_sync`（画布标题「委托单样品信息一致性审核」），新增输出变量 `entrustSampleAudit`
- **比较内核抽取**：新建 `nodes/_entrust_compare.py`（`_pluck/_texts/_side_texts/_norm_token/_norm_values/_display/_side_display/_detail_entry/_detail_entries` + `origin_views` + `build_details`/`build_payload`），两节点各自只保留字段清单 `_BASIC_FIELD_SOURCES`(7) / `_SAMPLE_FIELD_SOURCES`(10)，口径单一实现、避免分叉
- **口径**：逐份（原始记录份数 × 字段）平铺、`index` 全局连续；三方逐项比对；**整侧缺失**写「报告/原始记录/委托单文件不存在」（原始记录侧带 `（文件名）`）并按一致处理；**字段级缺失**写「未提取到」判不一致；**三方皆无**不产出该项；`subStatus` 仅一致/不一致（原待确认归一致），`status` 仅通过/不通过
- **状态与输出**：`GlobalState` 新增 `entrustSampleAudit`；`StageMultiEntrustSyncInput` 由空模型改为 `{reportData, entrustData, originBaseData}`；新增 `StageMultiEntrustSyncOutput{entrustSampleAudit}`（不含 `stage` 等非画布字段）；`EntrustReviewGroup` 新增 `entrustSampleAudit`（输出路径 `rptReview.entrustReview.entrustSampleAudit`）；`OutputGroupInput`/`SummaryAuditInput`/`SummaryAuditOutput` 同步
- **汇总维度**：`summary_audit` 新增第 **14** 个子维度「委托单样品信息一致性审核」（`DIM_ENTRUST_SAMPLE`，归入「多源数据审核」），复用 `_parse_crosscheck_audit`；1 条不一致 = 1 类 = 1 处，样品问题重新计入 `totalResult` 统计；`_dim_failure_hint` 纳入 `entrustSampleAudit`
- **拓扑不变**：`stage_multi_split → entrust_consistency → stage_multi_entrust_sync → join_multi` 与 `metadata` 均未改
- **验证**：`pytest src/tests` 505 项全通过（`test_entrust_consistency_fields.py` 改为 7 字段断言，新增 `test_entrust_sample_fields.py` 13 例：多份原始记录 30 条明细/index 连续/文件名标注、整侧缺失、字段级缺失、三方皆无、子状态与顶层状态取值域、`entrustAudit ∪ entrustSampleAudit` 覆盖原 17 字段且互不相交）；`test_run` 端到端通过，`entrustAudit.details` 7 条、`entrustSampleAudit.details` 10 条
- **2026-02 追加**：`StageMultiEntrustSyncOutput` 删除 `stage` 分支标记字段，节点仅输出 `entrustSampleAudit`（画布上游/下游边不变，分支末尾节点语义由 `add_edge` 决定，不依赖 `stage`）

### 2026-02 委托单基础信息一致性审核输出一拆二（entrustContextAudit + entrustParamAudit）
- **变量改名**：`entrustAudit` → **`entrustContextAudit`**（label 仍为「委托单基础信息一致性审核」），只保留 **5 项**：工程名称、委托单位、建设单位、施工单位、监理单位
- **新增变量**：**`entrustParamAudit`**（label=「委托单检测项目参数一致性审核」），覆盖 **2 项**：检测项目、检测参数；与 `entrustContextAudit` 完全同构（label + status + details[{index,reviewContent,rptReviewValue,originReviewValue(带文件名),entrustReviewValue,subStatus,summary}]），`index` 各自从 1 连续，两路 `status` 独立判定（检测参数不一致不会把基础信息判成不通过）
- **代码落点**：`entrust_consistency_node` 字段清单拆为 `_CONTEXT_FIELD_SOURCES`(5) / `_PARAM_FIELD_SOURCES`(2)，`build_payload` 调两次；`state.py` 8 处字段改名 + 新增（`EntrustConsistencyOutput`/`EntrustReviewGroup`/`GlobalState` 两段/`OutputGroupInput`/`SummaryAuditInput`/`SummaryAuditOutput`）；`output_group_node` 输出路径变 `rptReview.entrustReview.{entrustContextAudit,entrustParamAudit,entrustSampleAudit}`
- **汇总维度 14 → 15**：`DIM_ENTRUST` 数据源改为 `entrustContextAudit`，新增 `DIM_ENTRUST_PARAM = "委托单检测项目参数一致性审核"`（归入「多源数据审核」，复用 `_parse_crosscheck_audit`）；`_dim_failure_hint` 纳入 `entrustParamAudit`；1 条不一致仍 = 1 类 = 1 处，`totalResult` 统计口径不变（改动前后同为 11 类 11 处）
- **验证**：`pytest src/tests` 511 项全通过（`test_entrust_consistency_fields.py` 重写为「合并视图断言 + 拆分契约用例」：context 恒 5 项 / param 恒 2 项、两路 label、两路 index 各自从 1、参数不一致仅影响 param、基础信息不一致仅影响 context、5∪2=7 且互不相交）；`test_run` 端到端通过，`entrustContextAudit.details` 5 条、`entrustParamAudit.details` 2 条、`entrustSampleAudit.details` 10 条

### 2026-02 rptDataAudit 输出契约改为「扁平 details + 只保留不通过项」
- **契约变更**：`rptDataAudit` 由「fileItem 分组」改为扁平结构 `{label:"报告结果一致性审核", status:"通过/不通过", details:[{index, reviewContent, rptReviewValue, originReviewValue, subStatus, summary}]}`
  - `reviewContent` = 原 `sample` + `testItem` 合并为「样品（检测参数）」
  - `rptReviewValue` ← 原 `rptResult`；`originReviewValue` ← 原 `orgResult`，并追加来源文件名「值（原始记录x.pdf）」，多文件同名条目用「、」连接
  - `subStatus` ← 原 `match` 布尔（通过/不通过）；`summary` ← 原 `note`（不通过原因）
  - **删除**：`fileItem/fileIndex/fileName/itemStatus` 分组、每份 `summary`、顶层 `summary`、`sample/testItem/orgResult/rptResult/match/note`
  - **details 只保留 `subStatus=不通过` 条目**，`index` 从 1 连续；`status` 由条目派生（有不通过项 → 不通过）
- **对齐口径**：报告结果行只抽一次，各份原始记录结果行逐份抽取后**合并**，按「样品+检测参数」全局唯一（同一键跨文件合并取值、去重）
- **降级分支**：无原始记录 → 比对报告值与行内分项值重算平均值，`originReviewValue=""`、重算值写入 `summary`；结果行抽取不到 / 原始记录全部不可解析 → `status=通过` 且 `details=[]`（原因只写日志）
- **代码落点**：`rpt_data_audit_node` 新增 `_content_label/_unique_rows/_origin_text_of/_fail_item/_renumber`，重写 `_details_with_origin/_details_without_origin/_payload`，删除 `_summary_of` 与 `build_grouped_result` 调用；`_result_guard.py` 重写（按 `subStatus` 复核：数值实际一致 / 原文无证据的条目不成立直接剔除并重编 index、重算 status，rule 为 `R-NUM-EQUAL`/`R-EVIDENCE-MISSING`）；`evidence_guard_node._guard_payload` 删除 `rptDataAudit` 分组分支；`summary_audit._parse_result_audit` 改按 `subStatus/reviewContent/summary` 生成问题项、总述由条数派生，`rpt_data_raw` 直接取字符串；`state.py` 7 处字段描述同步
- **验证**：`pytest src/tests` 516 项全通过（`test_rpt_data_audit.py` 重写为契约用例：只保留不通过项、跨文件合并取值、单侧缺失、无原始记录 `originReviewValue` 留空、index 连续、guard 三类规则、汇总解析）

### 2026-02 汇总维度对齐 rptDataAudit 新契约（1 类 + N 处）
- **问题条目文本**（`summary_audit_node._result_issue_text`）：改为「`样品（参数）：报告 X / 原始记录 Y（文件名）`」，不再拼接 `summary` 全文
  - 原始记录空且 summary 含「无原始记录」→ `报告 X / 重算 Z（无原始记录）`（`_RECOMPUTE_VALUE_RE` 从 summary 提取重算值）
  - 仅报告侧有值 → `报告 X / 原始记录 缺失`；仅原始记录侧有值 → `报告 缺失 / 原始记录 Y（文件名）`
  - summary 含「人工复核/无法解析」→ 追加「（建议人工复核）」；整条截断 120 字
- **排序与去重**：按 `index` 升序（`_result_item_index`），同一 `reviewContent` 只计一次
- **总述**：`检测结果一致性审核不通过：共 N 项不一致（涉及 M 个样品）`；通过 → `检测结果与原始记录一致`（不区分「无原始记录」，按确认口径默认不引入 `source` 字段）
- **类/处口径**：`DIM_RESULT` 改为 **1 类 + N 处**（`place_count`），从「其他维度」折算中单独拆出；其余维度维持每 issue 1 类 1 处
- **降级兜底**：`status=不通过` 但 details 为空 → 补一条「检测结果一致性审核未通过（明细缺失）」，保证不通过必有可见原因
- **返回结构**：`_parse_result_audit` 新增 `items`（结构化明细透传）与 `place_count`
- **验证**：`pytest src/tests` 519 项全通过（新增缺失侧/无原始记录重算文案、index 排序去重、不通过无明细四类用例）；`test_run` 通过，`totalResult` 保持「共 10 类问题、合计 10 处」（1 条不一致时类处口径不变，≥2 条时体现 1 类 N 处）

### 2026-02 字段存在性三态全面落地 + 仪器空结论 + 明细策略例外清单 + 缺失类幻觉拦截
- **背景**：用户确认四项改造——①LIMS 未返回检定状态的仪器不再误判「无效」；②环境条件等字段「无栏位→通过 / 有栏位空白→不通过 / 值为占位符→通过」；③details 公共契约不设限（可全通过/全不通过/混合），仅 `rptDataAudit`/`rptContextAudit`/`originContextAudit` 列入「仅保留不通过」例外清单；④全部字段输出三态。占位符取值集 `/` `\` `／` `＼` `—` `无`（**空串绝不是占位符**）
- **仪器空结论**：`lims_fetch_instrument._norm_measure_status` 返回三态原因（no_status/unrecognized/有效/无效），非空但无法识别同样给空结论；`_build_details` 以报告侧 equipmentCodes 为主键遍历，LIMS 缺失设备出 `subStatus=""` 明细（summary「LIMS 台账未提供检定状态」/「LIMS系统未返回有效检定数据」），空结论不计入不通过；`summary_audit` 通过文案改为「共核对 N 台，有效 X 台、未获取检定状态 Y 台」
- **三态公共模块**：新增 `nodes/_field_state.py`；`compute_field_states`（抽取层全字段）与 `_number_states`（五类编号）按「取值→占位符/有值；空值→行定位：无标签 absent、行空 blank、行值占位符 placeholder、行值有真实取值 value（模型漏抽防误伤）」判定；编号侧另支持模型 `present` 声明兜底（表格类文档行定位失效时：声明存在无取值→blank、声明不存在→absent、取值优先于声明）
- **例外清单**：`evidence_guard_node.FAIL_ONLY_FIELDS` + `_apply_fail_only`（`keep_fail_only` 重算 status、重编号），`summary_audit._fail_only_json` 覆盖合并后的 rptContextAudit；`_result_guard` 删除 actions 为空时的早退（任何情况都返回规范化 payload）
- **编号审核**：`coding_audit._audit_side(states=)` 对 blank 字段确定性产出「字段存在但为空白未填写」不通过明细（不调 LLM），其余编号交 LLM 审编码规则
- **缺失类幻觉拦截**：`origin_format_audit` 在 LLM 产出后调用 `drop_absent_blank_items`（`_evidence_guard_helper`），「字段缺失/存在但空白未填写」类条目其栏位标签（含括号别名、顿号拆分）在该份原文不存在 → 剔除并重算 status；mock 原始记录实测：8 条幻觉条目（委托单位/检测单位/样品编号/样品名称/环境条件/计算过程/中间结果/最终结论，文档中均无该栏位）全部剔除，仅保留 2 条真实问题（仪器证书过期、标准标识未加书名号）
- **契约修复**：`_NA_TOKENS` 移除空串（否则 blank 被当占位符放行）；`normalize_sub_status` 增加 `allow_empty`（空结论不被归一为不通过）
- **验证**：`pytest src/tests` **547 项全通过**（新增 `test_field_state.py` 26 项：行值防误伤、present 声明、幻觉拦截候选标签与保留/剔除边界）；pyright 0 error；`test_run` 端到端 `totalResult` 由 12 类 12 处降为 **4 类 4 处**（报告日期逻辑 1 + 原始记录内容 2 + 原始记录仪器 1），`originNoAudit` 正确输出通过（五类编号或已抽值或 absent），`rptDevAudit` 空结论明细符合预期

### 2026-02 全量 BUG 巡检（提示词入参注入漏项 + 封面开关口径不一致 + 编号规则死判断）
- **背景**：用户要求「加载整个项目，判断是否还存在其他 BUG」。巡检手段：`compileall` + pyright（0 error）+ `pytest`（547 项）+ 端到端 `test_run` + 新增「提示词模板变量注入」静态契约检查（AST 反查 `add_node` 元数据 → 节点函数 → LLM 调用点 payload 键）
- **修复①【格式审核结构化数据段恒空】**（`format_audit_node.py`）：调用 `safe_call_review_llm` 时 payload 键为 `structured_data`，而 `config/format_audit_llm_cfg.json` 模板变量为 `{{reportData}}` → Jinja 非严格模式渲染为空串，**提示词里「从报告文件抽取的结构化数据」段落永远空白**，模型只能看全文，跨字段核对（空引号/数量矛盾）能力被静默削弱。已改为同时注入 `reportData`（保留 `structured_data` 兼容别名）
- **修复②【封面抽取入参恒空】**（`cover_extract_node.py`）：payload 键 `isCover` 与模板变量 `{{hasCover}}` 不一致（sp 中明确写了「hasCover: true 代表有封面」）→ 模型收到的封面开关恒为空。已改为注入 `hasCover`（保留 `isCover` 别名）
- **修复③【封面开关三种口径】**：`_cover_flag.cover_enabled` 统一支持 `true/是/是的/1/yes/y`（含布尔与 None），但 `doc_slice_node`、`format_audit_node` 仍各自用 `== "是"` 判断 → 入参传 `true`（英文/布尔调用方常见）时：封面抽取与封面审核照跑，但分片**不跳过封面页**、格式审核**不剔除封面条目**，封面被格式审核再报一遍（口径二义）。两节点已改为调用 `cover_enabled`；`cover_extract_node` 的 `_cover_enabled` 收敛为对同一实现的历史别名（`_COVER_ON_VALUES = COVER_ON_VALUES`），全库仅剩一个判定源
- **修复④【编码规则「8 位日期」判断是死代码】**（`_audit_utils.validate_code`）：`re.search(r"\d{8}", " ".join(rule))` 中 `" ".join(rule)` 会把字符串按**字符**拆开加空格（`"8位日期"` → `"8 位 日 期"`），连续 8 位数字永不命中，该分支从未生效。已改为直接匹配 `rule`（顺带放宽到「8位日期 / 8位数字」两种表述）
- **回归防护**：新增 `src/tests/test_prompt_param_injection.py`（9 项）——①遍历图中所有 `llm_cfg`/`prescreen_llm_cfg` 绑定，AST 解析节点及其 LLM 辅助模块的调用点 payload（支持位置参数与 `up_params=` 关键字），断言模板变量（含 `{% include %}` 片段、sp 也渲染）**全部被注入**；②断言 `doc_slice`/`format_audit`/`cover_extract` 的封面判定的都是 `_cover_flag.cover_enabled`，并对 `true/是/1/yes/y` 与 `false/否/0/no/空` 双向断言；③`doc_slice` 对 6 种 true 系取值断言 `skip_cover=True`；④`validate_code` 8 位日期规则正反用例
- **验证**：`pytest src/tests` **556 项全通过**（547 → +9）；pyright 0 error；`test_run` 双跑通过（`hasCover="是"` 与 `hasCover="true"` 均正常产出，后者封面审核/封面抽取正确执行，`totalResult` 一致）

### 2026-02 修复 #5 fileItem 残留文件级 status + #9 join_rpt_basic 重复执行
- **#5【契约透传缺陷】**：`origin_format_audit_node` 组装 `fileItem` 时多塞了文件级 `"status"`（与 `itemStatus` 重复），而 `evidence_guard` 只对 `originNoAudit` 做契约清理，其余分组走「保留复核后 status」分支 → 残留字段一路透传到最终产物（实跑可见 `"itemStatus":"不通过","status":"不通过"` 并存）
  - 修复①：`origin_format_audit_node` 组装 `fileItem` 处（`origin_format_audit_node` 第 191/199 行的两处 dict 字面量）删除 `"status"`，只写 `itemStatus`；同时删掉「仓库契约测试按 fileItem 含 status 断言」这句与事实不符的注释
  - 修复②：`evidence_guard_node._apply_file_contract` 的 else 分支改为「用复核后的 `status` 推导 `itemStatus`，随后 pop 掉 `status`」，与 `originNoAudit` 分支口径合流，闸门不再透传残留字段
  - 回归：`test_audit_schema_contract.py` 新增 `_file_item_keys()`（断言 fileItem 键集 == `{fileIndex,fileName,itemStatus,details}`），并把误用 `_detail_keys`（内含 status 断言）校验 fileItem 的两处改为专用断言；`test_coding_audit_details.py` 的「其他分组保留 status」断言翻转为「剔除 status 且 itemStatus 保留」
  - 实跑验证：带原始记录跑通，`originContextAudit.fileItem` = `{fileIndex,fileName,itemStatus,details}`，`originTepAudit`/`originDateAudit`/`originDevAudit` 同形
- **#9【汇聚点重复执行】**：`join_rpt_basic` 原为 `add_edge(['rpt_format_audit','rpt_context_audit'], join) + add_edge('rpt_cover_audit', join)`。LangGraph 的 list 边会等齐同批成员，**独立入边则是逐触发**；封面审核比格式/上下文浅一个超级步 → wave 11（仅封面完成，半成品合并）跑一次、wave 12 再跑一次
  - 修复③：新增 `stage_rpt_cover_sync` 透传节点，把封面分支补齐一个超级步；`join_rpt_basic` 保留平台要求的兄弟分支 list 边 `['rpt_format_audit','rpt_context_audit']`，封面分支以独立边接入 —— 两条入边落在同一超级步，汇聚节点只执行一次
  - **平台校验约束（踩坑记录）**：不能把封面分支直接并进 `['rpt_cover_audit','rpt_format_audit','rpt_context_audit']` 的 list 边，`build_agent` 会报「并行节点汇聚错误：接收来自 issue_reduce 的多个并行分支 […]」——校验器要求「同一 fork 的兄弟分支只能由一条 list 边收拢，且 list 内不能混入不同深度的节点」
  - 修复④：`entrust_fetch` 的两条独立入边（`report_extract_group` / `record_extract_group`，两者恰好同深度）合并为一条 list 边，消除同类隐患
  - 回归：`test_graph_contract.py` 新增 `_add_edge_declarations()`/`_add_edge_sources()`/`_node_depths()` 三个 AST+BFS 工具与两个用例——①**多声明汇聚点的全部上游必须同深度**（否则会被短分支提前触发）；②`join_rpt_basic` 的兄弟 list 边 + 封面独立边形态固定，且 `stage_rpt_cover_sync` 只由 `rpt_cover_audit` 驱动
- **规模变化**：节点 49 → 50，边 66 → 67
- **验证**：`pytest src/tests` 559 项全通过；pyright 0 error；`test_run` 两轮（无原始记录 / 带原始记录）均通过，重复执行的半成品合并消失

### 2026-02 改造：封面审核口径对齐 LIMS 契约（空结论 + 扁平 limsCoverData + 去除必填字段规则）

- **背景**：赵丽确认的封面审核新口径——LIMS 返回 `{code,data,errno,msg,requestId}`，`limsCoverData` 直接取 `data`；比对只看报告侧已抽到的字段；LIMS 未取到的字段结论为空字符串；LIMS 无数据（取数失败 / 声明无封面 / 报告未抽到字段）时整体结论为空字符串。
- **`_lims_system_helper.fetch_cover`**：新增 `_cover_business_error()`（`code` 存在且 ≠ `00000`、或 `errno` ≠ 0 → status=error，附 requestId）与 `_cover_fields()`（优先取 `data` 对象，无 `data` 时兼容裸字段对象并剔除 `code/msg/errno/requestId/success/data` 噪声）；返回值由 `{fields,text,count}` 改为 `{data,fieldCount,requestId}`，不再二次包装。
- **`cover_lims_fetch_node`**：`limsCoverData = data`（扁平 6 字段）；`coverLimsStatus` 增 `requestId`；`hasCover=false` 仍短路不调 LIMS。
- **`cover_audit_node`**：重写为纯代码节点（删除大模型调用、删除 `config/cover_audit_llm_cfg.json`、`graph.py` 注册去掉 `metadata={"type":"agent",...}`）。`_FIELD_SPECS` 定义 13 个封面字段的映射与顺序，`_build_details()` 以 `coverData` 实际抽到的字段为行，`_overall_status()` 产出 通过/不通过/""；删除 `_REQUIRED_COVER_FIELDS` 必填字段完整性与「封面审核执行情况」占位行；`CoverAuditInput` 收敛为 `coverData` + `limsCoverData`。
- **下游适配**：`summary_audit` 的 `_cover_status()` 空结论返回空字符串，`cover_dim` 增 `uncompared`，`_dim_status()` 空结论展示为 `""`、`_dim_text()` 展示「未比对：LIMS 系统未获取到封面数据或报告未提取到封面字段」（不计问题数、不计待确认）；`evidence_guard` 新增 `_cover_has_diff()`，封面无「不一致」条目时原样透传（避免把空结论改写成一致/通过）。
- **测试**：删除 `test_cover_required_fields.py`（必填字段规则已废弃），新增 `test_cover_audit_compare.py`（7 个用例：全一致/值不一致/LIMS 缺字段/LIMS 为空/未抽到字段不产出行/LIMS 不提供字段/报告缺字段不再判不通过）；`test_missing_data_pending.py` 两个封面用例改为断言 `status=""`、`details==[]`。
- **验证**：`pytest src/tests` 558 项全通过；`test_run` 两轮（hasCover=true：LIMS 返回 `reportCode` 一致、`sampleName` 为空结论、整体通过；hasCover=false：`{"status":"","details":[]}`，全流程 0 类问题）。

### 2026-02 调整：rptCoverAudit 的 details 全量列出 + 空结论不计问题

- **背景**：赵丽补充要求——`rptCoverAudit` 的 `details` 必须**列出所有项，不管是否通过**（不得按一致/不一致过滤）。
- **`cover_audit_node._build_details()`**：改为固定遍历 `_FIELD_SPECS` 全部 13 项；报告侧未抽到的字段也出行（`rptReviewValue=""`、`subStatus=""`、summary「报告封面未提取到「X」，无法比对」）；仅当报告侧一个封面字段都没抽到时返回空 details（`status=""`）。行序/index 与 13 项顺序一致，`subStatus ∈ {一致, 不一致, ""}`。
- **`_audit_item_schema`**：新增 `item_is_diff()`（`allow_empty=True`，空结论不算不一致），`to_details(match_style=True)` 保留空结论（不再被写成「不一致」）；`item_is_fail()` 语义保持原样（历史 `non_compliant_items` 空结论仍视为不合格，避免影响内容审核等维度）。
- **`summary_audit._cover_issues()`**：改用 `item_is_diff()`，只有「不一致」计入问题，空结论不再被算成问题（此前 13 项里 12 项空结论会被误报为 12 类问题）。
- **测试**：`test_cover_audit_compare.py` 改为断言 13 项全量、含「只抽到报告编号时其余 12 项仍列出」「LIMS 为空时 13 项 subStatus 全为空」等用例。
- **验证**：`pytest src/tests` 559 项全通过；`test_run`（hasCover=true）`details` 输出 13 项、`status=通过`、整体 `totalResult` 为「四类审核全部通过（共 0 类问题）」。

### 2026-02 修正：rptCoverAudit 的 details 只列 coverData 实际抽取到的字段

- **背景**：赵丽追加修正——details **不再固定遍历全部 13 个封面项**，改为「coverData 抽到什么就列什么」，抽到的字段不论一致/不一致/空结论都必须列出。
- **`cover_audit_node._build_details()`**：遍历 `_FIELD_SPECS` 时对 `cover_value` 为空的字段 `continue`（未抽到即不作为审核项）；另新增 `_extra_details()` 补录 coverData 中不在标准清单里的自定义字段（LIMS 无对应项 → `subStatus=""`，`_SKIP_KEYS={isCover, coverMessage}` 不参与）；`_overall_status()` 逻辑不变（无明细行或 limsCoverData 为空 → `""`；存在不一致 → 不通过；否则通过）。
- **文档/描述**：`cover_audit_node` 的 docstring、`desc`、`state.py` 中 `rptCoverAudit` 字段说明同步改为「只列抽取到的字段」。
- **测试**：`test_cover_audit_compare.py` 重写断言——全一致时 details 恰为 6 项（reportNo/engName/entrustUnit/sampleName/archivesName/issueDate）；只抽到报告编号时 details 仅 1 项；报告侧未抽到工程名称时该行不出现；新增自定义字段（buildingUnit）补录用例。
- **验证**：`pytest src/tests` **560 项全通过**；`test_run`（hasCover=true）`details` 为 2 项（报告编号=一致、样品名称=空结论）、`status=通过`、整体「四类审核全部通过（共 0 类问题）」。

### 2026-02 实施：rptContextAudit 明细改为「按审核项归并 + 全量输出」

- **背景**：赵丽要求 `rptContextAudit` 的 `details` 以「审核问题类型」为一行（错别字、页码错误…），同类多处问题合并进同一行，且**不论是否通过都要列出**。
- **新增 `nodes/_audit_kind_group.py`**（唯一入口 `group_audit_kinds(payload, label)`）：
  - `KIND_ORDER` 固定 13 个审核项：字段缺失 / 字段不一致 / 编号不一致 / 错别字 / 语句不通 / 逻辑矛盾 / 格式异常 / 页眉页脚异常 / 页码异常 / 章节缺失 / 章节序号异常 / 内容不连续 / 其他；`index` 按此顺序从 1 连续。
  - 归并：先用 `read_items` 把格式审核 + 上下文审核条目统一为内部结构，再按 `reviewValue` 精确匹配 `KIND_ORDER`，未命中时走 `_KEYWORD_RULES` 关键字兜底（页眉/页脚 → 页眉页脚异常；页码 → 页码异常；章节序号 → …；编号不一致 → …；`summary` 兜底），仍无法归类 → 其他。
  - 输出：命中项 `reviewValue="发现 N 处"`、`subStatus=不通过`（含待确认条目时可为「待确认」）、`summary="共N处：…；…；… 等"`（最多列 3 处、去重、截断 200 字）；未命中项 `reviewValue="未发现"`、`subStatus=通过`、`summary="未发现该类问题"`；顶层 `status` = 不通过 > 待确认 > 通过，上游无结论且无条目时保持空字符串（不臆造通过）。
- **`summary_audit_node`**：`_merge_content_audit` 结果先算「类/处」（`_content_issues` 只统计不通过项，口径不变），再经 `group_audit_kinds` 归并后写入 `rptContextAudit`；删除此处的 `_fail_only_json` 整包过滤。
- **`evidence_guard_node`**：`FAIL_ONLY_FIELDS` 移除 `rptContextAudit`（保留 `rptDataAudit` / `originContextAudit`），复核后不再把通过行删掉。
- **`_audit_item_schema.keep_fail_only`** 注释、AGENTS.md「明细输出策略登记表」同步更新（新增「按审核项全量输出」小节）。
- **测试**：新增 `src/tests/test_audit_kind_group.py`（6 例：无问题仍出 13 条全通过 / 3 处错别字合并为 1 条且 summary 含「共3处」/ 不同类型各自成行且顺序固定 / 未知 reviewValue 落「其他」/ 上游不通过且无条目时保留不通过 / 空 payload 不臆造通过）。
- **验证**：`pytest src/tests` **566 项全通过**；`test_run`（hasCover=true）`rptContextAudit` 输出 13 条（全部「未发现 / 通过」）、`status=通过`，整体「四类审核全部通过（共 0 类问题）」口径不变。

### 封面判断权下移（hasCover 由封面抽取节点自行判定）
- **背景**：原 `cover_extract` 以开始节点入参 `hasCover` 作为门禁——入参说「否」时既不读文本也不调模型；入参说「是」时才在提示词里把 `hasCover` 告诉模型。入参一旦标错，封面就永远抽不到，且 `cover_lims_fetch`/`doc_slice`/`rpt_format_audit` 的口径全部跟着错（不取 LIMS 封面、不排除封面页、封面缺失被当成正文报错）。
- **改动①（判定权）**：`cover_extract_node` 删除入参门禁，**永远执行**「取首页片段（约 3000 字）→ 模型判定 → 抽取」，并由 `coverData.isCover` 归一化产出 `hasCover`（`是`/`否`）**覆写全局状态**；因该节点位于 `report_extract_group` 与 `doc_slice → cover_lims_fetch → rpt_cover_audit`、`issue_reduce → rpt_format_audit` 之前，覆写值天然被下游消费，**下游三节点判定逻辑零改动**，仅口径描述与文案同步。
- **改动②（提示词）**：`config/cover_extract_llm_cfg.json` 的 sp 删除「hasCover」输入说明、声明「不接收任何外部是否有封面提示」，up 删除 `{{hasCover}}` 段，只注入 `{{reportText}}`（`test_prompt_param_injection` 断言封面节点 payload 仅含 `reportText`）。
- **改动③（兜底，宁多审不漏审）**：模型 `coverMessage` 以「不确定：」开头 → 按有封面处理（`hasCoverSource=model_uncertain`）；文本为空/模型异常/非法 JSON → 按有封面处理（`skipped`/`error`，`hasCoverSource=fallback`）；入参原值只写入 `coverStatus.hasCoverInput` 留痕。
- **改动④（入参契约）**：`GraphInput.hasCover` 改为**非必填**（`Optional[str]=None`），`input_validate` 不再校验该项（`InputValidateInput.hasCover` 字段删除）；历史调用方继续传值不会报错（Pydantic 忽略多余字段），只是不再影响任何判定。
- **测试**：`test_graph_contract.test_cover_extract_judges_cover_itself`（入参「否」+ 模型判 true ⇒ `hasCover=是`／模型判 false ⇒ `否`／「不确定」⇒ 保守 `是`／模型异常 ⇒ 保守 `是`／文本空 ⇒ 不调模型且 `skipped`）；`test_prompt_param_injection.test_cover_flag_single_source_of_truth`（断言封面节点已不引用 `cover_enabled`，`doc_slice`/`format_audit` 仍单源）；`test_report_parts`（入参校验不再因 hasCover 缺失/为空失败）；提示词快照已刷新。

### 删除汇总输出变量 DateAudit
- **背景**：`DateAudit` 是 `summary_audit` 从 `rptDateAudit.details` 中 `subStatus=不通过` 条目派生的扁平问题清单（格式「规则名称：原因」），与 `rptReview.rptDateAudit` 信息重复，且需下游同时消费两份口径。
- **改动**：`GraphOutput.DateAudit` / `GlobalState.DateAudit` / `SummaryAuditOutput.DateAudit` 三个字段全部删除；`summary_audit` 移除 `date_r = _dim_result(sub_details_all, DIM_DATE)` 与 `DateAudit=_extract_issues(date_r)`（日期维度仍参与分类/问题计数与 `totalResult` 汇总，仅不再单独输出清单）。
- **输出契约**：`GraphOutput` 由 9 个顶层变量收敛为 **8 个**（`totalResult` + `InvalidRpt`/`InvalidOrigin`/`InvalidQual`/`inputError` + `rptReview`/`originReview`/`entrustReview`），日期逻辑问题统一从 `rptReview.rptDateAudit` 读取；`output_group` 无改动（DateAudit 本就属顶层透传字段）。
- **测试**：`test_graph_contract.test_graph_output_fields_have_producer` 的顶层产出集合移除 `DateAudit`；`pytest src/tests` 566 项全通过。

### 删除 InvalidQual / inputError，入参异常改由业务字段承载
- **删除 `InvalidQual`**：它是 `summary_audit` 用 `_dim_text(qualification_r)` 生成的资质审核「一句话文本」，与 `rptReview.rptQualificationAudit`（结构化 JSON）重复且确认无消费方。已删 `GlobalState`/`GraphOutput`/`SummaryAuditOutput` 三处字段、`summary_audit` 的 `InvalidQual` 出参与 `qualification_r`、以及仅服务它的 `_dim_text()` 函数（资质维度仍参与分类统计与 `totalResult` 结论，口径不变）。
- **删除 `inputError`**：入参失败原因改写到业务字段——`reportfiles` 为空 → `InvalidRpt={"status":"0","message":"未获取到报告文件，报告没有或无效"}`；`lyName` 去空格为空 → `totalResult="入参校验未通过：未获取到领域名称（lyName 为空），已终止工作流，未进入审核流程"`；两者都缺失则同时写入，`inputValid=False` 仍走 `END`（该字段只在图内路由，不对外输出）。`InvalidRpt` 保持 `status` 语义不变（1 有效 / 0 无效），仅新增 `message`，与 `format_audit` 的写法兼容。
- **入参校验瘦身**：`reportfiles` 份数上限（原 `MAX_REPORT_PARTS=20`，常量已删）与「单份文件 url 为空」两项校验取消，允许任意数量报告文件；只保留「报告文件数组非空」「领域名称非空」两项。
- **输出契约**：`GraphOutput` 顶层变量 8 → **6 个**（`totalResult`/`InvalidRpt`/`InvalidOrigin` + 3 分组）。资质结论改从 `rptReview.rptQualificationAudit` 取；入参失败改看 `InvalidRpt.status`/`message` 与 `totalResult` 前缀。
- **测试**：`test_report_parts.test_input_validate_report_file_list` 重写（份数与空 url 放行、两份缺失分别落到 `InvalidRpt`/`totalResult`、同时缺失两字段都有值）；`test_graph_contract` 顶层产出集合改为 `{"totalResult","InvalidRpt","InvalidOrigin"}`；`pytest src/tests` 566 项全通过。`test_run` 验证：正常入参全链路通过、缺 `reportfiles` 仅 `InvalidRpt` 有值、缺 `lyName` 仅 `totalResult` 有值。

### InvalidRpt / InvalidOrigin 取值口径统一（message / itemMessage / itemStatus）
- **InvalidRpt**（3 态，全部带 `message` 键）：`{"status":"1","message":""}` 报告有效（`format_audit`）；`{"status":"2","message":"报告文件无效"}` 报告存在但无效（`format_audit`：空白/无正文——判定口径见下节「空白报告页识别」）；`{"status":"1","message":"未获取到报告文件"}` 入参未传报告文件（`input_validate`）。空串 `""` 仍表示未走到判定点。
- **InvalidOrigin**（3 态 + 空串）：无原始记录 → `{"status":"1","message":"未获取到原始记录"}`，**不输出 `fileItem`**；有原始记录 → `{"status":"0","message":"正常","fileItem":[{"fileIndex","fileName","itemStatus":"0"|"1","itemMessage":...}]}`——顶层恒为 0 且 `message=""`，`itemStatus`：0=正常 / 1=该文件无效（全部无效即全为 1）。
- **itemStatus / itemMessage**：`itemStatus` 取 `"1"`（该份有效）/ `"0"`（该份无效，即原「无效原始记录文件」）；`itemMessage` 仅在 `itemStatus="0"` 时固定为 `原始记录无效`，`itemStatus="1"` 时为空串。**不引入模型原文原因、无其他兜底文案**（原 `通过/不通过` 中文口径仅保留在 `originContextAudit` 等 Audit 结尾的审核结果变量中，两者不混用）。
- **实现点**：`format_audit_node` 的 `invalid_flag` 两态化；`input_validate_node._NO_REPORT_MESSAGE` 文案收敛为「未获取到报告文件」；`origin_format_audit_node` 的 `valid_items` 增加 `itemMessage`、`invalid_group` 增加顶层 `message`、无记录分支补 message（`_audit_single` 签名不变，仍返回 3 元组）。
- **测试**：新增 `src/tests/test_invalid_flags.py`（7 例：无报告文件 / 报告无效 / 报告有效 / 无原始记录 / 全部有效 / 混合 1 有效 2 无效 / 全部无效）；更新 `test_report_parts`（InvalidRpt 文案）、`test_audit_schema_contract`（status+message+itemStatus+itemMessage）、`test_missing_data_pending`（全部无效口径）；`pytest src/tests` 573 项全通过。
- **备注（报告文件无效分支，已解决）**：本备注所述「空文件因 reportData 带分页结构而仍判有效」的问题已由下节「空白报告页识别归为报告文件无效」解决——`_report_valid` 现在先经 `_report_has_no_body_text` 前置判定，空白报告在真实链路即判无效，不再被「结构化有内容」兜底放行。

### 空白报告页识别归为报告文件无效
- **背景**：`format_audit._report_valid` 原判定为「文本 ≥`MIN_VALID_TEXT_LEN=20` 字 **或** 结构化抽取（reportData）有内容」，而 `reportData` 通常带分页等结构信息，导致空文件/全空白页报告在真实链路被判有效，`{"status":"2","message":"报告文件无效"}` 仅有单测覆盖。
- **改动**：`format_audit_node` 新增 `_report_has_no_body_text(report_text)`，`_report_valid` 首先调用它——① 文本为空/全空白 → 无正文；② 有页码标注页：剥离页标记行后，**所有**带页码页正文可见字符 <`_BLANK_PAGE_MIN_CHARS=15` 且均非图表页（`_looks_like_figure_page`）→ 无正文；③ 无页标记文本（扫描件兜底通道）：剥离页标记后可见字符 <`MIN_VALID_TEXT_LEN=20` → 无正文。命中即判整份无效，输出 `InvalidRpt={"status":"2","message":"报告文件无效"}`，不再落入「结构化有内容」兜底。
- **口径边界**：**部分页空白不判整份无效**（仍由 `_blank_duplicate_page_items` 作为空白页格式问题上报）；**无页码标注页（扫描件）不做空白判定**，避免把插图页/照片页误判为空白页。
- **测试**：`test_invalid_flags` 新增 4 例（全空白页→无效 / 部分空白→有效 / 无页标记短文本→无效 / 正常文本→有效），累计 11 例；`pytest src/tests` **576 项全通过**；`test_run`（空文件入参）端到端实测 `InvalidRpt={"status":"2","message":"报告文件无效"}`，文档内容审核 `details=[]` 跳过。

### 三个有效性标记改为三态口径（breaking change）
- **背景**：`InvalidRpt`/`InvalidEntrust` 原为二态（`0`=无效、`1`=有效），无法区分「没拿到文件」与「文件无效」；`InvalidOrigin` 原把「全部无效」写在顶层，导致文件级有效性无法单独表达。
- **新契约（顶层 status）**：`InvalidRpt` = `0` 正常 / `1` 未获取到报告文件 / `2` 报告文件无效；`InvalidEntrust` = `0` 正常 / `1` 未获取到委托单文件 / `2` 委托单无效；`InvalidOrigin` = `0` 已获取原始记录（**才带 `fileItem`**）/ `1` 未获取到原始记录（**整个 `fileItem` 键不存在**）。`InvalidOrigin.fileItem[].itemStatus` = `0` 该文件正常 / `1` 该文件无效。全部标记 `status=0` 时 `message` 固定为「正常」；空串仍表示「未判定/不适用」→ 读取侧视为正常、不跳过。
- **新增 helper**：`nodes/_validity_flag.py` 统一收敛解析与判定（`read_flag_status` / `is_rpt_broken` / `is_entrust_broken` / `origin_missing` / `origin_all_invalid` / `origin_broken` / `origin_invalid_indices` / `origin_file_indices`），全链路禁止裸 `status` 比较；`_audit_utils.is_invalid_flag` 已删除并由 `is_entrust_broken` 取代（不留别名，避免语义反转后被误用）。
- **关键修正**：① `FormatAuditInput` 新增 `InvalidRpt` 入参，`format_audit` 只沿用上游 `1` 态、否则按 `_report_valid` 兜底 `0`/`2`，避免把「未获取到报告文件」降级成「报告文件无效」；② `validity_filter`/`validity_shortcut` 对原始记录改用 `origin_broken()` 复合判定（未获取到 **或** 全部 itemStatus=1），防止「全部文件无效」漏清空；③ `origin_format_audit` 仅在 `status=1` 时跳过，`originContextAudit` 等 `*Audit` 变量结构完全不变。
- **测试**：新增 `src/tests/test_validity_flag.py`（9 例）；同步 `test_invalid_flags`/`test_entrust_invalid_flag`/`test_validity_shortcut`/`test_report_parts`/`test_audit_schema_contract`/`test_missing_data_pending`，`pytest src/tests` **621 项全通过**。
- **兼容性**：对外输出契约破坏性变更，消费方若仍按 `status=="0"` 判无效须同步调整（`InvalidRpt`/`InvalidEntrust`：不可用 = `1` 或 `2`；`InvalidOrigin`：未获取到 = `1`、文件无效 = `itemStatus==1`）。

### 空结论（status=""）下游防改写保护
- **背景**：有效性短路把跳过维度统一置为 `{"label":...,"status":"","details":[]}` 空结论（汇总展示「未执行」），但下游 4 处「无问题即重算为通过」的通用逻辑会把空结论改写回「通过」，破坏「未执行」语义。
- **修复点**（均只在「含 status 键且值为空串」时原样透出，State 默认空串 `""` 等非结构化输入仍走原有逻辑）：
  1. `_audit_item_schema.keep_fail_only`：平铺型顶层 status、分组型 fileItem 的 itemStatus 与顶层 status，空串时不再重算通过/不通过（影响维度：`rptDataAudit`/`originContextAudit`）。
  2. `_result_guard.guard_result_audit_json`：`rptDataAudit` 专用复核原无条件 `status=不通过 if kept else 通过`，空结论保持 `""`。
  3. `summary_audit._merge_content_audit`：context 端（`rptContextAudit`）为结构化空结论时直接返回空结论，不再与 format 端「通过」早退占位合并出 13 条「未发现」。
  4. `_audit_kind_group.group_audit_kinds`：空结论不再归并重建 13 条固定审核项。
- **验证**：test_run「未传报告 + 原始记录缺样品信息」场景下 20 个维度全部输出空结论（`status=""`），`InvalidRpt=1`/`InvalidOrigin.fileItem.itemStatus=1`/`InvalidEntrust=1` 标记正确。

### 上下文一致性审核明细按 2 类审核项归并（reviewValue 承载具体结果）
- **背景**：`context_audit` 原样输出「一条问题一条记录」（`reviewContent`=字段名如「报告编号」、`reviewValue`=问题类型如「编号不一致」、`summary`=位置+两处取值），与格式审核「按审核项归并、reviewValue 放具体结果」的结构不一致，前端按审核项展示时同类型问题散在多条。
- **改动**：① `context_audit_node` 新增出口归并 `_build_context_payload`（配合 `CONTEXT_KIND_ORDER`/`_context_kind`）：只输出命中的 2 类审核项，`reviewContent`=`编号不一致`/`字段不一致`（编号类→编号不一致，字段/名称/数值/日期/待确认/其他→字段不一致），`reviewValue`=该审核项下全部具体结果（`字段：位置+两处取值`，去重「；」连接、不截断），`summary`=`共 N 处{审核项}，需修订后复核`（含待确认项时补「其中 K 处待人工确认」），`index` 从 1 连续；空结论仍输出 `details=[]`。② `summary_audit._merge_content_audit` 合并后不再二次调用 `group_audit_kinds` 归并为固定 13 条，保持「reviewContent=审核项、reviewValue=该类全部具体结果、summary=结论说明」，format 端 11 类与 context 端 2 类同构输出；③ `_merge_by_type` 单条分组处数改由 `_item_count` 兜底解析 summary「共N处」，避免按审核项归并后「合计处数」被重置为 1。
- **契约影响**：`rptContextAudit`（结束节点变量，label=报告基础信息审核）不再固定 13 条、不再出现 `reviewValue="未发现"/"发现 N 处"`；消费方按 `reviewContent`（审核项）分组读取 `reviewValue`（具体结果）即可。
- **验证**：`pytest src/tests` **652 项全通过**（含 `test_audit_schema_contract`/`test_audit_kind_group`/`test_content_audit_grouping`/`test_merge_by_type`/`test_evidence_guard`）；`test_run` 端到端跑通（`InvalidRpt=0`，`rptContextAudit` 按审核项输出、`reviewValue` 为具体结果）。
- **附带修复（构建阻塞）**：`config/runtime/env.json` 被大模型配置校验当作 llm_cfg 扫描导致 `test_run` 校验失败（缺 `config`/`sp`/`up`），已迁至 `assets/runtime_env.json` 并同步 `_coze_workflows.RUNTIME_ENV_FILE` 与相关文档；`LIMS_ENV` 优先级不变（环境变量 > 该文件 > 默认 prod）。

### 2026-05 实施：三处审核明细「审核项全量铺行 + 状态仅通过/不通过」
- **背景（赵丽）**：`rptContextAudit`（上下文一致性审核节点出口 2 项）、`rptContentAudit`（格式审核 11 项）、合并后 `rptContextAudit`（13 项）都必须把审核项全部列出，不管是否通过；`status`/`subStatus` 只允许「通过/不通过」（无「待确认」、无空串），未命中即通过；`summary` 不再出现「其中 K 处待人工确认」。
- **统一取值**：命中 → `reviewValue`=该审核项下全部具体结果（去重「；」连接、不截断）、`subStatus=不通过`、`summary=发现 N 处{审核项}，需修订后复核`；未命中 → `reviewValue="未发现"`、`subStatus=通过`、`summary="未发现该类问题"`；顶层 `status` 任一行不通过即不通过，否则通过。
- **改动①（`_audit_kind_group`）**：`group_audit_kinds` 新增 `value_style="detail_all"`（全量铺行 + 明细进 reviewValue + 严格两态 status/subStatus）；`_build_detail_summary` 去掉「其中 K 处待人工确认」；`build_content_audit_payload` 默认改 `detail_all`、`kinds=CONTENT_KIND_ORDER` → `rptContentAudit` 固定 11 行。
- **改动②（`context_audit_node`）**：`_build_context_payload` 去掉未命中 `continue`，按 `CONTEXT_KIND_ORDER` 固定 2 行；行级状态「有明细即不通过」；`summary` 改为 `发现 N 处…`；空报告/无数据分支由「待确认」改为「通过」。
- **改动③（`summary_audit._merge_content_audit`）**：由「按 type 分组」改为按 `KIND_ORDER` **13 槽位固定聚合**（编号不一致/字段不一致取上下文侧，其余 11 类取格式侧），未命中槽位补「未发现」；`subStatus`/`status` 严格两态，删除「待确认」分支；处数按命中行 `reviewValue` 内「；」分段计数。
- **改动④（配套）**：`_evidence_guard_helper.guard_payload` 跳过 `type=="未发现"` 的占位行（避免「未发现字段缺失问题」被 `is_missing_claim` 误判）；`_content_issues`/`_content_pending` 天然只统计不通过项，口径不变。
- **契约影响**：三个变量 details 条数固定 2 / 11 / 13 且顺序固定；不再出现「待确认」与空 `status`（无效报告仍由 `InvalidRpt` 承载）；「待人工确认」信息不再体现在这两个维度的状态与摘要里。
- **测试**：更新 `test_audit_schema_contract` / `test_content_audit_grouping` / `test_empty_slot_reclassify` / `test_layout_and_missing_split` / `test_invalid_flags` / `test_format_audit_merge` / `test_format_page_merge` / `test_merge_by_type` / `test_slot_vision_and_downgrade` 断言（改为按 reviewContent 定位明细行并断言固定行数/未发现占位）。
- **处数口径**：合并层 `_claim_places` 优先取上游条目 summary 的「发现/共 N 处」作为该类处数，避免明细文本内嵌「；」时按分隔符重复计数（如单条「批准人员为空；全文另一处为王工」曾被算成 2 处）。
- **验证**：`pytest src/tests` **652 项全通过**；`test_run` 端到端 `rptContextAudit` 固定 13 行（命中行明细 + 其余「未发现/通过」）、`status=不通过`，`totalResult` 处数与命中明细一致。

### limsEnv 接管 LIMS 取数环境（方案 C：显式透传 + 兜底 + 留痕）
- **目标**：把开始节点入参 `limsEnv` 变为 LIMS 取数环境的**最高优先级**来源，实现「同一次运行可指定测试/生产」，且不改变未传参时的既有行为。
- **优先级**：`入参 limsEnv` > 环境变量 `LIMS_ENV` > `assets/runtime_env.json` > `prod`。入参为 `None`/空串/纯空格时完全回退后三项；非法值按 `prod` 处理并打 ERROR（沿用 `_normalize_env` 语义）。
- **`_coze_workflows.py`**：`resolve_lims_env(env_override=None)` 与 `resolve(key, workflow_id=None, env_override=None)` 新增 `env_override`；新增 `_normalize_env()`（归一化 test/prod/production/未知值）与 `_mark_resolved_env()`（记录最近环境，环境变化时重置 `_REGISTRY_LOGGED`，使 `log_registry_once()` 切环境后重新打印注册表摘要）。
- **`_lims_system_helper.py`**：`_call_lims_workflow(..., lims_env=None)` 及 `fetch_instruments` / `fetch_instruments_detail` / `fetch_standards` / `fetch_standards_detail` / `fetch_entrust` / `fetch_entrust_detail` / `fetch_cover` / `fetch_report_seal` 末尾统一新增 `lims_env: Optional[str] = None` 并透传；`_sync_cache_on_env_change(env)` 在生效环境变化时清一次工作流结果缓存（防御两环境被覆盖成同一 workflow_id）。
- **`state.py`**：`GraphInput.limsEnv` / `GlobalState.limsEnv` 描述更新；`GlobalState` 与 `GraphOutput` 新增 `limsEnvResolved`（实际生效环境留痕）；`InputValidateInput.limsEnv`、`InputValidateOutput.limsEnvResolved`、`LimsFetchInstrumentInput.limsEnv`、`LimsFetchStandardInput.limsEnv`、`CoverLimsFetchInput.limsEnv`、`ReportSealFetchInput.limsEnv` 新增。
- **节点**：`input_validate` 用 `resolve_lims_env(env_override=state.limsEnv)` 产出 `limsEnvResolved`（同时覆盖「校验不通过直接终止」的分支，保证任何出口都有该字段）；`cover_lims_fetch` / `lims_fetch_instrument` / `lims_fetch_standard` / `report_seal_fetch` 从 `state.limsEnv` 取值传入 helper。
- **不影响**：`lyname_mapping` / `qualification` / `number_rules`（`multi_env=False`）与导入期常量（`coding_rule_fetch:24`、`qualif_scope_fetch:20`）保持原样。
- **验证**：`pytest src/tests` **712 项全通过**（新增 6 项：入参优先 / 入参空回退 / 非法值回退 prod / helper 透传 workflow_id / GraphOutput 含 limsEnvResolved / input_validate 留痕）；`test_run` 三跑——`limsEnv=prod` → `limsEnvResolved=prod`，`limsEnv=null` → `test`（取自 runtime_env.json），`limsEnv=test` 全链路 → `test`。**后续已将 `assets/runtime_env.json` 由 `{"LIMS_ENV": "test"}` 改为 `{"LIMS_ENV": "prod"}`**，故未传入参时的默认回退环境由 test 变为 prod（`resolve_lims_env()` 实测返回 `prod`，`resolve("lims").workflow_id` 为生产工作流 `7696062975732793398`）。
- **配置缓存（配套修复）**：`_coze_workflows` 原先把 `assets/runtime_env.json` 在进程内**永久缓存**（`_RUNTIME_CONFIG_CACHE`），导致常驻服务改了文件不生效。现改为**以文件 mtime 为缓存键**（`_RUNTIME_CONFIG_MTIME`），文件被修改后自动重新加载；另新增 `reset_runtime_config_cache()` 手动清缓存，`reset_cache_for_tests()` 同步重置 mtime。
- **改后复验**：`limsEnv=null` → `limsEnvResolved=prod`（取自 runtime_env.json）；`limsEnv=test` → `limsEnvResolved=test`（入参仍可覆盖）。同进程内「改 test → 改回 prod」均即时生效，无需重启。
### 开始节点入参调整（entrustfiles 单文件必传 / limsEnv 可空 / 删除 hasCover）
- **`entrustfiles`**：由 `EntrustFileList`（`Annotated[List[File], BeforeValidator(...)]`）改为 **`Optional[File]`**（只会有 1 个文件，默认 `None`），`GlobalState` 同步改类型；数组归一别名 `EntrustFileList` 删除（`_coerce_report_file_list` 保留给 `reportfiles`）。
- **`input_validate`**：新增委托单文件校验——`entrustfiles is None` 或 `url` 去空格为空 → 写 `InvalidEntrust={"status":"0","message":"未获取到委托单"}`（按需求指定 status=0），**不终止流程**（与 reportfiles 缺失同模式）；输出模型新增 `InvalidEntrust` 字段。
- **`entrust_fetch`**：`EntrustFetchInput` 新增 `InvalidEntrust` 入参；LIMS 判定为 status=1 且上游已标记「未获取到委托单」时沿用上游文案（`_upstream_missing_entrust_flag` / `_flag_status`），否则原行为不变。
- **`limsEnv`**：`Optional[str]`（默认 `None`），非必填、不参与校验；**现已生效**（方案 C）——作为 LIMS 取数环境的最高优先级来源，见上文「环境来源优先级」。`input_validate` 解析出实际生效值写入 `limsEnvResolved`（`GlobalState` + `GraphOutput` 双通道留痕），4 个 LIMS 取数节点通过各自 Input 的 `limsEnv` 显式透传到 `_lims_system_helper`。
- **删除 `hasCover`**：仅删开始节点入参（`GraphInput`）与失效留痕字段（`ExtractInputsInput.hasCover`、`OriginInputExtractInput.hasCover`、`CoverExtractInput.hasCover`、`coverStatus.hasCoverInput`）；`GlobalState.hasCover` 保留为内部通道（初值 `None`，由 `cover_extract` 覆写），`cover_lims_fetch` / `doc_slice` / `format_audit` 逻辑零改动。
- **验证**：`pyright` 0 error；`pytest src/tests` **654 项全通过**（+2：委托单缺失标记、entrust_fetch 沿用上游标记）；`test_run` 双跑——传 `entrustfiles` 时 `InvalidEntrust=""`，未传时 `InvalidEntrust={"status":"0","message":"未获取到委托单"}`。

### 委托单数据源改造（删除 LIMS 委托单节点，改为文件 + 模型抽取）
- **拓扑**：`entrust_fetch`（LIMS type=5 委托单获取）节点整体删除（文件、注册、两条边、`EntrustFetchInput/Output`、`GlobalState.entrustFetchStatus` 一并清理）；新增委托单侧两跳 —— `stage_source_split → entrust_extract → entrust_basic_extract`，与报告侧/原始记录侧**同层并列**，三侧以**一条三入边**汇聚到 `validity_filter`：`add_edge(["report_extract_group","record_extract_group","entrust_basic_extract"], "validity_filter")`。
- **新增 `entrust_extract`（task）**：入参 `entrustfiles`，复用 `_input_extract_helper.extract_file_text`（PDF 按页 + OCR 兜底）解析委托单全文，`store_doc_text("entrust", …)` 落缓存后写 `entrustTexts`（短引用，`read_doc_text` 可还原）；输出 `entrustExtractStatus{status: ok|empty|error, message, charCount}`。
- **新增 `entrust_basic_extract`（agent，`config/entrust_basic_extract_llm_cfg.json`，档位 lite）**：还原 `entrustTexts`（上限 12000 字）→ 大模型抽 24 标准字段 → `entrustData`（`_entrust_fields.normalize_entrust` 归一，缺失补空串）；裁决 `InvalidEntrust`：文本空/无数据/占位符/缺必填 → `{"status":"2","message":"委托单无效"}`，有效 → `{"status":"0","message":"正常"}`，**未传文件时透传入参校验的「未获取到委托单」不覆盖**；`entrustExtractStatus` 追加 `charCount`/`missingFields`。
- **共享模块 `nodes/_entrust_fields.py`**：24 标准字段清单、必填字段（工程名称/委托单位/委托日期/检测项目）、占位符集、`to_text`/`normalize_for_check`/`normalize_entrust`/`judge_invalid_entrust`。
- **LIMS**：`_lims_system_helper.fetch_entrust_detail` 保留（仍被 `fetch_report_seal` 内部复用），只是主流程不再调用；封面/仪器/标准等 LIMS 取数节点不受影响。
- **测试**：删除 `test_entrust_invalid_flag.py`，新增 `test_entrust_nodes.py`（9 项：无文件/提取成功/错误串/异常、无文件透传标记/文本空无效/有效/缺必填/占位符/模型异常）；`test_invalid_flags.py` 移除 entrust_fetch 用例；`test_report_parts.py` 边断言改为三侧汇聚 + `entrust_fetch` 不存在；提示词快照已随新配置刷新。`pytest` **649 项全通过**。
- **端到端验证**：`test_run` 双跑通过 —— 传真实委托单文件（docx）→ `InvalidEntrust={"status":"0","message":"正常"}`；不传 → `{"status":"0","message":"未获取到委托单"}`。

### 2026-03 改造：原始记录日期字段重构 + 日期审核规则扩展（O1~O8）
- **抽取字段（`config/aux_structured_extract_llm_cfg.json`）**：日期类字段定为 7 个——`testDate`（试验日期，**只有单点，原文写成区间时取区间起点**）/`detectionDate`（检测日期，单点）/`detectionStartDate`、`detectionEndDate`（检测日期为时间段时的开始、结束日期）/`ageDate`（龄期，**原样文本**，不换算）/`formDate`（成型日期）/`recordDate`（记录日期）；**删除 `testStartDate`/`testEndDate`**；SP 增加「试验日期与检测日期的单点/时间段判定 + 检测日期单点与区间互斥 + 试验日期区间取起点」规则，输出模板同步换键
- **确定性兜底（`aux_structured_extract_node._normalize_date_fields`）**：日期格式归一为 `YYYY-MM-DD`（仅年月保留，不可解析按 `""`）；模型仍输出 `testStartDate`/`testEndDate` 时**直接丢弃并 WARNING**；检测日期单点与区间同时非空时区间齐全保留区间、仅一端保留单点；`ageDate` 只去空白
- **审核规则（`origin_date_logic_audit`，O1~O8）**：O1 检测开始≤试验日期、O2 试验日期≤检测结束（检测为区间时 = **试验日期必须落在检测日期区间内**）、O3 试验日期≤检测日期（检测为单点）、O4 检测开始≤检测结束、O5 检测日期≤记录日期、O6 检测结束≤记录日期、O7 试验日期≤记录日期、**O8 成型日期+龄期=试验日期**（独立实现，不进 `audit_rules` 二元引擎；容差常量 `_AGE_TOLERANCE_DAYS=0`；龄期解析支持 `d/day/days/天/日/无单位` 与可被 24 整除的 `h/hr/小时`，`min`、非整数天视为不可解析）
- **缺失即跳过（通则）**：规则所需任一日期为空或无法解析 → 该条**不判定、不进 details、不判不通过**，其余规则继续；一份内无可判定规则 → `itemStatus=通过` 且 `details=[]`；跳过原因写 INFO 日志（规则号 + 缺失字段）
- **下游同步**：`rpt_date_logic_audit` 原始记录侧试验日期只取 `testDate`（删区间兜底）；`record_extract_group.checkDate` 改为 `detectionDate → detectionStartDate → detectionEndDate → testDate`；`qualification_audit._TEST_DATE_KEYS` 增补检测日期候选并优先；`_date_audit_helper.DATE_LABELS` 删区间标签、增检测日期/龄期；`_evidence_guard_helper.FIELD_LABELS` 删区间标签、`testDate` 别名改「试验日期/试验时间」、新增检测日期三键与龄期、**修正 `formDate` 由「报告日期/填表日期」为「成型日期/制样日期」**；`state.py` 三处描述同步
- **测试**：`test_origin_date_logic.py` 重写为 13 例（检测单点/检测区间/区间越界/龄期不符/闰年/单位不支持/48h 折算/缺失跳过/旧字段忽略/逐份独立/空明细/空入参/汇总解析）；提示词快照已刷新；`pytest src/tests` **664 项全通过**
- **回归样例**：新增 `assets/mock/原始记录_日期字段校验.docx`（成型日期 2024-03-01、龄期 28d、试验日期 2024-03-29、检测日期 2024-03-28 至 2024-03-30、记录日期 2024-03-31），用于验证「单点试验日期 + 检测日期区间 + 成型/龄期」全链路；`test_run` 实测 `originDateAudit` 输出 6 条明细（O1/O2/O4/O6/O7/O8）全部通过，`checkDate` 取到 `2024-03-28`（检测开始日期）

### 2026-04 修复：判定依据「单侧缺一条标准」被漏审（原始记录 2 条、报告 1 条却判一致/通过）

- **现象**：截图反馈 —— 第 6 项「原始记录判定标准一致性审核」中，原始记录列有 2 个判定依据（`GB 8076-2008`、`JT/T 523-2022`），报告列只有 `GB 8076-2008`，结论却是「一致 / 通过」，报告缺的那条标准没有被报出来。
- **根因 1（编号识别假相等）**：`tools/std_basis.py` 的 `STD_CODE_RE` 用**前缀白名单**（GB/GBZ/JGJ/JTG/JTS/CECS/JC/CJ/SL/TB/YB/HG/SN/DB/DBJ/HJ/AQ/ISO），不含 `JT` 等交通/其他行业前缀 → `JT/T 523-2022` 抽不出编号，原始记录侧编号集合变成 `{GB8076-2008}`，与报告侧**假相等**，`basis_equal` 直接返回一致。
- **根因 2（整体一致覆盖明细）**：`_judg_payload` 存在「整体一致 + 拆条出现差异 → 收敛成一条一致明细」的降噪逻辑。`_detail_rows` 已按标准号对齐（同号即一致），因此该分支实际只在「编号识别不全」时触发，等于把真实缺失一律吞掉（另会造成「原始记录第二条无编号/纯名称」的缺失漏审）。
- **修复**：
  1. `tools/std_basis.py`：`STD_CODE_RE` 改为通用「2-6 位字母前缀 + 可选 `/T` + 4 位年代号」，覆盖 JT/JTS/GBZ/JGJ 等任意前缀，并允许编号内部空白（兼容 PDF 折行 `523-2 022`）；`basis_equal` 增加**真子集判定**——一侧编号集合是另一侧真子集时判 `不一致`，说明写明「原始记录比报告多出判定依据标准（`JT/T 523-2022`），报告未引用」；`judg_basis_from_text` 支持**折行续接**（上一行以 `、，；/ 及 和` 结尾且下一行不是新字段时才续接，最多 3 行），避免原始记录侧少抽一条。
  2. `nodes/rpt_standard_audit_node.py`：删除「整体一致覆盖明细」分支，仅在逐条明细本身只有 1 条且一致时用整体说明补 `summary`；两侧都有判定依据时**明细有差异即保留 `不一致`**（`itemStatus=不通过`）。
  3. `nodes/_field_assembler.py`：`STANDARD_CODE_RE` 前缀补齐 `JT/JTS/GBZ/JGT/TBT/SY/YS/QB/FZ/NY/LY/WS/YY/GA`（长前缀前置），避免抽取层先漏掉报告侧的 JT 类判定依据。
- **代码落点**：`src/tools/std_basis.py`（`STD_CODE_RE`、`WRAP_TAIL_CHARS`/`MAX_WRAP_LINES`、`_judg_segments`、`judg_basis_from_text`、`basis_equal`）；`src/graphs/nodes/rpt_standard_audit_node.py`（`_judg_payload`）；`src/graphs/nodes/_field_assembler.py`（`STANDARD_CODE_RE`）。
- **测试**：新增 `src/tests/test_judg_basis_missing_std.py`（11 例：多前缀编号识别、折行编号识别、`basis_equal` 缺项说明、原始记录多一条/报告多一条判不通过、两侧同两条仍通过、无编号第二条不得被收敛、判定依据折行续接与字段截断、抽取层能抽到 JT 编号）；`pytest src/tests` **674 项全通过**。
- **端到端验证（回归样例）**：新增 `assets/mock/gen_judg_case.py`（`*.docx` 被 .gitignore 忽略，需要时执行 `python assets/mock/gen_judg_case.py` 重建）——`判定依据缺项-报告.docx`（判定依据仅 `GB 8076-2008 混凝土外加剂`）与 `判定依据缺项-原始记录.docx`（判定依据 `GB 8076-2008`、`JT/T 523-2022`，含样品信息与检测数据）。`test_run` 实测 `originJudgAudit`：`status=不通过`、`itemStatus=不通过`、details 2 条 —— 第 1 条 `一致`（`混凝土外加剂(GB 8076-2008)` 两侧都有）、第 2 条 `不一致`（`rptReviewValue=""`、`originReviewValue="公路工程混凝土外加剂应用技术规范(JT/T 523-2022)"`、summary「该份原始记录引用了「…」，报告未引用该标准」）。

### 2026-04 修复：判定依据「报告侧栏位缺失/空值」口径（Bug 8050）

- **现象**：第 6 项「原始记录判定标准一致性审核」中原始记录有判定依据（`GB/T 50081-2019、JGJ 55-2011`）、报告侧为空，结论却"通过"，说明为"报告未解析出判定依据标准文本，未完成比对，按一致处理"。
- **根因**：`_judg_payload` 在 `not rpt_vals` 时提前 return `_covered_item(...)`（该 helper 固定写 `subStatus=一致`），既绕过了逐条比对，又把"报告没写"「抽取漏」"无法比对"统一当成"一致"；且节点只吃结构化 `judgStandards`（`judg_basis(report_data, "")`），无法区分"没有该栏"与"有栏但没解析出值"。
- **业务口径（已确认）**：
  1. 报告侧**没有**「判定依据」栏，或栏值为 `/`、`\` 等占位符 → 视为**没有** → **不进行一致性判断（通过）**；
  2. 报告侧**有**「判定依据」栏但值为**空** → 视为**有** → 判**不一致**；
  3. 两侧都没有判定依据 → **通过**；
  4. 两侧都有值 → 逐条比对，缺一条 / 内容不同 / 版本不同均判**不一致**（不得收敛为一致）。
- **实现**：
  - `src/tools/std_basis.py`：新增栏位三态 `JUDG_STATE_VALUE / JUDG_STATE_EMPTY / JUDG_STATE_ABSENT`、占位符 `JUDG_PLACEHOLDERS = ("/", "\\", "／", "＼")` 与 `judg_basis_state(data, text) -> (items, state)`（结构化优先，其次正文标签；正文有标签但值为空白 → `EMPTY`，值为占位符或全无标签 → `ABSENT`）。
  - `src/graphs/nodes/rpt_standard_audit_node.py`：新增 `_judg_state(data, text)`（节点内等价实现，仅依赖 `std_basis` 的既有 API，避免与平台侧模块缓存产生导入依赖）与 `_origin_text_of(originTexts, file_index)`；`_judg_payload(rpt_judg, org_judg, rpt_state, org_state)` 按上述矩阵判定：`ABSENT` → 不比对通过、`EMPTY` → 逐条不一致（文案"报告「判定依据」栏存在但未填写"）、两侧有值 → 逐条比对、两侧皆空 → 通过。节点 docstring 已写明口径。
  - `src/graphs/state.py`：`RptStandardAuditInput` 新增 `reportText`（报告全文）与 `originTexts`（各原始记录全文，按 `fileIndex` 对应），均支持 `cache://` 引用、节点内用 `read_doc_text` 还原。字段同名即可从 `GlobalState` 自动注入，`graph.py` 无需新增边。
- **测试**：`src/tests/test_rpt_judg_basis.py` 旧用例按新口径改写（原"任一侧缺失 → 按一致/不计问题"已废弃），新增栏位三态、`/` 占位符、报告栏空判不一致、原始记录栏空判不一致、两侧皆空判通过等用例；`pytest src/tests` **683 项全通过**。
- **端到端验证**（`assets/mock/gen_judg_case.py` 可一键重建 4 份样例报告）：
  | 报告样例 | 原始记录 | `originJudgAudit` 结果 |
  |---|---|---|
  | `判定依据缺项-报告.docx`（只有 `GB 8076-2008`） | 2 条（`GB 8076-2008`、`JT/T 523-2022`） | **不通过**，2 条明细：1 条一致、1 条"原始记录引用了「JT/T 523-2022」，报告未引用" |
  | `判定依据有栏空值-报告.docx`（`判定依据：` 空值） | 同上 | **不通过**，2 条均为"报告「判定依据」栏存在但未填写，该份原始记录引用「…」" |
  | `判定依据无栏-报告.docx`（无该栏） | 同上 | **通过**，说明"报告未标注「判定依据」栏，视为没有判定依据，不进行一致性比对" |
  | `判定依据斜杠-报告.docx`（`判定依据：/`） | 同上 | **通过**，同占位符视为没有 |


### 2026-02 改造：报告侧日期字段拆分（试验日期 / 检测日期单点与区间）

- **背景**：报告侧原只有 `testDate` 一个日期承载「检测日期」语义，与原始记录侧（`testDate`=试验日期、`detectionDate`/`detectionStartDate`/`detectionEndDate`=检测日期）口径不一致，导致跨侧比对错位；且报告「检测日期」写成时间段时无法结构化。
- **字段口径（报告侧 8 个日期）**：`testDate` 试验日期（单点）、`detectionDate` 检测日期（单点）、`detectionStartDate`/`detectionEndDate` 检测开始/结束日期（区间）、`formDate` 成型日期、`receiveDate` 收样日期、`issueDate` 签发日期、`entrustDate` 委托日期；`reportDate` 仍为 `issueDate` 派生别名。
- **互斥纠偏（D1）**：`structured_extract_node._normalize_report_dates` 在 `fill_from_candidates` 之后执行——①先把 `detectionDate` 里的时间段文本拆到 start/end（仍在归一化前，避免被压成首个日期）；②全量日期归一 `YYYY-MM-DD`；③互斥纠偏：区间两端齐全 → `detectionDate` 置空；只有一端（异常）→ 清空半截区间并 `logger.warning` 留痕。
- **候选标签拆分（关键）**：`_field_assembler.FIELD_LABELS` 中 `testDate` 别名收敛为 `["试验日期","试验时间"]`（**删除「检测日期/检测时间」**），新增 `detectionDate=["检测日期","检验日期","检测时间"]`、`detectionStartDate=["检测开始日期","检测起始日期"]`、`detectionEndDate=["检测结束日期","检测终止日期"]`；`_DATE_FIELDS` 由 5 键扩为 8 键。若两处保留同名标签会串值（同一「检测日期」同时成为两字段候选）。
- **提示词**：`config/structured_extract_llm_cfg.json` 新增日期字段口径、单点/区间互斥规则、输出格式三键与区间示例；`config/cover_extract_llm_cfg.json` 封面字段 `testDate` 标签改为「试验日期」并新增「检测日期」。
- **LIMS 查询日期（D2）**：`_audit_utils.pick_check_date(report_data)` 统一实现 `detectionDate → detectionStartDate → testDate`（检测日期为区间时取检测开始日期）三级回落；`rpt_instrument_assemble_node` / `standard_audit_node` 均改为调用它，避免两节点口径漂移。
- **审核规则（D3）**：`rpt_date_logic_audit_node` 规则拆为 `_RULES_COMMON`(R1-R8) / `_RULES_SINGLE`(R9-R12 单点检测日期) / `_RULES_SPAN`(R13-R18 区间检测日期)，按报告检测日期形态拼装，无检测日期时只跑 R1-R8；`_date_audit_helper.audit_rules` 二元引擎与输出契约不变。
- **封面侧**：`_cover_detect_helper` 正则拆分（`testDate` 只吃「试验日期」，新增 `detectionDate` 吃「检测日期/检验日期」）；`cover_extract._COVER_FIELDS` 增加 `detectionDate`；`report_extract_group._COVER_FILL_MAP` 增加检测日期三键回填；`cover_audit._FIELD_SPECS` 增加「检测日期/检测开始日期/检测结束日期」三项（否则 `_extra_details` 会以英文 key 补录明细）。
- **canonical 适配层**：`assets/canonical_fields.json` 维度 19 → 20，`test_date.label` 改为「试验日期」且 `origin.sources` 去掉废弃的 `testStartDate`/`testEndDate`；新增 `detection_date` 维度（`normalizer=date_span`、`comparability=degraded`，report/origin 均回落 `detectionDate → detectionStartDate → detectionEndDate`）。该层目前仅被单测引用、生产无调用方。
- **测试**：新增 `src/tests/test_report_date_fields.py`（16 例：字段契约、区间拆分、单端丢弃、单点/区间互斥、日期归一、标签拆分、`pick_check_date` 链路、提示词契约）；`test_date_logic_audit.py` 新增 6 例（单点 R9-R12、区间 R13-R18、无检测日期只跑 R1-R8、R9/R16 不通过、多份序号连续）；刷新 `prompt_snapshots.json`。
- **端到端验证**（`assets/mock/判定依据有栏空值-报告.docx`）：`reportData.detectionDate=2023-07-15`、`rptStdAudit.checkDate=2023-07-15`、`rptDevAudit.checkDate=2023-07-15`（探针为检测日期而非试验日期）；`rptDateAudit` 输出「检测日期不晚于报告日期」明细（检测日期2023-07-15 → 报告日期2023-07-20，通过）；`rptCoverAudit` 明细第 6 项为中文「检测日期」。`pytest src/tests` 705 项全通过。


### 2026-11 改造：折行/跨页断点「内容还原」（P1 提示词+守卫 / P2 抽取层还原）

- **背景**：原始记录里样品编号 `YFJA001JCS26` 与 `10019-01` 本是同一个编号，因表格列宽折行被拆成两行，抽取按「视觉行」还原后变成两个片段，模型据此判「内容不连续」——属**抽取伪影**而非记录缺陷。
- **判定口径（当前生效）**：凡内容被拆分（折行 T1 / 跨页续表 T2 / 段落跨页 T3 / 分栏 T4），**先还原、后判定**；能唯一还原为完整值的视为正常，**不出条目、不计入审核结果，只写日志**；仅无法唯一还原（跨文件 T5、多候选、拼接后形态非法）才判「内容不连续」。外部裁决（LIMS/委托单编号清单）当前未接入，仅用内部三重校验（形态合法 + 内部唯一一致 + 无冲突）。
- **P2 抽取层还原**（`src/graphs/nodes/_continuity_restore.py`）：`restore_text(text, channel)` 统一入口，按通道开关 `CONTINUITY_RESTORE_PDF` / `CONTINUITY_RESTORE_DOCX` / `CONTINUITY_RESTORE_INLINE`（默认开启，置 `0` 即回滚到旧行为）；熔断 `MAX_RESTORE_POINTS=30`（单文件超阈值判定版面异常，整体放弃并告警）；`evidenceLevel` 取 `medium`（形态+唯一）/`weak`（仅形态），位点清单以 `breakType/fragments/restoredValue/pageRange/source/evidenceLevel` 结构返回。
  - **T1 折行**：跨行——前一行尾部编号片段以数字结尾（排标准号 `JGJ/T`、`GB/T` 前缀）、后一行是纯编号片段、中间仅空行/页噪声、拼接后形态合法；**歧义保护**：若续行后紧跟另一个可接片段则放弃。DOCX 行内形态（单元格多段被空格拆开）由 `_restore_inline_split` 处理，同样要求前段以数字结尾，避免把「JGJ/T 23-2011」误拼成一体。
  - **T2 跨页续表**：按 `【第N页】` 切块，取前页最后一个非噪声数据行与后页第一个非噪声数据行，剔除页眉页脚/页码/`续表（续）接上页` 后再拼；后页首行含 `|`（表格多列）或多候选一律放弃；中文段落（T3）不在本轮范围。
  - **接入点**：`_input_extract_helper.extract_file_text(ctx, file_obj, restore_points=None)` 新增可选收集参数——PDF 分支在 `_extract_pdf_text_with_pages` + `_supplement_low_content_pages` 之后调用；DOCX/其他文本分支在 `_paginate_by_footer` 之后调用。`origin_input_extract_node` 传入列表并把位点写入 `OriginRecordText.restorePoints`（结构见 `state.BreakRestorePoint`，**内部追溯用，不对外输出**）。报告侧共用同一函数，同样受益。
- **P1 审核层兜底守卫**（`src/graphs/nodes/_continuity_restore_guard.py`）：`drop_restorable_continuity_items(items, text)` 在 `origin_format_audit_node._audit_single` 的 `drop_absent_blank_items` 之后调用——对 type/字段含「内容不连续」的条目，从 summary 抽取编号形态片段，回原文校验「同列相邻（跨页只隔页标记/页噪声）+ 拼接顺序唯一 + 拼接后形态合法」，命中即剔除该条（静默，写日志 `内容不连续守卫：剔除…`）；不命中保留。**禁止仅凭「两段都在原文」就剔除**。
- **P1 提示词**：`config/origin_format_audit_llm_cfg.json` 新增「# 前置处理：断点还原」整段（含正反例）与存在性判定第 5 态 `wrapped（折行/跨页续行）`，并明确「内容不连续」仅用于无法唯一还原的真断号；`config/format_audit_llm_cfg.json` 在 S5 连续性与自查项补入「表格列宽折行/跨页拆分先还原后判定，不得判内容不连续」。汇总侧 `summary_audit_node` 为纯规则节点、无提示词，无需改动。
- **端到端验证**：`assets/mock/原始记录_折行编号.docx`（把样品编号拆成 `YFJA001JCS26` + `10019-01` 两段）跑 `test_run`，日志实测 `断点还原：type=T1 fragments=['YFJA001JCS26','10019-01'] restored=YFJA001JCS2610019-01 source=docx`，`originContextAudit` 不再出现「内容不连续」条目；同文档内「JGJ/T 23-2011」未被误拼（收紧规则生效）。工作流整体跑通，其余审核项结论与改造前一致。


### 2026-11 改造（续）：P3 段落跨页/双栏/OCR 严格模式 + P4 灰度差异审计

- **T3 段落跨页断裂**（`_continuity_restore.restore_paragraph_continuation`）：上页末内容行含中文、长度 10~120、**不以句末标点结尾**、不含冒号/表格分隔符；下页首个内容行不以冒号结尾、非新章节（`第X章/一、/1./表N/附图/附件/备注/合计/本页以下空白`）、非表格多列行；下页若紧随另一条中文段落则判**歧义放弃**；仅拼一处、上限 200 字符。开关 `CONTINUITY_RESTORE_PARAGRAPH`。
- **T4 双栏版面重排**（`_continuity_restore.reflow_two_column_blocks` + `_input_extract_helper._extract_pdf_text_with_pages`）：用 pymupdf `get_text("blocks")` 取文本块坐标，满足「文本块 ≥8、左右各 ≥3 块、左右不水平交叠、跨栏块 ≤1」才判定为双栏，按「左栏（含通栏块按 y 合并）→ 右栏」重排，作为 `pymupdf-column` 候选参与既有择优（孤标签行最少的通道胜出）。**表格页/单栏页返回 None，不改动原抽取结果**。开关 `CONTINUITY_RESTORE_COLUMN`。
- **OCR 严格模式**：扫描件走 `restore_text(text, "ocr", strict=True)`——关闭行内拼接、只保留还原值长度 ≥10 的位点，降低 OCR 噪声误拼；接入 `_extract_scanned_pdf_text` 结果与 `_fetch_doc`/`_ocr_image` 兜底结果两处。开关 `CONTINUITY_RESTORE_OCR`。
- **P4 灰度差异审计**（`src/tools/continuity_diff_audit.py`）：对目录内 PDF/DOCX 分别以「开关全关（旧行为）」与「开关全开（新行为）」抽取文本，做 unified diff，输出每个文件的还原点数、差异行、未解释差异行与判定（`断点差异（通过）` / `需人工复核`）；续行合并后原位置保留的空行差异不计入需复核。用法：`PYTHONPATH=src:. python3 -m tools.continuity_diff_audit --dir assets/mock --out /tmp/continuity_diff_audit.json`。
- **P3/P4 验证结果**：新增 `src/tests/test_continuity_restore_p3.py`（9 例：T3 还原/不误拼/新章节不拼/开关关闭、T4 双栏重排含通栏块/单栏返回 None/页码行不误判、OCR 严格模式与开关）全通过；全量 `pytest src/tests` **735 项通过**；差异审计跑 `assets/mock` **19 份样本，仅 `原始记录_折行编号.docx` 触发 1 个还原点，差异为 `-YFJA001JCS26 / -10019-01 → +YFJA001JCS2610019-01`，判定「断点差异（通过）」，需人工复核 0**；端到端 `test_run` 复跑，`originContextAudit` 仍无「内容不连续」，其余结论与改造前一致。
- **灰度开关汇总**：`CONTINUITY_RESTORE_PDF` / `_DOCX` / `_INLINE` / `_OCR` / `_PARAGRAPH` / `_COLUMN`，均运行时读取，置 `0` 即关闭对应能力，无需回退代码；单文件还原点数超 `MAX_RESTORE_POINTS=30` 时整体放弃并告警（熔断）。

### 2026-11 修复：编码规则审核「长度误判」（20 位被数成 18 位）

- **现象**：任务编号/样品编号 `RFJA001JCS2610019-01`、`YFJA001JCS2610019-01` 被判「长度应为19位，实际18位」→ 不通过。逐字符实测两者均为 **20 位**，且与规则「特殊情况说明」给出的扩位示例（`RGLA303Q042611187-01`，20 位）完全同构，**属合法编号，原判定为误判**。根因三条：①长度交给大模型逐字符"目测"，计数幻觉；②规则正文的「共19位」只是基准位数，"委托流水满4位后扩为5位→20位 / TY→21位"等例外未被采纳；③旧检索词只传领域名称，知识库仅命中《XX编码规则》目录页（8 字符标题），规则正文与例外条款根本没进提示词。
- **修复1｜规则召回**（`nodes/coding_rule_fetch_node.py`）：改为**四类编号分别检索**——先 `"{领域} {类型} 编码规则"` 取领域专用规则，仅命中标题级（<30 字符或不含"位"）时回落 `"{类型} 编码规则"` 取通用规则；输出按 `【报告编号】【委托编号】【任务编号】【样品编号】` 分段拼接，并清理 Markdown 表格行之间的空行（知识库分块会把表格切散）。实测公路/水运工程四类全部命中，文本 1927 字符（原 8 字符）。`codingRuleStatus` 增加 `matched_types` / `text_length`。
- **修复2｜长度确定性校验**（新增 `nodes/_code_length.py`）：从对应类型的规则段落解析「合法位数集合」= `共X位` 基准 ∪ 声明变体（`X位完整示例`/`特殊情况下会有X位`/`可能有X位`/`位数则是X位`）∪ 全部示例值长度；位数口径 = **含分隔符的总字符数**。实测解析结果：任务/样品 `19/20/21`、委托 `14/15/16`、报告（公路）`12/13/14/15`、报告（通用机构+工地）`16/17/18/20/21/22`。命中 → 长度合规；未命中 → 直接产出不通过明细且该编号不送大模型；解析不出 → `unknown`，不判长度（保持原有行为，避免新增误报）。规则文本无 `【类型】` 分段（知识库兜底通道）时同样不判长度。
- **修复3｜纠正大模型长度结论**（`nodes/coding_audit_node.py`）：新增 `_collect_numbers`（拿到「类型-值」列表，替代纯文本拼接）与 `_override_length_claims`——凡长度已由代码确认合法的编号，若大模型仍以「长度/位数」为由判不通过，纠正为通过并改用确定性说明；**段位类不通过结论保持不变**。空白三态判定优先级仍在长度校验之前。
- **修复4｜提示词**（`config/coding_audit_llm_cfg.json`）：sp 新增「位数口径」「合法位数的取值方法（基准/例外/示例四路取并集）」「常见误判」三段，`判断规则1` 由「长度不一致直接判不通过」改为「实际位数 ∈ 合法位数集合即合规」，要求先按序号拆位再下结论、禁止套用示例位数，summary 模板改为并列全部合法位数（`长度应为 A/B/C 位，实际 N 位`）。
- **验证**：新增 `src/tests/test_code_length.py`（13 例，用知识库真实规则文本作 fixture，覆盖解析/判定/纠正三组，含本次误判的两个编号断言通过）；全量 `pytest src/tests` **751 项通过**；提示词快照已按 `UPDATE_PROMPT_SNAPSHOTS=1` 刷新。
- **遗留**：①知识库「原始记录编号」规则仍为空（实测 0 字符），该类只能"不审"；②委托编号规则已由旧 `18位 WTYA001-JGX-260001` 改为新 `14位 WGLA001Q266576`（结构变更，非位数微调），**历史报告的委托编号在新规则下会被判不通过**，是否按生效日期做规则版本化待业务确认；③通用/领域两套规则并存（如报告编号公路 12 位体系 vs 通用 17/21 位体系），判定结果取决于 `lyName` 检索命中的规则版本，换领域需复测解析结果。

### 2026-11 补充修复：编码规则按「领域分册」判定 + 原始记录编号不审核

- **业务口径确认**（赵丽）：编码规则**按领域分册**，不是版本差异——委托编号 `WTYA001-JGX-260001`（18位）属"水利、铁路、机场、智能领域"分册，`WGLA001Q266576`（14位）属"公路工程"分册，必须按 `lyName` 命中对应分册后再判定；`原始记录编号` 不参与编码规则审核。
- **领域分册检索**（`nodes/coding_rule_fetch_node.py`）：新增 `DOMAIN_QUERY_ALIAS` / `_domain_query_token`——公路工程→"公路"、水运工程→"水运"、水利/铁路/机场/智能→"水利、铁路、机场、智能领域"，避免直接用领域全称检索时命中邻域分册；新增 `_mentions_type` 校验召回正文是否真在讲该编号类型（实测检索"任务编号"会召回样品编号规则），不匹配则跳过该类型，杜绝"拿24位样品规则判任务编号"。
- **领域代码一致性校验**（`nodes/_code_length.py`）：新增 `extract_rule_domains`（取段位表「第2-3位 固定 领域代码」列）、`extract_value_domain`（取编号第2-3位字母）、`domain_mismatch`；`check_length` 改为：领域代码一致→正常判定；不一致→**长度命中直接放行（只放行不否决）**，长度不命中则不判长度交大模型看段位。避免用公路（14位）规则去否决水利（18位）编号。
- **纯长度否决兜底**（`nodes/coding_audit_node.py`）：新增 `_is_length_only_reason`（排除含固定字符/段位的结构性理由）与 `_STRUCTURE_HINT_WORDS`；大模型**仅以长度/位数**为由的不通过，若该编号长度无确定性依据（跨分册或规则缺失），不采纳否决，改为通过并提示人工复核；长度已由代码确认的通过项，summary 统一改用确定性说明（避免大模型写出"实际位数12位"这类错误计数）。
- **原始记录编号移出审核范围**：`_NUMBER_KEY_MAP` 删除 `("原始记录编号","originNo")`，该字段不再产生明细、不再做三态空白判定；sp 中对应条目改为"不参与编码规则审核，禁止输出该类型明细"。
- **提示词**（`config/coding_audit_llm_cfg.json`）：新增「领域分册与领域代码」章节——编号第2-3位为两个字母时才比领域代码；第2-3位含数字（如 `BG20230710001` 的 `G2`）视为不采用领域代码体系，禁止以"领域代码/固定字符不符"否决，只核长度；编号形态与分册体系明显不同时长度合规即通过。
- **验证**：`src/tests/test_code_length.py` 扩到 24 例（领域映射、跨分册只放行不否决、纯长度否决降级、通过项 summary 统一、原始记录编号不在待审清单）；全量 `pytest src/tests` **762 项通过**；`test_run`（公路工程）实测：报告编号 `BG20230710001` 通过（13位/合法12-15）、委托编号 `WT20230701-001` 通过（14位/合法14-16）、样品编号 `YFJA001JCS2610019-01` **通过（20位/合法19-21）**，且原始记录编号不再出现在审核表中。
- **遗留**：跨分册命中时仅"放行不否决"，规则分册缺失的领域（如 `FJ` 领域代码的编号）长度结论由人工复核兜底；如需严格判定，需把对应领域分册补录进知识库。

### 2026-11 增强：编号审核从"只核长度"扩展为"段位表逐行核对"

- **需求**：编号审核不能只比长度，还必须按规则表的 `| 段位 | 长度 | 类型 | 固定值 | 含义 |` 逐行核对——固定值是否匹配、数字位是否真的是数字、分隔符是否缺失。
- **新增 `nodes/_code_structure.py`**：
  - `parse_segments(section)`：解析 Markdown 段位表为 `Segment`（起止位 start/end、长度 length、类型 kind=固定/可变/数字、固定值集合 fixed_values——支持 `S/X` 这类多选写法、"可变"段的 `-` 视为无固定值、含义 label）。
  - `check_segments(segments, value, ignore_domain)`：**双对齐**核对（左对齐=按名义位次；右对齐=按 `len(value)-名义总长` 平移），因此"委托流水 4 位占满扩成 5 位"这类扩位编号仍能正确对上分隔符与流水号段；`ignore_domain=True` 时跳过领域代码段（跨分册场景）。返回 `PASS/FAIL/UNKNOWN` + 可读明细（如"第2-3位应为固定值「GL」，实际为「XL」"）。
  - `segments_by_type(text)`：按 `【编号类型】` 分段解析出各类型的段位表。
- **接入审核节点**（`nodes/coding_audit_node.py`）：编号判定顺序改为 **长度 → 段位结构 → 大模型**：
  - 长度不符 → 直接用长度结论判不通过；
  - 段位不符（固定值/数字位/分隔符）→ 直接用段位明细判不通过，不再浪费大模型调用；
  - 长度与段位都通过 → 直接判通过，summary 写"长度与段位固定值均符合编码规则（N位，合法位数 …；第1位=Y、第17位=-）"；
  - 仅当其一时无法判定（规则缺表、跨分册、编号非领域代码体系）→ 交大模型，并保留原有"纯长度否决降级/通过项 summary 统一"兜底。
  - **体系不符保护**：编号第2-3位非字母（如 `BG20230710001`、`WT20230701-001` 这类旧式纯流水号）时不做段位核对，只核长度，避免用字母领域代码规则去否决历史编号。
- **验证**：`src/tests/test_code_length.py` 扩到 32 例（段位表解析、扩位 20 位双对齐通过与长度对齐、领域代码固定值不符、分隔符被替换、数字位出现字母、非领域代码体系跳过、跨分册跳过领域段）；全量 `pytest src/tests` **770 项通过**；`test_run`（公路工程）实测：样品编号 `YFJA001JCS2610019-01` → 通过，summary「长度与段位固定值均符合编码规则（20位，合法位数 19/20/21 位；第1位=Y、第17位=-）」；报告编号 `BG20230710001`、委托编号 `WT20230701-001` 属非领域代码体系，仅核长度亦通过。

## 变更记录：仪器有效性审核「reviewContent 名称」改为报告侧优先（2026-01）

- **背景**：`lims_fetch_instrument` 组装 `details[].reviewContent` 时名称只取 LIMS 台账 `equipmentName`；报告侧 `rpt_instrument_assemble` 只送 `equipment[].no` 给 LIMS，名称在组装阶段被丢弃。导致 LIMS 台账未返回某编号时，该行只剩编号（如 `ZJDC-3738`），与「结论空/有效期 `-`/说明 LIMS 台账未提供检定状态」同时出现，容易被误读为"审核通过"。
- **方案 A 落地**：
  1. `GlobalState` / `RptInstrumentAssembleOutput` / `LimsFetchInstrumentInput` 新增 **`equipmentList: List[Dict[str,str]]`**（每项 `{name,no}`，按编号去重保序、仅含有编号项），`equipmentCodes` 保持原语义不变（仍是 LIMS 请求体入参）。
  2. `rpt_instrument_assemble` 用 `to_equipment_list(merged_equipment)` 输出 `equipmentList`，日志补打编号→名称。
  3. `lims_fetch_instrument` 新增 `_report_name_map`（编号→报告名称，占位符 `-`/`无`/`未提供`/`null` 等视为空）、`_ledger_name_note`、`_name_core`、`_code_in_name`、`_code_key`、`_plain`；`_detail_row()` 名称取 **报告侧优先、台账兜底**，`LIMS 未命中` 分支也用报告名称拼「名称（编号）」；`_review_content()` 名称已含编号时不重复拼接；`_detail_summary()` 新增 `ledger_note` 参数。
  4. **说明列提示**：仅当「编号命中同一台账记录 + 台账名称非空 + 两侧名称主体不一致」时，`summary` 末尾追加 `；台账名称：XXX`（报告侧无名称 / 台账未命中 / 名称主体一致时不追加）。
  5. **不做**：名称截断、型号剥离、大小写改写（原样展示）；仅保留 `strip_dangling_brackets` 裁首尾孤立括号。
  6. `equipmentList` 为空（历史数据/直接调用）时完全退化为旧行为（仅用台账名称），向后兼容。
- **不改动**：`subStatus`（有效/无效/空串）、`validityDate`、`status`（任一无效即不通过、空结论不计入不通过）、明细条数与顺序（仍以报告编号清单为主键，之后追加 LIMS 多返回设备）。
- **验证**：新增 `src/tests/test_instrument_name_priority.py`（7 例：equipmentList 产出、报告名称优先+台账名称提示、名称主体一致不提示、LIMS 未命中仍显示名称、占位符兜底、equipmentList 为空退化为旧行为、LIMS 多返回设备追加行）；全量 `pytest src/tests` **789 项通过**。

## 变更记录：图片 OCR 改为「下载 → data URI」送模型（2026-11）

- **问题**：委托单为 PNG（LIMS OSS 临时签名 URL）时，`_ocr_image` 把 URL 直传多模态模型；SDK `LLMClient.invoke` 在送模型前对 `image_url` 执行 `validate_url`（默认 HEAD 预检），而 OSS 签名 URL 按 GET 签名，HEAD 返回 403；`_head_check` 仅在 405 时降级 `GET+Range`，403 直接抛 `URL is not reachable`（日志为 `[VALIDATION_ERROR] URL is not reachable: HTTP 403`），导致 `entrustTexts` 为空 → `InvalidEntrust={"status":"2","message":"委托单无效"}`。签名生成到实际调用仅差数秒，**不是 URL 过期**。
- **方案**：`_input_extract_helper._ocr_image` 增加预处理——非 data URI 的图片先 `_download_image_bytes`（`requests` GET，超时 30s、单图上限 20MB）→ `_image_bytes_to_data_uri`（EXIF 转正、透明底铺白、宽度 1000/800/600 + JPEG 质量 85/75/65 阶梯压缩，data URI 上限 4,000,000 字符）→ 送模型；SDK 对 data URI 直接放行、不做可达性校验。下载/转码失败时回退 URL 直传（保持旧行为）。
- **覆盖范围**：报告/原始记录/委托单所有走 `_ocr_image` 的图片 OCR（含 `_ocr_images` 多图；扫描 PDF 拆页本来就用本地 base64；`ask_slot_inner_by_image` 也是本地渲染 base64）。
- **验证**：新增 `src/tests/test_image_ocr_data_uri.py`（4 例：压缩转码、正常走 data URI、下载失败回退 URL、data URI 透传不重复下载）；`pytest src/tests/test_image_ocr_data_uri.py test_entrust_nodes.py test_report_parts.py test_graph_contract.py` 全通过；pyright 单文件 0 error；本地 HTTP 服务实测大模型返回真实 OCR 文本，日志出现「已下载并转为 data URI…跳过 URL 可达性预检」。

## 变更记录：原始记录仪器一致性审核改为「以原始记录为主侧、逐份独立」比对（2026-11）

- **问题**：旧逻辑 `_diff_rows(org, rpt)` 以「**报告全集**」为基准去对「**该份文件子集**」，多份原始记录文件场景下，一份记录通常只登记当次试验用的 2 台仪器，报告却是全报告汇总的 10 台 → 每份文件必然产生大量「报告登记了仪器「X」，该份原始记录中未登记该仪器」的误报，整项被判不通过（线上 BGLQ04260325 即此现象）。
- **口径（业务已确认）**：① 以**该份原始记录文件**抽到的仪器设备为主侧，逐台到报告中查找，**报告中不存在或名称有差别即不一致**；② **只做文件内去重，不跨文件去重**，逐份独立出结论、互不参考、互不补全；③ **报告有而原始记录没有的仪器不审核、不列出**（单份与全局均不出现该类内容）；④ 原始记录侧完全没有仪器时该份**判通过**。
- **实现**：`rpt_instrument_audit_node._diff_rows` → `_audit_rows(org_dev, rpt_dev, alias_map)`（记录侧驱动，报告侧建 `by_code`/`by_name` **只读**索引，不再拼接报告侧独有键）；新增 `_dedupe_in_file()`（文件内按「编号优先、无编号退回名称」去重，同编号多名称合并为 1 台并记录别名，比对时任一名称命中即视为名称一致）；`_device_key_of()`/`_report_index()`/`_name_hits()` 辅助；`_one_side_details()` 删除，记录侧为空统一走 `_exec_details(_empty_summary())` 且 `subStatus=一致/通过`（按 `fileData.fieldState["equipment"]` 区分三种说明）；`valid=False` 的文件直接跳过不产明细；`_compare_details()` 无差异时汇总一条以记录侧为主语的 `subStatus=一致` 明细（`rptReviewValue`=记录侧清单，两侧同值）。
- **去掉大模型**：该节点改为纯确定性比对（原 `summary` 由模型补充、易写出"报告多出 N 台"的口径噪音），`graph.py` 节点注册去掉 `metadata={"type":"agent","llm_cfg":...}`，`config/rpt_instrument_audit_llm_cfg.json` 保留但不再被引用。
- **契约不变**：`originDevAudit` 仍为 fileItem 分组 JSON（label/status/fileItem[{fileIndex,fileName,itemStatus,details[{index,rptReviewValue,originReviewValue,subStatus,summary}]}]），`subStatus` 仍只有 一致/不一致，`status`/`itemStatus` 仍只有 通过/不通过，**未新增任何输出字段**（无 `crossFile`/`reportOnly` 等）。
- **单测**：`test_missing_data_pending.py::test_rpt_instrument_audit_details_contract` 改为「记录侧 1 台 + 同编号名称不同 → 1 条不一致、报告多出的 YQ-0035 不出现」；`test_rpt_instrument_audit_brackets.py` 改用 `_audit_rows`；新增 `src/tests/test_rpt_instrument_audit_record_driven.py`（13 例：报告多出被忽略、记录为空通过/原文有栏未抽到提示复核、两侧均空一致、记录有报告无不一致、同编号名称不同不一致、记录无编号按名称、文件内去重、跨文件不去重、逐份独立、无效文件跳过、报告侧缺名称只核编号）。
- **验证**：`pytest src/tests` **806 项全通过**。

## 变更记录：资质范围审核 `reviewContent` 三段来源调整（2026-01）

- **背景**：`reviewContent` 原为「印章映射领域/资质记录检测项目/三源合并检测参数」，与业务想要的「开始节点入参 + 报告检测参数」口径不一致，且参数会把原始记录/委托单的项目名一起带进来。
- **业务确认口径**：① 领域名称**只改展示**，不改判定维度；② 检测参数需去重，领域名称与检测项目**允许重复**；③ 报告侧抽不到参数时**不使用** `archivesName` 等检测项目类字段兜底。（第③条已被后续「检测参数三级兜底」变更覆盖，见文末最新变更记录）
- **实现**：
  1. `QualificationAuditInput` 新增 `testName`（`lyName` 原有复用），`QualificationAuditOutput.rptQualificationAudit` 描述同步。
  2. `qualification_audit_node` 节点入口统一算 `display_domain`（`lyName` or「未知领域」）、`display_item`（`testName` or「未提供检测名称」），`_detail_from_check` / `_blocked_details` / `_build_output` 三处拼装点改用它俩；内部 `check["领域名称"]`/`check["检测项目"]` 保留原逻辑，仅用于判定与 `summary` 留痕。
  3. 新增 `_collect_report_params(report_data)` 取代原 `_collect_params` 的参数来源：仅 `reportData`，键为 `paramName`/`param_name`/`testParams`/`params`/`checkItems`/`检测参数`（**移除 `检测项目`**），切分规则沿用 `_PARAM_SPLIT_PATTERN`，去重为「原文精确 + `norm()` 归一化」两级并保留首次出现的原文，列表为空即走 blocker（文案改为「报告未抽取到检测参数…」）。
  4. 行维度不变（仍 `for 内部领域: for 参数`），**不做 `reviewContent` 聚合**，因此多领域场景下同一参数的 `reviewContent` 会出现重复（预期）。
- **不改动**：印章组合判定（R1/R2/R3a/R3b/M27）、资质检索领域（`qualification_search_v1` 入参 `domain`）、超资质/有效期/标准一致性判定、`subStatus` 只有 通过/不通过、`reviewValue` 仍取 LIMS 报告印章、`graph.py` 边结构（`lyName`/`testName` 已在 `GlobalState`，同名自动合并）。
- **验证**：`test_run` 全链路通过，输出 `公路工程/混凝土抗压强度/检测参数未抽取`（LIMS 无印章数据 → blocker 分支）；节点级校验覆盖「参数 `抗压强度、抗压 强度 / 抗折强度` → 去重为 2 条」「仅 `archivesName` → 不兜底」「`testName` 为空 → 未提供检测名称」。

## 变更记录：跨行错配治理（表格相邻行取值被误判「字段不一致」）

- **背景**：水泥报告中「细度 45μm筛筛余量 ≥5.0」与相邻行「安定性 沸煮法 ≤5.0」是两个不同检测项目的单元格，文本层压平后紧邻出现，`rpt_context_audit` 模型把两个 `5.0` 当成同一字段的两处取值，输出「细度技术要求同时列≥5.0和≤5.0，无对应等级说明，表述矛盾」→ 归并后落到「字段不一致」行，属跨行误报。
- **实现（P0 提示词）**：
  1. `config/context_audit_llm_cfg.json` sp 新增 `R6 表格行边界`（不同行/不同检测项目取值不得互比；数值相同仅比较符不同一律不判不一致）、`R7 证据门槛`（必须给出字段名 + 两处所属行/检测项目标签 + 两处原文，缺行归属不输出）；summary 规则改为「位置（页/行/检测项目）+ 两处原文」，并新增自检项「是否把表格相邻两行单元格值当成同一字段」。
  2. `config/chunk_scan_llm_cfg.json` sp 的逻辑一致性规则同步补表格行豁免与证据要求（分片模式产出的 `scope=context` 结论同样受约束）。
- **实现（P1 确定性后置校验）**：新增 `nodes/_row_binding_guard.py`（`drop_cross_row_binding_items`），在 `context_audit_node` 其它降级/剔除逻辑之后接入：条目文本中若同一数值同时以「不小于 / 不大于」两种符号出现（如 ≥5.0 与 ≤5.0），即判定「取值本身相同、非取值不一致」并剔除，同时在原文定位两处行标签写日志取证；数值不同、编号/名称/日期类条目不拦截（避免误杀真实不一致）。
- **实现（P2 输入侧）**：`_anchor_helper.value_occurrence_excerpt` 的取值窗口改为**按整行对齐**（向前回退行首、向后延伸到行尾，单行 >600 字符时保持原窗口），片段头部加 `[行 N-M]` 行号前缀与「不同行取值不得视为同一字段」说明，使模型能同时看到标签与值。
- **不改动**：2 类审核项归并口径（`编号不一致`/`字段不一致`）、`status/subStatus` 二值、仪器名称—编号确定性核查、format_audit / summary 聚合逻辑。
- **验证**：节点级用例覆盖「细度 ≥5.0 vs 安定性 ≤5.0 → 剔除」「报告编号两位不同 → 保留」「42.5 vs 42.0 → 保留」；`test_run` 全链路通过。


## 变更记录：P3 结构侧治理（表格行记录 / 分片不切断表格 / 页码口径）

- **背景**：P0/P1/P2 已能拦住本次误报，但根因（文本层没有行列结构）仍靠提示词约束模型自觉。P3 把「表格行」作为一等输入交给审核，并把分片切点、页码口径一并统一。
- **实现（P3-1 表格行记录）**：
  1. 新增 `nodes/_table_row_helper.py`：`render_table_rows(tables)` 把网格表格（`page/headers/rows`）渲染成「一行一条」的 `[页N 行M] 列名=值 | 列名=值 …` 记录（行数 120、单格 40 字、整块 6000 字符上限）；`printed_page_map` / `normalize_pages_to_printed` 做物理页→印刷页换算；`attach_table_rows` 按分片 `page_start/page_end` 把行记录挂到分片。
  2. `input_extract_node` 输出 `reportTableRows`（随 `GlobalState` 传播）；`doc_slice_node` 调用 `attach_table_rows` 写进分片缓存；`loop_graph._model_text` 在分片正文后追加「本分片表格行记录（判定字段归属以本块为准）」块。
  3. `context_audit_node` 非分片模式下把行记录追加到审核输入；`config/context_audit_llm_cfg.json` sp 新增 `R8 表格行记录优先`（同一行内不同列的值不构成同一字段两处取值；该块缺失才回退正文）。
- **实现（P3-2 分片不切断表格）**：`_doc_slice_helper` 新增 `_is_table_row`（`a | b | c` 或多空格分列判定）；`_split_by_chars` 遇相邻表格行时不按目标字符数切分（继续累积到表格结束或逼近硬上限），必须切开时把表头行带到下一片开头；`CHUNK_SCHEMA` 3 → 4，旧分片缓存自动失效重建。
- **实现（P3-3 页码口径）**：`context_audit_node` 按 `reportPartsStatus.parts` 页偏移把条目「第N页」（PDF 物理全局页）归一为报告印刷页码；sp 新增 `R9 页码口径`（引用页脚印刷页，无法确定则只写行/检测项目，禁止臆造）。
- **附带修正**：`input_extract_node` 三处 `merged.get(...)` 的 `isinstance` 收窄改为先落本地变量（消除 pyright `Any | dict | None` 赋值告警，行为不变）。
- **不改动**：13 类固定审核项的归并与铺行、`status/subStatus` 二值、LIMS/印章判定、`graph.py` 边结构（新字段全部走 `GlobalState` 同名合并）。
- **验证**：行记录渲染（`[页1 行1] 序号=2 | 检测项目=细度 | 技术要求=≥5.0 …`）、页映射（物理4→印刷2）、分片保护（切片首行不再是表格行）均通过节点级用例；`test_run` 用 `assets/mock/cement_report_table.pdf` 跑通，日志确认「表格结构化：网格字段 8 个（来源=pdf/docx-grid）」「表格行记录已按页码挂载到分片: 页数=1」，`字段不一致` 输出「未发现」；无表格的 `test_report.pdf` 回归同样通过。

## 变更记录：检测参数三级兜底（检测参数 → 检测内容 → 检测项目/鉴定项目，2026-01）

- **业务确认口径**：① 兜底值**照常参与超资质判定**（方案A，不做判定降级）；② 封面扩展抽取**检测内容**（不扩 `paramName`）；③ `检测内容` 从 `archivesName` 别名中**移除**，正文里真正标「检测内容」的 KV 行转投 `contentName`。
- **抽取层（把三层字段拆开，此前「检测内容」被并在 `archivesName` 里）**：
  1. `nodes/_field_assembler.py`：`FIELD_LABELS` 新增 `contentName`（检测内容/检验内容/测试内容/试验内容），`archivesName` 别名移除「检测内容」（保留 检测项目/检测项目名称/排查内容/鉴定项目/排查项目）。
  2. `config/structured_extract_llm_cfg.json`：SP 规则改为三层严格分层（paramName / contentName / archivesName 不得混用、同一段原文只能落入一层），输出模板与示例新增 `contentName`。
  3. `config/cover_extract_llm_cfg.json`：字段字典新增 `contentName 检测内容`，规则 9 改为三层不混用。
  4. `nodes/cover_extract_node.py`：`_COVER_FIELDS` 白名单新增 `contentName`（否则封面抽取结果会被过滤掉）。
  5. `nodes/structured_extract_node.py`：无需改动（未知键按步骤①原样透传）。
- **审核节点（三级兜底取值）**：
  1. 新增 `_dedupe_params()`（原文精确 + `norm()` 归一化两级去重，保留首次出现原文并保序）与 `_collect_param_candidates(report_data, cover_data) -> (params, level)`；删除 `_collect_report_params`。
  2. 取值链：L1 `_PARAM_KEYS` → L2 `_CONTENT_PARAM_KEYS` → L3 `_ITEM_PARAM_KEYS`，逐级取第一个非空，**不跨级合并**；同级内正文 `reportData` 与封面 `coverData` 合并后去重。
  3. 三级皆空 → 沿用 blocker 分支（文案改为「报告未抽取到检测参数，检测内容与检测项目/鉴定项目亦未抽取到…」），占位 `检测参数未抽取`。
  4. 命中 L2/L3 时 `logger.info` 记录兜底层级，完成日志追加 `参数来源={level}`，便于追溯分级命中率。
  5. `_item_hint()` 仍用 `archivesName`/`检测项目` 供内部「检测项目」字段留痕，与展示段无关（保持不变）。
- **展示与判定**：`reviewContent` 仍为 `入参lyName/入参testName/参数`；兜底值直接进入 `_match_param` 与资质记录比对，可能产出「不通过（超资质）」，属确认后的预期行为；领域名称与检测项目仍允许跨行重复，参数去重。
- **单测**：`UPDATE_PROMPT_SNAPSHOTS=1 pytest src/tests/test_prompt_configs.py` 刷新提示词快照（两份 SP 变更）；`pytest src/tests` **816 项全通过**。
- **节点级校验**：L1 `paramName="抗压强度、抗压 强度"` → 去重后 1 条；L2 `contentName="抗压强度/外观质量"` → 2 条（外观质量判不通过，验证方案A）；L3 正文 `archivesName=["抗压强度","坍落度"]` + 封面 `archivesName="抗压强度"` → 合并去重 2 条；封面 `contentName` 单独可兜底；三级全空 → `检测参数未抽取` 占位。
- **验证**：`test_run` 全链路通过。

## 变更记录：仪器设备（equipment）抽取链路补强（BTL-SDX002-260048 漏抽，2026-11）

- **问题现象**：报告「五、探测设备 / 表5-1 仪器设备投入一览表」的地质雷达（ZDJC-2957）、地质罗盘（ZDJC-F064）、地质锤（无编号）未进入 `reportData.equipment`，下游 LIMS 入参 `equipmentCodes=[]`。生产日志定位：`表格结构化：网格字段 0 个（来源=none）` + `候选表 385 字符`（无 `[equipment]` 行）+ `原文 14116 → 片段 6458`，即「网格候选」和「锚点片段」两条通道同时失手。
- **实现 1（表格网格回退）**：`_layout_extract_helper._fields_from_pdf_grid` 改为**逐页**先跑 `find_tables(strategy="lines")`，该页无有效网格时回退 `strategy="text"`；新增 `_iter_page_grids(page, strategy)` 与 `_usable_text_grid(rows)`（≥2 行、≥2 列，且首行表头命中 `_TEXT_TABLE_LABEL_HINTS` 中的标签词才采纳），避免无框线 PDF 整篇 `tables=[]`，同时抑制 text 策略把正文段落误判成表格。日志新增「表格识别策略：lines 命中 N 页，text 回退命中 M 页」。
- **实现 2（锚点扩页）**：`_anchor_helper` 新增锚点类别 `equipment_table`（`仪器设备投入一览表` / `探测设备` / `表N-M 仪器设备` / `唯一性编号`），命中后按 `line_pages` **整页扩窗**（当前页 + 紧邻且非新章节开头的下一页）；`instrument` 锚点补充 `(仪器|设备)(投入|配备|清单)` 与「唯一性编号」。片段预算裁剪改为**优先保留 `equipment_table` 页块**（先占 `anchor_chars*0.6`，其余锚点按页轮转分剩余预算），避免设备页被其他锚点挤掉。
- **实现 3（equipment 兜底与表格行入模）**：
  1. `_field_assembler._build_equipment_from_text()`：在「仪器设备/设备名称/唯一性编号」表头区域内，按「序号行 → 名称行 → … → 编号行」顺序还原仪器行，兼容单元格逐行（PDF 文本层）与 `a | b | c` 同行两种形态；无编号仪器（唯一性编号为 `/`、`—`、`无`）也产出候选（`no` 为空）；`build_candidates` 用 `_merge_equipment` 与网格结果按编号/名称去重合并（网格优先）。表头进入条件收紧为「仪器设备/设备名称/投入一览表」等明确信号，`唯一性编号` 单独成行时须前 4 行内有仪器/型号上下文（`_has_equipment_context`），避免把人员表的「唯一性编号」列当成仪器表。
  2. `_equipment_extract_helper.normalize_code` 把 `/`、`／`、`\\`、`—`、`无` 统一归一为空串（不再被当作仪器编号进入 LIMS 查询）。
  3. `StructuredExtractInput` 新增 `reportTableRows`；`structured_extract_node` 把 `render_table_rows(tables)` 的「一行一条」行记录作为 `tableRows` 传入提示词。
  4. `config/structured_extract_llm_cfg.json`：UP 新增【表格行记录】块（位于候选表与正文片段之间）；SP 明确「表格行记录中同一行的名称与唯一性编号视为已配对」「equipment 允许 no 为空、不得因无编号丢弃整条」，并在占位符规则中为 `equipment[].no` 开例外（`/`、`—`、`无` → `""`）。
  5. `apply_evidence` 对数组字段（`STRUCTURED_ARRAY_FIELDS`）的候选编号只做存在性校验、不参与字段回填，消除 `equipment 引用的 E5,E6,E7 不存在` 误告警。
- **测试**：新增 `src/tests/test_equipment_text_fallback.py`（单元格逐行 → 3 台仪器含无编号地质锤；1.4w 字中段表格 → 片段含 `ZDJC-2957`；`_usable_text_grid` 采纳/拒绝；`lines` 空 → `text` 回退调用；表头误配收口）。`pytest src/tests` **833 项全通过**；节点级实跑（真实提示词 + 真实模型）输出 `[{"name":"地质雷达","no":"ZDJC-2957"},{"name":"地质罗盘","no":"ZDJC-F064"},{"name":"地质锤","no":""}]`，`to_equipment_codes` 得 `["ZDJC-2957","ZDJC-F064"]`（地质锤按口径不进 LIMS）；`test_run`（`assets/mock/test_report.pdf`）全链路跑通，`InvalidRpt=正常`、报告侧审核正常产出，新增 `reportTableRows` 入参与模板变量未破坏编排。
- **未完成/限制**：BTL-SDX002-260048 原始 PDF 的签名下载链接已过期、库中 `report_text` 未留存，无法原样重放；改用「与截图完全一致的表格版式」做同构回归 + 真实模型节点级验证。建议下次生产跑该报告时复核对账。

### 无编号仪器进入「仪器有效性审核」明细（口径调整）
- **背景**：`to_equipment_list` 原口径「仅保留有编号项」，导致地质锤（唯一性编号 `/`）虽已进入 `reportData.equipment`，但 `equipmentList/equipmentCodes` 均无它，`rptDevAudit.details` 以编号为主键逐台出行，因此审核结果里始终看不到该仪器。
- **实现 1**：`_equipment_extract_helper.to_equipment_list` 改为「有编号项按编号去重保序 + 无编号项按名称去重后保留（`no=""`）」，并过滤占位符名称（`无/未提供/暂无/—` 等，`_is_placeholder_name`）；`to_equipment_codes` 仍只输出有编号项，LIMS 查询入参不受影响。
- **实现 2**：`lims_fetch_instrument_node` 新增 `_detail_row_no_code`，`_build_details/_build_payload` 增加 `equipment_items` 入参并按 `equipmentList` 顺序逐台出行：无编号项出一行 `reviewContent="名称（报告未提供唯一性编号）"`、`subStatus=""`、`summary="报告未提供唯一性编号，无法查询 LIMS 台账，建议人工核实"`；`_overall_status` 不把空结论计为不通过；`_log_summary` 追加「其中无编号仪器 N 台（未参与有效性判定）」。
- **实现 3**：`state.py` 中 `equipmentList` 三处字段描述、`rpt_instrument_assemble_node` 节点说明同步更新为「含无编号项（no 为空串）」。`summary_audit_node._parse_dev_audit` 只采集 `subStatus=无效` 的行，提示行不影响汇总结论。
- **测试**：`test_instrument_name_priority.py` 更新组装期望（`equipmentList` 含 `{"name":"无编号仪器","no":""}`），新增 `test_no_code_equipment_row_shown_without_affecting_status`（地质雷达/罗盘/地质锤 → 3 行明细、status=通过、地质锤行 subStatus 为空且 summary 含「无法查询 LIMS 台账」）。`pytest src/tests` **834 项全通过**。

## 变更记录：仪器清单「段落式顿号列表」漏抽 + 台账栏位名冒充仪器（BGLQ11260389，2026-02）

- **问题现象**：报告「1.4 主检仪器设备」把 18 台仪器写成顿号长段落（`电热鼓风恒温干燥箱(ZDJC-4579)、标准恒温水浴（ZDJC-4673）、…`，PDF 折行还会把名称切断），`reportData.equipment` 一台都没抽到；`rptDevAudit` 只产出两条明细 `厂名/产地`、`品种标、号/规格`（空编号），逐台命中 `_detail_row_no_code` → 全部「待确认·报告未提供唯一性编号」。
- **根因 1（段落形态无通道）**：该段既不是表格网格（`_build_equipment` 走不到），也不是「一行一台」；文本层兜底 `_build_equipment_from_text` 即便进入区域，也会被 `_is_section_end`（>40 字即长段落＝区域结束）整段判定为区域结束 → 一台不产出。
- **根因 2（标题口径）**：正则先验与区域起点锚点只认「主要仪器设备」，实际标题是「主**检**仪器设备」；`_anchor_helper` 的 `instrument` 规则要求「仪器+名称/编号/型号/规格」或「唯一性编号」，该标题同样不命中 → 报告第 8 页（中段）这段既不进候选表，也不进送模型的锚点片段。
- **根因 3（栏位名冒充）**：模型在片段/表格行里只看到台账栏位名，「厂名/产地」「品种标、号/规格」被当成仪器名输出；`_EQUIP_NON_NAME_CELLS` 只做精确匹配（只收录「产地/规格/型号」单词），`structured_extract_node` 的表头噪声清洗只覆盖 6 个标量字段、不含 `equipment` 数组，提示词又允许「无编号条目照样输出」→ 栏位名一路流到 LIMS 查询。
- **修复 1｜锚点口径**（`_field_assembler._EQUIP_TABLE_HEAD_RE`、`_equipment_extract_helper._ANCHOR`、`_anchor_helper._ANCHOR_RULES`）：统一改为「主(要|检)仪器设备」；`instrument` 规则补「仪器设备清单」；新增 `equipment_row` 锚点 `[（(]代码[)）]`，即便标题写法再变，只要正文出现「名称（ZDJC-xxxx）」形态就能把清单行捞进片段。
- **修复 2｜段落式清单解析**（`_field_assembler`）：新增 `_EQUIP_PAREN_PAIR_RE`（名称＋括号编号配对，允许字母数字前缀如 `20kN…`）、`_collect_equipment_paragraph()`（按空白行/新章节/新表标题切段，最多 4000 字，允许跨行折行）、`_is_equipment_paragraph_break()`；`_build_equipment_from_text` 在区域内的含编号行先走「括号配对整段拆台」，配对成功即跳过「长段落＝区域结束」判定。原始记录侧 `_equipment_extract_helper` 同步新增 `_PAREN_PAIR` 形态 3（全文配对兜底）+ 折行拼接（`中文\n中文` 去换行）+ 截断窗口末段丢弃 + `dedup_pairs` 取更长名称，保证两侧同一台仪器名称一致。
- **修复 3｜栏位名拦截**：`_field_assembler` 新增 `is_equipment_label()`（`_EQUIP_LABEL_TOKENS` + `_EQUIP_LABEL_SPLIT_RE`，按「/、，」拆词后**全是栏位词**才判噪声，真实仪器名不会被误杀），并接入 `_build_equipment` / `_build_equipment_from_text._append` / `_equipment_name_from_tokens`；`_equipment_extract_helper` 新增 `is_field_label()` 在 `merge_equipment` 里丢弃无编号栏位名（有编号时只保留编号）；`structured_extract_node._normalize_equipment` 对模型直读的 `equipment[].name` 再做一次清洗并 WARNING 留痕。
- **修复 4｜表头泛化匹配收口**：`_column_index` 新增 `allow_generic`，只有仪器名称列允许「仪器」这类泛化表头参与包含匹配，编号列/型号列禁止——避免只写「仪器」一列的表把名称同时当编号/型号，产出 `no==name` 的脏数据。
- **修复 5｜提示词**：`config/structured_extract_llm_cfg.json` 新增「# 仪器设备」块（段落式逐台拆开、折行按语义拼接、栏位名一律不输出、no 只取括号内或唯一性编号列）；`config/aux_structured_extract_llm_cfg.json` 定位区域补「主检仪器设备」，并新增 4.1/4.2 段落拆台与折行规则、栏位名禁令。
- **验证**：新增 `src/tests/test_equipment_paragraph_list.py`（18 台全量还原 / 折行名称拼接 / 栏位名拦截与真实名放行 / 裸「仪器」表头 / 标准三列表头不回归 / 中段段落进片段 / 报告侧与原始记录侧名称一致 / 合并去噪）；`pytest src/tests` **887 项通过**（55 项历史遗留失败，改动前后一致），提示词快照已刷新。真实 PDF 回归（reportlab 生成同版式报告 → pymupdf 文本层 → `build_candidates`）产出 18 台候选；`test_run` 全链路 `rptDevAudit` 明细由 2 条栏位名变为 18 台真实仪器（`电热鼓风恒温干燥箱（ZDJC-4579）` … `沥青混合料渗水系数测定仪（ZDJC-4536）`），因测试环境 LIMS 无台账数据，逐台结论为「LIMS 台账未提供检定状态」待确认（预期）。

## 变更记录：检测项目表抽取修复（BGLQ04260325-ZJ1 类报告参数抽不到，2026-01）

- **问题现象**：报告存在「检测项目：细度、标准稠度用水量、凝结时间、安定性、胶砂强度」，但资质范围审核展示「检测参数未抽取」。根因有两层：① 早期版本只读 `paramName`，该报告只有「检测项目」栏；② 抽取层会把检测项目表挤出片段，且只允许单值引用。
- **修复 1｜锚点补齐**（`nodes/_anchor_helper.py`）：`_ANCHOR_RULES` 新增 `detect_object` 锚点（检测/检验/试验/测试/鉴定/排查 + 项目/参数/内容 + 名称），保证长报告正文中段的检测对象表进入抽取片段（此前只有编号/样品/日期/标准/仪器/结论/签署 + KV 行锚点）。
- **修复 2｜孤标签多行承接**（`nodes/_field_assembler.py`）：新增 `_MULTILINE_VALUE_LABELS`（检测参数/检测内容/检测项目及别名的白名单）与 `_collect_multiline_value()`；「检测项目：」后逐行列举的参数会被合并成「细度、标准稠度用水量、…」单值，上限 `_MULTILINE_MAX_ITEMS=8` 条 / `MAX_VALUE_LEN=80` 字符，遇空白行、标签行、数字引导行即停止。
- **修复 3｜多值字段多候选引用**（`nodes/_field_assembler.py`）：新增 `MULTI_VALUE_FIELDS = {paramName, contentName, archivesName}`、`_MULTI_VALUE_LIMIT=10`、`_join_multi_values()`（原文顺序 + 归一化去重 + 「、」连接）；`apply_evidence()` 对这三个字段支持 `"archivesName":"E1,E2,E3"` 多条候选合并（跨字段引用仍拒绝），`build_candidates()` 与 `fill_from_candidates()` 同步放宽候选上限并对多值字段整体合并回补（此前只取第一条）。
- **修复 4｜提示词**（`config/structured_extract_llm_cfg.json`）：evidence 规则新增「检测对象三层字段按行/按单元格逐条排列时必须写全部候选编号（逗号连接）、值按原文顺序用「、」连接；其余字段仍只允许一个编号」。
- **校验**：
  - 「检测项目：」+ 5 行列举 → `archivesName` 合并为 1 条候选「细度、标准稠度用水量、凝结时间、安定性、胶砂强度」；
  - 5 行「检测项目  值」（双空格 KV）→ 5 条候选，evidence 多引用合并回同一字符串；
  - 锚点片段含「检测项目」行；
  - `pytest src/tests` **834 项全通过**（提示词快照已刷新），`test_run` 全链路通过。
- **剩余边界**：候选上限 10 条（检测项目超过 10 项会截断）；值内含竖线/超 80 字符仍会被拒；扫描件逐单元格线性化且无冒号/双空格的极端版式仍可能漏，需 S3 层表格解析兜底。

## 变更记录：检测项目按参数拆分 + 参数级资质比对（2026-01）

- **业务确认口径**：① 分隔符扩展「及 / 以及」（仅当两侧均为 ≥2 汉字时拆），「和 / 与」不拆（避免拆散「和易性」），`&` 按分隔符处理；② **不引入同义词表**；③ **反向包含不算命中**（报告「强度」不命中资质「抗压强度」）；④ 括号内容展示保留，匹配时同时尝试「完整文本」与「去括号主干」，任一命中即 IN。
- **报告侧拆分增强**（`nodes/qualification_audit_node.py`）：
  1. `_split_params()`：`list` 元素**递归拆分**（解决 `["细度、凝结时间"]` 漏拆）；字符串先按 `_PARAM_SPLIT_PATTERN`（`、,，;；/|`换行制表符）拆，再按 `_CONJUNCTION_PATTERN` 拆「及/以及」；逐项走 `_clean_param_name()` 清洗后再返回。
  2. `_clean_param_name()`：去序号前缀（`1.`/`（1）`/`①`）、尾缀「等/等项/等项目」、首尾标点与全角空格；长度 <2 或为连接词（及/以及/和/与/&）则丢弃。
- **资质侧参数集合化（关键）**：新增 `_row_param_tokens()`，资质记录「检测参数」用**同一拆分器**拆成参数集合，解决「细度、标准稠度用水量、凝结时间」整串比对不上的问题（此前会误判超资质）。
- **匹配算法**：`_match_param`（双向子串）→ `_param_hit(param, tokens)`：① `norm` 后完全一致；② **正向包含**（报告参数包含资质参数，资质参数 ≥2 字且长度差 ≤ `_PARAM_CONTAIN_MAX_DIFF=8`）；③ 反向包含不算命中；④ `_param_variants()` 提供「完整文本 + 去括号主干」两个变体。`_match_param_rows()` 改为逐记录取 token 集合比对；删除 `_param_tokens()`、`_match_param()`。
- **输出**：一行一个参数（`reviewContent = lyName/testName/单参数`），参数顺序=报告原文顺序，`subStatus` 逐参数独立；领域级 `status` 任一参数不通过即不通过。
- **不截断（上一轮要求的落地）**：
  1. `MAX_VALUE_LEN` 80 → **2000**（仅异常硬保护，业务不再截断）；
  2. `_MULTILINE_MAX_ITEMS` 8 → **40**，孤标签多行承接的行长阈值 30 → 60；
  3. `_MULTI_VALUE_LIMIT` 10 → **40**（检测项目超过 10 项不再截断）；
  4. `render_prompt()` 重构为**按轮次轮询字段**（先保证每个字段至少 1 行，再逐轮追加），并对**入模渲染**单元格做 60 字截断 + `…(+N)` 标注（`_render_cell`）——**回填仍取候选存储的完整值**，因此展示不截断、prompt 不膨胀、字段不再被挤没。
- **校验**：
  - 拆分：顿号 5 项、`及` 连接 2 项、`和易性` 不拆、混用分隔符、序号前缀、list 递归、尾缀「等」、12 项全保留；
  - 匹配：正向命中 T、反向命中 F、括号变体命中 T、资质合并串命中 T；
  - 端到端：12 项检测项目 → 12 行明细，前 3 项在资质内判通过、其余判不通过（方案A照常判定）；
  - `pytest src/tests` **834 项全通过**，`test_run` 通过。

## 变更记录：占位符「/」不再判「字段缺失」（BTL-SDX002-260048，2026-11）

- **问题**：表5-1 仪器设备表中「地质锤」的型号、唯一性编号取值为 `/`（表示无），基础信息审核仍报「字段缺失（第9页）」。真实值为占位符，业务上不该报。
- **提示词口径收紧**（`config/format_audit_llm_cfg.json`）：
  1. 字段存在性判定第 2 条 blank 收紧为「标签之后为空，且该位置连 `/ — 无` 这类占位符都没有」；
  2. 新增第 5 条：表格中某行某列为 `/`、`—`、`无` 表示该行对象无此项信息（如地质锤无型号/无唯一性编号），属 placeholder，**严禁判「字段缺失」或「字段不一致」**；同一对象行的多个字段不得合并为一条 `reviewContent`；
  3. 输出硬约束第 11 条同步收紧为「值位为空且不是 `/ — 无` 等占位符」。
- **确定性闸门（format_audit_node）**：
  1. 新增 `_COLUMN_SUFFIXES` + `_label_variants()`：字段名先按「、,，;；/|｜」拆开，再补「去对象名前缀的列名」变体（`地质锤型号` → `型号`），解决「设备名+列名」复合标签匹配不到表头/字段表的问题；
  2. 新增 `_placeholder_only_row()`：在文本层定位对象行（如 `3 地质锤 / / 1`），该行除对象名外全部是占位符或 ≤3 位序号/数量数字、且至少含一个占位符 → 判「该项不适用」，直接剔除该条（日志：`取值为占位符…不判字段缺失，已剔除`）；行内出现任何真实内容（编号/日期/型号）即不命中，避免误抑制真实漏填；
  3. 表格结构化通道：`match_field` 命中值若为占位符 → 按 placeholder 剔除（此前按「取到值」剔除，口径与日志均不正确）；
  4. `_candidate_field_state()` 增加 `placeholder` 分支：候选表该字段取值全为占位符 → 返回 `placeholder` 并剔除条目（原先落到 `absent` 会保留条目）。
- **兜底链路现状**：占位符判定已覆盖「原文对象行 / 表格通道 / 候选表三态」三条入口，不再依赖 R12（R12 只校验条目自带 `reportValue`，对「字段缺失」条目天然不触发）。
- **校验**：新增 `src/tests/test_format_placeholder_slot.py`（9 例：列名变体、对象行占位符命中/真实值不命中、blank 不被误抑制、`_resolve_layout_missing` 剔除、表格通道占位符剔除）；`pytest src/tests` **857 项全通过**（刷新 `prompt_snapshots.json`）；`test_run` 用含「地质锤 `/` `/`」表5-1 的两页报告回归 → `rptContextAudit` 13 类全部「未发现」，无「地质锤型号/唯一性编号 字段缺失」条目。

### 补丁：同一问题线上复现（BTL-SDX002-260048 / 06:53 生产运行）→ 行定位器重写

- **现象**：上一版闸门已上线（commit `07f7cfa`）后重跑仍报「表5-1 仪器设备投入一览表的地质锤型号、地质锤唯一性编号：…字段值为空（第9页）」。
- **定位**：`_placeholder_only_row()` 旧实现只认「对象名与占位符在**同一行**」的形态（`3 地质锤 / / 1`）。真实报告经 PDF 抽文本后表格是**一格一行**（`3` / `地质锤` / `/` / `/` / `1` 各占一行），对象名那行除名字外无任何片段 → `if not tokens: continue` 直接跳过，闸门不命中；字段名又带表题前缀（`表5-1 仪器设备投入一览表的地质锤型号`），`_label_object_name()` 取出的对象名是「表5-1 …的地质锤」，同样匹配不到原文行。证据复核 R8 用的是行首匹配 `find_field_row_value()`，同样定位不到，两道闸门同时失效。
- **修复（唯一口径下沉到 `_field_state.py`，`format_audit` 与 `evidence_guard` 共用）**：
  1. `PLACEHOLDER_TOKENS` 扩到符号 + 半角连字符 + `N/A` + `不适用` 等，并支持 `//`、`／／`、`--` 这类粘连写法（新增 `_NA_CHAR_RUN_RE`）；
  2. 新增 `label_row_keys()`：字段名先按「、,，;；/|｜」拆开，再剥列名后缀，再按「空白的」切段取对象名（`表5-1 仪器设备投入一览表的地质锤型号` → 键 `地质锤`），表题片段（`表5-1`/`一览表`）自动剔除；
  3. 新增 `find_na_row()`：兼容三种文本层形态 —— 一行多格、**一格一行（向下最多看 5 行纯取值单元格）**、无空格粘连（占位符两侧补空格再切分）；命中条件收紧为「≥2 个占位符单元格，且其间无任何真实取值」，因此「一列 `/` 一列有编号」「两列全无内容」仍判真缺失，不会被放行；
  4. `format_audit_node._placeholder_only_row()` 改为直接委托 `find_na_row()`；`_evidence_guard_helper` 的 R8 在 `find_field_row_value()` 未命中时用 `_scoped_report_text()`（按页过滤）+ `find_na_row()` 兜底再判一次。
- **校验**：`test_format_placeholder_slot.py` 扩到 15 例（一格一行命中、无空格粘连命中、半角减号命中、单列有值不命中、两列空不命中、带表题前缀字段名 + 一格一行的 `_resolve_layout_missing` 剔除）；`pytest src/tests` **862 项全通过**；`test_run`（mock 报告 + 原始记录 + 委托单，LIMS test 环境）端到端通过。


## 变更记录：「整块占位」不再判格式异常/字段缺失（职业资格表 4 行全 `/`，2026-11）

- **问题**：第3页职业资格表中「检测主要参与人员」连续 4 行取值全为 `/`（表示该栏不适用、无此类人员），格式审核仍报「格式异常：…4行取值均为斜杠空值」。该条被模型归为 `格式异常`，而占位符闸门 `_resolve_layout_missing()` 的准入条件是 `type == 字段缺失`，**根本没走到校验**；即便走进来，`find_na_row()` 是「对象名 + 同行取值」的**单行**判定，而这里是**整块多行**全为占位符、行内没有任何姓名可作锚点，同样定位不到。
- **方案 A（提示词，`config/chunk_scan_llm_cfg.json`）**：
  1. 「内容格式」第 1 条下新增：表格中某行或整块单元格取值均为 `/`、`—`、`无` 时表示该栏不适用（职业资格表无参与人员的整行、人员表整表不涉及），**既不判字段缺失，也不判格式异常，不输出条目**；只有同一列在表内其它行有真实取值、而本行按业务应有值却填 `/` 时才可判字段缺失；
  2. 新增互斥说明：`/`、`—`、`无` 是「该栏不适用」的取值，**不得归入「空项」**，也不得据此输出格式异常（此前模型正是按「空项→格式异常」处理的）。
- **方案 B（确定性闸门）**：
  1. `_field_state.py` 新增 `is_na_row_line()` 与 `find_na_block(text, hints, max_rows=10)`：把连续 ≥2 行、≤10 行「整行都是占位符/序号」的行识别为占位块，并要求块上方 5 行内能确认是表格（命中 ≥2 个表头特征词 `_TABLE_HEADER_HINTS`，或命中语义提示词），返回 `(块首行, 行数)`；兼容「一行多格」与「一格一行」两种文本层形态；
  2. `format_audit_node.py` 新增 `_NA_BLOCK_ITEM_TYPES=("格式异常","其他")`（「字段缺失」已有单行占位闸门，不重复判定）、`_NA_BLOCK_VALUE_HINTS`（为空/空值/斜杠/未填/空白/占位/无值/空行）、`_NA_BLOCK_LABEL_HINTS`、`_is_na_block_candidate()`、`_na_block_hit()`（按条目 `page` 定位，取不到页文本才回退全文）；
  3. 闸门挂在 `_resolve_layout_missing()` 的**类型过滤之前**（P0-0），因此不受 `type` 归属影响，`格式异常` 类也可被剔除；日志：`指向的表格块（自「…」起连续 N 行）取值均为占位符…已剔除`。
- **不误杀的三重约束**：① 块内必须**零真实取值**（出现姓名/编号/长数字即不算占位块）；② 块行数 2–10 行；③ 块前 5 行必须确认是表格（表头特征词或语义提示词）。因此「有姓名、其余列为 `/`」的真实漏填仍保留转人工。
- **校验**：`test_format_placeholder_slot.py` 扩到 23 例（块级命中：一行多格 / 一格一行；块级不命中：无表头、仅 1 行、行内有真实姓名；`_resolve_layout_missing` 剔除 `格式异常` 整块占位条目、保留真实版式问题与真实漏填）；`pytest src/tests` **871 项全通过**（刷新 `prompt_snapshots.json` 中 `chunk_scan_llm_cfg.json:sp` 快照）；`test_run`（mock 报告 + 原始记录 + 委托单，LIMS test 环境）端到端通过。

## 变更记录：错别字条目展示口径修复（占位定位 / 处数 / 逐处可核对，2026-01）

- **问题**：错别字行输出 `未命名审核项：存在3处错别字：建筑垃极（圾）、素填士（土）、铁钻（钻）质氧化物（第6页）`。三处根因叠加：① 分片模型 `field` 留空 → 链路兜底为内部占位 `未命名审核项`，出口 `_build_detail_value` 直接按 `field：summary` 拼接，把占位词当审核内容展示；② 分片提示词要求「同一类问题同一片段只报一条，summary 注明次数」，错别字天然是单条 → `merge_language_items` 走「单条保留」分支，field 不会被规范成 `错别字`；③ 模型摘要写作「存在3处错别字：…」，而拆解正则只认 `全文(共)发现/共 N 处`，导致 3 处只算 1 处、明细不拆，`（第6页）` 作为整条尾注被当成每处页码。
- **P0 展示层**（`_audit_kind_group._build_detail_value`）：签名增加 `kind`；`field` 为空 / 等于 `UNNAMED_FIELD` / 与审核项同名时**不拼定位前缀**，只输出表现。`group_audit_kinds` 调用处传 `kind`。
- **P1 占位统一**（`_audit_item_schema.UNNAMED_FIELD` + `display_field()`）：`loop_graph._normalize_item`、`issue_reduce_node`（`:420` 兜底与 `_merge_by_field` 的「无字段名不合并」守卫）、`format_audit_node`（整篇/分片两条路径）共 5 处字面量收敛到常量；`merge_language_items` 单条分支对空/占位 field 规范为 `LANG_FIELD_LABELS[type]`。
- **P2-b 逐处拆解与处数**（`_issue_merge_helper`）：`_AGGREGATED_LANG_RE` 兼容 `存在/发现/全文/共 N 处`；新增 `_paren_typo_pair()` 解析「错词（正字）」写法（`建筑垃极（圾）`→词级 `建筑垃极→建筑垃圾`，括号内外同字或括号为页码时返回 None，**不编造正字**）；`_split_aggregated_summary` 在只有一处带页码时把页码回填给同条各段；`_format_typo_piece()` 统一「错→正（第X页）」口径（优先词级），单条括号写法同样改写；`slim_audit_items` 页码范围（`6-8`）不再当精确页码追加。
- **处数口径**（`_audit_kind_group`）：`_hit_places()` 优先 `occurrences/count`，其次从 summary 的「发现/共/存在 N 处」提取；`_build_detail_summary` 与 count 风格 `reviewValue` 均按实际处数求和（聚合条目不按「1 条 = 1 处」计）。
- **P2-a 提示词**（`config/chunk_scan_llm_cfg.json`）：`field` 改为必填（写具体字段名或位置，无法定位写`全文`，禁止留空/禁止写`未命名审核项`/`其他`），输出格式示例同步给出填写示例。
- **效果**：错别字行输出为 `全文发现 3 处错别字：建筑垃极→建筑垃圾（第6页）、素填士→素填土（第6页）、铁钻（钻）质氧化物（第6页）`，`summary=发现 3 处错别字，需修订后复核`；非错别字条目（如有具体定位）仍为 `委托单位：未填写（第3页）`。
- **校验**：`pytest src/tests` **876 项全通过**（新增 `test_paren_typo_pair_and_bracketed_summary_expansion`、`test_single_typo_with_placeholder_field_is_normalized`、`test_placeholder_field_is_not_shown_in_review_value`、`test_field_same_as_kind_is_not_repeated_in_review_value`、`test_typo_pipeline_outputs_clean_review_value`；刷新 `prompt_snapshots.json` 的 `chunk_scan_llm_cfg.json:sp` 快照）；`test_run`（`assets/mock/report_slot_pdf.pdf` + `原始记录.docx`，LIMS prod 环境）端到端通过、无占位词出现在出口。

## 变更记录：职业资格表「岗位」列合并单元格误报字段缺失修复（2026-01）

- **问题**：职业资格表（PDF 第3页）「岗位」列为纵向合并单元格（廖振华、谭文强等人员行共用「检测主要参与人员」），文本层只在合并区域首行出现一次、其余行为空；分片提示词只声明了「`/`、`—`、`无` 不适用」「相邻列拼接伪影」两类豁免，未覆盖纵向合并 → 模型按「有字段名、值位为空」判为字段缺失，输出 `职业资格表：职业资格表中廖振华、谭文强行岗位字段为空（第3页）`，导致「字段缺失」行误判不通过。
- **提示词修复（3 份配置）**：补「纵向合并单元格」豁免规则——`chunk_scan`（分片扫描主路径，新增独立规则条目 + 判据）、`format_audit`（S11「不属于字段缺失的情形」）、`origin_format_audit`（`blank` 判定排除合并继承）。判据：该列上方最近行已有取值 + 单元格在版面上跨行覆盖多行 + 行间无横向分隔线 → 属合并单元格继承，不判字段缺失、不判格式异常、不输出条目。
- **展示修复**（`_audit_kind_group._build_detail_value`）：`summary` 已以定位开头时省略前缀，避免 `表名：表名中…` 重复（`职业资格表：职业资格表中…` → `职业资格表中…`）。
- **校验**：`pytest src/tests` **880 项全通过**（新增 `test_field_prefix_duplicated_in_summary_is_dropped`、`test_field_absence_rules_exempt_merged_cells`；刷新 3 份 sp 快照）；`test_run`（`assets/mock/report_slot_pdf.pdf` + `原始记录.docx`，LIMS prod）端到端通过。



## 变更记录：字段缺失口径细化——「跨行共用取值」豁免（2026-01）

- **业务口径（已确认）**：同一列不同非空取值只有 1 个、且覆盖 ≥2 行（单元格跨行合并，或同一型号/同一岗位/同一签字人跨多行只写一次，视为同一事物）→ 被覆盖行的空白属继承，**不判字段缺失、不判格式异常、不输出条目**；该列存在 ≥2 个不同取值而本行空白 → 判缺失；该列整列空白（一次都没写）→ 判缺失（整列未填写）。整列单值即正常，不做逐行缺失判定。
- **改动**：`chunk_scan` 新增通用判定程序（判缺失前先查「列取值分布」，①继承 / ②真缺失 / ③整列未填写 三分支 + 句式黑名单「XX列空白，无对应XX信息」「XX下…列空白」）；`format_audit` S11、`origin_format_audit` blank 条款同步泛化，去掉「职业资格表」单表举例，覆盖岗位列、仪器型号列、签字列等同类形态。
- **回归**：`test_field_absence_rules_exempt_shared_column_values` 断言三份 sp 含「覆盖 ≥2 行」，`chunk_scan` 额外断言「整列空白」反向分支保留；`pytest src/tests` 880 项通过；`test_run` 端到端通过。


## 变更记录：字段缺失口径二次细化——「覆盖区间」+「占位符不适用」（2026-01）

- **业务口径**：①同一非空取值在未跨业务分组边界（序号变化、姓名变化、分组线）前向下连续覆盖的行，其空白属跨行合并或同一型号/岗位/签字人只写一次 → 不判字段缺失、不判格式异常、不输出条目；②不在任何覆盖区间、同列存在其它真实取值、本行按业务应有值而原文为空 → 判字段缺失；③该列整列无取值 → 判整列未填写；④单元格原文为 ` / `、`／`、`—`、`–`、`-`、`无`、`不适用`、`N/A` 时一律视为「该栏不适用」，即使该列要求每行必填也不判缺失（如组次列每行填 `/` 表示无第二组）；⑤禁止用未引用单元格原文的句式（「XX列为空，其余行有值」「在同列其他行有真实取值的情况下为空」「XX下…列空白」）输出条目。
- **提示词**：`chunk_scan`（判定程序①~⑤）、`format_audit`（S11 情形）、`origin_format_audit`（blank 例外）同步更新。
- **代码守卫**：`format_audit_node._drop_placeholder_absence_items(items, report_text)` —— 对 `type=字段缺失` 且描述含「为空/空白/未填写」的条目，按序号/行号/姓名回查报告原文；定位行含独立占位符 → 按「不适用」丢弃并记日志；定位不到则不拦截（宁放过不误杀）。挂载在两条审核链（content payload / legacy）的过滤链中。
- **测试**：新增 `src/tests/test_format_audit_placeholder_absence.py`（占位丢弃 / 真缺失保留 / 非字段缺失不拦 / 无原文不拦）；`test_prompt_configs.py` 断言三份 sp 含「覆盖区间」「占位符」「整列未填写」；`pytest src/tests` **886 项通过**；`test_run` 端到端通过。

## 审核结论三态（通过 / 不通过 / 待确认）——本轮统一口径

### 1. 值域与聚合
- 通过性维度：`status` / `itemStatus` / `subStatus` ∈ {通过, 不通过, 待确认}；
- 一致性维度：`status` / `itemStatus` ∈ {通过, 不通过, 待确认}，`subStatus` ∈ {一致, 不一致, 待确认}；
- 聚合优先级：**不通过 / 不一致 > 待确认 > 通过 / 一致**；`subStatus` 任一待确认 → 父级待确认；同时存在不通过与待确认 → 不通过；
- 「不合规」对外统一归并为「不通过」；「需确认」统一为「待确认」；
- `InvalidRpt` / `InvalidOrigin` / `InvalidEntrust` 的 `status` / `itemStatus` 是有效性编码（0/1/2），**不参与本次三态改造**。

### 2. 公共实现（唯一入口）
| 文件 | 职责 |
|------|------|
| `nodes/_audit_utils.py` | `STATUS_PENDING`、`normalize_status`、`aggregate_status`、`build_skipped_payload`（skipped → status=待确认，保留 skipped 标记） |
| `nodes/_audit_item_schema.py` | `normalize_sub_status` 三态、`to_details`（空结论 → 待确认，`allow_empty` 场景除外）、`item_is_pending`、`keep_fail_only`（保留不通过 + 待确认） |
| `nodes/_audit_kind_group.py` | 固定槽位/`detail_all` 两种模式的 status 均按三态聚合，待确认不再被洗成通过或不通过 |
| `nodes/_file_item.py` | `worst_status`（不通过>待确认>通过，空串不参与聚合）、相同条目合并、待确认原因保留 |
| `nodes/_crosscheck_utils.py` | 三方比对 status/matched 三态，`pending_items` 收集 |

### 3. 判定口径
- 一致性对比：数据缺失无法比对（整侧缺失、字段级未提取到、LIMS 无值）→ 待确认；两侧均有值且不同 → 不一致；
- 完全不比对：两侧均无该栏位、栏位为 `/` `\` `—` 等占位符、单侧多出的项 → 不判定、不产出明细、不判待确认；
- 通过性审核：LIMS 无数据/接口失败/无法识别（仪器检定状态、标准有效性、资质范围）、编号规则取不到、大模型未参与/失败、报告或原始记录无有效正文 → 待确认；
- 明确为空/明确无效（检定无效、标准废止、编号长度不符）→ 不通过；
- **例外（业务确认不判待确认）**：报告/原始记录日期逻辑（`rptDateAudit` / `originDateAudit`）与温湿度逻辑（`originTepAudit`）中，规则所需输入缺失时静默跳过并按通过处理；编号字段不存在/占位符不判定、不输出条目。

### 4. 展示与统计
- 待确认条目保留在 `details` 中可见（`subStatus=待确认` + `summary` 说明原因）；
- 待确认**不计问题处数**（`issue_places` / `total_issues` 口径不变），单独计入「N 项待确认」；
- `skipped`（委托单无效）与未执行（有效性短路）在汇总层统一展示为「待确认」并计入待确认项，不再展示「跳过 / 未执行」；
- `totalResult` 三档：存在不通过 → 「存在不通过项，需整改后重新审核」；无不通过有待确认 → 「存在待确认项，需人工复核后出具结论」；均无 → 「四类审核全部通过」。

## 变更记录：合订规则多套段位表误判修复（BSL-GCS032-260105，2026-01）

- **问题**：水利、铁路、机场、智能分册的报告编号规则把「情况1 不使用工地代码（17 位）」与「情况2 使用工地代码（21 位）」两套段位表写在同一段正文里，两表之间只有说明文字、无类型标记。`segments_by_type` 按【类型】切分后把两表合并解析，段位基准变成 17+21=38 位，情况 2 的固定分隔符段位（第8位/第15位）错位套用到 17 位编号上，`BSL-GCS032-260105` 被判「第8位应为固定值「-」，实际为「0」」；且「段位不符」短路后不送大模型、也不被长度纠正逻辑覆盖 → 合规编号判不通过（规则自带示例同样被判不通过）。
- **解析层**（`nodes/_code_length.py`）：新增 `_table_spans` / `split_rule_blocks` / `rule_blocks_by_type` / `extract_rule_examples`。按「连续 Markdown 表格块 + 表前说明文字」把同一类型的规则拆成多块（无说明文字分隔的续表合并）；单表规则仍返回 1 块，行为不变。
- **校验层**（`nodes/_code_structure.py`）：新增 `MAX_ALIGN_DELTA=3`、`RuleCase`、`build_rule_cases`、`check_rule_cases`；`check_segments` 增加 `max_delta` 保护（偏差过大 → unknown 而非硬判固定值）。`check_rule_cases` 判定顺序：①编号与规则示例一致 → 通过；②长度过滤（全部不命中 → 不通过，合法位数取并集）；③任一候选段位通过 → 通过；④仅一套候选且段位明确不符 → 不通过（保留纠错）；⑤多套候选段位全不符（情况归属不明）→ 转大模型复核；⑥段位表缺失/偏差过大 → 只给长度结论。**单套规则不启用偏差保护，判定语义与改造前完全一致**。
- **节点层**（`nodes/coding_audit_node.py`）：`_audit_side` 改用 `build_rule_cases` + `check_rule_cases`，按 `pass/fail/unknown` 三态分流：fail → 不通过明细、pass → 通过明细、unknown → 交大模型；旧式流水号（第2-3位非字母）仍只核长度。
- **效果**：`BSL-GCS032-260105` → 通过（`长度与段位固定值均符合编码规则（17位，合法位数 17/18/19/20 位；…；第1位=B、第4位=-、第11位=-）`）；17/18/19/20 位（不加工地码）与 20/21/22/23/24 位（加工地码）编号及规则全部示例均通过；反例 `BSL-GCS0321260105` 仍判「第11位应为固定值「-」」不通过。
- **校验**：新增 `src/tests/test_code_rule_cases.py`（8 项），`pytest src/tests` 827 通过 / 67 失败（失败项与 HEAD 基线完全一致，均为存量问题，非本次引入）。

## 变更记录：检测结果表「无实测数值」误报治理（表格矩阵重建 + 视图隔离 + 表头噪声拦截，2026-11）

- **根因**：多列表格页的 PDF 文本层按视觉行拼接，同一单元格内多个试件的实测值（如 `325` 与 `325` 两行）被拆到不同视觉行、并与下一行项目错位，审核模型据此误判「检测结果列无实测数值，仅标注符合」。
- **表格矩阵重建**（新增 `nodes/_table_grid_helper.py`）：优先 `page.find_tables()` 取行列数，栅格边界由 bbox 经 `_fill_bounds` 补齐（合并单元格会吃掉内部边界），单元格文本按坐标用 words 回填（**不用 `table.extract()`，其按绘制顺序拼接会把 `-2.9` 拼成 `2 9 - .`**）；无 find_tables 时退化为 words 行/列聚类。后处理 `_postprocess_grid`：续行**先并入上一行**（要求上一行该列为空或数值，防止并到表头/跨项目），再考虑并入下一行；同值夹逼填充。`render_page_table_view` 仅在表头含 ≥2 个栏位特征词时输出 Markdown 视图。
- **视图隔离（只给审核用）**：`_input_extract_helper` 对多列表格页追加【第N页·表格视图】（开关 `TABLE_GRID_VIEW`，默认开）；`input_extract_node` 用 `split_table_views` 把视图从正文剥离，存入 `extractionQuality.table_views`——**视图留在正文会污染字段抽取**；`doc_slice_node` 用 `attach_table_views` 按页码挂到分片，`loop_graph._model_text` 随分片送模；`format_audit_node` 回退整篇模式把视图拼回 prompt_text（总量 2 万字符上限）。
- **数值回查守卫**（`format_audit_node._result_value_recall_items`）：仅对 match=不通过且命中「无实测数值/仅标注符合」类措辞的条目，按页号 + 项目名回原文 ±2 行找数字（排除 ≥≤<>± 比较值与序号本身）；找到 → 降「待确认」并注明疑为文本层错位，找不到 → 保留原不通过（真缺失不放行）。`config/format_audit_llm_cfg.json` 增加表格视图使用规则（`325/325` 是多试件实测值，不得判无数值；冲突以视图为准）。
- **表头噪声拦截**：`_field_assembler.is_header_only_value` + `_value_acceptable` 拦截「单位/序号/检测项目/技术要求/检测结果/单项判定…」等栏位名作为任何字段的候选值；`structured_extract_node` 对模型直读的 archivesName/paramName/contentName/sampleName/testCategory/testUnit 再做一次清洗（置空 + 警告留痕），`config/structured_extract_llm_cfg.json` 同步补禁令。实测 `archivesName` 曾被抽成表头「单位」，导致资质范围审核出现「公路工程/钢筋/单位 超资质」误判。
- **校验**：新增 `src/tests/test_table_grid_helper.py`（6 项）、`test_table_view_attach.py`（4 项）、`test_header_noise_values.py`（3 项）；`pytest src/tests` 847 通过 / 68 失败（与基线失败集合完全一致，无新增）；test_run（封面 + 正文 + 6 列双值检测结果表）格式异常不再报「无实测数值」、资质范围不再出现「/单位」，剩余格式异常为真实多余空格。

## 变更记录：原始记录侧表格结构化接入（L0 docx/xlsx 单元格 + L1 PDF 网格，2026-11）

- **问题现象**：报告 BGLQ15264619 的原始记录（钢筋屈服强度…试验检测记录表）「主要仪器设备名称及编号」为 3 台，但 `originDevAudit` 仅出现 1 行且名称为「钢筋标距仪 **称及**（ZDJC-4667）」，被误判「报告中未登记该仪器」。
- **根因**：原始记录侧只有纯文本流（`aux_structured_extract_node` 消费 `originTexts.fileText`），PDF 文本层线性化把栏目标签拆成「主要仪器设备」+「称及编号」，仪器正则锚点只吃到前半段，残片「称及」并入最后一台仪器名；线上日志同时显示正则先验命中 3 台（`ZDJC-4692`/`ZDJC-F3485`/`ZDJC-4667`），另 2 台因与 LIMS 台账一致而按「只列差异」口径不出行。
- **实现 1（L0 单元格直取）**：`_layout_extract_helper` 新增 `_fields_from_xlsx()`（openpyxl 逐 sheet 逐行 `_pair_cells`）与 `_url_suffix()`（去 `?sign=` 查询串后判后缀，避免对象存储链接后缀判断失败）；`extract_table_fields()` 增加 `.xlsx/.xls` 分支，docx 路径行为不变。
- **实现 2（L1 网格接入 + 结构化块）**：新增 `nodes/_origin_table_helper.py`——`build_table_block(file_obj, text)` 复用 `extract_table_fields()`（PDF 走 `find_tables` 网格坐标、docx/xlsx 走单元格），把结果还原成「标签 | 值」行并注入该份文件全文最前面：① 标签别名归一（含「仪器/设备」+「编号/名称」→ 固定为 `主要仪器设备名称及编号`，保证下游锚点稳定命中）；② 残片标签（`称及编号`/`名称及`/`及编号` 等）与 `表格记录:` 合成键不入块；③ 完整性守卫 `_value_complete`/`_equipment_kept_segments` 丢弃被裁切段（`钢筋 DJC-4667`）与残缺尾部（`GB 1499.1-`），**只做无损还原**；④ 预算 18 行/900 字符，避免挤占下游开头片段预算；⑤ 开关 `ORIGIN_TABLE_BLOCK=0` 可整体回退。
- **实现 3（接入点）**：`origin_input_extract_node` 在 `extract_file_text` 成功后调用 `build_table_block`，块前置注入（位于多文件边界标记之后），结构化失败仅 `logger.warning` 并回退纯文本流，不影响抽取主流程。
- **效果（本用例实测）**：损坏文本「主要仪器设备\n…钢筋标距仪\n称及编号：ZDJC-4667」注入前第 3 台名称为「钢筋标距仪 称及」，注入后 3 台分别为「微机控制电液伺服万能试验机/数显游标卡尺/钢筋标距仪」；docx、xlsx、PDF 三种格式结构块一致。
- **校验**：`test_run`（`assets/房屋排查普查报告.pdf` + 钢筋记录 docx）→ `InvalidOrigin` 由「未抽取出检测数据」转为「正常」，`originDevAudit` 输出 3 行（`微机控制电液伺服万能试验机（ZDJC-4692）`/`数显游标卡尺（ZDJC-F3485）`/`钢筋标距仪（ZDJC-4667）`），`originStdAudit` 输出 3 条检测依据，`originTepAudit` 正确解析温湿度。
- **未完成/后续**：L2（扫描件 OCR + 坐标重建）、L3（模板字段映射库）未实施；审核展示口径（一致项全量列出、样品信息「整份无栏位」判待确认）按业务确认后排期，本次未改判定口径。

## 变更记录：原始记录仪器名称残片前缀兜底（2026-11）

- **问题现象**：`originDevAudit` 出现「称及编号 水泥胶砂搅拌机（ZDJC-4550）」这类脏名（残片在前），报告侧为「水泥胶砂搅拌机（ZDJC-4550）」，被一致性审核判「名称不一致，请人工确认」。表格结构化块已覆盖的路径不复现，说明问题出在纯文本流。
- **根因**：① `_equipment_extract_helper._ANCHOR` 的「名称及编号」各字均为可选，文本层把标签拆成「主要仪器设备」+「称及编号」且中间隔 `|`/换行时，锚点只吃到「主要仪器设备」，向右 140 字窗口正好从残片开始；② `clean_name` 只清尾部「编号/名称」标签（`re.sub(...\s*$)`），不清头部残片；③ `merge_equipment` 为「正则先验名无条件优先」，提示词又要求「先验不得改写」，模型抽对也无法纠正。
- **实现 1（名称清洗）**：新增 `_RESIDUAL_LABELS`（`仪器设备名称及编号/名称及编号/称及编号/称及名称/及编号/名称及/称及`）与 `_strip_leading_residual`/`_has_residual_label`；`clean_name` 先剥头部残片（支持连续残片）再走原有尾部标签/孤立括号清洗。
- **实现 2（窗口清洗）**：`regex_extract` 形 1 先剥窗口开头残片，再把窗口内任意位置的残片替换为空格——**不做截断**，避免残片夹在多台仪器中间时丢掉后续仪器。
- **实现 3（合并策略）**：`merge_equipment` 对正则/模型两侧名称统一剥离残片；同编号下若已有名称含残片（脏名）、新名干净，则用新名覆盖。正则名本身干净时保持「不被模型覆盖」的既有契约。
- **校验**：`src/tests/test_equipment_extract_helper.py` 新增 `test_regex_extract_strips_residual_label_prefix`（4 种残片排版 + 中间残片不截断）与 `test_merge_lets_clean_model_name_override_residual_regex_name`（脏名被干净名覆盖/干净名不被覆盖/模型侧脏名出口清理），该文件 13 项全通过；`test_run`（`assets/mock/检测报告.docx` + 新增 `assets/mock/原始记录_称及编号残片.txt`（`主要仪器设备名称及编号 | 称及编号 水泥胶砂搅拌机（ZDJC-4550）…`）+ `assets/mock/委托单.docx`）端到端跑通，`originDevAudit` 输出「水泥胶砂搅拌机（ZDJC-4550）」「水泥净浆搅拌机（ZDJC-4551）」，残片不再进名称。
- **未覆盖/说明**：`originContextAudit`（正文错别字/表述审核）仍会读到原文拆分后的「称及编号」并按错别字报出——这是原文文本层问题、属另一维度，本次只修抽取侧仪器名称，未改该维度判定口径。

## 变更记录：一致性审核「全量列出」口径落地（2026-02）

- **业务口径**：一致性审核分情况展示——① 原始记录仪器一致性审核、② 原始记录标准一致性审核以**原始记录侧为主侧**，把原始记录侧登记的仪器/标准**逐条全部列出**（一致也列、报告侧独有不列）；③ 委托单基础信息一致性审核、④ 委托单样品信息一致性审核按**固定字段全部列出**（无论是否有差异、是否缺栏位）。
- **仪器（`rpt_instrument_audit_node`）**：`_dedupe_in_file` 增加 `alias_names`（原文登记名称），`_device_label` 同编号多名称时全量展示（`名称A/名称B（编号）`，比对仍按归一化名称、不影响一致性判定）；无原始记录入参时产出 1 条说明行并 `待确认`（原 `fileItem=[]`）；无效文件保留一条说明行（`itemStatus` 为空、不参与状态判定）。
- **标准（`rpt_standard_audit_node`）**：`_basis_item` 增加 `raw_names`，`_dedupe_in_file` 合并同号多名称后把 `label` 更新为全量名称（别名集合与比对逻辑不变）；无原始记录时检测依据/判定依据各自产出说明行并 `待确认`；无效文件保留说明行（不参与状态）。
- **委托单（`entrust_consistency_node` / `stage_multi_entrust_sync_node` / `_entrust_compare`）**：`build_payload` 新增 `entrust_broken_reason`，委托单 `status∈{1,2}` 时不再返回空 `details`，而是按固定字段全量产出（基础信息 5 + 参数 2 + 样品 10），`entrustReviewValue` 写「未获取到委托单文件/委托单无效」、`subStatus=待确认`、`skipped=true` 保留；`_has_sample_info` 增加扁平样例字段判定（`sampleName/sampleAmount/...`），避免原始记录样品信息为扁平结构时被误判「未提供样品信息」而全部走待确认。
- **汇总（`summary_audit_node`）**：新增 `DIM_ORIGIN_INSTRUMENT` 独立子维度（归「多源数据审核」）、`_parse_origin_dev_audit` 解析函数、「原始记录标准一致性审核」合并判定依据（`_merge_origin_std_dim`），并新增 `_payload_rows` 统一取明细；`record_dim` 不再吸收判定依据。
- **校验**：新增 `src/tests/test_consistency_full_list.py`（11 项：逐条全量/多名称全展示/无原始记录说明行/委托单不可用全量列出/扁平样品结构比对/汇总维度归属与明细合并、collapse 形态兼容），11 项全通过；`pytest` 回归「委托单/样品/仪器/标准」相关 7 个测试文件：**无新增失败**（剩余 15 项为基线即失败的历史断言，反映「整侧缺失按一致处理」「三方皆空不产出」等旧口径，本次未改其判定行为，另行排期同步）；`test_run`（无报告/无原始记录入参）端到端跑通，`totalResult` 与各维度 JSON 结构正常。
