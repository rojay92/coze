"""编码规则获取节点：按业务类型（检测类别）从编码规则知识库检索编码规则原文

双通道策略：
1. 资源库包装 Workflow（推荐，用户建好 dzm_coding_rule_query 后填入 workflow_id 即自动启用）
2. 工作区知识库 coding_rules 数据集（兜底）
"""
import logging
import os
import json
from typing import Any, Dict, List, Optional

import requests
from coze_coding_dev_sdk import KnowledgeClient, Config
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingRuleFetchInput, CodingRuleFetchOutput

logger = logging.getLogger(__name__)

# 资源库编码规则包装 Workflow ID：用户建好后填入即启用通道1（入参 {"category": 业务类型}）
CODING_RULE_WORKFLOW_ID: str = ""

# 工作区知识库编码规则数据集名称
CODING_RULES_TABLE: str = "coding_rules"
CODING_RULE_TOP_K: int = 20
MIN_RULE_TEXT_LEN: int = 30


def _extract_business_type(state: CodingRuleFetchInput) -> str:
    """提取业务类型：优先封面抽取的检测类别，兜底报告结构化数据"""
    cover_data = state.cover_extract_data if isinstance(state.cover_extract_data, dict) else {}
    if cover_data.get("is_cover"):
        inner = cover_data.get("cover_data")
        if isinstance(inner, dict):
            category = str(inner.get("test_category", "") or "").strip()
            if category:
                return category

    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    category = str(sd.get("检测类别", "") or "").strip()
    if category:
        return category
    return ""


def _fetch_rule_from_workflow(business_type: str) -> str:
    """通道1：调用资源库编码规则包装 Workflow，返回规则文本"""
    if not CODING_RULE_WORKFLOW_ID:
        logger.info("未配置编码规则 Workflow ID，跳过通道1")
        return ""

    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        logger.warning("未配置 COZE_WORKLOAD_API_TOKEN，无法调用编码规则 Workflow")
        return ""

    base_url: str = os.environ.get("COZE_API_BASE_URL", "https://api.coze.cn")
    headers: Dict[str, str] = {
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
                "workflow_id": CODING_RULE_WORKFLOW_ID,
                "parameters": {"category": business_type},
            },
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"编码规则 Workflow 调用异常: {e}")
        return ""

    if payload.get("code") != 0:
        logger.warning(f"编码规则 Workflow 返回错误: {payload.get('msg')}")
        return ""

    data = payload.get("data", {}) or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {"rule": data}
    if not isinstance(data, dict):
        return ""

    rule: Any = data.get("rule")
    if rule is None:
        inner = data.get("data")
        rule = inner.get("rule") if isinstance(inner, dict) else None
    if isinstance(rule, str) and rule.strip():
        return rule.strip()
    if isinstance(rule, dict):
        return json.dumps(rule, ensure_ascii=False)
    return ""


def _fetch_rule_from_knowledge(ctx: Context, business_type: str) -> str:
    """通道2：检索工作区知识库 coding_rules 数据集，返回规则文本"""
    query = f"{business_type} 编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值" if business_type else "编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值"
    client = KnowledgeClient(config=Config(), ctx=ctx)
    try:
        response = client.search(
            query=query,
            table_names=[CODING_RULES_TABLE],
            top_k=CODING_RULE_TOP_K,
            min_score=0.0,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"编码规则知识库检索异常: {e}")
        return ""

    if response is None:
        return ""
    code = getattr(response, "code", None)
    if code not in (0, None):
        logger.warning(f"编码规则知识库检索失败: {getattr(response, 'msg', '')}")
        return ""

    chunks = getattr(response, "chunks", None) or []
    seen: set = set()
    parts: List[str] = []
    for chunk in chunks:
        content = getattr(chunk, "content", None)
        if content is None:
            continue
        content_str = str(content).strip()
        if not content_str or content_str in seen:
            continue
        seen.add(content_str)
        parts.append(content_str)

    if not parts:
        return ""
    rule_text = "\n\n".join(parts)
    if len(rule_text) < MIN_RULE_TEXT_LEN:
        logger.warning(f"编码规则召回文本过短（{len(rule_text)}字符），视为获取失败")
        return ""
    return rule_text


def coding_rule_fetch_node(
    state: CodingRuleFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingRuleFetchOutput:
    """
    title: 编码规则获取
    desc: 按业务类型（检测类别）检索编码规则：优先调用资源库编码规则 Workflow（未配置时自动跳过），兜底检索工作区知识库编码规则数据集，返回报告编号/委托编号/任务编号/样品编号的编码规则原文（段位/长度/类型/固定值/含义）
    integrations: Coze工作流, 扣子知识库
    """
    ctx = runtime.context
    _ = config

    business_type = _extract_business_type(state)
    workflow_configured = bool(CODING_RULE_WORKFLOW_ID)
    rule_source: str = ""
    if business_type:
        logger.info(f"编码规则检索业务类型: {business_type}")
    else:
        logger.warning("未提取到业务类型（检测类别），使用通用检索词")

    rule_text: Optional[str] = ""
    rule_text = _fetch_rule_from_workflow(business_type)
    if rule_text:
        rule_source = "workflow"
    if not rule_text:
        rule_text = _fetch_rule_from_knowledge(ctx, business_type)
        if rule_text:
            rule_source = "knowledge"

    status: Dict[str, Any] = {
        "business_type": business_type,
        "workflow_configured": workflow_configured,
        "rule_source": rule_source,
    }

    if not rule_text:
        reasons: List[str] = []
        if not workflow_configured:
            reasons.append("资源库编码规则包装Workflow未配置(CODING_RULE_WORKFLOW_ID为空)")
        if not business_type:
            reasons.append("未提取到业务类型(封面非标准封面且结构化数据缺少检测类别)")
        reasons.append("工作区coding_rules知识库未检索到规则文档")
        logger.warning(f"业务类型[{business_type or '未知'}]编码规则获取失败: {'; '.join(reasons)}")
        return CodingRuleFetchOutput(coding_rules_text="", coding_rule_status={**status, "failed_reasons": reasons})

    logger.info(f"编码规则获取成功（来源: {rule_source}），长度 {len(rule_text)}")
    return CodingRuleFetchOutput(coding_rules_text=rule_text, coding_rule_status=status)
