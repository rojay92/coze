"""Coze 工作流注册表：统一管理工作流名称、workflow_id 与 LIMS 环境选择。

platform 上的工作流已统一改名为 `*_v1`（workflow_id 未变），本模块作为唯一出口，
禁止在业务代码中出现裸 workflow_id 字面量。

LIMS_ENV 配置优先级（高 -> 低）：
1. 工作流入参 `limsEnv`（请求级，经 `resolve_lims_env(env_override=...)` 传入，单次调用生效）
2. 环境变量 `LIMS_ENV`（部署环境变量）
3. `assets/runtime_env.json` 中的 `LIMS_ENV`（仓库内小文件，本地/临时切换用）
4. 默认值 `prod`

LIMS_ENV 取值语义：
- `test` / `TEST`（任意大小写）           -> test 环境（lims_http_request_test_v1）
- `prod` / `PROD` / `production`（任意大小写）、空串、未配置 -> prod 环境（lims_http_request_prod_v1）
- 其它未知值                              -> 回退 prod 并打 ERROR 日志（提示可能拼写错误）

workflow_id 覆盖优先级（高 -> 低）：
1. 调用方显式传入的 workflow_id
2. 当前环境对应的环境变量（如 LIMS_PROD_WORKFLOW_ID / CODING_RULE_WORKFLOW_ID 等）
3. `assets/runtime_env.json` 中的同名键
4. 注册表内置默认 ID
"""

import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量定义
LIMS_ENV_VAR: str = "LIMS_ENV"
ENV_TEST: str = "test"
ENV_PROD: str = "prod"
DEFAULT_LIMS_ENV: str = ENV_PROD

# 运行时配置文件（可选，便于在仓库内切换环境而无需改代码/改部署变量）
# 注意：必须放在 assets/ 下（不能在 config/ 目录内），否则会被大模型配置校验当作 llm_cfg 扫描
RUNTIME_ENV_FILE: str = os.path.join(
    os.environ.get("COZE_WORKSPACE_PATH", ""), "assets", "runtime_env.json"
)

_RUNTIME_CONFIG_CACHE: Optional[Dict[str, Any]] = None
# 缓存对应的文件 mtime；文件被修改后自动失效，避免常驻服务读不到新配置
_RUNTIME_CONFIG_MTIME: Optional[float] = None
_REGISTRY_LOGGED: bool = False
# 最近一次解析到的环境（用于识别「环境切换」并重置注册表摘要日志与结果缓存）
_LAST_RESOLVED_ENV: Optional[str] = None


# ---------------------------------------------------------------- 数据结构
@dataclass(frozen=True)
class WorkflowSpec:
    """单个工作流定义。

    - key: 逻辑键（代码内引用）
    - test_id / prod_id: 两个环境的 workflow_id（单版本工作流二者相同）
    - env_vars: 环境变量覆盖名，按环境区分（test / prod / 单版本共用 shared）
    - multi_env: 是否受 LIMS_ENV 控制
    """

    key: str
    test_name: str
    test_id: str
    prod_name: str
    prod_id: str
    env_vars: Dict[str, str]
    multi_env: bool
    desc: str


@dataclass(frozen=True)
class WorkflowRef:
    """解析后的工作流引用。"""

    key: str
    name: str
    workflow_id: str
    env: str


# ---------------------------------------------------------------- 注册表
_SPECS: Dict[str, WorkflowSpec] = {
    "lims": WorkflowSpec(
        key="lims",
        test_name="lims_http_request_test_v1",
        test_id="7699012669826793512",
        prod_name="lims_http_request_prod_v1",
        prod_id="7696062975732793398",
        env_vars={"test": "LIMS_TEST_WORKFLOW_ID", "prod": "LIMS_PROD_WORKFLOW_ID"},
        multi_env=True,
        desc="LIMS 取数（type=1 仪器 / 2 标准 / 3 封面 / 5 委托单 / 6 印章）",
    ),
    "lyname_mapping": WorkflowSpec(
        key="lyname_mapping",
        test_name="lyName_mapping_v1",
        test_id="7699753218885156899",
        prod_name="lyName_mapping_v1",
        prod_id="7699753218885156899",
        env_vars={"shared": "QUALIF_LYNAME_MAPPING_WORKFLOW_ID"},
        multi_env=False,
        desc="资质领域映射检索（印章通用章 -> lyName -> 领域）",
    ),
    "qualification": WorkflowSpec(
        key="qualification",
        test_name="qualification_search_v1",
        test_id="7698428027038056498",
        prod_name="qualification_search_v1",
        prod_id="7698428027038056498",
        env_vars={"shared": "QUALIF_SCOPE_WORKFLOW_ID"},
        multi_env=False,
        desc="资质范围数据库检索",
    ),
    "number_rules": WorkflowSpec(
        key="number_rules",
        test_name="number_rules_search_v1",
        test_id="7696039798683680819",
        prod_name="number_rules_search_v1",
        prod_id="7696039798683680819",
        env_vars={"shared": "CODING_RULE_WORKFLOW_ID"},
        multi_env=False,
        desc="编码规则知识库检索（入参 lyName，出参 output）",
    ),
}


# ---------------------------------------------------------------- 配置读取
def _runtime_config_mtime() -> Optional[float]:
    """返回 assets/runtime_env.json 的修改时间（文件不存在或不可访问时返回 None）。"""
    try:
        if RUNTIME_ENV_FILE and os.path.exists(RUNTIME_ENV_FILE):
            return os.path.getmtime(RUNTIME_ENV_FILE)
    except OSError as e:
        logger.warning(f"读取 runtime_env 文件时间戳失败({RUNTIME_ENV_FILE}): {e}")
    return None


def reset_runtime_config_cache() -> None:
    """清空 assets/runtime_env.json 的内存缓存，使下一次读取强制重新加载。"""
    global _RUNTIME_CONFIG_CACHE, _RUNTIME_CONFIG_MTIME
    _RUNTIME_CONFIG_CACHE = None
    _RUNTIME_CONFIG_MTIME = None


def _load_runtime_config() -> Dict[str, Any]:
    """读取 assets/runtime_env.json（不存在或非法时返回空字典，不影响主流程）。

    以文件 mtime 作为缓存键：文件被修改后自动重新加载，无需重启常驻服务。
    """
    global _RUNTIME_CONFIG_CACHE, _RUNTIME_CONFIG_MTIME
    current_mtime: Optional[float] = _runtime_config_mtime()
    if _RUNTIME_CONFIG_CACHE is not None and current_mtime == _RUNTIME_CONFIG_MTIME:
        return _RUNTIME_CONFIG_CACHE

    result: Dict[str, Any] = {}
    try:
        if RUNTIME_ENV_FILE and os.path.exists(RUNTIME_ENV_FILE):
            with open(RUNTIME_ENV_FILE, "r", encoding="utf-8") as fp:
                loaded: Any = json.load(fp)
            if isinstance(loaded, dict):
                result = {str(k): v for k, v in loaded.items()}
            else:
                logger.warning(f"runtime_env 配置格式非法（需为 JSON 对象）: {RUNTIME_ENV_FILE}")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"读取 runtime_env 配置失败({RUNTIME_ENV_FILE}): {e}")
    _RUNTIME_CONFIG_CACHE = result
    _RUNTIME_CONFIG_MTIME = current_mtime
    return result


def _config_value(key: str) -> str:
    """按「环境变量 > assets/runtime_env.json」顺序读取字符串配置，缺失返回空串。"""
    value: str = str(os.environ.get(key, "") or "").strip()
    if value:
        return value
    raw: Any = _load_runtime_config().get(key)
    if raw is None:
        return ""
    return str(raw).strip()


# ---------------------------------------------------------------- 环境解析
def normalize_lims_env(raw: Any) -> str:
    """把原始 LIMS_ENV 文本归一化为 ENV_TEST / ENV_PROD。

    空值 -> prod（DEFAULT_LIMS_ENV）；test 类取值 -> test；prod/production -> prod；
    其它未知值 -> prod 并打 ERROR（提示可能拼写错误）。
    """
    normalized: str = str(raw or "").strip().lower()
    if not normalized:
        return DEFAULT_LIMS_ENV
    if normalized == ENV_TEST:
        return ENV_TEST
    if normalized in (ENV_PROD, "production"):
        return ENV_PROD

    logger.error(
        "LIMS_ENV 取值无法识别(%r)，已回退 prod（lims_http_request_prod_v1）；"
        "可选值: test / prod / production，留空按 prod 处理",
        raw,
    )
    return ENV_PROD


def _mark_resolved_env(env: str) -> None:
    """记录最近解析到的环境；环境发生变化时重置「注册表摘要只打一次」标记。

    场景：同一进程先跑 prod 请求再跑 test 请求时，保证新环境会重新打印一次注册表摘要，
    避免日志一直停留在首次解析的环境上而误导排障。
    """
    global _LAST_RESOLVED_ENV, _REGISTRY_LOGGED
    if _LAST_RESOLVED_ENV == env:
        return
    _LAST_RESOLVED_ENV = env
    _REGISTRY_LOGGED = False


def get_last_resolved_env() -> Optional[str]:
    """返回最近一次解析到的环境（尚未解析过时返回 None），用于切换检测。"""
    return _LAST_RESOLVED_ENV


def resolve_lims_env(env_override: Optional[str] = None) -> str:
    """解析当前 LIMS 环境：返回 ENV_TEST 或 ENV_PROD。

    优先级（高 -> 低）：
    1. `env_override`：工作流入参 `limsEnv`（请求级，仅本次调用生效）
    2. 环境变量 `LIMS_ENV`
    3. `assets/runtime_env.json` 中的 `LIMS_ENV`
    4. 默认值 `prod`

    入参为空（None / 空串 / 纯空格）时完全回退到原有链路，行为与改造前一致。
    """
    override_text: str = str(env_override or "").strip()
    raw: str = override_text if override_text else _config_value(LIMS_ENV_VAR)
    env: str = normalize_lims_env(raw)
    _mark_resolved_env(env)
    return env


# ---------------------------------------------------------------- 解析入口
def resolve(
    key: str,
    workflow_id: Optional[str] = None,
    env_override: Optional[str] = None,
) -> WorkflowRef:
    """解析指定逻辑工作流在当前环境下的名称与 workflow_id。

    :param key: 注册表逻辑键（lims / lynamemapping / qualification / number_rules）
    :param workflow_id: 显式覆盖（优先级最高，用于灰度或测试注入）
    :param env_override: 环境覆盖（工作流入参 limsEnv，优先级高于环境变量 LIMS_ENV）
    """
    spec: Optional[WorkflowSpec] = _SPECS.get(key)
    if spec is None:
        raise KeyError(f"未注册的工作流逻辑键: {key}，可选: {sorted(_SPECS)}")

    env: str = resolve_lims_env(env_override=env_override)
    use_env: str = env if spec.multi_env else ENV_PROD
    name: str = spec.test_name if use_env == ENV_TEST else spec.prod_name
    default_id: str = spec.test_id if use_env == ENV_TEST else spec.prod_id

    env_var_name: str = spec.env_vars.get(use_env, "") if spec.multi_env else spec.env_vars.get("shared", "")
    overridden_id: str = _config_value(env_var_name) if env_var_name else ""
    final_id: str = (workflow_id or overridden_id or default_id).strip()

    if not final_id:
        raise ValueError(f"工作流 {key} 未解析到有效 workflow_id（env_var={env_var_name}）")

    return WorkflowRef(key=spec.key, name=name, workflow_id=final_id, env=use_env)


def resolve_id(key: str, workflow_id: Optional[str] = None, env_override: Optional[str] = None) -> str:
    """仅取 workflow_id 的便捷方法。"""
    return resolve(key, workflow_id=workflow_id, env_override=env_override).workflow_id


def describe_registry() -> str:
    """返回注册表摘要（用于启动日志/排查）。"""
    env: str = resolve_lims_env()
    parts: list[str] = [f"LIMS_ENV={env}"]
    for key in ("lims", "lyname_mapping", "qualification", "number_rules"):
        try:
            ref: WorkflowRef = resolve(key)
            parts.append(f"{key}={ref.name}({ref.workflow_id})")
        except Exception as e:  # noqa: BLE001
            parts.append(f"{key}=<解析失败:{e}>")
    return " | ".join(parts)


def log_registry_once() -> None:
    """进程内仅打印一次注册表摘要，避免每个节点重复刷日志。"""
    global _REGISTRY_LOGGED
    if _REGISTRY_LOGGED:
        return
    _REGISTRY_LOGGED = True
    logger.info("Coze 工作流注册表: %s", describe_registry())


def reset_cache_for_tests() -> None:
    """清空运行时配置缓存与日志标记（仅供单测使用）。"""
    global _RUNTIME_CONFIG_CACHE, _RUNTIME_CONFIG_MTIME, _REGISTRY_LOGGED, _LAST_RESOLVED_ENV
    _RUNTIME_CONFIG_CACHE = None
    _RUNTIME_CONFIG_MTIME = None
    _REGISTRY_LOGGED = False
    _LAST_RESOLVED_ENV = None
