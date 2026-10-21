"""审核节点：原始记录一致性审核（代码实现，对原始记录/报告/委托单三方结构化数据做交叉比对）"""
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import RecordCrosscheckInput, RecordCrosscheckOutput
from graphs.nodes._audit_utils import first_str, norm, parse_date, has_content

logger = logging.getLogger(__name__)

# 标准编号（如 GB 50204-2015 / JGJ/T 23-2011 / GB/T 50081-2019）提取正则
_STD_CODE_RE = re.compile(r"[A-Za-z]{2,}(?:/[A-Za-z])?\s*\d+(?:\.\d+)?\s*[-—–]\s*\d{4}")


def _std_code_of(text: str) -> str:
    """从标准文本中提取标准编号并归一化，提取失败返回空串"""
    matched = _STD_CODE_RE.search(str(text or ""))
    return norm(matched.group(0)) if matched else ""


def _keys(values: List[str], key_extractor: Optional[Callable[[str], str]]) -> List[str]:
    """生成比对键：优先用 key_extractor 提取（如标准编号），失败回落原文归一化"""
    keys: List[str] = []
    for value in values:
        key = key_extractor(value) if key_extractor else ""
        keys.append(key if key else norm(value))
    return keys

# 一致性判定可用状态
STATUS_PASS = "通过"
STATUS_FAIL = "不通过"
STATUS_PENDING = "待确认"
STATUS_INVALID = "不合规"

# 单维度一致性判定值
MATCH_SAME = "一致"
MATCH_DIFF = "不一致"
MATCH_PENDING = "待确认"


def _name_list(raw: Any, *keys: str) -> List[str]:
    """从人员/仪器列表中提取指定名称字段（兼容 list[dict] 与 list[str]），去重保序"""
    names: List[str] = []
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    for it in items:
        name = ""
        if isinstance(it, dict):
            for key in keys:
                name = first_str(it.get(key))
                if name:
                    break
        elif isinstance(it, str):
            name = it.strip()
        if name and name not in names:
            names.append(name)
    return names


def _text_list(raw: Any, *keys: str) -> List[str]:
    """从文本/列表/字典列表字段中提取字符串列表（去空去重保序）"""
    values: List[str] = []
    raw_items = raw if isinstance(raw, list) else [raw]
    for it in raw_items:
        text = ""
        if isinstance(it, dict):
            for key in keys:
                text = first_str(it.get(key))
                if text:
                    break
        elif isinstance(it, (str, int, float)):
            text = str(it).strip()
        if text and text not in values:
            values.append(text)
    return values


def _first_values(data: Dict[str, Any], keys: List[str], name_keys: List[str]) -> List[str]:
    """按候选字段名依次取第一个非空值（列表值则展开）"""
    for key in keys:
        if key not in data:
            continue
        values = _text_list(data.get(key), *name_keys)
        if values:
            return values
    return []


def _missing_side(prefix: str) -> str:
    """构造缺失侧文本，如「无原始记录信息」"""
    return f"无{prefix}信息"


def _compare_dimension(
    dimension: str,
    rpt_values: List[str],
    org_values: List[str],
    entrust_values: List[str],
    *,
    key_extractor: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """三方一致性比对：报告侧为基准，与原始记录侧、委托单侧逐一比对。

    比对键由 key_extractor 提取（如标准编号），默认使用归一化原文；
    命中判定采用双向包含匹配，兼容同一内容的不同写法/字段顺序。
    """
    if not rpt_values and not org_values and not entrust_values:
        return {
            "dimension": dimension,
            "matched": MATCH_PENDING,
            "orgValue": _missing_side("原始记录"),
            "rptValue": _missing_side("报告"),
            "entrustValue": _missing_side("委托单"),
            "status": MATCH_PENDING,
            "summary": "三方均未提取到该项信息，无法比对",
        }

    rpt_norm: List[str] = _keys(rpt_values, key_extractor)
    org_norm: List[str] = _keys(org_values, key_extractor)
    entrust_norm: List[str] = _keys(entrust_values, key_extractor)

    def _hit(value: str, pool: List[str]) -> bool:
        return any(value in other or other in value for other in pool if value and other)

    diffs: List[str] = []
    pending_sides: List[str] = []

    # 报告侧 vs 原始记录侧
    if rpt_norm and org_norm:
        miss = [orig for orig, n in zip(rpt_values, rpt_norm) if not _hit(n, org_norm)]
        if miss:
            diffs.append(f"报告侧 {miss} 未在原始记录中体现")
        extra = [orig for orig, n in zip(org_values, org_norm) if not _hit(n, rpt_norm)]
        if extra:
            diffs.append(f"原始记录侧 {extra} 未在报告中体现")
    elif rpt_norm:
        pending_sides.append(_missing_side("原始记录"))
    elif org_norm:
        pending_sides.append(_missing_side("报告"))

    # 报告侧 vs 委托单侧（委托单侧有数据才比对）
    if rpt_norm and entrust_norm:
        miss_es = [orig for orig, n in zip(rpt_values, rpt_norm) if not _hit(n, entrust_norm)]
        if miss_es:
            diffs.append(f"报告侧 {miss_es} 未在委托单中体现")
    elif rpt_norm and not entrust_norm:
        pending_sides.append(_missing_side("委托单"))

    if diffs:
        matched = MATCH_DIFF
        status = MATCH_DIFF
        summary = "；".join(diffs)
    elif pending_sides:
        matched = pending_sides[0]
        status = MATCH_PENDING
        summary = f"{'、'.join(pending_sides)}，该项无法完成三方一致性比对"
    else:
        matched = MATCH_SAME
        status = MATCH_SAME
        summary = f"{dimension}三方一致"

    return {
        "dimension": dimension,
        "matched": matched,
        "orgValue": org_values if org_values else _missing_side("原始记录"),
        "rptValue": rpt_values if rpt_values else _missing_side("报告"),
        "entrustValue": entrust_values if entrust_values else _missing_side("委托单"),
        "status": status,
        "summary": summary,
    }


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
            "orgValue": _missing_side("原始记录日期"),
            "rptValue": _missing_side("报告日期"),
            "entrustValue": entrust_values if entrust_values else _missing_side("委托单日期"),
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
            "entrustValue": entrust_values if entrust_values else _missing_side("委托单日期"),
            "status": MATCH_DIFF,
            "summary": f"原始记录检测日期 {org_test_date} 晚于报告日期 {report_date}，日期逻辑不成立",
        }

    if not org_values or not rpt_values:
        missing = _missing_side("原始记录日期") if not org_values else _missing_side("报告日期")
        return {
            "dimension": "日期",
            "matched": missing,
            "orgValue": org_values if org_values else _missing_side("原始记录日期"),
            "rptValue": rpt_values if rpt_values else _missing_side("报告日期"),
            "entrustValue": entrust_values if entrust_values else _missing_side("委托单日期"),
            "status": MATCH_PENDING,
            "summary": f"{missing}，无法完成日期逻辑比对",
        }

    return {
        "dimension": "日期",
        "matched": MATCH_SAME,
        "orgValue": org_values,
        "rptValue": rpt_values,
        "entrustValue": entrust_values if entrust_values else _missing_side("委托单日期"),
        "status": MATCH_SAME,
        "summary": f"检测日期 {org_test_date} 不晚于报告日期 {report_date}，日期逻辑成立",
    }


def _build_payload(comparisons: List[Dict[str, Any]]) -> Dict[str, Any]:
    """汇总各维度比对结果，生成整体一致性结论（status + matched + summary + comparisons）"""
    diff_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_DIFF]
    pending_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_PENDING]
    same_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_SAME]

    if diff_items:
        status = STATUS_FAIL
        matched = MATCH_DIFF
        names = "、".join(str(item.get("dimension", "")) for item in diff_items)
        summary = f"报告、原始记录、委托单三方比对发现 {len(diff_items)} 项不一致：{names}"
        if pending_items:
            pending_names = "、".join(str(item.get("dimension", "")) for item in pending_items)
            summary = f"{summary}；另 {pending_names} 因数据缺失无法比对"
    elif pending_items and not same_items:
        status = STATUS_PENDING
        matched = str(pending_items[0].get("matched", MATCH_PENDING))
        names = "、".join(str(item.get("dimension", "")) for item in pending_items)
        summary = f"共 {len(pending_items)} 项关键信息因数据缺失无法完成三方比对：{names}"
    elif pending_items:
        status = STATUS_PENDING
        matched = MATCH_SAME
        names = "、".join(str(item.get("dimension", "")) for item in pending_items)
        summary = f"{len(same_items)} 项关键信息三方一致；{names} 因数据缺失无法完成比对，需补充资料后确认"
    else:
        status = STATUS_PASS
        matched = MATCH_SAME
        summary = "报告、原始记录、委托单三方的检测结果、检测标准、仪器设备、检测参与人员及日期等关键信息一致，业务数据闭环可追溯"

    return {
        "status": status,
        "matched": matched,
        "summary": summary,
        "comparisons": comparisons,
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
    rpt_result = _first_values(
        sd,
        ["testResult", "results", "detectionResult", "result", "conclusion"],
        ["value", "name"],
    )
    org_result = _first_values(
        osd,
        ["testResult", "results", "testData", "result", "conclusion"],
        ["value", "name"],
    )
    entrust_result = _first_values(
        esd,
        ["testParams", "testItems", "detectionItems", "testResult"],
        ["name", "value"],
    )
    comparisons: List[Dict[str, Any]] = [
        _compare_dimension("检测结果", rpt_result, org_result, entrust_result)
    ]

    # 2) 检测标准一致性（归一化包含比对，兼容标准号写法差异）
    rpt_std = _first_values(
        sd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    org_std = _first_values(
        osd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    entrust_std = _first_values(
        esd,
        ["detectionStandards", "testStandard", "standards"],
        ["standardName", "code", "name"],
    )
    comparisons.append(
        _compare_dimension("检测标准", rpt_std, org_std, entrust_std, key_extractor=_std_code_of)
    )

    # 3) 仪器设备一致性
    rpt_dev = _name_list(
        sd.get("equipment") or sd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    org_dev = _name_list(
        osd.get("equipment") or osd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    entrust_dev = _name_list(
        esd.get("equipment") or esd.get("instruments"),
        "instrument_name",
        "instrumentName",
        "name",
        "equipmentName",
    )
    comparisons.append(_compare_dimension("仪器设备", rpt_dev, org_dev, entrust_dev))

    # 4) 检测参与人员一致性
    rpt_person = _name_list(
        sd.get("testUsers") or sd.get("participants") or sd.get("testers"),
        "name",
        "userName",
    )
    org_person = _name_list(
        osd.get("participants") or osd.get("testUsers") or osd.get("testers"),
        "name",
        "userName",
    )
    entrust_person = _name_list(
        esd.get("testUsers") or esd.get("participants") or esd.get("testers"),
        "name",
        "userName",
    )
    comparisons.append(_compare_dimension("检测参与人员", rpt_person, org_person, entrust_person))

    # 5) 日期一致性与逻辑
    comparisons.append(_date_dimension(sd, osd, esd))

    payload = _build_payload(comparisons)
    logger.info(
        "原始记录一致性审核完成: status=%s, 不一致项=%s",
        payload.get("status"),
        [item.get("dimension") for item in comparisons if item.get("status") == MATCH_DIFF],
    )
    return RecordCrosscheckOutput(originRecordAudit=json.dumps(payload, ensure_ascii=False))
