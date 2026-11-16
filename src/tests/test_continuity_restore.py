"""折行/跨页断点内容还原（_continuity_restore）与审核兜底守卫（_continuity_restore_guard）测试

覆盖：T1 单元格折行、T2 跨页续表、DOCX 行内空格拆分、标准号/数值多列不误拼、
多候选歧义放弃、跨文件不还原、开关回滚、守卫剔除与不误剔除。
"""
import pytest

from graphs.nodes._continuity_restore import restore_text
from graphs.nodes._continuity_restore_guard import drop_restorable_continuity_items


@pytest.fixture(autouse=True)
def _restore_on(monkeypatch):
    """默认开启三通道，便于用例直接验证还原行为"""
    monkeypatch.setenv("CONTINUITY_RESTORE_PDF", "1")
    monkeypatch.setenv("CONTINUITY_RESTORE_DOCX", "1")
    monkeypatch.setenv("CONTINUITY_RESTORE_INLINE", "1")


def test_t1_wrapped_code_line():
    text = "样品编号\nYFJA001JCS26\n10019-01\n抗压强度 58.3MPa"
    restored, points = restore_text(text, "pdf")
    assert "YFJA001JCS2610019-01" in restored
    assert len(points) == 1
    assert points[0]["breakType"] == "T1"
    assert points[0]["fragments"] == ["YFJA001JCS26", "10019-01"]


def test_t2_page_continuation_across_noise():
    text = (
        "【第1页】\n样品编号\nYFJA001JCS26\n第 1 页 共 2 页\n"
        "【第2页】\n某某检测中心\n10019-01\n58.3MPa"
    )
    restored, points = restore_text(text, "pdf")
    assert "YFJA001JCS2610019-01" in restored
    assert any(p["breakType"] == "T2" for p in points)


def test_inline_space_split_in_docx():
    text = "样品编号 YFJA001JCS26 10019-01\n抗压强度 58.3MPa"
    restored, points = restore_text(text, "docx")
    assert "YFJA001JCS2610019-01" in restored
    assert len(points) == 1


def test_standard_number_not_merged():
    """JGJ/T 23-2011 本身带空格，不得被拼成 JGJ/T23-2011"""
    text = "检测依据：回弹法检测混凝土抗压强度技术规程 JGJ/T 23-2011\nGB/T 50081-2019"
    restored, points = restore_text(text, "docx")
    assert "JGJ/T23-2011" not in restored
    assert "GB/T50081-2019" not in restored
    assert points == []


def test_numeric_multi_column_not_merged():
    """三块抗压值是多列数值，不得拼成一个数"""
    text = "抗压强度 58.3 60.6\n62"
    restored, points = restore_text(text, "docx")
    assert restored.strip().startswith("抗压强度")
    assert "58.360.6" not in restored
    assert points == []


def test_chinese_line_not_merged():
    text = "工程名称\n某某市人民医院门诊楼改扩建工程"
    restored, points = restore_text(text, "pdf")
    assert "工程名称某某市" not in restored
    assert points == []


def test_ambiguity_gives_up():
    """续行之后还有第二个可接片段 -> 视为歧义，放弃自动还原"""
    text = "样品编号\nYFJA001JCS26\n10019-01\n10019-02"
    restored, points = restore_text(text, "pdf")
    assert points == []


def test_cross_file_not_merged(monkeypatch):
    """两份文件分别提取时不存在跨文件拼接"""
    first = "样品编号\nYFJA001JCS26"
    second = "10019-01\n抗压强度 58.3MPa"
    restored_first, points_first = restore_text(first, "pdf")
    assert "YFJA001JCS2610019-01" not in restored_first
    assert points_first == []


def test_switch_off_keeps_original(monkeypatch):
    monkeypatch.setenv("CONTINUITY_RESTORE_PDF", "0")
    text = "样品编号\nYFJA001JCS26\n10019-01"
    restored, points = restore_text(text, "pdf")
    assert restored == text
    assert points == []


def test_guard_drops_wrapped_artifact():
    text = "样品编号\nYFJA001JCS26\n10019-01\n抗压强度 58.3MPa"
    items = [
        {
            "field": "样品编号表格内容",
            "type": "内容不连续",
            "match": "不通过",
            "summary": "表格内第一行样品编号为YFJA001JCS26，下一行后续为10019-01，存在内容拆分不连续问题",
        }
    ]
    kept, dropped = drop_restorable_continuity_items(items, text)
    assert kept == []
    assert len(dropped) == 1


def test_guard_keeps_unrelated_continuity_claim():
    """两段相距较远、不构成相邻同列，保留原条目"""
    text = "YFJA001JCS26\n抗压强度 58.3\n60.6\n62\n10019-01"
    items = [
        {
            "field": "样品编号",
            "type": "内容不连续",
            "match": "不通过",
            "summary": "第一处为YFJA001JCS26，另有一处为10019-01，两处相距较远",
        }
    ]
    kept, dropped = drop_restorable_continuity_items(items, text)
    assert len(kept) == 1
    assert dropped == []


def test_guard_ignores_other_types():
    text = "样品编号\nYFJA001JCS26\n10019-01"
    items = [
        {
            "field": "批号批量",
            "type": "字段缺失",
            "match": "不通过",
            "summary": "批号批量字段存在但空白未填写",
        }
    ]
    kept, dropped = drop_restorable_continuity_items(items, text)
    assert len(kept) == 1
    assert dropped == []
