"""原始记录仪器清单抽取辅助单测：正则先验、去重与清单合并"""
from graphs.nodes._equipment_extract_helper import (
    clean_name,
    dedup_pairs,
    merge_equipment,
    prior_text,
    regex_extract,
    strip_dangling_brackets,
    to_equipment_codes,
    to_equipment_list,
)


def test_regex_extract_anchor_form() -> None:
    text = (
        "5 检测过程\n"
        "5.1 主要仪器设备名称及编号：混凝土回弹仪 编号 ZDJC-IV-FJ0368；"
        "压力试验机 编号 ZDJC-III-YL0012；天平 编号 ZDJC-2020-TP0033。\n"
        "5.2 检测日期：2023-07-15\n"
    )
    items = dedup_pairs(regex_extract(text))
    assert [it["no"] for it in items] == [
        "ZDJC-IV-FJ0368",
        "ZDJC-III-YL0012",
        "ZDJC-2020-TP0033",
    ]
    # 名称尾部字段标签被清理
    assert items[0]["name"] == "混凝土回弹仪"
    assert items[1]["name"] == "压力试验机"


def test_regex_extract_table_cell_form() -> None:
    text = "| 仪器型号 | ZBL-S260 | 仪器编号 | ZDJC-1999 |\n| 仪器型号 | HT-225 | 仪器编号 | ZDJC-3389 |"
    codes = [it["no"] for it in dedup_pairs(regex_extract(text))]
    assert codes == ["ZDJC-1999", "ZDJC-3389"]


def test_merge_keeps_regex_code_and_drops_extra_fields() -> None:
    regex_items = [{"name": "", "no": "ZDJC-1999"}, {"name": "回弹仪", "no": "ZDJC-3389"}]
    model_items = [
        {"name": "数显回弹仪", "model": "HT-225", "no": "ZDJC-1999"},
        {"name": "回弹仪", "no": "ZDJC-3389"},
        {"name": "新增仪器", "no": "YQ-0012"},
    ]
    merged = merge_equipment(regex_items, model_items)
    by_no = {it["no"]: it for it in merged}
    assert list(by_no) == ["ZDJC-1999", "ZDJC-3389", "YQ-0012"]
    # 先验编号原样保留，名称由模型补全
    assert by_no["ZDJC-1999"]["name"] == "数显回弹仪"
    # 型号等额外属性一律不保留，输出仅 name/no
    assert set(by_no["ZDJC-1999"]) == {"name", "no"}
    # 先验已有名称不被模型覆盖
    assert by_no["ZDJC-3389"]["name"] == "回弹仪"
    assert all(set(it) == {"name", "no"} for it in merged)


def test_merge_dedup_by_normalized_code() -> None:
    merged = merge_equipment(
        [{"name": "回弹仪", "no": "ZDJC-IV-FJ0368"}],
        [{"name": "回弹仪", "no": "ZDJC-IV—FJ0368"}],
    )
    assert len(merged) == 1
    assert to_equipment_codes(merged) == ["ZDJC-IV-FJ0368"]
    assert to_equipment_list(merged) == [{"name": "回弹仪", "no": "ZDJC-IV-FJ0368"}]


def test_prior_text_empty_and_non_empty() -> None:
    assert "正则未抽到仪器" in prior_text([])
    text = prior_text([{"name": "回弹仪", "no": "ZDJC-1999"}])
    assert "ZDJC-1999" in text
    assert "回弹仪" in text


def test_regex_extract_strips_dangling_bracket_before_code() -> None:
    """「名称（编号）」形态下名称尾部不得残留孤立左括号"""
    text = "主要仪器设备名称及编号\n电脑全自动水泥抗折抗压试验机（ZDJC-4376）、标准恒温恒湿养护箱（ZDJC-4377）"
    items = dedup_pairs(regex_extract(text))
    assert [it["name"] for it in items] == ["电脑全自动水泥抗折抗压试验机", "标准恒温恒湿养护箱"]
    assert [it["no"] for it in items] == ["ZDJC-4376", "ZDJC-4377"]


def test_clean_name_and_merge_drop_dangling_bracket() -> None:
    assert clean_name("电脑全自动水泥抗折抗压试验机（") == "电脑全自动水泥抗折抗压试验机"
    # 成对括注不受影响
    assert clean_name("压力试验机（数显）") == "压力试验机（数显）"
    # 模型侧同样清洗：
    merged = merge_equipment([], [{"name": "养护箱（", "no": "ZDJC-4377"}])
    assert merged == [{"name": "养护箱", "no": "ZDJC-4377"}]


def test_strip_dangling_brackets_rules() -> None:
    assert strip_dangling_brackets("试验机（") == "试验机"
    assert strip_dangling_brackets("（试验机") == "试验机"
    assert strip_dangling_brackets("试验机）") == "试验机"
    assert strip_dangling_brackets("（（试验机（") == "试验机"
    assert strip_dangling_brackets("压力试验机（数显）") == "压力试验机（数显）"
    assert strip_dangling_brackets("（压力试验机）") == "（压力试验机）"
    assert strip_dangling_brackets("") == ""


def test_regex_extract_strips_residual_label_prefix() -> None:
    """「主要仪器设备名称及编号」被 PDF 文本层拆行后，残片「称及编号」不得并入仪器名称"""
    cases = [
        "主要仪器设备名称及编号 | 称及编号 水泥胶砂搅拌机（ZDJC-4550）",
        "主要仪器设备名称及编号\n名称及编号 水泥胶砂搅拌机（ZDJC-4550）",
        "主要仪器设备 名称及编号 称及编号 水泥胶砂搅拌机（ZDJC-4550）",
        "主要仪器设备名称及编号\n称及编号\n水泥胶砂搅拌机（ZDJC-4550）",
    ]
    for text in cases:
        assert dedup_pairs(regex_extract(text)) == [
            {"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"}
        ]
    # 残片夹在多台仪器中间时：既不污染名称，也不得截断后续仪器
    items = dedup_pairs(
        regex_extract(
            "主要仪器设备名称及编号：\n"
            "称及编号 水泥胶砂搅拌机（ZDJC-4550）、称及编号 水泥净浆搅拌机（ZDJC-4551）"
        )
    )
    assert items == [
        {"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"},
        {"name": "水泥净浆搅拌机", "no": "ZDJC-4551"},
    ]


def test_merge_lets_clean_model_name_override_residual_regex_name() -> None:
    # 正则先验带栏目标签残片（脏名）→ 模型干净名可以覆盖
    assert merge_equipment(
        [{"name": "称及编号 水泥胶砂搅拌机", "no": "ZDJC-4550"}],
        [{"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"}],
    ) == [{"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"}]
    # 正则名本身干净时不被模型覆盖（保持既有契约）
    assert merge_equipment(
        [{"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"}],
        [{"name": "水泥胶砂搅拌机（数显）", "no": "ZDJC-4550"}],
    ) == [{"name": "水泥胶砂搅拌机", "no": "ZDJC-4550"}]
    # 模型侧脏名同样在出口清理
    assert merge_equipment(
        [], [{"name": "名称及编号 水泥净浆搅拌机", "no": "ZDJC-4551"}]
    ) == [{"name": "水泥净浆搅拌机", "no": "ZDJC-4551"}]
