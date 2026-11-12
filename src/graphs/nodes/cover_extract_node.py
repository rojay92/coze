"""报告封面抽取节点：基于报告首页片段自行判定是否含封面并抽取封面字段，独立于基础信息抽取与编号抽取并行执行。"""
import logging
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverExtractInput, CoverExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

# 封面输入片段长度（封面位于首页，截取开头即可，降低 token 与噪声）
_COVER_TEXT_LIMIT: int = 3000

# 抽取字段（与提示词输出字段一致）
_COVER_FIELDS: tuple = (
    "reportNo",
    "engName",
    "entrustUnit",
    "sampleName",
    "sampleNo",
    "specification",
    "manufacturer",
    "entrustDate",
    "testDate",
    "archivesName",
    "issueDate",
    "testUnit",
    "testCategory",
)

# 封面判定结果对外口径：覆写全局状态 hasCover，下游（LIMS 封面取数/文档分片/格式审核）
# 统一通过 _cover_flag.cover_enabled 识别这两个取值
HAS_COVER_YES: str = "是"
HAS_COVER_NO: str = "否"

# 模型表达「不确定」时的 coverMessage 前缀（提示词约定），命中即按有封面保守处理，避免漏审封面
_UNCERTAIN_PREFIX: str = "不确定"


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def _to_bool(v: Any) -> bool:
    """将模型返回的 isCover 归一化为布尔值"""
    if isinstance(v, bool):
        return v
    s = _safe_str(v).strip().lower()
    return s in ("true", "是", "1", "yes", "y")


def _pick_cover_source(result: Dict[str, Any]) -> Dict[str, Any]:
    """兼容模型输出：优先取嵌套 coverData，其次取平铺字段"""
    nested = result.get("coverData")
    if isinstance(nested, dict) and nested:
        return nested
    return result


def _build_cover_data(result: Dict[str, Any]) -> Dict[str, Any]:
    """将模型输出归一化为封面数据：isCover + coverMessage + 各封面字段（缺失不输出）"""
    source = _pick_cover_source(result)
    is_cover = _to_bool(result.get("isCover", source.get("isCover")))
    cover: Dict[str, Any] = {"isCover": is_cover}

    message = _safe_str(result.get("coverMessage") or source.get("coverMessage")).strip()
    if message:
        cover["coverMessage"] = message

    if not is_cover:
        if not cover.get("coverMessage"):
            cover["coverMessage"] = "首页未识别到检测报告封面特征"
        return cover

    for key in _COVER_FIELDS:
        raw = source.get(key)
        if isinstance(raw, list):
            value = _safe_str(raw[0]).strip() if raw else ""
        else:
            value = _safe_str(raw).strip()
        if value:
            cover[key] = value
    return cover


def _count_fields(cover: Dict[str, Any]) -> int:
    """统计除 isCover/coverMessage 外的有效封面字段数"""
    return len([k for k in cover.keys() if k not in ("isCover", "coverMessage")])


def _fallback_output(reason: str, status: str, has_cover_input: str) -> CoverExtractOutput:
    """无法判定（文本缺失/模型异常/非法JSON）时的兜底：按「有封面」保守处理，宁可多审不漏审"""
    return CoverExtractOutput(
        coverData={"isCover": True, "coverMessage": reason},
        coverStatus={
            "status": status,
            "message": reason,
            "fieldCount": 0,
            "hasCover": HAS_COVER_YES,
            "hasCoverSource": "fallback",
            "hasCoverInput": has_cover_input,
        },
        hasCover=HAS_COVER_YES,
    )


def cover_extract_node(
    state: CoverExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> CoverExtractOutput:
    """
    title: 报告封面抽取
    desc: 与报告编号抽取并列的封面抽取节点。**节点自行判定报告是否有封面**（工作流入参 hasCover 不再参与判断，仅作留痕）：取报告首页开头片段（约3000字）调用大模型判断是否为检测报告封面，判定有封面则输出 hasCover=是 并抽取封面上的报告编号/工程名称/委托单位/样品信息/检测类别/签发日期/检测单位等字段；判定无封面则输出 hasCover=否。判定结果覆写全局状态 hasCover，供下游 LIMS 封面取数、文档分片、格式审核判定是否处理封面。文本缺失/模型异常/非法JSON 时按「有封面」保守处理，不阻断主流程。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 工作流入参 hasCover 仅留痕，不参与判定（是否有封面由本节点依据首页文本自行判定）
    has_cover_input: str = _safe_str(state.hasCover).strip()

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not isinstance(report_text, str):
        report_text = ""
    head_text: str = report_text[:_COVER_TEXT_LIMIT] if report_text else ""

    if not head_text.strip():
        logger.warning("报告文本为空，无法判定封面，按有封面保守处理")
        return _fallback_output("未获取到报告文本，无法判定是否有封面，按有封面保守处理", "skipped", has_cover_input)

    try:
        raw: Any = call_review_llm(
            ctx,
            config,
            # 提示词不再接收 hasCover：封面判定完全由模型依据首页文本自行完成
            {"reportText": head_text},
        )
        if not isinstance(raw, dict) or raw.get("raw"):
            logger.warning(f"封面抽取未返回有效JSON: {str(raw)[:200]}")
            return _fallback_output("封面抽取未返回有效JSON，按有封面保守处理", "error", has_cover_input)

        cover = _build_cover_data(raw)
        field_count = _count_fields(cover)
        is_cover: bool = bool(cover.get("isCover"))
        cover_message: str = _safe_str(cover.get("coverMessage")).strip()
        # 模型自述「不确定」：按有封面保守处理，避免把真实封面漏掉
        uncertain: bool = (not is_cover) and cover_message.startswith(_UNCERTAIN_PREFIX)
        if uncertain:
            is_cover = True
            cover["isCover"] = True

        has_cover: str = HAS_COVER_YES if is_cover else HAS_COVER_NO
        if uncertain:
            status_text: str = "ok"
            message: str = f"模型判定不确定（{cover_message}），按有封面保守处理"
            source: str = "model_uncertain"
        elif is_cover:
            status_text = "ok"
            message = "封面抽取完成（节点自行判定为有封面）"
            source = "model"
        else:
            status_text = "no_cover"
            message = f"首页未识别到检测报告封面特征（节点自行判定为无封面）：{cover_message}"
            source = "model"

        status: Dict[str, Any] = {
            "status": status_text,
            "message": message,
            "fieldCount": field_count,
            "hasCover": has_cover,
            "hasCoverSource": source,
            "hasCoverInput": has_cover_input,
        }
        logger.info(
            f"封面判定完成: hasCover={has_cover}, isCover={is_cover}, 字段数={field_count}, "
            f"入参留痕={has_cover_input or '空'}"
        )
        return CoverExtractOutput(coverData=cover, coverStatus=status, hasCover=has_cover)
    except Exception as e:
        logger.warning(f"封面抽取异常（不阻断后续审核，按有封面保守处理）: {e}")
        return _fallback_output(f"封面抽取异常，按有封面保守处理: {e}", "error", has_cover_input)
