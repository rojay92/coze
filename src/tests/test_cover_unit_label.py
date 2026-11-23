"""封面「检测单位」标签校验（离线）：机构落款/公章/水印不得被推断成检测单位。"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes._cover_detect_helper import (  # noqa: E402
    TEST_UNIT_LABELS,
    has_labeled_value,
    strip_watermarks,
)
from graphs.nodes.cover_extract_node import _drop_unlabeled_test_unit  # noqa: E402

ORG = "中大智能科技股份有限公司"

# 复现问题封面：只有机构落款 + 公章 + 满页流转水印，没有任何「检测单位」栏
COVER_WITH_SEAL_ONLY = (
    "检验检测报告\n"
    "工程名称：G3033奎屯-独山子-库车高速公路项目电力迁改工程设计施工总承包\n"
    "委托单位：湖南帆宇电力建设有限公司、新疆电力建设有限公司\n"
    "样品名称：钢筋混凝土用钢热轧光圆钢筋\n"
    "签发日期：2026年11月22日\n"
    f"{ORG}\n"
    "ZHONGDA INTELLIGENT TECHNOLOGY CO., LTD.\n"
    f"{ORG} 检测报告专用章\n"
    f"{ORG}-赵丽(总部环境)\n"
    f"{ORG}-赵丽(总部环境)\n"
)

COVER_WITH_LABEL = (
    "检验检测报告\n"
    "报告编号：BGLQ15264619\n"
    f"检测单位：{ORG}\n"
    "签发日期：2026-11-22\n"
)

COVER_TABLE_NEXT_LINE = (
    "检验检测报告\n"
    "报告编号：BGLQ15264619\n"
    "检测单位\n"
    f"{ORG}\n"
)

COVER_TABLE_VALUE_LEFT = (
    "检验检测报告\n"
    f"{ORG}    检测单位\n"
)


def test_seal_and_watermark_not_treated_as_labeled_unit() -> None:
    """落款/公章/水印里的机构名不算「标签+值」"""
    clean_text, _ = strip_watermarks(COVER_WITH_SEAL_ONLY)
    assert has_labeled_value(clean_text, TEST_UNIT_LABELS, ORG) is False


def test_explicit_label_is_kept() -> None:
    """有「检测单位：值」标签时正常保留"""
    clean_text, _ = strip_watermarks(COVER_WITH_LABEL)
    assert has_labeled_value(clean_text, TEST_UNIT_LABELS, ORG) is True


def test_table_layout_next_line_is_kept() -> None:
    """表格式封面：标签与值分处相邻两行时正常保留"""
    clean_text, _ = strip_watermarks(COVER_TABLE_NEXT_LINE)
    assert has_labeled_value(clean_text, TEST_UNIT_LABELS, ORG) is True


def test_table_layout_value_on_left_is_kept() -> None:
    """多列拼接：值被拼到标签左侧时正常保留"""
    clean_text, _ = strip_watermarks(COVER_TABLE_VALUE_LEFT)
    assert has_labeled_value(clean_text, TEST_UNIT_LABELS, ORG) is True


def test_strip_watermarks_removes_flow_watermark() -> None:
    """流转水印（公司名-姓名(部门)）被剔除"""
    clean_text, removed = strip_watermarks(COVER_WITH_SEAL_ONLY)
    assert "赵丽" not in clean_text
    assert "总部环境" not in clean_text
    assert removed >= 2
    # 落款正文不属于水印，保留（是否作为字段值由标签校验决定）
    assert ORG in clean_text


def test_drop_unlabeled_test_unit() -> None:
    """无标签机构名：从 coverData 中丢弃并给出说明"""
    cover = {"isCover": True, "reportNo": "BGLQ15264619", "testUnit": ORG}
    dropped = _drop_unlabeled_test_unit(cover, COVER_WITH_SEAL_ONLY)
    assert "testUnit" not in cover
    assert "testUnit" in dropped
    assert cover.get("reportNo") == "BGLQ15264619"


def test_keep_labeled_test_unit() -> None:
    """有标签时保留，不产生丢弃说明"""
    cover = {"isCover": True, "testUnit": ORG}
    dropped = _drop_unlabeled_test_unit(cover, COVER_WITH_LABEL)
    assert dropped == {}
    assert cover.get("testUnit") == ORG
