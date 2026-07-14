"""STDIO 与 Streamable HTTP MCP 的真实协议集成测试。"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

EXPECTED_TOOLS = {
    "handoff_initialize_project",
    "handoff_get_project",
    "handoff_submit_report",
    "handoff_get_pending_report",
    "handoff_publish_next_prompt",
    "handoff_resolve_cycle",
    "handoff_resume_project",
    "handoff_claim_next_prompt",
    "handoff_status",
    "handoff_list_cycles",
    "handoff_list_events",
    "handoff_commit_planner_decision",
    "handoff_submit_execution_report",
    "handoff_bootstrap_idea",
    "handoff_list_plan_revisions",
    "handoff_list_executions",
    "handoff_list_outbox",
    "handoff_events_after",
    "handoff_verify_audit",
    "handoff_health",
}


def _free_port() -> int:
    """向操作系统申请一个暂时可用的本地 TCP 端口。

    输入：
        无。
    输出：
        可用端口号整数。
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(port: int, process: subprocess.Popen[str]) -> None:
    """等待子进程监听指定端口，或在失败/超时后抛出断言。

    输入：
        port：测试输入或夹具参数；process：测试输入或夹具参数。
    输出：
        无。
    """
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise AssertionError(f"HTTP MCP exited early\nstdout={stdout}\nstderr={stderr}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("HTTP MCP did not open its port")


def test_stdio_mcp_handshake_and_health(tmp_path: Path) -> None:
    """验证 STDIO MCP 握手、工具发现和健康检查。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """

    async def run() -> None:
        """启动 STDIO 客户端并验证握手、工具清单与健康响应。

        输入：
            无；通过闭包读取 tmp_path。
        输出：
            无；协议或断言失败时抛出异常。
        """
        env = {
            **os.environ,
            "HANDOFF_HOME": str(tmp_path / "home"),
            "HANDOFF_ROLE": "admin",
        }
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "handoff.mcp_server"],
            env=env,
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            assert {tool.name for tool in tools.tools} == EXPECTED_TOOLS
            result = await session.call_tool("handoff_health")
            assert result.isError is False
            assert result.structuredContent
            assert result.structuredContent["ok"] is True

    anyio.run(run)


def test_streamable_http_mcp_handshake(tmp_path: Path) -> None:
    """验证 Streamable HTTP MCP 握手与工具发现。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    port = _free_port()
    env = {**os.environ, "HANDOFF_HOME": str(tmp_path / "home")}
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from handoff.mcp_server import http_main; http_main()",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_for_port(port, process)

        async def run() -> None:
            """连接本地 HTTP MCP 并验证初始化与工具发现。

            输入：
                无；通过闭包读取 port。
            输出：
                无；连接或断言失败时抛出异常。
            """
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as streams:
                read, write, _ = streams
                async with ClientSession(read, write) as session:  # noqa: SIM117
                    await session.initialize()
                    tools = await session.list_tools()
                    assert EXPECTED_TOOLS.issubset({tool.name for tool in tools.tools})

        anyio.run(run)
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def test_stdio_mcp_full_cycle(tmp_path: Path) -> None:
    """验证通过真实 STDIO MCP 完成项目、报告、提示、领取和决议全流程。

    输入：
        tmp_path：测试输入或夹具参数。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """

    async def run() -> None:
        """通过真实 STDIO MCP 执行完整项目生命周期。

        输入：
            无；通过闭包读取 tmp_path。
        输出：
            无；任一工具调用或断言失败时抛出异常。
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {
            **os.environ,
            "HANDOFF_HOME": str(tmp_path / "home"),
            "HANDOFF_ROLE": "admin",
        }
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "handoff.mcp_server"],
            env=env,
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            initialized = await session.call_tool(
                "handoff_initialize_project",
                arguments={
                    "project_id": "demo",
                    "name": "Demo",
                    "goal": "Ship a verified demo",
                    "repo_path": str(repo),
                    "install_repo_files": False,
                },
            )
            assert initialized.isError is False
            assert initialized.structuredContent["project"]["project_id"] == "demo"

            submitted = await session.call_tool(
                "handoff_submit_report",
                arguments={
                    "project_id": "demo",
                    "idempotency_key": "bootstrap",
                    "report": {
                        "summary": "Initial project brief",
                        "recommended_next_step": "Build the first vertical slice",
                        "phase": "foundation",
                    },
                },
            )
            assert submitted.isError is False
            cycle_id = submitted.structuredContent["cycle_id"]

            published = await session.call_tool(
                "handoff_publish_next_prompt",
                arguments={
                    "cycle_id": cycle_id,
                    "next_prompt": {
                        "objective": "Create a runnable vertical slice",
                        "prompt": "Implement only the smallest runnable path and verify it.",
                        "phase": "vertical_slice",
                        "acceptance_criteria": ["The path runs end to end"],
                        "required_checks": ["pytest -q"],
                    },
                },
            )
            assert published.isError is False
            assert published.structuredContent["status"] == "prompt_ready"

            claimed = await session.call_tool(
                "handoff_claim_next_prompt",
                arguments={"project_id": "demo"},
            )
            assert claimed.isError is False
            assert claimed.structuredContent["available"] is True
            assert claimed.structuredContent["cycle"]["status"] == "prompt_delivered"

            second = await session.call_tool(
                "handoff_submit_report",
                arguments={
                    "project_id": "demo",
                    "idempotency_key": "implementation-1",
                    "report": {
                        "summary": "Vertical slice completed",
                        "completed": ["Runnable path"],
                        "tests": [
                            {
                                "command": "pytest -q",
                                "outcome": "passed",
                                "details": "all tests passed",
                            }
                        ],
                        "phase": "vertical_slice",
                    },
                },
            )
            assert second.isError is False
            second_cycle_id = second.structuredContent["cycle_id"]

            resolved = await session.call_tool(
                "handoff_resolve_cycle",
                arguments={
                    "cycle_id": second_cycle_id,
                    "resolution": {
                        "outcome": "complete",
                        "summary": "Goal met",
                        "evidence": ["pytest -q passed", "runnable path delivered"],
                    },
                },
            )
            assert resolved.isError is False
            assert resolved.structuredContent["status"] == "closed"

            status = await session.call_tool(
                "handoff_status",
                arguments={"project_id": "demo"},
            )
            assert status.isError is False
            assert status.structuredContent["action_required"] == "project_complete"

    anyio.run(run)


def test_http_server_refuses_non_loopback_without_explicit_override() -> None:
    """验证 HTTP 服务默认拒绝未经显式允许的非回环绑定。

    输入：
        无。
    输出：
        无；测试通过时正常返回，断言失败时由 pytest 报告。
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from handoff.mcp_server import http_main; http_main()",
            "--host",
            "0.0.0.0",
            "--port",
            "8765",
        ],
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert completed.returncode == 2
    assert "refusing to bind" in completed.stderr
