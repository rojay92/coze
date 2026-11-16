"""LIMS 封面取数：报告编号缺失时的回填规则

LIMS 部分记录 data.reportCode 为空，但仍能按该编号命中记录：
- 取数成功且返回了其它封面字段、reportCode 为空 → 用查询入参回填；
- reportCode 有值 → 原样保留，不覆盖；
- 没有返回任何封面字段 → 仍按无数据处理（status=empty，不做回填）。
"""
import json
from typing import Any, Dict

import pytest

from graphs.nodes import _lims_system_helper as h


def _install_cover_runner(monkeypatch: pytest.MonkeyPatch, data_fields: Dict[str, Any]) -> None:
    """替换底层工作流调用，返回构造的封面响应"""

    def fake_run(workflow_id: str, parameters: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        cover = {
            "code": "00000",
            "errno": 0,
            "msg": "success",
            "requestId": "req-1",
            "data": data_fields,
        }
        return {"cover": json.dumps(cover, ensure_ascii=False)}

    monkeypatch.setattr(h, "run_coze_workflow", fake_run)


def test_cover_report_code_backfilled_from_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """其它封面字段有值、reportCode 为 null → 用查询入参回填"""
    _install_cover_runner(
        monkeypatch,
        {
            "reportCode": None,
            "engNameNew": "祁东县城湘江引水工程（第一标）工程优化设计及施工总承包工程",
            "entrustUnit": "湖南建投水利水电有限公司",
            "issueDate": "2026-10-09",
        },
    )
    h.clear_lims_cache()
    result = h.fetch_cover("BFJA103JC05260031", lims_env="prod")
    data: Dict[str, Any] = result["data"]
    assert result["status"] == "ok"
    assert data["reportCode"] == "BFJA103JC05260031"
    assert data["engNameNew"].startswith("祁东县城湘江引水工程")
    assert data["issueDate"] == "2026-10-09"


def test_cover_report_code_kept_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    """接口返回了报告编号 → 原样保留，不被查询入参覆盖"""
    _install_cover_runner(
        monkeypatch,
        {"reportCode": "LIMS-CODE-001", "engNameNew": "某工程"},
    )
    h.clear_lims_cache()
    result = h.fetch_cover("REQ-CODE-999", lims_env="prod")
    assert result["status"] == "ok"
    assert result["data"]["reportCode"] == "LIMS-CODE-001"


def test_cover_empty_data_does_not_backfill(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有返回任何封面字段 → status=empty，不回填报告编号"""
    _install_cover_runner(
        monkeypatch,
        {"reportCode": None, "engNameNew": None, "issueDate": ""},
    )
    h.clear_lims_cache()
    result = h.fetch_cover("BFJA103JC05260031", lims_env="prod")
    assert result["status"] == "empty"
    assert result["data"] == {}
