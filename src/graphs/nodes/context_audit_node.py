"""审核节点：上下文一致性审核（大模型实现，核查报告抽取的关键数据在全文重复出现时是否一致）"""
import json
import logging
import re
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import ContextAuditInput, ContextAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._doc_text_cache import read_doc_text, read_doc_texts
from graphs.nodes._audit_utils import build_result, clip_for_llm
from graphs.nodes._anchor_helper import value_occurrence_excerpt
from graphs.nodes._issue_merge_helper import merge_language_items
from graphs.nodes._row_binding_guard import drop_cross_row_binding_items
from graphs.nodes._table_row_helper import normalize_pages_to_printed, printed_page_map
from graphs.nodes._audit_item_schema import read_items, to_payload
from graphs.nodes.format_audit_node import (
    _downgrade_table_layout_items,
    _drop_page_rule_items,
    _adjudicate_sequence_gap_items,
)

logger = logging.getLogger(__name__)

# rptContextAudit 对外展示名（画布/汇总按 label 展示）
CONTEXT_AUDIT_LABEL = "报告上下文一致性审核"

# 问题类型枚举（与提示词约定一致）
TYPE_ENUM: Tuple[str, ...] = (
    "字段不一致",
    "编号不一致",
    "名称不一致",
    "数值不一致",
    "日期不一致",
    "待确认",
    "其他",
)

_MATCH_FAIL_VALUES: Tuple[str, ...] = ("不通过", "未通过", "不符合", "不合格", "不一致", "否")
_MATCH_PASS_VALUES: Tuple[str, ...] = ("通过", "符合", "合格", "一致", "是")
_MATCH_PENDING_VALUES: Tuple[str, ...] = ("待确认", "无法判定", "无法确认")

# 未命中取值窗口时回退整篇截断的输入上限（字符）
FALLBACK_TEXT_LIMIT = 16000
# 不参与出现位置检索的键（证据表 / 派生结构 / 备注）
_OCCURRENCE_SKIP_KEYS: Tuple[str, ...] = ("evidence", "numberDetail", "remarks")


def _key_values_for_occurrence(report_data: Dict[str, Any]) -> List[str]:
    """收集抽取结果中的字段值，用于原文「出现位置」检索

    一致性审核关注的是「同一字段在不同位置的取值是否一致」，
    因此只需要已抽到的取值本身，不需要整篇正文。
    """
    values: List[str] = []
    for key, value in report_data.items():
        if key in _OCCURRENCE_SKIP_KEYS:
            continue
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, bool):
            continue
        elif isinstance(value, (int, float)):
            values.append(str(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    values.append(item)
                elif isinstance(item, dict):
                    for sub in item.values():
                        if isinstance(sub, str):
                            values.append(sub)
    return values


def _normalize_match(value: Any) -> str:
    """match 归一：不通过 / 通过 / 待确认"""
    text = str(value or "").strip()
    if not text:
        return "待确认"
    if text in _MATCH_FAIL_VALUES:
        return "不通过"
    if text in _MATCH_PENDING_VALUES:
        return "待确认"
    if text in _MATCH_PASS_VALUES:
        return "通过"
    if any(word in text for word in ("不通过", "未通过", "不符合", "不合格", "不一致")):
        return "不通过"
    if any(word in text for word in ("待确认", "无法")):
        return "待确认"
    if any(word in text for word in ("通过", "符合", "合格", "一致")):
        return "通过"
    return "待确认"


def _infer_type(field: str, summary: str) -> str:
    """模型未给出合法 type 时，按关键词推导问题类型"""
    text = f"{field}{summary}"
    if "编号" in text:
        return "编号不一致"
    if "日期" in text or "时间" in text:
        return "日期不一致"
    if any(word in text for word in ("单位", "名称", "人名", "姓名", "公司")):
        return "名称不一致"
    if any(word in text for word in ("等级", "数值", "强度", "抗渗", "尺寸", "数量", "规格")):
        return "数值不一致"
    return "字段不一致"


# ===================== 出口归并：2 类审核项 =====================
# 对外明细按「审核项」归并（画布/前端按此渲染，与报告文档内容格式审核同构）：
#   reviewContent = 2 类枚举之一；reviewValue = 该审核项下全部具体结果；
#   summary = 该审核项的结论说明（处数 + 处置要求）。
CONTEXT_KIND_ORDER: Tuple[str, str] = ("编号不一致", "字段不一致")
_CONTEXT_KIND_SET = set(CONTEXT_KIND_ORDER)


def _context_kind(item: Dict[str, Any]) -> str:
    """把一条问题归入 2 类审核项：编号类 → 编号不一致，其余 → 字段不一致"""
    type_name = str(item.get("type", "") or "").strip()
    if type_name in _CONTEXT_KIND_SET:
        return type_name
    if "编号" in type_name:
        return "编号不一致"
    field = str(item.get("field", "") or "").strip()
    if not type_name and "编号" in field:
        return "编号不一致"
    return "字段不一致"


def _build_context_payload(
    items: List[Dict[str, Any]], status: str, label: str
) -> Dict[str, Any]:
    """出口归并：固定输出多个审核项（不论是否命中），具体结果写入 reviewValue

    - reviewContent：CONTEXT_KIND_ORDER 中的审核项，未命中也占一行，index 从 1 连续；
    - reviewValue：命中 → 该审核项下全部具体结果（「字段：位置+两处取值」去重后「；」连接，不截断）；
      未命中 → 「未发现」；
    - subStatus：命中 → 不通过；该审核项存在待确认项（数据缺失无法比对）→ 待确认；否则通过；
    - summary：命中 → 「发现 N 处{审核项}，需修订后复核」；存在待确认 → 待确认说明；未命中 → 「未发现该类问题」；
    - status：任一不通过 → 不通过；否则任一待确认 → 待确认；否则通过。
    """
    buckets: Dict[str, List[str]] = {kind: [] for kind in CONTEXT_KIND_ORDER}
    pending_buckets: Dict[str, List[str]] = {kind: [] for kind in CONTEXT_KIND_ORDER}
    for item in items:
        if not isinstance(item, dict):
            continue
        kind: str = _context_kind(item)
        field = str(item.get("field", "") or "").strip()
        summary = str(item.get("summary", "") or "").strip()
        text = f"{field}：{summary}" if field and summary else (field or summary)
        if not text:
            continue
        grade: str = str(item.get("match", "") or item.get("status", "") or "").strip()
        if grade == "待确认":
            if text not in pending_buckets[kind]:
                pending_buckets[kind].append(text)
            continue
        if text not in buckets[kind]:
            buckets[kind].append(text)

    details: List[Dict[str, Any]] = []
    has_issue: bool = False
    has_pending: bool = False
    for index, kind in enumerate(CONTEXT_KIND_ORDER, start=1):
        values: List[str] = buckets[kind]
        pendings: List[str] = pending_buckets[kind]
        if values:
            has_issue = True
            details.append(
                {
                    "index": index,
                    "reviewContent": kind,
                    "reviewValue": "；".join(values),
                    "subStatus": "不通过",
                    "summary": f"发现 {len(values)} 处{kind}，需修订后复核",
                }
            )
            continue
        if pendings:
            has_pending = True
            details.append(
                {
                    "index": index,
                    "reviewContent": kind,
                    "reviewValue": "；".join(pendings),
                    "subStatus": "待确认",
                    "summary": f"{len(pendings)} 处{kind}因数据缺失无法比对，请人工确认",
                }
            )
            continue
        details.append(
            {
                "index": index,
                "reviewContent": kind,
                "reviewValue": "未发现",
                "subStatus": "通过",
                "summary": "未发现该类问题",
            }
        )
    if has_issue:
        final_status: str = "不通过"
    elif has_pending or status == "待确认":
        final_status = "待确认"
    else:
        final_status = "通过"
    return {
        "label": label,
        "status": final_status,
        "details": details,
    }


# ===================== 仪器设备「名称—编号」配对确定性核查 =====================
# 背景：reportData.equipment 是列表型字段，大模型容易整段忽略，
# 导致正文中「全站仪（5M，ZDJC-F2771）」这类"编号实际属于另一台仪器"的上下文不一致漏检。
# 因此用代码做确定性兜底，再与大模型结果合并。
_STANDARD_PREFIXES: Tuple[str, ...] = (
    "GB", "JGJ", "DBJ", "DB", "CECS", "CJJ", "JTG", "TB", "SL", "DL", "HG", "SH",
    "ISO", "ASTM", "EN", "BS", "JIS", "JB", "QB", "YB", "FZ", "QX", "HJ", "WS",
)
# 仪器编号样式：字母前缀 + 分隔符 + 数字，如 ZDJC-F2771 / ZDJC-2966
_CODE_TOKEN_RE = re.compile(r"[A-Za-z]{1,10}[A-Za-z0-9]*(?:[-—_－/][A-Za-z0-9]+)+")
# 名称后紧跟的括号内容，如 全站仪（5M，ZDJC-F2771）
_PAREN_TAIL_RE = re.compile(r"^\s*[（(]([^）)]{0,80})[）)]")
_NAME_KEYS: Tuple[str, ...] = ("name", "equipName", "equipmentName", "instrumentName", "仪器名称")
_NO_KEYS: Tuple[str, ...] = ("no", "number", "code", "equipNo", "instrumentNo", "编号")
# 括号内出现这些词说明不是仪器编号（如检定证书编号、有效期），不纳入配对核查
_NON_EQUIP_KEYWORDS: Tuple[str, ...] = (
    "证书", "检定", "校准", "有效期", "电话", "合同", "资质", "报告编号", "委托编号", "任务编号", "样品编号",
)


def _norm_code(code: Any) -> str:
    """编号归一：去分隔符与空白并转大写，用于配对比较"""
    return re.sub(r"[\s\-—_－/]", "", str(code or "")).upper()


def _code_head(token: str) -> str:
    match = re.match(r"[A-Za-z]+", token or "")
    return match.group(0).upper() if match else ""


def _is_equipment_code(token: str) -> bool:
    """判断 token 是否像仪器编号：排除标准编号（GB/JGJ…）与纯型号（5M）"""
    if not any(ch.isdigit() for ch in token):
        return False
    if _code_head(token) in _STANDARD_PREFIXES:
        return False
    digits = sum(1 for ch in token if ch.isdigit())
    letters = sum(1 for ch in token if ch.isalpha())
    return letters >= 2 and digits >= 2 and len(_norm_code(token)) >= 5


def _extract_codes(text: str) -> List[str]:
    """从文本片段中提取仪器编号（去重保序）"""
    codes: List[str] = []
    seen: set = set()
    for match in _CODE_TOKEN_RE.finditer(text or ""):
        token = match.group(0)
        if not _is_equipment_code(token):
            continue
        key = _norm_code(token)
        if key in seen:
            continue
        seen.add(key)
        codes.append(token)
    return codes


def _equipment_pairs(report_data: Dict[str, Any]) -> List[Tuple[str, str]]:
    """从 reportData.equipment 解析 (仪器名称, 仪器编号) 列表，兼容 list/dict 两种结构"""
    raw: Any = report_data.get("equipment")
    pairs: List[Tuple[str, str]] = []
    if isinstance(raw, dict):
        for name, number in raw.items():
            pairs.append((str(name).strip(), str(number).strip()))
        return pairs
    if not isinstance(raw, list):
        return pairs

    for item in raw:
        if not isinstance(item, dict):
            continue
        name = ""
        for key in _NAME_KEYS:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                name = value.strip()
                break
        number = ""
        for key in _NO_KEYS:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                number = value.strip()
                break
        if name:
            pairs.append((name, number))
    return pairs


def _snippet(text: str, start: int, end: int) -> str:
    """截取用于 summary 定位的原文片段"""
    raw = text[start:end].replace("\n", " ").strip()
    return raw[:60]


def _check_equipment_consistency(report_text: str, report_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """仪器设备名称与编号配对一致性核查（确定性规则，不依赖大模型）

    核查两类问题：
    1. 正文中「仪器名称（规格，编号）」括号内的编号与该名称在 reportData 中的编号不一致；
    2. 表格/行内同一行只出现一台仪器名称，但该行编号属于另一台仪器。
    """
    pairs = _equipment_pairs(report_data)
    if not pairs or not report_text.strip():
        return []

    code_owner: Dict[str, str] = {}
    name_to_no: Dict[str, str] = {}
    for name, number in pairs:
        name_to_no.setdefault(_norm_code_name(name), number)
        if number:
            code_owner.setdefault(_norm_code(number), name)

    findings: List[Dict[str, Any]] = []
    seen_keys: set = set()

    def _append(name: str, expected: str, wrong_code: str, owner: str, snippet: str, match: str = "不通过") -> None:
        dedup_key = f"{_norm_code_name(name)}|{_norm_code(wrong_code)}"
        if dedup_key in seen_keys:
            return
        seen_keys.add(dedup_key)
        if owner and _norm_code_name(owner) != _norm_code_name(name):
            detail = (
                f"正文「{snippet}」处将编号 {wrong_code} 标注给「{name}」，"
                f"而报告结构化数据中该编号登记为「{owner}」的编号"
            )
        else:
            detail = f"正文「{snippet}」处的编号 {wrong_code} 与「{name}」的编号不一致"
        if expected:
            detail = f"{detail}；「{name}」的编号应为 {expected}"
        findings.append({
            "aNo": len(findings) + 1,
            "field": f"仪器设备-{name}",
            "match": match,
            "type": "编号不一致",
            "summary": detail,
        })

    # 规则 1：名称后紧跟括号，括号内含仪器编号
    # 仅在高置信场景判定不通过：编号实际属于另一台仪器，或括号内明确标注为「编号」且与登记编号冲突
    for name, number in pairs:
        expected_code = _norm_code(number)
        for match in re.finditer(re.escape(name), report_text):
            tail = report_text[match.end(): match.end() + 80]
            paren = _PAREN_TAIL_RE.match(tail)
            if not paren:
                continue
            paren_text = paren.group(1)
            codes = _extract_codes(paren_text)
            if not codes:
                continue
            hit_end = match.end() + len(paren.group(0))
            snippet = _snippet(report_text, match.start(), hit_end)
            for code in codes:
                key = _norm_code(code)
                if expected_code and key == expected_code:
                    break
                owner = code_owner.get(key, "")
                if owner and _norm_code_name(owner) != _norm_code_name(name):
                    _append(name, number, code, owner, snippet)
                    break
                if expected_code and "编号" in paren_text and not any(
                    word in paren_text for word in _NON_EQUIP_KEYWORDS
                ):
                    _append(name, number, code, "", snippet)
                    break

    # 规则 2：行内只出现一台仪器名称，但该行编号属于另一台仪器
    known_names = [name for name, _ in pairs if name]
    for line in report_text.splitlines():
        stripped = line.strip()
        if not stripped or len(stripped) > 300:
            continue
        line_names = [name for name in known_names if name in stripped]
        if len(line_names) != 1:
            continue
        name = line_names[0]
        number = name_to_no.get(_norm_code_name(name), "")
        expected_code = _norm_code(number)
        if not expected_code:
            continue
        codes = _extract_codes(stripped)
        if not codes:
            continue
        if expected_code in [_norm_code(code) for code in codes]:
            continue
        for code in codes:
            key = _norm_code(code)
            owner = code_owner.get(key, "")
            if owner and _norm_code_name(owner) != _norm_code_name(name):
                _append(name, number, code, owner, stripped[:60])
                break

    return findings


def _norm_code_name(name: str) -> str:
    """仪器名称归一：去空白与括号补充说明，便于配对比较"""
    text = re.sub(r"[\s　]+", "", str(name or ""))
    text = re.sub(r"[（(].*?[)）]", "", text)
    return text


def _merge_items(
    code_items: List[Dict[str, Any]], llm_items: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """合并代码核查项与大模型审核项：代码结论优先，避免同一问题重复上报"""
    merged: List[Dict[str, Any]] = list(code_items)
    flagged_names: List[str] = []
    for item in code_items:
        field = str(item.get("field", ""))
        flagged_names.append(_norm_code_name(field.replace("仪器设备-", "")))

    for item in llm_items:
        field = str(item.get("field", ""))
        hit = any(name and name in _norm_code_name(field) for name in flagged_names)
        if hit:
            continue
        merged.append(item)

    # 错别字等语言类问题按「类」聚合为一条（details 保留逐处明细）
    merged = merge_language_items(merged)
    for idx, item in enumerate(merged, start=1):
        item["aNo"] = idx
    return merged


def _parse_items(result: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """解析模型输出为内部审核明细（aNo/field/type/match/summary）+ 扁平化问题清单。
    优先读取 details（新结构），兼容历史 non_compliant_items 与旧版 issues。"""
    items: List[Dict[str, Any]] = []
    flat: List[str] = []
    # 兼容新结构 details[index/reviewContent/reviewValue/subStatus] 与历史 non_compliant_items，
    # 以及个别模型返回的旧版 issues 清单
    raw_items = read_items(result)
    if not raw_items:
        raw_items = read_items({"details": result.get("issues")})

    for idx, raw in enumerate(raw_items, start=1):
        match = _normalize_match(raw.get("match"))
        if match == "通过":
            continue
        field = str(raw.get("field", "") or "").strip()
        if not field:
            field = "未命名字段"
        summary = str(raw.get("summary", "") or "").strip()
        if not summary:
            summary = f"{field}在报告全文各处取值不一致"
        type_name = str(raw.get("type", "") or "").strip()
        if type_name not in TYPE_ENUM:
            type_name = _infer_type(field, summary)
        items.append({
            "aNo": idx,
            "field": field,
            "match": match,
            "type": type_name,
            "summary": summary,
        })
        flat.append(f"{field}：{summary}")
    return items, flat


def context_audit_node(
    state: ContextAuditInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> ContextAuditOutput:
    """
    title: 报告上下文一致性审核
    desc: 核查报告中抽取的关键数据（编号/单位/名称/日期/数值等）在全文重复出现时取值是否保持一致，输出 rptContextAudit（JSON 字符串：{"label":"报告上下文一致性审核","status":"通过/不通过/待确认","details":[{"index":序号,"reviewContent":审核内容,"reviewValue":审核内容的值,"subStatus":"通过/不通过/待确认","summary":说明}]}；数据缺失无法比对、大模型未参与、分片未全部扫描成功等情形一律判待确认；整体结论按 不通过>待确认>通过 取最差）
    integrations: 大语言模型
    """
    ctx = runtime.context

    report_text: str = read_doc_text(state.reportText)
    report_data = state.reportData if isinstance(state.reportData, dict) else {}

    # 报告全文为空：无法审核 → 判待确认（不静默判通过）
    if not report_text.strip():
        payload = _build_context_payload([], "待确认", CONTEXT_AUDIT_LABEL)
        logger.info("上下文一致性审核跳过: 报告全文为空")
        return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

    # 无抽取到的关键数据：无可审核对象，判待确认（不静默判通过）
    if not report_data:
        payload = _build_context_payload([], "待确认", CONTEXT_AUDIT_LABEL)
        logger.info("上下文一致性审核跳过: 未抽取到关键数据")
        return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))

    # 先做仪器设备「名称—编号」配对的确定性核查（大模型对列表型字段易漏检，代码兜底）
    code_items = _check_equipment_consistency(report_text, report_data)

    llm_error = ""
    # ---- 分片模式：全文已由 chunk_scan 分片扫描过一遍，这里直接复用一致性类结论 ----
    scan_coverage: Dict[str, Any] = state.scanCoverage if isinstance(state.scanCoverage, dict) else {}
    scanned_chunks = int(scan_coverage.get("scanned_chunks", 0) or 0)
    chunk_items: List[Dict[str, Any]] = []
    if scanned_chunks > 0:
        chunk_items = [
            item
            for item in (state.chunkIssues if isinstance(state.chunkIssues, list) else [])
            if isinstance(item, dict) and str(item.get("scope", "") or "") == "context"
        ]
        result: Dict[str, Any] = {}
        logger.info(
            "上下文一致性审核（分片模式）: 覆盖率 %d 片 / 共 %s 片, 分片一致性项=%d",
            scanned_chunks,
            scan_coverage.get("total_chunks", ""),
            len(chunk_items),
        )
    else:
        try:
            # 输入瘦身：一致性审核只需「已抽取取值的全部出现位置 + 上下文窗口」，
            # 不再把整篇正文送模型（整篇可达数万字，是单次调用最贵的部分）
            occurrence_text: str = value_occurrence_excerpt(
                report_text,
                _key_values_for_occurrence(report_data),
            )
            audit_text: str = ""
            if occurrence_text.strip():
                audit_text = occurrence_text
                logger.info(
                    "上下文一致性审核输入瘦身：原文 %d 字符 → 取值窗口 %d 字符（压缩 %.1f%%）",
                    len(report_text),
                    len(audit_text),
                    (1 - len(audit_text) / max(1, len(report_text))) * 100,
                )
            else:
                audit_text = clip_for_llm(report_text, limit=FALLBACK_TEXT_LIMIT, title="报告全文")
                logger.info(
                    "上下文一致性审核未命中取值窗口，回退整篇截断：原文 %d 字符 → 输入 %d 字符",
                    len(report_text),
                    len(audit_text),
                )
            # 表格行记录（一行一条、带列名）作为行归属依据，优先于文本层行拼接；
            # 模型据此可判定「两个取值是否属于同一行」，从机制上避免跨行误配
            table_rows: str = str(getattr(state, "reportTableRows", "") or "").strip()
            if table_rows:
                audit_text = f"{audit_text}\n\n【表格行记录（按行列坐标还原，判定字段归属以本块为准）】\n{table_rows}\n"
                logger.info("上下文一致性审核附加表格行记录 %d 字符", len(table_rows))
            result = call_review_llm(
                ctx,
                config,
                {"reportText": audit_text, "reportData": report_data},
            )
        except Exception as exc:
            logger.exception("上下文一致性审核调用大模型失败")
            llm_error = f"{type(exc).__name__}: {exc}"
            result = {}

    llm_items, flat_issues = _parse_items(result)
    items = _merge_items(code_items, list(chunk_items) + list(llm_items))
    # 表格页文本层按视觉行拼接：错位/序号/页码空格类结论降级待确认，重复页类（页码规则职责）剔除
    quality = state.extractionQuality if isinstance(state.extractionQuality, dict) else {}
    items = _adjudicate_sequence_gap_items(items, quality, report_text)
    items = _downgrade_table_layout_items(items, quality, report_text, drop=True)
    items = _drop_page_rule_items(items, quality)
    # 跨行错配守卫：表格相邻行/单元格的值（如「细度 ≥5.0」与「安定性 ≤5.0」）被模型当成
    # 同一字段两处取值时，按「数值相同、仅比较符不同即非取值不一致」剔除，避免跨行误报
    items = drop_cross_row_binding_items(items, report_text)
    # 页码口径统一：条目里的「第N页」是 PDF 物理全局页，这里按分册页偏移换算成报告印刷页码，
    # 与页脚印刷页、格式审核共用同一口径，避免「页脚第2页、条目第4页」的自相矛盾
    page_map = printed_page_map(state.reportPartsStatus if isinstance(state.reportPartsStatus, dict) else {})
    if page_map:
        for item in items:
            for key in ("field", "summary"):
                if isinstance(item.get(key), str):
                    item[key] = normalize_pages_to_printed(str(item[key]), page_map)
        logger.info("上下文一致性审核条目页码已按印刷页口径归一（映射 %d 页）", len(page_map))

    fail_count = sum(1 for item in items if item.get("match") == "不通过")
    pending_count = sum(1 for item in items if item.get("match") == "待确认")

    if fail_count > 0:
        status = "不通过"
    elif pending_count > 0:
        status = "待确认"
    else:
        status = "通过"

    # 大模型未参与时不得判定通过（否则会静默丢失全部语言类审核项），降级为待确认
    if llm_error and status == "通过":
        status = "待确认"

    # 分片模式存在未成功扫描的分片时同样不得判定通过
    if scanned_chunks > 0 and int(scan_coverage.get("failed_chunks", 0) or 0) > 0 and status == "通过":
        status = "待确认"
        payload_failed_note = True
    else:
        payload_failed_note = False

    # 对外结构：label + status(通过/不通过/待确认) + details
    # 明细按 2 类审核项归并：reviewContent=审核项、reviewValue=该类全部具体结果、summary=结论说明
    payload: Dict[str, Any] = _build_context_payload(items, status, CONTEXT_AUDIT_LABEL)
    if payload_failed_note:
        payload["partial_scan"] = True
        payload["error"] = "部分分片未成功扫描，一致性结论可能不完整"
    if llm_error:
        payload["error"] = f"大模型调用失败，仅完成确定性核查：{llm_error}"
        payload["llm_failed"] = True
    logger.info(
        "上下文一致性审核完成: status=%s, 不一致项=%d, 待确认项=%d, 其中仪器配对代码核查项=%d",
        status,
        fail_count,
        pending_count,
        len(code_items),
    )
    return ContextAuditOutput(rptContextAudit=json.dumps(payload, ensure_ascii=False))
