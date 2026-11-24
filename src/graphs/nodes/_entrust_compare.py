"""委托单三方比对公共内核：报告 / 原始记录（逐份）/ 委托单按字段清单逐项比对

被两个节点共用（字段清单由调用方传入，比对口径只保留这一份实现）：
- `entrust_consistency_node`：基础信息 5 项 → `entrustContextAudit`；检测项目参数 2 项 → `entrustParamAudit`
- `stage_multi_entrust_sync_node`：样品信息 10 字段 → `entrustSampleAudit`

口径约定：
1. 某侧整份数据缺失 → 该侧取值写「报告/原始记录/委托单文件不存在」，该子项按**待确认**处理；
2. 某侧有数据但字段缺失 → 该侧取值写「未提取到」，该子项判**待确认**；
3. 三方均无该字段（没有栏位）→ **仍产出**该子项，取值写「无此栏位」，结论按**一致**（未参与比对，不制造问题）；
4. 多值字段按分隔符拆分、归一化后按集合比对；原始记录侧展示值统一带「（文件名）」；
5. 原始记录未提供样品信息（现场检测等无样品记录）→ 该份文件的样品字段写「未提供样品信息」，
   按**一致**处理、不产出问题（仅对调用方显式开启 `sample_missing_same` 时生效）；
   若报告与委托单同时也没有取值，则写「该份原始记录无样品信息栏位」并按**待确认**产出，保证全量列出。
"""
import re
import unicodedata
from typing import Any, Dict, List, Sequence, Tuple

from graphs.state import OriginBaseDataItem
from graphs.nodes._audit_utils import has_content

# 字段清单类型：(展示字段名, {侧标识: 取值候选键路径元组})
FieldSources = Tuple[Tuple[str, Dict[str, Tuple[str, ...]]], ...]

# 侧标识 → 展示名
_SIDE_LABEL: Dict[str, str] = {"report": "报告", "origin": "原始记录", "entrust": "委托单"}
_SIDES: Tuple[str, ...] = ("report", "origin", "entrust")

# 「没有提取到」的占位值：/ 与 \（含全角）
_BLANK_MARKERS = frozenset({"/", "\\", "／", "＼"})

# 多值字段的分隔符（同一份文档里多值写法差异按集合比对）
_MULTI_SEPARATORS = re.compile(r"[、,，;；|\n]+")

# 整侧数据缺失时写入子项取值中的文案
_SIDE_MISSING_TEXT: Dict[str, str] = {
    "report": "报告文件不存在",
    "origin": "原始记录文件不存在",
    "entrust": "委托单文件不存在",
}

# 结论取值：子项为 一致/不一致/待确认，整体为 通过/不通过/待确认
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"
_SUB_PENDING: str = "待确认"
STATUS_PASS: str = "通过"
STATUS_FAIL: str = "不通过"
STATUS_PENDING: str = "待确认"


def _is_blank_marker(text: Any) -> bool:
    """判断取值是否为「没有数据」的占位符（/ 或 \\）"""
    return str(text or "").strip() in _BLANK_MARKERS


def _pluck(obj: Any, path: str) -> List[Any]:
    """按点号路径取值，支持数组自动展开（如 sample.sampleName）"""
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


# 样品信息在原始记录中的扁平候选键（与 _SAMPLE_FIELD_SOURCES 的 origin 侧取值路径对齐）：
# 结构化数据可能是 sample 数组，也可能是把样品字段直接挂在 fileData 上的扁平结构，
# 判定「是否提供样品信息」时两种形态都要覆盖，避免扁平结构被误判为「未提供样品信息」。
_FLAT_SAMPLE_KEYS: Tuple[str, ...] = (
    "sampleName",
    "sampleLevel",
    "sampleGrade",
    "sampleAmount",
    "sampleCount",
    "factoryDate",
    "manufactureDate",
    "productionDate",
    "batchNo",
    "batchEntrance",
    "representativeParts",
    "representPart",
    "sampleShape",
    "sampleState",
    "manufacturer",
    "producer",
    "specificationModel",
    "specModel",
    "specification",
    "agePeriod",
    "age",
)


def _has_sample_info(origin_data: Dict[str, Any]) -> bool:
    """原始记录是否提供了样品信息（sample 数组或扁平样品字段至少一项有非空取值）"""
    rows: Any = origin_data.get("sample")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                for raw in row.values():
                    if raw is not None and str(raw).strip() and not _is_blank_marker(raw):
                        return True
            elif row is not None and str(row).strip() and not _is_blank_marker(row):
                return True
    for key in _FLAT_SAMPLE_KEYS:
        if key not in origin_data:
            continue
        raw = origin_data.get(key)
        if raw is None:
            continue
        texts: List[str] = _texts(raw)
        if any(text.strip() and not _is_blank_marker(text) for text in texts):
            return True
    return False


def _absent_display(side: str, exists: bool, file_name: str) -> str:
    """无该栏位时的展示值：整侧缺文件仍写「XX文件不存在」，否则写「无此栏位」"""
    if not exists:
        if side == "origin" and file_name:
            return f"{_SIDE_MISSING_TEXT[side]}（{file_name}）"
        return _SIDE_MISSING_TEXT[side]
    return "无此栏位"


def _sample_missing_entry(
    label: str,
    values: Dict[str, Tuple[bool, List[str]]],
    file_name: str,
) -> Dict[str, Any]:
    """原始记录未提供样品信息时的子项：全部列出，报告/委托单也无值时同样产出（待确认）"""
    others: List[str] = ["report", "entrust"]
    if not any(values[side][0] for side in others):
        origin_absent: str = "该份原始记录无样品信息栏位" + (f"（{file_name}）" if file_name else "")
        return {
            "reviewContent": label,
            "rptReviewValue": "无此栏位",
            "originReviewValue": origin_absent,
            "entrustReviewValue": "无此栏位",
            "subStatus": _SUB_PENDING,
            "summary": f"未参与比对：该份原始记录无样品信息栏位，报告与委托单亦无该栏位，无法比对「{label}」，需人工确认",
        }
    origin_text: str = "未提供样品信息" + (f"（{file_name}）" if file_name else "")
    return {
        "reviewContent": label,
        "rptReviewValue": _side_display("report", values["report"], True, file_name),
        "originReviewValue": origin_text,
        "entrustReviewValue": _side_display("entrust", values["entrust"], True, file_name),
        "subStatus": _SUB_PENDING,
        "summary": f"原始记录未提供样品信息（现场检测等无样品记录），无法比对「{label}」，需人工确认",
    }


def origin_views(items: Sequence[OriginBaseDataItem]) -> List[Tuple[int, str, Dict[str, Any]]]:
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
) -> Dict[str, Any]:
    """产出单条明细（「原始记录份数 × 字段」平铺，全量列出）

    口径（B1/B2/B3）：
    - 三方均无该字段（没有栏位）→ 仍产出一条，取值写「无此栏位」、按一致处理（不制造问题）
    - 单侧缺文件 / 字段级未提取到 / 有栏位但取值空白 → 待确认（数据缺失无法比对）
    - 三方都有值且不同 → 不一致；相同 → 一致
    """
    missing_file_sides: List[str] = [side for side in _SIDES if not side_exists[side]]
    present_sides: List[str] = [side for side in _SIDES if values[side][0]]
    if not present_sides:
        # 三方均没有该栏位：仍列出该项，取值写「无此栏位」，结论按一致（未参与比对）
        return {
            "reviewContent": label,
            "rptReviewValue": _absent_display("report", side_exists["report"], file_name),
            "originReviewValue": _absent_display("origin", side_exists["origin"], file_name),
            "entrustReviewValue": _absent_display("entrust", side_exists["entrust"], file_name),
            "subStatus": _SUB_SAME,
            "summary": f"三方均无「{label}」栏位，未参与比对",
        }
    # 有栏位但取值为空白（抽取到空字符串/未抽到值）
    blank_sides: List[str] = [
        side
        for side in present_sides
        if not any(str(text or "").strip() for text in values[side][1])
    ]

    report_text: str = _side_display("report", values["report"], side_exists["report"], file_name)
    origin_text: str = _side_display("origin", values["origin"], side_exists["origin"], file_name)
    entrust_text: str = _side_display("entrust", values["entrust"], side_exists["entrust"], file_name)
    # 原始记录侧展示值需要带上所在文件名，便于定位到具体文件
    if side_exists["origin"] and values["origin"][0] and file_name:
        origin_text = f"{origin_text}（{file_name}）"

    sub_status: str
    summary: str
    if missing_file_sides:
        missing_text: str = "、".join(
            _SIDE_MISSING_TEXT[side] + (f"（{file_name}）" if side == "origin" and file_name else "")
            for side in missing_file_sides
        )
        sub_status = _SUB_PENDING
        summary = f"{missing_text}，该侧未提供数据，无法比对「{label}」，需人工确认"
    elif blank_sides or len(present_sides) < len(_SIDES):
        missing_names: str = "、".join(
            _SIDE_LABEL[side]
            for side in _SIDES
            if (not values[side][0]) or side in blank_sides
        )
        sub_status = _SUB_PENDING
        summary = f"{missing_names}未提取到「{label}」的有效取值，无法比对，需人工确认"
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


def _entrust_broken_entry(
    label: str,
    values: Dict[str, Tuple[bool, List[str]]],
    side_exists: Dict[str, bool],
    file_name: str,
    reason: str,
) -> Dict[str, Any]:
    """委托单不可用（未获取到/无效）时的明细：仍按全量字段产出一行，值守恒展示

    报告侧、原始记录侧照常展示取值；委托单侧写不可用原因；结论按待确认。
    """
    report_text: str = _side_display("report", values["report"], side_exists["report"], file_name)
    origin_text: str = _side_display("origin", values["origin"], side_exists["origin"], file_name)
    if side_exists["origin"] and values["origin"][0] and file_name:
        origin_text = f"{origin_text}（{file_name}）"
    return {
        "reviewContent": label,
        "rptReviewValue": report_text,
        "originReviewValue": origin_text,
        "entrustReviewValue": reason,
        "subStatus": _SUB_PENDING,
        "summary": f"委托单不可用（{reason}），无法比对「{label}」，需人工确认",
    }


def build_details(
    report_data: Dict[str, Any],
    entrust_data: Dict[str, Any],
    views: Sequence[Tuple[int, str, Dict[str, Any]]],
    fields: FieldSources,
    sample_missing_same: bool = False,
    entrust_broken_reason: str = "",
) -> List[Dict[str, Any]]:
    """按「原始记录份数 × 字段清单」产出全部明细（index 由 build_payload 统一补齐）

    sample_missing_same=True 时：某份原始记录完全没有样品信息（现场检测等）→ 该份文件的字段
    写「未提供样品信息」并按一致处理，不产出问题。

    entrust_broken_reason 非空时（委托单未获取到/无效）：仍按字段清单全量产出明细，
    委托单侧取值写该原因、结论按待确认，保证「所有项都列出」不因委托单不可用而清空。
    """
    entries: List[Dict[str, Any]] = []
    for _file_index, file_name, origin_data in views:
        side_exists: Dict[str, bool] = {
            "report": has_content(report_data),
            "origin": has_content(origin_data),
            "entrust": has_content(entrust_data),
        }
        side_data: Dict[str, Dict[str, Any]] = {
            "report": report_data,
            "origin": origin_data,
            "entrust": entrust_data,
        }
        origin_sample_missing: bool = sample_missing_same and side_exists["origin"] and not _has_sample_info(origin_data)
        for label, sources in fields:
            values: Dict[str, Tuple[bool, List[str]]] = {
                side: (
                    _side_texts(side_data[side], sources[side])
                    if side_exists[side]
                    else (False, [])
                )
                for side in _SIDES
            }
            entry: Dict[str, Any] | None
            if entrust_broken_reason:
                entry = _entrust_broken_entry(
                    label, values, dict(side_exists), file_name, entrust_broken_reason
                )
            elif origin_sample_missing:
                entry = _sample_missing_entry(label, values, file_name)
            else:
                entry = _detail_entry(label, values, dict(side_exists), file_name)
            if entry is not None:
                entries.append(entry)
    return entries


def build_payload(
    report_data: Dict[str, Any],
    entrust_data: Dict[str, Any],
    views: Sequence[Tuple[int, str, Dict[str, Any]]],
    fields: FieldSources,
    label: str,
    sample_missing_same: bool = False,
    entrust_broken_reason: str = "",
) -> Dict[str, Any]:
    """产出完整审核 JSON：label + status（不一致→不通过；否则有待确认→待确认；否则通过）+ details（index 连续）"""
    entries: List[Dict[str, Any]] = build_details(
        report_data, entrust_data, views, fields, sample_missing_same, entrust_broken_reason
    )
    details: List[Dict[str, Any]] = []
    for position, entry in enumerate(entries, start=1):
        row: Dict[str, Any] = {"index": position}
        row.update(entry)
        details.append(row)
    if any(row.get("subStatus") == _SUB_DIFF for row in details):
        status: str = STATUS_FAIL
    elif any(row.get("subStatus") == _SUB_PENDING for row in details):
        status = STATUS_PENDING
    else:
        status = STATUS_PASS
    return {"label": label, "status": status, "details": details}
