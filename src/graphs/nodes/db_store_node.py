"""审核数据统一数据库入库节点：将报告/委托单/原始记录的结构化数据按 report_id 分别写入数据库"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from postgrest.exceptions import APIError
from storage.database.supabase_client import get_supabase_client
from graphs.state import DbStoreInput, DbStoreOutput

logger = logging.getLogger(__name__)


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


def _has_data(d: Dict[str, Any]) -> bool:
    """判断结构化数据是否包含实际有效业务字段"""
    if not isinstance(d, dict) or not d:
        return False
    return any(k not in ("report_id",) and (v or v == 0 or v is False) for k, v in d.items())


def db_store_node(state: DbStoreInput, config: RunnableConfig, runtime: Runtime[Context]) -> DbStoreOutput:
    """
    title: 审核数据统一入库
    desc: 将报告、委托单、原始记录的结构化审核数据分别按报告业务ID(report_id)写入数据库 report_records、commission_records、original_record_records 表，实现审核数据的持久化与闭环关联
    integrations: 数据库
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    if not state.report_id:
        raise Exception("report_id 为空，无法写入数据库")

    client = get_supabase_client()
    report_result: Dict[str, Any] = {}
    entrust_result: Dict[str, Any] = {}
    record_result: Dict[str, Any] = {}

    # 报告入库
    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    project_name = sd.get("project_name") or sd.get("工程名称") or ""
    client_name = sd.get("client_name") or sd.get("委托单位") or ""
    org_name = sd.get("org_name") or sd.get("检测机构") or ""
    report_date = sd.get("report_date") or sd.get("报告日期") or ""
    report_row = {
        "report_id": state.report_id,
        "report_no": state.report_no or "",
        "report_url": state.report_url or "",
        "project_name": str(project_name) if project_name else None,
        "client_name": str(client_name) if client_name else None,
        "org_name": str(org_name) if org_name else None,
        "report_date": str(report_date) if report_date else None,
        "structured_data": sd,
        "knowledge_doc_ids": list(state.report_library or []),
    }
    report_result = _write_row(client, "report_records", report_row, "report_id")
    logger.info(f"报告结构化数据已入库: {report_result}")

    # 委托单入库（仅当有有效结构化数据时）
    if state.entrust_structured_data and _has_data(state.entrust_structured_data):
        cd = state.entrust_structured_data
        entrust_row = {
            "report_id": state.report_id,
            "commission_url": state.entrust_url or "",
            "commission_text": "",
            "project_name": str(cd.get("工程名称") or cd.get("project_name") or ""),
            "client_name": str(cd.get("委托单位") or cd.get("client_name") or ""),
            "org_name": "",
            "commission_date": str(cd.get("委托日期") or cd.get("commission_date") or ""),
            "structured_data": cd,
            "knowledge_doc_ids": list(state.entrust_library or []),
        }
        entrust_result = _write_row(client, "commission_records", entrust_row, "report_id")
        logger.info(f"委托单结构化数据已入库: {entrust_result}")

    # 原始记录入库（仅当有有效结构化数据时）
    if state.original_record_structured_data and _has_data(state.original_record_structured_data):
        rd = state.original_record_structured_data
        record_row = {
            "report_id": state.report_id,
            "record_url": state.original_record_url or "",
            "record_text": "",
            "project_name": str(rd.get("工程名称") or rd.get("project_name") or ""),
            "org_name": "",
            "record_date": str(rd.get("检测日期") or rd.get("记录日期") or rd.get("record_date") or ""),
            "structured_data": rd,
            "knowledge_doc_ids": list(state.original_records_library or []),
        }
        record_result = _write_row(client, "original_record_records", record_row, "report_id")
        logger.info(f"原始记录结构化数据已入库: {record_result}")

    return DbStoreOutput(
        db_store_result=report_result,
        entrust_db_result=entrust_result,
        record_db_result=record_result,
    )