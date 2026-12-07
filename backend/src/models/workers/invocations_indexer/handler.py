"""Invocations indexer — DynamoDB Streams → the OpenSearch fast tier.

The read tier for "last X" and recent search. Written from the SAME stream that
feeds the durability path, deliberately: two consumers of one ordered source cannot
disagree about what happened, whereas chaining the index off the archiver would make
the fast tier's freshness depend on the lake's batch cadence.

WHY THIS INDEXES INSTEAD OF READING THE LAKE
--------------------------------------------
Athena answers the archive query in seconds. That is fine for the rare "search all
history" and unacceptable for the default page load, which is the whole reason this
tier exists. OpenSearch answers the same "last X for this scope" in tens of
milliseconds.

WHY IT REUSES THE PROJECTOR'S MAPPING
-------------------------------------
``invocations_projector.handler.to_fact`` already turns a stored Models row into a
conformed ``InvocationFact``. Re-deriving that here would be a second interpretation
of the same source, free to drift — and the two tiers disagreeing about a record's
status or scope is precisely the failure the conformed contract exists to prevent.
The projector owns the mapping; this module owns the document shape.

IDEMPOTENCY
-----------
The document id is the invocation id, so the completion overwrites the start rather
than adding a second document, and an at-least-once redelivery is a no-op. That is
also why this can run on ``MODIFY`` as well as ``INSERT`` without producing
duplicates.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from invocations_indexer.invocations_mappings import INVOCATIONS_WRITE_ALIAS
from invocations_projector.handler import INVOCATION_SK_PREFIX, to_fact

from shared_utilities import background_middleware
from shared_utilities.invocation_index import (
    invocation_index_actions,
    invocation_to_document,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()


def _os_client() -> Any:
    """Lazy-load the OpenSearch client from its layer."""
    from opensearch_client import get_client

    return get_client()


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def _sk_of(record: dict[str, Any]) -> str:
    keys = record.get("dynamodb", {}).get("Keys", {})
    sk = keys.get("SK", {})
    return sk.get("S", "") if isinstance(sk, dict) else str(sk)


def to_document(fact: Any) -> dict[str, Any]:
    """Shape one conformed fact into the index document.

    Delegates to the shared implementation: the document is
    ``InvocationFact.as_row()`` with the log pointer snake_cased, which is a property of
    the contract rather than of this domain. Kept as a name here because that is where
    anyone debugging an indexed document looks first.
    """
    return invocation_to_document(fact)


def _actions(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Build bulk actions, isolating records that cannot be projected."""
    return invocation_index_actions(
        records,
        index=os.environ.get("INVOCATIONS_INDEX", INVOCATIONS_WRITE_ALIAS),
        sk_prefix=INVOCATION_SK_PREFIX,
        # The one domain-specific input: only the Models domain knows that
        # ``executedAt`` minus ``latencyMs`` is when the call started.
        to_fact=to_fact,
        deserialize=_deserialize,
        on_error=lambda sequence, _exc: logger.exception(
            "Could not project invocation row for indexing; isolating it",
            extra={"sequence_number": sequence},
        ),
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Index one Streams batch into the invocations fast tier."""
    actions, failures = _actions(event.get("Records", []))
    if not actions:
        return {"batchItemFailures": failures}

    from opensearchpy.helpers import bulk

    # raise_on_error=False so a single rejected document does not abort the rest;
    # the per-item errors are inspected below and reported individually, which is
    # what lets a mapping conflict on one record be isolated instead of stalling the
    # whole stream on it.
    _, errors = bulk(_os_client(), actions, raise_on_error=False, stats_only=False)
    if errors:
        logger.error(
            "Some invocation documents were rejected",
            extra={"rejected": len(errors), "first": str(errors[0])[:500]},
        )
        # A rejection here is a mapping or cluster problem, not a bad message, so
        # the batch is retried. `dynamic: strict` means an unmapped field is a
        # rejection rather than a silent schema change — which is the point, and
        # worth a retry plus an alarm rather than a dropped record.
        raise RuntimeError(f"{len(errors)} invocation documents rejected by OpenSearch")

    logger.info("Indexed invocations", extra={"indexed": len(actions)})
    return {"batchItemFailures": failures}
