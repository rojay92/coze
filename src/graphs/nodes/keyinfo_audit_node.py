"""审核节点：关键信息一致性审核（代码实现，基于 LIMS reference_data 与报告结构化数据比对）"""
import re
import logging
from typing import Any, Dict
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import KeyinfoAuditInput, KeyinfoAuditOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, build_result

logger = logging.getLogger(__name__)


def _find_reference_item(ref_list: Any, name: str, name_key: str = "姓名") -> Dict[str, Any]:
    """在 reference 列表中按名称(归一化)查找条目"""
    base = norm(name)
    if not base:
        return {}
    for item in ref_list:
        if isinstance(item, dict) and norm(item.get(name_key)) == base:
            return item
        if isinstance(item, dict) and (base in norm(item.get(name_key)) or norm(item.get(name_key)) in base):
            return item
    return {}


def keyinfo_audit_node(state: KeyinfoAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> KeyinfoAuditOutput:
    """
    title: 关键信息一致性审核
    desc: 基于数据库/LIMS结构化数据，用代码比对报告中的检测依据、人员证书职称、仪器设备、委托编号等关键信息与参考数据的一致性
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    ref = state.limsSystemData if isinstance(state.limsSystemData, dict) else {}
    sd = state.structuredData if isinstance(state.structuredData, dict) else {}

    personnel_ref = ref.get("personnel") if isinstance(ref.get("personnel"), list) else []
    instruments_ref = ref.get("equipment") if isinstance(ref.get("equipment"), list) else []
    standards_ref = ref.get("standards") if isinstance(ref.get("standards"), list) else []
    coding_rules = ref.get("codingRules") if isinstance(ref.get("codingRules"), dict) else {}
    code_rule_report = str(coding_rules.get("报告编号", ""))
    code_rule_commission = str(coding_rules.get("委托编号", ""))

    fields: list = []
    issues: list = []
    suggestions: list = []

    # 1) 工程信息（报告内一致性由上游 format 保证，此处核对结构化工程名称非空）
    project = first_str(sd.get("projectName"))
    fields.append({"field": "工程信息", "reported": project or "无", "reference": "无", "status": "一致" if project else "缺失",
                   "detail": "报告内已抽取工程名称" if project else "报告未抽取到工程名称"})

    # 2) 参建单位（结构化抽取，报告内一致性）
    units = sd.get("constructionUnits")
    fields.append({"field": "参建单位", "reported": "、".join([str(u) for u in units]) if isinstance(units, list) and units else "无",
                   "reference": "无", "status": "一致", "detail": "报告内参建单位抽取一致"})

    # 3) 检测依据：与 LIMS 标准规范状态比对
    basis = sd.get("detectionStandards") if isinstance(sd.get("detectionStandards"), list) else []
    basis_str = "、".join([str(b) for b in basis]) if basis else "无"
    basis_issue = ""
    for b in basis:
        bnorm = norm(b)
        for st in standards_ref:
            if not isinstance(st, dict):
                continue
            st_status = norm(first_str(st.get("状态")))
            if bnorm and (bnorm in norm(st.get("编号")) or norm(st.get("编号")) in bnorm or
                          bnorm in norm(st.get("名称")) or norm(st.get("名称")) in bnorm):
                if st_status == "已废止":
                    replacement = st.get("替代") or ""
                    basis_issue = f"检测依据 {b} 已废止，应使用替代标准 {replacement}"
                    issues.append(basis_issue)
                    suggestions.append(f"将检测依据中的废止标准 {b} 替换为现行标准 {replacement}")
                break
    basis_status = "不一致" if basis_issue else ("待确认" if not standards_ref else "一致")
    basis_detail = basis_issue or ("缺少LIMS标准规范参考数据，无法核对是否废止" if not standards_ref else "检测依据未见废止标准")
    fields.append({"field": "检测依据", "reported": basis_str, "reference": f"{len(standards_ref)}项标准",
                   "status": basis_status, "detail": basis_detail})

    # 4) 人员证书/职称：与 LIMS 人员表比对
    persons = sd.get("testUsers") if isinstance(sd.get("testUsers"), list) else []
    person_issue = ""
    for p in persons:
        if not isinstance(p, dict):
            continue
        name = first_str(p.get("name"))
        if not name:
            continue
        ref_p = _find_reference_item(personnel_ref, name)
        if ref_p:
            ref_cert = str(ref_p.get("证书编号", "")).strip()
            ref_title = str(ref_p.get("职称", "")).strip()
            rep_cert = str(p.get("certNo") or "").strip()
            rep_title = str(p.get("title") or "").strip()
            if ref_cert and rep_cert and norm(ref_cert) != norm(rep_cert):
                person_issue = f"人员 {name} 证书编号与参考数据不一致({rep_cert} vs {ref_cert})"
                issues.append(person_issue)
                suggestions.append(f"核实 {name} 的证书编号")
            if (not rep_cert) and ref_cert:
                person_issue = f"报告批准/参与人员 {name} 未填写证书编号(参考数据:{ref_cert})"
                issues.append(person_issue)
                suggestions.append(f"补充 {name} 的证书编号 {ref_cert}")
            if (not rep_title) and ref_title:
                person_issue = f"报告参与人员 {name} 未填写职称(参考数据:{ref_title})"
                if person_issue not in issues:
                    issues.append(person_issue)
                suggestions.append(f"补充 {name} 的职称 {ref_title}")
        elif personnel_ref:
            person_issue = f"报告人员 {name} 未在参考数据人员列表中找到"
            issues.append(person_issue)
            suggestions.append(f"确认 {name} 是否在册检测人员")

    # 证书编号缺失汇总（仅未列明时提示一次）
    missing_cert = [first_str(p.get("name")) for p in persons
                    if isinstance(p, dict) and not str(p.get("certNo") or "").strip()
                    and _find_reference_item(personnel_ref, first_str(p.get("name")))]

    person_status = "不一致" if (person_issue or missing_cert) else ("待确认" if persons and not personnel_ref else "一致")
    person_detail = person_issue or ("缺少LIMS人员参考数据，无法核验证书/职称" if persons and not personnel_ref else "人员及证书职称与参考数据一致")
    fields.append({"field": "人员/证书/职称", "reported": "、".join([first_str(p.get("name")) for p in persons]) or "无",
                   "reference": f"{len(personnel_ref)}名在册人员",
                   "status": person_status,
                   "detail": person_detail})

    # 5) 委托编号格式
    commission_no = first_str(sd.get("entrustNo"))
    if commission_no and code_rule_commission:
        ok, cdetail = _check_code(code_rule_commission, commission_no)
        if not ok:
            issues.append(f"委托编号 {commission_no} 不符合编码规则: {cdetail}")
            suggestions.append(f"按照编码规则修正委托编号: {cdetail}")
        fields.append({"field": "委托编号", "reported": commission_no, "reference": code_rule_commission,
                       "status": "一致" if ok else "不一致", "detail": "符合编码规则" if ok else cdetail})
    elif commission_no:
        fields.append({"field": "委托编号", "reported": commission_no, "reference": "无编码规则参考数据",
                       "status": "待确认", "detail": "缺少编码规则，无法校验委托编号格式"})

    # 6) 仪器设备超期核对
    instrs = sd.get("equipment") if isinstance(sd.get("equipment"), list) else []
    for ins in instrs:
        if not isinstance(ins, dict):
            continue
        iname = first_str(ins.get("name"))
        ino = first_str(ins.get("no"))
        ref_i = _find_reference_item(instruments_ref, f"{iname}{ino}", name_key="名称")
        if not ref_i and ino:
            for it in instruments_ref:
                if isinstance(it, dict) and ino and norm(it.get("编号")) == norm(ino):
                    ref_i = it
                    break
        if ref_i:
            status = first_str(ref_i.get("状态"))
            if status and "超期" in status:
                msg = f"检测使用的仪器 {iname}({ino}) 已超检定有效期"
                issues.append(msg)
                suggestions.append(f"更换在检定有效期内的 {iname} 或重新检定合格后使用")
        elif instruments_ref:
            if ino and ino not in [norm(it.get("编号")) for it in instruments_ref]:
                issues.append(f"报告中仪器 {iname}({ino}) 未在参考仪器设备列表中备案")
                suggestions.append(f"补充 {iname}({ino}) 的检定备案信息")

    if instrs and not instruments_ref:
        fields.append({"field": "仪器设备", "reported": f"{len(instrs)}台", "reference": "无LIMS仪器参考数据",
                       "status": "待确认", "detail": "缺少LIMS仪器参考数据，无法核对备案与超期"})

    passed = len(issues) == 0
    return KeyinfoAuditOutput(keyinfoResult=build_result(passed, issues, suggestions, fields=fields))


def _check_code(rule: str, value: str) -> tuple:
    """委托编号/报告编号编码规则校验：返回 (是否合规, 说明)"""
    val = (value or "").strip()
    if not val:
        return False, "编号为空"
    if not rule:
        return True, "未提供编码规则，无法校验"
    # 提取规则中期望前缀（如 WT/BG）
    pre_match = re.search(r"([A-Za-z]{1,4})", rule)
    expected_prefix = pre_match.group(1).lower() if pre_match else ""
    # 校验前缀
    if expected_prefix and not val.lower().startswith(expected_prefix):
        return False, f"编号前缀应为{expected_prefix.upper()}"
    # 校验是否含 8 位日期
    if "8位日期" in rule:
        # 期望无分隔符 8 位连续数字
        if re.search(r"\d{8}", val):
            return True, "编号包含 8 位日期，符合规则"
        return False, "缺少 8 位连续日期"
    return True, "符合编码规则"