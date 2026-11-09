"""审核节点：委托单一致性审核（委托单/原始记录/报告三方按固定字段清单逐字段比对）"""
import json
import logging
import re
import unicodedata
from typing import Any, Dict, List, Sequence, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput, OriginBaseDataItem
from graphs.nodes._audit_utils import first_str, has_content
from graphs.nodes._crosscheck_utils import (
    MATCH_DIFF,
    MATCH_PENDING,
    MATCH_SAME,
    build_payload,
)
from graphs.nodes._file_item import build_grouped_result

logger = logging.getLogger(__name__)

# 三方比对的固定字段清单（顺序即报告展示顺序）：
# (展示字段名, 各侧取值候选键路径)。路径支持点号取嵌套字段（originRecordData.sample 为数组时自动展开）
_FIELD_SOURCES: Tuple[Tuple[str, Dict[str, Tuple[str, ...]]], ...] = (
    (
        "工程名称",
        {
            "report": ("engName", "projectName"),
            "origin": ("engName", "projectName"),
            "entrust": ("engNameNew", "engName", "projectName"),
        },
    ),
    (
        "委托单位",
        {
            "report": ("entrustUnit",),
            "origin": ("entrustUnit",),
            "entrust": ("entrustUnit", "委托单位"),
        },
    ),
    (
        "建设单位",
        {
            "report": ("buildUnit", "constructionBuildUnit"),
            "origin": ("buildUnit", "constructionBuildUnit"),
            "entrust": ("buildUnit", "建设单位"),
        },
    ),
    (
        "施工单位",
        {
            "report": ("constructionUnit", "buildCompany"),
            "origin": ("constructionUnit", "buildCompany"),
            "entrust": ("constructionUnit", "施工单位"),
        },
    ),
    (
        "监理单位",
        {
            "report": ("supervisionUnit", "superviseUnit"),
            "origin": ("supervisionUnit", "superviseUnit"),
            "entrust": ("supervisionUnit", "监理单位"),
        },
    ),
    (
        "检测项目",
        {
            "report": ("archivesName", "testItem"),
            "origin": ("archivesName", "testItem"),
            "entrust": ("parName", "archivesName"),
        },
    ),
    (
        "检测参数",
        {
            "report": ("paramName",),
            "origin": ("paramName", "testParams"),
            "entrust": ("testParams", "paramName"),
        },
    ),
    (
        "样品名称",
        {
            "report": ("sampleName",),
            "origin": ("sample.sampleName", "sampleName"),
            "entrust": ("sampleName",),
        },
    ),
    (
        "样品等级",
        {
            "report": ("sampleLevel", "sampleGrade"),
            "origin": ("sample.sampleLevel", "sampleLevel", "sampleGrade"),
            "entrust": ("productQualityLevel", "sampleLevel"),
        },
    ),
    (
        "样品数量",
        {
            "report": ("sampleAmount", "sampleCount"),
            "origin": ("sampleAmount", "sampleCount", "sample.sampleAmount"),
            "entrust": ("sampleAmount", "sampleCount"),
        },
    ),
    (
        "出厂日期",
        {
            "report": ("factoryDate", "manufactureDate"),
            "origin": ("factoryDate", "manufactureDate"),
            "entrust": ("factoryDate", "manufactureDate", "productionDate"),
        },
    ),
    (
        "批号",
        {
            "report": ("batchNo", "batchEntrance"),
            "origin": ("batchNo", "batchEntrance"),
            "entrust": ("batchEntrance", "batchNo"),
        },
    ),
    (
        "代表部位",
        {
            "report": ("representativeParts", "representPart"),
            "origin": ("representativeParts", "representPart"),
            "entrust": ("representativeParts", "representPart"),
        },
    ),
    (
        "样品状态",
        {
            "report": ("sampleShape", "sampleState"),
            "origin": ("sampleShape", "sampleState"),
            "entrust": ("sampleShape", "sampleState"),
        },
    ),
    (
        "生产单位",
        {
            "report": ("manufacturer", "producer"),
            "origin": ("manufacturer", "producer"),
            "entrust": ("manufacturer", "producer"),
        },
    ),
    (
        "规格型号",
        {
            "report": ("specificationModel", "specModel", "specification"),
            "origin": ("specificationModel", "specModel", "specification"),
            "entrust": ("specificationModel", "specModel", "specification"),
        },
    ),
    (
        "龄期",
        {
            "report": ("agePeriod", "age"),
            "origin": ("agePeriod", "age"),
            "entrust": ("agePeriod", "age"),
        },
    ),
)

# 侧标识 → 展示名
_SIDE_LABEL: Dict[str, str] = {"report": "报告", "origin": "原始记录", "entrust": "委托单"}
_SIDES: Tuple[str, ...] = ("report", "origin", "entrust")

# 「没有提取到」的占位值：/ 与 \（含全角）
_BLANK_MARKERS = frozenset({"/", "\\", "／", "＼"})

# 多值字段的分隔符（同一份文档里多值写法差异按集合比对）
_MULTI_SEPARATORS = re.compile(r"[、,，;；|\n]+")


def _is_blank_marker(text: Any) -> bool:
    """判断取值是否为「没有数据」的占位符（/ 或 \\）"""
    return str(text or "").strip() in _BLANK_MARKERS


def _pluck(obj: Any, path: str) -> List[Any]:
    """按点号路径取值，支持数组自动展开（如 originRecordData.sample.sampleName）"""
    current: List[Any] = [obj]
    for part in path.split("."):
        nxt: List[Any] = []
        for node in current:
            if isinstance(node, dict) and part in node:
                nxt.append(node.get(part))
            elif isinstance(node, list):
                for item in node:
                    if isinstance(item, dict) and part in item:
                        nxt.append(item.get(part))
        current = nxt
        if not current:
            return []
    return current


def _texts(value: Any) -> List[str]:
    """把任意取值摊平成字符串列表（对象优先取名称类子键）"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, bool):
        return ["是" if value else "否"]
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, dict):
        for key in ("name", "code", "value", "label", "text"):
            if key in value:
                return _texts(value.get(key))
        texts: List[str] = []
        for item in value.values():
            texts.extend(_texts(item))
        return texts
    if isinstance(value, (list, tuple)):
        texts = []
        for item in value:
            texts.extend(_texts(item))
        return texts
    return [str(value)]


def _side_texts(obj: Dict[str, Any], paths: Sequence[str]) -> Tuple[bool, List[str]]:
    """取某一份文档中该字段的取值

    返回 (是否有数据, 取值列表)：
    - 键不存在 → 没有数据
    - 取值为 "/"、"\\" → 视为没有数据（继续尝试下一个候选键）
    - 取值为空字符串 → 视为**有数据**（按约定的口径）
    """
    for path in paths:
        raw_values: List[Any] = _pluck(obj, path)
        if not raw_values:
            continue
        texts: List[str] = []
        for raw in raw_values:
            texts.extend(_texts(raw))
        kept: List[str] = [text.strip() for text in texts if not _is_blank_marker(text)]
        if not kept:
            continue
        return True, kept
    return False, []


def _norm_token(text: str) -> str:
    """单值归一：全角转半角、去空白、小写；纯数字统一为数值写法"""
    token: str = unicodedata.normalize("NFKC", str(text or "")).strip()
    token = re.sub(r"\s+", "", token).lower()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", token):
        try:
            return f"{float(token):g}"
        except ValueError:
            return token
    return token


def _norm_values(values: Sequence[str]) -> List[str]:
    """多值归一：按常见分隔符拆分后去重排序，用于集合比对"""
    tokens: List[str] = []
    for value in values:
        for part in _MULTI_SEPARATORS.split(value):
            token: str = _norm_token(part)
            if token and token not in tokens:
                tokens.append(token)
    return sorted(tokens)


def _display(values: Sequence[str]) -> str:
    """展示原文取值（去重保序，空值显示为「空」）"""
    shown: List[str] = []
    for value in values:
        text: str = str(value or "").strip()
        if text and text not in shown:
            shown.append(text)
    if not shown:
        return "空"
    return "、".join(shown)


def _field_compare_item(label: str, sides: Dict[str, Tuple[bool, List[str]]]) -> Dict[str, Any] | None:
    """按「有一份存在就要比对、缺失或不同即不一致」的规则产出单字段结论"""
    present_sides: List[str] = [side for side in _SIDES if sides[side][0]]
    display_values: Dict[str, Any] = {
        "reportValue": _display(sides["report"][1]) if sides["report"][0] else "未提取到",
        "originValue": _display(sides["origin"][1]) if sides["origin"][0] else "未提取到",
        "entrustValue": _display(sides["entrust"][1]) if sides["entrust"][0] else "未提取到",
    }
    # 三份数据都没有该字段：不审核
    if not present_sides:
        return None

    missing_sides: List[str] = [side for side in _SIDES if not sides[side][0]]
    if missing_sides:
        missing_text: str = "、".join(_SIDE_LABEL[side] for side in missing_sides)
        compare_item: Dict[str, Any] = {
            "dimension": label,
            "matched": MATCH_DIFF,
            "status": MATCH_DIFF,
            "summary": f"{missing_text}未提取到该字段数据，判为不一致",
        }
        compare_item.update(display_values)
        return compare_item

    base: List[str] = _norm_values(sides[present_sides[0]][1])
    diff_sides: List[str] = [
        _SIDE_LABEL[side] for side in present_sides[1:] if _norm_values(sides[side][1]) != base
    ]
    if diff_sides:
        detail: str = "、".join(
            f"{_SIDE_LABEL[side]}「{_display(sides[side][1])}」" for side in _SIDES
        )
        compare_item = {
            "dimension": label,
            "matched": MATCH_DIFF,
            "status": MATCH_DIFF,
            "summary": f"三方取值不一致：{detail}",
        }
        compare_item.update(display_values)
        return compare_item

    compare_item = {
        "dimension": label,
        "matched": MATCH_SAME,
        "status": MATCH_SAME,
        "summary": f"三方一致（{_display(sides[present_sides[0]][1])}）",
    }
    compare_item.update(display_values)
    return compare_item


def _missing_entrust_payload(sd: Dict[str, Any], osd: Dict[str, Any]) -> Dict[str, Any]:
    """构造「委托单未取到」的待确认结论（不直接判不合规）"""
    reason_text: str = "LIMS 未取到委托单结构化数据（接口未返回或委托单缺失），可能不在 LIMS 系统中或委托单尚未录入"
    return {
        "status": MATCH_PENDING,
        "matched": MATCH_PENDING,
        "summary": f"{reason_text}，无法对委托单、原始记录、报告三方信息做交叉比对，本次判定为待确认",
        "comparisons": [
            {
                "dimension": "委托单",
                "matched": MATCH_PENDING,
                "reportValue": "未提取到" if not has_content(sd) else (first_str(sd.get("reportNo")) or "已提取"),
                "originValue": "未提取到" if not has_content(osd) else (first_str(osd.get("recordNo")) or "已提取"),
                "entrustValue": "未取到",
                "status": MATCH_PENDING,
                "summary": reason_text,
            }
        ],
    }


_OUTPUT_LABEL: str = "委托单一致性审核"


def _audit_single(
    sd: Dict[str, Any],
    esd: Dict[str, Any],
    osd: Dict[str, Any],
) -> Dict[str, Any]:
    """对单份原始记录执行「委托单-原始记录-报告」三方逐字段比对"""
    # 委托单缺失（结构化数据为空）：降级为待确认，不直接判不合规
    if not has_content(esd):
        return _missing_entrust_payload(sd, osd)

    side_data: Dict[str, Dict[str, Any]] = {"report": sd, "origin": osd, "entrust": esd}

    comparisons: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for label, sources in _FIELD_SOURCES:
        values: Dict[str, Tuple[bool, List[str]]] = {
            side: _side_texts(side_data[side], sources[side]) for side in _SIDES
        }
        item: Dict[str, Any] | None = _field_compare_item(label, values)
        if item is None:
            skipped.append(label)
            continue
        comparisons.append(item)

    if comparisons:
        pass_summary: str = "委托单、该份原始记录、报告三方的工程名称、单位信息、检测项目与参数、样品信息等关键字段逐项一致，业务数据闭环可追溯"
    else:
        pass_summary = "委托单、该份原始记录、报告三方均未提取到本次需比对的字段数据，本维度不审核"

    payload: Dict[str, Any] = build_payload(
        comparisons,
        scope_label="委托单、该份原始记录、报告三方",
        pass_summary=pass_summary,
    )
    if skipped:
        skipped_text: str = f"；未审核字段（三方均无数据）：{'、'.join(skipped)}"
        payload["summary"] = f"{payload.get('summary', '')}{skipped_text}"
    payload["skippedFields"] = skipped
    return payload


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单一致性审核
    desc: 委托单结构化数据为空时降级为待确认并说明原因（不直接判定不合规）；对 originBaseData 中的每一份原始记录文件分别单独与委托单、报告比对（工程名称、委托单位、建设单位、施工单位、监理单位、检测项目、检测参数、样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期等字段），结果不跨文件合并，按文件分组输出 entrustAudit（JSON 字符串：label + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,matched,summary,comparisons,skippedFields}]）；仅原始记录侧逐份，报告与委托单侧为单份合并视图；无原始记录时按报告与委托单比对一次且 fileItem 为空
    integrations: LIMS系统数据获取
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    if not has_content(esd):
        logger.warning("委托单一致性审核：委托单结构化数据为空，判定为待确认")

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        single: Dict[str, Any] = _audit_single(sd, esd, {})
        single["label"] = _OUTPUT_LABEL
        single["fileItem"] = []
        return EntrustConsistencyOutput(entrustAudit=json.dumps(single, ensure_ascii=False))

    file_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        conclusion: Dict[str, Any] = _audit_single(sd, esd, file_data)
        conclusion["fileIndex"] = item.fileIndex
        conclusion["fileName"] = item.fileName
        conclusion["itemStatus"] = str(conclusion.get("status", "") or "")
        file_items.append(conclusion)

    logger.info(
        "委托单一致性审核完成：共 %d 份，各份结论 %s",
        len(items),
        [row.get("itemStatus") for row in file_items],
    )
    return EntrustConsistencyOutput(entrustAudit=build_grouped_result(_OUTPUT_LABEL, file_items))
