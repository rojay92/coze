"""审核工作流 - LLM 调用与 JSON 解析公共辅助"""
import json
import os
from typing import Any, Dict, List
from jinja2 import Template
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from coze_coding_utils.runtime_ctx.context import Context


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
                    return {"raw": text}
        return {"raw": text}


def call_review_llm(ctx: Context, config: RunnableConfig, up_params: Dict[str, Any]) -> Dict[str, Any]:
    """读取节点元数据注入的 LLM 配置，渲染模板并调用大模型，返回结构化 JSON"""
    cfg_file = os.path.join(os.getenv("COZE_WORKSPACE_PATH", ""), config["metadata"]["llm_cfg"])
    with open(cfg_file, "r", encoding="utf-8") as fd:
        _cfg = json.load(fd)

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
    client = LLMClient(ctx=ctx)
    response = client.invoke(messages=messages, model=model, **llm_config)
    text = get_text_content(response.content)
    return extract_json(text)