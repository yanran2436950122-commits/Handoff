# v0.3 开发边界与完成标准

## 冻结定位

Handoff 只交付外部 Planner 与可替换 Coding Agent 的单项目、可审计、可恢复无人循环。`ProjectSpec.goal` 不得漂移；通用多智能体图、产品路线图生成、托管平台和自动危险审批不在范围内。

当前 Provider 组合是 ChatGPT Scheduled/Workspace Agent Planner 与 Codex exec。接口允许未来接其他模型，但每个新适配器都要先回答：它是否直接消除核心闭环的真实缺口、能否复用现有端口、有哪些更小替代方案、可靠性和安全成本是否可接受。至少 product、architecture、reliability/security 三类角色留下审议记录后才能实施。

## v0.3 完成标准

- 顶层 PlanRevision 成为持久事实，首次继续决策必须创建；
- PlannerDecision 原子、幂等并带多角色 FeatureReview；
- Prompt 通过事务 Outbox 到达 Coding Agent；
- execution 有租约、attempt、超时、Provider 和强因果报告；
- runtime 崩溃后能恢复或有界重试，预算耗尽自动 blocked；
- Hook/Controller 重复采集只产生一个结果周期；
- Observer 可持续游标审计，不改变运行状态；
- 完成后 runtime 自动退出，不再制造工作；
- 通用 Fake 适配器端到端测试、Ruff、完整测试和构建通过；
- 真实 ChatGPT↔Codex 至少两轮冒烟由具备客户端会话的目标机器验收。

## 明确不做

- 不用鼠标、键盘、剪贴板或 DOM 脚本强控客户端；
- 不保存模型凭据；
- 不承诺外部模型调用 exactly-once；
- 不自动 commit、push、merge、deploy 或发布；
- 不为“未来可能需要”新增与核心闭环无关的抽象或功能；
- 不把人工只读审计变成隐式暂停、续租或状态修改。
