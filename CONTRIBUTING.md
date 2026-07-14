# 参与贡献

感谢改进 Handoff。提交前请先确认改动直接服务于“外部 Planner 与可替换 Coding Agent 之间，
单项目、可审计、可恢复的无人工程循环”，不要把项目扩展为通用多智能体编排平台。

## 开发环境

要求 Python 3.11+ 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest
uv build
```

Windows 命令发现问题见 [Windows 安装与 PATH 排障](docs/windows-installation.md)。

## 变更规则

- 新功能必须先记录多角色必要性评审，至少覆盖 Product/Scope、Architecture/Integration、
  Reliability/Security，并说明更小替代方案。
- 只有直接消除核心闭环缺口且结论为 `required` 的功能可以实现。
- Provider 细节放在 `PlannerTrigger` 或 `CodingAgentController` 适配器中，不进入领域状态机。
- 不弱化角色、租约、预算、因果报告、审计链、沙箱或危险操作审批。
- 新增或修改的方法必须准确说明作用、输入、输出与相关异常；实现保持简洁并优先复用现有结构。
- 不自动提交、推送、部署或发布外部系统，除非维护者针对该操作明确授权。

## 测试与文档

修复缺陷应增加可复现测试。新增 Provider 适配器至少覆盖成功、超时、取消、重复投递、崩溃恢复
和不可确认进程身份等边界。影响 CLI、MCP、Skill、Hook、权限、数据模型或运行流程时，同步更新相应文档。

真实模型或客户端验收不能用 Fake Provider 测试代替。提交真实验收结果时，应记录环境前提、
至少两轮自动 Prompt/报告、终态、runtime 退出和只读审计结果，但不得提交令牌、会话凭据、
本地数据库、客户数据或个人绝对路径。

## 提交前检查

```bash
git status --short
uv run ruff check .
uv run pytest
uv build
```

还应确认：

- `.env`、`*.sqlite3`、`.handoff/project.json`、虚拟环境、缓存和 `dist/` 未被跟踪；
- 文档没有个人用户名、本机路径、访问令牌或过时的验收结论；
- 插件、模板和仓库级 Skill/Hook 的镜像文件保持一致；
- 新增 Markdown 相对链接可以从其所在目录解析；
- CHANGELOG 只记录已交付行为，不把计划写成已实现事实。

## 安全问题

不要在公开 Issue 中提交漏洞利用细节、凭据或生产数据。安全边界和报告要求见
[SECURITY.md](SECURITY.md)。
