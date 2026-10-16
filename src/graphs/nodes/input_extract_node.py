"""输入文本提取节点：按类型化输入(报告/委托单/原始记录数组)对每份文件做健壮文本提取，并统一存入知识库"""
import os
import json
import logging
from typing import Any, Dict, List, Optional
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from coze_coding_dev_sdk import KnowledgeClient, Config, KnowledgeDocument, DataSourceType, ChunkConfig
from coze_coding_dev_sdk.fetch import FetchClient
from utils.file.file import File, FileOps, infer_file_category
from graphs.state import ExtractInputsInput, ExtractInputsOutput
from graphs.nodes._llm_helper import get_text_content

logger = logging.getLogger(__name__)

OCR_CFG_PATH = "config/report_parse_llm_cfg.json"


def _extract_text(file_obj: File) -> str:
    """尝试从文档文本层提取文本（DOCX/文字层PDF/TXT等）"""
    if file_obj is None:
        return ""
    try:
        raw = FileOps.extract_text(file_obj)
        if raw and not str(raw).strip().startswith("[FileOps Error]"):
            return str(raw).strip()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"文档文本层提取异常: {e}")
    return ""


def _is_image_url(url: str) -> bool:
    if not url:
        return False
    lowered = url.lower()
    return lowered.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"))


def _fetch_doc(ctx: Context, url: str) -> Dict[str, Any]:
    """使用 URL 内容解析能力从文档（含扫描版PDF/图片型PDF）提取文本与页面图片"""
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
    if not image_url or not image_url.strip():
        return ""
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
    """对多张页面图片（扫描版PDF拆出的页面）批量OCR，合并为全文（仅处理合法的 http(s) 图片地址）"""
    parts: List[str] = []
    seen: set = set()
    for img in image_urls or []:
        if not isinstance(img, str) or not img.strip():
            continue
        if not (img.startswith("http://") or img.startswith("https://")):
            continue
        if img in seen:
            continue
        seen.add(img)
        t = _ocr_image(ctx, img)
        if t:
            parts.append(t)
    return "\n".join(parts).strip()


def _store_knowledge_doc(ctx: Context, text: str, title: str) -> List[str]:
    """将单份文本存入知识库（向量化存储），返回文档ID列表；空文本跳过"""
    doc_ids: List[str] = []
    if not text or not str(text).strip():
        logger.info(f"{title}文本为空，跳过知识库存入")
        return doc_ids
    client = KnowledgeClient(config=Config(), ctx=ctx)
    doc = KnowledgeDocument(source=DataSourceType.TEXT, raw_data=str(text).strip())
    chunk_config = ChunkConfig(separator="\n", max_tokens=2000, remove_extra_spaces=False)
    response = client.add_documents(documents=[doc], table_name="coze_doc_knowledge", chunk_config=chunk_config)
    if response is None or getattr(response, "code", None) not in (0, None):
        msg = getattr(response, "msg", "未知错误")
        raise Exception(f"{title}存入知识库失败: {msg}")
    raw_ids = getattr(response, "doc_ids", None)
    if isinstance(raw_ids, list):
        doc_ids = [str(i) for i in raw_ids if i]
    logger.info(f"{title}已存入知识库，文档ID: {doc_ids}")
    return doc_ids


def _extract_file_text(ctx: Context, file_obj: File) -> str:
    """对单份文件做健壮文本提取：文本层 → 图片OCR → 文档解析(文本层/扫描拆页OCR) → URL直接识别"""
    if file_obj is None:
        return ""
    text = _extract_text(file_obj)
    if text:
        return text
    try:
        category, _ext = infer_file_category(file_obj.url)
    except Exception:  # noqa: BLE001
        category = "default"
    if category == "image" or _is_image_url(file_obj.url):
        logger.info("文件无文字层且为图片，启用多模态OCR提取全文")
        return _ocr_image(ctx, file_obj.url)
    if category in ("document", "default") and file_obj.url:
        logger.info(f"文件无文字层且为{category}类型，启用URL内容解析及多模态识别提取全文")
        fetched = _fetch_doc(ctx, file_obj.url)
        text = fetched.get("text", "")
        if not text:
            # 直接对原文件URL做多模态识别（兼容对象存储 URL 不带图片扩展名的情况）
            text = _ocr_image(ctx, file_obj.url)
        if not text and fetched.get("images"):
            text = _ocr_images(ctx, fetched.get("images", []))
    return text if text else ""


def extract_inputs_node(state: ExtractInputsInput, config: RunnableConfig, runtime: Runtime[Context]) -> ExtractInputsOutput:
    """
    title: 输入文本提取
    desc: 按类型化的输入变量(报告文件 reportfiles / 委托单文件数组 entrustfiles / 原始记录文件数组 orginfiles)对各份文件进行健壮文本提取（文字层/多模态OCR/扫描PDF拆页OCR兜底），分别产出报告全文(reportText)、委托单文本数组(entrustTexts)、原始记录文本数组(originTexts)，并统一存入知识库
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    # 报告（单文件，必传）
    reportText = ""
    if state.reportfiles is not None:
        reportText = _extract_file_text(ctx, state.reportfiles)

    # 委托单（数组，可空）：逐份提取，保留每份文本
    entrustTexts: List[str] = []
    if state.entrustfiles:
        for ef in state.entrustfiles:
            entrustTexts.append(_extract_file_text(ctx, ef))

    # 原始记录（数组，可空）：逐份提取，保留每份文本
    originTexts: List[str] = []
    if state.orginfiles:
        for rf in state.orginfiles:
            originTexts.append(_extract_file_text(ctx, rf))

    # 统一存入知识库（报告/委托单/原始记录分别存入）
    reportLibrary: List[str] = []
    if reportText.strip():
        reportLibrary = _store_knowledge_doc(ctx, reportText, "报告")

    entrustLibrary: List[str] = []
    for idx, et in enumerate(entrustTexts, start=1):
        if et.strip():
            entrustLibrary.extend(_store_knowledge_doc(ctx, et, f"委托单{idx}"))
    entrustLibrary = list(dict.fromkeys(entrustLibrary))

    originLibrary: List[str] = []
    for idx, rt in enumerate(originTexts, start=1):
        if rt.strip():
            originLibrary.extend(_store_knowledge_doc(ctx, rt, f"原始记录{idx}"))
    originLibrary = list(dict.fromkeys(originLibrary))

    return ExtractInputsOutput(
        reportText=reportText,
        entrustTexts=entrustTexts,
        originTexts=originTexts,
        reportLibrary=reportLibrary,
        entrustLibrary=entrustLibrary,
        originLibrary=originLibrary,
    )