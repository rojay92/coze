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
    format_lengths,
    parse_allowed_lengths,
    split_sections,
)
from graphs.nodes.coding_audit_node import _override_length_claims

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


def test_override_length_claims_noop_when_empty() -> None:
    """无长度确认结果时明细保持原样"""
    details: List[Dict[str, Any]] = [
        {
            "index": 1,
            "reviewContent": "任务编号",
            "reviewValue": "X",
            "subStatus": "不通过",
            "summary": "长度应为19位，实际18位",
        }
    ]
    assert _override_length_claims(details, {}) == details
