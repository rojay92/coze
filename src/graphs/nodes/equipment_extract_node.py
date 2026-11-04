"""原始记录仪器清单抽取节点：正则优先、LLM 兜底，稳定抽取仪器名称与编号"""
import logging
import re
from typing import Any, Dict, List, Tuple
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from graphs.state import EquipmentExtractInput, EquipmentExtractOutput
from graphs.nodes._llm_helper import call_review_llm, safe_call_review_llm
from graphs.nodes._doc_text_cache import read_doc_texts
from graphs.nodes._audit_utils import origin_text_available

logger = logging.getLogger(__name__)

# 仪器字段锚点：兼容"主要仪器设备名称及编号"在 OCR 中出现的空格/换行/缺字变体
_ANCHOR = re.compile(r"主\s*要\s*仪\s*器\s*设\s*备\s*名?\s*称?\s*及?\s*编?\s*号?")
# 仪器编号：ZDJC 前缀 + 可选字母段 + 数字段，兼容各种连字符
_CODE = re.compile(r"ZDJC[-\u2010-\u2015]?(?:[A-Z]{1,3}[-\u2010-\u2015]?)*\d{3,6}")
# "仪器编号" 单元格锚点（表格形式：仪器型号|ZBL-S260|仪器编号|ZDJC-1999）
_CODE_CELL = re.compile(r"仪\s*器\s*编\s*号\s*[|:：\s]*([A-Za-z0-9\-\u2010-\u2015]{4,25})")
# 多仪器分隔符
_SEP = re.compile(r"[、，,;；]")
# 字段截断词（避免把后续字段内容当作仪器名）
_STOPS = ("序号", "检测日期", "混凝土类型", "实测", "构件名称", "测点", "附加声明")


def _normalize_code(code: str) -> str:
    """规范化编号：统一各类连字符为 ASCII 连字符，去除空白"""
    if not code:
        return ""
    out = re.sub(r"[\u2010-\u2015]", "-", code)
    out = re.sub(r"\s+", "", out)
    return out.strip()


def _clean_name(raw: str) -> str:
    """清理仪器名称：去除分隔符与前置非中文字符"""
    name = raw.strip(" :：|-")
    name = re.sub(r"^[^\u4e00-\u9fa5]+", "", name)
    return name.strip()


def _regex_extract(text: str) -> List[Tuple[str, str]]:
    """
    正则抽取 (仪器名称, 仪器编号) 对。
    覆盖两种真实形态：
      1) "主要仪器设备名称及编号：数显回弹仪ZDJC-1999、一体式钢筋检测仪ZDJC-3389"
      2) 表格 "仪器型号|ZBL-S260|仪器编号|ZDJC-1999"
    """
    pairs: List[Tuple[str, str]] = []
    if not text:
        return pairs

    # 形态 1：以"主要仪器设备名称及编号"为锚点，向右取窗口
    for m in _ANCHOR.finditer(text):
        window = text[m.end(): m.end() + 140].replace("\n", " ").replace("|", " ")
        window = re.sub(r"\s+", " ", window).strip()
        for stop in _STOPS:
            idx = window.find(stop)
            if idx > 0:
                window = window[:idx]
        for seg in _SEP.split(window):
            seg = seg.strip()
            cm = _CODE.search(seg)
            if not cm:
                continue
            name = _clean_name(seg[: cm.start()])
            pairs.append((name, cm.group(0)))

    # 形态 2：表格单元格 "仪器编号|ZDJC-1999"
    for m in _CODE_CELL.finditer(text):
        val = _normalize_code(m.group(1))
        if val.startswith("ZDJC"):
            pairs.append(("", val))

    return pairs


def _dedup(pairs: List[Tuple[str, str]]) -> List[Dict[str, str]]:
    """按编号去重合并，优先保留有名称的记录，保持首次出现顺序"""
    merged: Dict[str, str] = {}
    order: List[str] = []
    for name, code in pairs:
        norm_code = _normalize_code(code)
        if not norm_code:
            continue
        if norm_code not in merged:
            merged[norm_code] = name
            order.append(norm_code)
        elif not merged[norm_code] and name:
            merged[norm_code] = name
    return [{"name": merged[c], "no": c} for c in order]


def _existing_equipment(record_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """读取上游已抽取的 equipment 列表（兼容 equipmentName/equipmentNo 与 name/no）"""
    items = record_data.get("equipment")
    out: List[Dict[str, str]] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("equipmentName")
        if name is None:
            name = it.get("name")
        no = it.get("equipmentNo")
        if no is None:
            no = it.get("no")
        name_s = str(name).strip() if name is not None else ""
        no_s = _normalize_code(str(no)) if no is not None else ""
        if not name_s and not no_s:
            continue
        out.append({"name": name_s, "no": no_s})
    return out


def equipment_extract_node(
    state: EquipmentExtractInput, config: RunnableConfig, runtime: Runtime[Context]
) -> EquipmentExtractOutput:
    """
    title: 原始记录仪器清单抽取
    desc: 从原始记录全文（含扫描件 OCR 文本）中稳定抽取仪器名称与编号。先用正则按"主要仪器设备名称及编号"锚点及"仪器编号"单元格抓取（零大模型开销），命中不足 3 台时再用大模型兜底识别非常规格式；仪器清单合并去重由下游汇聚节点 record_extract_group 统一完成。
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 没有原始记录 / 原始记录全部无效：不抽取、不输出仪器清单
    if not origin_text_available(state.originTexts):
        logger.info("未提供有效原始记录，跳过原始记录仪器清单抽取")
        return EquipmentExtractOutput()

    full_text = "\n\n".join(read_doc_texts(state.originTexts))

    # 1) 正则抽取（零 token 开销）
    regex_pairs = _dedup(_regex_extract(full_text))
    logger.info(f"仪器正则抽取命中 {len(regex_pairs)} 台: {[p['no'] for p in regex_pairs]}")

    merged_pairs: List[Dict[str, str]] = list(regex_pairs)

    # 2) 命中不足时用大模型兜底（仅传入含编号锚点的片段，控制输入规模）
    if len(regex_pairs) < 3 and full_text.strip():
        snippets: List[str] = []
        for kw in ("仪器", "设备"):
            for m in re.finditer(kw, full_text):
                start = max(0, m.start() - 100)
                end = min(len(full_text), m.end() + 200)
                snippets.append(full_text[start:end])
        fallback_text = "\n---\n".join(snippets[:40])[:12000]
        logger.info(f"仪器正则命中不足，启用大模型兜底，兜底输入长度 {len(fallback_text)}")
        result, llm_error = safe_call_review_llm(ctx, config, up_params={"originTexts": fallback_text})
        if llm_error:
            logger.error("仪器大模型兜底调用失败，仅保留正则结果: %s", llm_error)
        elif isinstance(result, dict) and not result.get("raw"):
            llm_items = _existing_equipment(result)
            if llm_items:
                logger.info(f"仪器大模型兜底抽取 {len(llm_items)} 台: {[i['no'] for i in llm_items]}")
                merged_pairs.extend(llm_items)
        else:
            logger.warning(f"仪器大模型兜底未返回有效JSON: {str(result)[:200]}")

    # 3) 最终去重（合并上游已抽取结果下沉到汇聚节点 record_extract_group，
    #    避免本节点与 aux_structured_extract 并行时读取同一全局键的时序问题）
    final_items = _dedup([(it["name"], it["no"]) for it in merged_pairs])
    codes = [it["no"] for it in final_items if it["no"]]
    logger.info(f"原始记录仪器清单最终 {len(codes)} 台: {codes}")

    # 4) 输出仪器清单明细（不再回写 originRecordData：本节点与「原始记录基础数据抽取」并行，
    #    同一 superstep 写同一个全局键会触发 InvalidUpdateError，合并比对下沉到仪器适配审核节点）
    equipment_list = [
        {"equipmentName": it["name"], "equipmentNo": it["no"]} for it in final_items
    ]

    return EquipmentExtractOutput(equipmentCodes=codes, equipmentList=equipment_list)
