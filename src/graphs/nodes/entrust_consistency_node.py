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
    build_payload,
    compare_dimension,
    first_values,
    missing_side,
    name_list,
)

logger = logging.getLogger(__name__)


def _unit_dimension(sd: Dict[str, Any], osd: Dict[str, Any], esd: Dict[str, Any]) -> Dict[str, Any]:
    """委托单位一致性：报告侧、原始记录侧、委托单侧均比对「委托单位」（entrustUnit）。

    说明：报告结构化数据仅含委托单位（entrustUnit）与检测机构（testUnit）；委托单（type=5）含
    委托单位及建设/施工/监理单位（constructionUnit/buildUnit/supervisionUnit）。两方唯一可对齐的
    参建方是「委托单位」，其余单位在对面缺失，若纳入双向比对会产生「报告侧 X 未在委托单中体现 /
    委托单侧 Y 未在报告中体现」的误判，故本维度收敛为委托单位一致性比对。
    """
    rpt_values: List[str] = name_list(sd.get("entrustUnit"), "name", "unitName", "value")
    org_values: List[str] = name_list(osd.get("entrustUnit"), "name", "unitName", "value")
    entrust_values: List[str] = name_list(esd.get("entrustUnit"), "name", "unitName", "value")

    # 原始记录通常不记录委托单位：仅在原始记录侧有数据时才纳入比对，避免整项挂起
    skip_sides = [] if org_values else [SIDE_ORIGIN]
    return compare_dimension(
        "委托单位",
        rpt_values,
        org_values,
        entrust_values,
        skip_sides=skip_sides,
    )


def _person_dimension(sd: Dict[str, Any], osd: Dict[str, Any], esd: Dict[str, Any]) -> Dict[str, Any]:
    """人员信息一致性：检测/审核/记录人员姓名三方比对（原始记录侧通常无结构化人员字段）。

    注意：委托单（type=5）标准结构仅含委托人（entrustSign）/收样人（receiverSign），不含「检测人员」。
    委托人与检测人员角色不同、不可直接比对，故委托单侧只读取检测人员类字段（testUsers/participants/
    testers），不再注入签署人；委托单未提供检测人员时该维度如实降级为待确认，避免与报告检测人员误判不一致。
    """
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
        esd.get("testUsers") or esd.get("participants") or esd.get("testers"),
        "testUserName",
        "name",
        "userName",
    )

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
    desc: 先读取 LIMS 委托单取数状态，取数失败或无委托单数据时降级为待确认并说明原因（不直接判定不合规）；取到委托单时对委托单（entrustData）、原始记录（originRecordData）、报告（reportData）三方做交叉比对，重点审核工程信息、委托单位、人员信息、检测项目及日期的一致性，确保业务数据闭环可追溯
    integrations: LIMS系统数据获取
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}
    fetch_status: Dict[str, Any] = state.entrustFetchStatus if isinstance(state.entrustFetchStatus, dict) else {}
    fetch_state: str = str(fetch_status.get("status") or "").strip()
    fetch_message: str = str(fetch_status.get("message") or "").strip()
    fetch_report_no: str = str(fetch_status.get("reportNo") or "").strip()

    # 委托单缺失（结构化数据为空）：区分「接口取数失败」与「接口正常但无委托单数据」，统一降级为待确认
    if not has_content(esd):
        if fetch_state == "error":
            reason_text: str = f"LIMS 委托单接口取数失败（{fetch_message or '未知错误'}）"
        else:
            reason_text = (
                f"LIMS 未返回委托单数据（报告编号 {fetch_report_no or '未知'}）"
                "，可能是报告编号不在 LIMS 系统中或委托单尚未录入"
            )
        payload: Dict[str, Any] = {
            "status": MATCH_PENDING,
            "matched": MATCH_PENDING,
            "summary": f"{reason_text}，无法对委托单、原始记录、报告三方信息做交叉比对，本次判定为待确认",
            "comparisons": [
                {
                    "dimension": "委托单",
                    "matched": MATCH_PENDING,
                    "orgValue": ["未提取到"] if not has_content(osd) else [first_str(osd.get("recordNo")) or "已提取"],
                    "rptValue": ["未提取到"] if not has_content(sd) else [first_str(sd.get("reportNo")) or "已提取"],
                    "entrustValue": "未取到",
                    "status": MATCH_PENDING,
                    "summary": reason_text,
                }
            ],
        }
        logger.warning("委托单一致性审核：%s，判定为待确认（fetchState=%s）", reason_text, fetch_state)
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
        pass_summary="委托单、原始记录、报告三方的工程信息、委托单位、人员信息、检测项目及日期等关键信息一致，业务数据闭环可追溯",
    )
    logger.info(
        "委托单一致性审核完成: status=%s, 不一致项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
    )
    return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))
