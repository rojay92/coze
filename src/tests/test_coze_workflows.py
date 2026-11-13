"""Coze 工作流注册表测试：LIMS_ENV 解析语义、workflow_id 覆盖优先级、共用版本约束与调用一致性"""
import os
from typing import Any, Dict, List, Optional

import pytest

from graphs.nodes import _coze_workflows as cw

LIMS_TEST_ID = "7699012669826793512"
LIMS_PROD_ID = "7696062975732793398"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch):
    """每个用例前后清空相关环境变量与注册表缓存，避免用例互相污染"""
    for name in (
        "LIMS_ENV",
        "LIMS_TEST_WORKFLOW_ID",
        "LIMS_PROD_WORKFLOW_ID",
        "QUALIF_LYNAME_MAPPING_WORKFLOW_ID",
        "QUALIF_SCOPE_WORKFLOW_ID",
        "CODING_RULE_WORKFLOW_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cw, "RUNTIME_ENV_FILE", "/tmp/_not_exists_runtime_env.json")
    cw.reset_cache_for_tests()
    yield
    cw.reset_cache_for_tests()


def test_env_unset_defaults_to_prod():
    """未配置 LIMS_ENV 时默认走生产工作流"""
    assert cw.resolve_lims_env() == cw.ENV_PROD
    ref = cw.resolve("lims")
    assert ref.env == cw.ENV_PROD
    assert ref.name == "lims_http_request_prod_v1"
    assert ref.workflow_id == LIMS_PROD_ID


@pytest.mark.parametrize("raw", ["prod", "PROD", "Prod", "production", "PRODUCTION", "  "])
def test_env_prod_variants(monkeypatch: pytest.MonkeyPatch, raw: str):
    """prod / PROD / production（任意大小写）与空串均解析为生产环境"""
    monkeypatch.setenv("LIMS_ENV", raw)
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env() == cw.ENV_PROD
    assert cw.resolve("lims").name == "lims_http_request_prod_v1"
    assert cw.resolve("lims").workflow_id == LIMS_PROD_ID


@pytest.mark.parametrize("raw", ["test", "TEST", "Test"])
def test_env_test_variants(monkeypatch: pytest.MonkeyPatch, raw: str):
    """test / TEST（任意大小写）解析为测试环境"""
    monkeypatch.setenv("LIMS_ENV", raw)
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env() == cw.ENV_TEST
    assert cw.resolve("lims").name == "lims_http_request_test_v1"
    assert cw.resolve("lims").workflow_id == LIMS_TEST_ID


def test_unknown_env_falls_back_to_prod(monkeypatch: pytest.MonkeyPatch):
    """未知取值回退 prod，避免拼写错误静默走到测试环境"""
    monkeypatch.setenv("LIMS_ENV", "production_env")
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env() == cw.ENV_PROD


def test_shared_workflows_ignore_lims_env(monkeypatch: pytest.MonkeyPatch):
    """三个共用工作流不受 LIMS_ENV 影响，test/prod 使用同一名称与 ID"""
    monkeypatch.setenv("LIMS_ENV", "test")
    cw.reset_cache_for_tests()
    map_test = cw.resolve("lyname_mapping")
    qual_test = cw.resolve("qualification")
    rule_test = cw.resolve("number_rules")

    monkeypatch.setenv("LIMS_ENV", "prod")
    cw.reset_cache_for_tests()
    map_prod = cw.resolve("lyname_mapping")
    qual_prod = cw.resolve("qualification")
    rule_prod = cw.resolve("number_rules")

    assert map_test.name == map_prod.name == "lyName_mapping_v1"
    assert qual_test.name == qual_prod.name == "qualification_search_v1"
    assert rule_test.name == rule_prod.name == "number_rules_search_v1"
    assert map_test.workflow_id == map_prod.workflow_id
    assert qual_test.workflow_id == qual_prod.workflow_id
    assert rule_test.workflow_id == rule_prod.workflow_id


def test_env_var_overrides_default_id(monkeypatch: pytest.MonkeyPatch):
    """环境变量优先于注册表内置 ID"""
    monkeypatch.setenv("LIMS_ENV", "prod")
    monkeypatch.setenv("LIMS_PROD_WORKFLOW_ID", "1111111111111111111")
    monkeypatch.setenv("CODING_RULE_WORKFLOW_ID", "2222222222222222222")
    cw.reset_cache_for_tests()
    assert cw.resolve("lims").workflow_id == "1111111111111111111"
    assert cw.resolve("number_rules").workflow_id == "2222222222222222222"


def test_explicit_workflow_id_has_highest_priority(monkeypatch: pytest.MonkeyPatch):
    """调用方显式传入的 workflow_id 优先级最高（灰度/测试注入）"""
    monkeypatch.setenv("LIMS_ENV", "prod")
    monkeypatch.setenv("LIMS_PROD_WORKFLOW_ID", "3333333333333333333")
    cw.reset_cache_for_tests()
    assert cw.resolve("lims", workflow_id="4444444444444444444").workflow_id == "4444444444444444444"


def test_runtime_env_file_as_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """assets/runtime_env.json 可作为兜底配置（环境变量仍优先）"""
    cfg = tmp_path / "runtime_env.json"
    cfg.write_text('{"LIMS_ENV": "test", "LIMS_PROD_WORKFLOW_ID": "5555555555555555555"}', encoding="utf-8")
    monkeypatch.setattr(cw, "RUNTIME_ENV_FILE", str(cfg))
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env() == cw.ENV_TEST
    assert cw.resolve("lims").workflow_id == LIMS_TEST_ID

    monkeypatch.setenv("LIMS_ENV", "prod")
    monkeypatch.setenv("LIMS_PROD_WORKFLOW_ID", "6666666666666666666")
    cw.reset_cache_for_tests()
    assert cw.resolve("lims").workflow_id == "6666666666666666666"


def test_registry_covers_all_callers():
    """注册表需覆盖全部工作流调用方（新增调用方时同步注册）"""
    assert set(cw._SPECS) == {"lims", "lyname_mapping", "qualification", "number_rules"}
    with pytest.raises(KeyError):
        cw.resolve("not_exists")


def _install_fake_runner(monkeypatch: pytest.MonkeyPatch, module: Any) -> List[str]:
    """替换 run_coze_workflow，记录实际调用的 workflow_id"""
    calls: List[str] = []

    def fake_run(workflow_id: str, parameters: Dict[str, Any], **kwargs: Any) -> Optional[Any]:
        calls.append(workflow_id)
        return {"dev": "{}", "std": "{}", "cover": "{}", "entrustInfo": "{}", "seal": "[]"}

    monkeypatch.setattr(module, "run_coze_workflow", fake_run)
    return calls


def test_lims_fetches_all_use_prod_workflow(monkeypatch: pytest.MonkeyPatch):
    """默认（prod）环境下 5 类 LIMS 取数（7 个入口）全部调用 lims_http_request_prod_v1"""
    from graphs.nodes import _lims_system_helper as h

    calls = _install_fake_runner(monkeypatch, h)
    h.clear_lims_cache()
    h.fetch_instruments("2024-01-01", ["E1"])
    h.fetch_instruments_detail("2024-01-01", ["E1"])
    h.fetch_standards("2024-01-01", ["S1"])
    h.fetch_standards_detail("2024-01-01", ["S1"])
    h.fetch_cover("R-001")
    h.fetch_entrust_detail("R-001")
    h.fetch_report_seal("R-001")

    assert len(calls) == 7
    assert set(calls) == {LIMS_PROD_ID}


def test_lims_fetches_all_use_test_workflow_when_env_test(monkeypatch: pytest.MonkeyPatch):
    """LIMS_ENV=test 时 5 类 LIMS 取数全部调用 lims_http_request_test_v1"""
    from graphs.nodes import _lims_system_helper as h

    monkeypatch.setenv("LIMS_ENV", "test")
    cw.reset_cache_for_tests()
    calls = _install_fake_runner(monkeypatch, h)
    h.clear_lims_cache()
    h.fetch_instruments("2024-01-01", ["E1"])
    h.fetch_standards("2024-01-01", ["S1"])
    h.fetch_cover("R-001")
    h.fetch_entrust_detail("R-001")
    h.fetch_report_seal("R-001")

    assert len(calls) == 5
    assert set(calls) == {LIMS_TEST_ID}


def test_env_override_beats_env_var(monkeypatch: pytest.MonkeyPatch):
    """入参 limsEnv 优先级高于环境变量 LIMS_ENV（任意大小写）"""
    monkeypatch.setenv("LIMS_ENV", "prod")
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env(env_override="test") == cw.ENV_TEST
    ref = cw.resolve("lims", env_override="TEST")
    assert ref.env == cw.ENV_TEST
    assert ref.name == "lims_http_request_test_v1"
    assert ref.workflow_id == LIMS_TEST_ID


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_env_override_blank_falls_back_to_env_var(monkeypatch: pytest.MonkeyPatch, raw: Optional[str]):
    """入参 limsEnv 为空（None / 空串 / 纯空格）时完全回退环境变量链路，行为与改造前一致"""
    monkeypatch.setenv("LIMS_ENV", "test")
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env(env_override=raw) == cw.ENV_TEST
    assert cw.resolve("lims", env_override=raw).workflow_id == LIMS_TEST_ID


def test_env_override_unknown_falls_back_to_prod(monkeypatch: pytest.MonkeyPatch):
    """入参 limsEnv 为非法取值时按 prod 处理（与环境变量链路语义一致）"""
    monkeypatch.setenv("LIMS_ENV", "test")
    cw.reset_cache_for_tests()
    assert cw.resolve_lims_env(env_override="uat") == cw.ENV_PROD
    assert cw.resolve("lims", env_override="uat").workflow_id == LIMS_PROD_ID


def test_env_override_ignored_by_shared_workflows():
    """共用工作流（qualification / lynamemapping / number_rules）不受 limsEnv 影响"""
    baseline = cw.resolve("qualification").workflow_id
    assert cw.resolve("qualification", env_override="test").workflow_id == baseline


def test_lims_fetch_passes_env_override(monkeypatch: pytest.MonkeyPatch):
    """lims_env 入参透传到实际调用的 workflow_id（可逐次切换环境）"""
    from graphs.nodes import _lims_system_helper as h

    calls = _install_fake_runner(monkeypatch, h)
    h.clear_lims_cache()
    h.fetch_cover("R-001", lims_env="test")
    h.fetch_report_seal("R-001", lims_env="prod")
    h.fetch_instruments_detail("2024-01-01", ["E1"], lims_env="test")

    assert calls == [LIMS_TEST_ID, LIMS_PROD_ID, LIMS_TEST_ID]


def test_no_hardcoded_workflow_id_in_nodes():
    """守卫：除注册表外，节点目录不得出现裸 workflow_id 字面量或旧工作流名"""
    nodes_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "graphs", "nodes")
    forbidden = (LIMS_TEST_ID, LIMS_PROD_ID, "dzm_")
    offenders: List[str] = []
    for name in sorted(os.listdir(nodes_dir)):
        if not name.endswith(".py") or name == "_coze_workflows.py":
            continue
        with open(os.path.join(nodes_dir, name), "r", encoding="utf-8") as fp:
            content = fp.read()
        for token in forbidden:
            if token in content:
                offenders.append(f"{name} -> {token}")
    assert offenders == [], f"发现未走注册表的工作流引用: {offenders}"
