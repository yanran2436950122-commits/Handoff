"""Handoff 应用服务层，为 CLI、MCP 和 Hook 提供稳定的业务操作接口。"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .models import (
    CycleRecord,
    CycleResolution,
    EventRecord,
    IterationReport,
    NextPrompt,
    ProjectSpec,
    ProjectStatus,
)
from .storage import SQLiteStore


class HandoffService:
    """Handoff 的应用服务门面，隔离调用方与 SQLite 细节。

    输入：
        可选 SQLiteStore；未提供时创建默认本地存储。
    输出：
        向 CLI、MCP 与 Hook 提供项目和周期操作的服务实例。
    """

    def __init__(self, store: SQLiteStore | None = None) -> None:
        """初始化应用服务。

        输入：
            store：可选持久化实现；为 None 时使用默认 SQLiteStore。
        输出：
            无（构造并保存 store 属性）。
        """
        self.store = store or SQLiteStore()

    def initialize_project(self, spec: ProjectSpec) -> ProjectSpec:
        """创建或更新项目章程。

        输入：
            spec：经校验的 ProjectSpec。
        输出：
            数据库中最终保存的 ProjectSpec。
        异常：
            RepositoryAlreadyBoundError、ProjectRepositoryMismatchError 或
            ProjectMissionMismatchError：违反仓库绑定或不可漂移使命约束。
        """
        return self.store.upsert_project(spec)

    def get_project(self, project_id: str) -> ProjectSpec:
        """按项目 ID 读取项目。

        输入：
            project_id：稳定项目标识。
        输出：
            对应 ProjectSpec。
        异常：
            ProjectNotFoundError：项目不存在。
        """
        return self.store.get_project(project_id)

    def find_project_by_repo(self, repo_path: str | Path) -> ProjectSpec | None:
        """按仓库路径查找绑定项目。

        输入：
            repo_path：字符串或 Path 仓库路径。
        输出：
            匹配的 ProjectSpec；未绑定时返回 None。
        """
        return self.store.find_project_by_repo(repo_path)

    def submit_report(
        self,
        project_id: str,
        report: IterationReport,
        *,
        idempotency_key: str | None = None,
    ) -> CycleRecord:
        """提交一份迭代报告并创建新的待规划周期。

        输入：
            project_id：项目标识；report：迭代报告；idempotency_key：可选幂等键。
        输出：
            新建或幂等复用的 CycleRecord。
        异常：
            ActiveCycleError、ProjectInactiveError 或 IdempotencyConflictError。
        """
        return self.store.create_cycle(
            cycle_id=str(uuid4()),
            project_id=project_id,
            report=report,
            idempotency_key=idempotency_key,
        )

    def get_pending_report(self, project_id: str) -> CycleRecord | None:
        """读取当前唯一待规划报告。

        输入：
            project_id：项目标识。
        输出：
            awaiting_plan 周期；不存在时返回 None。
        """
        return self.store.get_pending_cycle(project_id)

    def publish_next_prompt(self, cycle_id: str, prompt: NextPrompt) -> CycleRecord:
        """为待规划周期发布一次下一轮提示。

        输入：
            cycle_id：周期标识；prompt：NextPrompt。
        输出：
            状态更新为 prompt_ready 的 CycleRecord。
        异常：
            CycleNotFoundError 或 InvalidTransitionError。
        """
        return self.store.publish_prompt(cycle_id, prompt)

    def resolve_cycle(self, cycle_id: str, resolution: CycleResolution) -> CycleRecord:
        """将待规划周期决议为项目完成或阻塞。

        输入：
            cycle_id：周期标识；resolution：CycleResolution。
        输出：
            已关闭或阻塞的 CycleRecord。
        异常：
            CycleNotFoundError、InvalidTransitionError 或 ProjectInactiveError。
        """
        return self.store.resolve_cycle(cycle_id, resolution)

    def resume_project(self, project_id: str, note: str) -> ProjectSpec:
        """在外部阻塞解除后恢复项目。

        输入：
            project_id：项目标识；note：恢复原因或处理说明。
        输出：
            状态恢复为 active 的 ProjectSpec。
        异常：
            InvalidTransitionError：项目不是 blocked。
        """
        return self.store.resume_project(project_id, note)

    def claim_next_prompt(self, project_id: str) -> CycleRecord | None:
        """让 Codex 一次性领取待执行提示。

        输入：
            project_id：项目标识。
        输出：
            prompt_delivered 周期；无可领取提示时返回 None。
        """
        return self.store.claim_next_prompt(project_id)

    def list_cycles(self, project_id: str, limit: int = 50) -> list[CycleRecord]:
        """列出项目最近周期。

        输入：
            project_id：项目标识；limit：最大返回数量。
        输出：
            按序号倒序排列的 CycleRecord 列表。
        """
        return self.store.list_cycles(project_id, limit)

    def list_events(self, project_id: str, limit: int = 100) -> list[EventRecord]:
        """列出项目最近审计事件。

        输入：
            project_id：项目标识；limit：最大返回数量。
        输出：
            按事件编号倒序排列的 EventRecord 列表。
        """
        return self.store.list_events(project_id, limit)

    def status(self, project_id: str) -> ProjectStatus:
        """计算项目状态与下一责任动作。

        输入：
            project_id：项目标识。
        输出：
            ProjectStatus 状态视图。
        """
        return self.store.status(project_id)
