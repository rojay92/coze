"""审核报告工作流 - 状态与数据结构定义"""
from typing import Optional, List, Dict
from pydantic import BaseModel, Field
from utils.file.file import File


class GlobalState(BaseModel):
    """工作流全局过程状态（LangGraph 自动合并各节点输出）"""
    # ---- 输入原始数据 ----
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流输入参数）")
    report_text: str = Field(default="", description="检测报告解析出的全文文本")
    entrust_text: str = Field(default="", description="委托单解析出的全文文本")
    original_record_text: str = Field(default="", description="各原始记录解析文本的聚合")
    original_record_texts: list = Field(default=[], description="多份原始记录各自解析出的全文文本列表")
    lims_system_data: dict = Field(default={}, description="从 LIMS 系统获取的数据：人员、仪器设备、标准规范、编码规则、资质范围等")
    # ---- 报告入库（知识库 + 数据库） ----
    report_id: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    rptNo: str = Field(default="", description="报告编号（由编号抽取节点统一产出，后续节点统一使用该变量代表报告编号）")
    structured_data: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表")
    db_store_result: dict = Field(default={}, description="报告结构化数据存入数据库的结果")
    # ---- 报告专业抽取（编号/标准/封面并行抽取结果） ----
    number_data: dict = Field(default={}, description="编号抽取结果：报告编号/委托编号/任务编号/样品编号，各为[{value,context}]数组")
    standards_data: dict = Field(default={}, description="标准抽取结果：{detection_standards: [标准编号列表]}")
    cover_extract_data: dict = Field(default={}, description="封面抽取结果：{is_cover: bool, cover_data: {封面13字段}}")
    # ---- 编码规则 ----
    coding_rules_text: str = Field(default="", description="从知识库编码规则库检索到的编码规则原文（按业务类型）")
    coding_rule_status: dict = Field(default={}, description="编码规则获取过程状态：业务类型、通道1是否配置、规则来源等")
    # ---- 委托单/原始记录入库（知识库 + 数据库，以 report_id 关联） ----
    entrust_structured_data: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据")
    entrust_library: list = Field(default=[], description="委托单存入知识库后返回的文档ID列表")
    original_records_library: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表")
    entrust_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")
    # ---- 资料上传检查 ----
    upload_check: dict = Field(default={}, description="报告/委托单/原始记录上传及识别情况")
    # ---- 基础信息审核 ----
    cover_result: dict = Field(default={}, description="封面内容审核结果")
    format_result: dict = Field(default={}, description="文档格式审核结果")
    typo_result: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfo_result: dict = Field(default={}, description="关键信息一致性审核结果")
    # ---- 多源数据审核 ----
    completeness_result: dict = Field(default={}, description="文件完整性审核结果(委托单/原始记录是否缺失)")
    entrust_result: dict = Field(default={}, description="委托单一致性审核结果")
    record_result: dict = Field(default={}, description="原始记录一致性审核结果")
    date_logic_result: dict = Field(default={}, description="日期逻辑审核结果(原始记录/报告出具/检测/委托日期)")
    # ---- 合规性审核 ----
    instrument_result: dict = Field(default={}, description="仪器适配与超期审核结果")
    standard_result: dict = Field(default={}, description="标准适配及废止审核结果")
    coding_result: dict = Field(default={}, description="编码合规审核结果")
    # ---- 资质审核 ----
    qualification_result: dict = Field(default={}, description="检测项目与参数资质范围审核结果")
    # ---- 四类审核分组汇聚 ----
    basic_group_result: dict = Field(default={}, description="基础信息审核分组汇总结果")
    multi_group_result: dict = Field(default={}, description="多源数据审核分组汇总结果")
    compliance_group_result: dict = Field(default={}, description="合规性审核分组汇总结果")
    qualification_group_result: dict = Field(default={}, description="资质审核分组汇总结果")
    # ---- 最终汇总 ----
    final_report: dict = Field(default={}, description="最终汇总审核报告")
    report_url: str = Field(default="", description="审核结果网页应用的访问URL")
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
    report: Optional[File] = Field(default=None, description="待审核的检测报告文件")
    entrust: Optional[File] = Field(default=None, description="委托单文件（可为空，未传表示无委托单）")
    original_records: Optional[List[File]] = Field(default=None, description="原始记录文件数组（可为空，未传或传一份无效记录表示无有效原始记录）")
    lyName: Optional[str] = Field(default=None, description="领域名称")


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


# ---------------- 节点独立出入参定义 ----------------

class ExtractInputsInput(BaseModel):
    """输入文本提取节点输入"""
    report: Optional[File] = Field(default=None, description="检测报告文件")
    entrust: Optional[File] = Field(default=None, description="委托单文件（可空）")
    original_records: Optional[List[File]] = Field(default=None, description="原始记录文件数组（可空）")


class ExtractInputsOutput(BaseModel):
    """输入文本提取节点输出"""
    report_text: str = Field(default="", description="报告全文文本")
    entrust_text: str = Field(default="", description="委托单全文文本")
    original_record_texts: list = Field(default=[], description="各原始记录全文文本列表")
    original_record_text: str = Field(default="", description="各原始记录全文文本聚合")
    report_library: list = Field(default=[], description="报告存入知识库的文档ID列表")
    entrust_library: list = Field(default=[], description="委托单存入知识库的文档ID列表")
    original_records_library: list = Field(default=[], description="原始记录存入知识库的文档ID列表")
    upload_check: dict = Field(default={}, description="报告/委托单/原始记录上传情况")


class LimsSystemFetchInput(BaseModel):
    """LIMS 系统数据获取节点输入"""
    rptNo: str = Field(default="", description="报告编号（统一变量），LIMS 按报告编号查询关联数据")


class LimsSystemFetchOutput(BaseModel):
    """LIMS 系统数据获取节点输出"""
    lims_system_data: dict = Field(default={}, description="从 LIMS 系统获取的数据：人员、仪器设备、标准规范、编码规则、资质范围等")


class ReportParseInput(BaseModel):
    """报告解析节点输入"""
    report: File = Field(..., description="待审核的检测报告文件")


class ReportParseOutput(BaseModel):
    """报告解析节点输出"""
    report_text: str = Field(..., description="报告全文文本")
    report_no: str = Field(default="", description="报告编号")


class KnowledgeStoreInput(BaseModel):
    """报告知识库存入节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    report_no: str = Field(default="", description="报告编号")


class KnowledgeStoreOutput(BaseModel):
    """报告知识库存入节点输出"""
    report_library: list = Field(..., description="报告存入知识库后返回的文档ID列表")


class NumberExtractInput(BaseModel):
    """编号抽取节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class NumberExtractOutput(BaseModel):
    """编号抽取节点输出"""
    number_data: dict = Field(default={}, description="编号抽取结果：报告编号/委托编号/任务编号/样品编号，各为[{value,context}]数组")
    rptNo: str = Field(default="", description="报告编号（从编号抽取结果中取首个报告编号值），供后续节点统一作为报告编号使用")


class StandardExtractInput(BaseModel):
    """标准抽取节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class StandardExtractOutput(BaseModel):
    """标准抽取节点输出"""
    standards_data: dict = Field(default={}, description="标准抽取结果：{detection_standards: [标准编号列表]}")


class CoverExtractInput(BaseModel):
    """封面抽取节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class CoverExtractOutput(BaseModel):
    """封面抽取节点输出"""
    cover_extract_data: dict = Field(default={}, description="封面抽取结果：{is_cover: bool, cover_data: {封面13字段}}")


class StructuredExtractInput(BaseModel):
    """审核结构化数据抽取节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    number_data: dict = Field(default={}, description="编号抽取结果（并行节点传入）")
    rptNo: str = Field(default="", description="报告编号（统一变量，由编号抽取节点产出）")
    standards_data: dict = Field(default={}, description="标准抽取结果（并行节点传入）")
    cover_extract_data: dict = Field(default={}, description="封面抽取结果（并行节点传入）")


class StructuredExtractOutput(BaseModel):
    """审核结构化数据抽取节点输出"""
    report_id: str = Field(..., description="报告业务ID（优先用报告编号，缺省生成唯一ID）")
    rptNo: str = Field(default="", description="报告编号（统一变量，透传编号抽取节点的报告编号）")
    structured_data: dict = Field(..., description="从报告中抽取的审核所需结构化数据")


class DbStoreInput(BaseModel):
    """审核数据统一数据库入库节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    rptNo: str = Field(default="", description="报告编号（统一变量）")
    structured_data: dict = Field(default={}, description="审核所需结构化数据")
    report_library: list = Field(default=[], description="报告知识库文档ID列表")
    entrust_structured_data: dict = Field(default={}, description="委托单审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录审核所需结构化数据")
    entrust_library: list = Field(default=[], description="委托单知识库文档ID列表")
    original_records_library: list = Field(default=[], description="原始记录知识库文档ID列表")


class DbStoreOutput(BaseModel):
    """审核数据统一数据库入库节点输出"""
    db_store_result: dict = Field(default={}, description="报告结构化数据存入数据库的结果（含数据库记录ID）")
    entrust_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")


class AuxKnowledgeStoreInput(BaseModel):
    """委托单/原始记录知识库存入节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    entrust_text: str = Field(default="", description="委托单全文文本，为空表示未上传")
    original_record_texts: list = Field(default=[], description="多份原始记录各自全文文本，空表示未上传")
    entrust_library: list = Field(default=[], description="委托单知识库文档ID（已存则无需重存）")
    original_records_library: list = Field(default=[], description="原始记录知识库文档ID（已存则无需重存）")


class AuxKnowledgeStoreOutput(BaseModel):
    """委托单/原始记录知识库存入节点输出"""
    entrust_library: list = Field(default=[], description="委托单存入知识库的文档ID列表")
    original_records_library: list = Field(default=[], description="原始记录存入知识库的文档ID列表")


class AuxStructuredExtractInput(BaseModel):
    """委托单/原始记录结构化数据抽取节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    entrust_text: str = Field(default="", description="委托单全文文本，优先复用已解析内容；为空表示未上传")
    original_record_text: str = Field(default="", description="原始记录聚合全文文本，优先复用已解析内容；为空表示未上传")
    entrust_library: list = Field(default=[], description="委托单存入知识库后返回的文档ID列表，文本为空时从此读取")
    original_records_library: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表，文本为空时从此读取")


class AuxStructuredExtractOutput(BaseModel):
    """委托单/原始记录结构化数据抽取节点输出"""
    entrust_structured_data: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据")


class AuxDbStoreInput(BaseModel):
    """委托单/原始记录数据库入库节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    entrust_structured_data: dict = Field(default={}, description="委托单审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录审核所需结构化数据")
    entrust_library: list = Field(default=[], description="委托单知识库文档ID列表")
    original_records_library: list = Field(default=[], description="原始记录知识库文档ID列表")


class AuxDbStoreOutput(BaseModel):
    """委托单/原始记录数据库入库节点输出"""
    entrust_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")


class DocParseInput(BaseModel):
    """委托资料解析节点输入"""
    entrust: Optional[File] = Field(default=None, description="委托单文件")
    original_records: Optional[List[File]] = Field(default=None, description="原始记录文件数组")


class DocParseOutput(BaseModel):
    """委托资料解析节点输出"""
    entrust_text: str = Field(..., description="委托单全文文本")
    original_record_text: str = Field(..., description="原始记录聚合全文文本")
    upload_check: dict = Field(..., description="资料上传检查结果")


class CoverAuditInput(BaseModel):
    """封面内容审核节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    rptNo: str = Field(default="", description="报告编号（统一变量），用于调用 LIMS 工作流获取系统封面数据")
    structured_data: dict = Field(default={}, description="从报告文件中提取的结构化数据（封面关键字段的实际来源，优先于此判定）")


class CoverAuditOutput(BaseModel):
    """封面内容审核节点输出"""
    cover_result: dict = Field(..., description="封面内容审核结果")


class FormatAuditInput(BaseModel):
    """文档格式审核节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")
    structured_data: dict = Field(default={}, description="从报告文件中提取的结构化数据（封面关键字段的实际来源）")


class FormatAuditOutput(BaseModel):
    """文档格式审核节点输出"""
    format_result: dict = Field(..., description="文档格式审核结果")


class TypoLogicAuditInput(BaseModel):
    """错别字与语言逻辑审核节点输入"""
    report_text: str = Field(default="", description="报告全文文本，优先复用已解析内容")
    report_library: list = Field(default=[], description="报告存入知识库后返回的文档ID列表，文本为空时从此读取")


class TypoLogicAuditOutput(BaseModel):
    """错别字与语言逻辑审核节点输出"""
    typo_result: dict = Field(..., description="错别字与语言逻辑审核结果")


class KeyinfoAuditInput(BaseModel):
    """关键信息一致性审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据(人员、证书、职称等)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测依据、人员、参建单位等)")


class KeyinfoAuditOutput(BaseModel):
    """关键信息一致性审核节点输出"""
    keyinfo_result: dict = Field(..., description="关键信息一致性审核结果")


class CompletenessAuditInput(BaseModel):
    """文件完整性审核节点输入"""
    upload_check: dict = Field(default={}, description="资料上传检查结果(委托单/原始记录缺失情况)")


class CompletenessAuditOutput(BaseModel):
    """文件完整性审核节点输出"""
    completeness_result: dict = Field(..., description="文件完整性审核结果")


class EntrustConsistencyInput(BaseModel):
    """委托单一致性审核节点输入"""
    entrust_text: str = Field(..., description="委托单全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据")
    structured_data: dict = Field(default={}, description="报告结构化数据")
    entrust_structured_data: dict = Field(default={}, description="委托单结构化数据")


class EntrustConsistencyOutput(BaseModel):
    """委托单一致性审核节点输出"""
    entrust_result: dict = Field(..., description="委托单一致性审核结果")


class RecordCrosscheckInput(BaseModel):
    """原始记录一致性审核节点输入"""
    entrust_text: str = Field(..., description="委托单全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据")
    structured_data: dict = Field(default={}, description="报告结构化数据")
    entrust_structured_data: dict = Field(default={}, description="委托单结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据")


class RecordCrosscheckOutput(BaseModel):
    """原始记录一致性审核节点输出"""
    record_result: dict = Field(..., description="原始记录一致性审核结果")


class DateLogicAuditInput(BaseModel):
    """日期逻辑审核节点输入"""
    structured_data: dict = Field(default={}, description="报告结构化数据(报告日期/检测日期等)")
    entrust_structured_data: dict = Field(default={}, description="委托单结构化数据(委托日期)")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据(检测/记录日期)")


class DateLogicAuditOutput(BaseModel):
    """日期逻辑审核节点输出"""
    date_logic_result: dict = Field(..., description="日期逻辑审核结果")


class ShouldRunRecordInput(BaseModel):
    """条件分支输入：判断是否需要执行原始记录比对"""
    original_record_text: str = Field(..., description="原始记录文本，为空表示未上传原始记录")


class RecordSkipInput(BaseModel):
    """原始记录跳过节点输入"""
    original_record_text: str = Field(default="", description="原始记录文本")
    upload_check: dict = Field(default={}, description="资料上传检查结果，含原始记录上传状态")


class RecordSkipOutput(BaseModel):
    """原始记录跳过节点输出"""
    record_result: dict = Field(..., description="未携带原始记录时跳过审核的占位结果")


class InstrumentAuditInput(BaseModel):
    """仪器适配与超期审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据(仪器设备及检定有效期)")
    structured_data: dict = Field(default={}, description="报告结构化数据(仪器设备等)")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据(仪器设备、检测标准等)")


class InstrumentAuditOutput(BaseModel):
    """仪器适配与超期审核节点输出"""
    instrument_result: dict = Field(..., description="仪器适配与超期审核结果")


class StandardAuditInput(BaseModel):
    """标准适配及废止审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据(标准规范及状态)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测依据等)")


class StandardAuditOutput(BaseModel):
    """标准适配及废止审核节点输出"""
    standard_result: dict = Field(..., description="标准适配及废止审核结果")


class CodingRuleFetchInput(BaseModel):
    """编码规则获取节点输入"""
    lyName: Optional[str] = Field(default=None, description="领域名称（工作流开始节点输入参数），作为编码规则检索工作流dzm_number_rules_search的查询条件")


class CodingRuleFetchOutput(BaseModel):
    """编码规则获取节点输出"""
    coding_rules_text: str = Field(default="", description="检索到的编码规则原文（报告编号/委托编号/任务编号/样品编号规则）")
    coding_rule_status: dict = Field(default={}, description="获取过程状态：business_type领域名称(lyName)、workflow_configured通道1是否已配置、rule_source规则来源（workflow/knowledge/空）、failed_reasons失败原因清单")


class CodingAuditInput(BaseModel):
    """编码合规审核节点输入"""
    coding_rules_text: str = Field(default="", description="编码规则原文（注入 {{rule}}）")
    number_data: dict = Field(default={}, description="编号抽取结果：报告编号/委托编号/任务编号/样品编号明细（注入 {{rptNo}}）")
    coding_rule_status: dict = Field(default={}, description="编码规则获取过程状态，用于规则缺失时输出具体原因")


class CodingAuditOutput(BaseModel):
    """编码合规审核节点输出"""
    coding_result: dict = Field(..., description="编码合规审核结果")


class QualificationAuditInput(BaseModel):
    """资质范围审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    entrust_text: str = Field(..., description="委托单全文文本")
    lims_system_data: dict = Field(default={}, description="从 LIMS 获取的数据(机构资质范围/检测能力附表)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测项目、检测参数等)")
    entrust_structured_data: dict = Field(default={}, description="委托单结构化数据(检测项目等)")


class QualificationAuditOutput(BaseModel):
    """资质范围审核节点输出"""
    qualification_result: dict = Field(..., description="检测项目与参数资质范围审核结果")


class BasicGroupInput(BaseModel):
    """基础信息审核分组节点输入"""
    cover_result: dict = Field(default={}, description="封面内容审核结果")
    format_result: dict = Field(default={}, description="文档格式审核结果")
    typo_result: dict = Field(default={}, description="错别字与语言逻辑审核结果")
    keyinfo_result: dict = Field(default={}, description="关键信息一致性审核结果")


class BasicGroupOutput(BaseModel):
    """基础信息审核分组节点输出"""
    basic_group_result: dict = Field(default={}, description="基础信息审核分组汇总（含子维度明细）")


class MultiGroupInput(BaseModel):
    """多源数据审核分组节点输入"""
    completeness_result: dict = Field(default={}, description="文件完整性审核结果")
    entrust_result: dict = Field(default={}, description="委托单一致性审核结果")
    record_result: dict = Field(default={}, description="原始记录一致性审核结果")
    date_logic_result: dict = Field(default={}, description="日期逻辑审核结果")


class MultiGroupOutput(BaseModel):
    """多源数据审核分组节点输出"""
    multi_group_result: dict = Field(default={}, description="多源数据审核分组汇总（含子维度明细）")


class ComplianceGroupInput(BaseModel):
    """合规性审核分组节点输入"""
    instrument_result: dict = Field(default={}, description="仪器适配与超期审核结果")
    standard_result: dict = Field(default={}, description="标准适配及废止审核结果")
    coding_result: dict = Field(default={}, description="编码合规审核结果")


class ComplianceGroupOutput(BaseModel):
    """合规性审核分组节点输出"""
    compliance_group_result: dict = Field(default={}, description="合规性审核分组汇总（含子维度明细）")


class QualificationGroupInput(BaseModel):
    """资质审核分组节点输入"""
    qualification_result: dict = Field(default={}, description="检测项目与参数资质范围审核结果")


class QualificationGroupOutput(BaseModel):
    """资质审核分组节点输出"""
    qualification_group_result: dict = Field(default={}, description="资质审核分组汇总（含子维度明细）")


class SummaryAuditInput(BaseModel):
    """汇总节点输入"""
    upload_check: dict = Field(..., description="资料上传检查结果")
    basic_group_result: dict = Field(default={}, description="基础信息审核分组汇总结果")
    multi_group_result: dict = Field(default={}, description="多源数据审核分组汇总结果")
    compliance_group_result: dict = Field(default={}, description="合规性审核分组汇总结果")
    qualification_group_result: dict = Field(default={}, description="资质审核分组汇总结果")


class SummaryAuditOutput(BaseModel):
    """汇总节点输出"""
    final_report: dict = Field(..., description="最终汇总审核报告")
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
    final_report: dict = Field(..., description="最终汇总审核报告")


class ReportWebviewOutput(BaseModel):
    """审核结果网页展示节点输出"""
    report_url: str = Field(..., description="审核结果网页应用的访问URL")