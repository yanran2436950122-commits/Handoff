"""Handoff 仓库集成与本地插件安装器，负责复制 Skill、Hook 和市场配置。"""

from __future__ import annotations

import json
import shlex
import sys
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Literal

from .project_config import write_project_binding

_SKILL_NAMES = ("handoff-autonomous-loop",)


def install_repo_integration(
    repo_path: str | Path,
    project_id: str,
    *,
    overwrite: bool = False,
) -> list[Path]:
    """向目标仓库安装项目绑定、统一 Handoff Skill 与 Codex Stop Hook。

    输入：
        repo_path：目标仓库；project_id：项目标识；overwrite：是否覆盖既有 Handoff 文件。
    输出：
        本次实际写入或更新的 Path 列表。
    异常：
        ValueError：既有 Hook 配置不是有效结构；OSError：文件操作失败。
    """
    repo = Path(repo_path).expanduser().resolve()
    written = [write_project_binding(repo, project_id)]

    template_root = files("handoff").joinpath("templates", "skills")
    for skill_name in _SKILL_NAMES:
        source = template_root.joinpath(skill_name)
        target = repo / ".agents" / "skills" / skill_name
        written.extend(_copy_tree(source, target, overwrite=overwrite))

    hook_script = repo / ".codex" / "hooks" / "stop_handoff.py"
    script = """#!/usr/bin/env python3
from handoff.codex_hook import main

if __name__ == \"__main__\":
    main()
"""
    if _write(hook_script, script, overwrite=overwrite):
        hook_script.chmod(0o755)
        written.append(hook_script)

    command = f"{shlex.quote(sys.executable)} -m handoff.codex_hook"
    hook_entry = {
        "hooks": [
            {
                "type": "command",
                "command": command,
                "commandWindows": f'"{sys.executable}" -m handoff.codex_hook',
                "timeout": 30,
                "statusMessage": "Submitting Handoff iteration report",
            }
        ]
    }
    hooks_path = repo / ".codex" / "hooks.json"
    if _upsert_stop_hook(hooks_path, hook_entry, overwrite=overwrite):
        written.append(hooks_path)
    return written


def install_plugin(
    *,
    scope: Literal["repo", "personal"] = "repo",
    repo_path: str | Path = ".",
    home: str | Path | None = None,
    overwrite: bool = False,
) -> dict[str, object]:
    """安装可分发的 Handoff 插件并注册本地插件市场。

    输入：
        scope：repo 或 personal；repo_path/home：安装根目录；overwrite：是否覆盖。
    输出：
        包含安装范围、插件目录、市场文件和写入文件列表的字典。
    异常：
        ValueError：scope 或市场配置无效。
    """
    if scope not in {"repo", "personal"}:
        raise ValueError("scope must be 'repo' or 'personal'")

    plugin_dir, marketplace_path, source_path = _plugin_locations(
        scope=scope, repo_path=repo_path, home=home
    )

    plugin_template = files("handoff").joinpath("templates", "plugin")
    written = _copy_tree(plugin_template, plugin_dir, overwrite=overwrite)
    mcp_path = plugin_dir / ".mcp.json"
    if mcp_path in written or overwrite:
        role = "planner" if scope == "personal" else "executor"
        mcp_payload = {
            "handoff": {
                "command": "handoff-mcp",
                "env": {
                    "HANDOFF_ROLE": role,
                    "HANDOFF_ACTOR_ID": f"plugin:{scope}:{role}",
                },
            }
        }
        mcp_path.write_text(
            json.dumps(mcp_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    marketplace_changed = _upsert_marketplace(
        marketplace_path,
        source_path=source_path,
        overwrite=overwrite,
    )
    if marketplace_changed:
        written.append(marketplace_path)

    hook = plugin_dir / "hooks" / "stop_handoff.py"
    if hook.exists():
        hook.chmod(0o755)

    return {
        "scope": scope,
        "plugin_dir": str(plugin_dir),
        "marketplace": str(marketplace_path),
        "written_files": [str(path) for path in written],
    }


def inspect_plugin_installation(
    *,
    scope: Literal["repo", "personal"] = "personal",
    repo_path: str | Path = ".",
    home: str | Path | None = None,
) -> dict[str, bool | str]:
    """检查仓库级或个人级插件安装是否完整。

    输入：
        scope：检查范围；repo_path/home：对应根目录。
    输出：
        各清单、MCP、Hook、Skill 与市场条目的存在状态字典。
    """
    plugin_dir, marketplace_path, source_path = _plugin_locations(
        scope=scope, repo_path=repo_path, home=home
    )
    marketplace_entry = False
    if marketplace_path.exists():
        try:
            payload = json.loads(marketplace_path.read_text(encoding="utf-8"))
            marketplace_entry = any(
                item.get("name") == "handoff"
                and isinstance(item.get("source"), dict)
                and item["source"].get("path") == source_path
                for item in payload.get("plugins", [])
                if isinstance(item, dict)
            )
        except (OSError, json.JSONDecodeError, AttributeError):
            marketplace_entry = False

    return {
        "scope": scope,
        "plugin_dir": str(plugin_dir),
        "marketplace": str(marketplace_path),
        "manifest": (plugin_dir / ".codex-plugin" / "plugin.json").exists(),
        "mcp": (plugin_dir / ".mcp.json").exists(),
        "hook": (plugin_dir / "hooks" / "hooks.json").exists(),
        "hook_script": (plugin_dir / "hooks" / "stop_handoff.py").exists(),
        "autonomous_skill": (
            plugin_dir / "skills" / "handoff-autonomous-loop" / "SKILL.md"
        ).exists(),
        "autonomous_skill_ui": (
            plugin_dir / "skills" / "handoff-autonomous-loop" / "agents" / "openai.yaml"
        ).exists(),
        "marketplace_file": marketplace_path.exists(),
        "marketplace_entry": marketplace_entry,
    }


def inspect_repo_integration(repo_path: str | Path) -> dict[str, bool | str | None]:
    """检查目标仓库的绑定、Skill 与 Hook 文件。

    输入：
        repo_path：目标仓库路径。
    输出：
        仓库路径、项目 ID 和各集成文件存在状态字典。
    """
    repo = Path(repo_path).expanduser().resolve()
    binding = repo / ".handoff" / "project.json"
    project_id = None
    if binding.exists():
        try:
            project_id = json.loads(binding.read_text(encoding="utf-8")).get("project_id")
        except (OSError, json.JSONDecodeError):
            project_id = None
    return {
        "repo": str(repo),
        "binding": binding.exists(),
        "project_id": project_id,
        "codex_hook": (repo / ".codex" / "hooks.json").exists(),
        "autonomous_skill": (
            repo / ".agents" / "skills" / "handoff-autonomous-loop" / "SKILL.md"
        ).exists(),
        "autonomous_skill_ui": (
            repo
            / ".agents"
            / "skills"
            / "handoff-autonomous-loop"
            / "agents"
            / "openai.yaml"
        ).exists(),
    }


def _plugin_locations(
    *,
    scope: Literal["repo", "personal"],
    repo_path: str | Path,
    home: str | Path | None,
) -> tuple[Path, Path, str]:
    """计算不同安装范围对应的插件与市场位置。

    输入：
        scope：repo 或 personal；repo_path：仓库根；home：可选用户主目录覆盖。
    输出：
        plugin_dir、marketplace_path、市场 source_path 三元组。
    异常：
        ValueError：scope 非法。
    """
    if scope == "repo":
        root = Path(repo_path).expanduser().resolve()
        return (
            root / "plugins" / "handoff",
            root / ".agents" / "plugins" / "marketplace.json",
            "./plugins/handoff",
        )
    if scope == "personal":
        user_home = Path(home or Path.home()).expanduser().resolve()
        return (
            user_home / ".codex" / "plugins" / "handoff",
            user_home / ".agents" / "plugins" / "marketplace.json",
            "./.codex/plugins/handoff",
        )
    raise ValueError("scope must be 'repo' or 'personal'")


def _copy_tree(source: Traversable, target: Path, *, overwrite: bool) -> list[Path]:
    """递归复制 importlib 资源树到文件系统。

    输入：
        source：资源目录；target：目标目录；overwrite：是否覆盖。
    输出：
        实际写入的 Path 列表。
    """
    written: list[Path] = []
    for child in source.iterdir():
        destination = target / child.name
        if child.is_dir():
            written.extend(_copy_tree(child, destination, overwrite=overwrite))
            continue
        if _write_bytes(destination, child.read_bytes(), overwrite=overwrite):
            written.append(destination)
    return written


def _upsert_stop_hook(path: Path, hook_entry: dict[str, object], *, overwrite: bool) -> bool:
    """在 hooks.json 中非破坏性新增或更新 Handoff Stop Hook。

    输入：
        path：Hook 配置路径；hook_entry：Handoff 条目；overwrite：是否替换已有条目。
    输出：
        文件发生写入时为 True，否则为 False。
    异常：
        ValueError：JSON 或 hooks/Stop 结构无效。
    """
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid hooks JSON: {path}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"Invalid hooks structure: {path}")
    else:
        payload = {}

    hooks = payload.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"Invalid hooks structure: {path}")
    stop_hooks = hooks.setdefault("Stop", [])
    if not isinstance(stop_hooks, list):
        raise ValueError(f"Invalid Stop hooks structure: {path}")

    existing_index = next(
        (index for index, item in enumerate(stop_hooks) if _is_handoff_hook(item)),
        None,
    )
    if existing_index is not None:
        if not overwrite:
            return False
        stop_hooks[existing_index] = hook_entry
    else:
        stop_hooks.append(hook_entry)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return True


def _is_handoff_hook(value: object) -> bool:
    """判断任意 Hook 配置项是否属于 Handoff。

    输入：
        value：待检查对象。
    输出：
        命令中包含 Handoff Hook 标识时为 True，否则为 False。
    """
    if not isinstance(value, dict):
        return False
    nested = value.get("hooks", [])
    if not isinstance(nested, list):
        return False
    for hook in nested:
        if not isinstance(hook, dict):
            continue
        commands = (hook.get("command"), hook.get("commandWindows"))
        if any(
            isinstance(command, str)
            and any(
                token in command
                for token in ("handoff.codex_hook", "stop_handoff.py", "handoff-codex-stop")
            )
            for command in commands
        ):
            return True
    return False


def _upsert_marketplace(path: Path, *, source_path: str, overwrite: bool) -> bool:
    """在本地 marketplace.json 中新增或更新 Handoff 插件条目。

    输入：
        path：市场文件；source_path：插件相对来源路径；overwrite：是否替换已有条目。
    输出：
        文件发生写入时为 True，否则为 False。
    异常：
        ValueError：市场 JSON 结构无效。
    """
    default = {
        "name": "handoff-local",
        "interface": {"displayName": "Handoff Local"},
        "plugins": [],
    }
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid marketplace JSON: {path}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("plugins", []), list):
            raise ValueError(f"Invalid marketplace structure: {path}")
    else:
        payload = default

    plugin = {
        "name": "handoff",
        "source": {"source": "local", "path": source_path},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Developer Tools",
    }
    plugins = payload.setdefault("plugins", [])
    existing_index = next(
        (index for index, item in enumerate(plugins) if item.get("name") == "handoff"),
        None,
    )
    if existing_index is not None:
        if not overwrite:
            return False
        plugins[existing_index] = plugin
    else:
        plugins.append(plugin)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return True


def _write(path: Path, content: str, *, overwrite: bool) -> bool:
    """按覆盖策略写入 UTF-8 文本文件。

    输入：
        path：目标文件；content：文本内容；overwrite：是否覆盖。
    输出：
        实际写入时为 True，因文件已存在而跳过时为 False。
    """
    return _write_bytes(path, content.encode("utf-8"), overwrite=overwrite)


def _write_bytes(path: Path, content: bytes, *, overwrite: bool) -> bool:
    """按覆盖策略写入二进制文件。

    输入：
        path：目标文件；content：字节内容；overwrite：是否覆盖。
    输出：
        实际写入时为 True，因文件已存在而跳过时为 False。
    """
    if path.exists() and not overwrite:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return True
