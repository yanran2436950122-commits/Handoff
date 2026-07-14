"""外部规划模型与编码 Agent 的稳定端口协议。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from pydantic import Field

from ..automation_models import ControllerHandle, ControllerResult, PlannerDispatch
from ..models import NextPrompt, ProjectSpec, StrictModel


class PlannerRequest(StrictModel):
    """描述一次只含引用和摘要的 Planner 唤醒请求。

    输入：
        请求、项目、周期、报告摘要、幂等键和截止时间。
    输出：
        任意 PlannerTrigger 都可消费的稳定请求。
    """

    request_id: str
    project_id: str
    cycle_id: str
    cycle_sequence: int = Field(ge=1)
    report_digest: str
    idempotency_key: str
    requested_at: datetime
    deadline_at: datetime


class ExecutionRequest(StrictModel):
    """描述一次与来源 Prompt 强绑定的编码 Agent 请求。

    输入：
        执行、项目、周期、摘要、仓库、Prompt、策略与超时。
    输出：
        Codex 或未来第三方 Controller 统一消费的请求。
    """

    execution_id: str
    project: ProjectSpec
    source_cycle_id: str
    prompt_digest: str
    next_prompt: NextPrompt
    rendered_prompt: str
    timeout_seconds: int = Field(ge=30)


class PlannerTrigger(Protocol):
    """定义唤醒外部 Planner 而不接收规划结果的端口。"""

    @property
    def provider(self) -> str:
        """返回稳定 provider 名称。

        输入：无。
        输出：审计使用的 provider 字符串。
        """
        ...

    def trigger(self, request: PlannerRequest) -> PlannerDispatch:
        """投递规划请求。

        输入：PlannerRequest。
        输出：不包含规划正文的 PlannerDispatch。
        """
        ...


class CodingAgentController(Protocol):
    """定义执行一个自包含工程请求的编码 Agent 端口。"""

    @property
    def provider(self) -> str:
        """返回稳定 provider 名称。

        输入：无。
        输出：审计使用的 provider 字符串。
        """
        ...

    @property
    def supports_managed_cancellation(self) -> bool:
        """声明适配器能否验证并取消其持久化句柄。

        输入：无。
        输出：可用于无人值守运行时为 True，否则为 False。
        """
        ...

    def execute(
        self,
        request: ExecutionRequest,
        on_started: Callable[[ControllerHandle], None],
    ) -> ControllerResult:
        """执行一次有界工程任务。

        输入：ExecutionRequest 与外部执行启动后必须立即调用的句柄回调。
        输出：统一 ControllerResult。
        """
        ...

    def cancel(self, handle: ControllerHandle) -> bool:
        """验证并取消一个由本适配器创建的外部执行。

        输入：持久化 ControllerHandle。
        输出：确认目标已不存在或已被定向终止时为 True；无法确认时为 False。
        """
        ...
