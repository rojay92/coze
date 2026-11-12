"""报告封面抽取节点：仅基于报告首页片段判断是否为封面并抽取封面字段，独立于基础信息抽取与编号抽取并行执行。"""
import logging
from typing import Any, Dict

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverExtractInput, CoverExtractOutput
from graphs.nodes._cover_flag import COVER_ON_VALUES, cover_enabled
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

# 入参 hasCover 视为“需要抽封面”的取值（仅 true 系取值才执行抽取）
# 口径统一由 _cover_flag 提供，避免同一开关在不同节点出现多种判定
_COVER_ON_VALUES: tuple = COVER_ON_VALUES


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def _to_bool(v: Any) -> bool:
    """将模型返回的 isCover 归一化为布尔值"""
    if isinstance(v, bool):
        return v
    s = _safe_str(v).strip().lower()
    return s in ("true", "是", "1", "yes", "y")


def _cover_enabled(has_cover: Any) -> bool:
    """判断入参 hasCover 是否为 true（等于 true 才执行封面抽取）；口径统一由 _cover_flag.cover_enabled 提供"""
    return cover_enabled(has_cover)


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


def cover_extract_node(
    state: CoverExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> CoverExtractOutput:
    """
    title: 报告封面抽取
    desc: 与报告编号抽取并列的封面抽取节点。**仅当入参 hasCover 等于 true 时执行封面抽取**；hasCover=false（或其他非 true 取值）直接跳过、不调用大模型。执行时取报告首页开头片段（约3000字）调用大模型判断是否为检测报告封面，并抽取封面上的报告编号/工程名称/委托单位/样品信息/检测类别/签发日期/检测单位等字段。抽取失败或无封面时不阻断主流程，仅返回状态标记。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 仅当入参 hasCover 等于 true 时才执行封面抽取；false 或其他非 true 取值一律跳过
    if not _cover_enabled(state.hasCover):
        raw_flag: str = _safe_str(state.hasCover).strip()
        reason: str = (
            "工作流入参 hasCover=false，跳过封面抽取"
            if raw_flag.lower() in ("false", "否", "无", "no", "0", "n")
            else f"工作流入参 hasCover={raw_flag or '空'}，非 true，跳过封面抽取"
        )
        return CoverExtractOutput(
            coverData={"isCover": False, "coverMessage": reason},
            coverStatus={"status": "no_cover", "message": reason, "fieldCount": 0},
        )

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    head_text: str = report_text[:_COVER_TEXT_LIMIT] if report_text else ""

    if not head_text.strip():
        logger.warning("报告文本为空，跳过封面抽取")
        return CoverExtractOutput(
            coverData={"isCover": False, "coverMessage": "未获取到报告文本"},
            coverStatus={"status": "skipped", "message": "报告文本为空，跳过封面抽取", "fieldCount": 0},
        )

    cover_flag: str = _safe_str(state.hasCover).strip()
    try:
        raw: Any = call_review_llm(
            ctx,
            config,
            # 提示词模板变量名为 hasCover（与系统提示词口径一致）；isCover 为历史别名，保留兼容
            {"reportText": head_text, "hasCover": cover_flag, "isCover": cover_flag},
        )
        if not isinstance(raw, dict) or raw.get("raw"):
            logger.warning(f"封面抽取未返回有效JSON: {str(raw)[:200]}")
            return CoverExtractOutput(
                coverData={"isCover": False, "coverMessage": "封面抽取未返回有效JSON"},
                coverStatus={"status": "error", "message": "封面抽取未返回有效JSON", "fieldCount": 0},
            )

        cover = _build_cover_data(raw)
        field_count = _count_fields(cover)
        status: Dict[str, Any] = {
            "status": "ok" if cover.get("isCover") else "no_cover",
            "message": "封面抽取完成" if cover.get("isCover") else "首页未识别到检测报告封面特征",
            "fieldCount": field_count,
        }
        logger.info(f"封面抽取完成: isCover={cover.get('isCover')}, 字段数={field_count}")
        return CoverExtractOutput(coverData=cover, coverStatus=status)
    except Exception as e:
        logger.warning(f"封面抽取异常（不阻断后续审核）: {e}")
        return CoverExtractOutput(
            coverData={"isCover": False, "coverMessage": f"封面抽取异常: {e}"},
            coverStatus={"status": "error", "message": str(e), "fieldCount": 0},
        )
