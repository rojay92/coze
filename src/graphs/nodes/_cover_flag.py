"""封面开关口径统一：全局状态 hasCover（由报告封面抽取节点自行判定产出）的归一化判定"""
from typing import Any

# 「有封面」的取值集合：供 LIMS 封面取数 / 文档分片 / 格式审核统一识别，避免同一开关出现多种口径
COVER_ON_VALUES: tuple = ("true", "是", "是的", "1", "yes", "y")


def cover_enabled(has_cover: Any) -> bool:
    """判断全局状态 hasCover 是否表示「有封面页」

    Args:
        has_cover: 全局状态 hasCover（报告封面抽取节点判定后覆写；可能为 None / 空白 / 布尔 / 中英文字符串）

    Returns:
        True 表示有封面（需要 LIMS 取封面、分片排除封面页、格式审核排除封面）
        False 表示无封面（不取 LIMS 封面、格式审核不排除首页）
    """
    text: str = "" if has_cover is None else str(has_cover)
    return text.strip().lower() in COVER_ON_VALUES
