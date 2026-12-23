"""Bindings-projection worker — SQS consumer of ``PipelinePromptBindingsChanged``.

Replaces the ``BINDING#`` rows of the pipeline named by each event (see ``logic``).
Slugs are resolved through the service so a prompt created after the pipeline still
projects. Returns SQS partial-batch failures so a failed message retries.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.errors import PromptNotFoundError
from domain.models import Binding, get_current_timestamp
from domain.services import PromptService
from infra.repositories import PromptRepository
from logic import bindings_from_event, parse_sqs_body

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_TABLE_NAME = os.environ.get("PROMPTS_TABLE_NAME", "")


def project(
    repository: PromptRepository,
    pipeline_id: str,
    pipeline_name: str,
    bindings: list[dict[str, Any]],
) -> int:
    """Replace the pipeline's rows on every prompt it binds; returns rows written."""
    service = PromptService(repository)
    wanted: dict[tuple[str, str], Binding] = {}
    for b in bindings:
        try:
            prompt_id = service.resolve_prompt_id(b["prompt_ref"])
        except PromptNotFoundError:
            logger.warning("Binding names an unknown prompt", extra={"ref": b["prompt_ref"]})
            continue
        wanted[(prompt_id, b["node_id"])] = Binding(
            prompt_id=prompt_id,
            pipeline_id=pipeline_id,
            node_id=b["node_id"],
            pipeline_name=pipeline_name,
            prompt_ref=b["prompt_ref"],
            range=b.get("range"),
            label=b.get("label"),
            version=b.get("version"),
            updated_at=get_current_timestamp(),
        )
    # Remove rows this pipeline no longer has on the prompts it used to bind.
    touched_prompts = {pid for pid, _ in wanted}
    for prompt_id in touched_prompts:
        for existing in repository.list_bindings(prompt_id):
            if existing.pipeline_id == pipeline_id and (prompt_id, existing.node_id) not in wanted:
                repository.delete_binding(prompt_id, pipeline_id, existing.node_id)
    for binding in wanted.values():
        repository.put_binding(binding)
    return len(wanted)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            envelope = parse_sqs_body(record.get("body", ""))
            parsed = bindings_from_event(envelope) if envelope else None
            if parsed is None:
                continue
            tenant_id, pipeline_id, pipeline_name, bindings = parsed
            project(PromptRepository(_TABLE_NAME, tenant_id), pipeline_id, pipeline_name, bindings)
        except Exception:
            logger.exception("Failed to project prompt bindings", extra={"messageId": message_id})
            if message_id:
                failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
