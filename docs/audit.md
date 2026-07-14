# Handoff v0.3 实现审计

## 已实现证据

- 通用 PlannerTrigger/CodingAgentController Fake 适配器完成两端闭环并自动终止；
- Planner 顶层设计版本、使命一致性和三角色 FeatureReview 门禁；
- 原子且幂等的 PlannerDecision；
- runtime leader、Outbox 和 execution 三类租约；
- 崩溃后 Outbox 回收，以及按进程身份验证回收后才创建 execution 新 attempt；
- Prompt digest 与 execution/source cycle 强因果报告；
- Hook/Controller 双采集幂等收敛；
- 角色越权拒绝和 Observer 纯只读；
- SHA-256 审计链、正文工件摘要交叉校验和 SQLite 不可变触发器；
- 单一 `handoff-autonomous-loop` Skill 与固定角色 MCP 权限边界；
- 周期、时长、尝试、连续失败和 Provider 超时熔断；
- Windows UTF-8、命令发现与进程启动可移植性修复；
- STDIO/HTTP MCP 协议、插件/模板一致性、Ruff 和完整测试。

## 验证范围与证据

截至 2026-07-14，仓库基线使用以下可复现命令核验；自动化测试使用 Fake 通用适配器，不消耗真实模型：

```bash
uv run ruff check .
uv run pytest
```

该日期的仓库工作区结果为 Ruff `All checks passed!`、Pytest `56 passed`。测试覆盖通用 Planner/Controller 闭环、权限、租约与恢复、报告因果绑定、Hook/Controller 幂等收敛、审计链、STDIO/HTTP MCP 以及插件/模板一致性。后续提交的结果应以对应 CI 日志或重新运行上述命令的输出为准，而不是沿用这份历史数字，也不依赖某台机器的一次性沙盒描述。

真实 ChatGPT Scheduled task 与真实 `codex exec` 尚未由这些自动化测试证明。它们需要目标机器上的客户端登录态、插件信任、可执行文件发现和定时任务上下文，因此必须作为发布前独立集成验收，不能据此声称 ChatGPT 与 Codex 已完成无人值守实机闭环。

真实验收标准见 [无人值守部署与运行](autonomous-loop.md)：至少两轮自动 Prompt/报告、最终自动 complete、runtime 退出、执行期间只读审计不改变状态。

## 残余风险

1. Scheduled task 是分钟级轮询，机器或客户端关闭时不会运行。
2. 外部 Provider 只能达到至少一次调用和内部幂等收敛，不能宣称 exactly-once。
3. `CodexExecController` 是首个可运行适配器；更细粒度 SDK/App Server 控制必须通过后续必要性评审。
4. SQLite 本地明文，不应保存秘密或不可信多用户数据。
5. 插件、Hook 和 CLI 参数会随上游演进，发布前应复核官方文档和做真实客户端冒烟。
