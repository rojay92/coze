"""字段候选装配：把版式/表格/规则解析结果整理成「目标字段 → 候选值（带页码与来源）」

设计目的：把大模型的任务从「在整篇碎片里找字段」降级为「在候选表里选值 + 归一化」。
候选值全部来自原文的确定性解析（KV 行 / 表格单元格 / 标准编号正则），
模型只做映射与归一，因此不会出现「值配错标签」（坐标错乱）或「值被改写」（幻觉），
而且候选表只有几十行，入模 token 远小于送片段。

数据形状：
    {
      "fields": {
        "engName": [{"id": "E1", "value": "XX工程", "page": 8, "source": "kv", "label": "工程名称"}, ...],
        ...
      },
      "arrays": {
        "equipment": [{"name": "钢卷尺", "no": "ZDJC-F2771", "model": "5M", "page": 7}],
        "testUsers": [{"testUserName": "张三", "testUserCertNo": "...", "page": 3}],
        "detectionStandards": [{"code": "GB/T 50001-2017", "page": 5}],
      },
      "coverage": {"filled": 12, "total": 21, "missing": ["paramName", ...]},
    }
"""
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 5
# 单值长度上限：仅作异常超长的硬性保护，业务上不再按 80 字截断（长检测内容/多值合并串需完整保留）
MAX_VALUE_LEN = 2000
MAX_ARRAY_ITEMS = 30

# 「检测对象」三层字段（检测参数 / 检测内容 / 检测项目）：报告里常按行、按单元格逐条排列，
# 需要允许「一个字段引用多条候选」，把多条候选值按原文顺序合并成一个多值字符串，
# 否则 5 行的检测项目表只会取到第一条。
MULTI_VALUE_FIELDS = frozenset({"paramName", "contentName", "archivesName"})
# 多值合并分隔符（与抽取侧汇总、审核侧拆分口径保持一致）
MULTI_VALUE_JOINER = "、"
# 允许「孤标签 + 多行列举」承接的标签（仅检测对象三层，避免误并正文段落）
_MULTILINE_VALUE_LABELS = frozenset(
    {
        "检测项目",
        "检测项目名称",
        "鉴定项目",
        "排查内容",
        "排查项目",
        "检测参数",
        "参数名称",
        "检测内容",
        "检验内容",
        "测试内容",
        "试验内容",
    }
)
_MULTILINE_MAX_ITEMS = 40
# 检测对象三层字段属于多值字段：候选上限放宽到 40（检测项目表常见 5~20 项，不再截断到 10）
_MULTI_VALUE_LIMIT = 40

# 目标字段 → 报告里可能出现的标签别名（越靠前越优先）
FIELD_LABELS: Dict[str, List[str]] = {
    "engName": ["工程名称", "工程名", "项目名称", "单位工程名称"],
    "entrustUnit": ["委托单位", "委托方", "建设单位", "委托单位名称"],
    "testUnit": ["检测单位", "检测机构", "检验单位", "试验单位", "检测公司", "受托单位", "检测鉴定单位", "鉴定单位"],
    "testCategory": ["检测类别", "检验类别", "检测类型", "检测性质", "报告类别", "鉴定类别"],
    "testDate": ["试验日期", "试验时间"],
    "detectionDate": ["检测日期", "检验日期", "检测时间"],
    "detectionStartDate": ["检测开始日期", "检测起始日期", "检测开始时间"],
    "detectionEndDate": ["检测结束日期", "检测终止日期", "检测结束时间"],
    "formDate": ["成型日期", "制样日期"],
    "receiveDate": ["收样日期", "送样日期", "收样时间"],
    "issueDate": ["签发日期", "报告日期", "出具日期", "批准日期"],
    "entrustDate": ["委托日期", "受理日期"],
    "archivesName": ["检测项目", "检测项目名称", "排查内容", "鉴定项目", "排查项目"],
    # 检测内容独立成层：与“检测项目/鉴定项目”语义不同，供参数兜底时分级取值（低层级不得混入 archivesName）
    "contentName": ["检测内容", "检验内容", "测试内容", "试验内容"],
    "paramName": ["检测参数", "参数名称"],
    "sampleName": ["样品名称", "试件名称", "样品名称及编号", "样品描述"],
    "testData": ["检测结果", "试验结果", "结果摘要"],
    "reportNo": ["报告编号", "报告号", "报告编码"],
    "entrustNo": ["委托编号", "委托单号", "委托书编号"],
    "taskNo": ["任务编号", "任务单号"],
    "sampleNo": ["样品编号", "样品号"],
    "remarks": ["备注", "附注", "说明"],
    "judgStandards": ["判定依据", "评定依据", "验评依据", "验收依据", "判定标准", "评定标准", "合格标准", "评价标准"],
    "detectionStandards": ["检测依据", "试验依据", "方法标准", "执行标准", "检验依据", "依据标准"],
}

# 判定依据专属标签：命中这些标签的编号只进 judgStandards，避免与检测依据串栏
JUDG_LABELS: Tuple[str, ...] = (
    "判定依据",
    "评定依据",
    "验评依据",
    "验收依据",
    "判定标准",
    "评定标准",
    "合格标准",
    "评价标准",
)

ARRAY_FIELDS: Tuple[str, ...] = (
    "testUsers",
    "equipment",
    "judgStandards",
    "detectionStandards",
    "entrustNo",
    "taskNo",
    "sampleNo",
)

# 最终结构必须是「对象数组」的字段：禁止被标量候选覆盖或标量回补（否则 list 会被写成 str）
STRUCTURED_ARRAY_FIELDS: frozenset = frozenset({"testUsers", "equipment", "judgStandards", "detectionStandards"})

# 日期类字段：模型输出的归一写法（YYYY-MM-DD）优于原文写法，冲突时不回填
_DATE_FIELDS = frozenset(
    {
        "testDate",
        "detectionDate",
        "detectionStartDate",
        "detectionEndDate",
        "formDate",
        "receiveDate",
        "issueDate",
        "entrustDate",
    }
)
_DATE_PATTERNS = (
    re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
)


def _date_key(value: str) -> Optional[Tuple[int, int, int]]:
    """把常见日期写法归一成 (年, 月, 日)，无法识别返回 None"""
    text: str = _norm(value)
    for pattern in _DATE_PATTERNS:
        matched = pattern.match(text)
        if not matched:
            continue
        try:
            year, month, day = int(matched.group(1)), int(matched.group(2)), int(matched.group(3))
        except ValueError:
            continue
        if 1 <= month <= 12 and 1 <= day <= 31:
            return (year, month, day)
    return None
SCALAR_FIELDS: Tuple[str, ...] = tuple(field for field in FIELD_LABELS if field not in ARRAY_FIELDS)

# 表格列名 → 数组字段的子键（用于「一台设备一行」「一名人员一行」的确定性还原）
EQUIPMENT_NAME_LABELS = ("仪器名称", "设备名称", "仪器设备名称", "名称")
EQUIPMENT_NO_LABELS = ("唯一性编号", "仪器编号", "设备编号", "编号")
EQUIPMENT_MODEL_LABELS = ("仪器型号", "规格型号", "型号", "型号规格")
# 只写「仪器/设备/装置」的泛化表头：只能当名称列，不能当编号列/型号列
_GENERIC_EQUIP_HEADERS = frozenset({"仪器", "设备", "装置"})

# ===== 文本层仪器行兜底（PDF 无表格网格时使用） =====
# 仪器唯一性编号形态：ZDJC-2957 / ZDJC-F064（兼容 OCR 把连字符识别成各种破折号）
_EQUIP_CODE_RE = re.compile(r"ZDJC(?:[-\u2010-\u2015]?[A-Z0-9]{1,6}){1,5}", re.IGNORECASE)
# 仪器表区域起点：表格标题、表头或「唯一性编号」列名
_EQUIP_TABLE_HEAD_RE = re.compile(
    r"(?:仪器|设备)\s*(?:投入|配备|清单)\s*(?:一览)?\s*表?"
    r"|(?:仪器|设备)\s*名\s*称"
    # 「主检仪器设备」是检测报告里仪器清单最常见的标题写法（与「主要仪器设备」一字之差），
    # 早期只认「主要」导致该段既不进候选、也不进片段，整份报告的仪器全部漏抽
    r"|主\s*(?:要|检)\s*仪\s*器\s*设\s*备"
    r"|^(?:仪器设备|设备名称|仪器名称|主要仪器设备|主检仪器设备)$"
)
# 「唯一性编号」单独成行时只在附近有仪器/型号上下文时才认作表头，避免把人员表当成仪器表
_EQUIP_NO_HEAD_RE = re.compile(r"^唯一性\s*(?:编\s*号|编\s*码)$")
# 表格里的表头/单位/产地等非名称单元格，不能当成仪器名称
_EQUIP_NON_NAME_CELLS = frozenset(
    {
        "仪器设备", "仪器名称", "设备名称", "名称", "型号", "规格", "规格型号", "型号规格",
        "产地", "唯一性编号", "序号", "数量", "单位", "备注", "生产厂家", "出厂编号",
        "检定证书号", "检定有效期", "管理编号", "资产编号", "本次使用", "使用情况",
        "检测日期", "检验日期", "检定日期", "试验日期", "检定结果", "结论", "说明",
        "有效期", "品种", "品种标号", "标号", "牌号",
    }
)
# 栏位标签词：报告里的「厂名/产地」「品种标、号/规格」跟「检测日期」一样属于台账栏位名，
# 只是被「/」「、」拼成了复合词。版式还原时它们经常落进仪器名称列，必须按「逐词全是标签词」拦截，
# 否则这些栏位名会一路带着空编号流到 LIMS 台账查询，变成无意义的「待确认」明细
_EQUIP_LABEL_TOKENS = frozenset(
    {
        "厂名", "厂址", "厂家", "生产厂", "生产厂家", "制造厂", "制造厂家", "制造商", "产地", "国别", "国别产地",
        "品种", "品种标", "品种标号", "标号", "牌号", "号", "规格", "规格型号", "型号", "型号规格",
        "名称", "仪器", "设备", "仪器设备", "仪器名称", "设备名称", "检测日期", "检验日期", "检定日期",
        "试验日期", "检定有效期", "有效期", "结论", "说明", "备注", "数量", "单位", "序号", "编号",
        "唯一性编号", "管理编号", "资产编号", "出厂编号", "检定证书号", "使用情况", "本次使用", "检定结果",
    }
)
_EQUIP_LABEL_SPLIT_RE = re.compile(r"[\/／、,，&＋+·\s]+")
# 段落式仪器清单：「电热鼓风恒温干燥箱（ZDJC-4579）、标准恒温水浴（ZDJC-4673）、…」
# 报告把这批仪器写成顿号相连的长段落（不是表格网格，也不是「一行一台」），
# 只能按「名称 + 括号编号」配对逐台拆开，否则整段一台都抽不到
_EQUIP_PAREN_PAIR_RE = re.compile(
    r"(?P<name>[A-Za-z0-9]{0,8}[\u4e00-\u9fa5][\u4e00-\u9fa5A-Za-z0-9（）()·\-]{0,38}?)"
    r"\s*[（(]\s*(?P<code>ZDJC(?:[-\u2010-\u2015]?[A-Za-z0-9]{1,6}){1,5})\s*[)）]",
    re.IGNORECASE,
)
# 段落缓冲区上限：仪器清单段落通常几百字，留足余量但避免把后文正文整段吞进来
_EQUIP_PARAGRAPH_MAX_CHARS = 4000
_EQUIP_ORIGIN_WORDS = frozenset(
    {"中国", "国产", "进口", "瑞典", "美国", "日本", "德国", "英国", "法国", "瑞士", "荷兰", "加拿大", "意大利", "韩国", "中国制造"}
)
# 占位值（"/" "—" "无"）不是编号：按业务口径视为「无编号」
_PLACEHOLDER_NO_RE = re.compile(r"^[\s/\\／\-—–－_.。、]*$|^(?:无|暂无|未提供|N/?A|NIL)$", re.IGNORECASE)
USER_NAME_LABELS = ("姓名", "检测人员", "试验人员")
USER_CERT_LABELS = ("职业资格职称证书编号", "证书编号", "资格证号", "上岗证号")
USER_TITLE_LABELS = ("职称", "技术职称")
USER_POST_LABELS = ("岗位", "职务")

STANDARD_CODE_RE = re.compile(
    r"(?:T/CECS|T/CBDA|GBZ|GBJ|GB|JGJ|JGT|JTG|JTS|JT|JG|CECS|CJJ|CJ|DBJ|DB|JC|TBT|TB|SL|HG|YB|SH|HJ|AQ|DL|SY|YS|QB|FZ|NY|LY|WS|YY|GA|ISO)"
    r"\s*/?\s*T?\s*\d+(?:\.\d+)?\s*[-—~]\s*\d{2,4}",
    re.IGNORECASE,
)
PAGE_MARKER_RE = re.compile(r"【第(\d+)页】")
KV_RE = re.compile(r"^(?P<label>[^\s：:]{2,22})\s*[:：]\s*(?P<value>[^\s：:].*)$")
ROW_RE = re.compile(r"^(?P<label>[^\s：:]{2,22})\s{2,}(?P<value>\S.*)$")
# 明显是「值」而不是「标签」的行首，避免把数据行误当标签
VALUE_PREFIX_RE = re.compile(r"^[（(]?\d|^[A-Za-z]|^[一二三四五六七八九十]+[、.]|^[-—~*]")
LABEL_SUFFIX = "：:"


def _norm(value: Any) -> str:
    """去掉所有空白，用于候选去重与比较（容忍 OCR/换行造成的空格差异）"""
    return re.sub(r"\s+", "", str(value or ""))


_CORE_STRIP_RE = re.compile(r"[名称单号位编日证期书据值项]")


def _core(value: Any) -> str:
    """取标签「核心词」：去掉名称/单号/日期等通用后缀，便于容错匹配"""
    return _CORE_STRIP_RE.sub("", _norm(value))


_OPEN_BRACKETS = "([（【{"
_CLOSE_TO_OPEN: Dict[str, str] = {")": "(", "）": "（", "]": "[", "】": "【", "}": "{"}
# 编号类字段：只取开头的编号 token（字母/数字/连字符），避免与右侧单元格内容粘连
_NUMBER_LEAD_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\-_/.]*")


def _cut_unbalanced_closing_bracket(text: str) -> str:
    """截掉「孤闭括号」之后的内容

    多列/多段表格页里，标签单元格与右侧单元格会被拼成同一行，常出现
    `WA001JD04260110)中大智能科技股份有限公司…` 这种「开括号留在上一列、闭括号落在本值里」的情况。
    此时该闭括号就是单元格边界，其后内容属于别的字段，必须截掉，否则会污染取值。
    """
    depth_history: List[str] = []
    for index, char in enumerate(text):
        if char in _OPEN_BRACKETS:
            depth_history.append(char)
        elif char in _CLOSE_TO_OPEN:
            if depth_history and depth_history[-1] == _CLOSE_TO_OPEN[char]:
                depth_history.pop()
            elif not depth_history:
                return text[:index]
    return text


def _trim_number_value(text: str) -> str:
    """编号字段取开头的编号 token：`WA001JD04260110中大智能…` → `WA001JD04260110`"""
    stripped: str = str(text or "").strip()
    matched = _NUMBER_LEAD_RE.match(stripped)
    if not matched:
        return stripped
    token: str = matched.group(0).rstrip("-_/. ")
    return token or stripped


def _clean_value(value: Any) -> str:
    text: str = str(value or "").replace("\r", "").replace("\n", " ")
    text = re.sub(r"\s{2,}", " ", text).strip()
    text = text.strip("：:；;,，、| ")
    text = _cut_unbalanced_closing_bracket(text).strip("：:；;,，、| ")
    return text[:MAX_VALUE_LEN]


def _page_blocks(text: str) -> List[Tuple[int, str]]:
    """把带【第N页】标记的文本切成 (页码, 页内容)"""
    blocks: List[Tuple[int, str]] = []
    current_page: int = 1
    buffer: List[str] = []
    for line in (text or "").splitlines():
        marker = PAGE_MARKER_RE.fullmatch(line.strip())
        if marker:
            if buffer:
                blocks.append((current_page, "\n".join(buffer)))
                buffer = []
            try:
                current_page = int(marker.group(1))
            except ValueError:
                current_page = current_page
            continue
        buffer.append(line)
    if buffer:
        blocks.append((current_page, "\n".join(buffer)))
    return blocks


def _collect_kv_lines(text: str) -> List[Dict[str, Any]]:
    """扫描全文的「标签: 值」与「标签    值」行，产出带页码的原始候选"""
    entries: List[Dict[str, Any]] = []
    for page_no, body in _page_blocks(text):
        lines: List[str] = body.splitlines()
        for index, raw_line in enumerate(lines):
            line: str = raw_line.strip()
            if len(line) < 3:
                continue
            matched = KV_RE.match(line) or ROW_RE.match(line)
            label: str = ""
            value: str = ""
            if matched:
                label = matched.group("label").strip()
                value = _clean_value(matched.group("value"))
            else:
                # 孤标签承接：标签独占一行，值在下一行（同页、非标签、非数据行）
                # 收紧条件：标签必须是「精确别名」，值必须短且不含其它字段别名，避免双列排版错位
                if line.endswith(tuple(LABEL_SUFFIX)) and len(line) <= 22 and index + 1 < len(lines):
                    next_line: str = lines[index + 1].strip()
                    if (
                        next_line
                        and len(next_line) <= 30
                        and not next_line.endswith(tuple(LABEL_SUFFIX))
                        and not VALUE_PREFIX_RE.match(next_line)
                        and _count_label_hits(next_line) == 0
                        and _is_exact_label(line.rstrip(LABEL_SUFFIX))
                    ):
                        label = line.rstrip(LABEL_SUFFIX).strip()
                        value = _clean_value(next_line)
                        # 检测对象三层字段：表格线性化成「一行一个参数」时，继续向后承接列举行
                        if label in _MULTILINE_VALUE_LABELS:
                            value = _collect_multiline_value(lines, index, value)
            if not label or not value:
                continue
            if VALUE_PREFIX_RE.match(label) or len(label) > 22:
                continue
            # 双列排版（如「检测单位  检测类别」同一行）会让标签与值错位，整行跳过
            if _count_label_hits(line) >= 2:
                continue
            # 「检测结果表明…」是正文结论句，不是「检测结果」字段
            if "表明" in label or "说明" in label:
                continue
            entries.append({"label": label, "value": value, "page": page_no})
    return entries


def _count_label_hits(line: str) -> int:
    """统计一行里命中了多少个不同目标字段的别名，用于识别双列错位行"""
    normalized: str = _norm(line)
    hits: int = 0
    for aliases in FIELD_LABELS.values():
        for alias in aliases:
            key: str = _norm(alias)
            if key and key in normalized:
                hits += 1
                break
    return hits


def _join_multi_values(values: List[str]) -> str:
    """多条候选值按原文顺序合并：去空、归一化去重、以「、」连接"""
    merged: List[str] = []
    seen: set = set()
    for raw in values:
        value: str = _clean_value(raw)
        if not value:
            continue
        key: str = _norm(value)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(value)
    return MULTI_VALUE_JOINER.join(merged)


def _collect_multiline_value(lines: List[str], label_index: int, first_value: str) -> str:
    """孤标签后的多行列举承接：把紧随其后的连续短行合并成多值字符串

    仅对「检测参数/检测内容/检测项目」三层标签启用：报告表格被线性化成
    「检测项目：」+ 每行一个参数时，只承接第一行会漏掉其余参数。
    遇到空行、标签行、数字/符号引导行、命中其它字段别名、超长或超条数即停止。
    """
    items: List[str] = [first_value]
    total: int = len(first_value)
    position: int = label_index + 2
    while position < len(lines) and len(items) < _MULTILINE_MAX_ITEMS:
        candidate: str = lines[position].strip()
        position += 1
        if not candidate or len(candidate) > 30:
            break
        if candidate.endswith(tuple(LABEL_SUFFIX)):
            break
        if VALUE_PREFIX_RE.match(candidate) or _count_label_hits(candidate) > 0:
            break
        if total + len(candidate) + 1 > MAX_VALUE_LEN:
            break
        items.append(candidate)
        total += len(candidate) + 1
    return _join_multi_values(items)


def _is_exact_label(label: str) -> bool:
    """标签是否与某个别名完全一致（孤标签承接只在精确命中的情况下才允许）"""
    key: str = _norm(label)
    if not key:
        return False
    for aliases in FIELD_LABELS.values():
        for alias in aliases:
            if _norm(alias) == key:
                return True
    return False


# 候选来源可信度：表格网格（有行列坐标）> 表格键值 > 正文键值 > 模糊补抽
_SOURCE_TRUST: Dict[str, int] = {"table": 5, "table_kv": 4, "kv": 3, "fuzzy_kv": 2, "fuzzy": 1}


def _resolve_cross_field_duplicates(fields: Dict[str, List[Dict[str, Any]]]) -> None:
    """同一串文本同时落在多个字段下，通常是双列排版错位：只保留可信度最高的一处

    日期与短值（如「无」「/」）不做处理，因为它们在不同字段重复出现是合理的。
    """
    owner: Dict[str, Tuple[int, str]] = {}
    for field, bucket in fields.items():
        if field in ARRAY_FIELDS or field in _DATE_FIELDS:
            continue
        for item in bucket or []:
            key: str = _norm(item.get("value"))
            if len(key) < 4 or _date_key(str(item.get("value"))) is not None:
                continue
            trust: int = _SOURCE_TRUST.get(str(item.get("source")), 0)
            current: Optional[Tuple[int, str]] = owner.get(key)
            if current is None or trust > current[0]:
                owner[key] = (trust, field)
    for field in list(fields.keys()):
        if field in ARRAY_FIELDS or field in _DATE_FIELDS:
            continue
        kept: List[Dict[str, Any]] = []
        for item in fields[field]:
            key = _norm(item.get("value"))
            if len(key) >= 4 and owner.get(key, (0, ""))[1] not in ("", field):
                continue
            kept.append(item)
        if kept:
            fields[field] = kept
        else:
            fields.pop(field, None)


def _match_field(label: str) -> str:
    """把任意标签映射到目标字段：优先最长别名命中，避免「检测项目」被误判成「检测项目名称」"""
    candidate: str = _norm(label)
    if not candidate:
        return ""
    # 句子不是标签：「检测结果表明…」「检测结果如下…」属正文描述
    if any(token in candidate for token in ("表明", "说明", "如下", "见表", "详见")):
        return ""
    # 判定依据优先：标签含判定/评定/验收/合格等词且不含检测类词时，直接归入 judgStandards，
    # 避免「判定依据标准」被 detectionStandards 的「依据标准」别名截胡
    if any(token in candidate for token in JUDG_LABELS) and not any(
        token in candidate for token in ("检测依据", "试验依据", "检验依据", "方法标准", "执行标准")
    ):
        return "judgStandards"
    best_field: str = ""
    best_len: int = 0
    for field, aliases in FIELD_LABELS.items():
        for alias in aliases:
            alias_norm: str = _norm(alias)
            if candidate == alias_norm and len(alias_norm) > best_len:
                best_field, best_len = field, len(alias_norm)
            elif (
                alias_norm
                and alias_norm in candidate
                and len(candidate) <= len(alias_norm) + 6
                and len(alias_norm) > best_len
            ):
                # 只接受「短标签里包含别名」的情形，避免把整句话当成标签（如「…特委托(委托单号」）
                best_field, best_len = field, len(alias_norm)
            elif candidate in alias_norm and len(candidate) >= 3 and len(candidate) > best_len:
                best_field, best_len = field, len(candidate)
    return best_field


def _is_meaningful(value: str) -> bool:
    """值里至少要有一个中文/字母/数字，纯符号（"/"、"——"、"、"）视为无效"""
    stripped: str = re.sub(r"[\s/、,，.。:：;；\-—_()（）|]+", "", value or "")
    return bool(stripped)


# 表格列头/栏位名词：表头行被误读成「标签：值」时，值会退化成「单位」「检测结果」这类栏位名
# （实测 archivesName 被抽成表头「单位」），它们是表格结构而非字段内容，任何字段都不得取这些值
_HEADER_ONLY_VALUES = {
    "单位", "序号", "编号", "页码", "日期", "姓名", "备注", "说明", "结论", "判定", "单项判定",
    "检测项目", "检验项目", "试验项目", "项目名称", "项目", "参数", "参数名称", "检测参数",
    "技术要求", "技术条件", "标准值", "标准规定", "规定值", "允许偏差", "技术指标",
    "检测结果", "检验结果", "试验结果", "实测值", "检测值", "检验值", "结果", "结果判定",
    "检测依据", "检验依据", "检测方法", "试验方法", "方法标准", "仪器设备", "仪器编号",
}


def is_header_only_value(value: Any) -> bool:
    """值整体就是表格列头/栏位名词（去空白后完全相等），视为表头噪声而非字段内容"""
    return _norm(value) in _HEADER_ONLY_VALUES


def _value_acceptable(field: str, value: str) -> bool:
    """按字段类型做合理性校验：日期字段必须是日期，编号字段必须含字母或数字"""
    if not _is_meaningful(value):
        return False
    if is_header_only_value(value):
        return False
    if field in _DATE_FIELDS:
        return _date_key(value) is not None
    if field in ("reportNo", "entrustNo", "taskNo", "sampleNo"):
        return bool(re.search(r"[0-9A-Za-z]", value))
    return True


def _add_candidate(
    bucket: List[Dict[str, Any]],
    value: Any,
    page: int,
    source: str,
    label: str,
    page_index: Dict[str, int],
    limit: int = MAX_CANDIDATES,
    field: str = "",
) -> bool:
    """写入一条候选值：按「去空白后相等」去重，并做类型合理性校验"""
    text: str = _clean_value(value)
    if field in ("reportNo", "entrustNo", "taskNo", "sampleNo"):
        text = _trim_number_value(text)
    key: str = _norm(text)
    if not key or len(bucket) >= limit:
        return False
    if field and not _value_acceptable(field, text):
        return False
    for item in bucket:
        if _norm(item.get("value", "")) == key:
            return False
    bucket.append({"value": text, "page": page, "source": source, "label": label})
    if page and key not in page_index:
        page_index[key] = page
    return True


def _column_index(
    headers: List[str], labels: Tuple[str, ...], allow_generic: bool = False
) -> int:
    """在表头中找出目标列：优先完全相等，其次包含关系

    allow_generic 控制「仪器/设备/装置」这类泛化表头是否参与包含关系匹配：
    仅仪器名称列允许（报告里常见只写「仪器」一列），编号列/型号列禁止，
    否则「仪器」会被同时当成名称、编号、型号三列，产出 no==name 的脏数据。
    """
    normalized: List[str] = [_norm(header) for header in headers]
    for label in labels:
        key: str = _norm(label)
        for index, header in enumerate(normalized):
            if header and header == key:
                return index
    for label in labels:
        key = _norm(label)
        for index, header in enumerate(normalized):
            if not header or len(header) < 2:
                continue
            if not allow_generic and header in _GENERIC_EQUIP_HEADERS:
                continue
            if key in header or header in key:
                return index
    return -1


def _cell(row: List[str], index: int) -> str:
    if index < 0 or index >= len(row):
        return ""
    return _clean_value(row[index])


def _normalize_equipment_no(value: Any) -> str:
    """规范化仪器编号：占位符（/ — 无）视为空编号；统一各类连字符"""
    text: str = _clean_value(value)
    if not text or _PLACEHOLDER_NO_RE.match(text):
        return ""
    return re.sub(r"[\u2010-\u2015]", "-", text).replace(" ", "")


def is_equipment_label(value: Any) -> bool:
    """判断该取值是表格栏位名而不是仪器名称

    报告里「厂名/产地」「品种标、号/规格」「检测日期」这类台账栏位名，会被版式还原成
    仪器名称列的取值。它们逐词拆开后全部命中标签词表，按「全是标签词」判为栏位名并拦截；
    只要出现一个非标签词（如「恒温干燥箱」）就认为可能是真实仪器名，予以放行。
    """
    text: str = _clean_value(value)
    if not text:
        return True
    if text in _EQUIP_NON_NAME_CELLS or text in _HEADER_ONLY_VALUES or text in _EQUIP_ORIGIN_WORDS:
        return True
    tokens: List[str] = [token for token in _EQUIP_LABEL_SPLIT_RE.split(text) if token]
    if not tokens:
        return True
    return all(token in _EQUIP_LABEL_TOKENS for token in tokens)


def _strip_pair_name(raw: str) -> str:
    """清理「名称（编号）」配对里的名称：去分隔符与尾部孤立括号（成对括注保留）"""
    text: str = _clean_value(raw).strip(" \u3000、,，;；:：|-")
    left: int = text.count("（") + text.count("(")
    right: int = text.count("）") + text.count(")")
    if left > right and text.endswith(("（", "(")):
        text = text[:-1].rstrip()
    return text


def _is_equipment_paragraph_break(line: str) -> bool:
    """仪器清单段落边界：新小节标题 / 新表标题 / 注释行

    段落式仪器清单本身是多行长文本，不能套用 `_is_section_end`（那里「长于 40 字即结束」，
    会把清单第一行就当成段落结束，整段仪器全丢）。
    """
    return bool(
        re.match(r"^\s*\d{1,2}(?:\.\d{1,2})+\s*\S", line)
        or re.match(r"^\s*[（(]?\s*[一二三四五六七八九十]+\s*[）)、.．]", line)
        or re.match(r"^\s*表\s*\d+\s*[-－—.．]\s*\d+", line)
        or re.match(r"^\s*(?:注|说明)\s*[:：]", line)
    )


def _collect_equipment_paragraph(lines: List[str], start: int, total: int) -> Tuple[str, int]:
    """把仪器清单段落的连续行拼成一段文本，返回 (段落文本, 下一行位置)

    PDF 文本层按版面宽度折行，常在「标准恒温水/浴（ZDJC-4673）」这种位置把「名称（编号）」
    从中间切开，因此续行直接拼接、不加空格；遇到空行或新章节标题才停止。
    """
    buffer: str = ""
    index: int = start
    while index < total and len(buffer) < _EQUIP_PARAGRAPH_MAX_CHARS:
        line: str = lines[index].strip()
        if not line:
            break
        if _is_equipment_paragraph_break(line):
            break
        buffer += line
        index += 1
    return buffer, index


def _is_section_end(line: str) -> bool:
    """仪器表区域结束信号：新章节 / 新表标题 / 正文长段落"""
    if len(line) > 40:
        return True
    return bool(
        re.match(r"^\s*[（(]?\s*[一二三四五六七八九十]+\s*[）)、.．]", line)
        or re.match(r"^\s*表\s*\d+\s*[-－—.．]\s*\d+", line)
        or re.match(r"^\s*(?:注|说明)\s*[:：]", line)
    )


def _equipment_name_from_tokens(raw: str) -> str:
    """从「序号/名称/型号/产地/编号」混排的一行里取出仪器名称（第一个中文词）"""
    text: str = re.sub(r"[|｜]", " ", str(raw or ""))
    text = re.sub(r"^\s*\d{1,3}\s*[.、)）]?\s*", "", text)
    for token in text.split():
        candidate: str = _clean_value(token)
        if not (2 <= len(candidate) <= 20):
            continue
        if not re.fullmatch(r"[\u4e00-\u9fa5（）()·\-]{2,20}", candidate):
            continue
        if candidate in _EQUIP_NON_NAME_CELLS or candidate in _EQUIP_ORIGIN_WORDS:
            continue
        if is_equipment_label(candidate):
            continue
        return candidate
    return ""


def _read_equipment_row(
    lines: List[str], start: int, total: int
) -> Tuple[str, str, int]:
    """读一条「单元格被拆行」的仪器记录，返回 (名称, 编号, 下一行位置)

    报告表格常被 OCR/文本层线性化为「序号 / 名称 / 型号 / （括注） / 产地 / 编号」逐行排列，
    名称与编号不在同一行。这里在序号行之后按顺序找名称，再在同一行区间内找编号；
    找不到编号也返回名称（业务口径：无编号的仪器仍要出现在报告汇总里，只是不进 LIMS 台账）。
    """
    name: str = ""
    code: str = ""
    index: int = start
    scanned: int = 0
    while index < total and scanned < 10:
        line: str = lines[index].strip()
        if not line:
            index += 1
            continue
        if re.fullmatch(r"\d{1,3}", line):
            # 下一条记录开始（尚未拿到名称说明本行不是数据行）
            break
        if _is_section_end(line):
            break
        code_match = _EQUIP_CODE_RE.search(line)
        if not name:
            if code_match:
                name = _equipment_name_from_tokens(line[: code_match.start()])
                code = code_match.group(0)
                scanned += 1
                index += 1
                continue
            candidate: str = _clean_value(line)
            if (
                2 <= len(candidate) <= 20
                and re.fullmatch(r"[\u4e00-\u9fa5（）()·\-]{2,20}", candidate)
                and candidate not in _EQUIP_NON_NAME_CELLS
                and candidate not in _EQUIP_ORIGIN_WORDS
            ):
                name = candidate
        elif code_match and not code:
            code = code_match.group(0)
            index += 1
            break
        scanned += 1
        index += 1
    return name, code, index


def _has_equipment_context(lines: List[str], index: int) -> bool:
    """判断「唯一性编号」表头前 4 行内是否有仪器/型号等上下文，避免误入人员表"""
    for back in range(max(0, index - 4), index):
        if re.search(r"仪器|设备|型\s*号", lines[back] or ""):
            return True
    return False


def _build_equipment_from_text(text: str) -> List[Dict[str, Any]]:
    """从文本层还原「一台设备一行」的候选记录（无表格网格时的兜底）

    只在出现「仪器设备/设备名称/唯一性编号/仪器设备投入一览表」等表头信号后生效，
    遇到新章节/新表标题/长段落即退出，避免把人员表、样品表里的序号行误当成仪器。
    """
    records: List[Dict[str, Any]] = []
    seen: set = set()

    def _append(name: str, code: str, page: int) -> None:
        clean_name: str = _clean_value(name)
        if not clean_name or is_equipment_label(clean_name):
            return
        clean_no: str = _normalize_equipment_no(code)
        key: str = clean_no or _norm(clean_name)
        if not key or key in seen:
            return
        seen.add(key)
        records.append(
            {
                "name": clean_name,
                "no": clean_no,
                "model": "",
                "page": int(page or 0),
            }
        )

    for page, body in _page_blocks(text):
        lines: List[str] = [line.strip() for line in (body or "").splitlines()]
        in_region: bool = False
        index: int = 0
        total: int = len(lines)
        while index < total:
            line: str = lines[index]
            if not line:
                index += 1
                continue
            if _EQUIP_TABLE_HEAD_RE.search(line) or (
                _EQUIP_NO_HEAD_RE.match(line) and _has_equipment_context(lines, index)
            ):
                in_region = True
                index += 1
                continue
            if not in_region:
                index += 1
                continue
            # 段落式清单（「名称（编号）、名称（编号）…」）：先按括号配对整段拆台，
            # 否则会被下一条「长段落即段落结束」的规则直接判定为区域结束，一台都抽不到
            if _EQUIP_CODE_RE.search(line):
                paragraph, next_index = _collect_equipment_paragraph(lines, index, total)
                pair_count: int = 0
                for matched in _EQUIP_PAREN_PAIR_RE.finditer(paragraph):
                    _append(_strip_pair_name(matched.group("name")), matched.group("code"), page)
                    pair_count += 1
                if pair_count >= 2:
                    index = max(index + 1, next_index)
                    continue
            if _is_section_end(line):
                in_region = False
                index += 1
                continue
            # 同行配对：名称与编号在同一行（常见于文本层把一行单元格拼接完整的情况）
            code_match = _EQUIP_CODE_RE.search(line)
            if code_match:
                _append(_equipment_name_from_tokens(line[: code_match.start()]), code_match.group(0), page)
                index += 1
                continue
            # 逐行排列：序号行 → 后续行取名称/编号
            if re.fullmatch(r"\d{1,3}", line):
                name, code, next_index = _read_equipment_row(lines, index + 1, total)
                if name:
                    _append(name, code, page)
                index = max(index + 1, next_index)
                continue
            index += 1
    return records[:MAX_ARRAY_ITEMS]


def _merge_equipment(
    primary: List[Dict[str, Any]], secondary: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """合并网格候选与文本层候选：网格优先，文本层只补网格没有的仪器"""
    merged: List[Dict[str, Any]] = list(primary or [])
    keys: set = set()
    for item in merged:
        code: str = _normalize_equipment_no(item.get("no"))
        keys.add(code or _norm(item.get("name")))
    for item in secondary or []:
        code = _normalize_equipment_no(item.get("no"))
        key: str = code or _norm(item.get("name"))
        if not key or key in keys:
            continue
        keys.add(key)
        merged.append(item)
        if len(merged) >= MAX_ARRAY_ITEMS:
            break
    return merged


def _build_equipment(tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从表格网格还原「一台设备一行」：名称 / 编号 / 型号 三列同行配对"""
    records: List[Dict[str, Any]] = []
    for table in tables or []:
        headers: List[str] = [str(header) for header in (table.get("headers") or [])]
        name_index: int = _column_index(headers, EQUIPMENT_NAME_LABELS, allow_generic=True)
        if name_index < 0:
            continue
        no_index: int = _column_index(headers, EQUIPMENT_NO_LABELS)
        model_index: int = _column_index(headers, EQUIPMENT_MODEL_LABELS)
        for row in table.get("rows") or []:
            name: str = _cell(row, name_index)
            if not name or is_equipment_label(name):
                continue
            records.append(
                {
                    "name": name,
                    "no": _normalize_equipment_no(_cell(row, no_index)),
                    "model": _cell(row, model_index),
                    "page": int(table.get("page") or 0),
                }
            )
            if len(records) >= MAX_ARRAY_ITEMS:
                return records
    return records


def _build_test_users(tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从表格网格还原人员：姓名 / 证书编号 / 职称 / 岗位 同行配对"""
    records: List[Dict[str, Any]] = []
    for table in tables or []:
        headers: List[str] = [str(header) for header in (table.get("headers") or [])]
        name_index: int = _column_index(headers, USER_NAME_LABELS)
        if name_index < 0:
            continue
        cert_index: int = _column_index(headers, USER_CERT_LABELS)
        title_index: int = _column_index(headers, USER_TITLE_LABELS)
        post_index: int = _column_index(headers, USER_POST_LABELS)
        for row in table.get("rows") or []:
            name: str = _cell(row, name_index)
            if not name or name in {"姓名", "/"}:
                continue
            item: Dict[str, Any] = {"testUserName": name, "page": int(table.get("page") or 0)}
            cert: str = _cell(row, cert_index)
            title: str = _cell(row, title_index)
            post: str = _cell(row, post_index)
            if cert and cert != "/":
                item["testUserCertNo"] = cert
            if title and title != "/":
                item["testUserTitle"] = title
            if post and post != "/":
                item["testUserPost"] = post
            records.append(item)
            if len(records) >= MAX_ARRAY_ITEMS:
                return records
    return records


def _label_windows(body: str, labels: Tuple[str, ...], width: int = 200) -> List[Tuple[int, int]]:
    """返回标签锚定的字符窗口（标签位置起，向后 width 个字符），用于区分检测依据与判定依据"""
    windows: List[Tuple[int, int]] = []
    text: str = body or ""
    for label in labels:
        for matched in re.finditer(re.escape(label), text):
            windows.append((matched.start(), min(len(text), matched.start() + width)))
    return windows


def _in_windows(position: int, windows: List[Tuple[int, int]]) -> bool:
    for start, end in windows:
        if start <= position < end:
            return True
    return False


def _build_standards(text: str) -> List[Dict[str, Any]]:
    """从正文按标准编号正则取「检测依据」候选（含页码），名称交给模型在片段内补全；
    落在判定依据标签窗口内的编号不计入，避免与 judgStandards 串栏"""
    records: List[Dict[str, Any]] = []
    seen: set = set()
    for page_no, body in _page_blocks(text):
        windows: List[Tuple[int, int]] = _label_windows(body or "", JUDG_LABELS)
        for matched in STANDARD_CODE_RE.finditer(body or ""):
            if _in_windows(matched.start(), windows):
                continue
            code: str = re.sub(r"\s+", "", matched.group(0))
            code = code.replace("—", "-").replace("~", "-")
            if code in seen:
                continue
            seen.add(code)
            records.append({"code": code, "page": page_no})
            if len(records) >= MAX_ARRAY_ITEMS:
                return records
    return records


def _build_judg_standards(text: str) -> List[Dict[str, Any]]:
    """从正文「判定依据/评定依据/验收依据…」标签窗口内取标准编号候选（含页码）"""
    records: List[Dict[str, Any]] = []
    seen: set = set()
    for page_no, body in _page_blocks(text):
        text_body: str = body or ""
        for start, end in _label_windows(text_body, JUDG_LABELS):
            for matched in STANDARD_CODE_RE.finditer(text_body[start:end]):
                code: str = re.sub(r"\s+", "", matched.group(0))
                code = code.replace("—", "-").replace("~", "-")
                if code in seen:
                    continue
                seen.add(code)
                records.append({"code": code, "page": page_no})
                if len(records) >= MAX_ARRAY_ITEMS:
                    return records
    return records


def build_candidates(
    text: str,
    table_fields: Optional[Dict[str, List[str]]] = None,
    tables: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """装配「目标字段 → 候选值」，并给出覆盖率与预装配数组"""
    fields: Dict[str, List[Dict[str, Any]]] = {}
    page_index: Dict[str, int] = {}
    tables = tables or []

    for entry in _collect_kv_lines(text):
        field: str = _match_field(str(entry.get("label", "")))
        if not field:
            continue
        limit: int = _MULTI_VALUE_LIMIT if field in MULTI_VALUE_FIELDS else (10 if field in ARRAY_FIELDS else MAX_CANDIDATES)
        _add_candidate(
            fields.setdefault(field, []),
            entry.get("value"),
            int(entry.get("page") or 0),
            "kv",
            str(entry.get("label", "")),
            page_index,
            limit,
            field=field,
        )

    for table in tables:
        headers: List[str] = [str(header) for header in (table.get("headers") or [])]
        page: int = int(table.get("page") or 0)
        for column, header in enumerate(headers):
            field = _match_field(header)
            if not field:
                continue
            limit = _MULTI_VALUE_LIMIT if field in MULTI_VALUE_FIELDS else (10 if field in ARRAY_FIELDS else MAX_CANDIDATES)
            for row in table.get("rows") or []:
                if column < len(row):
                    _add_candidate(fields.setdefault(field, []), row[column], page, "table", header, page_index, limit, field)

    cell_page: Dict[str, int] = {}
    for table in tables:
        table_page: int = int(table.get("page") or 0)
        for row in table.get("rows") or []:
            for cell in row:
                key = _norm(str(cell))
                if key and key not in cell_page:
                    cell_page[key] = table_page

    for label, values in (table_fields or {}).items():
        field = _match_field(label)
        if not field:
            continue
        limit = _MULTI_VALUE_LIMIT if field in MULTI_VALUE_FIELDS else (10 if field in ARRAY_FIELDS else MAX_CANDIDATES)
        for value in values or []:
            page = page_index.get(_norm(value), 0) or cell_page.get(_norm(value), 0)
            _add_candidate(fields.setdefault(field, []), value, page, "table_kv", label, page_index, limit, field)

    arrays: Dict[str, List[Dict[str, Any]]] = {
        # 表格网格优先；PDF 无矢量框线/扫描件时（网格为空）用文本层仪器行兜底，
        # 保证「仪器名称-唯一性编号」仍以「一台一条」的候选形式送入模型
        "equipment": _merge_equipment(_build_equipment(tables), _build_equipment_from_text(text)),
        "testUsers": _build_test_users(tables),
        "judgStandards": _build_judg_standards(text),
        "detectionStandards": _build_standards(text),
    }
    _resolve_cross_field_duplicates(fields)
    result: Dict[str, Any] = {"fields": fields, "arrays": arrays}
    result["coverage"] = coverage(result)
    _assign_ids(result)
    return result


def coverage(result: Dict[str, Any]) -> Dict[str, Any]:
    """统计目标字段的候选覆盖率（缺失字段清单供定向补抽与审核三态判定使用）"""
    fields: Dict[str, List[Dict[str, Any]]] = result.get("fields") or {}
    arrays: Dict[str, List[Dict[str, Any]]] = result.get("arrays") or {}
    filled: List[str] = []
    missing: List[str] = []
    for field in FIELD_LABELS:
        if arrays.get(field) or fields.get(field):
            filled.append(field)
        else:
            missing.append(field)
    total: int = len(FIELD_LABELS)
    return {
        "filled": len(filled),
        "total": total,
        "missing": missing,
        "ratio": round(len(filled) / total, 3) if total else 0.0,
    }


def _assign_ids(result: Dict[str, Any]) -> None:
    """给每条候选分配全局唯一编号（E1…），模型只引用编号，回填时由编号定位原值

    编号必须「幂等全量重排」：augment_missing 会在首轮装配之后再次调用本函数，
    若只给「还没有编号」的条目补号，字段会被重新排号而数组保留旧号，
    就会出现「同一编号指向两个不同字段」（如 entrustNo=E9 与 detectionStandards=E9 撞号），
    回填时把 A 字段的值写进 B 字段。
    """
    fields: Dict[str, List[Dict[str, Any]]] = result.get("fields") or {}
    arrays: Dict[str, List[Dict[str, Any]]] = result.get("arrays") or {}

    # 1) 先清空所有旧编号，保证重排后编号与条目一一对应
    for bucket in list(fields.values()) + list(arrays.values()):
        for item in bucket or []:
            if isinstance(item, dict):
                item.pop("id", None)

    counter: int = 1
    # 2) 字段：按 FIELD_LABELS 顺序排号（保证同一份文本编号稳定），未登记的字段桶追加在后
    ordered_fields: List[str] = [field for field in FIELD_LABELS if field in fields]
    ordered_fields += [field for field in fields if field not in FIELD_LABELS]
    for field in ordered_fields:
        for item in fields.get(field, []) or []:
            if not isinstance(item, dict):
                continue
            item["id"] = f"E{counter}"
            counter += 1

    # 3) 预装配数组：按固定顺序排号，编号接在字段之后，确保与字段不重叠
    ordered_arrays: List[str] = [name for name in ("equipment", "testUsers", "judgStandards", "detectionStandards") if name in arrays]
    ordered_arrays += [name for name in arrays if name not in ordered_arrays]
    for name in ordered_arrays:
        for item in arrays.get(name) or []:
            if not isinstance(item, dict):
                continue
            item["id"] = f"E{counter}"
            counter += 1

    # 4) 自检：编号必须全局唯一，出现重复立即暴露（重复的编号会让回填串字段）
    seen: Dict[str, str] = {}
    for field in ordered_fields:
        for item in fields.get(field, []) or []:
            if isinstance(item, dict):
                seen[str(item.get("id"))] = field
    duplicates: List[str] = []
    for name in ordered_arrays:
        for item in arrays.get(name) or []:
            if not isinstance(item, dict):
                continue
            identifier: str = str(item.get("id") or "")
            if identifier in seen:
                duplicates.append(f"{identifier}({seen[identifier]}/{name})")
    if duplicates:
        logger.error("候选编号重复（回填可能串字段）：%s", duplicates)


# 候选表单元格展示宽度（仅影响入模渲染，不影响候选存储与最终回填的完整值）
_PROMPT_CELL_CHARS = 60


def _render_cell(value: Any, limit: int = _PROMPT_CELL_CHARS) -> str:
    """候选值展示：超长时截断并标注剩余字数（回填仍取完整值）"""
    text: str = str(value if value is not None else "").replace("\t", " ")
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…(+{len(text) - limit})"


def render_prompt(result: Dict[str, Any], max_lines: int = 160) -> str:
    """把候选表渲染成紧凑 TSV，作为「模型只需映射」的输入（比送整篇片段省一个量级 token）

    渲染策略：**按轮次轮询各字段**——先保证每个有候选的字段至少出现 1 行，再逐轮追加，
    避免某个字段候选过多（如检测项目 20 项）把后续字段整块挤出候选表。
    """
    fields: Dict[str, List[Dict[str, Any]]] = result.get("fields") or {}
    arrays: Dict[str, List[Dict[str, Any]]] = result.get("arrays") or {}
    lines: List[str] = ["编号\t字段\t报告原标签\t值\t页码"]
    # 预留给数组区块（仪器/人员/判定标准/检测标准）的行数
    budget: int = max(max_lines - 5, len(lines) + 1)
    field_names: List[str] = [name for name in FIELD_LABELS if fields.get(name)]
    max_depth: int = max((len(fields.get(name) or []) for name in field_names), default=0)
    truncated_fields: List[str] = []
    for round_index in range(max_depth):
        for field in field_names:
            items: List[Dict[str, Any]] = fields.get(field) or []
            if round_index >= len(items):
                continue
            if len(lines) >= budget:
                if field not in truncated_fields:
                    truncated_fields.append(field)
                continue
            item: Dict[str, Any] = items[round_index]
            lines.append(
                "{id}\t{field}\t{label}\t{value}\tp{page}".format(
                    id=item.get("id", ""),
                    field=field,
                    label=item.get("label", ""),
                    value=_render_cell(item.get("value", "")),
                    page=item.get("page", 0),
                )
            )
    if truncated_fields:
        logger.info("候选表渲染超出预算，已截断字段后续候选：%s", truncated_fields)
    for name in ("equipment", "testUsers", "judgStandards", "detectionStandards"):
        items: List[Dict[str, Any]] = arrays.get(name) or []
        if not items:
            continue
        rendered: List[str] = []
        for item in items[:15]:
            pairs: str = "/".join(
                f"{key}={value}" for key, value in item.items() if key != "id" and value not in ("", None)
            )
            rendered.append(f'{item.get("id", "")}:{pairs}')
        lines.append(f"[{name}] " + " ; ".join(rendered))
    return "\n".join(lines)


def _bigram_overlap(left: str, right: str) -> float:
    """二字组重合度：用于「唯性编号一 / 唯一性编号」这类 OCR 插字、错字的模糊命中"""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if len(left) < 2 or len(right) < 2:
        return 1.0 if left in right or right in left else 0.0
    left_pairs = {left[index : index + 2] for index in range(len(left) - 1)}
    right_pairs = {right[index : index + 2] for index in range(len(right) - 1)}
    inter = len(left_pairs & right_pairs)
    return inter / float(min(len(left_pairs), len(right_pairs)))


def _fuzzy_match_field(label: str) -> str:
    """别名模糊匹配（仅用于「补抽」阶段）：只容忍写法差异/水印插字，不容忍语义不同

    从严规则（依次尝试，命中即返回，多重命中取最长别名的字段）：
    1) 先走正常匹配（完全相等 / 包含 / 等长子序列）；
    2) 去掉通用后缀（名称/单号/位/编/日期/证书…）后核心完全相等；
    3) 核心等长且相似度 ≥ 0.66（水印插字、单字错字）；
    4) 核心互为子串且长度差 ≤ 1。
    """
    exact: str = _match_field(label)
    if exact:
        return exact
    candidate_core: str = _core(label)
    if len(candidate_core) < 2:
        return ""
    best_field: str = ""
    best_length: int = 0
    for field, aliases in FIELD_LABELS.items():
        for alias in aliases:
            alias_core: str = _core(alias)
            if len(alias_core) < 2:
                continue
            matched: bool = alias_core == candidate_core
            if not matched and len(alias_core) == len(candidate_core):
                matched = SequenceMatcher(None, alias_core, candidate_core).ratio() >= 0.66
            if not matched and abs(len(alias_core) - len(candidate_core)) <= 1:
                matched = alias_core in candidate_core or candidate_core in alias_core
            if matched and len(alias_core) > best_length:
                best_field, best_length = field, len(alias_core)
    return best_field


def augment_missing(
    text: str,
    result: Dict[str, Any],
    table_fields: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """定向补抽（规则版）：对未覆盖字段做别名模糊匹配与表格键模糊匹配，不调用模型、成本为 0

    这是覆盖率闭环的第一层：先把「标签写法不一致/水印插字/OCR 错字」造成的漏抽补回来，
    仍然缺失的字段再由模型在给定片段内定向查找（见结构化抽取提示词）。
    """
    missing: List[str] = list((result.get("coverage") or {}).get("missing") or [])
    if not missing:
        return result
    fields: Dict[str, List[Dict[str, Any]]] = result.setdefault("fields", {})
    page_index: Dict[str, int] = {}
    for bucket in fields.values():
        for item in bucket:
            if item.get("page"):
                page_index[_norm(item.get("value"))] = int(item["page"])
    added: List[str] = []
    missing_set = set(missing)

    for entry in _collect_kv_lines(text):
        label: str = str(entry.get("label", ""))
        field: str = _fuzzy_match_field(label)
        if not field or field not in missing_set:
            continue
        if _add_candidate(fields.setdefault(field, []), entry.get("value"), int(entry.get("page") or 0), "fuzzy", label, page_index, MAX_CANDIDATES, field):
            added.append(field)

    for label, values in (table_fields or {}).items():
        field = _fuzzy_match_field(label)
        if not field or field not in missing_set:
            continue
        for value in values or []:
            if _add_candidate(fields.setdefault(field, []), value, page_index.get(_norm(value), 0), "fuzzy_kv", label, page_index, MAX_CANDIDATES, field):
                added.append(field)

    if added:
        result["coverage"] = coverage(result)
        _assign_ids(result)
        logger.info("候选补抽（规则）：补回 %d 个字段 %s", len(set(added)), sorted(set(added)))
    return result


def match_target_field(label: str) -> str:
    """对外暴露：把报告里的标签映射到目标字段名（供审核侧做三态判定）"""
    return _match_field(label)


def _record_issue(
    issues: Optional[List[Dict[str, Any]]],
    field: str,
    reference: str,
    reason: str,
    detail: str,
) -> None:
    """记录被拒绝/忽略的回填请求（留痕供状态与日志使用，不改写字段值）"""
    if issues is None:
        return
    issues.append({"field": field, "reference": reference, "reason": reason, "detail": detail})


def apply_evidence(
    data: Dict[str, Any],
    result: Optional[Dict[str, Any]],
    evidence: Optional[Dict[str, Any]],
    issues: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """按模型给出的候选编号回填/纠正字段值

    模型只被允许「引用候选编号」，值最终取自候选表（原文确定性解析结果），
    因此即使模型把标签配错，纠正后的值仍然是原文里真实存在的那个值。

    类型安全约束（编号必须同时满足「存在 + 属于本字段 + 类型匹配」才回填）：
    1) 候选编号不存在 → 忽略并留痕（unknown_reference）；
    2) 候选编号属于别的字段 → 拒绝并留痕（field_mismatch），避免把 A 字段的值写进 B 字段；
    3) 目标字段是对象数组（detectionStandards/judgStandards/equipment/testUsers）
       或编号指向数组候选 → 不做标量覆盖并留痕（array_field_scalar），避免 list 被写成 str。
    返回 (纠正后的数据, 冲突字段清单)。
    """
    fields: Dict[str, List[Dict[str, Any]]] = (result or {}).get("fields") or {}
    arrays: Dict[str, List[Dict[str, Any]]] = (result or {}).get("arrays") or {}

    # 编号索引同时覆盖「字段候选」与「预装配数组候选」，并记录编号归属
    index: Dict[str, Tuple[str, Dict[str, Any], bool]] = {}
    for field, items in fields.items():
        for item in items or []:
            identifier = str(item.get("id") or "")
            if identifier:
                index.setdefault(identifier, (field, item, False))
    for field, items in arrays.items():
        for item in items or []:
            identifier = str(item.get("id") or "")
            if identifier:
                index.setdefault(identifier, (field, item, True))

    corrected: Dict[str, Any] = dict(data or {})
    conflicts: List[str] = []
    for field, reference in (evidence or {}).items():
        if not isinstance(reference, str) or not isinstance(field, str):
            continue
        # 数组字段常被模型写成「E5,E6,E7」：逐条校验归属；全部命中自身数组则视为合法引用，
        # 值仍由对象化步骤从候选（原文）产出，这里不做标量覆盖，也不误报 unknown_reference
        refs: List[str] = [part.strip() for part in reference.split(",") if part.strip()]
        if len(refs) > 1 and field in STRUCTURED_ARRAY_FIELDS:
            own_ids: set = {
                str(item.get("id") or "")
                for item in (arrays.get(field) or [])
                if isinstance(item, dict)
            }
            if own_ids and all(ref in own_ids for ref in refs):
                continue
            for ref in refs:
                if ref not in index:
                    _record_issue(issues, field, ref, "unknown_reference", "候选编号不存在")
                elif index[ref][0] != field:
                    _record_issue(
                        issues, field, ref, "field_mismatch", f"候选编号 {ref} 属于字段 {index[ref][0]}"
                    )
            continue
        # 检测对象三层字段（检测参数/检测内容/检测项目）允许「一字段多候选」：
        # 报告表格逐一列举时（一行一个参数），按原文顺序把自有候选值合并成多值字符串，
        # 避免只取到第一条；跨字段引用仍拒绝，不做跨字段写值。
        if len(refs) > 1 and field in MULTI_VALUE_FIELDS:
            own_values: List[str] = []
            for ref in refs:
                ref_hit: Optional[Tuple[str, Dict[str, Any], bool]] = index.get(ref)
                if ref_hit is None:
                    _record_issue(issues, field, ref, "unknown_reference", "候选编号不存在")
                    logger.warning("候选编号回填忽略：%s 引用的 %s 不存在", field, ref)
                    continue
                ref_owner, ref_item, ref_is_array = ref_hit
                if ref_owner != field or ref_is_array:
                    _record_issue(
                        issues, field, ref, "field_mismatch", f"候选编号 {ref} 属于字段 {ref_owner}"
                    )
                    logger.warning("候选编号回填拒绝：%s 引用的 %s 属于字段 %s", field, ref, ref_owner)
                    continue
                ref_value: str = _clean_value(ref_item.get("value"))
                if ref_value:
                    own_values.append(ref_value)
            merged: str = _join_multi_values(own_values)
            if merged:
                corrected[field] = merged
            continue
        hit: Optional[Tuple[str, Dict[str, Any], bool]] = index.get(reference.strip())
        if hit is None:
            _record_issue(issues, field, reference, "unknown_reference", "候选编号不存在")
            logger.warning("候选编号回填忽略：%s 引用的 %s 不存在", field, reference)
            continue
        owner_field, item, is_array_item = hit
        if owner_field != field:
            # 编号属于另一个字段（含历史撞号场景）：拒绝回填，绝不跨字段写值
            _record_issue(
                issues,
                field,
                reference,
                "field_mismatch",
                f"候选编号 {reference} 属于字段 {owner_field}",
            )
            logger.warning("候选编号回填拒绝：%s 引用的 %s 属于字段 %s", field, reference, owner_field)
            continue
        if is_array_item or field in STRUCTURED_ARRAY_FIELDS:
            # 数组字段的值由对象化步骤产出，标量候选不允许覆盖
            _record_issue(
                issues,
                field,
                reference,
                "array_field_scalar",
                "数组字段不接受标量回填",
            )
            logger.warning("候选编号回填忽略：%s 是对象数组字段，不按标量回填（%s）", field, reference)
            continue
        candidate: str = _clean_value(item.get("value"))
        if not candidate:
            continue
        current: Any = corrected.get(field)
        current_text: str = _clean_value(current) if not isinstance(current, list) else " ".join(
            _clean_value(part) for part in current
        )
        if not current_text:
            corrected[field] = candidate
            continue
        left: str = _norm(current_text)
        right: str = _norm(candidate)
        if left == right:
            continue
        if left in right or right in left:
            # 一方是另一方的片段：以候选（原文逐字）为准，避免模型截断或拼接
            corrected[field] = candidate
            continue
        if field in _DATE_FIELDS and (_date_key(left) or _date_key(right)):
            # 日期字段保留模型归一后的写法，避免把 2026-02-26 换回 2026年2月26日
            if _date_key(left) != _date_key(right):
                conflicts.append(field)
            continue
        # 硬冲突：候选值来自原文逐字解析，可信度高于模型自述，回填候选并记录冲突
        corrected[field] = candidate
        conflicts.append(field)
    return corrected, sorted(set(conflicts))


# 只有可信来源（表格单元格 / 表格键值 / 正文 KV 行）才允许回补结果，
# fuzzy 来源是别名模糊匹配，值可能错位，不能直接写进最终字段
_FILLABLE_SOURCES = frozenset({"table", "table_kv", "kv"})


def fill_from_candidates(
    data: Dict[str, Any], result: Optional[Dict[str, Any]]
) -> Tuple[Dict[str, Any], List[str]]:
    """候选回补：把「候选表已有值、但结构化结果为空的字段」补齐

    `field_state()==mapped_missing` 的字段说明原文里确实解析到了值，只是没落到最终结构里；
    若不回补，下游审核会把「抽取/映射缺陷」误判成「报告漏填」。
    这里只采信高可信来源（表格/KV 行），跳过 fuzzy_* 以避免把模糊匹配的脏值写进结果。
    返回 (补齐后的数据, 被回补的字段名)。
    """
    filled: List[str] = []
    fields: Dict[str, List[Dict[str, Any]]] = (result or {}).get("fields") or {}
    if not isinstance(data, dict) or not fields:
        return data, filled
    for field in FIELD_LABELS:
        if field in STRUCTURED_ARRAY_FIELDS:
            # 对象数组字段由对象化步骤产出，禁止用标量回补（避免 list 被写成 str）
            continue
        current: Any = data.get(field)
        if current not in (None, "", [], {}):
            continue
        if field in MULTI_VALUE_FIELDS:
            # 检测对象三层字段是多值字段：把可信来源的候选全部按原文顺序合并后回补，
            # 只补第一条会把「检测项目表逐行列举」的其他参数丢掉
            fillable_values: List[str] = []
            for multi_item in fields.get(field) or []:
                if not isinstance(multi_item, dict):
                    continue
                if str(multi_item.get("source") or "") not in _FILLABLE_SOURCES:
                    continue
                multi_value: str = _clean_value(multi_item.get("value"))
                if multi_value and _value_acceptable(field, multi_value):
                    fillable_values.append(multi_value)
            merged_fill: str = _join_multi_values(fillable_values)
            if merged_fill:
                data[field] = merged_fill
                filled.append(field)
            continue
        for item in fields.get(field) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("source") or "") not in _FILLABLE_SOURCES:
                continue
            value: str = _clean_value(item.get("value"))
            if field in ("reportNo", "entrustNo", "taskNo", "sampleNo"):
                value = _trim_number_value(value)
            if not value or not _value_acceptable(field, value):
                continue
            data[field] = value
            filled.append(field)
            break
    return data, filled


def field_state(field: str, result: Optional[Dict[str, Any]], value: Any = None, text: str = "") -> str:
    """字段三态判定（供审核使用）：
    ok              值已取到
    mapped_missing  有候选但结构化值为空 —— 属于抽取/映射缺陷，应回补抽，不应判「报告缺项」
    unreadable      原文有该标签但没有可用值 —— 版式/OCR 导致无法读取，判「待确认」
    absent          原文根本没有该标签 —— 才能判「报告缺失」
    """
    if value not in (None, "", [], {}):
        return "ok"
    payload: Dict[str, Any] = result or {}
    if (payload.get("fields") or {}).get(field) or (payload.get("arrays") or {}).get(field):
        return "mapped_missing"
    for alias in FIELD_LABELS.get(field, []):
        if alias and alias in (text or ""):
            return "unreadable"
    return "absent"


