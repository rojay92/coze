"""审核节点：委托单一致性审核（代码实现，对委托单/原始记录/报告三方结构化数据做交叉比对）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput
from graphs.nodes._audit_utils import first_str, has_content, parse_date
from graphs.nodes._crosscheck_utils import (
    MATCH_DIFF,
    MATCH_PENDING,
    MATCH_SAME,
    SIDE_ORIGIN,
    STATUS_INVALID,
    build_payload,
    compare_dimension,
    first_values,
    missing_side,
    name_list,
)

logger = logging.getLogger(__name__)


def _unit_dimension(sd: Dict[str, Any], osd: Dict[str, Any], esd: Dict[str, Any]) -> Dict[str, Any]:
    """参建单位名称一致性：委托单位、检测机构、参建单位（建设/施工/监理）三方比对（原始记录侧通常无该字段）"""
    rpt_values: List[str] = []
    for key in ("entrustUnit", "testUnit", "constructionUnits", "constructionUnit", "buildUnit", "supervisionUnit"):
        for value in name_list(sd.get(key), "name", "unitName", "value"):
            if value not in rpt_values:
                rpt_values.append(value)
    org_values: List[str] = []
    for key in ("constructionUnits", "entrustUnit", "testUnit", "constructionUnit", "buildUnit", "supervisionUnit"):
        for value in name_list(osd.get(key), "name", "unitName", "value"):
            if value not in org_values:
                org_values.append(value)
    entrust_values: List[str] = []
    for key in ("constructionUnits", "entrustUnit", "testUnit", "constructionUnit", "buildUnit", "supervisionUnit"):
        for value in name_list(esd.get(key), "name", "unitName", "value"):
            if value not in entrust_values:
                entrust_values.append(value)

    # 原始记录通常不记录参建单位：仅在原始记录侧有数据时才纳入比对，避免整项挂起
    skip_sides = [] if org_values else [SIDE_ORIGIN]
    return compare_dimension(
        "参建单位名称",
        rpt_values,
        org_values,
        entrust_values,
        skip_sides=skip_sides,
    )


def _person_dimension(sd: Dict[str, Any], osd: Dict[str, Any], esd: Dict[str, Any]) -> Dict[str, Any]:
    """人员信息一致性：检测/审核/记录人员姓名三方比对（原始记录侧通常无结构化人员字段）"""
    rpt_person = name_list(
        sd.get("testUsers") or sd.get("participants") or sd.get("testers"),
        "testUserName",
        "name",
        "userName",
    )
    org_person = name_list(
        osd.get("testUsers") or osd.get("participants") or osd.get("testers"),
        "testUserName",
        "name",
        "userName",
    )
    entrust_person = name_list(
        esd.get("testUsers") or esd.get("participants") or esd.get("testers") or esd.get("entrustSign"),
        "testUserName",
        "name",
        "userName",
    )
    for key in ("entrustSign", "receiverSign"):
        for value in name_list(esd.get(key), "testUserName", "name", "userName"):
            if value not in entrust_person:
                entrust_person.append(value)

    # 原始记录侧无人员结构化字段时，退化为「报告 vs 委托单」双侧比对
    skip_sides = [] if org_person else [SIDE_ORIGIN]
    return compare_dimension("人员信息", rpt_person, org_person, entrust_person, skip_sides=skip_sides)


def _date_dimension(sd: Dict[str, Any], osd: Dict[str, Any], esd: Dict[str, Any]) -> Dict[str, Any]:
    """日期一致性/逻辑比对：委托日期 ≤ 检测日期 ≤ 报告签发日期"""
    entrust_date = first_str(esd.get("entrustDate"), esd.get("sampleReceiveTime"), esd.get("testDate"))
    org_test_date = first_str(osd.get("testDate"), osd.get("testStartDate"), osd.get("testEndDate"))
    report_date = first_str(sd.get("reportDate"), sd.get("issueDate"))

    entrust_values = [entrust_date] if entrust_date else []
    org_values = [org_test_date] if org_test_date else []
    rpt_values = [report_date] if report_date else []

    edt = parse_date(entrust_date)
    odt = parse_date(org_test_date)
    rdt = parse_date(report_date)

    logic_errors: List[str] = []
    if edt and odt and edt > odt:
        logic_errors.append(f"委托日期 {entrust_date} 晚于检测日期 {org_test_date}")
    if edt and rdt and edt > rdt:
        logic_errors.append(f"委托日期 {entrust_date} 晚于报告日期 {report_date}")
    if odt and rdt and odt > rdt:
        logic_errors.append(f"检测日期 {org_test_date} 晚于报告日期 {report_date}")

    if logic_errors:
        return {
            "dimension": "日期",
            "matched": MATCH_DIFF,
            "orgValue": org_values if org_values else missing_side("原始记录日期"),
            "rptValue": rpt_values if rpt_values else missing_side("报告日期"),
            "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
            "status": MATCH_DIFF,
            "summary": "；".join(logic_errors) + "，日期逻辑不成立",
        }

    # 委托单与报告两侧都有日期即视为日期口径一致（检测日期落在两日期之间属正常业务）
    if entrust_values and rpt_values:
        return {
            "dimension": "日期",
            "matched": MATCH_SAME,
            "orgValue": org_values if org_values else missing_side("原始记录日期"),
            "rptValue": rpt_values,
            "entrustValue": entrust_values,
            "status": MATCH_SAME,
            "summary": f"委托日期 {entrust_date} 不晚于报告日期 {report_date}，日期逻辑成立",
        }

    missing = missing_side("委托单日期") if not entrust_values else missing_side("报告日期")
    return {
        "dimension": "日期",
        "matched": MATCH_PENDING,
        "orgValue": org_values if org_values else missing_side("原始记录日期"),
        "rptValue": rpt_values if rpt_values else missing_side("报告日期"),
        "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
        "status": MATCH_PENDING,
        "summary": f"{missing}，无法完成日期逻辑比对",
    }


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单一致性审核
    desc: 先判断委托单是否存在（LIMS 委托单结构化数据是否有有效内容），缺失时直接判定不合规；存在时对委托单（entrustData）、原始记录（originRecordData）、报告（reportData）三方做交叉比对，重点审核工程信息、参建单位名称、人员信息、检测项目及日期的一致性，确保业务数据闭环可追溯
    integrations: LIMS系统数据获取
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    # 委托单缺失（结构化数据为空）：直接判定不合规，无法完成三方比对
    if not has_content(esd):
        payload: Dict[str, Any] = {
            "status": STATUS_INVALID,
            "matched": "无委托单文件",
            "summary": "未取到委托单结构化数据，无法对委托单、原始记录、报告三方信息做交叉比对，判定为不合规",
            "comparisons": [
                {
                    "dimension": "委托单",
                    "matched": "无委托单文件",
                    "orgValue": ["未提取到"] if not has_content(osd) else [first_str(osd.get("recordNo")) or "已提取"],
                    "rptValue": ["未提取到"] if not has_content(sd) else [first_str(sd.get("reportNo")) or "已提取"],
                    "entrustValue": "无委托单文件",
                    "status": MATCH_DIFF,
                    "summary": "委托单结构化数据缺失，三方一致性审核无法开展",
                }
            ],
        }
        logger.info("委托单一致性审核：委托单结构化数据缺失，判定不合规")
        return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))

    comparisons: List[Dict[str, Any]] = []

    # 1) 工程信息一致性（工程名称 / 工程编号 / 工程类别）
    rpt_project = first_values(
        sd,
        ["engName", "projectName", "projectNo", "testCategory"],
        ["name", "value"],
    )
    org_project = first_values(
        osd,
        ["engName", "projectName", "projectNo", "recordNo"],
        ["name", "value"],
    )
    entrust_project = first_values(
        esd,
        ["engNameNew", "projectName", "projectNo", "engName", "entrustNo"],
        ["name", "value"],
    )
    comparisons.append(compare_dimension("工程信息", rpt_project, org_project, entrust_project))

    # 2) 参建单位名称一致性
    comparisons.append(_unit_dimension(sd, osd, esd))

    # 3) 人员信息一致性
    comparisons.append(_person_dimension(sd, osd, esd))

    # 4) 检测项目一致性
    rpt_item = first_values(sd, ["archivesName", "testItems"], ["name", "value"])
    org_item = first_values(osd, ["archivesName", "testItems"], ["name", "value"])
    entrust_item = first_values(
        esd,
        ["parName", "archivesName", "testParams", "testItems"],
        ["name", "value"],
    )
    comparisons.append(compare_dimension("检测项目", rpt_item, org_item, entrust_item))

    # 5) 日期一致性与逻辑（委托日期 ≤ 检测日期 ≤ 报告日期）
    comparisons.append(_date_dimension(sd, osd, esd))

    payload = build_payload(
        comparisons,
        scope_label="委托单、原始记录、报告三方",
        pass_summary="委托单、原始记录、报告三方的工程信息、参建单位名称、人员信息、检测项目及日期等关键信息一致，业务数据闭环可追溯",
    )
    logger.info(
        "委托单一致性审核完成: status=%s, 不一致项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
    )
    return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))
