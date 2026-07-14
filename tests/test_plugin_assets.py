"""插件、Skill、市场与 Hook 打包工件一致性测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from handoff import __version__

ROOT = Path(__file__).resolve().parents[1]


def _files(root: Path) -> dict[Path, bytes]:
    """递归读取目录内全部文件，生成相对路径到字节内容的映射。

    输入：
        root：测试输入或夹具参数。
    输出：
        相对 Path 到文件字节的字典。
    """
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_canonical_plugin_matches_packaged_template() -> None:
    """验证标准插件目录与 wheel 内插件模板逐字节一致。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    canonical = _files(ROOT / "plugins" / "handoff")
    packaged = _files(ROOT / "src" / "handoff" / "templates" / "plugin")
    assert canonical == packaged


def test_unified_repo_skill_matches_only_packaged_skill_template() -> None:
    """验证统一源码 Skill 与唯一打包 Skill 模板一致。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    canonical = _files(ROOT / ".agents" / "skills" / "handoff-autonomous-loop")
    templates = ROOT / "src" / "handoff" / "templates" / "skills"
    packaged = _files(templates / "handoff-autonomous-loop")
    assert canonical == packaged
    assert [path.parent.name for path in templates.glob("*/SKILL.md")] == [
        "handoff-autonomous-loop"
    ]


def test_plugin_manifest_and_component_paths_are_valid() -> None:
    """验证插件清单版本、组件路径和 MCP 依赖有效。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    plugin = ROOT / "plugins" / "handoff"
    manifest = json.loads(
        (plugin / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    assert manifest["version"] == __version__
    for field in ("skills", "mcpServers", "hooks"):
        value = manifest[field]
        assert value.startswith("./")
        assert (plugin / value).exists()

    servers = json.loads((plugin / ".mcp.json").read_text(encoding="utf-8"))
    assert servers == {
        "handoff": {
            "command": "handoff-mcp",
            "env": {
                "HANDOFF_ROLE": "planner",
                "HANDOFF_ACTOR_ID": "plugin:personal:planner",
            },
        }
    }

    skill_files = list((plugin / "skills").glob("*/SKILL.md"))
    assert [item.parent.name for item in skill_files] == ["handoff-autonomous-loop"]
    metadata = yaml.safe_load(
        (plugin / "skills" / "handoff-autonomous-loop" / "agents" / "openai.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert metadata["dependencies"]["tools"][0]["type"] == "mcp"
    assert metadata["dependencies"]["tools"][0]["value"] == "handoff"


def test_repo_marketplace_points_to_canonical_plugin() -> None:
    """验证本地市场条目指向标准插件目录。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    marketplace = json.loads(
        (ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8")
    )
    entry = next(item for item in marketplace["plugins"] if item["name"] == "handoff")
    source = entry["source"]["path"]
    assert source.startswith("./")
    assert (ROOT / source).resolve() == (ROOT / "plugins" / "handoff").resolve()


def test_canonical_plugin_hook_runs_from_source_checkout(tmp_path: Path) -> None:
    """验证标准插件 Hook 可在源码检出目录中运行。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    payload = {
        "hook_event_name": "Stop",
        "cwd": str(tmp_path),
        "turn_id": "turn-1",
        "last_assistant_message": "Ordinary completion message",
    }
    completed = subprocess.run(
        [sys.executable, str(ROOT / "plugins" / "handoff" / "hooks" / "stop_handoff.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "PLUGIN_ROOT": str(ROOT / "plugins" / "handoff")},
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"continue": True}


def test_plugin_hook_reports_missing_runtime_non_fatally(tmp_path: Path) -> None:
    """验证插件缺少 Python 运行时时返回非致命诊断。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    plugin = tmp_path / "plugin"
    hook_dir = plugin / "hooks"
    hook_dir.mkdir(parents=True)
    source = ROOT / "plugins" / "handoff" / "hooks" / "stop_handoff.py"
    target = hook_dir / "stop_handoff.py"
    target.write_bytes(source.read_bytes())

    completed = subprocess.run(
        [sys.executable, "-S", str(target)],
        input=json.dumps({"hook_event_name": "Stop"}),
        text=True,
        capture_output=True,
        check=False,
        env={"PLUGIN_ROOT": str(plugin)},
        timeout=10,
    )
    assert completed.returncode == 0
    payload = json.loads(completed.stdout)
    assert payload["continue"] is True
    assert "Python package is unavailable" in payload["systemMessage"]
