"""审核结论证据复核公共工具（最小改动三件套）

本模块为「结论-依据一致性复核」的纯逻辑层，不依赖图状态、不做任何 IO，便于单元测试。

包含三项能力：
1. 空 diff 熔断：判定「不通过」是否具备有效证据。若描述中「错误值」与「正确值」
   归一化后完全相同（典型的变量引用错误 / 模板同名），说明差异不存在，判为假阳性。
2. 结论-依据一致性复核：检测摘要语义方向与结论方向是否一致（典型如摘要写「与其他页一致、
   无格式错误」却给出「不通过」），并把「能力边界」（手写签章、图片、文本层不可读）
   从缺陷类结论降级为人工复核。
3. 全文聚类替代基准值比对：对「全文应一致」的字段（报告编号、页眉页脚模板）
   不预设基准值，按出现频次聚类，唯一簇即通过，离群页才是异常。
"""
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from graphs.nodes._audit_item_schema import (
    MATCH_DIFF,
    MATCH_SAME,
    item_is_fail,
    item_is_pending,
    to_details,
    to_legacy_item,
)
from graphs.nodes._field_state import (
    STATE_ABSENT,
    STATE_BLANK,
    STATE_PLACEHOLDER,
    STATE_VALUE,
    find_na_row,
    is_placeholder_value,
    normalize_field_state,
)

# ---------------- 结论取值归一 ----------------

FAIL_MATCH_VALUES = {"不通过", "不合规", "不符合", "不一致"}
PENDING_MATCH_VALUES = {"待确认", "需确认", "人工复核"}
PASS_MATCH_VALUES = {"通过", "合规", "符合", "一致", "未超资质"}

# ---------------- 规则编号（留痕用） ----------------

RULE_EMPTY_DIFF = "R1_空diff熔断"
RULE_DIRECTION = "R2_结论方向与依据相反"
RULE_CAPABILITY = "R3_能力边界改归类"
RULE_TYPO_NO_PAIR = "R4_错别字无配对证据"
RULE_CLUSTER_PASS = "R5_全文聚类唯一簇"
RULE_CLUSTER_OUTLIER = "R6_全文聚类离群页"
RULE_SEMANTIC_WEAK = "R7_语义类依据缺失"
RULE_NA_PLACEHOLDER = "R8_不适用占位符熔断"
RULE_EXTRACTION_NOISE = "R9_抽取串行失真"
RULE_REWRITE_UNTRACEABLE = "R10_改写建议原文无依据"
RULE_SIGNATURE_SLOT = "R11_签章栏位文本层不可判"
RULE_FIELD_PLACEHOLDER = "R12_取值占位符不判缺失"
RULE_CLUSTER_SKIP = "R5_编码规则类跳过聚类"

# 「编码规则（长度/位数/段位/固定字符）」类结论的关键词：
# 这类结论判的是编号本身是否符合编码规则，与「同一字段全文是否一致」无关。
# 若套用全文聚类（R5/R6），「编号全文只有一个取值」必然命中「唯一簇」从而被误驳回
# （线上实例：报告编号 BSLB545-GCS020-260001 长度不合规，因全文仅 1 个取值簇被驳回）。
# 仅收录强特征词，避免把「编号长度不一致」这类一致性结论错误放过。
CODING_RULE_CLAIM_MARKERS: Tuple[str, ...] = (
    "位数",
    "段位",
    "位应为",
    "应为数字",
    "应为字母",
    "固定字符",
    "字符数",
    "编码规则",
    "长度应为",
    "长度不合规",
)

# 签章类栏位关键词：内容为手写或图片，文本层为空不代表漏填/未签，
# 据此产出的「字段缺失」条目一律不成立（连「待确认」都不保留）。
_SIGN_SLOT_WORDS: Tuple[str, ...] = ("签字", "签名", "签署", "手签", "盖章", "签章")
# 签署角色栏位（签字表整行取值为空时，多列表格在文本层会被拆散，机器无法据此判缺失）
_SIGN_ROLE_WORDS: Tuple[str, ...] = (
    "检测鉴定人",
    "鉴定人",
    "审核人",
    "批准人",
    "签发人",
    "编制人",
    "复核人",
    "校对人",
    "项目负责人",
)
# 「值为空」语义（判缺失的必要条件）
_EMPTY_VALUE_WORDS: Tuple[str, ...] = ("为空", "空白", "未填写", "未填", "空缺", "缺项", "未签字", "未盖章")


def hit_signature_slot(text: str) -> str:
    """是否指向签字/签章/签署角色栏位，命中返回命中的词

    文本层无法判定手写签名与印章，也无法稳定还原签字表的整行单元格，
    因此该类栏位为空不能作为「字段缺失」的依据。
    """
    if not isinstance(text, str) or not text:
        return ""
    for word in _SIGN_SLOT_WORDS:
        if word in text:
            return word
    has_empty = any(word in text for word in _EMPTY_VALUE_WORDS)
    if not has_empty:
        return ""
    for word in _SIGN_ROLE_WORDS:
        if word in text:
            return word
    return ""

# 抽取串行失真：PDF/表格换行导致字符错位，属抽取问题而非原文语病。
# 典型：原文「粉刷层 / 起壳」「(竖向3 条，/ 水平4 条)」被重排成「竖向 3条，层 水平4条」；
# 原文「d=4.0mm」被切成「d层=0.12mm」。这类形态几乎不可能出现在正常中文表述中。
_NOISE_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"[A-Za-zＡ-Ｚａ-ｚ]\s*层\s*[=＝]"), "参数字母与汉字量词粘连（如 d层=）"),
    (re.compile(r"\d+\s*条\s*[，,、]\s*层"), "数量与量词串行错位（如 3条，层）"),
    (re.compile(r"[，,、；;]\s*层\s*(?=[\u4e00-\u9fa5\d(（])"), "标点后跟孤立量词"),
    (re.compile(r"\d+\.?\d*\s*[mM]\s+[mM](?![A-Za-z])"), "单位被空格切断（如 900m m）"),
    (re.compile(r"[=＝]\s*\d+\.?\d*\s*层\s*[=＝]"), "参数值被量词切断"),
)

# 「应该改成什么」的目标片段
_REWRITE_TARGET_RE = re.compile(
    r"(?:应为|应改为|建议改为|可改为|应写成|更正为|修改为)\s*[“\"「『]?(?P<target>[^”\"」』；;。]{2,40})"
)
_CN_NUM_MAP: Tuple[Tuple[str, str], ...] = (
    ("零", "0"), ("一", "1"), ("二", "2"), ("两", "2"), ("三", "3"), ("四", "4"),
    ("五", "5"), ("六", "6"), ("七", "7"), ("八", "8"), ("九", "9"), ("十", "10"),
)
_NUM_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)(层|条|处|个|根|道|块|mm|cm|m|MPa|%)?")

# 不适用占位符：签字表/信息表中 "/" "-" "无" "N/A" 等表示该栏不适用，
# 后续签名留空属正常业务约定，不能判为「字段缺失」。
# 注意：空串（及纯空白）**不属于**占位符 —— 「有标签但空白」是字段缺失，
# 必须走「不通过」，不能按「不适用」放行（三态判定口径）。
_NA_TOKENS: set = {
    "/", "\\", "-", "—", "–", "－", "无", "空", "略",
    "n/a", "na", "不适用", "不涉及", "无需", "不填", "空项", "无此项",
}
# 注意：分隔符中刻意不含 "/"，避免把占位符本身切碎
_NA_SPLIT_RE = re.compile(r"[\s|｜丨,，;；、]+")

# 语义类结论（必须有「改写建议」或「缺失要素」才够格判「不通过」）
SEMANTIC_TYPES = {
    "语句不通",
    "表述不完整",
    "语句错误",
    "表述不清",
    "语义不清",
    "语病",
}

# 改写建议标记：出现即说明已给出「应该改成什么」
REWRITE_HINTS = ("应为", "应改为", "建议改为", "可改为", "修改为", "更正为", "拟改为")

# 缺失要素标记：出现即说明已给出「缺什么」，依据可追溯
# 注意：不能用单字「缺」，否则「缺陷描述」会被误判为已说明缺失要素
MISSING_ELEMENT_HINTS = (
    "缺少",
    "缺失",
    "缺漏",
    "未说明",
    "未注明",
    "未标明",
    "未给出",
    "应补充",
    "应包含",
    "应注明",
    "应标明",
)

# 多问题合并条目：「1) ... 2) ... 3) ...」或「① ② ③」
_SUB_ISSUE_SPLIT_RE = re.compile(r"(?:^|[；;，,\s])\s*(?:\d{1,2}\s*[)）、.]|[①②③④⑤⑥⑦⑧⑨⑩])")

# 需要证据支撑的「否定类」类型（用于判定是否需要 diff）
JUDGEMENT_TYPES = {
    "错别字",
    "语句不通",
    "逻辑矛盾",
    "格式错误",
    "字段缺失",
    "数据不一致",
    "信息不一致",
    "前后矛盾",
    "其他",
}

# 能力边界关键词：命中即说明机器无法判定，只能转人工
CAPABILITY_WORDS = (
    "无法判定",
    "无法识别",
    "无法读取",
    "无法核实",
    "无法确认",
    "文本层无法",
    "文本层不可",
    "文本层缺失",
    "需人工复核",
    "需人工确认",
    "建议人工复核",
    "手写",
    "签名图片",
    "印章图片",
    "盖章图片",
    "扫描件",
)

# 肯定语义关键词（支持「通过」），需先剥离「无/未/没有」前缀，避免「无格式错误」被误判为否定
AFFIRM_PATTERNS = (
    r"(?:与|和)(?:其他页|其它页|全文|其他页面|前后文)(?:面)?(?:保持)?一致",
    r"无格式(?:错误|问题|异常)",
    r"无(?:错误|异常|差异|问题)",
    r"未发现(?:问题|异常|错误|差异)",
    r"页码(?:连续|一致)",
    r"取值一致",
    r"完全一致",
)

# 否定式肯定表达（「无格式错误」= 肯定），判断否定语义前先剥离，避免「错误」二字误命中
NEGATED_PHRASE_PATTERNS = (
    r"无格式(?:错误|问题|异常)",
    r"无(?:错误|异常|差异|问题)",
    r"未发现(?:问题|异常|错误|差异)",
    r"无不一致",
)

# 否定语义关键词（依据本身指向「有问题」），命中则不得触发方向性驳回
NEGATIVE_PATTERNS = (    r"不一致",
    r"不符",
    r"为空",
    r"缺失",
    r"未填写",
    r"误写",
    r"应为",
    r"应改为",
    r"错误",
    r"异常",
    r"矛盾",
    r"不通",
    r"重复",
    r"跳号",
    r"缺页",
)

# 文案中「错误值 X 误写为/应为 正确值 Y」的配对标记（按优先级排列）
PAIR_MARKERS = ("误写为", "误写成了", "错写为", "错误写成", "写成", "写为", "应为", "应改为", "改为", "错为")

_QUOTED_RE = re.compile(r"[“\"「『《]([^”\"」』》]{1,40})[”\"」』》]")
_PAGE_REF_RE = re.compile(r"第\s*(\d+)\s*页")
_PAGE_TAIL_RE = re.compile(r"[（(]\s*第\s*[0-9\-–~、]+\s*页\s*[）)]\s*$")
_NORMALIZE_DROP_RE = re.compile(r"[\s\u3000,，.。;；:：、!！?？\"'“”‘’()（）\[\]【】《》<>/\\|_\-—–~`]")


def normalize_match(value: Any) -> str:
    """归一化结论取值"""
    text = str(value or "").strip()
    if text in FAIL_MATCH_VALUES:
        return "不通过"
    if text in PENDING_MATCH_VALUES:
        return "待确认"
    return text


def is_fail(item: Dict[str, Any]) -> bool:
    """条目是否为否定类结论（不通过/不合规/不一致）"""
    return normalize_match(item.get("match", "")) == "不通过"


def norm_text(value: Any) -> str:
    """文本归一化：用于差异比对（去空白、标点、全角半角统一、大小写统一）

    仅用于判断「两侧是否完全相同」，不用于展示。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    # 全角转半角
    out_chars: List[str] = []
    for char in text:
        code = ord(char)
        if code == 0x3000:
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:
            code -= 0xFEE0
        out_chars.append(chr(code))
    text = "".join(out_chars)
    text = _NORMALIZE_DROP_RE.sub("", text)
    return text.lower()


def evidence_pair(summary: str) -> Tuple[str, str]:
    """从结论文案中解析 (错误值, 正确值)，解析失败返回 ("", "")

    兼容写法：
    - 将“报告编号”误写为“报告编号”
    - “异意”应为“异议”
    - 第203页页眉“A”写成“B”
    """
    text = str(summary or "").strip()
    if not text:
        return "", ""
    for marker in PAIR_MARKERS:
        if marker not in text:
            continue
        left, _, right = text.partition(marker)
        left_tokens = _QUOTED_RE.findall(left)
        right_tokens = _QUOTED_RE.findall(right)
        wrong = left_tokens[-1].strip() if left_tokens else _tail_token(left)
        right_value = right_tokens[0].strip() if right_tokens else _head_token(right)
        if wrong and right_value:
            return wrong, right_value
    return "", ""


def _tail_token(text: str) -> str:
    """取文本尾部的待比对片段（用于无引号写法）"""
    cleaned = _PAGE_TAIL_RE.sub("", str(text or "").strip())
    cleaned = re.split(r"[，,；;。\s]", cleaned)[-1]
    return cleaned.strip(" 　:：、")[:40]


def _head_token(text: str) -> str:
    """取文本头部的待比对片段（用于无引号写法）"""
    cleaned = _PAGE_TAIL_RE.sub("", str(text or "").strip())
    cleaned = re.split(r"[，,；;。（(]", cleaned)[0]
    return cleaned.strip(" 　:：、")[:40]


def norm_strict(value: Any) -> str:
    """严格归一化：仅统一全角/半角与空白，**保留标点**

    用于「空 diff」判定。标点本身就是差异时（如少一个逗号导致语句不通），
    差异真实存在，不能判为假阳性。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    out_chars: List[str] = []
    for char in text:
        code = ord(char)
        if code == 0x3000:
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:
            code -= 0xFEE0
        out_chars.append(chr(code))
    normalized = "".join(out_chars)
    return re.sub(r"\s+", "", normalized).lower()


def has_empty_diff(summary: str) -> bool:
    """空 diff 熔断：错误值与正确值归一化后完全相同，说明差异不存在

    只做「两侧字符串完全相同」这一高置信判定，避免误伤真正的缺陷结论。
    归一化保留标点：仅标点不同（少逗号、缺括号）属于真实差异，不得熔断。
    """
    wrong, right = evidence_pair(summary)
    if not wrong or not right:
        return False
    left = norm_strict(wrong)
    right_norm = norm_strict(right)
    if not left or not right_norm:
        return False
    return left == right_norm


def has_affirmative_claim(summary: str) -> bool:
    """摘要是否表达「一致/无异常」的肯定结论（依据指向通过）"""
    text = str(summary or "")
    if not text:
        return False
    if not any(re.search(pattern, text) for pattern in AFFIRM_PATTERNS):
        return False
    return not has_negative_claim(text)


def _strip_negated_phrases(text: str) -> str:
    """剥离「无格式错误 / 无异常 / 未发现问题」这类否定式肯定表达

    避免「无格式错误」中的「错误」被当成否定语义，导致方向性校验失效。
    """
    cleaned = str(text or "")
    for pattern in NEGATED_PHRASE_PATTERNS:
        cleaned = re.sub(pattern, "", cleaned)
    return cleaned


def has_negative_claim(summary: str) -> bool:
    """摘要是否表达「有问题」的否定结论（依据指向不通过）"""
    text = _strip_negated_phrases(summary)
    if not text:
        return False
    return any(re.search(pattern, text) for pattern in NEGATIVE_PATTERNS)


def hit_capability_limit(summary: str) -> str:
    """命中能力边界词时返回命中的词，否则返回空串"""
    text = str(summary or "")
    if not text:
        return ""
    for word in CAPABILITY_WORDS:
        if word in text:
            return word
    return ""


def page_refs(summary: str) -> List[int]:
    """从摘要中提取页码引用（去重升序）"""
    pages: List[int] = []
    for raw in _PAGE_REF_RE.findall(str(summary or "")):
        try:
            page = int(raw)
        except (TypeError, ValueError):
            continue
        if page > 0 and page not in pages:
            pages.append(page)
    return sorted(pages)


# ==================== 全文聚类（替代基准值比对） ====================

_PAGE_MARKER_RE = re.compile(r"【\s*第\s*(\d+)\s*页\s*】")
_REPORT_NO_RE = re.compile(r"报告编号\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9\-—_/.]{3,40})")
_NO_LINE_RE = re.compile(r"编号[^\n]{0,10}?[:：]?\s*([A-Za-z0-9][A-Za-z0-9\-—_/.]{3,40})")
# 全文应一致的字段关键词（命中才做聚类，避免把正文内容当模板值）
CONSISTENT_FIELD_KEYS = ("页眉", "页脚", "报告编号", "文档编号", "编号")


def split_sub_issues(summary: str) -> List[str]:
    """拆分「一条结论塞多个问题」的摘要，返回各子项文本

    典型输入：'共 3 处：1) 第144页…；2) 第210页…；3) 第213页…'
    无法拆出 2 项及以上时返回空列表，调用方按单问题处理。
    """
    if not isinstance(summary, str) or not summary:
        return []
    raw_parts = _SUB_ISSUE_SPLIT_RE.split(summary)
    parts: List[str] = []
    for part in raw_parts:
        if not isinstance(part, str):
            continue
        text = part.strip(" 　；;，,。：:")
        if len(text) < 6:
            continue
        if re.fullmatch(r"共\s*\d+\s*处[：:]?", text):
            continue
        parts.append(text)
    return parts if len(parts) >= 2 else []


def has_rewrite_hint(text: str) -> bool:
    """子项是否给出了「应该改成什么」"""
    return any(hint in text for hint in REWRITE_HINTS)


def has_missing_hint(text: str) -> bool:
    """子项是否说清了「缺什么要素」"""
    return any(hint in text for hint in MISSING_ELEMENT_HINTS)


def detect_extraction_noise(text: str) -> str:
    """识别「抽取串行失真」特征，命中返回模式说明，未命中返回空串

    这类文本是 PDF/表格换行导致的重排错位，不是作者写错，不能判「语句不通」。
    """
    if not isinstance(text, str) or not text:
        return ""
    for pattern, label in _NOISE_PATTERNS:
        if pattern.search(text):
            return label
    return ""


def _normalize_cn_numeric(text: str) -> str:
    """中文数字转阿拉伯、去空白，便于跨文本比对（三层 == 3层）"""
    normalized = str(text or "").replace(" ", "").replace("　", "")
    for cn, num in _CN_NUM_MAP:
        normalized = normalized.replace(cn, num)
    return normalized


def _numeric_tokens(text: str) -> List[str]:
    """抽取「数字+量词/单位」token，用于判断量化信息是否可追溯"""
    normalized = _normalize_cn_numeric(text)
    return [match.group(0) for match in _NUM_UNIT_RE.finditer(normalized)]


def extract_rewrite_target(text: str) -> str:
    """从「应为 X」中抽出改写目标 X；无改写建议时返回空串"""
    if not isinstance(text, str) or not text:
        return ""
    match = _REWRITE_TARGET_RE.search(text)
    if not match:
        return ""
    return match.group("target").strip(" 　，,、：:")


def is_rewrite_traceable(target: str, report_text: str) -> bool:
    """改写建议中的量化信息必须能在原文中找到，否则视为模型自行推断

    例：原文「竖向3 条，水平4 条」「粉刷层」，建议「应为三层的竖向、水平裂缝」，
    「三层」在原文中不存在 → 该建议不可追溯，依据不成立。
    无原文或建议中无量化信息时不判定（返回 True），避免误伤。
    """
    tokens = _numeric_tokens(target)
    if not tokens:
        return True
    if not isinstance(report_text, str) or not report_text.strip():
        return True
    source = _normalize_cn_numeric(report_text)
    return all(token in source for token in tokens)


def audit_sub_issues(summary: str) -> Tuple[List[str], List[int]]:
    """逐处核验语义类结论的证据强度

    返回 (子项列表, 依据不足的子项序号)，序号从 1 开始；无法拆分时返回 ([], [])。
    依据不足 = 既没给「应该改成什么」，也没说「缺什么要素」。
    """
    subs = split_sub_issues(summary)
    weak: List[int] = []
    for index, sub in enumerate(subs, 1):
        if not has_rewrite_hint(sub) and not has_missing_hint(sub):
            weak.append(index)
    return subs, weak


def _na_key(value: Any) -> str:
    """占位符专用归一化：只做全角转半角 + 去首尾空白 + 小写，保留符号本身

    不能复用 norm_text——它会删除标点，导致「/」「-」被吞掉而无法识别占位符。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    out_chars: List[str] = []
    for char in text:
        code = ord(char)
        if code == 0x3000:
            code = 0x20
        elif 0xFF01 <= code <= 0xFF5E:
            code -= 0xFEE0
        out_chars.append(chr(code))
    return "".join(out_chars).strip().lower()


def is_na_token(value: Any) -> bool:
    """判断单个取值是否为「不适用」占位符（/、-、无、N/A 等）

    注意：空串/纯空白**不**算占位符 —— 字段标签存在但值为空属「字段缺失」，
    由字段存在性三态判定（``graphs.nodes._field_state``）处理为 blank。
    """
    return _na_key(value) in _NA_TOKENS


def is_na_row(row_text: str) -> bool:
    """判断整行取值是否「全部为不适用占位符」

    典型场景：签字表「检测鉴定人 | / | / | / | <空白>」——内容为 / 表示该行人员不适用，
    后续签名留空是正常业务约定，不能判「字段缺失」。
    """
    text = str(row_text or "").strip()
    if not text:
        return False
    tokens = [token for token in _NA_SPLIT_RE.split(text) if token]
    if not tokens:
        return False
    # 至少要有 2 个占位符列，避免把单列的真实取值误判为「整行不适用」
    if len(tokens) < 2:
        return False
    return all(is_na_token(token) for token in tokens)


def find_field_row_value(report_text: str, field: str, pages: List[int]) -> str:
    """在指定页（未指定则全篇）定位「字段名」所在行，返回字段名之后的内容

    返回空串表示未定位到该行（抽取不到），调用方必须视为「不可判定」，
    绝不能当成「不适用」——否则会把真实的字段缺失放行。
    """
    name = str(field or "").strip()
    if not name or not str(report_text or "").strip():
        return ""
    segments = split_pages(report_text)
    if not segments:
        return ""
    if pages:
        scoped = [(no, text) for no, text in segments if no in pages]
        if scoped:
            segments = scoped
    for _, page_text in segments:
        for line in str(page_text or "").splitlines():
            row = line.strip()
            if not row or name not in row:
                continue
            index = row.find(name)
            rest = row[index + len(name):]
            rest = rest.strip(" \u3000:：|｜丨\t")
            if rest:
                return rest
    return ""


def find_field_row_state(report_text: str, field: str, pages: List[int]) -> Tuple[bool, str]:
    """定位「字段名」所在行并区分「行不存在」与「行存在但值为空」

    返回 ``(found, value)``：

    - ``found=False``：全文（或指定页）没有该字段的标签/表头 → **字段不存在**；
    - ``found=True, value=""``：字段标签存在，但冒号/分隔符之后为空 → **字段存在但空白**；
    - ``found=True, value!=""``：字段有实际取值。

    该函数用于「字段存在性三态」判定（absent / blank / value），
    与 :func:`find_field_row_value` 的区别在于不会把「行不存在」与「值为空」混为一谈。
    """
    name = str(field or "").strip()
    if not name or not str(report_text or "").strip():
        return False, ""
    segments = split_pages(report_text)
    if not segments:
        return False, ""
    if pages:
        scoped = [(no, text) for no, text in segments if no in pages]
        if scoped:
            segments = scoped
    for _, page_text in segments:
        for line in str(page_text or "").splitlines():
            row = line.strip()
            if not row or name not in row:
                continue
            index = row.find(name)
            rest = row[index + len(name):]
            rest = rest.strip(" \u3000:：|｜丨\t")
            return True, rest
    return False, ""


def _scoped_report_text(report_text: str, pages: List[int]) -> str:
    """按页号过滤全文，返回指定页的拼接文本（无页标记或无匹配页时返回全文）"""
    text = str(report_text or "")
    if not text.strip() or not pages:
        return text
    segments = split_pages(text)
    if not segments:
        return text
    scoped = [page_text for page_no, page_text in segments if page_no in pages]
    if not scoped:
        return text
    return "\n".join(str(page_text or "") for page_text in scoped)


def split_pages(report_text: str) -> List[Tuple[int, str]]:
    """按【第N页】标记切页，返回 [(页号, 页文本)]；无标记时返回整篇单页"""
    text = str(report_text or "")
    if not text.strip():
        return []
    matches = list(_PAGE_MARKER_RE.finditer(text))
    if not matches:
        return [(1, text)]
    pages: List[Tuple[int, str]] = []
    for index, match in enumerate(matches):
        try:
            page_no = int(match.group(1))
        except (TypeError, ValueError):
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        pages.append((page_no, text[start:end]))
    return pages


def _page_head_lines(page_text: str, limit: int = 3) -> List[str]:
    """取页首若干非空行（页眉候选）"""
    lines = [line.strip() for line in str(page_text or "").splitlines() if line.strip()]
    return lines[:limit]


def _page_tail_lines(page_text: str, limit: int = 3) -> List[str]:
    """取页尾若干非空行（页脚候选）"""
    lines = [line.strip() for line in str(page_text or "").splitlines() if line.strip()]
    return lines[-limit:] if lines else []


def _extract_value(page_text: str, field: str) -> str:
    """按字段类型从单页文本中抽取「应全文一致」的值

    - 页眉：优先取页首行中的报告编号值，其次取页首行文本；
    - 页脚：优先取页尾行中的编号值，其次取页尾行文本；
    - 编号类：直接抓取「报告编号：X」或含「编号」行的编号串。
    """
    name = str(field or "")
    if "页脚" in name:
        candidates = _page_tail_lines(page_text)
    elif "页眉" in name:
        candidates = _page_head_lines(page_text)
    else:
        candidates = [line for line in str(page_text or "").splitlines() if "编号" in line][:3]

    for line in candidates:
        match = _REPORT_NO_RE.search(line) or _NO_LINE_RE.search(line)
        if match:
            return match.group(1).strip()
    if "页眉" in name or "页脚" in name:
        for line in candidates:
            if "编号" in line or "报告" in line:
                return line
    return ""


def cluster_field(report_text: str, field: str) -> Dict[str, Any]:
    """对单个字段做全文聚类

    返回：{field, total, samples, majority, majority_pages, outliers, consistent, empty}
    - consistent=True 表示全文只有唯一取值簇（天然「通过」，无需外部基准值）
    - outliers 为离群取值及其页码，是唯一可信的「不一致」证据
    """
    pages = split_pages(report_text)
    samples: List[Tuple[int, str]] = []
    for page_no, page_text in pages:
        value = _extract_value(page_text, field)
        if value:
            samples.append((page_no, value))

    buckets: Dict[str, List[int]] = {}
    display: Dict[str, str] = {}
    for page_no, value in samples:
        key = norm_text(value)
        if not key:
            continue
        buckets.setdefault(key, []).append(page_no)
        display.setdefault(key, value)

    if not buckets:
        return {
            "field": field,
            "total": len(pages),
            "sampleCount": 0,
            "consistent": False,
            "empty": True,
            "majority": "",
            "majorityPages": [],
            "outliers": [],
        }

    ordered = sorted(buckets.items(), key=lambda kv: len(kv[1]), reverse=True)
    top_key, top_pages = ordered[0]
    outliers = [
        {"value": display[key], "pages": sorted(page_nos)}
        for key, page_nos in ordered[1:]
    ]
    return {
        "field": field,
        "total": len(pages),
        "sampleCount": len(samples),
        "consistent": len(ordered) == 1,
        "empty": False,
        "majority": display[top_key],
        "majorityPages": sorted(top_pages),
        "outliers": outliers,
    }


def build_clusters(report_text: str, fields: List[str]) -> Dict[str, Dict[str, Any]]:
    """对若干字段批量聚类，返回 {字段名: 聚类结果}（样本过少的字段自动跳过）"""
    clusters: Dict[str, Dict[str, Any]] = {}
    if not str(report_text or "").strip():
        return clusters
    for field in fields:
        name = str(field or "").strip()
        if not name:
            continue
        if not any(key in name for key in CONSISTENT_FIELD_KEYS):
            continue
        result = cluster_field(report_text, name)
        # 样本不足 3 页时不具备统计意义，放弃聚类（避免用 2 页得出「唯一簇」）
        if int(result.get("sampleCount", 0) or 0) < 3:
            continue
        clusters[name] = result
    return clusters


def _match_cluster(item: Dict[str, Any], clusters: Dict[str, Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
    """为条目匹配最贴近的聚类结果：按字段名关键词包含关系"""
    field = str(item.get("field", "") or "")
    summary = str(item.get("summary", "") or "")
    for name, cluster in clusters.items():
        if name and (name in field or name in summary):
            return name, cluster
    for key in ("页眉", "页脚", "报告编号"):
        if key in field or key in summary:
            for name, cluster in clusters.items():
                if key in name:
                    return name, cluster
    return "", {}


# ==================== 条目级复核主逻辑 ====================


def _item_text(item: Dict[str, Any]) -> str:
    """读取条目描述文本，兼容 summary / Summary 两种写法"""
    for key in ("summary", "Summary", "message", "desc"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _slim_action(item: Dict[str, Any], action: str, rule: str, reason: str, evidence: Any = None) -> Dict[str, Any]:
    """生成一条复核留痕"""
    record: Dict[str, Any] = {
        "aNo": item.get("aNo", 0),
        "field": str(item.get("field", "") or ""),
        "type": str(item.get("type", "") or ""),
        "match": str(item.get("match", "") or ""),
        "action": action,
        "rule": rule,
        "reason": reason,
        "summary": _item_text(item)[:200],
    }
    if evidence:
        record["evidence"] = evidence
    return record


def _is_coding_rule_claim(item: Dict[str, Any], summary: str) -> bool:
    """是否为「编码规则（长度/位数/段位/固定字符）」类结论

    这类结论不能用全文聚类（R5/R6）做证据复核：同一编号在全文/页眉里必然只有一个取值，
    「唯一簇」不等于「结论不成立」。作为维度白名单之外的条目级兜底闸门。
    """
    text: str = f"{item.get('field', '') or ''}{item.get('type', '') or ''}{summary}"
    return any(marker in text for marker in CODING_RULE_CLAIM_MARKERS)


def guard_item(
    item: Dict[str, Any],
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
    use_cluster: bool = True,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """复核单条审核结论

    返回 (处理后的条目, 留痕)。留痕为空 dict 表示原样保留。
    动作三态：
    - reject：依据不成立（空 diff / 依据与结论方向相反），剔除该条，避免假阳性；
    - downgrade：依据不足（能力边界 / 无配对证据），降级为「待确认」转人工；
    - keep：保留。
    """
    if not isinstance(item, dict) or not item:
        return item, {}

    summary = _item_text(item)
    item_type = str(item.get("type", "") or "")
    current_match = normalize_match(item.get("match", ""))

    # ---- R12：字段取值三态之「占位符」不判缺失（原始记录侧无全文时的兜底）----
    # 统一口径：取值是 / \ ／ ＼ — 无 → 该栏不适用，任何「缺失/为空/不一致」结论都不成立；
    # 取值为空串则是「字段存在但空白」，属于真问题，必须保持不通过（因此占位符判定
    # 一定要排除空串，见 _field_state.PLACEHOLDER_TOKENS）。
    if any(word in summary for word in ("缺失", "为空", "空白", "未填写", "空缺")) or "缺失" in item_type:
        values: List[str] = [
            str(item.get(key, "") or "").strip()
            for key in ("reportValue", "originValue", "entrustValue")
        ]
        present: List[str] = [value for value in values if value]
        if present and all(is_placeholder_value(value) for value in present):
            return {}, _slim_action(
                item,
                "reject",
                RULE_FIELD_PLACEHOLDER,
                f"该栏取值为不适用占位符（{'、'.join(present)}），字段缺失/不一致结论不成立",
                {"values": present},
            )

    # ---- R8：不适用占位符熔断（「字段缺失」最大的假阳性来源）----
    # 签字表/信息表中该行取值是 "/" "-" "无" 等占位符时，表示该栏不适用，
    # 其后的签名为空属正常业务约定 → 不是缺陷，连「待确认」都不应保留。
    # 置于 R3 之前：先判断「本就不适用」，再判断「是否机器读不到」。
    if report_text and (
        "缺失" in item_type
        or any(word in summary for word in ("为空", "空白", "未填写", "值为空", "空缺"))
    ):
        field = str(item.get("field", "") or "")
        rows: List[str] = [field]
        rows.extend(str(part).strip() for part in re.split(r"[、,，;；]", field) if str(part).strip())
        refs = page_refs(summary)
        for row_name in rows:
            row_value = find_field_row_value(report_text, row_name, refs)
            if row_value and is_na_row(row_value):
                return {}, _slim_action(
                    item,
                    "reject",
                    RULE_NA_PLACEHOLDER,
                    f"「{row_name}」该行取值为不适用占位符（{row_value}），"
                    "本栏不适用、无需填写与签名，字段缺失不成立",
                    {"row_value": row_value},
                )
        # 兜底：文本层表格形态多变（「一格一行」「无空格粘连」），字段名往往带表题前缀
        # （如「表5-1 仪器设备投入一览表的地质锤型号」），上面的行首匹配定位不到。
        # 用统一的行定位器再判一次：对象名所在行只要全是占位符，就不构成字段缺失。
        scoped_text: str = _scoped_report_text(report_text, refs)
        na_key, na_tokens = find_na_row(scoped_text, rows)
        if na_key:
            return {}, _slim_action(
                item,
                "reject",
                RULE_NA_PLACEHOLDER,
                f"「{na_key}」所在行取值为不适用占位符（{na_tokens}），"
                "本栏不适用、无需填写与签名，字段缺失不成立",
                {"row_value": na_tokens},
            )

    # ---- R11：签字/签章栏位「字段缺失」依据不成立 ----
    # 签字表整行单元格在文本层会被拆散/漏抽，签名与印章本身又是手写或图片，
    # 「机器没读到」不等于「报告没填」，此类条目不得作为缺陷，也不保留待确认噪音。
    if "缺失" in item_type or any(word in summary for word in ("为空", "空白", "未填写", "空缺")):
        slot_hit = hit_signature_slot(f"{item.get('field', '') or ''}{summary}")
        if slot_hit:
            return {}, _slim_action(
                item,
                "reject",
                RULE_SIGNATURE_SLOT,
                f"条目指向「{slot_hit}」栏位，签字/签章为手写或图片、签字表整行在文本层易被拆散，"
                "文本层为空不足以判定字段缺失，该结论不成立",
                {"keyword": slot_hit},
            )

    # ---- R3：能力边界（手写/图片/文本层不可读）不得计入缺陷类 ----
    # 置于最前：即使结论已是「待确认」，也要把类型从缺陷类改为「人工复核」，
    # 避免「机器读不到」被统计成「文档有问题」。
    capability = hit_capability_limit(summary)
    if capability and current_match != "通过" and item_type != "人工复核":
        patched = dict(item)
        patched["match"] = "待确认"
        patched["type"] = "人工复核"
        patched["summary"] = f"{summary}（该结论依赖人工复核：命中能力边界「{capability}」）"
        return patched, _slim_action(
            patched,
            "downgrade",
            RULE_CAPABILITY,
            f"命中能力边界词「{capability}」，机器无法判定，不计入缺陷类，改归类为人工复核",
            {"keyword": capability},
        )

    # 非否定类结论（通过/待确认）不在本层继续处理
    if not is_fail(item):
        return item, {}

    # ---- R1：空 diff 熔断（同一两侧文本被判为错别字/不一致）----
    if has_empty_diff(summary):
        wrong, right = evidence_pair(summary)
        return {}, _slim_action(
            item,
            "reject",
            RULE_EMPTY_DIFF,
            f"对比两侧取值归一化后完全相同（{wrong} / {right}），差异不存在，属假阳性",
            {"wrong": wrong, "right": right},
        )

    # ---- R2：结论方向与依据相反（摘要说「一致/无异常」，结论却是「不通过」）----
    if has_affirmative_claim(summary) and not has_negative_claim(summary):
        return {}, _slim_action(
            item,
            "reject",
            RULE_DIRECTION,
            "摘要表达「一致/无异常」等肯定语义，与「不通过」结论方向相反，依据不支持该结论",
            {"summary": summary[:200]},
        )

    # ---- R5/R6：全文聚类（唯一簇 → 通过；多簇 → 补离群证据）----
    # 两道闸门，避免「编码规则类」结论被聚类误驳回：
    # 闸门1（维度级，use_cluster）：调用方按维度白名单决定是否启用，编码规则维度直接不参与；
    # 闸门2（条目级兜底）：结论语义属于长度/位数/段位/固定字符时，跳过聚类。
    if not use_cluster:
        cluster_name = ""
        cluster: Dict[str, Any] = {}
    elif _is_coding_rule_claim(item, summary):
        # 保留条目，但留痕说明本轮跳过聚类（否则"编号全文只有 1 个取值"必然误判为假阳性）
        return item, _slim_action(
            item,
            "keep",
            RULE_CLUSTER_SKIP,
            "编码规则类结论（长度/位数/段位/固定字符）不做全文聚类复核，避免「唯一簇即不存在不一致」误驳回",
            {"summary": summary[:200]},
        )
    else:
        cluster_name, cluster = _match_cluster(item, clusters)
    if cluster_name and not cluster.get("empty"):
        if cluster.get("consistent") is True:
            return {}, _slim_action(
                item,
                "reject",
                RULE_CLUSTER_PASS,
                f"全文聚类「{cluster_name}」仅 1 个取值簇（{cluster.get('majority')}，{len(cluster.get('majorityPages', []))} 页一致），不存在不一致",
                {"majority": cluster.get("majority"), "pages": cluster.get("majorityPages")},
            )
        outliers = cluster.get("outliers", [])
        if outliers:
            first = outliers[0] if isinstance(outliers[0], dict) else {}
            hint = f"全文聚类：主流值「{cluster.get('majority')}」覆盖 {len(cluster.get('majorityPages', []))} 页，离群值「{first.get('value', '')}」见第 {first.get('pages', [])} 页"
            if hint not in summary:
                patched = dict(item)
                patched["summary"] = f"{summary}（{hint}）" if summary else hint
                return patched, _slim_action(
                    patched,
                    "keep",
                    RULE_CLUSTER_OUTLIER,
                    "条目与全文聚类离群页吻合，保留并补充聚类证据",
                    cluster,
                )

    # ---- R4：错别字类结论必须给出「错字 / 正字」配对 ----
    if item_type == "错别字":
        wrong, right = evidence_pair(summary)
        if not wrong or not right:
            patched = dict(item)
            patched["match"] = "待确认"
            patched["summary"] = f"{summary}（未给出「错字→正字」配对，依据不足，转人工确认）"
            return patched, _slim_action(
                patched,
                "downgrade",
                RULE_TYPO_NO_PAIR,
                "错别字结论未给出可核对的错字/正字配对，依据不足",
            )

    # ---- R9/R10/R7：语义类结论逐处核验证据强度 ----
    if item_type in SEMANTIC_TYPES:
        subs = split_sub_issues(summary) or [summary]
        total = len(subs)
        noise_subs: List[int] = []
        untraceable_subs: List[int] = []
        weak_subs: List[int] = []
        for index, sub in enumerate(subs, 1):
            noise = detect_extraction_noise(sub)
            if noise:
                noise_subs.append(index)
                continue
            target = extract_rewrite_target(sub)
            if target and not is_rewrite_traceable(target, report_text):
                untraceable_subs.append(index)
                continue
            if not has_rewrite_hint(sub) and not has_missing_hint(sub):
                weak_subs.append(index)

        invalid = sorted(set(noise_subs) | set(untraceable_subs))
        labels: List[str] = []
        if noise_subs:
            labels.append(f"第 {'、'.join(map(str, noise_subs))} 处疑似抽取串行失真")
        if untraceable_subs:
            labels.append(f"第 {'、'.join(map(str, untraceable_subs))} 处改写建议在原文中无依据")
        if weak_subs:
            labels.append(f"第 {'、'.join(map(str, weak_subs))} 处未给出改写建议或缺失要素")
        detail = {
            "subIssues": total,
            "noiseSubs": noise_subs,
            "untraceableSubs": untraceable_subs,
            "weakSubs": weak_subs,
        }

        # 全部子项都不成立，且其中存在「抽取失真 / 改写无依据」的硬证据 → 整条撤销
        if invalid and len(invalid) + len(weak_subs) == total:
            return None, _slim_action(
                item,
                "reject",
                RULE_EXTRACTION_NOISE,
                f"共 {total} 处均不成立：{'；'.join(labels)}，建议核对页图后再判定",
                detail,
            )

        # 仅因「没说依据」而不成立 → 沿用转人工，不直接撤销
        if not invalid and len(weak_subs) == total:
            patched = dict(item)
            patched["match"] = "待确认"
            patched["summary"] = (
                f"{summary}（共 {total} 处均未给出改写建议或缺失要素说明，依据不足，转人工确认）"
            )
            return patched, _slim_action(
                patched,
                "downgrade",
                RULE_SEMANTIC_WEAK,
                f"{total} 处语义类问题均未给出可核对的改写建议或缺失要素，依据不足",
                detail,
            )

        # 部分子项不成立 → 保留结论，但标注哪几处依据不足
        if labels:
            rule = (
                RULE_EXTRACTION_NOISE
                if noise_subs
                else RULE_REWRITE_UNTRACEABLE
                if untraceable_subs
                else RULE_SEMANTIC_WEAK
            )
            patched = dict(item)
            patched["summary"] = f"{summary}（复核提示：{'；'.join(labels)}，建议人工确认）"
            return patched, _slim_action(
                patched,
                "keep",
                rule,
                "；".join(labels),
                detail,
            )

    return item, {}


def _iter_items(payload: Dict[str, Any]) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """定位审核结果 JSON 中的条目列表（兼容各节点的多种结构）"""
    located: List[Tuple[str, List[Dict[str, Any]]]] = []
    for key in ("non_compliant_items", "details", "comparisons"):
        raw = payload.get(key)
        if isinstance(raw, list):
            located.append((key, [item for item in raw if isinstance(item, dict)]))
    return located


def _recompute_status(payload: Dict[str, Any]) -> Dict[str, Any]:
    """条目被剔除/降级后重算外壳状态，避免出现「不通过但 0 条」的矛盾结论

    兼容新结构 details（对外允许 通过/不通过/待确认）与历史结构 non_compliant_items；
    「无法判定/未完成」等流程性状态保持原样。
    """
    new_style = False
    items = payload.get("non_compliant_items")
    if not isinstance(items, list):
        items = payload.get("details")
        new_style = isinstance(items, list)
    if not isinstance(items, list):
        return payload
    current = str(payload.get("status", "") or "").strip()
    if current in ("无法判定", "未完成", "审核未完成", "跳过", "待确认"):
        return payload
    dict_items = [item for item in items if isinstance(item, dict)]
    fail_items = [item for item in dict_items if item_is_fail(item)]
    pending_items = [item for item in dict_items if item_is_pending(item)]
    if fail_items:
        status = "不通过"
    elif pending_items or (dict_items and not new_style):
        # 新/旧结构均保留「有条目但未确认」的待确认语义（数据缺失无法比对）
        status = "待确认"
    else:
        status = "通过"
    result = dict(payload)
    result["status"] = status
    if "total_count" in result:
        result["total_count"] = len(dict_items)
    return result


def guard_payload(
    payload: Any,
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
    use_cluster: bool = True,
) -> Tuple[Any, List[Dict[str, Any]], Dict[str, int]]:
    """复核单个审核结果对象，返回 (修正后对象, 留痕列表, 统计)

    兼容两种形态：
    - dict 结果对象（含 non_compliant_items / details / comparisons 列表）；
    - 顶层条目数组（部分审核链路直接输出数组，无外壳字段），按 non_compliant_items 处理，
      输出保持数组形态，避免破坏下游对该字段的既有解析。
    """
    stats = {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
    actions: List[Dict[str, Any]] = []
    if isinstance(payload, list):
        dict_items = [item for item in payload if isinstance(item, dict)]
        if not dict_items:
            return payload, actions, stats
        wrapper: Dict[str, Any] = {"non_compliant_items": dict_items}
        patched_wrapper, actions, stats = guard_payload(
            wrapper, clusters, report_text, use_cluster=use_cluster
        )
        return patched_wrapper.get("non_compliant_items", []), actions, stats
    if not isinstance(payload, dict):
        return payload, actions, stats

    result = dict(payload)
    for key, items in _iter_items(payload):
        # 新结构（details[index/reviewContent/reviewValue/subStatus]）先转内部键做复核，写回时再转回
        new_style = any(
            ("reviewContent" in item) or ("subStatus" in item) for item in items
        )
        targets: List[Dict[str, Any]] = (
            [to_legacy_item(item) for item in items] if new_style else list(items)
        )
        kept: List[Dict[str, Any]] = []
        for item in targets:
            stats["total"] += 1
            # 「未发现」是按审核项全量铺行时的占位结论（subStatus=通过），无证据可复核，原样保留
            if str(item.get("type", "") or "").strip() == "未发现":
                stats["kept"] += 1
                kept.append(item)
                continue
            patched, action = guard_item(item, clusters, report_text, use_cluster=use_cluster)
            if action:
                actions.append(action)
                if action.get("action") == "reject":
                    stats["rejected"] += 1
                    continue
                if action.get("action") == "downgrade":
                    stats["downgraded"] += 1
                else:
                    stats["kept"] += 1
            else:
                stats["kept"] += 1
            if patched:
                kept.append(patched)
        if new_style:
            # 写回新结构：index 连续重排；子项结论按原契约归一
            # （比对型审核=一致/不一致，如封面审核；其余=通过/不通过）
            match_style = any(
                str(item.get("subStatus", "") or "").strip() in (MATCH_SAME, MATCH_DIFF)
                for item in items
            )
            result[key] = to_details(kept, match_style=match_style)
            continue
        # 重新编号，保持 aNo 连续
        for index, item in enumerate(kept):
            if "aNo" in item:
                item["aNo"] = index + 1
        result[key] = kept
    if actions:
        result = _recompute_status(result)
    return result, actions, stats


def guard_audit_json(
    raw: Any,
    source: str,
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
    use_cluster: bool = True,
) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """复核 JSON 字符串形式的审核结果

    解析失败时原样返回（不阻断主流程），保证下游行为与改造前一致。
    """
    stats = {"total": 0, "kept": 0, "downgraded": 0, "rejected": 0}
    if not isinstance(raw, str) or not raw.strip():
        return str(raw or ""), [], stats
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return raw, [], stats
    if not isinstance(payload, (dict, list)):
        return raw, [], stats

    patched, actions, stats = guard_payload(payload, clusters, report_text, use_cluster=use_cluster)
    # 未产生任何动作且结构未变 → 原样返回，避免无谓的重新序列化
    if not actions and patched == payload:
        return raw, [], stats
    for action in actions:
        action["source"] = source
    try:
        return json.dumps(patched, ensure_ascii=False), actions, stats
    except (TypeError, ValueError):
        return raw, [], stats


# 受审字段 → 原文标签别名（用于「字段存在性三态」的原文行定位）
FIELD_LABELS: Dict[str, Tuple[str, ...]] = {
    "reportNo": ("报告编号",),
    "entrustNo": ("委托编号", "委托单编号"),
    "taskNo": ("任务编号",),
    "sampleNo": ("样品编号",),
    "recordNo": ("原始记录编号", "记录编号"),
    "engName": ("工程名称",),
    "entrustUnit": ("委托单位",),
    "testUnit": ("检测单位",),
    "sampleName": ("样品名称",),
    "testCategory": ("检测类别",),
    "item": ("检测项目", "检测参数"),
    "paramName": ("检测参数", "检测项目"),
    "testDate": ("试验日期", "试验时间"),
    "issueDate": ("签发日期", "报告日期"),
    "receiveDate": ("收样日期",),
    "entrustDate": ("委托日期",),
    "formDate": ("成型日期", "制样日期"),
    "recordDate": ("记录日期",),
    "detectionDate": ("检测日期", "检验日期", "检测时间"),
    "detectionStartDate": ("检测开始日期", "检测起始日期"),
    "detectionEndDate": ("检测结束日期", "检测终止日期"),
    "ageDate": ("龄期",),
    "sampleLevel": ("样品等级", "强度等级"),
    "archivesName": ("档案名称", "工程档案"),
}


def _cjk_label(key: str) -> str:
    """中文字段名直接作为定位标签，英文键查映射表"""
    text = str(key or "").strip()
    if not text:
        return ""
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return text
    labels = FIELD_LABELS.get(text)
    return labels[0] if labels else ""


def compute_field_states(value_map: Any, text: str) -> Dict[str, str]:
    """为抽取结果中的**全部字段**计算存在性三态（fieldState）

    判定顺序：
    1. 取值为占位符（``/`` ``\\`` ``／`` ``＼`` ``—`` ``无``）→ ``placeholder``（不判定）；
    2. 有实际取值 → ``value``（按业务规则判定）；列表/字典按空/非空区分 ``absent``/``value``；
    3. 取值为空 → 用原文行定位：标签不存在 → ``absent``（不判定）；
       标签存在且行内值为占位符 → ``placeholder``；标签存在且行内有值（抽取漏抽）
       → ``value``（栏位并非空白，不得误判不通过）；标签存在且行内为空 → ``blank``
       （存在但空白，判不通过）。

    说明：空串绝不当占位符；原文定位失败按 ``absent`` 处理（不可判定不判不通过）。
    """
    states: Dict[str, str] = {}
    if not isinstance(value_map, dict):
        return states
    for key, value in value_map.items():
        if not isinstance(key, str) or key == "fieldState":
            continue
        if isinstance(value, (list, dict)):
            states[key] = STATE_VALUE if value else STATE_ABSENT
            continue
        raw = "" if value is None or isinstance(value, bool) else str(value).strip()
        if raw:
            states[key] = STATE_PLACEHOLDER if is_placeholder_value(raw) else STATE_VALUE
            continue
        label = _cjk_label(key)
        found = False
        row_value = ""
        if label:
            found, row_value = find_field_row_state(str(text or ""), label, [])
        if not found:
            states[key] = STATE_ABSENT
        elif not row_value:
            states[key] = STATE_BLANK
        elif is_placeholder_value(row_value):
            states[key] = STATE_PLACEHOLDER
        else:
            states[key] = STATE_VALUE
    return states


def merge_field_states(states: Dict[str, str], declared: Any) -> Dict[str, str]:
    """合并「原文定位算出的状态」与「模型声明的状态」

    模型声明仅在取值自洽时采信：非空取值的字段一律以取值为准，
    其余以模型声明优先，声明缺失时沿用原文定位结论。
    """
    result: Dict[str, str] = dict(states)
    if not isinstance(declared, dict):
        return result
    for key, raw_state in declared.items():
        if not isinstance(key, str):
            continue
        state = normalize_field_state(raw_state)
        if not state:
            continue
        current = result.get(key, "")
        if current in (STATE_VALUE, STATE_PLACEHOLDER):
            continue
        result[key] = state
    return result


# ---------------------------------------------------------------------------
# 缺失类幻觉拦截：栏位在原文中不存在（absent）却被判「存在但空白/字段缺失」
# ---------------------------------------------------------------------------

# 条目摘要中出现这些短语时，视为「字段存在但空白」类结论（与审核提示词口径一致）
_MISSING_CLAIM_SUMMARY_WORDS: Tuple[str, ...] = ("存在但空白", "空白未填写", "字段缺失")


def is_missing_claim(item: Dict[str, Any]) -> bool:
    """条目是否为「字段缺失 / 存在但空白未填写」类结论

    仅认两类证据：类型恰为「字段缺失」，或摘要含「存在但空白 / 空白未填写 / 字段缺失」。
    刻意收紧：页码异常、章节缺失、格式异常等其他类型不纳入，避免误拦截。
    """
    if not isinstance(item, dict):
        return False
    type_name = str(item.get("type", "") or item.get("reviewValue", "") or "").strip()
    if type_name == "字段缺失":
        return True
    summary = str(item.get("summary", "") or "")
    return any(word in summary for word in _MISSING_CLAIM_SUMMARY_WORDS)


def missing_claim_candidates(field: str) -> List[str]:
    """从条目的字段描述中提取候选定位标签

    - 按顿号/逗号/分号/斜杠拆分组合字段（如「检测人、记录人签名」）；
    - 剥离括号备注并同时保留整体与括号内词（如「环境条件（温湿度）」→ 环境条件、温湿度）；
    - 过滤单字标签（几乎必然误命中正文），保持顺序去重。
    """
    candidates: List[str] = []
    for part in re.split(r"[、,，;；/／]", str(field or "")):
        name = part.strip()
        if not name:
            continue
        candidates.append(name)
        base = re.sub(r"[（(][^（）()]*[)）]", "", name).strip()
        if base and base != name:
            candidates.append(base)
        for match in re.finditer(r"[（(]([^（）()]*)[)）]", name):
            inner = match.group(1).strip()
            if inner:
                candidates.append(inner)
    seen: set = set()
    result: List[str] = []
    for name in candidates:
        if len(name) < 2 or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def drop_absent_blank_items(
    items: List[Dict[str, Any]], text: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """剔除「字段缺失/空白」类但原文根本没有该栏位的条目（absent → 不判定、不输出）

    审核模型把「文档中没有该栏位」误报为「字段存在但空白未填写」是缺失类结论
    最主要的假阳性来源。统一口径：栏位标签在原文中找不到 → absent → 不判定。
    仅拦截缺失类条目；栏位标签任一候选命中原文（无论值空否）→ 保留；
    无法提取候选标签或原文为空时不做拦截，原样保留。

    返回 ``(保留条目, 剔除条目)``，两者均保持原相对顺序。
    """
    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    content = str(text or "")
    for item in items:
        if not isinstance(item, dict) or not content.strip() or not is_missing_claim(item):
            kept.append(item)
            continue
        field = str(item.get("field", "") or item.get("reviewContent", "") or "")
        candidates = missing_claim_candidates(field)
        if not candidates:
            kept.append(item)
            continue
        found = any(find_field_row_state(content, name, [])[0] for name in candidates)
        if found:
            kept.append(item)
        else:
            dropped.append(item)
    return kept, dropped
