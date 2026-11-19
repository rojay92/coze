"""提示词配置契约测试

保障三件事：
1. 每份大模型配置的结构完整（config 必填键、sp/up 非空、tools 为数组）；
2. 所有 sp/up 都能正常渲染（含 {% include %} 公共片段），不残留未解析的模板标记；
3. 渲染结果与快照一致，任何提示词改动都会显式暴露，避免片段化改造悄悄改变实际入模内容。

提示词确实需要变更时，执行 ``UPDATE_PROMPT_SNAPSHOTS=1 pytest src/tests/test_prompt_configs.py``
刷新快照并在评审中确认 diff。
"""
import hashlib
import json
import os
from pathlib import Path

import pytest

from graphs.nodes._llm_helper import render_prompt

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
SNAPSHOT_PATH = Path(__file__).resolve().parent / "prompt_snapshots.json"
REQUIRED_CONFIG_KEYS = ("model", "temperature", "top_p", "max_completion_tokens", "thinking")

CONFIG_FILES = sorted(p for p in CONFIG_DIR.glob("*.json"))


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as fd:
        return json.load(fd)


@pytest.fixture(autouse=True)
def _fragment_root(monkeypatch):
    """测试环境不依赖 COZE_WORKSPACE_PATH，显式指定公共片段根目录"""
    monkeypatch.setenv("PROMPT_FRAGMENT_ROOT", str(CONFIG_DIR))


def test_config_files_exist():
    assert CONFIG_FILES, "config 目录下应存在大模型配置"


@pytest.mark.parametrize("path", CONFIG_FILES, ids=lambda p: p.name)
def test_config_structure(path: Path):
    cfg = _load(path)
    config = cfg.get("config")
    assert isinstance(config, dict), f"{path.name} 缺少 config 对象"
    for key in REQUIRED_CONFIG_KEYS:
        assert key in config, f"{path.name} 缺少 config.{key}"
    for key in ("sp", "up"):
        value = cfg.get(key)
        assert isinstance(value, str) and value.strip(), f"{path.name} 的 {key} 不能为空"
    assert isinstance(cfg.get("tools", []), list), f"{path.name} 的 tools 必须为数组"


@pytest.mark.parametrize("path", CONFIG_FILES, ids=lambda p: p.name)
def test_prompt_renders_without_leftover_markers(path: Path):
    cfg = _load(path)
    for key in ("sp", "up"):
        rendered = render_prompt(cfg.get(key, ""), {})
        assert "{%" not in rendered, f"{path.name}.{key} 存在未解析的语句标记"
        assert "{{" not in rendered, f"{path.name}.{key} 存在未解析的变量标记"


MERGED_CELL_MARK = "纵向合并单元格"
MERGED_CELL_CONFIGS = (
    "chunk_scan_llm_cfg.json",
    "format_audit_llm_cfg.json",
    "origin_format_audit_llm_cfg.json",
)


@pytest.mark.parametrize("name", MERGED_CELL_CONFIGS)
def test_field_absence_rules_exempt_merged_cells(name: str) -> None:
    """纵向合并单元格导致的空白不得判字段缺失（职业资格表「岗位」列误报回归）

    合并单元格在文本层只在首行出现一次，其余行为空；若提示词未声明该豁免，
    模型会按「有字段名、值位为空」判成字段缺失，造成系统性误报。
    """
    payload = _load(CONFIG_DIR / name)
    sp = payload["sp"]
    assert "字段缺失" in sp
    assert MERGED_CELL_MARK in sp


def test_rendered_prompts_match_snapshot():
    current = {}
    for path in CONFIG_FILES:
        cfg = _load(path)
        for key in ("sp", "up"):
            rendered = render_prompt(cfg.get(key, ""), {})
            current[f"{path.name}:{key}"] = hashlib.sha256(rendered.encode("utf-8")).hexdigest()

    if os.getenv("UPDATE_PROMPT_SNAPSHOTS", "").strip() in ("1", "true", "yes"):
        SNAPSHOT_PATH.write_text(
            json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return

    assert SNAPSHOT_PATH.exists(), "缺少提示词快照文件，请先以 UPDATE_PROMPT_SNAPSHOTS=1 生成"
    with SNAPSHOT_PATH.open(encoding="utf-8") as fd:
        expected = json.load(fd)

    changed = sorted(k for k, v in current.items() if expected.get(k) != v)
    assert not changed, f"以下提示词渲染结果发生变化，请确认后刷新快照：{changed}"
