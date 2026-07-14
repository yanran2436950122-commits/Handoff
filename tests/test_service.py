"""Handoff 基础服务状态机与幂等测试。"""

from pathlib import Path

import pytest

from handoff.errors import InvalidTransitionError
from handoff.models import IterationReport, NextPrompt, ProjectSpec
from handoff.service import HandoffService
from handoff.storage import SQLiteStore


def make_service(tmp_path: Path) -> HandoffService:
    """使用临时目录创建隔离数据库的 HandoffService。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        使用临时 SQLite 数据库的 HandoffService。
    """
    return HandoffService(SQLiteStore(tmp_path / "handoff.sqlite3"))


def make_project(tmp_path: Path) -> ProjectSpec:
    """创建测试服务并初始化一个基础项目。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        HandoffService 与已保存 ProjectSpec 的二元组。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    return ProjectSpec(
        project_id="demo",
        name="Demo",
        goal="Ship the defined demo",
        repo_path=str(repo),
    )


def test_full_cycle_state_machine(tmp_path: Path) -> None:
    """验证报告、发布、领取的基础周期状态流转。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    service.initialize_project(make_project(tmp_path))

    cycle = service.submit_report(
        "demo",
        IterationReport(summary="Foundation complete"),
        idempotency_key="turn-1",
    )
    assert cycle.sequence == 1
    assert cycle.status == "awaiting_plan"

    pending = service.get_pending_report("demo")
    assert pending and pending.cycle_id == cycle.cycle_id

    prompt = NextPrompt(
        objective="Add an integration test",
        prompt="Add one integration test for the state transition and run pytest.",
        phase="validation",
        acceptance_criteria=["The integration test passes"],
        required_checks=["pytest -q"],
    )
    ready = service.publish_next_prompt(cycle.cycle_id, prompt)
    assert ready.status == "prompt_ready"

    claimed = service.claim_next_prompt("demo")
    assert claimed and claimed.status == "prompt_delivered"
    assert claimed.next_prompt and claimed.next_prompt.objective == "Add an integration test"
    assert service.claim_next_prompt("demo") is None


def test_report_submission_is_idempotent(tmp_path: Path) -> None:
    """验证同一幂等键和相同报告返回原周期。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    service.initialize_project(make_project(tmp_path))
    report = IterationReport(summary="Same turn")

    first = service.submit_report("demo", report, idempotency_key="turn-1")
    second = service.submit_report("demo", report, idempotency_key="turn-1")

    assert first.cycle_id == second.cycle_id
    assert service.status("demo").latest_cycle.sequence == 1


def test_cannot_publish_prompt_twice(tmp_path: Path) -> None:
    """验证同一周期不能重复发布提示。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    service.initialize_project(make_project(tmp_path))
    cycle = service.submit_report("demo", IterationReport(summary="Done"))
    prompt = NextPrompt(
        objective="Verify",
        prompt="Run verification.",
        phase="validation",
        acceptance_criteria=["Checks pass"],
    )
    service.publish_next_prompt(cycle.cycle_id, prompt)

    with pytest.raises(InvalidTransitionError):
        service.publish_next_prompt(cycle.cycle_id, prompt)
