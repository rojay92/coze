"""编号位数确定性校验用例：规则解析、长度判定、大模型长度误判纠正

规则文本取知识库真实召回内容（公路工程/水运工程专用规则 + 通用规则），
覆盖本次线上误判的两个编号：任务编号/样品编号 RFJA001JCS2610019-01 系列。
"""
from typing import Any, Dict, List

from graphs.nodes._code_length import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    allowed_lengths_by_type,
    check_length,
    extract_rule_domains,
    extract_value_domain,
    format_lengths,
    parse_allowed_lengths,
    split_sections,
)
from graphs.nodes.coding_audit_node import (
    _NUMBER_KEY_MAP,
    _collect_numbers,
    _is_length_only_reason,
    _override_length_claims,
)
from graphs.nodes._code_structure import check_segments, parse_segments
from graphs.nodes.coding_rule_fetch_node import _domain_query_token

# 公路工程 任务编号规则（真实召回文本节选）
RULE_TASK_ROAD = """共19位，完整示例：RGLA303Q04261187-01，具体如下
| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | R | 任务标识 |
特殊情况说明
1-委托流水不限于4位，4位占满后，会变成5位流水，对应的任务编号位数也会增加，例如RGLA303Q042611187-01
存在“TY”的类别代码，例如RGLA303TY04261187-01
因此任务编号位数可能有21位"""

# 通用 任务编号规则（真实召回文本节选）
RULE_TASK_COMMON = """一般情况下共19位，特殊情况下会有20位；
19位完整示例：RFJA001SCS263440-01，20位完整示例：RFJA001SCS2634400-01；"""

# 公路工程 报告编号规则（真实召回文本节选，注意原文把"报告"写成"样品"，按段落解析不受影响）
RULE_REPORT_ROAD = """共12位，完整示例：BGLQ04260039，具体如下
1-报告流水不限于4位，4位占满后，会变成5位流水，对应的报告编号位数也会增加，例如BGLQ042610039
存在“TY”的类别代码，例如BGLTY04260039
因此样品编号位数可能有14位
5-如果是修改的报告，原报告编号后面会增加X，修改多次增加多个X，例如BGLTY04260039修改一次的报告编号是BGLTY04260039X，修改两次报告编号是BGLTY04260039XX"""

# 通用 报告编号规则（机构 + 工地试验室两段）
RULE_REPORT_COMMON = """（1）机构报告编号共17位，完整示例：BTY-JGX001-260001，具体如下
1-报告流水不限于4位，4位占满后，会变成5位流水，对应的报告编号位数也会增加，例如BTY-JGX001-2610001
2-工地代码不一定是4位，可能是3位，如果是3位的工地代码，总的报告编号位数则是16位。
（2）工地试验室报告编号共21位，完整示例：BTYB001-JGX001-260001，具体如下
1-报告流水不限于4位，4位占满后，会变成5位流水，对应的报告编号位数也会增加，例如BTYB001-JGX001-2610001
3-工地代码不一定是4位，可能是3位，如果是3位的工地代码，总的报告编号位数则是20位。"""

# 公路工程 委托编号规则
RULE_ENTRUST_ROAD = """共14位，完整示例：WGLA001Q266576
特殊情况说明
1-委托流水不限于4位，4位占满后，会变成5位流水，对应的委托编号位数也会增加，例如WGLA001Q2616576
存在“TY”的类别代码，例如WGLA001TY266576
因此委托编号位数可能有16位"""


def test_split_sections_by_type_marker() -> None:
    """规则文本按【类型】切分为独立段落"""
    text: str = f"【任务编号】\n{RULE_TASK_ROAD}\n\n【委托编号】\n{RULE_ENTRUST_ROAD}"
    sections: Dict[str, str] = split_sections(text)
    assert set(sections.keys()) == {"任务编号", "委托编号"}
    assert "RGLA303Q04261187-01" in sections["任务编号"]
    assert "WGLA001Q266576" in sections["委托编号"]


def test_split_sections_without_marker_returns_empty() -> None:
    """无【类型】标记（知识库兜底通道）时不解析，长度不判定"""
    assert split_sections("共19位，完整示例：RGLA303Q04261187-01") == {}


def test_parse_allowed_lengths_task_rule() -> None:
    """任务编号：基准19 + 扩位/ TY(20) + 声明上限21 + 示例长度"""
    assert sorted(parse_allowed_lengths(RULE_TASK_ROAD)) == [19, 20, 21]


def test_parse_allowed_lengths_task_common_rule() -> None:
    """通用任务编号：19位 + 特殊20位"""
    assert sorted(parse_allowed_lengths(RULE_TASK_COMMON)) == [19, 20]


def test_parse_allowed_lengths_entrust_rule() -> None:
    """委托编号：14/15/16"""
    assert sorted(parse_allowed_lengths(RULE_ENTRUST_ROAD)) == [14, 15, 16]


def test_parse_allowed_lengths_report_rule() -> None:
    """报告编号：公路工程专用 12 位体系 + 通用 17/21 位体系"""
    assert sorted(parse_allowed_lengths(RULE_REPORT_ROAD)) == [12, 13, 14, 15]
    assert sorted(parse_allowed_lengths(RULE_REPORT_COMMON)) == [16, 17, 18, 20, 21, 22]

def test_allowed_lengths_by_type_end_to_end() -> None:
    """四类编号分段解析出的合法位数集合"""
    text: str = (
        f"【报告编号】\n{RULE_REPORT_ROAD}\n\n"
        f"【委托编号】\n{RULE_ENTRUST_ROAD}\n\n"
        f"【任务编号】\n{RULE_TASK_ROAD}\n\n"
        f"【样品编号】\n{RULE_TASK_ROAD}"
    )
    allowed: Dict[str, set] = allowed_lengths_by_type(text)
    assert sorted(allowed["报告编号"]) == [12, 13, 14, 15]
    assert sorted(allowed["委托编号"]) == [14, 15, 16]
    assert sorted(allowed["任务编号"]) == [19, 20, 21]
    assert sorted(allowed["样品编号"]) == [19, 20, 21]


def test_check_length_accepts_previously_misjudged_numbers() -> None:
    """线上被误判的两个编号（20 位，属扩位合法情形）应判合规"""
    allowed: set = parse_allowed_lengths(RULE_TASK_ROAD)
    for value in ("RFJA001JCS2610019-01", "YFJA001JCS2610019-01"):
        assert len(value) == 20
        verdict, summary = check_length(allowed, value)
        assert verdict == VERDICT_PASS, summary
        assert "20位" in summary


def test_check_length_rejects_wrong_length() -> None:
    """位数明显不符的编号应判不通过，且说明并列全部合法位数"""
    allowed: set = parse_allowed_lengths(RULE_TASK_ROAD)
    verdict, summary = check_length(allowed, "RFJA001JCS2610-01")
    assert len("RFJA001JCS2610-01") == 17
    assert verdict == VERDICT_FAIL
    assert summary == "长度应为 19/20/21 位，实际 17 位"


def test_check_length_unknown_without_rule() -> None:
    """规则缺失时不得判定，避免引入新的误报"""
    verdict, summary = check_length(set(), "RFJA001JCS2610019-01")
    assert verdict == VERDICT_UNKNOWN
    assert summary == ""
    verdict, _ = check_length({19, 20, 21}, "")
    assert verdict == VERDICT_UNKNOWN


def test_format_lengths_joins_sorted_values() -> None:
    """合法位数展示文本按升序并列"""
    assert format_lengths({21, 19, 20}) == "19/20/21"


def test_override_length_claims_downgrades_length_only() -> None:
    """长度已确认合法时，仅纠正以长度为由的不通过；段位类不通过保持不变"""
    details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "任务编号",
            "reviewValue": "RFJA001JCS2610019-01",
            "subStatus": "不通过",
            "summary": "长度应为19位，实际18位",
        },
        {
            "index": 2,
            "reviewContent": "样品编号",
            "reviewValue": "YFJA001JCS2610019-01",
            "subStatus": "不通过",
            "summary": "第8位类别代码应为固定值Q，实际为J",
        },
    ]
    length_ok: Dict[str, str] = {
        "RFJA001JCS2610019-01": "长度符合编码规则（20位，合法位数 19/20/21 位）",
        "YFJA001JCS2610019-01": "长度符合编码规则（20位，合法位数 19/20/21 位）",
    }
    adjusted: List[Dict[str, Any]] = _override_length_claims(details, length_ok)
    assert adjusted[0]["subStatus"] == "通过"
    assert "长度符合编码规则" in str(adjusted[0]["summary"])
    assert adjusted[1]["subStatus"] == "不通过"
    assert adjusted[1]["summary"] == "第8位类别代码应为固定值Q，实际为J"


def test_override_length_claims_keeps_structure_rejections() -> None:
    """段位/固定字符类不通过结论不受长度纠正影响"""
    details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "任务编号",
            "reviewValue": "RGLA303X04261187-01",
            "subStatus": "不通过",
            "summary": "第8位类别代码应为固定值Q，实际为X",
        }
    ]
    assert _override_length_claims(details, {}) == details


# ===== 领域分册：领域代码一致性（防止拿邻域规则误判） =====

def test_extract_rule_domains_from_table_row() -> None:
    """从段位表「第2-3位 固定 领域代码」行解析领域代码"""
    section: str = (
        "共14位，完整示例：WGLA001Q266576\n"
        "| 段位 | 长度 | 类型 | 固定值 | 含义 |\n"
        "|------|------|------|--------|------|\n"
        "| 第1位 | 1位 | 固定 | W | 标识符 |\n"
        "| 第2-3位 | 2位 | 固定 | GL | 领域代码 |\n"
    )
    assert extract_rule_domains(section) == {"GL"}


def test_extract_value_domain() -> None:
    """编号领域代码取第2-3位；非字母形态（如 BG20230710001）返回空串表示不适用"""
    assert extract_value_domain("WGLA001Q266576") == "GL"
    assert extract_value_domain("WTYA001-JGX-260001") == "TY"
    assert extract_value_domain("BG20230710001") == ""
    assert extract_value_domain("/") == ""


def test_check_length_skips_cross_domain_rule() -> None:
    """拿公路工程(14位)规则判水利领域(18位)编号 → 不判长度，避免误判不通过"""
    verdict, summary = check_length({14, 15, 16}, "WTYA001-JGX-260001", {"GL"})
    assert verdict == VERDICT_UNKNOWN
    assert "领域代码" in summary


def test_check_length_judges_when_domain_matches() -> None:
    """领域代码一致时正常判长度"""
    assert check_length({14, 15, 16}, "WGLA001Q266576", {"GL"})[0] == VERDICT_PASS
    assert check_length({19, 20, 21}, "RGLA303Q04261187-01", {"GL"})[0] == VERDICT_PASS
    assert check_length({19, 20, 21}, "RGLA303Q0426118-01", {"GL"})[0] == VERDICT_FAIL


def test_check_length_without_rule_domains_keeps_behavior() -> None:
    """规则未声明领域代码时仍按长度集合判定（不因缺领域信息而放行）"""
    assert check_length({19, 20, 21}, "RFJA001JCS2610019-01")[0] == VERDICT_PASS


def test_original_record_no_excluded_from_audit() -> None:
    """原始记录编号不参与编码规则审核：不再进入待审编号清单"""
    labels: List[str] = [label for label, _ in _NUMBER_KEY_MAP]
    assert "原始记录编号" not in labels
    numbers = _collect_numbers({"originNo": "YFJA001JCS2610019-01"})
    assert numbers == []


def test_domain_query_token_maps_domain_to_rule_volume() -> None:
    """领域全称映射到规则分册检索词（水利/铁路/机场/智能 共用一份分册）"""
    assert _domain_query_token("公路工程") == "公路"
    assert _domain_query_token("水运工程") == "水运"
    assert _domain_query_token("水利工程") == "水利、铁路、机场、智能领域"
    assert _domain_query_token("铁路工程") == "水利、铁路、机场、智能领域"
    assert _domain_query_token("某未知领域") == "某未知领域"


def test_check_length_cross_domain_passes_but_never_rejects() -> None:
    """跨领域分册时：长度命中可直接放行（只放行不否决），不命中则不判长度"""
    verdict, summary = check_length({19, 20, 21}, "YFJA001JCS2610019-01", {"GL"})
    assert verdict == VERDICT_PASS
    assert "仅核对长度" in summary

    verdict, summary = check_length({14, 15, 16}, "WTYA001-JGX-260001", {"GL"})
    assert verdict == VERDICT_UNKNOWN
    assert "实际18位" in summary


def test_length_only_reason_detection() -> None:
    """纯长度理由才允许被纠正；含段位/固定字符的不算"""
    assert _is_length_only_reason("长度应为19/20/21位，实际18位") is True
    assert _is_length_only_reason("第8位类别代码应为固定值Q，实际为J") is False
    assert _is_length_only_reason("长度应为18位，实际16位，且第4位分隔符缺失") is False


def test_override_downgrades_undetermined_length_rejection() -> None:
    """长度无确定性依据时，大模型的纯长度否决不采纳，转人工复核"""
    details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "样品编号",
            "reviewValue": "YFJA001JCS2610019-01",
            "subStatus": "不通过",
            "summary": "长度应为19/20/21位，实际18位",
        }
    ]
    adjusted = _override_length_claims(details, {})
    assert adjusted[0]["subStatus"] == "通过"
    assert "人工复核" in str(adjusted[0]["summary"])


def test_override_unifies_pass_summary_with_deterministic_length() -> None:
    """通过项也用确定性长度说明，避免大模型写出错误位数（如把14位写成12位）"""
    details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "委托编号",
            "reviewValue": "WT20230701-001",
            "subStatus": "通过",
            "summary": "该编号第2-3位含数字，仅核对长度，实际位数12位，符合编码规则",
        }
    ]
    adjusted = _override_length_claims(
        details, {"WT20230701-001": "长度符合编码规则（14位，合法位数 14/15/16 位）"}
    )
    assert adjusted[0]["summary"] == "长度符合编码规则（14位，合法位数 14/15/16 位）"


# ===== 段位结构（段位/长度/类型/固定值）校验 =====

RULE_TASK_TABLE = """共19位，完整示例：RGLA303Q04261187-01，具体如下

| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | R | 任务标识 |
| 第2-3位 | 2位 | 固定 | GL | 领域代码 |
| 第4-7位 | 4位 | 可变 | - | 场所码 |
| 第8位 | 1位 | 可变 | - | 类别代码 |
| 第9-10位 | 2位 | 可变 | - | 检测项目代码 |
| 第11-12位 | 2位 | 数字 | - | 年号 |
| 第13-16位 | 4位 | 数字 | - | 委托流水号 |
| 第17位 | 1位 | 固定 | - | 分隔符 |
| 第18-19位 | 2位 | 数字 | - | 任务流水号 |

特殊情况说明
1-委托流水不限于4位，4位占满后，会变成5位流水，例如RGLA303Q042611187-01
因此任务编号位数可能有21位"""

RULE_SAMPLE_TABLE = """共19位，完整示例：YGLA303Q04261187-01，具体如下

| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | Y | 样品标识 |
| 第2-3位 | 2位 | 固定 | GL | 领域代码 |
| 第4-7位 | 4位 | 可变 | - | 场所码 |
| 第8位 | 1位 | 可变 | - | 类别代码 |
| 第9-10位 | 2位 | 可变 | - | 检测项目代码 |
| 第11-12位 | 2位 | 数字 | - | 年号 |
| 第13-16位 | 4位 | 数字 | - | 委托流水号 |
| 第17位 | 1位 | 固定 | - | 分隔符 |
| 第18-19位 | 2位 | 数字 | - | 样品流水号 |"""


def test_parse_segments_full_table() -> None:
    """段位表解析：段位区间/长度/类型/固定值/含义"""
    segments = parse_segments(RULE_TASK_TABLE)
    assert len(segments) == 9
    first = segments[0]
    assert (first.start, first.end, first.length, first.kind) == (1, 1, 1, "固定")
    assert first.fixed_values == ["R"]
    assert first.label == "第1位"
    domain = segments[1]
    assert domain.label == "第2-3位"
    assert domain.fixed_values == ["GL"]
    # 「可变」段的固定值列是 -，视为无固定值
    assert segments[2].fixed_values == []


def test_check_segments_passes_valid_codes() -> None:
    """合规编号：基准 19 位与扩位 20 位都应通过"""
    segments = parse_segments(RULE_TASK_TABLE)
    assert check_segments(segments, "RGLA303Q04261187-01")[0] == VERDICT_PASS
    assert check_segments(segments, "RGLA303Q042611187-01")[0] == VERDICT_PASS


def test_check_segments_rejects_wrong_fixed_value() -> None:
    """固定值不符（领域代码 GL → XL）判不通过，并指出具体段位"""
    segments = parse_segments(RULE_TASK_TABLE)
    verdict, detail = check_segments(segments, "RXLA303Q04261187-01")
    assert verdict == VERDICT_FAIL
    assert "第2-3位" in detail and "GL" in detail


def test_check_segments_rejects_missing_separator() -> None:
    """分隔符段位被替换判不通过"""
    segments = parse_segments(RULE_TASK_TABLE)
    verdict, detail = check_segments(segments, "RGLA303Q04261187X01")
    assert verdict == VERDICT_FAIL
    assert "第17位" in detail


def test_check_segments_rejects_non_digit_segment() -> None:
    """「数字」类型段位出现字母判不通过"""
    segments = parse_segments(RULE_TASK_TABLE)
    verdict, detail = check_segments(segments, "RGLA303Q04AB1187-01")
    assert verdict == VERDICT_FAIL
    assert "数字" in detail


def test_check_segments_skips_domain_when_not_alpha() -> None:
    """第2-3位含数字（旧式流水号）时不比对领域代码，避免误判"""
    segments = parse_segments(RULE_SAMPLE_TABLE)
    _, detail = check_segments(segments, "YG20230710001")
    assert "领域代码" not in detail


def test_check_segments_cross_domain_ignores_domain_segment() -> None:
    """跨领域分册命中：忽略领域代码段，其余段位照常核对"""
    segments = parse_segments(RULE_SAMPLE_TABLE)
    assert check_segments(segments, "YFJA001JCS2610019-01")[0] == VERDICT_FAIL
    assert check_segments(segments, "YFJA001JCS2610019-01", ignore_domain=True)[0] == VERDICT_PASS


def test_check_segments_unknown_without_table() -> None:
    """规则中没有段位表时不判段位"""
    assert check_segments([], "RGLA303Q04261187-01")[0] == VERDICT_UNKNOWN
