"""原始记录标准一致性审核节点：以每份原始记录文件为主侧，逐份核对检测依据 / 判定依据。

口径（与「原始记录仪器一致性审核」对齐）：
- 主侧是原始记录：逐份文件独立审核；单份文件内去重（标准号优先，无编号退回名称，同号多名称进别名表），
  不跨文件汇总、不跨文件补全；
- 每份文件的每条依据都到同一份报告清单里检索：
  编号命中且名称一致 -> 一致；同编号名称不同 -> 不一致；
  同基础号但年代号不同 -> 不一致（版本不同）；
  编号未命中但报告有同名标准 -> 不一致（标准号不一致）；
  全部未命中 -> 不一致（报告未标注该依据）；
- 报告侧有、本份文件没有的依据：不判定、不计数、不输出明细；
- 判定依据：报告侧无「判定依据」栏或栏内为占位符、而本份文件有值 -> 判不一致；
  本份文件无该栏 / 占位符 -> 该份不比对（通过）；本份有栏但空白、报告有值 -> 判不一致；
- 无效文件（valid=False）跳过，不产出 fileItem；
- 纯确定性逻辑，不调用大模型；
- 输出沿用 details 契约：label + status(各份最差) + fileItem[{fileIndex,fileName,itemStatus,details[]}]。
"""
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._field_state import STATE_VALUE, read_state, state_map
from graphs.nodes._file_item import build_grouped_result
from graphs.state import (
    OriginBaseDataItem,
    OriginRecordText,
    RptStandardAuditInput,
    RptStandardAuditOutput,
)
from tools.std_basis import (
    CODE_KEYS,
    JUDG_STATE_ABSENT,
    JUDG_STATE_EMPTY,
    JUDG_STATE_VALUE,
    NAME_KEYS,
    STD_CODE_RE,
    display_code,
    extract_std_codes,
    judg_basis_state,
    normalize_basis_text,
    normalize_code,
)

logger = logging.getLogger(__name__)

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_STATUS_PENDING: str = "待确认"
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"
_SUB_PENDING: str = "待确认"

_LABEL_STD: str = "原始记录检测标准一致性审核"
_LABEL_JUDG: str = "原始记录判定标准一致性审核"

# 依据条目：{"code","name","norm_code","key","label","aliases":[归一化名称]}
_Basis = Dict[str, Any]
# 比对明细行：{"index","rptReviewValue","originReviewValue","subStatus","summary"}
_Row = Dict[str, Any]
# 报告侧索引：(by_code, by_base, by_name)
_Index = Tuple[Dict[str, List[_Basis]], Dict[str, List[_Basis]], Dict[str, List[_Basis]]]


def _first_text(data: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    """从字典中按候选键取第一个非空字符串"""
    for key in keys:
        value = data.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _strip_codes(text: str) -> str:
    """去掉文本中的标准编号与书名号，得到纯名称部分"""
    cleaned: str = STD_CODE_RE.sub(" ", str(text or ""))
    cleaned = cleaned.replace("《", "").replace("》", "")
    cleaned = cleaned.strip(" ：:;；,，、|（）()")
    return re.sub(r"\s+", " ", cleaned).strip()


def _join_name_code(name: str, code: str) -> str:
    """拼接「标准名称（标准号）」，缺失一侧时只留另一侧"""
    name_text: str = str(name or "").strip()
    code_text: str = str(code or "").strip()
    if name_text and code_text:
        if normalize_code(code_text) in normalize_code(name_text):
            return name_text
        return f"{name_text}（{code_text}）"
    if name_text:
        return name_text
    return code_text


def _basis_item(code: str, name: str) -> _Basis:
    """构造一条依据条目（标准号已展示化、名称去掉编号）"""
    raw_code: str = str(code or "").strip()
    raw_name: str = _strip_codes(name)
    if not raw_code:
        codes: List[str] = extract_std_codes(str(name or ""))
        raw_code = codes[0] if codes else ""
    shown_code: str = display_code(raw_code) if raw_code else ""
    norm_code: str = normalize_code(raw_code)
    norm_name: str = normalize_basis_text(raw_name)
    key: str = f"no:{norm_code}" if norm_code else f"name:{norm_name}"
    return {
        "code": shown_code,
        "name": raw_name,
        "norm_code": norm_code,
        "key": key,
        "label": _join_name_code(raw_name, shown_code),
        "aliases": [norm_name] if norm_name else [],
        "raw_names": [raw_name] if raw_name else [],
    }


def _basis_from_text(text: str) -> List[_Basis]:
    """把一条依据文本转成依据条目（一条文本含多个编号时逐个成条）"""
    content: str = str(text or "").strip()
    if not content:
        return []
    codes: List[str] = extract_std_codes(content)
    name: str = _strip_codes(content)
    if codes:
        return [_basis_item(code, name) for code in codes]
    return [_basis_item("", content)]


def _basis_list(value: Any) -> List[_Basis]:
    """结构化依据（list[str] / list[dict] / str）统一转成依据条目列表"""
    items: List[_Basis] = []
    if isinstance(value, list):
        for raw in value:
            if isinstance(raw, str):
                items.extend(_basis_from_text(raw))
                continue
            if isinstance(raw, dict):
                code: str = _first_text(raw, CODE_KEYS)
                name: str = _first_text(raw, NAME_KEYS)
                if code or name:
                    items.append(_basis_item(code, name))
        return items
    if isinstance(value, str):
        items.extend(_basis_from_text(value))
    return items


def _std_list(value: Any) -> List[str]:
    """结构化标准数组转标准编号列表（去重保序，供报告侧标准清单解析复用）"""
    codes: List[str] = []
    for item in _basis_list(value):
        code: str = str(item.get("code") or "")
        if code and code not in codes:
            codes.append(code)
    return codes


def _report_standards(report_data: Any) -> List[str]:
    """报告侧检测依据标准清单（detectionStandards 结构化数组）"""
    if not isinstance(report_data, dict):
        return []
    return _std_list(report_data.get("detectionStandards"))


def _split_basis(text: str) -> List[str]:
    """按常见分隔符拆分多值依据文本"""
    source: str = str(text or "").strip()
    if not source:
        return []
    parts: List[str] = re.split(r"[；;、\n\r]+", source)
    result: List[str] = []
    for part in parts:
        cleaned: str = part.strip(" ：:;,，、|（）()")
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _judg_state(data: Any, text: str = "") -> Tuple[List[str], str]:
    """判定依据取值 + 栏位状态（结构化优先，正文标签行兜底）"""
    return judg_basis_state(data, text)


def _dedupe_in_file(items: List[_Basis]) -> List[_Basis]:
    """单份文件内去重：同标准号合并为一条，多名称进别名表（不跨文件）

    合并后名称位展示原文登记的全部名称（名称A/名称B），保证「原始记录侧登记的标准都列出来」，
    不因去重丢失原文名称；aliases 仍为归一化名称集合，比对逻辑不变。
    """
    merged: Dict[str, _Basis] = {}
    order: List[str] = []
    for item in items:
        key: str = str(item.get("key") or "")
        if not key or key in ("no:", "name:"):
            continue
        if key not in merged:
            entry: _Basis = dict(item)
            entry["aliases"] = list(item.get("aliases") or [])
            entry["raw_names"] = list(item.get("raw_names") or [])
            merged[key] = entry
            order.append(key)
            continue
        entry = merged[key]
        norm_name: str = normalize_basis_text(str(item.get("name") or ""))
        aliases: List[str] = entry.get("aliases") or []
        if norm_name and norm_name not in aliases:
            aliases.append(norm_name)
        entry["aliases"] = aliases
        raw_name: str = str(item.get("name") or "").strip()
        raw_names: List[str] = list(entry.get("raw_names") or [])
        if raw_name and raw_name not in raw_names:
            raw_names.append(raw_name)
        entry["raw_names"] = raw_names
        if not entry.get("name") and item.get("name"):
            entry["name"] = item.get("name")
            entry["label"] = item.get("label") or entry.get("label")
    for key in order:
        entry = merged.get(key)
        if not isinstance(entry, dict):
            continue
        raw_names = list(entry.get("raw_names") or [])
        if len(raw_names) > 1:
            merged_names: str = "/".join(raw_names)
            entry["raw_names"] = raw_names
            entry["label"] = _join_name_code(merged_names, str(entry.get("code") or ""))
    return [merged[key] for key in order if key in merged]


def _report_index(items: List[_Basis]) -> _Index:
    """报告侧只读索引：按标准号、按基础号（去年代号）、按名称"""
    by_code: Dict[str, List[_Basis]] = {}
    by_base: Dict[str, List[_Basis]] = {}
    by_name: Dict[str, List[_Basis]] = {}
    for item in items:
        code: str = str(item.get("norm_code") or "")
        name: str = normalize_basis_text(str(item.get("name") or ""))
        if code:
            by_code.setdefault(code, []).append(item)
            base: str = code.split("-")[0]
            if base and base != code:
                by_base.setdefault(base, []).append(item)
        if name:
            by_name.setdefault(name, []).append(item)
    return by_code, by_base, by_name


def _name_hits(by_name: Dict[str, List[_Basis]], aliases: List[str]) -> List[_Basis]:
    """按名称别名表检索报告侧同名标准（去重保序）"""
    hits: List[_Basis] = []
    seen: List[str] = []
    for alias in aliases:
        for item in by_name.get(alias, []):
            label: str = str(item.get("label") or "")
            if not label or label in seen:
                continue
            seen.append(label)
            hits.append(item)
    return hits


def _labels_of(items: List[_Basis]) -> str:
    """依据条目列表转展示文本（去重保序）"""
    labels: List[str] = []
    for item in items:
        label: str = str(item.get("label") or "")
        if label and label not in labels:
            labels.append(label)
    return "、".join(labels)


def _diff_row(rpt_value: str, origin_value: str, summary: str) -> _Row:
    """构造一条不一致明细（index 由 _with_index 统一补）"""
    return {
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": _SUB_DIFF,
        "summary": summary,
    }


def _same_row(rpt_value: str, origin_value: str, summary: str) -> _Row:
    """构造一条一致明细（用于汇总说明/无数据说明）"""
    return {
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": _SUB_SAME,
        "summary": summary,
    }


def _pending_row(rpt_value: str, origin_value: str, summary: str) -> _Row:
    """构造一条待确认明细（数据缺失/空白导致无法比对）"""
    return {
        "rptReviewValue": rpt_value,
        "originReviewValue": origin_value,
        "subStatus": _SUB_PENDING,
        "summary": summary,
    }


def _with_index(rows: List[_Row]) -> List[_Row]:
    """补 1 起始的序号"""
    indexed: List[_Row] = []
    for position, row in enumerate(rows, 1):
        entry: _Row = {"index": position}
        entry.update(row)
        indexed.append(entry)
    return indexed


def _item_status(details: List[_Row]) -> str:
    """该份文件结论：任一不一致 → 不通过；否则任一待确认 → 待确认；否则通过"""
    has_pending: bool = False
    for row in details:
        if row.get("subStatus") == _SUB_DIFF:
            return _STATUS_FAIL
        if row.get("subStatus") == _SUB_PENDING:
            has_pending = True
    return _STATUS_PENDING if has_pending else _STATUS_PASS


def _file_item(details: List[_Row]) -> _Row:
    """单份文件的审核结论（fileIndex/fileName 由主循环补）"""
    return {"itemStatus": _item_status(details), "details": details}


def _audit_rows(org_items: List[_Basis], index: _Index, unit: str) -> List[_Row]:
    """以原始记录条目为主侧，逐条到报告索引中检索，返回不一致明细"""
    by_code, by_base, by_name = index
    rows: List[_Row] = []
    for item in org_items:
        code: str = str(item.get("norm_code") or "")
        label: str = str(item.get("label") or "")
        aliases: List[str] = [alias for alias in (item.get("aliases") or []) if alias]
        if code:
            exact: List[_Basis] = by_code.get(code) or []
            if exact:
                rpt_names = {normalize_basis_text(str(hit.get("name") or "")) for hit in exact}
                rpt_names.discard("")
                # 任一侧没有名称时只核标准号；两侧都有名称则必须名称也一致
                if not rpt_names or not aliases:
                    rows.append(
                        _same_row(
                            _labels_of(exact),
                            label,
                            f"原始记录引用「{label}」标准号与报告一致（任一侧未填写名称，仅核对标准号）",
                        )
                    )
                    continue
                if any(alias in rpt_names for alias in aliases):
                    # 一致项同样逐条列出（以原始记录侧为主，不做差异压缩）
                    rows.append(
                        _same_row(
                            _labels_of(exact),
                            label,
                            f"原始记录引用「{label}」与报告一致",
                        )
                    )
                    continue
                rows.append(
                    _diff_row(
                        _labels_of(exact),
                        label,
                        f"同一标准号名称不一致：原始记录为「{label}」，报告为「{_labels_of(exact)}」，"
                        f"请核对是名称简写还是实质性差异",
                    )
                )
                continue
            base_hits: List[_Basis] = by_base.get(code.split("-")[0]) or []
            if base_hits:
                rows.append(
                    _diff_row(
                        _labels_of(base_hits),
                        label,
                        f"同一标准号版本不同：原始记录引用「{label}」，报告引用「{_labels_of(base_hits)}」",
                    )
                )
                continue
            name_hits: List[_Basis] = _name_hits(by_name, aliases)
            if name_hits:
                rows.append(
                    _diff_row(
                        _labels_of(name_hits),
                        label,
                        f"原始记录引用「{label}」，报告中同名标准为「{_labels_of(name_hits)}」，标准号不一致",
                    )
                )
                continue
            rows.append(
                _pending_row("", label, f"原始记录引用了「{label}」，报告中未标注该{unit}，无法比对，请人工确认")
            )
            continue
        # 无标准号：只按名称比对，命中即一致（同样逐条列出）
        name_hits = _name_hits(by_name, aliases)
        if name_hits:
            rows.append(
                _same_row(
                    _labels_of(name_hits),
                    label,
                    f"原始记录引用「{label}」（未写标准号），报告中同名标准为「{_labels_of(name_hits)}」，按名称判定一致",
                )
            )
            continue
        rows.append(
            _pending_row("", label, f"原始记录引用了「{label}」（未写标准号），报告中未登记该标准，无法比对，请人工确认")
        )
    return rows


def _compare_details(
    org_items: List[_Basis], rpt_items: List[_Basis], unit: str
) -> List[_Row]:
    """单份文件的依据比对明细：有差异逐条列，全一致汇总一条"""
    rows: List[_Row] = _audit_rows(org_items, _report_index(rpt_items), unit)
    if rows:
        return _with_index(rows)
    labels: str = _labels_of(org_items)
    return _with_index(
        [
            _same_row(
                labels,
                labels,
                f"该份原始记录引用的 {len(org_items)} 条{unit}均与报告一致：{labels}",
            )
        ]
    )


def _note_details(summary: str, rpt_value: str = "") -> List[_Row]:
    """本份文件无可比对依据时的说明行（按通过处理）"""
    return _with_index([_same_row(rpt_value, "", summary)])


def _field_state(file_data: Dict[str, Any], key: str) -> str:
    """读取该份文件指定字段的抽取状态（value/blank/absent/placeholder，缺失返回空串）"""
    return read_state(state_map(file_data.get("fieldState")), key)


def _std_payload(rpt_items: List[_Basis], file_data: Dict[str, Any]) -> _Row:
    """单份文件的检测依据审核：以本份文件（文件内去重）为主侧，逐条检索报告"""
    org_items: List[_Basis] = _dedupe_in_file(_basis_list(file_data.get("detectionStandards")))
    if not org_items:
        if not rpt_items:
            # 两侧均无检测依据栏位 → 仍产出一条说明行（未参与比对）
            return _file_item(_note_details("该份原始记录与报告均无检测依据栏位，未参与比对"))
        if _field_state(file_data, "detectionStandards") == STATE_VALUE:
            # 原文含栏位但未抽到标准值 → 无法比对，待确认
            return _file_item(
                _with_index(
                    [
                        _pending_row(
                            _labels_of(rpt_items),
                            "",
                            "该份原始记录原文含检测依据栏位但未抽取到标准，无法比对，待人工确认",
                        )
                    ]
                )
            )
        # 无该栏位或占位符 → 仍产出一条说明行（原始记录侧无数据，不参与比对）
        return _file_item(
            _note_details("该份原始记录无检测依据栏位，未参与比对", _labels_of(rpt_items))
        )
    return _file_item(_compare_details(org_items, rpt_items, "检测依据"))


def _judg_compare(
    rpt_items: List[_Basis],
    rpt_state: str,
    org_items: List[_Basis],
    org_state: str,
) -> _Row:
    """单份文件的判定依据审核核心（含栏位三态）"""
    if org_items:
        if rpt_state == JUDG_STATE_ABSENT:
            # 报告侧无「判定依据」栏 → 仍以原始记录为主逐条列出，判待确认（无法比对）
            rows = [
                _pending_row(
                    "",
                    str(item.get("label") or ""),
                    f"报告无「判定依据」栏，该份原始记录引用「{item.get('label') or ''}」无法比对，待人工确认",
                )
                for item in org_items
            ]
            return _file_item(_with_index(rows))
        if rpt_state == JUDG_STATE_EMPTY:
            # B2：报告侧有栏位但未填写 → 无法比对，待确认
            rows = [
                _pending_row(
                    "",
                    str(item.get("label") or ""),
                    f"报告「判定依据」栏存在但未填写，该份原始记录引用「{item.get('label') or ''}」，无法比对，待人工确认",
                )
                for item in org_items
            ]
            return _file_item(_with_index(rows))
        return _file_item(_compare_details(org_items, rpt_items, "判定依据"))

    if org_state == JUDG_STATE_EMPTY and rpt_items:
        # B2：原始记录有栏位但未填写 → 无法比对，待确认
        rows = [
            _pending_row(
                str(item.get("label") or ""),
                "",
                f"该份原始记录「判定依据」栏存在但未填写，报告引用「{item.get('label') or ''}」，无法比对，待人工确认",
            )
            for item in rpt_items
        ]
        return _file_item(_with_index(rows))

    if not rpt_items:
        # 两侧均无判定依据内容 → 仍产出一条说明行（未参与比对）
        return _file_item(_note_details("该份原始记录与报告均无判定依据内容，未参与比对"))
    if org_state == JUDG_STATE_ABSENT:
        # 原始记录无该栏位或为占位符 → 产出一条说明行（未参与比对）
        return _file_item(_note_details("该份原始记录无判定依据栏位，未参与比对", _labels_of(rpt_items)))
    # B2：原始记录有栏位但未填写 → 无法比对，待确认
    return _file_item(
        _with_index(
            [
                _pending_row(
                    _labels_of(rpt_items),
                    "",
                    "该份原始记录「判定依据」栏未填写，无法比对，待人工确认",
                )
            ]
        )
    )


def _judg_payload(
    rpt_judg: str,
    org_judg: str,
    rpt_state: str = JUDG_STATE_VALUE,
    org_state: str = JUDG_STATE_VALUE,
) -> _Row:
    """判定依据文本入口（供单测/复用）：以原始记录为主体逐条检索报告"""
    rpt_items: List[_Basis] = _dedupe_in_file(_basis_list(_split_basis(rpt_judg)))
    org_items: List[_Basis] = _dedupe_in_file(_basis_list(_split_basis(org_judg)))
    if rpt_items:
        rpt_state = JUDG_STATE_VALUE
    if org_items:
        org_state = JUDG_STATE_VALUE
    return _judg_compare(rpt_items, rpt_state, org_items, org_state)


def _judg_single(
    rpt_items: List[_Basis],
    rpt_state: str,
    file_data: Dict[str, Any],
    file_text: str,
) -> _Row:
    """单份文件的判定依据审核入口"""
    values: List[str]
    org_state: str
    values, org_state = _judg_state(file_data, file_text)
    org_items: List[_Basis] = _dedupe_in_file(_basis_list(values))
    return _judg_compare(rpt_items, rpt_state, org_items, org_state)


def _origin_text_of(texts: Any, file_index: int) -> str:
    """按 fileIndex 取该份原始记录的全文（cache:// 引用按需还原）"""
    if not isinstance(texts, list):
        return ""
    for entry in texts:
        if not isinstance(entry, OriginRecordText):
            continue
        if entry.fileIndex == file_index:
            return read_doc_text(entry.fileText)
    return ""


def rpt_standard_audit_node(
    state: RptStandardAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> RptStandardAuditOutput:
    """
    title: 原始记录标准一致性审核
    desc: 以每份原始记录文件为主侧，逐份核对检测依据（originStdAudit）/判定依据（originJudgAudit）是否在报告中存在且一致；单文件内去重、不跨文件汇总/补全；**明细全量列出**——原始记录侧每条依据逐条产出一行，与报告一致的同样列出（不压缩差异），同一标准号在单份文件内合并为一条但名称位展示原文登记的全部名称（名称A/名称B），不丢原文名称；报告多出的依据不判定不计数（以原始记录侧为准）；无该栏位/两侧均无依据时产出一条「未参与比对」说明行；原文含栏位但未抽取到依据判待确认；无效文件（valid=False）产出一条待确认说明行并保留 fileIndex/fileName（注明未执行审核），不再静默跳过；未提供任何原始记录时各产出一条说明行（fileIndex=0、待确认），fileItem 不为空
    """
    _ = (config, runtime)  # 纯确定性逻辑，不调用大模型

    report_data: Dict[str, Any] = state.reportData if isinstance(state.reportData, dict) else {}
    rpt_std_items: List[_Basis] = _dedupe_in_file(
        _basis_list(report_data.get("detectionStandards"))
    )
    report_text: str = read_doc_text(state.reportText)
    rpt_judg_values: List[str]
    rpt_judg_state: str
    rpt_judg_values, rpt_judg_state = _judg_state(report_data, report_text)
    rpt_judg_items: List[_Basis] = _dedupe_in_file(_basis_list(rpt_judg_values))

    origin_items: List[OriginBaseDataItem] = list(state.originBaseData or [])
    if not origin_items:
        logger.info("标准一致性审核：未提供原始记录结构化数据，产出说明行并标记待确认（未执行审核）")
        absent_std: Dict[str, Any] = {
            "fileIndex": 0,
            "fileName": "",
            "itemStatus": _STATUS_PENDING,
            "details": _with_index(
                [_pending_row("", "", "未提供原始记录文件，未参与检测依据一致性比对，请人工确认")]
            ),
        }
        absent_judg: Dict[str, Any] = {
            "fileIndex": 0,
            "fileName": "",
            "itemStatus": _STATUS_PENDING,
            "details": _with_index(
                [_pending_row("", "", "未提供原始记录文件，未参与判定依据一致性比对，请人工确认")]
            ),
        }
        return RptStandardAuditOutput(
            originStdAudit=build_grouped_result(_LABEL_STD, [absent_std], default_status=_STATUS_PENDING),
            originJudgAudit=build_grouped_result(_LABEL_JUDG, [absent_judg], default_status=_STATUS_PENDING),
        )

    std_results: List[_Row] = []
    judg_results: List[_Row] = []
    for item in origin_items:
        if not item.valid:
            logger.info(
                "rpt_standard_audit: 第 %s 份原始记录无效（%s），保留说明行",
                item.fileIndex,
                item.validReason or "未说明原因",
            )
            invalid_note: str = f"该份原始记录无效（{item.validReason or '未说明原因'}），未执行标准一致性审核，请人工确认"
            std_results.append(
                {
                    "fileIndex": item.fileIndex,
                    "fileName": item.fileName,
                    "itemStatus": "",
                    "details": _with_index([_pending_row("", "", invalid_note)]),
                }
            )
            judg_results.append(
                {
                    "fileIndex": item.fileIndex,
                    "fileName": item.fileName,
                    "itemStatus": "",
                    "details": _with_index([_pending_row("", "", invalid_note)]),
                }
            )
            continue
        file_data: Dict[str, Any] = item.fileData if isinstance(item.fileData, dict) else {}
        file_text: str = _origin_text_of(state.originTexts, item.fileIndex)

        std_conclusion: _Row = _std_payload(rpt_std_items, file_data)
        std_conclusion["fileIndex"] = item.fileIndex
        std_conclusion["fileName"] = item.fileName
        std_results.append(std_conclusion)

        judg_conclusion: _Row = _judg_single(
            rpt_judg_items, rpt_judg_state, file_data, file_text
        )
        judg_conclusion["fileIndex"] = item.fileIndex
        judg_conclusion["fileName"] = item.fileName
        judg_results.append(judg_conclusion)

    return RptStandardAuditOutput(
        originStdAudit=build_grouped_result(
            _LABEL_STD, std_results, default_status=_STATUS_PENDING
        ),
        originJudgAudit=build_grouped_result(
            _LABEL_JUDG, judg_results, default_status=_STATUS_PENDING
        ),
    )