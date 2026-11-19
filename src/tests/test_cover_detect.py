"""封面判定辅助（离线）：逐页打分、候选页择优、模型与规则互校裁决。"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from graphs.nodes._cover_detect_helper import (  # noqa: E402
    VERDICT_COVER,
    VERDICT_NOT_COVER,
    decide_verdict,
    detect_single_page_body,
    extract_head_fields,
    pick_candidates,
    rule_verdict,
    score_page,
    split_pages,
)

COVER_PAGE = (
    "检验检测报告\n"
    "报告编号：BG-2026-001\n"
    "工程名称：XX工程\n"
    "委托单位：XX公司\n"
    "检测单位：XX检测有限公司  CNAS"
)
EN_COVER_PAGE = (
    "Test Report\n"
    "Report No: RP-2024-001\n"
    "Client: XX Company\n"
    "Sample Name: Concrete Sample A"
)
TOC_PAGE = "目 录\n1 检测依据 ...... 1\n2 检测项目 ...... 3\n3 检测结论 ...... 8"
DECLARATION_PAGE = (
    "声 明\n"
    "本报告仅对本次检测样品负责，未经本机构书面批准不得部分复制。"
)
BODY_PAGE = (
    "检验检测报告\n"
    "报告编号：BG-2026-001\n"
    "工程名称：XX工程\n"
    "序号 检测项目 标准值 实测值 判定结果\n"
    "1 压实度 95.0 96.2 合格\n"
    "2 含水率 12.0 11.5 合格\n"
    "3 弯沉 30.0 28.7 合格\n"
    "4 平整度 3.0 2.8 合格\n"
    "5 厚度 20.0 20.4 合格\n"
    "6 强度 4.0 4.3 合格\n"
    "第2页 共10页"
)


def test_split_pages_keeps_head_before_first_marker() -> None:
    """首个页标记之前的内容不丢弃（部分抽取链路会把首页写在标记前）"""
    pages = split_pages("检验检测报告\n【第1页】\n正文\n【第2页】\n正文2")
    assert [p[0] for p in pages] == [0, 1, 2]
    assert not split_pages("")
    assert split_pages("无页标记全文") == [(1, "无页标记全文")]


def test_rule_verdict_distinguishes_cover_and_body_pages() -> None:
    """封面页判 cover；目录/声明/正文数据页判 not_cover（原来靠 ≥2 条特征会被误判为封面）"""
    assert rule_verdict(score_page(1, COVER_PAGE)) == VERDICT_COVER
    assert rule_verdict(score_page(1, TOC_PAGE)) == VERDICT_NOT_COVER
    assert rule_verdict(score_page(1, DECLARATION_PAGE)) == VERDICT_NOT_COVER
    assert rule_verdict(score_page(2, BODY_PAGE)) == VERDICT_NOT_COVER


def test_body_page_negatives_are_recorded() -> None:
    """正文页必须给出可解释的反向证据，便于人工回溯误判"""
    scored = score_page(2, BODY_PAGE)
    negatives = scored["negatives"]
    assert any("数据表" in item for item in negatives)
    assert any("页码" in item for item in negatives)


def test_pick_candidates_prefers_cover_page_after_declaration() -> None:
    """声明页排在封面之前时，候选页首项必须是封面页（避免首 3000 字盲判成「无封面」）"""
    text = f"【第1页】\n{DECLARATION_PAGE}\n【第2页】\n{COVER_PAGE}\n【第3页】\n{BODY_PAGE}"
    picked = pick_candidates(text)
    candidates = picked["candidates"]
    assert picked["pageCount"] == 3
    assert candidates[0]["page"] == 2
    assert rule_verdict(candidates[0]) == VERDICT_COVER
    assert "检验检测报告" in candidates[0]["text"]


def test_english_cover_page_is_recognized() -> None:
    """中英双语/英文封面同样命中标题与编号证据（避免只认中文而退回纯模型盲判）"""
    scored = score_page(1, EN_COVER_PAGE)
    assert rule_verdict(scored) == VERDICT_COVER
    assert any("标题" in item for item in scored["positives"])


def test_decide_verdict_triggers_recheck_on_conflict() -> None:
    """模型与规则冲突时触发复核；规则明确反对且无候选页时保留模型结论"""
    assert decide_verdict(True, 3, VERDICT_NOT_COVER, 0, True)["action"] == "recheck"
    assert decide_verdict(True, 3, VERDICT_NOT_COVER, 0, False)["action"] == "accept_yes"
    assert decide_verdict(False, 0, VERDICT_COVER, 7, True)["action"] == "recheck"
    assert decide_verdict(False, 0, "uncertain", 3, True)["action"] == "recheck"
    assert decide_verdict(False, 0, "uncertain", 1, True)["action"] == "accept_no"
    assert decide_verdict(True, 5, VERDICT_COVER, 7, True)["action"] == "accept_yes"
    assert decide_verdict(True, 0, "uncertain", 1, True)["action"] == "recheck"


def test_decide_verdict_accepts_no_cover_without_alternative() -> None:
    """无更多候选页时：规则证据再强也不再翻转结论，一律接受「无封面」"""
    assert decide_verdict(False, 0, VERDICT_COVER, 7, False)["action"] == "accept_no"
    assert decide_verdict(False, 0, VERDICT_COVER, 4, False)["action"] == "accept_no"


def test_extract_head_fields_stops_at_body_section() -> None:
    """文首标题块回填：命中章节标记即停，不把正文同名值当成封面字段"""
    head = (
        "建设工程质量检测报告\n"
        "报告编号：BG20230710001\n"
        "工程名称：XX市人民医院门诊楼改扩建工程\n"
        "委托单位：XX市建设投资集团有限公司\n"
        "检测机构：XX省建设工程质量检测中心\n"
        "报告日期：2023年07月10日\n"
        "一、工程概况\n"
        "工程名称：正文里的另一个工程名"
    )
    fields = extract_head_fields(head)
    assert fields["reportNo"] == "BG20230710001"
    assert fields["engName"] == "XX市人民医院门诊楼改扩建工程"
    assert fields["entrustUnit"] == "XX市建设投资集团有限公司"
    assert fields["testUnit"] == "XX省建设工程质量检测中心"
    assert fields["issueDate"] == "2023年07月10日"
    assert extract_head_fields("无字段正文") == {}


def test_no_page_marker_long_doc_is_sliced_to_head_block() -> None:
    """无页标记（docx/页脚无页码）长文档：候选片段只取标题块，不把正文带进模型

    回归背景：整份文档被当成一页时，前 3000 字必然混入「检测过程记录/检测结论」，
    命中提示词反向特征 R5 → 真实封面被判成正文页（实测 40/120 页报告均为「无封面、0 字段」）。
    """
    text = (
        "混凝土结构实体强度检测报告\n"
        "报告编号：BG20241101007\n"
        "委托单位：东江市城市建设投资有限公司\n"
        "检测单位：东江市建设工程质量检测中心有限公司\n"
        "工程名称：东江市滨江路综合管廊二期工程\n"
        "检测日期：2024年11月01日\n"
        "检测依据：《回弹法检测混凝土抗压强度技术规程》JGJ/T 23-2011\n"
        "检测结论：所检构件混凝土强度推定值均满足设计要求。\n"
        "第1部分 检测过程记录\n"
        "按检测方案在北侧楼板构件开展强度检测，实测平均回弹值30.8，碳化深度1.0毫米。\n"
    )
    picked = pick_candidates(text)
    candidate = picked["candidates"][0]
    assert picked["headSliced"] is True
    assert "第1部分" not in candidate["text"]
    assert "实测平均回弹值" not in candidate["text"]
    assert "报告编号：BG20241101007" in candidate["text"]
    # 标题带业务前缀（「混凝土结构实体强度检测报告」）也应识别为独立标题行
    assert candidate["title"] is True
    assert rule_verdict(candidate) == VERDICT_COVER
    assert extract_head_fields(text)["engName"] == "东江市滨江路综合管廊二期工程"


def test_english_cover_fields_backfilled() -> None:
    """英文封面（无页标记）同样能规则回填字段，避免「判有封面但零字段」使审核空转"""
    text = (
        "Test Report\n"
        "Report No: RP-2024-001\n"
        "Entrust No: EN-2024-001\n"
        "Sample: Concrete Sample A\n"
        "Client: XX Company\n"
        "Project Name: XX Tunnel Project\n"
        "Testing Unit: XX Testing Center\n"
        "Issue Date: 2024-03-08\n"
    )
    fields = extract_head_fields(text)
    assert fields["reportNo"] == "RP-2024-001"
    assert fields["sampleName"] == "Concrete Sample A"
    assert fields["entrustUnit"] == "XX Company"
    assert fields["engName"] == "XX Tunnel Project"
    assert fields["testUnit"] == "XX Testing Center"
    assert fields["issueDate"] == "2024-03-08"


SINGLE_PAGE_REPORT = (
    "【第1页】\n"
    "检验检测报告\n"
    "报告编号：BGLQ07241101\n"
    "工程名称：XX市政道路工程\n"
    "委托单位：XX建设投资有限公司\n"
    "检测单位：XX建设工程质量检测中心  CMA\n"
    "样品名称：混凝土试块\n"
    "序号 检测项目 标准值 实测值 判定结果\n"
    "1 抗压强度 30.0 32.5 合格\n"
    "2 抗压强度 30.0 31.8 合格\n"
    "3 抗压强度 30.0 33.1 合格\n"
    "4 抗压强度 30.0 30.9 合格\n"
    "5 抗压强度 30.0 32.2 合格\n"
    "6 抗压强度 30.0 31.4 合格\n"
    "检测结论：所检 6 组混凝土试块抗压强度均满足设计要求。\n"
    "签发日期：2024年05月24日\n"
)


def test_single_page_marker_doc_is_not_head_sliced() -> None:
    """单页 PDF（只有一个【第1页】标记）不能被当成「无页标记文档」截成标题块"""
    picked = pick_candidates(SINGLE_PAGE_REPORT)
    assert picked["hasPageMarker"] is True
    assert picked["pageCount"] == 1
    assert picked["headSliced"] is False
    candidate = picked["candidates"][0]
    # 整页内容（含数据表与结论）必须完整进入候选片段，而不是只剩标题块
    assert "抗压强度" in candidate["text"]
    assert "检测结论" in candidate["text"]


def test_single_page_report_detected_as_body() -> None:
    """单页即整份报告：含正文证据时判无独立封面页，短路封面审核"""
    picked = pick_candidates(SINGLE_PAGE_REPORT)
    reason = detect_single_page_body(picked)
    assert "无独立封面页" in reason


def test_single_page_pure_cover_not_treated_as_body() -> None:
    """单页但内容只是封面（短文本、无数据表/页码）时仍按封面处理"""
    text = f"【第1页】\n{COVER_PAGE}"
    picked = pick_candidates(text)
    assert picked["pageCount"] == 1
    assert detect_single_page_body(picked) == ""
    assert rule_verdict(picked["candidates"][0]) == VERDICT_COVER


def test_multi_page_doc_not_affected_by_single_page_guard() -> None:
    """多页报告不走单页短路，仍按原逐页择优逻辑判定"""
    text = f"【第1页】\n{COVER_PAGE}\n【第2页】\n{BODY_PAGE}"
    picked = pick_candidates(text)
    assert picked["pageCount"] == 2
    assert detect_single_page_body(picked) == ""


def test_single_page_long_table_report_detected_by_length() -> None:
    """表格类单页报告（文本多列拼接、字面证据不明显）用页文本长度兜底判整份报告"""
    sentence = "本次检测范围包括混凝土结构实体强度、钢筋保护层厚度与楼板厚度等。\n"
    text = "【第1页】\n报告编号：BGLQ07241101\n" + sentence * 45
    picked = pick_candidates(text)
    assert picked["pageCount"] == 1
    reason = detect_single_page_body(picked)
    assert "无独立封面页" in reason
    assert "字" in reason


