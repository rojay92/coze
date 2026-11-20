"""三方交叉比对公共内核：供「原始记录一致性审核」与「委托单基础信息一致性审核」共用。

统一输出结构（JSON 字符串）：
{
  "status": "通过|不通过|待确认|不合规",
  "matched": "一致|不一致|待确认|无XX信息|无XX文件",
  "summary": "整体结论",
  "comparisons": [
    {"dimension": "维度名", "matched": "...", "orgValue": ..., "rptValue": ...,
     "entrustValue": ..., "status": "一致|不一致|待确认", "summary": "..."}
  ]
}
"""
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from graphs.nodes._audit_utils import first_str, norm

# 整体一致性状态
STATUS_PASS = "通过"
STATUS_FAIL = "不通过"
STATUS_PENDING = "待确认"
STATUS_INVALID = "不合规"

# 单维度一致性判定值
MATCH_SAME = "一致"
MATCH_DIFF = "不一致"
MATCH_PENDING = "待确认"

# 比对参与侧标识
SIDE_REPORT = "rpt"
SIDE_ORIGIN = "org"
SIDE_ENTRUST = "entrust"

# 标准编号（如 GB 50204-2015 / JGJ/T 23-2011 / GB/T 50081-2019）提取正则
_STD_CODE_RE = re.compile(r"[A-Za-z]{2,}(?:/[A-Za-z])?\s*\d+(?:\.\d+)?\s*[-—–]\s*\d{4}")

# 占位符取值（业务口径 B2）：仅含这类符号的单元格视为「未填写占位」，不参与比对
_PLACEHOLDER_VALUES = {"/", "／", "\\", "＼", "—", "——", "－", "-", "--", "……", "…", "、", "。"}


def is_placeholder(value: Any) -> bool:
    """是否为占位符取值（/、\\、— 等），占位符不参与比对"""
    text: str = str(value or "").strip()
    return bool(text) and text in _PLACEHOLDER_VALUES


def _drop_placeholder(values: List[str]) -> List[str]:
    """剔除占位符取值，返回真正可比对的值列表"""
    return [value for value in values if not is_placeholder(value)]


def std_code_of(text: str) -> str:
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


def name_list(raw: Any, *keys: str) -> List[str]:
    """从人员/仪器/单位列表中提取指定名称字段（兼容 list[dict] 与 list[str]），去重保序"""
    names: List[str] = []
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, (str, int, float)) else [])
    for it in items:
        name = ""
        if isinstance(it, dict):
            for key in keys:
                name = first_str(it.get(key))
                if name:
                    break
        elif isinstance(it, (str, int, float)):
            name = str(it).strip()
        if name and name not in names:
            names.append(name)
    return names


def text_list(raw: Any, *keys: str) -> List[str]:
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


def first_values(data: Dict[str, Any], keys: Sequence[str], name_keys: Sequence[str]) -> List[str]:
    """按候选字段名依次取第一个非空值（列表值则展开）"""
    for key in keys:
        if key not in data:
            continue
        values = text_list(data.get(key), *name_keys)
        if values:
            return values
    return []


def missing_side(prefix: str) -> str:
    """构造缺失侧文本，如「无原始记录信息」"""
    return f"无{prefix}信息"


def pending_dimension(dimension: str, summary: str) -> Dict[str, Any]:
    """构造「三方均无数据」的待确认维度结果"""
    return {
        "dimension": dimension,
        "matched": MATCH_PENDING,
        "orgValue": missing_side("原始记录"),
        "rptValue": missing_side("报告"),
        "entrustValue": missing_side("委托单"),
        "status": MATCH_PENDING,
        "summary": summary,
    }


def compare_dimension(
    dimension: str,
    rpt_values: List[str],
    org_values: List[str],
    entrust_values: List[str],
    *,
    key_extractor: Optional[Callable[[str], str]] = None,
    skip_sides: Sequence[str] = (),
) -> Dict[str, Any]:
    """三方一致性比对：报告侧为基准，与原始记录侧、委托单侧逐一比对。

    - key_extractor：比对键提取器（如标准编号），默认使用归一化原文
    - skip_sides：不参与比对的侧（如原始记录无该字段），既不计差异也不计缺失
    命中判定采用双向包含匹配，兼容同一内容的不同写法/字段顺序。

    口径（B1/B2/B3）：
    - 单侧缺失（一侧无值、另一侧有值）→ 待确认（无法比对）
    - 占位符（/、\\、—）视为未填写，不参与比对
    - 单侧多出的项不判定、不计待确认（只校验两侧都有值的项是否一致）
    """
    skip = set(skip_sides)
    rpt_list: List[str] = [] if SIDE_REPORT in skip else _drop_placeholder(rpt_values)
    org_list: List[str] = [] if SIDE_ORIGIN in skip else _drop_placeholder(org_values)
    entrust_list: List[str] = [] if SIDE_ENTRUST in skip else _drop_placeholder(entrust_values)

    if not rpt_list and not org_list and not entrust_list:
        return pending_dimension(dimension, "三方均未提取到该项信息，无法比对")

    rpt_norm: List[str] = _keys(rpt_list, key_extractor)
    org_norm: List[str] = _keys(org_list, key_extractor)
    entrust_norm: List[str] = _keys(entrust_list, key_extractor)

    def _hit(value: str, pool: List[str]) -> bool:
        return any(value in other or other in value for other in pool if value and other)

    diffs: List[str] = []
    pending_sides: List[str] = []

    # 报告侧 vs 原始记录侧：只校验两侧都有值的项；多出项不判定
    if rpt_norm and org_norm:
        miss = [orig for orig, n in zip(rpt_list, rpt_norm) if not _hit(n, org_norm)]
        if miss:
            diffs.append(f"报告侧 {miss} 与原始记录不一致")
    elif rpt_norm and SIDE_ORIGIN not in skip:
        pending_sides.append(missing_side("原始记录"))
    elif org_norm and SIDE_REPORT not in skip:
        pending_sides.append(missing_side("报告"))

    # 报告侧 vs 委托单侧：同上
    if rpt_norm and entrust_norm:
        miss_es = [orig for orig, n in zip(rpt_list, rpt_norm) if not _hit(n, entrust_norm)]
        if miss_es:
            diffs.append(f"报告侧 {miss_es} 与委托单不一致")
    elif rpt_norm and SIDE_ENTRUST not in skip:
        pending_sides.append(missing_side("委托单"))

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
        "orgValue": org_list if org_list else missing_side("原始记录"),
        "rptValue": rpt_list if rpt_list else missing_side("报告"),
        "entrustValue": entrust_list if entrust_list else missing_side("委托单"),
        "status": status,
        "summary": summary,
    }


def build_payload(
    comparisons: List[Dict[str, Any]],
    *,
    scope_label: str = "报告、原始记录、委托单三方",
    pass_summary: str = "各项关键信息一致，业务数据闭环可追溯",
    invalid_summary: Optional[str] = None,
    invalid_matched: str = "无原始记录文件",
    invalid_side: str = "原始记录",
    reason: str = "",
) -> Dict[str, Any]:
    """汇总各维度比对结果，生成整体一致性结论（status + matched + summary + comparisons）"""
    diff_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_DIFF]
    pending_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_PENDING]
    same_items = [item for item in comparisons if str(item.get("status", "")) == MATCH_SAME]

    if diff_items:
        status = STATUS_FAIL
        matched = MATCH_DIFF
        names = "、".join(str(item.get("dimension", "")) for item in diff_items)
        summary = f"{scope_label}比对发现 {len(diff_items)} 项不一致：{names}"
        if pending_items:
            pending_names = "、".join(str(item.get("dimension", "")) for item in pending_items)
            summary = f"{summary}；另 {pending_names} 因数据缺失无法比对"
    elif pending_items and not same_items:
        status = STATUS_PENDING
        matched = str(pending_items[0].get("matched", MATCH_PENDING))
        names = "、".join(str(item.get("dimension", "")) for item in pending_items)
        summary = f"共 {len(pending_items)} 项关键信息因数据缺失无法完成比对：{names}"
    elif pending_items:
        status = STATUS_PENDING
        matched = MATCH_SAME
        names = "、".join(str(item.get("dimension", "")) for item in pending_items)
        summary = f"{len(same_items)} 项关键信息三方一致；{names} 因数据缺失无法完成比对，需补充资料后确认"
    else:
        status = STATUS_PASS
        matched = MATCH_SAME
        summary = pass_summary

    _ = (invalid_summary, invalid_matched, invalid_side)
    return {
        "status": status,
        "matched": matched,
        "summary": summary,
        "reason": str(reason or "").strip(),
        "comparisons": comparisons,
    }


def pending_payload(*, matched: str, reason: str) -> Dict[str, Any]:
    """构造「某侧数据整体缺失、本次不做审核」的待确认结论

    数据取不到不属于不合规：status=待确认 + reason 说明原因，不产出任何不合规比对项。
    """
    text = str(reason or "").strip()
    return {
        "status": STATUS_PENDING,
        "matched": matched,
        "summary": text,
        "reason": text,
        "comparisons": [],
    }
