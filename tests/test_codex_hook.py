"""Codex Stop Hook 的报告提交集成测试。"""

import json
import subprocess
from pathlib import Path

from handoff.codex_hook import process_stop_event
from handoff.models import ProjectSpec
from handoff.project_config import write_project_binding
from handoff.service import HandoffService
from handoff.storage import SQLiteStore


def test_stop_hook_submits_report(tmp_path: Path) -> None:
    """验证 Stop Hook 能解析显式报告、补充 Git 信息并写入周期。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    service = HandoffService(SQLiteStore(tmp_path / "handoff.sqlite3"))
    service.initialize_project(
        ProjectSpec(project_id="demo", name="Demo", goal="Complete demo", repo_path=str(repo))
    )
    write_project_binding(repo, "demo")

    report = {
        "summary": "Implemented one change",
        "completed": ["change"],
        "tests": [{"command": "pytest", "outcome": "passed", "details": "ok"}],
        "phase": "foundation",
    }
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(repo),
        "session_id": "session-1",
        "turn_id": "turn-1",
        "model": "test-model",
        "last_assistant_message": (
            "<!-- HANDOFF_REPORT_START -->\n```json\n"
            + json.dumps(report)
            + "\n```\n<!-- HANDOFF_REPORT_END -->"
        ),
    }

    output = process_stop_event(payload, service)
    assert output["continue"] is True
    pending = service.get_pending_report("demo")
    assert pending and pending.report.summary == "Implemented one change"
    assert pending.report.git and pending.report.git.head
