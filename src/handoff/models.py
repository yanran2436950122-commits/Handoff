"""Handoff 的领域枚举与 Pydantic 数据模型，定义项目、周期、报告和提示协议。"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utc_now() -> datetime:
    """返回当前 UTC 时间。

    输入：
        无。
    输出：
        带 UTC 时区信息的 datetime 对象。
    """
    return datetime.now(UTC)


class StrictModel(BaseModel):
    """所有 Handoff 数据模型的严格基类。

    输入：
        子类声明的字段；额外字段会被拒绝，字符串会自动去除首尾空白。
    输出：
        经过 Pydantic 校验、可序列化的模型实例。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CycleStatus(StrEnum):
    """定义单个开发周期的状态集合。

    输入：
        状态字符串，如 awaiting_plan 或 prompt_ready。
    输出：
        类型安全的周期状态枚举值。
    """

    AWAITING_PLAN = "awaiting_plan"
    PROMPT_READY = "prompt_ready"
    PROMPT_DELIVERED = "prompt_delivered"
    BLOCKED = "blocked"
    CLOSED = "closed"


class ProjectState(StrEnum):
    """定义项目生命周期状态。

    输入：
        active、blocked 或 completed 字符串。
    输出：
        类型安全的项目状态枚举值。
    """

    ACTIVE = "active"
    BLOCKED = "blocked"
    COMPLETED = "completed"


class DevelopmentPhase(StrEnum):
    """定义默认开发路径中的阶段。

    输入：
        foundation、vertical_slice、validation、hardening 或 release。
    输出：
        类型安全的开发阶段枚举值。
    """

    FOUNDATION = "foundation"
    VERTICAL_SLICE = "vertical_slice"
    VALIDATION = "validation"
    HARDENING = "hardening"
    RELEASE = "release"


class WorkflowAction(StrEnum):
    """定义根据当前状态推导出的下一责任动作。

    输入：
        状态机推导的动作字符串。
    输出：
        操作者、ChatGPT 或 Codex 应执行的动作枚举值。
    """

    BOOTSTRAP_REPORT = "bootstrap_report"
    PLAN_REPORT = "plan_report"
    CLAIM_PROMPT = "claim_prompt"
    EXECUTE_PROMPT = "execute_prompt"
    PROJECT_BLOCKED = "project_blocked"
    PROJECT_COMPLETE = "project_complete"


class ResolutionOutcome(StrEnum):
    """定义规划者终止待规划周期时的结果。

    输入：
        complete 或 blocked。
    输出：
        类型安全的周期决议枚举值。
    """

    COMPLETE = "complete"
    BLOCKED = "blocked"


class DevelopmentPath(StrictModel):
    """描述项目允许使用的有序开发阶段与规划规则。

    输入：
        phases：非空且不重复的阶段列表；rules：规划约束文本列表。
    输出：
        经校验的开发路径配置。
    """

    phases: list[DevelopmentPhase] = Field(
        default_factory=lambda: [
            DevelopmentPhase.FOUNDATION,
            DevelopmentPhase.VERTICAL_SLICE,
            DevelopmentPhase.VALIDATION,
            DevelopmentPhase.HARDENING,
            DevelopmentPhase.RELEASE,
        ]
    )
    rules: list[str] = Field(
        default_factory=lambda: [
            "Advance one bounded engineering objective per cycle.",
            "Do not advance phases while mandatory acceptance criteria fail.",
            "Prefer a working vertical slice over broad scaffolding.",
            "Require executable verification for behavior changes.",
            "Escalate product decisions instead of inventing requirements.",
            "Stop when the project goal is met; do not manufacture roadmap work.",
        ]
    )

    @field_validator("phases")
    @classmethod
    def validate_phases(cls, value: list[DevelopmentPhase]) -> list[DevelopmentPhase]:
        """校验开发阶段列表非空且无重复项。

        输入：
            value：待校验的 DevelopmentPhase 列表。
        输出：
            原始阶段列表；校验成功后供模型保存。
        异常：
            ValueError：列表为空或包含重复阶段。
        """
        if not value:
            raise ValueError("development_path.phases must contain at least one phase")
        if len(value) != len(set(value)):
            raise ValueError("development_path.phases must not contain duplicates")
        return value


class AutomationPolicy(StrictModel):
    """定义无人值守循环不可由模型绕过的运行预算与安全策略。

    输入：
        周期、尝试、连续失败、超时、租约、轮询、沙盒与网络限制。
    输出：
        供运行时执行熔断、恢复和权限约束的稳定策略对象。
    """

    max_cycles: int = Field(default=100, ge=1, le=10_000)
    max_attempts_per_execution: int = Field(default=3, ge=1, le=20)
    max_consecutive_failures: int = Field(default=3, ge=1, le=100)
    max_runtime_seconds: int = Field(default=86_400, ge=60)
    planner_timeout_seconds: int = Field(default=3_600, ge=60)
    executor_timeout_seconds: int = Field(default=3_600, ge=30)
    lease_seconds: int = Field(default=120, ge=15, le=86_400)
    poll_interval_seconds: float = Field(default=5.0, ge=0.1, le=3_600)
    sandbox_mode: Literal["read-only", "workspace-write"] = "workspace-write"
    network_enabled: bool = False


class ProjectSpec(StrictModel):
    """项目章程与生命周期状态模型。

    输入：
        项目标识、名称、目标、仓库路径、约束、阶段及可选终态信息。
    输出：
        仓库路径已规范化、时间字段完整的项目对象。
    """

    project_id: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9._-]+$")
    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1)
    repo_path: str
    current_phase: DevelopmentPhase = DevelopmentPhase.FOUNDATION
    state: ProjectState = ProjectState.ACTIVE
    terminal_summary: str = ""
    closed_at: datetime | None = None
    development_path: DevelopmentPath = Field(default_factory=DevelopmentPath)
    automation_policy: AutomationPolicy = Field(default_factory=AutomationPolicy)
    constraints: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("repo_path")
    @classmethod
    def normalize_repo_path(cls, value: str) -> str:
        """将仓库路径展开并转换为绝对规范路径。

        输入：
            value：用户提供的字符串路径。
        输出：
            解析后的绝对路径字符串。
        """
        return str(Path(value).expanduser().resolve())


class TestResult(StrictModel):
    """记录一次验证命令的执行结果。

    输入：
        command：命令；outcome：结果枚举文本；details：补充说明。
    输出：
        可嵌入迭代报告的测试结果对象。
    """

    command: str
    outcome: Literal["passed", "failed", "skipped", "not_run", "unknown"]
    details: str = ""


class GitSnapshot(StrictModel):
    """记录报告提交时的 Git 工作区摘要。

    输入：
        分支、HEAD、porcelain 状态行及差异统计。
    输出：
        可序列化的 Git 快照对象。
    """

    branch: str | None = None
    head: str | None = None
    status_porcelain: list[str] = Field(default_factory=list)
    diff_stat: str = ""


class IterationReport(StrictModel):
    """记录 Codex 完成一轮开发后的结构化报告。

    输入：
        摘要、完成项、变更、证据、风险、元数据，以及 execution/source/digest 因果字段。
    输出：
        供外部规划者评审的标准迭代报告。
    """

    summary: str = Field(min_length=1)
    completed: list[str] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    tests: list[TestResult] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    recommended_next_step: str = ""
    phase: DevelopmentPhase | None = None
    raw_assistant_message: str | None = None
    git: GitSnapshot | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    responds_to_cycle_id: str | None = None
    execution_id: str | None = None
    prompt_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    agent_kind: str = "unknown"
    thread_id: str | None = None
    turn_id: str | None = None


class NextPrompt(StrictModel):
    """描述外部规划者发布给 Codex 的下一轮边界化提示。

    输入：
        单一目标、自包含提示、阶段、验收标准、检查、约束、停止条件和计划版本。
    输出：
        可由 Codex 一次领取并执行的下一轮提示对象。
    """

    objective: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    phase: DevelopmentPhase
    acceptance_criteria: list[str] = Field(min_length=1)
    required_checks: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    rationale: str = ""
    planner: str = "chatgpt"
    plan_revision_id: str | None = None


class CycleResolution(StrictModel):
    """描述规划者将待规划周期判定为完成或阻塞。

    输入：
        outcome、summary、evidence、questions 与 resolved_by。
    输出：
        可终止当前循环并更新项目状态的决议对象。
    """

    outcome: ResolutionOutcome
    summary: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    resolved_by: str = "chatgpt"

    @model_validator(mode="after")
    def validate_resolution_evidence(self) -> CycleResolution:
        """确保完成决议至少包含一项可核验依据。

        输入：
            self：已完成字段解析的 CycleResolution。
        输出：
            校验通过的当前决议对象。
        异常：
            ValueError：complete 决议没有 evidence。
        """
        if self.outcome == ResolutionOutcome.COMPLETE and not self.evidence:
            raise ValueError("complete resolutions require at least one evidence item")
        return self


class CycleRecord(StrictModel):
    """聚合一个开发周期的报告、提示、决议和时间状态。

    输入：
        周期标识、序号、状态、报告及可选提示和决议。
    输出：
        状态机读写使用的完整周期对象。
    """

    cycle_id: str
    project_id: str
    sequence: int
    status: CycleStatus
    report: IterationReport
    next_prompt: NextPrompt | None = None
    resolution: CycleResolution | None = None
    idempotency_key: str | None = None
    created_at: datetime
    updated_at: datetime
    prompt_delivered_at: datetime | None = None


class EventRecord(StrictModel):
    """表示一条不可变工作流审计事件。

    输入：
        事件编号、项目/周期、类型、载荷、主体、关联因果和哈希链字段。
    输出：
        可供审计查询的事件对象。
    """

    event_id: int
    project_id: str
    cycle_id: str | None = None
    event_type: str
    payload: dict[str, Any]
    created_at: datetime
    actor_id: str = "system"
    actor_role: str = "runtime"
    correlation_id: str | None = None
    causation_id: str | None = None
    previous_hash: str = ""
    event_hash: str = ""


class ProjectStatus(StrictModel):
    """汇总项目当前状态、各周期数量和下一动作。

    输入：
        项目对象、状态计数、推导动作及最近周期。
    输出：
        CLI、MCP 和 Skill 统一读取的状态视图。
    """

    project: ProjectSpec
    cycle_counts: dict[CycleStatus, int]
    action_required: WorkflowAction
    latest_cycle: CycleRecord | None = None
