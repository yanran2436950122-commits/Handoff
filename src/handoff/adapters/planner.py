"""ChatGPT Scheduled task 与 Workspace Agent 的 Planner 触发适配器。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..automation_models import PlannerDispatch
from .base import PlannerRequest


class ChatGPTScheduledPlannerTrigger:
    """把个人客户端 Scheduled task 表达为可审计的延迟轮询投递。

    输入：
        无；Scheduled task 由用户一次性创建并独立定时唤醒。
    输出：
        每个请求返回 deferred/poll 回执，不伪装成即时 API。
    """

    @property
    def provider(self) -> str:
        """返回个人 ChatGPT 定时规划 provider 名称。

        输入：无。
        输出：chatgpt_scheduled。
        """
        return "chatgpt_scheduled"

    def trigger(self, request: PlannerRequest) -> PlannerDispatch:
        """记录等待定时 Planner 拉取的事实。

        输入：
            request：包含待规划周期引用的请求。
        输出：
            deferred/poll PlannerDispatch；不产生网络副作用。
        """
        return PlannerDispatch(
            provider=self.provider,
            delivery_mode="poll",
            status="deferred",
            external_reference=f"cycle:{request.cycle_id}",
        )


class WorkspaceAgentPlannerTrigger:
    """通过 Workspace Agent Trigger API 事件驱动唤醒 ChatGPT Planner。

    输入：
        agent_id、访问令牌、可选固定 conversation_key 和 API 基址。
    输出：
        HTTP 202 时返回 accepted/push 回执；凭据只保存在内存。
    """

    def __init__(
        self,
        agent_id: str,
        access_token: str,
        *,
        conversation_key: str | None = None,
        base_url: str = "https://api.chatgpt.com/v1",
        timeout_seconds: int = 30,
    ) -> None:
        """保存 Workspace Agent 连接参数且不持久化令牌。

        输入：
            agent_id、access_token、conversation_key、base_url 与超时。
        输出：
            无（构造触发器）。
        """
        self.agent_id = agent_id
        self._access_token = access_token
        self.conversation_key = conversation_key
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    @property
    def provider(self) -> str:
        """返回 Workspace Agent provider 名称。

        输入：无。
        输出：chatgpt_workspace_agent。
        """
        return "chatgpt_workspace_agent"

    def trigger(self, request: PlannerRequest) -> PlannerDispatch:
        """使用幂等键向 Workspace Agent 发送最小规划引用。

        输入：
            request：待规划请求。
        输出：
            accepted/push PlannerDispatch。
        异常：
            RuntimeError：HTTP 状态非 202 或网络请求失败。
        """
        payload: dict[str, object] = {
            "input": (
                f"Use the Handoff planner skill for project {request.project_id}; "
                f"inspect pending cycle {request.cycle_id} and commit one decision."
            )
        }
        if self.conversation_key:
            payload["conversation_key"] = self.conversation_key
        http_request = Request(
            f"{self.base_url}/workspace_agents/{self.agent_id}/trigger",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._access_token}",
                "Content-Type": "application/json",
                "Idempotency-Key": request.idempotency_key,
            },
            method="POST",
        )
        try:
            with urlopen(http_request, timeout=self.timeout_seconds) as response:
                if response.status != 202:
                    raise RuntimeError(f"Workspace Agent returned HTTP {response.status}")
        except (HTTPError, URLError, TimeoutError) as exc:
            raise RuntimeError(f"Workspace Agent trigger failed: {type(exc).__name__}") from exc
        return PlannerDispatch(
            provider=self.provider,
            delivery_mode="push",
            status="accepted",
            external_reference=(
                f"workspace-agent:{self.agent_id}:{datetime.now(UTC).isoformat()}"
            ),
        )
