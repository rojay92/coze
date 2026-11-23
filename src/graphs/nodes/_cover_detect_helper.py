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
  否则记为不确定：有候选页则触发复核，复核仍无法确认为封面则按「无封面」处理，
  **不再按有封面保守翻转**（判定与抽取互斥，见 cover_extract_node）；
- **单页报告优先**：整份文档只有 1 页（带【第1页】标记且切页数为 1）且该页含正文证据
  （数据表 / 正文页码 / 结论句式）时，判为「无独立封面页」，由 `detect_single_page_body`
  在调用大模型之前短路，避免正文首页被当成封面导致封面审核空转。
"""
import re
from typing import Any, Dict, List, Set, Tuple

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

# 「单页即整份报告」的页文本长度阈值：真封面页文本通常很短（几百字），
# 整份单页报告（表头 + 数据表 + 结论 + 签署）普遍在千字以上
SINGLE_PAGE_BODY_MIN_CHARS: int = 800
# 单页页文本长度硬阈值：封面页不可能承载上千字，超过即按整份报告处理
# （表格类报告抽出的文本常是多列拼接、字面证据不明显，长度是最稳的结构信号）
SINGLE_PAGE_LONG_CHARS: int = 1500
# 正文结论句式：用于识别单页报告里的正文段落（封面内偶有单行「检测结论：」标签值，故仅作辅助证据）
_BODY_CONCLUSION_RE = re.compile(
    r"检\s*测\s*结\s*论|检\s*验\s*结\s*论|试\s*验\s*结\s*论|所\s*检\s*(?:项\s*目|参\s*数)"
    r"|判\s*定\s*依\s*据|经\s*(?:检\s*测|检\s*验|试\s*验)|满\s*足\s*[^\n]{0,10}要\s*求"
)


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
    # 「有无页标记」必须按**是否命中页标记**判断，不能用「切出多于一页」判断：
    # 单页 PDF 只带一个【第1页】标记，按旧口径会被当成「无页标记文档」，
    # 候选片段被 head_block 截成标题块（报告标题+编号+工程名称…），
    # 模型必然判成封面 → 单页报告被误审封面（实测 BGLQ07241101）。
    has_page_marker: bool = bool(PAGE_MARKER_RE.search(text)) if isinstance(text, str) else False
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

    注意：复核只用于「把漏掉的封面找回来」，**不再因规则证据把无封面结论翻转为有封面**；
    复核仍无法确认时一律 accept_no，由调用方清空 coverData 并置 hasCover=否。
    """
    if model_is_cover:
        if verdict == VERDICT_NOT_COVER and has_alternative:
            return {"action": "recheck", "reason": "模型判有封面，但该页规则证据指向目录/声明/正文页，触发复核"}
        if field_count == 0 and verdict != VERDICT_COVER and has_alternative:
            return {"action": "recheck", "reason": "模型判有封面但未抽到任何字段且规则未确认，触发复核"}
        if verdict == VERDICT_NOT_COVER:
            return {"action": "accept_yes", "reason": "模型判有封面（规则指向正文页，但无更多候选页可复核），保留结论"}
        return {"action": "accept_yes", "reason": "模型判有封面，规则未反对"}

    if verdict == VERDICT_COVER and has_alternative:
        return {"action": "recheck", "reason": "模型判无封面，但该页规则证据强烈指向封面，触发复核"}
    if verdict == VERDICT_UNCERTAIN and score >= 3 and has_alternative:
        return {"action": "recheck", "reason": "模型判无封面，但该页规则分值偏高，触发复核"}
    return {"action": "accept_no", "reason": "模型判无封面，按无封面处理（不抽取封面字段）"}


def _body_evidence(scored: Dict[str, Any], page_text: str) -> List[str]:
    """正文证据：数据表 / 正文页码 / 结论句式（用于识别「单页即整份报告」）"""
    evidence: List[str] = []
    negatives: List[str] = [str(item) for item in (scored.get("negatives") or [])]
    if any("数据表" in item for item in negatives):
        evidence.append("数据表")
    if any("页码" in item for item in negatives):
        evidence.append("正文页码")
    if isinstance(page_text, str) and _BODY_CONCLUSION_RE.search(page_text):
        evidence.append("结论句式")
    return evidence


def detect_single_page_body(picked: Dict[str, Any]) -> str:
    """识别「整份文档只有 1 页、且该页是完整报告（表头 + 正文）」的情形

    背景：单页 PDF（1 页检测报告）同样会带【第1页】页标记。封面必须独立于正文，
    整份文档只有 1 页时不存在独立封面页；若仍按封面送模，模型只看得到
    报告标题 + 报告编号 + 工程名称 + 委托单位，必然判成封面，于是 LIMS 封面取数、
    封面审核被无谓触发，产出假的「不一致 / 不通过」。

    命中条件（任一）：① 正文证据 ≥2 类（数据表 / 正文页码 / 结论句式）；
    ② 正文证据 ≥1 类且页文本 ≥800 字；③ 页文本 ≥1500 字（表格类报告字面证据不明显，
    用长度作兜底结构信号——单页封面不可能承载上千字）。

    Args:
        picked: pick_candidates 的返回值（含 hasPageMarker / pageCount / pages）

    Returns:
        非空字符串 = 命中原因（调用方据此判无封面且不调用大模型）；
        空字符串 = 未命中（可能是真的封面页，按原有逐页打分 + 模型互校逻辑判定）。
    """
    if not isinstance(picked, dict):
        return ""
    if not picked.get("hasPageMarker"):
        return ""
    if int(picked.get("pageCount") or 0) != 1:
        return ""
    pages: List[Dict[str, Any]] = list(picked.get("pages") or [])
    if not pages:
        return ""
    page: Dict[str, Any] = pages[0]
    text: str = str(page.get("text") or "")
    evidence: List[str] = _body_evidence(page, text)
    reason_prefix: str = "整份报告仅 1 页"
    if len(evidence) >= 2:
        return f"{reason_prefix}，且该页含正文证据（{'/'.join(evidence)}），判为无独立封面页（不审封面）"
    if evidence and len(text) >= SINGLE_PAGE_BODY_MIN_CHARS:
        return f"{reason_prefix}，且该页含正文证据（{'/'.join(evidence)}），判为无独立封面页（不审封面）"
    if len(text) >= SINGLE_PAGE_LONG_CHARS:
        # 表格类报告抽出的文本常是多列拼接、字面证据不明显，长度作为最后的结构信号：
        # 单页封面不可能承载上千字，超长单页只能是「表头 + 正文」合一的整份报告
        return (
            f"{reason_prefix}，页文本 {len(text)} 字（超 {SINGLE_PAGE_LONG_CHARS} 字），"
            f"判为无独立封面页（不审封面）"
        )
    return ""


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


# 检测单位字段的原文标签：只有「标签 + 值」成对出现，才认为该字段在封面被明确标注
TEST_UNIT_LABELS: Tuple[str, ...] = ("检测单位", "检测机构", "检验单位", "检验机构", "试验单位")

# 水印/流转水印片段：`公司名-姓名(部门)`，如「中大智能科技股份有限公司-赵丽(总部环境)」
# 这类文字覆盖在每一页上，属于版式噪声，不是报告字段内容
_WATERMARK_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fa5A-Za-z0-9]{2,30}?(?:股份有限公司|有限公司|集团|研究院|检测中心|检测站)"
    r"\s*[-—–－]\s*[\u4e00-\u9fa5A-Za-z]{1,8}\s*[（(][^）)\n]{1,24}[）)]"
)
# 重复行判定：同一行出现 ≥ 该次数视为页眉/页脚/水印噪声（短行不参与）
_REPEAT_LINE_MIN = 2
_REPEAT_LINE_MIN_LEN = 4


def _norm_ws(text: str) -> str:
    """去掉全部空白，用于跨换行/多空格的比较"""
    return re.sub(r"\s+", "", text or "")


def strip_watermarks(text: str) -> Tuple[str, int]:
    """剔除水印与重复版式噪声，返回 (处理后文本, 剔除的水印片段数)

    仅用于「检测单位是否有原文标签」的校验，不改变送模文本与其他字段抽取结果。
    """
    if not isinstance(text, str) or not text.strip():
        return "", 0
    removed: int = 0
    cleaned_lines: List[str] = []
    for raw_line in text.splitlines():
        line: str = raw_line
        pieces: List[str] = []
        cursor: int = 0
        for matched in _WATERMARK_TOKEN_RE.finditer(line):
            pieces.append(line[cursor:matched.start()])
            cursor = matched.end()
            removed += 1
        pieces.append(line[cursor:])
        cleaned: str = "".join(pieces).strip()
        if cleaned:
            cleaned_lines.append(cleaned)

    # 重复行（页眉/页脚/水印）：同一内容出现多次时只保留首次
    counts: Dict[str, int] = {}
    for line in cleaned_lines:
        key: str = _norm_ws(line)
        if len(key) >= _REPEAT_LINE_MIN_LEN:
            counts[key] = counts.get(key, 0) + 1
    kept: List[str] = []
    seen_repeat: Set[str] = set()
    for line in cleaned_lines:
        key = _norm_ws(line)
        if len(key) >= _REPEAT_LINE_MIN_LEN and counts.get(key, 0) >= _REPEAT_LINE_MIN:
            if key in seen_repeat:
                removed += 1
                continue
            seen_repeat.add(key)
        kept.append(line)
    return "\n".join(kept), removed


def _contains_value(value_norm: str, window: str) -> bool:
    """值是否落在候选窗口内：允许窗口是该值的片段（截断），但要求长度足够"""
    window_norm: str = _norm_ws(window)
    if not value_norm or not window_norm:
        return False
    if value_norm in window_norm:
        return True
    if window_norm in value_norm and len(window_norm) >= 4:
        return True
    return False


def has_labeled_value(
    text: str,
    labels: Tuple[str, ...],
    value: str,
    window: int = 60,
) -> bool:
    """判断 value 是否在原文中与某个标签形成「标签+值」的对应关系

    支持三种版式（文本抽取顺序不同导致的差异）：
    1. 同一行、标签后跟值（`检测单位：XX公司`）；
    2. 表格右列被拼到行首（`XX公司  检测单位`）；
    3. 标签与值分处相邻两行（`检测单位` / `XX公司`）。

    说明：只认标签邻域内的值，用于拦截「机构落款/公章/页眉页脚/水印里的公司名被
    推断成检测单位」的情况；标签与值之间允许插入少量其他列内容（window 控制）。
    """
    value_norm: str = _norm_ws(value)
    if not value_norm or not isinstance(text, str) or not text.strip():
        return False
    lines: List[str] = [line.strip() for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        for label in labels:
            pos: int = line.find(label)
            while pos >= 0:
                end: int = pos + len(label)
                tail: str = line[end:end + window]
                if _contains_value(value_norm, tail):
                    return True
                if pos >= 2 and _contains_value(value_norm, line[max(0, pos - window):pos]):
                    return True
                if len(_norm_ws(tail)) <= 3 and index + 1 < len(lines):
                    if _contains_value(value_norm, lines[index + 1][:window]):
                        return True
                pos = line.find(label, end)
    return False
