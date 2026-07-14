# 变更日志

## 0.3.0 — 2026-07-14

### 新增

- `LoopRuntime`、`handoff run` 与 `handoff-loopd` 无人值守控制面；
- 通用 `PlannerTrigger`、`CodingAgentController` 端口，以及 ChatGPT Scheduled、Workspace Agent、Codex exec 当前适配器；
- 不可覆盖 PlanRevision、原子 PlannerDecision 与三角色 FeatureReview 功能门禁；
- runtime leader、execution lease、attempt、事务 Outbox、超时与预算熔断；
- execution/source cycle/Prompt digest 强因果报告与双采集去重；
- 角色 PolicyGate、游标审计、事件 actor/causation 和防篡改哈希链；
- Planner、执行、Outbox 和审计 CLI/MCP 查询。

### 变更

- 项目目标成为显式不可漂移使命；
- Stop Hook 只负责快速采集，不再承担任何跨模型等待；
- 兼容的 publish/resolve/claim MCP 写接口限制为 Admin；
- 个人/仓库插件安装分别固定 Planner/Executor 角色；
- Windows 测试统一使用 UTF-8 和可执行文件后缀。

## 0.2.0 — 2026-07-12

### 新增

- 项目完成/阻塞决议，以及阻塞项目恢复；
- 推导式下一动作与不可变事件历史；
- 单一活动规划项并发约束；
- 幂等键冲突检测；
- 仓库唯一绑定与旧数据库迁移；
- 严格的显式 `HANDOFF_REPORT` 解析；
- 带 Skill UI 元数据、非破坏 Hook 合并的仓库安装器；
- 支持仓库级与个人级安装的本地插件和市场；
- 带回环安全限制的 Streamable HTTP MCP；
- 12 个 MCP 工具，以及真实 STDIO/HTTP 集成测试；
- 安装、协议、安全、开发计划、API 与审计文档。

### 变更

- 普通 Codex Stop 消息不再创建周期；
- ChatGPT 桌面端本地 STDIO 成为主路径，ChatGPT Web 使用可选隧道路径；
- 项目完成后直接终止循环，不再要求发布额外提示；
- 文档、Skill 指令和源码 API 注释统一为中文。

## 0.1.0

- 初始 SQLite 报告/提示邮箱、CLI、MCP 服务、角色 Skill 与 Stop Hook 原型。
