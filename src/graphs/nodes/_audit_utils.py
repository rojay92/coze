"""审核工作流 - 代码化审核公共工具

提供 JSON 解析、字符串归一化、日期解析与比对、集合包含判断、编码正则校验等能力，
供各维度审核节点在无需调用大模型时，基于 LIMS 系统数据(lims_system_data)与抽取的结构化字段做比对判断。
"""
import json
import logging
import re
import unicodedata
from datetime import datetime, date
from typing import Any, Dict, List, Optional, Tuple

from graphs.nodes._origin_texts import read_origin_texts
from graphs.nodes._validity_flag import origin_file_indices, origin_invalid_indices

logger = logging.getLogger(__name__)

# 审核结论统一词表（对外只允许出现这三种取值；「不合规」等历史写法统一归并为「不通过」）
STATUS_PASS: str = "通过"
STATUS_FAIL: str = "不通过"
STATUS_INVALID: str = "不合规"  # 历史词表，仅做输入兼容，对外不再输出
STATUS_PENDING: str = "待确认"

# 一致性对比子项词表
MATCH_SAME: str = "一致"
MATCH_DIFF: str = "不一致"
MATCH_PENDING: str = "待确认"

# 非终态结论的各类历史写法，统一归一为「待确认」
# 注意：跳过/未执行按业务口径（C2）同样计入「待确认」，不再作为独立状态对外展示
PENDING_ALIASES = {
    "待确认",
    "需确认",
    "无法判定",
    "无法确认",
    "未确认",
    "未执行",
    "未审核",
    "跳过",
    "人工复核",
    "待人工",
}

# 严重度权重：不通过/不一致 > 待确认 > 通过/一致；空串（无结论）不参与聚合
STATUS_RANK: Dict[str, int] = {
    "不通过": 3,
    "不一致": 3,
    "不合规": 3,
    "不合格": 3,
    "不符合": 3,
    "待确认": 2,
    "需确认": 2,
    "通过": 1,
    "一致": 1,
    "符合": 1,
    "合格": 1,
    "": 0,
}


def normalize_status(value: Any, default: str = "") -> str:
    """把各种历史写法统一为 通过/不通过/待确认 三态（无法识别时返回 default）

    - 「不合规 / 不一致 / 不合格 / 不符合」等失败语义统一归并为「不通过」
    - 「未执行 / 跳过 / 无法判定 / 需确认」等非终态写法统一归并为「待确认」
    """
    text = str(value or "").strip()
    if not text:
        return default
    if text in PENDING_ALIASES:
        return STATUS_PENDING
    if any(marker in text for marker in ("无法判定", "无法确认", "待确认", "需确认", "未执行", "跳过")):
        return STATUS_PENDING
    if text in ("通过", "符合", "合格", "一致"):
        return STATUS_PASS
    if text in (STATUS_INVALID, "不通过", "不符合", "不合格", "不一致", "未通过", "失败"):
        return STATUS_FAIL
    return default or text


def normalize_match(value: Any, default: str = "") -> str:
    """一致性比对子项归一为 一致/不一致/待确认（无法识别时返回 default）"""
    text = str(value or "").strip()
    if not text:
        return default
    if text in PENDING_ALIASES or any(
        marker in text for marker in ("无法比对", "无法判定", "未比对", "部分一致")
    ):
        return MATCH_PENDING
    if text in ("不一致", "不通过", "不符合", "不合格", "不合规", "未通过", "失败"):
        return MATCH_DIFF
    if text in ("一致", "通过", "符合", "合格"):
        return MATCH_SAME
    return default or text


def aggregate_status(values: Any, style: str = "pass") -> str:
    """多结论聚合：不通过/不一致 > 待确认 > 通过/一致；空串不参与聚合

    :param values: 任意可迭代的状态集合
    :param style: pass=输出 通过/不通过/待确认；match=输出 一致/不一致/待确认
    :return: 聚合后的状态；全部为空时返回空串
    """
    items = values if isinstance(values, (list, tuple, set)) else [values]
    worst: str = ""
    worst_rank: int = -1
    for raw in items:
        text = str(raw or "").strip()
        if not text:
            continue
        rank = STATUS_RANK.get(text, 0)
        if rank > worst_rank:
            worst_rank = rank
            worst = text
    if not worst:
        return ""
    normalized = normalize_status(worst)
    if style == "match":
        return normalize_match(worst)
    return normalized if normalized in (STATUS_PASS, STATUS_FAIL, STATUS_PENDING) else STATUS_PENDING


def pending_meta(reason: str) -> Dict[str, Any]:
    """「待确认」结论的公共字段：状态 + 原因（原因用于人工复核，不进入问题清单）"""
    return {"status": STATUS_PENDING, "reason": str(reason or "").strip()}

# 单次入模文本字符上限（超长报告裁剪，避免超出模型上下文导致审核失效）
# doubao-seed 系列上下文充足，中文约 1.5 token/字，6 万字符≈9 万 token，仍在安全区间
LLM_TEXT_LIMIT = 60000


def clip_for_llm(text: Any, limit: int = LLM_TEXT_LIMIT, title: str = "文本") -> str:
    """超长文本裁剪：保留头部 60% + 尾部 40%，中间标注省略量并记录告警日志

    仅作用于「送入大模型」的文本；代码规则扫描（错别字、仪器编号配对等）仍使用全文。
    """
    raw = text if isinstance(text, str) else ""
    if len(raw) <= limit:
        return raw
    head_len = int(limit * 0.6)
    tail_len = limit - head_len
    omitted = len(raw) - head_len - tail_len
    logger.warning("%s 超长（%d 字符），入模裁剪为头 %d + 尾 %d，省略 %d 字符", title, len(raw), head_len, tail_len, omitted)
    return raw[:head_len] + f"\n\n……（中间省略 {omitted} 字符，可能未覆盖全文）……\n\n" + raw[-tail_len:]


def text_coverage(text: Any, limit: int = LLM_TEXT_LIMIT) -> Dict[str, Any]:
    """计算文本入模覆盖情况，用于向审核结论透出「是否覆盖全文」

    返回字段：
    - total_chars：原文总字符数
    - covered_chars：实际送入模型的字符数
    - omitted_chars：被裁剪掉的字符数
    - truncated：是否发生裁剪
    - limit：当前入模上限
    """
    raw = text if isinstance(text, str) else ""
    total = len(raw)
    truncated = total > limit
    covered = limit if truncated else total
    return {
        "total_chars": total,
        "covered_chars": covered,
        "omitted_chars": total - covered,
        "truncated": truncated,
        "limit": limit,
    }


def load_json(text: Any) -> Dict[str, Any]:
    """安全解析 JSON/文本为 dict，失败返回 {}"""
    if isinstance(text, dict):
        return text
    if isinstance(text, str) and text.strip():
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
            return {}
        except json.JSONDecodeError:
            return {}
    return {}


def norm(s: Any) -> str:
    """归一化字符串：去空白、全角空格，转小写，去常见标点，便于模糊一致比对"""
    if s is None:
        return ""
    text = str(s).strip()
    # 去空白与全角/半角空格
    text = re.sub(r"\s+", "", text)
    # 去常见标点（保留字母数字与中文）
    # 直接保留字母数字中文，其余常见标点与空白全部去除
    text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)
    return text.lower()


def norm_items(items: Any) -> List[str]:
    """将 list 元素逐一归一化，返回去空列表"""
    if not isinstance(items, list):
        return []
    result = []
    for it in items:
        n = norm(it)
        if n:
            result.append(n)
    return result


def contains_norm(source_items: Any, target: Any) -> bool:
    """source 列表是否包含归一化后的 target（支持字符串或字符串列表）"""
    src = norm_items(source_items)
    if isinstance(target, list):
        tgt = norm_items(target)
        return any(any(t in s or s in t for s in src) for t in tgt)
    t = norm(target)
    if not t:
        return False
    return any(t in s or s in t for s in src)


def safe_list(v: Any) -> List[Any]:
    if v is None:
        return []
    if isinstance(v, list):
        return v
    return [v]


# 仅年月写法：2026-02 / 2026年2月
_DATE_YM_RE = re.compile(r"^(\d{4})\s*[-./年]\s*(\d{1,2})\s*月?$")

# 完整日期：2026-01-05 / 2026.1.5 / 2026年1月5日 / 20260105
_DATE_FULL_RE = re.compile(r"(\d{4})\s*[-./年]?\s*(\d{1,2})\s*[-./月]?\s*(\d{1,2})\s*日?")

# 区间尾段（只有月日，年份沿用首段）：~1.8 / 至01-08 / 至8日
_DATE_TAIL_RE = re.compile(
    r"^\s*(?:~|～|至|到|—|–|-|－)\s*(\d{1,2})\s*(?:[-./月]\s*(\d{1,2}))?\s*日?\s*$"
)


def normalize_date_text(value: Any, allow_year_month: bool = True) -> str:
    """日期文本归一：可解析 → YYYY-MM-DD（仅年月且 allow_year_month 时保留 YYYY-MM）；无法解析 → 空串"""
    raw: Any = value
    if isinstance(raw, str):
        text: str = unicodedata.normalize("NFKC", raw).strip()
    elif raw is None:
        text = ""
    else:
        text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        return ""
    if allow_year_month:
        matched = _DATE_YM_RE.match(text)
        if matched is not None:
            year_ym, month_ym = int(matched.group(1)), int(matched.group(2))
            if 1 <= month_ym <= 12:
                return f"{year_ym:04d}-{month_ym:02d}"
            return ""
    parsed: Optional[date] = parse_date(text)
    if parsed is None:
        return ""
    return parsed.strftime("%Y-%m-%d")


def split_date_span(value: Any) -> Tuple[str, str]:
    """把检测日期时间段拆成 (开始, 结束)，各自归一为 YYYY-MM-DD；非区间写法返回 ("", "")。

    支持：2026-01-05~2026-01-08 / 2026.1.5—1.8 / 2026年1月5日至8日 / 2026/01/05-2026/01/08
    """
    raw_text: str = normalize_span_text(value)
    if not raw_text:
        return "", ""
    matches: List[Any] = list(_DATE_FULL_RE.finditer(raw_text))
    if len(matches) >= 2:
        start: str = _span_part(matches[0].group(1), matches[0].group(2), matches[0].group(3))
        end: str = _span_part(matches[1].group(1), matches[1].group(2), matches[1].group(3))
        if start and end:
            return start, end
        return "", ""
    if len(matches) == 1:
        first: Any = matches[0]
        tail_text: str = raw_text[first.end():].strip()
        if not tail_text:
            return "", ""
        tail = _DATE_TAIL_RE.match(tail_text)
        if tail is None:
            return "", ""
        start = _span_part(first.group(1), first.group(2), first.group(3))
        if tail.group(2) is not None:
            # 至01-08 / ~1.8：尾段自带月日
            end = _span_part(first.group(1), tail.group(1), tail.group(2))
        else:
            # 至8日：尾段只有日，月份沿用首段
            end = _span_part(first.group(1), first.group(2), tail.group(1))
        if start and end:
            return start, end
    return "", ""


def normalize_span_text(value: Any) -> str:
    """区间文本预处理：全角转半角、去空白、去掉「检测日期：」等标签前缀"""
    if value is None:
        return ""
    text: str = str(value).strip()
    if not text:
        return ""
    text = re.sub(r"^[^\d]{0,12}[:：]", "", text).strip()
    return re.sub(r"\s+", "", text)


def _span_part(year_text: str, month_text: str, day_text: str) -> str:
    """三段日期分量 → YYYY-MM-DD，非法分量返回空串"""
    try:
        year: int = int(year_text)
        month: int = int(month_text)
        day: int = int(day_text)
    except (TypeError, ValueError):
        return ""
    if month < 1 or month > 12 or day < 1 or day > 31:
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}"


def normalize_check_date(value: Any) -> str:
    """检测日期归一：兼容时间戳/中文日期/斜杠日期/全角数字，统一 YYYY-MM-DD，解析不出返回空串"""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        stamp: float = float(value)
        if stamp > 1e12:
            stamp = stamp / 1000.0
        if stamp > 1e9:
            return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")
        return ""
    return normalize_date_text(value, allow_year_month=False)


def pick_check_date(report_data: Any) -> str:
    """LIMS 台账查询用「检测日期」取值链：detectionDate（单点）→ detectionStartDate（时间段起点）→ testDate（试验日期）"""
    if not isinstance(report_data, dict):
        return ""
    data: Dict[str, Any] = report_data
    for key in ("detectionDate", "detectionStartDate", "testDate"):
        text: str = normalize_check_date(data.get(key))
        if text:
            return text
    return ""


def first_str(v: Any, *fallbacks: Any) -> str:
    """返回第一个非空字符串值"""
    for item in safe_list(v):
        if isinstance(item, (str,)) and str(item).strip():
            return str(item).strip()
    for fb in fallbacks:
        if isinstance(fb, str) and fb.strip():
            return fb.strip()
    return ""


def parse_date(v: Any) -> Optional[date]:
    """尽力解析多种常见日期格式为 date，失败返回 None"""
    if v is None:
        return None
    text = str(v).strip()
    if not text:
        return None
    # 支持 2023-07-01 / 2023/07/01 / 2023.07.01 / 20230701 / 2023年07月01日
    fmts = [
        "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d",
        "%Y年%m月%d日", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S",
    ]
    for fmt in fmts:
        try:
            return datetime.strptime(text, fmt).date()
        except (ValueError, TypeError):
            continue
    # 提取连续数字
    m = re.search(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except (ValueError, TypeError):
            return None
    return None


def validate_code(rule: str, value: str) -> tuple:
    """依据编码规则描述校验编码格式，返回 (是否合规, 说明)。

    rule 描述见 lims_system_data 中编码规则字段，例如 "格式 WT+8位日期+区域码，如 WT20230701001"。
    通过从描述中提取前缀(如 WT/YP/BG)与数字位宽规则，用正则校验。
    """
    val = (value or "").strip()
    if not val:
        return False, "编号为空，缺失"
    if not rule:
        return True, "未提供编码规则，无法校验"
    prefix_match = re.search(r"([A-Za-z]{1,4})", rule)
    prefix = prefix_match.group(1).lower() if prefix_match else ""
    # 提取示例编号中的纯字母前缀 + 数字段位宽
    example_match = re.search(r"如\s*([A-Za-z]{1,4}\d[\w]*)", rule)
    expected_prefix: Optional[str] = None
    if example_match:
        ex = example_match.group(1)
        ex_prefix_match = re.match(r"[A-Za-z]+", ex)
        expected_prefix = ex_prefix_match.group(0).lower() if ex_prefix_match else None
    if expected_prefix:
        if not val.lower().startswith(expected_prefix):
            return False, f"编号前缀应为 {expected_prefix.upper()}，实际为 {val}"
    elif prefix:
        if not val.lower().startswith(prefix):
            return False, f"编号前缀应为 {prefix.upper()}，实际为 {val}"
    # 校验是否包含规范描述的位数（含 8 位日期）
    # 注意：必须直接在规则原文上匹配——" ".join(rule) 会把字符串按字符拆开，导致 \d{8} 永不命中
    if "8位日期" in rule or re.search(r"\d{8}", rule):
        if not re.search(r"\d{8}", val):
            return False, f"{val} 缺少 8 位日期，不符合编码规则"
    return True, f"{val} 符合编码规则"


def build_result(passed: bool, issues: List[str], suggestions: List[str], **extra: Any) -> Dict[str, Any]:
    """统一构建审核结果 dict（兼容 summary_audit 对 passed/issues 的读取）"""
    result: Dict[str, Any] = {"passed": passed, "issues": issues, "suggestions": suggestions}
    result.update(extra)
    return result


ORIGIN_MIN_TEXT_CHARS = 20


def origin_text_available(origin_texts: Any, origin_data: Any = None) -> bool:
    """判断原始记录是否提供了可用内容

    判定口径：原始记录文本累计有效字符数达到 ORIGIN_MIN_TEXT_CHARS，或原始记录结构化数据非空。
    未达到时视为「没有原始记录 / 原始记录全部无效」，所有依赖原始记录的审核均跳过且不输出结果。
    """
    total = 0
    for _, text in read_origin_texts(origin_texts):
        total += len(text.strip())
    if total >= ORIGIN_MIN_TEXT_CHARS:
        return True
    return has_content(origin_data)


def has_content(value: Any) -> bool:
    """递归判断数据中是否存在有效内容（None/空串/空容器/空值均视为无内容）"""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(has_content(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(has_content(item) for item in value)
    return bool(value)


# ---------------- 委托单有效性（InvalidEntrust）共用标记 ----------------

# 委托单无效时跳过审核的统一原因（写入 skippedReason，便于人工排查）
ENTRUST_INVALID_SKIP_REASON: str = "委托单无效，跳过审核"


# 有效性标记读取统一收敛到 graphs.nodes._validity_flag，禁止在本模块再写裸 status 比较：
# - InvalidRpt / InvalidEntrust：is_rpt_broken() / is_entrust_broken()（status 1=未获取到、2=文件无效，均不可用）
# - InvalidOrigin：origin_missing() / origin_all_invalid() / origin_broken()（status 0=已获取，有效性看 fileItem.itemStatus）
# 三个标记的 status 取值域不同，混用会直接导致误跳过（约等于把全部审核维度判成未执行）。


def build_skipped_payload(label: str, reason: str = ENTRUST_INVALID_SKIP_REASON) -> Dict[str, Any]:
    """构造「跳过审核」结果：status=待确认（未执行审核需人工确认），skipped=True 保留原因供展示"""
    return {
        "label": str(label or "").strip(),
        "status": STATUS_PENDING,
        "skipped": True,
        "skippedReason": str(reason or "").strip(),
        "details": [],
    }


# ---------------- 有效性短路（InvalidRpt / InvalidOrigin）共用工具 ----------------

def build_empty_audit(label: str) -> Dict[str, Any]:
    """构造未执行的审核结论：status=待确认、details 为空

    对外格式与原审核结果完全一致（不含 skipped / uncompared 等附加属性），
    未执行不再视为通过，统一按待确认呈现。
    """
    return {
        "label": str(label or "").strip(),
        "status": STATUS_PENDING,
        "details": [],
        "reason": "该维度未执行（前置有效性校验未通过），请人工确认",
    }


def build_empty_grouped_audit(label: str) -> Dict[str, Any]:
    """构造带 fileItem 分组的未执行审核结论（原始记录侧维度使用）"""
    return {
        "label": str(label or "").strip(),
        "status": STATUS_PENDING,
        "fileItem": [],
        "reason": "该维度未执行（前置有效性校验未通过），请人工确认",
    }


def parse_json_payload(raw: Any) -> Dict[str, Any]:
    """把 JSON 字符串/字典安全解析为字典，失败返回空字典"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    text: str = raw.strip()
    if not text:
        return {}
    try:
        payload: Any = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def read_invalid_origin_indices(raw: Any) -> List[int]:
    """读取原始记录无效文件序号列表：InvalidOrigin.fileItem 中 itemStatus == "1" 的 fileIndex"""
    return origin_invalid_indices(raw)


def read_all_origin_file_indices(raw: Any) -> List[int]:
    """读取 InvalidOrigin.fileItem 中的全部文件序号"""
    return origin_file_indices(raw)


def drop_invalid_file_items(raw: Any, invalid_indices: List[int], default_label: str) -> str:
    """从带 fileItem 分组的审核结果中剔除无效文件的条目

    剔除后无剩余文件项时，返回该维度的空结论（label + status="" + fileItem=[]）。
    非分组结构/解析失败时原样返回字符串，不做改写。
    """
    if not invalid_indices:
        return raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False) if raw else ""
    payload: Dict[str, Any] = parse_json_payload(raw)
    if not payload:
        return raw if isinstance(raw, str) else ""
    items: Any = payload.get("fileItem")
    if not isinstance(items, list):
        return raw if isinstance(raw, str) else json.dumps(payload, ensure_ascii=False)
    invalid_set: set = {int(idx) for idx in invalid_indices}
    kept: List[Any] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            file_index: int = int(item.get("fileIndex", 0) or 0)
        except (TypeError, ValueError):
            file_index = 0
        if file_index in invalid_set:
            continue
        kept.append(item)
    label: str = str(payload.get("label", "") or default_label).strip() or default_label
    if not kept:
        return json.dumps(build_empty_grouped_audit(label), ensure_ascii=False)
    rewrite: Dict[str, Any] = dict(payload)
    rewrite["fileItem"] = kept
    return json.dumps(rewrite, ensure_ascii=False)
