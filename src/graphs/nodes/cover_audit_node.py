"""审核节点：封面内容审核"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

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


_MATCHED_OK_VALUES: Tuple[str, ...] = ("一致", "匹配", "true", "是", "通过")


def _normalize_llm_result(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把模型输出（status/comparisons）归一化为 summary 可读的 passed/issues 结构"""
    status: str = str(raw.get("status") or "").strip()
    comparisons: List[Dict[str, Any]] = raw.get("comparisons") if isinstance(raw.get("comparisons"), list) else []

    issues: List[str] = [str(item) for item in (raw.get("issues") or []) if str(item).strip()]
    if not issues:
        for item in comparisons:
            matched: str = str(item.get("matched") or "").strip()
            if matched in _MATCHED_OK_VALUES:
                continue
            issues.append(
                f"「{item.get('field')}」报告值[{item.get('cover')}]与LIMS值[{item.get('system')}]不一致（{matched or '未标注'}）"
            )

    if not status:
        status = "不通过" if issues else "通过"

    passed: bool = status in ("通过", "一致", "待确认")
    suggestions: List[str] = [str(item) for item in (raw.get("suggestions") or []) if str(item).strip()]
    if not passed and not suggestions:
        suggestions = ["核对报告封面信息与 LIMS 系统登记信息，修正不一致字段后重新审核"]

    return {
        "passed": passed,
        "status": status,
        "issues": issues,
        "suggestions": suggestions,
        "checks": comparisons,
    }


def _skipped_result(reason: str, suggestions: List[str]) -> Dict[str, Any]:
    """LIMS 取数不可用时的跳过结果（不判定通过/不通过）"""
    return {
        "passed": True,
        "status": "跳过",
        "issues": [],
        "suggestions": suggestions,
        "checks": [],
        "skipped": True,
        "reason": reason,
    }


def cover_audit_node(
    state: CoverAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CoverAuditOutput:
    """
    title: 封面内容审核
    desc: 读取报告全文与 LIMS 封面数据（由「报告封面获取(LIMS)」节点提供），先用代码做字段级一致性比对（编号/工程名称/委托单位/检测单位/样品/检测项目/日期等），再把比对结果与原文交给大模型给出审核结论；LIMS 无数据或接口异常时跳过不判定。
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text: str = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )

    if not report_text or not report_text.strip():
        return CoverAuditOutput(coverResult={
            "passed": False,
            "issues": ["未获取到报告文件内容，无法完成封面内容审核"],
            "suggestions": ["确认检测报告已正确上传"],
            "checks": [],
            "reason": "报告文本为空",
        })

    # LIMS 取数状态：非 ok 一律跳过不判定
    server_status: str = str(state.coverLimsStatus.get("status") or "")
    server_message: str = str(state.coverLimsStatus.get("message") or "")
    if server_status != "ok":
        reason: str = server_message or "LIMS 封面数据不可用"
        if server_status == "empty":
            reason = server_message or "LIMS 未返回封面数据"
        elif server_status == "error":
            reason = f"LIMS 封面接口调用失败（{server_message or '未知错误'}）"
        logger.warning(f"封面审核跳过: {reason}")
        return CoverAuditOutput(coverResult=_skipped_result(
            reason,
            ["确认报告编号在 LIMS 系统中存在", "检查 LIMS 接口服务状态"],
        ))

    cover_data: Dict[str, Any] = state.coverData if isinstance(state.coverData, dict) else {}
    lims_cover: Dict[str, Any] = state.limsCoverData if isinstance(state.limsCoverData, dict) else {}

    # 报告侧未识别到封面：直接待确认，不消耗模型
    if not bool(cover_data.get("isCover")):
        return CoverAuditOutput(coverResult={
            "passed": True,
            "status": "待确认",
            "issues": [],
            "suggestions": ["确认报告是否包含封面页", "如上传文件不含封面，请补充封面页后重新审核"],
            "checks": [],
            "reason": str(cover_data.get("coverMessage") or "报告未识别到封面内容"),
        })

    field_diff: List[Dict[str, Any]] = _build_field_diff(cover_data, lims_cover)
    summary: Dict[str, int] = _diff_summary(field_diff)
    logger.info(
        f"封面字段级比对完成: 一致{summary['consistent']} 不一致{summary['inconsistent']} 缺失{summary['missing']}"
    )

    llm_raw: Dict[str, Any] = call_review_llm(ctx, config, {
        "reportText": report_text,
        "lims_cover": str(lims_cover.get("text") or json.dumps(lims_cover.get("fields") or {}, ensure_ascii=False)),
        "structured_data": state.reportData,
        "coverData": cover_data,
        "field_diff": json.dumps(field_diff, ensure_ascii=False),
    })

    result: Dict[str, Any] = _normalize_llm_result(llm_raw if isinstance(llm_raw, dict) else {})
    result["fieldDiff"] = field_diff
    result["fieldDiffSummary"] = summary
    return CoverAuditOutput(coverResult=result)
