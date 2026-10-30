"""预筛（两阶段扫描）与字段级锚点检索的离线单测。"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src"))

from graphs.nodes._anchor_helper import (  # noqa: E402
    anchor_stats,
    build_anchor_text,
    cover_excerpt,
    field_level_excerpt,
)
from graphs.nodes._prescreen_helper import (  # noqa: E402
    hint_signals,
    is_low_value,
    prescreen_hints,
    rule_signals,
    similar_line_groups,
)
from graphs.nodes.issue_reduce_node import _merge_duplication  # noqa: E402
from graphs.loop_graph import _build_repeat_focus_text  # noqa: E402

DUP_LINE = "本次回弹法检测区域为{no}号构件，测区布置按照规范要求均匀分布，共布置16个测区，每个测区读取16个回弹值。"
NORMAL_LINE = "依据规范对{no}号构件开展强度检测，采用回弹法测强，布置五个测区，实测平均回弹值32.1。"


def _dup_text(n: int = 10) -> str:
    return "\n".join(DUP_LINE.format(no=i) for i in range(1, n + 1))


def _normal_text(n: int = 6) -> str:
    openers = ["依据规范对", "按检测方案在", "结合现场条件对", "针对本批次", "本次对", "依照委托要求对"]
    parts = ["东侧剪力墙", "西侧框架柱", "南侧框架梁", "北侧楼板", "中部连梁", "核心筒墙肢"]
    frags = ["采用回弹法测强", "采用钻芯法校核", "采用超声回弹综合法", "采用声波透射法复核", "采用拔出法验证", "采用钢筋扫描复核"]
    lines: list = []
    for i in range(1, n + 1):
        lines.append(
            openers[i % len(openers)]
            + parts[(i * 3) % len(parts)]
            + NORMAL_LINE.format(no=i).split("，", 1)[1]
            + " " + frags[(i * 5) % len(frags)]
            + f" 环境温度{15 + i}摄氏度，相对湿度{45 + i}%。"
        )
    return "\n".join(lines)


# ---------------- 预筛规则 ----------------


def test_similar_line_groups_detects_template_duplication() -> None:
    groups = similar_line_groups(_dup_text(12))
    assert len(groups) >= 1
    assert sum(len(g) for g in groups) >= 10


def test_similar_line_groups_ignores_varied_content() -> None:
    assert similar_line_groups(_normal_text(8)) == []


def test_rule_signals_ignores_template_duplication() -> None:
    """同模板、不同编号的记录行只作提示（模板化重复），不再作为「内容重复」强信号"""
    repeated = [signal for signal in rule_signals(_dup_text(12)) if "重复" in signal]
    assert repeated == []
    assert any("模板化" in hint for hint in hint_signals(_dup_text(12)))


def test_rule_signals_clean_on_normal_text() -> None:
    signals = [s for s in rule_signals(_normal_text(8)) if "重复" in s]
    assert signals == []


def test_rule_signals_detects_empty_value_and_placeholder() -> None:
    text = "检测结果：\n委托单位：XX公司\n备注：待补充\n"
    signals = rule_signals(text)
    assert any("空值" in s for s in signals)


def test_is_low_value_on_toc_like_text() -> None:
    toc = "目录\n第一章 检测概述 …… 1\n第二章 检测依据 …… 3\n第三章 检测结果 …… 8\n"
    assert is_low_value(toc) is True
    assert is_low_value(_normal_text(6)) is False


def test_focus_text_is_shorter_and_keeps_sample() -> None:
    text = _dup_text(20)
    groups = similar_line_groups(text)
    focused = _build_repeat_focus_text(text, groups)
    assert len(focused) <= len(text)
    assert "均匀分布" in focused


# ---------------- 锚点检索 ----------------


SAMPLE_DOC = (
    "检测报告\n报告编号：BG20241101007\n委托单位：东江市城市建设投资有限公司\n"
    "检测日期：2024年11月01日\n检测依据：《回弹法检测混凝土抗压强度技术规程》JGJ/T 23-2011\n"
    "检测设备：智能回弹仪 ZC3-A，编号 HG-2021-015\n"
    "结论：所检构件混凝土强度推定值均满足设计要求。\n"
) + "\n".join(f"普通正文段落{i}：现场检测记录内容描述，无关键字段。" for i in range(400))


def test_build_anchor_text_covers_key_fields_and_saves_chars() -> None:
    anchor = build_anchor_text(SAMPLE_DOC)
    assert "BG20241101007" in anchor
    assert "JGJ/T 23-2011" in anchor or "回弹仪" in anchor
    stats = anchor_stats(SAMPLE_DOC, anchor)
    assert stats["total_chars"] > stats["anchor_chars"]
    assert len(anchor) < len(SAMPLE_DOC) * 0.6


def test_build_anchor_text_respects_max_chars() -> None:
    anchor = build_anchor_text(SAMPLE_DOC, max_chars=300)
    assert len(anchor) <= 320


def test_cover_excerpt_bounded() -> None:
    assert len(cover_excerpt(SAMPLE_DOC, head_chars=100, max_chars=200)) <= 320


def test_field_level_excerpt_includes_head_and_anchor() -> None:
    excerpt = field_level_excerpt(SAMPLE_DOC)
    assert "检测报告" in excerpt
    assert len(excerpt) < len(SAMPLE_DOC)


# ---------------- 重复问题融合 ----------------


def test_merge_duplication_collapses_rule_groups() -> None:
    """规则条目按组指纹跨分片去重：同一组重复只算一处，页码取真实命中页"""
    raw = []
    for i in range(1, 6):
        key = "shared-key" if i <= 3 else f"key-{i}"
        raw.append(
            {
                "chunk_id": i,
                "pages": f"{i * 4}-{i * 4 + 4}",
                "field": "检测过程记录重复",
                "summary": "本片段检出 2 条文字一致的重复行（1 组）：A：某条记录；B：某条记录",
                "type": "其他",
                "scope": "context",
                "match": "不通过",
                "source": "rule",
                "dup_key": [key],
                "dup_evidence": "verbatim",
                "dup_pages": [i * 4, i * 4 + 2],
                "dup_group_size": [2],
                "dup_samples": [["某条记录文字", "某条记录文字"]],
            }
        )
    raw.append(
        {
            "chunk_id": 9,
            "pages": "10-12",
            "field": "章节标题",
            "summary": "第5、6部分标题重复",
            "type": "章节序号异常",
            "scope": "format",
            "match": "不通过",
        }
    )
    merged = _merge_duplication(raw)
    dup_items = [item for item in merged if item.get("field") == "检测过程记录重复"]
    assert len(dup_items) == 1
    # 分片 1-3 属同一组（去重后 1 组），分片 4、5 各 1 组 → 共 3 组
    assert "3 组" in str(dup_items[0].get("summary"))
    assert "第 4、6" in str(dup_items[0].get("summary"))
    assert dup_items[0].get("match") == "不通过"
    assert dup_items[0].get("dup_pages") == [4, 6, 8, 10, 12, 14, 16, 18, 20, 22]
    assert any("章节标题" == str(item.get("field")) for item in merged)
    assert len(merged) == 2


def test_merge_duplication_downgrades_model_items() -> None:
    """模型自报的重复条目（无 dup_key/无证据）不计处数，一律降级为待确认"""
    raw = [
        {
            "chunk_id": i,
            "pages": f"{i * 4}-{i * 4 + 4}",
            "field": "检测过程记录条文",
            "summary": "本片段内存在 30 条同源重复条文（1 组，最长一组 30 条）",
            "type": "其他",
            "scope": "context",
            "match": "不通过",
        }
        for i in range(1, 6)
    ]
    merged = _merge_duplication(raw)
    assert len(merged) == 5
    assert all(item.get("match") == "待确认" for item in merged)
    assert all(str(item.get("summary")).startswith("【模型疑点·未核实】") for item in merged)
