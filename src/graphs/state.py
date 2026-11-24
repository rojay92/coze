"""审核报告工作流 - 状态与数据结构定义"""
from typing import Any, Literal, Optional, List, Dict, Annotated
from pydantic import BaseModel, Field, BeforeValidator
from utils.file.file import File


def _coerce_report_file_list(value: Any) -> Any:
    """文件数组入参归一化：把「单文件对象 / 单文件字典」统一包成数组

    画布开始节点已改为文件数组（一份报告可拆成多份文件上传，按上传顺序拼接成完整报告），
    历史调用方（资源库/接口）仍可能只传一个文件对象，这里在校验前统一归一，
    避免 "Input should be a valid list" 之类的类型错误。
    报告文件（reportfiles）使用本归一化函数；委托单文件（entrustfiles）为单文件类型，不再归一。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if item is not None]
    return [value]


# 报告文件数组类型：兼容单文件入参，统一归一为 List[File]
ReportFileList = Annotated[List[File], BeforeValidator(_coerce_report_file_list)]


def _prefer_non_empty_text(current: str, new: str) -> str:
    """检测日期（checkDate）通道合并策略：非空优先，空值不覆盖已有值

    报告仪器数据组装与报告标准数据组装是同一分发节点的两个并行分支，都会按
    reportData.testDate 归一后写入该通道（取值同源同规则），声明 reducer 后可安全并行写入；
    另外报告侧日期取不到时不会把原始记录侧已写入的检测日期覆盖成空串。
    """
    return new if new else (current or "")


class BreakRestorePoint(BaseModel):
    """断点还原位点（折行/跨页还原的内部追溯记录，不对外输出）"""
    breakType: str = Field(default="", description="断点类型：T1 单元格折行 / T2 同表跨页续表")
    fragments: List[str] = Field(default=[], description="被拆开的原始片段（按阅读顺序）")
    restoredValue: str = Field(default="", description="还原后的完整值")
    pageRange: str = Field(default="", description="涉及页码范围（如 3-4），无页信息为空串")
    fieldHint: str = Field(default="", description="字段线索（如样品编号），未知为空串")
    source: str = Field(default="", description="抽取通道：pdf / docx / ocr")
    evidenceLevel: str = Field(default="medium", description="证据等级：strong / medium / weak")
    decision: str = Field(default="accepted", description="处理结果：accepted / rejected")


class OriginRecordText(BaseModel):
    """单份原始记录的文本载体（原始记录文本按文件分组的基本单元）"""
    fileIndex: int = Field(default=0, description="文件序号（从 1 开始，与入参 orginfiles 顺序严格一致）")
    fileName: str = Field(default="", description="原始记录文件名称（由文件 URL 的 basename 解码得到）")
    fileText: str = Field(default="", description="该文件提取出的全文文本；长文本为 cache://doc/origin<i>/<digest> 引用，空串表示未提取到内容")
    hasText: bool = Field(default=False, description="该文件是否提取到有效文本（fileText 解引用后非空）")
    error: str = Field(default="", description="该文件提取失败原因（空串表示正常，失败时不中断整体流程）")
    restorePoints: List[BreakRestorePoint] = Field(default=[], description="该文件内断点还原位点清单（折行/跨页还原记录，仅内部追溯与日志，不对外输出）")


class OriginLibraryDoc(BaseModel):
    """单份原始记录存入知识库后的文档（按文件分组）"""
    fileIndex: int = Field(default=0, description="文件序号（从 1 开始，与 originTexts.fileIndex 严格一致）")
    fileName: str = Field(default="", description="原始记录文件名称")
    libraryId: str = Field(default="", description="该文件存入知识库返回的文档ID；文本为空或入库失败时为空串")


class OriginBaseDataItem(BaseModel):
    """单份原始记录文件的基础数据抽取结果（不合并，一份文件一条）"""
    fileIndex: int = Field(default=0, description="文件序号（从 1 开始，与 originTexts.fileIndex 严格一致）")
    fileName: str = Field(default="", description="原始记录文件名称（由代码写入，不取模型输出）")
    fileData: Dict[str, Any] = Field(default={}, description="该文件抽取出的基础数据（recordNo/engName/sample/testResults/detectionStandards/judgStandards/equipment/testDate（试验日期，单点）/detectionDate（检测日期，单点）/detectionStartDate、detectionEndDate（检测日期为时间段时的开始、结束日期）/ageDate（龄期，原样文本）/formDate（成型日期）/recordDate（记录日期）/archivesName），不含 reportId")
    valid: bool = Field(default=True, description="该文件是否为有效原始记录：无可读正文，或未抽取出检测数据即为无效；样品信息（sample）缺失不算无效（现场检测等无样品记录），但下游样品信息一致性审核判待确认（数据缺失无法比对）")
    validReason: str = Field(default="", description="判定无效的原因（valid=True 时为空串）")


class OriginNoDataItem(BaseModel):
    """单份原始记录文件的编号抽取结果（不合并，一份文件一条）"""
    fileIndex: int = Field(default=0, description="文件序号（从 1 开始，与 originTexts.fileIndex 严格一致）")
    fileName: str = Field(default="", description="原始记录文件名称（由代码写入，不取模型输出）")
    fileDataNo: Dict[str, Any] = Field(default={}, description="该文件抽取出的编号数据（originNo/reportNo/entrustNo/taskNo/sampleNo）")
    fileDataState: Dict[str, str] = Field(
        default={},
        description=(
            "各编号字段的存在性状态（三态判定）：absent=文档中无该字段标签（不判定）、"
            "blank=有标签但取值为空白（判不通过）、placeholder=取值为 / \\ — 无 等占位符（不判定）、"
            "value=有实际取值（按编码规则判定）；空串绝不等于占位符"
        ),
    )


class RptReviewGroup(BaseModel):
    """报告审核分组（组内保留原字段名，对应「rpt 开头 + Audit 结尾」的 7 个输出变量；rptDataAudit 暂不纳入分组输出）"""

    rptCoverAudit: str = Field(default="", description="报告封面审核结果（JSON 字符串）")
    rptNoAudit: str = Field(default="", description="报告编号合规性审核结果（JSON 字符串）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（JSON 字符串）")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,subStatus,summary]）")
    # rptDataAudit（报告结果一致性审核）暂时不纳入输出分组：仍由 summary 节点计算并保存在全局状态，待确认后再加回
    rptContextAudit: str = Field(default="", description="报告基础信息审核结果（JSON 字符串）")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + details[index,reviewContent,checkDate,validityDate,subStatus,summary]）")
    rptQualificationAudit: str = Field(default="", description='资质范围审核结果（JSON 字符串：{"label":"资质范围审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"领域/检测项目/检测参数","reviewValue":"LIMS 报告印章值","subStatus":"通过/不通过/待确认","summary":"说明"}]}；由 `qualification_audit` 产出 dict，`output_group` 在输出边界统一字符串化）')


class OriginReviewGroup(BaseModel):
    """原始记录审核分组（组内保留原字段名，对应「origin 开头 + Audit 结尾」的 7 个输出变量）"""

    originNoAudit: str = Field(default="", description="原始记录编号合规性审核结果（JSON 字符串）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（JSON 字符串）")
    originContextAudit: str = Field(default="", description="原始记录内容审核结果（JSON 字符串）")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（JSON 字符串）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（JSON 字符串）")
    originTepAudit: str = Field(default="", description="原始记录温湿度逻辑性审核结果（JSON 字符串）")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；规则含：试验日期落在检测日期区间内（检测开始日期≤试验日期≤检测结束日期）、试验日期不晚于检测日期（检测日期为单点）、检测开始日期不晚于检测结束日期、检测日期/检测结束日期不晚于记录日期、试验日期不晚于记录日期、成型日期加龄期等于试验日期（容差 0 天）；规则所需日期缺失或无法解析时该条规则跳过、不判不通过；details 全量含通过项，subStatus 取值为 通过/不通过/待确认，reviewValue/summary 不标注日期来源；无原始记录时为空字符串）")


class EntrustReviewGroup(BaseModel):
    """委托单审核分组（对应「entrust 开头 + Audit 结尾」的输出变量）"""

    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（JSON 字符串）")


class GlobalState(BaseModel):
    """工作流全局过程状态（LangGraph 自动合并各节点输出）"""
    # ---- 输入原始数据 ----
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    domain: List[str] = Field(default=[], description="由报告印章映射出的领域列表（公路工程/水运工程/建设工程/水利工程/CNAS实验室/CMA资质认定等），由资质范围获取节点产出，供资质范围审核使用")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（是/否）：**图内内部通道**，初值 None，仅由报告封面抽取节点依据报告首页自行判定后覆写（开始节点已无该入参）；下游 LIMS 封面取数/文档分片/格式审核据此决定是否处理封面")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）：**已被「入参预处理」节点规范化**——开始节点入参中的中划线 `-` 在图入口处统一替换为 `/` 后回写本字段，下游节点读到的均为替换后的值")
    # ---- 工作流入参通道（供入参校验节点与后续节点读取） ----
    reportfiles: ReportFileList = Field(default=[], description="待审核的检测报告文件数组（一份报告可拆成多份文件上传，按上传顺序拼接成一份完整报告；工作流输入参数）")
    reportPartsStatus: dict = Field(default={}, description="报告分册合并状态（partCount/continuityOk/verify/message/parts[序号,文件名,页数,印刷首页,印刷末页,页偏移]），由报告数据提取节点产出；仅记录留档，不阻断流程")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（工作流输入参数，可为空）")
    entrustfiles: Optional[File] = Field(default=None, description="委托单文件（工作流输入参数，单文件；必传语义由入参校验节点强制，缺失时不终止流程但写入 InvalidEntrust=「未获取到委托单」）")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 系统环境配置（工作流输入参数，非必填，默认 None）：如 test=测试环境 / prod=生产环境；**生效优先级：本入参 > 环境变量 LIMS_ENV > assets/runtime_env.json > prod**，为空时完全回退环境变量链路")
    limsEnvResolved: str = Field(default="", description="本次请求实际生效的 LIMS 环境（test / prod），由入参校验节点解析 limsEnv 后写入并透传到工作流输出，便于排查实际走了测试还是生产接口")
    inputValid: bool = Field(default=True, description="入参校验是否通过（仅 lyName 去空格非空 为通过；reportfiles 缺失写入 InvalidRpt、entrustfiles 缺失写入 InvalidEntrust，两者均不终止流程）；仅用于图内条件边路由，不对外输出")

    checkDate: Annotated[str, _prefer_non_empty_text] = Field(default="", description="检测日期（规范化 YYYY-MM-DD）：报告仪器数据组装与报告标准数据组装并行按「detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期」取值链从 reportData 归一写入（通道声明 reducer，非空优先、可安全并行），原始记录侧抽取汇聚节点写入的值可作兜底；仪器获取(LIMS)与标准数据获取(LIMS)节点共用")
    equipmentCodes: List[str] = Field(default=[], description="仪器编号列表（由报告仪器数据组装节点从 reportData.equipment 提取，按出现顺序去重），仪器获取(LIMS)节点输入")
    equipmentList: List[Dict[str, str]] = Field(default=[], description="报告侧仪器清单（由报告仪器数据组装节点产出，每项 {name 仪器名称, no 仪器编号}，有编号项按编号去重保序，无编号项 no 为空串按名称去重保留）：供仪器获取(LIMS)节点把「仪器名称（仪器编号）」中的名称改为「报告侧名称优先、LIMS 台账名称兜底」，并为无编号项出提示行；为空时该节点退化为「仅用 LIMS 台账名称」（与旧行为一致）")
    reportText: str = Field(default="", description="检测报告解析出的全文文本")
    reportTableFields: dict = Field(default={}, description="报告表格结构化字段表（标签→值列表），用于「真缺失 / 假缺失」交叉校验")
    reportCandidates: dict = Field(default={}, description="报告字段候选表（目标字段 → 候选值/页码/来源 + 预装配的人员、仪器、标准数组 + 覆盖率），供结构化抽取做「映射式」抽取")
    reportTableRows: str = Field(default="", description="报告表格行记录（表格网格还原的一行一条结构化记录，带页码与列名），供一致性审核按行归属判定字段，避免文本层行拼接误配")
    extractionQuality: dict = Field(default={}, description="报告抽取质量报告（页级质量信号、可疑页清单、空槽回填情况），用于判定空项/缺失是否为抽取残缺导致")
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（每项含 fileIndex/fileName/fileText/hasText/error，顺序与 orginfiles 一致）")
    limsEquipmentData: dict = Field(default={}, description="仪器设备审核前专用获取的 LIMS 仪器设备数据（仪器设备列表及检定有效期）")
    limsEquipmentStatus: dict = Field(default={}, description="LIMS 仪器台账取数状态（status: ok|empty|error，message: 失败原因），非 ok 时仪器设备审核不判超期、结论为待确认")
    # ---- 报告入库（知识库 + 数据库） ----
    reportId: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    reportNo: str = Field(default="", description="报告编号（由编号抽取节点统一产出，后续节点统一使用该变量代表报告编号）")
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果对象（reportNo/entrustNo/taskNo/sampleNo，由 number_extract 产出）")
    reportNoConflict: bool = Field(default=False, description="报告编号是否冲突：抽取结果中存在多个不同报告编号时为 True")
    reportNoCandidates: List[str] = Field(default=[], description="报告编号候选值列表（归一化去重后保留原文，按出现顺序）")
    reportNoConflictMessage: str = Field(default="", description="报告编号冲突说明，如「报告编号存在多个不同值：A、B」")
    numberExtractStatus: dict = Field(default={}, description="编号抽取状态（number_extract 产出）：{status: ok|empty|failed, message, source(candidates/llm/mixed), numberCount}，供下游区分「报告没填」与「抽取失败」")
    structuredExtractStatus: dict = Field(default={}, description="报告结构化抽取状态（structured_extract 产出）：{status: ok|empty|failed, message, filledFields, candidateCoverage, evidenceIssues}，evidenceIssues 为候选编号回填被拒绝/忽略的留痕（编号不存在/编号属于其它字段/数组字段被标量覆盖），供下游区分「报告没填」与「抽取失败」并识别需人工确认的字段")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="原始记录侧编号抽取结果（按文件分组，一份原始记录一条：fileIndex/fileName/fileDataNo，fileDataNo 含 originNo/reportNo/entrustNo/taskNo/sampleNo，由 record_origin_no_extract 产出）")
    reportData: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    reportDataMeta: dict = Field(default={}, description="结构化字段回验结果（字段路径 → 值是否能在原文逐字命中、所在页码），用于识别抽取错配/幻觉，供审核降级待确认")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表")
    dbStoreResult: dict = Field(default={}, description="报告结构化数据存入数据库的结果")
    # ---- 报告专业抽取（编号抽取结果，标准/封面已合并入 reportData） ----
    entrustNo: str = Field(default="", description="委托编号（由编号抽取节点统一产出）")
    taskNo: str = Field(default="", description="任务编号（由编号抽取节点统一产出）")
    sampleNo: str = Field(default="", description="样品编号（由编号抽取节点统一产出）")
    # originNo 已移除：原始记录编号按文件分组存放于 originNoData[].fileDataNo.originNo
    # ---- 编码规则 ----
    codingRulesText: str = Field(default="", description="从知识库编码规则库检索到的编码规则原文（按业务类型）")
    codingRuleStatus: dict = Field(default={}, description="编码规则获取过程状态：业务类型、通道1是否配置、规则来源等")
    # ---- 委托单/原始记录入库（知识库 + 数据库，以 reportId 关联） ----
    entrustData: dict = Field(default={}, description="委托单结构化数据（由委托单基础数据抽取节点从委托单文件全文抽取；标准字段：engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate），为空表示未抽取到委托单数据")
    entrustTexts: str = Field(default="", description="委托单全文文本（委托单数据提取节点产出；长文本为 /tmp 缓存引用，读取用 read_doc_text 还原全文）")
    entrustExtractStatus: dict = Field(default={}, description="委托单文件提取/抽取状态：{status: ok|empty|error|invalid|no_file, message, charCount, missingFields}，用于区分文件解析失败、文本为空、抽取无效与正常")
    InvalidEntrust: str = Field(default="", description="委托单有效性标记（JSON 字符串）：{\"status\":\"0\",\"message\":\"正常\"} 委托单正常；{\"status\":\"1\",\"message\":\"未获取到委托单文件\"} 未获取到委托单（LIMS 接口调用失败 / 接口未返回任何委托单数据）；{\"status\":\"2\",\"message\":\"委托单无效\"} 有返回数据但不可用（数据全空、字段全为占位符，或缺少必填字段 工程名称、委托单位、委托日期、检测项目 之一）。由委托单获取(LIMS)节点输出；status 为 1 或 2 时委托单相关一致性维度仍全量列出固定字段明细，取值标注「未获取到委托单文件/委托单无效」，结论待确认")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="原始记录基础数据抽取结果（按文件分组，一份原始记录一条：fileIndex/fileName/fileData；不做跨文件合并）")
    standardCodes: list = Field(default=[], description="标准编号列表（由报告标准数据组装节点从 reportData 的标准数组提取，按归一化编号去重保序），供标准数据获取(LIMS)使用")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录存入知识库的文档列表（按文件分组：fileIndex/fileName/libraryId）")
    # ---- 基础信息审核 ----
    rptContextAudit: str = Field(default="", description='报告文档内容格式审核 + 报告上下文一致性审核的合并结果（JSON 字符串：{"label":"报告基础信息审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"审核项（13 类：格式审核 11 类 + 上下文一致性 编号不一致/字段不一致）","reviewValue":"命中=该审核项下全部具体结果；未命中=未发现","subStatus":"通过/不通过/待确认","summary":"命中=发现N处…需修订后复核；未命中=未发现该类问题"}]}；13 类审核项固定全量列出、index 顺序固定；顶层 status 取值为 通过/不通过/待确认：任一行命中即不通过，无命中但有任一行待确认则为待确认，全部通过才为通过；context_audit 先写入原始上下文结论，汇总节点覆盖写入合并结果）')
    # ---- 多源数据审核 ----
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（JSON 字符串：label=委托单样品信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）：按 10 个样品信息固定字段（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）对报告/原始记录/委托单三方逐份比对，details 按「原始记录份数 × 字段」平铺；任一方整份数据缺失时该子项取值写「报告/原始记录/委托单文件不存在」并判待确认（数据缺失无法比对），字段级缺失写「未提取到」判待确认，三方均无该字段则不产出该项")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（JSON 字符串，label=报告日期逻辑性审核；字段：status(通过/不通过，取各条最差；规则因日期缺失无法执行时跳过并按通过处理，不产生待确认) + details[{index 全局连续序号,reviewContent(日期逻辑规则名称),reviewValue(实际日期对，来源于原始记录时标注「原始记录《文件名》」),subStatus(通过/不通过),summary(不通过原因/通过说明)}]；拿报告日期逐份与各份原始记录日期比对，明细按序号连续拼接，仅两端日期都可解析的规则才输出）")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；details 全量含通过项，subStatus 取值为 通过/不通过/待确认，reviewValue/summary 不标注日期来源；无原始记录时为空字符串）")
    # ---- 合规性审核 ----
    # ---- 封面抽取 ----
    coverData: dict = Field(default={}, description="报告封面抽取结果（判定为封面时含 isCover/coverMessage 及各封面字段；无封面时为空字典，封面字段不参与任何审核）")
    coverStatus: dict = Field(default={}, description="报告封面抽取状态（ok/no_cover/skipped/error、字段数、判定来源与规则证据）")
    # ---- LIMS 封面取数 ----
    limsCoverData: dict = Field(default={}, description="LIMS 系统返回的封面数据（经 lims_http_request_test_v1 / lims_http_request_prod_v1（按 LIMS_ENV 选择） type=3 获取并字段化）")
    coverLimsStatus: dict = Field(default={}, description="LIMS 封面取数状态（ok/empty/error、错误信息、耗时）")
    limsSealData: List[str] = Field(default=[], description="报告印章文本列表（经 lims_http_request_test_v1 / lims_http_request_prod_v1（按 LIMS_ENV 选择） type=6 获取，形如 [\"CNAS检验\",\"湘SJC材乙2019-002\",\"CMA\"]）")
    limsSealStatus: dict = Field(default={}, description="LIMS 报告印章取数状态：{status: ok|empty|error, message, count, elapsedMs}，用于区分接口失败与无印章")
    # ---- 资质审核 ----
    qualifScopeData: dict = Field(default={}, description="机构资质范围数据（来源：资源库 qualif_param 数据库，经资质检索工作流获取）")
    qualifScopeStatus: dict = Field(default={}, description="资质范围获取状态（ok/empty/error、行数、错误信息）")
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果（{label: 审核项名称, status: 通过/不通过/待确认, details: [{index, reviewContent: 领域/检测项目/检测参数, reviewValue: LIMS 报告印章值, subStatus: 通过/不通过/待确认, summary: 说明}]}）")
    # ---- 长文档分片扫描（全文只读一遍，替代整篇截断入模） ----
    docChunkCacheKey: str = Field(default="", description="长文档分片缓存键（报告全文 md5 前 16 位），分片正文落在 /tmp 缓存文件，避免大文本进入图状态")
    docChunkCount: int = Field(default=0, description="报告全文切分出的分片总数")
    docBatchCount: int = Field(default=0, description="分片扫描批次总数（每批并发处理若干分片）")
    docPageCount: int = Field(default=0, description="报告总页数（按页标记解析或按字符估算）")
    docSliceStats: dict = Field(default={}, description="分片统计信息：total_chars/page_count/page_source/chunk_count/batch_count/skipped_chunks 等")
    chunkIssues: List[dict] = Field(default=[], description="分片扫描产出的问题候选清单（每项含 chunk_id/pages/field/summary/type/scope/match），供格式审核与上下文一致性审核消费，不再整篇入模")
    scanCoverage: dict = Field(default={}, description="分片扫描覆盖情况：total_chars/covered_chars/total_chunks/scanned_chunks/failed_chunks/skipped_chunks/truncated/mode")
    # ---- 证据复核（结论-依据一致性校验） ----
    guardReport: str = Field(default="", description="证据复核留痕（JSON 字符串：stats 统计 + actions 逐条动作[field/type/match/action/rule/reason] + clusters 全文聚类结果），record 保留/降级/驳回三态")
    guardStats: dict = Field(default={}, description="证据复核统计（total/kept/downgraded/rejected/clusterFields/reportChars），供画布快速查看复核效果")
    # ---- 最终汇总 ----
    # ---- 工作流结束节点输出（历史上与资源库 Report_Approval2_R 对齐，现已按需求收敛，资源库侧不再同步） ----
    totalResult: str = Field(default="", description="审核结果总述（正常链路：四类审核总结论 + 类/处统计 + 编号冲突/未完成维度提示；入参阶段 lyName 为空时写入「入参校验未通过：未获取到领域名称…」并直接终止流程）")
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptNoAudit: str = Field(default="", description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary]）")
    originNoAudit: str = Field(default="", description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核；字段：fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[index,reviewContent,reviewValue,subStatus,summary]}] + status(通过/不通过/待确认)，不含 reason 与每份文件级 status）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条到报告清单检索，单文件内去重、不跨文件汇总/补全；同号名称不同、同号年代号不同、同名不同号判不一致；报告中未标注该标准（数据缺失无法比对）判待确认；报告多出的标准不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（JSON 字符串，由标准数据获取(LIMS)节点产出；label=标准有效性审核 + status(通过/不通过/待确认) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary]；standardStatus=0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；全部有效→通过，任一无效→不通过，LIMS 无数据→通过且 details 为空）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus(通过/不通过/待确认),summary(不通过/待确认原因)]；details 保留不通过项与待确认项、index 从 1 连续，无顶层 summary、无 fileItem 分组；多份原始记录的同一样品+检测参数合并取值；无原始记录时 originReviewValue 留空、重算值写入 summary；结果行抽取不到、两侧取值无法按数值比对、单侧缺失等待确认情形判待确认）")
    rptContentAudit: str = Field(default="", description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    originContextAudit: str = Field(default="", description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「名称（编号）」),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致/待确认),summary}]}]；以原始记录侧为主侧逐份核对，文件内去重、不跨文件去重；报告有而原始记录没有的仪器不判定、不输出；原始记录侧无仪器时该份通过）")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（JSON 字符串：label=仪器有效性审核 + status(通过/不通过/待确认) + details[{index,reviewContent(仪器名称（仪器编号）),checkDate(检测日期),validityDate(检定有效期),subStatus(有效/无效/空串，空串=未取得检定结论),summary}]；由仪器获取(LIMS)节点按 LIMS 台账逐台生成，以报告侧 equipmentCodes 为主键逐台生成：仅「无效」计入不通过；LIMS 接口失败、部分或全部设备未返回检定数据、状态非空但无法识别时，该台明细 subStatus 为空字符串（不给结论），summary 为「LIMS 台账未提供检定状态」/「LIMS系统未返回有效检定数据」，空结论不计入不通过（不阻断），失败原因同时记录运行日志）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧判定依据标准文本),originReviewValue(原始记录侧判定依据标准文本),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条检索报告判定依据，单文件内去重、不跨文件汇总/补全；报告无「判定依据」栏或栏值为「/」等占位符 → 不进行比对、不出明细；报告有栏但值为空、原始记录无法抽取 → 判待确认（数据缺失无法比对）；报告多出的判定依据不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（JSON 字符串：label=委托单样品信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    originTepAudit: str = Field(default="", description='原始记录温湿度逻辑性审核结果（JSON 字符串：{"label":"温湿度逻辑性审核","status":"通过/不通过","fileItem":[{"fileIndex":序号,"fileName":原始记录文件名称,"itemStatus":"通过/不通过","details":[{"index":序号,"tempActual":实际值（含单位）,"tempRequired":标准要求值,"subStatus":"通过/不通过","summary":说明}]}]}；按原始记录文件逐份审核，顶层 status 取各份最差，温度与湿度各占一条 detail')
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未上传原始记录（此时不含 fileItem 键）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"a.pdf\",\"itemStatus\":\"0\",\"itemMessage\":\"\"}]} 已获取到原始记录文件。顶层 status 只表达「有没有拿到文件」：0=已获取 / 1=未获取到；文件有效性只看子项 itemStatus：0=正常 / 1=无效（全部无效同样是 status=0 + 全部 itemStatus=1），itemMessage 仅在 itemStatus=1 时给出原因（如「原始记录无效」），正常情况下为空串。由原始记录侧抽取汇聚节点 / 原始记录内容格式审核输出")
    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告正常（有可读正文，且文本长度达标或结构化有内容）；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 入参未传报告文件；{\"status\":\"2\",\"message\":\"报告文件无效\"} 报告存在但无可读正文或内容不足。由入参校验 / 报告侧抽取汇聚节点 / 报告文档内容格式审核输出")
    # ---- 对外输出分组（由输出分组节点组装，GraphOutput 直接取用） ----
    rptReview: RptReviewGroup = Field(default_factory=RptReviewGroup, description="报告审核分组（对外输出）")
    originReview: OriginReviewGroup = Field(default_factory=OriginReviewGroup, description="原始记录审核分组（对外输出）")
    entrustReview: EntrustReviewGroup = Field(default_factory=EntrustReviewGroup, description="委托单审核分组（对外输出）")


class GraphInput(BaseModel):
    """工作流输入"""
    reportfiles: ReportFileList = Field(default=[], description="待审核的检测报告文件数组（必填；一份报告可拆成多份文件上传，按上传顺序拼接；缺失由入参校验节点拦截并终止）")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（可为空数组，未传或传一份无效记录表示无有效原始记录）")
    entrustfiles: Optional[File] = Field(default=None, description="委托单文件（**必传**，单文件；缺失由入参校验节点写入 InvalidEntrust=「未获取到委托单」并继续流程）")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 系统环境配置（**非必填**，字符串，默认 None）：如 test=测试环境 / prod=生产环境；**生效优先级：本入参 > 环境变量 LIMS_ENV > assets/runtime_env.json > prod**（入参为空时完全回退环境变量链路），生效值由入参校验节点解析后写入 limsEnvResolved 并随输出返回；非法取值按 prod 处理并记 ERROR 日志")
    lyName: Optional[str] = Field(default=None, description="领域名称（必填，缺失由入参校验节点拦截并终止）")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）：可传中划线写法（如「土工-击实」），图入口的「入参预处理」节点会把 `-` 替换为 `/` 后往下传")


class ParamNormalizeInput(BaseModel):
    """入参预处理节点输入"""
    testName: Optional[str] = Field(default=None, description="开始节点传入的检测/试验名称原始值（可能含中划线 `-`）")


class ParamNormalizeOutput(BaseModel):
    """入参预处理节点输出"""
    testName: Optional[str] = Field(default=None, description="规范化后的检测/试验名称：中划线 `-` 已替换为 `/`（同名回写全局 testName，供下游节点直接使用）")


class GraphOutput(BaseModel):
    """工作流输出（7 个顶层变量：4 个特殊字段 + 3 个审核分组）

    - 报告侧「rpt 开头 + Audit 结尾」的 7 个变量（对外统一为 JSON 字符串；rptDataAudit 暂不纳入）→ rptReview
    - 原始记录侧「origin 开头 + Audit 结尾」的 6 个变量 → originReview
    - 委托单侧「entrust 开头 + Audit 结尾」的变量 → entrustReview
    - totalResult / InvalidRpt / InvalidOrigin / InvalidEntrust 无分组归属，保留顶层
    """

    totalResult: str = Field(default="", description="审核结果总述（正常链路：四类审核总结论 + 类/处统计 + 编号冲突/未完成维度提示；入参阶段 lyName 为空时写入「入参校验未通过：未获取到领域名称…」并直接终止流程）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未获取到原始记录（不含 fileItem 键）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"a.pdf\",\"itemStatus\":\"0\",\"itemMessage\":\"\"}]} 已获取到原始记录文件（顶层 0=已获取 / 1=未获取到；文件有效性看子项 itemStatus：0=正常 / 1=无效）")
    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告正常；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 未传报告文件；{\"status\":\"2\",\"message\":\"报告文件无效\"} 报告无效")
    InvalidEntrust: str = Field(default="", description="委托单有效性标记（JSON 字符串）：{\"status\":\"0\",\"message\":\"正常\"} 委托单正常；{\"status\":\"1\",\"message\":\"未获取到委托单文件\"} 未获取到委托单（LIMS 接口失败 / 接口未返回任何委托单数据）；{\"status\":\"2\",\"message\":\"委托单无效\"} 有返回数据但不可用（数据全空 / 字段全为占位符 / 缺必填字段），status 为 1 或 2 时三个一致性维度仍按固定字段全量列出明细（基础信息 5 项、检测项目参数 2 项、样品信息 10 项），取值标注「未获取到委托单文件/委托单无效」，结论统一待确认")
    rptReview: RptReviewGroup = Field(default_factory=RptReviewGroup, description="报告审核分组（报告侧全部审核结果）")
    originReview: OriginReviewGroup = Field(default_factory=OriginReviewGroup, description="原始记录审核分组（原始记录侧全部审核结果）")
    entrustReview: EntrustReviewGroup = Field(default_factory=EntrustReviewGroup, description="委托单审核分组（委托单侧全部审核结果）")
    limsEnvResolved: str = Field(default="", description="本次请求实际生效的 LIMS 环境（test / prod）：由入参校验节点按「入参 limsEnv > 环境变量 LIMS_ENV > assets/runtime_env.json > prod」解析后写入，用于确认本次取数走的是测试还是生产接口")


# ---------------- 节点独立出入参定义 ----------------

class InputValidateInput(BaseModel):
    """入参校验节点输入"""
    reportfiles: ReportFileList = Field(default=[], description="待审核的检测报告文件数组（用于入参校验：仅校验数组是否为空；不再限制份数上限与单份文件 url）")
    entrustfiles: Optional[File] = Field(default=None, description="委托单文件（用于入参校验：是否传入且 url 去空格非空；单文件）")
    lyName: Optional[str] = Field(default=None, description="领域名称（用于入参校验：去空格后是否为空）")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 系统环境配置（本节点据此解析本次请求实际生效的取数环境，并写入 limsEnvResolved 留痕）")


class InputValidateOutput(BaseModel):
    """入参校验节点输出"""
    inputValid: bool = Field(default=True, description="入参校验是否通过（仅 lyName 去空格非空 为通过；reportfiles/entrustfiles 缺失只写标记不终止）；仅用于图内条件边路由，不对外输出")
    InvalidRpt: str = Field(default="", description="报告文件为空时写入的报告有效性标记（JSON 字符串：{\"status\":\"1\",\"message\":\"未获取到报告文件\"}，status 取值：0=正常 / 1=未获取到报告文件 / 2=报告文件无效），空串表示该项通过")
    InvalidEntrust: str = Field(default="", description="委托单文件为空时写入的委托单有效性标记（JSON 字符串：{\"status\":\"0\",\"message\":\"未获取到委托单\"}），空串表示该项通过")
    totalResult: str = Field(default="", description="领域名称为空时写入的终止提示（「入参校验未通过：未获取到领域名称…，已终止工作流」），空串表示该项通过")
    limsEnvResolved: str = Field(default="", description="本次请求实际生效的 LIMS 环境（test / prod）：按「入参 limsEnv > 环境变量 LIMS_ENV > assets/runtime_env.json > prod」解析，供全部 LIMS 取数节点与工作流输出共用")


class StagePassOutput(BaseModel):
    """透传节点统一输出模型。

    透传节点（stage_*_split / stage_*_link / stage_*_sync / join_*）不产生业务数据；
    但 LangGraph 1.0 以「返回类型的注释键集合」判定节点返回值合法性，空模型会被判为
    非法返回值（InvalidUpdateError），因此保留一个占位字段。
    `stage` 不在 GlobalState 中，写入时会被图按输出键过滤，不会污染全局状态。
    """

    stage: str = Field(default="", description="透传节点标识（仅用于满足图节点返回值约束，不写入全局状态）")


class StageSourceSplitInput(BaseModel):
    """源数据提取节点输入（报告/原始记录抽取前的分发点）"""
    reportfiles: ReportFileList = Field(default=[], description="检测报告文件数组（源数据提取后由报告数据提取节点合并处理）")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（源数据提取后由原始记录数据提取节点处理）")



class ExtractInputsInput(BaseModel):
    """报告数据提取节点输入"""
    lyName: str = Field(default="", description="领域名称")
    testName: str = Field(default="", description="检测项目名称")
    reportfiles: ReportFileList = Field(default=[], description="检测报告文件数组（入参校验已保证非空；多份文件按上传顺序拼接成一份完整报告）")


class ExtractInputsOutput(BaseModel):
    """报告数据提取节点输出"""
    reportText: str = Field(default="", description="报告全文文本")
    reportLibrary: list = Field(default=[], description="报告存入知识库的文档ID列表")
    reportId: str = Field(default="", description="报告侧关联键（按报告文本生成的确定性ID），作为后续报告侧/原始记录侧分支共用的关联键")
    reportTableFields: dict = Field(default={}, description="报告表格结构化字段表（标签→值列表），供格式审核判定内容空缺是否为版式/抽取导致")
    reportCandidates: dict = Field(default={}, description="报告字段候选表（目标字段→候选值/页码/来源，含人员/仪器/标准预装配数组与覆盖率），供结构化抽取与审核三态判定使用")
    extractionQuality: dict = Field(default={}, description="报告抽取质量报告（页级质量信号、可疑页清单、空槽数、已回填数），供格式审核对低质量页结论降级复核")
    reportPartsStatus: dict = Field(default={}, description="报告分册合并状态（partCount/continuityOk/verify/message/parts），仅记录留档，供排查分册分页情况")
    reportTableRows: str = Field(default="", description="报告表格行记录（按表格网格还原的一行一条结构化行记录，带页码/列名，字符上限受控），供一致性审核按行归属判定字段，避免文本层行拼接把相邻两行单元格值当成同一字段")


class OriginInputExtractInput(BaseModel):
    """原始记录数据提取节点输入"""
    lyName: str = Field(default="", description="领域名称")
    testName: str = Field(default="", description="检测项目名称")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（可空数组）")


class OriginInputExtractOutput(BaseModel):
    """原始记录数据提取节点输出"""
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（fileName=文件名称，fileText=该文件提取出的全文或 cache:// 引用；失败文件保留占位并置 hasText=false）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录存入知识库的文档列表（按文件分组：fileIndex/fileName/libraryId，一份原始记录一条）")


class LimsFetchInstrumentInput(BaseModel):
    """仪器获取(LIMS)节点输入"""
    checkDate: str = Field(default="", description="检测日期（YYYY-MM-DD），来自报告仪器数据组装节点的 checkDate（取值链 detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期）")
    equipmentCodes: List[str] = Field(default=[], description="仪器编号列表，来自报告仪器数据组装节点的 equipmentCodes（报告 equipment[].no 去重）")
    equipmentList: List[Dict[str, str]] = Field(default=[], description="报告侧仪器清单（每项 {name 仪器名称, no 仪器编号}，来自报告仪器数据组装节点的 equipmentList）：明细 reviewContent 的名称取「报告侧名称优先、LIMS 台账名称兜底」；为空时按旧行为仅用 LIMS 台账名称")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 环境（工作流入参，为空则回退环境变量链路），决定调用 lims_http_request_test_v1 还是 lims_http_request_prod_v1")


class LimsFetchInstrumentOutput(BaseModel):
    """LIMS 仪器数据获取节点输出"""
    rptDevAudit: str = Field(..., description="仪器有效性审核结果（JSON 字符串：label=仪器有效性审核 + status(通过/不通过/待确认) + details[{index,reviewContent(仪器名称（仪器编号）),checkDate(入参检测日期),validityDate(LIMS measureValidityDate 归一),subStatus(LIMS measureStatus 归一为有效/无效/待确认),summary}]；LIMS 返回数组一台设备一条明细，任一无效即不通过；无无效但任一台未取得检定状态（待确认）时整体为待确认；无数据或接口失败判待确认（不再按通过处理））")


class LimsFetchStandardInput(BaseModel):
    """标准数据获取(LIMS)节点输入"""
    checkDate: str = Field(default="", description="检测日期（YYYY-MM-DD，由报告标准数据组装节点按 detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期 取值链从 reportData 归一产出）")
    standardCodes: List[str] = Field(default=[], description="标准编号列表（由报告标准数据组装节点从报告标准数组提取，去重保序）")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 环境（工作流入参，为空则回退环境变量链路），决定调用 lims_http_request_test_v1 还是 lims_http_request_prod_v1")


class LimsFetchStandardOutput(BaseModel):
    """标准数据获取(LIMS)节点输出"""
    rptStdAudit: str = Field(..., description="标准有效性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(中文状态),subStatus(有效/无效),summary]）；LIMS 台账每项标准一条明细，0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；LIMS 无数据→通过且 details 为空")


class NumberExtractInput(BaseModel):
    """编号抽取节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    reportCandidates: dict = Field(default={}, description="报告字段候选表（上游确定性解析的编号候选值），四类编号全部命中时直接取值、不调用大模型")


class NumberExtractOutput(BaseModel):
    """编号抽取节点输出"""
    reportNo: str = Field(default="", description="报告编号（从编号抽取结果中取首个报告编号值），供后续节点统一作为报告编号使用")
    entrustNo: str = Field(default="", description="委托编号（取首个非空值）")
    taskNo: str = Field(default="", description="任务编号（取首个非空值）")
    sampleNo: str = Field(default="", description="样品编号（取首个非空值）")
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果对象（reportNo/entrustNo/taskNo/sampleNo）")
    reportNoConflict: bool = Field(default=False, description="报告编号是否冲突：抽取结果中存在多个不同报告编号时为 True")
    reportNoCandidates: List[str] = Field(default=[], description="报告编号候选值列表（归一化去重后保留原文，按出现顺序）")
    reportNoConflictMessage: str = Field(default="", description="报告编号冲突说明，如「报告编号存在多个不同值：A、B」")
    numberExtractStatus: dict = Field(default={}, description="编号抽取状态：{status: ok|empty|failed, message, source(candidates/llm/mixed), numberCount}，供下游区分「报告没填」与「抽取失败」（字段名与并行分支输出保持唯一，避免并行写冲突）")


class StructuredExtractInput(BaseModel):
    """报告结构化数据抽取节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportCandidates: dict = Field(default={}, description="字段候选表（目标字段→候选值/页码/来源 + 预装配数组），抽取时优先在此表中选值，避免模型在碎片里猜配对")
    reportTableRows: str = Field(default="", description="报告表格行记录（一行一条、带页码与列名），优先用于仪器/人员等表格字段的名称-编号同行配对，避免文本层跨行错配")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    reportId: str = Field(default="", description="报告业务ID（由报告数据提取节点产出，报告侧/原始记录侧分支共用的关联键）")
    reportNo: str = Field(default="", description="报告编号（统一变量，由编号抽取节点产出）")
    entrustNo: str = Field(default="", description="委托编号（编号抽取节点产出）")
    taskNo: str = Field(default="", description="任务编号（编号抽取节点产出）")
    sampleNo: str = Field(default="", description="样品编号（编号抽取节点产出）")
    extractionQuality: dict = Field(default={}, description="上游报告抽取质量报告（可疑页/空槽未核实等），用于识别抽取残缺并标注抽取状态")


class StructuredExtractOutput(BaseModel):
    """报告基础数据抽取节点输出"""
    reportData: dict = Field(..., description="从报告中抽取的审核所需结构化数据（基础信息+检测依据标准，不含封面）")
    dbStoreResult: dict = Field(default={}, description="报告结构化数据存入数据库 report_records 表的结果（含数据库记录ID）")
    reportDataMeta: dict = Field(default={}, description="字段级回验结果：每个抽取值是否能在原文逐字命中、命中所在页码，用于识别错配/幻觉")
    structuredExtractStatus: dict = Field(default={}, description="结构化抽取状态：{status: ok|empty|failed, message, filledFields, candidateCoverage, evidenceIssues}，供下游区分「报告没填」与「抽取失败」，evidenceIssues 为候选编号回填被拒绝/忽略的留痕（字段名与并行分支输出保持唯一，避免并行写冲突）")


class CoverExtractInput(BaseModel):
    """报告封面抽取节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class CoverExtractOutput(BaseModel):
    """报告封面抽取节点输出"""
    coverData: dict = Field(..., description="封面抽取结果：**判定为封面才有内容**（isCover/coverMessage 及 reportNo/engName/entrustUnit/sampleName/sampleNo/testCategory/issueDate/testUnit 等字段）；判定为非封面时为空字典 {}（不抽取任何字段，含报告编号）")
    coverStatus: dict = Field(..., description="封面抽取状态：{status: ok|no_cover|skipped|error, message, fieldCount, hasCover(是/否), hasCoverSource(model|model_recheck|model_uncertain|fallback|single_page_guard), recheckUsed(是否二次复核), candidatePages(候选页号), pageCount(总页数), judge{candidatePage/ruleScore/ruleVerdict/positives/negatives/reason/recheck/ruleFillFields(文首标题块规则回填的字段)}}；hasCoverSource=single_page_guard 表示整份报告仅 1 页且该页为「表头+正文」合一的完整报告，不存在独立封面页，判无封面（不调用大模型、不抽字段、不触发 LIMS 封面取数与封面审核）")
    hasCover: str = Field(..., description="封面判定结果（是/否）：由本节点按页择优送模自行判定（目录/声明/正文页被规则反向证据压低，冲突时二次复核）；为否时 coverData 为空且下游 LIMS 封面取数/封面审核整块跳过，供下游文档分片/格式审核使用")


class CoverLimsFetchInput(BaseModel):
    """LIMS 封面获取节点输入"""
    reportNo: str = Field(default="", description="报告编号（来自上游编号抽取节点 number_extract，节点内映射为 LIMS 请求体 reportCode）")
    hasCover: Optional[str] = Field(default=None, description="是否有封面页（是/否）：取值为报告封面抽取节点的判定结果；为否时直接跳过，不调用 LIMS 封面接口")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 环境（工作流入参，为空则回退环境变量链路），决定调用 lims_http_request_test_v1 还是 lims_http_request_prod_v1")


class CoverLimsFetchOutput(BaseModel):
    """LIMS 封面获取节点输出"""
    limsCoverData: dict = Field(..., description="LIMS 响应 data 对象（扁平：archivesName/engNameNew/entrustUnit/issueDate/reportCode/sampleName），无数据时为 {}；取数成功且返回其它封面字段但 reportCode 为空时，用查询入参 reportCode 回填")
    coverLimsStatus: dict = Field(..., description="取数状态：{status: ok|empty|error|skipped, message, reportCode, requestPayload, elapsedMs, fieldCount, requestId}")


class ReportSealFetchInput(BaseModel):
    """报告印章获取(LIMS)节点输入"""
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果对象（reportNo/entrustNo/taskNo/sampleNo，由 number_extract 产出）")
    limsEnv: Optional[str] = Field(default=None, description="LIMS 环境（工作流入参，为空则回退环境变量链路），决定调用 lims_http_request_test_v1 还是 lims_http_request_prod_v1")


class ReportSealFetchOutput(BaseModel):
    """报告印章获取(LIMS)节点输出"""
    limsSealData: List[str] = Field(..., description="报告印章文本列表，形如 [\"CNAS检验\",\"湘SJC材乙2019-002\",\"CMA\"]")
    limsSealStatus: dict = Field(default={}, description="印章取数状态：{status: ok|empty|error, message, count, elapsedMs}；error 表示接口失败，empty 表示接口正常但无印章数据")


class AuxStructuredExtractInput(BaseModel):
    """原始记录基础数据抽取节点输入（基础数据 + 仪器清单）"""
    reportId: str = Field(default="", description="报告业务ID（关联键，由编号抽取节点产出，并行分支共用）")
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（优先复用已解析内容；为空表示未上传）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录存入知识库的文档列表（按文件分组），某份文本为空时按同一 fileIndex 取 libraryId 兜底")


class AuxStructuredExtractOutput(BaseModel):
    """原始记录基础数据抽取节点输出（基础数据 + 仪器清单）"""
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据抽取结果（按文件分组，一份原始记录一条：fileIndex/fileName/fileData；不合并）")
    reportId: str = Field(default="", description="报告业务ID（与 originBaseData 同级，不再写入 fileData 内部）")


class CoverAuditInput(BaseModel):
    """封面内容审核节点输入"""
    hasCover: Optional[str] = Field(default=None, description="是否有封面页（是/否）：为否（或空）时本节点直接短路，不比对任何字段、输出空字符串")
    coverData: dict = Field(default={}, description="报告封面抽取结果（details 明细行的来源：仅取实际抽到的字段；无封面时为空字典）")
    limsCoverData: dict = Field(default={}, description="LIMS 响应 data 对象（扁平 6 字段）；为空表示 LIMS 未取到封面数据，整体结论输出空字符串")


class CoverAuditOutput(BaseModel):
    """封面内容审核节点输出"""
    rptCoverAudit: str = Field(..., description="封面内容审核结果（JSON 字符串，label=报告封面审核；status(通过/不通过/待确认) + details 只列 coverData 实际抽取到的字段、不论一致/不一致/空结论都保留[index,reviewContent(字段中文名),reviewValue(LIMS 值),rptReviewValue(封面值),subStatus(一致/不一致/待确认),summary]；未抽到的字段不作为审核项，limsCoverData 为空或报告未抽到封面字段时整体判待确认）")


class FormatAuditInput(BaseModel):
    """文档内容格式审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    hasCover: Optional[str] = Field(default=None, description="是否有封面页（是/否）：取值为报告封面抽取节点的判定结果，为是时格式审核范围不含封面，封面由封面审核节点单独审核")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    reportData: dict = Field(default={}, description="从报告文件中提取的结构化数据（封面关键字段的实际来源）")
    chunkIssues: List[dict] = Field(default=[], description="分片扫描产出的问题候选清单（非空时进入分片模式，不再整篇入模）")
    scanCoverage: dict = Field(default={}, description="分片扫描覆盖情况（用于向审核结论透出全文覆盖度）")
    reportTableFields: dict = Field(default={}, description="报告表格结构化字段表（标签→值列表）：结构化有值而文本层为空时判为版式/抽取问题，不误判字段缺失")
    reportCandidates: dict = Field(default={}, description="报告字段候选表（目标字段→候选值/页码/来源 + 覆盖率）：用于「真缺失 / 不可读 / 映射缺陷」三态判定")
    extractionQuality: dict = Field(default={}, description="报告抽取质量报告（页级质量信号、可疑页清单、空槽回填情况）：可疑页上的空项/缺失类结论降为待确认，避免抽取残缺被当成报告漏填")
    InvalidRpt: str = Field(default="", description="上游已定稿的报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：本节点仅在为空时兜底判定，为 \"1\" 时原样透传，避免把「未获取到报告文件」降级成「报告文件无效」")


class FormatAuditOutput(BaseModel):
    """报告文档内容格式审核节点输出（含错别字与语言逻辑审核）"""
    rptContentAudit: str = Field(..., description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    InvalidRpt: str = Field(..., description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告存在且解析出有效内容；{\"status\":\"2\",\"message\":\"报告文件无效\"} 报告存在但解析失败/无可读正文；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 上游已定稿为「未传报告文件」，原样透传不再降级为无效")


class OriginFormatAuditInput(BaseModel):
    """原始记录内容格式审核节点输入"""
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（fileText 为全文或 cache:// 引用，fileName 用于回填审核结果的 fileName）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据抽取结果（按文件分组，供模型参考基本信息；逐份审核）")
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    testName: Optional[str] = Field(default=None, description="检测项目名称（工作流输入参数）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（由原始记录侧抽取汇聚节点定稿）：status=1 表示未获取到原始记录，本节点不做审核、直接输出空结论并原样透传；status=0 表示已获取到文件，本节点按 fileItem.itemStatus 剔除无效文件（itemStatus=1）后审核剩余有效文件")


class OriginFormatAuditOutput(BaseModel):
    """原始记录内容格式审核节点输出"""
    originContextAudit: str = Field(..., description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')
    InvalidOrigin: str = Field(..., description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未上传原始记录（此时不含 fileItem 键）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"a.pdf\",\"itemStatus\":\"0\",\"itemMessage\":\"\"}]} 已获取到原始记录文件。顶层 status 只表达「有没有拿到文件」（0=已获取 / 1=未获取到）；文件有效性只看子项 itemStatus（0=正常 / 1=无效），全部无效同样是 status=0 + 全部 itemStatus=1，itemMessage 仅在 itemStatus=1 时给出原因")


class ContextAuditInput(BaseModel):
    """上下文一致性审核节点输入"""
    reportText: str = Field(..., description="报告全文文本")
    reportData: dict = Field(default={}, description="报告中抽取的关键结构化数据")
    chunkIssues: List[dict] = Field(default=[], description="分片扫描产出的问题候选清单（非空时进入分片模式，仅消费 scope=context 的条目）")
    scanCoverage: dict = Field(default={}, description="分片扫描覆盖情况（用于向审核结论透出全文覆盖度）")
    extractionQuality: dict = Field(default={}, description="报告抽取质量报告（含多列表格页清单）：表格页上的错位/序号/重复页类结论降级或剔除，避免文本层行拼接伪影被当成报告问题")
    reportTableRows: str = Field(default="", description="报告表格行记录（一行一条、带页码与列名）：作为「行/单元格」归属依据随审核输入送模型，优先于文本层行拼接")
    reportPartsStatus: dict = Field(default={}, description="报告分册合并状态（parts 含页偏移/印刷首页）：用于把条目页码从 PDF 物理页换算为报告印刷页，统一页码口径")


class ContextAuditOutput(BaseModel):
    """上下文一致性审核节点输出"""
    rptContextAudit: str = Field(..., description='报告上下文一致性审核结果（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"编号不一致/字段不一致","reviewValue":"该审核项下全部具体结果，如 报告编号：封面为BF1021012010，第3页为BF1021012O10","subStatus":"通过/不通过/待确认","summary":"该审核项结论说明，如 发现 2 处编号不一致，需修订后复核"}]}；2 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过）；status/subStatus 仅通过、不通过）')


class EntrustConsistencyInput(BaseModel):
    """委托单基础信息一致性审核节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据")
    entrustData: dict = Field(default={}, description="委托单结构化数据（标准字段：engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，逐份与委托单比对）")
    InvalidEntrust: str = Field(default="", description="委托单有效性标记（JSON 字符串）：status 为 1（未获取到委托单文件）或 2（委托单无效）时仍按固定字段全量列出明细（基础信息 5 项、检测项目参数 2 项），取值标注「未获取到委托单文件/委托单无效」，结论统一待确认（保留 skipped 标记，汇总计入待确认、不计问题）")


class EntrustConsistencyOutput(BaseModel):
    """委托单基础信息一致性审核节点输出"""
    entrustContextAudit: str = Field(..., description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(..., description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")


class RecordCrosscheckInput(BaseModel):
    """温湿度逻辑审核节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据（仅作上下文保留，不参与温湿度判定）")
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（逐份审核温湿度，fileText 为全文或 cache:// 引用）")


class RecordCrosscheckOutput(BaseModel):
    """温湿度逻辑审核节点输出"""
    originTepAudit: str = Field(default="", description='原始记录温湿度逻辑性审核结果（JSON 字符串：{"label":"温湿度逻辑性审核","status":"通过/不通过","fileItem":[{"fileIndex":序号,"fileName":原始记录文件名称,"itemStatus":"通过/不通过","details":[{"index":序号,"tempActual":实际值（含单位）,"tempRequired":标准要求值,"subStatus":"通过/不通过","summary":说明}]}]}；按原始记录文件逐份审核，顶层 status 取各份最差，温度与湿度各占一条 detail')


class RptDateLogicAuditInput(BaseModel):
    """报告日期逻辑审核节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据(成型日期/收样日期/检测日期/报告日期)")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，逐份取该份原始记录的 testDate 试验日期与报告日期比对）")
    entrustData: dict = Field(default={}, description="委托单结构化数据(entrustDate/moldingDate/sampleReceiveTime 作为委托日期/成型日期/收样日期来源)")


class RptDateLogicAuditOutput(BaseModel):
    """报告日期逻辑审核节点输出"""
    rptDateAudit: str = Field(..., description="报告日期逻辑性审核结果（JSON 字符串：{label:'报告日期逻辑性审核', status:'通过/不通过'（规则因日期缺失无法执行时跳过并按通过处理，不产生待确认）, details:[{index:全局连续序号, reviewContent:日期逻辑规则名称(原 rules.name), reviewValue:实际日期对(原 rules.actual，来源于原始记录时标注「原始记录《文件名》」), subStatus:'通过/不通过'(原 rules.status), summary:不通过原因(原 rules.summary)，通过项固定为「日期先后逻辑符合要求」}]}；拿报告日期逐份与各份原始记录日期比对，明细按序号连续拼接；只有两端日期都可解析的规则才输出，缺失规则不出现在 details；无原始记录时按报告+委托单审核一次、明细放顶层 details，无可比规则时 status=通过 且 details=[]")


class OriginDateLogicAuditInput(BaseModel):
    """原始记录日期逻辑审核节点输入"""
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（逐份读取该文件自身的 testDate 试验日期单点、detectionDate 检测日期单点、detectionStartDate/detectionEndDate 检测日期为时间段时的开始与结束日期、formDate 成型日期、ageDate 龄期、recordDate 记录日期，不引用报告与委托单日期）")


class OriginDateLogicAuditOutput(BaseModel):
    """原始记录日期逻辑审核节点输出"""
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；details 全量含通过项，subStatus 取值为 通过/不通过/待确认，reviewValue/summary 不标注日期来源；无原始记录时为空字符串）")


class RptDataAuditInput(BaseModel):
    """报告结果一致性审核节点输入"""
    reportText: str = Field(default="", description="检测报告全文（文本引用或内联文本，节点内统一解引用）")
    reportData: dict = Field(default={}, description="报告结构化数据（sampleNo/testData/reportNo 作为样品与结果上下文兜底）")
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（逐份抽取结果行与报告结果比对，fileText 为全文或 cache:// 引用）")


class RptDataAuditOutput(BaseModel):
    """报告结果一致性审核节点输出"""
    rptDataAudit: str = Field(..., description="报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus,summary]；details 只保留不通过项；无原始记录时 originReviewValue 留空、重算值写入 summary；结果行完全抽取不到时判待确认并输出一条待确认明细）")


class RptInstrumentAssembleInput(BaseModel):
    """报告仪器数据组装节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据（取 equipment 仪器清单组装仪器编号，取 testDate 提取检测日期）")


class RptInstrumentAssembleOutput(BaseModel):
    """报告仪器数据组装节点输出"""
    checkDate: str = Field(default="", description="检测日期（取值链 detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期，归一为 YYYY-MM-DD，无法解析为空串），供仪器获取(LIMS)查询台账；GlobalState.checkDate 声明了 reducer（非空优先），与报告标准数据组装并行写入不冲突")
    equipmentCodes: List[str] = Field(default=[], description="仪器编号列表（报告仪器清单按出现顺序去重，无编号项忽略），供仪器获取(LIMS)查询台账")
    equipmentList: List[Dict[str, str]] = Field(default=[], description="报告侧仪器清单（每项 {name 仪器名称, no 仪器编号}，有编号项按编号去重保序，无编号项 no 为空串按名称去重保留，名称已裁掉首尾孤立括号），供仪器获取(LIMS)节点做「仪器名称（仪器编号）」的名称来源：报告名称优先、LIMS 台账名称兜底；无编号项单独出提示行、不参与有效性判定")


class RptInstrumentAuditInput(BaseModel):
    """原始记录仪器一致性审核（报告侧）节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据（equipment 仪器清单，含编号 no 与名称 name）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，逐份取 equipment 仪器清单与报告仪器比对）")


class RptInstrumentAuditOutput(BaseModel):
    """原始记录仪器一致性审核（报告侧）节点输出"""
    originDevAudit: str = Field(..., description="原始记录仪器一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧匹配到的「名称（编号）」，未匹配时为空),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致/待确认),summary}]}]；以该份原始记录抽取到的仪器设备为主侧逐台在报告中查找：报告中不存在或名称有差别即不一致，报告有而原始记录没有的仪器不判定、不输出；单份文件内去重、不跨文件去重，逐份独立出结论，各份互不补全；该份原始记录无仪器数据等无法比对的情形判待确认）")


class StandardAuditInput(BaseModel):
    """报告标准数据组装节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据（取 testDate 检测日期与检测依据标准编号 detectionStandards，用于组装 LIMS 标准查询入参）")


class StandardAuditOutput(BaseModel):
    """报告标准数据组装节点输出"""
    checkDate: str = Field(default="", description="检测日期（YYYY-MM-DD），由报告 detectionDate 检测日期 → detectionStartDate 检测开始日期 → testDate 试验日期 归一，无法解析时为空串")
    standardCodes: List[str] = Field(default=[], description="标准编号列表（报告检测依据标准按归一化编号去重保序，检测依据为空时回退判定依据），供标准数据获取(LIMS)查询台账")


class RptStandardAuditInput(BaseModel):
    """原始记录标准一致性审核节点输入（报告侧与原始记录侧结构化数据 + 两侧全文，全文用于识别「判定依据」栏位状态）"""
    reportData: dict = Field(default={}, description="报告结构化数据（读取 detectionStandards 检测依据标准、judgStandards 判定依据标准，均为对象数组 [{code,name,type,year}]）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，逐份读取 detectionStandards/judgStandards；以本份文件为主侧、单文件内去重后逐条到报告清单检索，不跨文件汇总/补全；valid=False 的文件跳过）")
    reportText: str = Field(default="", description="检测报告全文文本（支持 cache:// 引用，节点内用 read_doc_text 还原；用于识别报告是否有「判定依据」栏、栏值是否为空或为占位符）")
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录各文件全文（按 fileIndex 与 originBaseData 对应，fileText 为全文或 cache:// 引用；用于识别每份原始记录是否有「判定依据」栏）")


class RptStandardAuditOutput(BaseModel):
    """原始记录标准一致性审核节点输出"""
    originStdAudit: str = Field(..., description="原始记录检测标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条到报告清单检索，单文件内去重、不跨文件汇总/补全；同号名称不同、同号年代号不同、同名不同号判不一致；报告中未标注该标准（数据缺失无法比对）判待确认；报告多出的标准不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧判定依据标准文本),originReviewValue(原始记录侧判定依据标准文本),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条检索报告判定依据，单文件内去重、不跨文件汇总/补全；报告无「判定依据」栏或栏值为「/」等占位符 → 不进行比对、不出明细；报告有栏但值为空、原始记录无法抽取 → 判待确认（数据缺失无法比对）；报告多出的判定依据不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")


class CodingRuleFetchInput(BaseModel):
    """编码规则获取节点输入"""
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流开始节点输入参数），作为编码规则检索工作流number_rules_search_v1的查询条件")


class CodingRuleFetchOutput(BaseModel):
    """编码规则获取节点输出"""
    codingRulesText: str = Field(default="", description="检索到的编码规则原文（报告编号/委托编号/任务编号/样品编号规则）")
    codingRuleStatus: dict = Field(default={}, description="获取过程状态：business_type领域名称(lyName)、workflow_configured通道1是否已配置、rule_source规则来源（workflow/knowledge/空）、failed_reasons失败原因清单")


class CodingAuditInput(BaseModel):
    """编码合规审核节点输入"""
    codingRulesText: str = Field(default="", description="编码规则原文（注入 {{rule}}）")
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果对象（reportNo/entrustNo/taskNo/sampleNo），注入 {{reportNo}}")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="原始记录侧编号抽取结果（按文件分组，逐份审核：fileIndex/fileName/fileDataNo，fileDataNo 含 originNo/reportNo/entrustNo/taskNo/sampleNo）")
    codingRuleStatus: dict = Field(default={}, description="编码规则获取过程状态，用于规则缺失时输出具体原因")


class CodingAuditOutput(BaseModel):
    """编码合规审核节点输出"""
    rptNoAudit: str = Field(..., description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary]）")
    originNoAudit: str = Field(..., description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核；字段：fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[index,reviewContent,reviewValue,subStatus,summary]}] + status(通过/不通过/待确认)，不含 reason 与每份文件级 status）")


class QualifScopeFetchInput(BaseModel):
    """资质范围获取节点输入"""
    lyName: str = Field(default="", description="领域名称（通用章「检验检测报告专用章/检测报告专用章」时用于 lyName_mapping_v1 查询映射后的领域）")
    limsSealData: List[str] = Field(default=[], description="报告印章文本列表（由报告印章获取节点产出，形如 [\"CNAS检验\",\"湘SJC材乙2019-002\",\"CMA\"]）")


class QualifScopeFetchOutput(BaseModel):
    """资质范围获取节点输出"""
    domain: List[str] = Field(..., description="由报告印章映射出的领域列表（写入全局），供资质范围审核使用")
    qualifScopeData: dict = Field(..., description="机构资质范围数据：{domains, domainSource, items, rows, count, rawCount}，rows 为归一化后的资质记录")
    qualifScopeStatus: dict = Field(..., description="取数状态：{status: ok|partial|empty|error, message, count, domains, perDomain, lyNameMapping, degraded, elapsedMs}")


class QualificationAuditInput(BaseModel):
    """资质范围审核节点输入"""
    lyName: str = Field(default="", description="领域名称（工作流开始节点输入参数），仅作为审核内容 reviewContent 的第一段展示，不改变资质判定所用领域")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流开始节点输入参数），作为审核内容 reviewContent 的第二段展示")
    qualifScopeData: dict = Field(default={}, description="机构资质范围数据（来自资质范围获取节点）")
    qualifScopeStatus: dict = Field(default={}, description="资质范围获取状态")
    limsSealStatus: dict = Field(default={}, description="LIMS 印章取数状态：{status: ok|empty|error, message}；error/empty 时无法判定印章组合，判待确认并在说明中留痕")
    limsSealData: List[str] = Field(default=[], description="报告印章文本列表（LIMS 获取，形如 [\"CNAS检验\",\"湘SJC材乙2019-002\",\"CMA\"]），作为审核内容的值 reviewValue")
    reportData: dict = Field(default={}, description="报告结构化数据；reviewContent 第三段按「检测参数(paramName) → 检测内容(contentName) → 检测项目/鉴定项目(archivesName)」三级兜底取值，逐级取第一个非空，同级内合并后去重，原文不改写；三级皆空则判待确认并留痕，不再读原始记录/委托单")
    coverData: dict = Field(default={}, description="报告封面抽取结果；除检测项目/检测类别外，其 contentName（检测内容）与 archivesName（检测项目/鉴定项目）参与 reviewContent 第三段的二、三级兜底")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，检测依据/检测日期兜底取值取首个非空）")
    entrustData: dict = Field(default={}, description="委托单结构化数据（标准字段：engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate）")


class QualificationAuditOutput(BaseModel):
    """资质范围审核节点输出"""
    rptQualificationAudit: dict = Field(..., description="资质范围审核结果（{label: 审核项名称, status: 通过/不通过/待确认, details: [{index, reviewContent: 入参lyName/入参testName/报告检测参数（三级兜底+去重）, reviewValue: LIMS 报告印章值, subStatus: 通过/不通过/待确认, summary: 说明}]}）；reviewContent 前两段固定取开始节点入参 lyName/testName（不参与资质判定），第三段按「检测参数(paramName) → 检测内容(contentName) → 检测项目/鉴定项目(archivesName，含封面)」逐级兜底并去重，兜底值照常参与超资质判定；领域与检测项目允许重复，检测参数已去重；取值为 通过/不通过/待确认 三态，任一子项不通过即整体不通过，无不合格但存在待确认则整体待确认；因数据缺失无法判定（印章取数失败/M27 无有效印章/资质范围无数据/参数三级皆未抽取/规则未定义）一律判待确认并在说明中留痕")


class StageBasicSplitInput(BaseModel):
    """基础信息审核分组节点输入"""
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptContentAudit: str = Field(default="", description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    rptContextAudit: str = Field(default="", description='报告上下文一致性审核结果（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"编号不一致/字段不一致","reviewValue":"该审核项下全部具体结果，如 报告编号：封面为BF1021012010，第3页为BF1021012O10","subStatus":"通过/不通过/待确认","summary":"该审核项结论说明，如 发现 2 处编号不一致，需修订后复核"}]}；2 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过）；status/subStatus 仅通过、不通过）')



class StageMultiSplitInput(BaseModel):
    """多源数据审核分组节点输入"""
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（JSON 字符串，label=报告日期逻辑性审核；字段：status + details[index,reviewContent,reviewValue,subStatus,summary]）")



class StageComplianceSplitInput(BaseModel):
    """合规性审核分组节点输入"""
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + details[{index,reviewContent,checkDate,validityDate,subStatus(有效/无效),summary}]）")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「名称（编号）」),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐台列出，一致项同样逐台列出；同编号多名称合并为一行且登记名称全量展示；报告侧独有的仪器不判定、不计问题；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；未提供原始记录文件时产出说明行并判待确认）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（JSON 字符串，由标准数据获取(LIMS)节点产出；label=标准有效性审核 + status(通过/不通过/待确认) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary]；standardStatus=0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；全部有效→通过，任一无效→不通过，LIMS 无数据→通过且 details 为空）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条到报告清单检索，单文件内去重、不跨文件汇总/补全；同号名称不同、同号年代号不同、同名不同号判不一致；报告中未标注该标准（数据缺失无法比对）判待确认；报告多出的标准不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    rptNoAudit: str = Field(default="", description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核）")
    originNoAudit: str = Field(default="", description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核）")



class StageQualificationLinkInput(BaseModel):
    """资质审核分组节点输入"""
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果（{label, status, details}）")



class EvidenceGuardInput(BaseModel):
    """审核结论证据复核节点输入"""
    reportText: str = Field(default="", description="检测报告全文（用于页眉/页脚/报告编号的全文聚类与离群页定位）")
    rptContentAudit: str = Field(default="", description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    originContextAudit: str = Field(default="", description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')
    rptContextAudit: str = Field(default="", description='报告上下文一致性审核结果（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"编号不一致/字段不一致","reviewValue":"该审核项下全部具体结果，如 报告编号：封面为BF1021012010，第3页为BF1021012O10","subStatus":"通过/不通过/待确认","summary":"该审核项结论说明，如 发现 2 处编号不一致，需修订后复核"}]}；2 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过）；status/subStatus 仅通过、不通过）')
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptNoAudit: str = Field(default="", description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary]）")
    originNoAudit: str = Field(default="", description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核；字段：fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[index,reviewContent,reviewValue,subStatus,summary]}] + status(通过/不通过/待确认)，不含 reason 与每份文件级 status）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus(通过/不通过/待确认),summary(不通过/待确认原因)]；details 保留不通过项与待确认项、index 从 1 连续，无顶层 summary、无 fileItem 分组；多份原始记录的同一样品+检测参数合并取值；无原始记录时 originReviewValue 留空、重算值写入 summary；结果行抽取不到、两侧取值无法按数值比对、单侧缺失等待确认情形判待确认）")
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录各文件按文件分组的文本（fileName + fileText 引用），用于校验结果一致性条目的原始记录侧证据")


class EvidenceGuardOutput(BaseModel):
    """审核结论证据复核节点输出（同名覆盖，下游汇总读到的是复核后的结果）"""
    rptContentAudit: str = Field(default="", description='复核后的文档内容格式审核结果（假阳性已剔除、能力边界已降级；结构同 rptContentAudit：label + status + details）')
    originContextAudit: str = Field(default="", description='复核后的原始记录内容审核结果（结构：label + fileName + status + details）')
    rptContextAudit: str = Field(default="", description='复核后的报告上下文一致性审核结果（结构：label + status + details）')
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptNoAudit: str = Field(default="", description="复核后的报告侧编号编码审核结果")
    originNoAudit: str = Field(default="", description="复核后的原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核）")
    rptDataAudit: str = Field(default="", description="复核后的报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；数值实际一致、原文无证据的不通过条目已剔除并重编 index，status 按剩余条目重算）")
    guardReport: str = Field(default="", description="复核留痕（JSON 字符串：stats + actions[action=keep/downgrade/reject, rule, reason] + clusters）")
    guardStats: dict = Field(default={}, description="复核统计（total/kept/downgraded/rejected/clusterFields/reportChars）")


class SummaryAuditInput(BaseModel):
    """汇总节点输入（11 个子维度审核结果直接汇聚）"""
    # 报告编号前置冲突（编号抽取节点产出；为 True 时直接输出阻断结论）
    reportNoConflict: bool = Field(default=False, description="报告编号是否冲突：存在多个不同报告编号时为 True")
    reportNoCandidates: List[str] = Field(default=[], description="报告编号候选值列表（归一化去重后保留原文）")
    reportNoConflictMessage: str = Field(default="", description="报告编号冲突说明")
    # 基础信息审核（3 个子维度）
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptContentAudit: str = Field(default="", description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    originContextAudit: str = Field(default="", description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')
    reportData: dict = Field(default={}, description="报告结构化数据（含 detectionStandards 检测依据、judgStandards 判定依据，均为对象数组；判定依据优先取结构化、缺失时回落 reportText 标签行）")
    reportText: str = Field(default="", description="报告全文文本（用于按「检测依据」章节原文抽取标准清单）")
    rptContextAudit: str = Field(default="", description='报告上下文一致性审核结果（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"编号不一致/字段不一致","reviewValue":"该审核项下全部具体结果，如 报告编号：封面为BF1021012010，第3页为BF1021012O10","subStatus":"通过/不通过/待确认","summary":"该审核项结论说明，如 发现 2 处编号不一致，需修订后复核"}]}；2 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过）；status/subStatus 仅通过、不通过）')
    # 多源数据审核（4 个子维度）
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（JSON 字符串：label=委托单样品信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）：按 10 个样品信息固定字段（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）对报告/原始记录/委托单三方逐项比对，details 按「原始记录份数 × 字段」平铺")
    originTepAudit: str = Field(default="", description='原始记录温湿度逻辑性审核结果（JSON 字符串：{"label":"温湿度逻辑性审核","status":"通过/不通过","fileItem":[{"fileIndex":序号,"fileName":原始记录文件名称,"itemStatus":"通过/不通过","details":[{"index":序号,"tempActual":实际值（含单位）,"tempRequired":标准要求值,"subStatus":"通过/不通过","summary":说明}]}]}；按原始记录文件逐份审核，顶层 status 取各份最差，温度与湿度各占一条 detail')
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（JSON 字符串，label=报告日期逻辑性审核；字段：status + details[index,reviewContent,reviewValue,subStatus,summary]；reviewValue 中来源于原始记录的日期带「原始记录《文件名》」标注）")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；details 全量含通过项，subStatus 取值为 通过/不通过/待确认，reviewValue/summary 不标注日期来源；无原始记录时为空字符串）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus(通过/不通过/待确认),summary(不通过/待确认原因)]；details 保留不通过项与待确认项、index 从 1 连续，无顶层 summary、无 fileItem 分组；多份原始记录的同一样品+检测参数合并取值；无原始记录时 originReviewValue 留空、重算值写入 summary；结果行抽取不到、两侧取值无法按数值比对、单侧缺失等待确认情形判待确认）")
    # 合规性审核（3 个子维度）
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + details[{index,reviewContent,checkDate,validityDate,subStatus(有效/无效),summary}]）")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「名称（编号）」),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐台列出，一致项同样逐台列出；同编号多名称合并为一行且登记名称全量展示；报告侧独有的仪器不判定、不计问题；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；未提供原始记录文件时产出说明行并判待确认）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（JSON 字符串，由标准数据获取(LIMS)节点产出；label=标准有效性审核 + status(通过/不通过/待确认) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary]；standardStatus=0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；全部有效→通过，任一无效→不通过，LIMS 无数据→通过且 details 为空）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条到报告清单检索，单文件内去重、不跨文件汇总/补全；同号名称不同、同号年代号不同、同名不同号判不一致；报告中未标注该标准（数据缺失无法比对）判待确认；报告多出的标准不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧判定依据标准文本),originReviewValue(原始记录侧判定依据标准文本),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条检索报告判定依据，单文件内去重、不跨文件汇总/补全；报告无「判定依据」栏或栏值为「/」等占位符 → 不进行比对、不出明细；报告有栏但值为空、原始记录无法抽取 → 判待确认（数据缺失无法比对）；报告多出的判定依据不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    rptNoAudit: str = Field(default="", description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary]）")
    originNoAudit: str = Field(default="", description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核；字段：fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[index,reviewContent,reviewValue,subStatus,summary]}] + status(通过/不通过/待确认)，不含 reason 与每份文件级 status）")
    # 资质审核（1 个子维度）
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果（{label, status, details}；details 每项：index/reviewContent(领域/检测项目/检测参数)/reviewValue(LIMS 报告印章值)/subStatus/summary）")
    # 报告有效性标记（由报告文档内容格式审核输出）
    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告正常；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 未传报告文件；{\"status\":\"2\",\"message\":\"报告文件无效\"} 报告缺失或解析失败")
    # 原始记录有效性标记（由原始记录内容格式审核输出）
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未上传原始记录（此时不含 fileItem 键）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"a.pdf\",\"itemStatus\":\"0\",\"itemMessage\":\"\"}]} 已获取到原始记录文件。顶层 status 只表达「有没有拿到文件」：0=已获取 / 1=未获取到；文件有效性只看子项 itemStatus：0=正常 / 1=无效（全部无效同样是 status=0 + 全部 itemStatus=1），itemMessage 仅在 itemStatus=1 时给出原因（如「原始记录无效」），正常情况下为空串。由原始记录侧抽取汇聚节点 / 原始记录内容格式审核输出")


class SummaryAuditOutput(BaseModel):
    """汇总节点输出"""
    # ---- 结束节点输出变量（报告格式审核 + 上下文一致性审核已合并为单一 rptContextAudit） ----
    totalResult: str = Field(default="", description="审核结果总述（四类审核总结论 + 类/处统计 + 编号冲突/未完成维度提示；入参阶段 lyName 为空时可能已写入「入参校验未通过」提示）")
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptNoAudit: str = Field(default="", description="报告侧编号编码审核结果（JSON 字符串，label=报告编号合规性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(编号类型),reviewValue(编号值),subStatus(通过/不通过),summary]）")
    originNoAudit: str = Field(default="", description="原始记录编号编码审核结果（JSON 字符串，label=原始记录编号合规性审核；字段：fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[index,reviewContent,reviewValue,subStatus,summary]}] + status(通过/不通过/待确认)，不含 reason 与每份文件级 status）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「标准名称（标准号）」),originReviewValue(原始记录侧「标准名称（标准号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条到报告清单检索，单文件内去重、不跨文件汇总/补全；同号名称不同、同号年代号不同、同名不同号判不一致；报告中未标注该标准（数据缺失无法比对）判待确认；报告多出的标准不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（JSON 字符串，由标准数据获取(LIMS)节点产出；label=标准有效性审核 + status(通过/不通过/待确认) + details[index,reviewContent(标准名称（标准号）),checkDate,standardStatus(现行/待实施/待废止/已废止),subStatus(有效/无效),summary]；standardStatus=0现行/2待废止→有效，1待实施/3已废止→无效，未识别按有效处理；全部有效→通过，任一无效→不通过，LIMS 无数据→通过且 details 为空）")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结论（JSON 字符串，label=报告日期逻辑性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,subStatus,summary]）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果（JSON 字符串，label=报告结果一致性审核；字段：status(通过/不通过/待确认) + details[index,reviewContent(样品（检测参数）),rptReviewValue(报告结果),originReviewValue(原始记录结果（文件名）),subStatus(通过/不通过/待确认),summary(不通过/待确认原因)]；details 保留不通过项与待确认项、index 从 1 连续，无顶层 summary、无 fileItem 分组；多份原始记录的同一样品+检测参数合并取值；无原始记录时 originReviewValue 留空、重算值写入 summary；结果行抽取不到、两侧取值无法按数值比对、单侧缺失等待确认情形判待确认）")
    rptContextAudit: str = Field(default="", description='报告文档内容格式审核 + 报告上下文一致性审核的合并结果（JSON 字符串：{"label":"报告基础信息审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"审核项（13 类：格式审核 11 类 + 上下文一致性 编号不一致/字段不一致）","reviewValue":"命中=该审核项下全部具体结果；未命中=未发现","subStatus":"通过/不通过/待确认","summary":"命中=发现N处…需修订后复核；未命中=未发现该类问题"}]}；13 类审核项固定全量列出、index 顺序固定；顶层 status 取值为 通过/不通过/待确认：任一行命中即不通过，无命中但有任一行待确认则为待确认，全部通过才为通过；context_audit 先写入原始上下文结论，汇总节点覆盖写入合并结果）')
    originContextAudit: str = Field(default="", description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧「名称（编号）」),originReviewValue(原始记录侧「名称（编号）」),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐台列出，一致项同样逐台列出；同编号多名称合并为一行且登记名称全量展示；报告侧独有的仪器不判定、不计问题；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；未提供原始记录文件时产出说明行并判待确认）")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（JSON 字符串：label=仪器有效性审核 + status(通过/不通过/待确认) + details[{index,reviewContent(仪器名称（仪器编号）),checkDate(检测日期),validityDate(检定有效期),subStatus(有效/无效/空串，空串=未取得检定结论),summary}]；由仪器获取(LIMS)节点按 LIMS 台账逐台生成，以报告侧 equipmentCodes 为主键逐台生成：仅「无效」计入不通过；LIMS 接口失败、部分或全部设备未返回检定数据、状态非空但无法识别时，该台明细 subStatus 为空字符串（不给结论），summary 为「LIMS 台账未提供检定状态」/「LIMS系统未返回有效检定数据」，空结论不计入不通过（不阻断），失败原因同时记录运行日志）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（JSON 字符串：label + status(通过/不通过/待确认) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details[{index,rptReviewValue(报告侧判定依据标准文本),originReviewValue(原始记录侧判定依据标准文本),subStatus(一致/不一致/待确认),summary}]}]；口径：以每份原始记录文件为主侧逐条检索报告判定依据，单文件内去重、不跨文件汇总/补全；报告无「判定依据」栏或栏值为「/」等占位符 → 不进行比对、不出明细；报告有栏但值为空、原始记录无法抽取 → 判待确认（数据缺失无法比对）；报告多出的判定依据不判定、不计问题；一致项同样逐条列出；同编号多名称合并为一条并全量展示登记名称；无效文件保留一条说明行（itemStatus 为空、不参与状态判定）；无原始记录文件时产出说明行并判待确认）")
    originTepAudit: str = Field(default="", description='原始记录温湿度逻辑性审核结果（JSON 字符串：{"label":"温湿度逻辑性审核","status":"通过/不通过","fileItem":[{"fileIndex":序号,"fileName":原始记录文件名称,"itemStatus":"通过/不通过","details":[{"index":序号,"tempActual":实际值（含单位）,"tempRequired":标准要求值,"subStatus":"通过/不通过","summary":说明}]}]}；按原始记录文件逐份审核，顶层 status 取各份最差，温度与湿度各占一条 detail')
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（10 个样品信息字段，按原始记录份数平铺，JSON 字符串）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未上传原始记录（此时不含 fileItem 键）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"a.pdf\",\"itemStatus\":\"0\",\"itemMessage\":\"\"}]} 已获取到原始记录文件。顶层 status 只表达「有没有拿到文件」：0=已获取 / 1=未获取到；文件有效性只看子项 itemStatus：0=正常 / 1=无效（全部无效同样是 status=0 + 全部 itemStatus=1），itemMessage 仅在 itemStatus=1 时给出原因（如「原始记录无效」），正常情况下为空串。由原始记录侧抽取汇聚节点 / 原始记录内容格式审核输出")
    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告正常（有可读正文，且文本长度达标或结构化有内容）；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 入参未传报告文件；{\"status\":\"2\",\"message\":\"报告文件无效\"} 报告存在但无可读正文或内容不足。由入参校验 / 报告侧抽取汇聚节点 / 报告文档内容格式审核输出")


class JoinBasicInput(BaseModel):
    """基础信息审核分组汇聚节点输入（透传，不消费字段）"""


class ReportExtractGroupInput(BaseModel):
    """报告侧抽取汇聚节点输入：透传节点不消费任何字段，此处显式声明仅用于画布输入变量展示；
    仅保留报告侧核心抽取结果，已剔除原始记录侧/LIMS/入参校验/入库/委托单/审核结果等变量"""
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（封面抽取节点自行判定的结果，本节点仅画布展示与透传，不参与任何判定）")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）")
    reportfiles: ReportFileList = Field(default=[], description="待审核的检测报告文件数组（工作流输入参数）")
    checkDate: str = Field(default="", description="原始记录检测日期（规范化 YYYY-MM-DD），仪器获取(LIMS)节点输入")
    reportText: str = Field(default="", description="检测报告解析出的全文文本")
    reportId: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    reportNo: str = Field(default="", description="报告编号（由编号抽取节点统一产出，汇聚节点据此回填 reportData.reportNo）")
    entrustNo: str = Field(default="", description="委托编号（由编号抽取节点统一产出，汇聚节点据此回填 reportData.entrustNo）")
    taskNo: str = Field(default="", description="任务编号（由编号抽取节点统一产出，汇聚节点据此回填 reportData.taskNo）")
    sampleNo: str = Field(default="", description="样品编号（由编号抽取节点统一产出，汇聚节点据此回填 reportData.sampleNo）")
    reportData: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    coverData: dict = Field(default={}, description="报告封面抽取结果（由报告封面抽取节点产出）")
    coverStatus: dict = Field(default={}, description="报告封面抽取状态（ok/no_cover/skipped/error）")


class ReportExtractGroupOutput(BaseModel):
    """报告侧抽取汇聚节点输出"""
    reportData: dict = Field(default={}, description="编号权威回填 + 封面缺失字段回填后的报告结构化数据")
    coverData: dict = Field(default={}, description="报告封面抽取结果（透传）")
    reportNo: str = Field(default="", description="合并后的报告编号：优先级「编号抽取 > 封面 > 报告基础数据」，供编号合规审核/印章取数/LIMS 封面取数统一使用")
    entrustNo: str = Field(default="", description="合并后的委托编号（优先级同上）")
    taskNo: str = Field(default="", description="合并后的任务编号（优先级同上）")
    sampleNo: str = Field(default="", description="合并后的样品编号（优先级同上）")
    reportNoData: dict = Field(default={}, description="合并后的报告侧编号对象（reportNo/entrustNo/taskNo/sampleNo，覆盖编号抽取节点的空值，来源为编号抽取/封面/报告基础数据）")
    numberConflict: dict = Field(default={}, description="编号口径冲突：{reportNo: {cover, text, message}}，封面与正文报告编号归一化后不一致时置位，供汇总阶段提示人工确认")
    ok: bool = Field(default=True, description="汇聚通过标记")
    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）：{\"status\":\"0\",\"message\":\"正常\"} 报告正常；{\"status\":\"1\",\"message\":\"未获取到报告文件\"} 未传报告文件；{\"status\":\"2\",\"message\":\"报告文件无效\"} 无可读正文 / 内容不足。由报告侧抽取汇聚节点统一产出，为唯一权威判定")


class RecordExtractGroupInput(BaseModel):
    """原始记录侧抽取汇聚节点输入"""
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，透传不做合并）")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="各原始记录文件的编号数据（按文件分组，透传不做合并）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录知识库文档列表（按文件分组，透传）")
    originTexts: List[OriginRecordText] = Field(default=[], description="各原始记录文件按文件分组的文本列表（fileName + fileText，透传不做合并；下游温湿度/结果一致性等审核节点逐份消费）")


class RecordExtractGroupOutput(BaseModel):
    """原始记录侧抽取汇聚节点输出"""
    checkDate: str = Field(default="", description="原始记录检测日期（由 testDate 规范化映射为 YYYY-MM-DD），供仪器获取(LIMS)/标准数据获取(LIMS)使用")
    standardCodes: List[str] = Field(default=[], description="检测依据标准编号列表（由 originBaseData.detectionStandards 映射产出），供标准数据获取(LIMS)使用")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="原始记录基础数据（按文件分组透传，不做合并）")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="原始记录编号数据（按文件分组透传，不做合并）")
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录文本（按文件分组透传，供温湿度审核使用）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录知识库文档（按文件分组透传）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串）：{\"status\":\"1\",\"message\":\"未获取到原始记录\"} 未获取到原始记录（不含 fileItem）；{\"status\":\"0\",\"message\":\"正常\",\"fileItem\":[{\"fileIndex\":1,\"fileName\":\"x.docx\",\"itemStatus\":\"0|1\",\"itemMessage\":\"\"}]} 已获取到原始记录文件；顶层 status 只表达有无文件（0=已获取 / 1=未获取到），文件有效性看子项 itemStatus（0=正常 / 1=无效）。逐文件判定（无可读正文，或未抽取出检测数据即无效；样品信息缺失不判无效），由原始记录侧抽取汇聚节点统一产出")


class RecordOriginNoExtractInput(BaseModel):
    """原始记录编号抽取节点的输入"""
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录按文件分组的文本列表（fileName + fileText，为空时走知识库兜底）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录知识库文档列表（按文件分组，某份文本为空时按同一 fileIndex 兜底）")


class RecordOriginNoExtractOutput(BaseModel):
    """原始记录编号抽取节点的输出"""
    originNoData: List[OriginNoDataItem] = Field(default=[], description="各原始记录文件的编号抽取结果（按文件分组，一份原始记录一条：fileIndex/fileName/fileDataNo）")




class StageOriginBasicLinkInput(BaseModel):
    """原始记录基础信息审核分组节点输入"""
    originContextAudit: str = Field(default="", description='原始记录内容审核结果（JSON 字符串：{"label":"原始记录内容审核","fileName":原始记录文件名称,"status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}）')



class StageRptBasicLinkInput(BaseModel):
    """报告基础信息审核分组节点输入"""
    rptCoverAudit: str = Field(default="", description="封面内容审核结果（JSON 字符串，label=报告封面审核；字段：status(通过/不通过/待确认) + details[index,reviewContent,reviewValue,rptReviewValue,subStatus(一致/不一致/待确认),summary]）")
    rptContentAudit: str = Field(default="", description='报告文档内容格式审核结果（JSON 字符串：{"label":"报告文档内容格式审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":11类审核项之一（字段缺失/页眉页脚异常/页码异常/章节缺失/章节序号异常/内容不连续/格式异常/错别字/语句不通/逻辑矛盾/其他）,"reviewValue":该审核项下全部具体审核结果（「定位：表现」逐条以「；」连接，不省略不截断）,"subStatus":"通过/不通过/待确认","summary":该审核项结论说明（命中=发现N处…需修订后复核；未命中=未发现该类问题）}]}；11 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过），status/subStatus 仅通过、不通过）')
    rptContextAudit: str = Field(default="", description='报告上下文一致性审核结果（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":"编号不一致/字段不一致","reviewValue":"该审核项下全部具体结果，如 报告编号：封面为BF1021012010，第3页为BF1021012O10","subStatus":"通过/不通过/待确认","summary":"该审核项结论说明，如 发现 2 处编号不一致，需修订后复核"}]}；2 类审核项固定全量列出（未命中 reviewValue=未发现、subStatus=通过）；status/subStatus 仅通过、不通过）')



class StageOriginBasicSyncInput(BaseModel):
    """原始记录基础信息审核分组汇聚节点输入（透传，不消费字段）"""


class StageRptCoverSyncInput(BaseModel):
    """报告封面审核分支对齐节点输入（透传，不消费字段）"""


class StageMultiEntrustSyncInput(BaseModel):
    """多源数据审核-委托单样品信息一致性审核节点输入（三方比对所需结构化数据）"""
    reportData: dict = Field(default={}, description="报告结构化数据")
    entrustData: dict = Field(default={}, description="委托单结构化数据")
    InvalidEntrust: str = Field(default="", description="委托单有效性标记（JSON 字符串）：status 为 1（未获取到委托单文件）或 2（委托单无效）时本节点跳过委托单样品信息一致性审核，输出 status=待确认 的 skipped 结果（保留 skipped 标记，汇总计入待确认、不计问题）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="各原始记录文件的基础数据（按文件分组，逐份与报告/委托单比对样品信息）")


class StageMultiEntrustSyncOutput(BaseModel):
    """多源数据审核-委托单样品信息一致性审核节点输出（纯数据产出，无非画布字段）"""
    entrustSampleAudit: str = Field(..., description="委托单样品信息一致性审核结果（JSON 字符串：label=委托单样品信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）：按 10 个样品信息固定字段（样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）对报告/原始记录/委托单三方逐项比对，details 按「原始记录份数 × 字段」平铺；任一方整份数据缺失时该子项取值写「报告/原始记录/委托单文件不存在」并判待确认（数据缺失无法比对），字段级缺失写「未提取到」判待确认")



class JoinRptBasicInput(BaseModel):
    """报告基础信息审核分组汇聚节点输入（透传，不消费字段）"""



class JoinMultiInput(BaseModel):
    """多源数据审核分组汇聚节点输入（透传，不消费字段）"""



class JoinComplianceInput(BaseModel):
    """合规性审核分组汇聚节点输入（透传，不消费字段）"""



class EntrustExtractInput(BaseModel):
    """委托单数据提取节点输入"""
    entrustfiles: Optional[File] = Field(default=None, description="委托单文件（开始节点入参，只会有 1 个文件）")


class EntrustExtractOutput(BaseModel):
    """委托单数据提取节点输出"""
    entrustTexts: str = Field(default="", description="委托单全文文本（长文本为 /tmp 缓存引用，读取用 read_doc_text 还原全文；未传文件/无文本层/解析失败时为空串）")
    entrustExtractStatus: dict = Field(default={}, description="委托单文本提取状态：{status: ok|empty|error, message, charCount}；empty 表示未传文件或文件无文本层，error 表示解析异常")


class EntrustBasicExtractInput(BaseModel):
    """委托单基础数据抽取节点输入"""
    entrustTexts: str = Field(default="", description="委托单全文文本（可能是 /tmp 缓存引用）")
    entrustfiles: Optional[File] = Field(default=None, description="委托单文件（仅用于区分「未传文件」与「文件无文本」：未传时不覆盖入参校验写入的 InvalidEntrust）")
    InvalidEntrust: str = Field(default="", description="上游入参校验写入的委托单有效性标记（委托单文件未传时为 {\"status\":\"0\",\"message\":\"未获取到委托单\"}）")


class EntrustBasicExtractOutput(BaseModel):
    """委托单基础数据抽取节点输出"""
    entrustData: dict = Field(default={}, description="委托单标准字段数据（24 字段：engNameNew/constructionUnit/buildUnit/supervisionUnit/entrustUnit/entrustDate/entrustSign/entrustPhone/receiverSign/sampleReceiveTime/partSampleNumber/parName/sampleName/specificationModel/batchEntrance/sampleAmount/productQualityLevel/sampleShape/representativeParts/manufacturer/entryBatch/maintenanceConditions/agePeriod/moldingDate），缺失字段补空串")
    InvalidEntrust: str = Field(..., description="委托单有效性标记（JSON 字符串）：{\"status\":\"0\",\"message\":\"正常\"} 委托单正常；{\"status\":\"2\",\"message\":\"委托单无效\"} 委托单文本为空、大模型未抽到数据、数据全为空/占位符，或缺少必填字段（工程名称、委托单位、委托日期、检测项目）之一；未传委托单文件时透传入参校验写入的 {\"status\":\"0\",\"message\":\"未获取到委托单\"}")
    entrustExtractStatus: dict = Field(default={}, description="委托单抽取状态：{status: ok|invalid|no_file, message, charCount, missingFields}")


# ---------------- 长文档分片扫描（四层漏斗：规则 → 分片 → 锚点 → 裁决） ----------------

class DocSliceInput(BaseModel):
    """长文档分片节点输入"""
    reportText: str = Field(default="", description="报告全文文本（优先复用已解析内容）")
    hasCover: Optional[str] = Field(default=None, description="是否有封面页（是/否）：取值为报告封面抽取节点的判定结果，为是时分片不包含封面页，封面由封面审核节点单独审核")
    reportLibrary: list = Field(default=[], description="报告知识库文档ID列表，文本为空时从此读取")
    reportId: str = Field(default="", description="报告业务ID（用于缓存键兜底）")
    reportTableRows: str = Field(default="", description="报告表格行记录（一行一条、带页码与列名）：按页码挂到对应分片，供分片扫描按行归属判定字段")
    extractionQuality: dict = Field(default={}, description="抽取质量信息：其中的 table_views（页号→表格视图）按页码挂到对应分片，供分片扫描还原本页表格矩阵")


class DocSliceOutput(BaseModel):
    """长文档分片节点输出"""
    docChunkCacheKey: str = Field(..., description="分片缓存键（报告全文 md5 前 16 位）")
    docChunkCount: int = Field(..., description="分片总数")
    docBatchCount: int = Field(..., description="扫描批次总数")
    docPageCount: int = Field(..., description="报告总页数（按页标记解析或按字符估算）")
    docSliceStats: dict = Field(..., description="分片统计信息")


class ChunkScanInput(BaseModel):
    """分片扫描节点输入"""
    docChunkCacheKey: str = Field(default="", description="分片缓存键")
    docBatchCount: int = Field(default=0, description="扫描批次总数")


class ChunkScanOutput(BaseModel):
    """分片扫描节点输出"""
    chunkIssues: List[dict] = Field(..., description="分片扫描产出的问题候选清单")
    scanCoverage: dict = Field(..., description="分片扫描覆盖情况")


class IssueReduceInput(BaseModel):
    """问题融合裁决节点输入"""
    chunkIssues: List[dict] = Field(default=[], description="各批次分片扫描产出的问题候选清单")
    scanCoverage: dict = Field(default={}, description="分片扫描覆盖情况")


class IssueReduceOutput(BaseModel):
    """问题融合裁决节点输出"""
    chunkIssues: List[dict] = Field(..., description="去重、同类合并、按页排序后的问题清单（带 scope 分类）")
    scanCoverage: dict = Field(..., description="补齐统计后的覆盖情况")


class ChunkLoopState(BaseModel):
    """分片扫描循环子图内部状态"""
    cacheKey: str = Field(default="", description="分片缓存键")
    batchCount: int = Field(default=0, description="批次总数")
    batchIndex: int = Field(default=0, description="当前已处理批次下标（每批处理后自增）")
    issues: List[dict] = Field(default=[], description="累计问题候选清单")
    scannedChunks: int = Field(default=0, description="已扫描分片数")
    failedChunks: int = Field(default=0, description="扫描失败分片数")
    coveredChars: int = Field(default=0, description="已扫描字符数")
    prescreenedChunks: int = Field(default=0, description="经轻量模型预筛的分片数")
    deepScannedChunks: int = Field(default=0, description="进入强模型精审的分片数")
    skippedByPrescreen: int = Field(default=0, description="预筛判定无需精审而跳过的分片数")
    errors: List[str] = Field(default=[], description="失败原因列表（最多保留 10 条）")


class ChunkBatchOutput(BaseModel):
    """分片扫描批次节点输出"""
    batchIndex: int = Field(..., description="处理完当前批次后的批次下标")
    issues: List[dict] = Field(..., description="累计问题候选清单")
    scannedChunks: int = Field(..., description="已扫描分片数")
    failedChunks: int = Field(..., description="扫描失败分片数")
    coveredChars: int = Field(..., description="已扫描字符数")
    prescreenedChunks: int = Field(..., description="经轻量模型预筛的分片数")
    deepScannedChunks: int = Field(..., description="进入强模型精审的分片数")
    skippedByPrescreen: int = Field(..., description="预筛判定无需精审而跳过的分片数")
    errors: List[str] = Field(..., description="失败原因列表")


class OutputGroupInput(BaseModel):
    """输出分组节点输入：汇总节点产出的扁平审核结果，由本节点收拢成三个分组"""

    rptCoverAudit: str = Field(default="", description="报告封面审核结果")
    rptNoAudit: str = Field(default="", description="报告编号合规性审核结果")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（JSON 字符串：label + status + details[index,reviewContent,reviewValue,subStatus,summary]）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果")
    rptContextAudit: str = Field(default="", description="报告基础信息审核结果")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果")
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果（{label, status, details}）")
    originNoAudit: str = Field(default="", description="原始记录编号合规性审核结果")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果")
    originContextAudit: str = Field(default="", description="原始记录内容审核结果")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果")
    originTepAudit: str = Field(default="", description="原始记录温湿度逻辑性审核结果")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（JSON 字符串：label=原始记录日期逻辑性审核 + status(各份最差：不通过>待确认>通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过/待确认),details:[{index,reviewContent,reviewValue,subStatus,summary}]}]；details 全量含通过项，subStatus 取值为 通过/不通过/待确认，reviewValue/summary 不标注日期来源；无原始记录时为空字符串）")
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（5 项：工程名称、委托单位、建设单位、施工单位、监理单位；JSON 字符串：label=委托单基础信息一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（2 项：检测项目、检测参数；JSON 字符串：label=委托单检测项目参数一致性审核 + status(通过/不通过/待确认) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致/待确认),summary}]）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（JSON 字符串：label + status + details[index,reviewContent,rptReviewValue,originReviewValue,entrustReviewValue,subStatus,summary]）")


class OutputGroupOutput(BaseModel):
    """输出分组节点输出：三个分组对象，供 GraphOutput 直接取用"""

    rptReview: RptReviewGroup = Field(default_factory=RptReviewGroup, description="报告审核分组")
    originReview: OriginReviewGroup = Field(default_factory=OriginReviewGroup, description="原始记录审核分组")
    entrustReview: EntrustReviewGroup = Field(default_factory=EntrustReviewGroup, description="委托单审核分组")


class ValidityFilterInput(BaseModel):
    """有效性过滤节点输入：两个有效性标记 + 报告侧/原始记录侧抽取结果"""

    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串，含 fileItem 级判定；顶层 status：0=已获取 / 1=未获取到，子项 itemStatus：0=正常 / 1=无效）")
    reportText: str = Field(default="", description="报告全文文本")
    reportData: dict = Field(default={}, description="报告结构化数据")
    coverData: dict = Field(default={}, description="报告封面抽取结果")
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果")
    reportNo: str = Field(default="", description="报告编号")
    entrustNo: str = Field(default="", description="委托编号")
    taskNo: str = Field(default="", description="任务编号")
    sampleNo: str = Field(default="", description="样品编号")
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录文本（按文件分组）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="原始记录基础数据（按文件分组）")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="原始记录编号数据（按文件分组）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录知识库文档（按文件分组）")
    standardCodes: list = Field(default=[], description="原始记录检测依据标准编号列表")
    checkDate: str = Field(default="", description="原始记录检测日期")


class ValidityFilterOutput(BaseModel):
    """有效性过滤节点输出：无效侧输入被置空、无效原始记录文件被剔除（与全局状态同名字段合并）"""

    reportText: str = Field(default="", description="报告全文文本（报告无效时置空）")
    reportData: dict = Field(default={}, description="报告结构化数据（报告无效时置空）")
    coverData: dict = Field(default={}, description="报告封面数据（报告无效时置空）")
    reportNoData: dict = Field(default={}, description="报告侧编号抽取结果（报告无效时置空）")
    reportNo: str = Field(default="", description="报告编号（报告无效时置空）")
    entrustNo: str = Field(default="", description="委托编号（报告无效时置空）")
    taskNo: str = Field(default="", description="任务编号（报告无效时置空）")
    sampleNo: str = Field(default="", description="样品编号（报告无效时置空）")
    originTexts: List[OriginRecordText] = Field(default=[], description="原始记录文本（剔除无效文件后）")
    originBaseData: List[OriginBaseDataItem] = Field(default=[], description="原始记录基础数据（剔除无效文件后）")
    originNoData: List[OriginNoDataItem] = Field(default=[], description="原始记录编号数据（剔除无效文件后）")
    originLibrary: List[OriginLibraryDoc] = Field(default=[], description="原始记录知识库文档（剔除无效文件后）")
    standardCodes: list = Field(default=[], description="原始记录标准编号列表（原始记录全部无效时置空）")
    checkDate: str = Field(default="", description="原始记录检测日期（原始记录全部无效时置空）")


class ValidityShortcutInput(BaseModel):
    """有效性收口节点输入：两个有效性标记 + 全部审核结论字段"""

    InvalidRpt: str = Field(default="", description="报告有效性标记（JSON 字符串，status：0=正常 / 1=未获取到报告文件 / 2=报告文件无效）")
    InvalidOrigin: str = Field(default="", description="原始记录有效性标记（JSON 字符串，含 fileItem 级判定；顶层 status：0=已获取 / 1=未获取到，子项 itemStatus：0=正常 / 1=无效）")
    rptCoverAudit: str = Field(default="", description="报告封面审核结果")
    rptNoAudit: str = Field(default="", description="报告编号合规性审核结果")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果")
    rptContextAudit: str = Field(default="", description="报告基础信息审核结果")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果")
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果")
    originNoAudit: str = Field(default="", description="原始记录编号合规性审核结果")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果")
    originContextAudit: str = Field(default="", description="原始记录内容格式审核结果")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果")
    originTepAudit: str = Field(default="", description="温湿度逻辑审核结果")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果")
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果")


class ValidityShortcutOutput(BaseModel):
    """有效性收口节点输出：不在执行范围内的维度统一改写为空结论（label + status="" + details=[]），格式与原审核结果一致，不新增任何属性"""

    rptCoverAudit: str = Field(default="", description="报告封面审核结果（跳过时为空结论 JSON）")
    rptNoAudit: str = Field(default="", description="报告编号合规性审核结果（跳过时为空结论 JSON）")
    rptStdAudit: str = Field(default="", description="标准有效性审核结果（跳过时为空结论 JSON）")
    rptDateAudit: str = Field(default="", description="报告日期逻辑性审核结果（跳过时为空结论 JSON）")
    rptDataAudit: str = Field(default="", description="报告结果一致性审核结果（跳过时为空结论 JSON）")
    rptContextAudit: str = Field(default="", description="报告基础信息审核结果（跳过时为空结论 JSON）")
    rptDevAudit: str = Field(default="", description="仪器有效性审核结果（跳过时为空结论 JSON）")
    rptQualificationAudit: dict = Field(default={}, description="资质范围审核结果（跳过时为空结论对象）")
    originNoAudit: str = Field(default="", description="原始记录编号合规性审核结果（跳过时为空结论 JSON）")
    originStdAudit: str = Field(default="", description="原始记录检测标准一致性审核结果（跳过时为空结论 JSON）")
    originContextAudit: str = Field(default="", description="原始记录内容格式审核结果（跳过时为空结论 JSON）")
    originDevAudit: str = Field(default="", description="原始记录仪器一致性审核结果（跳过时为空结论 JSON）")
    originJudgAudit: str = Field(default="", description="原始记录判定标准一致性审核结果（跳过时为空结论 JSON）")
    originTepAudit: str = Field(default="", description="温湿度逻辑审核结果（跳过时为空结论 JSON）")
    originDateAudit: str = Field(default="", description="原始记录日期逻辑性审核结果（跳过时为空结论 JSON）")
    entrustContextAudit: str = Field(default="", description="委托单基础信息一致性审核结果（跳过时为空结论 JSON）")
    entrustParamAudit: str = Field(default="", description="委托单检测项目参数一致性审核结果（跳过时为空结论 JSON）")
    entrustSampleAudit: str = Field(default="", description="委托单样品信息一致性审核结果（跳过时为空结论 JSON）")
