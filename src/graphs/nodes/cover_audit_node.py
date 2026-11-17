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
0. **无封面直接短路**：hasCover 非「是」时不做任何比对，rptCoverAudit 输出空字符串；
1. details **只列 coverData 实际抽取到的字段**（按标准字段顺序编号，结论是一致/不一致/空字符串均不过滤）；
   coverData 未抽到的字段不作为审核项（无封面时 coverData 为空字典，因此不会出现任何封面字段）；
2. LIMS 侧未取到该字段（limsCoverData 为空或缺该键 / LIMS 不提供该字段）→ 该项 subStatus 为空字符串；
3. 两侧均有值 → 归一化后相等为「一致」，否则「不一致」；
4. 整体结论：limsCoverData 为空（LIMS 未取到数据）或无明细行 → ""（未完成比对）；
   存在不一致 → 不通过；其余 → 通过。
"""
import json
import logging
import re
from typing import Any, Dict, List, Set, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._cover_flag import cover_enabled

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
    ("detectionDate", "检测日期", ""),
    ("detectionStartDate", "检测开始日期", ""),
    ("detectionEndDate", "检测结束日期", ""),
    ("testDate", "试验日期", ""),
    ("archivesName", "检测项目", "archivesName"),
    ("issueDate", "签发日期", "issueDate"),
    ("testUnit", "检测单位", ""),
    ("testCategory", "检测类别", ""),
]

# 输出变量 rptCoverAudit 的固定标签
_LABEL: str = "报告封面审核"

# coverData 中非审核字段（不列明细）
_SKIP_KEYS: Set[str] = {"isCover", "coverMessage"}

_STATUS_PASS: str = "通过"
_STATUS_FAIL: str = "不通过"
_SUB_SAME: str = "一致"
_SUB_DIFF: str = "不一致"

_PUNCT_PATTERN = re.compile(r"[\s\u3000,，。.;；:：、/\\|\-_—－()（）\[\]【】<>《》\"'“”‘’]+")
_DATE_PATTERN = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")


def _str_value(value: Any) -> str:
    """安全字符串化：None -> 空串，其余去首尾空白"""
    if value is None:
        return ""
    return str(value).strip()


def _value_of(data: Any, keys: Tuple[str, ...]) -> str:
    """按候选键取第一个非空值（字符串化并去首尾空白）"""
    if not isinstance(data, dict):
        return ""
    for key in keys:
        if key not in data:
            continue
        text: str = _str_value(data.get(key))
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
    """以 coverData 实际抽取到的字段为行逐项比对 LIMS 数据（不论结论是否通过，均不省略）"""
    rows: List[Dict[str, Any]] = []
    handled_keys: Set[str] = set()
    for cover_key, label, lims_key in _FIELD_SPECS:
        handled_keys.add(cover_key)
        cover_value: str = _value_of(cover_data, (cover_key, label))
        if not cover_value:
            # 报告侧未抽到该字段：不作为审核项列出
            continue
        lims_value: str = _value_of(lims_data, (lims_key, label)) if lims_key else ""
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
    rows.extend(_extra_details(cover_data, lims_data, handled_keys))
    return rows


def _extra_details(
    cover_data: Dict[str, Any],
    lims_data: Dict[str, Any],
    handled_keys: Set[str],
) -> List[Dict[str, Any]]:
    """补录 coverData 中抽取到、但不在标准字段清单里的字段（LIMS 无对应项，结论为空字符串）"""
    rows: List[Dict[str, Any]] = []
    for raw_key in cover_data.keys():
        key_name: str = str(raw_key)
        if key_name in handled_keys or key_name in _SKIP_KEYS:
            continue
        cover_value: str = _str_value(cover_data.get(raw_key))
        if not cover_value:
            continue
        rows.append(_detail_row(
            key_name,
            cover_value,
            "",
            "",
            f"报告封面「{key_name}」为「{cover_value}」，LIMS 系统未提供该字段，无法比对",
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
    desc: 纯代码节点（不调用大模型）：**先判断 hasCover，为「否」时直接短路，不比对、不输出审核项，rptCoverAudit 为空字符串**；为「是」时把报告封面抽取结果 coverData 与 LIMS 封面数据 limsCoverData 逐字段比对。details 只列出 coverData 实际抽取到的字段（不论一致/不一致/空结论都列出，reviewContent 为字段中文名），未抽到的字段不作为审核项；reportNo↔reportCode、engName↔engNameNew、entrustUnit、sampleName、archivesName(检测项目)、issueDate 可映射比对，其余字段 LIMS 未提供；两侧均有值且相等判「一致」、不等判「不一致」，LIMS 侧无值时该项结论为空字符串；limsCoverData 为空（接口失败/无数据）或无明细行时整体结论为空字符串，存在不一致判「不通过」，否则「通过」。
    integrations: 无
    """
    ctx = runtime.context
    del ctx, config

    # 无封面：不调用 LIMS（上游已按 hasCover 跳过），也不做任何封面字段审核
    if not cover_enabled(state.hasCover):
        logger.info("无封面（hasCover=%s），跳过封面内容审核，输出空字符串", state.hasCover)
        return CoverAuditOutput(rptCoverAudit="")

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
