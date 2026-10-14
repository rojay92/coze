"""审核报告工作流 - 状态与数据结构定义"""
from typing import Optional, List, Dict
from pydantic import BaseModel, Field
from utils.file.file import File


class GlobalState(BaseModel):
    """工作流全局过程状态（LangGraph 自动合并各节点输出）"""
    # ---- 输入原始数据 ----
    report_text: str = Field(default="", description="检测报告解析出的全文文本")
    commission_text: str = Field(default="", description="委托单解析出的全文文本")
    original_record_text: str = Field(default="", description="原始记录解析出的全文文本")
    report_meta: str = Field(default="", description="报告系统元数据/封面系统数据(用于封面一致性比对)")
    reference_data: str = Field(default="", description="参考数据：标准规范、人员、仪器设备、资质范围、编码规则等")
    doc_classify: dict = Field(default={}, description="上传文档的类型自动识别结果(判定文件属于报告/委托单/原始记录)")
    # ---- 报告入库（知识库 + 数据库） ----
    report_id: str = Field(default="", description="报告业务ID（用于关联数据库记录）")
    report_no: str = Field(default="", description="报告编号")
    report_url: str = Field(default="", description="报告文件地址")
    structured_data: dict = Field(default={}, description="从报告中抽取的审核所需结构化数据")
    knowledge_doc_ids: list = Field(default=[], description="报告存入知识库后返回的文档ID列表")
    db_store_result: dict = Field(default={}, description="结构化数据存入数据库的结果")
    # ---- 委托单/原始记录入库（知识库 + 数据库，以 report_id 关联） ----
    commission_url: str = Field(default="", description="委托单文件地址")
    original_record_url: str = Field(default="", description="原始记录文件地址")
    commission_structured_data: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据")
    commission_knowledge_doc_ids: list = Field(default=[], description="委托单存入知识库后返回的文档ID列表")
    original_record_knowledge_doc_ids: list = Field(default=[], description="原始记录存入知识库后返回的文档ID列表")
    commission_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")
    # ---- 资料上传检查 ----
    upload_check: dict = Field(default={}, description="委托单/原始记录等补充资料上传情况")
    # ---- 各维度审核结果 ----
    format_result: dict = Field(default={}, description="格式规范与完整性审核结果")
    keyinfo_result: dict = Field(default={}, description="关键信息一致性审核结果")
    commission_result: dict = Field(default={}, description="委托单交叉比对审核结果")
    record_result: dict = Field(default={}, description="原始记录三方交叉比对审核结果(含日期逻辑)")
    instrument_result: dict = Field(default={}, description="仪器设备审核结果")
    standard_result: dict = Field(default={}, description="标准规范审核结果")
    coding_result: dict = Field(default={}, description="编码规则审核结果")
    qualification_result: dict = Field(default={}, description="资质范围(超资质)预审结果")
    # ---- 最终汇总 ----
    final_report: dict = Field(default={}, description="最终汇总审核报告")


class GraphInput(BaseModel):
    """工作流输入"""
    report: Optional[File] = Field(default=None, description="待审核的检测报告文件(兼容指定类型上传)")
    report_meta: str = Field(default="", description="报告系统元数据/封面系统数据，用于封面一致性审核")
    commission: Optional[File] = Field(default=None, description="委托单文件(兼容指定类型上传)")
    original_record: Optional[File] = Field(default=None, description="原始记录文件(兼容指定类型上传)")
    files: Optional[List[File]] = Field(default=None, description="待识别的上传文件列表(不指定类型，工作流自动判定每个文件为报告/委托单/原始记录)")
    reference_data: str = Field(default="", description="参考数据JSON/文本：标准规范及状态、仪器设备及检定有效期、人员及证书职称、机构资质范围、编码规则")


class GraphOutput(BaseModel):
    """工作流输出"""
    # ---- 报告入库结果 ----
    report_id: str = Field(..., description="报告业务ID（关联数据库记录）")
    report_no: str = Field(..., description="报告编号")
    knowledge_doc_ids: list = Field(..., description="报告存入知识库的文档ID列表")
    structured_data: dict = Field(..., description="从报告中抽取的审核所需结构化数据")
    db_store_result: dict = Field(..., description="结构化数据存入数据库的结果")
    # ---- 委托单/原始记录入库结果 ----
    commission_knowledge_doc_ids: list = Field(default=[], description="委托单存入知识库的文档ID列表")
    original_record_knowledge_doc_ids: list = Field(default=[], description="原始记录存入知识库的文档ID列表")
    commission_structured_data: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据")
    commission_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")
    # ---- 文档类型识别 ----
    doc_classify: dict = Field(default={}, description="上传文档类型自动识别结果：每份文件判定为报告/委托单/原始记录")
    # ---- 审核结果 ----
    upload_check: dict = Field(..., description="委托单/原始记录等补充资料上传检查结果")
    format_result: dict = Field(..., description="格式规范与完整性审核结果")
    keyinfo_result: dict = Field(..., description="关键信息一致性审核结果")
    commission_result: dict = Field(..., description="委托单交叉比对审核结果")
    record_result: dict = Field(..., description="原始记录三方交叉比对审核结果")
    instrument_result: dict = Field(..., description="仪器设备审核结果")
    standard_result: dict = Field(..., description="标准规范审核结果")
    coding_result: dict = Field(..., description="编码规则审核结果")
    qualification_result: dict = Field(..., description="资质范围(超资质)预审结果")
    final_report: dict = Field(..., description="最终汇总审核报告")


# ---------------- 节点独立出入参定义 ----------------

class ClassifyDocInput(BaseModel):
    """文档类型自动识别节点输入"""
    report: Optional[File] = Field(default=None, description="已指定为检测报告的文件")
    commission: Optional[File] = Field(default=None, description="已指定为委托单的文件")
    original_record: Optional[File] = Field(default=None, description="已指定为原始记录的文件")
    files: Optional[List[File]] = Field(default=None, description="未指定类型的文件列表，需自动判定归属")


class ClassifyDocOutput(BaseModel):
    """文档类型自动识别节点输出"""
    doc_classify: dict = Field(..., description="识别结果：每份文件的类型判定(检测报告/委托单/原始记录)及来源槽位")
    report_text: str = Field(default="", description="识别为检测报告的文件全文文本")
    commission_text: str = Field(default="", description="识别为委托单的文件全文文本")
    original_record_text: str = Field(default="", description="识别为原始记录的文件全文文本")
    report_url: str = Field(default="", description="识别为检测报告的文件URL")
    commission_url: str = Field(default="", description="识别为委托单的文件URL")
    original_record_url: str = Field(default="", description="识别为原始记录的文件URL")
    upload_check: dict = Field(default={}, description="资料上传检查(含类型识别情况)")


class ReportParseInput(BaseModel):
    """报告解析节点输入"""
    report: File = Field(..., description="待审核的检测报告文件")


class ReportParseOutput(BaseModel):
    """报告解析节点输出"""
    report_text: str = Field(..., description="报告全文文本")
    report_no: str = Field(default="", description="报告编号")
    report_url: str = Field(default="", description="报告文件地址")


class KnowledgeStoreInput(BaseModel):
    """知识库存入节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    report_no: str = Field(default="", description="报告编号")


class KnowledgeStoreOutput(BaseModel):
    """知识库存入节点输出"""
    knowledge_doc_ids: list = Field(..., description="报告存入知识库后返回的文档ID列表")


class StructuredExtractInput(BaseModel):
    """审核结构化数据抽取节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    report_meta: str = Field(default="", description="报告系统元数据/封面系统数据")


class StructuredExtractOutput(BaseModel):
    """审核结构化数据抽取节点输出"""
    report_id: str = Field(..., description="报告业务ID（优先用报告编号，缺省生成唯一ID）")
    report_no: str = Field(..., description="报告编号")
    structured_data: dict = Field(..., description="从报告中抽取的审核所需结构化数据")


class DbStoreInput(BaseModel):
    """数据库入库节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    report_no: str = Field(..., description="报告编号")
    report_url: str = Field(default="", description="报告文件地址")
    structured_data: dict = Field(..., description="审核所需结构化数据")
    knowledge_doc_ids: list = Field(default=[], description="知识库文档ID列表")


class DbStoreOutput(BaseModel):
    """数据库入库节点输出"""
    db_store_result: dict = Field(..., description="结构化数据存入数据库的结果（含数据库记录ID）")


class AuxKnowledgeStoreInput(BaseModel):
    """委托单/原始记录知识库存入节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    commission_text: str = Field(default="", description="委托单全文文本，为空表示未上传")
    original_record_text: str = Field(default="", description="原始记录全文文本，为空表示未上传")
    commission_knowledge_doc_ids: list = Field(default=[], description="委托单知识库文档ID（已存则无需重存）")
    original_record_knowledge_doc_ids: list = Field(default=[], description="原始记录知识库文档ID（已存则无需重存）")


class AuxKnowledgeStoreOutput(BaseModel):
    """委托单/原始记录知识库存入节点输出"""
    commission_knowledge_doc_ids: list = Field(default=[], description="委托单存入知识库的文档ID列表")
    original_record_knowledge_doc_ids: list = Field(default=[], description="原始记录存入知识库的文档ID列表")


class AuxStructuredExtractInput(BaseModel):
    """委托单/原始记录结构化数据抽取节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    commission_text: str = Field(default="", description="委托单全文文本，为空表示未上传")
    original_record_text: str = Field(default="", description="原始记录全文文本，为空表示未上传")


class AuxStructuredExtractOutput(BaseModel):
    """委托单/原始记录结构化数据抽取节点输出"""
    commission_structured_data: dict = Field(default={}, description="从委托单中抽取的审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="从原始记录中抽取的审核所需结构化数据")


class AuxDbStoreInput(BaseModel):
    """委托单/原始记录数据库入库节点输入"""
    report_id: str = Field(..., description="报告业务ID（关联键）")
    commission_url: str = Field(default="", description="委托单文件地址")
    original_record_url: str = Field(default="", description="原始记录文件地址")
    commission_structured_data: dict = Field(default={}, description="委托单审核所需结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录审核所需结构化数据")
    commission_knowledge_doc_ids: list = Field(default=[], description="委托单知识库文档ID列表")
    original_record_knowledge_doc_ids: list = Field(default=[], description="原始记录知识库文档ID列表")


class AuxDbStoreOutput(BaseModel):
    """委托单/原始记录数据库入库节点输出"""
    commission_db_result: dict = Field(default={}, description="委托单结构化数据存入数据库的结果")
    record_db_result: dict = Field(default={}, description="原始记录结构化数据存入数据库的结果")


class DocParseInput(BaseModel):
    """委托资料解析节点输入"""
    commission: Optional[File] = Field(default=None, description="委托单文件")
    original_record: Optional[File] = Field(default=None, description="原始记录文件")


class DocParseOutput(BaseModel):
    """委托资料解析节点输出"""
    commission_text: str = Field(..., description="委托单全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    commission_url: str = Field(default="", description="委托单文件地址")
    original_record_url: str = Field(default="", description="原始记录文件地址")
    upload_check: dict = Field(..., description="资料上传检查结果")


class FormatAuditInput(BaseModel):
    """格式规范审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    report_meta: str = Field(default="", description="报告系统元数据/封面系统数据")
    structured_data: dict = Field(default={}, description="报告结构化数据(封面字段等)")


class FormatAuditOutput(BaseModel):
    """格式规范审核节点输出"""
    format_result: dict = Field(..., description="格式规范与完整性审核结果")


class KeyinfoAuditInput(BaseModel):
    """关键信息一致性审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    reference_data: str = Field(..., description="参考数据(人员、证书、职称等)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测依据、人员、参建单位等)")


class KeyinfoAuditOutput(BaseModel):
    """关键信息一致性审核节点输出"""
    keyinfo_result: dict = Field(..., description="关键信息一致性审核结果")


class CommissionCrosscheckInput(BaseModel):
    """委托单交叉比对节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    commission_text: str = Field(..., description="委托单全文文本")
    reference_data: str = Field(..., description="参考数据")
    structured_data: dict = Field(default={}, description="报告结构化数据")
    commission_structured_data: dict = Field(default={}, description="委托单结构化数据")


class CommissionCrosscheckOutput(BaseModel):
    """委托单交叉比对节点输出"""
    commission_result: dict = Field(..., description="委托单交叉比对审核结果")


class RecordCrosscheckInput(BaseModel):
    """原始记录三方交叉比对节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    commission_text: str = Field(..., description="委托单全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    reference_data: str = Field(..., description="参考数据")
    structured_data: dict = Field(default={}, description="报告结构化数据")
    commission_structured_data: dict = Field(default={}, description="委托单结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据")


class RecordCrosscheckOutput(BaseModel):
    """原始记录三方交叉比对节点输出"""
    record_result: dict = Field(..., description="原始记录三方交叉比对审核结果(含日期逻辑)")


class ShouldRunRecordInput(BaseModel):
    """条件分支输入：判断是否需要执行原始记录三方比对"""
    original_record_text: str = Field(..., description="原始记录文本，为空表示未上传原始记录")


class RecordSkipInput(BaseModel):
    """原始记录跳过节点输入"""
    original_record_text: str = Field(default="", description="原始记录文本")
    upload_check: dict = Field(default={}, description="资料上传检查结果，含原始记录上传状态")


class RecordSkipOutput(BaseModel):
    """原始记录跳过节点输出"""
    record_result: dict = Field(..., description="未携带原始记录时跳过审核的占位结果")


class InstrumentAuditInput(BaseModel):
    """仪器设备审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    reference_data: str = Field(..., description="参考数据(仪器设备及检定有效期)")
    structured_data: dict = Field(default={}, description="报告结构化数据(仪器设备等)")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据(仪器设备、检测标准等)")


class InstrumentAuditOutput(BaseModel):
    """仪器设备审核节点输出"""
    instrument_result: dict = Field(..., description="仪器设备审核结果")


class StandardAuditInput(BaseModel):
    """标准规范审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    reference_data: str = Field(..., description="参考数据(标准规范及状态)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测依据等)")


class StandardAuditOutput(BaseModel):
    """标准规范审核节点输出"""
    standard_result: dict = Field(..., description="标准规范审核结果")


class CodingAuditInput(BaseModel):
    """编码规则审核节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    commission_text: str = Field(..., description="委托单全文文本")
    original_record_text: str = Field(..., description="原始记录全文文本")
    reference_data: str = Field(..., description="参考数据(编码规则)")
    structured_data: dict = Field(default={}, description="报告结构化数据(报告编号、委托编号、样品编号等)")
    commission_structured_data: dict = Field(default={}, description="委托单结构化数据")
    original_record_structured_data: dict = Field(default={}, description="原始记录结构化数据")


class CodingAuditOutput(BaseModel):
    """编码规则审核节点输出"""
    coding_result: dict = Field(..., description="编码规则审核结果")


class QualificationAuditInput(BaseModel):
    """资质范围预审节点输入"""
    report_text: str = Field(..., description="报告全文文本")
    commission_text: str = Field(..., description="委托单全文文本")
    reference_data: str = Field(..., description="参考数据(机构资质范围/检测能力附表)")
    structured_data: dict = Field(default={}, description="报告结构化数据(检测项目等)")
    commission_structured_data: dict = Field(default={}, description="委托单结构化数据(检测项目等)")


class QualificationAuditOutput(BaseModel):
    """资质范围预审节点输出"""
    qualification_result: dict = Field(..., description="资质范围(超资质)预审结果")


class SummaryAuditInput(BaseModel):
    """汇总节点输入"""
    upload_check: dict = Field(..., description="资料上传检查结果")
    format_result: dict = Field(..., description="格式审核结果")
    keyinfo_result: dict = Field(..., description="关键信息审核结果")
    commission_result: dict = Field(..., description="委托单比对结果")
    record_result: dict = Field(..., description="原始记录比对结果")
    instrument_result: dict = Field(..., description="仪器设备审核结果")
    standard_result: dict = Field(..., description="标准规范审核结果")
    coding_result: dict = Field(..., description="编码规则审核结果")
    qualification_result: dict = Field(..., description="资质范围预审结果")


class SummaryAuditOutput(BaseModel):
    """汇总节点输出"""
    final_report: dict = Field(..., description="最终汇总审核报告")