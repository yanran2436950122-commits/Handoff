# Handoff

Handoff 是一个本地、可恢复、可审计的外部工程循环：用户只给出项目想法，外部 Planner 维护顶层设计和每轮验收，编码 Agent 执行一个有边界任务并回传结构化报告，系统循环到明确完成或安全阻塞。

当前首选接入是 ChatGPT Scheduled task + Codex，但核心只依赖两个通用端口：`PlannerTrigger` 和 `CodingAgentController`。以后接 Claude Code、DeepSeek Web/Agent 或其他模型时只增加适配器，不修改状态机；是否新增适配器仍须经过多角色必要性审议。

```text
用户想法（一次）
       │
       ▼
ChatGPT Planner / 其他 Planner
  顶层计划 + 功能必要性审议 + 单轮决策
       │
       ▼
Handoff SQLite（计划、状态、租约、Outbox、哈希审计）
       │
       ▼
handoff-loopd ──► Codex / 其他 Coding Agent
       ▲                    │
       └──── 因果报告 ──────┘
```

## 产品边界

- `ProjectSpec.goal` 是不可漂移的项目使命。
- Handoff 只解决 Planner 与编码 Agent 的无人交付、恢复和审计，不扩张成通用多智能体编排器。
- 每个继续决策都必须包含至少三个不同角色的功能必要性审议；未判定 `required` 的功能不能实施。
- 危险操作、外部发布、权限弱化、缺少凭据或必须由人决定的产品问题会使项目安全 `blocked`，不会被自动批准。
- 人工可随时只读查看计划、状态、执行、Outbox 与事件，不领取任务、不续租、不暂停循环。

## v0.3 核心保证

- Planner 用一个原子 `PlannerDecision` 同时提交可选计划修订与下一 Prompt/终态。
- Prompt 通过事务型 Outbox 投递；外部调用采用至少一次、内部提交幂等的收敛语义。
- 每次执行有 owner、attempt、短 lease、provider、Prompt digest、可验证进程身份和结果周期；控制面硬截止时间不依赖适配器自律。
- 报告必须绑定 `execution_id`、`responds_to_cycle_id` 与 `prompt_digest`；Hook 和 Controller 双采集只生成一个周期。
- runtime 有单项目领导租约、超时、最大周期、最大执行尝试、连续失败和总时长熔断。
- 审计事件只追加，并由 SQLite 触发器禁止 UPDATE/DELETE；SHA-256 链还会交叉校验报告、Prompt 与 PlanRevision 正文摘要。
- MCP 进程角色固定在环境中，Planner、Executor、Controller、Observer 与 Admin 能力分离。

## 安装

要求 Python 3.11+：

```bash
uv tool install .
handoff version
```

初始化目标仓库。默认的 `--install-files` 会同时写入项目绑定、仓库级统一 Skill 和 Codex Stop Hook；这里的 `goal` 就是后续 Planner 不得漂移的使命：

```bash
handoff init \
  --project-id my-project \
  --name "我的项目" \
  --goal "实现已定义的目标，证据满足后停止" \
  --repo /absolute/path/to/repository \
  --constraint "不得扩大产品范围"

```

只有在明确不希望安装仓库 Skill 与 Hook 时才使用 `--binding-only`；之后若要补装，可运行 `handoff install-repo --project-id my-project --repo /absolute/path/to/repository`。

初始化后，用户可以直接在固定 Planner 会话提出原始想法；Planner 在 `bootstrap_report` 状态调用 `handoff_bootstrap_idea`，无需用户再执行一轮命令。`handoff bootstrap` 只保留为 Admin/离线兼容入口。

安装插件并在客户端中信任 Hook：

```bash
handoff install-plugin --scope personal
handoff doctor --repo /absolute/path/to/repository --integration repo
handoff doctor --repo /absolute/path/to/repository --integration plugin
```

personal 插件为 ChatGPT 提供统一 Skill，并把其 MCP 进程固定为 Planner 角色。`handoff init` 安装的仓库集成为 Codex 提供同一 Skill 与 Stop Hook；默认 `CodexExecController` 通过 Hook/最终消息收集报告，并不要求 Codex 直接调用 MCP。只有确实需要 Codex 使用 Executor MCP 时，才额外执行 `handoff install-plugin --scope repo --repo /absolute/path/to/repository`；该插件的 MCP 进程固定为 Executor 角色。CLI 负责一次性管理操作。凭据不写入 SQLite、报告或项目绑定。

## 无人值守运行

在固定 Planner 会话创建 Scheduled task，让它按分钟执行 `$handoff-autonomous-loop`。统一 Skill 会根据状态进入 Planner、Coding Agent 或 Observer 路径；写权限仍由内部 Handoff MCP 的固定进程角色强制执行。Scheduled task 是轮询 Planner；它不是即时回调，桌面应用和机器必须保持可运行。

启动本地控制循环：

```bash
handoff run --project-id my-project
# 等价的独立守护入口：handoff-loopd --project-id my-project
```

`handoff-loopd` 使用 `CodexExecController` 启动 `codex exec --json`。可选 Workspace Agent push Planner：

```bash
export HANDOFF_WORKSPACE_AGENT_TOKEN="..."
handoff run --project-id my-project --workspace-agent-id <agent-id>
```

PowerShell 使用：

```powershell
$env:HANDOFF_WORKSPACE_AGENT_TOKEN = "..."
handoff run --project-id my-project --workspace-agent-id <agent-id>
```

Stop Hook 只快速采集报告；不等待 Planner，也不负责重新唤醒编码 Agent。重新唤醒由独立 runtime 完成。

## 不打断循环的审计

```bash
handoff status --project-id my-project
handoff plans --project-id my-project
handoff executions --project-id my-project
handoff outbox --project-id my-project
handoff events --project-id my-project --after-event-id 0
handoff audit-verify --project-id my-project
```

## 开发验证

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest
uv build
```

## 文档

- [v0.3 架构](docs/architecture.md)
- [无人值守部署与运行](docs/autonomous-loop.md)
- [协议](docs/protocol.md)
- [API 参考](docs/api-reference.md)
- [审计](docs/audit.md)
- [安全说明](SECURITY.md)
