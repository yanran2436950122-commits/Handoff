"""项目级方法文档约束测试。"""

from __future__ import annotations

import ast
from pathlib import Path


def test_all_source_methods_document_purpose_inputs_and_outputs() -> None:
    """验证源码函数均有作用说明及明确输入、输出段落。

    输入：
        无；扫描项目 src/handoff 下的 Python 文件。
    输出：
        无；缺失文档时断言列出文件、行号和函数名。
    """
    source_root = Path(__file__).resolve().parents[1] / "src" / "handoff"
    missing: list[str] = []
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            docstring = ast.get_docstring(node) or ""
            if "输入" not in docstring or "输出" not in docstring:
                relative = path.relative_to(source_root.parent)
                missing.append(f"{relative}:{node.lineno}:{node.name}")
    assert not missing, "Methods missing 输入/输出 documentation:\n" + "\n".join(missing)
