"""原始记录基础数据抽取提示词「先验注入」契约测试

背景：该节点把正则抽取到的仪器清单（`equipmentPrior`）注入提示词，模型只需"保留先验 + 补齐其余"。
若 `{{equipmentPrior}}` 占位符被误写成 `{{originTexts}}`，模板仍能正常渲染（空值），
但正则先验会静默丢失，因此这里显式校验占位符与渲染结果。
"""
import json
from pathlib import Path

from graphs.nodes._llm_helper import render_prompt

CFG_PATH = Path(__file__).resolve().parents[2] / "config" / "aux_structured_extract_llm_cfg.json"


def _load_cfg() -> dict:
    with CFG_PATH.open(encoding="utf-8") as fd:
        data: dict = json.load(fd)
    return data


def test_up_has_prior_placeholder_once() -> None:
    """用户提示词必须且只能有一个先验占位符、一个原文占位符"""
    up: str = _load_cfg()["up"]
    assert up.count("{{equipmentPrior}}") == 1
    assert up.count("{{fileText}}") == 1


def test_sp_documents_prior_rule() -> None:
    """系统提示词必须显式声明先验清单的保留/补齐规则"""
    sp: str = _load_cfg()["sp"]
    assert "equipmentPrior" in sp
    assert "先验" in sp


def test_prior_and_text_render_separately() -> None:
    """渲染后先验清单与原文各自出现一次，不互相替代"""
    up: str = _load_cfg()["up"]
    prior = "1. 仪器编号：ZDJC-IV-FJ0368；名称：混凝土回弹仪"
    body = "主要仪器设备名称及编号：混凝土回弹仪 编号ZDJC-IV-FJ0368"
    rendered = render_prompt(up, {"fileText": body, "fileName": "原始记录.pdf", "equipmentPrior": prior})
    assert prior in rendered
    assert rendered.count(body) == 1
