"""S3 Vectors console + health adapter.

The other half of the vector plane. OpenSearch holds the ``vec-osm-*`` indexes and
already has a console; S3 Vectors holds the ``vec-s3-*`` indexes and had none, so the
only way to look at them was the AWS console or a Lambda log. This module gives them
the same treatment: a normalized health summary, a registry of read-only preset
diagnostics, and a bounded nearest-neighbour query.

**The bucket comes from the deployment, never from the caller.** It is read from
``S3_VECTOR_BUCKET_NAME``, which the platform console stack populates from the
``/{prefix}/{env}/s3-vectors/bucket-name`` SSM parameter that
``constructs/data/s3_vector_store.py`` publishes at deploy time. A caller-supplied
bucket would turn this console into a general-purpose reader for every vector bucket
in the account, and the IAM policy is scoped to this one bucket precisely so that
cannot work.

**Read-only by construction, not by a flag.** The OpenSearch and Neptune consoles
accept free-form commands and therefore need ``command_guard`` to classify mutations
and ``PLATFORM_CONSOLE_ALLOW_MUTATIONS`` to gate them. This module exposes a *closed
set* of operations, none of which call a mutating S3 Vectors API — there is no
``put_vectors``/``delete_vectors``/``delete_index`` call anywhere in this file, so
there is no mutation to gate. That is a stronger guarantee than a runtime flag and is
why this service has no free-form path.

All functions return plain dicts with camelCase keys; raw S3 Vectors payloads are
preserved verbatim by the caller (``json_response(..., convert_case=False)``).
"""

from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from shared_utilities.exceptions import NotFoundError, ValidationError
from shared_utilities.health import HealthBand, Lifecycle

from ._common import cap_result, elapsed_ms, safe_error

# ``boto3`` is imported lazily, inside the functions that talk to S3 Vectors, for the
# same cold-start reason ``opensearch_console`` defers ``opensearchpy``: this module is
# reachable from ``handler.py`` at import time, and the observability reads that every
# page load waits on must not pay for a client they never use.

_client: Any = None

#: Ceiling on vectors returned by the sampling preset.
#:
#: S3 Vectors ``ListVectors`` accepts neither a key prefix nor a metadata filter, so a
#: "show me what is in here" read is inherently a scan. The cap keeps that scan to one
#: page: the preset is for recognising the shape of the data (are the keys what we
#: expect, is the metadata populated), not for exporting it.
MAX_SAMPLE_VECTORS = 100

#: Ceiling on ``topK`` for a console query. High enough to inspect a neighbourhood,
#: low enough that a mistyped value cannot pull a large result through the API
#: Gateway payload limit.
MAX_TOP_K = 100


def _s3vectors() -> Any:
    """The S3 Vectors client, built on first use and reused while warm."""
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("s3vectors")
    return _client


def bucket_name() -> str:
    """The deployment's vector bucket, from the environment.

    Raises:
        ValidationError: The variable is unset, which means the deployment has no
            S3 Vectors bucket wired to this console rather than that the caller did
            anything wrong — so it is reported as a configuration problem with a name
            an operator can act on.
    """
    name = os.environ.get("S3_VECTOR_BUCKET_NAME", "").strip()
    if not name:
        raise ValidationError(
            "S3_VECTOR_BUCKET_NAME is not configured on this deployment, so the "
            "S3 Vectors console has no bucket to address",
            field="S3_VECTOR_BUCKET_NAME",
        )
    return name


@dataclass
class PresetTool:
    """Metadata describing a preset diagnostic tool."""

    id: str
    name: str
    description: str
    parameters: list[dict[str, Any]] = field(default_factory=list)


S3VECTORS_PRESETS: list[PresetTool] = [
    PresetTool(
        id="list_indexes",
        name="List vector indexes",
        description=(
            "Every S3 Vector index in this deployment's bucket, with creation time and ARN."
        ),
    ),
    PresetTool(
        id="describe_index",
        name="Describe index",
        description=(
            "One index's geometry: dimension, distance metric, data type, and the "
            "metadata keys excluded from filtering. Geometry is fixed at creation, "
            "so this is the authoritative answer to 'what vector space is this'."
        ),
        parameters=[{"name": "index", "label": "Index name", "required": True, "type": "string"}],
    ),
    PresetTool(
        id="sample_vectors",
        name="Sample vectors",
        description=(
            f"Up to {MAX_SAMPLE_VECTORS} vector keys with metadata from one index — "
            "enough to see whether keys and metadata look right. Not an export: "
            "S3 Vectors cannot filter or prefix a list, so this reads one page."
        ),
        parameters=[{"name": "index", "label": "Index name", "required": True, "type": "string"}],
    ),
    PresetTool(
        id="bucket_summary",
        name="Bucket summary",
        description="The vector bucket itself: ARN, creation time, encryption, index count.",
    ),
]


def list_presets() -> list[dict[str, Any]]:
    """Return the available S3 Vectors preset tools as serializable dicts."""
    return [asdict(tool) for tool in S3VECTORS_PRESETS]


def _all_indexes(client: Any, bucket: str) -> list[dict[str, Any]]:
    """Every index in the bucket, following pagination.

    Paged rather than first-page-only: the index list is the console's primary
    navigation, and a deployment that grows past one page would silently hide the
    newest indexes — which are the ones most likely to be under investigation.
    """
    indexes: list[dict[str, Any]] = []
    next_token: str | None = None
    while True:
        kwargs: dict[str, Any] = {"vectorBucketName": bucket, "maxResults": 100}
        if next_token:
            kwargs["nextToken"] = next_token
        response = client.list_indexes(**kwargs)
        indexes.extend(response.get("indexes") or [])
        next_token = response.get("nextToken")
        if not next_token:
            break
    return indexes


def health_summary() -> dict[str, Any]:
    """Return a normalized health summary for the S3 Vectors bucket.

    S3 Vectors exposes no cluster status — it is a managed store with no colour to
    report — so health here is reachability plus inventory: the bucket resolves and
    its indexes can be listed. That is the meaningful signal for a console, and it is
    reported as ``healthy``/unavailable rather than invented gradations.
    """
    try:
        client = _s3vectors()
        bucket = bucket_name()
        bucket_info = (client.get_vector_bucket(vectorBucketName=bucket) or {}).get(
            "vectorBucket"
        ) or {}
        indexes = _all_indexes(client, bucket)
        return {
            "id": "s3vectors",
            "name": "S3 Vectors",
            "band": HealthBand.HEALTHY.value,
            "lifecycle": Lifecycle.ACTIVE.value,
            # No upstream status vocabulary to pass through, unlike an OpenSearch
            # cluster colour. Stated as absent rather than faked.
            "rawStatus": None,
            "metrics": {
                "bucketName": bucket,
                "bucketArn": bucket_info.get("vectorBucketArn"),
                "indexCount": len(indexes),
            },
            "error": None,
        }
    except Exception as error:  # noqa: BLE001 - surface any failure as "unavailable"
        return {
            "id": "s3vectors",
            "name": "S3 Vectors",
            "band": HealthBand.UNKNOWN.value,
            "lifecycle": Lifecycle.ACTIVE.value,
            "status": "unavailable",
            "rawStatus": None,
            "metrics": {},
            "error": safe_error(error),
        }


def _require_param(params: dict[str, Any], name: str) -> str:
    value = (params or {}).get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(f"Parameter '{name}' is required", field=name)
    return str(value).strip()


def run_preset(tool_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Execute a read-only preset tool and return its result."""
    start = time.perf_counter()
    client = _s3vectors()
    bucket = bucket_name()

    if tool_id == "list_indexes":
        result: Any = {"indexes": _all_indexes(client, bucket)}
    elif tool_id == "describe_index":
        result = client.get_index(
            vectorBucketName=bucket, indexName=_require_param(params, "index")
        )
    elif tool_id == "sample_vectors":
        result = client.list_vectors(
            vectorBucketName=bucket,
            indexName=_require_param(params, "index"),
            maxResults=MAX_SAMPLE_VECTORS,
            # Metadata yes, raw float payloads no: the vectors themselves are
            # thousands of digits per row that tell an operator nothing, and they are
            # what would blow the response cap.
            returnData=False,
            returnMetadata=True,
        )
    elif tool_id == "bucket_summary":
        bucket_info = (client.get_vector_bucket(vectorBucketName=bucket) or {}).get(
            "vectorBucket"
        ) or {}
        result = {
            "vectorBucket": bucket_info,
            "indexCount": len(_all_indexes(client, bucket)),
        }
    else:
        raise NotFoundError(f"Unknown S3 Vectors tool '{tool_id}'")

    return {"ok": True, "tookMs": elapsed_ms(start), "result": cap_result(result)}


def indexes_payload() -> dict[str, Any]:
    """Every index in the bucket, for the console's index list.

    A GET beside the ``list_indexes`` preset rather than instead of it. The preset
    returns the raw upstream payload for an operator reading JSON; this is the shape
    the UI navigates, and being a GET is what lets it be fetched on mount and cached
    like every other read on the page. The preset is the probe, this is the page.
    """
    client = _s3vectors()
    bucket = bucket_name()
    return {
        "bucket": bucket,
        "indexes": _all_indexes(client, bucket),
    }


def index_detail_payload(index: str) -> dict[str, Any]:
    """One index's geometry, for the panel that opens when an index is selected.

    Geometry is fixed at creation in S3 Vectors — dimension, distance metric and data
    type cannot be altered — so this is the authoritative answer to "what vector space
    am I querying", and the dimension is what tells an operator whether a vector they
    hold can even be used as a query against it.

    Raises:
        ValidationError: No index name was supplied.
    """
    if not index or not index.strip():
        raise ValidationError("An index name is required", field="index")
    client = _s3vectors()
    response = client.get_index(vectorBucketName=bucket_name(), indexName=index.strip())
    return {"index": (response or {}).get("index") or {}}


def query_index(
    *,
    index: str,
    top_k: int = 10,
    key: str | None = None,
    vector: list[float] | None = None,
    query_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Nearest neighbours in one index, by an existing key or a supplied vector.

    **Two input modes, and ``key`` is the one that gets used.** A raw ``vector`` is
    accepted for completeness, but no operator types 512 floats into a console; the
    practical question is "what is near this thing I already have", so passing an
    existing vector's ``key`` fetches that vector and queries with it. The queried
    key is echoed in the response, because a caller that asked by key needs to know
    the lookup resolved to something before reading the neighbours.

    ``topK`` is clamped rather than rejected: a console operator reaching for 1000 is
    expressing "a lot", not making an error worth failing, and the cap is what keeps
    the response inside the API Gateway payload limit.

    Returns a structured result rather than raising for an upstream error, so the
    console renders a missing index the way Dev Tools does instead of a 500.

    Raises:
        ValidationError: Neither ``key`` nor ``vector`` was supplied, or the named
            key does not exist in the index.
    """
    start = time.perf_counter()
    bucket = bucket_name()
    client = _s3vectors()

    if not index or not index.strip():
        raise ValidationError("An index name is required", field="index")
    if key is None and not vector:
        raise ValidationError(
            "Supply either a vector key to search from, or an explicit vector",
            field="key",
        )

    bounded_k = max(1, min(int(top_k or 10), MAX_TOP_K))

    try:
        query_vector = [float(value) for value in vector] if vector else None
        resolved_from_key: str | None = None

        if query_vector is None:
            fetched = client.get_vectors(
                vectorBucketName=bucket,
                indexName=index,
                keys=[str(key)],
                returnData=True,
                returnMetadata=False,
            )
            rows = fetched.get("vectors") or []
            if not rows:
                raise ValidationError(
                    f"No vector with key '{key}' exists in index '{index}'", field="key"
                )
            data = rows[0].get("data") or {}
            query_vector = [float(value) for value in (data.get("float32") or [])]
            if not query_vector:
                raise ValidationError(
                    f"Vector '{key}' carries no float32 data to query with", field="key"
                )
            resolved_from_key = str(key)

        kwargs: dict[str, Any] = {
            "vectorBucketName": bucket,
            "indexName": index,
            "queryVector": {"float32": query_vector},
            "topK": bounded_k,
            "returnMetadata": True,
            "returnDistance": True,
        }
        if query_filter:
            kwargs["filter"] = query_filter

        response = client.query_vectors(**kwargs)
        return {
            "ok": True,
            "tookMs": elapsed_ms(start),
            "result": cap_result(
                {
                    "index": index,
                    "topK": bounded_k,
                    "queriedKey": resolved_from_key,
                    "vectors": response.get("vectors") or [],
                }
            ),
        }
    except ValidationError:
        # A caller error, not an upstream failure — let the framework answer 400.
        raise
    except Exception as error:  # noqa: BLE001 - upstream/connection failures
        return {
            "ok": False,
            "tookMs": elapsed_ms(start),
            "result": None,
            "error": safe_error(error),
        }
