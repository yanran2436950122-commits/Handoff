"""角色受限的自动化应用服务，作为 Planner、Controller 与审计入口。"""

from __future__ import annotations

from .access import AccessContext, PolicyGate
from .automation_models import (
    AuditVerification,
    ExecutionRecord,
    OutboxJob,
    PlannerDecision,
    PlanRevision,
)
from .automation_store import AutomationStore
from .errors import InvalidTransitionError
from .models import CycleRecord, EventRecord, IterationReport, ProjectStatus, WorkflowAction
from .service import HandoffService


class AutomationService:
    """用角色策略包装自动化存储与现有领域服务。

    输入：
        AccessContext 与可选 HandoffService。
    输出：
        仅暴露调用角色获授权能力的应用服务。
    """

    def __init__(
        self, context: AccessContext, service: HandoffService | None = None
    ) -> None:
        """保存调用上下文并共享底层 SQLite 连接配置。

        输入：
            context：主体和受信任角色；service：可选领域服务。
        输出：
            无（构造角色受限服务）。
        """
        self.context = context
        self.service = service or HandoffService()
        self.automation = AutomationStore(self.service.store)

    def commit_planner_decision(
        self, cycle_id: str, decision: PlannerDecision
    ) -> CycleRecord:
        """由 Planner 原子写入计划修订和下一步或终态。

        输入：
            cycle_id 与 PlannerDecision。
        输出：
            决策后的 CycleRecord。
        异常：
            AuthorizationError：调用角色不是 planner/admin。
        """
        PolicyGate.require(self.context, "plan")
        trusted_decision = decision.model_copy(
            update={"decided_by": self.context.actor_id}
        )
        return self.automation.commit_planner_decision(cycle_id, trusted_decision)

    def bootstrap_idea(self, project_id: str, idea: str) -> CycleRecord:
        """把用户原始想法保存为项目唯一启动简报。

        输入：
            project_id：已由 Admin 绑定的项目；idea：用户原始想法。
        输出：
            新建或幂等复用的 awaiting_plan CycleRecord。
        异常：
            AuthorizationError 或 InvalidTransitionError：角色/状态不允许启动。
        """
        PolicyGate.require(self.context, "bootstrap")
        status = self.service.status(project_id)
        if status.action_required != WorkflowAction.BOOTSTRAP_REPORT:
            raise InvalidTransitionError(
                f"Project {project_id} cannot bootstrap from {status.action_required.value}"
            )
        report = IterationReport(
            summary=idea,
            recommended_next_step="Create the first top-level plan revision.",
            phase=status.project.current_phase,
            agent_kind=self.context.actor_id,
            metadata={"source": "user_idea_bootstrap"},
        )
        return self.service.submit_report(
            project_id, report, idempotency_key=f"bootstrap:{project_id}"
        )

    def submit_execution_report(
        self, project_id: str, report: IterationReport
    ) -> CycleRecord:
        """由 Executor/Controller 提交与执行强绑定的报告。

        输入：
            project_id 与包含 execution 因果字段的报告。
        输出：
            新建或幂等复用的 CycleRecord。
        异常：
            AuthorizationError 或 InvalidTransitionError。
        """
        PolicyGate.require(self.context, "execute")
        if not report.execution_id:
            raise ValueError("Automated execution reports require execution_id")
        return self.service.submit_report(
            project_id,
            report,
            idempotency_key=f"execution:{report.execution_id}",
        )

    def list_plan_revisions(self, project_id: str) -> list[PlanRevision]:
        """只读列出顶层设计版本。

        输入：
            project_id。
        输出：
            PlanRevision 列表。
        """
        PolicyGate.require(self.context, "read")
        return self.automation.list_plan_revisions(project_id)

    def list_executions(self, project_id: str, limit: int = 100) -> list[ExecutionRecord]:
        """只读列出执行历史。

        输入：
            project_id 与最大数量。
        输出：
            ExecutionRecord 列表。
        """
        PolicyGate.require(self.context, "read")
        return self.automation.list_executions(project_id, limit)

    def list_outbox(self, project_id: str, limit: int = 100) -> list[OutboxJob]:
        """只读列出 Planner/Executor 投递任务。

        输入：
            project_id 与最大数量。
        输出：
            OutboxJob 列表。
        """
        PolicyGate.require(self.context, "read")
        return self.automation.list_outbox(project_id, limit)

    def events_after(
        self, project_id: str, after_event_id: int = 0, limit: int = 100
    ) -> list[EventRecord]:
        """从指定游标向前读取审计事件且不改变循环。

        输入：
            project_id、排他事件游标与最大数量。
        输出：
            按 event_id 升序的 EventRecord 列表。
        """
        PolicyGate.require(self.context, "read")
        return self.service.store.list_events(
            project_id, limit, after_event_id=after_event_id, ascending=True
        )

    def verify_audit(self, project_id: str) -> AuditVerification:
        """只读校验审计哈希链。

        输入：
            project_id。
        输出：
            AuditVerification。
        """
        PolicyGate.require(self.context, "read")
        return self.automation.verify_audit_chain(project_id)

    def status(self, project_id: str) -> ProjectStatus:
        """只读查询项目状态机视图。

        输入：
            project_id。
        输出：
            ProjectStatus。
        """
        PolicyGate.require(self.context, "read")
        return self.service.status(project_id)
