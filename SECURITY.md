# 安全说明

## 报告漏洞

优先使用 GitHub 仓库的 **Security → Report a vulnerability** 私密报告入口。报告应包含受影响版本、
最小复现、影响、建议缓解方式，以及是否涉及凭据或生产数据。不要在公开 Issue、Discussion、
日志或测试工件中粘贴令牌、客户数据、可直接利用的未修复细节或本地数据库。

如果仓库尚未启用私密漏洞报告，只创建一个不含敏感细节的公开 Issue，请维护者提供私密联系渠道；
在私密渠道建立前不要公开完整复现。维护者确认收到后会先评估影响和临时缓解，再决定修复与披露时间。

## 支持版本

当前安全修复面向最新 `0.3.x` 版本线。

## 权限边界

MCP 进程通过固定 `HANDOFF_ROLE` 获得 planner、executor、observer 或 admin 权限；角色不是工具参数。Planner 不能领取执行，Executor 不能发布计划，Observer 不能写入，兼容的无租约写接口只允许 Admin。

编码 Agent 默认 `workspace-write`、网络关闭。Handoff 不绕过客户端沙盒、审批、管理员策略或危险操作确认，不默认 commit、push、部署或发布。

## 数据与凭据

SQLite 保存项目、计划、报告、Prompt、租约、外部引用和审计事件，但不加密。禁止写入密码、API Key、访问令牌、Authorization header、生产客户数据或其他秘密。Workspace Agent token 只从进程环境读取，不持久化。

## 传输

本地优先 STDIO。Streamable HTTP 仅应监听回环地址；内置服务没有应用级认证，禁止直接暴露到非可信网络。远程接入必须由外部认证与 TLS 边界保护。

## Hook 与进程

信任 Hook 前检查内容。Stop Hook 只解析显式报告、采集有界 Git 元数据并写本地数据库；它不等待 Planner。Codex CLI 通过 argv 且 `shell=False` 启动，输出有上限，超时只回收本 Controller 创建的进程树。

## 审计完整性

事件使用连续 SHA-256 哈希，SQLite 触发器拒绝 UPDATE/DELETE。该机制用于检测本地误改和普通篡改，不替代操作系统磁盘加密、访问控制、远端不可变日志或版本控制。
