"""Handoff 无人值守控制循环，协调 Planner 触发、执行租约与编码适配器。"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from .access import AccessContext
from .adapters.base import CodingAgentController, ExecutionRequest, PlannerRequest, PlannerTrigger
from .automation_models import (
    ActorRole,
    ControllerHandle,
    ControllerResult,
    ExecutionRecord,
    ExecutionStatus,
    OutboxJob,
    RuntimeTickResult,
)
from .automation_service import AutomationService
from .automation_store import AutomationStore
from .errors import AutomationBudgetExceededError, InvalidReportError
from .models import ProjectSpec
from .prompt_renderer import PromptRenderer
from .report_parser import extract_handoff_report
from .service import HandoffService


class LoopRuntime:
    """依据持久化状态每次执行一个幂等、可恢复的控制动作。

    输入：
        项目服务、PlannerTrigger、CodingAgentController、owner 和渲染器。
    输出：
        可由 CLI 守护循环持续调用的 tick/run 接口。
    """

    def __init__(
        self,
        planner: PlannerTrigger,
        controller: CodingAgentController,
        *,
        service: HandoffService | None = None,
        owner_id: str | None = None,
        renderer: PromptRenderer | None = None,
    ) -> None:
        """组合端口与共享状态服务，不产生外部副作用。

        输入：
            planner、controller、可选 service、owner_id 和 renderer。
        输出：
            无（构造 LoopRuntime）。
        """
        self.service = service or HandoffService()
        self.automation = AutomationStore(self.service.store)
        self.planner = planner
        self.controller = controller
        self.owner_id = owner_id or f"loopd-{uuid4()}"
        self.renderer = renderer or PromptRenderer()

    def tick(self, project_id: str) -> RuntimeTickResult:
        """获取领导租约并至多处理一个外部副作用任务。

        输入：
            project_id：绑定项目标识。
        输出：
            是否推进、终态、任务和执行标识的 RuntimeTickResult。
        """
        status = self.service.status(project_id)
        policy = status.project.automation_policy
        if status.project.state.value in {"completed", "blocked"}:
            return RuntimeTickResult(
                project_id=project_id,
                action=status.action_required.value,
                progressed=False,
                terminal=True,
                detail=status.project.terminal_summary,
            )
        if not self.automation.acquire_runtime_lease(
            project_id, self.owner_id, policy.lease_seconds
        ):
            return RuntimeTickResult(
                project_id=project_id,
                action="standby",
                progressed=False,
                detail="Another runtime owns the active project lease",
            )
        started_at = self.automation.runtime_started_at(project_id)
        if started_at and datetime.now(UTC) - started_at > timedelta(
            seconds=policy.max_runtime_seconds
        ):
            self.automation.block_project(
                project_id, "Maximum autonomous runtime budget exceeded", "max_runtime"
            )
            return RuntimeTickResult(
                project_id=project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                detail="Maximum autonomous runtime budget exceeded",
            )
        cycle_total = sum(status.cycle_counts.values())
        cycle_budget_exhausted = cycle_total > policy.max_cycles or (
            cycle_total >= policy.max_cycles
            and status.action_required.value in {"claim_prompt", "execute_prompt"}
        )
        if cycle_budget_exhausted:
            self.automation.block_project(
                project_id, "Maximum autonomous cycle budget exceeded", "max_cycles"
            )
            return RuntimeTickResult(
                project_id=project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                detail="Maximum autonomous cycle budget exceeded",
            )
        job = self.automation.claim_outbox(project_id, self.owner_id, policy.lease_seconds)
        if job is None:
            if status.action_required.value == "plan_report":
                planning_jobs = [
                    item
                    for item in self.automation.list_outbox(project_id)
                    if item.topic == "planner.plan" and item.status.value == "delivered"
                ]
                if planning_jobs and datetime.now(UTC) - planning_jobs[0].updated_at > timedelta(
                    seconds=policy.planner_timeout_seconds
                ):
                    self.automation.block_project(
                        project_id,
                        "Planner did not commit a decision before its timeout",
                        "planner_timeout",
                    )
                    return RuntimeTickResult(
                        project_id=project_id,
                        action="project_blocked",
                        progressed=True,
                        terminal=True,
                        detail="Planner timeout exceeded",
                    )
            return RuntimeTickResult(
                project_id=project_id,
                action=status.action_required.value,
                progressed=False,
                detail="No dispatchable outbox job",
            )
        if job.topic == "planner.plan":
            return self._dispatch_planner(status.project, job)
        return self._dispatch_executor(status.project, job)

    def _dispatch_planner(
        self, project: ProjectSpec, job: OutboxJob
    ) -> RuntimeTickResult:
        """向配置的 PlannerTrigger 投递待规划引用并收敛 Outbox。

        输入：
            project：当前 ProjectSpec；job：已由本 runtime 租约的 Planner Outbox。
        输出：
            Planner 投递结果对应的 RuntimeTickResult。
        """
        cycle = self.service.store.get_cycle(job.cycle_id)
        report_json = cycle.report.model_dump_json()
        request = PlannerRequest(
            request_id=job.job_id,
            project_id=project.project_id,
            cycle_id=cycle.cycle_id,
            cycle_sequence=cycle.sequence,
            report_digest=sha256(report_json.encode("utf-8")).hexdigest(),
            idempotency_key=job.idempotency_key,
            requested_at=job.created_at,
            deadline_at=job.created_at
            + timedelta(seconds=project.automation_policy.planner_timeout_seconds),
        )
        try:
            receipt = self.planner.trigger(request)
        except Exception as exc:
            failures = self.automation.record_runtime_result(
                project.project_id, succeeded=False
            )
            if failures >= project.automation_policy.max_consecutive_failures:
                self.automation.block_project(
                    project.project_id,
                    "Planner provider exceeded the consecutive failure budget",
                    "planner_failure_budget",
                )
                return RuntimeTickResult(
                    project_id=project.project_id,
                    action="project_blocked",
                    progressed=True,
                    terminal=True,
                    job_id=job.job_id,
                )
            self.automation.retry_outbox(
                job.job_id, self.owner_id, type(exc).__name__, min(60, 2**job.attempt)
            )
            return RuntimeTickResult(
                project_id=project.project_id,
                action="planner_retry",
                progressed=True,
                job_id=job.job_id,
                detail=f"Planner trigger failed: {type(exc).__name__}",
            )
        self.automation.complete_outbox(
            job.job_id, self.owner_id, receipt.external_reference
        )
        self.automation.record_runtime_result(project.project_id, succeeded=True)
        return RuntimeTickResult(
            project_id=project.project_id,
            action="wait_for_plan",
            progressed=True,
            job_id=job.job_id,
            detail=f"Planner dispatch {receipt.status} via {receipt.provider}",
        )

    def _dispatch_executor(
        self, project: ProjectSpec, job: OutboxJob
    ) -> RuntimeTickResult:
        """建立执行租约、调用编码 Agent 并持久化严格报告。

        输入：
            project：当前 ProjectSpec；job：已租约 Executor Outbox。
        输出：
            执行成功、重试或安全阻塞的 RuntimeTickResult。
        """
        lease_seconds = project.automation_policy.lease_seconds
        if not getattr(self.controller, "supports_managed_cancellation", False):
            self.automation.block_project(
                project.project_id,
                "Coding agent controller lacks managed cancellation",
                "unmanaged_controller",
            )
            return RuntimeTickResult(
                project_id=project.project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                job_id=job.job_id,
                detail="Controller cannot be safely used without supervision",
            )
        recovered = self.automation.claim_expired_execution(
            project.project_id,
            job.cycle_id,
            self.owner_id,
            lease_seconds,
        )
        if recovered is not None:
            handle = ControllerHandle(
                provider=recovered.provider,
                handle_id=recovered.controller_handle_id or recovered.execution_id,
                process_id=recovered.process_id,
                process_identity=recovered.process_identity,
            )
            if recovered.controller_handle_id is None or not self.controller.cancel(handle):
                self.automation.block_project(
                    project.project_id,
                    "Expired coding execution could not be safely recovered",
                    "orphan_recovery_unconfirmed",
                )
                return RuntimeTickResult(
                    project_id=project.project_id,
                    action="project_blocked",
                    progressed=True,
                    terminal=True,
                    execution_id=recovered.execution_id,
                    job_id=job.job_id,
                    detail="Refused to start a duplicate repository writer",
                )
            self.automation.fail_execution(
                recovered.execution_id,
                self.owner_id,
                "orphan_recovered",
                "Expired external execution was verified and terminated before retry",
            )
        try:
            execution = self.automation.acquire_execution(
                project.project_id,
                self.owner_id,
                self.controller.provider,
                lease_seconds,
                source_cycle_id=job.cycle_id,
            )
        except AutomationBudgetExceededError as exc:
            self.automation.block_project(project.project_id, str(exc), "execution_attempt_budget")
            return RuntimeTickResult(
                project_id=project.project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                job_id=job.job_id,
                detail=str(exc),
            )
        if execution is None:
            self.automation.retry_outbox(job.job_id, self.owner_id, "execution_busy", 5)
            return RuntimeTickResult(
                project_id=project.project_id,
                action="execution_busy",
                progressed=False,
                job_id=job.job_id,
            )
        if execution.status == ExecutionStatus.REPORTED:
            self.automation.complete_outbox(job.job_id, self.owner_id, execution.execution_id)
            return RuntimeTickResult(
                project_id=project.project_id,
                action="report_already_received",
                progressed=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
            )
        cycle = self.service.store.get_cycle(execution.source_cycle_id)
        plans = self.automation.list_plan_revisions(project.project_id)
        if not plans:
            self.automation.block_project(
                project.project_id,
                "Executor cannot run before the Planner creates a top-level plan",
                "missing_plan_revision",
            )
            return RuntimeTickResult(
                project_id=project.project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
            )
        selected_plan = next(
            (
                plan
                for plan in reversed(plans)
                if plan.plan_revision_id == cycle.next_prompt.plan_revision_id
            ),
            plans[-1],
        )
        rendered = self.renderer.render(project, selected_plan, cycle, execution)
        self.automation.mark_execution_running(execution.execution_id, self.owner_id)
        request = ExecutionRequest(
            execution_id=execution.execution_id,
            project=project,
            source_cycle_id=cycle.cycle_id,
            prompt_digest=execution.prompt_digest,
            next_prompt=cycle.next_prompt,
            rendered_prompt=rendered,
            timeout_seconds=project.automation_policy.executor_timeout_seconds,
        )
        try:
            result = self._execute_with_heartbeat(
                project, execution, request, lease_seconds
            )
        except Exception as exc:
            return self._fail_and_retry(
                project,
                job,
                execution,
                "controller_exception",
                f"Coding agent controller raised {type(exc).__name__}",
            )
        current_execution = self.automation.get_execution(execution.execution_id)
        if current_execution.status == ExecutionStatus.REPORTED:
            self.automation.complete_outbox(
                job.job_id, self.owner_id, execution.execution_id
            )
            self.automation.record_runtime_result(project.project_id, succeeded=True)
            return RuntimeTickResult(
                project_id=project.project_id,
                action="report_received_by_hook",
                progressed=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
            )
        self.automation.mark_execution_running(
            execution.execution_id,
            self.owner_id,
            process_id=result.process_id,
            thread_id=result.thread_id,
            turn_id=result.turn_id,
        )
        if result.error_code in {
            "controller_timeout_unconfirmed",
            "controller_exception_unconfirmed",
            "controller_missing_handle",
        }:
            self.automation.block_project(
                project.project_id,
                "Coding agent cancellation could not be confirmed after the control-plane deadline",
                "controller_timeout_unconfirmed",
            )
            return RuntimeTickResult(
                project_id=project.project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
                detail=result.error_summary or "Controller cancellation was not confirmed",
            )
        if result.succeeded:
            try:
                report = extract_handoff_report(result.final_message)
            except InvalidReportError as exc:
                return self._fail_and_retry(project, job, execution, "invalid_report", str(exc))
            if report is None:
                current = self.automation.get_execution(execution.execution_id)
                if current.status == ExecutionStatus.REPORTED:
                    self.automation.complete_outbox(
                        job.job_id, self.owner_id, execution.execution_id
                    )
                    return RuntimeTickResult(
                        project_id=project.project_id,
                        action="report_received_by_hook",
                        progressed=True,
                        execution_id=execution.execution_id,
                        job_id=job.job_id,
                    )
                return self._fail_and_retry(
                    project, job, execution, "missing_report", "Codex returned no HANDOFF_REPORT"
                )
            report = report.model_copy(
                update={
                    "responds_to_cycle_id": cycle.cycle_id,
                    "execution_id": execution.execution_id,
                    "prompt_digest": execution.prompt_digest,
                    "agent_kind": self.controller.provider,
                    "thread_id": result.thread_id,
                    "turn_id": result.turn_id,
                }
            )
            report.metadata.update({"source": "loop_runtime", "job_id": job.job_id})
            automated = AutomationService(
                AccessContext(self.owner_id, ActorRole.CONTROLLER), self.service
            )
            automated.submit_execution_report(project.project_id, report)
            self.automation.complete_outbox(job.job_id, self.owner_id, execution.execution_id)
            self.automation.record_runtime_result(project.project_id, succeeded=True)
            return RuntimeTickResult(
                project_id=project.project_id,
                action="execution_reported",
                progressed=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
            )
        return self._fail_and_retry(
            project,
            job,
            execution,
            result.error_code or "controller_failed",
            result.error_summary or "Coding agent controller failed",
        )

    def _execute_with_heartbeat(
        self,
        project: ProjectSpec,
        execution: ExecutionRecord,
        request: ExecutionRequest,
        lease_seconds: int,
    ) -> ControllerResult:
        """在编码 Agent 阻塞执行期间周期性续期 runtime 与 execution 租约。

        输入：
            project、execution、ExecutionRequest 与租约秒数。
        输出：
            CodingAgentController 返回的 ControllerResult。
        """
        interval = max(5.0, min(30.0, project.automation_policy.lease_seconds / 3))
        deadline = time.monotonic() + request.timeout_seconds
        done = threading.Event()
        started = threading.Event()
        results: list[ControllerResult] = []
        errors: list[Exception] = []

        def on_started(handle: ControllerHandle) -> None:
            """立即把 Controller 外部句柄写入执行租约。

            输入：ControllerHandle。
            输出：无；句柄在回调返回前已持久化。
            """
            if handle.provider != self.controller.provider:
                raise ValueError("Controller handle provider does not match active adapter")
            self.automation.mark_execution_running(
                execution.execution_id,
                self.owner_id,
                controller_handle_id=handle.handle_id,
                process_id=handle.process_id,
                process_identity=handle.process_identity,
            )
            started.set()

        def run_controller() -> None:
            """在 daemon 线程中运行同步适配器并捕获结果或异常。

            输入：通过闭包取得 request 与 on_started。
            输出：无；结果写入列表并设置 done 事件。
            """
            try:
                results.append(self.controller.execute(request, on_started))
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()

        thread = threading.Thread(
            target=run_controller,
            name=f"handoff-controller-{execution.execution_id}",
            daemon=True,
        )
        thread.start()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                current = self.automation.get_execution(execution.execution_id)
                handle = ControllerHandle(
                    provider=current.provider,
                    handle_id=current.controller_handle_id or current.execution_id,
                    process_id=current.process_id,
                    process_identity=current.process_identity,
                )
                cancelled = (
                    current.controller_handle_id is not None and self.controller.cancel(handle)
                )
                if cancelled:
                    done.wait(timeout=10)
                    return ControllerResult(
                        succeeded=False,
                        process_id=current.process_id,
                        error_code="controller_timeout_cancelled",
                        error_summary=(
                            "Controller exceeded the control-plane deadline and was cancelled"
                        ),
                    )
                return ControllerResult(
                    succeeded=False,
                    process_id=current.process_id,
                    error_code="controller_timeout_unconfirmed",
                    error_summary=(
                        "Controller exceeded its deadline and cancellation was not confirmed"
                    ),
                )
            if done.wait(timeout=min(interval, remaining)):
                if errors:
                    current = self.automation.get_execution(execution.execution_id)
                    if current.controller_handle_id:
                        handle = ControllerHandle(
                            provider=current.provider,
                            handle_id=current.controller_handle_id,
                            process_id=current.process_id,
                            process_identity=current.process_identity,
                        )
                        if self.controller.cancel(handle):
                            return ControllerResult(
                                succeeded=False,
                                process_id=current.process_id,
                                error_code="controller_exception_cancelled",
                                error_summary=(
                                    "Controller raised an exception and its external execution "
                                    "was cancelled"
                                ),
                            )
                    return ControllerResult(
                        succeeded=False,
                        process_id=current.process_id,
                        error_code="controller_exception_unconfirmed",
                        error_summary=(
                            "Controller raised an exception without a confirmed cancellation"
                        ),
                    )
                result = results[0]
                if result.succeeded and not started.is_set():
                    return ControllerResult(
                        succeeded=False,
                        error_code="controller_missing_handle",
                        error_summary=(
                            "Controller reported success without persisting a managed handle"
                        ),
                    )
                return result
            self.automation.renew_execution(
                execution.execution_id, self.owner_id, lease_seconds
            )
            self.automation.acquire_runtime_lease(
                project.project_id, self.owner_id, lease_seconds
            )

    def _fail_and_retry(
        self,
        project: ProjectSpec,
        job: OutboxJob,
        execution: ExecutionRecord,
        code: str,
        summary: str,
    ) -> RuntimeTickResult:
        """原子记录执行失败并把同一 Outbox 安排为下一次尝试。

        输入：
            project、job、execution、稳定错误码和脱敏摘要。
        输出：
            表示已安排重试的 RuntimeTickResult。
        """
        self.automation.fail_execution(execution.execution_id, self.owner_id, code, summary)
        failures = self.automation.record_runtime_result(project.project_id, succeeded=False)
        if failures >= project.automation_policy.max_consecutive_failures:
            self.automation.block_project(
                project.project_id,
                "Coding agent exceeded the consecutive failure budget",
                "executor_failure_budget",
            )
            return RuntimeTickResult(
                project_id=project.project_id,
                action="project_blocked",
                progressed=True,
                terminal=True,
                execution_id=execution.execution_id,
                job_id=job.job_id,
                detail=summary,
            )
        self.automation.retry_outbox(
            job.job_id, self.owner_id, summary, min(60, 2**execution.attempt)
        )
        return RuntimeTickResult(
            project_id=project.project_id,
            action="execution_retry",
            progressed=True,
            execution_id=execution.execution_id,
            job_id=job.job_id,
            detail=summary,
        )
