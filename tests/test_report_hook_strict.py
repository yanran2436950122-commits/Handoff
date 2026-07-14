"""Stop Hook 严格报告标记和忽略规则测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from handoff.codex_hook import process_stop_event
from handoff.errors import InvalidReportError
from handoff.report_parser import extract_handoff_report, has_handoff_report


def test_unstructured_stop_message_is_ignored() -> None:
    """验证普通 Stop 消息不会创建 Handoff 周期。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    output = process_stop_event(
        {
            "hook_event_name": "Stop",
            "cwd": ".",
            "last_assistant_message": "Implemented the change and tests pass.",
        }
    )
    assert output == {"continue": True}


def test_non_stop_event_is_ignored() -> None:
    """验证非 Stop Hook 事件直接忽略。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    output = process_stop_event(
        {"hook_event_name": "SessionStart", "last_assistant_message": "ignored"}
    )
    assert output == {"continue": True}


def test_partial_marker_is_rejected() -> None:
    """验证不完整 HANDOFF_REPORT 标记会被拒绝。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    message = '<!-- HANDOFF_REPORT_START -->\n{"summary": "x"}'
    assert has_handoff_report(message)
    with pytest.raises(InvalidReportError):
        extract_handoff_report(message)


def test_explicit_report_without_binding_returns_warning(tmp_path: Path) -> None:
    """验证显式报告在仓库未绑定时返回警告而不写入。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    output = process_stop_event(
        {
            "hook_event_name": "Stop",
            "cwd": str(repo),
            "last_assistant_message": (
                '<!-- HANDOFF_REPORT_START -->\n{"summary": "done"}\n<!-- HANDOFF_REPORT_END -->'
            ),
        }
    )
    assert output["continue"] is True
    assert "not initialized" in output["systemMessage"]
