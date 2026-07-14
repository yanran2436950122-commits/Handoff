"""无人值守控制平面的闭环、租约、权限、因果和审计测试。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from handoff.access import AccessContext, PolicyGate
from handoff.adapters.base import ExecutionRequest, PlannerRequest
from handoff.automation_models import (
    ActorRole,
    ControllerHandle,
    ControllerResult,
    FeatureReview,
    PlannerDecision,
    PlannerDispatch,
    PlanRevisionInput,
)
from handoff.automation_service import AutomationService
from handoff.automation_store import AutomationStore
from handoff.errors import AuthorizationError, IdempotencyConflictError, InvalidTransitionError
from handoff.models import (
    CycleResolution,
    DevelopmentPhase,
    IterationReport,
    NextPrompt,
    ProjectSpec,
)
from handoff.runtime import LoopRuntime
from handoff.service import HandoffService
from handoff.storage import SQLiteStore


class FakePlannerTrigger:
    """记录 Planner 请求并返回无外部依赖的 push 回执。"""

    def __init__(self) -> None:
        """初始化空请求列表。

        输入：无。
        输出：无（构造测试触发器）。
        """
        self.requests: list[PlannerRequest] = []

    @property
    def provider(self) -> str:
        """返回测试 provider。

        输入：无。
        输出：fake_planner。
        """
        return "fake_planner"

    def trigger(self, request: PlannerRequest) -> PlannerDispatch:
        """保存请求并立即确认投递。

        输入：PlannerRequest。
        输出：accepted/push PlannerDispatch。
        """
        self.requests.append(request)
        return PlannerDispatch(
            provider=self.provider,
            delivery_mode="push",
            status="accepted",
            external_reference=request.request_id,
        )


class FakeCodingController:
    """返回合法 HANDOFF_REPORT 的通用 CodingAgentController 测试实现。"""

    def __init__(self) -> None:
        """初始化空执行请求列表。

        输入：无。
        输出：无（构造测试 Controller）。
        """
        self.requests: list[ExecutionRequest] = []

    @property
    def provider(self) -> str:
        """返回测试编码 Agent provider。

        输入：无。
        输出：fake_coding_agent。
        """
        return "fake_coding_agent"

    @property
    def supports_managed_cancellation(self) -> bool:
        """声明测试适配器满足无人值守取消契约。

        输入：无。
        输出：True。
        """
        return True

    def execute(
        self,
        request: ExecutionRequest,
        on_started: Callable[[ControllerHandle], None],
    ) -> ControllerResult:
        """保存请求并返回与具体厂商无关的报告正文。

        输入：ExecutionRequest 与启动句柄回调。
        输出：成功 ControllerResult。
        """
        self.requests.append(request)
        on_started(ControllerHandle(provider=self.provider, handle_id="fake:test"))
        report = {
            "summary": "Implemented the bounded objective",
            "completed": ["objective complete"],
            "files_changed": ["src/example.py"],
            "tests": [{"command": "pytest", "outcome": "passed", "details": "ok"}],
            "decisions": [],
            "blockers": [],
            "risks": [],
            "questions": [],
            "recommended_next_step": "Planner should evaluate completion",
            "phase": "foundation",
            "metadata": {},
        }
        message = (
            "<!-- HANDOFF_REPORT_START -->\n```json\n"
            + json.dumps(report)
            + "\n```\n<!-- HANDOFF_REPORT_END -->"
        )
        return ControllerResult(
            succeeded=True,
            final_message=message,
            thread_id="thread-test",
            turn_id="turn-test",
        )

    def cancel(self, handle: ControllerHandle) -> bool:
        """确认测试句柄可被取消。

        输入：ControllerHandle。
        输出：provider 匹配时为 True。
        """
        return handle.provider == self.provider


class FailingCodingController(FakeCodingController):
    """返回稳定 Provider 失败的测试 Controller。"""

    def execute(
        self,
        request: ExecutionRequest,
        on_started: Callable[[ControllerHandle], None],
    ) -> ControllerResult:
        """记录请求并返回非异常失败结果。

        输入：
            request：ExecutionRequest；on_started：启动句柄回调。
        输出：
            provider_unavailable ControllerResult。
        """
        self.requests.append(request)
        on_started(ControllerHandle(provider=self.provider, handle_id="fake:failed"))
        return ControllerResult(
            succeeded=False,
            error_code="provider_unavailable",
            error_summary="Fake provider is unavailable",
        )


class UnmanagedCodingController(FakeCodingController):
    """模拟无法保证取消语义的未来第三方 Controller。"""

    @property
    def supports_managed_cancellation(self) -> bool:
        """声明该测试适配器不满足无人值守运行要求。

        输入：无。
        输出：False。
        """
        return False


class RecordingCancellationController(FakeCodingController):
    """记录恢复路径传入的通用非 PID Controller 句柄。"""

    def __init__(self) -> None:
        """初始化请求与取消句柄列表。

        输入：无。
        输出：无（构造测试 Controller）。
        """
        super().__init__()
        self.cancelled_handles: list[ControllerHandle] = []

    def cancel(self, handle: ControllerHandle) -> bool:
        """记录非 PID 句柄并确认取消。

        输入：ControllerHandle。
        输出：provider 匹配时为 True。
        """
        self.cancelled_handles.append(handle)
        return handle.provider == self.provider


def _service(tmp_path: Path) -> HandoffService:
    """创建绑定临时仓库和数据库的领域服务。

    输入：
        tmp_path：pytest 临时目录。
    输出：
        已初始化项目 demo 的 HandoffService。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    service = HandoffService(SQLiteStore(tmp_path / "handoff.sqlite3"))
    service.initialize_project(
        ProjectSpec(
            project_id="demo",
            name="Autonomous Demo",
            goal="Maintain a traceable planner-to-coding-agent loop without mission drift",
            repo_path=str(repo),
        )
    )
    return service


def _continue_decision() -> PlannerDecision:
    """构造通过多角色必要性门禁的首轮继续决策。

    输入：无。
    输出：含 PlanRevision、FeatureReview 和 NextPrompt 的 PlannerDecision。
    """
    return PlannerDecision(
        command_id="planner-command-continue",
        action="continue",
        plan_revision=PlanRevisionInput(
            summary="Build only the minimal autonomous handoff vertical slice",
            mission_alignment="Directly implements the planner-to-agent communication mission",
            architecture_decisions=["Keep providers behind stable adapter protocols"],
            milestones=["Complete one report-to-prompt-to-report round"],
            completion_criteria=["A second report is persisted with causal identifiers"],
            constraints=["Do not expand into a general multi-agent orchestrator"],
        ),
        feature_review=FeatureReview(
            proposal="Execute the first bounded implementation cycle",
            necessity="A real execution is required to prove the core loop",
            mission_alignment="This is the project's minimum vertical slice",
            alternatives_considered=["Keep a manual mailbox only"],
            decision="required",
            reviewer_roles=["product", "architecture", "reliability"],
        ),
        next_prompt=NextPrompt(
            objective="Implement one bounded core-loop change",
            prompt="Make the smallest verified change that advances the core handoff loop.",
            phase=DevelopmentPhase.FOUNDATION,
            acceptance_criteria=["Change is verified"],
            required_checks=["pytest"],
            constraints=["No unrelated features"],
        ),
    )


def _bootstrap(service: HandoffService) -> str:
    """创建启动报告并返回待规划周期 ID。

    输入：
        service：已初始化项目服务。
    输出：
        bootstrap cycle_id。
    """
    cycle = service.submit_report(
        "demo",
        IterationReport(
            summary="User supplied the project idea",
            recommended_next_step="Create the top-level design",
            phase=DevelopmentPhase.FOUNDATION,
        ),
        idempotency_key="bootstrap",
    )
    return cycle.cycle_id


def test_generic_adapters_complete_two_sided_round_and_terminal_decision(
    tmp_path: Path,
) -> None:
    """验证非特定厂商 Fake 适配器完成 Planner→执行→报告→终态闭环。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；断言状态、因果、计划与审计链完整。
    """
    service = _service(tmp_path)
    bootstrap_id = _bootstrap(service)
    planner = FakePlannerTrigger()
    controller = FakeCodingController()
    runtime = LoopRuntime(planner, controller, service=service, owner_id="runtime-a")

    assert runtime.tick("demo").action == "wait_for_plan"
    planner_service = AutomationService(
        AccessContext("planner-a", ActorRole.PLANNER), service
    )
    planned = planner_service.commit_planner_decision(bootstrap_id, _continue_decision())
    replayed = planner_service.commit_planner_decision(bootstrap_id, _continue_decision())
    assert replayed.cycle_id == planned.cycle_id
    execution_result = runtime.tick("demo")
    assert execution_result.action == "execution_reported"
    assert execution_result.execution_id
    assert len(controller.requests) == 1

    report_cycle = service.get_pending_report("demo")
    assert report_cycle is not None
    assert report_cycle.report.execution_id == execution_result.execution_id
    assert report_cycle.report.responds_to_cycle_id == bootstrap_id
    assert report_cycle.report.prompt_digest == controller.requests[0].prompt_digest
    assert runtime.tick("demo").action == "wait_for_plan"

    planner_service.commit_planner_decision(
        report_cycle.cycle_id,
        PlannerDecision(
            command_id="planner-command-complete",
            action="complete",
            resolution=CycleResolution(
                outcome="complete",
                summary="The core autonomous communication slice is verified",
                evidence=["Causally linked execution report persisted"],
            ),
        ),
    )
    terminal = runtime.tick("demo")
    assert terminal.terminal is True
    assert terminal.action == "project_complete"
    observer = AutomationService(AccessContext("auditor", ActorRole.OBSERVER), service)
    assert len(observer.list_plan_revisions("demo")) == 1
    assert observer.verify_audit("demo").valid is True


def test_expired_execution_lease_creates_bounded_new_attempt(tmp_path: Path) -> None:
    """验证 Controller 崩溃后的过期租约可恢复为下一 attempt。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；首个执行被安全接管并失败，第二个执行 attempt=2。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    automation = AutomationStore(service.store)
    automation.commit_planner_decision(cycle_id, _continue_decision())
    first = automation.acquire_execution("demo", "runtime-a", "agent-a", 60)
    assert first is not None
    expired = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with service.store.transaction() as connection:
        connection.execute(
            "UPDATE executions SET lease_expires_at = ? WHERE execution_id = ?",
            (expired, first.execution_id),
        )
    recovered = automation.claim_expired_execution(
        "demo", first.source_cycle_id, "runtime-b", 60
    )
    assert recovered is not None
    automation.fail_execution(
        recovered.execution_id,
        "runtime-b",
        "orphan_recovered",
        "verified test recovery",
    )
    second = automation.acquire_execution("demo", "runtime-b", "agent-b", 60)
    assert second is not None
    assert second.execution_id != first.execution_id
    assert second.attempt == 2
    assert automation.get_execution(first.execution_id).status.value == "failed"


def test_outbox_lease_recovery_and_runtime_leader_exclusion(tmp_path: Path) -> None:
    """验证 Outbox 崩溃窗口可回收且双 runtime 不会同时领导项目。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；任务被第二所有者重领，第二 runtime 进入 standby。
    """
    service = _service(tmp_path)
    _bootstrap(service)
    automation = AutomationStore(service.store)
    first = automation.claim_outbox("demo", "worker-a", 60)
    assert first is not None
    with service.store.transaction() as connection:
        connection.execute(
            "UPDATE outbox SET lease_expires_at = ? WHERE job_id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), first.job_id),
        )
    second = automation.claim_outbox("demo", "worker-b", 60)
    assert second is not None
    assert second.job_id == first.job_id
    assert second.attempt == 2

    assert automation.acquire_runtime_lease("demo", "runtime-a", 60) is True
    competing = LoopRuntime(
        FakePlannerTrigger(), FakeCodingController(), service=service, owner_id="runtime-b"
    )
    assert competing.tick("demo").action == "standby"


def test_runtime_recovers_non_pid_handle_before_new_attempt(tmp_path: Path) -> None:
    """验证远程/SDK Controller 的通用 handle_id 在重试前被取消。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；旧句柄先进入 cancel，随后第二 attempt 才完成报告。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    automation = AutomationStore(service.store)
    automation.commit_planner_decision(cycle_id, _continue_decision())
    first = automation.acquire_execution(
        "demo", "dead-runtime", "fake_coding_agent", 60
    )
    assert first is not None
    automation.mark_execution_running(
        first.execution_id,
        "dead-runtime",
        controller_handle_id="remote-session:abc",
    )
    with service.store.transaction() as connection:
        connection.execute(
            "UPDATE executions SET lease_expires_at = ? WHERE execution_id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), first.execution_id),
        )
    controller = RecordingCancellationController()
    runtime = LoopRuntime(
        FakePlannerTrigger(), controller, service=service, owner_id="recovery-runtime"
    )
    assert runtime.tick("demo").action == "wait_for_plan"
    result = runtime.tick("demo")
    assert result.action == "execution_reported"
    assert controller.cancelled_handles[0].handle_id == "remote-session:abc"
    executions = automation.list_executions("demo")
    assert [item.attempt for item in executions] == [2, 1]
    assert executions[1].status.value == "failed"


def test_observer_cannot_plan_and_feature_review_is_mandatory(tmp_path: Path) -> None:
    """验证只读角色不能推进循环且继续决策必须有三角色审议。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；两个越权/缺审议操作均被拒绝。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    observer = AutomationService(AccessContext("auditor", ActorRole.OBSERVER), service)
    with pytest.raises(AuthorizationError):
        observer.commit_planner_decision(cycle_id, _continue_decision())
    with pytest.raises(AuthorizationError):
        PolicyGate.require(
            AccessContext("executor", ActorRole.EXECUTOR),
            "legacy",
        )

    payload = _continue_decision().model_dump()
    payload["feature_review"] = None
    with pytest.raises(ValueError, match="feature review"):
        PlannerDecision.model_validate(payload)


def test_runtime_blocks_unmanaged_controller(tmp_path: Path) -> None:
    """验证缺少可取消契约的第三方 Controller 不能进入无人值守执行。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；runtime 在启动外部执行前安全阻塞项目。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    runtime = LoopRuntime(
        FakePlannerTrigger(),
        UnmanagedCodingController(),
        service=service,
        owner_id="runtime-unmanaged",
    )
    assert runtime.tick("demo").action == "wait_for_plan"
    AutomationStore(service.store).commit_planner_decision(cycle_id, _continue_decision())
    result = runtime.tick("demo")
    assert result.terminal is True
    assert result.action == "project_blocked"
    assert service.get_project("demo").terminal_summary == (
        "Coding agent controller lacks managed cancellation"
    )


def test_audit_verification_detects_artifact_body_tampering(tmp_path: Path) -> None:
    """验证事件链完整时仍会发现报告正文与已承诺摘要不一致。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；模拟绕过不可变触发器后 audit verify 返回 invalid。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    cycle = service.store.get_cycle(cycle_id)
    changed = cycle.report.model_copy(update={"summary": "tampered body"})
    with service.store.transaction() as connection:
        connection.execute("DROP TRIGGER cycle_report_no_update")
        connection.execute(
            "UPDATE cycles SET report_json = ? WHERE cycle_id = ?",
            (changed.model_dump_json(), cycle_id),
        )
    verification = AutomationStore(service.store).verify_audit_chain("demo")
    assert verification.valid is False
    assert "artifact digest mismatch" in verification.detail


def test_planner_bootstraps_user_idea_once(tmp_path: Path) -> None:
    """验证用户原始想法可由 Planner 自动提交且不能重复覆盖。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；首次产生 pending report，重复启动被拒绝。
    """
    service = _service(tmp_path)
    planner = AutomationService(AccessContext("chatgpt", ActorRole.PLANNER), service)
    cycle = planner.bootstrap_idea("demo", "Build the auditable external engineering loop")
    assert cycle.report.summary == "Build the auditable external engineering loop"
    assert cycle.report.metadata["source"] == "user_idea_bootstrap"
    with pytest.raises(InvalidTransitionError, match="cannot bootstrap"):
        planner.bootstrap_idea("demo", "A different idea")


def test_duplicate_execution_report_converges_and_audit_is_immutable(tmp_path: Path) -> None:
    """验证 Hook/Controller 双采集收敛为一个周期且事件不能被更新。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；重复报告复用周期，SQLite 触发器拒绝篡改。
    """
    service = _service(tmp_path)
    cycle_id = _bootstrap(service)
    automation = AutomationStore(service.store)
    automation.commit_planner_decision(cycle_id, _continue_decision())
    execution = automation.acquire_execution("demo", "runtime-a", "fake-agent", 60)
    assert execution is not None
    automation.mark_execution_running(execution.execution_id, "runtime-a")
    report = IterationReport(
        summary="Completed once",
        responds_to_cycle_id=cycle_id,
        execution_id=execution.execution_id,
        prompt_digest=execution.prompt_digest,
    )
    controller = AutomationService(
        AccessContext("runtime-a", ActorRole.CONTROLLER), service
    )
    first = controller.submit_execution_report("demo", report)
    replay = report.model_copy(update={"metadata": {"source": "stop_hook"}})
    second = controller.submit_execution_report("demo", replay)
    assert first.cycle_id == second.cycle_id
    with pytest.raises(IdempotencyConflictError):
        controller.submit_execution_report(
            "demo", report.model_copy(update={"summary": "Conflicting replay"})
        )
    assert len(service.list_cycles("demo")) == 2
    assert controller.verify_audit("demo").valid is True

    with (
        pytest.raises(sqlite3.IntegrityError, match="immutable"),
        service.store.transaction() as connection,
    ):
        connection.execute(
            "UPDATE events SET event_type = 'tampered' WHERE project_id = ?",
            ("demo",),
        )


def test_consecutive_provider_failure_budget_blocks_project(tmp_path: Path) -> None:
    """验证 Provider 连续失败达到硬预算后项目安全阻塞。

    输入：
        tmp_path：临时数据库和仓库。
    输出：
        无；一次失败在 max_consecutive_failures=1 时终止循环。
    """
    service = _service(tmp_path)
    project = service.get_project("demo")
    service.initialize_project(
        project.model_copy(
            update={
                "automation_policy": project.automation_policy.model_copy(
                    update={"max_consecutive_failures": 1}
                )
            }
        )
    )
    cycle_id = _bootstrap(service)
    runtime = LoopRuntime(
        FakePlannerTrigger(), FailingCodingController(), service=service, owner_id="runtime-a"
    )
    runtime.tick("demo")
    AutomationService(
        AccessContext("planner", ActorRole.PLANNER), service
    ).commit_planner_decision(cycle_id, _continue_decision())
    result = runtime.tick("demo")
    assert result.action == "project_blocked"
    assert result.terminal is True
    assert service.get_project("demo").terminal_summary.startswith("Coding agent")
