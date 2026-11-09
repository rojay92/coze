"""审核节点：封面内容审核"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm
from graphs.nodes._anchor_helper import cover_excerpt
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._cover_flag import cover_enabled

logger = logging.getLogger(__name__)

# 比对字段：展示名 -> (读值别名列表)
_COMPARE_FIELDS: List[Tuple[str, Tuple[str, ...]]] = [
    ("报告编号", ("reportno", "report_no", "报告编号", "rptno", "rpt_no", "编号", "code")),
    ("工程名称", ("engname", "eng_name", "工程名称", "项目名称", "projectname", "project_name", "工程")),
    ("委托单位", ("entrustunit", "entrust_unit", "委托单位", "委托方", "client", "clientname", "client_name")),
    ("检测单位", ("testunit", "test_unit", "检测单位", "检测机构", "检测机构名称", "orgname", "org_name", "institution")),
    ("样品名称", ("samplename", "sample_name", "样品名称", "试件名称", "样品")),
    ("样品编号", ("sampleno", "sample_no", "样品编号", "试样编号")),
    ("检测项目", ("archivesname", "archives_name", "检测项目", "鉴定项目", "testitem", "test_item", "项目")),
    ("检测类别", ("testcategory", "test_category", "检测类别", "检测类型", "类别")),
    ("签发日期", ("issuedate", "issue_date", "签发日期", "报告日期", "reportdate", "report_date", "日期")),
]

_PUNCT_PATTERN = re.compile(r"[\s\u3000,，。.;；:：、/\\|\-_—－()（）\[\]【】<>《》\"'“”‘’]+")
_DATE_PATTERN = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")

# 封面必填字段：报告侧为空即属「字段缺失」，属确定性问题（不降级为待确认）
_REQUIRED_COVER_FIELDS: Tuple[str, ...] = ("报告编号", "工程名称")

# 输出变量 rptCoverAudit 的固定标签（输出变量属性）
_LABEL: str = "报告封面审核"


def _normalize_key(key: str) -> str:
    """归一化字段名：去空白/下划线/连字符并转小写"""
    return re.sub(r"[\s_\-]+", "", str(key)).lower()


def _normalize_value(value: Any) -> str:
    """归一化字段值：全角转半角、去标点空白、日期统一为 YYYY-MM-DD、列表拼接"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts: List[str] = [_normalize_value(item) for item in value]
        return "、".join([part for part in parts if part])
    text: str = str(value).strip()
    if not text:
        return ""
    # 日期规整
    date_match = _DATE_PATTERN.search(text)
    if date_match:
        year, month, day = date_match.group(1), int(date_match.group(2)), int(date_match.group(3))
        return f"{year}-{month:02d}-{day:02d}"
    # 全角转半角
    chars: List[str] = []
    for char in text:
        code: int = ord(char)
        if code == 0x3000:
            chars.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(char)
    text = "".join(chars).lower()
    text = _PUNCT_PATTERN.sub("", text)
    return text


def _pick_value(data: Dict[str, Any], aliases: Tuple[str, ...]) -> Any:
    """按别名从 dict（或嵌套 fields）中取值"""
    if not isinstance(data, dict):
        return None
    candidates: List[Dict[str, Any]] = [data]
    nested = data.get("fields")
    if isinstance(nested, dict):
        candidates.append(nested)
    for source in candidates:
        normalized_map: Dict[str, Any] = {_normalize_key(k): v for k, v in source.items()}
        for alias in aliases:
            key = _normalize_key(alias)
            if key in normalized_map:
                value = normalized_map[key]
                if value is not None and str(value).strip() != "":
                    return value
    return None


def _compare_value(report_value: str, lims_value: str) -> str:
    """返回一致 / 不一致 / 报告缺失 / LIMS缺失 / 双方缺失 / 部分一致"""
    if not report_value and not lims_value:
        return "双方缺失"
    if not report_value:
        return "报告缺失"
    if not lims_value:
        return "LIMS缺失"
    if report_value == lims_value:
        return "一致"
    if len(report_value) >= 4 and len(lims_value) >= 4 and (
        report_value in lims_value or lims_value in report_value
    ):
        return "部分一致"
    return "不一致"


def _build_field_diff(report_cover: Dict[str, Any], lims_cover: Dict[str, Any]) -> List[Dict[str, Any]]:
    """代码层面做封面字段级比对"""
    diff: List[Dict[str, Any]] = []
    for field_name, aliases in _COMPARE_FIELDS:
        report_raw: Any = _pick_value(report_cover, aliases)
        lims_raw: Any = _pick_value(lims_cover, aliases)
        report_text: str = _normalize_value(report_raw)
        lims_text: str = _normalize_value(lims_raw)
        diff.append({
            "field": field_name,
            "report": "" if report_raw is None else str(report_raw).strip(),
            "lims": "" if lims_raw is None else str(lims_raw).strip(),
            "result": _compare_value(report_text, lims_text),
        })
    return diff


def _diff_summary(diff: List[Dict[str, Any]]) -> Dict[str, int]:
    """统计比对结论分布"""
    summary: Dict[str, int] = {"consistent": 0, "inconsistent": 0, "missing": 0}
    for item in diff:
        result_text: str = str(item.get("result") or "")
        if result_text in ("一致", "部分一致"):
            summary["consistent"] += 1
        elif result_text == "不一致":
            summary["inconsistent"] += 1
        else:
            summary["missing"] += 1
    return summary


_MATCHED_OK_VALUES: Tuple[str, ...] = ("一致", "匹配", "true", "是", "通过", "相同", "符合", "已一致")
_MATCHED_BAD_VALUES: Tuple[str, ...] = ("不一致", "不同", "不符", "不符合", "否", "false", "失败", "不通过")

_STATUS_MAP: Dict[str, str] = {
    "通过": "通过",
    "一致": "通过",
    "合格": "通过",
    "符合": "通过",
    "不通过": "不通过",
    "不一致": "不通过",
    "不合格": "不通过",
    "不符合": "不通过",
    "失败": "不通过",
    "待确认": "待确认",
    "无法判定": "待确认",
    "部分一致": "待确认",
    "跳过": "待确认",
    "": "",
}


def _normalize_matched(value: Any) -> str:
    """matched 归一：一致 / 不一致 / 待确认"""
    text: str = str(value or "").strip()
    lowered: str = text.lower()
    if text in _MATCHED_OK_VALUES or lowered in _MATCHED_OK_VALUES:
        return "一致"
    if text in _MATCHED_BAD_VALUES or lowered in _MATCHED_BAD_VALUES:
        return "不一致"
    return "待确认"


def _normalize_status(value: Any, comparisons: List[Dict[str, Any]]) -> str:
    """status 归一：通过 / 不通过 / 待确认，并与比对结论保持一致"""
    text: str = str(value or "").strip()
    status: str = _STATUS_MAP.get(text, "")
    if not status:
        status = "通过"
    has_mismatch: bool = any(item.get("matched") == "不一致" for item in comparisons)
    has_pending: bool = any(item.get("matched") == "待确认" for item in comparisons)
    if has_mismatch:
        return "不通过"
    if status == "不通过":
        return "不通过"
    if status == "待确认" or has_pending:
        return "待确认"
    return "通过"


def _field_diff_index(field_diff: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """字段级比对结果按字段名建索引"""
    index: Dict[str, Dict[str, Any]] = {}
    for item in field_diff:
        field_name: str = str(item.get("field") or "").strip()
        if field_name:
            index[field_name] = item
    return index


def _assemble_comparisons(raw: Dict[str, Any], field_diff: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按提示词结构组装 comparisons：只保留 field/cover/system/matched，空值用 field_diff 回填"""
    index: Dict[str, Dict[str, Any]] = _field_diff_index(field_diff)
    raw_items: Any = raw.get("comparisons")
    items: List[Dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return items
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        field_name: str = str(item.get("field") or "").strip()
        if not field_name:
            continue
        cover: str = str(item.get("cover") or "").strip()
        system: str = str(item.get("system") or "").strip()
        diff_item: Dict[str, Any] = index.get(field_name, {})
        if not cover:
            cover = str(diff_item.get("report") or "").strip()
        if not system:
            system = str(diff_item.get("lims") or "").strip()
        items.append({
            "field": field_name,
            "cover": cover,
            "system": system,
            "matched": _normalize_matched(item.get("matched")),
        })
    return items


def _fallback_comparisons(field_diff: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """模型输出非法时的兜底：直接用代码字段级比对结论组装 comparisons"""
    items: List[Dict[str, Any]] = []
    for item in field_diff:
        result_text: str = str(item.get("result") or "")
        if result_text == "一致":
            matched: str = "一致"
        elif result_text == "不一致":
            matched = "不一致"
        else:
            matched = "待确认"
        field_name: str = str(item.get("field") or "").strip()
        if not field_name:
            continue
        items.append({
            "field": field_name,
            "cover": str(item.get("report") or "").strip(),
            "system": str(item.get("lims") or "").strip(),
            "matched": matched,
        })
    return items


def _cover_field_count(cover_data: Dict[str, Any]) -> int:
    """统计封面有效字段数（不含 isCover/coverMessage）"""
    return len([key for key in cover_data.keys() if key not in ("isCover", "coverMessage")])


def _required_missing_comparisons(field_diff: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """封面必填字段（报告编号/工程名称）报告侧为空 → 字段缺失，判定为不一致

    「报告缺失」原本一律归入待确认，导致封面空字段无人判定（此前散落在格式审核里）。
    封面必填字段为空是确定性问题，由封面审核直接判不通过；LIMS 侧同样为空时
    result 为「双方缺失」，仍按待确认处理，不在此处产出条目。
    """
    items: List[Dict[str, Any]] = []
    for item in field_diff:
        field_name: str = str(item.get("field") or "").strip()
        if field_name not in _REQUIRED_COVER_FIELDS:
            continue
        if str(item.get("result") or "") != "报告缺失":
            continue
        system_value: str = str(item.get("lims") or "").strip()
        summary: str = f"报告封面「{field_name}」字段为空（字段缺失）"
        if system_value:
            summary = f"{summary}，LIMS：{system_value}"
        items.append({
            "field": field_name,
            "cover": "",
            "system": system_value,
            "matched": "不一致",
            "summary": summary,
        })
    return items


def _merge_required_comparisons(
    comparisons: List[Dict[str, Any]],
    required_items: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """把必填字段缺失项并入 comparisons：同字段以确定性结论覆盖模型结论"""
    if not required_items:
        return comparisons
    required_index: Dict[str, Dict[str, Any]] = {
        str(item.get("field") or "").strip(): item for item in required_items
    }
    merged: List[Dict[str, Any]] = []
    for item in comparisons:
        field_name: str = str(item.get("field") or "").strip()
        if field_name in required_index:
            merged.append(required_index.pop(field_name))
        else:
            merged.append(item)
    merged.extend(required_index.values())
    return merged


def _payload(
    status: str,
    comparisons: List[Dict[str, Any]],
    reason: str = "",
) -> Dict[str, Any]:
    """按提示词规定的结构组装输出（待确认时额外给出 reason 说明未审核原因）"""
    data: Dict[str, Any] = {"label": _LABEL, "status": status, "comparisons": comparisons}
    if reason:
        data["reason"] = reason
    return data


def _to_json_text(payload: Dict[str, Any]) -> str:
    """序列化为 JSON 字符串（中文不转义）"""
    return json.dumps(payload, ensure_ascii=False)


def _pending_payload(reason: str) -> Dict[str, Any]:
    """跳过/无法比对场景：status=待确认，comparisons 置空，原因写入 reason"""
    return _payload("待确认", [], reason)


def _skipped_payload(reason: str) -> Dict[str, Any]:
    """入参声明无封面场景：status=跳过 + skipped 标记，供汇总侧识别为「跳过」而非「通过/待确认」"""
    data: Dict[str, Any] = _payload("跳过", [], reason)
    data["skipped"] = True
    return data


def cover_audit_node(
    state: CoverAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverAuditOutput:
    """
    title: 报告封面内容审核
    desc: 读取报告全文与 LIMS 封面数据（由「报告封面获取(LIMS)」节点提供），先用代码做字段级一致性比对（编号/工程名称/委托单位/检测单位/样品/检测项目/日期等），并对封面必填字段（报告编号、工程名称）做完整性判定：报告封面上该字段为空即判「字段缺失」不通过（LIMS 侧也为空时按待确认）；再把比对结果与原文交给大模型给出审核结论；输出 rptCoverAudit（JSON 字符串：status + comparisons[field,cover,system,matched]，缺失项附 summary），LIMS 无数据或接口异常时输出待确认并记录原因。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 入参声明无封面：不读取报告全文、不做字段比对、不调用大模型，直接输出跳过结论
    if not cover_enabled(state.hasCover):
        reason: str = "工作流入参 hasCover=false，按声明无封面，未执行封面抽取与封面审核（未调用 LIMS 封面接口）"
        logger.info(f"封面审核按入参跳过: hasCover={state.hasCover}")
        return CoverAuditOutput(rptCoverAudit=_to_json_text(_skipped_payload(reason)))

    report_text: str = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )

    if not report_text or not report_text.strip():
        logger.warning("封面审核跳过: 报告文本为空")
        return CoverAuditOutput(rptCoverAudit=_to_json_text(_pending_payload("报告文本为空，无法进行封面比对")))

    # LIMS 取数状态：非 ok 一律不判定，输出待确认并记录原因
    server_status: str = str(state.coverLimsStatus.get("status") or "")
    server_message: str = str(state.coverLimsStatus.get("message") or "")
    if server_status != "ok":
        reason: str = server_message or "LIMS 封面数据不可用"
        if server_status == "empty":
            reason = server_message or "LIMS 未返回封面数据"
        elif server_status == "error":
            reason = f"LIMS 封面接口调用失败（{server_message or '未知错误'}）"
        logger.warning(f"封面审核跳过: {reason}")
        return CoverAuditOutput(rptCoverAudit=_to_json_text(_pending_payload(reason)))

    cover_data: Dict[str, Any] = state.coverData if isinstance(state.coverData, dict) else {}
    lims_cover: Dict[str, Any] = state.limsCoverData if isinstance(state.limsCoverData, dict) else {}

    # 报告侧未识别到封面：输出待确认并给出原因，不消耗模型
    if not bool(cover_data.get("isCover")):
        reason = str(cover_data.get("coverMessage") or "报告未识别到封面内容")
        logger.warning(f"封面审核跳过: {reason}")
        return CoverAuditOutput(rptCoverAudit=_to_json_text(_pending_payload(f"未识别到报告封面：{reason}")))

    # 识别到封面但一个字段都没抽到：属抽取失败，不得据此判字段缺失
    if _cover_field_count(cover_data) == 0:
        reason = "封面已识别但未抽取到任何字段，无法判定字段是否为空"
        logger.warning(f"封面审核跳过: {reason}")
        return CoverAuditOutput(rptCoverAudit=_to_json_text(_pending_payload(reason)))

    field_diff: List[Dict[str, Any]] = _build_field_diff(cover_data, lims_cover)
    diff_summary: Dict[str, int] = _diff_summary(field_diff)
    logger.info(
        f"封面字段级比对完成: 一致{diff_summary['consistent']} 不一致{diff_summary['inconsistent']} 缺失{diff_summary['missing']}"
    )

    lims_cover_text: str = str(
        lims_cover.get("text") or json.dumps(lims_cover.get("fields") or {}, ensure_ascii=False)
    )
    # 封面比对只需文档开头与编号/日期锚点，不再送整篇
    cover_text: str = cover_excerpt(report_text)
    logger.info("封面审核输入压缩: 原文 %d 字符 → 输入 %d 字符", len(report_text), len(cover_text))
    llm_raw, llm_error = safe_call_review_llm(ctx, config, {
        "reportText": cover_text,
        "coverData": cover_data,
        "limsCoverData": lims_cover_text,
        "reportData": state.reportData,
        "field_diff": json.dumps(field_diff, ensure_ascii=False),
    })
    if llm_error:
        logger.error("封面审核调用大模型失败，使用代码字段比对兜底: %s", llm_error)

    raw_dict: Dict[str, Any] = llm_raw if isinstance(llm_raw, dict) else {}
    comparisons: List[Dict[str, Any]] = []
    status: str = ""
    if isinstance(raw_dict.get("comparisons"), list):
        comparisons = _assemble_comparisons(raw_dict, field_diff)
        status = _normalize_status(raw_dict.get("status"), comparisons)
    else:
        logger.warning(f"封面审核模型输出非法 JSON，使用代码兜底: {str(raw_dict)[:200]}")
        comparisons = _fallback_comparisons(field_diff)
        status = _normalize_status("", comparisons)

    # 封面必填字段（报告编号/工程名称）为空：确定性判不通过，不被模型/兜底口径降级为待确认
    required_items: List[Dict[str, Any]] = _required_missing_comparisons(field_diff)
    if required_items:
        comparisons = _merge_required_comparisons(comparisons, required_items)
        status = _normalize_status("不通过", comparisons)

    payload: Dict[str, Any] = _payload(status, comparisons)
    logger.info(f"封面审核完成: status={status} comparisons={len(comparisons)} requiredMissing={len(required_items)}")
    return CoverAuditOutput(rptCoverAudit=_to_json_text(payload))
