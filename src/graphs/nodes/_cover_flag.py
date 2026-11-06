"""封面开关口径统一：入参 hasCover 归一化判定"""
from typing import Any

# 「有封面」的取值集合：与 cover_extract 节点保持完全一致，避免同一开关出现多种口径
COVER_ON_VALUES: tuple = ("true", "是", "是的", "1", "yes", "y")


def cover_enabled(has_cover: Any) -> bool:
    """判断入参 hasCover 是否表示「有封面页」

    Args:
        has_cover: 工作流入参 hasCover（可能为 None / 空白 / 布尔 / 中英文字符串）

    Returns:
        True 表示有封面（需要抽取与审核）；False 表示无封面（不抽取、不调用 LIMS、不审核）
    """
    text: str = "" if has_cover is None else str(has_cover)
    return text.strip().lower() in COVER_ON_VALUES
