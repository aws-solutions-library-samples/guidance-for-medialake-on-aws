"""OpenSearch schema and lifecycle for the agents cost warm tier.

WHY A WARM TIER AT ALL
----------------------
The hot tier (DynamoDB + TTL) answers "what did this agent's last few days cost"
for the live UI, and is deliberately short. The cold tier (Iceberg) is the
durable record and the source for cross-domain totals, but it is queried through
Athena — seconds of latency and a per-query cost, which is wrong for an
interactive filter or a dashboard.

The warm tier is the searchable middle: aggregate spend by agent, model,
dimension or period over weeks, at query latencies a UI can use, without touching
the cold tier. Without it there is a gap where a question is too old for the hot
tier and too interactive for Athena.

WHY THE SCHEMA IS EXPLICIT
--------------------------
A cost document that lands in a dynamically-mapped index gets ``amount`` inferred
from its first value. If the first fact through is unpriced (null) or an integer
zero, the field is mapped wrong and every subsequent aggregation is either broken
or silently truncating. The mapping is therefore strict and installed as a
composable index template, so ANY creation path — rollover, deploy-time
provisioning, or auto-create from a document write — produces the same mapping.

``scaled_float`` is used for ``amount`` rather than ``double``: a cost is a
decimal quantity where 12 places is the storage contract (see
``shared_utilities.cost``), and a scaling factor keeps aggregations exact at that
precision instead of accumulating binary float error across millions of rows.

RETENTION IS CONFIGURED, NOT BAKED IN
-------------------------------------
The ISM body is built by a function rather than declared as a constant, because
the durations come from the ``cost_retention`` config block — dev keeps days
where production keeps months. A constant here would be the same mistake as a
hardcoded price.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "COST_ISM_POLICY",
    "COST_MAPPING",
    "COST_PATTERN",
    "COST_READ_ALIAS",
    "COST_TEMPLATE",
    "COST_WRITE_ALIAS",
    "COST_INITIAL_INDEX",
    "cost_index_template_body",
    "cost_ism_policy_body",
]

#: Rollover stream, not a single index: cost facts accumulate forever in the warm
#: window and an unbounded index eventually degrades every query against it.
COST_INITIAL_INDEX = "ml-agent-cost-000001"
COST_PATTERN = "ml-agent-cost*"
COST_WRITE_ALIAS = "ml-agent-cost-write"
COST_READ_ALIAS = "ml-agent-cost-read"
COST_TEMPLATE = "ml-agent-cost-template"
COST_ISM_POLICY = "ml-agent-cost-v1"

#: Amount precision, matching the 12-decimal storage contract in
#: shared_utilities.cost. 10^12 so a scaled_float holds the smallest amount the
#: platform records without rounding it to zero.
_AMOUNT_SCALING_FACTOR = 1_000_000_000_000

COST_MAPPING: dict[str, Any] = {
    "mappings": {
        # Strict: an unexpected field is a bug worth surfacing, not something to
        # guess a type for. A silently dynamic-mapped cost field is how an
        # aggregation starts returning wrong money.
        "dynamic": "strict",
        "properties": {
            "tenant_id": {"type": "keyword"},
            # Deterministic, and the dedup key shared with the cold tier.
            "fact_id": {"type": "keyword"},
            "occurred_at": {"type": "date"},
            "schema_version": {"type": "keyword"},
            "dimension": {"type": "keyword"},
            "source_service": {"type": "keyword"},
            # Attribution. Keyword because every one of these is filtered and
            # grouped on, never full-text searched.
            "agent_id": {"type": "keyword"},
            "agent_version": {"type": "keyword"},
            "session_id": {"type": "keyword"},
            "turn_id": {"type": "keyword"},
            # The reverse of the record's cost_fact_ids, so "what did this run
            # cost" is answerable from the fact side — including in the cold tier,
            # where the invocation record does not exist.
            "invocation_id": {"type": "keyword"},
            "pipeline_id": {"type": "keyword"},
            "node_id": {"type": "keyword"},
            "execution_id": {"type": "keyword"},
            "prompt_id": {"type": "keyword"},
            "provider": {"type": "keyword"},
            "resource_id": {"type": "keyword"},
            "region": {"type": "keyword"},
            # Money. scaled_float keeps a sum exact at the storage precision
            # instead of accumulating float error across millions of rows.
            "amount": {"type": "scaled_float", "scaling_factor": _AMOUNT_SCALING_FACTOR},
            "currency": {"type": "keyword"},
            # PRICED | PRICING_UNAVAILABLE | RATE_STALE. Indexed so a dashboard
            # can EXCLUDE unpriced facts from a total rather than summing them as
            # zero and reporting a discount that did not happen.
            "cost_status": {"type": "keyword"},
            "rate_version": {"type": "keyword"},
            "rate_effective_from": {"type": "date"},
            # Quantities. Absent for a dimension that does not carry them, which
            # is why they are separate fields rather than one polymorphic value.
            "input_tokens": {"type": "long"},
            "output_tokens": {"type": "long"},
            "vcpu_seconds": {"type": "double"},
            "gb_seconds": {"type": "double"},
            "unit_count": {"type": "long"},
        },
    },
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 1,
        "index.refresh_interval": "5s",
        "index.plugins.index_state_management.rollover_alias": COST_WRITE_ALIAS,
    },
}


def cost_index_template_body(*, priority: int = 200) -> dict[str, Any]:
    """Composable template so no creation path can produce a dynamic mapping."""
    return {
        "index_patterns": [COST_PATTERN],
        "priority": priority,
        "template": {
            "mappings": COST_MAPPING["mappings"],
            "settings": COST_MAPPING["settings"],
        },
    }


def cost_ism_policy_body(*, hot_days: int, total_days: int) -> dict[str, Any]:
    """Lifecycle for the cost stream, with durations supplied by config.

    Args:
        hot_days: Days in the hot state before moving to warm.
        total_days: Index age at which it is deleted.

    The warm state is read-only and force-merged: a cost fact is immutable once
    written, so there is nothing to update, and merging to one segment makes the
    aggregations this tier exists for materially cheaper.

    Deletion here is safe ONLY because the cold tier already holds the row — the
    archiver writes Iceberg before the hot copy is dropped, and the warm copy is
    a projection of the same fact. This tier is an index, not a record.
    """
    if total_days <= hot_days:
        raise ValueError(
            f"total_days ({total_days}) must exceed hot_days ({hot_days}): the warm "
            "state needs a window to exist in"
        )
    return {
        "policy": {
            "description": (
                f"Agent cost fact lifecycle: rollover at 10GiB/{hot_days}d; hot "
                f"{hot_days}d; warm to {total_days}d; then deleted. The Iceberg "
                "namespace is the durable record — this tier is a searchable "
                "projection of it, so deleting an index loses no cost history."
            ),
            "default_state": "hot",
            "states": [
                {
                    "name": "hot",
                    "actions": [
                        {
                            "rollover": {
                                "min_primary_shard_size": "10gb",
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
                        # Immutable once written, so read-only costs nothing and
                        # force_merge makes the aggregations cheaper.
                        {"read_only": {}},
                        {"force_merge": {"max_num_segments": 1}},
                    ],
                    "transitions": [
                        {"state_name": "delete", "conditions": {"min_index_age": f"{total_days}d"}}
                    ],
                },
                {"name": "delete", "actions": [{"delete": {}}], "transitions": []},
            ],
            "ism_template": [{"index_patterns": [COST_PATTERN], "priority": 100}],
        }
    }
