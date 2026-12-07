"""The domain-agnostic half of indexing invocations for fast reads.

WHY THIS IS SHARED
------------------
The document indexed here is ``InvocationFact.as_row()`` — the SAME projection that
feeds the cold export. So the mapping is not a per-domain design decision: it is a
restatement of the conformed contract, and the only thing that legitimately differs
between domains is the stream's NAME.

A copy per domain would mean the contract's shape is asserted in as many places as there
are surfaces, and they would drift — a domain that gained a usage field would map it in
one file and not the others, so the same query would aggregate correctly on one page and
silently return nothing on the next.

WHAT STAYS IN THE DOMAIN
------------------------
The stream names, and the mapping from that domain's own stored record to an
``InvocationFact``. Everything else is here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = [
    "DEFAULT_ROLLOVER_SIZE",
    "InvocationStreamNames",
    "invocation_document_id",
    "invocation_index_actions",
    "invocation_index_mapping",
    "invocation_index_template_body",
    "invocation_ism_policy_body",
    "invocation_to_document",
]

#: Rollover size for an invocation stream.
#:
#: Smaller than Playback's 30 GiB because invocation documents are small and this
#: platform's volume is modest. The point of rolling over is to keep shards in a healthy
#: size range, and an index that never reaches 30 GiB would roll only on age — making the
#: size condition decorative.
DEFAULT_ROLLOVER_SIZE = "10gb"


@dataclass(frozen=True)
class InvocationStreamNames:
    """The five names an OpenSearch rollover stream needs, derived from one prefix.

    Derived rather than listed so they cannot disagree. Five hand-written constants per
    domain is five chances for the write alias in the index settings to name a different
    stream than the ISM policy rolls over — which fails as "ISM cannot resolve a rollover
    target", a message that does not mention either name.
    """

    prefix: str

    @property
    def initial_index(self) -> str:
        return f"{self.prefix}-000001"

    @property
    def pattern(self) -> str:
        return f"{self.prefix}-*"

    @property
    def write_alias(self) -> str:
        return f"{self.prefix}-write"

    @property
    def read_alias(self) -> str:
        return f"{self.prefix}-read"

    @property
    def template(self) -> str:
        return f"{self.prefix}-template"

    def ism_policy(self, *, version: str = "v1") -> str:
        return f"{self.prefix}-{version}"


def invocation_index_mapping(names: InvocationStreamNames) -> dict[str, Any]:
    """The strict mapping for one invocation stream.

    WHY ``dynamic: strict``
    -----------------------
    An unknown field is a WRITE FAILURE, not a silent dynamic mapping — the same
    discipline the Playback and agents-cost streams use. A dynamic mapping on a field
    whose values vary in type across domains is how one document's ``attributes.retries``
    being a string makes every later numeric one unindexable.
    """
    return {
        "mappings": {
            "dynamic": "strict",
            "properties": {
                # --- identity -----------------------------------------------
                "tenant_id": {"type": "keyword"},
                # Present even though a stream holds one domain: the document shape is
                # the conformed contract, so a reader that filters on domain works
                # unchanged if these streams are ever consolidated.
                "domain": {"type": "keyword"},
                "invocation_id": {"type": "keyword"},
                "correlation_id": {"type": "keyword"},
                # --- what ran -----------------------------------------------
                # keyword, not text: filtered and aggregated on, never full-text
                # searched, and an analyzed field would break an exact term filter on
                # an id containing punctuation.
                "scope_id": {"type": "keyword"},
                "status": {"type": "keyword"},
                "source_service": {"type": "keyword"},
                # --- when ---------------------------------------------------
                # Real date types, unlike the cold tier's varchar. This tier is written
                # by the OpenSearch client rather than through an Athena
                # CAST-from-string, so the constraint that forces varchar in the cold
                # mappings does not apply — and range queries and date histograms need a
                # real date.
                "started_at": {"type": "date"},
                "completed_at": {"type": "date"},
                "duration_ms": {"type": "long"},
                # --- outcome ------------------------------------------------
                "error_code": {"type": "keyword"},
                # Analyzed: an operator searches error text, and a keyword would only
                # match the whole message exactly.
                "error_message": {"type": "text"},
                # --- measured quantities ------------------------------------
                # Named fields rather than a flat object, because these are what a
                # dashboard sums and averages and an aggregation needs a mapped numeric
                # type. Absent for an invocation that did not measure them, which is the
                # point: absent is not zero.
                "usage": {
                    "type": "object",
                    "properties": {
                        # Every quantity in shared_utilities.invocation.USAGE_KEY_ALIASES
                        # must appear here. The mapping is dynamic:strict, so a conformed
                        # name it does not declare is a REJECTED write - the fast tier
                        # silently stops receiving invocations while the export keeps them.
                        # A test asserts the two stay aligned.
                        "input_tokens": {"type": "long"},
                        "output_tokens": {"type": "long"},
                        "total_tokens": {"type": "long"},
                        "speech_input_tokens": {"type": "long"},
                        "speech_output_tokens": {"type": "long"},
                        "cache_read_tokens": {"type": "long"},
                        "cache_write_tokens": {"type": "long"},
                        "images": {"type": "long"},
                        "megapixels": {"type": "double"},
                        "inference_steps": {"type": "long"},
                        "audio_seconds": {"type": "double"},
                        "video_seconds": {"type": "double"},
                        "compute_seconds": {"type": "double"},
                        "outputs": {"type": "long"},
                        "seconds": {"type": "double"},
                        "characters": {"type": "long"},
                        "requests": {"type": "long"},
                        # Provider credits (AudioShake). A double: a credit rate is fractional.
                        "credits": {"type": "double"},
                    },
                },
                # --- cost ---------------------------------------------------
                # scaled_float at 12 places, matching the agents cost stream and the
                # decimal(38,12) cold column: a cheap invocation is around 1e-6 USD, and
                # a float would accumulate error across millions of rows.
                "cost": {
                    "type": "object",
                    "properties": {
                        "total_cost": {
                            "type": "scaled_float",
                            "scaling_factor": 1_000_000_000_000,
                        },
                        "currency": {"type": "keyword"},
                        # Distinguishes "cost nothing" from "could not be priced", so a
                        # dashboard can EXCLUDE unpriced invocations from a total rather
                        # than summing them as zero and reporting a discount that did not
                        # happen.
                        "status": {"type": "keyword"},
                    },
                },
                # --- attribution --------------------------------------------
                # flat_object: the keys are a closed contract vocabulary, but mapping
                # each one would mean this file changes every time the contract gains an
                # attribution key. flat_object keeps them all queryable as
                # caller_context.agent_id with a single mapping entry.
                "caller_context": {"type": "flat_object"},
                # Deliberately open-ended per domain, so it must NOT create fields.
                "attributes": {"type": "flat_object"},
                # --- oversized payload pointer ------------------------------
                "log_ref": {
                    "type": "object",
                    "properties": {
                        "bucket": {"type": "keyword"},
                        "key": {"type": "keyword"},
                        "size_bytes": {"type": "long"},
                        "content_type": {"type": "keyword"},
                    },
                },
                # --- provenance ---------------------------------------------
                "schema_version": {"type": "keyword"},
            },
        },
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 1,
            # 5s rather than the 1s default: this is an observability projection, not a
            # read-your-write surface. The domain's own DynamoDB row is what a caller
            # reads back immediately; this index is for the list a human is looking at.
            "index.refresh_interval": "5s",
            # ISM cannot resolve a rollover target without this.
            "index.plugins.index_state_management.rollover_alias": names.write_alias,
        },
    }


def invocation_index_template_body(
    names: InvocationStreamNames, *, priority: int = 200
) -> dict[str, Any]:
    """Composable template, so NO creation path can produce a dynamic mapping.

    Applied on any creation — ISM rollover, deploy-time provisioning, or an accidental
    auto-create — which is the only way to guarantee the strict mapping is present on
    every index in the stream rather than just the first one.
    """
    mapping = invocation_index_mapping(names)
    return {
        "index_patterns": [names.pattern],
        "priority": priority,
        "template": {"mappings": mapping["mappings"], "settings": mapping["settings"]},
    }


def invocation_ism_policy_body(
    names: InvocationStreamNames,
    *,
    hot_days: int,
    total_days: int,
    rollover_size: str = DEFAULT_ROLLOVER_SIZE,
    label: str = "Invocation",
) -> dict[str, Any]:
    """Lifecycle for one invocation stream, with durations supplied by config.

    Durations come from config rather than being literals so dev can run short windows
    where production keeps months, without a code change.

    An impossible window is REFUSED rather than clamped: ``total_days <= hot_days`` would
    delete the index before it ever reached warm, which reads as "warm is configured"
    while nothing is ever warm.

    The warm state is read-only and force-merged. An invocation record does get updated
    once — the completion follows the start — but that happens within seconds, so by the
    time an index is ``hot_days`` old nothing will write to it again, and merging to one
    segment makes the aggregations this tier exists for materially cheaper.

    Deletion is safe ONLY because the Iceberg export already holds the row, and it is
    written continuously from the same stream rather than at TTL expiry — so the cold copy
    exists long before this index ages out. This tier is an index, not a record.
    """
    if total_days <= hot_days:
        raise ValueError(
            f"total_days ({total_days}) must exceed hot_days ({hot_days}): the warm "
            "state needs a window to exist in"
        )
    return {
        "policy": {
            "description": (
                f"{label} lifecycle: rollover at {rollover_size}/{hot_days}d; "
                f"hot {hot_days}d; warm to {total_days}d; then deleted. The Iceberg "
                "export is the durable record and is written continuously from the "
                "same stream, so deleting an index loses no invocation history — the "
                "read facade falls back to Athena beyond this window."
            ),
            "default_state": "hot",
            "states": [
                {
                    "name": "hot",
                    "actions": [
                        {
                            "rollover": {
                                "min_primary_shard_size": rollover_size,
                                "min_index_age": f"{hot_days}d",
                            }
                        }
                    ],
                    "transitions": [
                        {"state_name": "warm", "conditions": {"min_index_age": f"{hot_days}d"}}
                    ],
                },
                {
                    "name": "warm",
                    "actions": [
                        {"read_only": {}},
                        {"force_merge": {"max_num_segments": 1}},
                    ],
                    "transitions": [
                        {
                            "state_name": "delete",
                            "conditions": {"min_index_age": f"{total_days}d"},
                        }
                    ],
                },
                {"name": "delete", "actions": [{"delete": {}}], "transitions": []},
            ],
            # Scoped to THIS stream's pattern. An over-broad ism_template would apply
            # this lifecycle — including its delete — to unrelated indices.
            "ism_template": [{"index_patterns": [names.pattern], "priority": 100}],
        }
    }


# ---------------------------------------------------------------------------
# Writing documents
# ---------------------------------------------------------------------------


def invocation_to_document(fact: Any) -> dict[str, Any]:
    """Shape one conformed fact into the index document.

    Differs from the cold row in two ways, both because the engines differ:

    * timestamps stay ISO-8601 strings and are mapped as real ``date`` fields —
      OpenSearch parses them, so there is no need for the ``varchar`` workaround the
      Athena writer forces on the cold tier;
    * nested objects stay nested rather than becoming JSON text, because this tier exists
      to aggregate them and an aggregation needs mapped fields.

    ``log_ref``'s keys are snake_cased to match the mapping. The contract emits the API
    spelling (``sizeBytes``) since that shape is also returned to clients; the index uses
    snake_case like every other field here, and reconciling the two in one place is better
    than a mapping full of camelCase outliers.
    """
    row = fact.as_row()
    document = {key: value for key, value in row.items() if key != "log_ref"}
    log_ref = row.get("log_ref")
    if log_ref:
        document["log_ref"] = {
            "bucket": log_ref.get("bucket", ""),
            "key": log_ref.get("key", ""),
            "size_bytes": log_ref.get("sizeBytes", 0),
            "content_type": log_ref.get("contentType", ""),
        }
    return document


def invocation_document_id(fact: Any) -> str:
    """The document id for one invocation.

    Tenant-prefixed and derived from the invocation id, so a completion OVERWRITES the
    start rather than adding a second document, and an at-least-once redelivery is a
    no-op. Without this the list would show two rows for every invocation — one
    perpetually in progress.
    """
    return f"{fact.tenant_id}#{fact.invocation_id}"


def invocation_index_actions(
    records: list[dict[str, Any]],
    *,
    index: str,
    sk_prefix: str,
    to_fact: Callable[[dict[str, Any]], Any],
    deserialize: Callable[[dict[str, Any]], dict[str, Any]],
    on_error: Callable[[str, Exception], None] | None = None,
    accept: Callable[[dict[str, Any]], bool] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Build bulk actions from one DynamoDB Streams batch, isolating bad records.

    ``to_fact`` is supplied because mapping a domain's own stored record onto the
    conformed contract is the one part that is genuinely domain knowledge — only the
    Models domain knows that ``executedAt`` minus ``latencyMs`` is when a call started.

    Only ``INSERT``/``MODIFY`` on rows matching ``sk_prefix``: a shared table also holds
    definitions, revisions and sessions, and a ``REMOVE`` at TTL expiry must not re-index
    a record that is being aged out.
    """
    actions: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for record in records:
        sequence = record.get("dynamodb", {}).get("SequenceNumber", "")
        if record.get("eventName") not in ("INSERT", "MODIFY"):
            continue
        keys = record.get("dynamodb", {}).get("Keys", {})
        sort_key = keys.get("SK", {})
        sort_key = sort_key.get("S", "") if isinstance(sort_key, dict) else str(sort_key)
        if not sort_key.startswith(sk_prefix):
            continue
        image = record.get("dynamodb", {}).get("NewImage")
        if not image:
            continue
        try:
            item = deserialize(image)
            # A row sharing the sort key that is not this domain's record (the agents
            # table's run and session rows both use ``META``) is skipped, not failed.
            if accept is not None and not accept(item):
                continue
            fact = to_fact(item)
            actions.append(
                {
                    "_op_type": "index",
                    "_index": index,
                    "_id": invocation_document_id(fact),
                    "_source": invocation_to_document(fact),
                }
            )
        except Exception as exc:
            # Isolated to the DLQ rather than failing the batch: a record that cannot be
            # projected will never project, so retrying it blocks every later record
            # behind it until the stream window expires.
            if on_error is not None:
                on_error(sequence, exc)
            failures.append({"itemIdentifier": sequence})
    return actions, failures
