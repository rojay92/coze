"""报告分册合并测试（离线，不调用任何外部服务）。

覆盖：
1. 页标记全局平移（局部页 → 全局页）；
2. 页脚印刷页码解析（第X页 共Y页 / 独立成行的 X/Y / 忽略正文页码引用与日期）；
3. 分册拼接的分页连续性判定（连续通过 / 缺页不通过 / 单文件不因缺页码阻断）；
4. 入参校验对报告文件数组的处理（空数组拦截 / 份数与单份 url 不再校验 / 单文件对象兼容）。
"""
import json
from types import SimpleNamespace
from typing import Dict, List

from graphs.nodes import _report_parts_helper as parts_helper
from graphs.nodes._report_parts_helper import (
    _label_of,
    _page_texts,
    _shift_markers,
    merge_report_parts,
)
from graphs.nodes.input_validate_node import input_validate_node
from graphs.state import GraphInput, InputValidateInput
from utils.file.file import File


def _part_text(printed_start: int, page_count: int, total: int = 60) -> str:
    """构造一份「局部页标记 + 连续印刷页码页脚」的分册文本"""
    blocks: List[str] = []
    for local in range(1, page_count + 1):
        printed: int = printed_start + local - 1
        blocks.append(f"【第{local}页】\n第{printed}页 共{total}页\n内容{printed}")
    return "\n".join(blocks)


def _patch_extract(monkeypatch, texts: Dict[str, str]) -> None:
    """把外部依赖全部替换为离线桩：只保留分册拼接与页偏移逻辑"""

    def fake_extract(ctx, file_obj):
        _ = ctx
        return texts.get(str(file_obj.url), "")

    monkeypatch.setattr(parts_helper, "extract_file_text", fake_extract)
    monkeypatch.setattr(parts_helper, "collect_alt_texts", lambda file_obj, text: [])
    monkeypatch.setattr(parts_helper, "find_empty_slots", lambda text: [])
    monkeypatch.setattr(parts_helper, "is_pdf_file", lambda file_obj: False)
    monkeypatch.setattr(parts_helper, "detect_table_layout_pages", lambda file_obj: [])
    monkeypatch.setattr(parts_helper, "extract_table_fields", lambda file_obj, text, tables=None: {})


def test_shift_markers_local_to_global() -> None:
    """局部页标记按偏移平移为全局页标记"""
    text: str = "【第1页】\nA\n【第2页】\nB"
    shifted: str = _shift_markers(text, 30)
    assert "【第31页】" in shifted
    assert "【第32页】" in shifted
    assert "【第1页】" not in shifted


def test_shift_markers_ensure_marker_for_unpaged_part() -> None:
    """无页标记的分册在多文件场景补一个全局页标记，避免内容被并入上一份末页"""
    assert _shift_markers("纯文本内容", 30, ensure_marker=True).startswith("【第31页】")
    assert _shift_markers("纯文本内容", 30, ensure_marker=False) == "纯文本内容"


def test_page_texts_split_by_marker() -> None:
    """按页标记切页，返回局部页号"""
    pages = _page_texts("【第1页】\nA\n【第2页】\nB")
    assert [page[0] for page in pages] == [1, 2]


def test_label_of_page_footer_variants() -> None:
    """页脚印刷页码解析：完整标注 / 独立成行的分数式 / 忽略正文引用与日期"""
    assert _label_of("【第31页】\n正文\n第31页 共60页") == (31, 60)
    assert _label_of("【第31页】\n正文\n共60页 第31页") == (31, 60)
    assert _label_of("【第31页】\n正文\n31/60") == (31, 60)
    assert _label_of("【第3页】详见第3页的内容，日期 2024/06/01") == (None, None)


def test_merge_two_parts_continuous(monkeypatch) -> None:
    """两份文件印刷页码连续：页标记平移为全局页，连续性校验通过"""
    files = [File(url="https://x/part1.pdf"), File(url="https://x/part2.pdf")]
    _patch_extract(
        monkeypatch,
        {
            "https://x/part1.pdf": _part_text(1, 30),
            "https://x/part2.pdf": _part_text(31, 30),
        },
    )

    merged = merge_report_parts(SimpleNamespace(context=None), files)

    status = merged["status"]
    assert status["continuityOk"] is True
    assert status["partCount"] == 2
    assert [part["offset"] for part in status["parts"]] == [0, 30]
    text: str = merged["text"]
    assert "【第1页】" in text
    assert "【第31页】" in text
    assert "【第60页】" in text
    # 全局页路由：第 31 页对应第 2 份文件的局部第 1 页
    router = merged["pageRouter"]
    assert router[31][0].url == "https://x/part2.pdf"
    assert router[31][1] == 1


def test_merge_two_parts_with_page_gap(monkeypatch) -> None:
    """第二份从第 33 页开始（漏传/缺页）：连续性校验不通过并给出缺失位置"""
    files = [File(url="https://x/part1.pdf"), File(url="https://x/part2.pdf")]
    _patch_extract(
        monkeypatch,
        {
            "https://x/part1.pdf": _part_text(1, 30),
            "https://x/part2.pdf": _part_text(33, 28),
        },
    )

    merged = merge_report_parts(SimpleNamespace(context=None), files)

    status = merged["status"]
    assert status["continuityOk"] is False
    assert "第33页" in status["message"]
    assert "不连续" in status["message"]


def test_merge_front_matter_without_page_number(monkeypatch) -> None:
    """首份含无页码的前置页（封面/目录）：全局页按物理页序累加，印刷页码错位不误判不连续"""
    part1_pages: List[str] = [
        "【第1页】\n封面：无页脚页码",
        "【第2页】\n声明：无页脚页码",
        "【第3页】\n目录：无页脚页码",
        "【第4页】\n目录续：无页脚页码",
    ]
    for printed in range(1, 7):
        part1_pages.append(f"【第{printed + 4}页】\n正文\n第{printed}页 共251页")
    files = [File(url="https://x/part1.pdf"), File(url="https://x/part2.pdf")]
    _patch_extract(
        monkeypatch,
        {
            "https://x/part1.pdf": "\n".join(part1_pages),
            "https://x/part2.pdf": _part_text(7, 10, total=251),
        },
    )

    merged = merge_report_parts(SimpleNamespace(context=None), files)

    status = merged["status"]
    # 第 2 份首页印刷页码为第 7 页，与第 1 份末页第 6 页相接 → 连续
    assert status["continuityOk"] is True
    # 页偏移按物理页序累加（10 页），而不是「印刷页码 - 1」（6）
    assert [part["offset"] for part in status["parts"]] == [0, 10]
    text: str = merged["text"]
    assert "【第1页】" in text
    assert "【第11页】" in text
    assert "【第20页】" in text
    # 印刷页码原样保留，供格式审核推算正文起点（物理页 - 印刷页 = 4）
    assert "第7页 共251页" in text


def test_merge_front_matter_with_gap_detected(monkeypatch) -> None:
    """首份含无页码前置页时，仍要用其末页印刷页码判断下一份是否缺页"""
    part1_pages: List[str] = [
        "【第1页】\n封面：无页脚页码",
        "【第2页】\n声明：无页脚页码",
        "【第3页】\n目录：无页脚页码",
        "【第4页】\n目录续：无页脚页码",
    ]
    for printed in range(1, 7):
        part1_pages.append(f"【第{printed + 4}页】\n正文\n第{printed}页 共251页")
    files = [File(url="https://x/part1.pdf"), File(url="https://x/part2.pdf")]
    _patch_extract(
        monkeypatch,
        {
            "https://x/part1.pdf": "\n".join(part1_pages),
            "https://x/part2.pdf": _part_text(21, 10, total=251),
        },
    )

    merged = merge_report_parts(SimpleNamespace(context=None), files)

    status = merged["status"]
    assert status["continuityOk"] is False
    assert "第21页" in status["message"]
    assert "第6页" in status["message"]
    # 只记录不阻断：文本仍然完成拼接，全局页按物理页序累加
    assert [part["offset"] for part in status["parts"]] == [0, 10]
    assert "【第11页】" in merged["text"]


def test_merge_single_part_without_footer(monkeypatch) -> None:
    """单份文件且读不到页脚页码：不阻断（无法判定 ≠ 判定不连续），文本保持原样"""
    files = [File(url="https://x/report.pdf")]
    _patch_extract(monkeypatch, {"https://x/report.pdf": "【第1页】\n没有页脚标注的正文"})

    merged = merge_report_parts(SimpleNamespace(context=None), files)

    status = merged["status"]
    assert status["continuityOk"] is True
    assert status["verify"] == "unverified"
    assert merged["text"] == "【第1页】\n没有页脚标注的正文"


def test_input_validate_report_file_list() -> None:
    """入参校验：只校验领域名称非空；reportfiles 缺失写 InvalidRpt、entrustfiles 缺失写 InvalidEntrust，均不终止"""
    runtime = SimpleNamespace(context=None)
    entrust_ok = File(url="https://x/entrust.pdf")
    ok = input_validate_node(
        InputValidateInput(
            reportfiles=[File(url="https://x/a.pdf"), File(url="https://x/b.pdf")],
            entrustfiles=entrust_ok,
            lyName="公路工程",
        ),
        None,
        runtime,
    )
    assert ok.inputValid is True
    assert ok.InvalidRpt == ""
    assert ok.InvalidEntrust == ""
    assert ok.totalResult == ""

    # 份数上限已取消：任意数量报告文件都放行
    many = input_validate_node(
        InputValidateInput(
            reportfiles=[File(url=f"https://x/{index}.pdf") for index in range(60)],
            entrustfiles=entrust_ok,
            lyName="公路工程",
        ),
        None,
        runtime,
    )
    assert many.inputValid is True

    # 单份文件 url 为空不再拦截
    empty_url = input_validate_node(
        InputValidateInput(
            reportfiles=[File(url="https://x/a.pdf"), File(url="")],
            entrustfiles=entrust_ok,
            lyName="公路工程",
        ),
        None,
        runtime,
    )
    assert empty_url.inputValid is True

    # 报告文件为空 → 写到 InvalidRpt（status=1 + message），不再终止流程，totalResult 保持空
    no_report = input_validate_node(
        InputValidateInput(reportfiles=[], entrustfiles=entrust_ok, lyName="公路工程"),
        None,
        runtime,
    )
    assert no_report.inputValid is True
    assert no_report.totalResult == ""
    report_flag = json.loads(no_report.InvalidRpt)
    assert report_flag["status"] == "1"
    assert report_flag == {"status": "1", "message": "未获取到报告文件"}

    # 委托单文件未传（None / url 为空）→ 写到 InvalidEntrust（status=0 + message=未获取到委托单），不终止流程
    for missing_entrust in (None, File(url="   ")):
        no_entrust = input_validate_node(
            InputValidateInput(
                reportfiles=[File(url="https://x/a.pdf")],
                entrustfiles=missing_entrust,
                lyName="公路工程",
            ),
            None,
            runtime,
        )
        assert no_entrust.inputValid is True
        assert no_entrust.totalResult == ""
        assert json.loads(no_entrust.InvalidEntrust) == {"status": "0", "message": "未获取到委托单"}

    # 领域名称为空（含纯空格）→ 写到 totalResult，InvalidRpt/InvalidEntrust 保持空
    no_ly_name = input_validate_node(
        InputValidateInput(
            reportfiles=[File(url="https://x/a.pdf")],
            entrustfiles=entrust_ok,
            lyName="   ",
        ),
        None,
        runtime,
    )
    assert no_ly_name.inputValid is False
    assert no_ly_name.InvalidRpt == ""
    assert no_ly_name.InvalidEntrust == ""
    assert "未获取到领域名称" in no_ly_name.totalResult

    # 都缺失 → 多个字段同时写入
    both_missing = input_validate_node(
        InputValidateInput(reportfiles=[], lyName=None),
        None,
        runtime,
    )
    assert both_missing.inputValid is False
    assert json.loads(both_missing.InvalidRpt)["status"] == "1"
    assert json.loads(both_missing.InvalidEntrust) == {"status": "0", "message": "未获取到委托单"}
    assert "未获取到领域名称" in both_missing.totalResult

    # 兼容历史调用方：GraphInput 传单个文件对象会被归一为数组
    assert len(GraphInput(reportfiles={"url": "https://x/a.pdf"}).reportfiles) == 1
    # 委托单为单文件类型：传单文件字典解析为一个 File，缺省为 None
    graph_input = GraphInput(reportfiles=[File(url="https://x/a.pdf")], lyName="公路工程")
    assert graph_input.entrustfiles is None
    assert graph_input.limsEnv is None
    assert isinstance(
        GraphInput(entrustfiles={"url": "https://x/entrust.pdf"}).entrustfiles, File
    )
    # hasCover 入参已删除（是否有封面由封面抽取节点自行判定）
    assert "hasCover" not in GraphInput.model_fields


def test_graph_has_no_page_gate() -> None:
    """分册分页只记录不阻断：主图不得再有分册闸门节点，三侧抽取汇聚直接连有效性过滤"""
    from graphs.graph import main_graph

    assert "page_gate" not in main_graph.nodes
    edge_pairs = {(edge.source, edge.target) for edge in main_graph.get_graph().edges}
    assert ("report_extract_group", "validity_filter") in edge_pairs
    assert ("record_extract_group", "validity_filter") in edge_pairs
    assert ("entrust_basic_extract", "validity_filter") in edge_pairs
    assert "entrust_fetch" not in main_graph.nodes


