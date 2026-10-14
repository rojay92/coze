"""文档类型自动识别节点：读取上传文件，自动判定其属于检测报告/委托单/原始记录，并提取全文文本"""
import os
import json
import logging
import re
from typing import Any, Dict, List, Optional
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from coze_coding_dev_sdk.fetch import FetchClient
from utils.file.file import File, FileOps, infer_file_category
from graphs.state import ClassifyDocInput, ClassifyDocOutput
from graphs.nodes._llm_helper import get_text_content

logger = logging.getLogger(__name__)

# 类型中文映射
TYPE_LABEL = {"detect_report": "检测报告", "commission": "委托单", "original_record": "原始记录", "unknown": "未知"}
LABEL_TO_KEY = {"检测报告": "detect_report", "委托单": "commission", "原始记录": "original_record"}


def _load_cfg(config: RunnableConfig) -> Dict[str, Any]:
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), config["metadata"]["llm_cfg"])
    with open(cfg_file, "r", encoding="utf-8") as fd:
        return json.load(fd)


OCR_CFG_PATH = "config/report_parse_llm_cfg.json"


def _extract_text(file_obj: File) -> str:
    """尝试从文档文本层提取文本（DOCX/文字层PDF/TXT等）"""
    if file_obj is None:
        return ""
    try:
        raw = FileOps.extract_text(file_obj)
        if raw and not raw.strip().startswith("[FileOps Error]"):
            return raw.strip()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"文档文本层提取异常: {e}")
    return ""


def _is_image_url(url: str) -> bool:
    if not url:
        return False
    lowered = url.lower()
    return lowered.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"))


def _fetch_doc(ctx: Context, url: str) -> Dict[str, Any]:
    """使用 URL 内容解析能力从文档（含扫描版PDF/图片型PDF）提取文本与页面图片。

    - 有文字层的 PDF/DOCX 等返回 text 项 → 直接拼接为全文
    - 纯图片/扫描版 PDF 返回 image 项 → 交由多模态 OCR 逐页识别
    """
    if not url:
        return {"text": "", "images": []}
    try:
        client = FetchClient(ctx=ctx)
        resp = client.fetch(url=url)
        if resp is None:
            return {"text": "", "images": []}
        status = getattr(resp, "status_code", None)
        if status not in (0, None, 200, 204):
            logger.warning(f"URL内容解析返回异常状态码: {status}")
            return {"text": "", "images": []}
        parts: List[str] = []
        images: List[str] = []
        for item in getattr(resp, "content", None) or []:
            item_type = getattr(item, "type", "") or ""
            if item_type == "text":
                txt = getattr(item, "text", None)
                if txt:
                    parts.append(txt)
            elif item_type == "image":
                img_url = getattr(item, "url", None) or getattr(item, "image", None)
                if img_url:
                    images.append(img_url)
        return {"text": "\n".join(parts).strip(), "images": images}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"URL文档内容解析异常: {e}")
        return {"text": "", "images": []}


def _ocr_image(ctx: Context, image_url: str) -> str:
    """使用多模态大模型对图片型/无文字层文件进行OCR，提取全文文字"""
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), OCR_CFG_PATH)
    with open(cfg_file, "r", encoding="utf-8") as fd:
        _cfg = json.load(fd)
    llm_config = dict(_cfg.get("config", {}))
    model = llm_config.pop("model", "doubao-seed-2-0-pro-260215")
    sp = _cfg.get("sp", "")
    up = _cfg.get("up", "")
    messages = [
        SystemMessage(content=sp),
        HumanMessage(content=[
            {"type": "text", "text": up},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]),
    ]
    client = LLMClient(ctx=ctx)
    response = client.invoke(messages=messages, model=model, **llm_config)
    return get_text_content(response.content).strip()


def _ocr_images(ctx: Context, image_urls: List[str]) -> str:
    """对多张页面图片（扫描版PDF拆出的页面）批量OCR，合并为全文"""
    parts: List[str] = []
    for img in image_urls:
        t = _ocr_image(ctx, img)
        if t:
            parts.append(t)
    return "\n".join(parts).strip()


def _classify_one(ctx: Context, config: RunnableConfig, text: str, file_obj: File) -> Dict[str, Any]:
    """使用大模型识别单个文档的类型，返回 {doc_type, confidence, reason}"""
    _cfg = _load_cfg(config)
    llm_config = dict(_cfg.get("config", {}))
    model = llm_config.pop("model", "doubao-seed-2-0-pro-260215")
    sp = _cfg.get("sp", "")
    up = _cfg.get("up", "")

    category = "default"
    try:
        category, _ext = infer_file_category(file_obj.url)
    except Exception:  # noqa: BLE001
        category = "default"

    user_prompt = up.replace("{{doc_text}}", text if text else "（文件为图片或无文本层，请直接根据图片内容识别）")
    parts: List[Dict[str, Any]] = [{"type": "text", "text": user_prompt}]
    if category == "image" or _is_image_url(file_obj.url):
        parts.append({"type": "image_url", "image_url": {"url": file_obj.url}})

    messages = [
        SystemMessage(content=sp),
        HumanMessage(content=parts),
    ]
    client = LLMClient(ctx=ctx)
    resp = client.invoke(messages=messages, model=model, **llm_config)
    content = get_text_content(resp.content)
    parsed: Dict[str, Any] = {}
    try:
        m = re.search(r"\{[^{}]*\"doc_type\"[^{}]*\}", content)
        if m:
            parsed = json.loads(m.group(0))
        else:
            return {"doc_type": "unknown", "confidence": 0.0, "reason": content.strip()[:200]}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"识别结果解析失败: {e}")
        return {"doc_type": "unknown", "confidence": 0.0, "reason": content.strip()[:200]}

    doc_type = parsed.get("doc_type", "unknown")
    if doc_type not in TYPE_LABEL:
        label = str(doc_type).strip()
        if label in LABEL_TO_KEY:
            doc_type = LABEL_TO_KEY[label]
        else:
            doc_type = "unknown"
    try:
        confidence = float(parsed.get("confidence", 0.0) or 0.0)
    except Exception:  # noqa: BLE001
        confidence = 0.0
    return {"doc_type": doc_type, "confidence": confidence, "reason": parsed.get("reason", "") or ""}


def _try_extract_report_no(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"(报告编号|编号)[:：\s]*([A-Za-z0-9\-]+)", text)
    if m:
        return m.group(2)
    m2 = re.search(r"\b(BG\d{6,})\b", text)
    if m2:
        return m2.group(1)
    return ""


def classify_doc_node(state: ClassifyDocInput, config: RunnableConfig, runtime: Runtime[Context]) -> ClassifyDocOutput:
    """
    title: 文档类型自动识别
    desc: 读取上传文件的全文内容，自动判定每份文件属于检测报告、委托单还是原始记录，并完成文本提取。支持将多个未指定类型的文件批量识别后归入对应审核链路
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 1. 收集待识别文件：优先使用未指定类型的 files；否则回退用指定槽位
    candidates: List[Dict[str, Any]] = []
    if state.files:
        for f in state.files:
            candidates.append({"file": f, "hint": None})
    else:
        if state.report is not None:
            candidates.append({"file": state.report, "hint": "detect_report"})
        if state.commission is not None:
            candidates.append({"file": state.commission, "hint": "commission"})
        if state.original_record is not None:
            candidates.append({"file": state.original_record, "hint": "original_record"})

    if not candidates:
        return ClassifyDocOutput(
            doc_classify={},
            upload_check={"passed": False, "items": [{"item": "资料", "status": "未上传", "detail": "未上传任何待识别文件"}]},
        )

    # 2. 逐个识别类型并提取文本
    identified: Dict[str, Dict[str, Any]] = {"detect_report": None, "commission": None, "original_record": None}
    classify_items: List[Dict[str, Any]] = []

    for c in candidates:
        file_obj: File = c["file"]
        hint = c["hint"]
        text = _extract_text(file_obj)
        # 当文本层为空时，按文件类型补充兜底：
        # - 图片型（png/jpg等）→ 多模态OCR
        # - 文档型（扫描版PDF等无文字层）→ URL内容解析提取文本，仍为空则回退多模态OCR
        if not text and file_obj is not None:
            try:
                category, _ext = infer_file_category(file_obj.url)
            except Exception:  # noqa: BLE001
                category = "default"
            if category == "image" or _is_image_url(file_obj.url):
                logger.info("文档无文字层且为图片，启用多模态OCR提取全文")
                ocr_text = _ocr_image(ctx, file_obj.url)
                if ocr_text:
                    text = ocr_text
            elif category in ("document", "default"):
                # 文档/未知类型：先URL内容解析（含文字层/扫描PDF拆页），页面图片逐页OCR，最后直接对URL多模态识别兜底
                logger.info(f"文档无文字层且为{category}类型，启用URL内容解析提取全文")
                fetched = _fetch_doc(ctx, file_obj.url)
                text = fetched.get("text", "")
                if not text and fetched.get("images"):
                    ocr_text = _ocr_images(ctx, fetched.get("images", []))
                    if ocr_text:
                        text = ocr_text
                if not text:
                    ocr_text = _ocr_image(ctx, file_obj.url)
                    if ocr_text:
                        text = ocr_text
        try:
            result = _classify_one(ctx, config, text, file_obj)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"文档类型识别异常: {e}")
            # 识别失败时回退到槽位提示
            result = {"doc_type": hint or "unknown", "confidence": 0.0, "reason": f"识别失败回退到指定类型: {e}"}

        doc_type = result.get("doc_type", "unknown")
        # 若识别为 unknown 但给了槽位提示，则采用提示
        if doc_type == "unknown" and hint and hint in identified:
            doc_type = hint

        label = TYPE_LABEL.get(doc_type, "未知")
        classify_items.append({
            "file_url": file_obj.url or "",
            "hint": TYPE_LABEL.get(hint, "") if hint else "",
            "doc_type": doc_type,
            "label": label,
            "confidence": result.get("confidence", 0.0),
            "reason": result.get("reason", ""),
            "text": text,
        })

        # 归入对应槽位（同一类型多份，置信度高者优先；已占用则保留首个）
        if doc_type in identified and identified[doc_type] is None:
            identified[doc_type] = {"file": file_obj, "text": text}

    # 3. 组装各槽位文本/URL 与上传检查
    def _get(key: str) -> Optional[Dict[str, Any]]:
        return identified.get(key)

    report_entry = _get("detect_report")
    commission_entry = _get("commission")
    record_entry = _get("original_record")

    report_text = report_entry["text"] if report_entry else ""
    commission_text = commission_entry["text"] if commission_entry else ""
    original_record_text = record_entry["text"] if record_entry else ""
    report_url = report_entry["file"].url if report_entry else ""
    commission_url = commission_entry["file"].url if commission_entry else ""
    original_record_url = record_entry["file"].url if record_entry else ""

    issues: List[Dict[str, Any]] = []
    if report_entry:
        issues.append({"item": "检测报告", "status": "已识别" if report_text else "已识别但内容为空", "detail": "已自动识别为检测报告"})
    else:
        issues.append({"item": "检测报告", "status": "未识别", "detail": "未识别到检测报告"})

    if commission_entry:
        status = "已识别" if commission_text else "已识别但内容为空"
        issues.append({"item": "委托单", "status": status, "detail": "已自动识别为委托单"})
    else:
        issues.append({"item": "委托单", "status": "未上传", "detail": "未识别到委托单，无法完成委托单交叉比对"})

    if record_entry:
        status = "已识别" if original_record_text else "已识别但内容为空"
        issues.append({"item": "原始记录", "status": status, "detail": "已自动识别为原始记录"})
    else:
        issues.append({"item": "原始记录", "status": "未上传", "detail": "未识别到原始记录，无法完成原始记录三方交叉比对"})

    upload_check: Dict[str, Any] = {
        "passed": bool(report_entry),
        "items": issues,
        "classify": classify_items,
    }

    return ClassifyDocOutput(
        doc_classify={"items": classify_items, "report_url": report_url, "commission_url": commission_url, "original_record_url": original_record_url},
        report_text=report_text,
        commission_text=commission_text,
        original_record_text=original_record_text,
        report_url=report_url,
        commission_url=commission_url,
        original_record_url=original_record_url,
        upload_check=upload_check,
    )