"""报告结构化数据抽取及入库节点：一次性抽取报告基础信息 + 检测依据标准 + 封面数据，汇总编号抽取结果，生成报告业务ID，并将报告结构化数据写入 report_records 表。"""
import logging
from typing import Any, Dict, List

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from postgrest.exceptions import APIError
from storage.database.supabase_client import get_supabase_client

from graphs.state import StructuredExtractInput, StructuredExtractOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text

logger = logging.getLogger(__name__)

# 大模型「标准 / 封面」专用字段，需从基础信息中剔除
_SPECIAL_KEYS = ("detectionStandards", "coverData")

# 提示词输出字段（英文） → 审核比对使用字段（英文驼峰）
# 仅保留「真正需要改名」的项；恒等字段（entrustUnit/testUnit/... 等）由步骤①原样保留，无需重复映射。
# 语义重复的源键（engName、entrust_date）在步骤①不保留，统一由步骤②以驼峰目标键写入，避免同义并存。
_FIELD_MAP = {
    "engName": "engName",
    "entrust_date": "entrustDate",
}

# 封面字段（coverData）→ 报告结构化字段（英文驼峰，仅用于补充报告缺失字段）
_COVER_FIELD_MAP = {
    "reportNo": "reportNo",
    "engName": "engName",
    "entrustUnit": "entrustUnit",
    "sampleName": "sampleName",
    "sampleNo": "sampleNo",
    "entrustDate": "entrustDate",
    "testDate": "testDate",
    "archivesName": "archivesName",
    "issueDate": "issueDate",
    "testUnit": "testUnit",
    "testCategory": "testCategory",
}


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


def _normalize_cover(result: dict) -> dict:
    """封面数据：coverData 内嵌 isCover"""
    cover = result.get("coverData")
    if not isinstance(cover, dict):
        return {"isCover": False, "coverMessage": "未返回封面数据"}
    if cover.get("isCover") is True:
        return {"isCover": True, "coverData": cover}
    msg = _first_str(cover.get("coverMessage"), "第一页不是检测报告封面")
    return {"isCover": False, "coverMessage": msg}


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
    """编号取值：优先使用编号抽取节点产出的统一变量，其次大模型输出兜底"""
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
    return _safe_str(raw_val).strip()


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
    title: 报告结构化数据抽取及入库
    desc: 按"已解析文本 > 知识库"获取报告全文，调用大模型一次性抽取报告基础信息、检测依据标准与封面数据（依据提示词的输入 reportText / isCover 与输出字段），汇总编号抽取节点产出的统一编号，生成报告结构化数据与业务ID，并将报告结构化数据写入 report_records 表（失败时记录警告并继续，不阻断后续审核）。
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

    # 按提示词输入（reportText / isCover）调用大模型
    result: dict = {}
    if report_text and report_text.strip():
        raw = call_review_llm(
            ctx, config,
            {"reportText": report_text, "isCover": _safe_str(state.hasCover)},
        )
        if isinstance(raw, dict) and not raw.get("raw"):
            result = dict(raw)
        else:
            logger.warning(f"报告结构化抽取未返回有效JSON: {str(raw)[:200]}")
    else:
        logger.warning("报告文本为空，跳过报告结构化抽取")

    detection_standards = _normalize_standards(result)
    cover = _normalize_cover(result)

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

    # 3) 人员 / 仪器 / 检测依据
    structured_data["testUsers"] = _normalize_users(result.get("testUsers"))
    structured_data["equipment"] = _normalize_equipment(result)
    structured_data["detectionStandards"] = detection_standards

    # 4) 编号（优先统一变量，模型输出兜底）
    structured_data["reportNo"] = _pick_number(state.reportNo, result.get("reportNo"))
    structured_data["entrustNo"] = _pick_number(state.entrustNo, result.get("entrustNo"))
    structured_data["taskNo"] = _pick_number(state.taskNo, result.get("taskNo"))
    structured_data["sampleNo"] = _pick_number(state.sampleNo, result.get("sampleNo"))
    structured_data["numberDetail"] = {
        k: structured_data[k]
        for k in ("reportNo", "entrustNo", "taskNo", "sampleNo")
        if structured_data.get(k)
    }

    # 5) 封面数据：isCover 及 coverData
    structured_data["cover"] = cover
    cover_data = cover.get("coverData")
    if cover.get("isCover") and isinstance(cover_data, dict):
        for ck, target_key in _COVER_FIELD_MAP.items():
            cv = _safe_str(cover_data.get(ck)).strip()
            if cv and not _safe_str(structured_data.get(target_key)).strip():
                structured_data[target_key] = cv

    # 6) 报告日期别名
    structured_data["reportDate"] = _safe_str(structured_data.get("issueDate")).strip()

    # 7) 报告业务ID / 关联键（优先复用 number_extract 统一产出的 reportId，
    #    保证并行的原始记录抽取分支与本节点使用同一关联键）
    report_no = _first_str(state.reportNo, structured_data.get("reportNo"))
    report_id = _first_str(state.reportId, report_no)
    if not report_id:
        report_id = f"RP{abs(hash(report_text[:64]))}"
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

    return StructuredExtractOutput(
        reportId=report_id,
        reportNo=report_no,
        reportData=structured_data,
        dbStoreResult=db_store_result,
    )
