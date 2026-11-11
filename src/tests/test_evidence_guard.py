"""证据复核三件套测试：空 diff 熔断 / 结论-依据一致性 / 全文聚类

样本取自线上真实误判：
- aNo1：页眉「报告编号」误写为「报告编号」（两侧文本完全相同）
- aNo2：检测鉴定人字段缺失（签字为手写/图片，文本层不可判）
- aNo4：页眉编号与全文一致、无格式错误，却判「不通过」
- aNo3：缺陷描述语句不通（真实缺陷，必须保留，不能被复核误伤）
"""
import json
from typing import Any, Dict, List

from graphs.nodes._evidence_guard_helper import (
    detect_extraction_noise,
    extract_rewrite_target,
    has_empty_diff,
    is_rewrite_traceable,
    norm_strict,
    is_na_row,
    is_na_token,
    build_clusters,
    cluster_field,
    evidence_pair,
    guard_audit_json,
    guard_item,
    guard_payload,
    has_affirmative_claim,
    has_empty_diff,
    has_negative_claim,
)


def _items() -> List[Dict[str, Any]]:
    """线上四条样本"""
    return [
        {
            "aNo": 1,
            "field": "页眉",
            "type": "错别字",
            "match": "不通过",
            "summary": "第203页页眉将“报告编号”误写为“报告编号”",
        },
        {
            "aNo": 2,
            "field": "检测鉴定人",
            "type": "字段缺失",
            "match": "待确认",
            "summary": "第3页签字表中检测鉴定人对应姓名、职业资格/职称证书编号、职称字段值为空；签字/签名/盖章通常为手写或图片，PDF 文本层无法判定是否已签，需人工复核",
        },
        {
            "aNo": 3,
            "field": "缺陷描述",
            "type": "语句不通",
            "match": "不通过",
            "summary": "共 3 处：1) 第144页138号缺陷描述中“竖向 3条，层 水平4条”语句不通，应为三层的竖向、水平裂缝；2) 第210页缺陷描述“墙面裂纹(竖向条)(L=1780mm，d层=0.12mm)”语句不通；3) 第213页缺陷描述“吊顶渗水”表述不完整",
        },
        {
            "aNo": 4,
            "field": "页眉",
            "type": "其他",
            "match": "不通过",
            "summary": "第239、240、241页页眉的报告编号为BA001JD04260110，与其他页一致，但对应页脚页码分别为235、236、237，无格式错误",
        },
    ]


def _report(pages: Dict[int, str]) -> str:
    """构造带【第N页】标记的报告全文"""
    return "".join(f"【第{int(page)}页】\n{text}\n" for page, text in sorted(pages.items()))


# ---------------- 基础解析 ----------------


def test_evidence_pair_parses_wrong_and_right():
    assert evidence_pair("第203页页眉将“报告编号”误写为“报告编号”") == ("报告编号", "报告编号")
    assert evidence_pair("“异意”应为“异议”") == ("异意", "异议")
    assert evidence_pair("没有配对写法的描述") == ("", "")


def test_empty_diff_only_hits_identical_sides():
    assert has_empty_diff("将“报告编号”误写为“报告编号”") is True
    # 全角/半角、空白差异不影响「相同」判定
    assert has_empty_diff("将“ＢＡ００１”误写为“BA001”") is True
    # 真正不同的错别字不得被熔断
    assert has_empty_diff("“框加结构”应为“框架结构”") is False


def test_affirmative_and_negative_claim_are_separated():
    assert has_affirmative_claim("与其他页一致，无格式错误") is True
    assert has_negative_claim("与其他页一致，无格式错误") is False
    assert has_negative_claim("第5页报告编号与其他页不一致") is True
    assert has_affirmative_claim("第5页报告编号与其他页不一致") is False


# ---------------- 三条核心规则 ----------------


def test_rule1_empty_diff_rejects_false_positive():
    """aNo1：两侧文本完全相同 → 空 diff 熔断，剔除该条"""
    kept, action = guard_item(_items()[0], {})
    assert kept == {}
    assert action["action"] == "reject"
    assert action["rule"] == "R1_空diff熔断"


def test_rule2_direction_mismatch_rejects_contradiction():
    """aNo4：摘要说「与其他页一致 / 无格式错误」却判不通过 → 剔除"""
    kept, action = guard_item(_items()[3], {})
    assert kept == {}
    assert action["action"] == "reject"
    assert action["rule"] == "R2_结论方向与依据相反"


def test_rule3_capability_limit_reclassifies_to_manual():
    """能力边界（图片/文本层不可读）→ 改归类为「人工复核」+ 待确认"""
    item = {
        "aNo": 9,
        "field": "印章",
        "type": "格式异常",
        "match": "不通过",
        "summary": "第8页印章图片模糊，文字无法识别，无法判定印章是否清晰",
    }
    patched, action = guard_item(item, {})
    assert action["action"] == "downgrade"
    assert action["rule"] == "R3_能力边界改归类"
    assert patched["match"] == "待确认"
    assert patched["type"] == "人工复核"
    assert "人工复核" in patched["summary"]


def test_rule11_signature_slot_missing_rejected():
    """aNo2：签字表整行在文本层会被拆散、签章为手写/图片 → 「字段缺失」不成立，直接撤销

    线上反馈：该项连续多轮被报出但实际并非缺陷，转人工后仍需人工逐条排除，
    因此不再保留「待确认」，直接剔除。
    """
    patched, action = guard_item(_signer_item(), {}, _BLANK_REPORT)
    assert patched == {}
    assert action["action"] == "reject"
    assert action["rule"] == "R11_签章栏位文本层不可判"


def test_extraction_noise_case_is_rejected():
    """aNo3：原文经核对为「墙面裂纹，粉刷层 / 起壳，柱与墙连接 / 处开裂(竖向3 条，水平4 条)」
    的正确表述，PDF 换行把「粉刷层」的「层」粘进括号 → 整条按抽取失真剔除（R9）"""
    original = _items()[2]
    patched, action = guard_item(original, {})
    assert patched is None, "抽取串行导致的误判必须整条剔除"
    assert action["rule"] == "R9_抽取串行失真"
    assert "抽取" in action["reason"]


def test_guard_payload_stats_on_real_sample():
    """四条样本整体复核：全部驳回
    （aNo1 空 diff / aNo2 签章栏位不可判 / aNo3 抽取失真 / aNo4 方向相悖）"""
    payload = {"non_compliant_items": _items(), "status": "不通过"}
    result, actions, stats = guard_payload(payload, {})

    assert stats["total"] == 4
    assert stats["rejected"] == 4
    assert stats["downgraded"] == 0
    assert stats["kept"] == 0

    assert result["non_compliant_items"] == []
    assert result["status"] == "通过", "0 条时不得维持不通过"


# ---------------- 全文聚类 ----------------


def test_cluster_single_bucket_marks_consistent():
    """全文页眉编号完全一致 → 唯一簇，天然通过"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文第一页",
            2: "报告编号：BA001JD04260110\n正文第二页",
            3: "报告编号：BA001JD04260110\n正文第三页",
        }
    )
    cluster = cluster_field(report, "页眉")
    assert cluster["sampleCount"] == 3
    assert cluster["consistent"] is True
    assert cluster["majority"] == "BA001JD04260110"
    assert cluster["outliers"] == []


def test_cluster_detects_outlier_page():
    """出现离群页 → 保留结论并定位离群页"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
            4: "报告编号：BA001JD0426011O\n正文",
        }
    )
    cluster = cluster_field(report, "页眉")
    assert cluster["consistent"] is False
    assert cluster["outliers"][0]["pages"] == [4]


def test_cluster_rejects_consistency_claim_when_single_bucket():
    """聚类唯一簇时，「页眉不一致」类结论被剔除（aNo1/aNo4 的第二道防线）"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
        }
    )
    clusters = build_clusters(report, ["页眉"])
    item = {
        "aNo": 1,
        "field": "页眉",
        "type": "其他",
        "match": "不通过",
        "summary": "第2页页眉编号与全文存在差异",
    }
    kept, action = guard_item(item, clusters)
    assert kept == {}
    assert action["rule"] == "R5_全文聚类唯一簇"


def test_cluster_keeps_outlier_claim_with_evidence():
    """真的有离群页时，结论保留并补上聚类证据"""
    report = _report(
        {
            1: "报告编号：BA001JD04260110\n正文",
            2: "报告编号：BA001JD04260110\n正文",
            3: "报告编号：BA001JD04260110\n正文",
            4: "报告编号：BA001JD0426011O\n正文",
        }
    )
    clusters = build_clusters(report, ["页眉"])
    item = {
        "aNo": 1,
        "field": "页眉",
        "type": "其他",
        "match": "不通过",
        "summary": "第4页页眉编号存在差异",
    }
    kept, action = guard_item(item, clusters)
    assert action["rule"] == "R6_全文聚类离群页"
    assert "全文聚类" in kept["summary"]


# ---------------- 兜底 ----------------


def test_guard_audit_json_handles_invalid_and_empty():
    assert guard_audit_json("", "x", {})[0] == ""
    assert guard_audit_json("not json", "x", {})[0] == "not json"
    assert guard_audit_json("[1,2,3]", "x", {})[0] == "[1,2,3]"


def test_guard_audit_json_roundtrip_keeps_json_valid():
    raw = json.dumps({"non_compliant_items": _items(), "status": "不通过"}, ensure_ascii=False)
    patched, actions, stats = guard_audit_json(raw, "文档内容格式审核", {})
    payload = json.loads(patched)
    assert isinstance(payload["non_compliant_items"], list)
    assert stats["rejected"] == 4
    assert payload["status"] == "通过", "条目全部剔除后不得再维持「不通过」"
    assert all(action.get("source") == "文档内容格式审核" for action in actions)


# ---------------- 结构盲区回归：顶层裸数组必须同样受控 ----------------

def test_top_level_array_payload_is_guarded():
    """审核结果顶层是裸数组时，复核不得空转（历史缺陷：isinstance(dict) 直接放行）"""
    raw = json.dumps(_items(), ensure_ascii=False)
    patched, actions, stats = guard_audit_json(raw, "文档内容格式审核", {})
    payload = json.loads(patched)
    assert isinstance(payload, list), "输出必须保持数组形态，避免破坏下游解析"
    assert stats["rejected"] == 4
    assert stats["downgraded"] == 0
    assert len(actions) == 4, "4 条各有一次处置动作"
    # aNo1 空 diff / aNo2 签章栏位 / aNo3 抽取失真 / aNo4 结论方向相反 → 全部剔除
    assert payload == []


def test_non_item_array_payload_untouched():
    """元素不是对象的数组（如 [1,2,3]）不属于审核结果，必须原样返回"""
    assert guard_audit_json("[1,2,3]", "x", {})[0] == "[1,2,3]"


# ---------------- 语义类依据核验（R7）----------------

def test_semantic_partial_weak_kept_with_hint():
    """多问题合并条目：部分子项无改写建议 → 保留不通过，但必须标注依据不足处"""
    item = {
        "aNo": 3,
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": (
            "共 3 处：1) 第144页缺陷描述“柱与墙连接处开裂墙面裂纹”语句不通，"
            "应为“柱与墙连接处开裂，墙面裂纹”；2) 第210页缺陷描述“墙面裂纹”语句不通；"
            "3) 第213页缺陷描述“吊顶渗水”表述不完整"
        ),
    }
    patched, action = guard_item(item, {})
    assert patched["match"] == "不通过", "第 1 处有明确改写建议，不能整条降级"
    assert "复核提示" in patched["summary"]
    assert "第 2、3 处" in patched["summary"]
    assert action["rule"] == "R7_语义类依据缺失"


def test_semantic_all_weak_downgraded():
    """全部子项都无改写建议/缺失要素 → 依据不足，降级待确认"""
    item = {
        "aNo": 5,
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": "共 2 处：1) 第210页“墙面裂纹”语句不通；2) 第213页“吊顶渗水”表述不完整",
    }
    patched, action = guard_item(item, {})
    assert patched["match"] == "待确认"
    assert action["action"] == "downgrade"


def test_semantic_with_missing_element_not_weak():
    """说清「缺什么」属于有效依据，不得降级"""
    item = {
        "aNo": 6,
        "field": "缺陷描述",
        "type": "表述不完整",
        "match": "不通过",
        "summary": "共 2 处：1) 第213页“吊顶渗水”未说明渗漏面积；2) 第220页“墙面裂缝”未注明宽度",
    }
    patched, action = guard_item(item, {})
    assert patched["match"] == "不通过"
    assert action == {}


# ---------------- R8：不适用占位符熔断 ----------------

_NA_REPORT = (
    "【第1页】\n报告编号：BA001JD04260110\n"
    "【第3页】\n委托单位   /   /   /\n检测人  张三  工程师  ZJ-001  张三\n"
)
_BLANK_REPORT = "【第1页】\n报告编号：BA001JD04260110\n【第3页】\n委托单位\n"


def _blank_item():
    """普通字段（非签章栏位）的缺失条目，用于验证占位符熔断与能力边界降级"""
    return {
        "aNo": 2,
        "field": "委托单位",
        "type": "字段缺失",
        "match": "待确认",
        "summary": "第3页委托单位、委托单位地址字段值为空，PDF 文本层无法判定，需人工复核",
    }


def _signer_item():
    return {
        "aNo": 2,
        "field": "检测鉴定人",
        "type": "字段缺失",
        "match": "待确认",
        "summary": (
            "第3页签字表中检测鉴定人对应姓名、职业资格/职称证书编号、职称字段值为空；"
            "签字/签名/盖章通常为手写或图片，PDF 文本层无法判定是否已签，需人工复核"
        ),
    }


def test_na_placeholder_rejects_missing_field():
    """/ 表示该栏不适用，取值留空属正常约定 → 必须撤销「字段缺失」，而不是转人工"""
    patched, action = guard_item(_blank_item(), {}, _NA_REPORT)
    assert patched == {}, "占位符行不应保留任何结论"
    assert action["action"] == "reject"
    assert action["rule"] == "R8_不适用占位符熔断"


def test_real_blank_still_goes_to_manual_review():
    """真空白（无占位符）不得被 R8 放行，仍应转人工复核"""
    patched, action = guard_item(_blank_item(), {}, _BLANK_REPORT)
    assert patched != {}
    assert patched["type"] == "人工复核"
    assert action["rule"] == "R3_能力边界改归类"


def test_no_report_text_keeps_previous_behaviour():
    """无原文时无法核验占位符，行为必须与改造前一致（转人工），不得误撤"""
    patched, action = guard_item(_blank_item(), {})
    assert patched["match"] == "待确认"
    assert action["rule"] == "R3_能力边界改归类"


def test_na_row_requires_multiple_placeholder_columns():
    """单列取值 / 不足以判定「整行不适用」，避免把真实字段值放行"""
    assert is_na_row("/   /   /") is True
    assert is_na_row("/") is False
    assert is_na_row("张三  工程师  ZJ-001") is False


def test_na_tokens_cover_common_placeholders():
    for token in ["/", "／", "-", "—", "无", "N/A", "不适用", "无需"]:
        assert is_na_token(token) is True, token
    # 空串/纯空白不是占位符：字段标签存在但值为空属「字段缺失」，必须判不通过
    for token in ["张三", "ZJ-001", "工程师", "", "   "]:
        assert is_na_token(token) is False, token


# ---------------- 长报告：状态里只有 cache:// 引用，必须解引用 ----------------

def test_cached_report_text_ref_is_resolved():
    """长报告在状态中只存 cache://doc/report/<digest>，复核必须解引用才是全文

    否则占位符核验(R8)与全文聚类(R5)会静默失效——这是线上「改了却没生效」的根因。
    """
    from graphs.nodes._doc_text_cache import TEXT_REF_PREFIX, read_doc_text, store_doc_text

    pages = "【第1页】\n正文填充" + "x" * 200 + "\n【第3页】\n委托单位   /   /   /\n" + "".join(
        f"【第{i}页】\n正文填充内容{'x' * 200}\n" for i in range(4, 30)
    )
    ref = store_doc_text("report", pages)
    assert ref.startswith(TEXT_REF_PREFIX), "长文本应转为缓存引用"
    assert len(ref) < 100 and len(pages) > 4000

    resolved = read_doc_text(ref)
    assert resolved == pages, "解引用后必须是全文"

    # 用引用字符串直接当正文 → 查不到 /，条目不剔除（复现线上失效）
    item = _blank_item()
    patched_raw, _ = guard_item(dict(item), {}, ref)
    assert patched_raw != {}, "未解引用时命中不了占位符"

    # 解引用后 → 正常剔除
    patched, action = guard_item(dict(item), {}, resolved)
    assert patched == {}
    assert action["rule"] == "R8_不适用占位符熔断"


# ---------------- B：抽取串行失真识别 ----------------

def test_serial_noise_detected():
    """换行串行导致的字符错位，必须识别为抽取失真而非原文语病"""
    assert detect_extraction_noise("竖向 3条，层 水平4条").startswith("数量与量词串行错位")
    assert detect_extraction_noise("墙面裂纹(L=1780mm，d层=0.12mm)").startswith("参数字母与汉字量词粘连")


def test_normal_wording_not_flagged_as_noise():
    """正常表述里出现「层」「条」不得误判"""
    for text in [
        "防水层 3 条厚度 200mm",
        "混凝土层厚度不足，应为 200mm",
        "竖向3条、水平4条",
    ]:
        assert detect_extraction_noise(text) == "", text


def test_serial_noise_item_rejected():
    """真实原文为「粉刷层/竖向3条/水平4条」，抽取把「层」粘进括号 → 整条撤销"""
    item = {
        "aNo": 3,
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": (
            "共 3 处：1) 第144页138号缺陷描述中“竖向 3条，层 水平4条”语句不通，"
            "应为三层的竖向、水平裂缝；2) 第210页缺陷描述“墙面裂纹(竖向条)"
            "(L=1780mm，d层=0.12mm)”语句不通；3) 第213页缺陷描述“吊顶渗水”表述不完整"
        ),
    }
    patched, action = guard_item(item, {})
    assert patched is None, "三处均属抽取失真或无依据，整条撤销"
    assert action["rule"] == "R9_抽取串行失真"


def test_serial_noise_partial_keeps_real_issue():
    """部分子项为抽取失真、部分为真缺陷时，保留真缺陷并标注"""
    item = {
        "aNo": 7,
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": (
            "共 2 处：1) 第30页“d层=0.12mm”语句不通；"
            "2) 第40页“裂缝宽度超限”语句不通，应为“裂缝宽度超出限值 0.3mm”"
        ),
    }
    patched, action = guard_item(item, {})
    assert patched is not None
    assert patched["match"] == "不通过"
    assert "复核提示" in patched["summary"]


# ---------------- A：改写建议可追溯 ----------------

def test_rewrite_target_extracted():
    assert extract_rewrite_target("竖向3条语句不通，应为三层的竖向、水平裂缝") == "三层的竖向、水平裂缝"
    assert extract_rewrite_target("本句没有改写建议") == ""


def test_rewrite_with_absent_number_not_traceable():
    """建议里出现原文没有的量化信息（三层）→ 凭空推断，不可追溯"""
    report = "【第144页】\n墙面裂纹，粉刷层起壳，处开裂(竖向3 条，水平4 条)(L=900mm，d=4.0mm)"
    assert is_rewrite_traceable("三层的竖向、水平裂缝", report) is False


def test_rewrite_with_present_number_traceable():
    """建议里的量化信息在原文中可找到（3条 → 三条，汉字数字归一）→ 可追溯"""
    report = "【第144页】\n处开裂(竖向3 条，水平4 条)"
    assert is_rewrite_traceable("竖向三条、水平四条", report) is True


def test_untraceable_rewrite_sub_item_not_counted_as_evidence():
    item = {
        "aNo": 8,
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": "共 2 处：1) 第144页“竖向3条”语句不通，应为“三层竖向裂缝”；2) 第213页“吊顶渗水”表述不完整",
    }
    report = "【第144页】\n处开裂(竖向3 条，水平4 条)\n【第213页】\n吊顶渗水"
    patched, action = guard_item(item, {}, report)
    assert patched is None, "两处均无有效依据，整条撤销"
    assert action["rule"] in {"R9_抽取串行失真", "R7_语义类依据缺失"}


# ---------------- R1 回归：标点差异不属于空 diff ----------------

def test_punctuation_only_diff_is_not_empty_diff():
    """仅标点不同（少一个逗号）是真实差异，R1 不得误熔断"""
    assert has_empty_diff("将“柱与墙连接处开裂墙面裂纹”误写为“柱与墙连接处开裂，墙面裂纹”") is False


def test_identical_pair_is_empty_diff():
    assert has_empty_diff("第203页页眉将“报告编号”误写为“报告编号”") is True


def test_norm_strict_keeps_punctuation():
    assert norm_strict("墙面裂纹，粉刷层") == "墙面裂纹,粉刷层"
    assert norm_strict("ＡＢ　Ｃ") == "abc"


# ---------------- 源头抑制：线上反馈的三条错误结论不得再产出 ----------------

def test_source_suppresses_three_reported_false_positives():
    """线上反馈（连续多轮复现）：
    aNo1 页眉「报告编号」误写为「报告编号」（两侧同文）→ 空 diff，源头剔除；
    aNo2 签字表检测鉴定人字段为空 → 签章栏位文本层不可判，源头剔除；
    aNo3 缺陷描述 3 处「语句不通」（2 处抽取串行失真 + 1 处无依据）→ 整条剔除。
    """
    from graphs.nodes.format_audit_node import _drop_unverifiable_language_items, _resolve_layout_missing

    a_no1, a_no2, a_no3 = _items()[0], _items()[1], _items()[2]

    assert _drop_unverifiable_language_items([a_no1], report_text="") == []
    assert _drop_unverifiable_language_items([a_no3], report_text="") == []
    assert _resolve_layout_missing([a_no2], {}, None, "") == []


def test_source_keeps_traceable_language_issue():
    """改写建议可在原文追溯时不得抑制，避免过滤误伤真实语病"""
    from graphs.nodes.format_audit_node import _drop_unverifiable_language_items

    item = {
        "field": "缺陷描述",
        "type": "语句不通",
        "match": "不通过",
        "summary": "第30页“竖向3条裂缝”语句不通，应为“竖向3条、水平4条裂缝”",
    }
    report = "【第30页】\n竖向3 条，水平4 条"
    kept = _drop_unverifiable_language_items([item], report_text=report)
    assert len(kept) == 1
