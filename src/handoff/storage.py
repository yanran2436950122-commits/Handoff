"""SQLite 持久化与状态机实现，提供事务、幂等、并发约束和审计事件。"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .errors import (
    ActiveCycleError,
    CycleNotFoundError,
    IdempotencyConflictError,
    InvalidTransitionError,
    ProjectInactiveError,
    ProjectMissionMismatchError,
    ProjectNotFoundError,
    ProjectRepositoryMismatchError,
    RepositoryAlreadyBoundError,
)
from .models import (
    CycleRecord,
    CycleResolution,
    CycleStatus,
    EventRecord,
    IterationReport,
    NextPrompt,
    ProjectSpec,
    ProjectState,
    ProjectStatus,
    ResolutionOutcome,
    WorkflowAction,
)


def _utc_iso() -> str:
    """生成当前 UTC 时间的 ISO 8601 字符串。

    输入：
        无。
    输出：
        带时区偏移的时间字符串。
    """
    return datetime.now(UTC).isoformat()


def _report_body_digest(report: IterationReport) -> str:
    """计算排除采集 provenance 后的报告正文摘要。

    输入：
        report：Controller 或 Hook 采集的 IterationReport。
    输出：
        用于双采集内容冲突检测的 SHA-256 十六进制摘要。
    """
    payload = report.model_dump(mode="json")
    for field in ("metadata", "git", "raw_assistant_message", "thread_id", "turn_id"):
        payload.pop(field, None)
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def _artifact_digest(value: object) -> str:
    """计算持久化 JSON 工件的完整规范 SHA-256 摘要。

    输入：
        value：模型导出的 JSON 兼容对象。
    输出：
        可由审计事件与当前工件交叉校验的十六进制摘要。
    """
    canonical = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def default_db_path() -> Path:
    """解析并确保默认 Handoff 数据库目录存在。

    输入：
        环境变量 HANDOFF_HOME；未设置时使用 ~/.handoff。
    输出：
        handoff.sqlite3 的绝对 Path。
    异常：
        OSError：目录无法创建。
    """
    root = Path(os.environ.get("HANDOFF_HOME", "~/.handoff")).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root / "handoff.sqlite3"


class SQLiteStore:
    """基于 SQLite 的项目状态机与审计存储。

    输入：
        可选数据库路径；未提供时使用 HANDOFF_HOME 下的默认数据库。
    输出：
        支持事务、迁移、项目、周期和事件操作的存储实例。
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        """初始化数据库路径、父目录和表结构。

        输入：
            db_path：字符串、Path 或 None。
        输出：
            无（构造可用的 SQLiteStore）。
        """
        self.db_path = Path(db_path or default_db_path()).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        """创建带约束与并发设置的 SQLite 连接。

        输入：
            无。
        输出：
            row_factory 为 sqlite3.Row 的连接。
        异常：
            sqlite3.Error：数据库无法打开或 PRAGMA 执行失败。
        """
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """提供 BEGIN IMMEDIATE 事务上下文。

        输入：
            无。
        输出：
            迭代产出一个 sqlite3.Connection；正常退出提交，异常时回滚。
        异常：
            上下文内部异常在回滚后原样抛出。
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        """创建表、索引并执行兼容旧数据库的轻量迁移。

        输入：
            无。
        输出：
            无；保证 projects、cycles、events 结构可用。
        """
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    spec_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cycles (
                    cycle_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    prompt_json TEXT,
                    resolution_json TEXT,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    prompt_delivered_at TEXT,
                    UNIQUE(project_id, sequence),
                    UNIQUE(project_id, idempotency_key)
                );

                CREATE INDEX IF NOT EXISTS idx_cycles_project_status
                    ON cycles(project_id, status, sequence);

                CREATE TABLE IF NOT EXISTS events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    cycle_id TEXT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    actor_id TEXT NOT NULL DEFAULT 'system',
                    actor_role TEXT NOT NULL DEFAULT 'runtime',
                    correlation_id TEXT,
                    causation_id TEXT,
                    previous_hash TEXT NOT NULL DEFAULT '',
                    event_hash TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_events_project_created
                    ON events(project_id, event_id DESC);

                CREATE TABLE IF NOT EXISTS plan_revisions (
                    plan_revision_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                    source_cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
                    revision INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(project_id, revision)
                );

                CREATE TABLE IF NOT EXISTS planner_commands (
                    command_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                    cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
                    decision_digest TEXT NOT NULL,
                    committed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS executions (
                    execution_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                    source_cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
                    attempt INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    prompt_digest TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    last_heartbeat_at TEXT NOT NULL,
                    thread_id TEXT,
                    turn_id TEXT,
                    controller_handle_id TEXT,
                    process_id INTEGER,
                    process_identity TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    failure_code TEXT,
                    failure_summary TEXT,
                    result_cycle_id TEXT REFERENCES cycles(cycle_id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source_cycle_id, attempt),
                    UNIQUE(result_cycle_id)
                );

                CREATE INDEX IF NOT EXISTS idx_executions_project_status
                    ON executions(project_id, status, updated_at DESC);

                CREATE TABLE IF NOT EXISTS outbox (
                    job_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                    cycle_id TEXT REFERENCES cycles(cycle_id),
                    topic TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    available_at TEXT NOT NULL,
                    last_error TEXT,
                    external_reference TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_outbox_dispatch
                    ON outbox(project_id, status, available_at, created_at);

                CREATE TABLE IF NOT EXISTS runtime_leases (
                    project_id TEXT PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    heartbeat_at TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                """
            )
            self._ensure_column(connection, "cycles", "resolution_json", "TEXT")
            for column, definition in (
                ("actor_id", "TEXT NOT NULL DEFAULT 'system'"),
                ("actor_role", "TEXT NOT NULL DEFAULT 'runtime'"),
                ("correlation_id", "TEXT"),
                ("causation_id", "TEXT"),
                ("previous_hash", "TEXT NOT NULL DEFAULT ''"),
                ("event_hash", "TEXT NOT NULL DEFAULT ''"),
            ):
                self._ensure_column(connection, "events", column, definition)
            self._ensure_column(connection, "executions", "process_identity", "TEXT")
            self._ensure_column(connection, "executions", "controller_handle_id", "TEXT")
            trigger_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = 'events_no_update'"
            ).fetchone()
            if trigger_exists is None:
                self._backfill_event_hashes(connection)
            connection.executescript(
                """
                CREATE TRIGGER IF NOT EXISTS events_no_update
                BEFORE UPDATE ON events
                BEGIN SELECT RAISE(ABORT, 'audit events are immutable'); END;

                CREATE TRIGGER IF NOT EXISTS events_no_delete
                BEFORE DELETE ON events
                BEGIN SELECT RAISE(ABORT, 'audit events are immutable'); END;

                CREATE TRIGGER IF NOT EXISTS cycle_report_no_update
                BEFORE UPDATE OF report_json ON cycles
                WHEN NEW.report_json != OLD.report_json
                BEGIN SELECT RAISE(ABORT, 'cycle reports are immutable'); END;

                CREATE TRIGGER IF NOT EXISTS cycle_prompt_no_rewrite
                BEFORE UPDATE OF prompt_json ON cycles
                WHEN OLD.prompt_json IS NOT NULL AND NEW.prompt_json IS NOT OLD.prompt_json
                BEGIN SELECT RAISE(ABORT, 'cycle prompts are immutable once published'); END;

                CREATE TRIGGER IF NOT EXISTS plan_revision_no_update
                BEFORE UPDATE ON plan_revisions
                BEGIN SELECT RAISE(ABORT, 'plan revisions are immutable'); END;

                CREATE TRIGGER IF NOT EXISTS plan_revision_no_delete
                BEFORE DELETE ON plan_revisions
                BEGIN SELECT RAISE(ABORT, 'plan revisions are immutable'); END;
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO schema_migrations(version, name, applied_at)
                VALUES (3, 'autonomous_control_plane', ?)
                """,
                (_utc_iso(),),
            )

    @staticmethod
    def _ensure_column(
        connection: sqlite3.Connection, table: str, column: str, definition: str
    ) -> None:
        """在旧表缺少指定列时执行 ALTER TABLE。

        输入：
            connection、table、column 与 SQL definition。
        输出：
            无；列已存在时不修改。
        """
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    @staticmethod
    def _backfill_event_hashes(connection: sqlite3.Connection) -> None:
        """首次升级时为历史审计事件建立连续哈希链。

        输入：
            connection：尚未安装不可变触发器的迁移连接。
        输出：
            无；按项目和 event_id 顺序填充 previous_hash/event_hash。
        """
        project_ids = connection.execute(
            "SELECT DISTINCT project_id FROM events ORDER BY project_id"
        ).fetchall()
        for project_row in project_ids:
            previous_hash = ""
            rows = connection.execute(
                "SELECT * FROM events WHERE project_id = ? ORDER BY event_id ASC",
                (project_row["project_id"],),
            ).fetchall()
            for row in rows:
                payload_json = json.dumps(
                    json.loads(row["payload_json"]),
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                material = "|".join(
                    (
                        previous_hash,
                        row["project_id"],
                        row["cycle_id"] or "",
                        row["event_type"],
                        payload_json,
                        row["created_at"],
                        row["actor_id"],
                        row["actor_role"],
                        row["correlation_id"] or "",
                        row["causation_id"] or "",
                    )
                )
                event_hash = sha256(material.encode("utf-8")).hexdigest()
                connection.execute(
                    "UPDATE events SET previous_hash = ?, event_hash = ? WHERE event_id = ?",
                    (previous_hash, event_hash, row["event_id"]),
                )
                previous_hash = event_hash

    def upsert_project(self, spec: ProjectSpec) -> ProjectSpec:
        """插入或更新项目，同时保持仓库绑定与生命周期字段不可被重置。

        输入：
            spec：新的项目章程。
        输出：
            最终持久化的 ProjectSpec。
        异常：
            RepositoryAlreadyBoundError 或 ProjectRepositoryMismatchError。
        """
        now = datetime.fromisoformat(_utc_iso())
        with self.transaction() as connection:
            existing_row = connection.execute(
                "SELECT spec_json FROM projects WHERE project_id = ?", (spec.project_id,)
            ).fetchone()
            for row in connection.execute(
                "SELECT project_id, spec_json FROM projects WHERE project_id != ?",
                (spec.project_id,),
            ):
                other = ProjectSpec.model_validate_json(row["spec_json"])
                if other.repo_path == spec.repo_path:
                    raise RepositoryAlreadyBoundError(
                        f"Repository {spec.repo_path} is already bound to project "
                        f"{other.project_id}"
                    )
            if existing_row:
                existing = ProjectSpec.model_validate_json(existing_row["spec_json"])
                if existing.repo_path != spec.repo_path:
                    raise ProjectRepositoryMismatchError(
                        f"Project {spec.project_id} is already bound to {existing.repo_path}; "
                        f"refusing to move it to {spec.repo_path}"
                    )
                if existing.goal != spec.goal:
                    raise ProjectMissionMismatchError(
                        f"Project {spec.project_id} goal is immutable; refusing mission drift"
                    )
                payload = spec.model_copy(
                    update={
                        "repo_path": existing.repo_path,
                        "current_phase": existing.current_phase,
                        "state": existing.state,
                        "terminal_summary": existing.terminal_summary,
                        "closed_at": existing.closed_at,
                        "development_path": existing.development_path,
                        "created_at": existing.created_at,
                        "updated_at": now,
                    }
                )
            else:
                payload = spec.model_copy(update={"updated_at": now})

            connection.execute(
                """
                INSERT INTO projects(project_id, spec_json, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    spec_json = excluded.spec_json,
                    updated_at = excluded.updated_at
                """,
                (
                    payload.project_id,
                    payload.model_dump_json(),
                    payload.created_at.isoformat(),
                    payload.updated_at.isoformat(),
                ),
            )
            self._event(
                connection, payload.project_id, None, "project_upserted", payload.model_dump()
            )
        return payload

    def get_project(self, project_id: str) -> ProjectSpec:
        """按 ID 从数据库读取项目。

        输入：
            project_id。
        输出：
            ProjectSpec。
        异常：
            ProjectNotFoundError：项目不存在。
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT spec_json FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
        if row is None:
            raise ProjectNotFoundError(f"Unknown project: {project_id}")
        return ProjectSpec.model_validate_json(row["spec_json"])

    def find_project_by_repo(self, repo_path: str | Path) -> ProjectSpec | None:
        """按规范化绝对仓库路径查找项目。

        输入：
            repo_path。
        输出：
            匹配 ProjectSpec；不存在时返回 None。
        """
        normalized = str(Path(repo_path).expanduser().resolve())
        with self._connect() as connection:
            rows = connection.execute("SELECT spec_json FROM projects").fetchall()
        for row in rows:
            project = ProjectSpec.model_validate_json(row["spec_json"])
            if project.repo_path == normalized:
                return project
        return None

    def create_cycle(
        self,
        *,
        cycle_id: str,
        project_id: str,
        report: IterationReport,
        idempotency_key: str | None,
    ) -> CycleRecord:
        """事务性创建报告周期，并执行幂等和单活动周期约束。

        输入：
            cycle_id、project_id、report 与可选 idempotency_key。
        输出：
            新建或幂等命中的 CycleRecord。
        异常：
            IdempotencyConflictError、ActiveCycleError、ProjectInactiveError，
        或 ProjectNotFoundError。
        """
        now = _utc_iso()
        with self.transaction() as connection:
            if report.execution_id:
                completed_execution = connection.execute(
                    "SELECT result_cycle_id FROM executions WHERE execution_id = ?",
                    (report.execution_id,),
                ).fetchone()
                if completed_execution and completed_execution["result_cycle_id"]:
                    existing = connection.execute(
                        "SELECT * FROM cycles WHERE cycle_id = ?",
                        (completed_execution["result_cycle_id"],),
                    ).fetchone()
                    existing_report = IterationReport.model_validate_json(
                        existing["report_json"]
                    )
                    existing_digest = _report_body_digest(existing_report)
                    duplicate_digest = _report_body_digest(report)
                    if existing_digest != duplicate_digest:
                        raise IdempotencyConflictError(
                            f"Execution {report.execution_id} already has a different report body"
                        )
                    self._event(
                        connection,
                        project_id,
                        existing["cycle_id"],
                        "duplicate_report_observed",
                        {
                            "execution_id": report.execution_id,
                            "report_body_digest": duplicate_digest,
                        },
                        actor_id=report.agent_kind,
                        actor_role="executor",
                        correlation_id=report.execution_id,
                    )
                    return self._row_to_cycle(existing)
            if idempotency_key:
                duplicate = connection.execute(
                    "SELECT * FROM cycles WHERE project_id = ? AND idempotency_key = ?",
                    (project_id, idempotency_key),
                ).fetchone()
                if duplicate:
                    existing_report = IterationReport.model_validate_json(duplicate["report_json"])
                    if existing_report != report:
                        raise IdempotencyConflictError(
                            f"Idempotency key {idempotency_key!r} was already used "
                            "with a different report"
                        )
                    return self._row_to_cycle(duplicate)

            project = self._project_from_connection(connection, project_id)
            self._require_active(project)

            active = connection.execute(
                """
                SELECT cycle_id, sequence, status FROM cycles
                WHERE project_id = ? AND status IN (?, ?)
                ORDER BY sequence ASC LIMIT 1
                """,
                (
                    project_id,
                    CycleStatus.AWAITING_PLAN.value,
                    CycleStatus.PROMPT_READY.value,
                ),
            ).fetchone()
            if active:
                raise ActiveCycleError(
                    f"Project {project_id} already has cycle {active['sequence']} "
                    f"in state {active['status']}"
                )

            sequence = connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next FROM cycles WHERE project_id = ?",
                (project_id,),
            ).fetchone()["next"]
            connection.execute(
                """
                INSERT INTO cycles(
                    cycle_id, project_id, sequence, status, report_json, prompt_json,
                    resolution_json, idempotency_key, created_at, updated_at,
                    prompt_delivered_at
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, NULL)
                """,
                (
                    cycle_id,
                    project_id,
                    sequence,
                    CycleStatus.AWAITING_PLAN.value,
                    report.model_dump_json(),
                    idempotency_key,
                    now,
                    now,
                ),
            )
            self._event(
                connection,
                project_id,
                cycle_id,
                "report_submitted",
                {
                    "sequence": sequence,
                    "summary": report.summary,
                    "report_digest": _artifact_digest(report.model_dump(mode="json")),
                },
                actor_id=report.agent_kind,
                actor_role="executor",
                correlation_id=report.execution_id or idempotency_key,
                causation_id=report.responds_to_cycle_id,
            )
            self._enqueue_outbox(
                connection,
                project_id=project_id,
                cycle_id=cycle_id,
                topic="planner.plan",
                idempotency_key=f"planner.plan:{cycle_id}",
                payload={"cycle_id": cycle_id, "sequence": sequence},
            )
            if report.execution_id:
                execution = connection.execute(
                    "SELECT * FROM executions WHERE execution_id = ?",
                    (report.execution_id,),
                ).fetchone()
                if execution is None:
                    raise InvalidTransitionError(
                        f"Unknown execution referenced by report: {report.execution_id}"
                    )
                if execution["project_id"] != project_id:
                    raise InvalidTransitionError("Report execution belongs to another project")
                if report.responds_to_cycle_id != execution["source_cycle_id"]:
                    raise InvalidTransitionError("Report source cycle does not match execution")
                if report.prompt_digest != execution["prompt_digest"]:
                    raise InvalidTransitionError("Report prompt digest does not match execution")
                if execution["result_cycle_id"]:
                    existing = connection.execute(
                        "SELECT * FROM cycles WHERE cycle_id = ?",
                        (execution["result_cycle_id"],),
                    ).fetchone()
                    return self._row_to_cycle(existing)
                if execution["status"] not in {
                    "leased",
                    "running",
                    "awaiting_report",
                }:
                    raise InvalidTransitionError(
                        f"Execution {report.execution_id} cannot accept a report from "
                        f"state {execution['status']}"
                    )
                connection.execute(
                    """
                    UPDATE executions
                    SET status = 'reported', result_cycle_id = ?, finished_at = ?, updated_at = ?
                    WHERE execution_id = ?
                    """,
                    (cycle_id, now, now, report.execution_id),
                )
            row = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
        return self._row_to_cycle(row)

    def get_cycle(self, cycle_id: str) -> CycleRecord:
        """按周期 ID 读取完整周期。

        输入：
            cycle_id。
        输出：
            CycleRecord。
        异常：
            CycleNotFoundError：周期不存在。
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
        if row is None:
            raise CycleNotFoundError(f"Unknown cycle: {cycle_id}")
        return self._row_to_cycle(row)

    def list_cycles(self, project_id: str, limit: int = 50) -> list[CycleRecord]:
        """读取项目最近周期并限制返回数量。

        输入：
            project_id 与 limit。
        输出：
            按 sequence 倒序排列的 CycleRecord 列表。
        """
        self.get_project(project_id)
        limit = max(1, min(limit, 500))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM cycles WHERE project_id = ?
                ORDER BY sequence DESC LIMIT ?
                """,
                (project_id, limit),
            ).fetchall()
        return [self._row_to_cycle(row) for row in rows]

    def get_pending_cycle(self, project_id: str) -> CycleRecord | None:
        """读取项目最早的 awaiting_plan 周期。

        输入：
            project_id。
        输出：
            CycleRecord；无待规划周期时返回 None。
        """
        self.get_project(project_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM cycles
                WHERE project_id = ? AND status = ?
                ORDER BY sequence ASC LIMIT 1
                """,
                (project_id, CycleStatus.AWAITING_PLAN.value),
            ).fetchone()
        return self._row_to_cycle(row) if row else None

    def publish_prompt(self, cycle_id: str, prompt: NextPrompt) -> CycleRecord:
        """把 awaiting_plan 周期转换为 prompt_ready 并同步项目阶段。

        输入：
            cycle_id 与 NextPrompt。
        输出：
            更新后的 CycleRecord。
        异常：
            CycleNotFoundError、InvalidTransitionError 或 ProjectInactiveError。
        """
        now = _utc_iso()
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
            if row is None:
                raise CycleNotFoundError(f"Unknown cycle: {cycle_id}")
            project = self._project_from_connection(connection, row["project_id"])
            self._require_active(project)
            if row["status"] != CycleStatus.AWAITING_PLAN.value:
                raise InvalidTransitionError(
                    f"Cycle {cycle_id} is {row['status']}; expected awaiting_plan"
                )
            if prompt.phase not in project.development_path.phases:
                raise InvalidTransitionError(
                    f"Phase {prompt.phase} is not in the configured development path"
                )

            connection.execute(
                """
                UPDATE cycles SET status = ?, prompt_json = ?, updated_at = ?
                WHERE cycle_id = ?
                """,
                (CycleStatus.PROMPT_READY.value, prompt.model_dump_json(), now, cycle_id),
            )
            project = project.model_copy(
                update={
                    "current_phase": prompt.phase,
                    "updated_at": datetime.fromisoformat(now),
                }
            )
            self._write_project(connection, project)
            self._event(
                connection,
                row["project_id"],
                cycle_id,
                "prompt_published",
                {"objective": prompt.objective, "phase": prompt.phase.value},
            )
            self._enqueue_outbox(
                connection,
                project_id=row["project_id"],
                cycle_id=cycle_id,
                topic="executor.execute",
                idempotency_key=f"executor.execute:{cycle_id}",
                payload={"cycle_id": cycle_id, "objective": prompt.objective},
            )
            updated = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
        return self._row_to_cycle(updated)

    def resolve_cycle(self, cycle_id: str, resolution: CycleResolution) -> CycleRecord:
        """把 awaiting_plan 周期终止为完成或阻塞，并更新项目终态。

        输入：
            cycle_id 与 CycleResolution。
        输出：
            更新后的 CycleRecord。
        异常：
            CycleNotFoundError、InvalidTransitionError 或 ProjectInactiveError。
        """
        now = _utc_iso()
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
            if row is None:
                raise CycleNotFoundError(f"Unknown cycle: {cycle_id}")
            project = self._project_from_connection(connection, row["project_id"])
            self._require_active(project)
            if row["status"] != CycleStatus.AWAITING_PLAN.value:
                raise InvalidTransitionError(
                    f"Cycle {cycle_id} is {row['status']}; expected awaiting_plan"
                )

            if resolution.outcome == ResolutionOutcome.COMPLETE:
                cycle_status = CycleStatus.CLOSED
                project_state = ProjectState.COMPLETED
                event_type = "project_completed"
            else:
                cycle_status = CycleStatus.BLOCKED
                project_state = ProjectState.BLOCKED
                event_type = "project_blocked"

            connection.execute(
                """
                UPDATE cycles
                SET status = ?, resolution_json = ?, updated_at = ?
                WHERE cycle_id = ?
                """,
                (cycle_status.value, resolution.model_dump_json(), now, cycle_id),
            )
            project = project.model_copy(
                update={
                    "state": project_state,
                    "terminal_summary": resolution.summary,
                    "closed_at": datetime.fromisoformat(now),
                    "updated_at": datetime.fromisoformat(now),
                }
            )
            self._write_project(connection, project)
            self._event(
                connection,
                row["project_id"],
                cycle_id,
                event_type,
                resolution.model_dump(),
            )
            connection.execute(
                """
                UPDATE outbox SET status = 'cancelled', updated_at = ?
                WHERE project_id = ? AND status IN ('pending', 'leased')
                """,
                (now, row["project_id"]),
            )
            updated = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (cycle_id,)
            ).fetchone()
        return self._row_to_cycle(updated)

    def resume_project(self, project_id: str, note: str) -> ProjectSpec:
        """把 blocked 项目恢复为 active 并写入审计事件。

        输入：
            project_id 与 note。
        输出：
            更新后的 ProjectSpec。
        异常：
            InvalidTransitionError：项目不是 blocked。
        """
        now = _utc_iso()
        with self.transaction() as connection:
            project = self._project_from_connection(connection, project_id)
            if project.state != ProjectState.BLOCKED:
                raise InvalidTransitionError(
                    f"Project {project_id} is {project.state}; only blocked projects can resume"
                )
            project = project.model_copy(
                update={
                    "state": ProjectState.ACTIVE,
                    "terminal_summary": "",
                    "closed_at": None,
                    "updated_at": datetime.fromisoformat(now),
                }
            )
            self._write_project(connection, project)
            connection.execute(
                "DELETE FROM runtime_leases WHERE project_id = ?", (project_id,)
            )
            self._event(connection, project_id, None, "project_resumed", {"note": note})
        return project

    def claim_next_prompt(self, project_id: str) -> CycleRecord | None:
        """原子领取最早的 prompt_ready 周期。

        输入：
            project_id。
        输出：
            状态改为 prompt_delivered 的 CycleRecord；无提示时返回 None。
        """
        now = _utc_iso()
        with self.transaction() as connection:
            project = self._project_from_connection(connection, project_id)
            self._require_active(project)
            row = connection.execute(
                """
                SELECT * FROM cycles
                WHERE project_id = ? AND status = ?
                ORDER BY sequence ASC LIMIT 1
                """,
                (project_id, CycleStatus.PROMPT_READY.value),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE cycles
                SET status = ?, updated_at = ?, prompt_delivered_at = ?
                WHERE cycle_id = ?
                """,
                (CycleStatus.PROMPT_DELIVERED.value, now, now, row["cycle_id"]),
            )
            self._event(
                connection,
                project_id,
                row["cycle_id"],
                "prompt_delivered",
                {"sequence": row["sequence"]},
            )
            updated = connection.execute(
                "SELECT * FROM cycles WHERE cycle_id = ?", (row["cycle_id"],)
            ).fetchone()
        return self._row_to_cycle(updated)

    def list_events(
        self,
        project_id: str,
        limit: int = 100,
        *,
        after_event_id: int | None = None,
        ascending: bool = False,
    ) -> list[EventRecord]:
        """读取项目最近不可变审计事件。

        输入：
            project_id、limit、可选游标 after_event_id 与排序方向。
        输出：
            按 event_id 倒序排列的 EventRecord 列表。
        """
        self.get_project(project_id)
        limit = max(1, min(limit, 1000))
        order = "ASC" if ascending or after_event_id is not None else "DESC"
        with self._connect() as connection:
            if after_event_id is None:
                rows = connection.execute(
                    f"SELECT * FROM events WHERE project_id = ? "
                    f"ORDER BY event_id {order} LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    f"SELECT * FROM events WHERE project_id = ? AND event_id > ? "
                    f"ORDER BY event_id {order} LIMIT ?",
                    (project_id, after_event_id, limit),
                ).fetchall()
        return [
            EventRecord(
                event_id=row["event_id"],
                project_id=row["project_id"],
                cycle_id=row["cycle_id"],
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"]),
                created_at=datetime.fromisoformat(row["created_at"]),
                actor_id=row["actor_id"],
                actor_role=row["actor_role"],
                correlation_id=row["correlation_id"],
                causation_id=row["causation_id"],
                previous_hash=row["previous_hash"],
                event_hash=row["event_hash"],
            )
            for row in rows
        ]

    def status(self, project_id: str) -> ProjectStatus:
        """汇总项目、周期计数、最近周期和下一动作。

        输入：
            project_id。
        输出：
            ProjectStatus。
        """
        counts = {status: 0 for status in CycleStatus}
        with self._connect() as connection:
            project = self._project_from_connection(connection, project_id)
            rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM cycles WHERE project_id = ? GROUP BY status",
                (project_id,),
            ).fetchall()
            latest = connection.execute(
                "SELECT * FROM cycles WHERE project_id = ? ORDER BY sequence DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        for row in rows:
            counts[CycleStatus(row["status"])] = row["count"]

        action = self._action_required(project, counts, latest)
        return ProjectStatus(
            project=project,
            cycle_counts=counts,
            action_required=action,
            latest_cycle=self._row_to_cycle(latest) if latest else None,
        )

    @staticmethod
    def _action_required(
        project: ProjectSpec,
        counts: dict[CycleStatus, int],
        latest: sqlite3.Row | None,
    ) -> WorkflowAction:
        """根据项目终态、周期计数和最近周期推导下一动作。

        输入：
            project、各 CycleStatus 计数与可选 latest 行。
        输出：
            WorkflowAction。
        """
        if project.state == ProjectState.COMPLETED:
            return WorkflowAction.PROJECT_COMPLETE
        if project.state == ProjectState.BLOCKED:
            return WorkflowAction.PROJECT_BLOCKED
        if counts[CycleStatus.AWAITING_PLAN]:
            return WorkflowAction.PLAN_REPORT
        if counts[CycleStatus.PROMPT_READY]:
            return WorkflowAction.CLAIM_PROMPT
        if latest and latest["status"] == CycleStatus.PROMPT_DELIVERED.value:
            return WorkflowAction.EXECUTE_PROMPT
        return WorkflowAction.BOOTSTRAP_REPORT

    @staticmethod
    def _require_active(project: ProjectSpec) -> None:
        """断言项目处于 active 状态。

        输入：
            project：待检查 ProjectSpec。
        输出：
            无。
        异常：
            ProjectInactiveError：项目为 blocked 或 completed。
        """
        if project.state != ProjectState.ACTIVE:
            raise ProjectInactiveError(
                f"Project {project.project_id} is {project.state}; "
                "no new cycle transition is allowed"
            )

    @staticmethod
    def _project_from_connection(connection: sqlite3.Connection, project_id: str) -> ProjectSpec:
        """使用已有数据库连接读取项目。

        输入：
            connection 与 project_id。
        输出：
            ProjectSpec。
        异常：
            ProjectNotFoundError。
        """
        row = connection.execute(
            "SELECT spec_json FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        if row is None:
            raise ProjectNotFoundError(f"Unknown project: {project_id}")
        return ProjectSpec.model_validate_json(row["spec_json"])

    @staticmethod
    def _write_project(connection: sqlite3.Connection, project: ProjectSpec) -> None:
        """使用已有事务更新项目 JSON 与时间。

        输入：
            connection 与 project。
        输出：
            无。
        """
        connection.execute(
            "UPDATE projects SET spec_json = ?, updated_at = ? WHERE project_id = ?",
            (project.model_dump_json(), project.updated_at.isoformat(), project.project_id),
        )

    @staticmethod
    def _event(
        connection: sqlite3.Connection,
        project_id: str,
        cycle_id: str | None,
        event_type: str,
        payload: dict,
        *,
        actor_id: str = "system",
        actor_role: str = "runtime",
        correlation_id: str | None = None,
        causation_id: str | None = None,
    ) -> None:
        """在当前事务中追加一条不可变审计事件。

        输入：
            connection、项目/周期、事件、载荷、主体、角色及关联/因果标识。
        输出：
            无。
        """
        created_at = _utc_iso()
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        previous = connection.execute(
            "SELECT event_hash FROM events WHERE project_id = ? ORDER BY event_id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else ""
        material = "|".join(
            (
                previous_hash,
                project_id,
                cycle_id or "",
                event_type,
                payload_json,
                created_at,
                actor_id,
                actor_role,
                correlation_id or "",
                causation_id or "",
            )
        )
        event_hash = sha256(material.encode("utf-8")).hexdigest()
        connection.execute(
            """
            INSERT INTO events(
                project_id, cycle_id, event_type, payload_json, created_at,
                actor_id, actor_role, correlation_id, causation_id,
                previous_hash, event_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                cycle_id,
                event_type,
                payload_json,
                created_at,
                actor_id,
                actor_role,
                correlation_id,
                causation_id,
                previous_hash,
                event_hash,
            ),
        )

    @staticmethod
    def _enqueue_outbox(
        connection: sqlite3.Connection,
        *,
        project_id: str,
        cycle_id: str | None,
        topic: str,
        idempotency_key: str,
        payload: dict,
    ) -> None:
        """在当前状态事务内幂等追加一项外部副作用任务。

        输入：
            数据库连接、项目/周期、主题、幂等键与最小载荷。
        输出：
            无；相同幂等键已存在时保持原任务不变。
        """
        now = _utc_iso()
        connection.execute(
            """
            INSERT OR IGNORE INTO outbox(
                job_id, project_id, cycle_id, topic, payload_json, idempotency_key,
                status, attempt, available_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
            """,
            (
                str(uuid4()),
                project_id,
                cycle_id,
                topic,
                json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str),
                idempotency_key,
                now,
                now,
                now,
            ),
        )

    @staticmethod
    def _row_to_cycle(row: sqlite3.Row) -> CycleRecord:
        """把 SQLite 行反序列化为完整周期模型。

        输入：
            row：包含 cycles 表全部列的 sqlite3.Row。
        输出：
            CycleRecord。
        """
        return CycleRecord(
            cycle_id=row["cycle_id"],
            project_id=row["project_id"],
            sequence=row["sequence"],
            status=CycleStatus(row["status"]),
            report=IterationReport.model_validate_json(row["report_json"]),
            next_prompt=(
                NextPrompt.model_validate_json(row["prompt_json"]) if row["prompt_json"] else None
            ),
            resolution=(
                CycleResolution.model_validate_json(row["resolution_json"])
                if row["resolution_json"]
                else None
            ),
            idempotency_key=row["idempotency_key"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            prompt_delivered_at=(
                datetime.fromisoformat(row["prompt_delivered_at"])
                if row["prompt_delivered_at"]
                else None
            ),
        )
