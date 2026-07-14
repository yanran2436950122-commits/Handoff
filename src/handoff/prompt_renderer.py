"""把项目事实、计划版本和单轮 Prompt 渲染为自包含编码 Agent 输入。"""

from __future__ import annotations

import json

from .automation_models import ExecutionRecord, PlanRevision
from .models import CycleRecord, ProjectSpec


class PromptRenderer:
    """只做确定性提示渲染，不规划需求或解释状态机。

    输入：
        ProjectSpec、计划版本、来源周期和 ExecutionRecord。
    输出：
        可发送给任意 CodingAgentController 的自包含文本。
    """

    def render(
        self,
        project: ProjectSpec,
        plan: PlanRevision,
        cycle: CycleRecord,
        execution: ExecutionRecord,
    ) -> str:
        """渲染一轮受使命、验收与因果字段约束的工程提示。

        输入：
            project、当前 plan、含 NextPrompt 的 cycle 与 execution。
        输出：
            UTF-8 Markdown 文本。
        异常：
            ValueError：周期没有可执行 Prompt。
        """
        if cycle.next_prompt is None:
            raise ValueError(f"Cycle {cycle.cycle_id} has no executable prompt")
        prompt = cycle.next_prompt
        report_template = {
            "summary": "what changed and why",
            "completed": ["bounded completed item"],
            "files_changed": ["relative/path.py"],
            "tests": [
                {"command": "test command", "outcome": "passed", "details": "evidence"}
            ],
            "decisions": ["implementation decision"],
            "blockers": [],
            "risks": [],
            "questions": [],
            "recommended_next_step": "planner-facing recommendation",
            "phase": prompt.phase.value,
            "metadata": {"source": "autonomous_controller"},
            "responds_to_cycle_id": cycle.cycle_id,
            "execution_id": execution.execution_id,
            "prompt_digest": execution.prompt_digest,
            "agent_kind": execution.provider,
        }
        return "\n".join(
            (
                "$handoff-autonomous-loop",
                "",
                "You are executing one bounded Handoff engineering cycle without human input.",
                f"Project mission (must not drift): {project.goal}",
                f"Current plan revision: {plan.revision} ({plan.plan_revision_id})",
                f"Plan mission alignment: {plan.mission_alignment}",
                f"Immutable mission digest: {plan.mission_digest}",
                f"Plan summary: {plan.summary}",
                f"Execution ID: {execution.execution_id}",
                f"Source cycle ID: {cycle.cycle_id}",
                f"Prompt digest: {execution.prompt_digest}",
                "",
                f"Objective: {prompt.objective}",
                prompt.prompt,
                "",
                "Acceptance criteria:",
                *[f"- {item}" for item in prompt.acceptance_criteria],
                "Required checks:",
                *[f"- {item}" for item in prompt.required_checks],
                "Constraints:",
                *[f"- {item}" for item in [*project.constraints, *prompt.constraints]],
                "",
                "Do not add features outside this objective. New feature ideas belong only in "
                "risks or "
                "recommended_next_step for the Planner's multi-role review.",
                "Keep code concise and reusable. Every added or changed method must document its "
                "purpose, "
                "inputs, outputs, and relevant exceptions.",
                "Do not perform dangerous operations, publish externally, weaken permissions, or "
                "bypass "
                "the sandbox. Report a blocker instead.",
                "At the end, output exactly one explicit report block matching this shape:",
                "<!-- HANDOFF_REPORT_START -->",
                "```json",
                json.dumps(report_template, ensure_ascii=False, indent=2),
                "```",
                "<!-- HANDOFF_REPORT_END -->",
            )
        )
