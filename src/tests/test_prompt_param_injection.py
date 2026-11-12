"""提示词入参注入契约 + 封面口径统一 + 编号规则校验 的回归测试

背景（本次修复的 3 类静默缺陷）：
1. ``format_audit_node`` 把结构化数据以 ``structured_data`` 传入，而
   ``config/format_audit_llm_cfg.json`` 模板变量是 ``reportData`` →
   提示词里「结构化数据」段落**永远渲染为空**，模型只能看全文，跨字段核对能力被静默削弱；
2. ``cover_extract_node`` 曾传 ``isCover`` 而模板变量是 ``hasCover`` → 封面判定入参永远为空
   （现已彻底移除：封面判定改由模型依据报告首页自行完成，节点不再接收入参开关）；
3. ``doc_slice_node`` / ``format_audit_node`` 用 ``== "是"`` 判断 hasCover，
   与 ``_cover_flag.cover_enabled``（true/是/1/yes/…）口径不一致 →
   入参传 ``true`` 时封面抽取/封面审核照跑，但分片不跳过封面页、格式审核不剔除封面条目，
   出现「封面被格式审核再报一遍」的重复问题。

因此本测试固化三件事：
- 每个大模型配置的模板变量，必须由「绑定该配置的节点及其 LLM 辅助模块」的实际调用点注入；
- 封面开关判定必须复用统一口径；
- ``validate_code`` 的「8 位日期」规则必须真正生效（历史上 ``" ".join(rule)`` 把字符串拆成字符，
  ``\\d{8}`` 永不命中，该判断是死代码）。
"""
import ast
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest

from graphs.nodes import _cover_flag
from graphs.nodes import cover_extract_node as cover_module
from graphs.nodes import doc_slice_node as doc_slice_module
from graphs.nodes import format_audit_node as format_audit_module
from graphs.nodes._audit_utils import validate_code
from graphs.state import DocSliceInput

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
NODE_DIR = ROOT / "src" / "graphs" / "nodes"
TOOL_DIR = ROOT / "src" / "tools"
GRAPH_FILES = (ROOT / "src" / "graphs" / "graph.py", ROOT / "src" / "graphs" / "loop_graph.py")

VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)")
INCLUDE_RE = re.compile(r'\{%\s*include\s+"([^"]+)"')
LLM_CALLS = {"call_review_llm", "safe_call_review_llm"}


class _DummyRuntime:
    """节点签名要求 Runtime[Context]，这里给出最小可用替身"""

    context: Any = None


def _template_vars(text: str) -> Set[str]:
    """收集模板变量（含 {% include %} 片段里的变量）"""
    found: Set[str] = set(VAR_RE.findall(text or ""))
    for include in INCLUDE_RE.findall(text or ""):
        fragment = CONFIG_DIR / include
        if fragment.exists():
            found |= _template_vars(fragment.read_text(encoding="utf-8"))
    return found


def _config_vars(path: Path) -> Set[str]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    wanted: Set[str] = set()
    for key in ("sp", "up"):
        value = cfg.get(key)
        if isinstance(value, str):
            wanted |= _template_vars(value)
    return wanted


def _add_node_bindings() -> Dict[str, List[str]]:
    """从图的 add_node(..., metadata={...}) 反查「节点函数名 → 绑定的配置路径列表」"""
    bindings: Dict[str, List[str]] = {}
    for path in GRAPH_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if func_name != "add_node" or len(node.args) < 2:
                continue
            target = node.args[1]
            if not isinstance(target, ast.Name):
                continue
            for keyword in node.keywords:
                if keyword.arg != "metadata" or not isinstance(keyword.value, ast.Dict):
                    continue
                for key, value in zip(keyword.value.keys, keyword.value.values):
                    if not (isinstance(key, ast.Constant) and key.value in ("llm_cfg", "prescreen_llm_cfg")):
                        continue
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        bindings.setdefault(target.id, []).append(value.value)
    return bindings


def _func_module(func_name: str) -> Path:
    """节点函数名 → 定义它的模块文件"""
    for path in list(NODE_DIR.glob("*.py")) + list(TOOL_DIR.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        if re.search(rf"^def {re.escape(func_name)}\(", src, re.M):
            return path
    raise AssertionError(f"未找到节点函数 {func_name} 的定义文件")


def _imported_helpers(module: Path) -> List[Path]:
    """模块直接 import 的、同项目内的辅助模块（覆盖「节点把 config 交给 helper 调大模型」的场景）"""
    tree = ast.parse(module.read_text(encoding="utf-8"))
    helpers: List[Path] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            relative = node.module.replace(".", "/")
            for candidate in (
                ROOT / "src" / f"{relative}.py",
                NODE_DIR / f"{Path(relative).name}.py",
                TOOL_DIR / f"{Path(relative).name}.py",
            ):
                if candidate.exists() and candidate != module and candidate not in helpers:
                    helpers.append(candidate)
    return helpers


def _dict_keys(node: ast.Dict) -> Set[str]:
    return {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def _payload_keys(module: Path) -> Set[str]:
    """模块内所有大模型调用点实际传入的 payload key 集合（dict 字面量 / 同函数内绑定的变量）"""
    tree = ast.parse(module.read_text(encoding="utf-8"))
    keys: Set[str] = set()
    for func in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        local_dicts: Dict[str, Set[str]] = {}
        for node in ast.walk(func):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and isinstance(node.value, ast.Dict):
                        local_dicts[target.id] = _dict_keys(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                if isinstance(node.value, ast.Dict):
                    local_dicts[node.target.id] = _dict_keys(node.value)
        for node in [n for n in ast.walk(func) if isinstance(n, ast.Call)]:
            called = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else "")
            if called not in LLM_CALLS:
                continue
            payload: Any = node.args[2] if len(node.args) >= 3 else None
            if payload is None:
                for keyword in node.keywords:
                    if keyword.arg == "up_params":
                        payload = keyword.value
            if isinstance(payload, ast.Dict):
                keys |= _dict_keys(payload)
            elif isinstance(payload, ast.Name) and payload.id in local_dicts:
                keys |= local_dicts[payload.id]
    return keys


def test_every_prompt_variable_is_injected() -> None:
    """每个配置的模板变量，都必须被绑定该配置的节点（或它调用的 LLM 辅助模块）实际注入"""
    bindings = _add_node_bindings()
    assert bindings, "未能从图中解析出任何大模型配置绑定"

    missing_report: List[str] = []
    for func_name, cfg_paths in sorted(bindings.items()):
        module = _func_module(func_name)
        injected: Set[str] = _payload_keys(module)
        for helper in _imported_helpers(module):
            injected |= _payload_keys(helper)
        for cfg_path in cfg_paths:
            cfg_file = ROOT / cfg_path
            if not cfg_file.exists():
                missing_report.append(f"{func_name}: 配置不存在 {cfg_path}")
                continue
            missing = _config_vars(cfg_file) - injected
            if missing:
                missing_report.append(f"{func_name} ({cfg_path}) 未注入模板变量: {sorted(missing)}")
    assert not missing_report, "提示词模板变量未注入（渲染后为空，静默降质）：\n" + "\n".join(missing_report)


def test_cover_flag_single_source_of_truth() -> None:
    """封面判定结果口径必须统一走 _cover_flag.cover_enabled，禁止各节点自行比较「是」

    另有约束：封面抽取节点不再读取入参 hasCover 做门禁（是否有封面由它自行判定并覆写），
    因此它不应再引用 cover_enabled。
    """
    assert doc_slice_module.cover_enabled is _cover_flag.cover_enabled
    assert format_audit_module.cover_enabled is _cover_flag.cover_enabled
    assert not hasattr(cover_module, "cover_enabled"), "封面抽取节点不应再用入参开关做门禁"
    for value in ("true", "True", "是", "是的", "1", "yes", "y", True):
        assert _cover_flag.cover_enabled(value) is True, f"{value!r} 应视为有封面"
    for value in ("false", "否", "0", "no", "", None, False):
        assert _cover_flag.cover_enabled(value) is False, f"{value!r} 应视为无封面"


@pytest.mark.parametrize("flag", ["true", "True", "是", "1", "yes", "y"])
def test_doc_slice_skips_cover_for_any_true_like_flag(monkeypatch, flag) -> None:
    """doc_slice 必须对所有 true 系取值都跳过封面页，否则封面内容会被当成正文再审一遍"""
    captured: Dict[str, object] = {}

    monkeypatch.setattr(
        doc_slice_module, "resolve_document_text", lambda *a, **k: "【第1页】封面\n【第2页】正文"
    )

    def fake_build_slices(text: str, fallback_key: str = "", skip_cover: bool = False, **kwargs: Any):
        captured["skip_cover"] = skip_cover
        return [], {"cache_key": "", "chunk_count": 0, "batch_count": 0, "page_count": 0}

    monkeypatch.setattr(doc_slice_module, "build_slices", fake_build_slices)

    state = DocSliceInput(reportText="【第1页】封面", hasCover=flag)
    doc_slice_module.doc_slice_node(state, {}, _DummyRuntime())  # type: ignore[arg-type]
    assert captured["skip_cover"] is True, f"hasCover={flag!r} 时未跳过封面页"


def test_validate_code_eight_digit_rule_effective() -> None:
    """规则描述里出现 8 位数字（如 BG+20230701+流水号）时，编号缺少 8 位日期必须判不合规"""
    passed, message = validate_code("格式 BG+20230701+流水号，如 BG20230701001", "BG2023")
    assert passed is False, f"缺少 8 位日期应判不合规，实际：{message}"
    passed_ok, _ = validate_code("格式 BG+20230701+流水号，如 BG20230701001", "BG20230701001")
    assert passed_ok is True
    passed_ok2, _ = validate_code("格式 BG+20230701+流水号", "BG20230701001")
    assert passed_ok2 is True
