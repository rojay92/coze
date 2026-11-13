"""报告侧日期字段契约（试验日期 / 检测日期单点 / 检测日期时间段）

覆盖：
1) 报告基础数据抽取的日期字段集合与类型收敛；
2) 检测日期三键互斥纠偏：时间段拆到 start/end 且 detectionDate 置空（D1 口径）；
3) 日期归一：中文/斜杠/点号写法统一 YYYY-MM-DD；
4) 字段标签拆分：testDate 只吃「试验日期」，「检测日期」归 detectionDate，且标签不跨字段重复；
5) LIMS 台账查询日期取值链（D2）：detectionDate → detectionStartDate → testDate；
6) 提示词契约：SP 含三个新字段、互斥规则与输出格式三键。
"""
import json
from pathlib import Path
from typing import Any, Dict, List

from graphs.nodes._audit_utils import pick_check_date, split_date_span
from graphs.nodes._field_assembler import FIELD_LABELS, _DATE_FIELDS
from graphs.nodes.structured_extract_node import _STR_FIELDS, _normalize_report_dates

REPORT_CFG: Path = Path(__file__).resolve().parents[2] / "config" / "structured_extract_llm_cfg.json"


def test_string_fields_cover_all_report_dates() -> None:
    """日期字段必须强制收敛为字符串，避免模型返回对象/数值污染下游比对"""
    for key in ("testDate", "detectionDate", "detectionStartDate", "detectionEndDate", "formDate", "receiveDate"):
        assert key in _STR_FIELDS


def test_single_detection_date_is_kept() -> None:
    """单个检测日期：只保留 detectionDate，区间两键置空"""
    data: Dict[str, Any] = {"detectionDate": "2026年1月11日"}
    _normalize_report_dates(data)

    assert data["detectionDate"] == "2026-01-11"
    assert data["detectionStartDate"] == ""
    assert data["detectionEndDate"] == ""


def test_span_in_single_field_is_split() -> None:
    """单点字段里写成时间段 → 拆到 start/end，detectionDate 置空"""
    data: Dict[str, Any] = {"detectionDate": "2026-01-05~2026-01-08"}
    _normalize_report_dates(data)

    assert data["detectionDate"] == ""
    assert data["detectionStartDate"] == "2026-01-05"
    assert data["detectionEndDate"] == "2026-01-08"


def test_chinese_span_is_split() -> None:
    """中文时间段（2026年1月5日至1月8日）也能拆分，不能只压成起点"""
    data: Dict[str, Any] = {"detectionDate": "2026年1月5日至1月8日"}
    _normalize_report_dates(data)

    assert data["detectionDate"] == ""
    assert data["detectionStartDate"] == "2026-01-05"
    assert data["detectionEndDate"] == "2026-01-08"


def test_span_takes_priority_over_single_value() -> None:
    """区间与单点同时存在 → 区间优先，单点被清空（D1 口径）"""
    data: Dict[str, Any] = {
        "detectionDate": "2026-01-05~2026-01-08",
        "detectionStartDate": "2026-01-06",
        "detectionEndDate": "2026-01-09",
    }
    _normalize_report_dates(data)

    assert data["detectionDate"] == ""
    assert data["detectionStartDate"] == "2026-01-05"
    assert data["detectionEndDate"] == "2026-01-08"


def test_half_span_keeps_single_value() -> None:
    """区间只有一端（异常数据）→ 保留单点、清空区间"""
    data: Dict[str, Any] = {
        "detectionDate": "2026-01-11",
        "detectionStartDate": "2026-01-05",
        "detectionEndDate": "",
    }
    _normalize_report_dates(data)

    assert data["detectionDate"] == "2026-01-11"
    assert data["detectionStartDate"] == ""
    assert data["detectionEndDate"] == ""


def test_all_detection_keys_empty_stay_empty() -> None:
    """原文没有检测日期 → 三键都为空字符串"""
    data: Dict[str, Any] = {}
    _normalize_report_dates(data)

    assert data["detectionDate"] == ""
    assert data["detectionStartDate"] == ""
    assert data["detectionEndDate"] == ""


def test_other_dates_are_normalized() -> None:
    """其余报告日期同步归一，reportDate 由 issueDate 派生（节点内赋值）"""
    data: Dict[str, Any] = {
        "formDate": "2026/01/03",
        "receiveDate": "2026.01.05",
        "testDate": "2026年1月11日",
        "issueDate": "2026-01-15",
        "entrustDate": "2026-01-04",
    }
    _normalize_report_dates(data)

    assert data["formDate"] == "2026-01-03"
    assert data["receiveDate"] == "2026-01-05"
    assert data["testDate"] == "2026-01-11"


def test_split_date_span_ignores_single_date() -> None:
    """非区间写法不拆分，避免把单点误判成时间段"""
    assert split_date_span("2026-01-05") == ("", "")
    assert split_date_span("") == ("", "")


def test_field_labels_split_test_and_detection_date() -> None:
    """testDate 只吃「试验日期/试验时间」，「检测日期」归 detectionDate，标签不跨字段重复"""
    test_labels: List[str] = FIELD_LABELS["testDate"]
    detection_labels: List[str] = FIELD_LABELS["detectionDate"]

    assert "试验日期" in test_labels
    assert "检测日期" not in test_labels
    assert "检测时间" not in test_labels
    assert "检测日期" in detection_labels
    assert not set(test_labels) & set(detection_labels)

    owners: Dict[str, str] = {}
    for field, labels in FIELD_LABELS.items():
        for label in labels:
            assert label not in owners, f"标签「{label}」同时挂在 {owners.get(label)} 与 {field}"
            owners[label] = field


def test_date_fields_include_detection_keys() -> None:
    """检测日期三键必须纳入日期字段集合（候选回补保留归一写法）"""
    for key in ("detectionDate", "detectionStartDate", "detectionEndDate"):
        assert key in _DATE_FIELDS


def test_pick_check_date_prefers_single_detection_date() -> None:
    """D2 取值链：detectionDate 优先"""
    report: Dict[str, Any] = {
        "detectionDate": "2026年1月11日",
        "detectionStartDate": "2026-01-05",
        "detectionEndDate": "2026-01-08",
        "testDate": "2026-01-02",
    }
    assert pick_check_date(report) == "2026-01-11"


def test_pick_check_date_falls_back_to_span_start() -> None:
    """D2：检测日期是时间段时取检测开始日期"""
    report: Dict[str, Any] = {
        "detectionDate": "",
        "detectionStartDate": "2026-01-05",
        "detectionEndDate": "2026-01-08",
        "testDate": "2026-01-02",
    }
    assert pick_check_date(report) == "2026-01-05"


def test_pick_check_date_falls_back_to_test_date() -> None:
    """D2：检测日期缺失时回落试验日期"""
    assert pick_check_date({"testDate": "2026/01/02"}) == "2026-01-02"


def test_pick_check_date_rejects_year_month_only_and_non_dict() -> None:
    """只有年月不参与 LIMS 查询；非 dict 入参返回空串"""
    assert pick_check_date({"testDate": "2026-01"}) == ""
    assert pick_check_date(None) == ""
    assert pick_check_date("2026-01-01") == ""


def test_prompt_declares_new_date_fields() -> None:
    """提示词必须声明三个新字段、互斥规则，并在输出格式中给出三个键"""
    cfg: Dict[str, Any] = json.loads(REPORT_CFG.read_text(encoding="utf-8"))
    sp: str = str(cfg.get("sp") or "")

    assert "testDate **试验日期**" in sp
    assert "detectionDate **检测日期**" in sp
    assert "detectionStartDate" in sp and "detectionEndDate" in sp
    assert "禁止同时非空" in sp
    assert '"detectionDate":""' in sp
    assert '"detectionStartDate":""' in sp
    assert '"detectionEndDate":""' in sp
