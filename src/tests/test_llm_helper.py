"""LLM 辅助函数离线测试：截断 JSON 恢复、入模覆盖率计算"""
from graphs.nodes._llm_helper import extract_json
from graphs.nodes._audit_utils import LLM_TEXT_LIMIT, text_coverage


def test_extract_json_recovers_truncated_items():
    """输出被 token 上限截断时，应保留已完整的 JSON 片段而非整体丢弃"""
    truncated = (
        '{"status": "不通过", "instrument_review": ['
        '{"instrument_id": "YQ-0012", "instrument_name": "混凝土回弹仪", "adapt": "适配"}'
        '], "overall_summary": "本次检测使用的混凝土回弹仪超期，审核'
    )
    data = extract_json(truncated)
    assert isinstance(data, dict)
    assert data.get("status") == "不通过"
    review = data.get("instrument_review")
    assert isinstance(review, list) and len(review) == 1
    assert review[0].get("instrument_id") == "YQ-0012"


def test_extract_json_normal_still_works():
    data = extract_json('```json\n{"status": "通过", "items": []}\n```')
    assert data.get("status") == "通过"
    assert data.get("items") == []


def test_text_coverage_short_text():
    cov = text_coverage("短报告")
    assert cov["truncated"] is False
    assert cov["covered_chars"] == cov["total_chars"] == 3
    assert cov["omitted_chars"] == 0


def test_text_coverage_long_text():
    raw = "字" * (LLM_TEXT_LIMIT + 1000)
    cov = text_coverage(raw)
    assert cov["truncated"] is True
    assert cov["total_chars"] == LLM_TEXT_LIMIT + 1000
    assert cov["covered_chars"] == LLM_TEXT_LIMIT
    assert cov["omitted_chars"] == 1000
    assert cov["limit"] == LLM_TEXT_LIMIT
