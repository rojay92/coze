"""审核工作流 - LLM 调用与 JSON 解析公共辅助"""
import json
import logging
import os
import time
from typing import Any, Dict, List, Tuple
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from coze_coding_utils.runtime_ctx.context import Context

logger = logging.getLogger(__name__)

# 大模型调用最大尝试次数与退避基数（秒）
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_BACKOFF_SECONDS = 1.5


class LLMInvokeError(RuntimeError):
    """大模型调用或输出解析失败（已重试仍失败）"""


def get_text_content(content: Any) -> str:
    """安全地将 LLM 响应 content 转为字符串"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if content and isinstance(content[0], str):
            return " ".join(content)
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
        return " ".join(parts)
    return str(content)


def _fix_bare_quotes(text: str) -> str:
    """将 JSON 字符串值内部的裸双引号替换为单引号（降级修复），保留 JSON 结构"""
    result: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == '"':
            j = i + 1
            while j < n:
                if text[j] == '\\' and j + 1 < n:
                    j += 2
                elif text[j] == '"':
                    break
                else:
                    j += 1
            if j < n:
                content = text[i + 1:j]
                content = content.replace('"', "'")
                result.append('"' + content + '"')
                i = j + 1
                continue
        result.append(text[i])
        i += 1
    return ''.join(result)


def extract_json(text: str) -> Dict[str, Any]:
    """从 LLM 输出文本中提取 JSON 对象并解析"""
    text = text.strip()
    # 去除 markdown 代码块围栏
    if text.startswith("```"):
        lines = text.splitlines()
        lines = [ln for ln in lines if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
        return {"result": data}
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            sub = text[start:end + 1]
            try:
                data = json.loads(sub)
                if isinstance(data, dict):
                    return data
                return {"result": data}
            except json.JSONDecodeError:
                # 尝试修复字符串值中的裸引号后再解析
                try:
                    fixed = _fix_bare_quotes(sub)
                    data = json.loads(fixed)
                    if isinstance(data, dict):
                        return data
                    return {"result": data}
                except json.JSONDecodeError:
                    logger.warning("模型输出 JSON 解析失败（裸引号修复后仍失败），长度 %d", len(text))
                    return {"raw": text}
        logger.warning("模型输出未找到 JSON 对象，长度 %d", len(text))
        return {"raw": text}


def _load_llm_cfg(config: RunnableConfig) -> Dict[str, Any]:
    """读取节点 metadata 指定的模型配置文件，缺失时抛出明确异常"""
    metadata: Any = config.get("metadata") if isinstance(config, dict) else None
    if not isinstance(metadata, dict):
        raise LLMInvokeError("节点缺少 metadata 配置（需指定 llm_cfg）")
    llm_cfg_path: Any = metadata.get("llm_cfg")
    if not isinstance(llm_cfg_path, str) or not llm_cfg_path.strip():
        raise LLMInvokeError("节点 metadata 缺少 llm_cfg 配置")
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), llm_cfg_path)
    try:
        with open(cfg_file, "r", encoding="utf-8") as fd:
            loaded: Any = json.load(fd)
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMInvokeError(f"模型配置读取失败({cfg_file}): {exc}") from exc
    if not isinstance(loaded, dict):
        raise LLMInvokeError(f"模型配置格式非法({cfg_file})")
    return loaded


def call_review_llm(
    ctx: Context,
    config: RunnableConfig,
    up_params: Dict[str, Any],
    max_attempts: int = LLM_MAX_ATTEMPTS,
) -> Dict[str, Any]:
    """读取节点元数据注入的 LLM 配置，渲染模板并调用大模型，返回结构化 JSON

    失败自动重试（指数退避）；重试耗尽后抛出 LLMInvokeError，由节点决定降级方式。
    """
    _cfg = _load_llm_cfg(config)

    llm_config = dict(_cfg.get("config", {}))
    model = llm_config.pop("model", "doubao-seed-2-0-pro-260215")
    sp = _cfg.get("sp", "")
    up = _cfg.get("up", "")

    up_rendered = Template(up).render(up_params)
    # sp 同样支持 Jinja2 模板变量（如 coding_audit 的 {{rule}}），统一渲染，避免变量未注入
    sp_rendered = Template(sp).render(up_params)
    messages = [
        SystemMessage(content=sp_rendered),
        HumanMessage(content=up_rendered),
    ]

    last_error = ""
    attempts = max(1, int(max_attempts))
    for attempt in range(1, attempts + 1):
        try:
            client = LLMClient(ctx=ctx)
            response = client.invoke(messages=messages, model=model, **llm_config)
            text = get_text_content(response.content)
            payload = extract_json(text)
            if isinstance(payload, dict) and set(payload.keys()) == {"raw"}:
                raise ValueError("模型输出无法解析为合法 JSON")
            return payload
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("大模型调用失败（第 %d/%d 次）：%s", attempt, attempts, last_error)
            if attempt < attempts:
                time.sleep(LLM_RETRY_BACKOFF_SECONDS * attempt)
    raise LLMInvokeError(f"大模型调用失败（已重试 {attempts} 次）：{last_error}")


def safe_call_review_llm(
    ctx: Context,
    config: RunnableConfig,
    up_params: Dict[str, Any],
) -> Tuple[Dict[str, Any], str]:
    """调用大模型的安全封装：失败不抛异常，返回 (payload, 错误信息)"""
    try:
        return call_review_llm(ctx, config, up_params), ""
    except Exception as exc:  # noqa: BLE001
        logger.exception("大模型调用降级，节点将输出待确认结果")
        return {}, f"{type(exc).__name__}: {exc}"
