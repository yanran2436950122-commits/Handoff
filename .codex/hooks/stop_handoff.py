#!/usr/bin/env python3
"""源码仓库使用的轻量 Stop Hook 入口，将事件转交给 handoff.codex_hook。"""

from handoff.codex_hook import main

if __name__ == "__main__":
    main()
