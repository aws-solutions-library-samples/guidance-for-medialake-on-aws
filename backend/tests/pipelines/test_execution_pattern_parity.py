"""Parity: nodes and pipelines ExecutionPattern enums must stay in sync.

Both modules carry an `ExecutionPattern` StrEnum and each claims to be "kept in
sync" with the other. They had drifted (nodes had EVENTBRIDGE; pipelines did
not), so a seeded eventbridge node coerced to None on the pipelines side and
silently fell through to a plain Lambda Task. This test fails the moment they
diverge again.
"""

from __future__ import annotations

import importlib

from domain.models import ExecutionPattern as PipelinesExecutionPattern


def test_execution_pattern_enums_match():
    # The backend root conftest puts `src` on sys.path, so the fully-qualified
    # nodes package imports cleanly (its own relative imports resolve).
    nodes_models = importlib.import_module("nodes.domain.models")
    nodes_values = {e.value for e in nodes_models.ExecutionPattern}
    pipelines_values = {e.value for e in PipelinesExecutionPattern}
    assert nodes_values == pipelines_values, (
        f"ExecutionPattern drift: nodes={sorted(nodes_values)} pipelines={sorted(pipelines_values)}"
    )
