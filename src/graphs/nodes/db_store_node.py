"""数据库入库节点：将报告审核结构化数据按 report_id 写入数据库"""
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from postgrest.exceptions import APIError
from storage.database.supabase_client import get_supabase_client
from graphs.state import DbStoreInput, DbStoreOutput

logger = logging.getLogger(__name__)


def db_store_node(state: DbStoreInput, config: RunnableConfig, runtime: Runtime[Context]) -> DbStoreOutput:
    """
    title: 审核结构化数据入库
    desc: 将抽取的审核结构化数据按报告业务ID(report_id)写入数据库 report_records 表，实现报告数据的持久化与闭环关联
    integrations: 数据库
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    if not state.report_id:
        raise Exception("report_id 为空，无法写入数据库")

    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    project_name = sd.get("project_name") or sd.get("工程名称") or ""
    client_name = sd.get("client_name") or sd.get("委托单位") or ""
    org_name = sd.get("org_name") or sd.get("检测机构") or ""
    report_date = sd.get("report_date") or sd.get("报告日期") or ""

    row = {
        "report_id": state.report_id,
        "report_no": state.report_no or "",
        "report_url": state.report_url or "",
        "project_name": str(project_name) if project_name else None,
        "client_name": str(client_name) if client_name else None,
        "org_name": str(org_name) if org_name else None,
        "report_date": str(report_date) if report_date else None,
        "structured_data": sd,
        "knowledge_doc_ids": list(state.knowledge_doc_ids or []),
    }

    client = get_supabase_client()
    try:
        response = client.table("report_records").upsert(row, on_conflict="report_id").execute()
    except APIError as e:
        raise Exception(f"报告数据入库失败: {e.message}")

    inserted = getattr(response, "data", None)
    db_id = None
    if isinstance(inserted, list) and inserted and isinstance(inserted[0], dict):
        db_id = inserted[0].get("id")

    db_store_result: Dict[str, Any] = {
        "report_id": state.report_id,
        "report_no": state.report_no,
        "db_record_id": db_id,
        "stored": True,
        "table": "report_records",
    }
    logger.info(f"报告结构化数据已入库: {db_store_result}")
    return DbStoreOutput(db_store_result=db_store_result)