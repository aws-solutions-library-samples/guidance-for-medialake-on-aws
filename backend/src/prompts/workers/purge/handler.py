"""Purge worker — removes archived prompts past their restore window.

Archive writes ``scheduled_purge_at`` (90 days). Until now nothing acted on it, so
an archived prompt kept its ``PROMPTNAME#`` and ``PROMPTSLUG#`` markers forever
and its name could never be reused. Scheduled daily; for every tenant partition the
table holds it deletes the metadata, draft, versions, bindings and markers of each
prompt whose window has passed, and writes the tombstone the name-history relay
announces as ``ResourceDeleted``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.repositories import PromptRepository

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_TABLE_NAME = os.environ.get("PROMPTS_TABLE_NAME", "")


def due(meta: Any, now: datetime) -> bool:
    if not meta.archived or not meta.scheduled_purge_at:
        return False
    try:
        return datetime.fromisoformat(meta.scheduled_purge_at.replace("Z", "+00:00")) <= now
    except ValueError:
        return False


def purge_tenant(repository: PromptRepository, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    prompts, _ = repository.list_prompts(filters={"include_archived": True}, page_size=1001)
    purged = 0
    for meta in prompts:
        if due(meta, now):
            repository.purge_prompt(meta)
            purged += 1
    return purged


@background_middleware(logger, tracer, metrics)
def handler(_event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    total = 0
    for tenant_id in PromptRepository.list_tenants(_TABLE_NAME):
        total += purge_tenant(PromptRepository(_TABLE_NAME, tenant_id))
    logger.info("Prompt purge finished", extra={"purged": total})
    return {"purged": total}
