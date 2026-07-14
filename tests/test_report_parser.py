"""报告解析器的结构化与回退行为测试。"""

from handoff.report_parser import parse_handoff_report


def test_parse_structured_report_block() -> None:
    """验证显式 JSON 报告区块被解析为 IterationReport。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    message = """
Done.
<!-- HANDOFF_REPORT_START -->
```json
{
  "summary": "Implemented the command",
  "completed": ["command"],
  "tests": [{"command": "pytest", "outcome": "passed", "details": "1 passed"}],
  "phase": "foundation"
}
```
<!-- HANDOFF_REPORT_END -->
"""
    report = parse_handoff_report(message)
    assert report.summary == "Implemented the command"
    assert report.tests[0].outcome == "passed"
    assert report.phase == "foundation"


def test_fallback_keeps_unstructured_message() -> None:
    """验证宽松解析器会保留无法结构化解析的普通文本。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    report = parse_handoff_report("Changed two files but could not run tests.")
    assert report.summary.startswith("Changed two files")
    assert report.metadata["parser"] == "fallback"
