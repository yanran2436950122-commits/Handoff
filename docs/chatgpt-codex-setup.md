# ChatGPT 与 Codex 当前适配配置

本文描述 Handoff `v0.3` 的首个 Provider 组合。核心架构不限定 OpenAI 产品；未来 Provider
应实现 `PlannerTrigger` 或 `CodingAgentController`，不得修改领域状态机来加入厂商特判。

> 当前成熟度：本地控制面与 Fake Provider 自动化测试已通过；真实 ChatGPT/Codex 至少两轮
> 无人闭环仍是发布前独立验收项。参阅 [实现审计](audit.md)。

## 先选择运行表面

### ChatGPT desktop 本地项目

这是当前本地 STDIO MCP 的首选验收路径。在 ChatGPT desktop 的 Work/Codex 中选择目标仓库，
安装 Handoff 插件，新建任务，并从该任务创建 Scheduled task。桌面 host 可以访问仓库、Skill、
`handoff-mcp` 和本机 Codex；机器与应用必须保持运行。

### ChatGPT Web

ChatGPT Web 的 Work/Scheduled task 可以使用该会话可用的插件、Skill、上传内容和已连接工具，
但不能直接访问电脑文件夹，也不能启动本地 `handoff-mcp` 命令。纯 Web 路径必须使用经过认证、
可由工作区访问的远程 MCP/App；内置回环 HTTP 服务不得直接暴露公网。

### Workspace Agent

`WorkspaceAgentPlannerTrigger` 可以调用官方 Trigger API 唤醒 Planner。Trigger 只负责唤醒；
Planner 仍必须通过 Handoff MCP 读取待规划报告并提交 `PlannerDecision`。该路径要求工作区资格、
Agent ID、访问令牌以及安全的远程 MCP/App 部署。

详细矩阵与计费边界见 [OpenAI 部署路径与成本边界](openai-deployment-options.md)。

## 1. 安装 Handoff

POSIX shell：

```bash
uv tool install .
handoff version
```

PowerShell：

```powershell
Set-Location D:\pyProject\Handoff
& "D:\uv\uv.exe" tool install --force .
$env:Path = "D:\uv;D:\codex;$env:USERPROFILE\.local\bin;$env:Path"
handoff version
```

路径不同则替换示例。完整排障见 [Windows 安装与 PATH 排障](windows-installation.md)。

## 2. 初始化目标仓库

```powershell
handoff init `
  --project-id demo `
  --name "演示" `
  --goal "明确目标，验证后停止" `
  --repo "D:\path\to\target-repository" `
  --constraint "不得扩大产品范围"
```

默认安装：

- `.handoff/project.json`：本地项目绑定；
- `.agents/skills/handoff-autonomous-loop`：Planner/Coding Agent/Observer 共用 Skill；
- `.codex/hooks.json` 与 Stop Hook：快速采集 Codex 最终报告。

`--binding-only` 只写项目绑定。如果此前使用过它，补装仓库集成：

```powershell
handoff install-repo --project-id demo --repo "D:\path\to\target-repository"
```

## 3. 安装 Planner 插件

```powershell
handoff install-plugin --scope personal
handoff doctor --repo "D:\path\to\target-repository" --integration repo
handoff doctor --repo "D:\path\to\target-repository" --integration plugin
```

personal 插件把 MCP 进程固定为 `planner` 角色。安装后重启客户端并新建任务；旧任务不保证自动刷新
插件、Skill 与 MCP 清单。在 ChatGPT 中应从 Work 或 Codex 表面查找插件；是否显示 Personal/
Created by me 取决于当前账号资格和工作区策略。

默认 Codex 链路不要求 Codex 直接调用 Handoff MCP。只有明确需要 Executor MCP 时，才额外安装
仓库插件，它会把 MCP 进程固定为 `executor`：

```powershell
handoff install-plugin --scope repo --repo "D:\path\to\target-repository"
```

## 4. 创建 Planner 任务

先在普通任务中测试：

```text
$handoff-autonomous-loop
检查当前绑定 Handoff 项目。严格按 action_required 选择唯一路径；只在 plan_report 时读取报告、
全部 PlanRevision 与不可漂移 goal，完成至少三个角色的功能必要性审议，并用稳定 command_id
原子提交一个 PlannerDecision。其他状态只读返回，不发明任务，不提升权限。项目 completed 或
blocked 后停止写入。
```

确认任务能读取 Handoff 状态后，从同一任务创建分钟级 Scheduled task。使用已有任务而非每次创建
独立任务，才能保留稳定上下文；持久事实仍以 Handoff 数据库为准，不能只依赖聊天历史。

如果使用 Workspace Agent push：

```powershell
$env:HANDOFF_WORKSPACE_AGENT_TOKEN = "<仅写入当前进程的令牌>"
handoff run --project-id demo --workspace-agent-id "<agent-id>"
```

不要把令牌写进 `.env` 后提交，也不要写进 `.handoff/project.json`、报告或日志。

## 5. 启动 Codex Executor

目标仓库必须已经包含绑定、统一 Skill 和 Stop Hook：

```powershell
handoff doctor --repo "D:\path\to\target-repository" --integration repo
handoff run --project-id demo --codex "D:\codex\codex.exe"
```

`handoff run` 领取 Executor Outbox、建立 execution lease，再通过 `CodexExecController` 启动
`codex exec --json`。Prompt 显式调用统一 Skill，并携带：

- `Execution ID`；
- `Source cycle ID`；
- `Prompt digest`。

Codex 最终报告必须逐字复制这三个字段。Stop Hook 和 Controller 都可能观察到报告，但数据库只会
接受一个结果周期。

## 6. 只读诊断

```powershell
handoff status --project-id demo
handoff plans --project-id demo
handoff executions --project-id demo
handoff outbox --project-id demo
handoff events --project-id demo --after-event-id 0
handoff audit-verify --project-id demo
```

常见 `action_required`：

| 状态 | 含义 | 处理者 |
|---|---|---|
| `bootstrap_report` | 尚未提交用户原始想法 | Planner 调用 bootstrap 工具 |
| `plan_report` | 等待顶层计划或下一轮决策 | Planner |
| `claim_prompt` / `execute_prompt` | 已有执行任务 | 本地 runtime |
| `project_blocked` | 已安全熔断 | Observer 审计，Admin 明确处理 |
| `project_complete` | 已完成 | runtime 退出，不再制造工作 |

人工审计只使用读取命令，不领取任务、不续租、不直接编辑 SQLite。

## 7. 发布前真实验收

必须在目标账号和机器上验证：

1. Planner 自动提交首个决策；
2. Codex 自动执行并提交强因果报告；
3. Planner 根据报告自动发布第二轮或终态；
4. 至少完成两轮 Prompt/报告；
5. 最终 `completed` 或安全 `blocked`，runtime 自动退出；
6. 循环运行期间持续读取 events，不改变租约或状态；
7. `handoff audit-verify` 通过。

在这些证据形成前，只能声明控制面和模拟闭环完成，不能声明真实 ChatGPT/Codex 无人闭环完成。
