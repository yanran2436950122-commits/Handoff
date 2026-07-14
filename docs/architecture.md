# Handoff 架构设计 v0.3

## 1. 目标与不变量

Handoff 把“外部规划、编码实现、验收再规划”变成无需逐轮人工点击的本地循环。项目使命来自 `ProjectSpec.goal`，任何计划修订、功能审议和 Prompt 都必须直接对齐它。

系统不负责自由生成产品方向，也不是通用 Agent 图编排平台。它只强制以下闭环：

```text
Planner 决策 → 持久化 Prompt → Coding Agent 执行 → 因果报告 → Planner 决策
```

新增功能在进入 Prompt 前必须通过多角色 `FeatureReview`：product 判断切实需要，architecture 判断边界和复用，reliability/security 判断恢复与风险；至少三个不同角色、至少一个替代方案，只有 `decision=required` 可以继续。

## 2. 控制面与适配器

`LoopRuntime` 只解释持久化状态并调用两个协议：

- `PlannerTrigger.trigger(PlannerRequest) -> PlannerDispatch`：唤醒 Planner，不返回规划正文。
- `CodingAgentController.execute(ExecutionRequest, on_started) -> ControllerResult`：执行一个自包含任务，并在启动后先持久化可恢复句柄；`cancel(handle)` 必须验证身份后定向取消。

首版适配器：

- `ChatGPTScheduledPlannerTrigger`：记录 deferred/poll，实际 Scheduled task 定时读取 MCP。
- `WorkspaceAgentPlannerTrigger`：使用官方 Trigger API 和幂等键 push；规划结果仍写回 Handoff。
- `CodexExecController`：无 shell 调用 `codex exec --json`，限制输出、超时并定向回收进程树。

未来 Claude Code、DeepSeek Web/Agent 等实现相同端口。浏览器或 API 细节不得进入领域状态机。

## 3. 数据模型

### ProjectSpec / AutomationPolicy

项目保存使命、仓库绑定、约束、阶段和硬预算：最大周期、每次执行最大尝试、连续失败、总时长、Planner/Executor 超时、租约、沙盒和网络开关。模型不能通过 Prompt 绕过预算。

### PlanRevision / PlannerDecision

顶层设计是不可覆盖的版本记录，包含使命一致性、架构决策、里程碑、完成标准和约束。`PlannerDecision` 用稳定 `command_id` 幂等提交：

- `continue`：必需 `FeatureReview` 与 `NextPrompt`，首轮还必需 PlanRevision；
- `complete`：必需有证据的 Resolution；
- `blocked`：记录阻塞和问题。

计划修订和状态变化在一个 SQLite 事务中完成。

### ExecutionRecord

一次外部执行记录 source cycle、attempt、provider、owner、短 lease、Prompt digest、进程身份/线程/Turn、失败和 result cycle。执行租约过期后，新 runtime 先接管旧 attempt；只有句柄身份匹配且确认终止后才允许在预算内创建下一 attempt，无法确认时项目安全阻塞。

### OutboxJob

报告提交和 Prompt 发布时，在同一事务创建 `planner.plan` 或 `executor.execute` 任务。Dispatcher 租约任务后在事务外调用 Provider，再幂等确认；崩溃后任务可回收。外部调用不承诺 exactly-once，承诺“至少一次调用、重复可识别、内部状态收敛”。

### EventRecord

事件包含 actor、role、correlation、causation、载荷和前后哈希。SQLite 触发器拒绝更新和删除。Observer 按 `event_id` 游标读取，不会改变任何租约或状态。

## 4. 状态序列

```text
bootstrap report
  → awaiting_plan
  → PlannerDecision(continue + PlanRevision + FeatureReview)
  → prompt_ready + executor Outbox
  → execution leased/running
  → causally-bound report
  → execution reported + new awaiting_plan + planner Outbox
  → ...
  → PlannerDecision(complete|blocked)
  → runtime exits
```

`Stop Hook` 与 Controller 可能同时看到最终报告。两者都使用 execution id；首个提交原子绑定 result cycle，后续提交只追加 duplicate-observed 事件并返回同一周期。

## 5. 恢复与熔断

- 单项目 runtime leader lease 防止两个 daemon 同时推进。
- Outbox lease 过期自动回到 pending。
- execution 与 leader 使用短租约并靠心跳续期；控制面独立执行硬截止时间。过期句柄必须先验证回收，再允许有界重试。
- 达到周期、时长、尝试、连续失败或 Planner/Executor 超时，项目自动 `blocked` 并取消待投递任务。
- `completed` 不恢复；`blocked` 只能由显式 Admin 操作恢复。

## 6. 权限与安全

`PolicyGate` 能力：read、initialize、plan、execute、control、resume。MCP 角色来自进程固定环境而非工具参数，模型不能在一次调用中自称 Admin。

Planner 只读项目/报告并提交原子决策；Executor 只提交因果绑定报告；Observer 纯只读；Controller 管理租约和投递；Admin 负责初始化、显式兼容操作和恢复。兼容 `handoff_submit_report` 仅 Admin 可用，自动执行只开放 `handoff_submit_execution_report`。

默认编码沙盒为 workspace-write、网络关闭。Handoff 不保存模型凭据，不绕过 Codex 沙盒和审批，不自动 commit/push/deploy。

## 7. ChatGPT/Codex 当前拓扑

ChatGPT desktop 本地项目没有报告到达即启动指定任务的通用本地回调，因此使用固定任务
Scheduled task 分钟级轮询。机器和桌面应用必须运行。ChatGPT Web 任务不能直接访问本机目录
或启动本地 STDIO MCP；纯 Web 场景需要经过认证的远程 MCP/App。具备相应工作区能力时，可用
Workspace Agent Trigger 降低 Planner 唤醒延迟，但 Trigger 不替代 Planner 通过 MCP 回写决策。

Codex 由独立 `handoff-loopd` 唤醒。Hook 是快速报告采集器，不同步等待 ChatGPT。该边界避免 Hook 超时把整个循环锁死。

官方能力参考：[Scheduled tasks](https://learn.chatgpt.com/docs/automations)、[Codex Hooks](https://developers.openai.com/codex/hooks)、[Codex non-interactive mode](https://developers.openai.com/codex/noninteractive/)、[Workspace Agent Trigger](https://developers.openai.com/workspace-agents/trigger-runs)。
