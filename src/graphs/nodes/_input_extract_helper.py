"""文件文本提取公共能力：供「报告数据提取」与「原始记录数据提取」两个并行节点共用

包含：
- 文本层提取 → 图片OCR → URL 内容解析 → 扫描版 PDF 本地拆页逐页 OCR 的兜底链路
- 知识库向量化存入
- 报告业务关联键 reportId 的确定性生成（跨进程稳定，不依赖 Python hash 随机化）
"""
import os
import io
import json
import base64
import hashlib
import logging
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
import requests
from PIL import Image, ImageOps
import pymupdf
import pypdf
from coze_coding_utils.runtime_ctx.context import Context
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient

from graphs.nodes._llm_helper import render_prompt, resolve_model_id
from coze_coding_dev_sdk import KnowledgeClient, Config, KnowledgeDocument, DataSourceType, ChunkConfig
from coze_coding_dev_sdk.fetch import FetchClient
from utils.file.file import File, FileOps, infer_file_category
from graphs.nodes._llm_helper import get_text_content
from graphs.nodes._extract_quality_helper import is_lone_label_line, is_orphan_value_line
from graphs.nodes._continuity_restore import _env_on, reflow_two_column_blocks, restore_text
from graphs.nodes._table_grid_helper import render_page_table_view
from storage.database.supabase_client import get_supabase_client

logger = logging.getLogger(__name__)

OCR_CFG_PATH = "config/report_parse_llm_cfg.json"
# 按页文本的最小有效长度：低于该值视为无文字层，继续走 OCR/URL 解析兜底
MIN_PAGED_TEXT_LEN = 20
# 标签-值就近重连的向前搜索行数（只做近距离、唯一候选的保守重连）
_RECONNECT_LOOKAHEAD = 5

# ---- 知识库入库去重：避免同一份文件被反复入库导致向量库膨胀、检索变噪 ----
# 关闭方式：KNOWLEDGE_DEDUPE_ENABLED=0
KNOWLEDGE_DEDUPE_ENABLED: bool = os.environ.get("KNOWLEDGE_DEDUPE_ENABLED", "1").strip().lower() not in ("0", "false", "no")
KNOWLEDGE_LEDGER_TABLE: str = os.environ.get("KNOWLEDGE_LEDGER_TABLE", "knowledge_ingest_ledger")


def _knowledge_content_hash(text: str) -> str:
    """内容指纹：忽略空白差异，保证同一份文件重复入库时指纹稳定一致"""
    normalized: str = re.sub(r"\s+", "", str(text))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _ledger_lookup(digest: str) -> Optional[List[str]]:
    """查入库台账：命中返回历史 doc_ids；未启用或查询异常返回 None（按未入库处理，保持原行为）"""
    if not KNOWLEDGE_DEDUPE_ENABLED:
        return None
    try:
        client = get_supabase_client()
        response = client.table(KNOWLEDGE_LEDGER_TABLE).select("doc_ids,hit_count").eq("content_hash", digest).limit(1).execute()
        rows: Any = getattr(response, "data", None)
        if not isinstance(rows, list) or not rows:
            return None
        first: Any = rows[0]
        row: Dict[str, Any] = first if isinstance(first, dict) else {}
        raw_ids: Any = row.get("doc_ids")
        doc_ids: List[str] = [str(i) for i in raw_ids if i] if isinstance(raw_ids, list) else []
        hit_count: Any = row.get("hit_count")
        _ledger_touch(digest, hit_count if isinstance(hit_count, int) else 0)
        return doc_ids
    except Exception as e:  # noqa: BLE001
        # 台账表不存在/网络异常都不应影响主流程，按「未入库」继续
        logger.warning(f"知识库入库台账查询失败，按未入库处理: {e}")
        return None


def _ledger_touch(digest: str, hit_count: int) -> None:
    """命中台账时累加命中次数（失败静默，仅用于统计重复入库被省下的次数）"""
    try:
        client = get_supabase_client()
        client.table(KNOWLEDGE_LEDGER_TABLE).update(
            {"hit_count": hit_count + 1, "last_seen_at": datetime.now(timezone.utc).isoformat()}
        ).eq("content_hash", digest).execute()
    except Exception as e:  # noqa: BLE001
        logger.debug(f"知识库入库台账命中计数更新失败（忽略）: {e}")


def _ledger_record(digest: str, title: str, doc_ids: List[str]) -> None:
    """入库成功后写台账；写失败仅告警，不影响主流程"""
    if not KNOWLEDGE_DEDUPE_ENABLED:
        return
    try:
        client = get_supabase_client()
        client.table(KNOWLEDGE_LEDGER_TABLE).insert(
            {"content_hash": digest, "doc_title": title, "doc_ids": doc_ids}
        ).execute()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"知识库入库台账写入失败（不影响本次入库结果）: {e}")


_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_paragraph_text(paragraph: ET.Element) -> str:
    """取一个段落内的全部文字（含修订插入 w:ins、域 w:fldSimple、超链接 w:hyperlink、文本框 w:txbxContent）"""
    parts: List[str] = []
    for node in paragraph.iter():
        if node.tag == f"{_W_NS}t":
            text = node.text
            if text:
                parts.append(text)
        elif node.tag == f"{_W_NS}tab":
            parts.append("\t")
        elif node.tag in (f"{_W_NS}br", f"{_W_NS}cr"):
            parts.append("\n")
    return "".join(parts)


def extract_docx_full_text(file_obj: File) -> str:
    """按 document.xml 全结构抽取 DOCX 文字（第二通道，用于空槽交叉核对）

    与按 run 抽取的常规通道相比，本通道会覆盖：
    - 修订插入 w:ins（常规段落 run 抽取会漏）
    - 域 w:fldSimple、超链接 w:hyperlink、智能标记 w:smartTag
    - 文本框 w:txbxContent（随宿主段落一起取出）
    表格按「单元格 | 单元格」输出，与表格结构化字段的解析口径保持一致。
    """
    if file_obj is None:
        return ""
    try:
        raw = FileOps.read_bytes(file_obj)
    except Exception as e:  # noqa: BLE001
        logger.warning("DOCX 第二通道读取失败: %s", e)
        return ""
    if not raw:
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            xml_bytes = archive.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
    except Exception as e:  # noqa: BLE001
        logger.warning("DOCX 第二通道解析失败: %s", e)
        return ""
    body = root.find(f"{_W_NS}body")
    if body is None:
        return ""
    lines: List[str] = []
    for child in body:
        if child.tag == f"{_W_NS}p":
            text = _docx_paragraph_text(child).strip()
            if text:
                lines.append(text)
        elif child.tag == f"{_W_NS}tbl":
            for row in child.findall(f"{_W_NS}tr"):
                cells: List[str] = []
                for cell in row.findall(f"{_W_NS}tc"):
                    cell_text = " ".join(
                        [item.strip() for item in (_docx_paragraph_text(p) for p in cell.findall(f"{_W_NS}p")) if item.strip()]
                    )
                    cells.append(cell_text)
                line = " | ".join(cells).strip(" |")
                if line.strip(" |"):
                    lines.append(line)
    return "\n".join(lines)


def collect_alt_texts(file_obj: Optional[File], base_text: str) -> List[str]:
    """采集与主通道彼此独立的第二抽取通道，用于空槽交叉核对与漏字检测

    - DOCX：走 document.xml 全结构通道（覆盖修订/域/超链接/文本框），与主通道的 python-docx 取法确实不同
    - PDF：走 FileOps 文本层通道；注意 FileOps 内部同样是 pypdf，与主通道同源，
      内容一致时会被下面的去重逻辑丢弃——因此 PDF 的空槽核实实际依赖「页图定向核对」（见 ask_slot_inner_by_image）
    返回的通道内容与主通道完全一致时会被丢弃，避免自我印证。
    """
    if file_obj is None:
        return []
    base_visible = re.sub(r"\s+", "", base_text or "")
    alts: List[str] = []
    url = str(getattr(file_obj, "url", "") or "").lower()
    is_docx = url.endswith(".docx") or url.endswith(".doc")
    if is_docx:
        full_text = extract_docx_full_text(file_obj)
        if full_text:
            alts.append(full_text)
    else:
        try:
            raw = FileOps.extract_text(file_obj)
        except Exception as e:  # noqa: BLE001
            logger.warning("第二通道文本层提取失败: %s", e)
            raw = ""
        if isinstance(raw, str) and raw.strip() and not raw.strip().startswith("[FileOps Error]"):
            alts.append(raw.strip())
    usable: List[str] = []
    for alt in alts:
        if not re.sub(r"\s+", "", alt):
            continue
        if re.sub(r"\s+", "", alt) == base_visible:
            continue
        usable.append(alt)
    return usable


def build_report_id(report_text: str, part_names: Optional[List[str]] = None) -> str:
    """按报告文本生成确定性关联键 reportId（跨进程稳定，同内容同 ID）

    仅作报告/原始记录两侧的关联键使用；正式业务主键仍以「报告编号 reportNo」为准。

    空文本（OCR/文本层均失败）时必须生成随机 ID 兜底：
    若对空串取 MD5 会得到固定值 RPd41d8cd98f00b204，
    将导致所有解析失败的报告在 report_records 中互相覆盖。

    多份文件拼接时把「份数 + 各份文件名 + 文本首段」一起入哈希：同一份报告的分册
    拆分方式变化（1 份 vs 2 份）不会被误判为同一份报告；单文件场景仍是纯文本哈希，
    保持与历史数据一致。
    """
    full_text: str = (report_text or "").strip()
    if not full_text:
        random_suffix = uuid.uuid4().hex[:16]
        logger.warning(f"报告文本为空，reportId 使用随机兜底: RP{random_suffix}")
        return f"RP{random_suffix}"
    head: str = full_text[:200]
    names: List[str] = [str(name or "").strip() for name in (part_names or []) if str(name or "").strip()]
    seed: str = head
    if len(names) > 1:
        seed = f"{len(names)}|" + "|".join(names) + "|" + head
    digest = hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]
    return f"RP{digest}"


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


# ---- 图片 URL → data URI 预处理（规避平台 SDK 对图片 URL 的 HEAD 可达性预检）----
# 背景：LLMClient.invoke 送多模态请求前会对 image_url 执行 validate_url（默认发 HEAD 预检），
# 第三方对象存储的临时签名 URL 通常只对 GET 验签，HEAD 会返回 403 且 SDK 不会降级为 GET 复核，
# 于是出现「URL 实际可下载、却被判不可达」的情况。这里改为先按 GET 下载并转 data URI，
# SDK 对 data URI 直接放行、不做可达性校验；仅在下载/转码失败时回退为 URL 直传（保持旧行为）。
IMAGE_FETCH_TIMEOUT: int = 30
# 单图下载体积上限（20MB），避免异常大图放大内存
IMAGE_FETCH_MAX_BYTES: int = 20 * 1024 * 1024
# data URI 字符数上限（base64 后长度），超出则继续降分辨率/质量
OCR_DATA_URI_MAX_CHARS: int = 4_000_000
# 压缩阶梯：先按宽度缩放，再逐档降 JPEG 质量
OCR_RESIZE_WIDTHS: Tuple[int, ...] = (1000, 800, 600)
OCR_JPEG_QUALITIES: Tuple[int, ...] = (85, 75, 65)


def _download_image_bytes(url: str) -> bytes:
    """按 GET 下载图片字节（与签名 URL 的授权方法一致），并限制单图体积"""
    chunks: List[bytes] = []
    total: int = 0
    with requests.get(url, timeout=IMAGE_FETCH_TIMEOUT, stream=True) as resp:
        resp.raise_for_status()
        for chunk in resp.iter_content(chunk_size=8192):
            if not chunk:
                continue
            total += len(chunk)
            if total > IMAGE_FETCH_MAX_BYTES:
                raise ValueError(f"图片体积超过 {IMAGE_FETCH_MAX_BYTES} 字节限制")
            chunks.append(chunk)
    if not chunks:
        raise ValueError("图片下载内容为空")
    return b"".join(chunks)


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    """统一转 RGB：透明底铺白，避免带 alpha 的 PNG 转 JPEG 后出现黑底"""
    if image.mode in ("RGBA", "LA", "P"):
        rgba: Image.Image = image.convert("RGBA")
        background: Image.Image = Image.new("RGB", rgba.size, (255, 255, 255))
        alpha: Image.Image = rgba.split()[-1]
        background.paste(rgba, mask=alpha)
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _image_bytes_to_data_uri(raw: bytes) -> str:
    """图片字节 → 压缩后的 JPEG data URI（按宽度/质量阶梯压到体积上限内）"""
    with Image.open(io.BytesIO(raw)) as source:
        source.load()
        try:
            transposed: Optional[Image.Image] = ImageOps.exif_transpose(source)
        except Exception:  # noqa: BLE001
            transposed = None
        oriented: Image.Image = transposed if transposed is not None else source
        rgb: Image.Image = _flatten_to_rgb(oriented)
        last_uri: str = ""
        for width in OCR_RESIZE_WIDTHS:
            current: Image.Image = rgb
            if rgb.width > width:
                height: int = max(1, int(rgb.height * width / rgb.width))
                current = rgb.resize((width, height), Image.Resampling.LANCZOS)
            for quality in OCR_JPEG_QUALITIES:
                buffer = io.BytesIO()
                current.save(buffer, format="JPEG", quality=quality, optimize=True)
                encoded: str = base64.b64encode(buffer.getvalue()).decode("ascii")
                last_uri = "data:image/jpeg;base64," + encoded
                if len(last_uri) <= OCR_DATA_URI_MAX_CHARS:
                    return last_uri
        logger.warning(
            "图片OCR: 压缩后 data URI 仍超上限（%d 字符），按最小版本送模型", len(last_uri)
        )
        return last_uri


def _ocr_image(ctx: Context, image_url: str) -> str:
    """使用多模态大模型对图片型/无文字层文件进行OCR，提取全文文字

    优先把图片按 GET 下载、压缩后转 data URI 再送模型（SDK 对 data URI 不做 URL 可达性校验），
    避免第三方临时签名 URL 的 HEAD 403 被误判为「URL 不可达」；下载或转码失败时回退 URL 直传。
    """
    if not image_url or not image_url.strip():
        return ""
    model_image_url: str = image_url.strip()
    if not model_image_url.startswith("data:"):
        try:
            raw: bytes = _download_image_bytes(model_image_url)
            model_image_url = _image_bytes_to_data_uri(raw)
            logger.info(
                "图片OCR: 已下载并转为 data URI（原图 %d 字节，dataURI %d 字符），跳过 URL 可达性预检",
                len(raw),
                len(model_image_url),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "图片OCR: 下载/转码失败，回退 URL 直传（仍可能触发 SDK HEAD 预检）err=%s", e
            )
            model_image_url = image_url.strip()
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), OCR_CFG_PATH)
    with open(cfg_file, "r", encoding="utf-8") as fd:
        _cfg = json.load(fd)
    llm_config = dict(_cfg.get("config", {}))
    raw_model: Any = llm_config.pop("model", "")
    model: str = resolve_model_id(_cfg, raw_model)
    sp = _cfg.get("sp", "")
    up = _cfg.get("up", "")
    messages = [
        SystemMessage(content=sp),
        HumanMessage(content=[
            {"type": "text", "text": up},
            {"type": "image_url", "image_url": {"url": model_image_url}},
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


SLOT_VISION_CFG_PATH = "config/slot_vision_cfg.json"
SLOT_VISION_MAX_PAGES = 8      # 单份报告最多做几页页图核对（只针对存在空槽的页）
SLOT_VISION_DPI = 220          # 页图核对渲染分辨率：兼顾小字号可读性与图片 token 开销


def is_pdf_file(file_obj: Optional[File]) -> bool:
    """判断文件是否为 PDF（按字节流扩展名判断，避免仅凭 url 后缀误判）"""
    if file_obj is None:
        return False
    try:
        content, ext = FileOps._get_bytes_stream(file_obj)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"判断PDF类型失败: {e}")
        return False
    return bool(content) and ext == ".pdf"


def render_pdf_page_png(file_obj: Optional[File], page_no: int, dpi: int = SLOT_VISION_DPI) -> bytes:
    """把 PDF 指定页（1-based）渲染成 PNG 字节，供页图定向核对使用；失败返回空字节"""
    if file_obj is None or page_no <= 0:
        return b""
    try:
        content, ext = FileOps._get_bytes_stream(file_obj)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"页图核对: 读取文件字节失败: {e}")
        return b""
    if not content or ext != ".pdf":
        return b""
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"页图核对: PDF 解析失败: {e}")
        return b""
    try:
        if page_no > doc.page_count:
            return b""
        pix = doc[page_no - 1].get_pixmap(dpi=dpi)
        return bytes(pix.tobytes("png"))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"页图核对: 第{page_no}页渲染失败: {e}")
        return b""


def ask_slot_inner_by_image(ctx: Context, file_obj: Optional[File], page_no: int, anchor: str, hint: str) -> str:
    """页图定向核对：把该页渲染图交给多模态模型，只问「这一处括号里写了什么」，返回括号内原文

    与整页 OCR 不同，这里做的是闭式提问（只回答一处括号内容），准确率高、token 开销小；
    调用失败或无结果时返回空串，交由审核侧降级为待确认，绝不猜测内容。
    """
    png = render_pdf_page_png(file_obj, page_no)
    if not png:
        return ""
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), SLOT_VISION_CFG_PATH)
    with open(cfg_file, "r", encoding="utf-8") as fd:
        _cfg = json.load(fd)
    llm_config = dict(_cfg.get("config", {}))
    raw_model: Any = llm_config.pop("model", "")
    model: str = resolve_model_id(_cfg, raw_model)
    sp = str(_cfg.get("sp", "") or "")
    user_prompt = render_prompt(str(_cfg.get("up", "") or ""), {"anchor": anchor, "hint": hint})
    uri = "data:image/png;base64," + base64.b64encode(png).decode()
    messages = [
        SystemMessage(content=sp),
        HumanMessage(content=[
            {"type": "text", "text": user_prompt},
            {"type": "image_url", "image_url": {"url": uri}},
        ]),
    ]
    try:
        client = LLMClient(ctx=ctx)
        response = client.invoke(messages=messages, model=model, **llm_config)
        raw = get_text_content(response.content)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"页图核对: 第{page_no}页多模态调用失败: {e}")
        return ""
    inner = _parse_slot_inner(raw)
    logger.info(f"页图核对: 第{page_no}页{'命中' if inner else '未命中'}")
    return inner


def _parse_slot_inner(raw: str) -> str:
    """解析页图核对返回：优先取 JSON 的 inner 字段，失败则按纯文本首行处理"""
    text = str(raw or "").strip()
    if not text:
        return ""
    fence = re.sub(r"^```[a-zA-Z]*|```$", "", text).strip()
    try:
        data: Any = json.loads(fence)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        inner = data.get("inner")
        return inner if isinstance(inner, str) else ""
    matched = re.search(r'"inner"\s*:\s*"([^"]*)"', fence)
    if matched:
        return matched.group(1)
    return fence.splitlines()[0].strip() if fence else ""


def store_knowledge_doc(ctx: Context, text: str, title: str) -> List[str]:
    """将单份文本存入知识库（向量化存储），返回文档ID列表；空文本跳过

    入库前按内容指纹查台账，已入库过的同一份文件直接复用历史文档ID，
    不再重复向量化（避免同一报告重审 N 次就积 N 份文档，拖慢检索并引入噪声）。
    """
    doc_ids: List[str] = []
    if not text or not str(text).strip():
        logger.info(f"{title}文本为空，跳过知识库存入")
        return doc_ids
    digest: str = _knowledge_content_hash(str(text))
    existed: Optional[List[str]] = _ledger_lookup(digest)
    if existed is not None:
        logger.info(f"{title}内容已入库（指纹 {digest[:12]}），跳过重复向量化，复用文档ID: {existed}")
        return existed
    client = KnowledgeClient(config=Config(), ctx=ctx)
    doc = KnowledgeDocument(source=DataSourceType.TEXT, raw_data=str(text).strip(), uri=None, url=None)
    chunk_config = ChunkConfig(
        separator="\n",
        max_tokens=2000,
        remove_extra_spaces=False,
        remove_urls_emails=False,
    )
    response = client.add_documents(documents=[doc], table_name="coze_doc_knowledge", chunk_config=chunk_config)
    if response is None or getattr(response, "code", None) not in (0, None):
        msg = getattr(response, "msg", "未知错误")
        raise Exception(f"{title}存入知识库失败: {msg}")
    raw_ids = getattr(response, "doc_ids", None)
    if isinstance(raw_ids, list):
        doc_ids = [str(i) for i in raw_ids if i]
    _ledger_record(digest, title, doc_ids)
    logger.info(f"{title}已存入知识库，文档ID: {doc_ids}")
    return doc_ids


def _extract_pdf_text_with_pages(file_obj: File) -> str:
    """按页提取 PDF 文本，并在每页前加「【第N页】」标记，供页码/页眉页脚审核使用

    抽取策略（重要）：PDF 的绘制顺序不等于视觉顺序。Word 导出/加水印后的 PDF 常把「标签」和
    「取值」拆到内容流两端（例：页尾只剩「委托单位：」，而值「中国建筑第五工程局有限公司」被排到
    页首），默认按内容流顺序抽取会得到「值位为空」的假象，进而被模型判成「字段缺失」。因此按页做
    多通道抽取并择优：
      1. pymupdf `get_text("text", sort=True)`：按坐标排序，最接近视觉顺序（首选）；
      2. pypdf `extraction_mode="layout"`：按坐标重排（次选）；
      3. pypdf 默认模式：兜底（前两者都取不到文本时）。
    以「孤标签行最少」为择优指标，再对仍被拆开的「标签-值」做同页就近重连。
    """
    try:
        content, ext = FileOps._get_bytes_stream(file_obj)
        if ext != ".pdf":
            return ""
        reader = pypdf.PdfReader(io.BytesIO(content))
        pym_doc: Optional[Any] = None
        try:
            pym_doc = pymupdf.open(stream=content, filetype="pdf")
        except Exception as exc:  # noqa: BLE001
            logger.warning("pymupdf 打开 PDF 失败，改用 pypdf 单通道: %s", exc)
        parts: List[str] = []
        engine_stat: Dict[str, int] = {}
        reconnect_total: int = 0
        table_view_pages: List[int] = []
        for idx in range(1, len(reader.pages) + 1):
            candidates: List[Tuple[str, str]] = []
            if pym_doc is not None and idx - 1 < int(pym_doc.page_count):
                try:
                    pym_text: str = (pym_doc[idx - 1].get_text("text", sort=True) or "").strip()
                    if pym_text:
                        candidates.append(("pymupdf", pym_text))
                except Exception:  # noqa: BLE001
                    pass
                # T4：双栏版面按「左栏读完再读右栏」重排；仅明确双栏时产出候选，由择优逻辑决定是否采用
                if _env_on("CONTINUITY_RESTORE_COLUMN"):
                    try:
                        coord_blocks: List[Tuple[float, float, float, float, str]] = []
                        for block in pym_doc[idx - 1].get_text("blocks") or []:
                            if len(block) < 7 or int(block[6]) != 0:
                                continue
                            coord_blocks.append(
                                (
                                    float(block[0]),
                                    float(block[1]),
                                    float(block[2]),
                                    float(block[3]),
                                    str(block[4]),
                                )
                            )
                        column_text: Optional[str] = reflow_two_column_blocks(coord_blocks)
                        if column_text and column_text.strip():
                            candidates.append(("pymupdf-column", column_text.strip()))
                    except Exception:  # noqa: BLE001
                        pass
            try:
                layout_text: str = (reader.pages[idx - 1].extract_text(extraction_mode="layout") or "").strip()
                if layout_text:
                    candidates.append(("pypdf-layout", layout_text))
            except Exception:  # noqa: BLE001
                pass
            if not candidates:
                try:
                    plain_text: str = (reader.pages[idx - 1].extract_text() or "").strip()
                    if plain_text:
                        candidates.append(("pypdf-plain", plain_text))
                except Exception:  # noqa: BLE001
                    pass
            if not candidates:
                continue
            engine, page_text = _pick_page_text(candidates)
            page_text, reconnected = _reconnect_lone_labels(page_text)
            reconnect_total += reconnected
            engine_stat[engine] = engine_stat.get(engine, 0) + 1
            parts.append(f"【第{idx}页】\n{page_text}")
            # 表格页追加「表格视图」：按文字坐标还原单元格矩阵，抵消按视觉行拼接造成的列错位
            # （检测结果列的窄列双值、合并单元格判定列，纯文本会被拆到相邻行/列）
            if _env_on("TABLE_GRID_VIEW") and pym_doc is not None:
                try:
                    page_obj: Any = pym_doc[idx - 1]
                    if _page_is_multi_column(page_obj):
                        table_view: str = render_page_table_view(page_obj)
                        if table_view:
                            parts.append(f"【第{idx}页·表格视图】\n{table_view}")
                            table_view_pages.append(idx)
                except Exception as table_error:  # noqa: BLE001
                    logger.warning("第%d页表格视图生成失败：%s", idx, table_error)
        if pym_doc is not None:
            try:
                pym_doc.close()
            except Exception:  # noqa: BLE001
                pass
        if reconnect_total:
            logger.info("PDF 标签-值就近重连 %d 处（文本顺序错乱修复）", reconnect_total)
        if engine_stat:
            logger.info("PDF 按页抽取通道分布: %s", engine_stat)
        if table_view_pages:
            logger.info(
                "PDF 表格视图：%d 页追加结构化表格（前10页 %s）",
                len(table_view_pages),
                table_view_pages[:10],
            )
        return "\n\n".join(parts).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("按页提取 PDF 文本失败，回退普通文本提取: %s", exc)
        return ""


def _pick_page_text(candidates: List[Tuple[str, str]]) -> Tuple[str, str]:
    """在多个抽取通道结果中择优：孤标签行最少优先，其次字符数最多

    孤标签行（「委托单位：」后无值）是文本顺序被打乱的可观测指标，越少说明标签与值越贴近。
    """
    best_engine: str = candidates[0][0]
    best_text: str = candidates[0][1]
    best_score: int = _lone_label_count(best_text)
    for engine, text in candidates[1:]:
        score: int = _lone_label_count(text)
        if score < best_score or (score == best_score and len(text) > len(best_text)):
            best_engine, best_text, best_score = engine, text, score
    return best_engine, best_text


def _lone_label_count(text: str) -> int:
    """统计文本中「只有标签、冒号后无值」的行数"""
    if not text:
        return 0
    return sum(1 for line in text.split("\n") if is_lone_label_line(line))


def _reconnect_lone_labels(page_text: str) -> Tuple[str, int]:
    """把同页被拆开的「孤标签行 + 孤立值行」就近接回去，返回 (新文本, 重连处数)

    保守策略：仅向前看 `_RECONNECT_LOOKAHEAD` 行；遇到另一个标签/含冒号行即停止（说明这行标签
    确实没有值）；只接受「唯一候选值行」，不做任何猜测。
    """
    if not page_text:
        return page_text, 0
    lines: List[str] = page_text.split("\n")
    consumed: set = set()
    rebuilt: List[str] = []
    reconnected: int = 0
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        stripped: str = line.strip()
        if not is_lone_label_line(stripped):
            rebuilt.append(line)
            continue
        candidate_index: int = -1
        for look in range(index + 1, min(index + 1 + _RECONNECT_LOOKAHEAD, len(lines))):
            if look in consumed:
                continue
            probe: str = lines[look].strip()
            if not probe:
                continue
            if is_orphan_value_line(probe):
                candidate_index = look
                break
            if is_lone_label_line(probe) or "：" in probe or ":" in probe:
                break
        if candidate_index >= 0:
            rebuilt.append(f"{stripped}{lines[candidate_index].strip()}")
            consumed.add(candidate_index)
            reconnected += 1
            continue
        rebuilt.append(line)
    return "\n".join(rebuilt), reconnected


# 页脚页码标注：「第X页 共Y页」/「共Y页 第X页」
_FOOTER_LABEL_RE = re.compile(
    r"(?:第\s*\d+\s*页\s*[，,、/]?\s*共\s*\d+\s*页)|(?:共\s*\d+\s*页\s*[，,、/]?\s*第\s*\d+\s*页)"
)
# 已带【第N页】标记的文本（PDF 已按页提取）无需二次切分
_PAGE_MARKER_EXISTS_RE = re.compile(r"【第\d+页】")
# 页脚标注出现次数下限：低于该值说明不是「每页都有页脚」的常规报告，不切分
MIN_PAGINATE_LABELS = 3
# 页脚所在行的最大长度：超过该长度视为正文中引用了页码，不作为分页依据
MAX_FOOTER_LINE_LEN = 60


def _paginate_by_footer(text: str) -> str:
    """DOCX 等无真实分页的文档：按页脚页码标注切分并插入【第N页】标记

    使页码/总页数审核与 PDF 走同一套确定性规则（真实页序来自切分序号），
    避免大模型在无页序信息时自行猜测页号（曾出现「涉及第2-255页」而实际仅 251 页）。
    """
    if not text or _PAGE_MARKER_EXISTS_RE.search(text):
        return text
    boundaries: List[int] = []
    for match in _FOOTER_LABEL_RE.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        line = text[line_start:line_end].strip()
        # 仅当页脚标注基本独占一行时才认为是页脚，避免正文引用页码被误当分页点
        if not line or len(line) > MAX_FOOTER_LINE_LEN:
            continue
        if line_end > 0 and (not boundaries or line_end + 1 > boundaries[-1]):
            boundaries.append(line_end + 1 if line_end < len(text) else len(text))
    if len(boundaries) < MIN_PAGINATE_LABELS:
        return text
    parts: List[str] = []
    prev = 0
    for idx, boundary in enumerate(boundaries, start=1):
        segment = text[prev:boundary].strip()
        parts.append(f"【第{idx}页】\n{segment}")
        prev = boundary
    tail_text = text[prev:].strip()
    if tail_text:
        if len(tail_text) > 200:
            # 末尾还有一整页内容但缺页脚，保留为独立页，交由「部分页缺页码」规则报出
            parts.append(f"【第{len(boundaries) + 1}页】\n{tail_text}")
        else:
            # 页脚之后的零星尾注/签名并回最后一页，避免虚增页数造成误报
            parts[-1] = f"{parts[-1]}\n{tail_text}"
    logger.info("按页脚页码标注完成分页：共 %d 页（原文本 %d 字符）", len(parts), len(text))
    return "\n\n".join(parts)


# 页级内容完整性：单页文字层去空白后字符数低于该值，视为「内容不足页」（只含页眉/页脚/水印）
PAGE_TEXT_MIN_CHARS = 120
# 内容不足页里，字符数低于该值的页无论是否有章节关键词都补 OCR（真正的扫描页通常只有页眉页脚甚至为 0）
PAGE_OCR_FORCE_CHARS = 40
# 字符数介于两者之间时，只有命中章节关键词才补 OCR，避免把「照片页图注」也送进 OCR 制造噪声与成本
PAGE_OCR_KEYWORD_RE = re.compile(r"工程概况|基本情况|概况|仪器|设备|检测依据|结论|签\s*字|委托|样品|参数")
# 内容不足页还需以图片为主（位图覆盖面积占比）才值得 OCR，避免纯空白页也发起识别
PAGE_IMAGE_MIN_RATIO = 0.45
# 单份报告最多补 OCR 多少页（成本闸门：只补真正以图片承载正文的页）
PAGE_OCR_MAX_PAGES = 8
# 补 OCR 的渲染分辨率：低于页图核对（220），仅用于取回正文文字
PAGE_OCR_DPI = 150
# 页级 OCR 结果缓存目录：同一份文件同一页只花一次 token（键 = 文件摘要 + 页码 + dpi）
PAGE_OCR_CACHE_DIR = "/tmp/page_ocr"

_PAGE_BLOCK_RE = re.compile(r"【第(\d+)页】")


def _split_page_blocks(text: str) -> List[Tuple[int, str]]:
    """把带【第N页】标记的文本拆成 (页码, 该页正文) 列表"""
    if not isinstance(text, str) or not text:
        return []
    blocks: List[Tuple[int, str]] = []
    matches: List[Any] = list(_PAGE_BLOCK_RE.finditer(text))
    for index, match in enumerate(matches):
        try:
            page_no: int = int(match.group(1))
        except (TypeError, ValueError):
            continue
        start: int = match.end()
        end: int = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks.append((page_no, text[start:end]))
    return blocks


def _page_image_ratio(page: Any) -> float:
    """页面被位图覆盖的面积占比（用于判断「正文以图片承载」的页）"""
    try:
        area: float = float(page.rect.width * page.rect.height)
    except Exception:  # noqa: BLE001
        return 0.0
    if area <= 0:
        return 0.0
    covered: float = 0.0
    try:
        images: List[Any] = page.get_images(full=True) or []
    except Exception:  # noqa: BLE001
        return 0.0
    for info in images:
        try:
            xref: int = int(info[0])
            rects: List[Any] = page.get_image_rects(xref)
        except Exception:  # noqa: BLE001
            continue
        for rect in rects or []:
            covered += abs(float(rect.width) * float(rect.height))
    return min(1.0, covered / area)


def _ocr_page_cached(
    ctx: Context,
    file_obj: File,
    page_no: int,
    digest: str,
    dpi: int = PAGE_OCR_DPI,
) -> str:
    """页级 OCR + 本地缓存：同一份文件同一页只调用一次多模态模型

    重跑同一份报告（复核、补审、回归）时命中缓存，OCR 成本为 0；
    缓存只存识别文本，不存图片，键为「文件 sha1 + 页码 + dpi」。
    """
    cache_path: str = os.path.join(PAGE_OCR_CACHE_DIR, f"{digest}_{dpi}_{page_no}.txt")
    if os.path.isfile(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as handle:
                cached: str = handle.read()
            if cached.strip():
                logger.info("页级OCR补充：第%d页命中缓存", page_no)
                return cached
        except OSError:
            pass
    png: bytes = render_pdf_page_png(file_obj, page_no, dpi=dpi)
    if not png:
        return ""
    data_uri: str = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    page_text: str = _ocr_image(ctx, data_uri)
    if page_text and page_text.strip():
        try:
            os.makedirs(PAGE_OCR_CACHE_DIR, exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as handle:
                handle.write(page_text.strip())
        except OSError as error:
            logger.debug("页级OCR缓存写入失败（忽略）：%s", error)
    return page_text


# ---- 多列表格页识别（供审核侧判断「排版错位」是否为抽取伪影）----
TABLE_COL_GAP = 25.0        # 判定「跨列」的最小水平间隙（pt）：同一单元格内的词间距远小于该值
TABLE_ROW_TOL = 6.0         # 同一视觉行的 y 容差（pt）
TABLE_MIN_COLUMNS = 3       # 至少几列才算多列表格页
TABLE_MIN_ROW_RATIO = 0.35  # 含跨列间隙的行占比阈值（低于该值说明是段落页）
TABLE_MIN_WORDS = 12        # 词数过少的页不做判定（封面/空白页）


def _page_is_multi_column(page: Any) -> bool:
    """判断单页是否为「多列表格页」：列簇数达标且多数行存在跨列大间隙"""
    try:
        words: List[Any] = page.get_text("words") or []
    except Exception:  # noqa: BLE001
        return False
    if len(words) < TABLE_MIN_WORDS:
        return False
    rows: List[Tuple[float, List[Any]]] = []
    for word in sorted(words, key=lambda item: (float(item[1]), float(item[0]))):
        try:
            y0: float = float(word[1])
        except (TypeError, ValueError, IndexError):
            continue
        if rows and abs(y0 - rows[-1][0]) <= TABLE_ROW_TOL:
            rows[-1][1].append(word)
        else:
            rows.append((y0, [word]))
    multi_rows: int = 0
    cross_rows: int = 0
    for _y0, row_words in rows:
        if len(row_words) < 2:
            continue
        multi_rows += 1
        try:
            ordered: List[Any] = sorted(row_words, key=lambda item: float(item[0]))
            gaps: List[float] = [float(b[0]) - float(a[2]) for a, b in zip(ordered, ordered[1:])]
        except (TypeError, ValueError, IndexError):
            continue
        if gaps and max(gaps) > TABLE_COL_GAP:
            cross_rows += 1
    if multi_rows <= 0:
        return False
    if cross_rows / multi_rows < TABLE_MIN_ROW_RATIO:
        return False
    try:
        xs: List[float] = sorted(float(word[0]) for word in words)
    except (TypeError, ValueError, IndexError):
        return False
    columns: int = 1
    for left, right in zip(xs, xs[1:]):
        if right - left > TABLE_COL_GAP:
            columns += 1
    return columns >= TABLE_MIN_COLUMNS


def detect_table_layout_pages(file_obj: Optional[File]) -> List[int]:
    """按文字坐标识别「多列表格页」，返回物理页码列表（1 基），非 PDF 返回空列表

    为什么需要：PDF 表格的文字层由独立文本块组成，按视觉行拼接后同一行会混入多个单元格片段
    （例：检查位置列的「层」与缺陷描述列的「=0.12mm)」被压到同一行），模型据此会误判「文字错位」。
    这里只判定「是否多列表格页」，不做版面重排（重排会改变既有审核基线）。
    """
    if file_obj is None:
        return []
    try:
        content: bytes = FileOps.read_bytes(file_obj)
    except Exception as error:  # noqa: BLE001
        logger.warning("多列表格页识别：读取文件失败：%s", error)
        return []
    if not content:
        return []
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except Exception as error:  # noqa: BLE001
        logger.warning("多列表格页识别：PDF解析失败：%s", error)
        return []
    pages: List[int] = []
    try:
        for index in range(int(document.page_count)):
            if _page_is_multi_column(document[index]):
                pages.append(index + 1)
    finally:
        document.close()
    if pages:
        logger.info("多列表格页识别：共 %d 页命中（前10页 %s）", len(pages), pages[:10])
    return pages


def _supplement_low_content_pages(ctx: Context, file_obj: File, paged_text: str) -> str:
    """对「文字层几乎为空 + 以图片承载正文」的页做定向 OCR 回填

    只看总字符数会把「文字层只剩页眉页脚」的报告误判成「有文字层」（例如每页约 300 字的
    水印扫描件）：正文静默丢失，下游只能把它当成「内容未填」而误判。这里按页判断，
    只对内容不足且以图片为主的页补 OCR，页数受 PAGE_OCR_MAX_PAGES 限制，避免整本逐页 OCR。
    """
    if not paged_text or not paged_text.strip():
        return paged_text
    blocks: List[Tuple[int, str]] = _split_page_blocks(paged_text)
    if not blocks:
        return paged_text
    try:
        content: bytes = FileOps.read_bytes(file_obj)
    except Exception as error:  # noqa: BLE001
        logger.warning("页级OCR补充：读取PDF失败：%s", error)
        return paged_text
    if not content:
        return paged_text
    digest: str = hashlib.sha1(content).hexdigest()
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except Exception as error:  # noqa: BLE001
        logger.warning("页级OCR补充：PDF解析失败：%s", error)
        return paged_text
    targets: List[int] = []
    try:
        page_count: int = int(document.page_count)
        for page_no, body in blocks:
            if page_no < 1 or page_no > page_count:
                continue
            visible: int = len(re.sub(r"\s+", "", body))
            if visible >= PAGE_TEXT_MIN_CHARS:
                continue
            # 有图注的照片页（正文在文字层、图只是配图）不送 OCR：只有「几乎没字」或「命中章节关键词」才补
            if visible >= PAGE_OCR_FORCE_CHARS and not PAGE_OCR_KEYWORD_RE.search(body):
                continue
            if _page_image_ratio(document[page_no - 1]) < PAGE_IMAGE_MIN_RATIO:
                continue
            targets.append(page_no)
    finally:
        document.close()
    if not targets:
        return paged_text
    targets = sorted(set(targets))[:PAGE_OCR_MAX_PAGES]
    replacements: Dict[int, str] = {}
    for page_no in targets:
        try:
            page_text: str = _ocr_page_cached(ctx, file_obj, page_no, digest)
        except Exception as error:  # noqa: BLE001 - 单页 OCR 失败不影响其它页
            logger.warning("页级OCR补充：第%d页OCR失败：%s", page_no, error)
            continue
        if page_text and len(re.sub(r"\s+", "", page_text)) > PAGE_TEXT_MIN_CHARS:
            replacements[page_no] = page_text.strip()
    if not replacements:
        return paged_text
    rebuilt: List[str] = []
    for page_no, body in blocks:
        piece: Optional[str] = replacements.get(page_no)
        rebuilt.append(f"【第{page_no}页】\n{piece if piece else body.strip()}")
    logger.info("页级OCR补充：共补充 %d 页（页码 %s）", len(replacements), sorted(replacements))
    return "\n\n".join(rebuilt)


def _collect_restore_points(
    collector: Optional[List[Dict[str, Any]]],
    points: List[Dict[str, Any]],
) -> None:
    """把断点还原位点收集到调用方传入的容器（不传则仅写日志）"""
    if collector is None or not points:
        return
    collector.extend(points)


def extract_file_text(
    ctx: Context,
    file_obj: File,
    restore_points: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """对单份文件做健壮文本提取：文本层 → 图片OCR → 文档解析(文本层/扫描拆页OCR) → URL直接识别

    :param restore_points: 可选容器，用于收集断点还原位点（单元格折行/跨页续表），供上游追溯
    """
    if file_obj is None:
        return ""
    # PDF 优先按页提取并写入页码标记，便于文档格式审核核对页码
    is_pdf = ".pdf" in str(getattr(file_obj, "url", "") or "").lower()
    if is_pdf:
        paged_text = _extract_pdf_text_with_pages(file_obj)
        # 页级完整性兜底：文字层只有页眉页脚的页（正文在图片里）定向补 OCR
        paged_text = _supplement_low_content_pages(ctx, file_obj, paged_text)
        if len(paged_text.strip()) >= MIN_PAGED_TEXT_LEN:
            # 断点还原：单元格折行(T1) + 同表跨页续表(T2)，能唯一还原的不再作为断点
            paged_text, points = restore_text(paged_text, "pdf")
            _collect_restore_points(restore_points, points)
            return paged_text
    text = _extract_text(file_obj)
    if text:
        paged_text = _paginate_by_footer(text)
        paged_text, points = restore_text(paged_text, "docx")
        _collect_restore_points(restore_points, points)
        return paged_text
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
                # 断点还原（OCR 严格模式：关闭行内拼接，仅接受足够长的还原值，降低噪声误拼）
                local_text, ocr_points = restore_text(local_text, "ocr", strict=True)
                _collect_restore_points(restore_points, ocr_points)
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
        if text:
            # 断点还原（OCR 严格模式）
            text, ocr_points = restore_text(text, "ocr", strict=True)
            _collect_restore_points(restore_points, ocr_points)
    return _paginate_by_footer(text) if text else ""
