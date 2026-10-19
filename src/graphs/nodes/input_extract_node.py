"""输入文本提取节点：按类型化输入(报告/委托单/原始记录数组)对每份文件做健壮文本提取，并统一存入知识库"""
import os
import io
import json
import base64
import logging
from typing import Any, Dict, List, Optional
from PIL import Image
import pypdf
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
        logger.info(f"FetchClient 返回: {len(parts)} 段文本, {len(images)} 张图片")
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
    valid_urls: List[str] = []
    for img in image_urls or []:
        if not isinstance(img, str) or not img.strip():
            continue
        if not (img.startswith("http://") or img.startswith("https://")):
            continue
        if img in seen:
            continue
        seen.add(img)
        valid_urls.append(img)
    logger.info(f"开始 OCR 处理 {len(valid_urls)} 张图片")
    for idx, img in enumerate(valid_urls, start=1):
        t = _ocr_image(ctx, img)
        if t:
            parts.append(t)
            logger.info(f"OCR 第 {idx}/{len(valid_urls)} 张图片完成，提取 {len(t)} 字符")
        else:
            logger.warning(f"OCR 第 {idx}/{len(valid_urls)} 张图片未提取到文本")
    logger.info(f"OCR 完成: 共处理 {len(valid_urls)} 张图片，成功提取 {len(parts)} 页文本")
    return "\n".join(parts).strip()


def _extract_scanned_pdf_text(ctx: Context, file_obj: File) -> str:
    """扫描版 PDF 本地拆页 + 逐页 OCR。

    用 pypdf 提取每页内嵌的页面大图（过滤页眉/logo 等小图），压缩到约 1000px 宽后逐页多模态 OCR，
    解决 FetchClient 对多页扫描件只返回部分内容、导致后续页面（如其余仪器数据）丢失的问题。
    非扫描件（有文字层）或无可用页面大图时返回空串，交由上层兜底逻辑处理。
    """
    try:
        content, ext = FileOps._get_bytes_stream(file_obj)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"扫描PDF本地拆页: 读取文件字节失败: {e}")
        return ""
    if not content or ext != ".pdf":
        return ""
    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"扫描PDF本地拆页: pypdf 解析失败: {e}")
        return ""

    total_pages = len(reader.pages)
    min_area = 200000   # 过滤页眉/页脚/logo 等小图（页面大图通常为百万级像素）
    max_width = 1000    # 压缩目标宽度：兼顾 OCR 清晰度与图片 token 开销

    page_uris: List[str] = []
    for page in reader.pages:
        best_img: Optional[Any] = None
        best_area = 0
        try:
            images = list(page.images)
        except Exception:  # noqa: BLE001
            images = []
        for im in images:
            try:
                pil = Image.open(io.BytesIO(im.data))
                pil.load()
            except Exception:  # noqa: BLE001
                continue
            area = pil.size[0] * pil.size[1]
            if area > best_area:
                best_area = area
                best_img = pil
        if best_img is None or best_area < min_area:
            continue
        w, h = best_img.size
        if w > max_width:
            nh = int(h * max_width / w)
            resized = best_img.convert("RGB").resize((max_width, nh), Image.Resampling.LANCZOS)
        else:
            resized = best_img.convert("RGB")
        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode()
        page_uris.append(f"data:image/jpeg;base64,{b64}")

    if not page_uris:
        logger.info(f"扫描PDF本地拆页: 共{total_pages}页，未提取到可用页面大图")
        return ""

    logger.info(f"扫描PDF本地拆页: 共{total_pages}页，提取到{len(page_uris)}页大图，开始逐页OCR")
    parts: List[str] = []
    for idx, uri in enumerate(page_uris, start=1):
        t = _ocr_image(ctx, uri)
        if t:
            parts.append(f"【第{idx}页】\n{t}")
            logger.info(f"扫描PDF逐页OCR 第{idx}/{len(page_uris)}页 完成，提取{len(t)}字符")
        else:
            logger.warning(f"扫描PDF逐页OCR 第{idx}/{len(page_uris)}页 未提取到文本")
    logger.info(f"扫描PDF逐页OCR完成: 成功{len(parts)}/{len(page_uris)}页")
    return "\n\n".join(parts).strip()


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
    category = "default"
    _ext = ""
    try:
        category, _ext = infer_file_category(file_obj.url)
    except Exception:  # noqa: BLE001
        category = "default"
    if category == "image" or _is_image_url(file_obj.url):
        logger.info("文件无文字层且为图片，启用多模态OCR提取全文")
        return _ocr_image(ctx, file_obj.url)
    if category in ("document", "default") and file_obj.url:
        # 1) 扫描版 PDF：本地拆页 + 逐页 OCR（FetchClient 不支持多页扫描件逐页返回，会丢页）
        if _ext == ".pdf" or ".pdf" in (file_obj.url or "").lower():
            local_text = _extract_scanned_pdf_text(ctx, file_obj)
            if local_text:
                return local_text
        # 2) 兜底：URL 内容解析 + 多模态识别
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
    desc: 按类型化的输入变量(报告文件 reportfiles / 原始记录文件数组 orginfiles)对各份文件进行健壮文本提取（文字层/多模态OCR/扫描PDF拆页OCR兜底），分别产出报告全文(reportText)、原始记录文本数组(originTexts)，并统一存入知识库（委托单文本由 entrust_fetch 从 LIMS 获取后拼装）
    integrations: 大语言模型
    """
    ctx = runtime.context
    _ = config

    # 报告（单文件，必传）
    reportText = ""
    if state.reportfiles is not None:
        reportText = _extract_file_text(ctx, state.reportfiles)

    # 原始记录（数组，可空）：逐份提取，保留每份文本
    originTexts: List[str] = []
    if state.orginfiles:
        for rf in state.orginfiles:
            originTexts.append(_extract_file_text(ctx, rf))

    # 统一存入知识库（报告/原始记录分别存入）
    reportLibrary: List[str] = []
    if reportText.strip():
        reportLibrary = _store_knowledge_doc(ctx, reportText, "报告")

    originLibrary: List[str] = []
    for idx, rt in enumerate(originTexts, start=1):
        if rt.strip():
            originLibrary.extend(_store_knowledge_doc(ctx, rt, f"原始记录{idx}"))
    originLibrary = list(dict.fromkeys(originLibrary))

    return ExtractInputsOutput(
        reportText=reportText,
        originTexts=originTexts,
        reportLibrary=reportLibrary,
        originLibrary=originLibrary,
    )