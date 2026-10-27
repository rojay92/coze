"""编码规则获取节点：按领域名称(lyName)调用资源库编码规则检索工作流获取编码规则原文

双通道策略：
1. 资源库工作流 dzm_number_rules_search（编码规则知识库检索，入参 lyName 领域名称，出参 output）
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

# 资源库编码规则检索工作流（dzm_number_rules_search：入参 lyName 领域名称，出参 output）
CODING_RULE_WORKFLOW_ID: str = os.getenv("CODING_RULE_WORKFLOW_ID", "7696039798683680819")

# 工作区知识库编码规则数据集名称
CODING_RULES_TABLE: str = "coding_rules"
CODING_RULE_TOP_K: int = 20
MIN_RULE_TEXT_LEN: int = 30


def _fetch_rule_from_workflow(ly_name: str) -> str:
    """通道1：按领域名称调用资源库编码规则检索工作流 dzm_number_rules_search，返回规则文本

    工作流入参：lyName（领域名称，必填，工作流内部按领域检索编码规则知识库）
    工作流出参：output（检索到的编码规则原文）
    """
    if not CODING_RULE_WORKFLOW_ID:
        logger.info("未配置编码规则 Workflow ID，跳过通道1")
        return ""

    ly_name = (ly_name or "").strip()
    if not ly_name:
        logger.warning("未提供领域名称(lyName)，无法调用编码规则检索工作流")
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
                "parameters": {"lyName": ly_name},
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

    data: Any = payload.get("data", {}) or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {"output": data}
    if isinstance(data, str):
        data = {"output": data}
    if not isinstance(data, dict):
        return ""

    # 出参解析：优先 output 字段，兼容 rule / 嵌套 data.output
    rule: Any = data.get("output")
    if rule is None:
        rule = data.get("rule")
    if rule is None:
        inner = data.get("data")
        if isinstance(inner, dict):
            rule = inner.get("output") if inner.get("output") is not None else inner.get("rule")
        elif isinstance(inner, str):
            rule = inner
    if isinstance(rule, str) and rule.strip():
        return rule.strip()
    if isinstance(rule, dict):
        return json.dumps(rule, ensure_ascii=False)
    logger.info(f"编码规则 Workflow 按领域[{ly_name}]检索结果为空")
    return ""


def _fetch_rule_from_knowledge(ctx: Context, ly_name: str) -> str:
    """通道2：按领域名称检索工作区知识库 coding_rules 数据集，返回规则文本"""
    ly_name = (ly_name or "").strip()
    query = f"{ly_name} 编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值" if ly_name else "编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值"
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
    desc: 以工作流输入的领域名称(lyName)调用资源库编码规则检索工作流（dzm_number_rules_search，入参lyName）获取编码规则原文，未命中时兜底检索工作区编码规则知识库数据集，返回报告编号/委托编号/任务编号/样品编号的编码规则原文（段位/长度/类型/固定值/含义）
    integrations: Coze工作流, 扣子知识库
    """
    ctx = runtime.context
    _ = config

    ly_name = (state.lyName or "").strip()
    workflow_configured = bool(CODING_RULE_WORKFLOW_ID)
    rule_source: str = ""
    if ly_name:
        logger.info(f"编码规则检索领域名称(lyName): {ly_name}")
    else:
        logger.warning("工作流入参未提供领域名称(lyName)")

    # 通道1：资源库工作流按领域名称检索（lyName 为空时跳过，其入参必填）
    rule_text: Optional[str] = ""
    rule_text = _fetch_rule_from_workflow(ly_name)
    if rule_text:
        rule_source = "workflow"
    # 通道2：工作区知识库兜底
    if not rule_text:
        rule_text = _fetch_rule_from_knowledge(ctx, ly_name)
        if rule_text:
            rule_source = "knowledge"

    status: Dict[str, Any] = {
        "business_type": ly_name,
        "workflow_configured": workflow_configured,
        "rule_source": rule_source,
    }

    if not rule_text:
        reasons: List[str] = []
        if not workflow_configured:
            reasons.append("资源库编码规则检索Workflow未配置(CODING_RULE_WORKFLOW_ID为空)")
        elif not ly_name:
            reasons.append("工作流入参未提供领域名称(lyName)，无法调用编码规则检索工作流")
        else:
            reasons.append(f"资源库编码规则检索Workflow({CODING_RULE_WORKFLOW_ID})按领域[{ly_name}]未返回规则内容")
        reasons.append("工作区coding_rules知识库未检索到规则文档")
        logger.warning(f"领域[{ly_name or '未知'}]编码规则获取失败: {'; '.join(reasons)}")
        return CodingRuleFetchOutput(codingRulesText="", codingRuleStatus={**status, "failed_reasons": reasons})

    logger.info(f"编码规则获取成功（来源: {rule_source}），长度 {len(rule_text)}")
    return CodingRuleFetchOutput(codingRulesText=rule_text, codingRuleStatus=status)
