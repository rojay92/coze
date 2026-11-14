"""报告封面判定辅助：按页打分、候选页择优、模型与规则互校裁决

把原先「取报告首 3000 字、命中 ≥2 条特征即判为封面」的一次性盲判，升级为
「逐页规则打分 → 择优候选页送模 → 模型与规则冲突时二次复核」，针对两类高频误判：

1. **漏审（假阴性）**：首页是目录页 / 声明页 / 正文数据表，模型判「无封面」，
   下游 `cover_lims_fetch` / `cover_audit` 直接跳过，真实封面从未被审核；
2. **误审（假阳性）**：正文数据页同时出现「报告编号 + 工程名称」，命中 ≥2 条特征，
   模型判「有封面」，于是拿正文页字段去和 LIMS 封面比对，产出假「不一致」。

设计要点：
- 只扫描**前置若干页**（封面必在文首），逐页给出正/负向证据与分值，避免整篇入模；
- 分值只用于**择优与互校**；字段以模型抽取为主，模型漏抽时用文首「标题块」规则回填
  （`extract_head_fields`，避免「判有封面但零字段」导致封面审核空转）；
- 「判为无封面」要求**正面证据**（能指出首页是哪类页：目录/声明/正文/签表），
  否则记为不确定，由调用方按「有封面」保守处理，宁可多审不漏审。
"""
import re
from typing import Any, Dict, List, Tuple

logger_name = "cover_detect"

# 页标记：PDF 逐页抽取 / 扫描件逐页 OCR 写入
PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")

# 参与打分的前置页数量上限（封面一定在文档最前，扫描更远只会引入噪声）
SCAN_PAGE_LIMIT = 6
# 单页送入模型的字符上限
PAGE_TEXT_LIMIT = 3000
# 候选页返回数量上限（首个送模，其余用于复核）
MAX_CANDIDATES = 3
# 标题行长度上限：超过视为正文句子，不算独立标题
_TITLE_LINE_MAX = 30

# 封面标题字样：要求「独占短行」，避免正文引用的「详见检测报告」被当成标题
# 允许标题前有业务修饰词（「建设工程质量检测报告」「混凝土结构实体强度检测报告」），
# 但排除「详见/参见/依据…」这类正文引用句
_TITLE_LINE_RE = re.compile(
    r"^[\s【】\[\]（）()·\-—_*]*"
    r"(?!(?:详\s*见|参\s*见|依\s*据|根\s*据|见\s*附|附\s*件)[^\n]{0,12}$)"
    r"[^\s，,。；;：:]{0,12}?"
    r"(?:"
    r"检\s*验\s*检\s*测\s*报\s*告|检\s*测\s*报\s*告(?:\s*书)?|检\s*验\s*报\s*告"
    r"|试\s*验\s*报\s*告|测\s*试\s*报\s*告"
    r"|(?i:(?:test|inspection|calibration|examination)\s+report)"
    r")"
    r"[\s】\[\]（）()·\-—_*]*$"
)
_TITLE_HINT_RE = re.compile(
    r"检验检测报告|检测报告|检验报告|试验报告|测试报告|(?i:test\s+report|inspection\s+report)"
)
_REPORT_NO_RE = re.compile(
    r"(报告|检测|检验|测试|试验)\s*(编号|编码|文号)\s*[:：]?\s*\S"
    r"|(?i:(?:report|test|inspection|entrust)\s*(?:no|number)\.?\s*[:：]\s*\S)"
)
_INSTITUTION_RE = re.compile(r"CMA|CNAS|资质认定|检验检测机构|检测机构|(?i:accredit)")
_ENTRUST_RE = re.compile(
    r"(委托|建设|施工|监理|设计|勘察)\s*单位|工程\s*名称|项目\s*名称"
    r"|(?i:client|entrust(?:ing)?\s*unit|project\s*name)"
)
_SAMPLE_RE = re.compile(
    r"样品\s*(名称|编号|来源|状态)|规格\s*型号|生产\s*厂家|试样\s*编号"
    r"|(?i:sample\s*(?:name|no|id)|specification|manufacturer)"
)
_SIGN_RE = re.compile(
    r"(签发|批准|审核|编制|主检)\s*(日期|人|人员|者)?\s*[:：]|授\s*权\s*签\s*字"
    r"|(?i:(?:issue|issued|approve|review)\w*\s*date\s*[:：])"
)
_CATEGORY_RE = re.compile(r"(检测|检验)\s*(类别|项目|依据|内容)")

# 反向证据：目录 / 声明 / 正文数据表 / 正文页码
_TOC_TITLE_RE = re.compile(r"^\s*目\s*录\s*$|^\s*目\s*次\s*$")
_TOC_LEADER_RE = re.compile(r"\.{4,}|…{3,}|·{4,}|_{4,}|\s{4,}\d{1,4}\s*$")
_DECLARATION_RE = re.compile(
    r"声\s*明|注意事项|本报告仅对|仅对本次|未经.{0,10}(批准|同意)|复制无效|本报告无.{0,6}章"
)
_DATA_ROW_RE = re.compile(r"[-+]?\d+\.\d+")
_TABLE_HEAD_RE = re.compile(r"序\s*号|实测值|标准值|允许偏差|检测结果|判定结果|结果汇总")
_BODY_FOOTER_RE = re.compile(r"第\s*([2-9]|\d{2,})\s*页\s*[，,、/]?\s*共\s*\d{1,4}\s*页")

# 规则裁决结论
VERDICT_COVER = "cover"
VERDICT_NOT_COVER = "not_cover"
VERDICT_UNCERTAIN = "uncertain"

# 规则证据「强烈指向封面」的分值线：模型判无封面但规则达到该分值时按有封面保守处理
# 与 rule_verdict 的 cover 条件保持一致（score>=5 且 ≥3 条正向证据），
# 避免「规则已判 cover（5 分）却被阈值 6 卡住」导致真实封面被漏掉。
STRONG_COVER_SCORE = 5

# 文首标题块结束标志（遇到「一、工程概况」「1. 检测项目」等正文章节即停）
_HEAD_BLOCK_END_RE = re.compile(
    r"^\s*(?:"
    # 中文章节序号：「一、」「1.」「2、」
    r"(?:[一二三四五六七八九十]|\d{1,2})\s*[、.．]"
    # 分节标题：「第1部分」「第二章」「第三节」
    r"|第\s*(?:[一二三四五六七八九十]|\d{1,3})\s*(?:部分|章|节|篇)"
    # 正文起点关键词：「正文」「检测过程」「原始记录」「试验过程」
    r"|正\s*文|检\s*测\s*过\s*程|检\s*验\s*过\s*程|试\s*验\s*过\s*程|原\s*始\s*记\s*录"
    r")"
)
# 文首字段块的规则回填表：只在标题块内取值，避免抓到正文同名值
# 中英文双语标签并存：docx/纯文本无页标记时，英文封面同样需要规则回填兜底
_HEAD_FIELD_RES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    (
        "reportNo",
        re.compile(
            r"(?:报告编号|报告编码|检测报告编号|检验报告编号)\s*[:：]\s*([^\s，,；;]{2,40})"
            r"|(?i:(?:report|test|inspection)\s*(?:no|number)\.?\s*[:：]\s*([^\s,;]{2,40}))"
        ),
    ),
    (
        "engName",
        re.compile(
            r"工程\s*名称\s*[:：]\s*([^\n，,；;]{2,80})"
            r"|(?i:(?:project|engineering|works?)\s*name\s*[:：]\s*([^\n,;]{2,80}))"
        ),
    ),
    (
        "entrustUnit",
        re.compile(
            r"委\s*托\s*单\s*位\s*[:：]\s*([^\n，,；;]{2,80})"
            r"|(?i:(?:client|employer|entrust(?:ing)?\s*unit)\s*[:：]\s*([^\n,;]{2,80}))"
        ),
    ),
    (
        "testUnit",
        re.compile(
            r"(?:检测机构|检测单位|检验机构|检验单位)\s*[:：]\s*([^\n，,；;]{2,80})"
            r"|(?i:(?:test(?:ing)?\s*(?:unit|institution|center|centre)|laboratory)"
            r"\s*[:：]\s*([^\n,;]{2,80}))"
        ),
    ),
    (
        "issueDate",
        re.compile(
            r"(?:签发日期|报告日期|批准日期)\s*[:：]\s*([^\n，,；;]{4,30})"
            r"|(?i:(?:issue|issued|report|approval)\s*date\s*[:：]\s*([^\n,;]{4,30}))"
        ),
    ),
    (
        "testDate",
        re.compile(
            r"(?:试验日期|试验时间)\s*[:：]\s*([^\n，,；;]{4,30})"
            r"|(?i:(?:test|testing)\s*date\s*[:：]\s*([^\n,;]{4,30}))"
        ),
    ),
    (
        "detectionDate",
        re.compile(
            r"(?:检测日期|检验日期)\s*[:：]\s*([^\n，,；;]{4,30})"
            r"|(?i:(?:inspection|detection)\s*date\s*[:：]\s*([^\n,;]{4,30}))"
        ),
    ),
    (
        "entrustDate",
        re.compile(
            r"(?:委托日期|收样日期)\s*[:：]\s*([^\n，,；;]{4,30})"
            r"|(?i:entrust(?:ing)?\s*date\s*[:：]\s*([^\n,;]{4,30}))"
        ),
    ),
    (
        "sampleName",
        re.compile(
            r"样品\s*名称\s*[:：]\s*([^\n，,；;]{2,80})"
            r"|(?i:sample(?:\s*name|\s*description)?\s*[:：]\s*([^\n,;]{2,80}))"
        ),
    ),
    (
        "sampleNo",
        re.compile(
            r"样品\s*编号\s*[:：]\s*([^\s，,；;]{2,40})"
            r"|(?i:sample\s*(?:no|number|id)\.?\s*[:：]\s*([^\s,;]{2,40}))"
        ),
    ),
    (
        "testCategory",
        re.compile(
            r"(?:检测类别|检验类别|检测项目类别)\s*[:：]\s*([^\n，,；;]{2,40})"
            r"|(?i:(?:test|inspection)\s*category\s*[:：]\s*([^\n,;]{2,40}))"
        ),
    ),
    (
        "archivesName",
        re.compile(
            r"(?:档案号|归档号)\s*[:：]\s*([^\s，,；;]{2,40})"
            r"|(?i:(?:archive|file)\s*(?:no|number)\.?\s*[:：]\s*([^\s,;]{2,40}))"
        ),
    ),
    (
        "specification",
        re.compile(
            r"(?:规格\s*型号|型号规格)\s*[:：]\s*([^\n，,；;]{2,60})"
            r"|(?i:(?:specification|spec|model)\s*[:：]\s*([^\n,;]{2,60}))"
        ),
    ),
    (
        "manufacturer",
        re.compile(
            r"生产\s*厂家\s*[:：]\s*([^\n，,；;]{2,80})"
            r"|(?i:manufacturer\s*[:：]\s*([^\n,;]{2,80}))"
        ),
    ),
)


def split_pages(text: str) -> List[Tuple[int, str]]:
    """按「【第N页】」切页，返回 [(页号, 页文本)]；无页标记时整段视为第 1 页

    首个页标记之前的内容（少数抽取链路会把首页正文写在标记前）不丢弃，
    单独作为第 0 页参与打分，避免封面被整段漏掉。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    marks: List[Any] = list(PAGE_MARKER_RE.finditer(text))
    if not marks:
        return [(1, text)]
    segments: List[Tuple[int, str]] = []
    head: str = text[: marks[0].start()]
    if head.strip():
        segments.append((0, head))
    for index, match in enumerate(marks):
        end: int = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        segments.append((int(match.group(1)), text[match.start():end]))
    return segments


def _page_lines(page_text: str) -> List[str]:
    """页文本 → 非空行列表（已去首尾空白）"""
    if not isinstance(page_text, str):
        return []
    return [line.strip() for line in page_text.splitlines() if line.strip()]


def score_page(page_no: int, page_text: str) -> Dict[str, Any]:
    """单页规则打分：返回分值、命中证据、是否含独立标题行"""
    lines: List[str] = _page_lines(page_text)
    body: str = "\n".join(lines)
    score: int = 0
    positives: List[str] = []
    negatives: List[str] = []

    title: bool = False
    for line in lines:
        if len(line) <= _TITLE_LINE_MAX and _TITLE_LINE_RE.match(line):
            title = True
            break
    if title:
        score += 3
        positives.append("报告标题独立成行")
    elif _TITLE_HINT_RE.search(body):
        score += 1
        positives.append("标题关键词（非独立标题行）")

    if _REPORT_NO_RE.search(body):
        score += 2
        positives.append("报告编号")
    if _INSTITUTION_RE.search(body):
        score += 1
        positives.append("机构/资质")
    if _ENTRUST_RE.search(body):
        score += 1
        positives.append("工程/委托单位")
    if _SAMPLE_RE.search(body):
        score += 1
        positives.append("样品信息")
    if _SIGN_RE.search(body):
        score += 1
        positives.append("签署信息")
    if _CATEGORY_RE.search(body):
        score += 1
        positives.append("检测类别/项目")

    leader_lines: int = len([ln for ln in lines if _TOC_LEADER_RE.search(ln)])
    toc_title: bool = any(_TOC_TITLE_RE.match(ln) for ln in lines)
    if toc_title and leader_lines >= 2:
        score -= 4
        negatives.append("目录页（目录标题+引导线）")
    elif toc_title:
        score -= 3
        negatives.append("目录页")
    elif leader_lines >= 3:
        score -= 3
        negatives.append("目录页（多条引导线）")

    if _DECLARATION_RE.search(body):
        score -= 2
        negatives.append("声明/注意事项段")

    data_rows: int = len([ln for ln in lines if _DATA_ROW_RE.search(ln)])
    if data_rows >= 10 or (data_rows >= 6 and _TABLE_HEAD_RE.search(body)):
        score -= 3
        negatives.append("正文数据表（数值行密集）")
    elif _TABLE_HEAD_RE.search(body) and data_rows >= 3:
        score -= 1
        negatives.append("含数据表头")

    footer: Any = _BODY_FOOTER_RE.search(body)
    if footer:
        score -= 2
        negatives.append(f"正文页码标注（第{footer.group(1)}页）")

    return {
        "page": page_no,
        "score": score,
        "positives": positives,
        "negatives": negatives,
        "title": title,
        "lineCount": len(lines),
        "text": page_text[:PAGE_TEXT_LIMIT] if isinstance(page_text, str) else "",
    }


def rule_verdict(scored: Dict[str, Any]) -> str:
    """规则裁决：cover / not_cover / uncertain

    「判为封面」要求独立标题行或 ≥3 类正向证据累计高分；
    「判为无封面」要求至少一条明确反向证据且总分不占优。
    """
    score: int = int(scored.get("score") or 0)
    title: bool = bool(scored.get("title"))
    pos: int = len(scored.get("positives") or [])
    neg: int = len(scored.get("negatives") or [])
    if title and score >= 3:
        return VERDICT_COVER
    if score >= 5 and pos >= 3:
        return VERDICT_COVER
    if neg >= 1 and score <= 2:
        return VERDICT_NOT_COVER
    if score <= -3:
        return VERDICT_NOT_COVER
    return VERDICT_UNCERTAIN


def pick_candidates(text: str, limit: int = MAX_CANDIDATES) -> Dict[str, Any]:
    """在文首若干页中择优：返回候选页（按分值降序）与全量页打分

    首页（第 0/1 页）始终保留在候选里：即使打分偏低，也可能是「封面只有图片、
    文字层仅页脚」的场景，需要模型看过之后才能下结论。
    """
    pages: List[Tuple[int, str]] = split_pages(text)
    has_page_marker: bool = len(pages) > 1
    if not has_page_marker and pages:
        # 无页标记（docx / 页脚无「第X页 共Y页」无法分页）：整份文档会被当作一页，
        # 送模片段截前 N 字必然混入正文（「检测结论」「检测过程记录」），命中提示词
        # 反向特征 R5/R3 → 真实封面被误判成正文页（长报告实测为「无封面」且零字段）。
        # 因此只把文首「标题块」作为候选片段，字段仍在封面区块内抽取。
        head_only: str = head_block(pages[0][1])
        if head_only.strip():
            pages = [(pages[0][0], head_only)]
    scanned: List[Dict[str, Any]] = [
        score_page(page_no, page_text) for page_no, page_text in pages[:SCAN_PAGE_LIMIT]
    ]
    if not scanned:
        return {"candidates": [], "pages": [], "pageCount": 0, "hasPageMarker": has_page_marker}

    ordered: List[Dict[str, Any]] = sorted(
        scanned, key=lambda item: (-int(item.get("score") or 0), int(item.get("page") or 0))
    )
    picked: List[Dict[str, Any]] = []
    seen: set = set()
    for item in ordered:
        page_no = int(item.get("page") or 0)
        if page_no in seen:
            continue
        seen.add(page_no)
        picked.append(item)
        if len(picked) >= max(1, limit):
            break

    first_page: Dict[str, Any] = scanned[0]
    if int(first_page.get("page") or 0) not in seen and len(picked) < max(1, limit):
        picked.append(first_page)

    return {
        "candidates": picked,
        "pages": scanned,
        "pageCount": len(split_pages(text)),
        "hasPageMarker": has_page_marker,
        "headSliced": not has_page_marker,
    }


def decide_verdict(
    model_is_cover: bool,
    field_count: int,
    verdict: str,
    score: int,
    has_alternative: bool,
) -> Dict[str, Any]:
    """模型结论 × 规则结论 → 下一步动作

    返回 ``{"action": "accept_yes"|"accept_no"|"recheck", "reason": str}``：
    - 两方一致 → 直接采纳；
    - 模型判有封面但规则明确判无封面（或字段几乎为空）→ 复核（可能是正文页冒充封面）；
    - 模型判无封面但规则明确判有封面（或分值偏高）→ 复核（可能是目录/声明页挡在封面之前）。
    """
    if model_is_cover:
        if verdict == VERDICT_NOT_COVER and has_alternative:
            return {"action": "recheck", "reason": "模型判有封面，但该页规则证据指向目录/声明/正文页，触发复核"}
        if field_count == 0 and verdict != VERDICT_COVER and has_alternative:
            return {"action": "recheck", "reason": "模型判有封面但未抽到任何字段且规则未确认，触发复核"}
        if verdict == VERDICT_NOT_COVER:
            return {"action": "accept_yes", "reason": "模型判有封面（规则指向正文页，但无更多候选页可复核），保留保守结论"}
        return {"action": "accept_yes", "reason": "模型判有封面，规则未反对"}

    if verdict == VERDICT_COVER and has_alternative:
        return {"action": "recheck", "reason": "模型判无封面，但该页规则证据强烈指向封面，触发复核"}
    if verdict == VERDICT_COVER and score >= STRONG_COVER_SCORE:
        return {
            "action": "rule_confirm",
            "reason": "模型判无封面，但文首字段块命中标题/编号/机构等多项封面证据，按有封面保守处理",
        }
    if verdict == VERDICT_UNCERTAIN and score >= 3 and has_alternative:
        return {"action": "recheck", "reason": "模型判无封面，但该页规则分值偏高，触发复核"}
    return {"action": "accept_no", "reason": "模型判无封面，规则未反对"}


def head_block(text: str, max_lines: int = 40) -> str:
    """截取文首「标题块」：命中正文章节标记即停，兜底最多 40 行"""
    if not isinstance(text, str) or not text.strip():
        return ""
    kept: List[str] = []
    for line in text.splitlines():
        if len(kept) >= 2 and _HEAD_BLOCK_END_RE.match(line):
            break
        kept.append(line)
        if len(kept) >= max_lines:
            break
    return "\n".join(kept)


def extract_head_fields(text: str) -> Dict[str, str]:
    """从文首标题块规则抽取封面字段（用于规则回填，避免「判有封面但零字段」）"""
    block: str = head_block(text)
    if not block:
        return {}
    fields: Dict[str, str] = {}
    for key, pattern in _HEAD_FIELD_RES:
        matched = pattern.search(block)
        if not matched:
            continue
        # 中英双语正则并存：取第一个非空分组，避免英文分支命中却读到 group(1)=None
        value: str = next(
            (group.strip() for group in matched.groups() if group and group.strip()), ""
        )
        if value:
            fields[key] = value
    return fields
