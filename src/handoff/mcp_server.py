"""Handoff MCP 服务端，向 ChatGPT 与 Codex 暴露项目循环工具。"""

from __future__ import annotations

import argparse
import os
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import __version__
from .access import AccessContext, PolicyGate
from .automation_models import ActorRole, PlannerDecision
from .automation_service import AutomationService
from .installer import install_repo_integration
from .models import (
    CycleResolution,
    DevelopmentPath,
    IterationReport,
    NextPrompt,
    ProjectSpec,
)
from .project_config import write_project_binding
from .service import HandoffService
from .storage import default_db_path

mcp = FastMCP(
    "handoff",
    instructions=(
        "Handoff is a local, auditable control plane between an external Planner and a "
        "replaceable coding agent. The immutable ProjectSpec goal is the mission. Planners must "
        "use one atomic PlannerDecision with a multi-role feature review; coding agents submit one "
        "causally bound report. Always inspect status and use only the process role's capabilities."
    ),
)

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


def _service() -> HandoffService:
    """创建使用默认数据库的应用服务实例。

    输入：
        无。
    输出：
        HandoffService。
    """
    return HandoffService()


def _automation_service() -> AutomationService:
    """按 MCP 进程的固定环境角色创建受限自动化服务。

    输入：
        HANDOFF_ROLE 与可选 HANDOFF_ACTOR_ID 环境变量。
    输出：
        不允许单次工具调用伪造角色的 AutomationService。
    """
    role = ActorRole(os.environ.get("HANDOFF_ROLE", ActorRole.OBSERVER.value))
    actor_id = os.environ.get("HANDOFF_ACTOR_ID", f"mcp:{role.value}")
    return AutomationService(AccessContext(actor_id, role), _service())


def _require_capability(capability: str) -> None:
    """按进程固定角色拒绝越权的兼容 MCP 写接口。

    输入：
        capability：PolicyGate 能力名称。
    输出：
        无；允许时继续。
    异常：
        AuthorizationError：当前 HANDOFF_ROLE 未获授权。
    """
    automation = _automation_service()
    PolicyGate.require(automation.context, capability)


@mcp.tool(annotations=_WRITE)
def handoff_initialize_project(
    project_id: str,
    name: str,
    goal: str,
    repo_path: str,
    constraints: list[str] | None = None,
    install_repo_files: bool = True,
) -> dict[str, Any]:
    """通过 MCP 创建或更新项目，并可安装仓库集成文件。

    输入：
        项目标识、名称、目标、仓库路径、约束和 install_repo_files 开关。
    输出：
        包含项目 JSON 与已安装文件列表的字典。
    """
    _require_capability("initialize")
    spec = ProjectSpec(
        project_id=project_id,
        name=name,
        goal=goal,
        repo_path=repo_path,
        constraints=constraints or [],
        development_path=DevelopmentPath(),
    )
    stored = _service().initialize_project(spec)
    if install_repo_files:
        installed = install_repo_integration(stored.repo_path, stored.project_id)
    else:
        installed = [write_project_binding(stored.repo_path, stored.project_id)]
    return {
        "project": stored.model_dump(mode="json"),
        "installed_files": [str(path) for path in installed],
    }


@mcp.tool(annotations=_READ)
def handoff_get_project(project_id: str) -> dict[str, Any]:
    """通过 MCP 读取项目章程。

    输入：
        project_id：项目标识。
    输出：
        ProjectSpec 的 JSON 兼容字典。
    """
    return _service().get_project(project_id).model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_submit_report(
    project_id: str,
    report: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """通过 MCP 提交一份完成的编码报告。

    输入：
        project_id：项目标识；report：报告字典；idempotency_key：可选幂等键。
    输出：
        新建或复用周期的 JSON 兼容字典。
    """
    _require_capability("legacy")
    cycle = _service().submit_report(
        project_id,
        IterationReport.model_validate(report),
        idempotency_key=idempotency_key,
    )
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_READ)
def handoff_get_pending_report(project_id: str) -> dict[str, Any]:
    """通过 MCP 读取待规划报告。

    输入：
        project_id：项目标识。
    输出：
        包含 pending 布尔值和可选 cycle 的字典。
    """
    cycle = _service().get_pending_report(project_id)
    return {"pending": cycle is not None, "cycle": cycle.model_dump(mode="json") if cycle else None}


@mcp.tool(annotations=_WRITE)
def handoff_publish_next_prompt(
    cycle_id: str,
    next_prompt: dict[str, Any],
) -> dict[str, Any]:
    """通过 MCP 为待规划周期发布唯一下一轮提示。

    输入：
        cycle_id：周期标识；next_prompt：提示字典。
    输出：
        更新后周期的 JSON 兼容字典。
    """
    _require_capability("initialize")
    cycle = _service().publish_next_prompt(cycle_id, NextPrompt.model_validate(next_prompt))
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_resolve_cycle(
    cycle_id: str,
    resolution: dict[str, Any],
) -> dict[str, Any]:
    """通过 MCP 将待规划周期决议为完成或阻塞。

    输入：
        cycle_id：周期标识；resolution：决议字典。
    输出：
        更新后周期的 JSON 兼容字典。
    """
    _require_capability("initialize")
    cycle = _service().resolve_cycle(cycle_id, CycleResolution.model_validate(resolution))
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_resume_project(project_id: str, note: str) -> dict[str, Any]:
    """通过 MCP 恢复已阻塞项目。

    输入：
        project_id：项目标识；note：阻塞解除说明。
    输出：
        恢复后项目的 JSON 兼容字典。
    """
    _require_capability("resume")
    return _service().resume_project(project_id, note).model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_claim_next_prompt(project_id: str) -> dict[str, Any]:
    """通过 MCP 一次性领取下一轮提示。

    输入：
        project_id：项目标识。
    输出：
        包含 available 布尔值和可选 cycle 的字典。
    """
    _require_capability("initialize")
    cycle = _service().claim_next_prompt(project_id)
    return {
        "available": cycle is not None,
        "cycle": cycle.model_dump(mode="json") if cycle else None,
    }


@mcp.tool(annotations=_READ)
def handoff_status(project_id: str) -> dict[str, Any]:
    """通过 MCP 查询项目状态和下一动作。

    输入：
        project_id：项目标识。
    输出：
        ProjectStatus 的 JSON 兼容字典。
    """
    return _service().status(project_id).model_dump(mode="json")


@mcp.tool(annotations=_READ)
def handoff_list_cycles(project_id: str, limit: int = 50) -> dict[str, Any]:
    """通过 MCP 查询最近周期。

    输入：
        project_id：项目标识；limit：最大数量。
    输出：
        包含 cycles 列表的字典。
    """
    cycles = _service().list_cycles(project_id, limit)
    return {"cycles": [cycle.model_dump(mode="json") for cycle in cycles]}


@mcp.tool(annotations=_READ)
def handoff_list_events(project_id: str, limit: int = 100) -> dict[str, Any]:
    """通过 MCP 查询不可变审计事件。

    输入：
        project_id：项目标识；limit：最大数量。
    输出：
        包含 events 列表的字典。
    """
    events = _service().list_events(project_id, limit)
    return {"events": [event.model_dump(mode="json") for event in events]}


@mcp.tool(annotations=_WRITE)
def handoff_commit_planner_decision(
    cycle_id: str, decision: dict[str, Any]
) -> dict[str, Any]:
    """原子提交顶层计划修订、功能审议和继续/终态决策。

    输入：
        cycle_id：awaiting_plan 周期；decision：PlannerDecision 字典。
    输出：
        决策后的周期字典。
    """
    cycle = _automation_service().commit_planner_decision(
        cycle_id, PlannerDecision.model_validate(decision)
    )
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_submit_execution_report(
    project_id: str, report: dict[str, Any]
) -> dict[str, Any]:
    """提交含 execution、来源周期和 Prompt 摘要的自动执行报告。

    输入：
        project_id 与严格 IterationReport 字典。
    输出：
        新建或幂等复用的周期字典。
    """
    cycle = _automation_service().submit_execution_report(
        project_id, IterationReport.model_validate(report)
    )
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_WRITE)
def handoff_bootstrap_idea(project_id: str, idea: str) -> dict[str, Any]:
    """由 Planner 把用户原始想法写成唯一启动简报。

    输入：
        project_id：已绑定项目；idea：不得改写的用户原始描述。
    输出：
        awaiting_plan 周期字典。
    """
    cycle = _automation_service().bootstrap_idea(project_id, idea)
    return cycle.model_dump(mode="json")


@mcp.tool(annotations=_READ)
def handoff_list_plan_revisions(project_id: str) -> dict[str, Any]:
    """只读列出不可覆盖的顶层设计版本。

    输入：
        project_id。
    输出：
        plans 数组。
    """
    plans = _automation_service().list_plan_revisions(project_id)
    return {"plans": [plan.model_dump(mode="json") for plan in plans]}


@mcp.tool(annotations=_READ)
def handoff_list_executions(project_id: str, limit: int = 100) -> dict[str, Any]:
    """只读列出执行租约、尝试、Provider 和结果绑定。

    输入：
        project_id 与 limit。
    输出：
        executions 数组。
    """
    records = _automation_service().list_executions(project_id, limit)
    return {"executions": [record.model_dump(mode="json") for record in records]}


@mcp.tool(annotations=_READ)
def handoff_list_outbox(project_id: str, limit: int = 100) -> dict[str, Any]:
    """只读列出 Planner 和编码 Agent 外部投递任务。

    输入：
        project_id 与 limit。
    输出：
        jobs 数组。
    """
    jobs = _automation_service().list_outbox(project_id, limit)
    return {"jobs": [job.model_dump(mode="json") for job in jobs]}


@mcp.tool(annotations=_READ)
def handoff_events_after(
    project_id: str, after_event_id: int = 0, limit: int = 100
) -> dict[str, Any]:
    """按游标升序读取审计事件，不领取或续租任何工作。

    输入：
        project_id、排他游标和 limit。
    输出：
        events 数组与 next_cursor。
    """
    events = _automation_service().events_after(project_id, after_event_id, limit)
    cursor = events[-1].event_id if events else after_event_id
    return {
        "events": [event.model_dump(mode="json") for event in events],
        "next_cursor": cursor,
    }


@mcp.tool(annotations=_READ)
def handoff_verify_audit(project_id: str) -> dict[str, Any]:
    """只读重算并验证项目审计哈希链。

    输入：
        project_id。
    输出：
        AuditVerification 字典。
    """
    return _automation_service().verify_audit(project_id).model_dump(mode="json")


@mcp.tool(annotations=_READ)
def handoff_health() -> dict[str, Any]:
    """返回 MCP 服务与数据库的本地健康信息。

    输入：
        无。
    输出：
        包含 ok、database、transport 和 version 的字典。
    """
    path = default_db_path()
    return {
        "ok": True,
        "database": str(path),
        "transport": "host-selected",
        "version": __version__,
    }


def main() -> None:
    """以 STDIO 传输启动 MCP 服务。

    输入：
        由 MCP 客户端通过标准输入输出传输协议消息。
    输出：
        无直接返回；阻塞运行直到客户端断开。
    """
    mcp.run(transport="stdio")


def http_main() -> None:
    """解析命令行参数并以 Streamable HTTP 启动 MCP 服务。

    输入：
        命令行中的 host、port、path 与 stateless 参数。
    输出：
        无直接返回；启动并阻塞运行 HTTP 服务。
    异常：
        argparse 错误：未显式允许时尝试绑定非回环地址。
    """
    parser = argparse.ArgumentParser(
        description="Run Handoff as a local Streamable HTTP MCP server"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--path", default="/mcp")
    parser.add_argument("--stateless", action="store_true")
    args = parser.parse_args()

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error(
            "refusing to bind the unauthenticated MCP server to a non-loopback host"
        )

    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.settings.streamable_http_path = args.path
    mcp.settings.stateless_http = args.stateless
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
