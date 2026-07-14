# Handoff API 参考（v0.3）

本文只记录 v0.3 的公开入口和集成契约，不枚举下划线前缀的实现细节。Python 包的稳定顶层导出以 `handoff.__all__` 为准；未从顶层导出的模块可用于仓库内扩展，但升级时应复核其签名。

## Python 顶层 API

`handoff` 导出：

- `ProjectSpec`：不可漂移的项目使命、仓库绑定、约束和自动化预算。
- `IterationReport`：编码 Agent 的结构化结果；自动执行时还需三个因果字段。
- `NextPrompt`：单轮目标、验收标准、检查、约束和停止条件。
- `CycleResolution`：`complete` 或 `blocked` 终态决议。
- `HandoffService`：兼容状态机的应用服务。
- `__version__`：当前包版本。

基础用法：

```python
from handoff import HandoffService, ProjectSpec

service = HandoffService()
project = service.initialize_project(
    ProjectSpec(
        project_id="demo",
        name="Demo",
        goal="完成已定义目标并在证据满足后停止",
        repo_path="/absolute/path/to/repository",
    )
)
status = service.status(project.project_id)
```

## 领域模型

### `handoff.models`

- 枚举：`CycleStatus`、`ProjectState`、`DevelopmentPhase`、`WorkflowAction`、`ResolutionOutcome`。
- 项目：`DevelopmentPath`、`AutomationPolicy`、`ProjectSpec`。
- 周期：`TestResult`、`GitSnapshot`、`IterationReport`、`NextPrompt`、`CycleResolution`、`CycleRecord`。
- 审计视图：`EventRecord`、`ProjectStatus`。

### `handoff.automation_models`

- 权限与状态：`ActorRole`、`ExecutionStatus`、`OutboxStatus`。
- Planner：`PlanRevisionInput`、`FeatureReview`、`PlanRevision`、`PlannerDecision`。
- 执行：`ExecutionRecord`、`OutboxJob`、`PlannerDispatch`、`ControllerHandle`、`ControllerResult`、`RuntimeTickResult`。
- 审计：`AuditVerification`。

关键约束：

- `PlannerDecision(action="continue")` 必须带 `NextPrompt` 和 `decision="required"` 的 `FeatureReview`；首轮还需计划修订。
- `FeatureReview.reviewer_roles` 至少包含三个不同角色。
- 完成决议必须至少包含一项 evidence。
- 自动执行报告必须让 `execution_id`、`responds_to_cycle_id`、`prompt_digest` 与执行记录逐字一致。

## 服务与权限

### `handoff.service.HandoffService`

兼容状态机与管理接口：

- `initialize_project(spec)`、`get_project(project_id)`、`find_project_by_repo(repo_path)`。
- `submit_report(...)`、`get_pending_report(project_id)`。
- `publish_next_prompt(cycle_id, prompt)`、`resolve_cycle(cycle_id, resolution)`。
- `resume_project(project_id, note)`、`claim_next_prompt(project_id)`。
- `list_cycles(...)`、`list_events(...)`、`status(project_id)`。

无人循环应优先使用下面的受角色约束服务，不直接拼装兼容状态转换。

### `handoff.access`

- `AccessContext(actor_id, role)`：由受信任入口创建的不可变主体上下文。
- `PolicyGate.require(context, capability)`：执行 `read`、`initialize`、`bootstrap`、`plan`、`execute`、`control`、`resume`、`legacy` 能力检查。

角色能力：Planner 可 bootstrap/plan，Executor 可 execute，Controller 可 execute/control，Observer 只读，Admin 拥有全部管理与兼容能力。MCP 角色来自进程环境，不能由单次工具调用覆盖。

### `handoff.automation_service.AutomationService`

- `commit_planner_decision(cycle_id, decision)`：原子提交计划修订、功能审议和继续/终态决策。
- `bootstrap_idea(project_id, idea)`：把原始用户想法写为唯一启动简报。
- `submit_execution_report(project_id, report)`：提交因果绑定报告并幂等收敛。
- `list_plan_revisions(...)`、`list_executions(...)`、`list_outbox(...)`。
- `events_after(...)`、`verify_audit(project_id)`、`status(project_id)`。

## 自动化控制面

### `handoff.automation_store.AutomationStore`

持久化层提供原子 Planner 决策、Outbox 租约、execution 租约与心跳、runtime leader 租约、失败/重试、项目熔断和审计链验证。主要入口包括：

- `commit_planner_decision(...)`、`list_plan_revisions(...)`。
- `claim_outbox(...)`、`complete_outbox(...)`、`retry_outbox(...)`。
- `acquire_execution(...)`、`claim_expired_execution(...)`、`mark_execution_running(...)`、`renew_execution(...)`、`fail_execution(...)`。
- `get_execution(...)`、`get_active_execution(...)`、`list_executions(...)`、`list_outbox(...)`。
- `acquire_runtime_lease(...)`、`runtime_started_at(...)`、`record_runtime_result(...)`。
- `verify_audit_chain(project_id)`、`block_project(...)`。

这些方法要求调用者遵守租约 owner、状态和幂等约束；普通集成优先通过 `AutomationService` 或 `LoopRuntime`。

### `handoff.runtime.LoopRuntime`

- 构造参数：`PlannerTrigger`、`CodingAgentController`，以及可选 `HandoffService`、owner 和 `PromptRenderer`。
- `tick(project_id)`：取得单项目 leader lease，并至多推进一个可恢复控制动作，返回 `RuntimeTickResult`。

### `handoff.daemon`

- `run_loop(runtime, project_id, on_tick=None, max_ticks=None)`：按项目轮询策略调用 `tick`，直到完成、阻塞或测试上限。

### `handoff.prompt_renderer`

- `PromptRenderer.render(project, plan, cycle, execution)`：确定性渲染使命、计划、单轮 Prompt、验收标准和三个因果字段；不负责规划新需求。

## Provider 扩展端口

`handoff.adapters` 公开：

- `PlannerRequest` 与 `PlannerTrigger`：外部 Planner 唤醒契约；`trigger(request)` 返回 `PlannerDispatch`。
- `ExecutionRequest` 与 `CodingAgentController`：编码 Agent 执行契约；实现需提供 `provider`、可管理取消能力、`execute(...)` 和 `cancel(handle)`。
- `ChatGPTScheduledPlannerTrigger`：分钟级轮询模式的 ChatGPT Planner 回执适配器。
- `WorkspaceAgentPlannerTrigger`：可选 Workspace Agent push 适配器。
- `CodexExecController`：当前 `codex exec --json` 实现，负责有界输出、超时、进程身份和定向取消。

接入其他 LLM 或 Agent 时实现上述两个 Protocol，不把 Provider 特判写入领域状态机。

## 存储、解析与安装模块

- `handoff.storage.SQLiteStore`：项目、周期和不可变事件的 SQLite 存储；`default_db_path()` 返回默认数据库位置。
- `handoff.report_parser`：`has_handoff_report`、`extract_handoff_report`、`parse_handoff_report` 解析显式报告区块。
- `handoff.project_config`：读取或写入 `.handoff/project.json` 仓库绑定。
- `handoff.git_snapshot`：采集报告时的 Git 摘要。
- `handoff.installer`：`install_repo_integration`、`install_plugin` 及对应检查函数。
- `handoff.codex_hook`：`process_stop_event` 处理 Stop Hook 输入；`main` 是 Hook 进程入口。
- `handoff.errors`：领域、授权、租约、幂等、使命漂移和预算错误类型。

## CLI

安装包提供五个可执行入口：

- `handoff`：管理、观察与 runtime 命令。
- `handoff-loopd`：独立单项目守护循环。
- `handoff-mcp`：STDIO MCP。
- `handoff-mcp-http`：Streamable HTTP MCP。
- `handoff-codex-stop`：Codex Stop Hook。

`handoff` 子命令：

- 安装与初始化：`version`、`init`、`install-repo`、`install-plugin`、`doctor`。
- 兼容/Admin 状态流转：`report`、`bootstrap`、`pending`、`publish`、`resolve`、`resume`、`next`。
- 只读观察：`status`、`cycles`、`events`、`plans`、`executions`、`outbox`、`audit-verify`。
- 自动化：`planner-decide`、`run`。
- MCP 服务：`mcp`、`serve-http`。

常用帮助：

```bash
handoff --help
handoff <command> --help
handoff-loopd --help
```

## MCP 工具

### 自动化写接口

- `handoff_bootstrap_idea`：Planner/Admin 提交唯一原始想法简报。
- `handoff_commit_planner_decision`：Planner/Admin 原子提交决策。
- `handoff_submit_execution_report`：Executor/Controller/Admin 提交因果报告。

### 管理与兼容写接口

- `handoff_initialize_project`、`handoff_publish_next_prompt`、`handoff_resolve_cycle`、`handoff_resume_project`、`handoff_claim_next_prompt`。
- `handoff_submit_report` 是仅 Admin 可用的兼容接口；无人循环不应使用它替代因果报告接口。

### 只读接口

- `handoff_get_project`、`handoff_status`。
- `handoff_get_pending_report`、`handoff_list_cycles`。
- `handoff_list_plan_revisions`、`handoff_list_executions`、`handoff_list_outbox`。
- `handoff_list_events`、`handoff_events_after`、`handoff_verify_audit`。
- `handoff_health`。

MCP 进程使用 `HANDOFF_ROLE` 和可选 `HANDOFF_ACTOR_ID` 固定角色。默认未设置角色时为 `observer`。个人插件安装器写入 Planner 角色；可选仓库插件写入 Executor 角色。STDIO 使用 `handoff-mcp`，HTTP 默认只允许回环地址并使用 `handoff-mcp-http --host 127.0.0.1 --port 8765 --path /mcp`。

## 兼容性边界

- 稳定 Python 导入范围以 `handoff.__all__` 与 `handoff.adapters.__all__` 为准。
- CLI 与 MCP 工具是 v0.3 的外部集成面；升级前应运行 `--help`、MCP 工具枚举和集成测试。
- 下划线前缀函数、数据库表结构和模块内部辅助类不承诺跨版本兼容。
