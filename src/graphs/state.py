"""审核报告工作流 - 状态与数据结构定义"""
from typing import Optional, List, Dict
from pydantic import BaseModel, Field
from utils.file.file import File


class GlobalState(BaseModel):
    """工作流全局过程状态（LangGraph 自动合并各节点输出）"""
    # ---- 输入原始数据 ----
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（工作流输入参数）")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）")
    # ---- 工作流入参通道（供入参校验节点与后续节点读取） ----
    reportfiles: Optional[File] = Field(default=None, description="待审核的检测报告文件（工作流输入参数）")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（工作流输入参数，可为空）")
    inputValid: bool = Field(default=True, description="入参校验是否通过（reportfiles/lyName/hasCover 均非空为通过）")
    inputError: str = Field(default="", description="入参校验失败原因（缺失必填项说明）")
    checkDate: str = Field(default="", description="原始记录检测日期（规范化 YYYY-MM-DD），仪器获取(LIMS)节点输入")
    equipmentCodes: List[str] = Field(default=[], description="原始记录仪器编号列表，仪器获取(LIMS)节点输入")
    equipmentList: List[dict] = Field(default=[], description="原始记录仪器清单明细（equipmentName/equipmentNo），由仪器清单抽取节点产出")
    reportText: str = Field(default="", description="检测报告解析出的全文文本")
    entrustTexts: List[str] = Field(default=[], description="各委托单文件解析出的全文文本列表")
    originTexts: List[str] = Field(default=[], description="各原始记录文件解析出的全文文本列表")
    limsSystemData: dict = Field(default={}, description="从 LIMS 系统获取的数据：人员、仪器设备、标准规范、编码规则、资质范围等")
    limsInstrumentData: dict = Field(default={}, description="仪器设备审核前专用获取的 LIMS 仪器数据（仪器设备列表）")
    limsStandardData: dict = Field(default={}, description="标准规范审核前专用获取的 LIMS 标准数据（标准规范列表）")
    # ---- 报告入库（知识库 + 数据库） ----
    reportId: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    reportNo: str = Field(default="", description="报告编号（由编号抽取节点统一产出，后续节点统一使用该变量代表报告编号）")
    reportData: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表")
    dbStoreResult: dict = Field(default={}, description="报告结构化数据存入数据库的结果")
    # ---- 报告专业抽取（编号抽取结果，标准/封面已合并入 reportData） ----
    entrustNo: str = Field(default="", description="委托编号（由编号抽取节点统一产出）")
    taskNo: str = Field(default="", description="任务编号（由编号抽取节点统一产出）")
    sampleNo: str = Field(default="", description="样品编号（由编号抽取节点统一产出）")
    # ---- 编码规则 ----
    codingRulesText: str = Field(default="", description="从知识库编码规则库检索到的编码规则原文（按业务类型）")
    codingRuleStatus: dict = Field(default={}, description="编码规则获取过程状态：业务类型、通道1是否配置、规则来源等")
    # ---- 委托单/原始记录入库（知识库 + 数据库，以 reportId 关联） ----
    entrustData: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    originBaseData: dict = Field(default={}, description="原始记录基础数据抽取节点产出的结构化数据（基础信息/检测标准/仪器等）")
    standardCodes: list = Field(default=[], description="检测依据标准编号列表（由原始记录侧抽取汇聚节点从 detectionStandards 映射产出），供标准数据获取(LIMS)使用")
    originRecordData: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据（由原始记录侧抽取汇聚节点统一产出）")
    recordTestData: dict = Field(default={}, description="从原始记录中专门抽取的实验数据（检测项目、设计等级、检测依据、逐行实测数据、判定结论）")
    originLibrary: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表")
    # ---- 基础信息审核 ----
    coverResult: dict = Field(default={}, description="封面内容审核结果")
    formatResult: dict = Field(default={}, description="文档格式审核结果")
    typoResult: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfoResult: dict = Field(default={}, description="关键信息一致性审核结果")
    # ---- 多源数据审核 ----
    completenessResult: dict = Field(default={}, description="文件完整性审核结果(委托单/原始记录是否缺失)")
    entrustResult: dict = Field(default={}, description="委托单一致性审核结果")
    recordResult: dict = Field(default={}, description="原始记录一致性审核结果")
    dateLogicResult: dict = Field(default={}, description="日期逻辑审核结果(原始记录/报告出具/检测/委托日期)")
    # ---- 合规性审核 ----
    instrumentResult: dict = Field(default={}, description="仪器适配与超期审核结果")
    standardResult: dict = Field(default={}, description="标准适配及废止审核结果")
    codingResult: dict = Field(default={}, description="编码合规审核结果")
    # ---- 资质审核 ----
    qualificationResult: dict = Field(default={}, description="检测项目与参数资质范围审核结果")
    # ---- 四类审核分组汇聚 ----
    basicGroupResult: dict = Field(default={}, description="基础信息审核分组汇总结果")
    multiGroupResult: dict = Field(default={}, description="多源数据审核分组汇总结果")
    complianceGroupResult: dict = Field(default={}, description="合规性审核分组汇总结果")
    qualificationGroupResult: dict = Field(default={}, description="资质审核分组汇总结果")
    # ---- 分组汇聚完成标记（透传收集器用，避免空返回） ----
    basicGroupDone: str = Field(default="", description="基础信息审核分组汇聚完成标记")
    multiGroupDone: str = Field(default="", description="多源数据审核分组汇聚完成标记")
    complianceGroupDone: str = Field(default="", description="合规性审核分组汇聚完成标记")
    qualificationGroupDone: str = Field(default="", description="资质审核分组汇聚完成标记")
    # ---- 最终汇总 ----
    finalReport: dict = Field(default={}, description="最终汇总审核报告")
    reportUrl: str = Field(default="", description="审核结果网页应用的访问URL")
    # ---- 工作流结束节点输出（与资源库 Report_Approval2_R 结束节点变量名称/类型保持一致） ----
    rptResult: str = Field(default="", description="审核结果总述")
    rptCoverAudit: str = Field(default="", description="封面内容审核结论文本")
    rptNoAudit: str = Field(default="", description="编号及关键信息一致性审核结论文本")
    NoAudit: List[str] = Field(default=[], description="编号及关键信息一致性审核问题清单")
    rptDataAudit: str = Field(default="", description="数据一致性审核结论文本(委托单/原始记录)")
    DataAudit: List[str] = Field(default=[], description="数据一致性审核问题清单(委托单/原始记录)")
    rptStdAudit: str = Field(default="", description="标准适配及废止审核结论文本")
    StdAudit: List[str] = Field(default=[], description="标准适配及废止审核问题清单")
    rptDateAudit: str = Field(default="", description="日期逻辑审核结论文本")
    DateAudit: List[str] = Field(default=[], description="日期逻辑审核问题清单")
    rptContexAudit: str = Field(default="", description="文档格式审核结论文本")
    contexAudit: List[str] = Field(default=[], description="文档格式审核问题清单")
    rptDevAudit: str = Field(default="", description="仪器设备适配及超期审核结论文本")
    DevAudit: List[str] = Field(default=[], description="仪器设备适配及超期审核问题清单")
    rptJudgAudit: str = Field(default="", description="错别字与语言逻辑审核结论文本")
    tepAudit: List[str] = Field(default=[], description="错别字与语言逻辑审核问题清单")
    InvalidOrg: str = Field(default="", description="机构资质范围审核结论文本")
    InvalidRpt: str = Field(default="", description="文件完整性审核结论文本")


class GraphInput(BaseModel):
    """工作流输入"""
    reportfiles: Optional[File] = Field(default=None, description="待审核的检测报告文件（必填，缺失由入参校验节点拦截并终止）")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（可为空数组，未传或传一份无效记录表示无有效原始记录）")
    lyName: Optional[str] = Field(default=None, description="领域名称（必填，缺失由入参校验节点拦截并终止）")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（必填，缺失由入参校验节点拦截并终止）")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）")


class GraphOutput(BaseModel):
    """工作流输出（结束节点变量名称与类型与资源库报告审核工作流 Report_Approval2_R 保持一致）"""
    rptResult: str = Field(default="", description="审核结果总述")
    rptCoverAudit: str = Field(default="", description="封面内容审核结论文本")
    rptNoAudit: str = Field(default="", description="编号及关键信息一致性审核结论文本")
    NoAudit: List[str] = Field(default=[], description="编号及关键信息一致性审核问题清单")
    rptDataAudit: str = Field(default="", description="数据一致性审核结论文本(委托单/原始记录)")
    DataAudit: List[str] = Field(default=[], description="数据一致性审核问题清单(委托单/原始记录)")
    rptStdAudit: str = Field(default="", description="标准适配及废止审核结论文本")
    StdAudit: List[str] = Field(default=[], description="标准适配及废止审核问题清单")
    rptDateAudit: str = Field(default="", description="日期逻辑审核结论文本")
    DateAudit: List[str] = Field(default=[], description="日期逻辑审核问题清单")
    rptContexAudit: str = Field(default="", description="文档格式审核结论文本")
    contexAudit: List[str] = Field(default=[], description="文档格式审核问题清单")
    rptDevAudit: str = Field(default="", description="仪器设备适配及超期审核结论文本")
    DevAudit: List[str] = Field(default=[], description="仪器设备适配及超期审核问题清单")
    rptJudgAudit: str = Field(default="", description="错别字与语言逻辑审核结论文本")
    tepAudit: List[str] = Field(default=[], description="错别字与语言逻辑审核问题清单")
    InvalidOrg: str = Field(default="", description="机构资质范围审核结论文本")
    InvalidRpt: str = Field(default="", description="文件完整性审核结论文本")
    reportUrl: str = Field(default="", description="审核结果网页应用的访问URL")
    inputError: str = Field(default="", description="入参校验失败原因（为空表示校验通过；非空表示入参缺失已终止工作流）")


# ---------------- 节点独立出入参定义 ----------------

class InputValidateInput(BaseModel):
    """入参校验节点输入"""
    reportfiles: Optional[File] = Field(default=None, description="待审核的检测报告文件（用于入参校验）")
    lyName: Optional[str] = Field(default=None, description="领域名称（用于入参校验）")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（用于入参校验）")


class InputValidateOutput(BaseModel):
    """入参校验节点输出"""
    inputValid: bool = Field(default=True, description="入参校验是否通过（reportfiles/lyName/hasCover 均非空为通过）")
    inputError: str = Field(default="", description="入参校验失败原因（缺失必填项说明）")


class SourceDataExtractInput(BaseModel):
    """源数据提取节点输入：作为统一入口，仅显示业务输入字段"""
    lyName: str = Field(..., description="领域名称")
    hasCover: str = Field(..., description="是否有封面：是/否")
    testName: str = Field(default="", description="检测项目名称")
    reportfiles: Optional[File] = Field(default=None, description="检测报告文件")
    orginfiles: Optional[List[File]] = Field(default=None, description="原始记录文件列表")


class SourceDataExtractOutput(BaseModel):
    """源数据提取节点输出：透传，仅标记完成"""
    sourceDataExtractDone: str = Field(default="done", description="源数据提取完成标记")


class ExtractInputsInput(BaseModel):
    """报告数据提取节点输入"""
    lyName: str = Field(default="", description="领域名称")
    hasCover: str = Field(default="", description="是否有封面页（是/否）")
    testName: str = Field(default="", description="检测项目名称")
    reportfiles: Optional[File] = Field(default=None, description="检测报告文件（入参校验已保证非空）")


class ExtractInputsOutput(BaseModel):
    """报告数据提取节点输出"""
    reportText: str = Field(default="", description="报告全文文本")
    reportLibrary: list = Field(default=[], description="报告存入知识库的文档ID列表")
    reportId: str = Field(default="", description="报告侧关联键（按报告文本生成的确定性ID），供并行的原始记录抽取分支共用")


class OriginInputExtractInput(BaseModel):
    """原始记录数据提取节点输入"""
    lyName: str = Field(default="", description="领域名称")
    hasCover: str = Field(default="", description="是否有封面页（是/否）")
    testName: str = Field(default="", description="检测项目名称")
    orginfiles: List[File] = Field(default=[], description="原始记录文件数组（可空数组）")


class OriginInputExtractOutput(BaseModel):
    """原始记录数据提取节点输出"""
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表")
    originLibrary: list = Field(default=[], description="原始记录存入知识库的文档ID列表")


class LimsFetchInstrumentInput(BaseModel):
    """仪器获取(LIMS)节点输入"""
    checkDate: str = Field(default="", description="检测日期（YYYY-MM-DD），来自原始记录 testDate")
    equipmentCodes: List[str] = Field(default=[], description="仪器编号列表，来自原始记录 equipment[].equipmentNo")


class LimsFetchInstrumentOutput(BaseModel):
    """LIMS 仪器数据获取节点输出"""
    limsInstrumentData: dict = Field(default={}, description="从 LIMS 获取的仪器数据（仪器设备列表）")


class LimsFetchStandardInput(BaseModel):
    """标准数据获取(LIMS)节点输入"""
    checkDate: str = Field(default="", description="检测日期（YYYY-MM-DD 格式，由原始记录侧抽取汇聚节点映射产出）")
    standardCodes: List[str] = Field(default=[], description="检测依据标准编号列表（由原始记录侧抽取汇聚节点将 detectionStandards 映射产出）")


class LimsFetchStandardOutput(BaseModel):
    """标准数据获取(LIMS)节点输出"""
    limsStandardData: dict = Field(default={}, description="从 LIMS 获取的标准数据（标准规范列表）")


class NumberExtractInput(BaseModel):
    """编号抽取节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class NumberExtractOutput(BaseModel):
    """编号抽取节点输出"""
    reportNo: str = Field(default="", description="报告编号（从编号抽取结果中取首个报告编号值），供后续节点统一作为报告编号使用")
    entrustNo: str = Field(default="", description="委托编号（取首个非空值）")
    taskNo: str = Field(default="", description="任务编号（取首个非空值）")
    sampleNo: str = Field(default="", description="样品编号（取首个非空值）")


class StructuredExtractInput(BaseModel):
    """报告结构化数据抽取节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    hasCover: Optional[str] = Field(default=None, description="是否有封面（提示词输入 isCover）")
    reportId: str = Field(default="", description="报告业务ID（由编号抽取节点统一产出，并行分支共用的关联键）")
    reportNo: str = Field(default="", description="报告编号（统一变量，由编号抽取节点产出）")
    entrustNo: str = Field(default="", description="委托编号（编号抽取节点产出）")
    taskNo: str = Field(default="", description="任务编号（编号抽取节点产出）")
    sampleNo: str = Field(default="", description="样品编号（编号抽取节点产出）")


class StructuredExtractOutput(BaseModel):
    """报告基础数据抽取节点输出"""
    reportData: dict = Field(..., description="从报告中抽取的审核所需结构化数据")
    dbStoreResult: dict = Field(default={}, description="报告结构化数据存入数据库 report_records 表的结果（含数据库记录ID）")


class AuxStructuredExtractInput(BaseModel):
    """原始记录基础数据抽取节点输入"""
    reportId: str = Field(default="", description="报告业务ID（关联键，由编号抽取节点产出，并行分支共用）")
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表，优先复用已解析内容；为空表示未上传")
    originLibrary: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表，文本为空时从此读取")


class AuxStructuredExtractOutput(BaseModel):
    """原始记录基础数据抽取节点输出"""
    originBaseData: dict = Field(default={}, description="原始记录基础结构化数据（基础信息/检测标准/仪器等合并视图），由汇聚节点统一转出 originRecordData")


class EquipmentExtractInput(BaseModel):
    """原始记录仪器清单抽取节点输入"""
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表（含表格/OCR 文本）")
    originBaseData: dict = Field(default={}, description="原始记录基础结构化数据（与基础数据抽取节点并行，可能尚未产出）")


class EquipmentExtractOutput(BaseModel):
    """原始记录仪器清单抽取节点输出"""
    equipmentCodes: List[str] = Field(default=[], description="原始记录仪器编号列表（正则优先、LLM 兜底抽取）")
    equipmentList: List[dict] = Field(default=[], description="原始记录仪器清单明细（equipmentName/equipmentNo 归一），供仪器适配审核合并比对")


class CoverAuditInput(BaseModel):
    """封面内容审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    reportNo: str = Field(default="", description="报告编号（统一变量），用于调用 LIMS 工作流获取系统封面数据")
    reportData: dict = Field(default={}, description="从报告文件中提取的结构化数据（封面关键字段的实际来源，优先于此判定）")


class CoverAuditOutput(BaseModel):
    """封面内容审核节点输出"""
    coverResult: dict = Field(..., description="封面内容审核结果")


class FormatAuditInput(BaseModel):
    """文档格式审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    reportData: dict = Field(default={}, description="从报告文件中提取的结构化数据（封面关键字段的实际来源）")


class FormatAuditOutput(BaseModel):
    """文档格式审核节点输出"""
    formatResult: dict = Field(..., description="文档格式审核结果")


class TypoLogicAuditInput(BaseModel):
    """错别字与语言逻辑审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class TypoLogicAuditOutput(BaseModel):
    """错别字与语言逻辑审核节点输出"""
    typoResult: dict = Field(..., description="错别字与语言逻辑审核结果")


class KeyinfoAuditInput(BaseModel):
    """关键信息一致性审核节点输入"""
    reportText: str = Field(..., description="报告全文文本")
    limsSystemData: dict = Field(default={}, description="从 LIMS 获取的数据(人员、证书、职称等)")
    reportData: dict = Field(default={}, description="报告结构化数据(检测依据、人员、参建单位等)")


class KeyinfoAuditOutput(BaseModel):
    """关键信息一致性审核节点输出"""
    keyinfoResult: dict = Field(..., description="关键信息一致性审核结果")


class CompletenessAuditInput(BaseModel):
    """文件完整性审核节点输入"""
    entrustTexts: List[str] = Field(default=[], description="各委托单文件全文文本列表，为空表示未上传委托单")
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表，为空表示未上传原始记录")


class CompletenessAuditOutput(BaseModel):
    """文件完整性审核节点输出"""
    completenessResult: dict = Field(..., description="文件完整性审核结果")


class EntrustConsistencyInput(BaseModel):
    """委托单一致性审核节点输入"""
    entrustTexts: List[str] = Field(default=[], description="各委托单文件全文文本列表")
    limsSystemData: dict = Field(default={}, description="从 LIMS 获取的数据")
    reportData: dict = Field(default={}, description="报告结构化数据")
    entrustData: dict = Field(default={}, description="委托单结构化数据")


class EntrustConsistencyOutput(BaseModel):
    """委托单一致性审核节点输出"""
    entrustResult: dict = Field(..., description="委托单一致性审核结果")


class RecordCrosscheckInput(BaseModel):
    """原始记录一致性审核节点输入"""
    entrustTexts: List[str] = Field(default=[], description="各委托单文件全文文本列表")
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表")
    limsSystemData: dict = Field(default={}, description="从 LIMS 获取的数据")
    reportData: dict = Field(default={}, description="报告结构化数据")
    entrustData: dict = Field(default={}, description="委托单结构化数据")
    originRecordData: dict = Field(default={}, description="原始记录结构化数据")


class RecordCrosscheckOutput(BaseModel):
    """原始记录一致性审核节点输出"""
    recordResult: dict = Field(..., description="原始记录一致性审核结果")


class DateLogicAuditInput(BaseModel):
    """日期逻辑审核节点输入"""
    reportData: dict = Field(default={}, description="报告结构化数据(报告日期/检测日期等)")
    entrustData: dict = Field(default={}, description="委托单结构化数据(委托日期)")
    originRecordData: dict = Field(default={}, description="原始记录结构化数据(检测/记录日期)")


class DateLogicAuditOutput(BaseModel):
    """日期逻辑审核节点输出"""
    dateLogicResult: dict = Field(..., description="日期逻辑审核结果")


class InstrumentAuditInput(BaseModel):
    """仪器适配与超期审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本")
    originTexts: List[str] = Field(default=[], description="各原始记录文件全文文本列表")
    limsInstrumentData: dict = Field(default={}, description="仪器设备审核前专用获取的 LIMS 仪器数据(仪器设备及检定有效期)")
    reportData: dict = Field(default={}, description="报告结构化数据(仪器设备等)")
    originRecordData: dict = Field(default={}, description="原始记录结构化数据(仪器设备、检测标准等)")
    equipmentList: List[dict] = Field(default=[], description="仪器清单抽取节点产出的仪器明细（与原始记录基础数据抽取并行产出，二者合并比对）")


class InstrumentAuditOutput(BaseModel):
    """仪器适配与超期审核节点输出"""
    instrumentResult: dict = Field(..., description="仪器适配与超期审核结果")


class StandardAuditInput(BaseModel):
    """标准适配及废止审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本")
    limsStandardData: dict = Field(default={}, description="标准规范审核前专用获取的 LIMS 标准数据(标准规范及状态)")
    reportData: dict = Field(default={}, description="报告结构化数据(检测依据等)")


class StandardAuditOutput(BaseModel):
    """标准适配及废止审核节点输出"""
    standardResult: dict = Field(..., description="标准适配及废止审核结果")


class CodingRuleFetchInput(BaseModel):
    """编码规则获取节点输入"""
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流开始节点输入参数），作为编码规则检索工作流dzm_number_rules_search的查询条件")


class CodingRuleFetchOutput(BaseModel):
    """编码规则获取节点输出"""
    codingRulesText: str = Field(default="", description="检索到的编码规则原文（报告编号/委托编号/任务编号/样品编号规则）")
    codingRuleStatus: dict = Field(default={}, description="获取过程状态：business_type领域名称(lyName)、workflow_configured通道1是否已配置、rule_source规则来源（workflow/knowledge/空）、failed_reasons失败原因清单")


class CodingAuditInput(BaseModel):
    """编码合规审核节点输入"""
    codingRulesText: str = Field(default="", description="编码规则原文（注入 {{rule}}）")
    reportNo: str = Field(default="", description="报告编号（统一变量，注入 {{reportNo}}）")
    entrustNo: str = Field(default="", description="委托编号（注入 {{reportNo}}）")
    taskNo: str = Field(default="", description="任务编号（注入 {{reportNo}}）")
    sampleNo: str = Field(default="", description="样品编号（注入 {{reportNo}}）")
    codingRuleStatus: dict = Field(default={}, description="编码规则获取过程状态，用于规则缺失时输出具体原因")


class CodingAuditOutput(BaseModel):
    """编码合规审核节点输出"""
    codingResult: dict = Field(..., description="编码合规审核结果")


class QualificationAuditInput(BaseModel):
    """资质范围审核节点输入"""
    reportText: str = Field(default="", description="报告全文文本")
    entrustTexts: List[str] = Field(default=[], description="各委托单文件全文文本列表")
    limsSystemData: dict = Field(default={}, description="从 LIMS 获取的数据(机构资质范围/检测能力附表)")
    reportData: dict = Field(default={}, description="报告结构化数据(检测项目、检测参数等)")
    entrustData: dict = Field(default={}, description="委托单结构化数据(检测项目等)")


class QualificationAuditOutput(BaseModel):
    """资质范围审核节点输出"""
    qualificationResult: dict = Field(..., description="检测项目与参数资质范围审核结果")


class BasicGroupInput(BaseModel):
    """基础信息审核分组节点输入"""
    coverResult: dict = Field(default={}, description="封面内容审核结果")
    formatResult: dict = Field(default={}, description="文档格式审核结果")
    typoResult: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfoResult: dict = Field(default={}, description="关键信息一致性审核结果")


class BasicGroupOutput(BaseModel):
    """基础信息审核分组节点输出"""
    basicGroupResult: dict = Field(default={}, description="基础信息审核分组汇总（含子维度明细）")


class MultiGroupInput(BaseModel):
    """多源数据审核分组节点输入"""
    completenessResult: dict = Field(default={}, description="文件完整性审核结果")
    entrustResult: dict = Field(default={}, description="委托单一致性审核结果")
    recordResult: dict = Field(default={}, description="原始记录一致性审核结果")
    dateLogicResult: dict = Field(default={}, description="日期逻辑审核结果")


class MultiGroupOutput(BaseModel):
    """多源数据审核分组节点输出"""
    multiGroupResult: dict = Field(default={}, description="多源数据审核分组汇总（含子维度明细）")


class ComplianceGroupInput(BaseModel):
    """合规性审核分组节点输入"""
    instrumentResult: dict = Field(default={}, description="仪器适配与超期审核结果")
    standardResult: dict = Field(default={}, description="标准适配及废止审核结果")
    codingResult: dict = Field(default={}, description="编码合规审核结果")


class ComplianceGroupOutput(BaseModel):
    """合规性审核分组节点输出"""
    complianceGroupResult: dict = Field(default={}, description="合规性审核分组汇总（含子维度明细）")


class QualificationGroupInput(BaseModel):
    """资质审核分组节点输入"""
    qualificationResult: dict = Field(default={}, description="检测项目与参数资质范围审核结果")


class QualificationGroupOutput(BaseModel):
    """资质审核分组节点输出"""
    qualificationGroupResult: dict = Field(default={}, description="资质审核分组汇总（含子维度明细）")


class SummaryAuditInput(BaseModel):
    """汇总节点输入（12 个子维度审核结果直接汇聚）"""
    # 基础信息审核（4 个子维度）
    coverResult: dict = Field(default={}, description="封面内容审核结果")
    formatResult: dict = Field(default={}, description="文档格式审核结果")
    typoResult: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfoResult: dict = Field(default={}, description="关键信息一致性审核结果")
    # 多源数据审核（4 个子维度）
    completenessResult: dict = Field(default={}, description="文件完整性审核结果")
    entrustResult: dict = Field(default={}, description="委托单一致性审核结果")
    recordResult: dict = Field(default={}, description="原始记录一致性审核结果")
    dateLogicResult: dict = Field(default={}, description="日期逻辑审核结果")
    # 合规性审核（3 个子维度）
    codingResult: dict = Field(default={}, description="编码合规审核结果")
    instrumentResult: dict = Field(default={}, description="仪器适配与超期审核结果")
    standardResult: dict = Field(default={}, description="标准适配及废止审核结果")
    # 资质审核（1 个子维度）
    qualificationResult: dict = Field(default={}, description="检测项目与参数资质范围审核结果")


class SummaryAuditOutput(BaseModel):
    """汇总节点输出"""
    finalReport: dict = Field(..., description="最终汇总审核报告")
    # ---- 结束节点输出变量（与资源库 Report_Approval2_R 一致） ----
    rptResult: str = Field(default="", description="审核结果总述")
    rptCoverAudit: str = Field(default="", description="封面内容审核结论文本")
    rptNoAudit: str = Field(default="", description="编号及关键信息一致性审核结论文本")
    NoAudit: List[str] = Field(default=[], description="编号及关键信息一致性审核问题清单")
    rptDataAudit: str = Field(default="", description="数据一致性审核结论文本(委托单/原始记录)")
    DataAudit: List[str] = Field(default=[], description="数据一致性审核问题清单(委托单/原始记录)")
    rptStdAudit: str = Field(default="", description="标准适配及废止审核结论文本")
    StdAudit: List[str] = Field(default=[], description="标准适配及废止审核问题清单")
    rptDateAudit: str = Field(default="", description="日期逻辑审核结论文本")
    DateAudit: List[str] = Field(default=[], description="日期逻辑审核问题清单")
    rptContexAudit: str = Field(default="", description="文档格式审核结论文本")
    contexAudit: List[str] = Field(default=[], description="文档格式审核问题清单")
    rptDevAudit: str = Field(default="", description="仪器设备适配及超期审核结论文本")
    DevAudit: List[str] = Field(default=[], description="仪器设备适配及超期审核问题清单")
    rptJudgAudit: str = Field(default="", description="错别字与语言逻辑审核结论文本")
    tepAudit: List[str] = Field(default=[], description="错别字与语言逻辑审核问题清单")
    InvalidOrg: str = Field(default="", description="机构资质范围审核结论文本")
    InvalidRpt: str = Field(default="", description="文件完整性审核结论文本")


class ReportWebviewInput(BaseModel):
    """审核结果网页展示节点输入"""
    finalReport: dict = Field(..., description="最终汇总审核报告")
    reportId: str = Field(default="", description="报告业务ID（用于回填 report_records.reportUrl）")


class ReportWebviewOutput(BaseModel):
    """审核结果网页展示节点输出"""
    reportUrl: str = Field(..., description="审核结果网页应用的访问URL")


class BasicCollectorInput(BaseModel):
    """基础信息审核分组汇聚节点输入（透传，不消费字段）"""


class ReportExtractGroupInput(BaseModel):
    """报告侧抽取汇聚节点输入：透传节点不消费任何字段，此处显式声明仅用于画布输入变量展示；
    已按要求剔除原始记录侧/LIMS/入参校验相关变量（orginfiles、inputValid、inputError、equipmentCodes、
    equipmentList、entrustTexts、originTexts、limsSystemData、limsInstrumentData、limsStandardData）"""
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    hasCover: Optional[str] = Field(default=None, description="是否包含封面（工作流输入参数）")
    testName: Optional[str] = Field(default=None, description="检测/试验名称（工作流输入参数）")
    reportfiles: Optional[File] = Field(default=None, description="待审核的检测报告文件（工作流输入参数）")
    checkDate: str = Field(default="", description="原始记录检测日期（规范化 YYYY-MM-DD），仪器获取(LIMS)节点输入")
    reportText: str = Field(default="", description="检测报告解析出的全文文本")
    reportId: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    reportNo: str = Field(default="", description="报告编号（由编号抽取节点统一产出，后续节点统一使用该变量代表报告编号）")
    reportData: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    reportLibrary: list = Field(default=[], description="报告存入知识库后返回的文档ID列表")
    dbStoreResult: dict = Field(default={}, description="报告结构化数据存入数据库的结果")
    entrustNo: str = Field(default="", description="委托编号（由编号抽取节点统一产出）")
    taskNo: str = Field(default="", description="任务编号（由编号抽取节点统一产出）")
    sampleNo: str = Field(default="", description="样品编号（由编号抽取节点统一产出）")
    codingRulesText: str = Field(default="", description="从知识库编码规则库检索到的编码规则原文（按业务类型）")
    codingRuleStatus: dict = Field(default={}, description="编码规则获取过程状态：业务类型、通道1是否配置、规则来源等")
    entrustData: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    originBaseData: dict = Field(default={}, description="原始记录基础数据抽取节点产出的结构化数据（基础信息/检测标准/仪器等）")
    standardCodes: list = Field(default=[], description="检测依据标准编号列表（由原始记录侧抽取汇聚节点从 detectionStandards 映射产出），供标准数据获取(LIMS)使用")
    originRecordData: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据（由原始记录侧抽取汇聚节点统一产出）")
    recordTestData: dict = Field(default={}, description="从原始记录中专门抽取的实验数据（检测项目、设计等级、检测依据、逐行实测数据、判定结论）")
    originLibrary: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表")
    coverResult: dict = Field(default={}, description="封面内容审核结果")
    formatResult: dict = Field(default={}, description="文档格式审核结果")
    typoResult: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfoResult: dict = Field(default={}, description="关键信息一致性审核结果")
    completenessResult: dict = Field(default={}, description="文件完整性审核结果(委托单/原始记录是否缺失)")
    entrustResult: dict = Field(default={}, description="委托单一致性审核结果")
    recordResult: dict = Field(default={}, description="原始记录一致性审核结果")
    dateLogicResult: dict = Field(default={}, description="日期逻辑审核结果(原始记录/报告出具/检测/委托日期)")
    instrumentResult: dict = Field(default={}, description="仪器适配与超期审核结果")
    standardResult: dict = Field(default={}, description="标准适配及废止审核结果")
    codingResult: dict = Field(default={}, description="编码合规审核结果")
    qualificationResult: dict = Field(default={}, description="检测项目与参数资质范围审核结果")
    basicGroupResult: dict = Field(default={}, description="基础信息审核分组汇总结果")
    multiGroupResult: dict = Field(default={}, description="多源数据审核分组汇总结果")
    complianceGroupResult: dict = Field(default={}, description="合规性审核分组汇总结果")
    qualificationGroupResult: dict = Field(default={}, description="资质审核分组汇总结果")
    basicGroupDone: str = Field(default="", description="基础信息审核分组汇聚完成标记")
    multiGroupDone: str = Field(default="", description="多源数据审核分组汇聚完成标记")
    complianceGroupDone: str = Field(default="", description="合规性审核分组汇聚完成标记")
    qualificationGroupDone: str = Field(default="", description="资质审核分组汇聚完成标记")
    finalReport: dict = Field(default={}, description="最终汇总审核报告")
    reportUrl: str = Field(default="", description="审核结果网页应用的访问URL")
    rptResult: str = Field(default="", description="审核结果总述")
    rptCoverAudit: str = Field(default="", description="封面内容审核结论文本")
    rptNoAudit: str = Field(default="", description="编号及关键信息一致性审核结论文本")
    NoAudit: List[str] = Field(default=[], description="编号及关键信息一致性审核问题清单")
    rptDataAudit: str = Field(default="", description="数据一致性审核结论文本(委托单/原始记录)")
    DataAudit: List[str] = Field(default=[], description="数据一致性审核问题清单(委托单/原始记录)")
    rptStdAudit: str = Field(default="", description="标准适配及废止审核结论文本")
    StdAudit: List[str] = Field(default=[], description="标准适配及废止审核问题清单")
    rptDateAudit: str = Field(default="", description="日期逻辑审核结论文本")
    DateAudit: List[str] = Field(default=[], description="日期逻辑审核问题清单")
    rptContexAudit: str = Field(default="", description="文档格式审核结论文本")
    contexAudit: List[str] = Field(default=[], description="文档格式审核问题清单")
    rptDevAudit: str = Field(default="", description="仪器设备适配及超期审核结论文本")
    DevAudit: List[str] = Field(default=[], description="仪器设备适配及超期审核问题清单")
    rptJudgAudit: str = Field(default="", description="错别字与语言逻辑审核结论文本")
    tepAudit: List[str] = Field(default=[], description="错别字与语言逻辑审核问题清单")
    InvalidOrg: str = Field(default="", description="机构资质范围审核结论文本")
    InvalidRpt: str = Field(default="", description="文件完整性审核结论文本")


class ReportExtractGroupOutput(BaseModel):
    """报告侧抽取汇聚节点输出（透传，LangGraph 要求 Output 至少包含一个字段）"""
    ok: bool = Field(default=True, description="透传汇聚通过")


class RecordExtractGroupInput(BaseModel):
    """原始记录侧抽取汇聚节点输入"""
    originBaseData: Optional[dict] = Field(default=None, description="原始记录基础结构化数据（由原始记录基础数据抽取节点产出）")
    equipmentList: List[Dict[str, str]] = Field(default=[], description="原始记录仪器清单明细（由仪器清单抽取节点产出，在汇聚时合并到 originRecordData）")


class RecordExtractGroupOutput(BaseModel):
    """原始记录侧抽取汇聚节点输出"""
    checkDate: str = Field(default="", description="原始记录检测日期（由 testDate 规范化映射为 YYYY-MM-DD），供仪器获取(LIMS)/标准数据获取(LIMS)使用")
    standardCodes: List[str] = Field(default=[], description="检测依据标准编号列表（由 originBaseData.detectionStandards 映射产出），供标准数据获取(LIMS)使用")
    originRecordData: dict = Field(default={}, description="原始记录审核所需结构化数据（汇聚后统一产出，供下游一致性/日期/仪器审核使用）")


class RecordTestDataExtractInput(BaseModel):
    """原始记录实验数据抽取节点的输入"""
    originTexts: List[str] = Field(default=[], description="原始记录抽取的文本列表（为空时走知识库兜底）")
    originLibrary: List[str] = Field(default=[], description="原始记录知识库文档ID列表")
    reportNo: str = Field(default="", description="检测报告编号")


class RecordTestDataExtractOutput(BaseModel):
    """原始记录实验数据抽取节点的输出"""
    recordTestData: dict = Field(default={}, description="原始记录实验数据（检测项目、设计等级、检测依据、dataRows 逐行实测数据、判定结论）")



class BasicCollectorOutput(BaseModel):
    """基础信息审核分组汇聚节点输出"""
    basicGroupDone: str = Field(default="done", description="基础信息审核分组汇聚完成标记")


class MultiCollectorInput(BaseModel):
    """多源数据审核分组汇聚节点输入（透传，不消费字段）"""


class MultiCollectorOutput(BaseModel):
    """多源数据审核分组汇聚节点输出"""
    multiGroupDone: str = Field(default="done", description="多源数据审核分组汇聚完成标记")


class ComplianceCollectorInput(BaseModel):
    """合规性审核分组汇聚节点输入（透传，不消费字段）"""


class ComplianceCollectorOutput(BaseModel):
    """合规性审核分组汇聚节点输出"""
    complianceGroupDone: str = Field(default="done", description="合规性审核分组汇聚完成标记")


class QualificationCollectorInput(BaseModel):
    """资质审核分组汇聚节点输入（透传，不消费字段）"""


class QualificationCollectorOutput(BaseModel):
    """资质审核分组汇聚节点输出"""
    qualificationGroupDone: str = Field(default="done", description="资质审核分组汇聚完成标记")


class EntrustFetchInput(BaseModel):
    """委托单获取节点输入（LIMS type=10）"""
    reportNo: str = Field(default="", description="报告编号，用于 LIMS 查询委托单")


class EntrustFetchOutput(BaseModel):
    """委托单获取节点输出"""
    entrustData: dict = Field(default={}, description="LIMS 委托单结构化数据（工程名称/检测机构/参建单位/检测项目/检测依据/委托编号/委托日期/检测参数）")
    entrustTexts: List[str] = Field(default=[], description="由委托单结构化数据拼装的可读文本，供完整性/一致性审核判断委托单是否存在")