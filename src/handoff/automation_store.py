"""无人值守控制平面存储，提供原子 Planner 决策、租约、Outbox 与审计校验。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from .automation_models import (
    AuditVerification,
    ExecutionRecord,
    ExecutionStatus,
    OutboxJob,
    OutboxStatus,
    PlannerDecision,
    PlanRevision,
)
from .errors import (
    AutomationBudgetExceededError,
    CycleNotFoundError,
    IdempotencyConflictError,
    InvalidTransitionError,
    LeaseConflictError,
)
from .models import (
    CycleRecord,
    CycleStatus,
    IterationReport,
    NextPrompt,
    ProjectSpec,
    ProjectState,
    ResolutionOutcome,
)
from .storage import SQLiteStore, _utc_iso


def _canonical_json(value: object) -> str:
    """把任意 JSON 兼容对象序列化为稳定摘要输入。

    输入：
        value：模型导出的字典、列表或标量。
    输出：
        UTF-8、键排序且无多余空白的 JSON 文本。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def prompt_digest(prompt_json: str) -> str:
    """计算已校验 Prompt 的稳定 SHA-256 摘要。

    输入：
        prompt_json：数据库保存的 Prompt JSON 文本。
    输出：
        64 位小写十六进制摘要。
    """
    normalized = _canonical_json(json.loads(prompt_json))
    return sha256(normalized.encode("utf-8")).hexdigest()


class AutomationStore:
    """在现有 SQLiteStore 之上实现可恢复自动化事务。

    输入：
        已初始化的 SQLiteStore。
    输出：
        原子计划、执行、Outbox、运行租约和审计操作集合。
    """

    def __init__(self, store: SQLiteStore) -> None:
        """保存共享存储实例。

        输入：
            store：领域状态与自动化表共用的 SQLiteStore。
        输出：
            无（构造可用的 AutomationStore）。
        """
        self.store = store

    def commit_planner_decision(
        self, cycle_id: str, decision: PlannerDecision
    ) -> CycleRecord:
        """在一个事务中追加计划版本并发布 Prompt 或项目终态。

        输入：
            cycle_id：当前 awaiting_plan 周期；decision：严格 Planner 决策。
        输出：
            决策后的 CycleRecord。
        异常：
            CycleNotFoundError 或 InvalidTransitionError：周期或字段不满足状态约束。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            decision_digest = sha256(
                _canonical_json(decision.model_dump(mode="json")).encode("utf-8")
            ).hexdigest()
            command = connection.execute(
                "SELECT * FROM planner_commands WHERE command_id = ?",
                (decision.command_id,),
            ).fetchone()
            if command:
                if command["cycle_id"] != cycle_id or command["decision_digest"] != decision_digest:
                    raise IdempotencyConflictError(
                        f"Planner command {decision.command_id!r} was reused with another decision"
                    )
                existing = connection.execute(
                    "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
                ).fetchone()
                return self.store._row_to_cycle(existing)
            row = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
            if row is None:
                raise CycleNotFoundError(f"Unknown cycle: {cycle_id}")
            project = self.store._project_from_connection(connection, row["project_id"])
            self.store._require_active(project)
            if row["status"] != CycleStatus.AWAITING_PLAN.value:
                raise InvalidTransitionError(
                    f"Cycle {cycle_id} is {row['status']}; expected awaiting_plan"
                )

            plan_revision_id: str | None = None
            if decision.plan_revision:
                revision = connection.execute(
                    "SELECT COALESCE(MAX(revision), 0) + 1 AS value "
                    "FROM plan_revisions WHERE project_id = ?",
                    (row["project_id"],),
                ).fetchone()["value"]
                plan_revision_id = str(uuid4())
                plan = PlanRevision(
                    **decision.plan_revision.model_dump(),
                    plan_revision_id=plan_revision_id,
                    project_id=row["project_id"],
                    source_cycle_id=cycle_id,
                    mission_digest=sha256(project.goal.encode("utf-8")).hexdigest(),
                    revision=revision,
                    created_at=datetime.fromisoformat(now),
                )
                connection.execute(
                    """
                    INSERT INTO plan_revisions(
                        plan_revision_id, project_id, source_cycle_id, revision,
                        plan_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plan_revision_id,
                        row["project_id"],
                        cycle_id,
                        revision,
                        plan.model_dump_json(),
                        now,
                    ),
                )
                self.store._event(
                    connection,
                    row["project_id"],
                    cycle_id,
                    "plan_revision_created",
                    {
                        "plan_revision_id": plan_revision_id,
                        "revision": revision,
                        "plan_digest": sha256(
                            _canonical_json(plan.model_dump(mode="json")).encode("utf-8")
                        ).hexdigest(),
                    },
                    actor_id=decision.decided_by,
                    actor_role="planner",
                    correlation_id=cycle_id,
                )

            if decision.action == "continue":
                if plan_revision_id is None:
                    latest_plan = connection.execute(
                        "SELECT plan_revision_id FROM plan_revisions "
                        "WHERE project_id = ? ORDER BY revision DESC LIMIT 1",
                        (row["project_id"],),
                    ).fetchone()
                    if latest_plan is None:
                        raise InvalidTransitionError(
                            "The first continue decision must create a top-level plan revision"
                        )
                    plan_revision_id = latest_plan["plan_revision_id"]
                prompt = decision.next_prompt.model_copy(
                    update={"plan_revision_id": plan_revision_id}
                )
                if prompt.phase not in project.development_path.phases:
                    raise InvalidTransitionError(
                        f"Phase {prompt.phase} is outside the configured development path"
                    )
                connection.execute(
                    """
                    UPDATE cycles SET status = ?, prompt_json = ?, updated_at = ?
                    WHERE cycle_id = ?
                    """,
                    (CycleStatus.PROMPT_READY.value, prompt.model_dump_json(), now, cycle_id),
                )
                project = project.model_copy(
                    update={
                        "current_phase": prompt.phase,
                        "updated_at": datetime.fromisoformat(now),
                    }
                )
                self.store._write_project(connection, project)
                self.store._enqueue_outbox(
                    connection,
                    project_id=row["project_id"],
                    cycle_id=cycle_id,
                    topic="executor.execute",
                    idempotency_key=f"executor.execute:{cycle_id}",
                    payload={"cycle_id": cycle_id, "objective": prompt.objective},
                )
                self.store._event(
                    connection,
                    row["project_id"],
                    cycle_id,
                    "feature_review_approved",
                    decision.feature_review.model_dump(mode="json"),
                    actor_id=decision.decided_by,
                    actor_role="planner",
                    correlation_id=cycle_id,
                )
                self.store._event(
                    connection,
                    row["project_id"],
                    cycle_id,
                    "planner_decision_committed",
                    {
                        "action": "continue",
                        "plan_revision_id": plan_revision_id,
                        "objective": prompt.objective,
                        "prompt_digest": prompt_digest(prompt.model_dump_json()),
                    },
                    actor_id=decision.decided_by,
                    actor_role="planner",
                    correlation_id=cycle_id,
                )
            else:
                resolution = decision.resolution
                if resolution.outcome == ResolutionOutcome.COMPLETE:
                    self._validate_completion(connection, row)
                    cycle_status = CycleStatus.CLOSED
                    project_state = ProjectState.COMPLETED
                else:
                    cycle_status = CycleStatus.BLOCKED
                    project_state = ProjectState.BLOCKED
                connection.execute(
                    """
                    UPDATE cycles SET status = ?, resolution_json = ?, updated_at = ?
                    WHERE cycle_id = ?
                    """,
                    (cycle_status.value, resolution.model_dump_json(), now, cycle_id),
                )
                project = project.model_copy(
                    update={
                        "state": project_state,
                        "terminal_summary": resolution.summary,
                        "closed_at": datetime.fromisoformat(now),
                        "updated_at": datetime.fromisoformat(now),
                    }
                )
                self.store._write_project(connection, project)
                connection.execute(
                    """
                    UPDATE outbox SET status = 'cancelled', updated_at = ?
                    WHERE project_id = ? AND status IN ('pending', 'leased')
                    """,
                    (now, row["project_id"]),
                )
                self.store._event(
                    connection,
                    row["project_id"],
                    cycle_id,
                    "planner_decision_committed",
                    {"action": decision.action, "summary": resolution.summary},
                    actor_id=decision.decided_by,
                    actor_role="planner",
                    correlation_id=cycle_id,
                )
            connection.execute(
                """
                INSERT INTO planner_commands(
                    command_id, project_id, cycle_id, decision_digest, committed_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    decision.command_id,
                    row["project_id"],
                    cycle_id,
                    decision_digest,
                    now,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
        return self.store._row_to_cycle(updated)

    @staticmethod
    def _validate_completion(connection: sqlite3.Connection, cycle: sqlite3.Row) -> None:
        """验证完成决策没有活动执行、报告 blocker 或未通过必需检查。

        输入：
            connection：Planner 事务连接；cycle：当前 awaiting_plan 行。
        输出：
            无；证据满足时允许提交完成决策。
        异常：
            InvalidTransitionError：存在活动执行、blocker 或缺失必需检查证据。
        """
        active = connection.execute(
            """
            SELECT execution_id FROM executions
            WHERE project_id = ? AND status IN ('leased', 'running', 'awaiting_report')
            LIMIT 1
            """,
            (cycle["project_id"],),
        ).fetchone()
        if active:
            raise InvalidTransitionError(
                f"Cannot complete while execution {active['execution_id']} is active"
            )
        report = IterationReport.model_validate_json(cycle["report_json"])
        if report.blockers:
            raise InvalidTransitionError("Cannot complete while the latest report has blockers")
        if not report.responds_to_cycle_id:
            return
        source = connection.execute(
            "SELECT prompt_json FROM cycles WHERE cycle_id = ?",
            (report.responds_to_cycle_id,),
        ).fetchone()
        if source is None or not source["prompt_json"]:
            return
        prompt = NextPrompt.model_validate_json(source["prompt_json"])
        passed_commands = {
            result.command for result in report.tests if result.outcome == "passed"
        }
        missing = [check for check in prompt.required_checks if check not in passed_commands]
        if missing:
            raise InvalidTransitionError(
                f"Cannot complete without passed evidence for required checks: {missing}"
            )

    def list_plan_revisions(self, project_id: str) -> list[PlanRevision]:
        """按版本升序读取项目全部顶层设计历史。

        输入：
            project_id：项目标识。
        输出：
            不修改运行状态的 PlanRevision 列表。
        """
        self.store.get_project(project_id)
        with self.store._connect() as connection:
            rows = connection.execute(
                "SELECT plan_json FROM plan_revisions WHERE project_id = ? ORDER BY revision ASC",
                (project_id,),
            ).fetchall()
        return [PlanRevision.model_validate_json(row["plan_json"]) for row in rows]

    def claim_outbox(
        self, project_id: str, owner_id: str, lease_seconds: int
    ) -> OutboxJob | None:
        """原子领取最早可用 Outbox，并回收已过期任务租约。

        输入：
            project_id、dispatcher 所有者和租约秒数。
        输出：
            已租约 OutboxJob；没有可投递任务时返回 None。
        """
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.store.transaction() as connection:
            connection.execute(
                """
                UPDATE outbox
                SET status = 'pending', lease_owner = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE project_id = ? AND status = 'leased' AND lease_expires_at <= ?
                """,
                (now, project_id, now),
            )
            row = connection.execute(
                """
                SELECT * FROM outbox
                WHERE project_id = ? AND status = 'pending' AND available_at <= ?
                ORDER BY created_at ASC LIMIT 1
                """,
                (project_id, now),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE outbox
                SET status = 'leased', lease_owner = ?, lease_expires_at = ?,
                    attempt = attempt + 1, updated_at = ?
                WHERE job_id = ?
                """,
                (owner_id, expires, now, row["job_id"]),
            )
            updated = connection.execute(
                "SELECT * FROM outbox WHERE job_id = ?", (row["job_id"],)
            ).fetchone()
            self.store._event(
                connection,
                project_id,
                row["cycle_id"],
                "outbox_leased",
                {"job_id": row["job_id"], "topic": row["topic"], "owner_id": owner_id},
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=row["job_id"],
            )
        return self._row_to_outbox(updated)

    def complete_outbox(self, job_id: str, owner_id: str, reference: str | None = None) -> None:
        """把当前所有者租约的 Outbox 标记为成功投递。

        输入：
            job_id、owner_id 与可选外部引用。
        输出：
            无；任务成为 delivered。
        异常：
            LeaseConflictError：任务不存在或租约不属于调用方。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM outbox WHERE job_id = ?", (job_id,)).fetchone()
            if row is None or row["status"] != "leased" or row["lease_owner"] != owner_id:
                raise LeaseConflictError(f"Outbox job {job_id} is not leased by {owner_id}")
            connection.execute(
                """
                UPDATE outbox SET status = 'delivered', external_reference = ?,
                    lease_owner = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE job_id = ?
                """,
                (reference, now, job_id),
            )
            self.store._event(
                connection,
                row["project_id"],
                row["cycle_id"],
                "outbox_delivered",
                {"job_id": job_id, "topic": row["topic"], "reference": reference},
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=job_id,
            )

    def retry_outbox(self, job_id: str, owner_id: str, error: str, delay_seconds: int) -> None:
        """释放失败的 Outbox 租约并安排有界延迟重试。

        输入：
            job_id、owner_id、脱敏错误与延迟秒数。
        输出：
            无；任务回到 pending。
        异常：
            LeaseConflictError：租约已丢失。
        """
        now_dt = datetime.now(UTC)
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM outbox WHERE job_id = ?", (job_id,)).fetchone()
            if row is None or row["status"] != "leased" or row["lease_owner"] != owner_id:
                raise LeaseConflictError(f"Outbox job {job_id} is not leased by {owner_id}")
            connection.execute(
                """
                UPDATE outbox SET status = 'pending', lease_owner = NULL,
                    lease_expires_at = NULL, available_at = ?, last_error = ?, updated_at = ?
                WHERE job_id = ?
                """,
                (
                    (now_dt + timedelta(seconds=delay_seconds)).isoformat(),
                    error[:2000],
                    now_dt.isoformat(),
                    job_id,
                ),
            )
            self.store._event(
                connection,
                row["project_id"],
                row["cycle_id"],
                "outbox_retry_scheduled",
                {"job_id": job_id, "attempt": row["attempt"], "error": error[:500]},
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=job_id,
            )

    def acquire_execution(
        self,
        project_id: str,
        owner_id: str,
        provider: str,
        lease_seconds: int,
        *,
        source_cycle_id: str | None = None,
    ) -> ExecutionRecord | None:
        """领取 Prompt 并建立可过期、可重入的执行租约。

        输入：
            项目、控制器、provider、租约秒数和可选来源周期。
        输出：
            同所有者复用或新建的 ExecutionRecord；他人租约有效时返回 None。
        异常：
            AutomationBudgetExceededError：来源周期已耗尽尝试预算。
        """
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.store.transaction() as connection:
            project = self.store._project_from_connection(connection, project_id)
            self.store._require_active(project)
            if source_cycle_id:
                cycle = connection.execute(
                    "SELECT * FROM cycles WHERE cycle_id = ? AND project_id = ?",
                    (source_cycle_id, project_id),
                ).fetchone()
            else:
                cycle = connection.execute(
                    """
                    SELECT * FROM cycles WHERE project_id = ? AND status IN (?, ?)
                    ORDER BY sequence ASC LIMIT 1
                    """,
                    (
                        project_id,
                        CycleStatus.PROMPT_READY.value,
                        CycleStatus.PROMPT_DELIVERED.value,
                    ),
                ).fetchone()
            if cycle is None or not cycle["prompt_json"]:
                return None
            existing = connection.execute(
                "SELECT * FROM executions WHERE source_cycle_id = ? ORDER BY attempt DESC LIMIT 1",
                (cycle["cycle_id"],),
            ).fetchone()
            if existing and existing["status"] in {"leased", "running", "awaiting_report"}:
                if (
                    datetime.fromisoformat(existing["lease_expires_at"]) > now_dt
                    and existing["owner_id"] == owner_id
                ):
                    return self._row_to_execution(existing)
                return None
            if existing and existing["status"] == "reported":
                return self._row_to_execution(existing)
            attempt = (existing["attempt"] if existing else 0) + 1
            if attempt > project.automation_policy.max_attempts_per_execution:
                raise AutomationBudgetExceededError(
                    f"Cycle {cycle['cycle_id']} exceeded max execution attempts"
                )
            execution_id = str(uuid4())
            digest = prompt_digest(cycle["prompt_json"])
            connection.execute(
                """
                INSERT INTO executions(
                    execution_id, project_id, source_cycle_id, attempt, provider, owner_id,
                    status, prompt_digest, lease_expires_at, last_heartbeat_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'leased', ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    project_id,
                    cycle["cycle_id"],
                    attempt,
                    provider,
                    owner_id,
                    digest,
                    expires,
                    now,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                UPDATE cycles
                SET status = ?, prompt_delivered_at = COALESCE(prompt_delivered_at, ?),
                    updated_at = ? WHERE cycle_id = ?
                """,
                (CycleStatus.PROMPT_DELIVERED.value, now, now, cycle["cycle_id"]),
            )
            self.store._event(
                connection,
                project_id,
                cycle["cycle_id"],
                "execution_leased",
                {
                    "execution_id": execution_id,
                    "attempt": attempt,
                    "provider": provider,
                    "owner_id": owner_id,
                    "prompt_digest": digest,
                },
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=execution_id,
                causation_id=cycle["cycle_id"],
            )
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return self._row_to_execution(row)

    def claim_expired_execution(
        self,
        project_id: str,
        source_cycle_id: str,
        owner_id: str,
        lease_seconds: int,
    ) -> ExecutionRecord | None:
        """接管一个过期活动执行，以便在任何新尝试前定向回收其外部句柄。

        输入：
            项目、来源周期、新 owner 与短租约秒数。
        输出：
            已转移所有权的 ExecutionRecord；没有过期活动执行时为 None。
        """
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.store.transaction() as connection:
            row = connection.execute(
                """
                SELECT * FROM executions
                WHERE project_id = ? AND source_cycle_id = ?
                  AND status IN ('leased', 'running', 'awaiting_report')
                  AND lease_expires_at <= ?
                ORDER BY attempt DESC LIMIT 1
                """,
                (project_id, source_cycle_id, now),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE executions SET owner_id = ?, lease_expires_at = ?,
                    last_heartbeat_at = ?, updated_at = ? WHERE execution_id = ?
                """,
                (owner_id, expires, now, now, row["execution_id"]),
            )
            self.store._event(
                connection,
                project_id,
                source_cycle_id,
                "execution_recovery_claimed",
                {"execution_id": row["execution_id"], "previous_owner": row["owner_id"]},
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=row["execution_id"],
            )
            updated = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (row["execution_id"],)
            ).fetchone()
        return self._row_to_execution(updated)

    def mark_execution_running(
        self,
        execution_id: str,
        owner_id: str,
        *,
        controller_handle_id: str | None = None,
        process_id: int | None = None,
        process_identity: str | None = None,
        thread_id: str | None = None,
        turn_id: str | None = None,
    ) -> ExecutionRecord:
        """把调用方持有的执行租约标记为运行并保存外部句柄。

        输入：
            execution_id、owner_id 及可选 Controller 句柄、进程身份、线程和 Turn 标识。
        输出：
            更新后的 ExecutionRecord。
        异常：
            LeaseConflictError：执行不属于调用方或状态不可启动。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            if row is None or row["owner_id"] != owner_id or row["status"] not in {
                "leased",
                "running",
            }:
                raise LeaseConflictError(f"Execution {execution_id} is not startable by {owner_id}")
            connection.execute(
                """
                UPDATE executions SET status = 'running',
                    controller_handle_id = COALESCE(?, controller_handle_id),
                    process_id = COALESCE(?, process_id),
                    process_identity = COALESCE(?, process_identity),
                    thread_id = COALESCE(?, thread_id), turn_id = COALESCE(?, turn_id),
                    started_at = COALESCE(started_at, ?), updated_at = ?
                WHERE execution_id = ?
                """,
                (
                    controller_handle_id,
                    process_id,
                    process_identity,
                    thread_id,
                    turn_id,
                    now,
                    now,
                    execution_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            self.store._event(
                connection,
                row["project_id"],
                row["source_cycle_id"],
                (
                    "execution_started"
                    if row["status"] == "leased"
                    else "execution_handle_updated"
                ),
                {
                    "execution_id": execution_id,
                    "controller_handle_id": controller_handle_id,
                    "process_id": process_id,
                    "process_identity": process_identity,
                    "thread_id": thread_id,
                    "turn_id": turn_id,
                },
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=execution_id,
            )
        return self._row_to_execution(updated)

    def renew_execution(
        self, execution_id: str, owner_id: str, lease_seconds: int
    ) -> ExecutionRecord:
        """续期运行中执行租约且不为每次心跳追加事件。

        输入：
            execution_id、owner_id 与新的租约秒数。
        输出：
            更新时间和 lease_expires_at 后的 ExecutionRecord。
        异常：
            LeaseConflictError：所有者或活动状态不匹配。
        """
        now_dt = datetime.now(UTC)
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.store.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            if row is None or row["owner_id"] != owner_id or row["status"] not in {
                "leased",
                "running",
                "awaiting_report",
            }:
                raise LeaseConflictError(
                    f"Execution {execution_id} cannot be renewed by {owner_id}"
                )
            connection.execute(
                """
                UPDATE executions SET lease_expires_at = ?, last_heartbeat_at = ?, updated_at = ?
                WHERE execution_id = ?
                """,
                (expires, now_dt.isoformat(), now_dt.isoformat(), execution_id),
            )
            updated = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return self._row_to_execution(updated)

    def fail_execution(
        self, execution_id: str, owner_id: str, code: str, summary: str
    ) -> ExecutionRecord:
        """把当前执行标记失败并保存脱敏失败原因。

        输入：
            execution_id、owner_id、稳定错误码和脱敏摘要。
        输出：
            失败后的 ExecutionRecord。
        异常：
            LeaseConflictError：所有者不匹配。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
            if (
                row is None
                or row["owner_id"] != owner_id
                or row["status"] not in {"leased", "running", "awaiting_report"}
            ):
                raise LeaseConflictError(f"Execution {execution_id} is not owned by {owner_id}")
            connection.execute(
                """
                UPDATE executions SET status = 'failed', failure_code = ?, failure_summary = ?,
                    finished_at = ?, updated_at = ? WHERE execution_id = ?
                """,
                (code, summary[:2000], now, now, execution_id),
            )
            self.store._event(
                connection,
                row["project_id"],
                row["source_cycle_id"],
                "execution_failed",
                {"execution_id": execution_id, "code": code, "summary": summary[:500]},
                actor_id=owner_id,
                actor_role="controller",
                correlation_id=execution_id,
            )
            updated = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        return self._row_to_execution(updated)

    def get_execution(self, execution_id: str) -> ExecutionRecord:
        """按标识只读查询执行记录。

        输入：
            execution_id：执行标识。
        输出：
            ExecutionRecord。
        异常：
            InvalidTransitionError：执行不存在。
        """
        with self.store._connect() as connection:
            row = connection.execute(
                "SELECT * FROM executions WHERE execution_id = ?", (execution_id,)
            ).fetchone()
        if row is None:
            raise InvalidTransitionError(f"Unknown execution: {execution_id}")
        return self._row_to_execution(row)

    def get_active_execution(self, project_id: str) -> ExecutionRecord | None:
        """只读返回项目最新的活动执行。

        输入：
            project_id。
        输出：
            leased/running/awaiting_report ExecutionRecord；不存在时返回 None。
        """
        self.store.get_project(project_id)
        with self.store._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM executions
                WHERE project_id = ? AND status IN ('leased', 'running', 'awaiting_report')
                ORDER BY created_at DESC LIMIT 1
                """,
                (project_id,),
            ).fetchone()
        return self._row_to_execution(row) if row else None

    def list_executions(self, project_id: str, limit: int = 100) -> list[ExecutionRecord]:
        """按最新优先只读列出项目执行记录。

        输入：
            project_id 与最大数量。
        输出：
            ExecutionRecord 列表。
        """
        self.store.get_project(project_id)
        limit = max(1, min(limit, 1000))
        with self.store._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM executions WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [self._row_to_execution(row) for row in rows]

    def list_outbox(self, project_id: str, limit: int = 100) -> list[OutboxJob]:
        """按最新优先只读列出项目外部副作用任务。

        输入：
            project_id 与最大数量。
        输出：
            OutboxJob 列表。
        """
        self.store.get_project(project_id)
        limit = max(1, min(limit, 1000))
        with self.store._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM outbox WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [self._row_to_outbox(row) for row in rows]

    def acquire_runtime_lease(
        self, project_id: str, owner_id: str, lease_seconds: int
    ) -> bool:
        """获取或续期单项目 runtime 领导租约。

        输入：
            project_id、owner_id 与租约秒数。
        输出：
            当前调用方持有租约时为 True；他人有效持有时为 False。
        """
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.store.transaction() as connection:
            self.store._project_from_connection(connection, project_id)
            row = connection.execute(
                "SELECT * FROM runtime_leases WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row and row["owner_id"] != owner_id and row["lease_expires_at"] > now:
                return False
            if row:
                connection.execute(
                    """
                    UPDATE runtime_leases SET owner_id = ?, lease_expires_at = ?, heartbeat_at = ?
                    WHERE project_id = ?
                    """,
                    (owner_id, expires, now, project_id),
                )
            else:
                connection.execute(
                    """
                    INSERT INTO runtime_leases(
                        project_id, owner_id, lease_expires_at, heartbeat_at, started_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (project_id, owner_id, expires, now, now),
                )
                self.store._event(
                    connection,
                    project_id,
                    None,
                    "runtime_started",
                    {"owner_id": owner_id},
                )
        return True

    def runtime_started_at(self, project_id: str) -> datetime | None:
        """只读返回项目当前自动运行阶段的起始时间。

        输入：
            project_id。
        输出：
            runtime_leases.started_at；尚未启动时返回 None。
        """
        with self.store._connect() as connection:
            row = connection.execute(
                "SELECT started_at FROM runtime_leases WHERE project_id = ?", (project_id,)
            ).fetchone()
        return datetime.fromisoformat(row["started_at"]) if row else None

    def record_runtime_result(self, project_id: str, *, succeeded: bool) -> int:
        """更新外部 Provider 连续失败计数并返回新值。

        输入：
            project_id 与 succeeded；成功会清零，失败会加一。
        输出：
            更新后的 consecutive_failures。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            if succeeded:
                connection.execute(
                    """
                    UPDATE runtime_leases
                    SET consecutive_failures = 0, heartbeat_at = ? WHERE project_id = ?
                    """,
                    (now, project_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE runtime_leases
                    SET consecutive_failures = consecutive_failures + 1, heartbeat_at = ?
                    WHERE project_id = ?
                    """,
                    (now, project_id),
                )
            row = connection.execute(
                "SELECT consecutive_failures FROM runtime_leases WHERE project_id = ?",
                (project_id,),
            ).fetchone()
        return int(row["consecutive_failures"]) if row else 0

    def verify_audit_chain(self, project_id: str) -> AuditVerification:
        """只读重算并验证项目审计事件哈希链。

        输入：
            project_id：项目标识。
        输出：
            包含水位、数量和首个错误的 AuditVerification。
        """
        self.store.get_project(project_id)
        with self.store._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM events WHERE project_id = ? ORDER BY event_id ASC",
                (project_id,),
            ).fetchall()
        previous_hash = ""
        checked = 0
        for row in rows:
            payload = json.loads(row["payload_json"])
            payload_json = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            material = "|".join(
                (
                    previous_hash,
                    row["project_id"],
                    row["cycle_id"] or "",
                    row["event_type"],
                    payload_json,
                    row["created_at"],
                    row["actor_id"],
                    row["actor_role"],
                    row["correlation_id"] or "",
                    row["causation_id"] or "",
                )
            )
            expected = sha256(material.encode("utf-8")).hexdigest()
            if row["previous_hash"] != previous_hash or row["event_hash"] != expected:
                return AuditVerification(
                    project_id=project_id,
                    valid=False,
                    checked_events=checked,
                    high_water_event_id=rows[-1]["event_id"] if rows else 0,
                    first_invalid_event_id=row["event_id"],
                    detail="Audit hash chain mismatch",
                )
            artifact_error = self._verify_event_artifact(row, payload)
            if artifact_error:
                return AuditVerification(
                    project_id=project_id,
                    valid=False,
                    checked_events=checked,
                    high_water_event_id=rows[-1]["event_id"] if rows else 0,
                    first_invalid_event_id=row["event_id"],
                    detail=artifact_error,
                )
            previous_hash = row["event_hash"]
            checked += 1
        return AuditVerification(
            project_id=project_id,
            valid=True,
            checked_events=checked,
            high_water_event_id=rows[-1]["event_id"] if rows else 0,
        )

    def _verify_event_artifact(self, event: sqlite3.Row, payload: dict[str, object]) -> str | None:
        """把带摘要的审计事件与当前不可变正文工件交叉校验。

        输入：
            event：审计事件行；payload：已解析事件载荷。
        输出：
            工件缺失或摘要不一致时的错误说明；匹配或旧事件无摘要时为 None。
        """
        event_type = event["event_type"]
        expected: object | None = None
        table = ""
        key_column = ""
        key_value: object | None = None
        json_column = ""
        if event_type == "report_submitted" and payload.get("report_digest"):
            expected = payload["report_digest"]
            table, key_column, key_value, json_column = (
                "cycles",
                "cycle_id",
                event["cycle_id"],
                "report_json",
            )
        elif event_type == "plan_revision_created" and payload.get("plan_digest"):
            expected = payload["plan_digest"]
            table, key_column, key_value, json_column = (
                "plan_revisions",
                "plan_revision_id",
                payload.get("plan_revision_id"),
                "plan_json",
            )
        elif event_type == "planner_decision_committed" and payload.get("prompt_digest"):
            expected = payload["prompt_digest"]
            table, key_column, key_value, json_column = (
                "cycles",
                "cycle_id",
                event["cycle_id"],
                "prompt_json",
            )
        else:
            return None
        with self.store._connect() as connection:
            artifact = connection.execute(
                f"SELECT {json_column} AS body FROM {table} WHERE {key_column} = ?",
                (key_value,),
            ).fetchone()
        if artifact is None or artifact["body"] is None:
            return f"Audited {event_type} artifact is missing"
        actual = sha256(_canonical_json(json.loads(artifact["body"])).encode("utf-8")).hexdigest()
        if actual != expected:
            return f"Audited {event_type} artifact digest mismatch"
        return None

    def block_project(self, project_id: str, summary: str, code: str) -> ProjectSpec:
        """在预算或外部能力失效时把项目安全置为 blocked。

        输入：
            project_id、人工可读摘要和稳定错误码。
        输出：
            更新后的 ProjectSpec。
        异常：
            InvalidTransitionError：项目已 completed。
        """
        now = _utc_iso()
        with self.store.transaction() as connection:
            project = self.store._project_from_connection(connection, project_id)
            if project.state == ProjectState.COMPLETED:
                raise InvalidTransitionError("A completed project cannot be blocked")
            project = project.model_copy(
                update={
                    "state": ProjectState.BLOCKED,
                    "terminal_summary": summary,
                    "closed_at": datetime.fromisoformat(now),
                    "updated_at": datetime.fromisoformat(now),
                }
            )
            self.store._write_project(connection, project)
            connection.execute(
                """
                UPDATE cycles SET status = 'blocked', updated_at = ?
                WHERE project_id = ?
                  AND status IN ('awaiting_plan', 'prompt_ready', 'prompt_delivered')
                """,
                (now, project_id),
            )
            connection.execute(
                """
                UPDATE outbox SET status = 'cancelled', updated_at = ?
                WHERE project_id = ? AND status IN ('pending', 'leased')
                """,
                (now, project_id),
            )
            connection.execute(
                """
                UPDATE executions SET status = 'cancelled', finished_at = ?, updated_at = ?
                WHERE project_id = ? AND status IN ('leased', 'running', 'awaiting_report')
                """,
                (now, now, project_id),
            )
            self.store._event(
                connection,
                project_id,
                None,
                "automation_blocked",
                {"code": code, "summary": summary},
            )
        return project

    @staticmethod
    def _row_to_execution(row: sqlite3.Row) -> ExecutionRecord:
        """把 executions 表行转换为严格模型。

        输入：
            row：SQLite executions 行。
        输出：
            ExecutionRecord。
        """
        return ExecutionRecord(
            execution_id=row["execution_id"],
            project_id=row["project_id"],
            source_cycle_id=row["source_cycle_id"],
            attempt=row["attempt"],
            provider=row["provider"],
            owner_id=row["owner_id"],
            status=ExecutionStatus(row["status"]),
            prompt_digest=row["prompt_digest"],
            lease_expires_at=datetime.fromisoformat(row["lease_expires_at"]),
            last_heartbeat_at=datetime.fromisoformat(row["last_heartbeat_at"]),
            thread_id=row["thread_id"],
            turn_id=row["turn_id"],
            controller_handle_id=row["controller_handle_id"],
            process_id=row["process_id"],
            process_identity=row["process_identity"],
            started_at=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            finished_at=(
                datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None
            ),
            failure_code=row["failure_code"],
            failure_summary=row["failure_summary"],
            result_cycle_id=row["result_cycle_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _row_to_outbox(row: sqlite3.Row) -> OutboxJob:
        """把 outbox 表行转换为严格模型。

        输入：
            row：SQLite outbox 行。
        输出：
            OutboxJob。
        """
        return OutboxJob(
            job_id=row["job_id"],
            project_id=row["project_id"],
            cycle_id=row["cycle_id"],
            topic=row["topic"],
            payload=json.loads(row["payload_json"]),
            idempotency_key=row["idempotency_key"],
            status=OutboxStatus(row["status"]),
            attempt=row["attempt"],
            lease_owner=row["lease_owner"],
            lease_expires_at=(
                datetime.fromisoformat(row["lease_expires_at"])
                if row["lease_expires_at"]
                else None
            ),
            available_at=datetime.fromisoformat(row["available_at"]),
            last_error=row["last_error"],
            external_reference=row["external_reference"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
