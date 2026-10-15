"""审核节点：编码规则审核（代码实现，基于 LIMS 编码规则对各类编号进行格式校验）"""
import logging
import re
from typing import Any, List, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import CodingAuditInput, CodingAuditOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result

logger = logging.getLogger(__name__)


def coding_audit_node(state: CodingAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> CodingAuditOutput:
    """
    title: 编码规则审核
    desc: 基于LIMS编码规则，用代码校验报告编号、委托编号、样品编号的格式(前缀/位数/日期等)是否符合规则
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    ref = state.lims_reference_data if isinstance(state.lims_reference_data, dict) else {}
    sd = state.structured_data if isinstance(state.structured_data, dict) else {}
    osd = state.original_record_structured_data if isinstance(state.original_record_structured_data, dict) else {}

    rules = ref.get("编码规则") if isinstance(ref.get("编码规则"), dict) else {}
    rule_report = str(rules.get("报告编号", ""))
    rule_commission = str(rules.get("委托编号", ""))
    rule_sample = str(rules.get("样品编号", ""))

    issues: list = []
    suggestions: list = []
    checks: list = []

    # 各类编号采集
    no_report = first_str(sd.get("报告编号"))
    no_commission = first_str(sd.get("委托编号"), osd.get("委托编号"))
    no_sample = first_str(sd.get("样品编号"), osd.get("样品编号"))

    candidates = [
        ("报告编号", no_report, rule_report),
        ("委托编号", no_commission, rule_commission),
        ("样品编号", no_sample, rule_sample),
    ]
    for label, value, rule in candidates:
        if not value:
            checks.append({"编号类型": label, "编号": "无", "status": "缺失", "detail": f"未解析到{label}"})
            issues.append(f"未解析到{label}")
            suggestions.append(f"补充报告的{label}后重新审核")
            continue
        ok, detail = _check_code(rule, str(value))
        checks.append({"编号类型": label, "编号": str(value), "status": "一致" if ok else "不一致", "detail": detail})
        if not ok:
            issues.append(f"{label} {value} 不符合编码规则: {detail}")
            suggestions.append(f"按编码规则修正{label}: {detail}")

    passed = len(issues) == 0
    return CodingAuditOutput(coding_result=build_result(passed, issues, suggestions, checks=checks))


def _check_code(rule: str, value: str) -> tuple:
    val = (value or "").strip()
    if not val:
        return False, "编号为空"
    if not rule:
        return True, "未提供编码规则，无法校验"
    # 前缀
    pre_match = re.search(r"([A-Za-z]{1,4})", rule)
    expected_prefix = pre_match.group(1).lower() if pre_match else ""
    if expected_prefix and not val.lower().startswith(expected_prefix):
        return False, f"编号前缀应为{expected_prefix.upper()}"
    # 8 位日期
    if "8位" in rule or "日期" in rule:
        if not re.search(r"\d{8}", val):
            return False, "编号应包含8位日期(YYYYMMDD)"
    # 总长度要求（若规则标明 位数）
    len_match = re.search(r"(\d{2,3})\s*位", rule)
    if len_match:
        expect_len = int(len_match.group(1))
        if len(val) != expect_len:
            return False, f"编号长度应为{expect_len}位,当前{len(val)}位"
    return True, "符合编码规则"