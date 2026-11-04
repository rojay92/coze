"""扣子工作流调用统一出口：统一超时、失败重试、结果缓存与结构化日志

所有节点调用平台工作流（LIMS 取数、编码规则检索、资质范围检索等）都应走这里，
避免每个节点各写一套 requests + 各自决定是否重试。
"""
import os
import json
import time
import hashlib
import logging
from typing import Any, Dict, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

# 单次请求超时（秒）
WORKFLOW_TIMEOUT_SECONDS: int = max(5, int(os.environ.get("WORKFLOW_TIMEOUT_SECONDS", "30")))
# 总尝试次数（含首次）
WORKFLOW_MAX_ATTEMPTS: int = max(1, int(os.environ.get("WORKFLOW_MAX_ATTEMPTS", "2")))
# 重试退避基数（秒）：第 n 次重试等待 n * 基数
WORKFLOW_RETRY_BACKOFF_SECONDS: float = max(0.0, float(os.environ.get("WORKFLOW_RETRY_BACKOFF_SECONDS", "0.8")))
# 成功结果缓存 TTL（秒），0 表示关闭
WORKFLOW_CACHE_TTL_SECONDS: int = max(0, int(os.environ.get("WORKFLOW_CACHE_TTL_SECONDS", "300")))
_WORKFLOW_CACHE_MAX_ENTRIES: int = 256

# key -> (过期时间戳, data)
_WORKFLOW_CACHE: Dict[str, Tuple[float, Any]] = {}


def _cache_key(workflow_id: str, parameters: Dict[str, Any], cache_scope: str) -> str:
    """缓存键：作用域 + 工作流 + 参数摘要"""
    raw: str = json.dumps(parameters, ensure_ascii=False, sort_keys=True, default=str)
    digest: str = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return f"{cache_scope}|{workflow_id}|{digest}"


def _cache_get(key: str) -> Tuple[bool, Any]:
    """读缓存：返回 (是否命中, 数据)；命中空结果（None）也视为未命中"""
    hit = _WORKFLOW_CACHE.get(key)
    if hit is None:
        return False, None
    expire_at, data = hit
    if time.time() > expire_at:
        _WORKFLOW_CACHE.pop(key, None)
        return False, None
    return True, data


def _cache_put(key: str, data: Any, ttl: int) -> None:
    """写缓存，仅缓存成功结果；容量满时淘汰最早过期项"""
    if ttl <= 0:
        return
    if len(_WORKFLOW_CACHE) >= _WORKFLOW_CACHE_MAX_ENTRIES:
        oldest_key: str = min(_WORKFLOW_CACHE, key=lambda k: _WORKFLOW_CACHE[k][0])
        _WORKFLOW_CACHE.pop(oldest_key, None)
    _WORKFLOW_CACHE[key] = (time.time() + ttl, data)


def clear_workflow_cache() -> None:
    """清空工作流结果缓存（切换环境或需要强制刷新时调用）"""
    _WORKFLOW_CACHE.clear()


def _build_headers() -> Optional[Dict[str, str]]:
    """构造请求头；缺少 token 时返回 None"""
    token: str = os.environ.get("COZE_WORKLOAD_API_TOKEN", "")
    if not token:
        logger.warning("未配置 COZE_WORKLOAD_API_TOKEN，无法调用工作流")
        return None
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    extra_headers: str = os.environ.get("COZE_EXTRA_HEADERS", "")
    for pair in extra_headers.split(";"):
        pair = pair.strip()
        if "=" in pair:
            key, value = pair.split("=", 1)
            headers[key.strip()] = value.strip()
    return headers


def run_coze_workflow(
    workflow_id: str,
    parameters: Dict[str, Any],
    timeout: Optional[int] = None,
    attempts: Optional[int] = None,
    cache_ttl: Optional[int] = None,
    cache_scope: str = "default",
) -> Optional[Any]:
    """调用扣子工作流并返回 data 字段（字符串形态会尝试反序列化）

    - 成功结果按 (作用域, 工作流, 参数) 缓存 cache_ttl 秒，便于同一报告重审时复用
    - 失败（网络异常/HTTP 错误/code!=0）按 attempts 次重试并线性退避
    - 返回 None 表示最终失败，调用方需自行降级
    """
    target_timeout: int = timeout if timeout is not None else WORKFLOW_TIMEOUT_SECONDS
    target_attempts: int = attempts if attempts is not None else WORKFLOW_MAX_ATTEMPTS
    target_ttl: int = cache_ttl if cache_ttl is not None else WORKFLOW_CACHE_TTL_SECONDS
    target_attempts = max(1, target_attempts)

    headers: Optional[Dict[str, str]] = _build_headers()
    if headers is None:
        return None

    key: str = _cache_key(workflow_id, parameters, cache_scope)
    if target_ttl > 0:
        hit, cached_data = _cache_get(key)
        if hit:
            logger.info(f"工作流缓存命中(scope={cache_scope}, workflow={workflow_id})")
            return cached_data

    base_url: str = os.environ.get("COZE_API_BASE_URL", "https://api.coze.cn").rstrip("/")
    payload_body: Dict[str, Any] = {"workflow_id": workflow_id, "parameters": parameters}

    for attempt in range(1, target_attempts + 1):
        started_at: float = time.time()
        data: Optional[Any] = None
        try:
            response = requests.post(
                f"{base_url}/v1/workflow/run",
                headers=headers,
                json=payload_body,
                timeout=target_timeout,
            )
            response.raise_for_status()
            payload: Any = response.json()
        except Exception as e:  # noqa: BLE001
            elapsed_ms: int = int((time.time() - started_at) * 1000)
            logger.warning(
                f"工作流调用异常(scope={cache_scope}, workflow={workflow_id}, "
                f"第 {attempt}/{target_attempts} 次, 耗时 {elapsed_ms}ms): {e}"
            )
        else:
            code: Any = payload.get("code") if isinstance(payload, dict) else None
            if code != 0:
                message: Any = payload.get("msg") if isinstance(payload, dict) else payload
                logger.warning(
                    f"工作流返回错误(scope={cache_scope}, workflow={workflow_id}, "
                    f"第 {attempt}/{target_attempts} 次, code={code}): {message}"
                )
            else:
                raw_data: Any = payload.get("data", {}) or {}
                if isinstance(raw_data, str):
                    try:
                        raw_data = json.loads(raw_data)
                    except Exception:  # noqa: BLE001
                        # 非 JSON 字符串原样返回，交由调用方处理
                        pass
                data = raw_data

        if data is not None:
            _cache_put(key, data, target_ttl)
            logger.info(
                f"工作流调用成功(scope={cache_scope}, workflow={workflow_id}, "
                f"尝试 {attempt} 次, 耗时 {int((time.time() - started_at) * 1000)}ms)"
            )
            return data

        if attempt < target_attempts:
            time.sleep(WORKFLOW_RETRY_BACKOFF_SECONDS * attempt)

    logger.warning(
        f"工作流调用最终失败(scope={cache_scope}, workflow={workflow_id}, 已尝试 {target_attempts} 次)"
    )
    return None
