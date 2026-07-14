# Handoff

> 状态：停止维护，进入可行性讨论阶段。

Handoff 是一个用于辅助开发的外部工程循环控制面：它尝试把外部 Planner、可替换 Coding Agent、
结构化报告、恢复与只读审计连接为可追踪的单项目循环。它不是商业化产品，也不应被用于生产自动化。

项目当前存在个人环境无法打通的关键堵点：ChatGPT Web 无法调用本机 STDIO MCP、Workspace Agent
Trigger 只能唤醒而不能形成完整可观测的写回链路、当前 Coding Agent 控制器实际运行 `codex exec`
而非已验证的客户端内置 Codex task。因而原定“ChatGPT Web/客户端与内置 Codex 无人工闭环”的
真实验收尚未完成。

请先阅读并基于此文档讨论项目是否值得继续：

- [当前堵点、Loop Engineering 差异与组织使用需求评估](docs/current-blockers-and-enterprise-assessment.md)

## 讨论范围

当前仓库仅保留代码、测试和历史设计证据，供讨论以下问题：

1. 首个验收对象应是 desktop/CLI Coding Agent，还是客户端内置 Codex task？
2. 外部 Planner 与 Coding Agent 分离、强因果报告和可恢复审计，是否比普通 Loop Engineering harness
   带来实际收益？
3. ChatGPT Web/Workspace Agent 的远程 MCP 边界是否为真实且必要的使用环境？
4. 是否存在需要这种跨 Agent 交接、恢复与审计的组织内辅助开发场景？

在这些问题获得事实证据前，不新增 Provider、远程服务、多租户或自动发布能力。

## 历史与参考文档

原先用于展示的架构、安装和运行材料已全部保留在 `docs/`，它们描述的是 v0.3 原型和历史设计，
不表示当前功能已完成或仍在积极维护：

- [实现审计](docs/audit.md)
- [架构](docs/architecture.md)
- [无人值守部署与运行](docs/autonomous-loop.md)
- [ChatGPT/Codex 当前适配配置](docs/chatgpt-codex-setup.md)
- [OpenAI 部署路径与成本边界](docs/openai-deployment-options.md)
- [Windows 安装与 PATH 排障](docs/windows-installation.md)
- [协议](docs/protocol.md)
- [API 参考](docs/api-reference.md)
- [v0.3 开发边界与完成标准](docs/development-plan.md)

## 代码状态

Fake Provider 闭环、Ruff、Pytest 与构建曾在 v0.3 基线验证通过；真实 ChatGPT/Codex 客户端闭环
尚未通过两轮实机验收。详细证据、已知限制与止损条件均以
[当前堵点评估](docs/current-blockers-and-enterprise-assessment.md)为准。

## 安全与贡献

- [安全说明](SECURITY.md)
- [参与贡献](CONTRIBUTING.md)

任何恢复维护的提案都应先说明其如何直接消除当前堵点，并符合仓库中的 FeatureReview、权限、
审计与停止条件约束。
