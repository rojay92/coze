"""审核节点：报告封面内容审核（纯代码字段级比对）

输入：coverData（报告封面抽取结果）+ limsCoverData（LIMS 封面数据，扁平的 data 对象）

对外输出契约（rptCoverAudit）：
    {"label": "报告封面审核", "status": "通过 | 不通过 | \"\"",
     "details": [{"index": 1,
                  "reviewContent": "字段中文名",
                  "reviewValue": "LIMS 系统侧的值",
                  "rptReviewValue": "报告封面侧的值",
                  "subStatus": "一致 | 不一致 | \"\"",
                  "summary": "说明"}]}

判定口径：
1. details **列出全部 13 个封面项**（固定顺序连续编号），不论结论是一致/不一致/空字符串，均不过滤；
   仅当报告侧一个封面字段都没抽到时，details 为空数组（无可列项）；
2. 报告侧未抽到该字段 → 该项 subStatus 为空字符串，rptReviewValue 为空；
3. LIMS 侧未取到该字段（limsCoverData 为空或缺该键 / LIMS 不提供该字段）→ 该项 subStatus 为空字符串；
4. 两侧均有值 → 归一化后相等为「一致」，否则「不一致」；
5. 整体结论：limsCoverData 为空（LIMS 未取到数据）或无明细行 → ""（未完成比对）；
   存在不一致 → 不通过；其余 → 通过。
"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverAuditInput, CoverAuditOutput

logger = logging.getLogger(__name__)

# 封面字段：coverData 键 -> 中文名 -> LIMS data 键（空串表示 LIMS 不提供该字段，结论恒为空）
_FIELD_SPECS: List[Tuple[str, str, str]] = [
    ("reportNo", "报告编号", "reportCode"),
    ("engName", "工程名称", "engNameNew"),
    ("entrustUnit", "委托单位", "entrustUnit"),
    ("sampleName", "样品名称", "sampleName"),
    ("sampleNo", "样品编号", ""),
    ("specification", "规格型号", ""),
    ("manufacturer", "生产厂家", ""),
    ("entrustDate", "委托日期", ""),
    ("testDate", "检测日期", ""),
    ("archivesName", "检测项目", "archivesName"),
    ("issueDate", "签发日期", "issueDate"),
    ("testUnit", "检测单位", ""),
    ("testCategory", "检测类别", ""),
]

# 输出变量 rptCoverAudit 的固定标签
_LABEL: str = "报告封面审核"

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"

_PUNCT_PATTERN = re.compile(r"[\s\u3000,，。.;；:：、/\\|\-_—－()（）\[\]【】<>《》\"'“”‘’]+")
_DATE_PATTERN = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def _value_of(data: Any, keys: Tuple[str, ...]) -> str:
    """按候选键取第一个非空值（字符串化并去首尾空白）"""
    if not isinstance(data, dict):
        return ""
    for key in keys:
        if key not in data:
            continue
        value: Any = data.get(key)
        if value is None:
            continue
        text: str = str(value).strip()
        if text:
            return text
    return ""


def _normalize_value(value: str) -> str:
    """归一化字段值：日期统一 YYYY-MM-DD、全角转半角、去标点空白、转小写"""
    text: str = str(value or "").strip()
    if not text:
        return ""
    date_match = _DATE_PATTERN.search(text)
    if date_match:
        year, month, day = date_match.group(1), int(date_match.group(2)), int(date_match.group(3))
        return f"{year}-{month:02d}-{day:02d}"
    chars: List[str] = []
    for char in text:
        code: int = ord(char)
        if code == 0x3000:
            chars.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(char)
    return _PUNCT_PATTERN.sub("", "".join(chars).lower())


def _detail_row(
    label: str,
    cover_value: str,
    lims_value: str,
    sub_status: str,
    summary: str,
) -> Dict[str, Any]:
    """组装单条明细（index 由 _with_index 统一重排）"""
    return {
        "reviewContent": label,
        "reviewValue": lims_value,
        "rptReviewValue": cover_value,
        "subStatus": sub_status,
        "summary": summary,
    }


def _build_details(cover_data: Dict[str, Any], lims_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列出全部封面项逐项比对 LIMS 数据（不论结论是否通过，均不省略）"""
    if not any(_value_of(cover_data, (cover_key, label)) for cover_key, label, _ in _FIELD_SPECS):
        # 报告侧未抽到任何封面字段：输出空 details，整体结论也是空字符串
        return []
    rows: List[Dict[str, Any]] = []
    for cover_key, label, lims_key in _FIELD_SPECS:
        cover_value: str = _value_of(cover_data, (cover_key, label))
        lims_value: str = _value_of(lims_data, (lims_key, label)) if lims_key else ""
        if not cover_value:
            lims_hint: str = f"，LIMS 为「{lims_value}」" if lims_value else ""
            rows.append(_detail_row(
                label,
                "",
                lims_value,
                "",
                f"报告封面未提取到「{label}」{lims_hint}，无法比对",
            ))
            continue
        if not lims_value:
            rows.append(_detail_row(
                label,
                cover_value,
                "",
                "",
                f"报告封面「{label}」为「{cover_value}」，LIMS 系统未获取到该数据，无法比对",
            ))
            continue
        if _normalize_value(cover_value) == _normalize_value(lims_value):
            rows.append(_detail_row(
                label,
                cover_value,
                lims_value,
                _SUB_SAME,
                f"报告封面「{cover_value}」与 LIMS「{lims_value}」一致",
            ))
        else:
            rows.append(_detail_row(
                label,
                cover_value,
                lims_value,
                _SUB_DIFF,
                f"报告封面「{cover_value}」与 LIMS「{lims_value}」不一致",
            ))
    return rows


def _with_index(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """统一 details 结构：index 从 1 连续编号"""
    return [
        {
            "index": offset,
            "reviewContent": str(row.get("reviewContent") or "").strip(),
            "reviewValue": str(row.get("reviewValue") or "").strip(),
            "rptReviewValue": str(row.get("rptReviewValue") or "").strip(),
            "subStatus": str(row.get("subStatus") or "").strip(),
            "summary": str(row.get("summary") or "").strip(),
        }
        for offset, row in enumerate(rows, start=1)
    ]


def _overall_status(lims_data: Dict[str, Any], details: List[Dict[str, Any]]) -> str:
    """整体结论：无可比对数据 → ""；存在不一致 → 不通过；否则通过"""
    if not details or not lims_data:
        return ""
    if any(str(item.get("subStatus") or "") == _SUB_DIFF for item in details):
        return _STATUS_FAIL
    return _STATUS_PASS


def cover_audit_node(
    state: CoverAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverAuditOutput:
    """
    title: 报告封面内容审核
    desc: 纯代码节点（不调用大模型）：把报告封面抽取结果 coverData 与 LIMS 封面数据 limsCoverData 逐字段比对。details 固定列出全部 13 个封面项（不论一致/不一致/空结论都不省略，reviewContent 为字段中文名；仅当报告侧未抽到任何封面字段时 details 为空数组），reportNo↔reportCode、engName↔engNameNew、entrustUnit、sampleName、archivesName(检测项目)、issueDate 可映射比对，其余字段 LIMS 未提供；两侧均有值且相等判「一致」、不等判「不一致」，任一侧无值（报告未抽到 / LIMS 未取到）时该项结论为空字符串；limsCoverData 为空（含声明无封面、接口失败）或无明细行时整体结论为空字符串，存在不一致判「不通过」，否则「通过」。
    integrations: 无
    """
    ctx = runtime.context
    del ctx, config

    cover_data: Dict[str, Any] = state.coverData if isinstance(state.coverData, dict) else {}
    lims_data: Dict[str, Any] = state.limsCoverData if isinstance(state.limsCoverData, dict) else {}

    details: List[Dict[str, Any]] = _with_index(_build_details(cover_data, lims_data))
    status: str = _overall_status(lims_data, details)

    payload: Dict[str, Any] = {"label": _LABEL, "status": status, "details": details}
    logger.info(
        "封面审核完成: status=%s details=%d limsFields=%d coverFields=%d",
        status or "(空)",
        len(details),
        len(lims_data),
        len([key for key in cover_data if key not in ("isCover", "coverMessage")]),
    )
    return CoverAuditOutput(rptCoverAudit=json.dumps(payload, ensure_ascii=False))
