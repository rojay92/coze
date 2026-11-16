"""断点还原差异审计（P4 灰度工具）

用途：对一批真实文件分别以「还原关闭（旧行为）」与「还原开启（新行为）」抽取文本，
输出差异清单与还原位点，供灰度阶段人工过差异，确认：
  1. 差异只出现在断点处（编号/数值/段落被拼接）；
  2. 没有影响到页码、页眉页脚、错别字等依赖原文行结构的审核项。

用法：
    python -m tools.continuity_diff_audit --dir assets/mock --out /tmp/continuity_diff_audit.json
    python -m tools.continuity_diff_audit --dir assets/mock --limit-diff-lines 20

说明：扫描件需要 OCR（依赖 ctx），本工具只覆盖文本层 PDF 与 DOCX；扫描件请在灰度环境用完整流程验证。
"""
import argparse
import difflib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.file.file import File

RESTORE_SWITCHES: List[str] = [
    "CONTINUITY_RESTORE_PDF",
    "CONTINUITY_RESTORE_DOCX",
    "CONTINUITY_RESTORE_INLINE",
    "CONTINUITY_RESTORE_OCR",
    "CONTINUITY_RESTORE_PARAGRAPH",
    "CONTINUITY_RESTORE_COLUMN",
]
SUPPORTED_SUFFIX: List[str] = [".pdf", ".docx"]


def _set_switches(value: str) -> None:
    for name in RESTORE_SWITCHES:
        os.environ[name] = value


def _extract(path: Path) -> "tuple[str, List[Dict[str, Any]]]":
    """抽取单文件文本；返回 (文本, 还原位点)。抽取失败返回空串。"""
    # 延迟导入：确保开关先设置，再触发抽取逻辑
    from graphs.nodes._input_extract_helper import extract_file_text

    points: List[Dict[str, Any]] = []
    file_obj: File = File(url=str(path), file_type="document")
    try:
        text: str = extract_file_text(None, file_obj, restore_points=points)
    except Exception as exc:  # noqa: BLE001
        return "", [{"error": f"{type(exc).__name__}: {exc}"}]
    return text, points


def audit_file(path: Path, max_diff_lines: int) -> Dict[str, Any]:
    """对比单文件在还原关闭/开启下的抽取差异"""
    _set_switches("0")
    baseline_text, _ = _extract(path)
    _set_switches("1")
    restored_text, points = _extract(path)

    diff_lines: List[str] = [
        line
        for line in difflib.unified_diff(
            baseline_text.split("\n"),
            restored_text.split("\n"),
            fromfile="restore=off",
            tofile="restore=on",
            lineterm="",
            n=0,
        )
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]
    restored_values: List[str] = [str(point.get("restoredValue", "")) for point in points]
    # 灰度判定：所有新增行都能被「还原值」解释 → 判定为断点差异；否则需人工复核
    unexplained: List[str] = []
    for line in diff_lines:
        if not line.startswith("+"):
            continue
        body: str = line[1:]
        if not body.strip():
            # 续行合并后原位置保留空行（维持行索引/页码定位），空白差异不计入需复核
            continue
        if not any(value and value in body for value in restored_values):
            unexplained.append(line)

    return {
        "file": path.name,
        "baselineChars": len(baseline_text),
        "restoredChars": len(restored_text),
        "restorePoints": len([point for point in points if point.get("breakType")]),
        "points": points,
        "diffLineCount": len(diff_lines),
        "diffLines": diff_lines[:max_diff_lines],
        "unexplainedDiffLines": unexplained[:max_diff_lines],
        "verdict": "断点差异（通过）" if not unexplained else "需人工复核",
    }


def audit_dir(target: Path, max_diff_lines: int) -> Dict[str, Any]:
    """审计目录下全部受支持文件"""
    results: List[Dict[str, Any]] = []
    for path in sorted(target.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIX:
            continue
        results.append(audit_file(path, max_diff_lines))
    summary: Dict[str, Any] = {
        "total": len(results),
        "withRestorePoints": sum(1 for item in results if int(item.get("restorePoints", 0)) > 0),
        "needManualReview": sum(1 for item in results if item.get("verdict") == "需人工复核"),
        "results": results,
    }
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="断点还原差异审计（灰度用）")
    parser.add_argument("--dir", default="assets/mock", help="待审计目录")
    parser.add_argument("--out", default="/tmp/continuity_diff_audit.json", help="报告输出路径")
    parser.add_argument("--limit-diff-lines", type=int, default=20, help="每个文件最多保留的差异行数")
    args = parser.parse_args(argv)

    target: Path = Path(args.dir)
    if not target.exists():
        print(f"目录不存在: {target}")
        return 2
    summary: Dict[str, Any] = audit_dir(target, int(args.limit_diff_lines))
    out_path: Path = Path(args.out)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"审计文件数: {summary['total']}")
    print(f"触发还原的文件数: {summary['withRestorePoints']}")
    print(f"需人工复核: {summary['needManualReview']}")
    for item in summary["results"]:
        print(
            f"- {item['file']}: 还原点 {item['restorePoints']}，差异行 {item['diffLineCount']}，"
            f"判定 {item['verdict']}"
        )
    print(f"报告已写入: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
