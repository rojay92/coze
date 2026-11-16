"""编码规则获取节点：按「领域名称 + 编号类型」检索编码规则原文

问题背景：仅用领域名称(lyName)检索时，知识库只命中《XX编码规则》的目录页，
返回 8 个字符的文档标题（如"公路工程编码规则"），规则正文（段位表/特殊情况说明）
一条也拿不到，编码审核拿不到可判定的规则。

因此改为**四类编号分别检索**，并按【类型】分段拼接，便于下游按类型解析合法位数：
1. 先 "{领域} {类型} 编码规则" —— 取领域专用规则（如公路工程/水运工程各自一套）
2. 未命中再 "{类型} 编码规则" —— 取通用规则兜底
3. 两者都不可用时，回退工作区 coding_rules 知识库数据集（无【类型】分段）

双通道策略：
- 通道1：资源库工作流 number_rules_search_v1（入参 lyName 为检索词，出参 output）
- 通道2：工作区知识库 coding_rules 数据集（兜底）
"""
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from coze_coding_dev_sdk import KnowledgeClient, Config
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context

from graphs.state import CodingRuleFetchInput, CodingRuleFetchOutput
from graphs.nodes._code_length import SECTION_MARKER_TPL
from graphs.nodes._coze_workflows import resolve
from graphs.nodes._workflow_runner import run_coze_workflow

logger = logging.getLogger(__name__)

# 资源库编码规则检索工作流（number_rules_search_v1：入参 lyName 检索词，出参 output）
# test/prod 共用同一版本；workflow_id 可用环境变量 CODING_RULE_WORKFLOW_ID 覆盖
CODING_RULE_WORKFLOW_ID: str = resolve("number_rules").workflow_id

# 工作区知识库编码规则数据集名称
CODING_RULES_TABLE: str = "coding_rules"
CODING_RULE_TOP_K: int = 20

# 规则正文最小长度：过滤"只有文档标题"的无效召回（如"公路工程编码规则"仅 8 字符）
MIN_RULE_TEXT_LEN: int = 30

# 需要检索的编号类型（原始记录编号不审核，无需检索）
NUMBER_TYPES: Tuple[str, ...] = ("报告编号", "委托编号", "任务编号", "样品编号")

# 领域名称 → 规则文档中的领域检索词
# 编码规则按领域分册（如委托编号：公路/水运为 14 位，水利/铁路/机场/智能为 18 位）
# 直接用领域全称检索时，知识库可能命中邻域分册，故这里做一次规范化，提高命中目标分册的概率
DOMAIN_QUERY_ALIAS: Dict[str, str] = {
    "公路工程": "公路",
    "水运工程": "水运",
    "水利工程": "水利、铁路、机场、智能领域",
    "铁路工程": "水利、铁路、机场、智能领域",
    "机场工程": "水利、铁路、机场、智能领域",
    "智能建筑": "水利、铁路、机场、智能领域",
}


def _domain_query_token(ly_name: str) -> str:
    """将领域全称转换为规则文档中的领域检索词（未命中映射时原样使用）"""
    name: str = (ly_name or "").strip()
    for full_name, token in DOMAIN_QUERY_ALIAS.items():
        if full_name in name:
            return token
    return name


def _is_rule_body(text: str) -> bool:
    """判断召回内容是否为规则正文（而非仅有文档标题）"""
    body: str = (text or "").strip()
    if len(body) < MIN_RULE_TEXT_LEN:
        return False
    # 规则正文必然包含"位"（段位/位数）描述
    return "位" in body


def _clean_table_blank_lines(text: str) -> str:
    """清理 Markdown 表格行之间的空行（知识库分块会把表格切散）"""
    lines: List[str] = [line.rstrip() for line in (text or "").splitlines()]
    cleaned: List[str] = []
    index: int = 0
    while index < len(lines):
        current: str = lines[index]
        if not current.strip():
            prev_is_row: bool = bool(cleaned) and cleaned[-1].lstrip().startswith("|")
            look_ahead: int = index + 1
            while look_ahead < len(lines) and not lines[look_ahead].strip():
                look_ahead += 1
            next_is_row: bool = (
                look_ahead < len(lines) and lines[look_ahead].lstrip().startswith("|")
            )
            if prev_is_row and next_is_row:
                index += 1
                continue
        cleaned.append(current)
        index += 1
    return "\n".join(cleaned).strip()


def _fetch_rule_from_workflow(query: str) -> str:
    """通道1：以检索词调用资源库编码规则检索工作流 number_rules_search_v1，返回规则文本

    工作流入参：lyName（检索词，必填，工作流内部按该词检索编码规则知识库）
    工作流出参：output（检索到的编码规则原文）
    """
    if not CODING_RULE_WORKFLOW_ID:
        logger.info("未配置编码规则 Workflow ID，跳过通道1")
        return ""

    keyword: str = (query or "").strip()
    if not keyword:
        logger.warning("未提供编码规则检索词，无法调用检索工作流")
        return ""

    data: Optional[Any] = run_coze_workflow(
        CODING_RULE_WORKFLOW_ID,
        {"lyName": keyword},
        cache_scope="coding_rule",
    )
    if data is None:
        logger.warning(f"编码规则 Workflow 调用失败或返回空(检索词={keyword})")
        return ""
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
    logger.info(f"编码规则 Workflow 按检索词[{keyword}]检索结果为空")
    return ""


def _fetch_rule_from_knowledge(ctx: Context, ly_name: str) -> str:
    """通道2：按领域名称检索工作区知识库 coding_rules 数据集，返回规则文本"""
    ly_name = (ly_name or "").strip()
    query = (
        f"{ly_name} 编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值"
        if ly_name
        else "编码规则 报告编号 委托编号 任务编号 样品编号 段位 长度 固定值"
    )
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
    seen: set[str] = set()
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
    rule_text = _clean_table_blank_lines("\n\n".join(parts))
    if not _is_rule_body(rule_text):
        logger.warning(f"编码规则召回文本不足（{len(rule_text)}字符），视为获取失败")
        return ""
    return rule_text


def _mentions_type(body: str, code_type: str) -> bool:
    """判断召回正文是否确实在讲该编号类型（防止知识库跨界召回后被打上错误类型标记）

    知识库检索是按语义召回的：某些分册只收录了部分编号类型（如"水利、铁路、机场、
    智能领域"只收报告/委托/样品），检索"任务编号"时可能把样品编号规则召回，
    若直接标成【任务编号】会让下游拿 24 位的样品规则去判任务编号。
    """
    text: str = body or ""
    short_name: str = code_type[:-2] if code_type.endswith("编号") else code_type
    return code_type in text or (short_name and short_name in text)


def _fetch_sections(ly_name: str) -> Tuple[str, List[str]]:
    """按四类编号分别检索并拼接为【类型】分段的规则文本

    返回 (拼接后的规则文本, 命中的编号类型列表)
    """
    sections: List[str] = []
    matched: List[str] = []
    domain_token: str = _domain_query_token(ly_name)
    for code_type in NUMBER_TYPES:
        body: str = ""
        if domain_token:
            body = _fetch_rule_from_workflow(f"{domain_token} {code_type} 编码规则")
            if body and not _is_rule_body(body):
                logger.info(f"[{code_type}] 领域专用检索仅命中标题级内容，改用通用检索")
                body = ""
            elif body and not _mentions_type(body, code_type):
                logger.info(f"[{code_type}] 领域专用检索命中其它类型规则，改用通用检索")
                body = ""
        if not body:
            body = _fetch_rule_from_workflow(f"{code_type} 编码规则")
        if not body or not _is_rule_body(body):
            logger.info(f"[{code_type}] 未检索到可用规则正文")
            continue
        if not _mentions_type(body, code_type):
            logger.warning(
                f"[{code_type}] 召回正文未提及该类型，跳过以免套用错误规则（长度不做判定）"
            )
            continue
        cleaned: str = _clean_table_blank_lines(body)
        sections.append(f"{SECTION_MARKER_TPL.format(code_type)}\n{cleaned}")
        matched.append(code_type)
        logger.info(f"[{code_type}] 规则正文召回成功，长度 {len(cleaned)}")

    return "\n\n".join(sections), matched


def coding_rule_fetch_node(
    state: CodingRuleFetchInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> CodingRuleFetchOutput:
    """
    title: 编码规则获取
    desc: 以工作流输入的领域名称(lyName)为检索词，按报告编号/委托编号/任务编号/样品编号四类分别调用资源库编码规则检索工作流（number_rules_search_v1）：先查"{领域} {类型} 编码规则"取领域专用规则，未命中再查"{类型} 编码规则"取通用规则；未命中时兜底检索工作区编码规则知识库数据集。输出按【类型】分段拼接的规则原文（含段位/长度/类型/固定值/含义与特殊情况说明），供编码审核节点按类型解析合法位数并做确定性长度校验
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
        logger.warning("工作流入参未提供领域名称(lyName)，仅检索通用编码规则")

    rule_text: str = ""
    matched_types: List[str] = []

    # 通道1：资源库工作流按「领域 + 编号类型」分别检索
    if workflow_configured:
        rule_text, matched_types = _fetch_sections(ly_name)
        if rule_text:
            rule_source = "workflow"

    # 通道2：工作区知识库兜底（无【类型】分段，长度解析会跳过，仅交大模型判语义）
    if not rule_text:
        rule_text = _fetch_rule_from_knowledge(ctx, ly_name)
        if rule_text:
            rule_source = "knowledge"

    status: Dict[str, Any] = {
        "business_type": ly_name,
        "workflow_configured": workflow_configured,
        "rule_source": rule_source,
        "matched_types": matched_types,
        "text_length": len(rule_text),
    }

    if not rule_text:
        reasons: List[str] = []
        if not workflow_configured:
            reasons.append("资源库编码规则检索Workflow未配置(CODING_RULE_WORKFLOW_ID为空)")
        else:
            reasons.append(
                f"资源库编码规则检索Workflow({CODING_RULE_WORKFLOW_ID})"
                f"按领域[{ly_name or '通用'}]未返回可用规则正文"
                f"（报告/委托/任务/样品四类均未命中或仅命中标题）"
            )
        reasons.append("工作区coding_rules知识库未检索到规则文档")
        logger.warning(f"领域[{ly_name or '未知'}]编码规则获取失败: {'; '.join(reasons)}")
        return CodingRuleFetchOutput(
            codingRulesText="",
            codingRuleStatus={**status, "failed_reasons": reasons},
        )

    logger.info(
        f"编码规则获取成功（来源: {rule_source}，命中类型: {matched_types}），长度 {len(rule_text)}"
    )
    return CodingRuleFetchOutput(codingRulesText=rule_text, codingRuleStatus=status)
