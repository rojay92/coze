"""合订规则（同一编号类型多套段位表）选表校验用例

背景：水利、铁路、机场、智能分册把「不使用工地代码（17 位）」与「使用工地代码
（21 位）」两套段位表写在同一段正文里，两表之间只有说明文字、无类型标记。
修复前两表被合并解析（基准 17+21=38 位），情况 2 的固定分隔符段位错位套用到
情况 1 的编号上，导致 BSL-GCS032-260105 这类合规编号被判「不通过」。

规则文本取知识库真实召回内容。
"""
from typing import List

from graphs.nodes._code_length import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
)
from graphs.nodes._code_structure import (
    build_rule_cases,
    check_rule_cases,
    check_segments,
    parse_segments,
)

# 水利、铁路、机场、智能领域 报告编号规则（真实召回文本）
RULE_REPORT_WATER = """报告编号编码规则分两种情况：

（1）情况1:报告编号编码规则中没有使用工地代码时

此时一般情况下17位，特殊情况下会有18位和19位甚至更多位数

17位报告编号示例：BTY-JGX001-260001，18位报告编号示例：BTY-JGX001-2610001,

19位报告编号示例：BTY-JGX001-2610001X，20位报告编号示例：BTY-JGX001-2610001XX；

特殊情况说明：报告流水不限于4位，4位占满后，会变成5位流水，对应的报告编号位数也会增加；如果是修改的报告，原报告编号后面会增加X，修改多次增加多个X，例如BTY-JGX001-2610001修改一次的报告编号是BTY-JGX001-2610001X，修改两次报告编号是BTY-JGX001-2610001XX，修改两次后位数到了20位。

具体如下

| 段位 | 长度 | 类型 | 固定值 | 含义 |

|------|------|------|--------|------|

| 第1位 | 1位 | 固定 | B | 标识符 |

| 第2-3位 | 2位 | 固定 | TY | 领域代码 |

| 第4位 | 1位 | 固定 | - | 固定字符- |

| 第5-6位 | 2位 | 可变 | JG | 一级类别编码 |

| 第7位 | 1位 | 可变 | S/X | 室内外标识（S=室内，X=室外） |

| 第8-10位 | 3位 | 可变 | 001 | 检测项目编码 |

| 第11位 | 1位 | 固定 | - | 固定字符- |

| 第12-13位 | 2位 | 数字 | - | 年号 |

| 第14-17位 | 4位 | 数字 | - | 报告流水号 |

（2）情况2：报告编号编码规则中有工地代码时

一般情况下21位，特殊情况下会有20位、22位和23位甚至更多位数

21位编码示例：BTYB001-JGX001-260001，20位编码示例：BTY271-JGX001-260001，

22位编码示例：BTYB001-JGX001-2610001、BTYB001-JGX001-260001X，

23位编码示例：BTYB001-JGX001-2610001X，24位编码示例：BTYB001-JGX001-2610001XX；

特殊情况说明：报告流水不限于4位，4位占满后，会变成5位流水，对应的报告编号位数也会增加；如果是修改的报告，原报告编号后面会增加X，修改多次增加多个X，例如BTYB001-JGX001-2610001修改一次的报告编号是BTYB001-JGX001-2610001X，修改两次报告编号是BTYB001-JGX001-2610001XX，修改两次后位数到了24位。

具体如下

| 段位 | 长度 | 类型 | 固定值 | 含义 |

|------|------|------|--------|------|

| 第1位 | 1位 | 固定 | B | 标识符 |

| 第2-3位 | 2位 | 固定 | TY | 领域代码 |

| 第4-7位 | 4位 | 可变 | - | 工地码（B001工地试验室）|

| 第8位 | 1位 | 固定 | - | 固定字符- |

| 第9-10位 | 2位 | 可变 | JG | 一级类别编码 |

| 第11位 | 1位 | 可变 | S/X | 室内外标识（S=室内，X=室外） |

| 第12-14位 | 3位 | 可变 | 001 | 检测项目编码 |

| 第15位 | 1位 | 固定 | - | 固定字符- |

| 第16-17位 | 2位 | 数字 | - | 年号 |

| 第18-21位 | 4位 | 数字 | - | 报告流水号 |"""

# 公路工程 报告编号规则（单表，真实召回文本节选）
RULE_REPORT_ROAD = """共12位，完整示例：BGLQ04260039，具体如下
| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | B | 报告标识 |
| 第2-3位 | 2位 | 固定 | GL | 领域代码 |"""


def _cases(rule_text: str) -> List[object]:
    """按【报告编号】段落构建候选规则（与 coding_rule_fetch 拼装格式一致）"""
    cases_map = build_rule_cases("【报告编号】\n" + rule_text)
    return cases_map.get("报告编号", [])


def test_water_rule_splits_into_two_cases() -> None:
    """合订规则必须拆成两套：17 位（不加工地码）与 21 位（加工地码）"""
    cases = _cases(RULE_REPORT_WATER)
    assert len(cases) == 2
    assert sum(segment.length for segment in cases[0].segments) == 17
    assert sum(segment.length for segment in cases[1].segments) == 21
    assert 17 in cases[0].allowed_lengths
    assert 21 in cases[1].allowed_lengths


def test_no_site_code_number_passes() -> None:
    """线上误判编号：17 位、不加工地代码，应通过"""
    verdict, summary = check_rule_cases(_cases(RULE_REPORT_WATER), "BSL-GCS032-260105")
    assert verdict == VERDICT_PASS
    assert "17位" in summary


def test_site_code_number_passes() -> None:
    """21 位、加工地代码，应通过"""
    verdict, _ = check_rule_cases(_cases(RULE_REPORT_WATER), "BSLB001-GCS001-260001")
    assert verdict == VERDICT_PASS


def test_rule_example_numbers_pass() -> None:
    """规则自带的示例编号都必须判通过（示例即权威合规样本）"""
    cases = _cases(RULE_REPORT_WATER)
    examples = [
        "BTY-JGX001-260001",
        "BTY-JGX001-2610001",
        "BTY-JGX001-2610001X",
        "BTY-JGX001-2610001XX",
        "BTYB001-JGX001-260001",
        "BTY271-JGX001-260001",
        "BTYB001-JGX001-260001X",
        "BTYB001-JGX001-2610001",
        "BTYB001-JGX001-2610001X",
        "BTYB001-JGX001-2610001XX",
    ]
    for example in examples:
        verdict, _ = check_rule_cases(cases, example)
        assert verdict == VERDICT_PASS, example


def test_wrong_separator_still_fails() -> None:
    """保留确定性纠错能力：17 位但第 11 位非分隔符，应判不通过"""
    verdict, summary = check_rule_cases(_cases(RULE_REPORT_WATER), "BSL-GCS0321260105")
    assert verdict == VERDICT_FAIL
    assert "第11位" in summary


def test_length_outside_all_cases_fails() -> None:
    """位数不属于任何一套规则的合法位数集合，应判不通过"""
    verdict, summary = check_rule_cases(_cases(RULE_REPORT_WATER), "BGLQ04260039")
    assert verdict == VERDICT_FAIL
    assert "长度应为" in summary


def test_single_table_rule_stays_single_case() -> None:
    """单表规则不受影响：只解析出 1 套，避免把一张表拆成多套"""
    cases = _cases(RULE_REPORT_ROAD)
    assert len(cases) == 1
    verdict, _ = check_rule_cases(cases, "BGLQ04260039")
    assert verdict == VERDICT_PASS
    verdict, _ = check_rule_cases(cases, "XGLQ04260039")
    assert verdict == VERDICT_FAIL


def test_adjacent_tables_split_by_header() -> None:
    """两套表紧邻、中间只有空行时，按重复表头切分，避免合并成一张表"""
    rule_text = """（1）情况1 不使用工地代码，共17位
| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | B | 标识符 |

| 段位 | 长度 | 类型 | 固定值 | 含义 |
|------|------|------|--------|------|
| 第1位 | 1位 | 固定 | B | 标识符 |
| 第2-3位 | 2位 | 固定 | TY | 领域代码 |"""
    cases = _cases(rule_text)
    assert len(cases) == 2
    assert sum(segment.length for segment in cases[0].segments) == 1
    assert sum(segment.length for segment in cases[1].segments) == 3


def test_check_segments_max_delta_guard() -> None:
    """段位表与实际位数偏差过大时不做段位判定，避免把表选错判成编号不合规"""
    segments = parse_segments(RULE_REPORT_WATER)
    assert segments
    verdict, detail = check_segments(segments, "BSLB001-GCS001-260001", max_delta=3)
    assert verdict == VERDICT_UNKNOWN
    assert "偏差过大" in detail
