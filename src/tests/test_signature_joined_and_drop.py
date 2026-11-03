"""回归测试：签字类缺失降级、拼接编号识别、表格错位类直接剔除

对应线上误报：
1. 「检测鉴定人 字段缺失（签字表姓名/证书编号/职称/签字均为空）」——签字栏为手写/图片，文本层为空不代表未签
2. 「缺陷序号缺28，仅出现29、128」——1|28 相邻单元格压成 128
3. 「第7页表4-1备注列与有效期拼接，排版错位」——多列表格页抽取伪影，按口径直接剔除
"""

from typing import Any, Dict, List

from graphs.nodes._number_claim_guard import _joined_number_present, guard_number_claims
from graphs.nodes.format_audit_node import _downgrade_table_layout_items, _resolve_layout_missing

PAGE7_TABLE: str = (
    "【第7页】\n"
    "序号   设备名称     规格型号    唯一性编号      有效期      备注\n"
    "1      回弹仪       HT-225     SB-2021-001    2025-06-30  良好无异常\n"
    "2      钢筋扫描仪   ZBL-R630   SB-2021-002    2025-08-15  良好无异常\n"
    "3      超声波仪     UST-100    SB-2021-003    2025-09-01  良好无异常\n"
)

PAGE7_PLAIN: str = "【第7页】\n第一句普通文字。\n第二句普通文字。\n第三句普通文字。\n"


def _layout_item() -> List[Dict[str, Any]]:
    return [
        {
            "field": "仪器设备投入一览表-备注",
            "type": "格式异常",
            "match": "不通过",
            "summary": "第7页表4-1中3台仪器的备注列内容与有效期拼接，排版错位",
        }
    ]


def test_layout_offset_dropped_in_drop_mode() -> None:
    """多列表格页的错位类结论按口径直接剔除，不再产出任何条目"""
    result = _downgrade_table_layout_items(_layout_item(), {"table_pages": []}, PAGE7_TABLE, drop=True)
    assert result == []


def test_layout_offset_downgraded_by_default() -> None:
    """默认模式保持既有行为：降级为待确认，保留原描述"""
    result = _downgrade_table_layout_items(_layout_item(), {"table_pages": []}, PAGE7_TABLE)
    assert result[0]["match"] == "待确认"


def test_layout_offset_kept_on_plain_text_page() -> None:
    """普通文字页不满足多列形态，错位类结论不得被剔除"""
    result = _downgrade_table_layout_items(_layout_item(), {"table_pages": []}, PAGE7_PLAIN, drop=True)
    assert result[0]["match"] == "不通过"


def test_signature_missing_downgraded_to_pending() -> None:
    """签字表类字段缺失降级待确认：签名多为手写或图片，文本层无法判定"""
    items = [
        {
            "field": "检测鉴定人",
            "type": "字段缺失",
            "match": "不通过",
            "summary": "签字表中检测鉴定人对应的姓名、证书编号、职称、签字均为空（第3页）",
        }
    ]
    result = _resolve_layout_missing(items, {}, None, "【第3页】\n检测鉴定人：___ 证书编号：___\n", {})
    assert result[0]["match"] == "待确认"
    assert "签字" in result[0]["summary"]


def test_non_signature_missing_unaffected() -> None:
    """非签字类字段缺失不被该门槛影响"""
    items = [
        {
            "field": "检测依据",
            "type": "字段缺失",
            "match": "不通过",
            "summary": "检测依据为空（第3页）",
        }
    ]
    result = _resolve_layout_missing(items, {}, None, "【第3页】\n检测依据：\n", {})
    assert result[0]["match"] == "不通过"


def test_joined_number_counts_as_present() -> None:
    """1|28 压成 128 时，点名缺失的 28 应判为存在（伪影）"""
    assert _joined_number_present("29 128 30", 28) is True

    items = [
        {
            "field": "缺陷序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "第29页缺陷序号缺28，仅出现29、128（第29页）",
        }
    ]
    report_text = "【第29页】\n缺陷序号  缺陷描述\n29  裂缝宽度0.2mm\n1 128  裂缝长度360mm\n"
    assert guard_number_claims(items, None, report_text) == []


def test_single_digit_not_treated_as_joined() -> None:
    """单位编号不启用拼接拆分：5 在 15 里不算存在，避免放掉真实缺号"""
    assert _joined_number_present("15 16", 5) is False

    items = [
        {
            "field": "病害调查表序号",
            "type": "编号不一致",
            "match": "不通过",
            "summary": "表5-3病害情况调查表缺序号5（第12页）",
        }
    ]
    report_text = "【第12页】\n表5-3 病害情况调查表\n序号  病害部位\n15  桥面\n16  支座\n"
    kept = guard_number_claims(items, None, report_text)
    assert len(kept) == 1
