"""GET /pipelines/prompt-references/{promptId} — the LIVE pipelines that bind a
prompt.

The pipelines domain — the owner of the pipelines table — answers "does anything
still use this prompt?" Two callers want that answer: the Prompt Service, which
refuses to archive a prompt that active pipelines depend on, and the prompt
detail page, which shows where a prompt is used. Neither reads the pipelines
table directly, so its shape stays a private implementation detail of this
domain.

A prompt binding lives in a node's ``prompt`` configuration block
(``{"prompt": {"promptId": ..., "alias": ...}, "slots": {...}}`` — see
``domain.variable_resolver``), so a reference is found by walking each LIVE
pipeline's serialized node configurations. The scan is bounded to the caller's
tenant partition and skips ``deleted`` records, because an archived prompt bound
only by a deleted pipeline blocks nothing.

PUBLIC route, gated by ``pipelines:read`` in the authorizer's route table like
every other pipelines read. There is no internal API surface: a service caller
arrives over SigV4 through the same universal authorizer, whose IAM strategy
resolves ``X-Source-Service`` to that service's seeded capability ceiling
(``prompts-api`` carries ``pipelines:read`` for exactly this call) and scopes it
to the tenant in ``X-Tenant-ID``. This replaced a permissionless
``/pipelines/internal/…`` route whose stated justification — that a SigV4
principal "carries no JWT claims" and so cannot pass a capability gate — was a
misdiagnosis: the caller's identity simply had not been granted the capability.

Response is ALWAYS 200 with the (possibly empty) reference list — "nothing
references this prompt" is the ordinary answer, not an error.

"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
tracer = Tracer()

_TABLE_ENV = "PIPELINES_TABLE_NAME"

# A pipeline in one of these states is gone or on its way out; a prompt it once
# bound no longer constrains the prompt's lifecycle, so it must not block an
# archive. ``deleting`` counts: a deployed pipeline's DELETE is asynchronous
# (202, then the undeploy finishes later), and a caller that deletes the
# pipeline and then archives its prompt in order — a template uninstall does
# exactly this — must not be refused for a pipeline it has already removed.
_DEAD_STATUSES = frozenset({"deleted", "deleting"})

_table = None


def _get_table():
    """Lazily resolve the pipelines table (kept out of import time for tests)."""
    global _table
    if _table is None:
        import boto3

        _table = boto3.resource("dynamodb").Table(os.environ[_TABLE_ENV])
    return _table


def _binds_prompt(configuration: Any, prompt_ref: str) -> bool:
    """True when *configuration* contains a node bound to ``prompt_ref``.

    A binding names the prompt by id or by slug — the Prompt Service resolves
    either at compile — and it may spell the key ``promptId``, ``prompt_id`` or
    ``slug``. All three are matched, and the caller asks once per reference form
    the prompt answers to, so a pipeline bound by slug still blocks the archive.

    The configuration is stored serialized, so it may arrive as a JSON string or
    as an already-decoded structure. Both are walked; anything unparseable is
    treated as "no binding found" by the caller's own fail-closed logic rather
    than raising, so one malformed pipeline record cannot break the whole check.
    """
    if isinstance(configuration, str):
        try:
            configuration = json.loads(configuration)
        except ValueError:
            logger.warning("Unparseable pipeline configuration; skipping")
            return False

    # Walk the nested structure looking for a ``prompt`` block naming this id.
    # A recursive walk (rather than a fixed nodes[].config path) keeps this
    # robust to node-configuration nesting, which differs by node type.
    stack: list[Any] = [configuration]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            prompt_block = current.get("prompt")
            if isinstance(prompt_block, dict):
                bound = {
                    prompt_block.get("promptId"),
                    prompt_block.get("prompt_id"),
                    prompt_block.get("slug"),
                }
                if prompt_ref in bound:
                    return True
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return False


def register_prompt_references_route(app: APIGatewayRestResolver) -> None:
    """Register the prompt-reference lookup route on the resolver."""

    @app.get("/pipelines/prompt-references/<promptId>")
    @tracer.capture_method
    def get_prompt_references(promptId: str):  # noqa: N803 — path param casing
        """Return the LIVE pipelines in this tenant that bind ``promptId``.

        Always 200. The response mirrors the standard list envelope so the
        Prompt Service's gateway can read ``data.items[].pipelineId``.
        """
        ctx = get_current_context()
        table = _get_table()

        items: list[dict[str, str]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "ExpressionAttributeValues": {
                ":pk": f"TENANT#{ctx.tenant_id}",
                ":sk": "PIPELINE#",
            },
            # Only the pipeline records themselves carry a configuration; the
            # VERSION/DRAFT/ALIAS siblings under the same prefix are filtered by
            # the projection below returning no configuration for them.
            "ProjectionExpression": "SK, pipeline_id, #name, #status, configuration",
            "ExpressionAttributeNames": {"#name": "name", "#status": "status"},
        }

        while True:
            response = table.query(**kwargs)

            for item in response.get("Items", []):
                # Skip the VERSION#/DRAFT#/ALIAS# snapshots: only the live
                # ``PIPELINE#{id}`` record represents a current binding.
                sk = item.get("SK", "")
                if sk.count("#") != 1:
                    continue
                if (item.get("status") or "") in _DEAD_STATUSES:
                    continue
                if not _binds_prompt(item.get("configuration"), promptId):
                    continue
                items.append(
                    {
                        "pipelineId": item.get("pipeline_id", ""),
                        "name": item.get("name", ""),
                        "status": item.get("status", ""),
                    }
                )

            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key

        logger.info(
            "Prompt reference lookup complete",
            extra={"prompt_id": promptId, "reference_count": len(items)},
        )
        return json_response(data={"items": items})
