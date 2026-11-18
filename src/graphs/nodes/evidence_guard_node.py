"""审核结论证据复核节点（最小改动三件套的落地节点）

在四类审核分组全部完成后、汇总节点之前插入一道「证据复核」：
把「结论」与「依据」放回同一条链路上校验，剔除依据不成立的假阳性、
把机器不可判的结论降级转人工、用全文聚类替代基准值比对的页眉/编号判定。

不改变任何审核节点的既有实现，只对审核结果的条目做后置修正。
"""
import json
import logging
from typing import Any, Dict, List, Tuple

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import EvidenceGuardInput, EvidenceGuardOutput
from graphs.nodes._doc_text_cache import read_doc_text
from graphs.nodes._origin_texts import read_origin_texts
from graphs.nodes._result_guard import guard_result_audit_json
from graphs.nodes._audit_item_schema import keep_fail_only
from graphs.nodes._evidence_guard_helper import (
    CONSISTENT_FIELD_KEYS,
    build_clusters,
    guard_audit_json,
)
from graphs.nodes._file_item import build_grouped_result, is_grouped_payload

logger = logging.getLogger(__name__)

# 明细输出策略登记为「仅保留不通过项」的维度（防止前端 / checkpoint 被逐项通过明细撑爆）
# 其余维度一律走公共契约：details 允许全通过 / 全不通过 / 混合，不做过滤
# 注意：rptContextAudit（报告基础信息审核）按「审核项」全量输出，已不在此列
FAIL_ONLY_FIELDS: Tuple[str, ...] = ("rptDataAudit", "originContextAudit")

# 参与复核的审核结果来源：（状态字段名, 中文名）
SOURCES: Tuple[Tuple[str, str], ...] = (
    ("rptContentAudit", "文档内容格式审核"),
    ("originContextAudit", "原始记录内容审核"),
    ("rptContextAudit", "报告上下文一致性审核"),
    ("rptCoverAudit", "封面内容审核"),
    ("rptNoAudit", "报告编号编码审核"),
    ("originNoAudit", "原始记录编号编码审核"),
    ("rptDataAudit", "报告结果一致性审核"),
)

# 参与全文聚类复核（R5/R6）的「一致性类」维度白名单。
# 聚类复核解决的是「同一字段全文应一致、却被误报不一致」的假阳性，只属于一致性维度的工具；
# 报告编号/原始记录编号（rptNoAudit/originNoAudit）判的是编码规则（长度/位数/段位），
# 编号在全文/页眉必然只有一个取值，「唯一簇」不能反证结论不成立，因此默认不参与聚类
# （线上实例：报告编号长度不合规被聚类规则误驳回）。默认拒绝 + 显式白名单，新增维度不会被动继承。
CLUSTER_SOURCES: Tuple[str, ...] = (
    "rptContentAudit",
    "rptContextAudit",
    "rptCoverAudit",
    "originContextAudit",
    "rptDataAudit",
)

# 聚类字段上限（全文切页成本随字段数线性增长，限制在 4 个以内）
MAX_CLUSTER_FIELDS = 4


def _coding_file_status(details: Any) -> str:
    """原始记录编号审核契约：单份结论由明细推导，任一 subStatus 不通过 → 不通过"""
    if not isinstance(details, list):
        return "通过"
    for item in details:
        if isinstance(item, dict) and str(item.get("subStatus", "")).strip() == "不通过":
            return "不通过"
    return "通过"


def _apply_file_contract(
    field_name: str, item: Dict[str, Any], patched_data: Dict[str, Any]
) -> Dict[str, Any]:
    """按输出变量契约补齐/清理单份文件条目的结论字段

    全部按文件分组的变量对外契约都是 fileIndex/fileName/itemStatus/details（可选 reason），
    一律不含文件级 status：
    - originNoAudit：itemStatus 由复核后的 details 重算（任一 subStatus 不通过 → 不通过）；
    - 其余分组变量：用复核后的 status 推导 itemStatus，随后剔除 status，
      避免文件级 status 与 itemStatus 并存、且与「仅保留不通过明细」后的结论矛盾。
    """
    patched_data["fileIndex"] = int(item.get("fileIndex", 0) or 0)
    patched_data["fileName"] = str(item.get("fileName", "") or "")
    if field_name == "originNoAudit":
        patched_data.pop("status", None)
        patched_data.pop("reason", None)
        patched_data["itemStatus"] = _coding_file_status(patched_data.get("details"))
    else:
        reviewed_status: str = str(patched_data.pop("status", "") or "").strip()
        if not reviewed_status:
            reviewed_status = str(item.get("itemStatus", "") or "").strip()
        patched_data["itemStatus"] = reviewed_status
    return patched_data


def _load_payload(raw: Any) -> Dict[str, Any]:
    """把 JSON 字符串解析为 dict，失败返回空 dict"""
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _collect_cluster_fields(raw_list: List[Tuple[str, str, str]]) -> List[str]:
    """从审核条目中收集「应全文一致」的字段（页眉/页脚/编号类）

    只统计白名单维度（CLUSTER_SOURCES）：编码规则维度（报告编号/原始记录编号）的字段名
    虽含「编号」，但其结论是长度/段位类，不应进入聚类复核，也不应占用聚类字段配额。
    """
    fields: List[str] = []
    for field_name, _, raw in raw_list:
        if field_name not in CLUSTER_SOURCES:
            continue
        payload = _load_payload(raw)
        if not payload:
            continue
        for key in ("non_compliant_items", "details", "comparisons"):
            items = payload.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                field = str(item.get("reviewContent") or item.get("field") or "").strip()
                if not field or field in fields:
                    continue
                if any(marker in field for marker in CONSISTENT_FIELD_KEYS):
                    fields.append(field)
                if len(fields) >= MAX_CLUSTER_FIELDS:
                    return fields
    return fields


def _cover_has_diff(raw: str) -> bool:
    """封面审核结果是否含「不一致」条目

    封面审核为「全字段明细」契约：subStatus 取 一致/不一致/空字符串（LIMS 未取到该字段），
    无「不一致」时不进入通用复核，避免把空结论条目改写成通过/不通过。
    """
    text: str = str(raw or "").strip()
    if not text:
        return False
    try:
        payload: Any = json.loads(text)
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    details: Any = payload.get("details")
    if not isinstance(details, list):
        return False
    for item in details:
        if isinstance(item, dict) and str(item.get("subStatus", "") or "").strip() == "不一致":
            return True
    return False


def evidence_guard_node(
    state: EvidenceGuardInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> EvidenceGuardOutput:
    """
    title: 审核结论证据复核
    desc: 对四类审核产出的每一条结论做「结论—依据」一致性校验：①空 diff 熔断，把「错误值与正确值完全相同」的假阳性直接剔除；②结论方向校验，摘要写「与其他页一致/无格式错误」却判「不通过」的条目剔除；③能力边界改归类，手写签章、图片盖章、文本层不可读的结论降级为「待确认」并转人工复核；④错别字无配对证据的降级；⑤对页眉、页脚、报告编号等应全文一致的字段做全文聚类，只有唯一取值簇时直接判通过并剔除对应不一致结论，存在离群页时才保留并补齐聚类证据。复核动作与依据全部写入 guardReport 留痕，不改变原有审核节点逻辑。
    integrations: 无
    """
    ctx = runtime.context

    # 先取原值兜底：任一来源解析失败时原样透传，保证下游行为不变
    rpt_content = str(state.rptContentAudit or "")
    content = str(state.originContextAudit or "")
    rpt_contentt = str(state.rptContextAudit or "")
    rpt_cover = str(state.rptCoverAudit or "")
    rpt_no = str(state.rptNoAudit or "")
    no_audit = str(state.originNoAudit or "")
    rpt_data = str(state.rptDataAudit or "")

    raw_list: List[Tuple[str, str, str]] = [
        ("rptContentAudit", "文档内容格式审核", rpt_content),
        ("originContextAudit", "原始记录内容审核", content),
        ("rptContextAudit", "报告上下文一致性审核", rpt_contentt),
        ("rptCoverAudit", "封面内容审核", rpt_cover),
        ("rptNoAudit", "报告编号编码审核", rpt_no),
        ("originNoAudit", "原始记录编号编码审核", no_audit),
        ("rptDataAudit", "报告结果一致性审核", rpt_data),
    ]

    # 长文本在状态中只存 cache://doc/report/<digest> 引用，必须解引用后才是全文，
    # 否则占位符核验(R8)与全文聚类(R5)会因取不到页标记而静默失效
    report_text = read_doc_text(state.reportText)
    cluster_fields = _collect_cluster_fields(raw_list)
    # 页眉/页脚是「全文应一致」的典型模板字段，即使本轮无相关条目也做一次聚类，
    # 用于识别「整篇都一致、被误报为不一致」的情况（对应线上 aNo1/aNo4 两类假阳性）
    for default_field in ("页眉", "页脚"):
        if default_field not in cluster_fields and len(cluster_fields) < MAX_CLUSTER_FIELDS:
            cluster_fields.append(default_field)
    # 没有一致性类维度需要复核聚类时，直接跳过全文切页（编码规则维度不消费聚类）
    need_cluster: bool = any(field_name in CLUSTER_SOURCES for field_name, _, _ in raw_list)
    clusters: Dict[str, Dict[str, Any]] = (
        build_clusters(report_text, cluster_fields) if need_cluster else {}
    )

    actions: List[Dict[str, Any]] = []
    total_stats = {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
    guarded: Dict[str, str] = {}

    # 报告结果一致性审核的 details 只保留不通过项、结论只允许 通过/不通过，走专用复核器
    origin_texts: List[str] = [text for _, text in read_origin_texts(state.originTexts)]

    def _guard_payload(field_name: str, label: str, raw: str) -> Tuple[str, List[Dict[str, Any]], Dict[str, Any]]:
        """单份/分组两种形态统一复核：分组形态逐份复核后重组 fileItem

        维度级闸门：只有一致性类维度（CLUSTER_SOURCES）参与全文聚类复核，
        编码规则维度（报告编号/原始记录编号）不参与，避免「唯一簇」误驳回编码不合规结论。
        """
        use_cluster: bool = field_name in CLUSTER_SOURCES
        if field_name == "rptDataAudit":
            # 该输出变量已是「扁平 details」契约，无需按文件分组重排
            return guard_result_audit_json(raw, report_text, origin_texts)
        if field_name == "rptCoverAudit" and not _cover_has_diff(raw):
            # 封面无「不一致」条目（含 LIMS 空结论场景）：原样透传，不改写一致/空结论明细
            return raw, [], {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
        if not is_grouped_payload(raw):
            return guard_audit_json(raw, label, clusters, report_text, use_cluster=use_cluster)

        try:
            data: Dict[str, Any] = json.loads(raw)
        except (TypeError, ValueError):
            return raw, [], {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
        raw_items: Any = data.get("fileItem")
        if not isinstance(raw_items, list) or not raw_items:
            # 无文件明细（如无原始记录 / 规则缺失）：退化为整份复核，保留原 status/reason
            sub_payload_global: Dict[str, Any] = {
                key: value for key, value in data.items() if key != "fileItem"
            }
            sub_raw_global: str = json.dumps(sub_payload_global, ensure_ascii=False)
            patched_global, acts_global, stats_global = guard_audit_json(
                sub_raw_global, label, clusters, report_text, use_cluster=use_cluster
            )
            parsed_global: Dict[str, Any] = dict(sub_payload_global)
            try:
                maybe_global: Any = json.loads(patched_global) if patched_global else {}
                if isinstance(maybe_global, dict):
                    parsed_global = maybe_global
            except (TypeError, ValueError):
                pass
            parsed_global["fileItem"] = []
            if field_name == "originNoAudit":
                # 该输出变量契约不含 reason，失败原因只写日志
                parsed_global.pop("reason", None)
            return json.dumps(parsed_global, ensure_ascii=False), acts_global, stats_global

        new_items: List[Dict[str, Any]] = []
        merged_actions: List[Dict[str, Any]] = []
        merged_stats: Dict[str, Any] = {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            sub_payload: Dict[str, Any] = {
                key: value
                for key, value in item.items()
                if key not in ("fileIndex", "fileName", "itemStatus")
            }
            sub_raw: str = json.dumps(sub_payload, ensure_ascii=False)
            patched, sub_actions, sub_stats = guard_audit_json(
                sub_raw, label, clusters, report_text, use_cluster=use_cluster
            )
            patched_data: Dict[str, Any] = {}
            try:
                parsed: Any = json.loads(patched) if patched else {}
                if isinstance(parsed, dict):
                    patched_data = parsed
            except (TypeError, ValueError):
                patched_data = dict(sub_payload)
            patched_data = _apply_file_contract(field_name, item, patched_data)
            new_items.append(patched_data)
            merged_actions.extend(sub_actions)
            for key in merged_stats:
                merged_stats[key] += int(sub_stats.get(key, 0) or 0)

        grouped_raw: str = build_grouped_result(str(data.get("label", label) or label), new_items)
        return grouped_raw, merged_actions, merged_stats

    def _apply_fail_only(field_name: str, raw: str) -> str:
        """按「明细输出策略登记表」过滤：仅保留不通过/不一致明细，并同步结论与编号"""
        if field_name not in FAIL_ONLY_FIELDS:
            return raw
        if not isinstance(raw, str) or not raw.strip():
            return raw
        try:
            payload: Any = json.loads(raw)
        except (TypeError, ValueError):
            return raw
        if not isinstance(payload, dict) or not payload:
            return raw
        filtered: Dict[str, Any] = keep_fail_only(payload)
        try:
            return json.dumps(filtered, ensure_ascii=False)
        except (TypeError, ValueError):
            return raw

    for field_name, label, raw in raw_list:
        patched_raw, source_actions, source_stats = _guard_payload(field_name, label, raw)
        guarded[field_name] = _apply_fail_only(field_name, patched_raw)
        for key in total_stats:
            total_stats[key] += int(source_stats.get(key, 0) or 0)
        actions.extend(source_actions)

    cluster_summary: List[Dict[str, Any]] = []
    for name, cluster in clusters.items():
        if not isinstance(cluster, dict):
            continue
        cluster_summary.append(
            {
                "field": name,
                "consistent": bool(cluster.get("consistent")),
                "majority": str(cluster.get("majority", "") or ""),
                "majorityPages": len(cluster.get("majorityPages", []) or []),
                "sampleCount": int(cluster.get("sampleCount", 0) or 0),
                "outliers": [
                    {"value": str(item.get("value", "") or ""), "pages": item.get("pages", [])}
                    for item in (cluster.get("outliers", []) or [])
                    if isinstance(item, dict)
                ][:10],
            }
        )

    report = {
        "version": "1.0",
        "stats": dict(total_stats),
        "clusterFields": len(clusters),
        "clusters": cluster_summary,
        "actions": actions,
    }
    try:
        guard_report = json.dumps(report, ensure_ascii=False)
    except (TypeError, ValueError):
        guard_report = ""

    guard_stats = dict(total_stats)
    guard_stats["clusterFields"] = len(clusters)
    guard_stats["reportChars"] = len(report_text)

    logger.info(
        "证据复核完成: 条目=%d 保留=%d 降级=%d 驳回=%d 聚类字段=%d",
        int(total_stats.get("total", 0) or 0),
        int(total_stats.get("kept", 0) or 0),
        int(total_stats.get("downgraded", 0) or 0),
        int(total_stats.get("rejected", 0) or 0),
        len(clusters),
    )

    return EvidenceGuardOutput(
        rptContentAudit=guarded.get("rptContentAudit", rpt_content),
        originContextAudit=guarded.get("originContextAudit", content),
        rptContextAudit=guarded.get("rptContextAudit", rpt_contentt),
        rptCoverAudit=guarded.get("rptCoverAudit", rpt_cover),
        rptNoAudit=guarded.get("rptNoAudit", rpt_no),
        originNoAudit=guarded.get("originNoAudit", no_audit),
        rptDataAudit=guarded.get("rptDataAudit", rpt_data),
        guardReport=guard_report,
        guardStats=guard_stats,
    )
