"""编号抽取兜底链路测试：文首标题块（封面区）规则兜底 + 汇聚节点「编号抽取 > 封面 > 报告基础数据」优先级合并"""
from graphs.nodes.number_extract_node import _head_number_values
from graphs.nodes.report_extract_group_node import _merge_numbers_by_priority
from graphs.state import ReportExtractGroupInput

COVER_TEXT: str = """检测报告
报告编号：BSLB545-GCS020-260001
委托单号：WSLB545-GCS-260003
任务单号：RSLB545-GCS020-260003-1
样品编号：YSLB545-GCS020-260003-1
检测结论：合格
"""


def _state(report_no: str = "", entrust_no: str = "", task_no: str = "", sample_no: str = "",
           cover: dict | None = None, report: dict | None = None) -> ReportExtractGroupInput:
    return ReportExtractGroupInput(
        reportNo=report_no,
        entrustNo=entrust_no,
        taskNo=task_no,
        sampleNo=sample_no,
        coverData=cover if cover is not None else {},
        reportData=report if report is not None else {},
    )


def test_head_number_values_covers_four_kinds() -> None:
    """文首标题块能按「标签:值」取到四类编号（含委托单号/任务单号两种写法）"""
    values: dict = _head_number_values(COVER_TEXT)
    assert values["reportNo"] == "BSLB545-GCS020-260001"
    assert values["entrustNo"] == "WSLB545-GCS-260003"
    assert values["taskNo"] == "RSLB545-GCS020-260003-1"
    assert values["sampleNo"] == "YSLB545-GCS020-260003-1"


def test_head_number_values_requires_colon() -> None:
    """无「标签:值」结构时不取值（留给模型兜底，禁止猜）"""
    assert _head_number_values("报告编号 BSLB545-GCS020-260001") == {}


def test_merge_numbers_cover_fills_empty_primary() -> None:
    """编号抽取为空时用封面兜底（封面标签:值能抽到、编号抽取漏抽的场景）"""
    merged: dict
    sources: dict
    merged, sources = _merge_numbers_by_priority(
        _state(cover={"isCover": True, "reportNo": "BSLB545-GCS020-260001"})
    )
    assert merged["reportNo"] == "BSLB545-GCS020-260001"
    assert sources["reportNo"] == "封面"


def test_merge_numbers_primary_wins_over_cover() -> None:
    """编号抽取有值时优先，封面同名字段不覆盖"""
    merged, sources = _merge_numbers_by_priority(
        _state(report_no="RP001", cover={"isCover": True, "reportNo": "RP002"})
    )
    assert merged["reportNo"] == "RP001"
    assert sources["reportNo"] == "编号抽取"


def test_merge_numbers_report_data_as_last_resort() -> None:
    """编号抽取与封面都没有时，用报告基础数据（正文）兜底；封面未判定为封面时封面值不参与"""
    merged, sources = _merge_numbers_by_priority(
        _state(
            cover={"isCover": False, "reportNo": "SHOULD_NOT_BE_USED"},
            report={"reportNo": "RP_TEXT", "taskNo": "TEXT_TASK"},
        )
    )
    assert merged["reportNo"] == "RP_TEXT"
    assert sources["reportNo"] == "报告基础数据"
    assert merged["taskNo"] == "TEXT_TASK"
    assert merged["sampleNo"] == ""
    assert sources["sampleNo"] == "无"
