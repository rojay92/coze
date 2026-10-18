"""审核结果网页展示节点：将 final_report JSON 渲染为网页应用并上传对象存储"""
import os
import html
import logging
from typing import Any, Dict, List
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from coze_coding_dev_sdk.s3 import S3SyncStorage
from storage.database.supabase_client import get_supabase_client
from graphs.state import ReportWebviewInput, ReportWebviewOutput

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
    passed = bool(_safe_get(cat, "passed", False))
    badge = '<span class="badge pass">通过</span>' if passed else '<span class="badge fail">不通过</span>'
    issues: List[str] = _safe_get(cat, "issues", [])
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

    sub_html = "\n".join(sub_items) if sub_items else '<div class="empty">无子维度信息</div>'
    issue_html = "\n".join(issue_items) if issue_items else '<div class="empty">无问题</div>'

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
    </div>
    """


def _render_html(final_report: Dict[str, Any]) -> str:
    """将 final_report 渲染为完整 HTML 页面"""
    overall_passed = bool(_safe_get(final_report, "overall_passed", False))
    conclusion = str(_safe_get(final_report, "conclusion", ""))
    total_issues = int(_safe_get(final_report, "total_issues", 0))
    categories: Dict[str, Any] = _safe_get(final_report, "categories", {})
    issues: List[str] = _safe_get(final_report, "issues", [])

    status_badge = '<span class="badge pass">通过</span>' if overall_passed else '<span class="badge fail">不通过</span>'

    category_cards = []
    for cat_name, cat_data in categories.items():
        category_cards.append(_render_category_card(cat_name, cat_data))
    categories_html = "\n".join(category_cards) if category_cards else '<div class="empty">无分类审核数据</div>'

    overall_issue_items = []
    for issue in issues:
        overall_issue_items.append(f'<li class="issue-item">{_esc(issue)}</li>')
    overall_issue_html = "\n".join(overall_issue_items) if overall_issue_items else '<div class="empty">无问题</div>'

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
    desc: 将 final_report JSON 渲染为网页应用列表，上传对象存储并返回签名访问 URL
    integrations: 对象存储
    """
    ctx = runtime.context
    _ = config
    _ = ctx

    final_report = state.final_report if isinstance(state.final_report, dict) else {}
    html_content = _render_html(final_report)

    storage = S3SyncStorage(
        endpoint_url=os.getenv("COZE_BUCKET_ENDPOINT_URL"),
        access_key="",
        secret_key="",
        bucket_name=os.getenv("COZE_BUCKET_NAME"),
        region="cn-beijing",
    )
    key = storage.upload_file(
        file_content=html_content.encode("utf-8"),
        file_name="audit_report.html",
        content_type="text/html; charset=utf-8",
    )
    url = storage.generate_presigned_url(key=key, expire_time=86400)
    logger.info(f"审核结果网页已上传，key={key}")

    # 回填 report_records.report_url（失败仅告警，不阻断）
    report_id = (state.report_id or "").strip()
    if report_id:
        try:
            client = get_supabase_client()
            client.table("report_records").update({"report_url": url}).eq("report_id", report_id).execute()
            logger.info(f"已回填 report_records.report_url, report_id={report_id}")
        except Exception as e:
            logger.warning(f"回填 report_records.report_url 失败（不阻断）: {e}")

    return ReportWebviewOutput(report_url=url)
