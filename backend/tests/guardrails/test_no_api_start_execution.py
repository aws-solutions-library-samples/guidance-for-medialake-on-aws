"""Guardrail — no API handler starts a Step Functions execution.

Start-path convergence: every execution start flows
through the trigger worker. API routes validate and ENQUEUE; only the trigger
worker (and the Deploy Lambda's ephemeral test action, which is a worker, not
an API handler) may call ``StartExecution``.

This test sweeps every Python file under the pipelines API package and fails
when any contains a ``start_execution(`` call or requests the
``states:StartExecution`` IAM action. Scope is the pipelines service: the
governs pipeline execution starts (the config service's satellite routes
launch *provisioning* state machines — a different lifecycle, not an
execution start).
"""

from __future__ import annotations

from pathlib import Path

BACKEND_SRC = Path(__file__).resolve().parents[2] / "src"
PIPELINES_API = BACKEND_SRC / "pipelines" / "api"

#: Only the trigger worker (and non-API workers like deploy/test) may start
#: executions. The pipelines API package must never. Tokens match actual
#: calls / IAM actions, not prose (docstrings legitimately explain the rule).
FORBIDDEN_TOKENS = (
    "start_execution(",
    "start_sync_execution(",
    "states:StartExecution",
)


def _api_python_files() -> list[Path]:
    """Every non-test Python file inside the pipelines ``api/`` package."""
    files: list[Path] = []
    for path in PIPELINES_API.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        if path.name.startswith("test_"):
            # In-tree route tests may mock/assert on start_execution.
            continue
        files.append(path)
    return files


def test_no_api_handler_contains_start_execution():
    """No API handler contains an ``sfn:StartExecution`` call."""
    offenders: list[str] = []
    for path in _api_python_files():
        source = path.read_text(encoding="utf-8", errors="ignore")
        for token in FORBIDDEN_TOKENS:
            if token in source:
                offenders.append(f"{path.relative_to(BACKEND_SRC)} contains '{token}'")
                break
    assert not offenders, (
        "Start-path convergence violated — API handlers must enqueue "
        "through the trigger worker, never StartExecution directly:\n  " + "\n  ".join(offenders)
    )


def test_api_files_swept_is_nonempty():
    """The sweep actually covers the pipelines API package (guardrail sanity)."""
    files = _api_python_files()
    assert any("pipelines" in str(f) for f in files)
