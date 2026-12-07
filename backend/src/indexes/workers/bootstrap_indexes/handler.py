"""Bootstrap Custom Resource — seeds the vector plane's registry at deploy time.

CloudFormation lifecycle (via the CDK ``cr.Provider`` framework):

    create / update — upsert the system ``VECTOR_INDEX`` and ``VECTOR_ROUTE``
                      records into the Config table.
    delete          — no-op. Records are retained: retirement in this plane is a
                      status change plus a TTL, never a ``delete_item``, so a
                      stack teardown must not be the one path that hard-deletes.

**The records are not declared here.** They arrive as a JSON string on the custom
resource's ``Declarations`` property, generated at synth from
``backend/src/indexes/infra/vector_mappings.py`` — the same module the provisioner
builds the physical indexes from.

That indirection is the point. This Lambda is bundled with
``Code.from_asset(.../workers/bootstrap_indexes)`` and gets **no layers**, so it
physically cannot import ``vector_mappings``, ``vector_keys``, the domain models or
``shared_utilities``. The previous version resolved that by hand-copying the
baseline records into this file, and the copy drifted: ``is_default`` was hardcoded
``True`` for every record, which held only until two records shared a modality.
Taking the records as input removes the second copy entirely rather than testing
that two copies agree.

It also fixes a deploy hazard. CloudFormation re-invokes a custom resource only when
its properties change, and the old properties were just ``CONFIG_TABLE_NAME`` —
which never changes. So editing the baseline records shipped the code and never wrote
the rows on any environment that had already run the resource once, and the only
guard was a comment asking the author to remember to bump ``Version``. Now the
declarations ARE a property, so any change to them re-triggers the resource on its
own. ``Version`` remains for code-only changes to this file.

The key helpers below are the one thing still duplicated, for the same
no-layers reason. ``backend/tests/indexes/workers/test_bootstrap_indexes.py``
cross-checks every one of them against ``infra/vector_keys.py`` by calling both, so
a divergence fails the build instead of writing rows nothing can query.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Key construction — MUST stay identical to infra/vector_keys.py.
# Drift-tested; see the module docstring.
# ---------------------------------------------------------------------------

_INDEX_PK_SUFFIX = "VECTOR_INDEXES"
_INDEX_SK_PREFIX = "VECTOR_INDEX#"
_INDEX_ENTITY = "VECTOR_INDEX"

_ROUTE_PK_SUFFIX = "VECTOR_ROUTING"
_ROUTE_SK_PREFIX = "VECTOR_ROUTE#"
_ROUTE_ENTITY = "VECTOR_ROUTE"

# SEARCH_INDEX keys — MUST stay identical to
# backend/src/indexes/infra/repositories.py, which is what the API reads with.
# A mismatch here does not fail: it writes rows the registry cannot see, so the
# page stays empty and the seed reports success.
_SEARCH_PK_SUFFIX = "SYSTEM_SETTINGS"
_SEARCH_SK_PREFIX = "SEARCH_INDEX#"
_SEARCH_ENTITY = "SEARCH_INDEX"

#: Zero-padded so lexical order equals numeric order. A bare ``DIM#512`` sorts
#: before ``DIM#84``, which makes any sort-key range query silently wrong.
_DIM_WIDTH = 5


def _dim(dimension: int) -> str:
    return f"DIM#{int(dimension):0{_DIM_WIDTH}d}"


def _index_pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_INDEX_PK_SUFFIX}"


def _index_sk(index_id: str) -> str:
    return f"{_INDEX_SK_PREFIX}{index_id}"


def _index_gsi1pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_INDEX_ENTITY}"


def _index_gsi1sk(status: str, dimension: int, index_id: str) -> str:
    return f"STATUS#{status}#{_dim(dimension)}#{index_id}"


def _route_pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_ROUTE_PK_SUFFIX}"


def _route_sk(route_id: str) -> str:
    return f"{_ROUTE_SK_PREFIX}{route_id}"


def _route_gsi1pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_ROUTE_ENTITY}"


def _route_gsi1sk(
    modality: str,
    representation: str,
    granularity: str,
    dimension: int,
    route_id: str,
) -> str:
    return f"SEL#{modality}#{representation}#{granularity}#{_dim(dimension)}#{route_id}"


def _search_pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#{_SEARCH_PK_SUFFIX}"


def _search_sk(index_id: str) -> str:
    return f"{_SEARCH_SK_PREFIX}{index_id}"


def _search_gsi1pk(tenant_id: str, index_type: str) -> str:
    return f"TENANT#{tenant_id}#INDEX_TYPE#{index_type}"


def _search_gsi1sk(status: str, index_id: str) -> str:
    return f"STATUS#{status}#{index_id}"


# ---------------------------------------------------------------------------
# Payload handling
# ---------------------------------------------------------------------------

_DEFAULT_TENANT = "default"

#: Status the seeded records carry.
#:
#: ``active``, not the ``declared`` that ``vector_mappings.index_record`` defaults
#: to, because by the time this runs the physical index genuinely exists: the
#: OpenSearch k-NN indexes and the S3 Vectors indexes are both created in
#: ``DataPlaneStack``, which is upstream of ``IndexServiceStack`` in the stack
#: hierarchy. Seeding ``declared`` would leave every route unresolvable until some
#: later process promoted it, and nothing does.
#:
#: The inverse mistake is the one this plane replaced: the retired
#: ``default-sys-vector-text`` record claimed ``active`` while no CDK resource
#: created its index at all — a resolvable row pointing at nothing.
_SEEDED_STATUS = "active"


def _floats_to_decimal(value: Any) -> Any:
    """Recursively convert floats to ``Decimal`` for DynamoDB.

    DynamoDB rejects Python floats outright, and the rejection is not obvious from
    the error: ``RouteTarget.weight`` is a float nested inside a list of maps, so
    the failure surfaces as a type error naming the whole item.

    ``str(value)`` rather than ``Decimal(value)``: the latter preserves binary
    float error (``Decimal(1.1)`` is ``1.100000000000000088817841970012523233890533447265625``),
    which DynamoDB then rejects for exceeding 38 significant digits.
    """
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {key: _floats_to_decimal(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_floats_to_decimal(item) for item in value]
    return value


def _parse_declarations(raw: str) -> tuple[list[dict], list[dict], list[dict]]:
    """Parse the synth-supplied declarations payload.

    Passed as a single JSON **string** rather than as structured custom resource
    properties on purpose: CloudFormation coerces every scalar in a custom
    resource's properties to a string, so ``dimension: 512`` would arrive as
    ``"512"`` and ``weight: 1.0`` as ``"1.0"``. Both would then be written to
    DynamoDB as strings, and every numeric comparison and every zero-padded sort
    key built from them would be wrong in a way that still looks like data.

    Raises:
        ValueError: The payload is absent, unparseable, or not an object.
    """
    if not raw:
        raise ValueError(
            "custom resource property 'Declarations' is missing or empty; the seeder "
            "takes its records from synth and has none of its own"
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"custom resource property 'Declarations' is not valid JSON: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError(
            f"'Declarations' must be a JSON object with 'indexes' and 'routes', got "
            f"{type(payload).__name__}"
        )
    indexes = payload.get("indexes")
    routes = payload.get("routes")
    search_indexes = payload.get("search_indexes")
    # Absent is legal and means empty. A wrong TYPE is not — and the two are
    # distinguished before any falsy-coercion, because `payload.get(k) or []` turns
    # an empty dict into an empty list and seeds nothing successfully. Reporting
    # success with an empty registry is the worst available outcome: the deploy goes
    # green and every vector route is unresolvable.
    indexes = [] if indexes is None else indexes
    routes = [] if routes is None else routes
    search_indexes = [] if search_indexes is None else search_indexes
    if (
        not isinstance(indexes, list)
        or not isinstance(routes, list)
        or not isinstance(search_indexes, list)
    ):
        raise ValueError(
            f"'Declarations.indexes', '.routes' and '.search_indexes' must all be lists, got "
            f"{type(indexes).__name__}, {type(routes).__name__} and "
            f"{type(search_indexes).__name__}"
        )
    return indexes, routes, search_indexes


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _index_item(record: dict, *, now: str) -> dict:
    """Build the DynamoDB item for one vector index record."""
    tenant_id = record.get("tenant_id") or _DEFAULT_TENANT
    index_id = record["index_id"]
    dimension = record["geometry"]["dimension"]

    item = {
        **record,
        "PK": _index_pk(tenant_id),
        "SK": _index_sk(index_id),
        "tenant_id": tenant_id,
        "entity_type": _INDEX_ENTITY,
        "status": _SEEDED_STATUS,
        "is_system": True,
        "provisioning_mode": "system",
        "created_at": record.get("created_at") or now,
        "created_by": record.get("created_by") or "system",
        "updated_at": now,
        "provisioned_at": now,
        "version": 1,
        "GSI1PK": _index_gsi1pk(tenant_id),
        "GSI1SK": _index_gsi1sk(_SEEDED_STATUS, dimension, index_id),
    }
    return _floats_to_decimal(item)


def _route_item(record: dict, *, now: str) -> dict:
    """Build the DynamoDB item for one vector route record."""
    tenant_id = record.get("tenant_id") or _DEFAULT_TENANT
    route_id = record["route_id"]

    item = {
        **record,
        "PK": _route_pk(tenant_id),
        "SK": _route_sk(route_id),
        "tenant_id": tenant_id,
        "entity_type": _ROUTE_ENTITY,
        "is_system": True,
        "created_at": record.get("created_at") or now,
        "created_by": record.get("created_by") or "system",
        "updated_at": now,
        "version": 1,
        "GSI1PK": _route_gsi1pk(tenant_id),
        "GSI1SK": _route_gsi1sk(
            record["modality"],
            record["representation"],
            record["granularity"],
            record["dimension"],
            route_id,
        ),
    }
    return _floats_to_decimal(item)


def _search_index_item(record: dict, *, now: str) -> dict:
    """Build the DynamoDB item for one SYSTEM search-index record.

    These describe the physical OpenSearch projections the provisioner already
    creates (`asset-search`, `segment-search`, `entity-search` at the time). Before this, the
    provisioner made 21 real indices and registered none of them, so
    `GET /indexes/search-indexes` was empty on every fresh deployment and the
    Indexes page had nothing to show.

    Seeded as ``is_system`` / ``provisioning_mode: system``, which the API already
    understands: `delete_search_index` refuses a system record outright. The
    registry is DESCRIPTIVE for these — the query path resolves indices from the
    `READ_ALIASES` constants, never from this table — so a row here cannot
    misdirect a search, and `status` is reported rather than enforced.
    """
    tenant_id = record.get("tenant_id") or _DEFAULT_TENANT
    index_id = record["index_id"]
    index_type = record.get("index_type") or "keyword"

    item = {
        **record,
        "PK": _search_pk(tenant_id),
        "SK": _search_sk(index_id),
        # The repository hydrates the domain model from `id`, not `index_id`.
        "id": index_id,
        "tenant_id": tenant_id,
        "entity_type": _SEARCH_ENTITY,
        "index_type": index_type,
        "status": _SEEDED_STATUS,
        "is_system": True,
        "provisioning_mode": "system",
        "created_at": record.get("created_at") or now,
        "created_by": record.get("created_by") or "system",
        "updated_at": now,
        "updated_by": record.get("updated_by") or "system",
        "provisioned_at": now,
        "version": 1,
        "GSI1PK": _search_gsi1pk(tenant_id, index_type),
        "GSI1SK": _search_gsi1sk(_SEEDED_STATUS, index_id),
    }
    return _floats_to_decimal(item)


def _upsert(table, item: dict, *, label: str) -> str:
    """Write one item unless an operator has advanced its version.

    ``attribute_not_exists(PK) OR version = :v`` makes re-running the resource a
    no-op on an untouched record and a **skip** on an edited one. Overwriting an
    edited record would silently revert a deliberate operational change — a
    repointed route target, say — on the next unrelated deploy.

    Returns ``"written"`` or ``"skipped"``.
    """
    try:
        table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) OR version = :v",
            ExpressionAttributeValues={":v": 1},
        )
        logger.info("Seeded %s", label)
        return "written"
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        logger.info("Skipped %s — record exists with an advanced version", label)
        return "skipped"


def _seed(
    table_name: str,
    indexes: list[dict],
    routes: list[dict],
    search_indexes: list[dict] | None = None,
) -> dict[str, int]:
    """Upsert every system index, route and search-index record. Returns a tally.

    ``search_indexes`` defaults to empty: the vector plane was this resource's
    original job, and a caller that only has vector records should not have to
    pass an empty list to say so.
    """
    search_indexes = [] if search_indexes is None else search_indexes
    table = boto3.resource("dynamodb").Table(table_name)
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    tally = {
        "indexes_written": 0,
        "indexes_skipped": 0,
        "routes_written": 0,
        "routes_skipped": 0,
        "search_indexes_written": 0,
        "search_indexes_skipped": 0,
    }

    for record in indexes:
        outcome = _upsert(
            table,
            _index_item(record, now=now),
            label=f"vector index {record['index_id']} ({record.get('slug', '?')})",
        )
        tally[f"indexes_{outcome}"] += 1

    # Routes AFTER indexes: a route names the index it targets, and a route that
    # resolves to a record that does not exist yet is briefly resolvable and broken.
    # Ordering does not make the pair atomic, but it makes the transient state the
    # harmless one (an index nothing routes to) rather than the harmful one.
    for record in routes:
        outcome = _upsert(
            table,
            _route_item(record, now=now),
            label=f"vector route {record['route_id']} ({record.get('alias', '?')})",
        )
        tally[f"routes_{outcome}"] += 1

    # Search-index records are independent of the vector plane above — they describe
    # the lexical/vector OpenSearch projections, not vector routes — so their order
    # relative to the other two does not matter.
    for record in search_indexes:
        outcome = _upsert(
            table,
            _search_index_item(record, now=now),
            label=f"search index {record['index_id']} ({record.get('name', '?')})",
        )
        tally[f"search_indexes_{outcome}"] += 1

    return tally


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework.

    The Provider framework routes create/update/delete and handles the
    CloudFormation response. This handler just does the work and raises on failure.
    """
    request_type = event.get("RequestType", "Create")
    logger.info("Received %s event", request_type)
    physical_id = event.get("PhysicalResourceId") or "bootstrap-vector-plane"

    if request_type not in ("Create", "Update"):
        # Delete — no-op. See the module docstring: retirement here is a status
        # change plus a TTL, and a stack teardown must not be the single path that
        # hard-deletes registry history.
        logger.info("Delete event — no-op, registry records retained")
        return {"PhysicalResourceId": physical_id}

    properties = event["ResourceProperties"]
    table_name = properties["CONFIG_TABLE_NAME"]
    indexes, routes, search_indexes = _parse_declarations(properties.get("Declarations", ""))

    logger.info(
        "Seeding %d vector index, %d vector route and %d search index records into %s",
        len(indexes),
        len(routes),
        len(search_indexes),
        table_name,
    )
    tally = _seed(table_name, indexes, routes, search_indexes)
    logger.info("Bootstrap complete — %s", tally)

    return {"PhysicalResourceId": physical_id, "Data": {k: str(v) for k, v in tally.items()}}
