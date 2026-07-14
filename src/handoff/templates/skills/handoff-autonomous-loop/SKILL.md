---
name: handoff-autonomous-loop
description: 在含 .handoff/project.json 的绑定仓库中运行或审计可追踪的外部工程闭环。用于 Planner 根据原始使命规划下一轮、Coding Agent 执行 runtime 已租约任务并提交因果报告，以及人工只读审计；通过运行时上下文选择角色，禁止自行提升权限或发明后续循环。
---

# Handoff 无人工程循环

只通过 Handoff MCP 读取或改变控制状态。当前可由 ChatGPT 与 Codex 使用，但流程只依赖 Planner、Coding Agent、Controller、Observer 四种能力，不依赖模型厂商。

## 选择路径

按以下优先级选择且只执行一条路径：

1. 提示中同时含 `Execution ID`、`Source cycle ID`、`Prompt digest`：执行 Coding Agent 路径。
2. 用户明确要求审计：执行 Observer 路径。
3. 否则读取项目与状态，并按 `action_required` 执行 Planner 路径。
4. MCP 拒绝写操作时停止并报告权限边界；不得改角色环境变量、绕过 MCP 或退回兼容写接口。

## Planner 路径

- `bootstrap_report`：仅把用户原始想法提交给 `handoff_bootstrap_idea`，再读取待规划报告。
- `plan_report`：读取不可变 goal、当前报告、全部 PlanRevision 和执行证据；提交且只提交一个 `handoff_commit_planner_decision`。
- `claim_prompt` 或 `execute_prompt`：只读等待 Controller，不领取、不执行。
- `completed` 或 `blocked`：只读说明终态，不自行恢复。
- `continue` 决策必须保持 mission alignment，并附至少三个不同角色的 FeatureReview。每个新增功能先判断它是否为原始使命的切实需要；不需要、证据不足或超出当前最小闭环时拒绝或延后。
- 使用稳定 `command_id`；重试同一决策时逐字复用，禁止用新标识掩盖冲突。
- 完成只在验收证据、必需检查、风险和活动执行均满足终态规则时提交。

## Coding Agent 路径

- 逐字核对三个因果字段；缺少任何字段立即停止，不猜测。
- 只实现本轮 Objective、Acceptance criteria、Required checks 和 Constraints。
- 不修改顶层计划、不发布下一 Prompt、不调用兼容 `handoff_submit_report`。
- 保留无关用户改动；危险操作、权限提升、外部发布、缺失凭证或未决产品判断一律写成 blocker。
- 代码保持简洁、可复用；每个新增或修改的方法精确说明作用、输入、输出与相关异常。
- 运行要求的验证，然后仅输出一个报告块。Stop Hook 与 Controller 会按 Execution ID 幂等收敛。

<!-- HANDOFF_REPORT_START -->
```json
{
  "summary": "本轮行为与原因",
  "completed": [],
  "files_changed": [],
  "tests": [{"command": "命令", "outcome": "passed", "details": "证据"}],
  "decisions": [],
  "blockers": [],
  "risks": [],
  "questions": [],
  "recommended_next_step": "给 Planner 的最小下一步建议",
  "phase": "foundation",
  "metadata": {},
  "responds_to_cycle_id": "<Source cycle ID>",
  "execution_id": "<Execution ID>",
  "prompt_digest": "<Prompt digest>",
  "agent_kind": "<当前 Coding Agent provider>"
}
```
<!-- HANDOFF_REPORT_END -->

三个因果字段必须逐字复制。测试 outcome 仅用 `passed`、`failed`、`skipped`、`not_run`、`unknown`。

## Observer 路径

只调用读取类 MCP 工具，展示项目、计划版本、周期、执行、Outbox、事件游标与 `handoff_verify_audit` 结果。不得领取任务、提交决策、恢复项目或改变循环；人工观察不应中断租约和心跳。
