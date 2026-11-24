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
    weak_duplicate_groups,
)
from graphs.nodes.issue_reduce_node import _is_duplication_item, _merge_duplication  # noqa: E402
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


# ---------------- 7. 跨页续表表头不判「记录重复」 ----------------

# BGLQ11260389 实测形态：跨页续表重复的列名行（25 字，正好卡在 min_len 门槛上）
TABLE_HEADER = "检测项目 单位 技术指标 检测结果 单项评定 备注"
ROW_P6 = "混凝土抗压强度 MPa ≥30.0 32.5 合格 无异常"
ROW_P7 = "钢筋保护层厚度 mm ≤25 22 合格 无异常"


def test_continued_table_header_not_judged_as_duplicate() -> None:
    """第 6 页表格在页中开始、第 7 页续表重复表头且数据行不同 → 不得判「记录重复」"""
    page6 = "\n".join(
        [
            "第6页 检测过程记录如下，本节记录混凝土抗压强度检测情况，说明试件制作与养护条件。",
            "试件按规范要求制作，标准养护至规定龄期后进行抗压试验，加载速率满足规范要求。",
            "试验设备经检定合格，检定证书在有效期内，试验环境温度与湿度满足规范要求。",
            "试件尺寸与数量满足规范要求，检测过程由两名持证人员共同完成并签字确认。",
            TABLE_HEADER,
            ROW_P6,
            "本节记录完毕，检测数据经复核无误。",
            "原始记录与报告数据保持一致。",
        ]
    )
    page7 = "\n".join(
        [
            TABLE_HEADER,
            ROW_P7,
            "第7页 检测过程记录如下，本节记录钢筋保护层厚度检测情况，说明测区布置与测点数量。",
            "测区按构件均匀布置，每个测区读取若干测点并取平均值作为该构件代表值。",
            "检测结果满足设计要求，未发现保护层厚度不足的情况。",
        ]
    )
    text, spans = _build_doc([page6, page7])
    # 修复前：跨页两次出现 → 成组并判「不通过」
    assert data_duplicate_groups(text, spans) == []
    assert [signal for signal in rule_signals(text, spans) if "重复" in signal] == []
    weak = weak_duplicate_groups(text, spans)
    assert len(weak) == 1
    assert weak[0]["weak_reason"] == "header"
    assert any("续表表头" in hint for hint in hint_signals(text, spans))


def test_header_with_duplicated_data_rows_still_detected() -> None:
    """表头连同数据行整块跨页重复仍属真重复，不能被表头规则放掉"""
    tail = ["本节记录完毕，检测数据经复核无误。", "原始记录与报告数据保持一致。", "检测过程符合规范要求。"]
    page_a = "\n".join(
        [
            "第1页 检测过程记录如下，说明检测方法与依据。",
            "试件按规范要求制作与养护，试验过程符合规范要求。",
            "试验设备经检定合格且在有效期内。",
            TABLE_HEADER,
            ROW_P6,
        ]
        + tail
    )
    page_b = "\n".join(
        [
            "第2页 检测过程记录如下，说明续页测量方式。",
            "测量按规范要求进行，数据记录完整。",
            "测点布置满足规范要求。",
            TABLE_HEADER,
            ROW_P6,
        ]
        + tail
    )
    text, spans = _build_doc([page_a, page_b])
    groups = data_duplicate_groups(text, spans)
    assert len(groups) == 1
    assert groups[0]["lines"][0] == ROW_P6
    assert groups[0]["evidence"] == "verbatim"
    # 表头那一组仍被识别为弱重复（仅提示），不产出结论
    assert [group["weak_reason"] for group in weak_duplicate_groups(text, spans)] == ["header"]


def test_data_level_duplicate_without_data_line_is_weak() -> None:
    """仅空格/标点差异且组内无数据行 → 版式抽取伪影，只提示不产出结论"""
    line_a = "本次检测过程按规范要求组织实施，现场检查与室内试验同步开展，未发现异常情况。"
    line_b = "本次检测过程按规范要求组织实施、 现场检查与室内试验同步开展，未发现异常情况。"
    text, spans = _build_doc([line_a, line_b])
    assert data_duplicate_groups(text, spans) == []
    weak = weak_duplicate_groups(text, spans)
    assert len(weak) == 1
    assert weak[0]["weak_reason"] == "no_data"
    assert any("版式重复" in hint for hint in hint_signals(text, spans))


def test_punctuation_difference_with_data_line_still_counted() -> None:
    """含数据行的空格/标点差异仍成组（保留结论能力），只是证据等级为 data"""
    line_a = RECORD_A + "，符合设计要求。"
    line_b = RECORD_A + " 符合设计要求。"
    text, spans = _build_doc([line_a, line_b])
    groups = data_duplicate_groups(text, spans)
    assert len(groups) == 1
    assert groups[0]["evidence"] == "data"
    assert weak_duplicate_groups(text, spans) == []


# ---------------- 8. 证据分级：弱证据降为「待确认」 ----------------


def test_dup_issue_match_graded_by_evidence() -> None:
    """规则产出层：逐字重复 → 不通过；仅空格/标点差异 → 待确认"""
    text, spans = _build_doc(["首页：\n" + RECORD_A, "尾页：\n" + RECORD_A])
    verbatim_issue = _build_dup_issue({"chunk_id": 1, "pages": "1-2"}, data_duplicate_groups(text, spans))
    assert verbatim_issue["match"] == "不通过"
    assert verbatim_issue["dup_evidence"] == "verbatim"

    line_a = RECORD_A + "，符合设计要求。"
    line_b = RECORD_A + " 符合设计要求。"
    data_text, data_spans = _build_doc([line_a, line_b])
    data_issue = _build_dup_issue(
        {"chunk_id": 2, "pages": "1-2"}, data_duplicate_groups(data_text, data_spans)
    )
    assert data_issue["match"] == "待确认"
    assert "跨页续表" in str(data_issue["summary"])


def test_merge_duplication_graded_by_evidence() -> None:
    """合并层：只有 verbatim 证据判「不通过」，data 级弱证据降为「待确认」"""
    base: Dict[str, Any] = {
        "field": "检测过程记录重复",
        "type": "其他",
        "summary": "本片段检出 2 条文字一致的重复行",
        "chunk_id": 1,
        "pages": "6-7",
        "page": "6-7",
        "scope": "context",
        "match": "不通过",
    }
    data_item = dict(base, dup_key=["头单位技术指标检测结果单项评定备注"], dup_evidence="data", dup_pages=[6, 7])
    merged = _merge_duplication([data_item])
    assert merged[0]["match"] == "待确认"
    assert "跨页续表" in str(merged[0]["summary"])

    verbatim_item = dict(base, dup_key=["某条记录"], dup_evidence="verbatim", dup_pages=[6, 7])
    merged_verbatim = _merge_duplication([verbatim_item])
    assert merged_verbatim[0]["match"] == "不通过"
    assert "逐字重复" in str(merged_verbatim[0]["summary"])

