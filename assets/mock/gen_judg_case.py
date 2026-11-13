"""生成「判定依据」回归用例 docx（覆盖报告侧四种栏位状态）

用途：验证 `originJudgAudit`（原始记录判定标准一致性审核）的口径：
- 报告判定依据有值但少一条（原始记录 2 条）→ 不通过，逐条写明缺失的 `JT/T 523-2022`；
- 报告有「判定依据」栏但值为空 → 视为有 → 不通过；
- 报告没有「判定依据」栏 → 视为没有 → 不进行一致性比对（通过）；
- 报告「判定依据」栏值为「/」 → 视为没有 → 不进行一致性比对（通过）。

生成的 docx 已被 .gitignore 的 `*.docx` 规则忽略，需要时重新执行本脚本即可。

用法：
    python assets/mock/gen_judg_case.py
"""
import os
from typing import List, Optional

from docx import Document

WORKSPACE: str = os.getenv("COZE_WORKSPACE_PATH", "/workspace/projects")
OUT_DIR: str = os.path.join(WORKSPACE, "assets", "mock")


def build_report(path: str, judg_line: Optional[str]) -> None:
    """报告：judg_line 为 None 表示不放「判定依据」栏，空串表示有栏但值为空"""
    lines: List[str] = [
        "报告编号：WT20230702001",
        "工程名称：某某建筑工程B座",
        "委托单位：某某建设集团有限公司",
        "检测机构：某某建设工程质量检测有限公司",
        "检测项目：混凝土抗压强度",
        "检测参数：抗压强度",
        "检测类别：见证检测",
        "检测依据：GB/T 50081-2019 混凝土物理力学性能试验方法标准",
    ]
    if judg_line is not None:
        lines.append(f"判定依据：{judg_line}")
    lines.extend(
        [
            "检测日期：2023年07月15日",
            "签发日期：2023年07月20日",
            "批准人员：王工",
            "审核人员：李工",
            "检测人员：张工",
            "使用仪器：压力试验机（YQ-0035）",
            "样品编号：YP20230702001",
            "样品名称：混凝土试块",
            "检测结果：所检样品抗压强度满足设计要求。",
        ]
    )

    doc = Document()
    doc.add_heading("混凝土抗压强度检测报告", level=1)
    for line in lines:
        doc.add_paragraph(line)
    doc.save(path)


def build_record(path: str) -> None:
    """原始记录：判定依据引用 GB 8076-2008 与 JT/T 523-2022 两条"""
    doc = Document()
    doc.add_heading("混凝土抗压强度检测原始记录", level=1)
    for line in [
        "原始记录编号：JL20230702001",
        "工程名称：某某建筑工程B座",
        "检测项目：混凝土抗压强度",
        "样品编号：YP20230702001",
        "样品名称：混凝土试块",
        "规格型号：150mm×150mm×150mm",
        "检测依据：GB/T 50081-2019 混凝土物理力学性能试验方法标准",
        "判定依据：GB 8076-2008 混凝土外加剂、JT/T 523-2022 公路工程混凝土外加剂应用技术规范",
        "检测日期：2023年07月15日",
        "检测人员：张工、李工",
        "使用仪器：压力试验机（YQ-0035）",
        "环境温度：22℃",
        "环境湿度：55%",
    ]:
        doc.add_paragraph(line)

    table = doc.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    header: list = ["试件编号", "龄期(d)", "破坏荷载(kN)", "抗压强度(MPa)"]
    for cell, text in zip(table.rows[0].cells, header):
        cell.text = text
    for row in [["A1", "28", "700", "31.1"], ["A2", "28", "710", "31.6"], ["A3", "28", "695", "30.9"]]:
        cells = table.add_row().cells
        for cell, text in zip(cells, row):
            cell.text = text
    doc.save(path)


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    build_report(os.path.join(OUT_DIR, "判定依据缺项-报告.docx"), "GB 8076-2008 混凝土外加剂")
    build_report(os.path.join(OUT_DIR, "判定依据有栏空值-报告.docx"), "")
    build_report(os.path.join(OUT_DIR, "判定依据无栏-报告.docx"), None)
    build_report(os.path.join(OUT_DIR, "判定依据斜杠-报告.docx"), "/")
    build_record(os.path.join(OUT_DIR, "判定依据缺项-原始记录.docx"))
    print(f"generated in {OUT_DIR}")


if __name__ == "__main__":
    main()
