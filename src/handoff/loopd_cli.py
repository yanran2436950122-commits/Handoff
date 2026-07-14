"""独立 handoff-loopd 命令入口，启动单项目无人值守控制循环。"""

from __future__ import annotations

import json
import os
from typing import Annotated

import typer

from .adapters import (
    ChatGPTScheduledPlannerTrigger,
    CodexExecController,
    WorkspaceAgentPlannerTrigger,
)
from .automation_models import RuntimeTickResult
from .daemon import run_loop
from .runtime import LoopRuntime


def _emit(result: RuntimeTickResult) -> None:
    """把一个 runtime tick 作为 UTF-8 JSON 行输出。

    输入：
        result：RuntimeTickResult。
    输出：
        无；向 stdout 写入一行 JSON。
    """
    typer.echo(json.dumps(result.model_dump(mode="json"), ensure_ascii=False, default=str))


def run(
    project_id: Annotated[str, typer.Option("--project-id")],
    once: Annotated[bool, typer.Option("--once")] = False,
    codex_executable: Annotated[str, typer.Option("--codex")] = "codex",
    workspace_agent_id: Annotated[str | None, typer.Option("--workspace-agent-id")] = None,
) -> None:
    """启动 Scheduled/Workspace Planner 与编码 Agent 控制循环。

    输入：
        project_id、单 tick 开关、Codex 路径和可选 Workspace Agent ID。
    输出：
        无；每次 tick 输出 JSON，项目终态时退出。
    异常：
        typer.BadParameter：Workspace Agent 模式缺少环境令牌。
    """
    if workspace_agent_id:
        token = os.environ.get("HANDOFF_WORKSPACE_AGENT_TOKEN")
        if not token:
            raise typer.BadParameter(
                "HANDOFF_WORKSPACE_AGENT_TOKEN is required with --workspace-agent-id"
            )
        planner = WorkspaceAgentPlannerTrigger(
            workspace_agent_id,
            token,
            conversation_key=os.environ.get("HANDOFF_CONVERSATION_KEY"),
        )
    else:
        planner = ChatGPTScheduledPlannerTrigger()
    runtime = LoopRuntime(planner, CodexExecController(codex_executable))
    if once:
        _emit(runtime.tick(project_id))
        return
    run_loop(runtime, project_id, on_tick=_emit)


def main() -> None:
    """解析 handoff-loopd 参数并执行 run。

    输入：
        进程命令行参数。
    输出：
        无；Typer 负责帮助、校验和退出码。
    """
    typer.run(run)


if __name__ == "__main__":
    main()
