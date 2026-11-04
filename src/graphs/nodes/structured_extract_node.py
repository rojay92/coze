"""报告基础数据抽取节点：一次性抽取报告基础信息 + 检测依据标准，汇总编号抽取结果，生成报告业务ID，并将报告结构化数据写入 report_records 表（封面字段由独立的报告封面抽取节点负责）。"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from postgrest.exceptions import APIError
from storage.database.supabase_client import get_supabase_client

from graphs.state import StructuredExtractInput, StructuredExtractOutput
from graphs.nodes._input_extract_helper import build_report_id
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._audit_utils import clip_for_llm
from graphs.nodes._anchor_helper import field_level_excerpt
from graphs.nodes._knowledge_helper import resolve_document_text
from graphs.nodes._field_assembler import (
    apply_evidence,
    augment_missing,
    fill_from_candidates,
    build_candidates,
    render_prompt,
)
from graphs.nodes._verify_helper import verify_fields

logger = logging.getLogger(__name__)

# 大模型「标准」专用字段，需从基础信息中剔除
_SPECIAL_KEYS = ("detectionStandards", "evidence")

# 提示词输出字段（英文） → 审核比对使用字段（英文驼峰）
# 仅保留「真正需要改名」的项；恒等字段（engName/testUnit/... 等）由步骤①原样保留，无需重复映射。
# 语义重复的源键（entrust_date）在步骤①不保留，统一由步骤②以驼峰目标键写入，避免同义并存。
_FIELD_MAP = {
    "entrust_date": "entrustDate",
}

# 需要强制收敛为字符串的字段（原恒等映射项：只做类型收敛，不改字段名）
_STR_FIELDS: tuple = ("engName", "formDate", "receiveDate")

# 封面字段（coverData）→ 报告结构化字段的补充映射已迁移至「报告封面抽取」节点 + 汇聚节点处理


def _safe_str(v: Any) -> str:
    return str(v) if v is not None else ""


def _first_str(*values: Any) -> str:
    for v in values:
        s = _safe_str(v).strip()
        if s:
            return s
    return ""


def _to_str_list(v: Any) -> List[str]:
    """将任意值规范化为字符串列表"""
    out: List[str] = []
    if isinstance(v, list):
        for item in v:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                s = _first_str(item.get("编号"), item.get("标准编号"), item.get("name"), item.get("名称"))
                if s:
                    out.append(s)
    elif isinstance(v, str) and v.strip():
        out.append(v.strip())
    return out


def _normalize_standards(result: dict) -> List[str]:
    """检测依据标准：detectionStandards"""
    return _to_str_list(result.get("detectionStandards"))


def _normalize_users(test_users: Any) -> List[dict]:
    """检测人员：testUsers → [{name, certNo, title, post}]"""
    users: List[dict] = []
    if isinstance(test_users, list):
        for u in test_users:
            if isinstance(u, dict):
                name = _first_str(u.get("testUserName"))
                cert = _first_str(u.get("testUserCertNo"))
                profess = _first_str(u.get("testUserTitle"), u.get("testUserProfess"))
                post = _first_str(u.get("testUserPost"))
                if name or cert:
                    users.append({"name": name, "certNo": cert, "title": profess, "post": post})
            elif isinstance(u, str) and u.strip():
                users.append({"name": u.strip(), "certNo": "", "title": "", "post": ""})
    return users


def _normalize_equipment(result: dict) -> List[dict]:
    """仪器设备：优先解析提示词输出的 equipment 列表，兼容顶层 equipmentName / equipmentNo → [{name, no}]"""
    items: List[dict] = []
    raw = result.get("equipment")
    if isinstance(raw, list):
        for it in raw:
            name = ""
            no = ""
            if isinstance(it, dict):
                name = _first_str(it.get("equipmentName"), it.get("name"))
                no = _first_str(it.get("equipmentNo"), it.get("no"))
            elif isinstance(it, str) and it.strip():
                name = it.strip()
            if name or no:
                items.append({"name": name, "no": no})
    if not items:
        name = _first_str(result.get("equipmentName"))
        no = _first_str(result.get("equipmentNo"))
        if name or no:
            items.append({"name": name, "no": no})
    return items


def _pick_number(unified: str, raw_val: Any) -> str:
    """编号取值：优先使用编号抽取节点产出的统一变量，其次大模型输出兜底；空容器/脏值统一归一为空串"""
    if unified and unified.strip():
        return unified.strip()
    if isinstance(raw_val, list):
        for it in raw_val:
            if isinstance(it, str) and it.strip():
                return it.strip()
            if isinstance(it, dict):
                s = _first_str(it.get("value"))
                if s:
                    return s
        return ""
    if isinstance(raw_val, dict):
        return _first_str(raw_val.get("value"), raw_val.get("reportNo"), raw_val.get("no"))
    text: str = _safe_str(raw_val).strip()
    if text in ("[]", "{}", "None", "null", "-"):
        return ""
    return text


def _write_row(client, table_name: str, row: Dict[str, Any], conflict_col: str) -> Dict[str, Any]:
    """以 on_conflict 优先、缺约束时回退「先查-增-改」的方式写入单行数据，返回 {id, ...}"""
    table = client.table(table_name)
    response = None
    try:
        response = table.upsert(row, on_conflict=conflict_col).execute()
    except APIError as e:
        message = (e.message or "").lower()
        if "no unique or exclusion constraint" not in message and "on conflict" not in message:
            raise Exception(f"数据入库失败: {e.message}")
        # 表缺少唯一约束导致 ON CONFLICT 不可用，回退为「先查-增-改」（不依赖唯一约束）
        try:
            conflict_val = row.get(conflict_col)
            existing = table.select("id").eq(conflict_col, conflict_val).limit(1).execute()
            rows = existing.data if hasattr(existing, "data") else []
            if rows and isinstance(rows, list) and rows:
                response = table.update(row).eq(conflict_col, conflict_val).execute()
            else:
                response = table.insert(row).execute()
        except APIError as fe:
            raise Exception(f"数据入库失败: {fe.message}")

    inserted = getattr(response, "data", None) if response is not None else None
    db_id = None
    if isinstance(inserted, list) and inserted and isinstance(inserted[0], dict):
        db_id = inserted[0].get("id")
    result: Dict[str, Any] = {conflict_col: row.get(conflict_col), "db_record_id": db_id, "stored": True, "table": table_name}
    return result


def structured_extract_node(
    state: StructuredExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> StructuredExtractOutput:
    """
    title: 报告基础数据抽取
    desc: 按"已解析文本 > 知识库"获取报告全文，调用大模型一次性抽取报告基础信息与检测依据标准（封面字段由独立的「报告封面抽取」节点负责，本节点不抽封面），汇总编号抽取节点产出的统一编号，生成报告结构化数据与业务ID，并将报告结构化数据写入 report_records 表（失败时记录警告并继续，不阻断后续审核）。
    integrations: 大语言模型, 数据库
    """
    ctx = runtime.context

    # 统一文档内容获取策略：优先复用已解析文本，其次知识库
    report_text = resolve_document_text(
        ctx,
        text=state.reportText,
        library_ids=state.reportLibrary,
        title="报告",
    )

    # 字段候选表：上游「报告数据提取」已按表格网格/KV行/标准编号装配好候选（带页码与来源）。
    # 有候选表时，模型只需要「选值 + 归一」，不再在碎片里猜标签与值的配对。
    candidates: dict = state.reportCandidates if isinstance(state.reportCandidates, dict) else {}
    if not (candidates or {}).get("fields") and report_text.strip():
        candidates = augment_missing(report_text, build_candidates(report_text))

    # 字段级锚点检索：文档开头（封面/依据）+ 关键字段锚点窗口 + 结尾（结论/签署），替代整篇尾截断
    result: Dict[str, Any] = {}
    llm_error: str = ""
    if report_text and report_text.strip():
        # 候选表已覆盖大部分字段，正文片段退化为「补漏用」，因此可以显著压缩
        prompt_text: str = field_level_excerpt(report_text, head_chars=2400, tail_chars=600, anchor_chars=3000)
        candidate_text: str = render_prompt(candidates) if candidates.get("fields") else ""
        logger.info(
            "结构化抽取输入：原文 %d 字符 → 片段 %d 字符 + 候选表 %d 字符（候选覆盖 %s/%s）",
            len(report_text),
            len(prompt_text),
            len(candidate_text),
            (candidates.get("coverage") or {}).get("filled", 0),
            (candidates.get("coverage") or {}).get("total", 0),
        )
        raw, llm_error = safe_call_review_llm(
            ctx, config,
            {"reportText": prompt_text, "candidates": candidate_text},
        )
        if llm_error:
            logger.error("报告结构化抽取调用大模型失败: %s", llm_error)
        elif isinstance(raw, dict) and not raw.get("raw"):
            result = dict(raw)
        else:
            logger.warning(f"报告结构化抽取未返回有效JSON: {str(raw)[:200]}")
    else:
        logger.warning("报告文本为空，跳过报告结构化抽取")

    # 候选编号回填/纠正：模型只被允许「引用候选编号」，值最终取自候选表（原文逐字），
    # 即使模型把标签配错，纠正后的值仍是原文真实存在的值，不会错位到别的字段
    evidence_raw: Any = result.get("evidence")
    evidence_map: Dict[str, Any] = evidence_raw if isinstance(evidence_raw, dict) else {}
    if evidence_map and (candidates.get("fields") or {}):
        result, evidence_conflicts = apply_evidence(result, candidates, evidence_map)
        if evidence_conflicts:
            logger.warning("候选编号回填冲突（已按原文候选值纠正，冲突字段留痕）：%s", evidence_conflicts)
        else:
            logger.info("候选编号回填完成：引用 %d 个候选，无冲突", len(evidence_map))

    detection_standards = _normalize_standards(result)

    structured_data: dict = {}

    # 1) 保留提示词输出的基础字段（剔除标准/封面专用字段；剔除语义重复的源键，避免与驼峰目标键同义并存）
    for key, value in result.items():
        if key in _SPECIAL_KEYS:
            continue
        if key in _FIELD_MAP:
            # 如 engName→engName、entrust_date→entrustDate：源键不再保留，由步骤②写入目标键
            continue
        structured_data[key] = value

    # 2) 统一字段名映射：供下游审核节点按统一字段名比对
    for en_key, target_key in _FIELD_MAP.items():
        raw_val = result.get(en_key)
        if isinstance(raw_val, list):
            structured_data[target_key] = [str(x) for x in raw_val]
        else:
            structured_data[target_key] = _safe_str(raw_val).strip()

    # 2.5) 类型收敛：只做 str 归一，不改字段名（原恒等映射项）
    for plain_key in _STR_FIELDS:
        if plain_key in structured_data:
            structured_data[plain_key] = _safe_str(structured_data.get(plain_key)).strip()

    # 3) 人员 / 仪器 / 检测依据
    structured_data["testUsers"] = _normalize_users(result.get("testUsers"))
    structured_data["equipment"] = _normalize_equipment(result)
    structured_data["detectionStandards"] = detection_standards
    structured_data["remarks"] = _safe_str(result.get("remarks")).strip()

    # 4) 编号（暂定值）：本节点与编号抽取节点并行，此时统一变量可能尚未写入 GlobalState，
    #    故以模型输出为初值；权威编号由报告侧汇聚节点 report_extract_group 统一回填覆盖
    structured_data["reportNo"] = _pick_number(state.reportNo, result.get("reportNo"))
    structured_data["entrustNo"] = _pick_number(state.entrustNo, result.get("entrustNo"))
    structured_data["taskNo"] = _pick_number(state.taskNo, result.get("taskNo"))
    structured_data["sampleNo"] = _pick_number(state.sampleNo, result.get("sampleNo"))
    structured_data["numberDetail"] = {
        k: structured_data[k]
        for k in ("reportNo", "entrustNo", "taskNo", "sampleNo")
        if structured_data.get(k)
    }

    # 5) 报告日期别名
    structured_data["reportDate"] = _safe_str(structured_data.get("issueDate")).strip()

    # 5.5) 候选回补：候选表已解析到值、但结构化结果仍为空的字段（抽取/映射缺陷兜底）
    #      不回补会让下游审核把「抽取没抽到」误判成「报告漏填」
    structured_data, filled_fields = fill_from_candidates(structured_data, candidates)
    if filled_fields:
        logger.info("结构化抽取：候选表回补 %d 个字段 %s", len(filled_fields), filled_fields)

    # 6) 报告编号 / 关联键：reportId 由公共上游「报告数据提取」统一产出（并行分支共用，本节点只读不写）
    report_no = _first_str(structured_data.get("reportNo"), state.reportNo)
    report_id = _first_str(state.reportId) or build_report_id(report_text)
    structured_data["reportNo"] = report_no
    structured_data["reportId"] = report_id

    # 8) 报告入库（report_records 表）：失败时记录警告并继续，不阻断后续审核
    db_store_result: Dict[str, Any] = {}
    try:
        client = get_supabase_client()
        project_name = structured_data.get("engName") or ""
        client_name = structured_data.get("entrustUnit") or ""
        org_name = structured_data.get("testUnit") or ""
        report_date = structured_data.get("reportDate") or ""
        report_row = {
            "report_id": report_id,
            "report_no": report_no or "",
            "report_url": "",
            "project_name": str(project_name) if project_name else None,
            "client_name": str(client_name) if client_name else None,
            "org_name": str(org_name) if org_name else None,
            "report_date": str(report_date) if report_date else None,
            "structured_data": structured_data,
            "knowledge_doc_ids": list(state.reportLibrary or []),
        }
        db_store_result = _write_row(client, "report_records", report_row, "report_id")
        logger.info(f"报告结构化数据已入库: {db_store_result}")
    except Exception as e:
        logger.warning(f"报告入库失败（不阻断后续审核）: {e}")
        db_store_result = {"stored": False, "error": str(e)}

    # 9) 字段级回验：每个抽取值回查原文，标注「是否逐字命中 + 所在页码」，
    #    用于识别「值配错标签」与「幻觉补全」，审核侧据此把可疑值降级为待确认
    report_data_meta: Dict[str, Any] = {}
    try:
        report_data_meta = verify_fields(structured_data, report_text)
        meta_summary: Dict[str, Any] = report_data_meta.get("summary", {}) if isinstance(report_data_meta, dict) else {}
        logger.info(
            "结构化字段回验：检查 %s 个，命中 %s 个，未命中 %s 个（命中率 %s），未命中字段 %s",
            meta_summary.get("checked", 0),
            meta_summary.get("verified", 0),
            meta_summary.get("unverified", 0),
            meta_summary.get("pass_ratio", 0.0),
            meta_summary.get("unverified_fields", []),
        )
    except Exception as e:  # noqa: BLE001 - 回验失败不应阻断抽取结果
        logger.warning(f"结构化字段回验失败（不阻断抽取）：{e}")
        report_data_meta = {}

    return StructuredExtractOutput(
        reportData=structured_data,
        dbStoreResult=db_store_result,
        reportDataMeta=report_data_meta,
        structuredExtractStatus=_build_extract_status(report_text, candidates, structured_data, llm_error),
    )


def _build_extract_status(
    report_text: str,
    candidates: dict,
    structured_data: dict,
    llm_error: str,
) -> Dict[str, Any]:
    """汇总结构化抽取状态，供下游区分「报告没填」与「抽取失败」，避免误判不合规。"""
    coverage: dict = candidates.get("coverage", {}) if isinstance(candidates, dict) else {}
    filled_count: int = len([key for key in structured_data.keys() if _safe_str(structured_data.get(key)).strip()])
    status: str = "ok"
    message: str = ""
    if not report_text or not report_text.strip():
        status = "empty"
        message = "报告文本为空"
    elif llm_error and filled_count == 0:
        status = "failed"
        message = llm_error
    elif filled_count == 0:
        status = "empty"
        message = "模型未返回可解析的字段"
    logger.info(
        "结构化抽取状态：%s（有效字段 %d 个，候选覆盖 %s/%s）%s",
        status,
        filled_count,
        coverage.get("filled", 0),
        coverage.get("total", 0),
        f"，原因：{message}" if message else "",
    )
    return {
        "status": status,
        "message": message,
        "filledFields": filled_count,
        "candidateCoverage": coverage.get("filled", 0),
    }
