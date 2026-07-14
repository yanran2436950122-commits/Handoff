"""无人值守控制平面的严格数据模型，描述计划、执行、Outbox 与运行结果。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator

from .models import CycleResolution, NextPrompt, StrictModel, utc_now


class ActorRole(StrEnum):
    """定义调用方角色，用于在服务边界强制最小权限。

    输入：
        planner、executor、controller、observer 或 admin 字符串。
    输出：
        类型安全的角色枚举值。
    """

    PLANNER = "planner"
    EXECUTOR = "executor"
    CONTROLLER = "controller"
    OBSERVER = "observer"
    ADMIN = "admin"


class ExecutionStatus(StrEnum):
    """定义一次编码执行从租约到终结的状态。

    输入：
        执行状态字符串。
    输出：
        类型安全的执行状态枚举值。
    """

    LEASED = "leased"
    RUNNING = "running"
    AWAITING_REPORT = "awaiting_report"
    REPORTED = "reported"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ABANDONED = "abandoned"
    CANCELLED = "cancelled"


class OutboxStatus(StrEnum):
    """定义事务型外部调用任务的投递状态。

    输入：
        pending、leased、delivered、failed 或 cancelled 字符串。
    输出：
        类型安全的 Outbox 状态枚举值。
    """

    PENDING = "pending"
    LEASED = "leased"
    DELIVERED = "delivered"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PlanRevisionInput(StrictModel):
    """描述 Planner 提交的顶层设计修订正文。

    输入：
        摘要、架构决策、里程碑、完成标准、约束和创建者。
    输出：
        可在 Planner 决策事务中持久化的计划正文。
    """

    summary: str = Field(min_length=1)
    mission_alignment: str = Field(min_length=1)
    architecture_decisions: list[str] = Field(default_factory=list)
    milestones: list[str] = Field(min_length=1)
    completion_criteria: list[str] = Field(min_length=1)
    constraints: list[str] = Field(default_factory=list)
    created_by: str = "chatgpt"


class FeatureReview(StrictModel):
    """记录新增功能在实施前的多角色必要性审议。

    输入：
        提案、必要性、使命一致性、替代方案、结论和至少三个角色意见。
    输出：
        可随 Planner 决策永久审计的功能门禁记录。
    """

    proposal: str = Field(min_length=1)
    necessity: str = Field(min_length=1)
    mission_alignment: str = Field(min_length=1)
    alternatives_considered: list[str] = Field(min_length=1)
    decision: Literal["required", "rejected", "deferred"]
    reviewer_roles: list[str] = Field(min_length=3)

    @model_validator(mode="after")
    def validate_distinct_roles(self) -> FeatureReview:
        """确保审议由至少三个不同角色视角组成。

        输入：
            self：已解析的审议对象。
        输出：
            角色数量满足要求的当前对象。
        异常：
            ValueError：角色去重后少于三个。
        """
        if len({role.casefold() for role in self.reviewer_roles}) < 3:
            raise ValueError("feature review requires at least three distinct roles")
        return self


class PlanRevision(PlanRevisionInput):
    """表示不可覆盖、可追踪的项目顶层设计版本。

    输入：
        计划正文、稳定标识、项目、来源周期、版本号和时间。
    输出：
        数据库和审计接口返回的完整计划版本。
    """

    plan_revision_id: str
    project_id: str
    source_cycle_id: str
    mission_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=1)
    created_at: datetime = Field(default_factory=utc_now)


class PlannerDecision(StrictModel):
    """把继续、完成或阻塞表达为一次原子的 Planner 决策。

    输入：
        action、可选计划修订、下一提示或终态决议。
    输出：
        字段组合已按动作校验的决策对象。
    """

    command_id: str = Field(min_length=1, max_length=200)
    action: Literal["continue", "complete", "blocked"]
    next_prompt: NextPrompt | None = None
    plan_revision: PlanRevisionInput | None = None
    resolution: CycleResolution | None = None
    feature_review: FeatureReview | None = None
    decided_by: str = "chatgpt"

    @model_validator(mode="after")
    def validate_action_payload(self) -> PlannerDecision:
        """校验不同动作只携带其所需字段。

        输入：
            self：完成基础字段解析的决策。
        输出：
            字段组合有效的当前对象。
        异常：
            ValueError：continue 缺提示或终态动作缺匹配决议。
        """
        if self.action == "continue":
            if self.next_prompt is None or self.resolution is not None:
                raise ValueError("continue requires next_prompt and forbids resolution")
            if self.feature_review is None or self.feature_review.decision != "required":
                raise ValueError(
                    "continue requires a multi-role feature review with decision=required"
                )
        else:
            if self.resolution is None or self.next_prompt is not None:
                raise ValueError("terminal decisions require resolution and forbid next_prompt")
            if self.plan_revision is not None or self.feature_review is not None:
                raise ValueError("terminal decisions cannot create plans or feature reviews")
            if self.resolution.outcome.value != self.action:
                raise ValueError("resolution outcome must match decision action")
        return self


class ExecutionRecord(StrictModel):
    """记录一次可租约、可恢复且与 Prompt 因果绑定的编码执行。

    输入：
        执行标识、来源周期、状态、租约、适配器句柄及结果信息。
    输出：
        供运行时、Hook 与审计查询使用的执行记录。
    """

    execution_id: str
    project_id: str
    source_cycle_id: str
    attempt: int = Field(ge=1)
    provider: str
    owner_id: str
    status: ExecutionStatus
    prompt_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    lease_expires_at: datetime
    last_heartbeat_at: datetime
    thread_id: str | None = None
    turn_id: str | None = None
    controller_handle_id: str | None = None
    process_id: int | None = None
    process_identity: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    failure_code: str | None = None
    failure_summary: str | None = None
    result_cycle_id: str | None = None
    created_at: datetime
    updated_at: datetime


class OutboxJob(StrictModel):
    """表示与状态转换同事务创建的外部副作用任务。

    输入：
        任务标识、主题、载荷、幂等键、租约、尝试和错误信息。
    输出：
        可由单个 dispatcher 安全领取和重试的任务对象。
    """

    job_id: str
    project_id: str
    cycle_id: str | None = None
    topic: Literal["planner.plan", "executor.execute"]
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    status: OutboxStatus
    attempt: int = Field(ge=0)
    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    available_at: datetime
    last_error: str | None = None
    external_reference: str | None = None
    created_at: datetime
    updated_at: datetime


class PlannerDispatch(StrictModel):
    """描述 Planner 触发器对外部请求的投递结果。

    输入：
        provider、投递模式、状态、外部引用与重试建议。
    输出：
        供运行时持久化但不包含规划结果的投递回执。
    """

    provider: str
    delivery_mode: Literal["poll", "push"]
    status: Literal["accepted", "deferred", "duplicate"]
    external_reference: str | None = None
    retry_after_seconds: int | None = None


class ControllerResult(StrictModel):
    """描述编码适配器一次同步执行的可审计结果。

    输入：
        成功标志、最终消息、进程/线程/Turn 标识、退出码和脱敏错误。
    输出：
        供 LoopRuntime 收敛执行状态的统一结果。
    """

    succeeded: bool
    final_message: str = ""
    thread_id: str | None = None
    turn_id: str | None = None
    process_id: int | None = None
    exit_code: int | None = None
    error_code: str | None = None
    error_summary: str | None = None


class ControllerHandle(StrictModel):
    """描述可由运行时持久化、验证并定向取消的外部执行句柄。

    输入：
        provider、稳定句柄标识、可选进程 ID 与防 PID 复用的进程身份。
    输出：
        Controller 启动回调、崩溃恢复和超时取消共同使用的句柄。
    """

    provider: str
    handle_id: str
    process_id: int | None = None
    process_identity: str | None = None


class RuntimeTickResult(StrictModel):
    """汇总运行时一次幂等 tick 的动作与后续建议。

    输入：
        项目、动作、是否推进、是否终止及说明。
    输出：
        CLI、守护进程和测试统一消费的 tick 结果。
    """

    project_id: str
    action: str
    progressed: bool
    terminal: bool = False
    detail: str = ""
    execution_id: str | None = None
    job_id: str | None = None


class AuditVerification(StrictModel):
    """描述项目审计哈希链的验证结果。

    输入：
        项目、校验范围、有效性和首个错误事件。
    输出：
        人工只读审计可以直接展示的验证结论。
    """

    project_id: str
    valid: bool
    checked_events: int
    high_water_event_id: int
    first_invalid_event_id: int | None = None
    detail: str = ""
