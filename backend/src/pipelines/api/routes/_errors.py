"""Pipeline API errors shared by more than one route.

A duplicate pipeline name is the same fact whether it is hit on create, rename
or clone, so it carries the same code (``PIPE_003``) AND the same status (409).
It used to be a 409 on create and a 400 on rename/clone; a client branching on
status handled only create correctly.
"""

from __future__ import annotations

from shared_utilities.exceptions import ConflictError


class PipelineNameTakenError(ConflictError):
    """PIPE_003 — the pipeline name is already used in this tenant (409)."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Pipeline name '{name}' already exists")
        self.error_code = "PIPE_003"
