# OpenAI 部署路径与成本边界

本文记录 Handoff `v0.3` 在 OpenAI 产品表面的能力边界。产品能力、资格和价格会变化；
实施前应复核链接的官方文档与工作区管理员设置。本文最后复核日期为 2026-07-14。

## 运行表面不是同一环境

| 路径 | 能否直接读取本机仓库 | 能否启动本地 `handoff-mcp` | 适合的 Handoff 角色 | 当前结论 |
|---|---:|---:|---|---|
| ChatGPT desktop 的 Work/Codex 本地项目 | 是 | 是，由本地 host 提供 | Planner、Observer、Coding Agent | `v0.3` 首选实机验收路径 |
| ChatGPT Web 的 Work/Scheduled task | 否 | 否 | 连接远程 App/MCP 后可作 Planner | 不能直接使用当前本地 STDIO MCP |
| Workspace Agent + Trigger API | 不直接读取本机 | 需要可访问且经过认证的远程 MCP/App | 事件驱动 Planner | Handoff 已有触发适配器；生产远程 MCP 边界需另行部署 |
| Codex CLI `exec` | 是 | 可选；默认通过 Prompt 与 Hook 回报 | Coding Agent | 当前 `CodexExecController` 路径 |
| OpenAI API Planner | 取决于应用提供的工具 | 由应用自行调用 | 可替换 Planner | 适合个人低频验证，但不是 ChatGPT Web 会话 |

OpenAI 官方文档说明：桌面 Scheduled task 可以在本地项目或 worktree 中运行；Web Scheduled task
可以使用上传内容、连接工具、Skill 与对话可用插件，但不能直接访问电脑上的文件夹。
参阅 [Scheduled tasks](https://learn.chatgpt.com/docs/automations)。

插件可用于 ChatGPT Work Web、ChatGPT desktop 的 Work/Codex，以及 Codex CLI；可见性仍受账号资格、
workspace policy 和分发表影响。个人插件目录只在相应功能可用时出现，安装后需要新建任务。
参阅 [Plugins](https://learn.chatgpt.com/docs/plugins) 与
[Plugin controls](https://learn.chatgpt.com/docs/enterprise/apps-and-connectors)。

## 当前本地插件为何不能直接供 Web 使用

Handoff 的 `.mcp.json` 通过本机命令 `handoff-mcp` 启动 STDIO MCP。ChatGPT Web 托管任务无法启动
用户电脑上的命令，因此“把 Skill 上传到 Web”并不会自动让这个 MCP 可用。

要让纯 Web Planner 使用 Handoff，需要独立的远程部署边界：

1. 通过 TLS 暴露 MCP/App；
2. 为用户或工作区提供认证与授权；
3. 将远程主体固定为 `planner`，不能由工具参数提升权限；
4. 把访问限制在明确项目，不公开本地 SQLite 或 Admin 接口；
5. 记录远程请求、幂等键、工作区主体与审计关联；
6. 完成安全评审与真实 Workspace 验收。

内置 `handoff-mcp-http` 当前只适合受信任机器上的回环监听。它没有应用级认证，禁止直接暴露到公网。
这也是 `v0.3` 不能仅靠 ChatGPT Web + 本地插件宣称完成生产闭环的原因。

## 席位、credits 与 API token

必须区分三类账单：

- ChatGPT Business/Enterprise 席位：工作区的固定或合同成本；
- ChatGPT workspace credits：Workspace Agent、Codex 等符合条件的 agentic activity 可能共享并消耗；
- OpenAI API token：与 ChatGPT 订阅分开结算，不包含在普通 ChatGPT 订阅中。

OpenAI 官方说明 ChatGPT 订阅与 API Platform 分开计费：
[Is API usage included in ChatGPT subscriptions?](https://help.openai.com/en/articles/8156019-is-api-usage-included-in-chatgpt-subscriptions-even-if-i-have-a-paid-chatgpt-account)。
工作区用量限制与支出控制不管理 API Platform 账单：
[ChatGPT usage limits and spend controls](https://learn.chatgpt.com/docs/enterprise/usage-limits)。

Handoff 单次循环的经济消耗可以近似理解为：

```text
Planner 推理 + Codex 执行/审计 + 失败重试 + 远程 MCP 基础设施
```

因此企业账号购买的是官方工作区集成、治理和共享用量能力，并不意味着无人循环免费。
个人低频开发通常可用 API Planner 按实际 token 付费，避免企业席位门槛；需要复现
“Workspace Agent + 工作区插件/MCP + Codex”的正式路径时，再评估 Business/Enterprise 合同与 credits。

## Handoff 必须保留的成本护栏

`AutomationPolicy` 已限制最大周期、执行尝试、连续失败、总时长和 Provider 超时。生产部署还应在
工作区或 Provider 侧配置支出上限与告警。Handoff 不应把无法核验的估算费用写成真实账单：
Workspace Agent 触发响应若不提供本次精确 usage，应以周期/调用次数做硬限制，再与管理员统计核对。

无人循环的最小成本治理是：

- 每项目最大循环次数；
- 每周期最大 Planner/Coding Agent 尝试次数；
- Provider 超时和连续失败熔断；
- 工作区/API 侧的日/月支出上限；
- 使用摘要与工件引用控制上下文长度；
- 预算耗尽时进入可审计 `blocked`，不自动扩大权限或额度。

## 推荐选择

- 个人开发与协议验证：本地 Handoff + Codex + Fake/API Planner，严格限制调用次数。
- 使用本机仓库的首个真实闭环：ChatGPT desktop Work/Codex 本地项目 + Scheduled task + 本地插件。
- 纯 Web 或团队生产闭环：经过管理员批准的 workspace plugin/app + 认证远程 MCP + Workspace Agent；
  该路径在完成远程认证部署和真实验收前仍属于待验证集成。
- Enterprise：只有在确实需要组织级 RBAC、合规、集中治理或合同用量时采用；它不是降低单次推理成本的保证。
