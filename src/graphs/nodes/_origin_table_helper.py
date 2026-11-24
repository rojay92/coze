"""原始记录表格结构化块辅助（L0 单元格直取 / L1 网格坐标抽取的文本侧落地）

职责：
把原始记录里的表格按「标签 → 值」结构还原成一段**前置结构块**，注入到该份文件的全文最前面，
让下游的仪器正则（锚点 + 编号）与文本流抽取优先消费结构块，从根本上避免
「PDF 文本层按基线线性化导致标签与值被拆行」（如「主要仪器设备名称及编号」被拆成
「主要仪器设备」+「称及编号」，残片「称及」混进仪器名 → 名称脏 → 一致性审核误报）的问题。

设计要点：
1. 只做**可验证的还原**：结构化来源只有三类——docx/xlsx 单元格直取、PDF 表格网格坐标、文本层「标签：值」；
   任何异常都返回空串，调用方按「无结构化数据」降级到纯文本流，绝不因为本能力失败而影响抽取。
2. 结构块里的标签统一归一到下游消费的固定字段名（如「主要仪器设备名称及编号」），
   不引入新字段、不改动任何节点的出入参契约。
3. 成本闸门：仅对 pdf/doc/docx/xls/xlsx 执行；PDF 的逐页网格检测代价约 0.5s/页，
   页数上限沿用 `_layout_extract_helper` 的既有闸门；结构块本身限制行数与字符数，
   避免挤占下游「开头片段」预算（AUX_HEAD_CHARS）。
"""
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from utils.file.file import File
from graphs.nodes._layout_extract_helper import extract_table_fields

logger = logging.getLogger(__name__)

# 结构块标记：下游可用该行判断「本份文件是否已有结构化还原」
ORIGIN_TABLE_BLOCK_TITLE = "【表格结构化】"

# 总开关（运维兜底：ORIGIN_TABLE_BLOCK=0 可整体关闭，退回纯文本流）
_ENABLED: bool = os.getenv("ORIGIN_TABLE_BLOCK", "1").strip() not in {"0", "false", "False"}

# 支持结构化的文件后缀（其余类型如纯图片/文本不做，避免无谓开销）
_SUPPORTED_SUFFIX: frozenset[str] = frozenset({".pdf", ".doc", ".docx", ".xls", ".xlsx"})

# 结构块预算：行数 / 字符数（不超过下游「开头片段」2400 字符预算的一半，保证原文头部仍在片段内）
_MAX_LINES: int = 18
_MAX_CHARS: int = 900
# 单值最大长度（单元格偶有整段文字，超长截断避免挤占预算）
_MAX_VALUE_CHARS: int = 400
# 标签长度约束（超过视为正文，不作为字段标签）
_MIN_LABEL_LEN: int = 2
_MAX_LABEL_LEN: int = 20
# 合成标签（网格按列聚合时的整行记录）不作为结构块标签
_SKIP_LABEL_PREFIX: Tuple[str, ...] = ("表格记录:",)
# 栏目标签残片（「主要仪器设备名称及编号」被拆行后剩下的碎片）：本身不是字段，
# 值为仪器编号时更不能进结构块，否则会与网格还原出的完整仪器行重复/污染
_RESIDUAL_LABELS: frozenset[str] = frozenset(
    {"称及编号", "名称及编号", "称及名称", "称及", "名称及", "及编号", "仪器设备名称及编号"}
)
# 设备类标签（值为仪器名+编号的整格串）：需要剔除编码内部的折行空格（ZDJC-F348 5 → ZDJC-F3485）
_EQUIPMENT_LABEL_HINT: str = "主要仪器设备"
_CODE_INNER_SPACE_RE = re.compile(r"(?<=[A-Za-z0-9\-－])\s+(?=[A-Za-z0-9])")
# 取值完整性校验：疑似被裁切/折行截断的尾部（连接符、分隔符、未闭合括号）
_TRUNCATED_TAIL_RE = re.compile(r"[-－—–‐/／、,，;；:：（(【\[]\s*$")
# 疑似编号残片（ZDJC 前缀被裁掉一部分，如「DJC-4667」）：无合法 ZDJC 编号但有该形态即判为有损
_SUSPECT_CODE_RE = re.compile(r"[A-Z]{2,6}\s*[-\u2010-\u2015]\s*[A-Z0-9]{2,}")
# 取值定位校验用的仪器编号模式（与下游仪器正则同源：ZDJC 前缀 + 分段）
_EQUIP_CODE_RE = re.compile(r"ZDJC(?:[-\u2010-\u2015]?[A-Z0-9]{1,6}){1,5}")

# 关键标签优先输出（仪器最重要：本次问题的核心字段），命中越靠前越先输出
_PRIORITY_HINTS: Tuple[str, ...] = (
    "仪器",
    "设备",
    "检测依据",
    "判定依据",
    "标准",
    "样品",
    "型号",
    "编号",
    "日期",
)

# 标签别名：把常见变体归一到下游消费的固定字段名
_ALIAS_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("仪器", "编号"), "主要仪器设备名称及编号"),
    (("仪器", "名称"), "主要仪器设备名称及编号"),
    (("设备", "编号"), "主要仪器设备名称及编号"),
    (("设备", "名称"), "主要仪器设备名称及编号"),
    (("检测依据",), "检测依据"),
    (("检测标准",), "检测依据"),
    (("依据标准",), "检测依据"),
    (("判定依据",), "判定依据"),
    (("评定依据",), "判定依据"),
)


def _url_suffix(url: str) -> str:
    """取文件后缀：去查询串/锚点后转小写（对象存储 URL 常带 ?sign=…）"""
    raw: str = str(url or "").strip().split("?")[0].split("#")[0].lower()
    dot: int = raw.rfind(".")
    if dot < 0 or dot < raw.rfind("/"):
        return ""
    return raw[dot:]


def _clean_label(label: Any) -> str:
    """标签归一：去空白、去尾部冒号等号"""
    text: str = re.sub(r"\s+", "", str(label or ""))
    return re.sub(r"[:：=]+$", "", text).strip()


def _alias_label(label: str) -> str:
    """标签别名归一：命中规则即改写为固定字段名，否则原样返回"""
    for keywords, alias in _ALIAS_RULES:
        if all(keyword in label for keyword in keywords):
            return alias
    return label


_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fa5]{2,}")
# 表头列名常带单位括号（「屈服力(kN)」「样品直径(mm)」）：这是列名不是字段标签，不进结构块
_LABEL_EXCLUDE_CHARS: Tuple[str, ...] = ("(", "（", ")", "）", "|")


_HEADER_CELL_RE = re.compile(r"^[\u4e00-\u9fa5]{2,10}[（(][^）)]{1,8}[）)]$")


def _looks_like_header_cell(value: str) -> bool:
    """值是否为「表头列名」形态（如「样品直径(mm)」）：数据行与表头被两两配对时的伪值"""
    return _HEADER_CELL_RE.match(str(value or "").strip()) is not None


def _looks_like_field_label(label: str) -> bool:
    """判断是否「字段标签」：至少 2 个连续中文、不含单位括号/竖线

    数据行被两两配对时会产出「65.11 | 480」「屈服力(kN) | 抗拉强度(MPa)」这类伪字段，
    它们对下游标签-值抽取没有意义，且会挤占结构块预算，这里统一收口。
    """
    if len(_CJK_RUN_RE.findall(label)) < 1:
        return False
    return not any(char in label for char in _LABEL_EXCLUDE_CHARS)


def _clean_value(value: Any, label: str) -> str:
    """值归一：换行/连续空白压成单空格，超长截断；与标签相同或无意义的丢弃

    PDF 单元格内自动折行会把编号拆成「ZDJC-F348 5」，而 `_clean_cell` 只处理中文字间空格，
    因此设备类标签额外剔除「字母/数字/连字符之间」的空格；其它标签（标准号「GB 1499.1」等）
    保持原样，避免改动标准号的规范写法。
    """
    text: str = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace("|", " ")
    if _EQUIPMENT_LABEL_HINT in label:
        text = _CODE_INNER_SPACE_RE.sub("", text)
    if not text or text == label:
        return ""
    if _looks_like_header_cell(text):
        return ""
    if len(text) > _MAX_VALUE_CHARS:
        text = text[:_MAX_VALUE_CHARS]
    return text


def _dedupe_values(values: List[str]) -> List[str]:
    """值去重（含包含关系）：网格整格值已含文本层补出的单值时，丢弃被包含的那一份"""
    result: List[str] = []
    for value in values:
        if not value:
            continue
        if any(value == exist or value in exist for exist in result):
            continue
        result = [exist for exist in result if exist not in value]
        result.append(value)
    return result


def _collect_fields(fields: Dict[str, List[str]]) -> List[Tuple[str, List[str]]]:
    """把结构化字段表整理成「按重要性排序、标签已归一、值已去重」的条目列表"""
    buckets: Dict[str, List[str]] = {}
    order: List[str] = []
    for raw_label, raw_values in (fields or {}).items():
        label: str = _clean_label(raw_label)
        if len(label) < _MIN_LABEL_LEN or len(label) > _MAX_LABEL_LEN:
            continue
        if label.startswith(_SKIP_LABEL_PREFIX) or label in _RESIDUAL_LABELS:
            continue
        if not _looks_like_field_label(label):
            continue
        alias: str = _alias_label(label)
        merged: List[str] = _dedupe_values(
            [_clean_value(raw_value, alias) for raw_value in raw_values or []]
        )
        if not merged:
            continue
        if alias not in buckets:
            buckets[alias] = []
            order.append(alias)
        for cell in merged:
            if cell not in buckets[alias]:
                buckets[alias].append(cell)

    def priority(label: str) -> Tuple[int, int]:
        for index, hint in enumerate(_PRIORITY_HINTS):
            if hint in label:
                return (index, len(label))
        return (len(_PRIORITY_HINTS), len(label))

    return [(label, buckets[label]) for label in sorted(order, key=priority)]


def _value_complete(value: str) -> bool:
    """取值完整性校验：空值、或以分隔符/连接符结尾（网格裁切、单元格折行被切断）视为残缺"""
    text: str = str(value or "").strip()
    if not text:
        return False
    return _TRUNCATED_TAIL_RE.search(text) is None


def _equipment_kept_segments(value: str) -> List[str]:
    """仪器整格值按顿号切段后逐台校验

    PDF 网格偶尔会把单元格内容裁切（「钢筋标距仪ZDJC-4667」→「钢筋 DJC-4667」），
    这类「疑似编号残片但没有合法 ZDJC 编号」的段必须丢弃，交由文本流兜底，
    避免结构块引入比纯文本流更差的取值；名称完整且无编号的段（如「钢直尺」）正常保留。
    """
    kept: List[str] = []
    for segment in re.split(r"[、，,;；]", str(value or "")):
        item: str = segment.strip()
        if not item or not _value_complete(item):
            continue
        if not _EQUIP_CODE_RE.findall(item) and _SUSPECT_CODE_RE.search(item):
            continue
        kept.append(item)
    return kept


def _compose_block(fields: Dict[str, List[str]]) -> str:
    """按预算拼装结构块：每行「标签 | 值」，多值用顿号连接（与仪器分隔符一致）

    拼装前做**完整性守卫**：残缺取值（被裁切/折行截断）不进结构块，
    保证结构块只做「无损还原」，绝不引入比纯文本流更差的取值。
    """
    lines: List[str] = []
    total: int = 0
    for label, values in _collect_fields(fields):
        if not values:
            continue
        kept: List[str] = []
        for value in values:
            candidates: List[str] = (
                _equipment_kept_segments(value) if _EQUIPMENT_LABEL_HINT in label else (
                    [value] if _value_complete(value) else []
                )
            )
            for candidate in candidates:
                if candidate and candidate not in kept:
                    kept.append(candidate)
        if not kept:
            continue
        # 仪器类多值必须用「、」连接：下游按「、，,;；」切段，用其它符号会把多台仪器并成一段
        line: str = f"{label} | {'、'.join(kept)}"
        if len(lines) >= _MAX_LINES or total + len(line) + 1 > _MAX_CHARS:
            break
        lines.append(line)
        total += len(line) + 1
    if not lines:
        return ""
    return "\n".join([ORIGIN_TABLE_BLOCK_TITLE, *lines])


def build_table_block(file_obj: Optional[File], text: str) -> str:
    """生成原始记录表格结构块（失败/无结构化数据时返回空串）

    :param file_obj: 该份原始记录文件（docx/xlsx 走单元格直取，pdf 走表格网格坐标）
    :param text: 该份文件的已抽取全文（PDF 分页文本用于挑候选表格页，docx/xlsx 仅作文本层兜底）
    """
    if not _ENABLED or file_obj is None:
        return ""
    suffix: str = _url_suffix(str(getattr(file_obj, "url", "") or ""))
    if suffix not in _SUPPORTED_SUFFIX:
        return ""

    started: float = time.time()
    try:
        fields: Dict[str, List[str]] = extract_table_fields(file_obj, text)
    except Exception as error:  # noqa: BLE001 - 结构化失败必须降级，不影响抽取主流程
        logger.warning("原始记录表格结构化失败，回退纯文本流：%s", error)
        return ""
    cost_ms: int = int((time.time() - started) * 1000)

    block: str = _compose_block(fields)
    if not block:
        logger.info(
            "原始记录表格结构化：后缀=%s，耗时 %dms，未产出结构块（回退纯文本流）",
            suffix,
            cost_ms,
        )
        return ""
    logger.info(
        "原始记录表格结构化：后缀=%s，耗时 %dms，字段 %d 个，结构块 %d 行/%d 字符",
        suffix,
        cost_ms,
        len(fields),
        block.count("\n") + 1,
        len(block),
    )
    return block
