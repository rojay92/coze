"""报告封面抽取节点：按页证据择优送模，自行判定是否含封面并抽取封面字段

与报告编号抽取 / 报告基础数据抽取并列执行。判定链路（相比「首 3000 字一次盲判」更稳）：
1. `_cover_detect_helper` 按「【第N页】」切页，仅扫描文首若干页，逐页给出正/负向证据与分值；
2. 取分值最高的页作为首选片段送模（目录页/声明页/正文数据表会被负向证据压低）；
3. 模型结论与规则结论互校：模型说有、规则明确说无（或字段全空）→ 换次优候选页二次复核；
   模型说无、规则明确说有（标题独立成行等）→ 同样二次复核（复核只用于把漏掉的封面找回来）；
4. **判定与抽取互斥**：最终判定为封面才抽取字段；判定为非封面（含不确定、复核仍非封面、
   无可判定文本）→ `coverData` 为空字典、`hasCover=否`，不抽取任何字段（含报告编号），
   下游 LIMS 取数与封面审核随之跳过。
"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverExtractInput, CoverExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._cover_detect_helper import (
    MAX_CANDIDATES,
    PAGE_TEXT_LIMIT,
    TEST_UNIT_LABELS,
    decide_verdict,
    detect_single_page_body,
    extract_head_fields,
    has_labeled_value,
    pick_candidates,
    rule_verdict,
    strip_watermarks,
)

logger = logging.getLogger(__name__)

# 无页标记时的兜底片段长度
_COVER_TEXT_LIMIT: int = PAGE_TEXT_LIMIT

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
    "detectionDate",
    "archivesName",
    "contentName",
    "issueDate",
    "testUnit",
    "testCategory",
)

# 封面判定结果对外口径：覆写全局状态 hasCover，下游（LIMS 封面取数/文档分片/格式审核）
# 统一通过 _cover_flag.cover_enabled 识别这两个取值
HAS_COVER_YES: str = "是"
HAS_COVER_NO: str = "否"

# 模型表达「不确定」时的 coverMessage 前缀（提示词约定）：触发候选页复核，
# 复核仍无法确认为封面则按「无封面」处理（不抽取字段）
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
    """将模型输出归一化为封面数据：判定为非封面时返回空字典（不抽取任何字段）

    判定与抽取互斥：只有模型明确判定为封面才抽取字段；非封面/不确定一律返回 {}，
    避免正文页/目录页上的「报告编号」等字段被当成封面数据带到下游审核。
    """
    source = _pick_cover_source(result)
    is_cover = _to_bool(result.get("isCover", source.get("isCover")))
    if not is_cover:
        return {}

    cover: Dict[str, Any] = {"isCover": True}
    message = _safe_str(result.get("coverMessage") or source.get("coverMessage")).strip()
    if message:
        cover["coverMessage"] = message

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


def _merge_cover(primary: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    """合并两次抽取结果：已有非空字段优先，缺失字段由复核结果补齐"""
    merged: Dict[str, Any] = dict(primary)
    for key in _COVER_FIELDS:
        if _safe_str(merged.get(key)).strip():
            continue
        value = _safe_str(extra.get(key)).strip()
        if value:
            merged[key] = value
    merged["isCover"] = True
    return merged


def _fallback_output(reason: str, status: str) -> CoverExtractOutput:
    """无法判定（文本缺失/模型异常/非法JSON）时按「无封面」处理：不抽取字段、不触发 LIMS 与封面审核"""
    return CoverExtractOutput(
        coverData={},
        coverStatus={
            "status": status,
            "message": reason,
            "fieldCount": 0,
            "hasCover": HAS_COVER_NO,
            "hasCoverSource": "fallback",
        },
        hasCover=HAS_COVER_NO,
    )


def _fill_head_fields(cover: Dict[str, Any], text: str) -> Dict[str, str]:
    """用文首标题块规则回填模型漏抽的封面字段

    只在「确认有封面」时调用，且只补模型没给出的键——避免出现「判有封面但字段全空」，
    使下游封面审核拿到可比对的值，而不是整表无法比对。
    """
    head_fields: Dict[str, str] = extract_head_fields(text)
    filled: Dict[str, str] = {}
    for key, value in head_fields.items():
        if key not in _COVER_FIELDS:
            continue
        if _safe_str(cover.get(key)).strip():
            continue
        cover[key] = value
        filled[key] = value
    return filled


def _drop_unlabeled_test_unit(cover: Dict[str, Any], text: str) -> Dict[str, str]:
    """校验检测单位是否有原文标签支撑，无标签则丢弃并返回丢弃说明

    背景：封面底部常有机构落款、公章（「XX公司 检测报告专用章」）以及满页流转水印
    （`公司名-姓名(部门)`），模型会把这些机构名推断成「检测单位」，导致封面上根本没有
    「检测单位」栏的报告也产出该审核项、并因 LIMS 无值而整单落到「待确认」。

    口径：只有原文出现「检测单位/检测机构/检验单位/检验机构/试验单位」标签，且值与标签
    构成同行或相邻行的对应关系时，才保留 testUnit；否则丢弃（宁可缺失，不做推断）。
    """
    value: str = _safe_str(cover.get("testUnit")).strip()
    if not value:
        return {}
    clean_text, removed_noise = strip_watermarks(text)
    if has_labeled_value(clean_text, TEST_UNIT_LABELS, value):
        return {}
    cover.pop("testUnit", None)
    logger.info(
        "丢弃无标签的检测单位：value=%s（已剔除水印/重复行 %d 处，原文未出现检测单位类标签）",
        value,
        removed_noise,
    )
    return {
        "testUnit": (
            f"原文未出现「检测单位/检测机构」标签，已丢弃机构落款、公章、页眉页脚或水印中的机构名「{value}」"
        )
    }


def _evidence_of(scored: Dict[str, Any], verdict: str, reason: str) -> Dict[str, Any]:
    """把规则打分整理成可留痕的判定证据（便于回溯每一次封面判定的依据）"""
    return {
        "candidatePage": scored.get("page"),
        "ruleScore": scored.get("score"),
        "ruleVerdict": verdict,
        "positives": list(scored.get("positives") or []),
        "negatives": list(scored.get("negatives") or []),
        "reason": reason,
    }


def _recheck_once(
    ctx: Context, config: RunnableConfig, candidate: Dict[str, Any]
) -> Dict[str, Any]:
    """用次优候选页做二次复核：失败不抛异常（复核只是增强，不阻断主流程）"""
    page_text = _safe_str(candidate.get("text")).strip()
    if not page_text:
        return {}
    try:
        raw: Any = call_review_llm(ctx, config, {"reportText": page_text})
    except Exception as e:  # 复核失败沿用首次结论
        logger.warning(f"封面判定复核调用失败，沿用首次结论: {e}")
        return {}
    if not isinstance(raw, dict) or raw.get("raw"):
        logger.warning(f"封面判定复核未返回有效JSON: {_safe_str(raw)[:200]}")
        return {}
    return raw


def _apply_recheck(
    ctx: Context,
    config: RunnableConfig,
    candidates: List[Dict[str, Any]],
    first_cover: Dict[str, Any],
    first_is_cover: bool,
) -> Dict[str, Any]:
    """执行二次复核并给出最终结论

    口径：复核只用于**把漏掉的封面找回来**，不再用于「把没有封面说成有封面」。
    - 复核页判定为封面 → 按有封面处理，字段合并；
    - 首次已判定为封面（模型明确说"是"）→ 保留有封面结论；
    - 复核仍非封面、且首次也不是封面（含规则证据指向封面的情况）→ 按无封面处理，不抽取字段。
    """
    second: Dict[str, Any] = candidates[1] if len(candidates) > 1 else {}
    second_raw: Dict[str, Any] = _recheck_once(ctx, config, second) if second else {}
    second_cover: Dict[str, Any] = _build_cover_data(second_raw) if second_raw else {}
    second_is_cover: bool = bool(second_cover.get("isCover"))
    second_fields: int = _count_fields(second_cover)
    info: Dict[str, Any] = {
        "page": second.get("page"),
        "isCover": second_is_cover,
        "fieldCount": second_fields,
    }

    if second_is_cover:
        merged: Dict[str, Any] = _merge_cover(first_cover, second_cover)
        return {
            "isCover": True,
            "cover": merged,
            "fieldCount": _count_fields(merged),
            "source": "model_recheck",
            "message": "复核候选页判定为封面，按有封面处理",
            "recheck": info,
        }
    if first_is_cover:
        return {
            "isCover": True,
            "cover": dict(first_cover),
            "fieldCount": _count_fields(first_cover),
            "source": "model_recheck",
            "message": "复核未复现封面特征，保留首次判定为有封面（字段以首次页为准）",
            "recheck": info,
        }
    return {
        "isCover": False,
        "cover": {},
        "fieldCount": 0,
        "source": "model_recheck",
        "message": "模型两次均判无封面，按无封面处理（不抽取字段）",
        "recheck": info,
    }


def cover_extract_node(
    state: CoverExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> CoverExtractOutput:
    """
    title: 报告封面抽取
    desc: 与报告编号抽取并列的封面抽取节点。**节点自行判定报告是否有封面，判定通过后才抽取**（开始节点已无 hasCover 入参）：先按「【第N页】」把报告切成页，仅在文首若干页逐页做规则打分（正向：报告标题独立成行/报告编号/机构资质/工程与委托单位/样品信息/签署信息/检测类别；反向：目录页引导线/声明注意事项/正文数据表/正文页码标注），取分值最高的页送大模型判定并抽取封面字段；模型结论与规则结论冲突（模型说有但规则指向正文页、模型说无但规则指向封面）时换次优候选页二次复核。**单页报告（整份文档只有 1 页且该页含数据表/正文页码/结论句式等正文证据）判为无独立封面页，不调用大模型、不抽取字段**。**判定为非封面（含不确定、复核仍非封面、文本缺失、模型异常）时，coverData 为空字典且 hasCover=否，不抽取任何字段（含报告编号）**，下游 LIMS 封面取数与封面审核随之跳过；判定为封面时 hasCover=是并抽取封面字段。判定结果覆写全局状态 hasCover，供下游 LIMS 封面取数、文档分片、格式审核判定是否处理封面。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )
    if not isinstance(report_text, str):
        report_text = ""

    if not report_text.strip():
        logger.warning("报告文本为空，无法判定封面，按无封面处理")
        return _fallback_output("未获取到报告文本，无法判定是否有封面，按无封面处理", "skipped")

    # 逐页打分择优：目录页/声明页/正文数据表会被负向证据压低，封面页被正向证据顶上来
    picked: Dict[str, Any] = pick_candidates(report_text, MAX_CANDIDATES)
    candidates: List[Dict[str, Any]] = list(picked.get("candidates") or [])
    if not candidates:
        logger.warning("报告未能切出可判定页片段，按无封面处理")
        return _fallback_output("未获取到可判定页片段，无法判定是否有封面，按无封面处理", "skipped")

    primary: Dict[str, Any] = candidates[0]
    head_text: str = _safe_str(primary.get("text")).strip() or report_text[:_COVER_TEXT_LIMIT]

    # 单页即整份报告：不存在独立封面页，直接判无封面（不调用大模型）
    # 背景：单页 PDF 也会带【第1页】标记，若按封面送模，模型只能看到报告标题/编号/工程名称，
    # 必然判成封面，导致 LIMS 封面取数 + 封面审核空转并产出假的「不一致」。
    single_page_reason: str = detect_single_page_body(picked)
    if single_page_reason:
        verdict_single: str = rule_verdict(primary)
        logger.info(
            "封面判定完成: hasCover=%s, 字段数=0, 首选页=%s, 规则分=%s, 规则结论=%s, 来源=single_page_guard, 原因=%s",
            HAS_COVER_NO,
            primary.get("page"),
            primary.get("score"),
            verdict_single,
            single_page_reason,
        )
        return CoverExtractOutput(
            coverData={},
            coverStatus={
                "status": "no_cover",
                "message": single_page_reason,
                "fieldCount": 0,
                "hasCover": HAS_COVER_NO,
                "hasCoverSource": "single_page_guard",
                "judge": _evidence_of(primary, verdict_single, single_page_reason),
                "pageCount": picked.get("pageCount"),
                "candidatePages": [item.get("page") for item in candidates],
                "recheckUsed": False,
            },
            hasCover=HAS_COVER_NO,
        )

    try:
        # 提示词不再接收 hasCover：封面判定完全由模型依据片段文本自行完成
        raw: Any = call_review_llm(ctx, config, {"reportText": head_text})
        if not isinstance(raw, dict) or raw.get("raw"):
            logger.warning(f"封面抽取未返回有效JSON: {_safe_str(raw)[:200]}")
            return _fallback_output("封面抽取未返回有效JSON，按无封面处理", "error")

        cover: Dict[str, Any] = _build_cover_data(raw)
        field_count: int = _count_fields(cover)
        is_cover: bool = bool(cover.get("isCover"))
        # 非封面时 cover 为空字典，coverMessage 需直接从模型原始输出读取（用于「不确定」判定与留痕）
        raw_source: Dict[str, Any] = _pick_cover_source(raw)
        cover_message: str = _safe_str(
            raw.get("coverMessage") or raw_source.get("coverMessage")
        ).strip()
        verdict: str = rule_verdict(primary)
        rule_score: int = int(primary.get("score") or 0)
        evidence: Dict[str, Any] = _evidence_of(primary, verdict, "")
        message: str = ""
        source: str = "model"

        # 模型自述「不确定」：不直接判为封面；优先复核候选页，仍不确定则按无封面处理
        uncertain: bool = (not is_cover) and cover_message.startswith(_UNCERTAIN_PREFIX)
        if uncertain:
            evidence["reason"] = "模型自述不确定：优先复核候选页，仍无法确认则按无封面处理"
            if len(candidates) > 1:
                outcome: Dict[str, Any] = _apply_recheck(
                    ctx, config, candidates, cover, is_cover
                )
                is_cover = bool(outcome.get("isCover"))
                cover = dict(outcome.get("cover") or {}) if is_cover else {}
                field_count = int(outcome.get("fieldCount") or 0) if is_cover else 0
                source = _safe_str(outcome.get("source")) or "model_recheck"
                message = "模型判定不确定，已复核候选页：" + _safe_str(outcome.get("message"))
                evidence["recheck"] = outcome.get("recheck")
                evidence["recheckUsed"] = True
            else:
                is_cover = False
                cover = {}
                field_count = 0
                source = "model_uncertain"
                message = f"模型判定不确定（{cover_message}）且无候选页可复核，按无封面处理"
        else:
            decision: Dict[str, Any] = decide_verdict(
                is_cover, field_count, verdict, rule_score, len(candidates) > 1
            )
            evidence["reason"] = _safe_str(decision.get("reason"))
            action: str = _safe_str(decision.get("action"))
            if action == "recheck":
                outcome = _apply_recheck(ctx, config, candidates, cover, is_cover)
                is_cover = bool(outcome.get("isCover"))
                cover = dict(outcome.get("cover") or {}) if is_cover else {}
                field_count = int(outcome.get("fieldCount") or 0) if is_cover else 0
                source = _safe_str(outcome.get("source")) or "model_recheck"
                message = _safe_str(outcome.get("message"))
                evidence["recheck"] = outcome.get("recheck")
                evidence["recheckUsed"] = True
            else:
                # accept_yes / accept_no：结论来自模型本身，不再按规则证据翻转
                if not is_cover:
                    cover = {}
                    field_count = 0

        if is_cover:
            cover["isCover"] = True
            status_text: str = "ok"
            if not message:
                message = "封面抽取完成（节点自行判定为有封面）"
            # 首选页结论可用文首标题块回填；复核页结论不与首选页字段混拼
            if source == "model":
                filled: Dict[str, str] = _fill_head_fields(cover, head_text)
                if filled:
                    field_count = _count_fields(cover)
                    evidence["ruleFillFields"] = sorted(filled.keys())
            elif field_count == 0 and len(candidates) > 1:
                # 复核判为封面但模型未抽到字段：用复核页文本做一次规则回填，避免空转
                recheck_text: str = _safe_str(candidates[1].get("text")).strip()
                filled_recheck: Dict[str, str] = _fill_head_fields(cover, recheck_text)
                if filled_recheck:
                    field_count = _count_fields(cover)
                    evidence["ruleFillFields"] = sorted(filled_recheck.keys())

            # 检测单位必须「标签+值」成对出现：落款/公章/页眉页脚/水印里的机构名不算检测单位
            verify_text: str = head_text
            if len(candidates) > 1:
                verify_text = head_text + "\n" + _safe_str(candidates[1].get("text"))
            dropped: Dict[str, str] = _drop_unlabeled_test_unit(cover, verify_text)
            if dropped:
                evidence["droppedFields"] = dropped
                field_count = _count_fields(cover)
        else:
            # 判定与抽取互斥：非封面不保留任何字段，coverData 为空字典
            cover = {}
            field_count = 0
            status_text = "no_cover"
            if not message:
                message = f"节点判定为无封面，不抽取封面字段：{cover_message}"

        has_cover: str = HAS_COVER_YES if is_cover else HAS_COVER_NO
        status: Dict[str, Any] = {
            "status": status_text,
            "message": message,
            "fieldCount": field_count,
            "hasCover": has_cover,
            "hasCoverSource": source,
            "judge": evidence,
            "pageCount": picked.get("pageCount"),
            "candidatePages": [item.get("page") for item in candidates],
            "recheckUsed": bool(evidence.get("recheckUsed")),
        }
        logger.info(
            f"封面判定完成: hasCover={has_cover}, isCover={is_cover}, 字段数={field_count}, "
            f"首选页={primary.get('page')}, 规则分={rule_score}, 规则结论={verdict}, 来源={source}"
        )
        return CoverExtractOutput(coverData=cover, coverStatus=status, hasCover=has_cover)
    except Exception as e:
        logger.warning(f"封面抽取异常（不阻断后续审核，按无封面处理）: {e}")
        return _fallback_output(f"封面抽取异常，按无封面处理: {e}", "error")
