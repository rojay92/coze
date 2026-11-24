"""分片预筛工具（两阶段扫描的第一阶段）

第一阶段目标：用零成本的确定性规则先筛出一部分「明显可疑」的分片直接进入精审，
并为剩余分片提供低信息量判定（目录/点线/纯数字页无需精审），
只有既无规则信号、信息量又足够的分片才交给轻量模型做可疑度打分。

这样可以把「强模型精审」的分片量压到原来的 20%~40%，同时不降低覆盖面。
"""
import difflib
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# 目录点线行（如「1.2 检测项目 ......... 12」）
_TOC_DOT = re.compile(r"[.·‥…]{4,}\s*\d+\s*$", re.MULTILINE)
# 冒号结尾但没有取值（如「样品编号：」），需逐行匹配（MULTILINE）
_EMPTY_VALUE = re.compile(r"[:：][ \t]*$", re.MULTILINE)
# 占位符/待补充
_PLACEHOLDER = re.compile(r"(TO\s*DO|X{2,}|待\s*填|待\s*定|待\s*补|N\s*/?\s*A\b|此处填写)")
# 连续下划线/全角下划线留白
_UNDERLINE_BLANK = re.compile(r"[_＿]{4,}")
# 编号结构（第 N 部分/条/项/章/节）
_NUMBERED = re.compile(r"第\s*(\d{1,3})\s*(部分|条|项|章|节)")
# 判定一个分片是否「有可审内容」的最小字符数（环境变量 PRESCREEN_MIN_MEANINGFUL_CHARS 可覆盖）
MIN_MEANINGFUL_CHARS = max(1, int(os.environ.get("PRESCREEN_MIN_MEANINGFUL_CHARS", "80")))
# 重复行判定阈值
MIN_DUPLICATE_LINES = 3
MIN_DUPLICATE_LINE_LEN = 12
# 编号重复/跳号触发阈值
MIN_NUMBER_ANOMALY = 2
# 有效信息占比阈值（环境变量 PRESCREEN_MIN_INFO_DENSITY 可覆盖）
MIN_INFO_DENSITY = min(1.0, max(0.0, float(os.environ.get("PRESCREEN_MIN_INFO_DENSITY", "0.35"))))

# ---- 重复判定阈值（可通过 assets/rules/dup_check_cfg.json 覆盖）----
# 注意：不能放 config/ —— 平台会把 config/*.json 全部当作大模型配置校验（要求 config/sp/up）
DUP_CONFIG_RELPATH = os.path.join("assets", "rules", "dup_check_cfg.json")
DUP_DEFAULTS: Dict[str, Any] = {
    "min_len": 25,               # 参与判重的最短行
    "min_group": 2,              # 成组判重的最少行数
    "max_groups": 3,             # 单条结论最多列出的组数
    "cross_page_only": True,     # 只把「跨页重复」判为复制粘贴（同页重复多为抽取伪影）
    "fixed_line_min_pages": 3,   # 一行在多少个不同页的页首页尾出现即视为固定行
    "fixed_line_edge_lines": 3,  # 页首页尾参与判定的行数
    "similar_ratio": 0.95,       # 近似重复提示阈值（仅提示，不构成结论）
    "similar_max_pairs": 20,     # 近似重复最多提示的对数
    # 表格表头（列名行）识别：跨页续表的重复表头属正常排版，不得判为「记录重复」
    "header_min_segments": 3,        # 表头至少切出的列名段数
    "header_segment_max_len": 6,     # 单个列名段的字数上限（超过视为正文短语）
    "header_min_word_hits": 2,       # 至少命中的通用列名词数
    "header_col_whitelist": [
        "序号", "编号", "项目", "检测项目", "检验项目", "检查项目", "测试项目",
        "检测参数", "检验参数", "参数", "单位", "量纲",
        "技术指标", "技术要求", "指标要求", "标准要求", "规范要求", "限值", "标准值", "规定值",
        "检测结果", "检验结果", "实测值", "实测", "结果", "平均值", "代表值",
        "单项评定", "单项判定", "评定", "判定", "结论", "合格判定",
        "备注", "说明", "样品编号", "样品名称", "检测方法", "检验方法", "依据",
        "仪器设备", "仪器编号", "设备名称", "部位", "测点", "测区", "构件编号",
    ],
}


def _as_int(raw: Any, default: int, low: int, high: int) -> int:
    """读取整数配置，非法值回退默认值并裁剪到区间内"""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default
    return min(high, max(low, raw))


def _as_bool(raw: Any, default: bool) -> bool:
    """读取布尔配置，非法值回退默认值"""
    return raw if isinstance(raw, bool) else default


def _as_float(raw: Any, default: float, low: float, high: float) -> float:
    """读取浮点配置，非法值回退默认值并裁剪到区间内"""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    return min(high, max(low, float(raw)))


def _as_str_list(raw: Any, default: List[str], cap: int = 200) -> List[str]:
    """读取字符串列表配置：非法结构回退默认值，元素去空白/去重/截断，全空也回退默认值"""
    if not isinstance(raw, list):
        return list(default)
    items: List[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            continue
        text: str = entry.strip()
        if text and text not in items:
            items.append(text)
        if len(items) >= cap:
            break
    return items or list(default)


def _dup_config_path(path: str = "") -> str:
    """解析判重配置文件路径：显式路径 > 工作目录下的默认相对路径"""
    if path:
        return path
    base = os.getenv("COZE_WORKSPACE_PATH", "")
    if not base:
        return ""
    return os.path.join(base, DUP_CONFIG_RELPATH)


def load_dup_config(path: str = "") -> Dict[str, Any]:
    """读取判重阈值配置（文件缺失/JSON 非法/字段非法时回退默认值，不阻断审核）"""
    config: Dict[str, Any] = dict(DUP_DEFAULTS)
    target = _dup_config_path(path)
    if not target or not os.path.exists(target):
        return config
    try:
        with open(target, "r", encoding="utf-8") as fd:
            raw: Any = json.load(fd)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("判重配置读取失败(%s)，改用默认阈值: %s", target, exc)
        return config
    if not isinstance(raw, dict):
        logger.warning("判重配置结构非法(%s)，改用默认阈值", target)
        return config
    config["min_len"] = _as_int(raw.get("min_len"), DUP_DEFAULTS["min_len"], 4, 200)
    config["min_group"] = _as_int(raw.get("min_group"), DUP_DEFAULTS["min_group"], 2, 50)
    config["max_groups"] = _as_int(raw.get("max_groups"), DUP_DEFAULTS["max_groups"], 1, 10)
    config["cross_page_only"] = _as_bool(raw.get("cross_page_only"), DUP_DEFAULTS["cross_page_only"])
    config["fixed_line_min_pages"] = _as_int(
        raw.get("fixed_line_min_pages"), DUP_DEFAULTS["fixed_line_min_pages"], 2, 20
    )
    config["fixed_line_edge_lines"] = _as_int(
        raw.get("fixed_line_edge_lines"), DUP_DEFAULTS["fixed_line_edge_lines"], 1, 10
    )
    config["similar_ratio"] = _as_float(raw.get("similar_ratio"), DUP_DEFAULTS["similar_ratio"], 0.8, 1.0)
    config["similar_max_pairs"] = _as_int(
        raw.get("similar_max_pairs"), DUP_DEFAULTS["similar_max_pairs"], 0, 200
    )
    # 表头（列名行）识别参数：缺失/非法时回退默认词表与阈值
    config["header_min_segments"] = _as_int(
        raw.get("header_min_segments"), DUP_DEFAULTS["header_min_segments"], 2, 12
    )
    config["header_segment_max_len"] = _as_int(
        raw.get("header_segment_max_len"), DUP_DEFAULTS["header_segment_max_len"], 2, 20
    )
    config["header_min_word_hits"] = _as_int(
        raw.get("header_min_word_hits"), DUP_DEFAULTS["header_min_word_hits"], 1, 6
    )
    config["header_col_whitelist"] = _as_str_list(
        raw.get("header_col_whitelist"), list(DUP_DEFAULTS["header_col_whitelist"])
    )
    return config


def page_at_offset(page_spans: List[Dict[str, Any]], offset: int) -> int:
    """把分片内字符偏移反查为真实页码；无映射返回 0"""
    for span in page_spans:
        start = span.get("start")
        end = span.get("end")
        page = span.get("page")
        if not isinstance(start, int) or not isinstance(end, int) or not isinstance(page, int):
            continue
        if start <= offset < end:
            return page
    return 0


def iter_lines_with_page(
    text: str, page_spans: List[Dict[str, Any]]
) -> List[Tuple[int, str, int]]:
    """逐行返回 (行首偏移, 行文本, 页码)；页码在无映射时为 0

    偏移按 splitlines(keepends=True) 累计真实长度计算，保证跨页拼接（页间无换行）时也能反查到正确页码。
    """
    result: List[Tuple[int, str, int]] = []
    offset: int = 0
    for raw_line in (text or "").splitlines(keepends=True):
        stripped: str = raw_line.strip()
        line_offset: int = offset + (len(raw_line) - len(raw_line.lstrip()))
        result.append((line_offset, stripped, page_at_offset(page_spans, line_offset)))
        offset += len(raw_line)
    return result


# 行内句读：带句读的多为正文语句，不带句读的多为页眉/页脚（公司名、网址、报告名）
_SENTENCE_PUNCT_RE = re.compile(r"[。；;！!？?]")


def fixed_line_keys(
    text: str,
    page_spans: List[Dict[str, Any]],
    min_pages: int = 3,
    edge_lines: int = 3,
) -> Set[str]:
    """识别页眉/页脚/表头等固定行：位于多页的页首页尾、且文本跨页重复

    单靠关键词（报告编号/页码）无法覆盖「××公司 检测报告」「××普查报告（续）」这类页眉，
    因此改用「位置 + 跨页频次」判定，避免把所有每页都出现的行当成复制粘贴的正文。

    判定两条通道，满足其一即视为固定行：
    1. 在 ≥ min_pages 个不同页的页首页尾出现（整篇都会带页眉页脚的报告）；
    2. **只在**页首页尾出现、跨 ≥ 2 页且行内不带句读（公司名+网址这类页脚形态）：
       分片只含两页时页脚也只出现两次，若仍要求 3 页，就会把「相邻两页页脚」
       误判成正文重复；同时用「无句读」兜底，避免正文整段落在短页页边时被误排除。
    """
    per_page: Dict[int, List[Tuple[str, str]]] = {}
    for _offset, line, page in iter_lines_with_page(text, page_spans):
        if page <= 0 or not line:
            continue
        fingerprint: str = _normalize_fingerprint(line)
        if not fingerprint:
            continue
        per_page.setdefault(page, []).append((fingerprint, line))
    if len(per_page) < 2:
        return set()
    edge_counts: Dict[str, int] = {}
    body_pages: Dict[str, Set[int]] = {}
    bare_pages: Dict[str, bool] = {}
    for page, entries in per_page.items():
        edge_entries: List[Tuple[str, str]] = entries[:edge_lines] + entries[-edge_lines:]
        edge: Set[str] = {fingerprint for fingerprint, _line in edge_entries}
        for fingerprint, raw_line in edge_entries:
            bare_pages[fingerprint] = bare_pages.get(fingerprint, True) and not _SENTENCE_PUNCT_RE.search(raw_line)
        for fingerprint in edge:
            edge_counts[fingerprint] = edge_counts.get(fingerprint, 0) + 1
        for fingerprint in {fingerprint for fingerprint, _line in entries}:
            if fingerprint not in edge:
                body_pages.setdefault(fingerprint, set()).add(page)
    fixed: Set[str] = {fingerprint for fingerprint, count in edge_counts.items() if count >= min_pages}
    fixed |= {
        fingerprint
        for fingerprint, count in edge_counts.items()
        if count >= 2 and fingerprint not in body_pages and bare_pages.get(fingerprint, False)
    }
    return fixed


# 行首编号前缀（「第8部分第6条：」「第3条、」等），做重复指纹前先剔除，
# 否则所有带编号的条文都会被误判为同源
_LEADING_NUMBER_PREFIX = re.compile(
    r"^第\s*\d{1,3}\s*(?:部分|条|项|章|节)?\s*(?:第\s*\d{1,3}\s*(?:条|项))?\s*[:：、.．]?\s*"
)


def similar_line_groups(
    text: str,
    min_len: int = 25,
    head: int = 16,
    need: int = 6,
    min_ratio: float = 0.5,
) -> List[List[str]]:
    """模板化重复检测：剔除编号前缀后行首相同、长度足够的行成组出现，视为复制粘贴造成的重复

    报告里「第 N 部分第 M 条：××号构件回弹法检测……」这类条文，去掉编号后完全同源，
    用去数字后的行首做指纹即可低成本识别成片重复（比逐对计算相似度快得多）。
    同时要求该组占本片有效行的比例超过 min_ratio，避免把「同类条文的正常表述」
    误判为大面积复制粘贴。
    """
    groups: Dict[str, List[str]] = {}
    meaningful_lines: int = 0
    for line in (text or "").splitlines():
        stripped: str = line.strip()
        if len(stripped) < min_len:
            continue
        body: str = _LEADING_NUMBER_PREFIX.sub("", stripped)
        fingerprint: str = re.sub(r"[\s，。；：、（）()《》【】\-_/]+", "", body)
        fingerprint = re.sub(r"\d+", "", fingerprint)[:head]
        if len(fingerprint) < head // 2:
            continue
        meaningful_lines += 1
        groups.setdefault(fingerprint, []).append(stripped)
    if meaningful_lines <= 0:
        return []
    threshold: int = max(need, int(meaningful_lines * min_ratio))
    return [lines for lines in groups.values() if len(lines) >= threshold]


def _normalize_fingerprint(text: str) -> str:
    """指纹归一化：去掉空白与中英文标点，保留数字（数字是区分「模板」与「数据」的关键）"""
    return re.sub(r"[\s，。；：、（）()《》【】\[\]\-—~_/|｜·:：\"'“”‘’]+", "", text or "")


def _template_fingerprint(line: str, head: int = 16) -> str:
    """模板级指纹：剔除行首编号、去标点、删数字后取前 head 字（只代表「模板相同」）"""
    body: str = _LEADING_NUMBER_PREFIX.sub("", line.strip())
    fingerprint: str = re.sub(r"\d+", "", _normalize_fingerprint(body))[:head]
    return fingerprint if len(fingerprint) >= max(4, head // 2) else ""


def _data_fingerprint(line: str, head: int = 64) -> str:
    """数据级指纹：剔除行首编号、去标点、**保留数字**后取前 head 字（代表「数据相同」）"""
    body: str = _LEADING_NUMBER_PREFIX.sub("", line.strip())
    fingerprint: str = _normalize_fingerprint(body)[:head]
    return fingerprint if len(fingerprint) >= 8 else ""


_FIXED_LINE_RE = re.compile(
    r"(报告编号|报告名称|检测报告编号|第\s*\d{1,4}\s*[-—~至]\s*\d{1,4}\s*页|共\s*\d{1,4}\s*页|页码)"
)


def _is_fixed_line(line: str) -> bool:
    """页眉/页脚/表头/项目抬头行：每页固定出现，不参与「内容重复」判定"""
    return bool(_FIXED_LINE_RE.search(line or ""))


# 表头列名分隔符：空白/全角空格/制表符/竖线/斜杠/顿号等（PDF 抽取与表格列名的常见形态）
_HEADER_SPLIT_RE = re.compile(r"[\s\u3000|｜/／\\、,，;；]+")


def _has_digit(text: str) -> bool:
    """行内是否含数字：数据行的必要特征（表头列名行、纯文字说明行没有数字）"""
    return bool(re.search(r"\d", text or ""))


def _header_words(cfg: Dict[str, Any]) -> List[str]:
    """取表头通用列名词表，按长度降序（整行组合切分时优先匹配长词）"""
    raw: Any = cfg.get("header_col_whitelist", DUP_DEFAULTS["header_col_whitelist"])
    words: List[str] = _as_str_list(raw, list(DUP_DEFAULTS["header_col_whitelist"]))
    return sorted(words, key=len, reverse=True)


def _header_by_segments(text: str, cfg: Dict[str, Any]) -> bool:
    """列名分段判定：切出的段数够多、每段够短、且命中通用列名词数达到阈值"""
    segments: List[str] = [seg for seg in _HEADER_SPLIT_RE.split(text) if seg]
    min_segments: int = int(
        cfg.get("header_min_segments", DUP_DEFAULTS["header_min_segments"]) or 3
    )
    if len(segments) < min_segments:
        return False
    max_len: int = int(
        cfg.get("header_segment_max_len", DUP_DEFAULTS["header_segment_max_len"]) or 6
    )
    if any(len(seg) > max_len for seg in segments):
        return False
    words: Set[str] = set(_header_words(cfg))
    hits: int = sum(1 for seg in segments if seg in words)
    min_hits: int = int(cfg.get("header_min_word_hits", DUP_DEFAULTS["header_min_word_hits"]) or 2)
    return hits >= min_hits


def _header_by_composition(text: str, cfg: Dict[str, Any]) -> bool:
    """整行组合判定：PDF 把列名挤成一行（无分隔符）时，整行能否被列名词完整切分"""
    rest: str = _normalize_fingerprint(text)
    if not rest or len(rest) > 80:
        return False
    words: List[str] = _header_words(cfg)
    size: int = len(rest)
    # best[i]：前缀 rest[:i] 能被列名词完整切分时用掉的词数，-1 表示切不动
    best: List[int] = [-1] * (size + 1)
    best[0] = 0
    for index in range(size):
        if best[index] < 0:
            continue
        for word in words:
            end: int = index + len(word)
            if end <= size and rest.startswith(word, index) and best[end] < best[index] + 1:
                best[end] = best[index] + 1
    min_hits: int = int(cfg.get("header_min_word_hits", DUP_DEFAULTS["header_min_word_hits"]) or 2)
    return best[size] >= min_hits


def _is_header_line(line: str, config: Optional[Dict[str, Any]] = None) -> bool:
    """表格表头（列名行）判定

    「检测项目 单位 技术指标 检测结果 单项评定 备注」这类列名行在跨页续表中会重复出现，
    属正常排版。判据为「无数字 + 无句读 + 列名分段/整行组合命中」，任一条不满足即不认为是表头。
    """
    text: str = (line or "").strip()
    if len(text) < 4 or _has_digit(text) or _SENTENCE_PUNCT_RE.search(text):
        return False
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)
    return _header_by_segments(text, cfg) or _header_by_composition(text, cfg)


def _group_weak_reason(group: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    """组级复核：判断该重复组能否作为「检测过程记录重复」结论

    返回空串表示证据成立；`header` 表示整组都是表头列名行（跨页续表，正常排版）；
    `no_data` 表示仅空格/标点差异且组内没有任何数据行（版式抽取伪影）。
    只在**整组**都不成立时才降级，避免正文重复被表头规则误伤。
    """
    raw_lines: Any = group.get("lines")
    lines: List[str] = [str(line) for line in raw_lines] if isinstance(raw_lines, list) else []
    if lines and all(_is_header_line(line, cfg) for line in lines):
        return "header"
    evidence: str = str(group.get("evidence", "") or "")
    if evidence != "verbatim" and not any(_has_digit(line) for line in lines):
        return "no_data"
    return ""


def data_duplicate_groups(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
    keep_weak: bool = False,
) -> List[Dict[str, Any]]:
    """数据级重复检测：只有「整行文字与数值都一致」才算真重复

    与 similar_line_groups 的区别（后者只代表「模板相同」，仅作提示）：
    1. 指纹为**整行**归一化文本（去空白/标点，保留数字），不做前缀截断，避免长条文前缀碰撞；
    2. 排除报告编号/页码/共N页等关键词固定行，以及「跨页高频 + 位于页首页尾」的页眉页脚行；
    3. 默认只认跨页重复（同页重复多为表格/版式抽取伪影），可用 cross_page_only 关闭；
    4. 返回可自证分组的证据：组内原文、逐行真实页码、是否逐字一致；
    5. 组级复核：整组都是表格表头列名行（跨页续表）或「仅空格/标点差异且无任何数据行」的组
       不产出结论（keep_weak=True 时以 weak_reason 标记一并返回，供提示使用）；
    6. 正文重复（逐字一致，或含数据行的跨页重复）不受上述复核影响。
    """
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)
    min_len: int = int(cfg.get("min_len", DUP_DEFAULTS["min_len"]) or DUP_DEFAULTS["min_len"])
    min_group: int = int(cfg.get("min_group", DUP_DEFAULTS["min_group"]) or DUP_DEFAULTS["min_group"])
    max_groups: int = int(cfg.get("max_groups", DUP_DEFAULTS["max_groups"]) or DUP_DEFAULTS["max_groups"])
    cross_page_only: bool = bool(cfg.get("cross_page_only", DUP_DEFAULTS["cross_page_only"]))
    spans: List[Dict[str, Any]] = page_spans if isinstance(page_spans, list) else []

    fixed_keys: Set[str] = fixed_line_keys(
        text,
        spans,
        int(cfg.get("fixed_line_min_pages", DUP_DEFAULTS["fixed_line_min_pages"]) or 3),
        int(cfg.get("fixed_line_edge_lines", DUP_DEFAULTS["fixed_line_edge_lines"]) or 3),
    )

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for offset, line, page in iter_lines_with_page(text, spans):
        if len(line) < min_len or _is_fixed_line(line):
            continue
        fingerprint: str = _normalize_fingerprint(line)
        if len(fingerprint) < 8 or fingerprint in fixed_keys:
            continue
        buckets.setdefault(fingerprint, []).append({"line": line, "offset": offset, "page": page})

    groups: List[Dict[str, Any]] = []
    for key, items in buckets.items():
        if len(items) < min_group:
            continue
        lines: List[str] = [str(item.get("line", "") or "") for item in items]
        pages: List[int] = [int(item.get("page", 0) or 0) for item in items]
        real_pages: List[int] = sorted({page for page in pages if page > 0})
        same_page: bool = len(real_pages) == 1
        if cross_page_only and same_page:
            # 同页重复不判复制粘贴（多为抽取伪影），由 repeat_hints 单独提示
            continue
        verbatim: bool = len(set(lines)) == 1
        groups.append(
            {
                "key": key,
                "lines": lines,
                "pages": pages,
                "real_pages": real_pages,
                "count": len(lines),
                "same_page": same_page,
                "evidence": "verbatim" if verbatim else "data",
            }
        )
    groups.sort(key=lambda group: int(group.get("count", 0)), reverse=True)
    strong: List[Dict[str, Any]] = []
    weak: List[Dict[str, Any]] = []
    for group in groups:
        reason: str = _group_weak_reason(group, cfg)
        if reason:
            group["weak_reason"] = reason
            weak.append(group)
            continue
        strong.append(group)
    if keep_weak:
        return strong[:max_groups] + weak[:max_groups]
    return strong[:max_groups]


def weak_duplicate_groups(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """弱重复组（仅提示，不产出结论）：跨页续表表头、无数据行的空格/标点差异组"""
    groups: List[Dict[str, Any]] = data_duplicate_groups(text, page_spans, config, keep_weak=True)
    return [group for group in groups if str(group.get("weak_reason", "") or "")]


def same_page_repeat_groups(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """同页内重复（不产出结论，仅提示：多为表格/版式抽取伪影）"""
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)
    cfg["cross_page_only"] = False
    groups = data_duplicate_groups(text, page_spans, cfg)
    return [group for group in groups if bool(group.get("same_page"))]


def near_duplicate_pairs(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, float]]:
    """近似重复（相似度达阈值但不完全一致）：仅作提示，不构成「不通过」结论

    用于 OCR/空格差异导致的「几乎相同」条文，避免规则直接判重造成误报；
    限定在同长度桶内比较，最多返回 similar_max_pairs 对。
    """
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)
    min_len: int = int(cfg.get("min_len", DUP_DEFAULTS["min_len"]) or DUP_DEFAULTS["min_len"])
    ratio_threshold: float = float(cfg.get("similar_ratio", DUP_DEFAULTS["similar_ratio"]) or 0.95)
    max_pairs: int = int(cfg.get("similar_max_pairs", DUP_DEFAULTS["similar_max_pairs"]) or 0)
    if max_pairs <= 0:
        return []

    buckets: Dict[Tuple[int, str], List[str]] = {}
    for _offset, line, _page in iter_lines_with_page(text, page_spans if isinstance(page_spans, list) else []):
        if len(line) < min_len or _is_fixed_line(line):
            continue
        fingerprint: str = _normalize_fingerprint(line)
        if len(fingerprint) < min_len:
            continue
        buckets.setdefault((len(fingerprint), fingerprint[:12]), []).append(line)

    pairs: List[Tuple[str, str, float]] = []
    for _bucket_key, lines in buckets.items():
        if len(lines) < 2 or len(lines) > 20:
            continue
        for index in range(len(lines)):
            for other in range(index + 1, len(lines)):
                if lines[index] == lines[other]:
                    continue
                ratio: float = difflib.SequenceMatcher(None, lines[index], lines[other]).ratio()
                if ratio >= ratio_threshold:
                    pairs.append((lines[index], lines[other], round(ratio, 3)))
                    if len(pairs) >= max_pairs:
                        return pairs
    return pairs



def template_only_groups(text: str, min_len: int = 25, need: int = 6, min_ratio: float = 0.5) -> List[List[str]]:
    """模板级重复（仅作提示，不产出问题结论）：保留数字后仍不同的同模板记录行不在此列"""
    groups: List[List[str]] = []
    for lines in similar_line_groups(text, min_len=min_len, need=need, min_ratio=min_ratio):
        keys = {_data_fingerprint(line) for line in lines}
        if len(keys) <= 1:
            continue
        groups.append(lines)
    return groups


def rule_signals(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """返回该分片命中的「强信号」（命中即直接精审，不再走轻量模型预筛）

    强信号要求低误报：数据级重复（整行文字与数值一致）、完全重复行、空值待填、
    下划线留白、占位符。页眉页脚/表头等固定行不参与统计。
    「模板化重复」「同页重复」「近似重复」只作提示（hint_signals），不单独触发精审。
    """
    signals: List[str] = []
    if not text:
        return signals

    spans: List[Dict[str, Any]] = page_spans if isinstance(page_spans, list) else []
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)
    fixed_keys: Set[str] = fixed_line_keys(
        text,
        spans,
        int(cfg.get("fixed_line_min_pages", DUP_DEFAULTS["fixed_line_min_pages"]) or 3),
        int(cfg.get("fixed_line_edge_lines", DUP_DEFAULTS["fixed_line_edge_lines"]) or 3),
    )

    # 1) 完全重复行：同一段落在分片内多次出现（排除页眉页脚等固定行）
    counter: Dict[str, int] = {}
    for _offset, line, _page in iter_lines_with_page(text, spans):
        if len(line) < MIN_DUPLICATE_LINE_LEN or _is_fixed_line(line):
            continue
        fingerprint: str = _normalize_fingerprint(line)
        if not fingerprint or fingerprint in fixed_keys:
            continue
        counter[fingerprint] = counter.get(fingerprint, 0) + 1
    duplicated: int = sum(1 for count in counter.values() if count >= MIN_DUPLICATE_LINES)
    if duplicated:
        signals.append(f"重复行{duplicated}处")

    # 2) 数据级重复（整行文字与数值一致，默认要求跨页）
    dup_groups: List[Dict[str, Any]] = data_duplicate_groups(text, spans, cfg)
    if dup_groups:
        signals.append(f"数据重复{len(dup_groups)}组")

    # 3) 空值待填 / 占位符 / 下划线留白
    if _EMPTY_VALUE.search(text) or _UNDERLINE_BLANK.search(text):
        signals.append("存在空值待填")
    if _PLACEHOLDER.search(text):
        signals.append("存在占位符")

    return signals


def hint_signals(
    text: str,
    page_spans: Optional[List[Dict[str, Any]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """返回弱信号（模板化重复/同页重复/近似重复/编号重复跳号），仅作精审提示线索"""
    hints: List[str] = []
    if not text:
        return hints

    spans: List[Dict[str, Any]] = page_spans if isinstance(page_spans, list) else []
    cfg: Dict[str, Any] = dict(DUP_DEFAULTS)
    if isinstance(config, dict):
        cfg.update(config)

    # 模板化重复（同模板、不同数据）：只作提示，不构成「内容重复」结论
    template_groups: List[List[str]] = template_only_groups(text)
    if template_groups:
        hints.append(f"模板化记录行{len(template_groups)}组（正常结构，仅提示）")

    # 同页重复：多为表格/版式抽取伪影，只作提示
    same_page_groups: List[Dict[str, Any]] = same_page_repeat_groups(text, spans, cfg)
    if same_page_groups:
        hints.append(f"同页重复{len(same_page_groups)}组（多为抽取伪影，仅提示）")

    # 跨页续表表头 / 无数据行的空格标点差异：属版式重复，只作提示，不产出「记录重复」结论
    weak_groups: List[Dict[str, Any]] = weak_duplicate_groups(text, spans, cfg)
    if weak_groups:
        header_like: int = sum(
            1 for group in weak_groups if str(group.get("weak_reason", "") or "") == "header"
        )
        if header_like:
            hints.append(f"跨页续表表头{header_like}组（正常排版，仅提示）")
        if len(weak_groups) > header_like:
            hints.append(f"疑似版式重复{len(weak_groups) - header_like}组（无数据行，仅提示）")

    # 近似重复：文字高度相似但不完全一致，需模型确认
    pairs: List[Tuple[str, str, float]] = near_duplicate_pairs(text, spans, cfg)
    if pairs:
        hints.append(f"近似重复{len(pairs)}对（仅提示）")

    numbers: List[int] = [int(match.group(1)) for match in _NUMBERED.finditer(text)]
    if not numbers:
        return hints
    seen: set = set()
    repeated: int = 0
    jumped: int = 0
    for index, value in enumerate(numbers):
        if value in seen:
            repeated += 1
        seen.add(value)
        if index > 0 and value - numbers[index - 1] > 1:
            jumped += 1
    if repeated >= MIN_NUMBER_ANOMALY:
        hints.append(f"编号重复{repeated}处")
    if jumped >= MIN_NUMBER_ANOMALY:
        hints.append(f"编号跳号{jumped}处")
    return hints



def info_density(text: str) -> float:
    """有效信息占比：字母/数字/汉字占非空白字符的比例"""
    chars: List[str] = [char for char in text if not char.isspace()]
    if not chars:
        return 0.0
    meaningful: int = 0
    for char in chars:
        if char.isalnum() or "\u4e00" <= char <= "\u9fff":
            meaningful += 1
    return meaningful / len(chars)


def is_low_value(text: str) -> bool:
    """判断分片是否为低信息量内容（目录、点线、纯符号页），这类分片无需精审"""
    stripped: str = (text or "").strip()
    if len(stripped) < MIN_MEANINGFUL_CHARS:
        return True
    lines: List[str] = [line.strip() for line in stripped.splitlines() if line.strip()]
    if not lines:
        return True
    toc_lines: int = sum(1 for line in lines if _TOC_DOT.search(line))
    if toc_lines >= max(3, len(lines) // 2):
        return True
    return info_density(stripped) < MIN_INFO_DENSITY


def prescreen_hints(signals: List[str], risk: int, reason: str) -> str:
    """把规则信号与轻量模型结论拼成给精审模型的可选提示（仅作参考，不改变判定口径）"""
    parts: List[str] = []
    if signals:
        parts.append("规则信号：" + "、".join(signals))
    if risk > 0 and reason:
        parts.append(f"预筛风险{risk}：{reason}")
    return "；".join(parts)
