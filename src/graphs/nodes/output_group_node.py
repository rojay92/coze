"""输出分组节点：把扁平审核结果收拢成报告 / 原始记录 / 委托单三个分组

工作流原先把 20 个审核结论平铺在输出上，现按命名规则归为三组（方案 A：结构重构）：
- 「rpt 开头 + Audit 结尾」 → rptReview
- 「origin 开头 + Audit 结尾」 → originReview
- 「entrust 开头 + Audit 结尾」 → entrustReview
其余无分组归属的字段（totalResult / InvalidRpt / InvalidOrigin）保留在顶层。

注意：rptDataAudit（报告结果一致性审核）暂时不纳入 rptReview 分组输出，
仍由汇总节点计算并保存在全局状态中，后续确认需要时再加回。
"""
import json
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import (
    EntrustReviewGroup,
    OriginReviewGroup,
    OutputGroupInput,
    OutputGroupOutput,
    RptReviewGroup,
)


def _as_json_text(raw: Any) -> str:
    """把 dict 型审核结果统一序列化为 JSON 字符串（空值返回空串，与其它审核变量契约一致）"""
    if not isinstance(raw, dict) or not raw:
        return ""
    try:
        return json.dumps(raw, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""


def output_group_node(
    state: OutputGroupInput,
    config: RunnableConfig,
    runtime: Runtime[Context],
) -> OutputGroupOutput:
    """
    title: 输出分组
    desc: 把汇总节点产出的扁平审核结果按「报告审核 / 原始记录审核 / 委托单审核」三组收拢，作为工作流最终输出结构，不改变任何审核结论
    """
    rpt_review = RptReviewGroup(
        rptCoverAudit=state.rptCoverAudit,
        rptNoAudit=state.rptNoAudit,
        rptStdAudit=state.rptStdAudit,
        rptDateAudit=state.rptDateAudit,
        rptContextAudit=state.rptContextAudit,
        rptDevAudit=state.rptDevAudit,
        rptQualificationAudit=_as_json_text(state.rptQualificationAudit),
    )
    origin_review = OriginReviewGroup(
        originNoAudit=state.originNoAudit,
        originStdAudit=state.originStdAudit,
        originContextAudit=state.originContextAudit,
        originDevAudit=state.originDevAudit,
        originJudgAudit=state.originJudgAudit,
        originTepAudit=state.originTepAudit,
        originDateAudit=state.originDateAudit,
    )
    entrust_review = EntrustReviewGroup(
        entrustContextAudit=state.entrustContextAudit,
        entrustParamAudit=state.entrustParamAudit,
        entrustSampleAudit=state.entrustSampleAudit,
    )

    return OutputGroupOutput(
        rptReview=rpt_review,
        originReview=origin_review,
        entrustReview=entrust_review,
    )
