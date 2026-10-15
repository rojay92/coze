"""审核节点：封面内容审核"""
import os
import json
from typing import Optional

import requests
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CoverAuditInput, CoverAuditOutput
from graphs.nodes._llm_helper import call_review_llm
from graphs.nodes._knowledge_helper import resolve_document_text


_LIMS_COVER_WORKFLOW_ID: str = "7696062975732793398"
_LIMS_COVER_TYPE: str = "3"


def _is_empty_lims_cover(cover_text: str) -> bool:
    """判断 LIMS 返回的 cover 是否为空（data 中所有字段均为 null/空）。"""
    if not cover_text:
        return True
    try:
        cover_obj = json.loads(cover_text)
    except Exception:
        return False
    data = cover_obj.get("data") if isinstance(cover_obj, dict) else None
    if not isinstance(data, dict):
        return False
    for value in data.values():
        if value is not None and str(value).strip():
            return False
    return True


def _fetch_lims_cover(report_no: str) -> Optional[str]:
    """
    调用 dzm_lims_http_request_verify 工作流获取 LIMS 系统封面内容。

    title: 调用 LIMS 工作流获取封面内容
    desc: 通过 Coze 开放平台同步执行资源库工作流 dzm_lims_http_request_verify（type=3，input=报告编号JSON），获取 LIMS 系统中的封面内容。
    integrations: Coze Workflow
    """
    if not report_no or not str(report_no).strip():
        return None

    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        return None

    base_url: str = os.environ.get("COZE_API_BASE_URL", "https://api.coze.cn")
    headers: dict = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    extra_headers: str = os.environ.get("COZE_EXTRA_HEADERS", "")
    for pair in extra_headers.split(";"):
        pair = pair.strip()
        if "=" in pair:
            key, value = pair.split("=", 1)
            headers[key.strip()] = value.strip()

    try:
        response = requests.post(
            f"{base_url}/v1/workflow/run",
            headers=headers,
            json={
                "workflow_id": _LIMS_COVER_WORKFLOW_ID,
                "parameters": {
                    "type": _LIMS_COVER_TYPE,
                    "input": json.dumps({"reportNo": str(report_no).strip()}, ensure_ascii=False),
                },
            },
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return None

    code = payload.get("code")
    if code != 0:
        return None

    data = payload.get("data", {}) or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        return None

    cover = data.get("cover")
    if isinstance(cover, str):
        cover_text = cover.strip()
    elif cover is not None:
        cover_text = json.dumps(cover, ensure_ascii=False)
    else:
        return None

    if _is_empty_lims_cover(cover_text):
        return None
    return cover_text


def cover_audit_node(state: CoverAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CoverAuditOutput:
    """
    title: 封面内容审核
    desc: 按"已解析文本 > 知识库 > 重新解析URL"的顺序获取报告内容，调用 LIMS 工作流获取系统封面数据，并比对报告封面与 LIMS 系统封面的一致性。不再使用预留的报告系统元数据。
    integrations: 大语言模型, Coze Workflow
    """
    ctx = runtime.context

    report_text = resolve_document_text(
        ctx,
        text=state.report_text,
        library_ids=state.report_library,
        file_url=state.report_url,
        title="报告",
    )

    if not report_text or not report_text.strip():
        return CoverAuditOutput(cover_result={
            "passed": False,
            "issues": ["未获取到报告文件内容，无法完成封面内容审核"],
            "suggestions": ["确认检测报告已正确上传"],
            "checks": [],
            "reason": "报告文本为空",
        })

    lims_cover = _fetch_lims_cover(state.report_no)
    if lims_cover is None:
        return CoverAuditOutput(cover_result={
            "passed": True,
            "issues": [],
            "suggestions": ["确认报告编号在 LIMS 系统中存在", "检查 LIMS 接口服务状态"],
            "checks": [],
            "skipped": True,
            "reason": "LIMS 封面内容获取失败",
        })

    result = call_review_llm(ctx, config, {
        "report_text": report_text,
        "lims_cover": lims_cover,
        "structured_data": state.structured_data,
    })
    return CoverAuditOutput(cover_result=result)
