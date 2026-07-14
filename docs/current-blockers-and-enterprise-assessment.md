# 当前堵点、Loop Engineering 差异与组织使用需求评估

> 结论先行：Handoff 不是一个待售商业产品，而是一个辅助开发的外部工程循环工具。它的价值不在于
> 让两个模型“对话”，而在于把外部规划、编码执行、因果报告、恢复与只读审计放入可追踪的控制面。
> 当前 v0.3 已实现其中大部分本地控制面；尚未实现的是原定 ChatGPT Web/Workspace Agent 与本地
> Handoff/Codex 之间的真实、受认证、可验证调用链。这个结论来自代码和产品表面事实，不是对模型
> 能力的猜测。

本文不授权新增功能。它用于界定当前事实、避免定位漂移，并决定下一次 FeatureReview 应验证什么。
最后复核：2026-07-14。

## 1. 原始目标的精确定义

原始目标是：用户只提出想法；Planner 持续维护顶层设计并决定下一轮；Coding Agent 实现一项有边界
的工作并提交证据；Planner 基于证据继续、完成或安全阻塞；人工可只读审计而不逐轮接力。

因此，“无人”应理解为：**在预先批准的使命、权限、预算、仓库范围、沙箱与停止条件内，不需要
人工逐轮复制上下文或点击交接**。它不等于“异常、凭据失效、危险操作、未决产品判断也永远无需人”。
后者既违背项目的 `blocked` 语义，也会掩盖本应由人负责的边界。

完成原始目标必须同时证明：

1. Planner 能读取 Handoff 的当前事实，并以 Planner 身份写入一条幂等决策；
2. Controller 能把该决策投递给 Coding Agent，并管理启动、超时、回收和重试；
3. Coding Agent 的最终报告与具体执行、源周期和 Prompt digest 强因果绑定；
4. 报告到达后 Planner 能再次被唤醒，形成至少两轮真实循环；
5. 全程只读审计不会改变租约、状态或计划；
6. 未决风险、预算耗尽、无法确认的执行身份会收敛为可审计 `blocked`，而非静默继续。

## 2. 当前已经实现与尚未证明的事实

Handoff 已实现不可覆盖的 PlanRevision、三角色 FeatureReview、事务 Outbox、leader/execution
lease、超时与预算熔断、强因果报告、Hook/Controller 幂等收敛、角色 PolicyGate、SQLite 追加审计
链和 Observer。Fake Provider 测试已经验证控制面的状态转换与恢复语义。

但测试并不证明真实平台连接。当前适配器能证明和不能证明的范围如下：

| 组件 | 代码已经做的事 | 仍未证明的事 |
|---|---|---|
| `ChatGPTScheduledPlannerTrigger` | 将 Planner Outbox 记录为 `deferred/poll` | ChatGPT 实际打开了 Handoff MCP、读到了报告、提交了决策 |
| `WorkspaceAgentPlannerTrigger` | 使用 Bearer token、幂等键向 `/workspace_agents/{id}/trigger` 发请求；仅 HTTP 202 时记为 accepted | 哪个远程 run 执行、是否调用工具、输出是什么、消耗多少 token/credit |
| `CodexExecController` | 启动独立 `codex exec --json` 进程、限制输出、管理超时和回收 | ChatGPT 客户端画面中的“内置 Codex”由该控制器驱动 |
| Stop Hook | 解析结构化最终报告并提交 | 所有宿主、异常退出和权限状态下都必然触发 |
| `handoff-mcp-http` | 提供 Streamable HTTP 传输 | 可安全充当公网或企业 Web 的 MCP 服务 |

因此当前可以准确称为“**本地可审计控制面 + Fake Provider 闭环已验证**”，不能称为“ChatGPT Web
与内置 Codex 无人闭环已实现”。原有证据与验收标准见 [实现审计](audit.md)。

## 3. 最关键堵点：ChatGPT Web 的调用链到底断在哪里

本节描述的是**工具调用链**，不是 OpenAI 内部模型推理实现。它回答的是：用户在 ChatGPT Web 中
输入或定时触发 `$handoff-autonomous-loop` 后，为什么不能抵达本机 Handoff 数据库。

### 3.1 三类能力不能互相替代

| 层级 | 作用 | 在 Web 中的含义 | Handoff 当前配置 |
|---|---|---|---|
| Skill | 给模型加载可复用的指令、模板与参考 | 可让模型知道“何时读状态、何时提交决策” | 有统一 Skill；它本身不创建网络连接或权限 |
| Plugin | 打包 Skill、App、MCP、Hook 等能力的分发单元 | 可出现在 ChatGPT Work 的 Plugins，但受资格/工作区策略限制 | 有 Handoff 插件包 |
| MCP server/tool | 真正执行读取、写入和返回结构化结果的服务 | Web 只能使用插件供应的**远程** MCP 工具 | 只有本地 STDIO 命令和回环 HTTP，没有远程服务 |

Skill 解决“模型该怎么做”；MCP 解决“模型实际上能调用什么”；Plugin 只是把前两者及其他资源打包。
因此上传 Skill、安装 Plugin 或在聊天中提及 `$handoff-autonomous-loop`，都不会自动把本机命令
变成 Web 可调用工具。

### 3.2 ChatGPT Web 的实际调用层级

在 Hosted ChatGPT Work / Web Scheduled task 中，链路应是：

```text
用户消息或 Scheduled task
  → ChatGPT Web 会话与工作区权限
  → 已安装 Plugin / 可用 Skill
  → Web 会话可见的 App、Connector 或远程 MCP tool
  → 远程 MCP 服务的认证、授权与工具路由
  → Handoff PolicyGate / AutomationService
  → Handoff SQLite、Outbox、审计事件
```

逐层核对当前项目：

| 层级 | 当前事实 | 结果 |
|---|---|---|
| 1. Web 任务 | Web Scheduled task 可用上传内容、已连接工具、Skill 和该会话可用插件；但不保留本机目录/worktree | 它没有本机仓库或 SQLite |
| 2. Skill | Handoff Skill 可描述 Planner 路径 | 模型可能知道应调用 `handoff_status`、`handoff_commit_planner_decision`，但仅是指令 |
| 3. Plugin 可见性 | Plugin 是否显示取决于 Work、账号资格、市场分发和管理员策略；安装后还需新建任务 | “Web 找不到 personal plugin”可能在此层发生，但即使显示也不足以打通后续层 |
| 4. Web MCP 工具来源 | 官方文档规定 Web 使用插件提供的远程 MCP 工具；Web 不读取本地 Codex 配置，也不暴露本地 Codex 命令菜单 | Web 不会读取用户机器上的 `.mcp.json` 或启动本机进程 |
| 5. Handoff 的 MCP 配置 | `plugins/handoff/.mcp.json` 仅声明 `command: "handoff-mcp"` 及本地环境变量 | 这是 STDIO 本地进程配置，没有远程 URL、OAuth 或 Bearer 认证配置 |
| 6. Handoff HTTP 服务 | `handoff-mcp-http` 默认监听 `127.0.0.1`，代码明确拒绝非回环地址，因为没有应用级认证 | 即使启动它，ChatGPT Web 也无法访问；也不应通过公网隧道绕过该限制 |

所以 Web 链路的准确断点在第 4/5 层之间：**Web 的工具路由只能接到远程 MCP；Handoff 只提供一个
必须由本地 Codex/desktop host 启动的 STDIO 命令。不存在可供 Web 建立 MCP 会话的远程端点。**

这也解释了为什么“插件已安装”与“ChatGPT Web 可以调用 Handoff 方法”不是同一件事。前者是分发/
可见性状态；后者需要可访问的远程工具、认证和工具授权。

### 3.3 本地 desktop/Codex 路径为何不同

ChatGPT desktop、Codex CLI 和 IDE extension 可以共享同一 Codex host 的 MCP 配置，并支持由命令
启动的 STDIO server。对应链路是：

```text
desktop/Codex host
  → 启动 `handoff-mcp` 本地子进程
  → 注入固定 `HANDOFF_ROLE=planner` 等环境变量
  → STDIO MCP 协议
  → PolicyGate 检查角色能力
  → AutomationService / SQLite
```

这是当前插件中 `command` 配置真正适用的路径。它仍需验证插件是否被宿主加载、命令是否在 PATH、
目标仓库是否可访问、任务是否具有所需沙箱权限；但至少传输模型与仓库代码相符。

### 3.4 Workspace Agent Trigger 并没有消除该断点

当前 `WorkspaceAgentPlannerTrigger` 的本地调用链是：

```text
LoopRuntime
  → POST https://api.chatgpt.com/v1/workspace_agents/{agent_id}/trigger
       (Authorization、Idempotency-Key、最小提示词)
  → HTTP 202
  → 本地 Outbox 标记 delivered
```

这一步只说明触发请求被接受。当前代码会以本地时间拼出 `external_reference`，不会取得或保存可用于
查询远程 run 的真实标识，也没有接收远程结果的回调端点。远程 Agent 若要完成 Planner 工作，仍必须
在自己的会话中拥有可用的 Handoff MCP tool，并调用它写回 `PlannerDecision`。

因此 Trigger 解决的是“何时唤醒 Planner”，没有解决“Planner 通过什么认证工具写入本地 Handoff”。
在没有远程 MCP/App 前，Workspace Agent 与 Web 一样到不了本机 SQLite。

### 3.5 Coding Agent 链路也有一个语义差异

`handoff-loopd` 当前通过 `CodexExecController` 启动的是 `codex exec --json`。它是独立 CLI 执行，
不是对某个 ChatGPT Web/desktop 对话中的内置 Codex 实例发送控制命令。两者可能使用相同账号，
也可能共享同一项目环境，但当前仓库没有证据证明它们是可互相控制的同一任务对象。

故原始目标若严格要求“客户端内置 Codex”而非“Codex CLI 编码 Agent”，当前仍差一个受支持的
客户端/应用接口验证；若接受 CLI 作为首个 Coding Agent，则应先完成 desktop/CLI 两轮实机闭环。

## 4. 当前堵点清单与事实依据

| 优先级 | 堵点 | 事实依据 | 影响 | 当前应做的事 |
|---|---|---|---|---|
| P0 | Web 无法连接本地 Handoff MCP | Web 只使用远程 MCP；本项目配置的是本地 `command` 型 STDIO server | ChatGPT Web 无法调用任何 `handoff_*` 工具 | 不用浏览器/隧道绕过；先验证 desktop 路线，远程边界若需要必须经 FeatureReview |
| P0 | 没有真实两轮闭环证据 | 现有测试使用 Fake Provider；审计文档明确实机验收尚未完成 | 不能证明原始目标已实现 | 执行并记录无敏感信息的两轮 desktop/CLI 验收 |
| P0 | “内置 Codex”与 CLI 未被证明等价 | Controller 调用 `codex exec --json`，未控制客户端中的具体 Codex task | 严格原始表述仍未达成 | 明确首个验收对象是 CLI 还是客户端 task |
| P1 | Workspace Agent 只有唤醒，没有可观测回执 | 适配器仅检查 HTTP 202，且本地生成 external reference | 失败定位、run 关联与逐轮用量归因不足 | 以 MCP 写回和超时熔断保证安全；不要把 accepted 当 completed |
| P1 | 未认证远程边界缺失 | HTTP MCP 明确只允许回环监听 | 不能安全服务 Web/工作区 Agent | 若真实需求成立，再设计单组织认证远程 MCP，而不是开放当前端口 |
| P1 | 独立验证不足 | 当前验证主要来自执行 Agent 的测试与报告，未接入独立 verifier | 可能出现“实现者自证完成” | 将独立验证作为 Loop Engineering 对齐项，先审议必要性 |
| P2 | 本地运行依赖宿主状态 | 机器、桌面应用、登录、PATH、插件和 SQLite 均是运行前提 | 可用性受单机环境影响 | 将其定位为本地辅助开发工具，不承诺高可用服务 |

## 5. Loop Engineering：Handoff 位于哪里，差异在哪里

“Loop Engineering”是 2026 年仍在快速形成的实践术语，并非稳定的行业标准。本文采用公开实践中
最小的共同定义：设计一个反复运行的 Agent 系统，使其自动发现或接收工作、获得受限上下文、执行、
获取真实反馈、验证、保存状态，并在明确停止/人工关口处结束。它强调的是**替代人手逐轮提示的循环
设计**，不是某一个模型、产品或框架。

典型 Loop Engineering 循环可以抽象为：

```text
触发/发现工作 → 分流与任务成形 → 执行 → 独立验证 → 记忆/状态更新 → 再次触发或人工关口
```

### 5.1 Handoff 与一般 Loop Engineering 的重叠

| Loop Engineering 常见要素 | Handoff 已有对应物 |
|---|---|
| 持久状态 | ProjectSpec、PlanRevision、Cycle、Outbox、ExecutionRecord、事件链 |
| 触发与再次运行 | Planner/Executor Outbox、Scheduled polling、Workspace Agent Trigger 适配器 |
| 受限执行 | 单轮 NextPrompt、PolicyGate、沙箱/预算/超时约束 |
| 恢复 | leader lease、execution lease、attempt、崩溃后回收与有界重试 |
| 可观察性 | 追加审计事件、因果字段、Observer 游标、audit verify |
| 停止规则 | complete、blocked、周期/时长/失败/预算熔断 |

### 5.2 Handoff 的明确差异

Handoff 不是通用“让一个 Agent 自己再跑一次”的 harness。它额外强调：

1. **外部 Planner 与 Coding Agent 分离**：规划者不领取执行任务，执行者不发布下一轮计划；
2. **强因果通信协议**：报告必须绑定 execution id、source cycle id 和 Prompt digest；
3. **角色由进程固定而非模型自称**：Planner/Executor/Controller/Observer/Admin 的能力由 PolicyGate
   强制，而不是只写在提示词中；
4. **控制面恢复语义**：Outbox、租约、幂等键和不可变事件为“重复、崩溃、迟到报告”提供状态收敛；
5. **人工观察不干预**：审计被设计为游标只读，而不是通过查看来暂停或续租。

这些差异适合“两个异构 Agent/宿主之间的工程交接”。它们不是为了把项目做成商业平台，而是为了让
辅助开发过程在模型更换、进程重启和人工审计时仍保留证据链。

### 5.3 Handoff 仍未覆盖的典型 Loop Engineering 能力

与成熟循环实践相比，Handoff 当前仍缺少或尚未验证：

- 从 CI、Issue、告警或队列自动发现并分流工作的输入层；
- 每次执行默认创建隔离 worktree/分支并形成可审阅变更边界；
- 独立 verifier/evaluator：现有 FeatureReview 是计划前的必要性评审，不能替代执行后的独立质量验证；
- 明确的人工合并/发布关口，以及与 PR/Issue 系统的受控集成；
- 已验证的真实 Planner ↔ Executor 通信链；
- 多仓库、多循环并发、集中指标或高可用服务。

这些不是“缺少功能列表”。其中只有能直接消除原始闭环缺口、且经多角色审议为 `required` 的项，
才应被实施。尤其不能因为 Loop Engineering 社区常见某种做法，就把它自动加入 Handoff。

## 6. 组织用户是否存在切实需求：结论与证据边界

不能仅凭架构推断“企业一定需要 Handoff”。当前没有访谈、试点、使用日志或外部采用证据，因而
不能把需求写成既成事实。更准确的结论是：**存在可检验的组织内辅助开发需求假设，但是否切实存在，
必须由真实使用验证。**

可能成立的需求假设如下：

| 使用情境 | 为什么一般 Agent loop 不一定足够 | Handoff 可能提供的辅助价值 | 需要什么证据才算成立 |
|---|---|---|---|
| 长时、跨轮的遗留代码维护 | 手工在多个模型/会话之间转交上下文容易丢失 | 持久计划、执行租约、因果报告与可恢复状态 | 两轮以上真实任务减少人工交接且没有增加返工 |
| 规划模型与编码模型需要独立替换 | 单一 Agent harness 常把规划、执行和验收混在同一会话 | 两个最小适配端口与角色分离 | 至少两种 Agent 组合可复用同一状态/审计协议 |
| 对变更理由和证据有追溯要求 | `STATE.md`、聊天记录或一次性日志可能不足以关联具体 Prompt 与结果 | 不可变事件、Prompt/报告摘要与只读审计 | 审计者能不打断循环地复原“为什么做、谁做、证据是什么” |
| 需要限定自治而非全自动发布 | 普通 loop 常以 PR、CI 或人工关口收尾 | PolicyGate、预算/失败熔断、blocked 语义 | 危险或未决情形均被阻断，没有越权继续 |

反例同样重要：若一个团队只需单次编码、已有单一 Agent 能满足需求、没有跨宿主交接、也不需要因果
审计或恢复，那么 Handoff 会增加复杂度，Loop Engineering harness、CI 或单个 Coding Agent 更合适。

故需求判断不应问“组织会不会采用它”，而应问：**组织中的开发者是否真的需要把两个可替换 Agent
之间的工程交接变成受约束、可恢复、可审计的后台辅助流程？** 只有在回答为“是”，并能量化减少的
人工接力、恢复时间或审计摩擦时，继续完善 Handoff 才有依据。

## 7. 建议的验证顺序与止损条件

在新增远程服务、更多 Provider 或广泛 Loop Engineering 功能之前，按以下顺序推进：

1. **确定验收对象**：明确首个目标是“desktop/CLI Coding Agent”还是“客户端内置 Codex task”；
   两者不能混用为已完成证据。
2. **完成本地两轮闭环**：在同一 desktop/Codex host 上证明 Planner 读写 MCP、CLI 执行、报告回收、
   第二轮决策和只读审计；记录不含凭据的事件证据。
3. **记录真实断点**：若失败，标注断在插件可见性、MCP 启动、角色权限、Scheduled task、CLI 登录、
   报告解析还是 Planner 决策；不要用浏览器/鼠标自动化规避平台边界。
4. **验证需求假设**：让真实组织内开发者在 2–3 个适合跨轮推进的任务上比较 Handoff 与普通 loop，
   记录人工交接次数、恢复时间、审计可复原性和失败模式。
5. **仅在必要时提出新功能**：若 Web/Workspace Agent 是已证实的必要环境，才发起“单组织、认证远程
   MCP 边界”的 FeatureReview；如果 desktop/CLI 已满足辅助开发目的，则不应为了假想的企业化而扩张。
6. **止损条件**：若两轮本地验证无法形成可靠链路，或使用者无法从角色分离、恢复和审计中获得可见
   收益，应把项目保留为研究性控制面/本地实验，而不是继续增加抽象。

## 8. 后续应记录的指标

- 真实 Planner → Executor → Planner 两轮闭环成功率；
- 报告提交到下一次 Planner 决策的延迟；
- 每轮人工手工交接次数（目标是 0）；
- lease 过期、超时、重复报告和安全 blocked 的原因分布；
- 独立审计能否在不修改状态下复原因果链；
- 与普通 loop 相比的恢复时间、返工次数和上下文丢失次数；
- 每轮 Planner/Coding Agent 调用次数与预算耗尽率。

这些指标先服务于“辅助开发是否变得更可靠”，而不是服务于市场叙事。

## 资料与事实来源

- [OpenAI Scheduled tasks](https://learn.chatgpt.com/docs/automations)：Web 任务不能直接使用本机目录/worktree；desktop 本地项目可使用本地文件。
- [OpenAI Model Context Protocol](https://learn.chatgpt.com/docs/extend/mcp)：Web 使用插件提供的远程 MCP 工具；desktop/CLI/IDE 可连接本地 MCP，STDIO server 由命令启动。
- [OpenAI Plugins](https://learn.chatgpt.com/docs/plugins)：Plugin、Skill、App/MCP 的关系、Web/desktop 表面与权限边界。
- [OpenAI Workspace Agent Trigger runs](https://developers.openai.com/workspace-agents/trigger-runs)：Workspace Agent 触发入口。
- [Loop Engineering Guide](https://loopengineering.run/)：Loop Engineering 的公开实践定义。该术语仍属新兴社区实践，不作为标准或需求存在的证明。
- [Handoff 实现审计](audit.md)：本仓库已验证范围与真实验收缺口。
