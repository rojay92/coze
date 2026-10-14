# -*- coding: utf-8 -*-
"""生成测试用检测报告/委托单/原始记录并上传对象存储"""
import os
import json
from docx import Document
from coze_coding_dev_sdk.s3 import S3SyncStorage

REPORT = """建设工程质量检测报告

报告编号：BG20230710001
委托编号：WT20230701-001
工程名称：XX市人民医院门诊楼改扩建工程
委托单位：XX市建设投资集团有限公司
检测机构：XX省建设工程质量检测中心
报告日期：2023年07月10日

一、工程概况
工程名称：XX市人民医院门诊楼改扩建工程
参建单位（施工单位）：XX工程建设有限公司
参建单位（监理单位）：XX工程监理有限公司
检测依据：《混凝土结构工程施工质量验收规范》GB 50204-2015、JGJ/T 23-2011

二、检测项目及检测结果
1. 混凝土抗压强度（回弹法） 委托编号：WT20230701-001
   检测结果：C35 混凝土回弹值符合要求
2. 钢筋保护层厚度检测
   检测结果：厚度实测值满足设计要求

三、检测人员
检测人员：张工（证书编号 ZJ20200112，职称 中级工程师）
审核人员：李工（证书编号 ZJ20180056，职称 高级工程师）
批准人员：王工

四、仪器设备
使用仪器：混凝土回弹仪 HT-225，编号 YQ-0012
钢筋保护层测定仪，编号 YQ-0035

五、结论
本工程检测项目结果满足设计要求。
报告编制已盖章。
"""

COMMISSION = """建设工程质量检测委托单

委托编号：WT20230701-001
工程名称：XX市人民医院门诊楼改扩建工程
委托单位：XX市建设投资集团有限公司
施工单位：XX工程建设有限公司
监理单位：XX工程监理有限公司
委托日期：2023年07月01日

检测项目：
1. 混凝土抗压强度（回弹法）
2. 钢筋保护层厚度检测
3. 混凝土碳化深度检测

委托说明：请各参建单位提供配合。
"""

RECORD = """建设工程质量检测原始记录

委托编号：WT20230701-001
报告编号：BG20230710001
工程名称：XX市人民医院门诊楼改扩建工程
检测日期：2023年07月15日

一、检测仪器
仪器名称：混凝土回弹仪 HT-225，编号 YQ-0012
证书有效期至：2023年06月30日

二、检测数据记录
测区1：回弹值 42.3, 41.8, 42.0
测区2：回弹值 41.5, 41.9, 42.2

三、检测人员
检测人员：张工（证书编号 ZJ20200112）
记录人员：李工

四、检测依据
《混凝土结构工程施工质量验收规范》GB 50204-2015
回弹法检测混凝土抗压强度技术规程 JGJ/T 23-2011

五、备注
检测过程符合规范要求。
"""

REFERENCE = json.dumps({
    "标准规范": [
        {"编号": "GB 50204-2015", "名称": "混凝土结构工程施工质量验收规范", "状态": "现行", "适用对象": "混凝土结构工程"},
        {"编号": "JGJ/T 23-2011", "名称": "回弹法检测混凝土抗压强度技术规程", "状态": "已废止", "替代": "JGJ/T 23-2025"},
        {"编号": "GB 50210-2018", "名称": "建筑装饰装修工程质量验收标准", "状态": "现行", "适用对象": "装饰装修"},
    ],
    "仪器设备": [
        {"编号": "YQ-0012", "名称": "混凝土回弹仪 HT-225", "检定有效期至": "2023-06-30", "适用范围": "混凝土回弹法抗压强度", "状态": "已超期"},
        {"编号": "YQ-0035", "名称": "钢筋保护层测定仪", "检定有效期至": "2024-01-15", "适用范围": "钢筋保护层厚度", "状态": "在有效期"},
    ],
    "人员": [
        {"姓名": "张工", "证书编号": "ZJ20200112", "职称": "中级工程师"},
        {"姓名": "李工", "证书编号": "ZJ20180056", "职称": "高级工程师"},
        {"姓名": "王工", "证书编号": "ZJ20150088", "职称": "高级工程师"},
    ],
    "机构资质范围检测能力附表": [
        "混凝土抗压强度（回弹法）",
        "钢筋保护层厚度检测",
        "混凝土碳化深度检测",
        "砂浆抗压强度检测",
    ],
    "编码规则": {
        "委托编号": "格式 WT+8位日期+区域码，如 WT20230701001",
        "样品编号": "格式 YP+8位日期+序号，如 YP2023070100X",
        "报告编号": "格式 BG+8位日期+序号，如 BG20230710001",
    }
}, ensure_ascii=False)

REPORT_META = json.dumps({
    "报告编号": "BG20230710001",
    "委托编号": "WT20230701-001",
    "工程名称": "XX市人民医院门诊楼改扩建工程",
    "委托单位": "XX市建设投资集团有限公司",
    "检测机构": "XX省建设工程质量检测中心",
    "报告日期": "2023年07月10日",
    "参建单位": ["XX工程建设有限公司", "XX工程监理有限公司"],
    "检测人员": ["张工", "李工", "王工"],
}, ensure_ascii=False)


def build_docx(text: str, path: str):
    doc = Document()
    for line in text.split("\n"):
        p = doc.add_paragraph()
        run = p.add_run(line)
        if line.strip().startswith(("建设工程", "检测", "原始", "委托", "一、", "二、", "三、", "四、", "五、")):
            run.bold = True
    doc.save(path)
    print(f"生成: {path}")


def upload(path: str, content_type: str) -> str:
    storage = S3SyncStorage(
        endpoint_url=os.getenv("COZE_BUCKET_ENDPOINT_URL"),
        access_key="",
        secret_key="",
        bucket_name=os.getenv("COZE_BUCKET_NAME"),
        region="cn-beijing",
    )
    with open(path, "rb") as f:
        key = storage.upload_file(file_content=f.read(), file_name=os.path.basename(path), content_type=content_type)
    url = storage.generate_presigned_url(key=key, expire_time=86400)
    print(f"上传URL: {url}")
    return url


if __name__ == "__main__":
    os.makedirs("assets/mock", exist_ok=True)
    rp = "assets/mock/检测报告.docx"
    cp = "assets/mock/委托单.docx"
    op = "assets/mock/原始记录.docx"
    build_docx(REPORT, rp)
    build_docx(COMMISSION, cp)
    build_docx(RECORD, op)
    print("REPORT_URL=" + upload(rp, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    print("COMMISSION_URL=" + upload(cp, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    print("RECORD_URL=" + upload(op, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))