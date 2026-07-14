# 无人值守部署与运行

## 前提

无人值守指一次性安装、信任 Hook、创建 Scheduled task 和启动 runtime 后，开发周期不再需要人工逐轮点击。它不表示机器休眠、客户端退出、账户能力缺失或危险审批时仍可运行。

## 一次性设置

1. 安装 Handoff 与插件。
2. 用不可漂移的原始目标初始化仓库。用户在固定 Planner 会话提出想法后，Planner 用 `handoff_bootstrap_idea` 自动提交唯一 bootstrap report。
3. 在 ChatGPT desktop 的 Work/Codex 本地项目任务中安装插件并新建固定任务，先手工测试下列
   提示词，再从同一任务创建分钟级 Scheduled task：

```text
$handoff-autonomous-loop
检查绑定 Handoff 项目的状态。只有 action_required=plan_report 时，读取待规划报告、历史 PlanRevision 和项目原始 goal，完成多角色功能必要性审议，并用稳定 command_id 原子提交一个 PlannerDecision。其他状态只读返回，不制造工作。项目完成或阻塞后不再写入。
```

4. 启动：

```bash
handoff run --project-id <project-id>
# 或：handoff-loopd --project-id <project-id>
```

## 运行模式

### ChatGPT desktop 本地项目

默认 `ChatGPTScheduledPlannerTrigger` 不做网络调用，只把 Planner Outbox 标为等待固定 Scheduled
task。桌面 Scheduled task 经角色受限的本地 STDIO MCP 拉取报告并写回决策。机器、桌面应用、
目标仓库和 Handoff 工具必须保持可用。

### ChatGPT Web

Web Scheduled task 不能直接访问本机目录或启动本地 `handoff-mcp`。纯 Web Planner 必须连接
经过认证的远程 MCP/App。内置 `handoff-mcp-http` 没有应用级认证，只允许回环监听，不能直接
作为公网生产入口。

### Workspace Agent

设置 `HANDOFF_WORKSPACE_AGENT_TOKEN` 并传 `--workspace-agent-id`。Trigger API 只负责唤醒；
Agent 仍必须调用 Handoff MCP 提交 PlannerDecision。该模式要求工作区资格、Agent ID、访问令牌和
经过认证的远程 MCP/App，不应把本地回环 HTTP 端口直接暴露公网。

### 编码 Agent

默认 `CodexExecController`。替换其他 Agent 时实现 `CodingAgentController` 的启动句柄回调、身份验证取消和有界返回契约；缺少可管理取消能力的适配器会在启动前被策略门阻塞。禁止在 `LoopRuntime` 中写 Provider 特判。

## 观察与恢复

审计命令全部只读：

```bash
handoff plans --project-id <id>
handoff executions --project-id <id>
handoff outbox --project-id <id>
handoff events --project-id <id> --after-event-id <cursor>
handoff audit-verify --project-id <id>
```

daemon 崩溃后重新运行同一命令。leader 与 Outbox 租约会在到期后收敛；过期 execution 必须先按持久化进程身份确认回收，无法确认时不会启动第二个仓库写入者。不要手工修改 SQLite。项目自动 blocked 时先审计 `terminal_summary` 和事件，再由 Admin 明确处理和恢复。

## 真实客户端验收

发布前在目标机器验证至少两轮：ChatGPT 自动发布 Prompt、Codex 自动执行并提交报告、ChatGPT 基于最新报告继续/完成、runtime 自动退出。同时在执行期间持续读取 events，确认游标与状态不被审计操作改变。
