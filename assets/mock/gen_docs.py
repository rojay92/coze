"""生成测试用 docx（报告/委托单/原始记录）并上传对象存储，打印可访问的签名 URL"""
import os
from docx import Document
from coze_coding_dev_sdk.s3 import S3SyncStorage


def build_report() -> bytes:
    doc = Document()
    doc.add_heading("混凝土抗压强度检测报告", level=1)
    lines = [
        "报告编号：WT20230701001",
        "工程名称：某某建筑工程A座",
        "检测机构：某某建设工程质量检测有限公司",
        "委托单位：某某建设集团有限公司",
        "建设单位：某某置业发展有限公司",
        "设计单位：某某建筑设计研究院",
        "监理单位：某某工程监理有限公司",
        "施工单位：某某建设集团有限公司",
        "参建单位：某某建设集团有限公司、某某建筑设计研究院、某某工程监理有限公司",
        "检测项目：混凝土抗压强度",
        "检测参数：回弹值、碳化深度",
        "检测依据：JGJ/T 23-2011 回弹法检测混凝土抗压强度技术规程",
        "检测日期：2023年07月15日",
        "签发日期：2023年07月10日",
        "批准人员：王工",
        "审核人员：李工",
        "检测人员：张工、李工",
        "使用仪器：混凝土回弹仪 HT-225(YQ-0012)",
        "检测结果：所检构件混凝土抗压强度满足设计要求。",
        "报告编制已盖章。",
    ]
    for ln in lines:
        doc.add_paragraph(ln)
    path = "/tmp/report.docx"
    doc.save(path)
    with open(path, "rb") as f:
        return f.read()


def build_entrust() -> bytes:
    doc = Document()
    doc.add_heading("检测委托单", level=1)
    lines = [
        "委托编号：WT20230701001",
        "工程名称：某某建筑工程A座",
        "委托单位：某某建设集团有限公司",
        "检测机构：某某建设工程质量检测有限公司",
        "参建单位：某某建设集团有限公司、某某建筑设计研究院、某某工程监理有限公司",
        "检测项目：混凝土抗压强度",
        "检测依据：JGJ/T 23-2011 回弹法检测混凝土抗压强度技术规程",
        "委托日期：2023年07月01日",
        "样品编号：YP20230701001",
        "委托方代表：赵工",
    ]
    for ln in lines:
        doc.add_paragraph(ln)
    path = "/tmp/entrust.docx"
    doc.save(path)
    with open(path, "rb") as f:
        return f.read()


def build_record() -> bytes:
    doc = Document()
    doc.add_heading("混凝土抗压强度检测原始记录", level=1)
    lines = [
        "原始记录编号：JL20230701001",
        "工程名称：某某建筑工程A座",
        "检测项目：混凝土抗压强度",
        "检测标准：JGJ/T 23-2011 回弹法检测混凝土抗压强度技术规程",
        "检测日期：2023年07月12日",
        "检测人员：张工、李工",
        "使用仪器：混凝土回弹仪 HT-225(YQ-0012)",
        "环境温度：22℃",
        "检测数据：构件C1回弹平均值35.2，C2回弹平均值33.8。",
    ]
    for ln in lines:
        doc.add_paragraph(ln)
    path = "/tmp/record.docx"
    doc.save(path)
    with open(path, "rb") as f:
        return f.read()


def upload(content: bytes, name: str) -> str:
    storage = S3SyncStorage(
        endpoint_url=os.getenv("COZE_BUCKET_ENDPOINT_URL"),
        access_key="",
        secret_key="",
        bucket_name=os.getenv("COZE_BUCKET_NAME"),
        region="cn-beijing",
    )
    key = storage.upload_file(
        file_content=content,
        file_name=name,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    return storage.generate_presigned_url(key=key, expire_time=86400)


if __name__ == "__main__":
    print("REPORT_URL=" + upload(build_report(), "test_report.docx"))
    print("ENTRUST_URL=" + upload(build_entrust(), "test_entrust.docx"))
    print("RECORD_URL=" + upload(build_record(), "test_record.docx"))
