# ChatGPT 与 Codex 当前适配配置

本文只描述 v0.3 的首个 Provider 组合；核心架构不限定它们。完整运行说明见 [无人值守部署与运行](autonomous-loop.md)。

## ChatGPT Planner

个人客户端安装 personal 插件后，MCP 固定为 `planner` 角色。创建一个固定会话 Scheduled task，每分钟调用 `$handoff-autonomous-loop`。统一 Skill 根据状态选择 Planner 路径，只在 `plan_report` 时读取报告、PlanRevision 和原始 goal，并提交一个带稳定 `command_id` 的原子 PlannerDecision。

Scheduled task 不保证即时触发，桌面客户端和机器必须运行。可用 Workspace Agent Trigger 替换轮询唤醒，但结果仍通过 MCP 写回 Handoff。

## Codex Executor

目标仓库必须有 `.handoff/project.json`、统一 Skill 和 Stop Hook。默认 `handoff init` 会安装这三项；`handoff run` 领取 Outbox、建立 execution lease，并通过当前 `CodexExecController` 发送自包含 Prompt。Prompt 显式调用 `$handoff-autonomous-loop`，由三个因果字段选择 Coding Agent 路径。未来 Controller 可替换，核心运行时不依赖 Codex 类型。

Codex 最终报告必须复制三个因果字段。Stop Hook 与 Controller 都可能采集，数据库只接受一个 result cycle。此默认链路不要求 Codex 直接调用 Handoff MCP；如确需直接调用，可额外安装仓库级插件，其 MCP 进程固定为 `executor` 角色。

## 一次性命令

POSIX shell：

```bash
uv tool install .
handoff init --project-id demo --name "演示" --goal "明确目标，验证后停止" --repo /absolute/path/to/repository
handoff install-plugin --scope personal
handoff doctor --repo /absolute/path/to/repository --integration repo
handoff doctor --repo /absolute/path/to/repository --integration plugin
handoff run --project-id demo
```

PowerShell：

```powershell
uv tool install .
handoff init --project-id demo --name "演示" --goal "明确目标，验证后停止" --repo "<仓库绝对路径>"
handoff install-plugin --scope personal
handoff doctor --repo "<仓库绝对路径>" --integration repo
handoff doctor --repo "<仓库绝对路径>" --integration plugin
handoff run --project-id demo
```

`--binding-only` 只写 `.handoff/project.json`，不会安装 Codex 所需的仓库 Skill 与 Stop Hook；若之前使用过该选项，运行：

```powershell
handoff install-repo --project-id demo --repo "<仓库绝对路径>"
```

当 `codex` 不在 `PATH` 时，把可执行文件的绝对路径传给 runtime：

```powershell
handoff run --project-id demo --codex "<codex.exe 的绝对路径>"
```

可选的 Executor MCP 插件不是默认链路的前置条件：

```powershell
handoff install-plugin --scope repo --repo "<仓库绝对路径>"
```

## 诊断

```bash
handoff status --project-id demo
handoff plans --project-id demo
handoff executions --project-id demo
handoff outbox --project-id demo
handoff audit-verify --project-id demo
```

`bootstrap_report` 表示缺启动简报；`plan_report` 等待 Planner；`claim_prompt`/`execute_prompt` 由 runtime 处理；`project_blocked` 需先审计原因；`project_complete` 后 runtime 退出。
