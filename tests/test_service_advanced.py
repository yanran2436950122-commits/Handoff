"""Handoff 并发、迁移、终态和约束高级测试。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from handoff.errors import (
    ActiveCycleError,
    IdempotencyConflictError,
    InvalidTransitionError,
    ProjectInactiveError,
    ProjectRepositoryMismatchError,
    RepositoryAlreadyBoundError,
)
from handoff.models import (
    CycleResolution,
    IterationReport,
    NextPrompt,
    ProjectSpec,
    ProjectState,
    ResolutionOutcome,
    WorkflowAction,
)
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


def initialize(service: HandoffService, tmp_path: Path, project_id: str = "demo") -> ProjectSpec:
    """在给定服务中初始化一个可配置 ID 的测试项目。

    输入：
        service：测试输入或夹具参数；tmp_path：测试输入或夹具参数；project_id：测试输入或夹具参数。
    输出：
        已保存的 ProjectSpec。
    """
    repo = tmp_path / project_id
    repo.mkdir(exist_ok=True)
    return service.initialize_project(
        ProjectSpec(
            project_id=project_id,
            name=project_id.title(),
            goal="Deliver the bounded project and stop",
            repo_path=str(repo),
        )
    )


def prompt(phase: str = "validation") -> NextPrompt:
    """构造符合协议的测试 NextPrompt。

    输入：
        phase：测试输入或夹具参数。
    输出：
        可用于发布的 NextPrompt。
    """
    return NextPrompt(
        objective="Verify the vertical slice",
        prompt="Run focused verification and fix only failures in the bounded slice.",
        phase=phase,
        acceptance_criteria=["All focused checks pass"],
        required_checks=["pytest -q"],
    )


def test_status_actions_cover_full_active_loop(tmp_path: Path) -> None:
    """验证活动循环各阶段推导正确的下一动作。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    assert service.status("demo").action_required == WorkflowAction.BOOTSTRAP_REPORT

    cycle = service.submit_report("demo", IterationReport(summary="Bootstrap complete"))
    assert service.status("demo").action_required == WorkflowAction.PLAN_REPORT

    service.publish_next_prompt(cycle.cycle_id, prompt())
    assert service.status("demo").action_required == WorkflowAction.CLAIM_PROMPT

    service.claim_next_prompt("demo")
    assert service.status("demo").action_required == WorkflowAction.EXECUTE_PROMPT

    service.submit_report("demo", IterationReport(summary="Verification complete"))
    assert service.status("demo").action_required == WorkflowAction.PLAN_REPORT


def test_project_has_only_one_planning_or_ready_cycle(tmp_path: Path) -> None:
    """验证每个项目最多一个待规划或待领取周期。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    cycle = service.submit_report("demo", IterationReport(summary="First"))

    with pytest.raises(ActiveCycleError):
        service.submit_report("demo", IterationReport(summary="Second"))

    service.publish_next_prompt(cycle.cycle_id, prompt())
    with pytest.raises(ActiveCycleError):
        service.submit_report("demo", IterationReport(summary="Still too early"))

    service.claim_next_prompt("demo")
    second = service.submit_report("demo", IterationReport(summary="Now allowed"))
    assert second.sequence == 2


def test_concurrent_report_submission_allows_exactly_one(tmp_path: Path) -> None:
    """验证并发提交中只有一个报告成功创建活动周期。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)

    def submit(index: int) -> str:
        """并发提交一份带索引摘要的报告并归一化返回结果。

        输入：
            index：用于区分报告的整数。
        输出：
            成功时返回 created:<cycle_id>，活动周期冲突时返回 blocked。
        """
        try:
            cycle = service.submit_report("demo", IterationReport(summary=f"report-{index}"))
            return f"created:{cycle.cycle_id}"
        except ActiveCycleError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))

    assert sum(value.startswith("created:") for value in results) == 1
    assert results.count("blocked") == 7
    assert len(service.list_cycles("demo")) == 1


def test_idempotency_key_rejects_different_payload(tmp_path: Path) -> None:
    """验证同一幂等键对应不同报告时抛出冲突。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    service.submit_report("demo", IterationReport(summary="Original"), idempotency_key="turn-1")

    with pytest.raises(IdempotencyConflictError):
        service.submit_report(
            "demo", IterationReport(summary="Different"), idempotency_key="turn-1"
        )


def test_complete_resolution_closes_project_and_requires_evidence(tmp_path: Path) -> None:
    """验证完成决议需要证据并关闭项目。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    cycle = service.submit_report("demo", IterationReport(summary="Release checks pass"))

    with pytest.raises(ValidationError):
        CycleResolution(
            outcome=ResolutionOutcome.COMPLETE,
            summary="Done",
            evidence=[],
        )

    resolved = service.resolve_cycle(
        cycle.cycle_id,
        CycleResolution(
            outcome=ResolutionOutcome.COMPLETE,
            summary="Goal met",
            evidence=["pytest -q: passed", "package build: passed"],
        ),
    )
    assert resolved.status == "closed"
    status = service.status("demo")
    assert status.project.state == ProjectState.COMPLETED
    assert status.action_required == WorkflowAction.PROJECT_COMPLETE

    with pytest.raises(ProjectInactiveError):
        service.submit_report("demo", IterationReport(summary="Extra roadmap work"))


def test_blocked_project_can_resume_but_completed_project_cannot(tmp_path: Path) -> None:
    """验证阻塞项目可恢复而完成项目不可恢复。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    cycle = service.submit_report("demo", IterationReport(summary="Credential unavailable"))
    service.resolve_cycle(
        cycle.cycle_id,
        CycleResolution(
            outcome=ResolutionOutcome.BLOCKED,
            summary="Needs a signing credential",
            questions=["Provide the release signing credential"],
        ),
    )
    assert service.status("demo").action_required == WorkflowAction.PROJECT_BLOCKED

    resumed = service.resume_project("demo", "Credential is now available")
    assert resumed.state == ProjectState.ACTIVE
    assert service.status("demo").action_required == WorkflowAction.BOOTSTRAP_REPORT

    with pytest.raises(InvalidTransitionError):
        service.resume_project("demo", "Already active")


def test_events_capture_state_changes(tmp_path: Path) -> None:
    """验证关键状态变化会产生审计事件。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    initialize(service, tmp_path)
    cycle = service.submit_report("demo", IterationReport(summary="Done"))
    service.publish_next_prompt(cycle.cycle_id, prompt())
    service.claim_next_prompt("demo")

    events = service.list_events("demo")
    event_types = [event.event_type for event in events]
    assert event_types[:3] == ["prompt_delivered", "prompt_published", "report_submitted"]
    assert "project_upserted" in event_types


def test_repository_can_only_be_bound_to_one_project(tmp_path: Path) -> None:
    """验证一个仓库只能绑定一个项目。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    service.initialize_project(
        ProjectSpec(project_id="one", name="One", goal="One", repo_path=str(repo))
    )

    with pytest.raises(RepositoryAlreadyBoundError):
        service.initialize_project(
            ProjectSpec(project_id="two", name="Two", goal="Two", repo_path=str(repo))
        )


def test_prompt_phase_must_exist_in_project_path(tmp_path: Path) -> None:
    """验证下一提示阶段必须存在于项目开发路径。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    service.initialize_project(
        ProjectSpec(
            project_id="demo",
            name="Demo",
            goal="Demo",
            repo_path=str(repo),
            development_path={"phases": ["foundation"], "rules": ["Stay bounded"]},
        )
    )
    cycle = service.submit_report("demo", IterationReport(summary="Foundation"))

    with pytest.raises(InvalidTransitionError):
        service.publish_next_prompt(cycle.cycle_id, prompt("release"))


def test_old_database_is_migrated_in_place(tmp_path: Path) -> None:
    """验证旧数据库缺失列会原地迁移。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    db = tmp_path / "old.sqlite3"
    repo = tmp_path / "repo"
    repo.mkdir()
    spec = ProjectSpec(project_id="demo", name="Demo", goal="Demo", repo_path=str(repo))
    with sqlite3.connect(db) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (
                project_id TEXT PRIMARY KEY,
                spec_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE cycles (
                cycle_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                status TEXT NOT NULL,
                report_json TEXT NOT NULL,
                prompt_json TEXT,
                idempotency_key TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                prompt_delivered_at TEXT,
                UNIQUE(project_id, sequence),
                UNIQUE(project_id, idempotency_key)
            );
            """
        )
        now = spec.created_at.isoformat()
        connection.execute(
            "INSERT INTO projects VALUES (?, ?, ?, ?)",
            (spec.project_id, spec.model_dump_json(), now, now),
        )

    store = SQLiteStore(db)
    with sqlite3.connect(db) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(cycles)")}
    assert "resolution_json" in columns
    assert store.get_project("demo").project_id == "demo"


def test_existing_project_cannot_move_repositories_or_replace_path(tmp_path: Path) -> None:
    """验证既有项目不能迁移或替换仓库路径。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    original = initialize(service, tmp_path)
    other_repo = tmp_path / "other"
    other_repo.mkdir()

    with pytest.raises(ProjectRepositoryMismatchError):
        service.initialize_project(
            ProjectSpec(
                project_id="demo",
                name="Updated",
                goal="Updated",
                repo_path=str(other_repo),
            )
        )

    stored = service.get_project("demo")
    assert stored.repo_path == original.repo_path


def test_existing_project_preserves_configured_development_path(tmp_path: Path) -> None:
    """验证更新既有项目时保留已配置开发路径。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    service = make_service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    service.initialize_project(
        ProjectSpec(
            project_id="demo",
            name="Demo",
            goal="Demo",
            repo_path=str(repo),
            development_path={"phases": ["foundation"], "rules": ["Stay focused"]},
        )
    )

    updated = service.initialize_project(
        ProjectSpec(
            project_id="demo",
            name="Renamed",
            goal="Demo",
            repo_path=str(repo),
        )
    )

    assert updated.name == "Renamed"
    assert updated.goal == "Demo"
    assert [phase.value for phase in updated.development_path.phases] == ["foundation"]
    assert updated.development_path.rules == ["Stay focused"]


def test_project_upsert_rejects_mission_drift(tmp_path: Path) -> None:
    """验证项目初始化后不能改写原始 goal。

    输入：
        tmp_path：临时数据库与仓库目录。
    输出：
        无；goal 变化时断言 ProjectMissionMismatchError。
    """
    from handoff.errors import ProjectMissionMismatchError

    service = make_service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    service.initialize_project(
        ProjectSpec(project_id="demo", name="Demo", goal="Original", repo_path=str(repo))
    )

    with pytest.raises(ProjectMissionMismatchError):
        service.initialize_project(
            ProjectSpec(
                project_id="demo",
                name="Demo",
                goal="Drifted",
                repo_path=str(repo),
            )
        )
