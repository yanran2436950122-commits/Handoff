"""仓库/插件安装器与命令行接口测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from typer.testing import CliRunner

from handoff.cli import app
from handoff.installer import (
    inspect_plugin_installation,
    inspect_repo_integration,
    install_plugin,
    install_repo_integration,
)

runner = CliRunner()


def test_installer_writes_binding_skills_and_hook(tmp_path: Path) -> None:
    """验证仓库安装器写入绑定、统一 Skill 和 Stop Hook。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    written = install_repo_integration(repo, "demo")

    assert repo / ".handoff" / "project.json" in written
    inspection = inspect_repo_integration(repo)
    assert inspection == {
        "repo": str(repo.resolve()),
        "binding": True,
        "project_id": "demo",
        "codex_hook": True,
        "autonomous_skill": True,
        "autonomous_skill_ui": True,
    }
    hooks = json.loads((repo / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    command = hooks["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert "-m handoff.codex_hook" in command


def test_installer_does_not_overwrite_skills_without_flag(tmp_path: Path) -> None:
    """验证未启用覆盖时保留用户自定义 Skill，启用后恢复模板。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    install_repo_integration(repo, "demo")
    skill = repo / ".agents" / "skills" / "handoff-autonomous-loop" / "SKILL.md"
    skill.write_text("custom\n", encoding="utf-8")

    install_repo_integration(repo, "demo", overwrite=False)
    assert skill.read_text(encoding="utf-8") == "custom\n"

    install_repo_integration(repo, "demo", overwrite=True)
    assert "Handoff 无人工程循环" in skill.read_text(encoding="utf-8")


def test_cli_initialize_bootstrap_and_status(tmp_path: Path) -> None:
    """验证 CLI 初始化、启动简报和状态查询完整路径。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"HANDOFF_HOME": str(tmp_path / "home")}

    result = runner.invoke(
        app,
        [
            "init",
            "--project-id",
            "demo",
            "--name",
            "Demo",
            "--goal",
            "Deliver demo",
            "--repo",
            str(repo),
            "--binding-only",
        ],
        env=env,
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["project"]["project_id"] == "demo"

    first = runner.invoke(
        app,
        ["bootstrap", "--project-id", "demo", "--summary", "Initial brief"],
        env=env,
    )
    assert first.exit_code == 0, first.output
    first_cycle = json.loads(first.output)
    assert first_cycle["sequence"] == 1

    status = runner.invoke(app, ["status", "--project-id", "demo"], env=env)
    assert status.exit_code == 0, status.output
    assert json.loads(status.output)["action_required"] == "plan_report"


def test_install_plugin_repo_scope_and_merge_marketplace(tmp_path: Path) -> None:
    """验证仓库级插件安装并保留既有市场条目。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    marketplace = repo / ".agents" / "plugins" / "marketplace.json"
    marketplace.parent.mkdir(parents=True)
    marketplace.write_text(
        json.dumps(
            {
                "name": "local",
                "plugins": [
                    {
                        "name": "existing",
                        "source": {"source": "local", "path": "./plugins/existing"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = install_plugin(scope="repo", repo_path=repo)

    assert result["plugin_dir"] == str((repo / "plugins" / "handoff").resolve())
    assert (repo / "plugins" / "handoff" / ".codex-plugin" / "plugin.json").exists()
    assert (
        repo
        / "plugins"
        / "handoff"
        / "skills"
        / "handoff-autonomous-loop"
        / "agents"
        / "openai.yaml"
    ).exists()
    payload = json.loads(marketplace.read_text(encoding="utf-8"))
    assert [plugin["name"] for plugin in payload["plugins"]] == ["existing", "handoff"]
    assert payload["plugins"][1]["source"]["path"] == "./plugins/handoff"
    mcp = json.loads(
        (repo / "plugins" / "handoff" / ".mcp.json").read_text(encoding="utf-8")
    )
    assert mcp["handoff"]["env"]["HANDOFF_ROLE"] == "executor"


def test_install_plugin_personal_scope_uses_home(tmp_path: Path) -> None:
    """验证个人级插件使用指定主目录。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    result = install_plugin(scope="personal", home=tmp_path)

    assert result["plugin_dir"] == str(tmp_path / ".codex" / "plugins" / "handoff")
    marketplace = tmp_path / ".agents" / "plugins" / "marketplace.json"
    payload = json.loads(marketplace.read_text(encoding="utf-8"))
    assert payload["plugins"][0]["source"]["path"] == "./.codex/plugins/handoff"
    mcp = json.loads(
        (tmp_path / ".codex" / "plugins" / "handoff" / ".mcp.json").read_text(
            encoding="utf-8"
        )
    )
    assert mcp["handoff"]["env"]["HANDOFF_ROLE"] == "planner"


def test_install_plugin_preserves_existing_entry_without_overwrite(tmp_path: Path) -> None:
    """验证插件文件的非覆盖与显式覆盖策略。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    install_plugin(scope="repo", repo_path=repo)
    plugin_json = repo / "plugins" / "handoff" / ".codex-plugin" / "plugin.json"
    plugin_json.write_text("custom\n", encoding="utf-8")

    install_plugin(scope="repo", repo_path=repo, overwrite=False)
    assert plugin_json.read_text(encoding="utf-8") == "custom\n"

    install_plugin(scope="repo", repo_path=repo, overwrite=True)
    assert json.loads(plugin_json.read_text(encoding="utf-8"))["name"] == "handoff"


def test_cli_install_plugin(tmp_path: Path) -> None:
    """验证 CLI 能安装仓库级插件并返回有效结果。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    result = runner.invoke(app, ["install-plugin", "--repo", str(repo)])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["scope"] == "repo"
    assert Path(payload["plugin_dir"]).exists()


def test_installer_preserves_unrelated_stop_hooks(tmp_path: Path) -> None:
    """验证安装器合并 Handoff Hook 时保留无关 Stop Hook。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks_path = repo / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True)
    hooks_path.write_text(
        json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo existing"}]}]}}
        ),
        encoding="utf-8",
    )

    install_repo_integration(repo, "demo")

    payload = json.loads(hooks_path.read_text(encoding="utf-8"))
    commands = [hook["command"] for entry in payload["hooks"]["Stop"] for hook in entry["hooks"]]
    assert "echo existing" in commands
    assert any("handoff.codex_hook" in command for command in commands)


def test_plugin_inspection_reports_complete_installation(tmp_path: Path) -> None:
    """验证插件检查器能识别完整安装。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    install_plugin(scope="personal", home=tmp_path)
    inspection = inspect_plugin_installation(scope="personal", home=tmp_path)

    assert inspection["manifest"] is True
    assert inspection["mcp"] is True
    assert inspection["hook"] is True
    assert inspection["hook_script"] is True
    assert inspection["autonomous_skill"] is True
    assert inspection["autonomous_skill_ui"] is True
    assert inspection["marketplace_file"] is True
    assert inspection["marketplace_entry"] is True


def test_cli_version() -> None:
    """验证 CLI 版本命令输出当前包版本。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.strip() == "0.3.0"


def test_doctor_accepts_personal_plugin_with_binding_only(tmp_path: Path, monkeypatch) -> None:
    """验证 doctor 接受个人插件加仅绑定仓库的推荐组合。

    输入：
        tmp_path：测试输入或夹具参数；monkeypatch：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    home = tmp_path / "plugin-home"
    state = tmp_path / "state"
    monkeypatch.setenv("HANDOFF_HOME", str(state))
    monkeypatch.setenv("PATH", str(Path(__import__("sys").executable).parent))

    service = __import__("handoff.service", fromlist=["HandoffService"]).HandoffService()
    spec = __import__("handoff.models", fromlist=["ProjectSpec"]).ProjectSpec(
        project_id="doctor-demo",
        name="Doctor Demo",
        goal="Verify setup",
        repo_path=str(repo),
    )
    service.initialize_project(spec)
    __import__("handoff.project_config", fromlist=["write_project_binding"]).write_project_binding(
        repo, "doctor-demo"
    )
    install_plugin(scope="personal", home=home)

    executable_dir = tmp_path / "bin"
    executable_dir.mkdir()
    executable = executable_dir / ("handoff-mcp.cmd" if os.name == "nt" else "handoff-mcp")
    script = "@exit /b 0\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n"
    executable.write_text(script, encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(executable_dir))

    result = runner.invoke(
        app,
        [
            "doctor",
            "--repo",
            str(repo),
            "--integration",
            "plugin",
            "--plugin-home",
            str(home),
        ],
        env={"HANDOFF_HOME": str(state), "PATH": str(executable_dir)},
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["selected_integration_ready"] is True
