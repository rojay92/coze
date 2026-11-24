"""判定依据一致性审核「单侧多/少标准」回归用例（bug: 原始记录 2 条、报告 1 条被判一致）

根因两条：
1. `tools.std_basis.STD_CODE_RE` 用前缀白名单，漏掉 JT/T 等交通行业标准 → 两侧编号集合"假相等"，
   `basis_equal` 误判一致；
2. `_judg_payload` 在整体一致时把逐条明细的差异收敛成一条「一致」，掩盖了真实缺失。

用例覆盖：
1. 标准编号识别覆盖 JT/T、JTG/T、GBZ、JGJ/T 等前缀，且容忍编号内部空白（PDF 折行）；
2. `basis_equal` 对「一侧多出标准」明确判不一致并写明缺哪条；
3. `_judg_payload` 以原始记录为主侧：原始记录多一条 → 不通过 + 逐条明细；
   报告多一条 → 通过（报告侧多余不判定，2026-05 口径与仪器一致性审核对齐）；
4. 判定依据标签行折行时能续接抽取（否则原始记录侧会少抽一条）；
5. 抽取层 `_build_judg_standards` 能抽到 JT 类编号；
6. 两侧完全一致时仍判通过（回归）。
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes._field_assembler import _build_judg_standards
from graphs.nodes.rpt_standard_audit_node import _judg_payload
from tools.std_basis import basis_equal, extract_std_codes, judg_basis, judg_basis_from_text

# 复现用例：原始记录含 2 个判定依据（GB 8076-2008 + JT/T 523-2022），报告只有 GB 8076-2008
ORIGIN_JUDG = "GB 8076-2008；JT/T 523-2022"
REPORT_JUDG = "GB 8076-2008"


# ---------------------------------------------------------------- 编号识别
def test_extract_std_codes_supports_more_prefixes() -> None:
    assert extract_std_codes("JT/T 523-2022") == ["JT/T523-2022"]
    assert extract_std_codes("JTG/T 3650-2020") == ["JTG/T3650-2020"]
    assert extract_std_codes("GBZ 1-2010") == ["GBZ1-2010"]
    assert extract_std_codes("JGJ/T 23-2011") == ["JGJ/T23-2011"]
    assert extract_std_codes("GB 8076-2008、JT/T 523-2022") == ["GB8076-2008", "JT/T523-2022"]


def test_extract_std_codes_tolerates_wrapped_code() -> None:
    """PDF 折行会把编号断成「523-2 022」，仍应识别为一个编号"""
    assert extract_std_codes("JT/T 523-2 022") == ["JT/T523-2022"]


# ---------------------------------------------------------------- 比对结论
def test_basis_equal_reports_missing_standard() -> None:
    same, note = basis_equal(ORIGIN_JUDG, REPORT_JUDG)
    assert same is False
    assert "多出" in note
    assert "JT/T 523-2022" in note

    same_rev, note_rev = basis_equal(REPORT_JUDG, ORIGIN_JUDG)
    assert same_rev is False
    assert "JT/T 523-2022" in note_rev


# ---------------------------------------------------------------- 审核明细
def test_judg_payload_origin_has_extra_standard_fails() -> None:
    payload = _judg_payload(REPORT_JUDG, ORIGIN_JUDG)
    assert payload["itemStatus"] == "不通过"
    rows = payload["details"]
    assert len(rows) == 1
    assert rows[0]["subStatus"] == "不一致"
    assert rows[0]["rptReviewValue"] == ""
    assert "JT/T 523-2022" in rows[0]["originReviewValue"]
    assert "未标注" in rows[0]["summary"]


def test_judg_payload_report_has_extra_standard_passes() -> None:
    """报告侧多出的判定依据不判定、不计问题（2026-05 口径：以原始记录为主侧）"""
    payload = _judg_payload(ORIGIN_JUDG, REPORT_JUDG)
    assert payload["itemStatus"] == "通过"
    diff_rows = [row for row in payload["details"] if row["subStatus"] == "不一致"]
    assert diff_rows == []


def test_judg_payload_same_multi_standards_passes() -> None:
    """两侧都是同两条 → 逐条一致明细、通过（以原始记录侧为准全量列出）"""
    payload = _judg_payload(ORIGIN_JUDG, ORIGIN_JUDG)
    assert payload["itemStatus"] == "通过"
    assert [row["subStatus"] for row in payload["details"]] == ["一致", "一致"]
    assert [row["originReviewValue"] for row in payload["details"]] == ["GB 8076-2008", "JT/T 523-2022"]


def test_judg_payload_unrecognized_second_item_not_merged() -> None:
    """第二条不带编号（如纯名称）也不得被收敛成一致：明细有差异即不通过"""
    payload = _judg_payload("GB 8076-2008", "GB 8076-2008；混凝土外加剂匀质性试验方法")
    assert payload["itemStatus"] == "不通过"
    assert any(row["subStatus"] == "不一致" for row in payload["details"])


# ---------------------------------------------------------------- 文本兜底
def test_judg_basis_text_wrapped_lines() -> None:
    text = "判定依据：GB 8076-2008、\nJT/T 523-2022\n检测日期：2024年11月01日"
    assert judg_basis_from_text(text) == ["GB 8076-2008", "JT/T 523-2022"]
    assert judg_basis({}, text) == "GB 8076-2008；JT/T 523-2022"


def test_judg_basis_text_stops_at_next_field() -> None:
    text = "判定依据：GB 8076-2008\n检测日期：2024年11月01日"
    assert judg_basis_from_text(text) == ["GB 8076-2008"]


# ---------------------------------------------------------------- 抽取层候选
def test_build_judg_standards_extracts_jt_code() -> None:
    text = "判定依据：GB 8076-2008、JT/T 523-2022\n检测日期：2024年11月01日"
    codes = [item["code"] for item in _build_judg_standards(text)]
    assert "GB8076-2008" in codes
    assert "JT/T523-2022" in codes
