"""多列表格页「错位类」结论降级 与 自述无需处置条目丢弃 的回归用例

覆盖：
1. 表格页上的「排版/文字错位」结论 → 降级待确认并写明抽取伪影依据；
2. 引用页不全为表格页（含普通正文页）时 → 保持原判定，避免放过真实排版问题；
3. 非错位类（错别字、页码书写形式、字段缺失）→ 不受影响；
4. 自述「属抽取伪影/无需处置」却标不通过的条目 → 丢弃；
5. 模型自述无需处置但判待确认的条目 → 保留（已是待确认，不需再处理）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.nodes.format_audit_node import (  # noqa: E402
    _downgrade_table_layout_items,
    _drop_page_rule_items,
    _drop_self_dismissed_items,
)


def _quality(table_pages: list) -> dict:
    return {
        "table_pages": table_pages,
        "pages": [
            {"page": page, "chars": 400, "flags": ["table_columns"]} for page in table_pages
        ],
    }


def test_downgrade_offset_item_on_table_page() -> None:
    items = [
        {
            "aNo": 1,
            "field": "格式异常",
            "type": "格式异常",
            "match": "不通过",
            "summary": "第210页序号199的缺陷描述排版错位，“层”字错位到括号内容之后",
        }
    ]
    out = _downgrade_table_layout_items(items, _quality([210, 211]))
    assert len(out) == 1
    assert out[0]["match"] == "待确认"
    assert "抽取伪影" in out[0]["summary"]


def test_downgrade_skipped_when_page_not_table() -> None:
    items = [
        {
            "aNo": 1,
            "field": "其他",
            "type": "其他",
            "match": "不通过",
            "summary": "第7页检测依据第(3)、(4)项引用标准时括号混用",
        }
    ]
    out = _downgrade_table_layout_items(items, _quality([210]))
    assert out[0]["match"] == "不通过"


def test_downgrade_keeps_non_offset_items() -> None:
    items = [
        {
            "aNo": 1,
            "field": "缺陷描述",
            "type": "错别字",
            "match": "不通过",
            "summary": "第151页序号145的缺陷描述中裂缝长度误写为360m，应为360mm",
        },
        {
            "aNo": 2,
            "field": "页码",
            "type": "页码异常",
            "match": "不通过",
            "summary": "第108、110页页脚编码处缺空格",
        },
    ]
    out = _downgrade_table_layout_items(items, _quality([151, 108, 110]))
    assert [item["match"] for item in out] == ["不通过", "不通过"]


def test_downgrade_range_pages_majority_table() -> None:
    items = [
        {
            "aNo": 1,
            "field": "格式异常",
            "type": "格式异常",
            "match": "不通过",
            "summary": "第13-23页表格的“缺陷描述”列标题文字错位，典型照片与度拼接（第13-23页）",
        }
    ]
    out = _downgrade_table_layout_items(items, _quality(list(range(13, 24))))
    assert out[0]["match"] == "待确认"


def test_drop_self_dismissed_item() -> None:
    items = [
        {
            "aNo": 1,
            "field": "其他",
            "type": "其他",
            "match": "不通过",
            "summary": "多页表头出现“典型照片度”拼接文字，属表格抽取伪影，符合规则无需处置（第205-215页）",
        },
        {
            "aNo": 2,
            "field": "缺陷描述",
            "type": "错别字",
            "match": "不通过",
            "summary": "第151页序号145的裂缝长度误写为360m，应为360mm",
        },
    ]
    out = _drop_self_dismissed_items(items)
    assert len(out) == 1
    assert out[0]["aNo"] == 2


def test_drop_removes_pending_self_dismissed_item() -> None:
    """自述「无需处置」的条目即使标待确认也属噪音，一并丢弃"""
    items = [
        {
            "aNo": 1,
            "field": "备注",
            "type": "字段缺失",
            "match": "待确认",
            "summary": "第255页备注字段值位为空，疑为抽取残缺而非漏填，无需处置",
        }
    ]
    out = _drop_self_dismissed_items(items)
    assert out == []


def test_downgrade_number_item_on_table_page() -> None:
    items = [
        {
            "aNo": 1,
            "field": "序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "第210页缺陷记录的序号出现1199、200，存在编号异常",
        }
    ]
    out = _downgrade_table_layout_items(items, _quality([210]))
    assert out[0]["match"] == "待确认"


def test_drop_duplicate_page_item_on_table_pages() -> None:
    items = [
        {
            "aNo": 1,
            "field": "内容连续性",
            "type": "内容不连续",
            "match": "不通过",
            "summary": "第244、第248、第250页正文完全一致，疑似重复页",
        }
    ]
    out = _drop_page_rule_items(items, _quality([244, 248, 250]))
    assert out == []


def test_drop_page_rule_keeps_non_table_pages() -> None:
    items = [
        {
            "aNo": 1,
            "field": "内容连续性",
            "type": "内容不连续",
            "match": "不通过",
            "summary": "第7、第9页正文完全一致，疑似重复页",
        }
    ]
    out = _drop_page_rule_items(items, _quality([210, 211]))
    assert len(out) == 1


def test_downgrade_space_format_item() -> None:
    items = [
        {
            "aNo": 1,
            "field": "页码",
            "type": "页码异常",
            "match": "不通过",
            "summary": "第119页、第124页页脚页码与“共251页”之间缺少空格",
        }
    ]
    out = _downgrade_table_layout_items(items, _quality([119, 124]))
    assert out[0]["match"] == "待确认"
