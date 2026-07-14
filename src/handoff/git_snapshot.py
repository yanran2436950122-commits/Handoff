"""Git 仓库快照采集工具，为每轮报告补充分支、提交与工作区摘要。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .models import GitSnapshot


def capture_git_snapshot(cwd: str | Path) -> GitSnapshot | None:
    """采集指定目录所属 Git 仓库的轻量快照。

    输入：
        cwd：仓库内任意目录。
    输出：
        GitSnapshot；目录不是 Git 仓库或命令失败时返回 None。
    """
    root = _run(cwd, ["git", "rev-parse", "--show-toplevel"])
    if root is None:
        return None
    repo = root.strip()
    branch = _run(repo, ["git", "branch", "--show-current"])
    head = _run(repo, ["git", "rev-parse", "HEAD"])
    status = _run(repo, ["git", "status", "--porcelain=v1"])
    diff_stat = _run(repo, ["git", "diff", "--stat", "HEAD"])
    return GitSnapshot(
        branch=branch.strip() if branch else None,
        head=head.strip() if head else None,
        status_porcelain=status.splitlines() if status else [],
        diff_stat=diff_stat.strip() if diff_stat else "",
    )


def git_root(cwd: str | Path) -> Path:
    """解析指定目录所属 Git 仓库根目录。

    输入：
        cwd：待解析目录。
    输出：
        Git 根目录；无法解析时返回 cwd 的绝对路径。
    """
    root = _run(cwd, ["git", "rev-parse", "--show-toplevel"])
    return Path(root.strip()).resolve() if root else Path(cwd).resolve()


def _run(cwd: str | Path, command: list[str]) -> str | None:
    """在指定目录执行只读 Git 命令并捕获标准输出。

    输入：
        cwd：工作目录；command：完整命令参数列表。
    输出：
        成功时返回 stdout；失败、超时或无法启动时返回 None。
    """
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout if completed.returncode == 0 else None
