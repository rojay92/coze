"""审核结果变量 schema 契约测试

覆盖 rptContentAudit / rptContextAudit / originContextAudit 三个输出变量的对外结构：
    {"label": ..., "status": "通过|不通过",
     "details": [{"index", "reviewContent", "reviewValue", "subStatus", "summary"}]}
originContextAudit 额外带 fileName；合并后的 rptContextAudit label 为「报告基础信息审核」且不含 total_count。
"""
import json
from typing import Any, Dict, Set

import pytest

from graphs.nodes._audit_item_schema import (
    item_is_fail,
    normalize_status,
    normalize_sub_status,
    read_items,
    to_details,
    to_payload,
)
from graphs.nodes._evidence_guard_helper import guard_audit_json
from graphs.nodes.format_audit_node import _to_content_payload
from graphs.nodes.context_audit_node import _parse_items
from graphs.nodes.summary_audit_node import _merge_content_audit

DETAIL_KEYS = {"index", "reviewContent", "reviewValue", "subStatus", "summary"}


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _detail_keys(payload: Dict[str, Any]) -> None:
    """断言 details 条目键名与取值域全部符合契约"""
    assert isinstance(payload.get("details"), list)
    assert "non_compliant_items" not in payload
    for offset, detail in enumerate(payload["details"], start=1):
        assert set(detail) == DETAIL_KEYS
        assert detail["index"] == offset
        assert detail["subStatus"] in ("通过", "不通过")
    assert payload["status"] in ("通过", "不通过")


FILE_ITEM_KEYS: Set[str] = {"fileIndex", "fileName", "itemStatus", "details"}


def _file_item_keys(file_item: Dict[str, Any]) -> None:
    """断言按文件分组条目的键名与取值域符合契约（结论字段是 itemStatus，无文件级 status）"""
    assert set(file_item) == FILE_ITEM_KEYS
    assert file_item["itemStatus"] in ("通过", "不通过")
    assert isinstance(file_item["details"], list)
    for offset, detail in enumerate(file_item["details"], start=1):
        assert set(detail) == DETAIL_KEYS
        assert detail["index"] == offset
        assert detail["subStatus"] in ("通过", "不通过")


# ---------------- 适配层 ----------------
def test_normalize_sub_status_only_pass_or_fail() -> None:
    assert normalize_sub_status("不通过") == "不通过"
    assert normalize_sub_status("待确认") == "通过"
    assert normalize_sub_status("无法判定") == "通过"
    assert normalize_status("不通过") == "不通过"
    assert normalize_status("待确认") == "通过"
    assert normalize_status("不合规") == "不通过"


def test_read_items_accepts_both_schemas() -> None:
    legacy = {
        "status": "不通过",
        "non_compliant_items": [
            {"aNo": "1", "field": "页码", "type": "页码异常", "match": "不通过", "summary": "少一页"}
        ],
    }
    new = {
        "label": "报告文档内容格式审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "页码",
                "reviewValue": "页码异常",
                "subStatus": "不通过",
                "summary": "少一页",
            }
        ],
    }
    for payload in (legacy, new):
        items = read_items(payload)
        assert len(items) == 1
        assert items[0]["field"] == "页码"
        assert items[0]["type"] == "页码异常"
        assert items[0]["match"] == "不通过"
        assert item_is_fail(items[0]) is True


def test_to_payload_renumbers_and_normalizes() -> None:
    payload = to_payload(
        [
            {"field": "页码", "type": "页码异常", "match": "待确认", "summary": "少一页"},
            {"field": "附件", "type": "字段缺失", "match": "不通过", "summary": "缺附件"},
        ],
        "待确认",
        "报告文档内容格式审核",
    )
    assert payload["label"] == "报告文档内容格式审核"
    assert payload["status"] == "通过"
    assert [d["index"] for d in payload["details"]] == [1, 2]
    assert payload["details"][0]["subStatus"] == "通过"
    assert payload["details"][1]["subStatus"] == "不通过"


def test_to_details_keeps_only_contract_keys() -> None:
    details = to_details(
        [
            {
                "field": "页码",
                "type": "页码异常",
                "match": "不通过",
                "summary": "少一页",
                "page": "3",
                "detail_items": ["a"],
            }
        ]
    )
    assert set(details[0]) == DETAIL_KEYS


# ---------------- 报告文档内容格式审核 ----------------
def test_content_audit_payload_uses_new_schema() -> None:
    """模型直接按新结构返回时，rptContentAudit 输出新 schema"""
    result: Dict[str, Any] = {
        "label": "报告文档内容格式审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "页码",
                "reviewValue": "页码异常",
                "subStatus": "不通过",
                "summary": "全文总页数写的是251，正文实际总页数是250",
            }
        ],
    }
    payload = _to_content_payload(result)
    assert payload["label"] == "报告文档内容格式审核"
    _detail_keys(payload)
    assert payload["status"] == "不通过"
    assert len(payload["details"]) == 11  # 11 类审核项固定全量列出
    detail = next(d for d in payload["details"] if d["reviewContent"] == "页码异常")
    assert detail["subStatus"] == "不通过"
    assert "全文总页数写的是251" in detail["reviewValue"]
    assert "发现 1 处页码异常" in detail["summary"]


def test_content_audit_payload_accepts_legacy_model_output() -> None:
    """模型返回历史结构时同样转为新 schema"""
    result: Dict[str, Any] = {
        "status": "不通过",
        "non_compliant_items": [
            {
                "aNo": "1",
                "field": "页眉页脚",
                "type": "页眉页脚异常",
                "match": "不通过",
                "summary": "共1处，正文第150页页脚单位名与正文不一致",
            }
        ],
    }
    payload = _to_content_payload(result)
    _detail_keys(payload)
    assert len(payload["details"]) == 11  # 11 类审核项固定全量列出
    detail = next(d for d in payload["details"] if d["reviewContent"] == "页眉页脚异常")
    assert "正文第150页页脚单位名与正文不一致" in detail["reviewValue"]


# ---------------- 报告上下文一致性审核 ----------------
def test_context_audit_parses_new_schema_items() -> None:
    result: Dict[str, Any] = {
        "label": "报告上下文一致性审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "报告编号",
                "reviewValue": "编号不一致",
                "subStatus": "不通过",
                "summary": "封面为'BF1021012010'，第3页为'BF1021012O10'",
            }
        ],
    }
    items, flat = _parse_items(result)
    assert len(items) == 1
    assert items[0]["field"] == "报告编号"
    assert items[0]["type"] == "编号不一致"
    assert items[0]["match"] == "不通过"
    assert flat


def test_context_audit_ignores_passed_items() -> None:
    result: Dict[str, Any] = {
        "status": "通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "报告编号",
                "reviewValue": "编号不一致",
                "subStatus": "通过",
                "summary": "无法确认",
            }
        ],
    }
    items, _ = _parse_items(result)
    assert items == []


# ---------------- 合并后的 rptContextAudit ----------------
def test_merged_context_audit_has_no_total_count() -> None:
    format_payload: Dict[str, Any] = {
        "label": "报告文档内容格式审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "错别字",
                "reviewValue": "错别字",
                "subStatus": "不通过",
                "summary": "第3页「检侧」应为「检测」",
            }
        ],
    }
    merged_json, places = _merge_content_audit(format_payload, "")
    merged = json.loads(merged_json)
    assert merged["label"] == "报告基础信息审核"
    assert "total_count" not in merged
    assert places == 1
    _detail_keys(merged)


def test_merged_context_audit_counts_only_failed_items() -> None:
    content: Dict[str, Any] = {
        "label": "报告文档内容格式审核",
        "status": "通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "版式",
                "reviewValue": "版式异常",
                "subStatus": "通过",
                "summary": "无法确认",
            }
        ],
    }
    context_raw = json.dumps(
        {
            "label": "报告上下文一致性审核",
            "status": "不通过",
            "details": [
                {
                    "index": 1,
                    "reviewContent": "报告编号",
                    "reviewValue": "编号不一致",
                    "subStatus": "不通过",
                    "summary": "两处取值不同",
                }
            ],
        },
        ensure_ascii=False,
    )
    merged_json, places = _merge_content_audit(content, context_raw)
    merged = json.loads(merged_json)
    assert merged["status"] == "不通过"
    assert places == 1
    failed = [d for d in merged["details"] if d["subStatus"] == "不通过"]
    assert len(failed) == 1


# ---------------- 复核节点写回 ----------------
def test_evidence_guard_keeps_new_schema() -> None:
    payload: Dict[str, Any] = {
        "label": "报告文档内容格式审核",
        "status": "不通过",
        "details": [
            {
                "index": 1,
                "reviewContent": "页码",
                "reviewValue": "页码异常",
                "subStatus": "不通过",
                "summary": "全文总页数写的是251，正文实际总页数是250",
            },
            {
                "index": 2,
                "reviewContent": "第3章",
                "reviewValue": "错别字",
                "subStatus": "待确认",
                "summary": "「混泥土强度」应为「混凝土强度」",
            },
        ],
    }
    out, _actions, _stats = guard_audit_json(
        json.dumps(payload, ensure_ascii=False), "报告文档内容格式审核", {}, "全文总页数是250。"
    )
    guarded = json.loads(out)
    assert guarded["label"] == "报告文档内容格式审核"
    _detail_keys(guarded)


# ---------------- 原始记录内容审核 ----------------
def test_origin_audit_payload_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    from graphs.nodes import origin_format_audit_node as node_module
    from graphs.state import OriginBaseDataItem, OriginFormatAuditInput, OriginRecordText

    def _fake_llm(ctx: Any, config: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "label": "原始记录内容审核",
            "status": "不通过",
            "details": [
                {
                    "index": 1,
                    "reviewContent": "检测日期",
                    "reviewValue": "字段缺失",
                    "subStatus": "不通过",
                    "summary": "检测日期空白未填写",
                }
            ],
        }

    monkeypatch.setattr(node_module, "call_review_llm", _fake_llm)

    out = node_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=[
                OriginRecordText(
                    fileIndex=1,
                    fileName="原始记录.pdf",
                    # 文本中含「检测日期：」标签且值为空，缺失类条目才能通过 absent 幻觉拦截
                    fileText="原始记录 第1页 共1页\n检测日期：\n",
                    hasText=True,
                )
            ],
            originBaseData=[
                OriginBaseDataItem(
                    fileIndex=1, fileName="原始记录.pdf", fileData={"recordNo": "JL001"}
                )
            ],
        ),
        None,
        _DummyRuntime(),
    )
    payload = json.loads(out.originContextAudit)
    assert payload["label"] == "原始记录内容审核"
    file_items = payload["fileItem"]
    assert len(file_items) == 1
    assert file_items[0]["fileName"] == "原始记录.pdf"
    assert file_items[0]["fileIndex"] == 1
    # fileItem 契约只含 fileIndex/fileName/itemStatus/details，不得残留文件级 status
    _file_item_keys(file_items[0])
    assert payload["status"] == "不通过"
    assert file_items[0]["details"][0]["reviewContent"] == "检测日期"
    # 有效文件：顶层 status=0（已获取），条目级 itemStatus=0，且顶层与条目级 message 均为空串
    org_flag = json.loads(out.InvalidOrigin)
    assert org_flag["status"] == "0"
    assert org_flag["message"] == "正常"
    assert org_flag["fileItem"][0]["itemStatus"] == "0"
    assert org_flag["fileItem"][0]["itemMessage"] == ""


def test_origin_audit_pending_status_becomes_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from graphs.nodes import origin_format_audit_node as node_module
    from graphs.state import OriginBaseDataItem, OriginFormatAuditInput, OriginRecordText

    def _fake_llm(ctx: Any, config: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "status": "待确认",
            "details": [
                {
                    "index": 1,
                    "reviewContent": "检测日期",
                    "reviewValue": "无法识别",
                    "subStatus": "待确认",
                    "summary": "第1页图片遮挡无法识别",
                }
            ],
        }

    monkeypatch.setattr(node_module, "call_review_llm", _fake_llm)

    out = node_module.origin_format_audit_node(
        OriginFormatAuditInput(
            originTexts=[
                OriginRecordText(
                    fileIndex=1,
                    fileName="原始记录.pdf",
                    fileText="原始记录 第1页 共1页",
                    hasText=True,
                )
            ],
            originBaseData=[
                OriginBaseDataItem(
                    fileIndex=1, fileName="原始记录.pdf", fileData={"recordNo": "JL002"}
                )
            ],
        ),
        None,
        _DummyRuntime(),
    )
    payload = json.loads(out.originContextAudit)
    file_items = payload["fileItem"]
    assert len(file_items) == 1
    _file_item_keys(file_items[0])
    assert payload["status"] == "通过"
    assert file_items[0]["details"][0]["subStatus"] == "通过"
