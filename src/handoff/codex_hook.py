"""Codex Stop Hook 处理器，识别结构化报告并安全写入 Handoff 状态机。"""

from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from .automation_store import AutomationStore
from .git_snapshot import capture_git_snapshot, git_root
from .project_config import read_project_binding
from .report_parser import extract_handoff_report
from .service import HandoffService


def process_stop_event(
    payload: dict[str, Any], service: HandoffService | None = None
) -> dict[str, Any]:
    """处理一次 Codex Hook 事件并在满足条件时提交报告。

    输入：
        payload：Codex Hook JSON 对象；service：可选测试或自定义服务实例。
    输出：
        Hook 响应字典，始终包含 continue=True，可选 systemMessage。
    异常：
        报告解析、绑定或状态机异常会向调用方传播，由 main 转为非致命响应。
    """
    if payload.get("hook_event_name") != "Stop":
        return {"continue": True}

    report = extract_handoff_report(payload.get("last_assistant_message"))
    if report is None:
        return {"continue": True}

    cwd = Path(payload.get("cwd") or ".").resolve()
    repo = git_root(cwd)
    project_id = read_project_binding(repo)
    service = service or HandoffService()

    if not project_id:
        project = service.find_project_by_repo(repo)
        project_id = project.project_id if project else None
    if not project_id:
        return {
            "continue": True,
            "systemMessage": (
                "Handoff report was not stored because this repository is not initialized."
            ),
        }

    active_execution = AutomationStore(service.store).get_active_execution(project_id)
    if active_execution and not report.execution_id:
        report = report.model_copy(
            update={
                "responds_to_cycle_id": active_execution.source_cycle_id,
                "execution_id": active_execution.execution_id,
                "prompt_digest": active_execution.prompt_digest,
                "agent_kind": active_execution.provider,
                "thread_id": payload.get("session_id"),
                "turn_id": payload.get("turn_id"),
            }
        )
    elif not active_execution:
        report = report.model_copy(
            update={
                "agent_kind": "codex",
                "thread_id": payload.get("session_id"),
                "turn_id": payload.get("turn_id"),
            }
        )

    report.git = capture_git_snapshot(repo)
    report.metadata.update(
        {
            "source": "codex_stop_hook",
            "session_id": payload.get("session_id"),
            "turn_id": payload.get("turn_id"),
            "model": payload.get("model"),
            "permission_mode": payload.get("permission_mode"),
        }
    )
    if report.execution_id:
        idempotency_key = f"execution:{report.execution_id}"
    elif payload.get("turn_id"):
        idempotency_key = f"codex-turn:{payload['turn_id']}"
    else:
        report_digest = sha256(report.model_dump_json().encode("utf-8")).hexdigest()
        idempotency_key = f"hook-report:{report_digest}"
    cycle = service.submit_report(project_id, report, idempotency_key=idempotency_key)
    return {
        "continue": True,
        "systemMessage": (
            f"Handoff report stored as cycle {cycle.sequence} ({cycle.cycle_id}). "
            "The external planner can now evaluate it."
        ),
    }


def main() -> None:
    """从标准输入读取 Hook 事件并向标准输出写入 JSON 响应。

    输入：
        stdin 中的一份 JSON Hook 事件。
    输出：
        stdout 中的一行 JSON；任何异常都转换为 continue=True 的非致命消息。
    """
    try:
        payload = json.load(sys.stdin)
        output = process_stop_event(payload)
    except Exception as exc:  # Hook 失败不得阻止 Codex 正常结束。
        output = {"continue": True, "systemMessage": f"Handoff hook failed: {exc}"}
    json.dump(output, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
