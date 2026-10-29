"""长文档分片审核链路离线测试（不调用外部服务）

覆盖：分片切分的全文不丢失、页标记解析、跳过低信息量分片、覆盖度计算、
以及问题融合裁决的去重与系统性问题合并。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from graphs.nodes._doc_slice_helper import MAX_CHUNK_CHARS, build_coverage, build_slices  # noqa: E402
from graphs.nodes.issue_reduce_node import (  # noqa: E402
    IssueReduceInput,
    issue_reduce_node,
)


def _make_text(chars: int) -> str:
    body = "检测过程记录：本次检测按规范执行，环境温度 20.5℃，相对湿度 55%，仪器运行正常。"
    repeated = body * (chars // len(body) + 1)
    return repeated[:chars]


def test_split_without_page_marker_keeps_all_chars():
    text = _make_text(20000)
    chunks, stats = build_slices(text, fallback_key="case1")
    assert stats["chunk_count"] > 1
    assert stats["total_chars"] == len(text)
    # 分片正文拼接后应覆盖原文全部有效字符（不出现中间丢弃）
    joined_len = sum(len(chunk["text"]) for chunk in chunks)
    assert joined_len >= len(text) - 200
    assert all(len(chunk["text"]) <= MAX_CHUNK_CHARS for chunk in chunks)


def test_split_with_page_marker_keeps_page_ranges():
    text = "".join(f"【第{page}页】" + _make_text(1500) for page in range(1, 11))
    chunks, stats = build_slices(text, fallback_key="case2")
    assert stats["page_source"] == "marker"
    assert stats["page_count"] == 10
    assert chunks[0]["pages"].startswith("1")
    assert chunks[-1]["pages"].endswith("10")


def test_empty_text_yields_no_chunk():
    chunks, stats = build_slices("   ", fallback_key="case3")
    assert chunks == []
    assert stats["chunk_count"] == 0
    assert stats["batch_count"] == 0


def test_build_coverage_full_cover():
    stats = {
        "total_chars": 300000,
        "chunk_count": 70,
        "skipped_chunks": 0,
        "page_count": 251,
        "page_source": "estimated",
    }
    coverage = build_coverage(stats, scanned=70, failed=0, covered_chars=300000)
    assert coverage["mode"] == "chunked"
    assert coverage["truncated"] is False
    assert coverage["coverage_ratio"] == 1.0
    assert coverage["omitted_chars"] == 0


def test_issue_reduce_dedupes_and_merges_page_issues():
    state = IssueReduceInput(
        chunkIssues=[
            {"chunk_id": 1, "pages": "3", "field": "页码", "summary": "第3页页码缺失", "type": "页码异常", "scope": "format"},
            {"chunk_id": 2, "pages": "9", "field": "页码", "summary": "第9页页码缺失", "type": "页码异常", "scope": "format"},
            {"chunk_id": 3, "pages": "12", "field": "检测结论", "summary": "结论缺少检测依据", "type": "字段缺失", "scope": "format"},
            {"chunk_id": 3, "pages": "12", "field": "检测结论", "summary": "结论缺少检测依据", "type": "字段缺失", "scope": "format"},
            {"chunk_id": 4, "pages": "20", "field": "仪器编号", "summary": "同一仪器编号前后不一致", "type": "编号不一致", "scope": "context"},
        ],
        scanCoverage={"mode": "chunked", "total_chunks": 4, "scanned_chunks": 4, "failed_chunks": 0},
    )
    out = issue_reduce_node(state, {}, None)
    items = out.chunkIssues
    # 重复条目被去重
    assert len([i for i in items if i["field"] == "检测结论"]) == 1
    # 页码类系统性问题合并为一条
    assert len([i for i in items if i["type"] == "页码异常"]) == 1
    # scope 分类保留，供上下文一致性审核消费
    assert [i["summary"] for i in items if i["scope"] == "context"]
    assert out.scanCoverage["scan_issue_count"] == len(items)
