#!/usr/bin/env python3
"""可安装插件的 Stop Hook 启动器，定位运行时并以非致命方式处理缺失依赖。"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path


def main() -> None:
    """定位 Handoff Python 运行时并执行正式 Stop Hook。

    输入：
        环境变量 PLUGIN_ROOT、当前脚本位置及 stdin Hook 事件。
    输出：
        正常时由 handoff.codex_hook.main 输出响应；缺少运行时时输出非致命 JSON。
    """
    plugin_root = Path(os.environ.get("PLUGIN_ROOT", Path(__file__).resolve().parents[1]))
    candidates = [plugin_root / "src"]
    if len(plugin_root.parents) > 1:
        candidates.append(plugin_root.parents[1] / "src")
    for candidate in candidates:
        if candidate.exists():
            sys.path.insert(0, str(candidate))

    try:
        hook_module = importlib.import_module("handoff.codex_hook")
    except ImportError as exc:
        json.dump(
            {
                "continue": True,
                "systemMessage": (
                    "Handoff plugin is installed, but the handoff-loop Python package "
                    "is unavailable. Install it so `handoff-mcp` and the Stop hook are on PATH. "
                    f"Import error: {exc}"
                ),
            },
            sys.stdout,
        )
        sys.stdout.write("\n")
        return
    hook_module.main()


if __name__ == "__main__":
    main()
