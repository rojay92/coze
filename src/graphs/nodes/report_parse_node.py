"""报告解析节点：读取检测报告文件提取全文文本（支持图片型报告多模态OCR兜底）"""
import os
import json
import logging
import re
from typing import Any, Dict, Tuple
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from coze_coding_utils.runtime_ctx.context import Context
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from utils.file.file import FileOps, infer_file_category
from graphs.state import ReportParseInput, ReportParseOutput
from graphs.nodes._llm_helper import get_text_content

logger = logging.getLogger(__name__)


def _load_cfg(config: RunnableConfig) -> Dict[str, Any]:
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), config["metadata"]["llm_cfg"])
    with open(cfg_file, "r", encoding="utf-8") as fd:
        return json.load(fd)


def _ocr_image(ctx: Context, config: RunnableConfig, image_url: str) -> str:
    """使用多模态大模型从图片中识别检测报告文字"""
    _cfg = _load_cfg(config)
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
    return get_text_content(response.content)


def _classify(report) -> Tuple[str, str]:
    """返回 (category, ext)"""
    try:
        return infer_file_category(report.url)
    except Exception:  # noqa: BLE001
        return "default", ""


def _try_extract_report_no(text: str) -> str:
    """从报告文本中尽量提取报告编号（BG+日期+序号形式）"""
    if not text:
        return ""
    m = re.search(r"(报告编号|编号)[:：\s]*([A-Za-z0-9\-]+)", text)
    if m:
        return m.group(2)
    m2 = re.search(r"\b(BG\d{6,})\b", text)
    if m2:
        return m2.group(1)
    return ""


def report_parse_node(state: ReportParseInput, config: RunnableConfig, runtime: Runtime[Context]) -> ReportParseOutput:
    """
    title: 报告文本解析
    desc: 读取上传的检测报告文件提取全文文本；当文件为扫描图片(无文字层)时，自动调用多模态大模型OCR识别文字，供各审核节点进行智能比对
    integrations: 大语言模型
    """
    ctx = runtime.context

    # 第一步：尝试文档文本层提取（DOCX/文字层PDF/TXT 等）
    text = ""
    try:
        raw = FileOps.extract_text(state.report)
        if raw and not raw.strip().startswith("[FileOps Error]"):
            text = raw.strip()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"报告文本层提取异常: {e}")

    report_url = state.report.url or ""
    report_no = _try_extract_report_no(text)

    if text:
        return ReportParseOutput(report_text=text, report_no=report_no, report_url=report_url)

    # 第二步：文本为空/失败，判断文件类别
    category, ext = _classify(state.report)

    if category == "image":
        logger.info("报告为图片型(无文字层)，启用多模态OCR识别")
        ocr_text = _ocr_image(ctx, config, state.report.url)
        if ocr_text.strip():
            return ReportParseOutput(report_text=ocr_text.strip(), report_no=_try_extract_report_no(ocr_text), report_url=report_url)
        raise Exception("报告为图片但未能识别出文字，请上传文字清晰的报告图片")

    # 第三步：其他无文字层类型（如扫描版PDF）给出明确、可操作的提示
    hint = f"报告解析文本为空（文件类型: {ext}）。原因可能是：文件为扫描版(无文字层)或格式不受支持。请上传带文字层的PDF/DOCX，或上传清晰的图片版报告。"
    logger.warning(hint)
    raise Exception(hint)