"""目标仓库绑定配置读写工具，维护 .handoff/project.json。"""

from __future__ import annotations

import json
from pathlib import Path

CONFIG_DIR = ".handoff"
CONFIG_FILE = "project.json"


def config_path(repo_path: str | Path) -> Path:
    """计算目标仓库的项目绑定文件路径。

    输入：
        repo_path：仓库根目录。
    输出：
        指向 .handoff/project.json 的绝对 Path。
    """
    return Path(repo_path).resolve() / CONFIG_DIR / CONFIG_FILE


def write_project_binding(repo_path: str | Path, project_id: str) -> Path:
    """写入仓库与 Handoff 项目的绑定文件。

    输入：
        repo_path：仓库根目录；project_id：项目标识。
    输出：
        已写入绑定文件的 Path。
    异常：
        OSError：目录创建或文件写入失败。
    """
    path = config_path(repo_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"project_id": project_id}, indent=2) + "\n", encoding="utf-8")
    return path


def read_project_binding(repo_path: str | Path) -> str | None:
    """读取仓库绑定的项目 ID。

    输入：
        repo_path：仓库根目录。
    输出：
        非空项目 ID；文件不存在、损坏或字段无效时返回 None。
    """
    path = config_path(repo_path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = payload.get("project_id")
    return value if isinstance(value, str) and value else None
