"""工作流契约测试（离线，不调用任何外部服务）。

覆盖：
1. 主图可加载且为 DAG；
2. 节点函数签名符合平台规范（3 参数、Runtime[Context]、入参/出参为独立 BaseModel）；
3. 并行分支输出字段无冲突（避免 LangGraph 并行写同一状态键）；
4. 大模型配置文件合法（config.model / sp / up / tools）；
5. GraphOutput 中审核结论字段均有节点产出。
"""

import ast
import glob
import json
import os
import re
import sys
from types import SimpleNamespace
from typing import Any, Dict, List, Set

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import graphs.nodes.cover_extract_node as cover_module
from graphs.nodes.number_extract_node import _distinct_report_numbers
from graphs.nodes.report_extract_group_node import report_extract_group_node
from graphs.nodes.summary_audit_node import summary_audit_node
from graphs.state import (
    CoverExtractInput,
    EntrustReviewGroup,
    NumberExtractOutput,
    OriginReviewGroup,
    ReportExtractGroupInput,
    RptReviewGroup,
    SummaryAuditInput,
)


def _import_graph():
    import graphs.graph as graph_module

    return graph_module


def _state_classes() -> Dict[str, List[str]]:
    state_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "state.py")
    with open(state_path, encoding="utf-8") as fd:
        tree = ast.parse(fd.read())
    classes: Dict[str, List[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes[node.name] = [
                stmt.target.id
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            ]
    return classes


def _reducer_fields() -> Set[str]:
    """返回 GlobalState 中声明了 reducer（Annotated 元数据）的通道名。

    这类通道由 LangGraph 按 reducer 合并同 superstep 的多次写入，
    允许多个并行分支同时写入（例如两个报告侧组装节点都产出 checkDate）。
    """
    state_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "state.py")
    with open(state_path, encoding="utf-8") as fd:
        tree = ast.parse(fd.read())
    fields: Set[str] = set()
    for node in tree.body:
        if not (isinstance(node, ast.ClassDef) and node.name == "GlobalState"):
            continue
        for stmt in node.body:
            if not (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)):
                continue
            annotation = stmt.annotation
            if isinstance(annotation, ast.Subscript) and ast.unparse(annotation.value).endswith("Annotated"):
                fields.add(stmt.target.id)
    return fields


def _node_functions() -> Dict[str, ast.FunctionDef]:
    pattern = os.path.join(os.path.dirname(__file__), "..", "graphs", "nodes", "*.py")
    functions: Dict[str, ast.FunctionDef] = {}
    for path in glob.glob(pattern):
        with open(path, encoding="utf-8") as fd:
            tree = ast.parse(fd.read())
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.endswith("_node"):
                functions[node.name] = node
    return functions


def test_main_graph_is_dag() -> None:
    graph_module = _import_graph()
    assert len(graph_module.main_graph.nodes) > 0
    builder = graph_module.builder
    edges = [(u, v) for u, v in builder.edges if isinstance(u, str) and isinstance(v, str)]
    adjacency: Dict[str, Set[str]] = {}
    for src, dst in edges:
        adjacency.setdefault(src, set()).add(dst)

    state: Dict[str, int] = {}

    def visit(node: str) -> None:
        state[node] = 1
        for nxt in adjacency.get(node, set()):
            assert state.get(nxt, 0) != 1, f"主图存在环: {node} -> {nxt}"
            if state.get(nxt, 0) == 0:
                visit(nxt)
        state[node] = 2

    for start in list(adjacency.keys()):
        if state.get(start, 0) == 0:
            visit(start)


def test_node_signatures() -> None:
    functions = _node_functions()
    assert functions, "未发现节点函数"
    for name, func in functions.items():
        args = [arg.arg for arg in func.args.args]
        assert args[:3] == ["state", "config", "runtime"], f"{name} 参数应为 (state, config, runtime)"
        annotations = [ast.unparse(arg.annotation) if arg.annotation else None for arg in func.args.args]
        assert annotations[2] == "Runtime[Context]", f"{name} runtime 应标注 Runtime[Context]"
        assert annotations[0] not in (None, "GlobalState", "dict", "str"), f"{name} 入参需为独立 Input 类型"
        assert func.returns is not None, f"{name} 缺少返回类型"
        returns = ast.unparse(func.returns)
        assert returns not in ("GlobalState", "dict", "str", "list"), f"{name} 出参需为独立 Output 类型"
        assert returns != annotations[0], f"{name} 入参与出参类型不能相同"


def test_state_types_exist() -> None:
    classes = _state_classes()
    for name, func in _node_functions().items():
        input_type = ast.unparse(func.args.args[0].annotation)
        output_type = ast.unparse(func.returns)
        assert input_type in classes, f"{name} 入参类型 {input_type} 未在 state.py 定义"
        assert output_type in classes, f"{name} 出参类型 {output_type} 未在 state.py 定义"


def test_parallel_branch_outputs_do_not_conflict() -> None:
    graph_module = _import_graph()
    classes = _state_classes()
    graph_source_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "graph.py")
    with open(graph_source_path, encoding="utf-8") as fd:
        graph_source = fd.read()
    node_to_func = dict(re.findall(r'add_node\("([^"]+)",\s*([A-Za-z_0-9]+)', graph_source))
    node_returns = {
        name: ast.unparse(func.returns) for name, func in _node_functions().items()
    }

    # 声明了 reducer 的通道允许并行写入，不计入冲突判定
    state_fields: Set[str] = set(classes.get("GlobalState", [])) - _reducer_fields()

    def outputs(node_name: str) -> Set[str]:
        func_name = node_to_func.get(node_name)
        if not func_name or func_name not in node_returns:
            return set()
        # 只统计真正会成为全局状态键的字段：不属于 GlobalState 的输出字段在写入时
        # 会被图按输出键过滤掉（实测不产生并行写冲突），透传节点的 StagePassOutput
        # 占位字段即属此类，不应被判为冲突。
        return set(classes.get(node_returns[func_name], [])) & state_fields

    builders: Dict[str, List[str]] = {}
    for src, dst in graph_module.builder.edges:
        if isinstance(src, str) and isinstance(dst, str) and src != "__start__":
            builders.setdefault(src, []).append(dst)

    for parent, children in builders.items():
        if len(children) < 2:
            continue
        owner: Dict[str, str] = {}
        for child in children:
            for field in outputs(child):
                assert field not in owner, (
                    f"并行写冲突：{parent} 的子节点 {owner[field]} 与 {child} 都会写字段 {field}"
                )
                owner[field] = child


def test_stage_pass_output_not_in_global_state() -> None:
    """透传节点统一返回 StagePassOutput(stage=...)，该字段不得进入 GlobalState。

    否则多个透传节点并行写同一状态键会触发 LangGraph InvalidUpdateError。
    """
    classes = _state_classes()
    assert "stage" not in set(classes.get("GlobalState", [])), "stage 不得作为全局状态字段"

    graph_source_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "graph.py")
    with open(graph_source_path, encoding="utf-8") as fd:
        graph_source = fd.read()
    node_funcs = set(re.findall(r'add_node\("([^"]+)",\s*([A-Za-z_0-9]+)', graph_source))
    passthrough = {
        "stage_source_split", "stage_basic_split", "stage_multi_split", "stage_compliance_split",
        "stage_qualification_link", "stage_origin_basic_sync",
        "join_basic", "join_multi", "join_compliance", "join_rpt_basic",
    }
    registered = {name for name, _ in node_funcs}
    assert passthrough <= registered, f"缺少透传节点注册: {passthrough - registered}"

    node_returns = {name: ast.unparse(func.returns) for name, func in _node_functions().items()}
    node_to_func = dict(node_funcs)
    for name in passthrough:
        ret = node_returns.get(node_to_func.get(name, ""), "")
        assert ret == "StagePassOutput", f"{name} 应返回 StagePassOutput，实际 {ret}"


def test_llm_configs_valid() -> None:
    config_dir = os.path.join(os.path.dirname(__file__), "..", "..", "config")
    files = sorted(glob.glob(os.path.join(config_dir, "*.json")))
    assert files, "未找到任何大模型配置文件"
    for path in files:
        with open(path, encoding="utf-8") as fd:
            cfg = json.load(fd)
        name = os.path.basename(path)
        assert isinstance(cfg.get("config"), dict), f"{name} 缺少 config 对象"
        assert cfg["config"].get("model"), f"{name} 缺少 model"
        assert isinstance(cfg.get("sp"), str) and cfg["sp"].strip(), f"{name} sp 为空"
        assert isinstance(cfg.get("up"), str) and cfg["up"].strip(), f"{name} up 为空"
        assert isinstance(cfg.get("tools", []), list), f"{name} tools 必须为数组"


def test_graph_output_fields_have_producer() -> None:
    graph_module = _import_graph()
    output_fields = set(graph_module.GraphOutput.model_fields.keys())
    nodes = set(graph_module.main_graph.nodes.keys())
    assert "summary" in nodes
    assert "output_group" in nodes
    # 汇总节点负责产出顶层字段（InvalidEntrust 由委托单获取(LIMS) 节点产出）
    produced = {"totalResult", "InvalidRpt", "InvalidOrigin", "InvalidEntrust"}
    # 输出分组节点负责产出三个分组字段
    produced |= {"rptReview", "originReview", "entrustReview"}
    missing = output_fields - produced
    assert not missing, f"GraphOutput 存在无节点产出的字段: {sorted(missing)}"

    # 分组结构：组内沿用原字段名，子字段必须与汇总节点产出的扁平审核字段一一对应
    assert set(RptReviewGroup.model_fields) == {
        "rptCoverAudit",
        "rptNoAudit",
        "rptStdAudit",
        "rptDateAudit",
        "rptDataAudit",
        "rptContextAudit",
        "rptDevAudit",
        "rptQualificationAudit",
    }
    assert set(OriginReviewGroup.model_fields) == {
        "originNoAudit",
        "originStdAudit",
        "originContextAudit",
        "originDevAudit",
        "originJudgAudit",
        "originTepAudit",
        "originDateAudit",
    }
    assert set(EntrustReviewGroup.model_fields) == {
        "entrustContextAudit",
        "entrustParamAudit",
        "entrustSampleAudit",
    }
    # 对外输出契约统一为 JSON 字符串（含原为 dict 的资质范围审核结果）
    assert RptReviewGroup.model_fields["rptQualificationAudit"].annotation is str


def _run_cover_extract(head_text: str, llm_result: Any, has_cover_input: Any) -> Any:
    """跑一次封面抽取节点：文档解析与模型调用均用替身，记录模型入参"""
    original_resolve = cover_module.resolve_document_text
    original_llm = cover_module.call_review_llm
    calls: Dict[str, Any] = {"payloads": []}

    def _resolve(*args: object, **kwargs: object) -> str:
        return head_text

    def _llm(*args: object, **kwargs: object) -> Any:
        payload = args[2] if len(args) > 2 else kwargs.get("up_params", {})
        calls["payloads"].append(dict(payload) if isinstance(payload, dict) else {})
        if isinstance(llm_result, Exception):
            raise llm_result
        return llm_result

    cover_module.resolve_document_text = _resolve  # type: ignore[assignment]
    cover_module.call_review_llm = _llm  # type: ignore[assignment]
    try:
        out = cover_module.cover_extract_node(
            CoverExtractInput(reportText=head_text, hasCover=has_cover_input),
            None,
            SimpleNamespace(context=None),
        )
    finally:
        cover_module.resolve_document_text = original_resolve  # type: ignore[assignment]
        cover_module.call_review_llm = original_llm  # type: ignore[assignment]
    calls["out"] = out
    return SimpleNamespace(out=out, payloads=calls["payloads"])


def test_cover_extract_judges_cover_itself() -> None:
    """封面抽取：入参 hasCover 不再参与判断，由模型自行判定并覆写 hasCover（是/否）"""
    head_text = "检验检测报告\n报告编号：BG-2026-001\n工程名称：XX工程\n委托单位：XX公司"

    # 1) 入参说「否」但首页确实是封面 → 必须判为有封面（这是本次改造的核心验收点）
    res = _run_cover_extract(head_text, {"isCover": True, "reportNo": "BG-2026-001"}, "否")
    assert res.out.hasCover == "是"
    assert res.out.coverData.get("isCover") is True
    assert res.out.coverData.get("reportNo") == "BG-2026-001"
    assert res.out.coverStatus.get("status") == "ok"
    assert res.out.coverStatus.get("hasCoverSource") == "model"
    assert res.out.coverStatus.get("hasCoverInput") == "否"
    # 提示词不再接收 hasCover，判定完全靠文本
    assert res.payloads and set(res.payloads[0].keys()) == {"reportText"}

    # 2) 模型判定无封面 → hasCover=否
    res = _run_cover_extract("目录\n1 检测依据 ...... 1", {"isCover": False, "coverMessage": "目录页"}, "是")
    assert res.out.hasCover == "否"
    assert res.out.coverData.get("isCover") is False
    assert res.out.coverStatus.get("status") == "no_cover"
    assert res.out.coverStatus.get("hasCoverInput") == "是"

    # 3) 模型自述「不确定」→ 保守按有封面处理
    res = _run_cover_extract(head_text, {"isCover": False, "coverMessage": "不确定：片段可能被截断"}, "否")
    assert res.out.hasCover == "是"
    assert res.out.coverData.get("isCover") is True
    assert res.out.coverStatus.get("status") == "ok"
    assert res.out.coverStatus.get("hasCoverSource") == "model_uncertain"

    # 4) 模型异常 → 保守按有封面处理，不阻断
    res = _run_cover_extract(head_text, RuntimeError("boom"), "否")
    assert res.out.hasCover == "是"
    assert res.out.coverStatus.get("status") == "error"
    assert res.out.coverStatus.get("hasCoverSource") == "fallback"

    # 5) 报告文本为空 → 不调用模型，保守按有封面处理
    res = _run_cover_extract("", {"isCover": True}, "否")
    assert res.out.hasCover == "是"
    assert res.out.coverStatus.get("status") == "skipped"
    assert res.payloads == []


def test_report_no_conflict_detection() -> None:
    """报告编号：标签前缀/全半角/破折号/大小写归一化后去重，不同值才计入冲突。"""
    same_number = {
        "reportNo": [
            {"value": "报告编号：R2024-001", "context": "封面"},
            {"value": "R2024－001", "context": "正文"},
            {"value": "r2024-001", "context": "页眉"},
        ]
    }
    assert _distinct_report_numbers(same_number) == ["报告编号：R2024-001"]

    different_numbers = {"reportNo": ["R2024-001", "R2024-002", "R2024-001"]}
    assert _distinct_report_numbers(different_numbers) == ["R2024-001", "R2024-002"]

    assert _distinct_report_numbers({"reportNo": []}) == []
    assert _distinct_report_numbers({}) == []


def test_extract_branch_topology() -> None:
    """报告数据提取位于源数据提取下游；编号抽取串行在报告数据提取之后；不再存在编号冲突分流。"""
    graph_module = _import_graph()
    edges = {tuple(edge) for edge in graph_module.builder.edges}
    assert ("stage_source_split", "extract_inputs") in edges
    assert ("stage_source_split", "origin_input_extract") in edges
    assert ("extract_inputs", "number_extract") in edges
    assert ("extract_inputs", "cover_extract") in edges
    assert ("stage_source_split", "structured_extract") not in edges
    assert ("number_extract", "summary") not in edges
    # 报告侧三条分支并行：编号抽取 / 基础数据抽取 / 封面抽取
    assert ("extract_inputs", "structured_extract") in edges
    assert ("number_extract", "structured_extract") not in edges
    # 汇聚节点必须等待编号抽取，否则编号权威回填取不到值（多入边存于 waiting_edges）
    waiting: Dict[str, Set[str]] = {}
    for sources, target in graph_module.builder.waiting_edges:
        waiting.setdefault(target, set()).update(sources)
    assert waiting.get("report_extract_group") == {
        "number_extract",
        "structured_extract",
        "cover_extract",
    }
    assert not hasattr(graph_module, "route_after_number_extract")


def test_multi_audit_topology() -> None:
    """报告日期逻辑审核位于报告结果一致性审核之前；原始记录日期逻辑审核位于温湿度审核之前；
    报告结果一致性审核的透传节点已删除。"""
    graph_module = _import_graph()
    edges = {tuple(edge) for edge in graph_module.builder.edges}
    assert ("rpt_date_logic_audit", "rpt_data_audit") in edges
    assert ("stage_multi_split", "rpt_date_logic_audit") in edges
    assert ("stage_multi_split", "rpt_data_audit") not in edges
    assert ("rpt_data_audit", "rpt_date_logic_audit") not in edges
    assert ("stage_multi_split", "date_logic_audit") not in edges
    assert ("stage_multi_split", "origin_date_logic_audit") in edges
    assert ("origin_date_logic_audit", "record_crosscheck") in edges
    assert ("date_logic_audit", "record_crosscheck") not in edges
    assert ("rpt_data_audit", "stage_multi_data_sync") not in edges

    waiting: Dict[str, Set[str]] = {}
    for sources, target in graph_module.builder.waiting_edges:
        waiting.setdefault(target, set()).update(sources)
    assert waiting.get("join_multi") == {
        "rpt_data_audit",
        "record_crosscheck",
        "stage_multi_entrust_sync",
        "rpt_standard_audit",
    }


def test_summary_conflict_notice_not_blocking() -> None:
    """编号多值不再阻断流程：按首个编号继续审核，仅在汇总结论与问题清单中提示人工确认。"""
    out = summary_audit_node(
        SummaryAuditInput(reportNoConflict=True, reportNoCandidates=["R2024-001", "R2024-002"]),
        None,
        SimpleNamespace(context=None),
    )
    assert "R2024-001、R2024-002" in out.totalResult
    assert "已按首个编号继续审核，请人工确认" in out.totalResult


def test_report_extract_group_fills_authoritative_numbers() -> None:
    """汇聚节点用编号抽取的权威值覆盖基础数据抽取的暂定编号，并重建 numberDetail。"""
    out = report_extract_group_node(
        ReportExtractGroupInput(
            reportData={"reportNo": "RP062f976e4bdf33ce", "engName": "G60高速改扩建工程", "entrustNo": ""},
            reportNo="BG20230710001",
            entrustNo="WT20230701-001",
            taskNo="",
            sampleNo="YP-001",
            coverData={},
        ),
        None,
        SimpleNamespace(context=None),
    )
    assert out.reportData["reportNo"] == "BG20230710001"
    assert out.reportData["entrustNo"] == "WT20230701-001"
    assert out.reportData["sampleNo"] == "YP-001"
    assert out.reportData["engName"] == "G60高速改扩建工程"
    assert out.reportData["numberDetail"] == {
        "reportNo": "BG20230710001",
        "entrustNo": "WT20230701-001",
        "sampleNo": "YP-001",
    }
    assert "taskNo" not in out.reportData["numberDetail"]
    assert out.ok is True


def test_report_extract_group_keeps_numbers_when_node_outputs_empty() -> None:
    """编号抽取无产出时保留基础数据抽取的原始编号，不做清空。"""
    out = report_extract_group_node(
        ReportExtractGroupInput(reportData={"reportNo": "RP001"}, coverData={}),
        None,
        SimpleNamespace(context=None),
    )
    assert out.reportData["reportNo"] == "RP001"
    assert "numberDetail" not in out.reportData


def _add_edge_declarations() -> Dict[str, List[int]]:
    """解析 graph.py 的 add_edge 调用，返回「目标节点 → 该目标被声明入边的调用行号列表」

    add_edge(source, target)：source 可为节点名或节点名列表，target 恒为单个节点名。
    """
    graph_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "graph.py")
    with open(graph_path, encoding="utf-8") as fd:
        tree = ast.parse(fd.read())
    targets: Dict[str, List[int]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "add_edge":
            continue
        if len(node.args) < 2:
            continue
        target_node = node.args[1]
        if not isinstance(target_node, ast.Constant) or not isinstance(target_node.value, str):
            continue
        targets.setdefault(str(target_node.value), []).append(node.lineno)
    return targets


def _node_depths() -> Dict[str, int]:
    """按无权重最短路径估算节点所在超级步（与 LangGraph 的触发时机一致）"""
    from collections import deque

    graph_module = _import_graph()
    graph_obj = graph_module.main_graph.get_graph()
    adjacency: Dict[str, Set[str]] = {}
    for edge in graph_obj.edges:
        adjacency.setdefault(edge.source, set()).add(edge.target)
    depths: Dict[str, int] = {"__start__": 0}
    queue = deque(["__start__"])
    while queue:
        current = queue.popleft()
        for nxt in adjacency.get(current, set()):
            if nxt not in depths:
                depths[nxt] = depths[current] + 1
                queue.append(nxt)
    return depths


def _add_edge_sources(target_name: str) -> List[str]:
    """返回指向 target_name 的所有上游节点名（多入边声明时按声明顺序拼接）"""
    graph_path = os.path.join(os.path.dirname(__file__), "..", "graphs", "graph.py")
    with open(graph_path, encoding="utf-8") as fd:
        tree = ast.parse(fd.read())
    sources: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "add_edge" or len(node.args) < 2:
            continue
        target_node = node.args[1]
        if not isinstance(target_node, ast.Constant) or target_node.value != target_name:
            continue
        source_node = node.args[0]
        if isinstance(source_node, ast.Constant) and isinstance(source_node.value, str):
            sources.append(str(source_node.value))
        elif isinstance(source_node, (ast.List, ast.Tuple)):
            for element in source_node.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    sources.append(str(element.value))
    return sources


def test_multi_edge_targets_are_superstep_aligned() -> None:
    """同一汇聚节点若存在多处入边声明，各上游必须落在同一超级步

    LangGraph 的 list 边会等齐同一批成员，但「另一条独立入边」是逐触发的：
    若独立入边的上游比 list 边浅一个超级步，汇聚节点会先被短分支触发一次（半成品合并），
    随后再被 list 边触发一次（节点重复执行，join_rpt_basic 曾因此在 wave 11/12 各跑一次）。
    因此「多声明汇聚点」的全部上游必须同深度。
    """
    depths = _node_depths()
    offenders: Dict[str, Dict[str, Any]] = {}
    for target, lines in _add_edge_declarations().items():
        if len(lines) < 2:
            continue
        sources = _add_edge_sources(target)
        source_depths: Dict[str, Any] = {name: depths.get(name) for name in sources}
        if len(set(source_depths.values())) > 1:
            offenders[target] = source_depths
    assert not offenders, f"汇聚节点上游跨超级步，会被提前触发/重复执行：{offenders}"


def test_join_rpt_basic_sibling_barrier_and_cover_alignment() -> None:
    """join_rpt_basic 的收拢形态：同 fork 兄弟用一条 list 边，封面分支经对齐节点同批触发

    平台校验器要求「同一 fork 的兄弟分支只能由一条 list 边收拢」，封面分支不能并入
    format/context 的 list；因此封面分支单独连边，但必须先经 stage_rpt_cover_sync
    补齐一个超级步，使两条边在同一超级步触发，汇聚节点只执行一次。
    """
    assert set(_add_edge_sources("join_rpt_basic")) == {
        "rpt_format_audit",
        "rpt_context_audit",
        "stage_rpt_cover_sync",
    }
    assert _add_edge_sources("stage_rpt_cover_sync") == ["rpt_cover_audit"]
    depths = _node_depths()
    sources = _add_edge_sources("join_rpt_basic")
    assert len({depths.get(name) for name in sources}) == 1, (
        f"汇聚入边深度不一致，会被短分支提前触发：{ {name: depths.get(name) for name in sources} }"
    )
