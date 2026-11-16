"""P3 断点还原测试：段落跨页（T3）、双栏重排（T4）、OCR 严格模式"""
from typing import List, Tuple

import pytest

from graphs.nodes._continuity_restore import (
    reflow_two_column_blocks,
    restore_text,
)


def _types(points: List[dict]) -> List[str]:
    return [str(point.get("breakType")) for point in points]


class TestParagraphContinuation:
    def test_paragraph_across_pages_restored(self) -> None:
        text = (
            "【第1页】\n"
            "本次检测依据为回弹法检测混凝土抗压强度技术规程，\n"
            "第 1 页 共 2 页\n"
            "【第2页】\n"
            "并采用同一批仪器进行数据采集，检测结果满足要求。\n"
        )
        restored, points = restore_text(text, "pdf")
        assert "技术规程，并采用同一批仪器" in restored
        assert "T3" in _types(points)

    def test_sentence_ended_not_merged(self) -> None:
        text = (
            "【第1页】\n"
            "检测结果满足设计要求，判定为合格。\n"
            "【第2页】\n"
            "本次检测共抽取三个构件进行抗压试验。\n"
        )
        restored, points = restore_text(text, "pdf")
        assert "T3" not in _types(points)
        assert "合格。本次检测共抽取" not in restored

    def test_new_section_not_merged(self) -> None:
        text = (
            "【第1页】\n"
            "本次检测依据为回弹法检测混凝土抗压强度技术规程，\n"
            "【第2页】\n"
            "一、检测依据\n"
        )
        _, points = restore_text(text, "pdf")
        assert "T3" not in _types(points)

    def test_switch_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTINUITY_RESTORE_PARAGRAPH", "0")
        text = (
            "【第1页】\n"
            "本次检测依据为回弹法检测混凝土抗压强度技术规程，\n"
            "【第2页】\n"
            "并采用同一批仪器进行数据采集，检测结果满足要求。\n"
        )
        _, points = restore_text(text, "pdf")
        assert "T3" not in _types(points)


class TestColumnReflow:
    def test_two_column_reordered_with_span_block(self) -> None:
        blocks: List[Tuple[float, float, float, float, str]] = [
            (50, 60, 280, 100, "左栏第一段内容"),
            (50, 120, 280, 160, "左栏第二段内容"),
            (50, 180, 280, 220, "左栏第三段内容"),
            (320, 60, 560, 100, "右栏第一段"),
            (320, 120, 560, 160, "右栏第二段"),
            (320, 180, 560, 220, "右栏第三段"),
            (50, 240, 560, 280, "通栏标题"),
            (320, 300, 560, 340, "右栏第四段"),
        ]
        text = reflow_two_column_blocks(blocks)
        assert text is not None
        assert text.index("左栏第三段内容") < text.index("右栏第一段")
        assert "通栏标题" in text

    def test_single_column_returns_none(self) -> None:
        blocks: List[Tuple[float, float, float, float, str]] = [
            (50, 60, 560, 100, "单栏第一段"),
            (50, 120, 560, 160, "单栏第二段"),
            (50, 180, 560, 220, "单栏第三段"),
        ]
        assert reflow_two_column_blocks(blocks) is None

    def test_page_number_lines_not_two_column(self) -> None:
        blocks: List[Tuple[float, float, float, float, str]] = [
            (50, 60, 560, 100, "正文内容一"),
            (50, 120, 560, 160, "正文内容二"),
            (50, 180, 560, 220, "正文内容三"),
            (250, 800, 350, 820, "第 1 页"),
        ]
        assert reflow_two_column_blocks(blocks) is None


class TestOcrStrict:
    def test_short_result_rejected_in_strict(self) -> None:
        text = "编号\nYFJ01\n-01\n"
        _, loose = restore_text(text, "ocr")
        _, strict = restore_text(text, "ocr", strict=True)
        assert len(strict) <= len(loose)

    def test_ocr_switch_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTINUITY_RESTORE_OCR", "0")
        text = "【第1页】\n样品编号\nYFJA001JCS26\n10019-01\n"
        restored, points = restore_text(text, "ocr", strict=True)
        assert points == []
        assert "YFJA001JCS2610019-01" not in restored
