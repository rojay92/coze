"""审核节点：仪器设备审核（代码实现，基于 LIMS 检定有效期与检测日期比对）"""
import logging
from datetime import date, datetime
from typing import Any, List, Dict, Optional
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import InstrumentAuditInput, InstrumentAuditOutput
from graphs.nodes._audit_utils import load_json, norm, first_str, parse_date, build_result, safe_list

logger = logging.getLogger(__name__)


def instrument_audit_node(state: InstrumentAuditInput, config: RunnableConfig, runtime: Runtime[Context]) -> InstrumentAuditOutput:
    """
    title: 仪器设备审核
    desc: 基于LIMS仪器检定有效期(至)与检测日期比对判断是否超期，并核对仪器适用范围与检测标准的适配性
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    ref = state.limsInstrumentData if isinstance(state.limsInstrumentData, dict) else {}
    sd = state.reportData if isinstance(state.reportData, dict) else {}
    osd = state.originRecordData if isinstance(state.originRecordData, dict) else {}

    instruments_ref = ref.get("equipment") if isinstance(ref.get("equipment"), list) else []

    issues: list = []
    suggestions: list = []
    checks: list = []

    # 检测日期：优先原记录，其次报告
    detect_date_str = first_str(osd.get("testDate"), sd.get("testDate"))
    report_date_str = first_str(sd.get("reportDate"))
    today = datetime.now().date()
    detect_dt = parse_date(detect_date_str)
    key_date = detect_dt or today

    # 报告/原记录中使用的仪器（兼容 name/no 与 equipmentName/equipmentNo 两种键；空项跳过）
    used_instruments: List[Dict[str, Any]] = []
    for src, label in ((sd.get("equipment"), "报告"), (osd.get("equipment"), "原记录"), (state.equipmentList, "原记录仪器清单")):
        items = src if isinstance(src, list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            iname = first_str(it.get("name"), it.get("equipmentName"))
            ino = first_str(it.get("no"), it.get("equipmentNo"))
            if not iname and not ino:
                continue  # 跳过空仪器项，避免误报「()未备案」
            used_instruments.append({"name": iname, "no": ino, "source": label})

    if not used_instruments:
        issues.append("未能从报告/原始记录中解析出检测使用的仪器设备")
        suggestions.append("补充检测所用仪器设备信息后重新审核")

    seen = set()
    for ins in used_instruments:
        iname = ins["name"]
        ino = ins["no"]
        key = f"{norm(iname)}|{norm(ino)}"
        if key in seen:
            continue
        seen.add(key)
        ref_i = _find_instrument(instruments_ref, iname, ino)
        if not ref_i:
            if not instruments_ref:
                # 无 LIMS 仪器参考数据时不做「未备案」判定，降级为待确认，避免误报
                checks.append({"instrument": f"{iname}({ino})", "source": ins["source"],
                               "status": "待确认", "detail": "缺少LIMS仪器参考数据，无法核对备案"})
                continue
            checks.append({"instrument": f"{iname}({ino})", "source": ins["source"],
                           "status": "未备案", "detail": "未在LIMS仪器设备表中找到该仪器"})
            issues.append(f"{ins['source']}使用仪器 {iname}({ino}) 未在参考仪器设备列表中备案")
            suggestions.append(f"补充 {iname}({ino}) 的检定备案及有效期信息")
            continue

        expire_str = first_str(ref_i.get("measureValidityDate"), ref_i.get("检定有效期至"), ref_i.get("有效期至"))
        status = first_str(ref_i.get("measureStatus"), ref_i.get("状态"))
        scope = str(ref_i.get("适用范围") or "")
        expire_dt = parse_date(expire_str)
        over = False
        detail = "在检定有效期内，仪器可用"
        if expire_dt is not None:
            if key_date is not None and expiring(expire_dt, key_date):
                over = True
                detail = f"检测日期/当前日期已超过检定有效期(有效期至:{expire_str})"
            elif today is not None and expiring(expire_dt, today):
                over = True
                detail = f"仪器当前已超过检定有效期(有效期至:{expire_str})"
        if status and "超期" in status:
            over = True
            detail = f"LIMS标记仪器状态为超期(有效期至:{expire_str})"
        if not expire_str and not scope and not status:
            detail = "LIMS无仪器有效期信息，无法判断超期，请人工复核"

        if over:
            issues.append(f"仪器 {iname}({ino}) {detail}")
            suggestions.append(f"更换在检定有效期内的 {iname} 或送检检定合格后再用于检测")
        checks.append({"instrument": f"{iname}({ino})", "source": ins["source"],
                       "status": "超期" if over else "在有效期", "detail": detail})

    # 适配性：仪器适用范围 vs 检测标准（若适用范围内有明确标准且与检测依据不符则提示）
    basis = safe_list(sd.get("detectionStandards"))
    for ins in used_instruments:
        ref_i = _find_instrument(instruments_ref, ins["name"], ins["no"])
        if not ref_i or not ins["name"]:
            continue
        scope = str(ref_i.get("适用范围") or ref_i.get("适用标准") or "")
        if not scope:
            continue
        for b in basis:
            bnorm = norm(b)
            if bnorm and bnorm not in norm(scope) and norm(scope) not in bnorm and scope not in ("", "通用"):
                checks.append({"instrument": f"{ins['name']}({ins['no']})", "source": ins["source"],
                               "status": "待确认", "detail": f"检测依据 {b} 可能超出仪器适用范围 {scope}"})
                issues.append(f"检测依据 {b} 与仪器 {ins['name']} 适用范围 {scope} 可能不匹配")
                suggestions.append(f"确认 {ins['name']} 是否适用于 {b} 检测项目")
                break

    passed = len(issues) == 0
    return InstrumentAuditOutput(instrumentResult=build_result(passed, issues, suggestions, checks=checks))


def _find_instrument(ref_list: List[Any], name: str, no: str) -> Dict[str, Any]:
    """按编号(优先)或名称在参考仪器表中查找（兼容 LIMS 英文键 equipmentCode/equipmentName 与中文键 编号/名称）"""
    if no:
        for it in ref_list:
            if not isinstance(it, dict):
                continue
            code = first_str(it.get("equipmentCode"), it.get("编号"))
            if code and norm(code) == norm(no):
                return it
    if name:
        for it in ref_list:
            if not isinstance(it, dict):
                continue
            nm = first_str(it.get("equipmentName"), it.get("名称"))
            if nm and norm(nm) == norm(name):
                return it
    return {}


def _as_date(value: Any) -> Optional[date]:
    """统一为 datetime.date，避免 date 与 datetime 比较触发 TypeError"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def expiring(expire_dt: Any, ref_dt: Any) -> bool:
    """判断参考日期是否晚于报废日期(超期)"""
    expire_day = _as_date(expire_dt)
    ref_day = _as_date(ref_dt)
    if expire_day is None or ref_day is None:
        return False
    return ref_day > expire_day