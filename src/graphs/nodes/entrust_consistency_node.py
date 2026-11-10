"""审核节点：委托单基础信息一致性审核（委托单/原始记录/报告三方按固定字段清单逐字段比对）"""
import json
import logging
import re
import unicodedata
from typing import Any, Dict, List, Sequence, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EntrustConsistencyInput, EntrustConsistencyOutput, OriginBaseDataItem
from graphs.nodes._audit_utils import has_content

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

# 整侧数据缺失时写入子项取值中的文案
_SIDE_MISSING_TEXT: Dict[str, str] = {
    "report": "报告文件不存在",
    "origin": "原始记录文件不存在",
    "entrust": "委托单文件不存在",
}

# 结论取值：子项只有一致/不一致，整体只有通过/不通过
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"
_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"

_OUTPUT_LABEL: str = "委托单基础信息一致性审核"


def _origin_views(items: Sequence[OriginBaseDataItem]) -> List[Tuple[int, str, Dict[str, Any]]]:
    """构造原始记录视图：无原始记录入参时给一个缺位视图，保证三方仍比对一次"""
    views: List[Tuple[int, str, Dict[str, Any]]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        views.append((item.fileIndex, str(item.fileName or "").strip(), file_data))
    if not views:
        views.append((0, "", {}))
    return views


def _side_display(side: str, values: Tuple[bool, List[str]], exists: bool, file_name: str) -> str:
    """单侧展示值：整侧缺数据 → 「XX文件不存在」；有数据但字段缺失 → 「未提取到」"""
    if not exists:
        if side == "origin" and file_name:
            return f"{_SIDE_MISSING_TEXT[side]}（{file_name}）"
        return _SIDE_MISSING_TEXT[side]
    if values[0]:
        return _display(values[1])
    return "未提取到"


def _detail_entry(
    label: str,
    values: Dict[str, Tuple[bool, List[str]]],
    side_exists: Dict[str, bool],
    file_name: str,
) -> Dict[str, Any] | None:
    """产出单条明细（「原始记录份数 × 字段」平铺），三方均无该字段时返回 None（不审核）"""
    missing_file_sides: List[str] = [side for side in _SIDES if not side_exists[side]]
    present_sides: List[str] = [side for side in _SIDES if values[side][0]]
    if not missing_file_sides and not present_sides:
        return None

    report_text: str = _side_display("report", values["report"], side_exists["report"], file_name)
    origin_text: str = _side_display("origin", values["origin"], side_exists["origin"], file_name)
    entrust_text: str = _side_display("entrust", values["entrust"], side_exists["entrust"], file_name)
    # 原始记录侧展示值需要带上所在文件名，便于定位到具体文件
    if side_exists["origin"] and values["origin"][0] and file_name:
        origin_text = f"{origin_text}（{file_name}）"

    if missing_file_sides:
        missing_text: str = "、".join(
            _SIDE_MISSING_TEXT[side] + (f"（{file_name}）" if side == "origin" and file_name else "")
            for side in missing_file_sides
        )
        sub_status: str = _SUB_SAME
        summary: str = f"{missing_text}，该侧未提供数据，未参与「{label}」比对，按一致处理"
    elif len(present_sides) < len(_SIDES):
        missing_names: str = "、".join(_SIDE_LABEL[side] for side in _SIDES if not values[side][0])
        sub_status = _SUB_DIFF
        summary = f"{missing_names}未提取到「{label}」数据，判为不一致"
    else:
        base: List[str] = _norm_values(values[present_sides[0]][1])
        diff_sides: List[str] = [
            side for side in present_sides[1:] if _norm_values(values[side][1]) != base
        ]
        if diff_sides:
            detail: str = "、".join(
                f"{_SIDE_LABEL[side]}「{_display(values[side][1])}」"
                + (f"（{file_name}）" if side == "origin" and file_name else "")
                for side in _SIDES
            )
            sub_status = _SUB_DIFF
            summary = f"三方取值不一致：{detail}"
        else:
            sub_status = _SUB_SAME
            summary = f"三方一致（{_display(values[present_sides[0]][1])}）"

    return {
        "reviewContent": label,
        "rptReviewValue": report_text,
        "originReviewValue": origin_text,
        "entrustReviewValue": entrust_text,
        "subStatus": sub_status,
        "summary": summary,
    }


def _detail_entries(
    sd: Dict[str, Any],
    esd: Dict[str, Any],
    views: Sequence[Tuple[int, str, Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """按「原始记录份数 × 固定字段清单」产出全部明细"""
    entries: List[Dict[str, Any]] = []
    for _file_index, file_name, osd in views:
        side_exists: Dict[str, bool] = {
            "report": has_content(sd),
            "origin": has_content(osd),
            "entrust": has_content(esd),
        }
        side_data: Dict[str, Dict[str, Any]] = {"report": sd, "origin": osd, "entrust": esd}
        for label, sources in _FIELD_SOURCES:
            values: Dict[str, Tuple[bool, List[str]]] = {
                side: (
                    _side_texts(side_data[side], sources[side])
                    if side_exists[side]
                    else (False, [])
                )
                for side in _SIDES
            }
            entry: Dict[str, Any] | None = _detail_entry(label, values, dict(side_exists), file_name)
            if entry is not None:
                entries.append(entry)
    return entries


def _to_payload(entries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """补齐 index 并汇总整体结论：任一子项不一致 → 不通过"""
    details: List[Dict[str, Any]] = []
    for position, entry in enumerate(entries, start=1):
        row: Dict[str, Any] = {"index": position}
        row.update(entry)
        details.append(row)
    status: str = _STATUS_FAIL if any(row.get("subStatus") == _SUB_DIFF for row in details) else _STATUS_PASS
    return {"label": _OUTPUT_LABEL, "status": status, "details": details}


def entrust_consistency_node(state: EntrustConsistencyInput, config: RunnableConfig, runtime: Runtime[Context]) -> EntrustConsistencyOutput:
    """
    title: 委托单基础信息一致性审核
    desc: 从 reportData（报告）、entrustData（委托单）、originBaseData（原始记录，逐份）三方数据中按 17 个固定字段（工程名称、委托单位、建设单位、施工单位、监理单位、检测项目、检测参数、样品名称、样品等级、样品数量、出厂日期、批号、代表部位、样品状态、生产单位、规格型号、龄期）逐项比对，输出 entrustAudit（JSON 字符串：label + status(通过/不通过) + details[{index,reviewContent,rptReviewValue,originReviewValue(带原始记录文件名),entrustReviewValue,subStatus(一致/不一致),summary}]）；details 按「原始记录份数 × 字段」平铺，取代原 comparisons/fileItem 分组；任一方整份数据缺失时该子项取值写「报告/原始记录/委托单文件不存在」并按一致处理，字段级缺失写「未提取到」判不一致，三方均无该字段则不产出该项；subStatus 只有一致/不一致（原待确认归为一致），status 只有通过/不通过（原待确认归为通过）
    integrations: LIMS系统数据获取
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    sd: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    esd: Dict[str, Any] = state.entrustData if isinstance(state.entrustData, dict) else {}

    if not has_content(esd):
        logger.warning("委托单基础信息一致性审核：未取到委托单结构化数据，逐字段按「委托单文件不存在」说明并判一致")

    views: List[Tuple[int, str, Dict[str, Any]]] = _origin_views(list(state.originBaseData or []))
    entries: List[Dict[str, Any]] = _detail_entries(sd, esd, views)
    payload: Dict[str, Any] = _to_payload(entries)

    logger.info(
        "委托单基础信息一致性审核完成：原始记录 %d 份，明细 %d 条，结论 %s",
        len(views),
        len(payload["details"]),
        payload["status"],
    )
    return EntrustConsistencyOutput(entrustAudit=json.dumps(payload, ensure_ascii=False))
