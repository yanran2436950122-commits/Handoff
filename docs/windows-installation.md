# Windows 安装与 PATH 排障

本文以 PowerShell、Handoff 源码目录 `D:\pyProject\Handoff`、`uv` 安装目录
`D:\uv`、Codex CLI 安装目录 `D:\codex` 为例。路径可以替换，但不要把令牌或密码写入命令历史、
项目文件或 Git 仓库。

## 1. 确认可执行文件

先查看实际文件名：

```powershell
Get-ChildItem D:\uv
Get-ChildItem D:\codex
```

下面示例假定存在 `D:\uv\uv.exe` 和 `D:\codex\codex.exe`。如果 Codex 实际位于子目录，
应把包含 `codex.exe` 的目录加入 `PATH`，而不是加入文件本身。

## 2. 配置当前 PowerShell 会话

`uv tool install` 默认把工具入口放在 `$env:USERPROFILE\.local\bin`。把三个目录加入当前会话：

```powershell
$env:Path = "D:\uv;D:\codex;$env:USERPROFILE\.local\bin;$env:Path"
Get-Command uv
Get-Command codex
```

可以用 uv 自身确认工具入口目录：

```powershell
& "D:\uv\uv.exe" tool dir --bin
```

如果接受 uv 自动更新用户 shell 配置，也可以运行 `& "D:\uv\uv.exe" tool update-shell`，然后
重新打开 PowerShell；仍需单独保证 `D:\uv` 和 `D:\codex` 在 `PATH`。

该设置只对当前窗口有效。若需永久保存到当前用户环境：

```powershell
$required = @("D:\uv", "D:\codex", "$env:USERPROFILE\.local\bin")
$current = [Environment]::GetEnvironmentVariable("Path", "User") -split ";"
$updated = @($required + $current | Where-Object { $_ } | Select-Object -Unique) -join ";"
[Environment]::SetEnvironmentVariable("Path", $updated, "User")
```

保存后关闭并重新打开 PowerShell。不要把整个系统 `PATH` 覆盖为空或只保留上述三个目录。

## 3. 从源码安装 Handoff

进入 Handoff 源码仓库后安装：

```powershell
Set-Location D:\pyProject\Handoff
& "D:\uv\uv.exe" tool install --force .
```

也可以在任意目录传入源码绝对路径：

```powershell
& "D:\uv\uv.exe" tool install --force D:\pyProject\Handoff
```

验证三个命令：

```powershell
Get-Command uv, codex, handoff
handoff version
codex --version
```

如果安装日志显示 `Installed executables`，但 `handoff` 仍无法识别，通常是
`$env:USERPROFILE\.local\bin` 尚未进入当前窗口的 `PATH`。可直接验证：

```powershell
& "$env:USERPROFILE\.local\bin\handoff.exe" version
```

## 4. 初始化目标开发仓库

以下命令可以从任意目录执行，因为目标仓库使用绝对路径：

```powershell
handoff init `
  --project-id demo `
  --name "演示项目" `
  --goal "实现已定义目标，证据满足后停止" `
  --repo "D:\path\to\target-repository" `
  --constraint "不得扩大产品范围"
```

默认会写入目标仓库的 `.handoff/project.json`、仓库级 Skill 和 Codex Stop Hook。
`.handoff/project.json` 是本地绑定文件，不应提交到 Handoff 自身的公开仓库。

安装个人 Planner 插件并诊断：

```powershell
handoff install-plugin --scope personal
handoff doctor --repo "D:\path\to\target-repository" --integration repo
handoff doctor --repo "D:\path\to\target-repository" --integration plugin
```

`doctor` 正常时退出码为 `0`，输出 JSON 中数据库、MCP 可执行文件、项目绑定与所选集成检查应为
`true`。任何 `false` 都应先处理，不要直接启动无人循环。

安装插件后应重新启动相关客户端并新建任务，使新 Skill/MCP 清单进入任务上下文。

## 5. 启动本地控制循环

当 Codex 已在 `PATH`：

```powershell
handoff run --project-id demo
```

若不希望修改 `PATH`，显式传入 Codex：

```powershell
handoff run --project-id demo --codex "D:\codex\codex.exe"
```

Handoff 数据库默认位于 `$env:USERPROFILE\.handoff\handoff.sqlite3`，因此运行命令不依赖当前目录。
可以通过 `HANDOFF_HOME` 改变数据目录，但同一项目的 Planner、runtime 和审计命令必须指向同一目录。

## 6. 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| `uv` 无法识别 | `D:\uv` 不在当前 `PATH` | 使用绝对路径运行，或重新配置 `PATH` |
| `handoff` 无法识别 | uv 工具入口目录不在 `PATH` | 加入 `$env:USERPROFILE\.local\bin` |
| `codex` 无法识别 | Codex 目录不在 `PATH` | 加入 `D:\codex`，或使用 `--codex` |
| `doctor` 找不到绑定 | 检查了错误仓库 | 使用目标仓库绝对路径 |
| 插件安装后不可见 | 旧任务没有刷新插件上下文 | 重启客户端并新建任务 |
| ChatGPT Web 无法使用本地 MCP | Web 任务不能启动本机 STDIO 命令 | 使用桌面 host，或部署经过认证的远程 MCP app |
| runtime 找不到项目 | 使用了不同 `HANDOFF_HOME` | 统一 Planner、runtime 与 CLI 的数据目录 |

下一步参阅 [ChatGPT 与 Codex 当前适配配置](chatgpt-codex-setup.md)。
