"""委托单/原始记录数据库入库节点：将结构化数据按 report_id 写入数据库"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from postgrest.exceptions import APIError
from storage.database.supabase_client import get_supabase_client
from graphs.state import AuxDbStoreInput, AuxDbStoreOutput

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


def aux_db_store_node(state: AuxDbStoreInput, config: RunnableConfig, runtime: Runtime[Context]) -> AuxDbStoreOutput:
    """
    title: 委托单及原始记录数据入库
    desc: 将委托单、原始记录的结构化审核数据分别按 report_id 写入数据库 commission_records、original_record_records 表，与报告记录关联
    integrations: 数据库
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    if not state.report_id:
        raise Exception("report_id 为空，无法写入数据库")

    client = get_supabase_client()
    commission_result: Dict[str, Any] = {}
    record_result: Dict[str, Any] = {}

    # 仅当存在实际抽取的有效结构化数据时才入库（空 dict 或仅含 report_id 视为未抽取到数据）
    def _has_data(d: Dict[str, Any]) -> bool:
        if not isinstance(d, dict) or not d:
            return False
        return any(k not in ("report_id",) and (v or v == 0 or v is False) for k, v in d.items())

    # 委托单入库（仅当有有效结构化数据时）
    if state.commission_structured_data and _has_data(state.commission_structured_data):
        cd = state.commission_structured_data
        commission_row = {
            "report_id": state.report_id,
            "commission_url": state.commission_url or "",
            "commission_text": "",
            "project_name": str(cd.get("工程名称") or cd.get("project_name") or ""),
            "client_name": str(cd.get("委托单位") or cd.get("client_name") or ""),
            "org_name": "",
            "commission_date": str(cd.get("委托日期") or cd.get("commission_date") or ""),
            "structured_data": cd,
            "knowledge_doc_ids": list(state.commission_knowledge_doc_ids or []),
        }
        commission_result = _write_row(client, "commission_records", commission_row, "report_id")
        logger.info(f"委托单结构化数据已入库: {commission_result}")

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
            "knowledge_doc_ids": list(state.original_record_knowledge_doc_ids or []),
        }
        record_result = _write_row(client, "original_record_records", record_row, "report_id")
        logger.info(f"原始记录结构化数据已入库: {record_result}")

    return AuxDbStoreOutput(
        commission_db_result=commission_result,
        record_db_result=record_result,
    )