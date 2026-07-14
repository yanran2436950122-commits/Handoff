"""角色能力策略，确保 Planner、Executor、Controller 与 Observer 使用最小权限。"""

from __future__ import annotations

from dataclasses import dataclass

from .automation_models import ActorRole
from .errors import AuthorizationError


@dataclass(frozen=True, slots=True)
class AccessContext:
    """携带一次调用的稳定主体与角色。

    输入：
        actor_id：主体标识；role：受信任服务入口赋予的角色。
    输出：
        可传给策略门和审计层的不可变上下文。
    """

    actor_id: str
    role: ActorRole


class PolicyGate:
    """把领域能力映射到允许角色并执行强制校验。

    输入：
        AccessContext 与能力名称。
    输出：
        权限存在时正常返回；否则抛出 AuthorizationError。
    """

    _CAPABILITIES: dict[str, frozenset[ActorRole]] = {
        "read": frozenset(ActorRole),
        "initialize": frozenset({ActorRole.ADMIN}),
        "bootstrap": frozenset({ActorRole.PLANNER, ActorRole.ADMIN}),
        "plan": frozenset({ActorRole.PLANNER, ActorRole.ADMIN}),
        "execute": frozenset({ActorRole.EXECUTOR, ActorRole.CONTROLLER, ActorRole.ADMIN}),
        "control": frozenset({ActorRole.CONTROLLER, ActorRole.ADMIN}),
        "resume": frozenset({ActorRole.ADMIN}),
        "legacy": frozenset({ActorRole.ADMIN}),
    }

    @classmethod
    def require(cls, context: AccessContext, capability: str) -> None:
        """断言调用上下文拥有指定能力。

        输入：
            context：受信任入口创建的主体上下文；capability：能力名称。
        输出：
            无；允许时调用方继续执行。
        异常：
            AuthorizationError：能力未知或角色未获授权。
        """
        allowed = cls._CAPABILITIES.get(capability, frozenset())
        if context.role not in allowed:
            raise AuthorizationError(
                f"Role {context.role.value} is not allowed to use capability {capability}"
            )
