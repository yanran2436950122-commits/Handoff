"""Codex 最终消息解析器，严格提取 HANDOFF_REPORT 并提供诊断回退解析。"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from pydantic import ValidationError

from .errors import InvalidReportError
from .models import IterationReport

_START = "<!-- HANDOFF_REPORT_START -->"
_END = "<!-- HANDOFF_REPORT_END -->"
_FENCED = re.compile(r"```(?:json|yaml|yml)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def has_handoff_report(message: str | None) -> bool:
    """判断消息中是否出现任一 HANDOFF_REPORT 标记。

    输入：
        message：Codex 最终消息或 None。
    输出：
        出现开始或结束标记时为 True，否则为 False。
    """
    text = message or ""
    return _START in text or _END in text


def extract_handoff_report(message: str | None) -> IterationReport | None:
    """严格提取显式 HANDOFF_REPORT 区块。

    输入：
        message：可能包含标记区块的文本。
    输出：
        经校验的 IterationReport；完全无标记时返回 None。
    异常：
        InvalidReportError：标记不完整、载荷不是对象或字段校验失败。
    """
    text = (message or "").strip()
    if not has_handoff_report(text):
        return None
    if _START not in text or _END not in text:
        raise InvalidReportError("The HANDOFF_REPORT block is missing a start or end marker.")

    candidate = text.split(_START, 1)[1].split(_END, 1)[0].strip()
    fence = _FENCED.search(candidate)
    if fence:
        candidate = fence.group(1).strip()

    parsed = _parse_object(candidate)
    if not isinstance(parsed, dict):
        raise InvalidReportError("The HANDOFF_REPORT block must contain one JSON or YAML object.")
    try:
        return IterationReport.model_validate(parsed)
    except ValidationError as exc:
        raise InvalidReportError(f"Invalid HANDOFF_REPORT payload: {exc}") from exc


def parse_handoff_report(message: str | None) -> IterationReport:
    """以宽松策略解析手工导入或诊断消息。

    输入：
        message：结构化或普通文本消息。
    输出：
        始终返回 IterationReport；无法结构化解析时把文本截断后写入摘要。
    """
    text = (message or "").strip()
    if not text:
        return IterationReport(summary="Codex stopped without a final assistant message.")

    explicit = extract_handoff_report(text)
    if explicit is not None:
        return explicit

    parsed = _parse_object(_strip_fence(text))
    if isinstance(parsed, dict):
        try:
            return IterationReport.model_validate(parsed)
        except ValidationError:
            pass

    return IterationReport(
        summary=_truncate(text, 4000),
        raw_assistant_message=text,
        metadata={"parser": "fallback"},
    )


def _strip_fence(text: str) -> str:
    """去除首个 Markdown JSON/YAML 代码围栏。

    输入：
        text：原始文本。
    输出：
        围栏内部文本；无围栏时返回原文。
    """
    fence = _FENCED.search(text)
    return fence.group(1).strip() if fence else text


def _parse_object(text: str) -> Any:
    """依次尝试使用 JSON 与 YAML 解析文本。

    输入：
        text：待解析字符串。
    输出：
        首个成功解析的 Python 对象；全部失败时返回 None。
    """
    for loader in (json.loads, yaml.safe_load):
        try:
            return loader(text)
        except Exception:
            continue
    return None


def _truncate(value: str, limit: int) -> str:
    """将字符串限制在指定字符数内。

    输入：
        value：原始字符串；limit：最大字符数。
    输出：
        未超限时返回原文；超限时返回带省略号的截断文本。
    """
    return value if len(value) <= limit else value[: limit - 1] + "…"
