"""审核结果网页展示节点：将审核汇总结果渲染为网页应用并上传对象存储"""
import os
import re
import json
import html
import logging
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from coze_coding_dev_sdk.s3 import S3SyncStorage
from storage.database.supabase_client import get_supabase_client
from graphs.state import ReportWebviewInput, ReportWebviewOutput
from tools.env_condition_extract import env_audit_parts, to_dicts
from tools.std_basis import detection_basis as report_detection_basis, judg_branch

logger = logging.getLogger(__name__)


def _safe_get(data: Dict[str, Any], key: str, default: Any = "") -> Any:
    """安全获取字典字段"""
    if not isinstance(data, dict):
        return default
    return data.get(key, default)


def _esc(value: Any) -> str:
    """转义 HTML 特殊字符"""
    return html.escape(str(value) if value is not None else "")


def _render_category_card(name: str, cat: Dict[str, Any]) -> str:
    """渲染单个大类审核结果卡片"""
    cat_status = str(_safe_get(cat, "status", "") or "").strip()
    if not cat_status:
        cat_status = "通过" if bool(_safe_get(cat, "passed", False)) else "不通过"
    if cat_status == "通过":
        badge = '<span class="badge pass">通过</span>'
    elif cat_status == "待确认":
        badge = '<span class="badge warn">待确认</span>'
    else:
        badge = '<span class="badge fail">不通过</span>'
    issues: List[str] = _safe_get(cat, "issues", [])
    pending: List[str] = _safe_get(cat, "pending", [])
    sub_dims: Dict[str, Any] = _safe_get(cat, "sub_dimensions", {})

    sub_items = []
    for dim_name, dim_status in sub_dims.items():
        if isinstance(dim_status, bool):
            status_text = "通过" if dim_status else "不通过"
        else:
            status_text = str(dim_status or "").strip() or "未执行"
        if status_text == "通过":
            dim_badge = '<span class="sub-pass">● 通过</span>'
        elif status_text == "不通过":
            dim_badge = '<span class="sub-fail">● 不通过</span>'
        elif status_text == "跳过":
            dim_badge = '<span class="sub-skip">● 跳过</span>'
        elif status_text == "待确认":
            dim_badge = '<span class="sub-warn">● 待确认</span>'
        else:
            dim_badge = f'<span class="sub-warn">● {_esc(status_text)}</span>'
        sub_items.append(f'<div class="sub-dim"><span class="sub-name">{_esc(dim_name)}</span>{dim_badge}</div>')

    issue_items = []
    for issue in issues:
        issue_items.append(f'<li class="issue-item">{_esc(issue)}</li>')

    pending_items_html = []
    for item in pending:
        pending_items_html.append(f'<li class="pending-item">{_esc(item)}</li>')

    sub_html = "\n".join(sub_items) if sub_items else '<div class="empty">无子维度信息</div>'
    issue_html = "\n".join(issue_items) if issue_items else '<div class="empty">无问题</div>'
    pending_html = "\n".join(pending_items_html) if pending_items_html else '<div class="empty">无待确认事项</div>'

    return f"""
    <div class="category-card">
      <div class="category-header">
        <h3>{_esc(name)}</h3>
        {badge}
      </div>
      <div class="section">
        <h4>子维度</h4>
        {sub_html}
      </div>
      <div class="section">
        <h4>问题列表（{len(issues)}）</h4>
        <ul class="issue-list">{issue_html}</ul>
      </div>
      <div class="section">
        <h4>待确认事项（{len(pending)}）</h4>
        <ul class="pending-list">{pending_html}</ul>
      </div>
    </div>
    """


_PASS_WORDS = ("通过", "一致", "合规", "已通过", "正常")
_FAIL_WORDS = ("不通过", "不一致", "不合规", "无效", "超期", "异常")
_WARN_WORDS = ("待确认", "无法判定", "需确认", "待核实", "跳过")

# 环境条件（温湿度）审核结果字段：结构为对象数组，需专用解析
_ENV_FIELD = "originTepAudit"

# 判定依据审核结果字段：结构为对象，按有无原始记录归属不同子维度
_JUDG_FIELD = "originJudgAudit"
_DIM_RECORD_NAME = "原始记录一致性审核"
_DIM_STANDARD_NAME = "标准适配及废止审核"

# 子维度定义：(维度名, 状态来源字段, 问题来源字段)
_DIM_GROUPS: List[tuple] = [
    (
        "基础信息审核",
        [
            ("封面内容审核", ["rptCoverAudit"], ["rptCoverAudit"]),
            (
                "文档内容格式审核",
                ["rptContentAudit", "originContextAudit"],
                ["rptContentAudit", "originContextAudit"],
            ),
            ("上下文一致性审核", ["rptContextAudit"], ["rptContextAudit"]),
        ],
    ),
    (
        "多源数据审核",
        [
            ("委托单一致性审核", ["entrustAudit"], ["entrustAudit"]),
            (
                "原始记录一致性审核",
                [_ENV_FIELD],
                [_ENV_FIELD],
            ),
            ("日期逻辑审核", ["rptDateAudit"], ["DateAudit"]),
            ("报告结果一致性审核", ["rptDataAudit"], ["rptDataAudit"]),
        ],
    ),
    (
        "合规性审核",
        [
            ("编码合规审核", ["rptNoAudit", "originNoAudit"], ["rptNoAudit", "originNoAudit"]),
            ("仪器适配与超期审核", ["originDevAudit", "rptDevAudit"], ["originDevAudit", "rptDevAudit"]),
            ("标准适配及废止审核", ["originStdAudit", "rptStdAudit"], ["originStdAudit", "rptStdAudit"]),
        ],
    ),
    (
        "资质审核",
        [
            ("检测项目与参数资质范围审核", ["InvalidQual"], []),
        ],
    ),
]

_ISSUE_LIST_KEYS = (
    "comparisons",
    "non_compliant_items",
    "rules",
    "instrument_review",
    "standard_review",
    "details",
)


def _load_json(raw: Any) -> Any:
    """将 JSON 字符串安全解析为 Python 对象，失败返回 None"""
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _text_status(text: str) -> str:
    """文本结论归一为 通过/不通过/待确认"""
    content = (text or "").strip()
    if not content:
        return ""
    for word in _FAIL_WORDS:
        if word in content:
            return "不通过"
    for word in _PASS_WORDS:
        if word in content:
            return "通过"
    for word in _WARN_WORDS:
        if word in content:
            return "待确认"
    return ""


def _status_of(raw: Any) -> str:
    """解析单个输出字段的审核状态"""
    payload = _load_json(raw)
    if isinstance(payload, dict):
        # 入参声明无封面等场景：显式标记 skipped，展示为「跳过」而非「待确认」
        if payload.get("skipped") is True:
            return "跳过"
        status_raw = payload.get("status")
        status_text = str(status_raw).strip() if status_raw is not None else ""
        if status_text in ("1", "0"):
            return "通过" if status_text == "1" else "不通过"
        normalized = _text_status(status_text)
        if normalized:
            return normalized
        if str(payload.get("matched", "")).strip() in ("一致", "不一致"):
            return "通过" if payload.get("matched") == "一致" else "不通过"
        if payload:
            return _text_status(
                " ".join(
                    [str(payload.get("summary", "")), str(payload.get("overall_summary", ""))]
                )
            )
    if isinstance(payload, list):
        return ""
    return _text_status(str(raw or ""))


def _worst_status(status_list: List[str]) -> str:
    """多个状态合并，取最严重：不通过 > 待确认 > 跳过 > 通过"""
    usable = [s for s in status_list if s]
    if not usable:
        return ""
    if "不通过" in usable:
        return "不通过"
    if "待确认" in usable:
        return "待确认"
    if all(status == "跳过" for status in usable):
        return "跳过"
    return "通过"


def _pending_of(raw: Any) -> List[str]:
    """从审核结果字段中提取待确认原因（数据未取到/无法比对，不计入问题）"""
    payload = _load_json(raw)
    if not isinstance(payload, dict):
        return []
    if _status_of(payload) != "待确认":
        return []
    for key in ("reason", "overall_summary", "summary", "tsummary"):
        text = str(payload.get(key, "") or "").strip()
        if text:
            return [text]
    return []


def _issues_of(raw: Any) -> List[str]:
    """从审核结果字段中提取问题清单（仅取判定为不通过/不一致的条目）"""
    payload = _load_json(raw)
    if isinstance(payload, list):
        return [str(item).strip() for item in payload if str(item).strip()]
    if not isinstance(payload, dict):
        text = str(raw or "").strip()
        if text and _text_status(text) == "不通过":
            return [text]
        return []

    issues: List[str] = []
    for key in _ISSUE_LIST_KEYS:
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                if isinstance(item, str) and item.strip():
                    issues.append(item.strip())
                continue
            raw_verdict: Any = item.get("status", item.get("match", ""))
            if isinstance(raw_verdict, bool):
                verdict = "不通过" if raw_verdict is False else "通过"
            else:
                verdict = str(raw_verdict).strip()
            if not verdict:
                verdict = str(item.get("calibration_status", item.get("orgStd_status", ""))).strip()
            if not verdict and str(item.get("adapt", "")).strip() == "不适配":
                verdict = "不通过"
            if _text_status(verdict) != "不通过":
                continue
            detail = str(
                item.get("summary", item.get("Summary", item.get("value", item.get("note", ""))))
            ).strip()
            name = str(item.get("dimension", item.get("field", ""))).strip()
            if not name:
                test_item = str(item.get("testItem", "")).strip()
                sample = str(item.get("sample", "")).strip()
                if test_item:
                    name = f"{test_item}（样品{sample}）" if sample else test_item
            if name and detail:
                issues.append(f"{name}：{detail}")
            elif detail:
                issues.append(detail)
            elif name:
                issues.append(name)

    if not issues:
        overall = str(
            payload.get("summary", payload.get("overall_summary", payload.get("tsummary", "")))
        ).strip()
        if _status_of(raw) == "不通过" and overall:
            issues.append(overall)
    return issues


def _field_status(state: ReportWebviewInput, field: str) -> str:
    """取字段状态：originTepAudit 为对象数组，走专用解析"""
    raw = getattr(state, field, "")
    if field == _ENV_FIELD:
        items = raw if isinstance(raw, list) else []
        _, _, status = env_audit_parts(items)
        return "待确认" if status == "需确认" else status
    return _status_of(raw)


def _field_issues(state: ReportWebviewInput, field: str) -> List[str]:
    """取字段问题清单：originTepAudit 为对象数组，走专用解析"""
    raw = getattr(state, field, "")
    if field == _ENV_FIELD:
        items = raw if isinstance(raw, list) else []
        issues, _, _ = env_audit_parts(items)
        return issues
    return _issues_of(raw)


def _field_pending(state: ReportWebviewInput, field: str) -> List[str]:
    """取字段待确认原因：originTepAudit 为对象数组，走专用解析"""
    raw = getattr(state, field, "")
    if field == _ENV_FIELD:
        items = raw if isinstance(raw, list) else []
        _, pending, _ = env_audit_parts(items)
        return pending
    return _pending_of(raw)


def _judg_extra(payload: Dict[str, Any]) -> Dict[str, List[Any]]:
    """把判定依据审核结果转成「目标子维度 -> (状态, 问题, 待确认)」映射"""
    if not isinstance(payload, dict) or not payload:
        return {}
    status_text: str = str(payload.get("status", "") or "").strip()
    matched: str = str(payload.get("matched", "") or "").strip()
    summary: str = str(payload.get("summary", "") or "").strip()
    status: str = ""
    if status_text == "通过":
        status = "通过"
    elif status_text == "不通过":
        status = "不通过"
    elif status_text in ("无法判定", "待确认"):
        status = "待确认"
    if not status:
        return {}
    issues: List[str] = []
    pending: List[str] = []
    detail: str = summary or matched or "未通过"
    if status == "不通过":
        issues.append(f"判定依据：{detail}")
    elif status == "待确认":
        pending.append(f"判定依据：{detail}")
    target: str = _DIM_RECORD_NAME if judg_branch(payload) == "origin" else _DIM_STANDARD_NAME
    return {target: [status, issues, pending]}


def _build_view_model(state: ReportWebviewInput) -> Dict[str, Any]:
    """由汇总输出字段重建网页渲染所需的数据模型（替代原 finalReport）"""
    categories: Dict[str, Any] = {}
    total_issues: List[str] = []
    raw_judg: Any = _load_json(state.originJudgAudit)
    judg_payload: Dict[str, Any] = raw_judg if isinstance(raw_judg, dict) else {}
    judg_extra: Dict[str, List[Any]] = _judg_extra(judg_payload)

    for cat_name, dims in _DIM_GROUPS:
        sub_dimensions: Dict[str, str] = {}
        cat_issues: List[str] = []
        cat_pending: List[str] = []
        for dim_name, status_fields, issue_fields in dims:
            status_list: List[str] = []
            for field in status_fields:
                status_list.append(_field_status(state, field))
            extra: List[Any] = judg_extra.get(dim_name, [])
            if extra:
                status_list.append(str(extra[0]))
            dim_status = _worst_status(status_list)
            if not dim_status:
                continue

            dim_issues: List[str] = []
            for field in issue_fields:
                for issue in _field_issues(state, field):
                    if issue not in dim_issues:
                        dim_issues.append(issue)
            if extra:
                for issue in extra[1]:
                    if issue not in dim_issues:
                        dim_issues.append(issue)
            if dim_status == "不通过" and not dim_issues:
                dim_issues.append(f"{dim_name}未通过")

            # 待确认：透出「为什么不审」的原因（数据未取到/无法比对）
            if dim_status == "待确认":
                for field in status_fields:
                    for note in _field_pending(state, field):
                        if note not in cat_pending:
                            cat_pending.append(f"{dim_name}：{note}" if dim_name else note)
                if extra:
                    for note in extra[2]:
                        if note not in cat_pending:
                            cat_pending.append(f"{dim_name}：{note}" if dim_name else note)

            sub_dimensions[dim_name] = dim_status
            for issue in dim_issues:
                cat_issues.append(issue)
                total_issues.append(f"[{cat_name}] {issue}")

        if cat_issues:
            cat_status = "不通过"
        elif any(status == "待确认" for status in sub_dimensions.values()):
            cat_status = "待确认"
        elif sub_dimensions:
            cat_status = "通过"
        else:
            cat_status = "未执行"
        categories[cat_name] = {
            "passed": cat_status == "通过",
            "status": cat_status,
            "issues": cat_issues,
            "pending": cat_pending,
            "sub_dimensions": sub_dimensions,
        }

    cat_statuses: List[str] = [str(cat.get("status", "")) for cat in categories.values()]
    if "不通过" in cat_statuses:
        overall_status = "不通过"
    elif "待确认" in cat_statuses:
        overall_status = "待确认"
    elif cat_statuses and all(status == "通过" for status in cat_statuses):
        overall_status = "通过"
    else:
        overall_status = "待确认"
    conclusion_source = str(state.rptResult or "").strip()
    conclusion = re.sub(r"（共\s*\d+\s*项问题）", "", conclusion_source).strip() or conclusion_source

    return {
        "overall_passed": overall_status == "通过",
        "overall_status": overall_status,
        "conclusion": conclusion,
        "categories": categories,
        "total_issues": len(total_issues),
        "issues": total_issues,
        "detection_basis": report_detection_basis(state.reportData, state.reportText),
        "env_condition": to_dicts(getattr(state, _ENV_FIELD, [])),
        "judg_audit": judg_payload,
        "result_compare": _result_compare_items(state.rptDataAudit),
    }


def _env_badge(status: str) -> str:
    """环境条件条目的状态徽标"""
    if status == "通过":
        return '<span class="badge pass">通过</span>'
    if status == "不通过":
        return '<span class="badge fail">不通过</span>'
    return '<span class="badge warn">需确认</span>'


def _result_compare_items(raw: Any) -> Dict[str, Any]:
    """解析报告结果一致性审核结果，返回对照明细与是否有原始记录"""
    payload = _load_json(raw)
    if not isinstance(payload, dict):
        return {"items": [], "summary": "", "status": "", "has_origin": False}
    raw_details = payload.get("details")
    items: List[Dict[str, Any]] = (
        [item for item in raw_details if isinstance(item, dict)] if isinstance(raw_details, list) else []
    )
    has_origin: bool = any(str(item.get("orgResult", "") or "").strip() for item in items)
    return {
        "items": items,
        "summary": str(payload.get("summary", "") or "").strip(),
        "status": str(payload.get("status", "") or "").strip(),
        "has_origin": has_origin,
    }


def _result_badge(match_value: Any) -> str:
    """结果一致性徽标"""
    if match_value is True or str(match_value).strip() in ("true", "True", "一致"):
        return '<span class="badge pass">一致</span>'
    return '<span class="badge fail">不一致</span>'


def _render_result_section(result_payload: Dict[str, Any]) -> str:
    """渲染「检测结果一致性」明细表（有原始记录做两侧比对，无原始记录做重算符合性）"""
    items: List[Dict[str, Any]] = [
        item for item in (result_payload.get("items") or []) if isinstance(item, dict)
    ]
    if not items:
        return (
            '<section class="overall-issues">'
            "<h2>检测结果一致性审核</h2>"
            '<div class="empty">未抽取到可比的检测结果行（按通过处理）</div>'
            "</section>"
        )

    has_origin: bool = bool(result_payload.get("has_origin"))
    rows: List[str] = []
    for item in items:
        org_cell = f"<td>{_esc(item.get('orgResult') or '-')}</td>" if has_origin else ""
        rows.append(
            "<tr>"
            f"<td>{_esc(item.get('sample') or '-')}</td>"
            f"<td>{_esc(item.get('testItem') or '-')}</td>"
            f"{org_cell}"
            f"<td>{_esc(item.get('rptResult') or '-')}</td>"
            f"<td>{_result_badge(item.get('match'))}</td>"
            f"<td>{_esc(item.get('note') or '-')}</td>"
            "</tr>"
        )

    title_suffix: str = "有原始记录：报告 vs 原始记录" if has_origin else "无原始记录：报告结果 vs 重新计算"
    org_head: str = "<th>原始记录结果</th>" if has_origin else ""
    summary: str = str(result_payload.get("summary", "") or "").strip()
    summary_html: str = f'<h4>审核结论</h4><div class="empty">{_esc(summary)}</div>' if summary else ""
    return f"""
    <section class="overall-issues">
      <h2>检测结果一致性审核（{len(items)} 项 · {_esc(title_suffix)}）</h2>
      <div class="table-wrap">
        <table class="env-table">
          <thead>
            <tr>
              <th>样品编号</th>
              <th>检测项目</th>
              {org_head}
              <th>报告结果</th>
              <th>是否一致</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            {"".join(rows)}
          </tbody>
        </table>
      </div>
      {summary_html}
    </section>
    """


def _render_env_section(env_items: List[Dict[str, Any]]) -> str:
    """渲染环境条件（温湿度）审核明细表"""
    if not env_items:
        return (
            '<section class="overall-issues">'
            "<h2>环境条件（温度/湿度）审核</h2>"
            '<div class="empty">未获取到原始记录温湿度数据，本次未进行环境条件判定</div>'
            "</section>"
        )

    def _num(value: Any) -> str:
        if value is None or value == "":
            return "-"
        return str(value)

    def _range(lower: Any, upper: Any) -> str:
        low = None if lower is None or lower == "" else lower
        high = None if upper is None or upper == "" else upper
        if low is None and high is None:
            return "-"
        if low is None:
            return f"≤ {high}"
        if high is None:
            return f"≥ {low}"
        return f"{low} ~ {high}"

    rows: List[str] = []
    for item in env_items:
        rows.append(
            "<tr>"
            f"<td>{_esc(item.get('file_name') or '-')}</td>"
            f"<td>{_env_badge(str(item.get('status') or ''))}</td>"
            f"<td>{_esc(item.get('temp_required') or '-')}</td>"
            f"<td>{_esc(_num(item.get('temp_actual')))}</td>"
            f"<td>{_esc(_range(item.get('temp_lower_limit'), item.get('temp_upper_limit')))}</td>"
            f"<td>{_esc(item.get('temp_match') or '未判定')}</td>"
            f"<td>{_esc(item.get('humidity_required') or '-')}</td>"
            f"<td>{_esc(_num(item.get('humidity_actual')))}</td>"
            f"<td>{_esc(_range(item.get('humidity_lower_limit'), item.get('humidity_upper_limit')))}</td>"
            f"<td>{_esc(item.get('humidity_match') or '未判定')}</td>"
            f"<td>{_esc(item.get('standard_source') or '-')}</td>"
            "</tr>"
        )

    detail_rows: List[str] = []
    for item in env_items:
        for label, summary_key in (("温度", "temp_summary"), ("湿度", "humidity_summary")):
            summary = str(item.get(summary_key) or "").strip()
            if not summary:
                continue
            file_name = str(item.get("file_name") or "-")
            detail_rows.append(f'<li class="issue-item">{_esc(f"{file_name}｜{label}：{summary}")}</li>')
    detail_html = (
        '<ul class="issue-list">' + "".join(detail_rows) + "</ul>"
        if detail_rows
        else '<div class="empty">无温湿度判定异常说明</div>'
    )

    rows_html: str = "".join(rows)
    return f"""
    <section class="overall-issues">
      <h2>环境条件（温度/湿度）审核（{len(env_items)} 份原始记录）</h2>
      <div class="table-wrap">
        <table class="env-table">
          <thead>
            <tr>
              <th>原始记录文件</th>
              <th>结论</th>
              <th>温度要求（原文）</th>
              <th>实测温度(℃)</th>
              <th>温度允许区间</th>
              <th>温度判定</th>
              <th>湿度要求（原文）</th>
              <th>实测湿度(%RH)</th>
              <th>湿度允许区间</th>
              <th>湿度判定</th>
              <th>依据条款位置</th>
            </tr>
          </thead>
          <tbody>
            {rows_html}
          </tbody>
        </table>
      </div>
      <h4>判定说明</h4>
      {detail_html}
    </section>
    """


def _render_judg_section(payload: Dict[str, Any]) -> str:
    """渲染判定依据审核明细（有原始记录：两侧比对；无原始记录：适配性/有效性）"""
    if not isinstance(payload, dict) or not payload:
        return (
            '<section class="overall-issues">'
            "<h2>判定依据审核</h2>"
            '<div class="empty">未获取到判定依据审核结果，本次未进行判定依据判定</div>'
            "</section>"
        )

    status: str = str(payload.get("status", "") or "").strip()
    matched: str = str(payload.get("matched", "") or "").strip()
    summary: str = str(payload.get("summary", "") or "").strip()
    org_judg: str = str(payload.get("orgJudg", "") or "").strip() or "-"
    rpt_judg: str = str(payload.get("rptJudg", "") or "").strip() or "-"
    badge_class: str = "warn"
    if status == "通过":
        badge_class = "pass"
    elif status == "不通过":
        badge_class = "fail"
    status_badge_html: str = f'<span class="badge {badge_class}">{_esc(status or "未判定")}</span>'
    branch: str = judg_branch(payload)
    org_label: str = "原始记录判定依据" if branch == "origin" else "原始记录"
    rows: str = (
        f"<tr><td>{_esc(org_label)}</td><td>{_esc(org_judg)}</td></tr>"
        f"<tr><td>报告判定依据</td><td>{_esc(rpt_judg)}</td></tr>"
        f"<tr><td>比对/适配结论</td><td>{_esc(matched or '-')}</td></tr>"
        f"<tr><td>审核结论</td><td>{status_badge_html}</td></tr>"
        f"<tr><td>说明</td><td>{_esc(summary or '-')}</td></tr>"
    )
    return (
        '<section class="overall-issues">'
        "<h2>判定依据审核</h2>"
        '<table class="env-table"><tbody>'
        f"{rows}"
        "</tbody></table>"
        "</section>"
    )


def _render_html(final_report: Dict[str, Any]) -> str:
    """将 final_report 渲染为完整 HTML 页面"""
    overall_status = str(_safe_get(final_report, "overall_status", "") or "").strip()
    if not overall_status:
        overall_status = "通过" if bool(_safe_get(final_report, "overall_passed", False)) else "不通过"
    conclusion = str(_safe_get(final_report, "conclusion", ""))
    total_issues = int(_safe_get(final_report, "total_issues", 0))
    categories: Dict[str, Any] = _safe_get(final_report, "categories", {})
    issues: List[str] = _safe_get(final_report, "issues", [])

    if overall_status == "通过":
        status_badge = '<span class="badge pass">通过</span>'
    elif overall_status == "待确认":
        status_badge = '<span class="badge warn">待确认</span>'
    else:
        status_badge = '<span class="badge fail">不通过</span>'

    category_cards = []
    for cat_name, cat_data in categories.items():
        category_cards.append(_render_category_card(cat_name, cat_data))
    categories_html = "\n".join(category_cards) if category_cards else '<div class="empty">无分类审核数据</div>'

    overall_issue_items = []
    for issue in issues:
        overall_issue_items.append(f'<li class="issue-item">{_esc(issue)}</li>')
    overall_issue_html = "\n".join(overall_issue_items) if overall_issue_items else '<div class="empty">无问题</div>'

    # 报告检测依据（仅陈列报告中抽取到的标准清单，不做判定）
    detection_basis = str(_safe_get(final_report, "detection_basis", "") or "").strip()
    basis_items = [part.strip() for part in re.split(r"[；;]", detection_basis) if part.strip()]
    if basis_items:
        basis_html = (
            '<section class="overall-issues">'
            "<h2>报告检测依据</h2>"
            '<ol class="issue-list">'
            + "".join(f'<li class="issue-item">{_esc(item)}</li>' for item in basis_items)
            + "</ol></section>"
        )
    else:
        basis_html = ""

    # 环境条件（温湿度）审核明细
    raw_env = _safe_get(final_report, "env_condition", [])
    env_items: List[Dict[str, Any]] = [item for item in raw_env if isinstance(item, dict)] if isinstance(raw_env, list) else []
    env_html = _render_env_section(env_items)

    # 检测结果一致性审核明细（有原始记录做两侧比对，无原始记录做重算符合性）
    raw_result_payload = _safe_get(final_report, "result_compare", {})
    result_payload: Dict[str, Any] = raw_result_payload if isinstance(raw_result_payload, dict) else {}
    results_html = _render_result_section(result_payload)

    # 判定依据审核（有原始记录做一致性比对，无原始记录做适配性/有效性判定）
    raw_judg_payload = _safe_get(final_report, "judg_audit", {})
    judg_payload: Dict[str, Any] = raw_judg_payload if isinstance(raw_judg_payload, dict) else {}
    judg_html = _render_judg_section(judg_payload)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>检测报告智能审核结果</title>
  <style>
    :root {{
      --pass: #2ecc71;
      --fail: #e74c3c;
      --bg: #f5f7fa;
      --card: #ffffff;
      --text: #2c3e50;
      --muted: #7f8c8d;
      --border: #e1e4e8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
    }}
    .container {{
      max-width: 960px;
      margin: 0 auto;
      padding: 24px 16px 60px;
    }}
    header {{
      background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
      color: #fff;
      padding: 32px 24px;
      border-radius: 12px;
      margin-bottom: 24px;
      box-shadow: 0 4px 12px rgba(0,0,0,0.08);
    }}
    header h1 {{ margin: 0 0 12px; font-size: 24px; }}
    .summary {{
      display: flex;
      flex-wrap: wrap;
      gap: 16px;
      align-items: center;
      font-size: 15px;
    }}
    .summary-item {{ display: flex; gap: 6px; align-items: center; }}
    .badge {{
      display: inline-block;
      padding: 4px 10px;
      border-radius: 20px;
      font-size: 13px;
      font-weight: 600;
      color: #fff;
    }}
    .pass {{ background: var(--pass); }}
    .fail {{ background: var(--fail); }}
    .warn {{ background: #e67e22; }}
    .category-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 16px;
      box-shadow: 0 2px 8px rgba(0,0,0,0.04);
    }}
    .category-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
      margin-bottom: 16px;
    }}
    .category-header h3 {{ margin: 0; font-size: 18px; }}
    .section h4 {{
      margin: 14px 0 8px;
      font-size: 14px;
      color: var(--muted);
      font-weight: 600;
    }}
    .sub-dim {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 8px 0;
      border-bottom: 1px solid #f0f0f0;
    }}
    .sub-name {{ font-size: 14px; }}
    .sub-pass {{ color: var(--pass); font-size: 13px; font-weight: 600; }}
    .sub-fail {{ color: var(--fail); font-size: 13px; font-weight: 600; }}
    .sub-skip {{ color: var(--muted); font-size: 13px; font-weight: 600; }}
    .sub-warn {{ color: #e67e22; font-size: 13px; font-weight: 600; }}
    .issue-list {{
      margin: 0;
      padding-left: 18px;
    }}
    .pending-list {{
      margin: 0;
      padding-left: 18px;
    }}
    .pending-item {{
      padding: 6px 0;
      color: #8a5a00;
      font-size: 14px;
    }}
    .issue-item {{
      padding: 6px 0;
      color: var(--text);
      font-size: 14px;
    }}
    .overall-issues {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 24px;
    }}
    .overall-issues h2 {{ margin: 0 0 12px; font-size: 18px; }}
    .empty {{ color: var(--muted); font-size: 13px; padding: 6px 0; }}
    .table-wrap {{ overflow-x: auto; margin: 8px 0 16px; }}
    .env-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
      min-width: 720px;
    }}
    .env-table th,
    .env-table td {{
      border: 1px solid var(--border);
      padding: 8px 10px;
      text-align: left;
      vertical-align: top;
    }}
    .env-table th {{ background: #f5f7fa; font-weight: 600; white-space: nowrap; }}
    .env-table .badge {{ white-space: nowrap; }}
    footer {{
      text-align: center;
      color: var(--muted);
      font-size: 12px;
      margin-top: 32px;
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>检测报告智能审核结果</h1>
      <div class="summary">
        <div class="summary-item"><span>总体结论：</span>{status_badge}</div>
        <div class="summary-item"><span>结论说明：</span>{_esc(conclusion)}</div>
        <div class="summary-item"><span>问题总数：</span><strong>{total_issues}</strong> 项</div>
      </div>
    </header>

    {basis_html}

    {judg_html}

    {results_html}

    {env_html}

    <section class="overall-issues">
      <h2>全部问题清单</h2>
      <ul class="issue-list">{overall_issue_html}</ul>
    </section>

    <section class="categories">
      {categories_html}
    </section>

    <footer>
      由检测报告智能审核工作流自动生成
    </footer>
  </div>
</body>
</html>"""


def report_webview_node(state: ReportWebviewInput, config: RunnableConfig, runtime: Runtime[Context]) -> ReportWebviewOutput:
    """
    title: 审核结果网页展示
    desc: 由审核汇总结果字段重建渲染数据模型，渲染为网页应用列表，上传对象存储并返回签名访问 URL
    integrations: 对象存储
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    view_model = _build_view_model(state)
    html_content = _render_html(view_model)

    storage = S3SyncStorage(
        endpoint_url=os.getenv("COZE_BUCKET_ENDPOINT_URL"),
        access_key="",
        secret_key="",
        bucket_name=os.getenv("COZE_BUCKET_NAME"),
        region="cn-beijing",
    )
    # 按 reportId 归一分目录，同名报告只保留最新一份（上传后清理历史对象）
    report_id = (state.reportId or "").strip()
    previous_key: str = ""
    if report_id:
        try:
            client = get_supabase_client()
            rows = client.table("report_records").select("report_key").eq("report_id", report_id).limit(1).execute()
            rows_data = getattr(rows, "data", None) or []
            if rows_data and isinstance(rows_data[0], dict):
                previous_key = str(rows_data[0].get("report_key") or "")
        except Exception as e:
            logger.warning(f"读取历史 report_key 失败（不阻断）: {e}")

    key = storage.upload_file(
        file_content=html_content.encode("utf-8"),
        file_name=f"audit_reports/{report_id or 'unknown'}.html",
        content_type="text/html; charset=utf-8",
    )
    url = storage.generate_presigned_url(key=key, expire_time=604800)
    logger.info(f"审核结果网页已上传，key={key}（预签名有效期 7 天，过期后可用 report_key 重新签发）")

    # 回填 report_records.report_url / report_key（失败仅告警，不阻断）
    # report_key 用于预签名 URL 过期后重新签发访问链接
    if report_id:
        try:
            client = get_supabase_client()
            client.table("report_records").update(
                {"report_url": url, "report_key": key}
            ).eq("report_id", report_id).execute()
            logger.info(f"已回填 report_records.report_url / report_key, report_id={report_id}")
        except Exception as e:
            logger.warning(f"回填 report_records.report_url 失败（不阻断）: {e}")

    # 清理同一报告的历史报告对象，避免对象存储无限累积
    if report_id and previous_key and previous_key != key:
        try:
            storage.delete_file(key=previous_key)
            logger.info(f"已清理历史审核报告对象 key={previous_key}（同报告仅保留最新一份）")
        except Exception as e:
            logger.warning(f"清理历史审核报告对象失败（不阻断）: key={previous_key}, {e}")

    return ReportWebviewOutput(reportUrl=url)
