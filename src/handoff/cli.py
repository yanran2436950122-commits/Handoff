"""Handoff 命令行接口，负责项目初始化、状态流转、诊断与 MCP 服务启动。"""

from __future__ import annotations

import json
import os
import shutil
import sys
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer

from .access import AccessContext
from .automation_models import ActorRole, PlannerDecision
from .automation_service import AutomationService
from .installer import (
    inspect_plugin_installation,
    inspect_repo_integration,
    install_plugin,
    install_repo_integration,
)
from .loopd_cli import run as run_loopd
from .mcp_server import http_main as run_http_mcp
from .mcp_server import main as run_stdio_mcp
from .models import CycleResolution, IterationReport, NextPrompt, ProjectSpec
from .project_config import write_project_binding
from .service import HandoffService
from .storage import default_db_path

app = typer.Typer(
    no_args_is_help=True,
    help="连接外部 Planner 与可替换编码 Agent 的可审计无人值守工程循环。",
)


def _jsonable(value: Any) -> Any:
    """递归转换模型、枚举与路径为 JSON 可序列化值。

    输入：
        value：任意 Python 对象。
    输出：
        可交给 json.dumps 的标量、字典或列表。
    """
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    return value


def _print(value: Any) -> None:
    """以 UTF-8 友好的缩进 JSON 输出对象。

    输入：
        value：任意可转换对象。
    输出：
        无；向标准输出写入 JSON 文本。
    """
    typer.echo(json.dumps(_jsonable(value), indent=2, ensure_ascii=False, default=str))


@app.command("version")
def version() -> None:
    """打印当前 Handoff 版本。

    输入：
        无。
    输出：
        无；向标准输出写入版本字符串。
    """
    from . import __version__

    typer.echo(__version__)


@app.command("init")
def init_project(
    project_id: Annotated[str, typer.Option("--project-id")],
    name: Annotated[str, typer.Option("--name")],
    goal: Annotated[str, typer.Option("--goal")],
    repo_path: Annotated[Path, typer.Option("--repo", exists=True, file_okay=False)] = Path("."),
    constraint: Annotated[list[str] | None, typer.Option("--constraint")] = None,
    install_files: Annotated[bool, typer.Option("--install-files/--binding-only")] = True,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    """初始化项目状态并安装仓库集成或仅写入绑定。

    输入：
        项目标识、名称、目标、仓库、约束、安装模式和覆盖开关。
    输出：
        无；打印项目与已安装文件的 JSON。
    """
    service = HandoffService()
    spec = ProjectSpec(
        project_id=project_id,
        name=name,
        goal=goal,
        repo_path=str(repo_path),
        constraints=constraint or [],
    )
    stored = service.initialize_project(spec)
    installed = (
        install_repo_integration(stored.repo_path, stored.project_id, overwrite=overwrite)
        if install_files
        else [write_project_binding(stored.repo_path, stored.project_id)]
    )
    _print({"project": stored, "installed_files": [str(path) for path in installed]})


@app.command("install-repo")
def install_repo(
    project_id: Annotated[str, typer.Option("--project-id")],
    repo_path: Annotated[Path, typer.Option("--repo", exists=True, file_okay=False)] = Path("."),
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    """为已存在项目安装仓库级 Skill 与 Hook。

    输入：
        project_id、repo_path 与 overwrite。
    输出：
        无；打印已写入文件列表。
    异常：
        typer.BadParameter：传入仓库与项目绑定不一致。
    """
    project = HandoffService().get_project(project_id)
    if Path(project.repo_path).resolve() != repo_path.resolve():
        raise typer.BadParameter("--repo does not match the repository stored for this project")
    written = install_repo_integration(repo_path, project_id, overwrite=overwrite)
    _print({"installed_files": [str(path) for path in written]})


@app.command("install-plugin")
def install_plugin_command(
    scope: Annotated[str, typer.Option("--scope")] = "repo",
    repo_path: Annotated[Path, typer.Option("--repo", file_okay=False)] = Path("."),
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    """安装仓库级或个人级 Handoff 插件。

    输入：
        scope、repo_path 与 overwrite。
    输出：
        无；打印安装结果 JSON。
    异常：
        typer.BadParameter：scope 不是 repo 或 personal。
    """
    if scope not in {"repo", "personal"}:
        raise typer.BadParameter("--scope must be repo or personal")
    _print(
        install_plugin(
            scope=scope,  # type: ignore[arg-type]
            repo_path=repo_path,
            overwrite=overwrite,
        )
    )


@app.command("report")
def submit_report(
    project_id: Annotated[str, typer.Option("--project-id")],
    file: Annotated[Path, typer.Option("--file", exists=True, dir_okay=False)],
    idempotency_key: Annotated[str | None, typer.Option("--idempotency-key")] = None,
) -> None:
    """从 JSON 文件读取并提交迭代报告。

    输入：
        project_id、报告文件路径和可选幂等键。
    输出：
        无；打印周期 JSON。
    """
    report = IterationReport.model_validate_json(file.read_text(encoding="utf-8"))
    _print(HandoffService().submit_report(project_id, report, idempotency_key=idempotency_key))


@app.command("bootstrap")
def bootstrap_report(
    project_id: Annotated[str, typer.Option("--project-id")],
    summary: Annotated[str, typer.Option("--summary")],
    phase: Annotated[str, typer.Option("--phase")] = "foundation",
) -> None:
    """为尚无周期的项目提交启动简报。

    输入：
        project_id、summary 与 phase。
    输出：
        无；打印新建周期 JSON。
    """
    report = IterationReport(
        summary=summary,
        completed=[],
        recommended_next_step="Plan the first bounded implementation cycle.",
        phase=phase,
        agent_kind="operator",
        metadata={"source": "cli_bootstrap"},
    )
    _print(HandoffService().submit_report(project_id, report))


@app.command("pending")
def pending_report(project_id: Annotated[str, typer.Option("--project-id")]) -> None:
    """查询并打印当前待规划报告。

    输入：
        project_id。
    输出：
        无；打印 pending 标志与可选周期。
    """
    cycle = HandoffService().get_pending_report(project_id)
    _print({"pending": cycle is not None, "cycle": cycle})


@app.command("publish")
def publish_prompt(
    cycle_id: Annotated[str, typer.Option("--cycle-id")],
    file: Annotated[Path, typer.Option("--file", exists=True, dir_okay=False)],
) -> None:
    """从 JSON 文件读取并发布下一轮提示。

    输入：
        cycle_id 与提示文件路径。
    输出：
        无；打印更新后周期。
    """
    prompt = NextPrompt.model_validate_json(file.read_text(encoding="utf-8"))
    _print(HandoffService().publish_next_prompt(cycle_id, prompt))


@app.command("resolve")
def resolve_cycle(
    cycle_id: Annotated[str, typer.Option("--cycle-id")],
    outcome: Annotated[str, typer.Option("--outcome")],
    summary: Annotated[str, typer.Option("--summary")],
    evidence: Annotated[list[str] | None, typer.Option("--evidence")] = None,
    question: Annotated[list[str] | None, typer.Option("--question")] = None,
) -> None:
    """将待规划周期标记为完成或阻塞。

    输入：
        cycle_id、outcome、summary、evidence 与 question。
    输出：
        无；打印决议后的周期。
    """
    resolution = CycleResolution(
        outcome=outcome,
        summary=summary,
        evidence=evidence or [],
        questions=question or [],
        resolved_by="cli",
    )
    _print(HandoffService().resolve_cycle(cycle_id, resolution))


@app.command("resume")
def resume_project(
    project_id: Annotated[str, typer.Option("--project-id")],
    note: Annotated[str, typer.Option("--note")],
) -> None:
    """恢复被阻塞的项目。

    输入：
        project_id 与 note。
    输出：
        无；打印恢复后的项目。
    """
    _print(HandoffService().resume_project(project_id, note))


@app.command("next")
def next_prompt(project_id: Annotated[str, typer.Option("--project-id")]) -> None:
    """领取并打印下一轮提示。

    输入：
        project_id。
    输出：
        无；打印 available 标志与可选周期。
    """
    cycle = HandoffService().claim_next_prompt(project_id)
    _print({"available": cycle is not None, "cycle": cycle})


@app.command("status")
def status(project_id: Annotated[str, typer.Option("--project-id")]) -> None:
    """打印项目状态与下一动作。

    输入：
        project_id。
    输出：
        无；打印 ProjectStatus JSON。
    """
    _print(HandoffService().status(project_id))


@app.command("cycles")
def cycles(
    project_id: Annotated[str, typer.Option("--project-id")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 50,
) -> None:
    """打印项目最近周期。

    输入：
        project_id 与 limit。
    输出：
        无；打印周期数组。
    """
    _print(HandoffService().list_cycles(project_id, limit))


@app.command("events")
def events(
    project_id: Annotated[str, typer.Option("--project-id")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 100,
    after_event_id: Annotated[int | None, typer.Option("--after-event-id", min=0)] = None,
) -> None:
    """打印项目最近审计事件。

    输入：
        project_id、limit 与可选排他游标。
    输出：
        无；打印事件数组。
    """
    service = HandoffService()
    _print(
        service.store.list_events(
            project_id,
            limit,
            after_event_id=after_event_id,
            ascending=after_event_id is not None,
        )
    )


def _observer_service() -> AutomationService:
    """为 CLI 只读命令创建明确 observer 角色服务。

    输入：
        无。
    输出：
        只能调用 read 能力的 AutomationService。
    """
    return AutomationService(AccessContext("cli:observer", ActorRole.OBSERVER))


@app.command("plans")
def plans(project_id: Annotated[str, typer.Option("--project-id")]) -> None:
    """只读打印全部顶层设计修订。

    输入：
        project_id。
    输出：
        无；打印 PlanRevision JSON 数组。
    """
    _print(_observer_service().list_plan_revisions(project_id))


@app.command("executions")
def executions(
    project_id: Annotated[str, typer.Option("--project-id")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 100,
) -> None:
    """只读打印执行租约、尝试和结果历史。

    输入：
        project_id 与 limit。
    输出：
        无；打印 ExecutionRecord JSON 数组。
    """
    _print(_observer_service().list_executions(project_id, limit))


@app.command("outbox")
def outbox(
    project_id: Annotated[str, typer.Option("--project-id")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 100,
) -> None:
    """只读打印外部 Planner 与编码 Agent 投递任务。

    输入：
        project_id 与 limit。
    输出：
        无；打印 OutboxJob JSON 数组。
    """
    _print(_observer_service().list_outbox(project_id, limit))


@app.command("audit-verify")
def audit_verify(project_id: Annotated[str, typer.Option("--project-id")]) -> None:
    """只读校验不可变审计事件哈希链。

    输入：
        project_id。
    输出：
        无；打印 AuditVerification，失败时退出码 1。
    """
    result = _observer_service().verify_audit(project_id)
    _print(result)
    if not result.valid:
        raise typer.Exit(code=1)


@app.command("planner-decide")
def planner_decide(
    cycle_id: Annotated[str, typer.Option("--cycle-id")],
    file: Annotated[Path, typer.Option("--file", exists=True, dir_okay=False)],
) -> None:
    """从 JSON 文件原子提交 PlannerDecision。

    输入：
        cycle_id 与 UTF-8 JSON 文件。
    输出：
        无；打印决策后的周期。
    """
    decision = PlannerDecision.model_validate_json(file.read_text(encoding="utf-8"))
    automation = AutomationService(AccessContext("cli:planner", ActorRole.PLANNER))
    _print(automation.commit_planner_decision(cycle_id, decision))


@app.command("run")
def run_runtime(
    project_id: Annotated[str, typer.Option("--project-id")],
    once: Annotated[bool, typer.Option("--once")] = False,
    codex_executable: Annotated[str, typer.Option("--codex")] = "codex",
    workspace_agent_id: Annotated[str | None, typer.Option("--workspace-agent-id")] = None,
) -> None:
    """运行本地无人值守控制循环并在项目完成或阻塞时退出。

    输入：
        project_id、单 tick 开关、Codex 路径和可选 Workspace Agent ID。
    输出：
        无；每个 tick 输出一行 JSON，终态后正常返回。
    异常：
        typer.BadParameter：Workspace Agent 模式缺少 HANDOFF_WORKSPACE_AGENT_TOKEN。
    """
    run_loopd(project_id, once, codex_executable, workspace_agent_id)


@app.command("doctor")
def doctor(
    repo_path: Annotated[Path, typer.Option("--repo", exists=True, file_okay=False)] = Path("."),
    integration_mode: Annotated[str, typer.Option("--integration")] = "either",
    plugin_home: Annotated[Path | None, typer.Option("--plugin-home", file_okay=False)] = None,
) -> None:
    """诊断数据库、MCP 可执行文件、仓库绑定与插件/仓库集成。

    输入：
        repo_path、integration_mode 与可选 plugin_home。
    输出：
        无；打印诊断 JSON，失败时以退出码 1 结束。
    异常：
        typer.BadParameter：integration_mode 非法。
    """
    if integration_mode not in {"either", "repo", "plugin"}:
        raise typer.BadParameter("--integration must be either, repo, or plugin")

    integration = inspect_repo_integration(repo_path)
    personal_plugin = inspect_plugin_installation(scope="personal", home=plugin_home)
    repo_plugin = inspect_plugin_installation(scope="repo", repo_path=repo_path)
    project_id = integration.get("project_id")
    executable = shutil.which("handoff-mcp")

    repo_ready = all(
        bool(integration[key])
        for key in (
            "codex_hook",
            "autonomous_skill",
            "autonomous_skill_ui",
        )
    )
    plugin_keys = (
        "manifest",
        "mcp",
        "hook",
        "hook_script",
        "autonomous_skill",
        "autonomous_skill_ui",
        "marketplace_file",
        "marketplace_entry",
    )
    personal_plugin_ready = all(bool(personal_plugin[key]) for key in plugin_keys)
    repo_plugin_ready = all(bool(repo_plugin[key]) for key in plugin_keys)
    plugin_ready = personal_plugin_ready or repo_plugin_ready
    if integration_mode == "repo":
        selected_integration_ready = repo_ready
    elif integration_mode == "plugin":
        selected_integration_ready = plugin_ready
    else:
        selected_integration_ready = repo_ready or plugin_ready

    checks: dict[str, Any] = {
        "python": sys.version.split()[0],
        "database": str(default_db_path()),
        "database_parent_writable": os.access(default_db_path().parent, os.W_OK),
        "handoff_mcp_executable": executable,
        "integration_mode": integration_mode,
        "repo_integration": integration,
        "personal_plugin": personal_plugin,
        "repo_plugin": repo_plugin,
        "selected_integration_ready": selected_integration_ready,
    }
    if project_id:
        try:
            checks["status"] = HandoffService().status(str(project_id)).model_dump(mode="json")
        except Exception as exc:
            checks["status_error"] = str(exc)
    required = [
        checks["database_parent_writable"],
        bool(executable),
        integration["binding"],
        selected_integration_ready,
        "status_error" not in checks,
    ]
    checks["ok"] = all(required)
    _print(checks)
    if not checks["ok"]:
        raise typer.Exit(code=1)


@app.command("mcp")
def mcp() -> None:
    """通过 CLI 子命令启动 STDIO MCP。

    输入：
        无。
    输出：
        无直接返回；进入 MCP 服务循环。
    """
    run_stdio_mcp()


@app.command(
    "serve-http",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def serve_http(ctx: typer.Context) -> None:
    """把额外 CLI 参数转交给 HTTP MCP 启动入口。

    输入：
        ctx：Typer 上下文，包含未解析的 HTTP 参数。
    输出：
        无直接返回；进入 Streamable HTTP 服务循环。
    """
    sys.argv = ["handoff-mcp-http", *ctx.args]
    run_http_mcp()


if __name__ == "__main__":
    app()
