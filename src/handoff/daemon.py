"""handoff-loopd 阻塞循环入口，持续运行直到项目完成、阻塞或被中断。"""

from __future__ import annotations

import time
from collections.abc import Callable

from .automation_models import RuntimeTickResult
from .runtime import LoopRuntime


def run_loop(
    runtime: LoopRuntime,
    project_id: str,
    *,
    on_tick: Callable[[RuntimeTickResult], None] | None = None,
    max_ticks: int | None = None,
) -> RuntimeTickResult:
    """按项目轮询策略运行 tick，直到终态或测试上限。

    输入：
        runtime、project_id、可选 tick 回调和最大 tick 数。
    输出：
        最后一次 RuntimeTickResult。
    """
    ticks = 0
    while True:
        result = runtime.tick(project_id)
        ticks += 1
        if on_tick:
            on_tick(result)
        if result.terminal or (max_ticks is not None and ticks >= max_ticks):
            return result
        policy = runtime.service.get_project(project_id).automation_policy
        time.sleep(policy.poll_interval_seconds)
