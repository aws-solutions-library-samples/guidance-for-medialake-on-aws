"""Agent invocations indexer — Streams to the fast tier.

Thin: the document shape, the id rule and the batch walk all live in
``shared_utilities.invocation_index``, because they are properties of the conformed
contract rather than of this domain. What is supplied here is the stream to write to and
the mapping from an Agents record to a fact — the latter reused from the projector, so
the index and the cold export cannot disagree about what a record means.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from invocations_indexer.invocations_mappings import INVOCATIONS_WRITE_ALIAS
from invocations_projector.handler import RUN_SK, is_run_row, stream_records, to_fact

from shared_utilities import background_middleware
from shared_utilities.invocation_index import invocation_index_actions, invocation_to_document

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_deserializer = TypeDeserializer()


def _os_client() -> Any:
    """The domain's OpenSearch client, imported lazily so a cold start pays for it once."""
    from opensearch_client import get_client

    return get_client()


def _deserialize(image: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserializer.deserialize(v) for k, v in image.items()}


def to_document(fact: Any) -> dict[str, Any]:
    """Shape one conformed fact into the index document."""
    return invocation_to_document(fact)


def _actions(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    return invocation_index_actions(
        records,
        index=os.environ.get("INVOCATIONS_INDEX", INVOCATIONS_WRITE_ALIAS),
        # One Fabric run is one invocation.
        sk_prefix=RUN_SK,
        accept=is_run_row,
        # Reused from the projector deliberately. Two mappings of the same record would
        # let the index and the cold export disagree about an invocation's status, and the
        # UI reads one while the archive reads the other.
        to_fact=to_fact,
        deserialize=_deserialize,
        on_error=lambda sequence, _exc: logger.exception(
            "Could not project agent invocation for indexing; isolating it",
            extra={"sequence_number": sequence},
        ),
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Index one Streams batch into the agent invocations fast tier."""
    actions, failures = _actions(stream_records(event.get("Records", [])))
    if not actions:
        return {"batchItemFailures": failures}

    from opensearchpy.helpers import bulk

    # raise_on_error=False so a single rejected document does not abort the rest; the
    # per-item errors are inspected below and reported individually, which is what lets a
    # mapping conflict on one record be isolated instead of stalling the whole stream.
    _, errors = bulk(_os_client(), actions, raise_on_error=False, stats_only=False)
    if errors:
        logger.error(
            "Some agent invocation documents were rejected",
            extra={"rejected": len(errors), "first": str(errors[0])[:500]},
        )
        # A rejection here is a mapping or cluster problem, not a bad message, so the
        # batch is retried. `dynamic: strict` means an unmapped field is a rejection
        # rather than a silent schema change — which is the point, and worth a retry plus
        # an alarm rather than a dropped record.
        raise RuntimeError(f"{len(errors)} agent invocation documents were rejected")

    logger.info("Indexed agent invocations", extra={"documents": len(actions)})
    return {"batchItemFailures": failures}
