"""基于官方 Codex 非交互 CLI 的无 shell 执行适配器。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from ..automation_models import ControllerHandle, ControllerResult
from .base import ExecutionRequest


class _TailBuffer:
    """在线程安全的内存上限内保留文本输出尾部。

    输入：
        最大 UTF-8 字节数。
    输出：
        可持续追加并最终读取的有界尾部缓冲区。
    """

    def __init__(self, max_bytes: int) -> None:
        """初始化空片段队列和字节计数。

        输入：
            max_bytes：最大保留 UTF-8 字节数。
        输出：
            无（构造缓冲区）。
        """
        self.max_bytes = max_bytes
        self._parts: deque[str] = deque()
        self._size = 0
        self._lock = threading.Lock()

    def append(self, value: str) -> None:
        """追加文本并从头部丢弃超限内容。

        输入：
            value：子进程输出片段。
        输出：
            无；缓冲区始终不超过 max_bytes。
        """
        encoded = value.encode("utf-8", errors="replace")
        if len(encoded) > self.max_bytes:
            value = encoded[-self.max_bytes :].decode("utf-8", errors="replace")
            encoded = value.encode("utf-8")
        with self._lock:
            self._parts.append(value)
            self._size += len(encoded)
            while self._parts and self._size > self.max_bytes:
                removed = self._parts.popleft()
                self._size -= len(removed.encode("utf-8", errors="replace"))

    def text(self) -> str:
        """返回当前保留的输出尾部。

        输入：无。
        输出：按原始顺序拼接的字符串。
        """
        with self._lock:
            return "".join(self._parts)


class CodexExecController:
    """用 argv 启动 Codex exec，并把 JSONL 事件收敛为统一结果。

    输入：
        Codex 可执行文件、可选额外参数和最大保留输出字节数。
    输出：
        可被 LoopRuntime 替换为 SDK、Claude Code 或其他 Agent 的 Controller。
    """

    def __init__(
        self,
        executable: str = "codex",
        *,
        extra_args: tuple[str, ...] = (),
        max_output_bytes: int = 2_000_000,
    ) -> None:
        """保存安全的进程启动配置。

        输入：
            executable、extra_args 与输出上限。
        输出：
            无（构造 Controller）。
        """
        self.executable = executable
        self.extra_args = extra_args
        self.max_output_bytes = max_output_bytes

    @property
    def provider(self) -> str:
        """返回 Codex CLI provider 名称。

        输入：无。
        输出：codex_exec。
        """
        return "codex_exec"

    @property
    def supports_managed_cancellation(self) -> bool:
        """声明 Codex 子进程具备可验证的定向取消能力。

        输入：无。
        输出：始终为 True。
        """
        return True

    def execute(
        self,
        request: ExecutionRequest,
        on_started: Callable[[ControllerHandle], None],
    ) -> ControllerResult:
        """在项目仓库内执行自包含 Prompt 并解析 JSONL 最终消息。

        输入：
            request：含仓库、沙盒、超时与渲染 Prompt 的 ExecutionRequest；
            on_started：进程启动后立即持久化可恢复句柄的回调。
        输出：
            成功或失败的 ControllerResult；不抛出普通进程失败。
        """
        project = request.project
        args = [
            self.executable,
            "exec",
            "--json",
            "--sandbox",
            project.automation_policy.sandbox_mode,
            *self.extra_args,
            request.rendered_prompt,
        ]
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            process = subprocess.Popen(
                args,
                cwd=Path(project.repo_path),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                creationflags=flags,
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            return ControllerResult(
                succeeded=False,
                error_code="process_start_failed",
                error_summary=f"Codex process could not start: {type(exc).__name__}",
            )
        identity = self._process_identity(process.pid)
        try:
            on_started(
                ControllerHandle(
                    provider=self.provider,
                    handle_id=f"pid:{process.pid}",
                    process_id=process.pid,
                    process_identity=identity,
                )
            )
        except Exception:
            self._terminate_process_tree(process)
            process.wait()
            raise
        stdout_buffer = _TailBuffer(self.max_output_bytes)
        stderr_buffer = _TailBuffer(self.max_output_bytes)
        stdout_thread = threading.Thread(
            target=self._drain_stream,
            args=(process.stdout, stdout_buffer),
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=self._drain_stream,
            args=(process.stderr, stderr_buffer),
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()
        try:
            process.wait(timeout=request.timeout_seconds)
        except subprocess.TimeoutExpired:
            self._terminate_process_tree(process)
            process.wait()
            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)
            return ControllerResult(
                succeeded=False,
                process_id=process.pid,
                exit_code=process.returncode,
                final_message=stdout_buffer.text(),
                error_code="executor_timeout",
                error_summary="Codex execution exceeded its configured timeout",
            )
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
        stdout = stdout_buffer.text()
        stderr = stderr_buffer.text()
        final_message, thread_id, turn_id = self._parse_jsonl(self._bounded(stdout))
        if process.returncode != 0:
            return ControllerResult(
                succeeded=False,
                process_id=process.pid,
                exit_code=process.returncode,
                final_message=final_message,
                thread_id=thread_id,
                turn_id=turn_id,
                error_code="nonzero_exit",
                error_summary=self._bounded(stderr, 2000) or "Codex exited unsuccessfully",
            )
        return ControllerResult(
            succeeded=True,
            process_id=process.pid,
            exit_code=process.returncode,
            final_message=final_message,
            thread_id=thread_id,
            turn_id=turn_id,
        )

    def cancel(self, handle: ControllerHandle) -> bool:
        """验证进程身份并定向终止一个持久化的 Codex 进程树。

        输入：
            handle：启动回调产生的 ControllerHandle。
        输出：
            进程已不存在或身份匹配且终止请求成功时为 True；否则为 False。
        """
        if handle.provider != self.provider or handle.process_id is None:
            return False
        current_identity = self._process_identity(handle.process_id)
        if current_identity is None:
            return not self._process_exists(handle.process_id)
        if not handle.process_identity or current_identity != handle.process_identity:
            return False
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/PID", str(handle.process_id), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return self._wait_for_identity_exit(
                handle.process_id,
                handle.process_identity,
                timeout_seconds=5.0 if completed.returncode == 0 else 1.0,
            )
        try:
            os.killpg(handle.process_id, signal.SIGKILL)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return self._wait_for_identity_exit(
            handle.process_id,
            handle.process_identity,
            timeout_seconds=5.0,
        )

    def _wait_for_identity_exit(
        self,
        process_id: int,
        process_identity: str | None,
        *,
        timeout_seconds: float,
    ) -> bool:
        """等待指定进程身份消失，避免把 Access Denied 误判为终止成功。

        输入：
            process_id、原进程身份与最大等待秒数。
        输出：
            原进程明确消失或 PID 已复用时为 True；超时或无法排除存在时为 False。
        """
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            current = self._process_identity(process_id)
            if current is None:
                if not self._process_exists(process_id):
                    return True
            elif process_identity and current != process_identity:
                return True
            time.sleep(0.05)
        return False

    @staticmethod
    def _process_exists(process_id: int) -> bool:
        """判断 PID 是否仍存在，并把访问拒绝视为存在而非安全消失。

        输入：
            process_id：待检查系统进程 ID。
        输出：
            进程存在或无法排除存在时为 True；明确不存在时为 False。
        """
        if os.name == "nt":
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, process_id)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return ctypes.windll.kernel32.GetLastError() != 87
        try:
            os.kill(process_id, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def _process_identity(process_id: int) -> str | None:
        """读取不会随 PID 复用而保持不变的操作系统进程创建身份。

        输入：
            process_id：待识别的系统进程 ID。
        输出：
            Windows 创建 FILETIME 或 Linux 启动 tick；进程不存在或不支持时为 None。
        """
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, process_id)
            if not handle:
                return None
            creation = wintypes.FILETIME()
            exit_time = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            try:
                ok = ctypes.windll.kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation),
                    ctypes.byref(exit_time),
                    ctypes.byref(kernel),
                    ctypes.byref(user),
                )
                if not ok:
                    return None
                value = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return f"windows-filetime:{value}"
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        try:
            stat = Path(f"/proc/{process_id}/stat").read_text(encoding="utf-8")
        except OSError:
            return None
        fields = stat.rsplit(")", 1)[-1].split()
        return f"linux-start-tick:{fields[19]}" if len(fields) > 19 else None

    def _bounded(self, value: str, limit: int | None = None) -> str:
        """按 UTF-8 字节上限保留输出尾部，避免内存和审计无限增长。

        输入：
            value：输出文本；limit：可选覆盖上限。
        输出：
            不超过上限且 UTF-8 可解码的文本尾部。
        """
        encoded = value.encode("utf-8", errors="replace")
        bounded = encoded[-(limit or self.max_output_bytes) :]
        return bounded.decode("utf-8", errors="replace")

    @staticmethod
    def _drain_stream(stream: TextIO | None, buffer: _TailBuffer) -> None:
        """持续读取一个子进程文本流并写入有界尾部缓冲区。

        输入：
            stream：stdout/stderr 文本流或 None；buffer：目标缓冲区。
        输出：
            无；流结束后线程正常返回。
        """
        if stream is None:
            return
        try:
            for chunk in iter(stream.readline, ""):
                buffer.append(chunk)
        finally:
            stream.close()

    @staticmethod
    def _parse_jsonl(output: str) -> tuple[str, str | None, str | None]:
        """从 Codex exec JSONL 中提取最终 Agent 消息和会话标识。

        输入：
            output：可能含非 JSON 行的 UTF-8 文本。
        输出：
            final_message、thread_id、turn_id 三元组。
        """
        final_message = ""
        thread_id: str | None = None
        turn_id: str | None = None
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            event_type = event.get("type")
            if event_type == "thread.started":
                thread_id = event.get("thread_id") or event.get("threadId")
            elif event_type == "turn.started":
                turn_id = event.get("turn_id") or event.get("turnId")
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") in {"agent_message", "message"}:
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    final_message = text
            message = event.get("message")
            if isinstance(message, str) and event_type in {"message", "agent_message"}:
                final_message = message
        return final_message or output, thread_id, turn_id

    @staticmethod
    def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
        """定向终止 Controller 创建的进程组或 Windows 进程树。

        输入：
            process：本适配器创建且已超时的 Popen。
        输出：
            无；尽力结束目标树，不影响无关进程。
        """
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
