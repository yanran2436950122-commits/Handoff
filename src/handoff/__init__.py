"""Handoff 包的公开入口，导出核心数据模型、服务类与版本号。"""

from .models import CycleResolution, IterationReport, NextPrompt, ProjectSpec
from .service import HandoffService

__all__ = [
    "CycleResolution",
    "HandoffService",
    "IterationReport",
    "NextPrompt",
    "ProjectSpec",
]
__version__ = "0.3.0"
