"""Codex CLI Controller 的进程生命周期安全测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from handoff.adapters.base import ExecutionRequest
from handoff.adapters.codex_exec import CodexExecController
from handoff.models import NextPrompt, ProjectSpec


class _StartedProcess:
    """模拟已经成功创建、尚未开始读取输出的 Codex 子进程。"""

    pid = 4242
    stdout = None
    stderr = None

    def __init__(self) -> None:
        """初始化 wait 与 terminate 观察标志。

        输入：无。
        输出：无（构造测试进程）。
        """
        self.waited = False
        self.terminated = False

    def wait(self, timeout: float | None = None) -> int:
        """记录适配器已等待进程回收。

        输入：可选 timeout；测试中不使用其值。
        输出：模拟退出码 0。
        """
        self.waited = True
        return 0


def test_started_process_is_reaped_when_handle_callback_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证句柄持久化失败时不会遗留可继续写仓库的 Codex 子进程。

    输入：
        tmp_path：临时仓库；monkeypatch：隔离真实进程创建和终止。
    输出：
        无；回调异常被重抛前进程树已终止并 wait。
    """
    process = _StartedProcess()
    controller = CodexExecController("codex")
    monkeypatch.setattr("handoff.adapters.codex_exec.subprocess.Popen", lambda *a, **k: process)
    monkeypatch.setattr(controller, "_process_identity", lambda process_id: "test:identity")

    def terminate(started: _StartedProcess) -> None:
        """记录目标进程树已被定向终止。

        输入：模拟已启动进程。
        输出：无；设置 terminated 标志。
        """
        started.terminated = True

    monkeypatch.setattr(controller, "_terminate_process_tree", terminate)
    request = ExecutionRequest(
        execution_id="execution-test",
        project=ProjectSpec(
            project_id="demo",
            name="Demo",
            goal="Keep the external engineering loop auditable",
            repo_path=str(tmp_path),
        ),
        source_cycle_id="cycle-test",
        prompt_digest="a" * 64,
        next_prompt=NextPrompt(
            objective="Test cleanup",
            prompt="Do one bounded test",
            phase="foundation",
            acceptance_criteria=["The started child is reaped on callback failure"],
        ),
        rendered_prompt="bounded prompt",
        timeout_seconds=30,
    )

    def fail_to_persist(_handle: object) -> None:
        """模拟 SQLite 句柄持久化失败。

        输入：ControllerHandle（测试无需读取）。
        输出：无；始终抛出 RuntimeError。
        """
        raise RuntimeError("database unavailable")

    with pytest.raises(RuntimeError, match="database unavailable"):
        controller.execute(request, fail_to_persist)
    assert process.terminated is True
    assert process.waited is True
