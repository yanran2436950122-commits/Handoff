# Handoff 协议 v0.3

## 项目使命

`ProjectSpec.goal` 是稳定终止目标，不授权无限路线图。`AutomationPolicy` 是模型不可绕过的周期、尝试、失败、时长、超时、租约、沙盒和网络限制。

## PlannerDecision

每个待规划周期只接受一个原子决策，并用全局稳定 `command_id` 幂等：

- `continue`：必须有 `NextPrompt` 和通过的 `FeatureReview`；首轮还必须有 `PlanRevisionInput`。
- `complete`：必须有 `outcome=complete` 且至少一项 evidence。
- `blocked`：必须有 `outcome=blocked` 和明确 summary。

`FeatureReview` 必须说明提案、必要性、使命一致性、至少一个替代方案、`decision=required` 和至少三个不同 reviewer role。它不是让模型模拟投票，而是强迫同一决策从产品、架构、可靠性/安全性等不同约束面留下可审计论证。

`PlanRevision` 不可覆盖。目标未漂移且架构/里程碑/完成标准/约束没变化时，应复用当前版本。

## NextPrompt

必须包含单一 objective、自包含 prompt、合法 phase、至少一个 acceptance criterion。建议包含精确 checks、constraints、stop conditions 与 rationale。服务会写入实际 `plan_revision_id`。

## 执行租约

runtime 对 Prompt 建立 `ExecutionRecord`：

```text
leased → running → awaiting_report → reported
   └───────────────┴──────────────→ failed / timed_out / abandoned / cancelled
```

`awaiting_report` 表示 Controller 已结束但仍在等待可验证的最终报告；Stop Hook 或 Controller 采集到因果报告后才进入 `reported`。同 owner 在租约有效期内重试获得原记录；其他 owner 不得抢占。租约过期后旧 attempt 变成 abandoned，在 `max_attempts_per_execution` 内创建新 attempt。

## 因果报告

自动报告必须包含：

- `execution_id`；
- `responds_to_cycle_id`；
- `prompt_digest`（64 位 SHA-256）；
- `agent_kind`；
- 可选 thread/turn id。

三项因果字段必须与 ExecutionRecord 一致。一个 execution 最多绑定一个 result cycle。Hook 与 Controller 重放不同 provenance 时返回原周期并记录重复观察事件。

显式封装保持：

```text
<!-- HANDOFF_REPORT_START -->
...一个 JSON/YAML IterationReport 对象...
<!-- HANDOFF_REPORT_END -->
```

## Outbox

状态转换与 `planner.plan` / `executor.execute` Outbox 在同一事务提交。任务状态：pending → leased → delivered；失败释放为 pending，终态取消。幂等键对每个 cycle/topic 唯一。

## 项目状态

- `active`：允许循环；
- `blocked`：安全熔断，可由 Admin 显式恢复；
- `completed`：不可恢复终态。

`handoff_status.action_required` 仍兼容 bootstrap_report、plan_report、claim_prompt、execute_prompt、project_blocked、project_complete。自动 runtime 不使用不带租约的兼容 claim 接口。

## 审计

事件包含 actor/role、correlation/causation、载荷、时间、previous hash 和 event hash。读取使用排他 `after_event_id` 游标；SQLite 触发器禁止更新和删除。
