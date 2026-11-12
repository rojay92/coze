# -*- coding: utf-8 -*-
"""三个 Invalid* 标记读取 helper 的单测（三态契约 + 防御性兜底）"""

import json
from typing import Any

from graphs.nodes._validity_flag import (
    FLAG_BROKEN,
    FLAG_NOT_FOUND,
    FLAG_VALID,
    is_entrust_broken,
    is_rpt_broken,
    origin_all_invalid,
    origin_broken,
    origin_file_indices,
    origin_invalid_indices,
    origin_missing,
    read_flag_payload,
    read_flag_status,
    read_origin_file_items,
)


def _d(**kwargs: Any) -> str:
    return json.dumps(kwargs, ensure_ascii=False)


def test_constants() -> None:
    assert (FLAG_VALID, FLAG_NOT_FOUND, FLAG_BROKEN) == ("0", "1", "2")


def test_read_flag_status_defensive() -> None:
    """空串 / None / 非法 JSON / 非字典 / 越界取值 一律返回空串（视为未标记）"""
    assert read_flag_status("") == ""
    assert read_flag_status(None) == ""
    assert read_flag_status("not-json") == ""
    assert read_flag_status("[]") == ""
    assert read_flag_status(_d(status="9")) == ""
    assert read_flag_status(_d(status="0")) == "0"
    assert read_flag_status({"status": "2"}) == "2"
    assert read_flag_payload("") == {}


def test_is_rpt_broken() -> None:
    assert is_rpt_broken(_d(status="0", message="")) is False
    assert is_rpt_broken(_d(status="1", message="未获取到报告文件")) is True
    assert is_rpt_broken(_d(status="2", message="报告文件无效")) is True
    assert is_rpt_broken("") is False


def test_is_entrust_broken() -> None:
    assert is_entrust_broken(_d(status="0", message="")) is False
    assert is_entrust_broken(_d(status="1", message="未获取到委托单文件")) is True
    assert is_entrust_broken(_d(status="2", message="委托单无效")) is True


def test_origin_missing_has_no_file_item() -> None:
    missing = _d(status="1", message="未获取到原始记录")
    assert origin_missing(missing) is True
    assert read_origin_file_items(missing) == []
    assert origin_all_invalid(missing) is False
    assert origin_broken(missing) is True


def test_origin_all_invalid() -> None:
    raw = _d(
        status="0",
        message="",
        fileItem=[
            {"fileIndex": 1, "fileName": "a.pdf", "itemStatus": "1", "itemMessage": "无正文"},
            {"fileIndex": 2, "fileName": "b.pdf", "itemStatus": "1", "itemMessage": "无正文"},
        ],
    )
    assert origin_missing(raw) is False
    assert origin_all_invalid(raw) is True
    assert origin_broken(raw) is True
    assert origin_invalid_indices(raw) == [1, 2]
    assert origin_file_indices(raw) == [1, 2]


def test_origin_partial_invalid() -> None:
    raw = _d(
        status="0",
        message="",
        fileItem=[
            {"fileIndex": 1, "fileName": "a.pdf", "itemStatus": "0", "itemMessage": ""},
            {"fileIndex": 2, "fileName": "b.pdf", "itemStatus": "1", "itemMessage": "无正文"},
        ],
    )
    assert origin_all_invalid(raw) is False
    assert origin_broken(raw) is False
    assert origin_invalid_indices(raw) == [2]


def test_origin_valid_and_empty() -> None:
    raw = _d(
        status="0",
        message="",
        fileItem=[{"fileIndex": 3, "fileName": "c.pdf", "itemStatus": "0", "itemMessage": ""}],
    )
    assert origin_broken(raw) is False
    assert origin_invalid_indices(raw) == []
    assert origin_file_indices(raw) == [3]
    # 空串（未标记）一律视为正常，避免误跳过
    assert origin_broken("") is False
    assert is_rpt_broken("") is False
    assert is_entrust_broken("") is False
