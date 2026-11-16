"""LIMS 系统数据获取辅助：封装 LIMS 取数工作流调用，获取仪器/标准/封面/委托单/报告印章等参考数据

工作流选择由 graphs.nodes._coze_workflows 注册表统一决定（禁止硬编码 workflow_id）：
- LIMS_ENV=test        -> lims_http_request_test_v1
- LIMS_ENV=prod（默认） -> lims_http_request_prod_v1
"""
import os
import json
import logging
from typing import Any, Dict, List, Optional

from graphs.nodes._coze_workflows import (
    WorkflowRef,
    log_registry_once,
    resolve,
)
from graphs.nodes._workflow_runner import (
    WORKFLOW_CACHE_TTL_SECONDS,
    WORKFLOW_MAX_ATTEMPTS,
    WORKFLOW_TIMEOUT_SECONDS,
    clear_workflow_cache,
    run_coze_workflow,
)

logger = logging.getLogger(__name__)

# LIMS 取数统一出口：workflow_id 由 _coze_workflows 注册表按 LIMS_ENV 解析
#   LIMS_ENV=test        -> lims_http_request_test_v1
#   LIMS_ENV=prod（默认） -> lims_http_request_prod_v1
# 各环境 workflow_id 可用环境变量 LIMS_TEST_WORKFLOW_ID / LIMS_PROD_WORKFLOW_ID 覆盖
LIMS_WORKFLOW_KEY: str = "lims"

# LIMS 工作流（test/prod，实测均支持）type 映射：
#   1=仪器审核  2=标准判定  3=标准封面内容审核  4=编号系统一致性审核  5=委托单获取  6=报告印章获取
# 注意：仪器必须用 "1"；用其它值（如旧的 "6"）工作流会直接结束并返回空。
LIMS_TYPE_INSTRUMENT: str = "1"
LIMS_TYPE_STANDARD: str = "2"
LIMS_TYPE_COVER: str = "3"
LIMS_TYPE_ENTRUST: str = "5"

# type=6=报告印章获取（测试/生产工作流均支持，实测 test 亦可用）
LIMS_TYPE_REPORT_SEAL: str = "6"

# LIMS 工作流出参字段（均为 JSON 字符串）：仪器数据在 dev、标准在 std、封面在 cover
LIMS_FIELD_INSTRUMENT: str = "dev"
LIMS_FIELD_STANDARD: str = "std"
LIMS_FIELD_COVER: str = "cover"
# 委托单出参字段（LIMS 系统接口 type=5）：返回 entrustInfo（JSON 字符串，内含 code/data/msg）
LIMS_FIELD_ENTRUST: str = "entrustInfo"

# 报告印章出参字段候选（生产版工作流出参名未固定，按优先级兼容）
LIMS_FIELD_REPORT_SEAL_LIST: List[str] = ["seal", "reportSeal", "stamp", "data"]

# ---- 调用策略：重试/超时/缓存统一交给 _workflow_runner，可用环境变量覆盖 ----
LIMS_TIMEOUT_SECONDS: int = max(5, int(os.environ.get("LIMS_TIMEOUT_SECONDS", str(WORKFLOW_TIMEOUT_SECONDS))))
LIMS_MAX_ATTEMPTS: int = max(1, int(os.environ.get("LIMS_MAX_ATTEMPTS", str(WORKFLOW_MAX_ATTEMPTS))))
LIMS_CACHE_TTL_SECONDS: int = max(0, int(os.environ.get("LIMS_CACHE_TTL_SECONDS", str(WORKFLOW_CACHE_TTL_SECONDS))))


def clear_lims_cache() -> None:
    """清空工作流结果缓存（需要强制刷新或切换环境时调用）"""
    clear_workflow_cache()


# 最近一次实际调用使用的 LIMS 环境（用于识别环境切换并清空结果缓存）
_LAST_CALL_ENV: Optional[str] = None


def _sync_cache_on_env_change(env: str) -> None:
    """环境发生切换时清空工作流结果缓存。

    正常情况下缓存 key 已包含 workflow_id（`_workflow_runner._cache_key`），
    test/prod 天然隔离，无需清理；此处仅作防御：若两个环境被环境变量覆盖成同一个
    workflow_id，仍能避免读到上一次环境的陈旧结果。
    """
    global _LAST_CALL_ENV
    if _LAST_CALL_ENV is None:
        _LAST_CALL_ENV = env
        return
    if _LAST_CALL_ENV == env:
        return
    logger.info("LIMS 环境切换 %s -> %s，已清空工作流结果缓存", _LAST_CALL_ENV, env)
    _LAST_CALL_ENV = env
    clear_workflow_cache()


def _call_lims_workflow(
    type_: str,
    input_data: str,
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """调用 LIMS 取数工作流并解析返回的 data 字段

    环境选择优先级（高 -> 低）：
    1. `lims_env`：工作流入参 limsEnv（请求级，随本次调用生效）
    2. 环境变量 `LIMS_ENV`
    3. `assets/runtime_env.json` 中的 `LIMS_ENV`
    4. 默认 `prod`
    - 生效 test -> lims_http_request_test_v1
    - 生效 prod -> lims_http_request_prod_v1
    workflow_id 非空时按显式指定调用（仅用于灰度/测试注入）。
    失败重试、超时、成功结果缓存统一由 _workflow_runner.run_coze_workflow 负责，
    本函数只做「type/input 参数封装 + 返回结构校验」。
    """
    ref: WorkflowRef = resolve(LIMS_WORKFLOW_KEY, workflow_id=workflow_id, env_override=lims_env)
    _sync_cache_on_env_change(ref.env)
    log_registry_once()
    logger.info(
        "LIMS 取数调用: env=%s workflow=%s(%s) type=%s",
        ref.env,
        ref.name,
        ref.workflow_id,
        type_,
    )
    data: Optional[Any] = run_coze_workflow(
        ref.workflow_id,
        {"type": type_, "input": input_data},
        timeout=LIMS_TIMEOUT_SECONDS,
        attempts=LIMS_MAX_ATTEMPTS,
        cache_ttl=LIMS_CACHE_TTL_SECONDS,
        cache_scope="lims",
    )
    if data is None:
        return None
    if isinstance(data, dict):
        return data
    logger.warning(f"LIMS 返回结构非字典(type={type_})，按无数据处理")
    return None


def _parse_dict_field(data: Optional[Dict[str, Any]], key: str) -> Dict[str, Any]:
    """从 LIMS 返回的 data 中解析字典字段，兼容字符串 JSON 与嵌套结构"""
    if not data:
        return {}
    raw = data.get(key)
    if raw is None:
        inner = data.get("data")
        if isinstance(inner, dict):
            raw = inner.get(key)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {}
    if isinstance(raw, dict):
        return raw
    return {}


def _build_lims_input(data_type: str, report_no: Optional[str] = None) -> str:
    """构造 LIMS 工作流 input 参数：报告编号 + 数据类型"""
    payload: Dict[str, Any] = {"dataType": data_type}
    if report_no:
        payload["reportNo"] = report_no
    return json.dumps(payload, ensure_ascii=False)


def _parse_lims_field_list(data: Optional[Dict[str, Any]], field: str) -> List[Any]:
    """从 LIMS 返回的 data 中解析指定出参字段（cover/dev/std，均为 JSON 字符串），
    反序列化后提取其中的 data 列表；兼容直接为列表的情况"""
    if not data:
        return []
    raw = data.get(field)
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            logger.warning(f"LIMS 出参字段 {field} 非合法 JSON，已忽略")
            return []
    if isinstance(raw, dict):
        inner = raw.get("data")
        if isinstance(inner, list):
            return inner
        return []
    if isinstance(raw, list):
        return raw
    return []


def _build_instrument_input(check_date: str, equipment_codes: List[str]) -> str:
    """构造仪器获取的 LIMS input 参数：{checkDate, equipmentCodes}（不含 dataType）"""
    payload: Dict[str, Any] = {
        "checkDate": check_date,
        "equipmentCodes": equipment_codes,
    }
    return json.dumps(payload, ensure_ascii=False)


def _build_standard_input(check_date: str, standard_codes: List[str]) -> str:
    """构造标准获取的 LIMS input 参数：{checkDate, standardCodes}（不含 dataType）"""
    payload: Dict[str, Any] = {
        "checkDate": check_date,
        "standardCodes": standard_codes,
    }
    return json.dumps(payload, ensure_ascii=False)


def fetch_instruments(
    check_date: str,
    equipment_codes: List[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> List[Any]:
    """按检测日期与仪器编号列表获取仪器列表（type=1，出参取 dev 字段内的 data 列表）"""
    input_data = _build_instrument_input(check_date, equipment_codes)
    logger.info(f"LIMS 仪器获取请求参数: {input_data}")
    data = _call_lims_workflow(LIMS_TYPE_INSTRUMENT, input_data, workflow_id=workflow_id, lims_env=lims_env)
    instruments = _parse_lims_field_list(data, LIMS_FIELD_INSTRUMENT)
    logger.info(f"LIMS 仪器获取返回 {len(instruments)} 条")
    return instruments


def fetch_instruments_detail(
    check_date: str,
    equipment_codes: List[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取仪器台账并返回取数状态

    返回 {"status": ok|empty|error, "message": str, "data": list}：
    - ok：取到仪器台账记录；
    - empty：查询条件为空或接口正常但无仪器数据；
    - error：接口调用失败（网络异常/错误码）。
    """
    if not str(check_date or "").strip() and not equipment_codes:
        return {"status": "empty", "message": "缺少检测日期与仪器编号，未向 LIMS 查询仪器台账", "data": []}

    input_data = _build_instrument_input(check_date, equipment_codes)
    logger.info(f"LIMS 仪器获取请求参数: {input_data}")
    raw = _call_lims_workflow(LIMS_TYPE_INSTRUMENT, input_data, workflow_id=workflow_id, lims_env=lims_env)
    if raw is None:
        logger.warning("LIMS 仪器台账接口调用失败(type=%s)", LIMS_TYPE_INSTRUMENT)
        return {"status": "error", "message": "LIMS 仪器台账接口调用失败（网络异常或返回错误码）", "data": []}

    instruments = _parse_lims_field_list(raw, LIMS_FIELD_INSTRUMENT)
    logger.info(f"LIMS 仪器获取返回 {len(instruments)} 条")
    if not instruments:
        return {"status": "empty", "message": "LIMS 仪器台账未返回仪器数据", "data": []}
    return {"status": "ok", "message": "", "data": instruments}


def fetch_standards(
    check_date: str,
    standard_codes: List[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> List[Any]:
    """按检测日期与标准编号列表获取标准规范列表（type=2，出参取 std 字段内的 data 列表）"""
    input_data = _build_standard_input(check_date, standard_codes)
    logger.info(f"LIMS 标准获取请求参数: {input_data}")
    data = _call_lims_workflow(LIMS_TYPE_STANDARD, input_data, workflow_id=workflow_id, lims_env=lims_env)
    standards = _parse_lims_field_list(data, LIMS_FIELD_STANDARD)
    logger.info(f"LIMS 标准获取返回 {len(standards)} 条")
    return standards


def fetch_standards_detail(
    check_date: str,
    standard_codes: List[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取标准台账并返回取数状态

    返回 {"status": ok|empty|error, "message": str, "data": list}：
    - ok：取到标准台账记录；
    - empty：查询条件为空或接口正常但无标准数据；
    - error：接口调用失败（网络异常/错误码）。
    """
    if not str(check_date or "").strip() and not standard_codes:
        return {"status": "empty", "message": "缺少检测日期与标准编号，未向 LIMS 查询标准台账", "data": []}

    input_data = _build_standard_input(check_date, standard_codes)
    logger.info(f"LIMS 标准获取请求参数: {input_data}")
    raw = _call_lims_workflow(LIMS_TYPE_STANDARD, input_data, workflow_id=workflow_id, lims_env=lims_env)
    if raw is None:
        logger.warning("LIMS 标准台账接口调用失败(type=%s)", LIMS_TYPE_STANDARD)
        return {"status": "error", "message": "LIMS 标准台账接口调用失败（网络异常或返回错误码）", "data": []}

    standards = _parse_lims_field_list(raw, LIMS_FIELD_STANDARD)
    logger.info(f"LIMS 标准获取返回 {len(standards)} 条")
    if not standards:
        return {"status": "empty", "message": "LIMS 标准台账未返回标准数据", "data": []}
    return {"status": "ok", "message": "", "data": standards}


def fetch_entrust_detail(
    report_no: Optional[str] = None,
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取委托单结构化数据并返回取数状态（LIMS 系统接口 type=5，按报告编号查询）

    调用 LIMS 取数工作流（由 LIMS_ENV 决定：lims_http_request_test_v1 / lims_http_request_prod_v1，type=5）。
    请求体固定为 `{"reportCode": 报告编号}`（reportCode 由报告编号 reportNo 映射）。
    出参为 `entrustInfo`（JSON 字符串，形如 `{"code":"00000","data":{...},"msg":"..."}`）。

    返回 {"status": ok|empty|error, "message": str, "data": dict}：
    - ok：取到委托单业务字段；
    - empty：编号缺失或接口正常但无委托单数据；
    - error：接口调用失败或返回非 00000 错误码。
    """
    report_code_text: str = (report_no or "").strip()
    if not report_code_text:
        return {"status": "empty", "message": "缺少报告编号，无法向 LIMS 查询委托单", "data": {}}

    input_data: str = json.dumps({"reportCode": report_code_text}, ensure_ascii=False)
    data = _call_lims_workflow(LIMS_TYPE_ENTRUST, input_data, workflow_id=workflow_id, lims_env=lims_env)
    if data is None:
        logger.warning("LIMS 委托单接口调用失败(type=%s, reportCode=%s)", LIMS_TYPE_ENTRUST, report_code_text)
        return {"status": "error", "message": "LIMS 委托单接口调用失败（网络异常或返回错误码）", "data": {}}

    payload: Dict[str, Any] = _parse_dict_field(data, LIMS_FIELD_ENTRUST)
    if not payload:
        payload = _parse_dict_field(data, "entrust")
    if not payload:
        return {"status": "empty", "message": "LIMS 委托单接口未返回 entrustInfo 字段", "data": {}}

    rpc_code: str = str(payload.get("code", "") or "").strip()
    rpc_msg: str = str(payload.get("msg", "") or "").strip()
    if rpc_code and rpc_code != "00000":
        logger.warning("LIMS 委托单接口返回异常: code=%s, msg=%s", rpc_code, rpc_msg)
        return {
            "status": "error",
            "message": f"LIMS 委托单接口返回异常: code={rpc_code}, msg={rpc_msg}",
            "data": {},
        }

    inner: Any = payload.get("data")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except Exception:
            inner = None
    if isinstance(inner, dict):
        if not inner:
            return {"status": "empty", "message": "LIMS 委托单接口返回空数据", "data": {}}
        return {"status": "ok", "message": "", "data": inner}
    if isinstance(inner, list) and inner and isinstance(inner[0], dict):
        first_item = inner[0]
        if isinstance(first_item, dict) and first_item:
            return {"status": "ok", "message": "", "data": first_item}
        return {"status": "empty", "message": "LIMS 委托单接口返回空数据", "data": {}}

    noise_keys: List[str] = ["requestId", "code", "msg", "errno", "data", "success"]
    fallback: Dict[str, Any] = {k: v for k, v in payload.items() if k not in noise_keys}
    if not fallback:
        return {"status": "empty", "message": "LIMS 委托单接口未返回业务字段", "data": {}}
    return {"status": "ok", "message": "", "data": fallback}


def fetch_entrust(
    report_no: Optional[str] = None,
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取委托单结构化数据（兼容接口，仅返回业务数据，不返回状态）；接口异常/无数据时返回 {}"""
    detail: Dict[str, Any] = fetch_entrust_detail(report_no, workflow_id, lims_env)
    data: Any = detail.get("data")
    return data if isinstance(data, dict) else {}


# 封面响应外层噪声字段（不属于封面业务数据）
_COVER_NOISE_KEYS: tuple = ("code", "msg", "errno", "requestId", "success", "data")


def _cover_business_error(cover_obj: Dict[str, Any]) -> str:
    """校验 LIMS 封面响应业务码：成功返回空串，失败返回错误描述

    LIMS 返回形如 {"code": "00000", "data": {...}, "errno": 0, "msg": "success", "requestId": "..."}，
    仅 code=00000 且 errno=0 视为成功；缺失该两字段时按旧返回（裸字段对象）兼容处理。
    """
    rpc_code: str = str(cover_obj.get("code") or "").strip()
    rpc_msg: str = str(cover_obj.get("msg") or "").strip()
    errno_raw: Any = cover_obj.get("errno")
    errno_ok: bool = True
    if errno_raw is not None:
        try:
            errno_ok = int(errno_raw) == 0
        except (TypeError, ValueError):
            errno_ok = str(errno_raw).strip() in ("", "0")
    if rpc_code and rpc_code != "00000":
        return f"code={rpc_code}, msg={rpc_msg or '未返回错误信息'}"
    if not errno_ok:
        return f"errno={errno_raw}, msg={rpc_msg or '未返回错误信息'}"
    return ""


def _cover_fields(cover_obj: Dict[str, Any]) -> Dict[str, Any]:
    """从封面响应中取出 data 对象；无 data 时按裸字段对象兼容（剔除 code/msg 等噪声）"""
    if "data" in cover_obj:
        inner: Any = cover_obj.get("data")
        fields_raw: Dict[str, Any] = inner if isinstance(inner, dict) else {}
    else:
        fields_raw = {k: v for k, v in cover_obj.items() if k not in _COVER_NOISE_KEYS}
    fields: Dict[str, Any] = {}
    for key, value in fields_raw.items():
        if value is None:
            continue
        if str(value).strip() == "":
            continue
        fields[str(key)] = value
    return fields


def fetch_cover(
    report_code: Optional[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取 LIMS 封面数据（type=3，出参取 cover 字段）

    入参 `report_code` 为 LIMS 侧的报告编号（请求体键名固定为 `reportCode`，由调用节点从 reportNo 映射而来）。

    返回 {"status": ok|empty|error, "message": str, "data": dict, "fieldCount": int, "requestId": str}
    data 直接为 LIMS 响应中的 data 对象（扁平字段：archivesName/engNameNew/entrustUnit/issueDate/reportCode/sampleName）；
    封面取数成功且返回了其它封面字段、但 data.reportCode 为空时，用查询入参 reportCode 回填；
    status=empty 表示编号缺失或接口正常但无封面数据；status=error 表示接口异常或业务码非 00000。
    """
    empty_result: Dict[str, Any] = {
        "status": "empty",
        "message": "",
        "data": {},
        "fieldCount": 0,
        "requestId": "",
    }
    report_code_text: str = (report_code or "").strip()
    if not report_code_text:
        return {**empty_result, "message": "缺少报告编号，无法向 LIMS 查询封面"}

    input_data: str = json.dumps({"reportCode": report_code_text}, ensure_ascii=False)
    data = _call_lims_workflow(LIMS_TYPE_COVER, input_data, workflow_id=workflow_id, lims_env=lims_env)
    if data is None:
        return {
            **empty_result,
            "status": "error",
            "message": "LIMS 封面接口调用失败（网络异常或返回错误码）",
        }

    raw_cover: Any = data.get(LIMS_FIELD_COVER)
    cover_obj: Any = raw_cover
    if isinstance(raw_cover, str):
        try:
            cover_obj = json.loads(raw_cover)
        except (TypeError, ValueError):
            cover_obj = raw_cover
    if not isinstance(cover_obj, dict):
        return {**empty_result, "message": f"LIMS 未返回封面数据（报告编号：{report_code_text}）"}

    business_error: str = _cover_business_error(cover_obj)
    if business_error:
        return {
            **empty_result,
            "status": "error",
            "message": f"LIMS 封面接口返回业务错误（{business_error}）",
            "requestId": str(cover_obj.get("requestId") or ""),
        }

    fields: Dict[str, Any] = _cover_fields(cover_obj)
    request_id: str = str(cover_obj.get("requestId") or "")
    if not fields:
        return {
            **empty_result,
            "message": f"LIMS 未返回封面数据（报告编号：{report_code_text}）",
            "requestId": request_id,
        }

    # 封面取数成功且返回了其它封面字段、但报告编号为空：用本次查询入参 reportCode 回填
    # （LIMS 部分记录 reportCode 列为空，但仍能按该编号命中记录）
    reported_code: str = str(fields.get("reportCode") or "").strip()
    if not reported_code:
        fields["reportCode"] = report_code_text

    return {
        "status": "ok",
        "message": f"LIMS 封面获取成功（报告编号：{report_code_text}）",
        "data": fields,
        "fieldCount": len(fields),
        "requestId": request_id,
    }


def _pick_raw_field(raw: Any, candidate_keys: List[str]) -> Any:
    """从工作流出参中按候选键顺序取第一个非空字段；无命中时返回 None"""
    if not isinstance(raw, dict):
        return None
    for key in candidate_keys:
        value: Any = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, dict)) and not value:
            continue
        return value
    return None


def _to_plain(value: Any) -> Any:
    """把出参中的 JSON 字符串递归反序列化为 Python 结构，失败则原样返回"""
    parsed: Any = value
    if isinstance(parsed, str):
        text: str = parsed.strip()
        if not text or text[0] not in "[{":
            return parsed
        try:
            parsed = json.loads(text)
        except Exception:  # noqa: BLE001
            return value
    if isinstance(parsed, dict):
        inner: Any = parsed.get("data")
        if isinstance(inner, (dict, list)):
            return inner
        return parsed
    return parsed


def _seal_obj_to_texts(seal_obj: Any) -> List[str]:
    """将 LIMS 印章对象归一化为印章文本列表（List[str]，保持原顺序、去空去重）。

    典型出参形如 ["CNAS检验", "湘SJC材乙2019-002", "CMA"]。
    兼容三种形态：字符串列表、字典列表（取常见文本键/值）、单个字符串。
    """
    texts: List[str] = []

    def push(value: Any) -> None:
        if isinstance(value, str):
            s: str = value.strip()
            if s:
                texts.append(s)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            texts.append(str(value))

    if isinstance(seal_obj, list):
        text_keys: tuple = ("text", "sealText", "name", "sealName", "value", "content", "label", "title")
        for item in seal_obj:
            if isinstance(item, dict):
                picked: Any = None
                for key in text_keys:
                    cand: Any = item.get(key)
                    if isinstance(cand, str) and cand.strip():
                        picked = cand
                        break
                if picked is not None:
                    push(picked)
                else:
                    for v in item.values():
                        push(v)
            elif isinstance(item, list):
                for sub in item:
                    push(sub)
            else:
                push(item)
    elif isinstance(seal_obj, dict):
        for v in seal_obj.values():
            if isinstance(v, list):
                for it in v:
                    push(it)
            elif not isinstance(v, dict):
                push(v)
    else:
        push(seal_obj)

    seen: set = set()
    deduped: List[str] = []
    for s in texts:
        if s not in seen:
            seen.add(s)
            deduped.append(s)
    return deduped


def fetch_report_seal(
    report_no: Optional[str],
    workflow_id: Optional[str] = None,
    lims_env: Optional[str] = None,
) -> Dict[str, Any]:
    """获取报告印章信息（LIMS 取数工作流，由 limsEnv 入参 / LIMS_ENV 决定 test/prod，type=6）

    入参为报告编号，请求体键名为 `reportCode`（由报告编号 reportNo 映射而来）。
    返回 {"status": ok|empty|error, "message": str, "fields": dict|list, "text": str,
          "fieldCount": int, "raw": Any}
    status=empty 表示编号缺失或 LIMS 未返回印章数据；status=error 表示接口异常。
    """
    report_no_text: str = str(report_no or "").strip()
    if not report_no_text:
        return {
            "status": "empty",
            "message": "缺少报告编号，无法向 LIMS 查询报告印章",
            "fields": {},
            "text": "",
            "fieldCount": 0,
            "sealTexts": [],
            "raw": None,
        }

    # reportNo → reportCode 映射：LIMS 生产接口以 reportCode 作为报告编号入参
    input_data: str = json.dumps({"reportCode": report_no_text}, ensure_ascii=False)
    logger.info(f"LIMS 报告印章获取请求参数: {input_data}")
    data = _call_lims_workflow(LIMS_TYPE_REPORT_SEAL, input_data, workflow_id=workflow_id, lims_env=lims_env)
    if data is None:
        return {
            "status": "error",
            "message": "LIMS 报告印章接口调用失败（网络异常或返回错误码）",
            "fields": {},
            "text": "",
            "fieldCount": 0,
            "sealTexts": [],
            "raw": None,
        }

    raw_value: Any = _pick_raw_field(data, LIMS_FIELD_REPORT_SEAL_LIST)
    seal_obj: Any = _to_plain(raw_value)
    seal_texts: List[str] = _seal_obj_to_texts(seal_obj)

    fields: Dict[str, Any] = {}
    text: str = ""
    field_count: int = 0

    if isinstance(seal_obj, dict):
        for key, value in seal_obj.items():
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            fields[str(key)] = value
        text = json.dumps(seal_obj, ensure_ascii=False)
        field_count = len(fields)
    elif isinstance(seal_obj, list):
        records: List[Any] = [item for item in seal_obj if item not in (None, "", {}, [])]
        if records:
            fields = {"records": records, "count": len(records)}
            text = json.dumps(records, ensure_ascii=False)
            field_count = len(records)
    elif isinstance(seal_obj, str) and seal_obj.strip():
        fields = {"sealText": seal_obj.strip()}
        text = seal_obj.strip()
        field_count = 1

    if field_count == 0:
        return {
            "status": "empty",
            "message": f"LIMS 未返回报告印章数据（报告编号：{report_no_text}）",
            "fields": {},
            "text": "",
            "fieldCount": 0,
            "sealTexts": [],
            "raw": data,
        }

    return {
        "status": "ok",
        "message": f"LIMS 报告印章获取成功（报告编号：{report_no_text}）",
        "fields": fields,
        "text": text,
        "fieldCount": field_count,
        "sealTexts": seal_texts,
        "raw": data,
    }


