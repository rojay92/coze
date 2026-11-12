"""审核工作流 - LLM 调用与 JSON 解析公共辅助"""
import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Dict, List, Optional, Tuple
from jinja2 import Environment, FileSystemLoader, Template
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import SystemMessage, HumanMessage
from coze_coding_dev_sdk import LLMClient
from coze_coding_utils.runtime_ctx.context import Context

logger = logging.getLogger(__name__)

# 大模型调用最大尝试次数与退避基数（秒）
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_BACKOFF_SECONDS = 1.5
# 单次调用硬超时（秒），避免长文本调用挂死拖垮整条工作流
LLM_CALL_TIMEOUT_SECONDS = float(os.getenv("LLM_CALL_TIMEOUT_SECONDS", "180"))
# 单节点内所有重试的总耗时预算（秒）
LLM_TOTAL_BUDGET_SECONDS = float(os.getenv("LLM_TOTAL_BUDGET_SECONDS", "420"))

# 结果级缓存：同一份文档 / 同一份提示词重复调用（重跑、失败重试、多节点共用片段）直接复用，
# 缓存键 = md5(模型 + 渲染后的 sp + 渲染后的 up)，因此提示词或模型一改即自动失效，不会串结果。
LLM_CACHE_DIR = os.getenv("LLM_CACHE_DIR", "/tmp/llm_cache")
LLM_CACHE_ENABLED = os.getenv("LLM_CACHE_ENABLED", "1").strip().lower() not in ("0", "false", "no")
# 缓存保留天数与最大文件数：定期清理，避免 /tmp 随历史文档无限膨胀
LLM_CACHE_TTL_DAYS = float(os.getenv("LLM_CACHE_TTL_DAYS", "7"))
LLM_CACHE_MAX_FILES = int(os.getenv("LLM_CACHE_MAX_FILES", "2000"))
# 清理动作节流间隔（秒），避免每次写缓存都扫描目录
LLM_CACHE_PRUNE_INTERVAL_SECONDS = float(os.getenv("LLM_CACHE_PRUNE_INTERVAL_SECONDS", "600"))
_last_prune_at: float = 0.0

# 模型档位 → 默认 model_id
# 配置文件只声明「档位」（model_tier），真实 model_id 在此统一解析，便于按量级调档与整体切换模型。
DEFAULT_TIER_MODELS: Dict[str, str] = {
    "pro": "doubao-seed-2-0-pro-260215",
    "lite": "doubao-seed-2-0-lite-260215",
    "mini": "doubao-seed-2-0-mini-260215",
}
# 档位级环境变量前缀：AUDIT_MODEL_PRO / AUDIT_MODEL_LITE / AUDIT_MODEL_MINI
MODEL_TIER_ENV_PREFIX = "AUDIT_MODEL_"
# 全局环境变量：设置后所有节点统一走同一个模型（用于整体切到自有/第三方模型）
MODEL_ALL_ENV = "AUDIT_MODEL_ALL"

# JSON 解析失败后，下一轮重试追加的纠正提示（不额外增加调用次数，只提高重试命中率）
_JSON_RETRY_HINT: str = (
    "上一次输出不是合法 JSON，无法解析。请重新输出：只输出一个合法的 JSON 对象，"
    "不要输出任何解释文字、不要使用 markdown 代码块，字符串内部的英文双引号必须转义为 \\\"。"
)


def resolve_model_id(_cfg: Dict[str, Any], cfg_model: Any = "") -> str:
    """解析本次调用实际使用的 model_id

    优先级：节点级固定 ``model_pin`` > 全局环境变量 AUDIT_MODEL_ALL >
    档位环境变量 AUDIT_MODEL_{PRO|LITE|MINI} > 档位默认模型 > 配置文件 ``config.model``。

    环境变量用于**不改代码**把全部或部分节点切到自有（第三方）模型：
    设置 ``AUDIT_MODEL_ALL=<你的model_id>`` 即全部节点生效。
    """
    pin_raw: Any = _cfg.get("model_pin")
    if isinstance(pin_raw, str) and pin_raw.strip():
        return pin_raw.strip()

    all_override: str = os.getenv(MODEL_ALL_ENV, "").strip()
    if all_override:
        return all_override

    tier_raw: Any = _cfg.get("model_tier")
    tier: str = tier_raw.strip().lower() if isinstance(tier_raw, str) else ""
    if tier:
        tier_override: str = os.getenv(f"{MODEL_TIER_ENV_PREFIX}{tier.upper()}", "").strip()
        if tier_override:
            return tier_override
        tier_model: str = DEFAULT_TIER_MODELS.get(tier, "")
        if tier_model:
            return tier_model

    fallback: str = cfg_model.strip() if isinstance(cfg_model, str) and cfg_model.strip() else ""
    return fallback or DEFAULT_TIER_MODELS["pro"]


# 提示词公共片段根目录（默认 config/，片段以 {% include "prompts/xxx.md" %} 引用）
PROMPT_FRAGMENT_ROOT_ENV = "PROMPT_FRAGMENT_ROOT"


def _prompt_fragment_root() -> str:
    """公共片段搜索根目录：默认 ${COZE_WORKSPACE_PATH}/config"""
    override: str = os.getenv(PROMPT_FRAGMENT_ROOT_ENV, "").strip()
    if override:
        return override
    return os.path.join(os.getenv("COZE_WORKSPACE_PATH", "."), "config")


def render_prompt(text: Any, params: Optional[Dict[str, Any]] = None) -> str:
    """渲染提示词模板（sp/up）

    不含 ``{% ... %}`` 时与 ``Template(text).render(params)`` 完全等价；
    含 ``{% include %}`` 时切换到带 FileSystemLoader 的环境，以复用 ``config/prompts`` 下的公共片段。
    渲染结果参与缓存键计算，因此片段化改造不会改变实际送入模型的内容。
    """
    raw: str = str(text or "")
    payload: Dict[str, Any] = params if isinstance(params, dict) else {}
    if "{%" not in raw:
        return Template(raw).render(payload)
    env: Environment = Environment(
        loader=FileSystemLoader(_prompt_fragment_root()),
        autoescape=False,
        keep_trailing_newline=False,
    )
    return env.from_string(raw).render(payload)


class LLMInvokeError(RuntimeError):
    """大模型调用或输出解析失败（已重试仍失败）"""


def _cache_key(
    model: str,
    sp_rendered: str,
    up_rendered: str,
    sampling: Optional[Dict[str, Any]] = None,
) -> str:
    """缓存键：模型 + 采样参数 + 渲染后提示词（任一变更即自动失效）

    采样参数必须参与键计算：调整 max_completion_tokens / temperature 后若仍命中旧结果，
    会拿到调参前的（可能被截断的）输出，导致调参看似无效。
    """
    raw: str = json.dumps(
        {
            "model": model,
            "sampling": sampling or {},
            "sp": sp_rendered,
            "up": up_rendered,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _prune_cache_dir() -> None:
    """按 TTL 与最大文件数清理缓存目录（失败只记日志，绝不影响主流程）"""
    global _last_prune_at
    if not LLM_CACHE_ENABLED:
        return
    now: float = time.time()
    if now - _last_prune_at < LLM_CACHE_PRUNE_INTERVAL_SECONDS:
        return
    _last_prune_at = now
    try:
        os.makedirs(LLM_CACHE_DIR, exist_ok=True)
        ttl_seconds: float = LLM_CACHE_TTL_DAYS * 86400
        alive: List[Tuple[float, str]] = []
        with os.scandir(LLM_CACHE_DIR) as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                try:
                    mtime: float = entry.stat().st_mtime
                except OSError:
                    continue
                if ttl_seconds > 0 and now - mtime > ttl_seconds:
                    try:
                        os.remove(entry.path)
                    except OSError:
                        pass
                    continue
                alive.append((mtime, entry.path))
        if LLM_CACHE_MAX_FILES > 0 and len(alive) > LLM_CACHE_MAX_FILES:
            alive.sort()
            for _, path in alive[: len(alive) - LLM_CACHE_MAX_FILES]:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError as exc:
        logger.warning("大模型缓存清理失败（忽略）：%s", exc)


def _read_cached_payload(key: str) -> Optional[Dict[str, Any]]:
    """读取缓存的结构化结果；未开启、未命中、内容非法均返回 None"""
    if not LLM_CACHE_ENABLED or not key:
        return None
    path: str = os.path.join(LLM_CACHE_DIR, f"{key}.json")
    try:
        with open(path, "r", encoding="utf-8") as fd:
            cached: Any = json.load(fd)
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(cached, dict) and cached:
        return cached
    return None


def _write_cached_payload(key: str, payload: Dict[str, Any]) -> None:
    """写入缓存（失败只记日志，绝不影响主流程）"""
    if not LLM_CACHE_ENABLED or not key or not payload:
        return
    path: str = os.path.join(LLM_CACHE_DIR, f"{key}.json")
    try:
        os.makedirs(LLM_CACHE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fd:
            json.dump(payload, fd, ensure_ascii=False)
    except OSError as exc:
        logger.warning("大模型结果缓存写入失败（忽略）：%s", exc)
        return
    # 写入成功后按节流间隔做一次目录清理（TTL + 容量上限）
    _prune_cache_dir()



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


def _sanitize_json_text(text: str) -> str:
    """常见格式污染的兜底清洗：中文引号、对象/数组尾逗号、单引号键名

    只做确定性字符串替换，不改变 JSON 结构；若清洗后仍非法，由调用方继续走截断恢复。
    """
    cleaned: str = text
    # 中文引号统一降级为单引号：值内部的引号替换成英文双引号会破坏 JSON 结构，
    # 替换成单引号可保住结构；若中文引号被用作键名包裹符，下面的键名正则会再修正。
    cleaned = cleaned.replace("“", "'").replace("”", "'")
    cleaned = cleaned.replace("‘", "'").replace("’", "'")
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    cleaned = re.sub(r"'([A-Za-z_][A-Za-z0-9_]*)'(\s*:)", r'"\1"\2', cleaned)
    return cleaned


def _close_brackets(candidate: str) -> str:
    """为被截断的 JSON 片段补齐未闭合的 } / ]（字符串内的括号不计数）"""
    stack: List[str] = []
    in_string = False
    escaped = False
    for ch in candidate:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    closers: List[str] = []
    for opener in reversed(stack):
        closers.append("}" if opener == "{" else "]")
    return candidate + "".join(closers)


def _repair_truncated_json(text: str) -> Dict[str, Any]:
    """模型输出被 max_completion_tokens 截断时，尽可能恢复已完整的部分

    做法：定位首个 '{'，从后往前逐个尝试以 '}' 截断并补齐括号后再解析，命中即返回，
    使「条目多导致输出被截断」时仍能保留已生成的部分条目，而不是整体丢失。
    """
    start = text.find("{")
    if start == -1:
        return {}
    body = text[start:]
    positions = [idx for idx, ch in enumerate(body) if ch == "}"]
    for pos in reversed(positions[-80:]):
        candidate = body[: pos + 1]
        for attempt in (candidate, _close_brackets(candidate)):
            try:
                data = json.loads(attempt)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                logger.warning("模型输出疑似被截断，已恢复前 %d 字符的可用 JSON", len(candidate))
                return data
    return {}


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
                # 第 1 层：修复字符串值中的裸引号
                try:
                    fixed = _fix_bare_quotes(sub)
                    data = json.loads(fixed)
                    if isinstance(data, dict):
                        return data
                    return {"result": data}
                except json.JSONDecodeError:
                    pass
                # 第 2 层：清洗中文引号 / 尾逗号 / 单引号键名
                try:
                    cleaned = _sanitize_json_text(sub)
                    data = json.loads(cleaned)
                    if isinstance(data, dict):
                        return data
                    return {"result": data}
                except json.JSONDecodeError:
                    pass
                # 第 3 层：按 } 回退截断并补齐括号，保留已生成的条目
                recovered = _repair_truncated_json(text)
                if recovered:
                    return recovered
                logger.warning(
                    "模型输出 JSON 解析失败（裸引号/格式清洗后仍失败），长度 %d，前 200 字符：%s",
                    len(text),
                    text[:200],
                )
                return {"raw": text}
        recovered = _repair_truncated_json(text)
        if recovered:
            return recovered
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


def _invoke_with_timeout(
    client: LLMClient,
    messages: List[Any],
    model: str,
    llm_config: Dict[str, Any],
    timeout: float,
) -> Any:
    """带硬超时的模型调用（SDK 未暴露 timeout 参数，用线程 future 兜底）"""
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(client.invoke, messages=messages, model=model, **llm_config)
    try:
        return future.result(timeout=timeout)
    finally:
        executor.shutdown(wait=False)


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
    raw_model: Any = llm_config.pop("model", "")
    model: str = resolve_model_id(_cfg, raw_model)
    tier_raw: Any = _cfg.get("model_tier")
    tier_label: str = tier_raw.strip().lower() if isinstance(tier_raw, str) and tier_raw.strip() else "custom"
    logger.info("大模型调用：档位=%s，模型=%s", tier_label, model)
    sp = _cfg.get("sp", "")
    up = _cfg.get("up", "")

    up_rendered = render_prompt(up, up_params)
    # sp 同样支持 Jinja2 模板变量（如 coding_audit 的 {{rule}}），统一渲染，避免变量未注入
    sp_rendered = render_prompt(sp, up_params)
    base_messages: List[Any] = [
        SystemMessage(content=sp_rendered),
        HumanMessage(content=up_rendered),
    ]
    messages: List[Any] = list(base_messages)

    cache_key: str = _cache_key(model, sp_rendered, up_rendered, llm_config)
    cached_payload: Optional[Dict[str, Any]] = _read_cached_payload(cache_key)
    if cached_payload is not None:
        logger.info("大模型结果缓存命中（key=%s），跳过实际调用", cache_key[:8])
        return cached_payload

    last_error = ""
    timeout_retried = False
    json_retry = False
    attempts = max(1, int(max_attempts))
    deadline = time.monotonic() + LLM_TOTAL_BUDGET_SECONDS
    for attempt in range(1, attempts + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            last_error = last_error or "节点调用总耗时预算耗尽"
            break
        # 超时重试轮缩减单次时限，避免与上一次尚未取消的底层请求长时间并行占用配额
        timeout_cap: float = LLM_CALL_TIMEOUT_SECONDS * 0.6 if timeout_retried else LLM_CALL_TIMEOUT_SECONDS
        call_timeout = max(10.0, min(timeout_cap, remaining))
        # JSON 解析失败后的重试轮追加纠正提示，提高单次重试的命中率
        if json_retry:
            messages = list(base_messages) + [HumanMessage(content=_JSON_RETRY_HINT)]
            json_retry = False
        else:
            messages = list(base_messages)
        try:
            client = LLMClient(ctx=ctx)
            response = _invoke_with_timeout(client, messages, model, llm_config, call_timeout)
            meta: Any = getattr(response, "response_metadata", None)
            finish_reason = ""
            if isinstance(meta, dict):
                finish_reason = str(meta.get("finish_reason") or meta.get("stop_reason") or "")
            if finish_reason.lower() in ("length", "max_tokens", "length_limit"):
                logger.warning(
                    "模型输出达到 token 上限被截断（finish_reason=%s），将尝试恢复已生成部分",
                    finish_reason,
                )
            text = get_text_content(response.content)
            payload = extract_json(text)
            if isinstance(payload, dict) and set(payload.keys()) == {"raw"}:
                json_retry = True
                raise ValueError("模型输出无法解析为合法 JSON")
            _write_cached_payload(cache_key, payload)
            return payload
        except FuturesTimeoutError:
            last_error = f"TimeoutError: 单次调用超过 {call_timeout:.0f} 秒"
            if not timeout_retried and attempt < attempts:
                timeout_retried = True
                logger.warning(
                    "大模型调用超时（第 %d/%d 次，限时 %.0f 秒），缩减时限后重试 1 次",
                    attempt,
                    attempts,
                    call_timeout,
                )
                continue
            logger.warning("大模型调用超时（第 %d/%d 次，限时 %.0f 秒），不再重试", attempt, attempts, call_timeout)
            # SDK 不支持取消，超时后底层请求仍在跑；继续重试会叠加并发与配额消耗，
            # 因此本轮超时额度用尽后直接结束，交由节点降级为「待确认」，保证整体耗时有界。
            break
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
