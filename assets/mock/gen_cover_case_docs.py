"""生成封面判定回归用例文档（无封面 / 有封面），仅用于 test_run 验证。

用法：python assets/mock/gen_cover_case_docs.py
输出：
- assets/mock/cover_case_no_cover.docx  文首直接是报告编号+工程信息（无封面标题），后续目录与正文
- assets/mock/cover_case_with_cover.docx 首部为完整封面（标题+编号+工程+委托+机构+签发日期）
"""
import os

from docx import Document

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPORT_NO = "BGLQ13263089"


def _no_cover() -> str:
    """无封面：文首只有编号/工程/委托等字段块，紧接正文章节，没有任何封面标题行"""
    doc = Document()
    for line in [
        f"报告编号：{_REPORT_NO}",
        "工程名称：某小区房屋安全排查工程",
        "委托单位：某某住房和城乡建设局",
        "检测单位：某某检测技术有限公司",
        "一、工程概况",
        "本工程为既有房屋结构安全排查，建筑面积约 12000 平方米，共 6 层。",
        "二、检测依据",
        "1 GB 50292-2015 民用建筑可靠性鉴定标准",
        "2 JGJ 125-2016 危险房屋鉴定标准",
        "三、检测结果",
        "序号 检测项目 实测值 标准值 判定结果",
        "1 混凝土抗压强度 28.5MPa ≥25MPa 符合",
        "2 钢筋保护层厚度 32mm 25~40mm 符合",
        "3 墙体垂直度 4mm ≤5mm 符合",
        "第2页 共3页",
        "四、检测结论",
        "经检验，所检项目均满足设计要求。",
        "第3页 共3页",
    ]:
        doc.add_paragraph(line)
    path = os.path.join(_BASE_DIR, "cover_case_no_cover.docx")
    doc.save(path)
    return path


def _with_cover() -> str:
    """有封面：标题独立成行 + 编号 + 工程 + 委托 + 机构 + 签发日期，之后才是目录与正文"""
    doc = Document()
    for line in [
        "检验检测报告",
        f"报告编号：{_REPORT_NO}",
        "工程名称：某小区房屋安全排查工程",
        "委托单位：某某住房和城乡建设局",
        "检测单位：某某检测技术有限公司",
        "检测类别：房屋结构安全排查",
        "签发日期：2026-01-11",
        "第1页 共3页",
        "目录",
        "1 工程概况 ........ 1",
        "2 检测依据 ........ 2",
        "3 检测结果 ........ 3",
        "第2页 共3页",
        "一、工程概况",
        "本工程为既有房屋结构安全排查，建筑面积约 12000 平方米，共 6 层。",
        "二、检测结果",
        "序号 检测项目 实测值 标准值 判定结果",
        "1 混凝土抗压强度 28.5MPa ≥25MPa 符合",
        "2 钢筋保护层厚度 32mm 25~40mm 符合",
        "第3页 共3页",
    ]:
        doc.add_paragraph(line)
    path = os.path.join(_BASE_DIR, "cover_case_with_cover.docx")
    doc.save(path)
    return path


if __name__ == "__main__":
    print(_no_cover())
    print(_with_cover())
