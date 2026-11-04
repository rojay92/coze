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
from typing import Any, Dict, List, Tuple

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

# 不适用占位符：签字表/信息表中 "/" "-" "无" "N/A" 等表示该栏不适用，
# 后续签名留空属正常业务约定，不能判为「字段缺失」。
_NA_TOKENS: set = {
    "", "/", "\\", "-", "—", "–", "－", "无", "空", "略",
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


def has_empty_diff(summary: str) -> bool:
    """空 diff 熔断：错误值与正确值归一化后完全相同，说明差异不存在

    只做「两侧字符串完全相同」这一高置信判定，避免误伤真正的缺陷结论。
    """
    wrong, right = evidence_pair(summary)
    if not wrong or not right:
        return False
    left = norm_text(wrong)
    right_norm = norm_text(right)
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
    """判断单个取值是否为「不适用」占位符（/、-、无、N/A 等）"""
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


def guard_item(
    item: Dict[str, Any],
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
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
        for row_name in rows:
            row_value = find_field_row_value(report_text, row_name, page_refs(summary))
            if row_value and is_na_row(row_value):
                return {}, _slim_action(
                    item,
                    "reject",
                    RULE_NA_PLACEHOLDER,
                    f"「{row_name}」该行取值为不适用占位符（{row_value}），"
                    "本栏不适用、无需填写与签名，字段缺失不成立",
                    {"row_value": row_value},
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

    # ---- R7：语义类结论必须逐处给出「改写建议」或「缺失要素」 ----
    if item_type in SEMANTIC_TYPES:
        subs, weak = audit_sub_issues(summary)
        if subs and weak:
            if len(weak) == len(subs):
                patched = dict(item)
                patched["match"] = "待确认"
                patched["summary"] = (
                    f"{summary}（共 {len(subs)} 处均未给出改写建议或缺失要素说明，依据不足，转人工确认）"
                )
                return patched, _slim_action(
                    patched,
                    "downgrade",
                    RULE_SEMANTIC_WEAK,
                    f"{len(subs)} 处语义类问题均未给出可核对的改写建议或缺失要素，依据不足",
                    {"subIssues": len(subs), "weakSubs": weak},
                )
            weak_text = "、".join(str(index) for index in weak)
            patched = dict(item)
            patched["summary"] = (
                f"{summary}（复核提示：第 {weak_text} 处未给出改写建议或缺失要素说明，"
                "依据不足，建议人工确认）"
            )
            return patched, _slim_action(
                patched,
                "keep",
                RULE_SEMANTIC_WEAK,
                f"第 {weak_text} 处语义类问题无改写建议/缺失要素，已标注待人工确认",
                {"subIssues": len(subs), "weakSubs": weak},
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


def guard_payload(
    payload: Any,
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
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
        patched_wrapper, actions, stats = guard_payload(wrapper, clusters, report_text)
        return patched_wrapper.get("non_compliant_items", []), actions, stats
    if not isinstance(payload, dict):
        return payload, actions, stats

    result = dict(payload)
    for key, items in _iter_items(payload):
        kept: List[Dict[str, Any]] = []
        for item in items:
            stats["total"] += 1
            patched, action = guard_item(item, clusters, report_text)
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
        # 重新编号，保持 aNo 连续
        for index, item in enumerate(kept):
            if "aNo" in item:
                item["aNo"] = index + 1
        result[key] = kept
    return result, actions, stats


def guard_audit_json(
    raw: Any,
    source: str,
    clusters: Dict[str, Dict[str, Any]],
    report_text: str = "",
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

    patched, actions, stats = guard_payload(payload, clusters, report_text)
    # 未产生任何动作且结构未变 → 原样返回，避免无谓的重新序列化
    if not actions and patched == payload:
        return raw, [], stats
    for action in actions:
        action["source"] = source
    try:
        return json.dumps(patched, ensure_ascii=False), actions, stats
    except (TypeError, ValueError):
        return raw, [], stats
