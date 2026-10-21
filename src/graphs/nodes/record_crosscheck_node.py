"""审核节点：原始记录一致性审核（代码实现，对原始记录/报告/委托单三方结构化数据做交叉比对）"""
import json
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput
from graphs.nodes._audit_utils import first_str, has_content, parse_date
from graphs.nodes._crosscheck_utils import (
    MATCH_DIFF,
    MATCH_PENDING,
    MATCH_SAME,
    STATUS_INVALID,
    build_payload,
    compare_dimension,
    first_values,
    missing_side,
    name_list,
    std_code_of,
)

logger = logging.getLogger(__name__)


def _date_dimension(
    sd: Dict[str, Any],
    osd: Dict[str, Any],
    esd: Dict[str, Any],
) -> Dict[str, Any]:
    """日期一致性/逻辑比对：检测日期 vs 报告日期 vs 委托日期"""
    report_date = first_str(sd.get("reportDate"))
    org_test_date = first_str(osd.get("testDate"), osd.get("reportDate"))
    entrust_date = first_str(esd.get("entrustDate"), esd.get("testDate"))

    rpt_values = [report_date] if report_date else []
    org_values = [org_test_date] if org_test_date else []
    entrust_values = [entrust_date] if entrust_date else []

    if not rpt_values and not org_values:
        return {
            "dimension": "日期",
            "matched": MATCH_PENDING,
            "orgValue": missing_side("原始记录日期"),
            "rptValue": missing_side("报告日期"),
            "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
            "status": MATCH_PENDING,
            "summary": "报告与原始记录均未提取到日期信息，无法比对",
        }

    ddt = parse_date(org_test_date)
    rdt = parse_date(report_date)

    if ddt and rdt and ddt > rdt:
        return {
            "dimension": "日期",
            "matched": MATCH_DIFF,
            "orgValue": org_values,
            "rptValue": rpt_values,
            "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
            "status": MATCH_DIFF,
            "summary": f"原始记录检测日期 {org_test_date} 晚于报告日期 {report_date}，日期逻辑不成立",
        }

    if not org_values or not rpt_values:
        missing = missing_side("原始记录日期") if not org_values else missing_side("报告日期")
        return {
            "dimension": "日期",
            "matched": missing,
            "orgValue": org_values if org_values else missing_side("原始记录日期"),
            "rptValue": rpt_values if rpt_values else missing_side("报告日期"),
            "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
            "status": MATCH_PENDING,
            "summary": f"{missing}，无法完成日期逻辑比对",
        }

    return {
        "dimension": "日期",
        "matched": MATCH_SAME,
        "orgValue": org_values,
        "rptValue": rpt_values,
        "entrustValue": entrust_values if entrust_values else missing_side("委托单日期"),
        "status": MATCH_SAME,
        "summary": f"检测日期 {org_test_date} 不晚于报告日期 {report_date}，日期逻辑成立",
    }


def record_crosscheck_node(state: RecordCrosscheckInput, config: RunnableConfig, runtime: Runtime[Context]) -> RecordCrosscheckOutput:
    """
    title: 原始记录一致性审核
    desc: 对原始记录（originRecordData）、报告（reportData）、委托单（entrustData）三方结构化数据做交叉比对，重点审核检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息在三方之间的一致性，确保业务数据闭环可追溯；原始记录结构化数据缺失时直接判定为不合规
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}
    osd: Dict[str, Any] = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    # 原始记录缺失（结构化数据为空）：直接判定不合规，无法完成三方比对
    if not has_content(osd):
        payload: Dict[str, Any] = {
            "status": STATUS_INVALID,
            "matched": "无原始记录文件",
            "summary": "未取到原始记录结构化数据，无法对原始记录、报告、委托单三方信息做交叉比对，判定为不合规",
            "comparisons": [
                {
                    "dimension": "原始记录",
                    "matched": "无原始记录文件",
                    "orgValue": "无原始记录文件",
                    "rptValue": ["未提取到"] if not has_content(sd) else [first_str(sd.get("reportNo")) or "已提取"],
                    "entrustValue": ["未提取到"] if not has_content(esd) else [first_str(esd.get("entrustNo")) or "已提取"],
                    "status": MATCH_DIFF,
                    "summary": "原始记录结构化数据缺失，三方一致性审核无法开展",
                }
            ],
        }
        logger.info("原始记录一致性审核：原始记录结构化数据缺失，判定不合规")
        return RecordCrosscheckOutput(originRecordAudit=json.dumps(payload, ensure_ascii=False))

    # 1) 检测结果一致性（精确比对，排除写法差异导致的误判）
    rpt_result = first_values(
        sd,
        ["testResult", "results", "detectionResult", "result", "conclusion"],
        ["value", "name"],
    )
    org_result = first_values(
        osd,
        ["testResult", "results", "testData", "result", "conclusion"],
        ["value", "name"],
    )
    entrust_result = first_values(
        esd,
        ["testParams", "testItems", "detectionItems", "testResult"],
        ["name", "value"],
    )
    comparisons: List[Dict[str, Any]] = [
        compare_dimension("检测结果", rpt_result, org_result, entrust_result)
    ]

    # 2) 检测标准一致性（归一化包含比对，兼容标准号写法差异）
    rpt_std = first_values(
        sd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    org_std = first_values(
        osd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    entrust_std = first_values(
        esd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    comparisons.append(
        compare_dimension("检测标准", rpt_std, org_std, entrust_std, key_extractor=std_code_of)
    )

    # 3) 仪器设备一致性
    rpt_dev = name_list(
        sd.get("equipment") or sd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    org_dev = name_list(
        osd.get("equipment") or osd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    entrust_dev = name_list(
        esd.get("equipment") or esd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    comparisons.append(compare_dimension("仪器设备", rpt_dev, org_dev, entrust_dev))

    # 4) 检测参与人员一致性
    rpt_person = name_list(
        sd.get("testUsers") or sd.get("participants") or sd.get("testers"),
        "name",
        "userName",
        "testUserName",
    )
    org_person = name_list(
        osd.get("participants") or osd.get("testUsers") or osd.get("testers"),
        "name",
        "userName",
        "testUserName",
    )
    entrust_person = name_list(
        esd.get("testUsers") or esd.get("participants") or esd.get("testers"),
        "name",
        "userName",
        "testUserName",
    )
    comparisons.append(compare_dimension("检测参与人员", rpt_person, org_person, entrust_person))

    # 5) 日期一致性与逻辑
    comparisons.append(_date_dimension(sd, osd, esd))

    payload = build_payload(
        comparisons,
        scope_label="报告、原始记录、委托单三方",
        pass_summary="报告、原始记录、委托单三方的检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息一致，业务数据闭环可追溯",
    )
    logger.info(
        "原始记录一致性审核完成: status=%s, 不一致项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
    )
    return RecordCrosscheckOutput(originRecordAudit=json.dumps(payload, ensure_ascii=False))
