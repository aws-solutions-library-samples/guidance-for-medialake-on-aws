"""Sub-pipeline composition validation wiring for save/validate routes.

Bridges the pure-domain :func:`domain.validation.validate_composition_cycles`
to the pipelines table: child references are resolved from STORED definitions
via :class:`infra.repositories.PipelineRepository`, fail-closed when a child
cannot be loaded.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from domain.validation import (
    ValidationResult,
    extract_sub_pipeline_targets,
    validate_composition_cycles,
)
from infra.repositories import PipelineRepository

logger = Logger(child=True)


class ChildPipelineUnresolvableError(Exception):
    """A referenced child pipeline definition could not be resolved."""


def validate_composition(
    tenant_id: str,
    pipeline_id: str,
    nodes,
    repository: PipelineRepository | None = None,
) -> ValidationResult:
    """Run composition-cycle validation against stored definitions.

    Args:
        tenant_id: The tenant scoping the child lookups.
        pipeline_id: The pipeline being saved/validated (may be "" for a
            not-yet-created pipeline — self-cycles then cannot exist, but
            transitive checks against the target's subtree still run).
        nodes: The domain ``NodeConfig`` list being validated.
        repository: Injectable repository (tests).

    Returns:
        A :class:`ValidationResult` with PIPE_016 errors on cycles or
        unresolvable children.
    """
    # Cheap short-circuit: no invoke-pipeline nodes → nothing to walk.
    if not extract_sub_pipeline_targets(nodes):
        return ValidationResult()

    repo = repository or PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])

    def _get_pipeline_targets(pid: str) -> list[str]:
        pipeline = repo.get(tenant_id, pid)
        if pipeline is None:
            raise ChildPipelineUnresolvableError(pid)
        config = getattr(pipeline, "configuration", None)
        child_nodes = getattr(config, "nodes", None) or []
        return extract_sub_pipeline_targets(child_nodes)

    return validate_composition_cycles(pipeline_id, nodes, _get_pipeline_targets)
