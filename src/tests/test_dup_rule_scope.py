"""「检测过程记录重复」判定口径的离线单测。

覆盖 4 类误报来源与修复口径：
1. 页眉/页脚固定行不参与判重（关键词 + 位置×跨页频次）；
2. 指纹为整行归一化文本（不截断），避免「前缀相同、后文不同」被判重复；
3. 默认只认跨页重复，同页重复仅作提示（表格/版式抽取伪影）；
4. 判重阈值来自 assets/rules/dup_check_cfg.json，配置非法时回退默认值。
同时校验「真实页码」能通过 page_spans 反查，而不是拿分片页范围充数。
"""
import json
import os
import sys
from typing import Any, Dict, List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src"))

from graphs.nodes._prescreen_helper import (  # noqa: E402
    DUP_DEFAULTS,
    data_duplicate_groups,
    fixed_line_keys,
    hint_signals,
    iter_lines_with_page,
    load_dup_config,
    page_at_offset,
    rule_signals,
    same_page_repeat_groups,
)
from graphs.nodes.issue_reduce_node import _is_duplication_item  # noqa: E402
from graphs.nodes._issue_merge_helper import slim_audit_items  # noqa: E402
from graphs.loop_graph import _build_dup_issue  # noqa: E402

# 无「报告编号/页码」等关键词的页眉（只能靠位置×跨页频次识别）
HEADER_PLAIN = "井湾子家具城 C 座房屋现状普查报告（本页内容仅用于内部核查与归档管理）"
# 带关键词的页眉（靠关键词直接排除）
HEADER_KEYWORD = "井湾子家具城 C 座房屋现状普查报告 报告编号：BA001JD04260110（第{start}-257页）"
RECORD_A = "构件编号A1：回弹法检测16个测区，实测平均回弹值32.1MPa，碳化深度1.5mm，推定强度等级C30。"
RECORD_B = "构件编号B2：回弹法检测16个测区，实测平均回弹值30.4MPa，碳化深度2.0mm，推定强度等级C25。"
COMMON_PREFIX = (
    "本次普查对C座房屋结构现状逐户核查，重点记录承重墙体裂缝分布、楼板挠度、围护结构损伤情况，"
    "并按户留存影像资料与文字记录，核查方式为入户实测、外观检查与构件尺寸复核，核查结论为"
)


def _build_doc(pages: List[str]) -> Tuple[str, List[Dict[str, Any]]]:
    """逐页文本 → (整篇文本, page_spans)；page_spans 记录每页字符区间用于反查真实页码"""
    parts: List[str] = []
    spans: List[Dict[str, Any]] = []
    offset: int = 0
    for index, page_text in enumerate(pages):
        block = page_text + "\n"
        spans.append({"page": index + 1, "start": offset, "end": offset + len(block)})
        parts.append(block)
        offset += len(block)
    return "".join(parts), spans


# ---------------- 1. 固定行（页眉/页脚） ----------------


def test_header_line_excluded_by_position_and_frequency() -> None:
    pages = [HEADER_PLAIN + "\n" + RECORD_A for _ in range(6)]
    text, spans = _build_doc(pages)
    keys = fixed_line_keys(text, spans, min_pages=3, edge_lines=3)
    assert keys, "跨页页眉应被识别为固定行"
    assert data_duplicate_groups(text, spans) == []


def test_header_line_excluded_by_keyword() -> None:
    pages = [HEADER_KEYWORD.format(start=107 + i * 10) + "\n" + RECORD_A for i in range(4)]
    text, spans = _build_doc(pages)
    assert data_duplicate_groups(text, spans) == []
    assert [signal for signal in rule_signals(text, spans) if "重复" in signal] == []


def test_two_page_chunk_footer_not_judged_as_duplicate() -> None:
    """分片只含两页时（如第6、7页），相邻两页的「公司名+网址」页脚不得判为正文重复"""
    footer_a = "中大智能科技股份有限公司                             www.zdjtcm.com"
    footer_b = "中大智能科技股份有限公司                                        www.zdjtcm.com"
    pages = [
        "井湾子家具城 C 座外观照一\n图 1-1 电力隧道与井湾子家具城平面位置图\n" + footer_a,
        "该房屋基本情况如表5-1所示，建筑平面示意图详见报告附图第7.1节。\n" + footer_b,
    ]
    text, spans = _build_doc(pages)
    assert "中大智能科技股份有限公司www.zdjtcm.com" in fixed_line_keys(text, spans, min_pages=3, edge_lines=3)
    assert data_duplicate_groups(text, spans) == []


def test_two_page_chunk_body_duplicate_still_detected() -> None:
    """正文逐字重复（跨两页）仍必须命中，不能被固定行规则误伤"""
    body = "检测结果表明该房屋部分构件存在明显开裂，裂缝宽度已超过规范限值要求。"
    pages = [
        "第一页正文内容若干行。\n" + body + "\n页尾一\n页尾二\n页尾三",
        "第二页正文内容若干行。\n" + body + "\n页尾一\n页尾二\n页尾三",
    ]
    text, spans = _build_doc(pages)
    groups = data_duplicate_groups(text, spans)
    assert len(groups) == 1
    assert groups[0]["real_pages"] == [1, 2]
    assert groups[0]["evidence"] == "verbatim"


# ---------------- 2. 指纹不碰撞 ----------------


def test_prefix_collision_not_treated_as_duplicate() -> None:
    line_a = COMMON_PREFIX + "主体结构基本完好，未发现影响安全的缺陷。"
    line_b = COMMON_PREFIX + "部分构件存在轻微损伤，建议进行局部修缮处理。"
    text, spans = _build_doc([line_a, line_b])
    assert len(COMMON_PREFIX) > 64
    assert data_duplicate_groups(text, spans) == []


def test_punctuation_only_difference_is_data_level() -> None:
    line_a = RECORD_A + "，符合设计要求。"
    line_b = RECORD_A + " 符合设计要求。"
    text, spans = _build_doc([line_a, line_b])
    groups = data_duplicate_groups(text, spans)
    assert len(groups) == 1
    assert groups[0]["evidence"] == "data"
    assert groups[0]["real_pages"] == [1, 2]


# ---------------- 3. 跨页 vs 同页 ----------------


def test_cross_page_duplicate_detected_with_real_pages() -> None:
    text, spans = _build_doc(["检测记录如下：\n" + RECORD_A, "续页内容：\n" + RECORD_A])
    groups = data_duplicate_groups(text, spans)
    assert len(groups) == 1
    assert groups[0]["count"] == 2
    assert groups[0]["evidence"] == "verbatim"
    assert groups[0]["real_pages"] == [1, 2]
    assert "数据重复1组" in rule_signals(text, spans)


def test_same_page_duplicate_hint_only() -> None:
    text, spans = _build_doc(["表格抽取结果：\n" + RECORD_A + "\n" + RECORD_A])
    assert data_duplicate_groups(text, spans) == []
    assert len(same_page_repeat_groups(text, spans)) == 1
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    cfg["cross_page_only"] = False
    assert len(data_duplicate_groups(text, spans, cfg)) == 1
    assert any("同页重复" in hint for hint in hint_signals(text, spans))


# ---------------- 4. 配置生效与兜底 ----------------


def test_config_min_group_takes_effect(tmp_path: Any) -> None:
    config_path = os.path.join(str(tmp_path), "dup_check_cfg.json")
    with open(config_path, "w", encoding="utf-8") as fd:
        json.dump({"min_group": 3}, fd)
    cfg = load_dup_config(config_path)
    assert cfg["min_group"] == 3
    text, spans = _build_doc(["记录：\n" + RECORD_A, "续页：\n" + RECORD_A])
    assert data_duplicate_groups(text, spans, cfg) == []
    assert len(data_duplicate_groups(text, spans)) == 1


def test_invalid_config_falls_back_to_defaults(tmp_path: Any) -> None:
    config_path = os.path.join(str(tmp_path), "dup_check_cfg.json")
    with open(config_path, "w", encoding="utf-8") as fd:
        fd.write("{not-json")
    cfg = load_dup_config(config_path)
    assert cfg == DUP_DEFAULTS
    missing = load_dup_config(os.path.join(str(tmp_path), "absent.json"))
    assert missing == DUP_DEFAULTS


# ---------------- 5. 页码反查 ----------------


def test_page_at_offset_maps_to_real_page() -> None:
    text, spans = _build_doc(["第一页正文", "第二页正文"])
    offset = text.find("第二页正文")
    assert page_at_offset(spans, offset) == 2
    pages = [page for _offset, line, page in iter_lines_with_page(text, spans) if line]
    assert pages == [1, 2]


def test_dup_issue_carries_real_pages_and_samples() -> None:
    text, spans = _build_doc(["首页：\n" + RECORD_A, "尾页：\n" + RECORD_A])
    groups = data_duplicate_groups(text, spans)
    issue = _build_dup_issue({"chunk_id": 3, "pages": "1-2"}, groups)
    summary = str(issue["summary"])
    assert "第1页" in summary and "第2页" in summary
    assert issue["dup_pages"] == [1, 2]
    assert issue["dup_evidence"] == "verbatim"
    assert issue["page"] == "1-2"


# ---------------- 6. 合并层入桶口径 ----------------


def test_page_number_issue_not_treated_as_content_duplication() -> None:
    page_issue = {"field": "页码", "type": "页码异常", "summary": "第8页页码重复出现"}
    assert _is_duplication_item(page_issue) is False
    content_issue = {"field": "检测过程记录重复", "type": "其他", "summary": "同一段记录重复"}
    assert _is_duplication_item(content_issue) is True


def test_slim_audit_items_keeps_duplicate_summary_stable() -> None:
    """摘要已写明「涉及第 4、6 页」时，不应再追加误导性的「（第4-6页）」页范围"""
    summary = "全文检出 1 组内容重复（涉及第 4、6 页），其中含逐字重复。A：某条记录；B：某条记录。"
    slimmed = slim_audit_items(
        [{"field": "检测过程记录重复", "type": "其他", "match": "不通过", "summary": summary, "page": "4-6"}]
    )
    assert slimmed[0]["summary"] == summary
    assert set(slimmed[0].keys()) == {"aNo", "field", "type", "match", "summary"}
