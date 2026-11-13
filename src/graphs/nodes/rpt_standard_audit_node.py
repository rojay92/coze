"""原始记录标准一致性审核节点：逐份比对报告与每一份原始记录的标准是否一致，输出 originStdAudit / originJudgAudit JSON（按文件分组）

设计约束（业务口径）：
- 只消费报告结构化数据（合并视图）与 originBaseData 中各份原始记录的结构化数据；
- 每一份原始记录单独与报告比对，结论不跨文件合并，按文件分组（fileItem）输出；
- 只要能拿到两侧标准即只做「一致性比对」，不做标准废止/版本新旧/适配性判断；
- 输出统一为 details 契约，结论二值化：status/itemStatus 只有 通过/不通过，subStatus 只有 一致/不一致，
  原「待确认/无法判定」统一归一为 通过/一致；不再输出 reason/matched/orgStd/rptStd/orgJudg/rptJudg；
- 多个标准值逐条生成 details 行，每行给出 rptReviewValue（报告侧「标准名称（标准号）」）与
  originReviewValue（原始记录侧「标准名称（标准号）」），summary 说明一致或不一致的原因。
"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._file_item import build_grouped_result
from graphs.nodes._llm_helper import call_review_llm
from graphs.state import OriginBaseDataItem, OriginRecordText, RptStandardAuditInput, RptStandardAuditOutput
from tools.std_basis import basis_equal, extract_std_codes, judg_basis, normalize_basis_text, normalize_code

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"

_LABEL_STD: str = "原始记录检测标准一致性审核"
_LABEL_JUDG: str = "原始记录判定标准一致性审核"

# 结构化标准数组里可能出现的编号 / 名称字段别名
_CODE_KEYS: List[str] = ["code", "codeNo", "stdCode", "standard_code", "编号", "标准编号"]
_NAME_KEYS: List[str] = ["name", "stdName", "standardName", "标准名称", "name_cn", "title"]

# 判定依据文本的多值分隔符（judg_basis 以「；」连接多标准，正文可能出现「、」「,」等）
_SPLIT_RE = re.compile(r"[；;、\n\r]+")

# 「判定依据」栏位状态：决定该字段能否参与一致性比对（业务口径）
_JUDG_STATE_VALUE: str = "value"  # 栏位存在且有值
_JUDG_STATE_EMPTY: str = "empty"  # 栏位存在但值为空（空白）：视为「有」，判不一致
_JUDG_STATE_ABSENT: str = "absent"  # 无该栏位或栏值为占位符：视为「没有」，不比对
_JUDG_PLACEHOLDERS: Tuple[str, ...] = ("/", "\\", "／", "＼")
_JUDG_LABEL_RE = re.compile(
    r"(判定依据|评定依据|验评依据|验收依据|判定标准|评定标准|合格标准|评价标准)\s*[:：]?\s*(.*)$"
)
_JUDG_CUT_RE = re.compile(
    r"(检测依据|检测类别|检测项目|检测参数|样品编号|报告编号|委托编号|检测日期|"
    r"记录编号|页码|备注|一、|二、|三、)"
)


def _judg_state(data: Dict[str, Any], text: str) -> Tuple[List[str], str]:
    """判定依据取值 + 栏位状态，用于「没有该栏 → 不比对 / 有栏但为空 → 判不一致」的口径。

    返回 (判定依据条目, 状态)：
    - value：栏位存在且有值；
    - empty：正文有「判定依据」栏但值为空白（业务口径视为「有」）；
    - absent：无该栏位，或栏值为「/」「\\」等占位符（业务口径视为「没有」）。
    """
    values: List[str] = [
        value for value in _split_basis(judg_basis(data, text)) if value.strip() and value.strip() not in _JUDG_PLACEHOLDERS
    ]
    if values:
        return values, _JUDG_STATE_VALUE

    source: str = str(text or "")
    if not source:
        return [], _JUDG_STATE_ABSENT

    seen_empty: bool = False
    for raw_line in source.splitlines():
        matched = _JUDG_LABEL_RE.search(raw_line)
        if not matched:
            continue
        value: str = (matched.group(2) or "").strip(" ：:;；,，、|")
        cut = _JUDG_CUT_RE.search(value)
        if cut:
            value = value[: cut.start()].strip()
        if not value:
            seen_empty = True
            continue
        if value in _JUDG_PLACEHOLDERS:
            continue
    if seen_empty:
        return [], _JUDG_STATE_EMPTY
    return [], _JUDG_STATE_ABSENT


def _first_text(item: Dict[str, Any], keys: List[str]) -> str:
    """从字典里按别名顺序取第一个非空字符串"""
    for key in keys:
        candidate: Any = item.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _join_name_code(name: str, code: str) -> str:
    """标准名称与标准号拼接为「名称（标准号）」，缺失一侧时只保留另一侧"""
    name_text: str = str(name or "").strip()
    code_text: str = str(code or "").strip()
    if name_text and code_text:
        if normalize_code(code_text) in normalize_code(name_text):
            return name_text
        return f"{name_text}（{code_text}）"
    return name_text or code_text


def _label_key(label: str) -> str:
    """标准文本的去重/对齐键：优先取标准号，取不到时退回文本归一"""
    codes: List[str] = extract_std_codes(label)
    if codes:
        return codes[0]
    return normalize_basis_text(label)


def _dedup_labels(labels: List[str]) -> List[str]:
    """按对齐键去重、保留首次出现顺序"""
    seen: Dict[str, str] = {}
    for label in labels:
        text: str = str(label or "").strip()
        if not text:
            continue
        key: str = _label_key(text) or text
        if key not in seen:
            seen[key] = text
    return list(seen.values())


def _std_labels(value: Any) -> List[str]:
    """检测依据标准化为「标准名称（标准号）」文本列表（兼容字符串数组与对象数组）"""
    labels: List[str] = []
    if not isinstance(value, list):
        return labels
    for item in value:
        if isinstance(item, str) and item.strip():
            text: str = item.strip()
            if "（" not in text and "(" not in text:
                codes: List[str] = extract_std_codes(text)
                if codes and normalize_code(codes[0]) == normalize_code(text):
                    text = _join_name_code("", text)
            labels.append(text)
        elif isinstance(item, dict):
            label: str = _join_name_code(_first_text(item, _NAME_KEYS), _first_text(item, _CODE_KEYS))
            if label:
                labels.append(label)
    return _dedup_labels(labels)


def _std_list(value: Any) -> List[str]:
    """兼容旧调用的编号列表（保留供外部/测试复用）"""
    codes: List[str] = []
    if not isinstance(value, list):
        return codes
    for item in value:
        if isinstance(item, str) and item.strip():
            codes.append(item.strip())
        elif isinstance(item, dict):
            code: str = _first_text(item, _CODE_KEYS)
            if code:
                codes.append(code)
    result: List[str] = []
    seen: set[str] = set()
    for code in codes:
        key: str = normalize_code(code)
        if key and key not in seen:
            seen.add(key)
            result.append(code)
    return result


def _report_standards(report_data: Dict[str, Any]) -> List[str]:
    """报告侧检测依据标准编号列表（供外部/测试复用）"""
    if not isinstance(report_data, dict):
        return []
    return _std_list(report_data.get("detectionStandards"))


def _standards_of(data: Any) -> List[str]:
    """某一份数据的检测依据标准「名称（标准号）」文本列表"""
    if not isinstance(data, dict):
        return []
    return _std_labels(data.get("detectionStandards"))


def _split_basis(text: str) -> List[str]:
    """把判定依据文本拆成多值（保留原文，去空白/去重）"""
    labels: List[str] = []
    raw: str = str(text or "")
    for part in _SPLIT_RE.split(raw):
        value: str = re.sub(r"\s+", " ", part.strip()).strip("。;；、,，")
        if value.startswith("《") and value.endswith("》") and len(value) > 2:
            value = value[1:-1].strip()
        if value:
            labels.append(value)
    return _dedup_labels(labels)


def _detail_rows(rpt_values: List[str], origin_values: List[str]) -> List[Dict[str, str]]:
    """按标准号（取不到时按文本）逐条对齐两侧标准，生成 details 行"""
    rpt_map: Dict[str, str] = {}
    rpt_order: List[str] = []
    for value in rpt_values:
        key: str = _label_key(value) or value
        if key not in rpt_map:
            rpt_map[key] = value
            rpt_order.append(key)
    org_map: Dict[str, str] = {}
    org_order: List[str] = []
    for value in origin_values:
        key = _label_key(value) or value
        if key not in org_map:
            org_map[key] = value
            org_order.append(key)

    rows: List[Dict[str, str]] = []
    for key in rpt_order + [item for item in org_order if item not in rpt_map]:
        rpt_label: str = rpt_map.get(key, "")
        org_label: str = org_map.get(key, "")
        if rpt_label and org_label:
            if rpt_label == org_label:
                summary: str = f"报告与原始记录均引用「{rpt_label}」，标准名称与标准号一致"
            else:
                summary = (
                    f"报告与原始记录引用同一标准号 {key}，报告写作「{rpt_label}」，"
                    f"原始记录写作「{org_label}」，判定为一致"
                )
            rows.append(
                {
                    "rptReviewValue": rpt_label,
                    "originReviewValue": org_label,
                    "subStatus": _SUB_SAME,
                    "summary": summary,
                }
            )
        elif rpt_label:
            rows.append(
                {
                    "rptReviewValue": rpt_label,
                    "originReviewValue": "",
                    "subStatus": _SUB_DIFF,
                    "summary": f"报告引用了「{rpt_label}」，该份原始记录未引用该标准",
                }
            )
        else:
            rows.append(
                {
                    "rptReviewValue": "",
                    "originReviewValue": org_label,
                    "subStatus": _SUB_DIFF,
                    "summary": f"该份原始记录引用了「{org_label}」，报告未引用该标准",
                }
            )
    return rows


def _with_index(rows: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """补齐 details 的 index 序号（从 1 开始）"""
    items: List[Dict[str, Any]] = []
    for offset, row in enumerate(rows, start=1):
        items.append(
            {
                "index": offset,
                "rptReviewValue": str(row.get("rptReviewValue", "") or ""),
                "originReviewValue": str(row.get("originReviewValue", "") or ""),
                "subStatus": str(row.get("subStatus", "") or _SUB_SAME),
                "summary": str(row.get("summary", "") or ""),
            }
        )
    return items


def _item_status(details: List[Dict[str, Any]]) -> str:
    """由 details 汇总文件项结论：存在不一致 → 不通过"""
    for row in details:
        if str(row.get("subStatus", "") or "").strip() == _SUB_DIFF:
            return _STATUS_FAIL
    return _STATUS_PASS


def _item(rows: List[Dict[str, str]]) -> Dict[str, Any]:
    """组装单份原始记录的审核结果（delta 明细 + 文件项结论）"""
    details: List[Dict[str, Any]] = _with_index(rows)
    return {"itemStatus": _item_status(details), "details": details}


def _covered_item(summary: str, rpt_value: str = "", origin_value: str = "") -> Dict[str, Any]:
    """无法比对场景：输出一条「按一致处理」的明细，原因写入 summary"""
    return _item(
        [
            {
                "rptReviewValue": rpt_value,
                "originReviewValue": origin_value,
                "subStatus": _SUB_SAME,
                "summary": summary,
            }
        ]
    )


def _ask_model(
    ctx: Context,
    config: RunnableConfig,
    rpt_labels: List[str],
    org_labels: List[str],
    rpt_judg: str,
    org_judg: str,
) -> str:
    """调用大模型补充「一致/不一致」的文字说明（失败返回空串，不改变确定性结论）"""
    up_params: Dict[str, Any] = {
        "rptStdData": "、".join(rpt_labels),
        "orgStdData": "、".join(org_labels),
        "rptJudgData": rpt_judg or "无",
        "orgJudgData": org_judg or "无",
    }
    try:
        raw: Any = call_review_llm(ctx, config, up_params)
    except Exception:  # noqa: BLE001 - 说明缺失时使用代码生成的说明，结论不依赖模型
        logger.exception("标准一致性审核调用大模型失败，使用代码生成的判定说明")
        return ""
    if isinstance(raw, dict):
        return str(raw.get("summary", "") or "").strip()
    return ""


def _attach_model_note(rows: List[Dict[str, str]], note: str) -> List[Dict[str, str]]:
    """把模型补充说明挂到最后一条明细上（已有说明时以「补充说明」追加）"""
    text: str = str(note or "").strip()
    if not rows or not text:
        return rows
    tail: Dict[str, str] = rows[-1]
    existing: str = str(tail.get("summary", "") or "").strip()
    if text in existing:
        return rows
    tail["summary"] = f"{existing}；补充说明：{text[:120]}" if existing else text[:160]
    return rows


def _std_payload_single(
    ctx: Context,
    config: RunnableConfig,
    rpt_std: List[str],
    rpt_judg: str,
    file_data: Dict[str, Any],
) -> Dict[str, Any]:
    """对单份原始记录做检测依据标准一致性比对，输出 fileItem 内容"""
    org_std: List[str] = _standards_of(file_data)
    org_judg: str = judg_basis(file_data, "")

    if not rpt_std and not org_std:
        return _covered_item("报告与该份原始记录均未解析出检测依据标准文本，未完成比对，按一致处理")
    if not rpt_std:
        # 报告未标注检测依据、原始记录有：属真实缺失，逐条判不一致
        return _item(_detail_rows([], org_std))
    if not org_std:
        return _covered_item(
            "该份原始记录未解析出检测依据标准文本，未完成比对，按一致处理",
            rpt_value="、".join(rpt_std),
        )

    rows: List[Dict[str, str]] = _detail_rows(rpt_std, org_std)
    note: str = _ask_model(ctx, config, rpt_std, org_std, rpt_judg, org_judg)
    return _item(_attach_model_note(rows, note))


def _origin_text_of(texts: List[OriginRecordText], file_index: int) -> str:
    """按 fileIndex 取某份原始记录的全文（支持 cache:// 引用），用于识别「判定依据」栏位状态"""
    for text in texts or []:
        if int(text.fileIndex) == int(file_index):
            return read_doc_text(text.fileText)
    return ""


def _judg_payload(
    rpt_judg: str,
    org_judg: str,
    rpt_state: str = _JUDG_STATE_VALUE,
    org_state: str = _JUDG_STATE_VALUE,
) -> Dict[str, Any]:
    """判定依据标准一致性（业务口径）

    - 报告侧没有「判定依据」栏，或栏值为「/」「\\」占位符 → 视为没有 → 不进行一致性判断（通过）；
    - 报告侧有「判定依据」栏但值为空 → 视为有 → 判不一致；
    - 两侧都有值 → 逐条比对，缺一条 / 不同 / 版本不同均判不一致；
    - 两侧都没有 → 通过。
    """
    rpt_vals: List[str] = _split_basis(rpt_judg)
    org_vals: List[str] = _split_basis(org_judg)

    if rpt_state == _JUDG_STATE_ABSENT:
        return _covered_item(
            "报告未标注「判定依据」栏（或栏内为「/」「\\」占位符），视为没有判定依据，不进行一致性比对"
        )
    if rpt_state == _JUDG_STATE_EMPTY:
        # 报告有「判定依据」栏但值为空：对侧有判定依据 → 视为「有」并判不一致；两侧都没有内容 → 通过
        if org_state != _JUDG_STATE_VALUE or not org_vals:
            return _covered_item(
                "报告「判定依据」栏为空白，该份原始记录亦没有判定依据内容，未完成比对，按一致处理"
            )
        empty_rpt_rows: List[Dict[str, str]] = [
            {
                "rptReviewValue": "",
                "originReviewValue": value,
                "subStatus": _SUB_DIFF,
                "summary": f"报告「判定依据」栏存在但未填写，该份原始记录引用「{value}」，判为不一致",
            }
            for value in org_vals
        ]
        return _item(empty_rpt_rows)
    if org_state == _JUDG_STATE_ABSENT:
        return _covered_item(
            "该份原始记录未标注「判定依据」栏（或栏内为「/」「\\」占位符），视为没有判定依据，不进行一致性比对",
            rpt_value="、".join(rpt_vals),
        )
    if org_state == _JUDG_STATE_EMPTY:
        # 原始记录有「判定依据」栏但值为空：报告有判定依据 → 判不一致
        if not rpt_vals:
            return _covered_item("该份原始记录「判定依据」栏为空白，报告亦没有判定依据内容，未完成比对，按一致处理")
        empty_org_rows: List[Dict[str, str]] = [
            {
                "rptReviewValue": value,
                "originReviewValue": "",
                "subStatus": _SUB_DIFF,
                "summary": f"该份原始记录「判定依据」栏存在但未填写，报告引用「{value}」，判为不一致",
            }
            for value in rpt_vals
        ]
        return _item(empty_org_rows)

    if not rpt_vals and not org_vals:
        return _covered_item("报告与该份原始记录均没有判定依据内容，未完成比对，按一致处理")

    rows: List[Dict[str, str]] = _detail_rows(rpt_vals, org_vals)
    same: bool
    note: str
    same, note = basis_equal(org_judg, rpt_judg)
    # 两侧都有判定依据时，逐条明细按标准号对齐后的差异（仅一侧引用）就是真实缺失，
    # 绝不能用「整体一致」收敛成一条一致明细，否则「原始记录 2 条 / 报告 1 条」会被漏审。
    # 仅当逐条明细本身只有 1 条且一致时，用整体比对说明补充 summary。
    if same and note and len(rows) == 1 and str(rows[0].get("subStatus", "")) == _SUB_SAME:
        rows[0]["summary"] = str(note)
    return _item(rows)


def rpt_standard_audit_node(
    state: RptStandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptStandardAuditOutput:
    """
    title: 原始记录标准一致性审核
    desc: 对 originBaseData 中每一份原始记录分别与报告比对检测依据标准（detectionStandards）与判定依据标准（judgStandards），结果不跨文件合并、按文件分组输出：originStdAudit（label=原始记录检测标准一致性审核）、originJudgAudit（label=原始记录判定标准一致性审核）；两者结构均为 label + status(通过/不通过) + fileItem[{fileIndex,fileName,itemStatus(通过/不通过),details[index,rptReviewValue,originReviewValue,subStatus(一致/不一致),summary]}]，两侧有多个标准时逐条生成 details 行，summary 说明一致或不一致的原因；结论二值化：原「待确认/无法判定」归一为 通过/一致，不再输出 reason/matched/orgStd/rptStd/orgJudg/rptJudg；不做标准废止、版本新旧、适配性判断；报告未标注检测依据而该份原始记录有标准时判不通过；判定依据口径：报告未标注「判定依据」栏或栏内为「/」等占位符时视为没有、不进行一致性比对（通过），报告有「判定依据」栏但值为空时视为有并判不一致，两侧都有值时缺一条/不同/版本不同均判不一致
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    rpt_std: List[str] = _standards_of(report_data)
    report_text: str = read_doc_text(getattr(state, "reportText", ""))
    rpt_judg_values: List[str]
    rpt_judg_state: str
    rpt_judg_values, rpt_judg_state = _judg_state(report_data, report_text)
    rpt_judg: str = "；".join(rpt_judg_values)

    items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not items:
        logger.info("标准一致性审核：未提供原始记录数据，按通过处理")
        return RptStandardAuditOutput(
            originStdAudit=build_grouped_result(_LABEL_STD, [], default_status=_STATUS_PASS),
            originJudgAudit=build_grouped_result(_LABEL_JUDG, [], default_status=_STATUS_PASS),
        )

    std_items: List[Dict[str, Any]] = []
    judg_items: List[Dict[str, Any]] = []
    for item in items:
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        file_text: str = _origin_text_of(getattr(state, "originTexts", []), item.fileIndex)
        org_judg_values: List[str]
        org_judg_state: str
        org_judg_values, org_judg_state = _judg_state(file_data, file_text)
        org_judg: str = "；".join(org_judg_values)
        std_conclusion: Dict[str, Any] = _std_payload_single(ctx, config, rpt_std, rpt_judg, file_data)
        judg_conclusion: Dict[str, Any] = _judg_payload(rpt_judg, org_judg, rpt_judg_state, org_judg_state)
        std_conclusion["fileIndex"] = item.fileIndex
        std_conclusion["fileName"] = item.fileName
        judg_conclusion["fileIndex"] = item.fileIndex
        judg_conclusion["fileName"] = item.fileName
        std_items.append(std_conclusion)
        judg_items.append(judg_conclusion)

    logger.info(
        "标准一致性审核完成：共 %d 份，检测依据 %s，判定依据 %s",
        len(items),
        [row.get("itemStatus") for row in std_items],
        [row.get("itemStatus") for row in judg_items],
    )
    return RptStandardAuditOutput(
        originStdAudit=build_grouped_result(_LABEL_STD, std_items),
        originJudgAudit=build_grouped_result(_LABEL_JUDG, judg_items),
    )

